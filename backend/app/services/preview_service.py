"""Preview service — dry-run scan showing predicted sort output."""

from __future__ import annotations

import asyncio
import contextlib
import json
import shutil
import sqlite3
import tempfile
import time
from collections.abc import Iterable, Sequence
from dataclasses import replace
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any
from uuid import uuid4

from app.core.config import Config
from app.core.config_fingerprint import config_fingerprint
from app.core.destination_paths import contextualize_copy
from app.core.exceptions import ConfigError
from app.core.integrity_policy import authorize_config_mutations
from app.core.library_validation import validate_configured_library
from app.core.logging_config import get_logger
from app.core.paths import resolve_app_paths
from app.core.plan_store import InvalidPlanStoreError, PlanStore, StoredPlan, store_for_state_root
from app.core.root_guard import configured_roots
from app.core.run_scope import apply_run_scope
from app.core.sort_plan import (
    PLANNED_QUARANTINE_STATUSES,
    FrozenSortPlan,
    build_frozen_sort_plan,
    reviewed_identity,
)
from app.services.ai.ai_tagging_service import AITaggingService
from app.services.ai.category_classifier_service import CategoryClassifierService, CategoryResult
from app.services.ai.video_sampling import InferenceCancelled, StopCheck, stop_check
from app.services.catalog_indexing import index_library_roots
from app.services.companion_coverage import (
    CompanionCoverage,
    companion_coverage,
    existing_placement,
)
from app.services.dedup_index import (
    comparison_registry,
    covered_by,
)
from app.services.destination import (
    build_dest_dir,
    companion_destination,
    copy_destination,
    destination_beside,
    normalized_suffix,
    predicted_filename,
    quarantine_dir,
    reserve_destination,
)
from app.services.duplicate_service import (
    DuplicateCheckCancelled,
    DuplicateMatch,
    DuplicateRegistry,
    DuplicateService,
    quality_processing_order,
)
from app.services.extraction_service import DateExtractionService
from app.services.filesystem_service import FileSystemService
from app.services.junk_filter import classify_junk
from app.services.rule_engine_service import RuleEngineService
from app.utils.media_utils import is_image, is_video
from app.utils.path_utils import sanitize_path_segment

if TYPE_CHECKING:
    from app.background_tasks.task_manager import Task

logger = get_logger(__name__)

#: Statuses that are relocated into a review folder rather than left in place.
#: In `deduplicate_only` these are the only files that move at all.
#:
#: The planned set is read from `sort_plan`, never restated, plus the two
#: statuses the sort only discovers while running. `suspicious_date` is
#: deliberately excluded: in `deduplicate_only` a file with no usable date is
#: not a duplicate, so it stays exactly where it was found.
_QUARANTINE_STATUSES = (PLANNED_QUARANTINE_STATUSES | {"corrupted", "failed"}) - {"suspicious_date"}

#: Everything placed in a review folder, which the comparison index leaves out.
_SET_ASIDE_STATUSES = PLANNED_QUARANTINE_STATUSES | {"corrupted", "failed"}


class PreviewOutcomeStore:
    """Disk-backed inspector records; reads are bounded by the API request cap."""

    def __init__(self, path: Path) -> None:
        self.path = path
        with contextlib.closing(sqlite3.connect(path)) as connection, connection:
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS outcomes (
                    source TEXT PRIMARY KEY,
                    payload TEXT NOT NULL
                )
                """
            )

    def replace(self, items: Iterable[dict[str, Any]]) -> None:
        with contextlib.closing(sqlite3.connect(self.path)) as connection, connection:
            connection.execute("DELETE FROM outcomes")
            connection.executemany(
                "INSERT INTO outcomes (source, payload) VALUES (?, ?)",
                (
                    (
                        str(item["source"]),
                        json.dumps(_outcome_payload(item), separators=(",", ":")),
                    )
                    for item in items
                ),
            )

    def get(self, paths: list[str]) -> list[dict[str, Any]]:
        if not paths:
            return []
        unique = tuple(dict.fromkeys(paths[:500]))
        placeholders = ",".join("?" for _ in unique)
        with contextlib.closing(sqlite3.connect(self.path)) as connection:
            rows = connection.execute(
                f"SELECT source, payload FROM outcomes WHERE source IN ({placeholders})",
                unique,
            ).fetchall()
        by_source = {str(row[0]): json.loads(str(row[1])) for row in rows}
        return [by_source[path] for path in unique if path in by_source]


def _outcome_payload(item: dict[str, Any]) -> dict[str, Any]:
    provenance = item.get("provenance")
    date_record = provenance.get("date", {}) if isinstance(provenance, dict) else {}
    return {
        "source": str(item["source"]),
        "resolved_date": item.get("extracted_date"),
        "candidates": date_record.get("candidates", []),
        "provenance": provenance,
    }


def _catalog_generation_for(config: Config) -> int:
    """The catalog generation behind this preview, or 0 when there is no catalog.

    Zero is the honest answer for a library with no catalog, and it is also the
    value `/sorting/start` treats as "not recorded" — so a preview that could
    not name a generation never causes a start to be refused.
    """
    from app.services.catalog_location import live_catalog_generation

    try:
        return live_catalog_generation(SimpleNamespace(config=config))
    except Exception:  # pragma: no cover - a missing catalog is not a preview failure
        return 0


def _file_version(path: Path) -> str | None:
    """Tell two versions of a companion apart without reading it."""
    try:
        details = path.stat()
    except OSError:
        return None
    return f"{details.st_size} {details.st_mtime_ns} {details.st_ctime_ns}"


class PreviewService:
    def __init__(
        self,
        filesystem_service: FileSystemService,
        extraction_service: DateExtractionService,
        rule_engine_service: RuleEngineService | None,
        duplicate_service: DuplicateService | None = None,
        category_classifier_service: CategoryClassifierService | None = None,
        plan_store: PlanStore | None = None,
        ai_tagging_service: AITaggingService | None = None,
    ) -> None:
        self._fs = filesystem_service
        self._ai = ai_tagging_service
        self._extraction = extraction_service
        self._rules = rule_engine_service
        self._dups = duplicate_service
        self._classifier = category_classifier_service
        self._latest_config_fingerprint: str | None = None
        self._latest_excluded_root_ids: tuple[str, ...] = ()
        self._outcome_directory = Path(tempfile.mkdtemp(prefix="mediasort-preview-outcomes-"))
        self._outcomes = PreviewOutcomeStore(self._outcome_directory / "outcomes.sqlite3")
        # In-memory for the current process, *and* on disk. The dictionary was
        # the only home, so a backend restart discarded every reviewed plan
        # while the sort route still accepted a start without one.
        self._plans: dict[str, StoredPlan] = {}
        self._plan_store = plan_store or store_for_state_root(resolve_app_paths().data_dir)

    def latest_outcomes(self, paths: list[str]) -> tuple[str | None, list[dict[str, Any]]]:
        """Return provenance recorded by the last completed preview.

        Review surfaces consume this snapshot instead of recomputing decisions
        from today's configuration.
        """
        return self._latest_config_fingerprint, self._outcomes.get(paths)

    def close(self) -> None:
        """Release disk-backed preview state without waiting for garbage collection."""
        directory = getattr(self, "_outcome_directory", None)
        if directory is not None:
            shutil.rmtree(directory, ignore_errors=True)

    def __del__(self) -> None:
        with contextlib.suppress(Exception):
            self.close()

    def frozen_plan(self, plan_id: str) -> FrozenSortPlan | None:
        """The reviewed plan for *plan_id*, from memory or from disk.

        Raises rather than returning `None` when a plan exists but may not be
        executed — an expired or corrupt plan is a different answer from "no
        such plan", and collapsing them is how a user gets told to re-preview
        when the real problem was a forward-incompatible envelope.
        """
        remembered = self._plans.get(plan_id)
        if remembered is not None:
            remembered.require_current()
            return remembered.plan
        try:
            return self._plan_store.load(plan_id).plan
        except InvalidPlanStoreError:
            return None

    def stored_plan(self, plan_id: str) -> StoredPlan:
        """Return the durable plan and preserve its typed refusal on failure."""
        return self._plan_store.load(plan_id)

    def save_review_state(
        self,
        plan_id: str,
        state: dict[str, Any],
        *,
        expected_config_fingerprint: str,
    ) -> None:
        """Persist Review state in a sidecar bound to its durable authority."""
        self._plan_store.save_review_state(
            plan_id,
            state,
            expected_config_fingerprint=expected_config_fingerprint,
        )

    @property
    def latest_excluded_root_ids(self) -> tuple[str, ...]:
        """Root scope bound to the latest provenance snapshot."""
        return self._latest_excluded_root_ids

    async def run_preview(
        self,
        task: Task,
        config: Config,
        excluded_roots: Sequence[str] = (),
    ) -> dict[str, Any]:
        """Task-manager entry point: run the preview while reporting progress.

        Mirrors ``SortingService.run`` so the frontend can poll a real
        percentage instead of waiting on one opaque request.
        """
        return await self.preview(config, task=task, excluded_roots=excluded_roots)

    async def preview(
        self,
        config: Config,
        task: Task | None = None,
        excluded_roots: Sequence[str] = (),
    ) -> dict[str, Any]:
        """Return a dry-run prediction of what a sort run would produce.

        When a ``task`` is supplied, per-file progress (current/total/percentage
        + ETA) and a coarse ``phase`` are reported on it and cancellation is
        honored. The heavy per-file work (EXIF/probe + duplicate hashing) is
        dispatched off the event loop so progress polling stays responsive on
        large libraries. The setup work before the per-file loop (directory scan,
        quality ranking) reports its own phases so the bar never sits frozen at
        0%.
        """
        run = uuid4().hex
        scope = apply_run_scope(config, excluded_roots)
        saved_roots = await asyncio.to_thread(configured_roots, config)
        config = scope.config
        # Phase 1 — directory scan (no incremental count available, so the UI
        # shows an indeterminate "Scanning folder…" bar).
        logger.info("Preview started", source=str(config.source_directory))
        if task is not None:
            task.transition("validating")
        authorize_config_mutations(config)
        library = validate_configured_library(config)
        source_root = library.inputs[0].canonical_path
        if library.destination is None:  # guaranteed above; keeps the type contract explicit
            raise ConfigError("No destination folder is set. Choose one before previewing.")
        dest_root = library.destination.canonical_path
        if task is not None:
            task.transition("scanning_source")
        enumerated = await self._fs.traverse_roots(
            [(item.canonical_path, item.exclusions) for item in library.inputs],
            recursive=config.recursive_scan,
            max_depth=config.max_recursion_depth,
            exclude_patterns=config.exclude_patterns,
            min_file_size_kb=config.min_file_size_kb,
            max_file_size_mb=config.max_file_size_mb,
            cancel_token=task.cancel_token if task is not None else None,
            task=task,
            companion_handling=config.companion_handling,
            configured_roots=saved_roots,
        )
        traversal = enumerated.result
        root_of = enumerated.root_of
        files = traversal.files
        units = traversal.units
        primary_files = [unit.primary for unit in units]
        total = len(files)
        logger.info("Preview: scan complete", total=total)
        if task is not None:
            task.update_progress(0, total=total)

        issues = [issue.to_dict() for issue in traversal.issues]
        stats: dict[str, Any] = {
            "total": total,
            "eligible_media": total,
            "media_units": len(units),
            "companions": sum(len(unit.companions) for unit in units),
            "unmatched_companions": len(traversal.unmatched_companions),
            "companion_split_warnings": 0,
            "conversion_companion_warnings": 0,
            "excluded_files": traversal.excluded_files,
            "partial": traversal.partial,
            "issue_count": len(traversal.issues),
            "skipped_directories": len(traversal.skipped_directories),
            "will_sort": 0,
            "will_fail": 0,
            "will_quarantine_unknown": 0,
            "will_quarantine_future": 0,
            "will_skip_duplicate": 0,
            "will_quarantine_junk": 0,
            "will_skip_already_in_destination": 0,
            # The part of the line above that a reference covers.
            "will_skip_already_in_reference": 0,
            "duplicate_unknown": 0,
            # Sorted files that fell below the categorization confidence bar and
            # are predicted to land in _uncategorized/ (always present; 0 when the
            # feature is off).
            "uncategorized": 0,
            "review_only": 0,
        }

        # Per-preview in-memory duplicate registry (mirrors SortingService).
        registry = DuplicateRegistry()
        check_suspicious = config.exif_sanity_check_enabled
        start_time = time.monotonic()

        # Destination-aware dedup uses an ephemeral index so preview stays
        # read-only while still comparing every existing destination item.
        # It starts from the library's own index, so unchanged files are not read again.
        dest_registry: DuplicateRegistry | None = None
        reference_roots = [item.canonical_path for item in library.references]
        if (
            config.remove_duplicates
            and self._dups is not None
            and not (task is not None and task.cancel_token.is_set())
        ):
            dest_registry = await asyncio.to_thread(
                comparison_registry,
                config,
                library,
                self._dups,
                saved_roots,
                keep_index=False,
                cancel_event=task.cancel_event if task is not None else None,
                task=task,
            )

        if task is not None and task.cancel_token.is_set():
            return {
                "items": [],
                "stats": stats,
                "excluded_roots": list(scope.excluded_paths),
                "excluded_root_ids": list(scope.excluded_root_ids),
                "partial": traversal.partial,
                "issues": [issue.to_dict() for issue in traversal.issues],
            }

        # Phase 2 — quality ranking (only when perceptual de-dup is on). Process
        # best-quality-first within duplicate groups (same quality_key as
        # SortingService) so the kept "original" is predicted as the best copy;
        # items are placed back at their original index to preserve list order.
        # The pre-pass reads image headers per file, so it reports its own
        # "ranking" progress instead of leaving the bar at 0%.
        cancel_event = task.cancel_event if task is not None else None
        order = await asyncio.to_thread(
            quality_processing_order, primary_files, config, self._dups, cancel_event, task
        )
        slots: list[dict[str, Any] | None] = [None] * len(units)
        planned_items: dict[str, dict[str, Any]] = {}
        # Identity keys, not paths (C-06).
        reserved_destinations: set[str] = set()
        operation_rules = (
            self._rules.for_operation(config)
            if isinstance(self._rules, RuleEngineService)
            else self._rules
        )
        operation_classifier = (
            self._classifier.for_operation(config)
            if isinstance(self._classifier, CategoryClassifierService)
            else self._classifier
        )
        operation_ai = (
            self._ai.for_operation(config) if isinstance(self._ai, AITaggingService) else self._ai
        )

        if task is not None and task.cancel_token.is_set():
            return {
                "items": [],
                "stats": stats,
                "excluded_roots": list(scope.excluded_paths),
                "excluded_root_ids": list(scope.excluded_root_ids),
                "partial": traversal.partial,
                "issues": [issue.to_dict() for issue in traversal.issues],
            }

        # Phase 3 — per-file prediction. Reset the counter so the bar restarts
        # cleanly from 0 under the "previewing" label.
        if task is not None:
            task.transition("previewing", total=len(units))

        for rank, idx in enumerate(order):
            if task is not None and task.cancel_event.is_set():
                break

            # Offload the blocking per-file work so the event loop (and thus
            # progress polling) is never starved on big directories. A file
            # whose inference was cancelled has no decision and is left out.
            try:
                item = await asyncio.to_thread(
                    self._preview_file,
                    primary_files[idx],
                    root_of.get(primary_files[idx], source_root),
                    dest_root,
                    config,
                    registry,
                    check_suspicious,
                    dest_registry,
                    operation_rules,
                    operation_classifier,
                    True,
                    task.cancel_token if task is not None else None,
                    planned_items,
                    operation_ai,
                )
            except InferenceCancelled:
                break
            slots[idx] = item
            if (
                config.remove_duplicates
                and config.duplicate_exact_enabled
                and item.get("destination")
                and item["status"] in _SET_ASIDE_STATUSES
            ):
                found = await asyncio.to_thread(
                    existing_placement, units[idx].primary, Path(item["destination"])
                )
                if found is not None:
                    item.update(
                        status="already_in_destination",
                        destination=None,
                        quarantine_reason=None,
                        duplicate_type="exact",
                        duplicate_similarity=None,
                        duplicate_of=str(found),
                    )
                    if isinstance(item.get("provenance"), dict):
                        item["provenance"]["path"] = []
            following = (
                [member.path for member in units[idx].companions]
                if config.companion_handling == "keep_with_primary"
                else []
            )
            if following and item["would_be_destination"]:
                beside = destination_beside(
                    Path(item["would_be_destination"]), units[idx].primary, following
                )
                if str(beside) != item["would_be_destination"]:
                    planned = "would_be_provenance"
                    if item["status"] == "sort":
                        item["destination"] = str(beside)
                        planned = "provenance"
                    # Nothing is converted, so the explanation must not say so.
                    explained = item.get(planned) or {"path": []}
                    explained["path"] = [
                        step for step in explained["path"] if step["decision"] != "conversion"
                    ]
                    for step in explained["path"][-1:]:
                        step["segment"] = beside.name
                item["would_be_destination"] = str(beside)
            if item.get("destination"):
                proposed = Path(item["destination"])
                reserved = reserve_destination(
                    proposed,
                    reserved_destinations,
                    source=units[idx].primary,
                    companions=following,
                )
                item["destination"] = str(reserved)
                if reserved != proposed:
                    provenance = item.get("provenance")
                    if isinstance(provenance, dict):
                        path_segments = provenance.setdefault("path", [])
                        path_segments.append(
                            {
                                "segment": reserved.name,
                                "decision": "collision",
                                "detail": f"reserved after collision with {proposed.name}",
                            }
                        )
            planned_items[str(item["source"])] = item
            item["covered_by"] = None
            if item["status"] == "already_in_destination" and item.get("duplicate_of"):
                item["covered_by"] = covered_by(str(item["duplicate_of"]), reference_roots)
                stats["will_skip_already_in_reference"] += item["covered_by"] == "reference"
            unit = units[idx]
            unit_warnings: list[str] = []
            companions: list[dict[str, Any]] = []
            conversion_warning = (
                bool(unit.companions)
                and bool(item["would_be_destination"])
                and (
                    (config.convert_images and is_image(unit.primary))
                    or (config.convert_videos and is_video(unit.primary))
                )
                and Path(str(item["would_be_destination"])).suffix.casefold()
                != normalized_suffix(unit.primary.suffix, config).casefold()
            )
            if conversion_warning:
                unit_warnings.append(
                    "Companion contents are preserved; internal references are not rewritten "
                    "after conversion."
                )
                planned = Path(str(item["destination"] or unit.primary)).suffix.casefold()
                stats["conversion_companion_warnings"] += (
                    planned != normalized_suffix(unit.primary.suffix, config).casefold()
                )
            companion_identity: dict[Path, dict[str, Any]] = {}
            for member in unit.companions:
                with contextlib.suppress(OSError):
                    companion_identity[member.path] = await asyncio.to_thread(
                        reviewed_identity, member.path
                    )
            coverage: dict[Path, CompanionCoverage] = {}
            if item["status"] == "already_in_destination" and unit.companions:
                coverage = await asyncio.to_thread(
                    companion_coverage,
                    unit.primary,
                    [member.path for member in unit.companions],
                    Path(str(item["duplicate_of"])),
                    run=run,
                    would_be=(
                        Path(item["would_be_destination"]) if item["would_be_destination"] else None
                    ),
                    source_root=root_of.get(unit.primary, source_root),
                    destination_root=dest_root,
                )
            for member in unit.companions:
                destination: str | None = None
                status = "attached"
                warning: str | None = None
                # A unit is split only when its photo goes somewhere.
                if config.companion_handling == "leave_in_place" and item.get("destination"):
                    status = "left_in_place"
                    warning = "This companion will remain in the source and the unit will split."
                    stats["companion_split_warnings"] += 1
                elif item.get("destination"):
                    destination = str(
                        companion_destination(
                            Path(str(item["destination"])), member.path, unit.primary
                        )
                    )
                elif member.path in coverage:
                    covered = coverage[member.path]
                    warning = covered.explanation
                    if covered.state != "covered":
                        status = "left_in_place"
                        stats["companion_split_warnings"] += 1
                member_date: str | None = None
                with contextlib.suppress(Exception):
                    detail = self._extraction.extract_detailed(member.path, check_suspicious=False)
                    member_date = (
                        None if detail.extracted_date is None else str(detail.extracted_date)
                    )
                companions.append(
                    {
                        **companion_identity.get(member.path, {}),
                        "source": str(member.path),
                        "destination": destination,
                        "role": member.companion_role,
                        "file_version": _file_version(member.path),
                        "status": status,
                        "warning": warning,
                        "extracted_date": member_date,
                        "placement_date_source": str(unit.primary),
                    }
                )
            item.update(
                unit_id=unit.unit_id,
                unit_primary=True,
                companions=companions,
                unit_warnings=unit_warnings,
            )
            provenance = item.get("provenance")
            if isinstance(provenance, dict):
                provenance["unit"] = {
                    "unit_id": unit.unit_id,
                    "role": "primary",
                    "members": [str(member.path) for member in unit.members][:32],
                }
            self._bump_stats(stats, item["status"])
            if item.get("duplicate_evaluation") == "unknown":
                stats["duplicate_unknown"] += 1
            # A "sort" item with no category (and categorization enabled) is
            # routed to _uncategorized/ — count it for the summary.
            if (
                config.categorize_enabled
                and item["status"] == "sort"
                and item.get("category") is None
            ):
                stats["uncategorized"] += 1

            if task is not None:
                elapsed = time.monotonic() - start_time
                eta: float | None = None
                if elapsed > 0 and rank > 0:
                    rate = (rank + 1) / elapsed
                    eta = (len(units) - (rank + 1)) / rate
                task.update_progress(rank + 1, eta_seconds=eta)

        items: list[dict[str, Any]] = [it for it in slots if it is not None]
        if dest_registry is not None:
            issues += dest_registry.unread.values()
            stats.update(partial=bool(issues), issue_count=len(issues))

        # Fill the persistent index the duplicate workbench reads. The plan
        # already knows which files are copies of each other, but Review's
        # per-group evidence — sizes, dimensions, roles, confidence — comes
        # from the catalog, and nothing else populates it. Advisory: a failure
        # costs the richer view, never the plan.
        def report_indexing(examined: int, total: int) -> None:
            # The walk has finished counting by the time this runs, so the total
            # is known rather than estimated and the ETA can be honest (I-10).
            if task is not None:
                task.update_progress(examined, total=total)

        await asyncio.to_thread(
            index_library_roots,
            library,
            data_dir=resolve_app_paths().data_dir,
            recursive=config.recursive_scan,
            max_depth=config.max_recursion_depth,
            exclude_patterns=tuple(config.exclude_patterns or ()),
            cancel=(lambda: task.cancel_event.is_set()) if task is not None else None,
            on_progress=report_indexing if task is not None else None,
            workers=config.index_workers,
        )

        logger.info(
            "Preview complete",
            will_sort=stats["will_sort"],
            duplicates=stats["will_skip_duplicate"],
            quarantine_unknown=stats["will_quarantine_unknown"],
            quarantine_future=stats["will_quarantine_future"],
            uncategorized=stats["uncategorized"],
        )
        fingerprint = config_fingerprint(config)
        self._latest_config_fingerprint = fingerprint
        self._latest_excluded_root_ids = scope.excluded_root_ids
        self._outcomes.replace(items)
        # C-04: stamp the plan with the catalog generation it was computed
        # against, so `/sorting/start` can tell that the destination moved on.
        # Off the event loop: it reads the whole destination for its evidence.
        plan = await asyncio.to_thread(
            build_frozen_sort_plan,
            items,
            config,
            catalog_generation=_catalog_generation_for(config),
            is_cancelled=task.cancel_event.is_set if task is not None else None,
        )
        # Only the current reviewed plan remains executable in memory. A stale
        # identifier can therefore never silently select an older set of
        # consequences. The store keeps it across a restart, where the same rule
        # is enforced by the plan's own expiry rather than by this dictionary.
        result = {
            "config_fingerprint": fingerprint,
            "excluded_roots": list(scope.excluded_paths),
            "excluded_root_ids": list(scope.excluded_root_ids),
            "plan_id": plan.plan_id,
            "impact": plan.impact.model_dump(mode="json"),
            "items": items,
            "stats": stats,
            "partial": stats["partial"],
            "issues": issues,
            "skipped_directories": [item.to_dict() for item in traversal.skipped_directories],
            "unmatched_companions": [
                {
                    "source": str(item.path),
                    "role": item.companion_role,
                    "reason": item.reason,
                }
                for item in traversal.unmatched_companions
            ],
        }
        # The frozen actions authorise execution; this companion snapshot is
        # the exact evidence Review rendered. Keeping both in one atomic
        # envelope avoids storing a potentially large library in localStorage
        # and lets a backend restart restore the same reviewed screen.
        stored = self._plan_store.save(plan, preview_result=result)
        self._plans = {plan.plan_id: replace(stored, preview_result=None)}
        try:
            self._plan_store.purge_expired()
        except OSError as exc:
            logger.warning("Old plans could not be removed", error=str(exc))
        return result

    # ------------------------------------------------------------------ #
    # Per-file prediction                                                   #
    # ------------------------------------------------------------------ #

    @staticmethod
    def _bump_stats(stats: dict[str, Any], status: str) -> None:
        if status == "sort":
            stats["will_sort"] += 1
        elif status == "review_only":
            stats["review_only"] += 1
        elif status == "failed":
            stats["will_fail"] += 1
        elif status == "future_date":
            stats["will_quarantine_future"] += 1
        elif status == "duplicate":
            stats["will_skip_duplicate"] += 1
        elif status == "junk":
            stats["will_quarantine_junk"] += 1
        elif status == "already_in_destination":
            stats["will_skip_already_in_destination"] += 1
        elif status in {"unknown_date", "suspicious_date"}:  # both land in _undated
            stats["will_quarantine_unknown"] += 1

    def _preview_file(
        self,
        file_path: Path,
        source_root: Path,
        dest_root: Path,
        config: Config,
        registry: DuplicateRegistry,
        check_suspicious: bool,
        dest_registry: DuplicateRegistry | None = None,
        operation_rules: RuleEngineService | None = None,
        operation_classifier: CategoryClassifierService | None = None,
        use_operation_services: bool = False,
        cancel_token: Any | None = None,
        planned_items: dict[str, dict[str, Any]] | None = None,
        operation_ai: AITaggingService | None = None,
    ) -> dict[str, Any]:
        """Predict the outcome for a single file.

        Synchronous (blocking) — dispatched via ``asyncio.to_thread`` from
        ``preview``. One bad file never aborts the batch: any exception is
        surfaced as a ``failed`` item so ``stats["will_fail"]`` stays meaningful.
        """
        try:
            details = file_path.stat()
            file_size: int | None = details.st_size
            # Text, because the interface's numbers cannot hold nanoseconds. The
            # second time exposes another file put there with the old date kept.
            file_modified: str | None = f"{details.st_mtime_ns} {details.st_ctime_ns}"
        except OSError:
            # `None`, not `0` (C-10 / I-10): a file whose size could not be read
            # is not an empty file. The frozen plan measures its own sizes, so
            # this figure is descriptive rather than authoritative — which is
            # exactly why it must not invent one.
            file_size = None
            file_modified = None
        # Noted before anything is read from the file. An exact check reads the
        # whole content itself and brings the digest along.
        identity: dict[str, Any] = {}
        with contextlib.suppress(OSError):
            identity = reviewed_identity(
                file_path,
                digest=not (config.remove_duplicates and config.duplicate_exact_enabled),
            )

        # Classify cheaply up front, but defer the outcome until after duplicate
        # identity. A junk/thumbnail file may be the kept member of a set; its
        # copies must mirror it under root-level `_copies/_junk` rather than fragmenting.
        junk_reason = classify_junk(file_path, config)

        try:
            extr = self._extraction.extract_detailed(file_path, check_suspicious=check_suspicious)
        except Exception:
            if junk_reason is not None:
                return {
                    "source": str(file_path),
                    "destination": str(
                        quarantine_dir(dest_root, "junk", file_path, source_root) / file_path.name
                    ),
                    "extracted_date": None,
                    "metadata_source": "none",
                    "tags": [],
                    "category": None,
                    "status": "junk",
                    "file_size": file_size,
                    "file_modified": file_modified,
                    "suspicious": False,
                    "suspicious_reason": None,
                    "quarantine_reason": junk_reason,
                    "duplicate_type": None,
                    "duplicate_similarity": None,
                    "duplicate_of": None,
                    "duplicate_evaluation": "known",
                    "duplicate_unknown_reason": None,
                    "source_root": str(source_root),
                    "would_be_destination": str(
                        quarantine_dir(dest_root, "junk", file_path, source_root) / file_path.name
                    ),
                }
            logger.error("Preview: prediction failed", path=str(file_path))
            return {
                "source": str(file_path),
                "destination": str(
                    quarantine_dir(dest_root, "failed", file_path, source_root) / file_path.name
                ),
                "extracted_date": None,
                "metadata_source": "none",
                "tags": [],
                "category": None,
                "status": "failed",
                "file_size": file_size,
                "file_modified": file_modified,
                "suspicious": False,
                "suspicious_reason": None,
                "quarantine_reason": None,
                "duplicate_type": None,
                "duplicate_similarity": None,
                "duplicate_of": None,
                "duplicate_evaluation": "known",
                "duplicate_unknown_reason": None,
                "source_root": str(source_root),
                "would_be_destination": None,
            }

        extracted_date = extr.extracted_date
        source = extr.source

        # Apply deterministic rules to the untouched source. The route result is
        # used only if the file reaches the normal dated path below.
        rules = operation_rules if use_operation_services else self._rules
        classifier = operation_classifier if use_operation_services else self._classifier
        tags: list[str] = []
        route_suffix: str | None = None
        rule_evaluation: Any | None = None
        if rules is not None:
            with contextlib.suppress(Exception):
                rule_evaluation = rules.evaluate_all(file_path)
                tags = list(rule_evaluation.tags)
                route_suffix = rule_evaluation.route

        status: str
        dest: str | None
        category: str | None = None
        dup_type: str | None = None
        dup_similarity: int | None = None
        dup_of: str | None = None
        dup_evaluation = "known"
        dup_unknown_reason: str | None = None
        category_result = CategoryResult(None, 0.0, 0.0)
        camera = ""
        would_be_destination: str | None = None

        match = DuplicateMatch(False)
        if config.remove_duplicates:
            match = self._dup_match(
                file_path,
                registry,
                exact=config.duplicate_exact_enabled,
                perceptual=config.duplicate_perceptual_enabled,
                threshold=config.duplicate_perceptual_threshold,
                destination_registry=dest_registry,
                cancel_token=cancel_token,
            )
            if identity and match.content_sha256 is None and identity["content_sha256"] is None:
                # The exact check could not say what it read.
                with contextlib.suppress(OSError):
                    identity["content_sha256"] = reviewed_identity(file_path)["content_sha256"]
        dup_evaluation = match.evaluation
        dup_unknown_reason = match.unknown_reason

        # DEC-01: preview and execution must agree about what a perceptual match
        # means, or the reviewed plan would authorise a placement the run then
        # declines to make (or worse, the other way round). The evidence fields
        # are kept; the placement authority is not.
        if match.is_duplicate and match.match_type == "perceptual":
            dup_type = match.match_type
            dup_similarity = match.similarity
            dup_of = match.original_path
            match = DuplicateMatch(
                False,
                match_type=match.match_type,
                similarity=match.similarity,
                original_path=match.original_path,
                evaluation=match.evaluation,
                unknown_reason=match.unknown_reason,
                content_sha256=match.content_sha256,
            )

        if match.is_duplicate:
            dup_type = match.match_type
            dup_similarity = match.similarity
            dup_of = match.original_path
            if junk_reason is not None:
                would_be_destination = str(
                    quarantine_dir(dest_root, "junk", file_path, source_root) / file_path.name
                )
            elif extracted_date is None:
                would_be_destination = str(
                    quarantine_dir(dest_root, "unknown", file_path, source_root) / file_path.name
                )
            elif DateExtractionService.is_future_date(extracted_date):
                would_be_destination = str(
                    quarantine_dir(dest_root, "future", file_path, source_root) / file_path.name
                )
            else:
                category_result = self._classify(
                    file_path, config, classifier, stop_check(cancel_token)
                )
                category = category_result.category
                camera = self._camera_segment(file_path, config)
                _, would_be_destination = self._build_dest_path(
                    file_path,
                    extracted_date,
                    source_root,
                    dest_root,
                    config,
                    category,
                    route_suffix,
                    camera=camera,
                )
            if match.scope == "destination":
                # The keeper is already in the destination. Writing another
                # byte-identical copy would create the problem dedup detected.
                status = "already_in_destination"
                dest = None
            else:
                status = "duplicate"
                keeper_item = (planned_items or {}).get(str(dup_of))
                # In deduplicate-only mode the keeper deliberately has no real
                # destination: it remains in its source folder. Its predicted
                # organize path is still recorded as `would_be_destination` so
                # duplicate copies can use the same contextual `_copies`
                # placement as the executor without pretending the keeper moves.
                # A keeper an earlier run already set aside keeps its real name
                # there, including a collision suffix.
                keeper_destination = (
                    keeper_item.get("destination")
                    or (
                        keeper_item.get("duplicate_of")
                        if keeper_item.get("covered_by") == "destination"
                        else None
                    )
                    or keeper_item.get("would_be_destination")
                    if keeper_item
                    else None
                )
                if not keeper_destination or dup_of is None:
                    # The kept copy has no reviewed place of its own yet (its
                    # frames were not compared), so its copies cannot follow it.
                    # The exact match stays recorded; both files stay put.
                    status = "duplicate_unknown"
                    dest = None
                    dup_evaluation = "unknown"
                    dup_unknown_reason = (
                        keeper_item.get("duplicate_unknown_reason") if keeper_item else None
                    ) or "keeper_unresolved"
                else:
                    dest = str(
                        copy_destination(
                            Path(str(keeper_destination)),
                            Path(dup_of),
                            file_path,
                            source_root,
                            destination_root=dest_root,
                        )
                    )
            logger.info(
                "Preview: duplicate detected",
                path=file_path.name,
                match_type=dup_type,
                similarity=dup_similarity,
                duplicate_of=dup_of,
                scope=match.scope or "run",
            )

        elif match.evaluation == "unknown":
            # The real sort samples video frames and may route this file as a
            # duplicate. Do not promise any destination in preview.
            status = "duplicate_unknown"
            dest = None

        elif junk_reason is not None:
            status = "junk"
            dest = str(quarantine_dir(dest_root, "junk", file_path, source_root) / file_path.name)
            would_be_destination = dest

        elif extracted_date is None:
            status = "suspicious_date" if extr.suspicious else "unknown_date"
            dest = str(
                quarantine_dir(dest_root, "unknown", file_path, source_root) / file_path.name
            )
            logger.warning(
                "Preview: quarantine (no date)",
                path=file_path.name,
                reason=extr.suspicious_reason if extr.suspicious else "no date found",
            )

        elif DateExtractionService.is_future_date(extracted_date):
            status = "future_date"
            dest = str(quarantine_dir(dest_root, "future", file_path, source_root) / file_path.name)
            logger.warning(
                "Preview: quarantine (future date)",
                path=file_path.name,
                date=str(extracted_date),
            )

        else:
            category_result = self._classify(
                file_path, config, classifier, stop_check(cancel_token)
            )
            category = category_result.category
            camera = self._camera_segment(file_path, config)
            status, dest = self._build_dest_path(
                file_path,
                extracted_date,
                source_root,
                dest_root,
                config,
                category,
                route_suffix,
                camera=camera,
            )
            if category:
                logger.info(
                    "Preview: category assigned",
                    path=file_path.name,
                    category=category,
                    date=str(extracted_date),
                )

        if would_be_destination is None and dest is not None:
            would_be_destination = dest

        if not config.sort:
            status = "review_only"
            dest = None

        unresolved_copy = status == "duplicate_unknown" and match.is_duplicate
        if (
            config.run_mode == "deduplicate_only"
            and status not in _QUARANTINE_STATUSES
            # Still a copy, just without a place yet: the run must not act on it.
            and not unresolved_copy
        ):
            # Nothing that is not a duplicate or junk moves at all. A null
            # destination is the whole promise of this mode: the input tree is
            # left exactly as it was found.
            status = "keep_in_place"
            dest = None

        # Content tags are proposed here so Review shows exactly what a run
        # would write (AI-05). Duplicates get them too: Review may keep one.
        ai_tags: list[str] | None = None
        if (
            config.ai_tagging_enabled
            and operation_ai is not None
            and dest is not None
            and status in {"sort", "duplicate"}
        ):
            ai_tags = operation_ai.tag_file(file_path, stop_check(cancel_token))

        item: dict[str, Any] = {
            "source": str(file_path),
            "destination": dest,
            "ai_tags": ai_tags,
            **identity,
            "content_sha256": match.content_sha256 or identity.get("content_sha256"),
            "extracted_date": str(extracted_date) if extracted_date else None,
            "metadata_source": source,
            "tags": tags,
            "category": category,
            "status": status,
            "file_size": file_size,
            "file_modified": file_modified,
            "suspicious": extr.suspicious,
            "suspicious_reason": extr.suspicious_reason if extr.suspicious else None,
            "quarantine_reason": junk_reason if status == "junk" else None,
            "duplicate_type": dup_type,
            "duplicate_similarity": dup_similarity,
            "duplicate_of": dup_of,
            "duplicate_evaluation": dup_evaluation,
            "duplicate_unknown_reason": dup_unknown_reason,
            "source_root": str(source_root),
            "would_be_destination": would_be_destination,
        }
        item["provenance"] = self._provenance(
            file_path=file_path,
            source_root=source_root,
            destination=Path(dest) if dest else None,
            config=config,
            extraction=extr,
            rules=rule_evaluation,
            category=category_result,
            duplicate_evaluated=config.remove_duplicates,
            duplicate_type=dup_type,
            duplicate_similarity=dup_similarity,
            duplicate_of=dup_of,
            duplicate_evaluation=dup_evaluation,
            route_suffix=route_suffix,
            camera=camera,
        )
        if match.is_duplicate and would_be_destination is not None:
            item["would_be_provenance"] = self._provenance(
                file_path=file_path,
                source_root=source_root,
                destination=Path(would_be_destination),
                config=config,
                extraction=extr,
                rules=rule_evaluation,
                category=category_result,
                duplicate_evaluated=config.remove_duplicates,
                duplicate_type=dup_type,
                duplicate_similarity=dup_similarity,
                duplicate_of=dup_of,
                duplicate_evaluation=dup_evaluation,
                route_suffix=route_suffix,
                camera=camera,
            )
        if status == "duplicate" and dest is not None and dup_of is not None:
            from app.core.provenance import OutcomeProvenance

            item["provenance"] = contextualize_copy(
                OutcomeProvenance.model_validate(item["provenance"]),
                destination=Path(dest),
                destination_root=dest_root,
                keeper=Path(dup_of),
            ).model_dump(mode="json")
        return item

    # ------------------------------------------------------------------ #
    # Helpers                                                               #
    # ------------------------------------------------------------------ #

    def _classify(
        self,
        file_path: Path,
        config: Config,
        classifier: CategoryClassifierService | None = None,
        should_stop: StopCheck | None = None,
    ) -> CategoryResult:
        """Return the classifier's actual decision record, not a display reconstruction."""
        active_classifier = classifier if classifier is not None else self._classifier
        if not config.categorize_enabled or active_classifier is None:
            return CategoryResult(None, 0.0, 0.0)
        return active_classifier.classify_file(file_path, should_stop)

    def _provenance(
        self,
        *,
        file_path: Path,
        source_root: Path,
        destination: Path | None,
        config: Config,
        extraction: Any,
        rules: Any | None,
        category: CategoryResult,
        duplicate_evaluated: bool,
        duplicate_type: str | None,
        duplicate_similarity: int | None,
        duplicate_of: str | None,
        duplicate_evaluation: str,
        route_suffix: str | None,
        camera: str,
    ) -> dict[str, Any]:
        """Serialize the shared bounded decisions produced during prediction."""
        from app.services.outcome_provenance import build_outcome_provenance

        model = build_outcome_provenance(
            file_path=file_path,
            source_root=source_root,
            destination=destination,
            config=config,
            extraction=extraction,
            rules=rules,
            category=category,
            duplicate_evaluated=duplicate_evaluated,
            duplicate_type=duplicate_type,
            duplicate_similarity=duplicate_similarity,
            duplicate_of=duplicate_of,
            duplicate_evaluation=duplicate_evaluation,
            route_suffix=route_suffix,
            camera=camera,
        )
        return model.model_dump(mode="json")

    def _build_dest_path(
        self,
        file_path: Path,
        extracted_date: date,
        source_root: Path,
        dest_root: Path,
        config: Config,
        category: str | None = None,
        route_suffix: str | None = None,
        *,
        camera: str | None = None,
    ) -> tuple[str, str]:
        """Predict the destination via the shared builder SortingService uses.

        ``predicted_filename`` accounts for format conversion and the rename
        pattern, so the preview shows the name the sort will actually produce
        (collision suffixes like ``_001`` excepted — those depend on disk state).
        """
        camera_segment = self._camera_segment(file_path, config) if camera is None else camera
        dest_dir = build_dest_dir(
            file_path,
            extracted_date,
            source_root,
            dest_root,
            config,
            category,
            camera_segment,
            route_suffix,
        )
        return "sort", str(dest_dir / predicted_filename(file_path, extracted_date, config))

    def _camera_segment(self, file_path: Path, config: Config) -> str:
        """Read and sanitize the camera folder once for placement and provenance."""
        if not config.camera_subfolder_enabled:
            return ""
        return sanitize_path_segment(self._extraction.extract_camera_model(file_path) or "")

    def _dup_match(
        self,
        file_path: Path,
        registry: DuplicateRegistry,
        *,
        exact: bool = True,
        perceptual: bool = True,
        threshold: int = 95,
        destination_registry: DuplicateRegistry | None = None,
        cancel_token: Any | None = None,
    ) -> DuplicateMatch:
        """Non-destructive duplicate check via DuplicateService.

        Videos are compared here too. The run may only place what this check
        finished, so skipping them left every video behind in its source folder.
        """
        if self._dups is None:
            return DuplicateMatch(False)
        try:
            return self._dups.check_duplicate(
                file_path,
                registry,
                exact=exact,
                perceptual=perceptual,
                threshold=threshold,
                destination_registry=destination_registry,
                cancel_token=cancel_token,
            )
        except DuplicateCheckCancelled:
            raise
        except Exception:
            return DuplicateMatch(False)
