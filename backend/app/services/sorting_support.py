"""Focused placement and persistence helpers for the sorting pipeline."""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import time
import uuid
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import replace
from datetime import date, datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any

from app.core.config import Config
from app.core.exceptions import ConflictError, MutationPolicyError, PlanAuthorizationError
from app.core.integrity import (
    MutationActionKind,
    OperationOutcomeCode,
    PreservationProfile,
    SourceSafetyState,
)
from app.core.integrity_policy import MutationAuthorization
from app.core.logging_config import get_logger
from app.core.media_units import CompanionRole, MediaUnit
from app.core.paths import path_identity_key
from app.core.provenance import OutcomeProvenance
from app.core.rules import normalized_key
from app.core.sort_plan import (
    MISSING_DESTINATION,
    FrozenSortAction,
    FrozenSortPlan,
    destination_still_as_planned,
    matches_review,
    measure_destination,
    source_fingerprint,
    stale_destination_error,
)
from app.services.ai.category_classifier_service import (
    CategoryClassifierService,
    CategoryResult,
)
from app.services.companion_coverage import (
    CompanionCoverage,
    companion_coverage,
    existing_placement,
    same_content,
)
from app.services.destination import (
    build_dest_dir,
    companion_destination,
    destination_beside,
    normalized_suffix,
    predicted_filename,
    quarantine_dir,
    rename_stem,
    reserve_destination,
)
from app.services.duplicate_service import DuplicateMatch, DuplicateRegistry, current_version
from app.services.extraction_service import DateExtractionService
from app.services.junk_filter import classify_junk
from app.services.operation_execution import OperationExecution
from app.services.rule_engine_service import RuleEngineService
from app.services.verified_transfer import TransferResult, stream_sha256
from app.utils.media_utils import is_video
from app.utils.path_utils import sanitize_path_segment

if TYPE_CHECKING:
    from app.background_tasks.task_manager import Task
    from app.core.database import DatabaseManager
    from app.services.config_service import ConfigService
    from app.services.filesystem_service import FileSystemService, TraversalIssue
    from app.services.metadata_service import MetadataService

logger = get_logger(__name__)


def require_destination_not_vanished(plan: FrozenSortPlan, target: str) -> None:
    """Refuse a destination that existed during preview and is gone now.

    The run is about to create a missing destination. For a disconnected volume
    that would start a second, empty library in place of the reviewed one.
    """
    planned = plan.destination_fingerprint
    if planned is not None and planned != MISSING_DESTINATION and not Path(target).exists():
        raise stale_destination_error(plan.plan_id)


def require_reviewed_destination(
    plan: FrozenSortPlan,
    destination: Path,
    cancel_signal: Any,
    task: Task | None,
) -> None:
    """Prove by content that the destination is still the reviewed one.

    This is the only full read of the destination in a start. It runs in the
    task so it can be watched and cancelled, and before the operation opens its
    journal, so nothing has been changed when it refuses.
    """
    if plan.destination_fingerprint is None:
        raise ConflictError(
            "The reviewed plan has no destination-freshness evidence; "
            "generate and review a new plan.",
            details={"reason": "destination_evidence_missing", "plan_id": plan.plan_id},
        )
    reported = 0.0

    def report(files: int, bytes_read: int) -> None:
        nonlocal reported
        now = time.monotonic()
        if task is not None and now - reported >= 0.5:
            reported = now
            task.update_progress(files, bytes_done=bytes_read)

    live = measure_destination(destination, is_cancelled=cancel_signal.is_set, on_progress=report)
    if not destination_still_as_planned(plan.destination_fingerprint, live.fingerprint):
        raise stale_destination_error(plan.plan_id)


#: Said on a file that was sorted all the same; the interface translates it.
DATE_NOT_CORRECTED = "The wrong date inside this file could not be corrected."
NOT_CONVERTED = "This file could not be converted. It was sorted in its original format."
NOT_REPAIRED = "This file is damaged and could not be repaired. It was sorted unchanged."
#: Said on a file that stayed because the library holds what a run made from it.
MADE_FROM_SOURCE = "The library already has a file made from this one. The two are not identical."


def operation_outcome(stats: dict[str, Any], *, cancelled: bool) -> OperationOutcomeCode:
    """Reduce detailed counters to the durable terminal operation outcome."""
    if cancelled:
        return "cancelled"
    if stats["failed"] and stats["sorted"]:
        return "partial"
    if stats.get("incomplete_units"):
        return "partial"
    if stats["failed"]:
        return "failed"
    if (
        stats["corrupted"]
        or stats["issues"]
        or stats["partial"]
        or stats.get("unmatched_companions")
        or stats.get("uncovered_companions")
        or stats.get("sorted_with_note")
    ):
        return "completed_with_warnings"
    return "completed"


def _tags_to_json(tags: list[str]) -> str:
    """Serialise tags as JSON so commas inside tag text are preserved."""
    return json.dumps(tags, ensure_ascii=False) if tags else "[]"


def root_identifier(root: Path) -> str:
    """Return a stable, bounded identifier used to group actions by root."""
    return f"root_{hashlib.sha256(str(root).encode('utf-8')).hexdigest()[:16]}"


def _relative_to(path: Path, root: Path) -> str:
    try:
        return str(path.relative_to(root))
    except ValueError:
        return path.name


def planned_category(
    execution: OperationExecution | None, source: Path, *, own: bool = False
) -> CategoryResult | None:
    """The category Review saw for *source*, so a run never decides it again (AI-06).

    Re-running the model during execution cost a full decode and inference per
    file and could disagree with the reviewed placement. *own* asks for the
    file's own explanation, which a duplicate keeps in ``would_be_provenance``.
    ``None`` without a reviewed entry (dry runs, older plans): classify then.
    """
    action = execution.planned_action(source) if execution is not None else None
    if action is None:
        return None
    provenance = (action.would_be_provenance or action.provenance) if own else action.provenance
    if provenance is None or not provenance.categorization.enabled:
        return None
    reviewed = provenance.categorization
    return CategoryResult(
        reviewed.label,
        reviewed.confidence or 0.0,
        reviewed.margin or 0.0,
        reviewed.rejection,
        reviewed.basis,
    )


def reviewed_ai_tags(execution: OperationExecution | None, source: Path) -> list[str] | None:
    """The content tags Review approved for *source*; ``None`` without a plan entry.

    A reviewed entry without tags (tagging off for it, or an older plan) means
    no AI tags: a run writes only what Review showed (AI-05).
    """
    action = execution.planned_action(source) if execution is not None else None
    if action is None:
        return None
    return list(action.ai_tags or ())


def result_sha256(result: TransferResult) -> str | None:
    return result.integrity.observed_result_sha256 if result.integrity is not None else None


def as_reviewed(match: DuplicateMatch, keeper: str | None) -> DuplicateMatch:
    """Let the reviewed plan decide whether a file is set aside, and behind what.

    Review can demote a file that merely looks like the kept one, and keep one
    that this run would call a copy. Both are the user's decision; the run only
    supplies evidence. Identical content already in the library still wins,
    because it means that nothing has to be written at all.
    """
    if match.is_duplicate and match.scope == "destination":
        return match
    if match.is_duplicate == (keeper is not None) and match.original_path == keeper:
        return match
    if keeper is None and not match.is_duplicate:
        return match
    if keeper is not None and keeper != match.original_path:
        # Measured against another file, so it says nothing about this keeper.
        match = replace(match, match_type=None, similarity=None)
    return replace(
        match,
        is_duplicate=keeper is not None,
        original_path=keeper if keeper is not None else match.original_path,
        scope="run" if keeper is not None else None,
    )


def note_match(record: dict[str, Any], match: DuplicateMatch) -> None:
    record["duplicate_type"] = match.match_type
    record["duplicate_similarity"] = match.similarity
    record["duplicate_of"] = match.original_path


def note_unread(stats: dict[str, Any], registry: DuplicateRegistry | None) -> None:
    """A comparison that missed a file may have placed another copy of it."""
    if registry is not None and registry.unread:
        stats["partial"] = True
        stats["issues"] += registry.unread.values()


#: Outcomes after which the kept file is safely somewhere a person can find it.
_KEEPER_IS_SAFE = frozenset(
    {
        "success",
        "already_in_destination",
        "junk",
        "unknown_date",
        "future_date",
        "duplicate",
    }
)


def is_as_reviewed(
    execution: OperationExecution | None, source: Path, content_sha256: str | None = None
) -> bool:
    """Whether the bytes of a file are still the ones Review decided about.

    Size and date cannot show it: some editors put the old date back.
    """
    reviewed = execution.reviewed_file(source) if execution is not None else None
    if reviewed is None:
        return True
    try:
        if matches_review(reviewed, source_fingerprint(source), content_sha256):
            return True
        # Only the change time may differ, and that alone says little.
        return (
            content_sha256 is None
            and reviewed.content_sha256 is not None
            and stream_sha256(source)[0] == reviewed.content_sha256
        )
    except OSError:
        return False


def require_reviewed_content(
    execution: OperationExecution | None,
    source: Path,
    content_sha256: str | None,
    companions: Sequence[Path] = (),
) -> None:
    """Refuse a file that changed since Review, together with what travels with it.

    A photo that is unique by now would otherwise be set aside as a copy. And a
    unit whose edits changed would be split: the photo gone, its edits refused.
    """
    for path in (source, *companions):
        if not is_as_reviewed(execution, path, content_sha256 if path is source else None):
            raise PlanAuthorizationError(
                "A planned source changed after preview; generate preview again.",
                reason="source_changed",
                source_path=str(path),
            )


def require_compared_version(source: Path, match: DuplicateMatch) -> None:
    """Refuse a match that was measured on an earlier version of the file."""
    if match.source_version != current_version(source):
        raise PlanAuthorizationError(
            "A planned source changed after preview; generate preview again.",
            reason="source_changed",
            source_path=str(source),
        )


def require_keeper(
    source: Path,
    keeper: Path,
    outcome: str | None,
    *,
    exact: bool,
    execution: OperationExecution | None = None,
) -> None:
    """Set a copy aside only while the file it is a copy of is really kept."""
    if outcome is None:
        # Not part of this run, for example a file of the library itself.
        safe = same_content(source, keeper) if exact else keeper.is_file()
    elif outcome == "kept_in_place":
        safe = is_as_reviewed(execution, keeper)
    else:
        safe = outcome in _KEEPER_IS_SAFE
    if not safe:
        raise keeper_unavailable(source, keeper)


def keeper_unavailable(source: Path, keeper: Path) -> PlanAuthorizationError:
    return PlanAuthorizationError(
        "The file chosen to be kept could not be confirmed, so this one stays where it is.",
        reason="keeper_unavailable",
        source_path=str(source),
        keeper_path=str(keeper),
    )


def require_settled_copy(source: Path, settled: Path) -> None:
    """Confirm that the copy an earlier run set aside is still this file."""
    if not same_content(source, settled):
        raise PlanAuthorizationError(
            "The copy set aside earlier changed after preview; generate preview again.",
            reason="destination_changed",
            source_path=str(source),
            destination_path=str(settled),
        )


#: The counter each outcome of a file adds to; anything else is a failure.
_OUTCOME_COUNTERS = {
    "success": "sorted",
    "kept_in_place": "kept_in_place",
    "duplicate": "duplicates",
    "future_date": "future_dates",
    "unknown_date": "unknown_dates",
    "corrupted": "corrupted",
    "junk": "junk",
    "already_in_destination": "already_in_destination",
}


def count_outcome(stats: dict[str, Any], unit_records: Sequence[Mapping[str, Any]]) -> None:
    """Add one processed unit to the run's totals."""
    record = unit_records[0]
    status = record["status"]
    stats[_OUTCOME_COUNTERS.get(status, "failed")] += 1
    if status == "success":
        stats["sorted_with_note"] += record["error_message"] is not None
    if status == "already_in_destination":
        stats["already_in_reference"] += record["covered_by"] == "reference"
    stats["uncovered_companions"] += sum(
        item["status"] == "companion_left_in_place"
        or (item["status"] == "incomplete_unit" and Path(item["source_path"]).exists())
        for item in unit_records[1:]
    )
    if any(item["status"] == "incomplete_unit" for item in unit_records):
        stats["incomplete_units"] += 1


def merge_tags(tags: list[str]) -> list[str]:
    """De-duplicate normalized tags while preserving first spelling and order."""
    merged: list[str] = []
    seen: set[str] = set()
    for tag in tags:
        key = normalized_key(tag)
        if key and key not in seen:
            seen.add(key)
            merged.append(tag)
    return merged


def path_digest(path: Path) -> str:
    """Short stable identifier for a path, for action ids that have no manifest."""
    return hashlib.sha256(str(path).encode("utf-8")).hexdigest()[:16]


class SortingSupportMixin:
    """Placement, quarantine, destination-planning, and persistence support."""

    _fs: FileSystemService
    #: Needed by `_refuse_protected_without_execution`: without an
    #: `OperationExecution` the protected-root set has to come from the same
    #: configuration `run()` reads it from.
    _config_service: ConfigService
    _metadata: MetadataService
    _extraction: DateExtractionService
    _db: DatabaseManager | None
    _collisions_planned: int

    def _new_companion_record(
        self,
        path: Path,
        role: CompanionRole | None,
        unit: MediaUnit,
        operation_id: str,
        config: Config,
        source_root: Path,
    ) -> dict[str, Any]:
        extracted_date: str | None = None
        with contextlib.suppress(Exception):
            detail = self._extraction.extract_detailed(path, check_suspicious=False)
            if detail.extracted_date is not None:
                extracted_date = str(detail.extracted_date)
        return {
            "id": str(uuid.uuid4()),
            "operation_id": operation_id,
            "source_path": str(path),
            "dest_path": None,
            "extracted_date": extracted_date,
            "metadata_source": "report_only",
            "action": "copy" if config.copy_instead_of_move else "move",
            "status": "failed",
            "error_message": None,
            "file_size": self._safe_stat(path),
            "file_type": path.suffix.lower(),
            "tags": [],
            "category": None,
            "camera_model": None,
            "duplicate_type": None,
            "duplicate_similarity": None,
            "duplicate_of": None,
            "suspicious": False,
            "unit_id": unit.unit_id,
            "companion_role": role,
            "unit_primary_path": str(unit.primary),
            "content_sha256": None,
            "commit_method": None,
            "source_safety": "source_retained",
            "preservation_warnings": [],
            "source_root": str(source_root),
            "would_be_destination": None,
        }

    def _unresolved_unit_records(
        self,
        unit: MediaUnit,
        operation_id: str,
        config: Config,
        source_root: Path,
    ) -> list[dict[str, Any]]:
        """Kept-in-place records for a unit whose duplicate check never finished (MS-01)."""
        members: list[tuple[Path, CompanionRole | None]] = [(unit.primary, None)]
        members.extend((companion.path, companion.companion_role) for companion in unit.companions)
        records = [
            self._new_companion_record(path, role, unit, operation_id, config, source_root)
            for path, role in members
        ]
        for record in records:
            record.update(
                status="kept_in_place",
                metadata_source=None,
                kept_reason="duplicate_check_unresolved",
            )
        return records

    def _place_companions(
        self,
        primary: Mapping[str, Any],
        unit: MediaUnit,
        *,
        source_root: Path,
        dest_root: Path,
        config: Config,
        dry_run: bool,
        operation_id: str,
        cancel_signal: Any,
        execution: OperationExecution | None,
    ) -> list[dict[str, Any]]:
        """Place companions beside their processed primary, or say why not."""
        records: list[dict[str, Any]] = []
        if not unit.companions:
            return records

        primary_destination = primary.get("dest_path")
        can_place = primary["status"] not in {"failed", "cancelled", "corrupted"} and bool(
            primary_destination
        )
        coverage: dict[Path, CompanionCoverage] = {}
        if primary["status"] == "already_in_destination":
            would_be = primary["would_be_destination"]
            coverage = companion_coverage(
                unit.primary,
                [member.path for member in unit.companions],
                Path(str(primary["duplicate_of"])),
                run=operation_id,
                would_be=Path(str(would_be)) if would_be else None,
                source_root=source_root,
                destination_root=dest_root,
            )
        for member in unit.companions:
            companion = self._new_companion_record(
                member.path,
                member.companion_role,
                unit,
                operation_id,
                config,
                source_root,
            )
            records.append(companion)
            if primary["status"] in {"already_in_destination", "kept_in_place"}:
                covered = coverage.get(member.path)
                companion["status"] = "kept_in_place"
                if covered is not None and covered.state != "covered":
                    companion.update(
                        status="companion_left_in_place", error_message=covered.explanation
                    )
                continue
            if config.companion_handling == "leave_in_place":
                companion.update(
                    status="companion_left_in_place",
                    error_message="Companion intentionally left in source.",
                )
                continue
            if not can_place or cancel_signal.is_set():
                companion.update(
                    status="incomplete_unit",
                    error_message=(
                        "The primary or an earlier unit member did not commit."
                        if not can_place
                        else "Operation interrupted after the unit primary committed."
                    ),
                )
                can_place = False
                continue

            destination = companion_destination(
                Path(str(primary_destination)), member.path, unit.primary
            )
            reviewed = execution.reviewed_file(member.path) if execution is not None else None
            companion["would_be_destination"] = (
                reviewed.reviewed_destination_path
                if isinstance(reviewed, FrozenSortAction)
                else str(destination)
            )
            if dry_run:
                companion.update(status="success", dest_path=str(destination))
                continue
            try:
                placement = self._place(
                    member.path,
                    destination,
                    kind="copy" if config.copy_instead_of_move else "move",
                    config=config,
                    execution=execution,
                    source_root=source_root,
                    unit_id=unit.unit_id,
                    companion_role=member.companion_role,
                    unit_primary_path=str(unit.primary),
                )
                companion.update(
                    status="success",
                    dest_path=str(destination),
                    content_sha256=result_sha256(placement),
                    commit_method=placement.commit_method,
                    source_safety=placement.source_safety,
                    preservation_warnings=list(placement.warnings),
                )
            except Exception as exc:
                logger.error(
                    "Companion placement failed",
                    unit_id=unit.unit_id,
                    path=str(member.path),
                    error=str(exc),
                )
                companion.update(status="incomplete_unit", error_message=str(exc))
                if execution is not None:
                    execution.record_failure(
                        action_id=f"unit_{unit.unit_id}",
                        source_path=member.path,
                        code="incomplete_unit",
                        diagnostic_code=type(exc).__name__,
                    )
                can_place = False
                continue
        return records

    @staticmethod
    def _count_unprocessed(
        unprocessed: Sequence[Mapping[str, Any]],
        processed: Sequence[Mapping[str, Any]],
        stats: dict[str, Any],
    ) -> None:
        """Add unprocessed records to the totals."""

        def incomplete(records: Sequence[Mapping[str, Any]]) -> set[tuple[Any, Any]]:
            return {
                (record["source_root"], record["unit_id"])
                for record in records
                if record["status"] == "incomplete_unit"
            }

        stats["failed"] += sum(record["status"] == "failed" for record in unprocessed)
        stats["incomplete_units"] += len(incomplete(unprocessed) - incomplete(processed))
        stats["uncovered_companions"] += sum(
            record["companion_role"] is not None and record["source_safety"] == "source_retained"
            for record in unprocessed
        )
        followers = sum(record["companion_role"] is not None for record in unprocessed)
        stats["companion_files"] += followers
        stats["media_units"] += len(unprocessed) - followers
        stats["not_processed"] = len(unprocessed)
        # They were part of the reviewed run although the scan never saw them.
        stats["total"] += len(unprocessed)

    def _unprocessed_plan_records(
        self,
        remaining: Iterable[FrozenSortAction],
        records: Iterable[Mapping[str, Any]],
        issues: Iterable[TraversalIssue],
        operation_id: str,
        execution: OperationExecution,
    ) -> list[dict[str, Any]]:
        """Report every reviewed action this run neither did nor explained.

        The run works on what it finds now. A file that went away after preview
        is never enumerated, so without this the plan promised a placement that
        silently did not happen while the run called itself complete.
        """
        # Another spelling of the same name counts, unless the plan knows that
        # spelling as a file of its own: on a case-sensitive disk it is one.
        guard = execution.plan_guard
        planned = {action.source_path for action in guard.plan.actions} if guard else set()
        exact = {str(record["source_path"]) for record in records}
        respelled = {path_identity_key(path) for path in exact - planned}
        unread = [Path(issue.path) for issue in issues]
        unprocessed: list[dict[str, Any]] = []
        for action in remaining:
            source = Path(action.source_path)
            if action.source_path in exact or path_identity_key(action.source_path) in respelled:
                continue
            if any(source == path or path in source.parents for path in unread):
                reason = "source_unreadable"
                message = "The folder of this file could not be read; it was not transferred."
            elif not os.path.lexists(source):
                reason = "source_missing"
                message = "The file is no longer where preview found it; it was not transferred."
            else:
                reason = "source_not_enumerated"
                message = "The file no longer matches this run's selection; it was not transferred."
            safety: SourceSafetyState = (
                "source_retained" if reason == "source_not_enumerated" else "ambiguous"
            )
            logger.error("Planned file was not processed", path=str(source), reason=reason)
            execution.record_failure(
                action_id=f"unprocessed_{action.identity[:16]}",
                source_path=source,
                code="failed",
                diagnostic_code=reason,
                source_safety=safety,
            )
            unprocessed.append(
                {
                    "id": str(uuid.uuid4()),
                    "operation_id": operation_id,
                    "source_path": action.source_path,
                    "dest_path": None,
                    "extracted_date": action.resolved_date,
                    "metadata_source": None,
                    "action": "copy" if action.source_effect == "retained" else "move",
                    "status": "failed" if action.companion_role is None else "incomplete_unit",
                    "error_message": message,
                    "file_size": action.expected_size_bytes,
                    "file_type": source.suffix.lower(),
                    "unit_id": action.unit_id,
                    "companion_role": action.companion_role,
                    "source_root": action.source_root,
                    "source_safety": safety,
                    "would_be_destination": action.reviewed_destination_path,
                }
            )
        return unprocessed

    def _refuse_protected_without_execution(self, source: Path, destination: Path) -> None:
        """C-14: never touch a reference root on the unguarded path.

        `_place` and `_quarantine_transfer` fall back to `safe_move`/`safe_copy`
        when there is no `OperationExecution`. That skips all three guarantees
        `execution.place` provides — `_assert_not_protected`, the frozen-plan
        guard, and the action journal — so a comparison-only reference root
        could be written to by a path that recorded nothing.

        Reference roots exist so a user can deduplicate *against* a library they
        do not want reorganized, and that promise cannot depend on which code
        path happened to run. The protected set normally lives on the execution;
        without one it is derived from the same configuration `run()` derives
        it from.

        In production this branch is unreachable — `run()` builds an execution
        for every non-dry run, and these transfers only happen when `dry_run` is
        False — so this guards the seam rather than a live path.
        """
        references = getattr(self._config_service.get().library_profile, "references", ())
        protected = tuple(
            Path(str(reference.path)).expanduser().resolve(strict=False)
            for reference in references or ()
        )
        if not protected:
            return
        for role, candidate in (("source", source), ("destination", destination)):
            resolved = candidate.expanduser().resolve(strict=False)
            for root in protected:
                if resolved == root or root in resolved.parents:
                    raise MutationPolicyError(
                        "Reference folders are compared against, never changed.",
                        reason="reference_root_is_immutable",
                        role=role,
                        path=str(candidate),
                        reference_root=str(root),
                        source_safety="source_retained",
                    )

    def _place(
        self,
        source: Path,
        destination: Path,
        *,
        kind: MutationActionKind,
        config: Config,
        execution: OperationExecution | None,
        source_root: Path,
        known_sha256: str | None = None,
        unit_id: str | None = None,
        companion_role: CompanionRole | None = None,
        unit_primary_path: str | None = None,
        provenance: OutcomeProvenance | None = None,
        move: bool | None = None,
    ) -> TransferResult:
        """Place media through the authorized, journalled, verified executor."""
        if move is None:
            move = not config.copy_instead_of_move
        if execution is None:
            self._refuse_protected_without_execution(source, destination)
            return (
                self._fs.safe_move(source, destination)
                if move
                else self._fs.safe_copy(source, destination)
            )
        return execution.place(
            source,
            destination,
            kind=kind,
            move=move,
            root_id=root_identifier(source_root),
            relative_path=_relative_to(source, source_root),
            known_sha256=known_sha256,
            unit_id=unit_id,
            companion_role=companion_role,
            unit_primary_path=unit_primary_path,
            provenance=provenance,
        )

    def _correct_date(self, dest: Path, recovered: date, source: str) -> str | None:
        """Replace an implausible embedded date; return why it could not be done.

        Only an implausible one: a plausible date also holds the time of day,
        which the recovered date does not know and would replace by midnight.
        """
        if source in ("exif", "video_metadata"):
            return None
        midnight = datetime(recovered.year, recovered.month, recovered.day)
        if self._metadata.set_creation_date(dest, midnight):
            return None
        return DATE_NOT_CORRECTED

    def _write_derived_tags(
        self,
        dest: Path,
        tags: list[str],
        *,
        config: Config,
        preservation: PreservationProfile,
        authorization: MutationAuthorization,
        preserve_tag_sidecar: bool = False,
    ) -> str:
        """Record derived tags without touching media bytes by default."""
        if not tags:
            return ""
        if preserve_tag_sidecar:
            # The original XMP is still queued for verified transfer. Generated
            # predictions must not occupy its reviewed destination first.
            return "report"
        if config.ai_tagging_enabled and config.embed_tags_in_files:
            authorization.require("embedded_metadata")
            try:
                return self._metadata.write_keywords(dest, tags)
            except Exception as exc:
                logger.warning("Tag embedding failed", path=str(dest), error=str(exc))
                return ""
        if preservation.derived_metadata == "sidecar_and_report":
            try:
                return "sidecar" if self._metadata.write_sidecar(dest, tags) else "report"
            except Exception as exc:
                logger.warning("Sidecar write failed", path=str(dest), error=str(exc))
                return "report"
        return "report"

    def _build_dest(
        self,
        file_path: Path,
        extracted_date: date,
        source_root: Path,
        dest_root: Path,
        config: Config,
        category: str | None = None,
        camera: str = "",
    ) -> Path:
        """Compatibility helper for the pre-planner destination calculation."""
        dest_dir = build_dest_dir(
            file_path, extracted_date, source_root, dest_root, config, category, camera
        )
        return self._fs.find_available_filename(dest_dir / file_path.name)

    def _predict_keeper_destination(
        self,
        keeper: Path,
        source_root: Path,
        dest_root: Path,
        config: Config,
        rules: RuleEngineService | None,
        classifier: CategoryClassifierService | None,
    ) -> Path:
        """Predict a keeper path when no reviewed frozen plan supplied one."""
        if classify_junk(keeper, config) is not None:
            return quarantine_dir(dest_root, "junk", keeper, source_root) / keeper.name
        try:
            extraction = self._extraction.extract_detailed(
                keeper, check_suspicious=config.exif_sanity_check_enabled
            )
        except Exception:
            return quarantine_dir(dest_root, "failed", keeper, source_root) / keeper.name
        if extraction.extracted_date is None:
            return quarantine_dir(dest_root, "unknown", keeper, source_root) / keeper.name
        if DateExtractionService.is_future_date(extraction.extracted_date):
            return quarantine_dir(dest_root, "future", keeper, source_root) / keeper.name

        route_suffix: str | None = None
        if rules is not None:
            with contextlib.suppress(Exception):
                route_suffix = rules.evaluate_all(keeper).route
        category: str | None = None
        if config.categorize_enabled and classifier is not None:
            category = classifier.classify_file(keeper).category
        camera = ""
        if config.camera_subfolder_enabled:
            camera = sanitize_path_segment(self._extraction.extract_camera_model(keeper) or "")
        folder = build_dest_dir(
            keeper,
            extraction.extracted_date,
            source_root,
            dest_root,
            config,
            category,
            camera,
            route_suffix,
        )
        return folder / predicted_filename(keeper, extraction.extracted_date, config)

    def _plan_dest(
        self,
        file_path: Path,
        extracted_date: date,
        source_root: Path,
        dest_root: Path,
        config: Config,
        category: str | None = None,
        camera: str = "",
        route_suffix: str | None = None,
        reserved_destinations: set[str] | None = None,
        companions: Sequence[Path] = (),
    ) -> tuple[Path, Path]:
        """Compute a collision-free destination path without mutating storage."""
        dest_dir = build_dest_dir(
            file_path,
            extracted_date,
            source_root,
            dest_root,
            config,
            category,
            camera,
            route_suffix,
        )
        wanted = dest_dir / predicted_filename(file_path, extracted_date, config)
        wanted = destination_beside(wanted, file_path, companions)
        if reserved_destinations is not None:
            final = reserve_destination(
                wanted, reserved_destinations, source=file_path, companions=companions
            )
        else:
            final = self._fs.find_available_filename(wanted)
        self._collisions_planned += int(final != wanted)
        # The pre-conversion name, which is where the transfer actually writes.
        # It carries the *source's* extension so a conversion still has its
        # input format, but normalised the same way the final name is: without
        # that, a renamed `.HEIC` landed as `.HEIC` and was corrected by a
        # case-only rename afterwards — which a case-insensitive filesystem
        # answers by inventing a `_001` suffix.
        initial = final.with_suffix(normalized_suffix(file_path.suffix, config))
        return initial, final

    def _apply_rename(self, path: Path, extracted_date: date, config: Config) -> Path:
        """Compatibility helper using the shared single-pass rename tokens."""
        file_type = "VID" if is_video(path) else "IMG"
        new_stem = rename_stem(config.rename_pattern, extracted_date, path.stem, file_type)
        new_name = new_stem + normalized_suffix(path.suffix, config)
        new_path = self._fs.find_available_filename(path.parent / new_name)
        path.rename(new_path)
        return new_path

    def _recognise_set_aside(
        self,
        record: dict[str, Any],
        file_path: Path,
        reason: str,
        dest_root: Path,
        source_root: Path,
        config: Config,
        reviewed: Path | None,
        planned_destinations: dict[str, Path] | None,
    ) -> bool:
        """Whether an earlier run already put this file in its review folder."""
        if reviewed is not None:
            return False
        proposed = quarantine_dir(dest_root, reason, file_path, source_root) / file_path.name
        if not self._already_placed(record, file_path, proposed, config, planned_destinations):
            return False
        record["would_be_destination"] = str(proposed)
        return True

    @staticmethod
    def _already_placed(
        record: dict[str, Any],
        file_path: Path,
        proposed: Path,
        config: Config,
        planned_destinations: dict[str, Path] | None,
    ) -> bool:
        """Settle ``record`` when identical content is already at ``proposed``."""
        if not (config.remove_duplicates and config.duplicate_exact_enabled):
            return False
        found = existing_placement(file_path, proposed)
        if found is None:
            return False
        if planned_destinations is not None:
            # Copies of this file are set aside behind the name it really has.
            planned_destinations[str(file_path)] = found
        record.update(
            status="already_in_destination",
            dest_path=None,
            duplicate_type="exact",
            duplicate_similarity=None,
            duplicate_of=str(found),
            error_message=None,
        )
        return True

    def _quarantine_auto(
        self,
        file_path: Path,
        reason: str,
        dest_root: Path,
        dry_run: bool,
        config: Config,
        source_root: Path,
        execution: OperationExecution | None = None,
        *,
        planned_destination: Path | None = None,
        unit_id: str | None = None,
    ) -> Path:
        """Quarantine by copy or move according to the reviewed run mode."""
        if config.copy_instead_of_move:
            return self._quarantine_copy(
                file_path,
                reason,
                dest_root,
                dry_run,
                source_root,
                execution,
                planned_destination=planned_destination,
                unit_id=unit_id,
            )
        return self._quarantine(
            file_path,
            reason,
            dest_root,
            dry_run,
            source_root,
            execution,
            planned_destination=planned_destination,
            unit_id=unit_id,
        )

    def _quarantine(
        self,
        file_path: Path,
        reason: str,
        dest_root: Path,
        dry_run: bool,
        source_root: Path,
        execution: OperationExecution | None = None,
        *,
        planned_destination: Path | None = None,
        unit_id: str | None = None,
    ) -> Path:
        """Quarantine by moving while retaining source-relative subfolders."""
        folder = quarantine_dir(dest_root, reason, file_path, source_root)
        dest = planned_destination or self._fs.find_available_filename(folder / file_path.name)
        if not dry_run:
            self._quarantine_transfer(
                file_path,
                dest,
                source_root,
                execution,
                move=True,
                unit_id=unit_id,
            )
        return dest

    def _quarantine_copy(
        self,
        file_path: Path,
        reason: str,
        dest_root: Path,
        dry_run: bool,
        source_root: Path,
        execution: OperationExecution | None = None,
        *,
        planned_destination: Path | None = None,
        unit_id: str | None = None,
    ) -> Path:
        """Quarantine by copying so the source remains untouched."""
        folder = quarantine_dir(dest_root, reason, file_path, source_root)
        dest = planned_destination or self._fs.find_available_filename(folder / file_path.name)
        if not dry_run:
            self._quarantine_transfer(
                file_path,
                dest,
                source_root,
                execution,
                move=False,
                unit_id=unit_id,
            )
        return dest

    def _quarantine_transfer(
        self,
        source: Path,
        destination: Path,
        source_root: Path,
        execution: OperationExecution | None,
        *,
        move: bool,
        provenance: OutcomeProvenance | None = None,
        unit_id: str | None = None,
    ) -> None:
        """Quarantine through the same verified executor as normal placement."""
        if execution is None:
            self._refuse_protected_without_execution(source, destination)
            if move:
                self._fs.safe_move(source, destination)
            else:
                self._fs.safe_copy(source, destination)
            return
        execution.place(
            source,
            destination,
            kind="quarantine",
            move=move,
            root_id=root_identifier(source_root),
            relative_path=_relative_to(source, source_root),
            unit_id=unit_id,
            provenance=provenance,
        )
        execution.outcomes[-1] = execution.outcomes[-1].model_copy(update={"code": "quarantined"})

    @staticmethod
    def _safe_stat(path: Path) -> int | None:
        """The file's size, or `None` when it could not be read (I-10).

        Returning `0` here made an unreadable file indistinguishable from a
        genuinely empty one. Every caller builds a record for an unmatched,
        failed or corrupted file — precisely where a file that cannot be
        stat'd is most likely — so the conflation understated the bytes at
        stake without ever saying it had guessed.
        """
        try:
            return path.stat().st_size
        except OSError:
            return None

    @staticmethod
    def _unknown_size_count(records: Iterable[Mapping[str, Any]]) -> int:
        """How many reported files have a size nobody could read.

        Derived from the records themselves rather than tallied at each call
        site, so the count cannot drift from the rows it describes.
        """
        return sum(1 for record in records if record.get("file_size") is None)

    def _persist_operation(
        self,
        operation_id: str,
        config: Config,
        stats: dict[str, Any],
        duration: int,
        file_records: list[dict[str, Any]],
        started_at: datetime,
    ) -> None:
        """Persist a completed operation to SQLite from a worker thread."""
        if self._db is None:
            return
        try:
            config_hash = hashlib.sha256(
                json.dumps(config.to_dict(), sort_keys=True, default=str).encode()
            ).hexdigest()[:16]

            finished_at = datetime.now(timezone.utc)
            profile_roots = config.library_profile.roots if config.library_profile else []
            source_roots = [
                {
                    "root_id": root.root_id,
                    "role": root.role,
                    "path": root.path,
                    # The matches of this run name the folder a link leads to.
                    "resolved_path": str(Path(root.path).resolve()),
                    "display_name": root.display_name,
                }
                for root in profile_roots
                if root.role != "destination"
            ]
            if not source_roots and config.source_directory:
                source_roots.append(
                    {
                        "root_id": "legacy-input",
                        "role": "input",
                        "path": config.source_directory,
                        "display_name": None,
                    }
                )

            with self._db._connect() as conn:
                conn.execute(
                    """
                    INSERT INTO operations
                        (id, execution_date, source_path, dest_path, total_files,
                         files_sorted, files_failed, files_skipped, duplicates_found,
                         future_dates, unknown_dates, corrupted_files,
                         junk_files, already_in_destination, companion_files,
                         incomplete_units, excluded_roots, outcome, run_mode, transfer_mode,
                         source_roots,
                         started_at, finished_at, remaining_files, unmatched_companions,
                         duration_seconds, config_hash)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                            ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        operation_id,
                        finished_at.isoformat(),
                        config.source_directory,
                        config.target_directory,
                        stats["total"],
                        stats["sorted"],
                        stats["failed"],
                        stats["skipped"],
                        stats["duplicates"],
                        stats["future_dates"],
                        stats["unknown_dates"],
                        stats["corrupted"],
                        stats["junk"],
                        stats["already_in_destination"],
                        stats["companion_files"],
                        stats["incomplete_units"],
                        json.dumps(stats.get("excluded_roots", []), ensure_ascii=False),
                        stats.get("outcome", "unknown"),
                        stats.get("run_mode", "unknown"),
                        "copy" if config.copy_instead_of_move else "move",
                        json.dumps(source_roots, ensure_ascii=False),
                        started_at.isoformat(),
                        finished_at.isoformat(),
                        stats.get("remaining", 0),
                        stats.get("unmatched_companions", 0),
                        duration,
                        config_hash,
                    ),
                )
                conn.executemany(
                    """
                    INSERT INTO file_operations
                        (id, operation_id, source_path, dest_path, extracted_date,
                         metadata_source, action, status, error_message, file_size, file_type,
                         tags, category, camera_model, duplicate_type, duplicate_similarity,
                         duplicate_of, suspicious, unit_id, companion_role, unit_primary_path,
                         source_root, would_be_destination)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    [
                        (
                            record["id"],
                            record["operation_id"],
                            record["source_path"],
                            record["dest_path"],
                            record["extracted_date"],
                            record["metadata_source"],
                            record["action"],
                            record["status"],
                            record["error_message"],
                            record["file_size"],
                            record["file_type"],
                            _tags_to_json(record.get("tags", [])),
                            record.get("category"),
                            record.get("camera_model"),
                            record.get("duplicate_type"),
                            record.get("duplicate_similarity"),
                            record.get("duplicate_of"),
                            1 if record.get("suspicious") else 0,
                            record.get("unit_id"),
                            record.get("companion_role"),
                            record.get("unit_primary_path"),
                            record.get("source_root"),
                            record.get("would_be_destination"),
                        )
                        for record in file_records
                    ],
                )
            logger.info("Operation persisted to DB", operation_id=operation_id)
        except Exception as exc:
            logger.error("Failed to persist operation", operation_id=operation_id, error=str(exc))
