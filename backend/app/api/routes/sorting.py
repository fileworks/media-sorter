"""Sorting routes — start, status, cancel, and report."""

import asyncio
import contextlib
import sys
from collections.abc import Iterator, Sequence
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Header, Query
from pydantic import BaseModel, Field, JsonValue, ValidationError, model_validator

from app.api.deps import ContainerDep
from app.api.schemas import (
    TaskCancelResponse,
    TaskProgressResponse,
    TaskStartRequest,
    TaskStartResponse,
)
from app.background_tasks.task_manager import Task
from app.core.config_fingerprint import config_fingerprint
from app.core.exceptions import ConflictError, LibraryProfileError, TaskNotFoundError
from app.core.filesystem_capabilities import (
    FilesystemCapabilityReport,
    probe_filesystem_capabilities,
)
from app.core.logging_config import get_logger
from app.core.paths import resolve_app_paths
from app.core.plan_store import (
    InvalidPlanStoreError,
    PlanExpiredError,
    PlanStoreError,
    UnsupportedPlanStoreVersionError,
)
from app.core.provenance import OutcomeProvenance
from app.core.run_scope import AppliedRunScope, apply_run_scope
from app.core.sort_plan import (
    FrozenSortAction,
    FrozenSortImpact,
    FrozenSortPlan,
    ReviewedSet,
    ReviewedTags,
    destination_shape,
    destination_still_as_planned,
    may_transfer,
    source_fingerprint,
    stale_destination_error,
)
from app.services.catalog_location import live_catalog_generation
from app.services.companion_coverage import known_placement
from app.services.quarantine import PreflightResult, preflight, store_for_state_root
from app.services.sorting_support import require_destination_not_vanished
from app.services.verified_transfer import stream_sha256

logger = get_logger(__name__)
router = APIRouter()


def _capability_degradations(report: FilesystemCapabilityReport) -> list[str]:
    """What this destination cannot preserve, named once.

    `C-11`. The probe existed and nothing called it, so a run onto exFAT or an
    SMB share discovered each limitation one file at a time — as a per-file
    warning repeated for every photograph, which is how a real signal becomes
    noise a person scrolls past.

    Only `unsupported` counts. `permission_denied` and `unknown` are the probe
    saying it could not find out, and reporting those as lost capabilities would
    warn about a destination that is probably fine.
    """
    observations: list[tuple[str, str]] = [
        (report.timestamp.status, "modification times are not preserved"),
        (report.permissions.status, "file permissions are not preserved"),
        (
            report.extended_attributes.status,
            "extended attributes (tags, Finder comments) are not preserved",
        ),
        (
            report.atomic_replace.status,
            "atomic replace is unavailable, so an interrupted write is riskier",
        ),
        (report.symlinks.status, "symbolic links cannot be created"),
    ]
    return [detail for status, detail in observations if status == "unsupported"]


def _volume_of(folder: Path) -> int | None:
    try:
        return folder.stat().st_dev
    except OSError:
        return None


def _nearest_volume(folder: Path) -> int | None:
    """The volume of a folder, or of the parent it would be created in."""
    while (volume := _volume_of(folder)) is None and folder != folder.parent:
        folder = folder.parent
    return volume


def _bytes_written(actions: Sequence[FrozenSortAction], target: Path) -> int:
    """What the transfers themselves add to the destination volume.

    A move inside one volume only gives the file a new name. Everything else,
    copies and moves from another volume, is written in full.
    """
    same_volume = _folders_on_volume_of(target, actions)
    return sum(
        action.expected_size_bytes
        for action in actions
        if action.source_effect == "retained" or Path(action.source_path).parent not in same_volume
    )


def _folders_on_volume_of(target: Path, actions: Sequence[FrozenSortAction]) -> set[Path]:
    """The source folders a move into *target* can leave without copying."""
    destination = _nearest_volume(target)
    return {
        folder
        for folder in {Path(action.source_path).parent for action in actions}
        if destination is not None and _volume_of(folder) == destination
    }


def _refuse_unsafe_moves(target_directory: str, plan: FrozenSortPlan) -> None:
    """Say before the run what it would otherwise report for every single file.

    Only Windows can protect a finished copy on another volume while its source is
    deleted. Elsewhere the run would copy everything, keep every source and count
    each file as failed. A conversion moves too, also in a run that copies: the
    original it replaces goes from the destination to the app's own store.
    """
    if sys.platform == "win32":
        return
    store = store_for_state_root(resolve_app_paths().data_dir).root
    converted = [
        item
        for item in plan.actions
        if item.disposition == "sort" and item.destination_path != item.reviewed_destination_path
    ]
    # A folder inside the destination can be a drive of its own, so every one counts.
    volume_of = lru_cache(maxsize=None)(_nearest_volume)
    if any(volume_of(Path(item.destination_path).parent) != volume_of(store) for item in converted):
        raise ConflictError(
            "On this system files can only be converted when the destination is on the "
            "drive of MediaSorter's own data; turn conversion off and generate the "
            "preview again.",
            details={
                "reason": "conversion_across_volumes",
                "plan_id": plan.plan_id,
                "files": len(converted),
                "destination": target_directory,
                "store": str(store),
            },
        )
    moved = [item for item in plan.actions if item.source_effect == "remove_after_verification"]
    crossing = [
        item
        for item in moved
        if (source := volume_of(Path(item.source_path).parent)) is None
        or source != volume_of(Path(item.destination_path).parent)
    ]
    if crossing:
        raise ConflictError(
            "Files can only be moved safely within one drive on this system; "
            "choose Copy and generate the preview again.",
            details={
                "reason": "cross_volume_move",
                "plan_id": plan.plan_id,
                "files": len(crossing),
                "source_path": crossing[0].source_path,
            },
        )


def _space_preflight(target_directory: str, plan: FrozenSortPlan) -> PreflightResult:
    """Budget one run against every volume it would actually write to.

    Two different devices are involved and the plan's own totals do not say so:

    * the **destination** receives every file written there, including the ones
      set aside in its review folders, and the converted outputs;
    * the **quarantine store** receives the originals conversion replaced, and
      it lives under the app data directory (`state_root`), which on a NAS or
      external-drive destination is a different device entirely.

    `estimated_converted_bytes` is charged twice on purpose: once at the
    destination for the file conversion writes, once in the store for the
    original it sets aside. Both exist at the same moment, which is exactly when
    the run can run out of room.
    """
    impact = plan.impact
    quarantine_root = store_for_state_root(resolve_app_paths().data_dir).root
    return preflight(
        destination_bytes=(
            _bytes_written(plan.actions, Path(target_directory)) + impact.estimated_converted_bytes
        ),
        quarantine_bytes=impact.estimated_converted_bytes,
        destination=Path(target_directory),
        quarantine_root=quarantine_root,
    )


class StartSortRequest(TaskStartRequest):
    dry_run: bool = False
    expected_config_fingerprint: str | None = None
    plan_id: str | None = None
    #: Configured input/reference roots the Sources stage omitted from this run.
    excluded_roots: list[str] = Field(default_factory=list)
    #: The duplicate sets Review decided, and which copy it chose. Applied to
    #: the derived plan, so one run's overrides do not follow the stored plan
    #: around. Replaces `reviewed_keepers`, which could name a winner but not
    #: the losers whose planned actions have to change with it.
    reviewed_sets: list[ReviewedSet] = Field(default_factory=list)
    #: Content tags Review settled on, per file. Replaces the proposal for that
    #: file in this run only; the stored plan keeps what preview proposed.
    reviewed_tags: list[ReviewedTags] = Field(default_factory=list, max_length=100_000)


class PlanImpactRequest(TaskStartRequest):
    """The decisions a run would carry, so its impact can be described."""

    plan_id: str
    excluded_roots: list[str] = Field(default_factory=list)
    reviewed_sets: list[ReviewedSet] = Field(default_factory=list)


class ReviewedPlacement(BaseModel):
    source: str
    destination: str
    disposition: Literal["sort", "quarantine"]
    keeper: str | None
    companion_role: str | None
    provenance: OutcomeProvenance | None


class PlanPlacementsResponse(BaseModel):
    placements: list[ReviewedPlacement]


ReviewSetId = Annotated[str, Field(min_length=1, max_length=512)]


class ReviewDecisionState(BaseModel):
    group_id: ReviewSetId
    kind: Literal["keeper", "keep_all"]
    member_id: str | None = Field(default=None, max_length=4096)

    @model_validator(mode="after")
    def validate_member(self) -> "ReviewDecisionState":
        if self.kind == "keeper" and not self.member_id:
            raise ValueError("a keeper decision requires member_id")
        if self.kind == "keep_all" and self.member_id is not None:
            raise ValueError("a keep-all decision cannot name member_id")
        return self


class PlanReviewState(BaseModel):
    """Durable UI state attached to one exact frozen plan."""

    schema_version: Literal[1] = 1
    config_fingerprint: str = Field(min_length=1)
    decisions: list[ReviewDecisionState] = Field(default_factory=list, max_length=100_000)
    selected_set_ids: list[ReviewSetId] = Field(default_factory=list, max_length=100_000)
    mode: Literal["browse", "resolve"]
    queue_set_id: str | None = Field(default=None, max_length=512)
    detail_path: str | None = Field(default=None, max_length=4096)
    viewer_path: str | None = Field(default=None, max_length=4096)
    search: str = Field(max_length=4096)
    tree_path: str | None = Field(default=None, max_length=4096)
    #: Content-tag edits, kept with the plan so a restart does not lose them.
    tag_edits: list[ReviewedTags] = Field(default_factory=list, max_length=100_000)
    view: Literal["list", "grid"]
    sort: Literal["name", "size", "date"]
    keep_policy: Literal[
        "smart",
        "best_quality",
        "newest",
        "oldest",
        "largest",
        "smallest",
        "highest_resolution",
        "longest_filename",
        "shortest_filename",
        "manual",
    ]

    @model_validator(mode="after")
    def validate_unique_sets(self) -> "PlanReviewState":
        decision_ids = [decision.group_id for decision in self.decisions]
        if len(decision_ids) != len(set(decision_ids)):
            raise ValueError("each duplicate set may have only one explicit decision")
        if len(self.selected_set_ids) != len(set(self.selected_set_ids)):
            raise ValueError("selected duplicate set ids must be unique")
        return self


class PlanRecoveryResponse(BaseModel):
    plan_id: str
    config_fingerprint: str
    destination_fingerprint: str
    source_fingerprints: dict[str, str]
    reviewed_sets: list[ReviewedSet]
    preview_result: dict[str, JsonValue]
    review_state: PlanReviewState | None
    #: The folders this plan was made without. Every later request about the
    #: plan (impact, placements, start) must send the same ids back.
    excluded_root_ids: list[str]
    excluded_roots: list[str]


def _recovered_scope(container: Any, plan_id: str, snapshot: dict[str, Any]) -> AppliedRunScope:
    """Re-apply the "skip this run" choice the plan was previewed with."""
    ids = snapshot.get("excluded_root_ids", [])
    paths = snapshot.get("excluded_roots", [])
    try:
        if not isinstance(ids, list) or not all(isinstance(item, str) for item in ids):
            raise LibraryProfileError("the stored scope is not a list of folder ids")
        scope = apply_run_scope(container.config, ids)
        if list(scope.excluded_paths) != paths:
            raise LibraryProfileError("a skipped folder now has another path")
    except LibraryProfileError as exc:
        raise ConflictError(
            "The reviewed plan is stale because the folders it skipped changed.",
            details={"reason": "stale_plan_scope", "plan_id": plan_id},
        ) from exc
    return scope


@contextlib.contextmanager
def _plan_refusals(plan_id: str) -> Iterator[None]:
    """Turn what the plan store says into the answer the interface understands."""
    try:
        yield
    except PlanExpiredError as exc:
        raise ConflictError(
            "The reviewed plan expired; generate preview again.",
            details={"reason": "expired_plan", "plan_id": plan_id},
        ) from exc
    except UnsupportedPlanStoreVersionError as exc:
        raise ConflictError(
            "A newer MediaSorter build wrote this reviewed plan.",
            details={"reason": "unsupported_plan", "plan_id": plan_id},
        ) from exc
    except InvalidPlanStoreError as exc:
        raise ConflictError(
            "The reviewed plan is no longer available; generate preview again.",
            details={"reason": "missing_plan", "plan_id": plan_id},
        ) from exc


def _executable_plan(container: Any, plan_id: str) -> FrozenSortPlan:
    with _plan_refusals(plan_id):
        plan: FrozenSortPlan | None = container.preview_service.frozen_plan(plan_id)
    if plan is None:
        raise ConflictError(
            "The reviewed plan is no longer available; generate preview again.",
            details={"reason": "missing_plan", "plan_id": plan_id},
        )
    return plan


def _recover_plan(container: Any, plan_id: str) -> PlanRecoveryResponse:
    with _plan_refusals(plan_id):
        stored = container.preview_service.stored_plan(plan_id)
    plan = stored.plan
    if stored.preview_result is None:
        raise ConflictError(
            "The reviewed plan has no durable Review snapshot; generate preview again.",
            details={"reason": "missing_review_snapshot", "plan_id": plan_id},
        )
    if (
        stored.preview_result.get("plan_id") != plan.plan_id
        or stored.preview_result.get("config_fingerprint") != plan.config_fingerprint
    ):
        raise ConflictError(
            "The durable Review snapshot does not belong to this frozen plan.",
            details={"reason": "stale_review_snapshot", "plan_id": plan_id},
        )
    scope = _recovered_scope(container, plan_id, stored.preview_result)
    current_config = config_fingerprint(scope.config)
    if plan.config_fingerprint != current_config:
        raise ConflictError(
            "The reviewed plan is stale because configuration changed.",
            details={"reason": "stale_recovery", "plan_id": plan_id},
        )
    if plan.destination_fingerprint is None:
        raise ConflictError(
            "The reviewed plan has no complete destination evidence.",
            details={"reason": "stale_recovery", "plan_id": plan_id},
        )
    # Names and sizes only. Reading every byte would outlast the request on a
    # large destination; starting the plan does that before it changes a file.
    if plan.destination_shape is not None and not destination_still_as_planned(
        plan.destination_shape,
        destination_shape(Path(scope.config.target_directory)),
    ):
        raise ConflictError(
            "The reviewed plan is stale because the destination changed.",
            details={"reason": "stale_recovery", "plan_id": plan_id},
        )
    fingerprints: dict[str, str] = {}
    for action in plan.actions:
        try:
            current = source_fingerprint(Path(action.source_path))
            # Starting the plan reads the content again. Here only a file that was touched
            # is read, so that a changed one is not offered as still reviewed.
            same = may_transfer(action, current) and (
                current == action.source_fingerprint
                or stream_sha256(Path(action.source_path))[0] == action.content_sha256
            )
        except OSError as exc:
            raise ConflictError(
                "The reviewed plan is stale because a source is unavailable.",
                details={"reason": "stale_recovery", "plan_id": plan_id},
            ) from exc
        if not same:
            raise ConflictError(
                "The reviewed plan is stale because a source changed.",
                details={"reason": "stale_recovery", "plan_id": plan_id},
            )
        fingerprints[action.source_path] = current
    try:
        review_state = (
            PlanReviewState.model_validate(stored.review_state)
            if stored.review_state is not None
            else None
        )
    except ValidationError as exc:
        raise ConflictError(
            "The durable Review state is invalid and cannot be recovered.",
            details={"reason": "invalid_review_state", "plan_id": plan_id},
        ) from exc
    if review_state is not None and review_state.config_fingerprint != plan.config_fingerprint:
        raise ConflictError(
            "The durable Review state belongs to a different configuration.",
            details={"reason": "stale_review_state", "plan_id": plan_id},
        )
    return PlanRecoveryResponse(
        plan_id=plan.plan_id,
        config_fingerprint=plan.config_fingerprint,
        destination_fingerprint=plan.destination_fingerprint,
        source_fingerprints=fingerprints,
        reviewed_sets=list(plan.reviewed_sets),
        preview_result=stored.preview_result,
        review_state=review_state,
        excluded_root_ids=list(scope.excluded_root_ids),
        excluded_roots=list(scope.excluded_paths),
    )


@router.get("/sorting/plans/{plan_id}/recovery", response_model=PlanRecoveryResponse)
async def recover_sort_plan(plan_id: str, container: ContainerDep) -> PlanRecoveryResponse:
    return await asyncio.to_thread(_recover_plan, container, plan_id)


@router.put(
    "/sorting/plans/{plan_id}/review-state",
    response_model=PlanReviewState,
)
async def save_plan_review_state(
    plan_id: str,
    body: PlanReviewState,
    container: ContainerDep,
) -> PlanReviewState:
    try:
        await asyncio.to_thread(
            container.preview_service.save_review_state,
            plan_id,
            body.model_dump(mode="json"),
            expected_config_fingerprint=body.config_fingerprint,
        )
    except PlanStoreError as exc:
        raise ConflictError(
            "Review state could not be persisted for this plan.",
            details={"reason": "review_state_not_persisted", "plan_id": plan_id},
        ) from exc
    return body


@router.post("/sorting/impact", response_model=FrozenSortImpact)
async def plan_impact(container: ContainerDep, body: PlanImpactRequest) -> FrozenSortImpact:
    """What a run carrying these duplicate decisions would actually do."""
    return (await asyncio.to_thread(_resolved_review_plan, container, body)).impact


def _resolved_review_plan(container: Any, body: PlanImpactRequest) -> FrozenSortPlan:
    plan = _executable_plan(container, body.plan_id)
    scoped = apply_run_scope(container.config, body.excluded_roots)
    if plan.config_fingerprint != config_fingerprint(scoped.config):
        raise ConflictError(
            "The source scope changed after preview; generate and review a new plan.",
            details={"reason": "stale_plan_scope", "plan_id": body.plan_id},
        )
    return plan.with_reviewed_sets(
        body.reviewed_sets,
        source_root=scoped.config.source_directory,
        already_placed=known_placement,
    )


@router.post("/sorting/placements", response_model=PlanPlacementsResponse)
async def plan_placements(
    container: ContainerDep, body: PlanImpactRequest
) -> PlanPlacementsResponse:
    """Review and execution use the same collision-resolved destinations."""
    plan = await asyncio.to_thread(_resolved_review_plan, container, body)
    return PlanPlacementsResponse(
        placements=[
            ReviewedPlacement(
                source=action.source_path,
                destination=action.reviewed_destination_path,
                disposition=action.disposition,
                keeper=action.keeper_path,
                companion_role=action.companion_role,
                provenance=action.provenance,
            )
            for action in plan.actions
        ]
    )


@router.post("/sorting/start", response_model=TaskStartResponse)
async def start_sorting(
    container: ContainerDep,
    body: StartSortRequest | None = None,
    retry_attempt: int | None = Header(default=None, alias="X-MediaSorter-Retry-Attempt"),
    transport_event: str | None = Header(default=None, alias="X-MediaSorter-Transport-Event"),
) -> TaskStartResponse:
    request = body or StartSortRequest()
    replay = container.task_manager.replay("sort", request.idempotency_key)
    if replay is not None:
        return _start_response(
            replay, replayed=True, retry_attempt=retry_attempt, transport_event=transport_event
        )
    if not request.dry_run:
        container.recovery.require_finished()
    scope = apply_run_scope(container.config, request.excluded_roots)
    current_fingerprint = config_fingerprint(scope.config)
    if (
        request.expected_config_fingerprint is not None
        and request.expected_config_fingerprint != current_fingerprint
    ):
        raise ConflictError(
            "The configuration changed after preview; generate and review a new plan.",
            details={
                "reason": "stale_preview",
                "expected_config_fingerprint": request.expected_config_fingerprint,
                "current_config_fingerprint": current_fingerprint,
            },
        )
    frozen_plan = None
    # C-03: a mutating run must point at a plan somebody reviewed. `plan_id` was
    # optional, so a live start could omit it and proceed with no frozen plan at
    # all — no plan guard, no authorised effects, and no record of what the user
    # actually agreed to. Copy mutates the filesystem as surely as move does (it
    # writes destinations, converts, and rewrites metadata), so the requirement
    # is on `dry_run`, not on the transfer mode.
    if not request.dry_run and request.plan_id is None:
        raise ConflictError(
            "A live run needs a reviewed plan; generate a preview first.",
            details={"reason": "plan_required", "dry_run": False},
        )
    if request.plan_id is not None:
        # Off the event loop: a large plan is parsed here, and deciding sets reads
        # the copies an earlier run left. The window would freeze meanwhile.
        frozen_plan = await asyncio.to_thread(_executable_plan, container, request.plan_id)
        if frozen_plan.config_fingerprint != current_fingerprint:
            raise ConflictError(
                "The configuration changed after preview; generate and review a new plan.",
                details={"reason": "stale_plan", "plan_id": request.plan_id},
            )
        # C-04: the destination is half of what a sort plan is about, and the
        # configuration fingerprint says nothing about it. A file that appeared
        # in the destination after the preview left the plan looking fresh, and
        # the run then failed that one file mid-execution with a per-file
        # `destination_exists` report — a whole run started on a plan already
        # known to be wrong. A plan recorded before this field existed carries
        # generation 0 and is not refused: refusing every older plan would be a
        # worse answer than the one defect this prevents.
        live_generation = await asyncio.to_thread(live_catalog_generation, container)
        if frozen_plan.catalog_generation and frozen_plan.catalog_generation != live_generation:
            raise ConflictError(
                "The destination changed after preview; generate and review a new plan.",
                details={
                    "reason": "stale_catalog",
                    "plan_id": request.plan_id,
                    "plan_catalog_generation": frozen_plan.catalog_generation,
                    "current_catalog_generation": live_generation,
                },
            )
        if frozen_plan.destination_fingerprint is None:
            raise ConflictError(
                "The reviewed plan has no complete destination-freshness evidence; "
                "generate preview again.",
                details={"reason": "destination_evidence_missing", "plan_id": request.plan_id},
            )
        # The space check below creates a missing destination folder.
        await asyncio.to_thread(
            require_destination_not_vanished, frozen_plan, scope.config.target_directory
        )
        # Added, removed, renamed or resized entries are visible without reading
        # a file, so they are refused here. The proof that also covers rewrites
        # reads every byte; the task takes it, cancellable, before any mutation.
        if frozen_plan.destination_shape is not None:
            live_shape = await asyncio.to_thread(
                destination_shape, Path(scope.config.target_directory)
            )
            if not destination_still_as_planned(frozen_plan.destination_shape, live_shape):
                raise stale_destination_error(frozen_plan.plan_id)
        if request.reviewed_sets:
            frozen_plan = await asyncio.to_thread(
                frozen_plan.with_reviewed_sets,
                request.reviewed_sets,
                source_root=scope.config.source_directory,
                already_placed=known_placement,
            )
        if request.reviewed_tags:
            try:
                frozen_plan = frozen_plan.with_reviewed_tags(request.reviewed_tags)
            except ValueError as exc:
                raise ConflictError(
                    "Review's tag changes do not match this plan; generate preview again.",
                    details={"reason": "invalid_reviewed_tags", "plan_id": request.plan_id},
                ) from exc
        # C-07: `quarantine.preflight()` existed but nothing called it, so a run
        # whose destination could not hold it started anyway and failed part-way
        # through — the worst moment to discover it, because half the library
        # has already moved. Checked here, before any file is touched, and only
        # for a live run: a dry run writes nothing to budget for.
        if not request.dry_run:
            await asyncio.to_thread(
                _refuse_unsafe_moves, scope.config.target_directory, frozen_plan
            )
            readiness = await asyncio.to_thread(
                _space_preflight, scope.config.target_directory, frozen_plan
            )
            if not readiness.ready:
                raise ConflictError(
                    readiness.headline,
                    details={
                        "reason": "insufficient_space",
                        "plan_id": request.plan_id,
                        "blocked_reasons": list(readiness.blocked_reasons),
                        "volumes": [
                            {
                                "path": str(volume.path),
                                "required_bytes": volume.required_bytes,
                                "available_bytes": volume.available_bytes,
                            }
                            for volume in readiness.volumes
                        ],
                    },
                )
        # C-11: probe the destination once, before anything is written, and
        # state what it cannot preserve. One report per run, not one per file.
        # A dry run writes nothing, and its destination may not exist yet.
        if not request.dry_run:
            capabilities = await asyncio.to_thread(
                probe_filesystem_capabilities, Path(scope.config.target_directory)
            )
            degradations = _capability_degradations(capabilities)
            if degradations:
                logger.warning(
                    "destination.capabilities_degraded",
                    destination=scope.config.target_directory,
                    device_id=capabilities.device_id,
                    degradations=degradations,
                )
    task, replayed = container.task_manager.start_task(
        "sort",
        request.idempotency_key,
        container.sorting_service.run,
        dry_run=request.dry_run,
        frozen_plan=frozen_plan,
        excluded_roots=request.excluded_roots,
    )
    return _start_response(
        task, replayed=replayed, retry_attempt=retry_attempt, transport_event=transport_event
    )


def _start_response(
    task: Task,
    *,
    replayed: bool,
    retry_attempt: int | None,
    transport_event: str | None,
) -> TaskStartResponse:
    if retry_attempt is not None:
        task.record_transport_retry(
            retry_attempt,
            timed_out=transport_event == "timeout",
        )
    return TaskStartResponse(
        task_id=task.id,
        operation_kind=task.operation_kind,
        status=task.status,
        replayed=replayed,
    )


@router.get("/sorting/{task_id}", response_model=TaskProgressResponse)
async def get_sorting_progress(
    task_id: str,
    container: ContainerDep,
    after_sequence: int = Query(default=0, ge=0),
    retry_attempt: int | None = Header(default=None, alias="X-MediaSorter-Retry-Attempt"),
    transport_event: str | None = Header(default=None, alias="X-MediaSorter-Transport-Event"),
) -> TaskProgressResponse:
    task = container.task_manager.get_task(task_id)
    if not task:
        raise TaskNotFoundError(task_id)
    if retry_attempt is not None:
        task.record_transport_retry(
            retry_attempt,
            timed_out=transport_event == "timeout",
        )
    return TaskProgressResponse.from_task(task, after_sequence=after_sequence)


@router.post("/sorting/{task_id}/cancel", response_model=TaskCancelResponse)
async def cancel_sorting(
    task_id: str,
    container: ContainerDep,
    retry_attempt: int | None = Header(default=None, alias="X-MediaSorter-Retry-Attempt"),
    transport_event: str | None = Header(default=None, alias="X-MediaSorter-Transport-Event"),
) -> TaskCancelResponse:
    task = container.task_manager.get_task(task_id)
    if not task:
        raise TaskNotFoundError(task_id)
    if retry_attempt is not None:
        task.record_transport_retry(
            retry_attempt,
            timed_out=transport_event == "timeout",
        )
    cancelled = container.task_manager.cancel_task(task_id)
    return TaskCancelResponse(
        task_id=task.id,
        operation_kind=task.operation_kind,
        status=task.status,
        cancellation_requested=cancelled,
    )


@router.get("/sorting/{task_id}/report")
async def get_sorting_report(task_id: str, container: ContainerDep) -> dict[str, Any]:
    task = container.task_manager.get_task(task_id)
    if not task:
        raise TaskNotFoundError(task_id)
    # A report only exists for a completed sort. Returning {} for a still-running
    # or failed task is indistinguishable from a real empty report, so signal the
    # state explicitly: 409 while not completed, 404 if completed without a result.
    if task.status != "completed":
        raise ConflictError(
            f"Report not available: sort task is {task.status!r}, not completed.",
            details={"status": task.status},
        )
    if task.result is None:
        raise TaskNotFoundError(task_id)
    result: dict[str, Any] = task.result
    return result
