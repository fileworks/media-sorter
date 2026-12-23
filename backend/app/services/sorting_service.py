"""Sorting service — orchestrates the full sort pipeline."""

from __future__ import annotations

import asyncio
import hashlib
import os
import tempfile
import time
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any

from app.core.config import Config
from app.core.config_fingerprint import config_fingerprint
from app.core.database import DatabaseManager
from app.core.destination_paths import (
    contextualize_copy,
    initial_transfer_destination,
    reservation_key,
)
from app.core.exceptions import IntegrityTransferError, PlanAuthorizationError
from app.core.integrity_policy import authorize_config_mutations
from app.core.library_validation import validate_configured_library
from app.core.logging_config import get_logger
from app.core.media_units import MediaUnit
from app.core.paths import path_identity_key, resolve_app_paths
from app.core.rules import normalized_key
from app.core.run_scope import apply_run_scope
from app.core.sort_plan import FrozenSortPlan, destination_fingerprint
from app.services.ai.ai_tagging_service import AITaggingService
from app.services.ai.category_classifier_service import CategoryClassifierService, CategoryResult
from app.services.ai.video_sampling import InferenceCancelled, stop_check
from app.services.companion_coverage import CompanionCoverage, companion_coverage
from app.services.config_service import ConfigService
from app.services.conversion_guard import MediaClass
from app.services.conversion_publication import (
    ConversionPublication,
    promote_no_clobber,
    publish_converted_file,
    record_conversion,
    stage_directory,
)
from app.services.conversion_service import (
    ConversionService,
    predicted_image_suffix,
    predicted_video_suffix,
)
from app.services.dedup_index import (
    DedupIndex,
    comparison_registry,
    is_covered_by,
    resolve_index_path,
)
from app.services.destination import (
    build_dest_dir,
    companion_destination,
    copy_destination,
    predicted_filename,
    quarantine_dir,
    reserve_destination,
)
from app.services.duplicate_service import (
    DuplicateCheckCancelled,
    DuplicateMatch,
    DuplicateRegistry,
    DuplicateService,
    destination_keeper_still_holds,
    quality_processing_order,
)
from app.services.extraction_service import DateExtractionService
from app.services.filesystem_service import (
    FileSystemService,
    validate_target_directory,
)
from app.services.junk_filter import classify_junk
from app.services.metadata_service import MetadataService
from app.services.operation_execution import OperationExecution
from app.services.outcome_provenance import build_outcome_provenance
from app.services.quarantine import store_for_state_root
from app.services.repair_service import RepairService
from app.services.rule_engine_service import RuleEngineService
from app.services.sorting_support import (
    SortingSupportMixin,
    operation_outcome,
    planned_category,
    reviewed_ai_tags,
    root_identifier,
)
from app.services.transfer_failures import (
    record_integrity_transfer_failure,
    record_plan_authorization_failure,
)
from app.services.verified_transfer import TransferResult
from app.utils.media_utils import is_image, is_video
from app.utils.path_utils import (
    canonicalize_target,
    sanitize_path_segment,
)

__all__ = ["SortingService", "root_identifier"]

if TYPE_CHECKING:
    from app.background_tasks.task_manager import Task

logger = get_logger(__name__)
_operation_outcome = operation_outcome


def _transition_task(task: Any, phase: str, *, total: int = 0) -> None:
    transition = getattr(task, "transition", None)
    if callable(transition):
        transition(phase, total=total)
        return
    task.progress.phase = phase
    task.progress.current = 0
    task.progress.total = max(0, total)
    task.progress.percentage = 0.0


def _update_task(
    task: Any,
    current: int,
    *,
    total: int | None = None,
    eta_seconds: float | None = None,
    bytes_done: int | None = None,
) -> None:
    update = getattr(task, "update_progress", None)
    if callable(update):
        try:
            update(current, total=total, eta_seconds=eta_seconds, bytes_done=bytes_done)
        except TypeError:
            # A simpler task object (tests, CLI) may not accept byte counters.
            update(current, total=total, eta_seconds=eta_seconds)
        return
    if total is not None:
        task.progress.total = max(0, total)
    task.progress.current = max(0, current)
    task.progress.percentage = (
        round(task.progress.current / task.progress.total * 100, 1) if task.progress.total else 0.0
    )
    task.progress.estimated_time_remaining_seconds = eta_seconds


# Which sort-record status a duplicate match's scope produces; the same key
# selects the quarantine folder in QUARANTINE_FOLDERS.
_DUPLICATE_STATUS_BY_SCOPE = {
    "destination": "already_in_destination",
    "run": "duplicate",
}


def _digest(path: Path) -> str:
    """Short stable identifier for a path, for action ids that have no manifest."""
    return hashlib.sha256(str(path).encode("utf-8")).hexdigest()[:16]


def _result_sha256(result: TransferResult) -> str | None:
    return result.integrity.observed_result_sha256 if result.integrity is not None else None


def _as_reviewed(match: DuplicateMatch, keeper: str | None) -> DuplicateMatch:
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
    return replace(
        match,
        is_duplicate=keeper is not None,
        original_path=keeper if keeper is not None else match.original_path,
        scope="run" if keeper is not None else None,
    )


def _merge_tags(tags: list[str]) -> list[str]:
    """De-duplicate normalized tags while preserving first spelling and order."""
    merged: list[str] = []
    seen: set[str] = set()
    for tag in tags:
        key = normalized_key(tag)
        if key and key not in seen:
            seen.add(key)
            merged.append(tag)
    return merged


class SortingService(SortingSupportMixin):
    def __init__(
        self,
        config: Config,
        config_service: ConfigService,
        filesystem_service: FileSystemService,
        extraction_service: DateExtractionService,
        duplicate_service: DuplicateService,
        metadata_service: MetadataService,
        conversion_service: ConversionService,
        repair_service: RepairService,
        db_manager: DatabaseManager | None = None,
        rule_engine_service: RuleEngineService | None = None,
        ai_tagging_service: AITaggingService | None = None,
        category_classifier_service: CategoryClassifierService | None = None,
    ) -> None:
        self._config = config
        # Files whose planned name had to be suffixed because another file
        # claimed it first. Reset at the start of every run; reported live.
        self._collisions_planned = 0
        self._config_service = config_service
        self._fs = filesystem_service
        self._extraction = extraction_service
        self._duplicates = duplicate_service
        self._metadata = metadata_service
        self._conversion = conversion_service
        self._repair = repair_service
        self._db = db_manager
        self._rules = rule_engine_service
        self._ai = ai_tagging_service
        self._classifier = category_classifier_service

    def _publish_conversion(
        self,
        dest: Path,
        *,
        media: MediaClass,
        operation_id: str,
        execution: OperationExecution | None,
        planned_final: Path,
        convert: Callable[[Path, Path], Path],
        expected_suffix: str,
    ) -> tuple[Path, ConversionPublication]:
        """Convert a placed file through the proven publish protocol.

        `dest` is already the *published* file: in move mode it is the only
        copy the user has left. So it is never unlinked to make room for a
        candidate — it is proven-against, quarantined, and only then displaced.

        Without an `OperationExecution` there is no state root, hence no managed
        quarantine and no journal, so there is nowhere safe to put the original.
        Conversion is skipped rather than performed unprotected.
        """
        if execution is None:
            logger.warning(
                "conversion.skipped_without_execution_context",
                path=str(dest),
                reason="no managed quarantine is available to protect the original",
            )
            return dest, ConversionPublication(
                published_path=dest,
                converted=False,
                kept_original_because="no execution context to protect the original",
            )

        stage = stage_directory(dest, operation_id)
        target = (
            planned_final
            if planned_final.suffix.casefold() == expected_suffix.casefold()
            else dest.with_suffix(expected_suffix)
        )
        publication = publish_converted_file(
            dest,
            convert=lambda source: convert(source, stage),
            expected_suffix=expected_suffix,
            media=media,
            quarantine=store_for_state_root(execution.state_root),
            operation_id=operation_id,
            final_path=self._fs.find_available_filename(target),
        )
        return publication.published_path, publication

    async def run(
        self,
        task: Task,
        dry_run: bool = False,
        frozen_plan: FrozenSortPlan | None = None,
        excluded_roots: Sequence[str] = (),
    ) -> dict[str, Any]:
        """Sort all media files from source to destination.

        Set-aside strategy:
        - No usable date          → _undated/
        - Duplicate content       → _copies/<keeper's relative folders>/
        - Junk                    → _junk/
        - Unreadable/corrupted    → _corrupted/
        - Already at destination  → report only; no write
        """
        started_at = datetime.now(timezone.utc)
        scope = apply_run_scope(self._config_service.get(), excluded_roots)
        config = scope.config
        if frozen_plan is not None and frozen_plan.config_fingerprint != config_fingerprint(config):
            raise ValueError(
                "The configuration changed after preview; generate and review a new plan."
            )
        rich_task = (
            task
            if all(
                hasattr(task, name) for name in ("transition", "update_progress", "mark_partial")
            )
            else None
        )
        cancel_signal = getattr(task, "cancel_token", task.cancel_event)
        _transition_task(task, "validating")
        authorization = authorize_config_mutations(config)
        library = await asyncio.to_thread(validate_configured_library, config)
        source_root = library.inputs[0].canonical_path
        if dry_run:
            if not config.target_directory.strip():
                dest_root = await asyncio.to_thread(
                    validate_target_directory,
                    config.target_directory,
                )
            else:
                dest_root = canonicalize_target(config.target_directory)
        else:
            dest_root = await asyncio.to_thread(
                validate_target_directory,
                config.target_directory,
            )
        # Re-check all typed roots after destination creation to close a
        # symlink/junction identity change.
        library = await asyncio.to_thread(validate_configured_library, config)
        source_root = library.inputs[0].canonical_path

        _transition_task(task, "scanning_source")
        # Every configured input contributes files, each remembering the root
        # it came from so relative layout and quarantine structure stay correct.
        enumerated = await self._fs.traverse_roots(
            [(item.canonical_path, item.exclusions) for item in library.inputs],
            recursive=config.recursive_scan,
            max_depth=config.max_recursion_depth,
            exclude_patterns=config.exclude_patterns,
            min_file_size_kb=config.min_file_size_kb,
            max_file_size_mb=config.max_file_size_mb,
            cancel_token=cancel_signal,
            task=rich_task,
            companion_handling=config.companion_handling,
        )
        traversal = enumerated.result
        root_of = enumerated.root_of
        files = traversal.files
        units = traversal.units
        primary_files = [unit.primary for unit in units]

        logger.info(
            "Sort started",
            source=config.source_directory,
            dest=config.target_directory,
            total=len(files),
            action="copy" if config.copy_instead_of_move else "move",
        )
        _update_task(task, 0, total=len(files))
        stats: dict[str, Any] = {
            "total": len(files),
            "sorted": 0,
            "failed": 0,
            "skipped": traversal.excluded_by_pattern + traversal.excluded_by_size,
            "partial": traversal.partial,
            "issues": [issue.to_dict() for issue in traversal.issues],
            "duplicates": 0,
            "future_dates": 0,
            "unknown_dates": 0,
            "corrupted": 0,
            "junk": 0,
            "already_in_destination": 0,
            # The part of the line above that a reference covers.
            "already_in_reference": 0,
            "media_units": len(units),
            "companion_files": sum(len(unit.companions) for unit in units),
            "unmatched_companions": len(traversal.unmatched_companions),
            "remaining": 0,
            #: Reviewed transfers that never ran because their source was gone.
            "not_processed": 0,
            "incomplete_units": 0,
            #: Companions of already sorted files whose content the library lacks.
            "uncovered_companions": 0,
            "operation_id": None,
            "review_only": len(units) if not config.sort else 0,
            # Mode-appropriate names: in deduplicate_only the interface must not
            # say "sorted" about files that never moved.
            "run_mode": config.run_mode,
            "kept_in_place": 0,
            "excluded_roots": list(scope.excluded_paths),
            "excluded_root_ids": list(scope.excluded_root_ids),
        }

        if not config.sort:
            stats["operation_id"] = f"review_{uuid.uuid4().hex[:12]}"
            stats["outcome"] = "completed"
            logger.info("Review-only run completed without transfer", total=len(files))
            return stats

        operation_id = f"sort_{uuid.uuid4().hex[:12]}"
        start_time = time.monotonic()
        # Per-run counters. `collisions_reported` is the high-water mark already
        # pushed to the task, so the live tally is reported as a delta rather
        # than re-counted from zero on every file.
        self._collisions_planned = 0
        collisions_reported = 0
        protected_roots = tuple(item.canonical_path for item in library.references)
        if frozen_plan is not None and not dry_run:
            if frozen_plan.destination_fingerprint is None:
                raise ValueError(
                    "The reviewed plan has no destination-freshness evidence; "
                    "generate and review a new plan."
                )
            live_destination = await asyncio.to_thread(destination_fingerprint, dest_root)
            if live_destination != frozen_plan.destination_fingerprint:
                raise ValueError(
                    "The destination changed while execution was preparing; "
                    "generate and review a new plan."
                )
        execution = (
            None
            if dry_run
            else OperationExecution.start(
                operation_id=operation_id,
                state_root=resolve_app_paths().data_dir,
                preservation=config.preservation_profile,
                authorization=authorization,
                effective_config_sha256=config_fingerprint(config),
                protected_roots=protected_roots,
                frozen_plan=frozen_plan,
            )
        )

        # Per-operation in-memory duplicate registry.
        registry = DuplicateRegistry()
        distinct_sources = frozenset(
            source
            for reviewed in (frozen_plan.reviewed_sets if frozen_plan is not None else ())
            if reviewed.keep_all
            for source in (reviewed.keep, *reviewed.demote)
        )
        # A reviewed keeper is seeded as the content's first-seen path, so the
        # ordinary "first seen wins" rule keeps it and every later copy of the
        # same bytes becomes a duplicate. This is why a keeper chosen in Review
        # survives a configured policy that would have chosen differently: there
        # is one keeper mechanism, not two.
        #
        # Seeded from the same `reviewed_sets` the plan was rewritten from, so
        # the run-time keeper and the whitelisted action cannot disagree. The
        # hash is one the run would have paid for anyway, and only for files the
        # user actually decided about.
        if frozen_plan is not None and frozen_plan.reviewed_sets:
            for reviewed in frozen_plan.reviewed_sets:
                if reviewed.keep_all:
                    continue
                keeper = Path(reviewed.keep)
                try:
                    registry.exact[
                        await asyncio.to_thread(self._duplicates.compute_hash, keeper)
                    ] = reviewed.keep
                except OSError:
                    # The chosen copy vanished between preview and run. The plan
                    # guard reports that precisely when it reaches the file;
                    # guessing a keeper here would only make the report wrong.
                    logger.warning("Reviewed keeper is unreadable", path=str(keeper))

        # Destination-aware / cross-run dedup: refresh the persistent
        # index of what already lives in the destination and load it as a
        # read-only registry. The refresh is incremental (stat-only for
        # unchanged files) and reports its own "indexing" phase so the bar
        # never sits frozen.
        dest_registry: DuplicateRegistry | None = None
        if config.remove_duplicates and not cancel_signal.is_set():
            temporary_index: tempfile.TemporaryDirectory[str] | None = None
            try:
                if dry_run:
                    temporary_index = tempfile.TemporaryDirectory(prefix="mediasort-preview-index-")
                    index_path = Path(temporary_index.name) / "dedup.sqlite3"
                else:
                    index_path = resolve_index_path(config)
                index = DedupIndex(index_path)
                # References are comparison-only: read to decide what is already
                # covered, and never themselves organized.
                dest_registry = await asyncio.to_thread(
                    comparison_registry,
                    index,
                    library,
                    self._duplicates,
                    perceptual=config.duplicate_perceptual_enabled,
                    sample_video=True,
                    cancel_event=cancel_signal,
                    task=rich_task,
                )
            finally:
                if temporary_index is not None:
                    temporary_index.cleanup()

        if cancel_signal.is_set():
            logger.info(
                "operation.cancellation_observed",
                task_id=getattr(task, "id", ""),
                phase="scanning_source",
            )

        # Keeper selection: when perceptual de-dup is on, process files in
        # descending quality order so the first file seen in each duplicate group
        # is its highest-resolution (then largest) copy — that copy is kept and
        # the lesser copies are quarantined. Records are placed back at their
        # original index so the report/preview order is unaffected.
        # Run the (blocking, header-reading) ordering pass off the event loop so
        # progress polling stays responsive; it bails on cancel. The pass reports
        # its own "ranking" phase so the bar moves during setup (plan Item 8).
        order = (
            []
            if cancel_signal.is_set()
            else await asyncio.to_thread(
                quality_processing_order,
                primary_files,
                config,
                self._duplicates,
                cancel_signal,
                rich_task,
            )
        )
        records: list[list[dict[str, Any]] | None] = [None] * len(units)
        # Identity keys, not paths (C-06): two Unicode spellings of one
        # accented name must reserve the same slot.
        reserved_destinations: set[str] = set()
        # The frozen plan is the authority during execution and also makes a
        # reviewed keeper's destination available before processing order
        # reaches that file. Dry runs fill the same map as each keeper is seen.
        planned_destinations: dict[str, Path] = (
            {
                action.source_path: Path(action.reviewed_destination_path)
                for action in frozen_plan.actions
            }
            if frozen_plan is not None
            else {}
        )
        # Which copy each planned file follows, or None when it is placed as its
        # own file. The reviewed answer wins over what this run would conclude.
        planned_keepers: dict[str, str | None] = (
            {
                action.source_path: action.keeper_path
                for action in frozen_plan.actions
                if action.companion_role is None
            }
            if frozen_plan is not None
            else {}
        )
        # Files the preview could not resolve as duplicate or not stay in place:
        # the plan holds no reviewed destination for them (MS-01).
        unresolved_sources: set[str] = (
            {path_identity_key(source) for source in frozen_plan.unresolved_sources}
            if frozen_plan is not None
            else set()
        )
        bytes_done = 0
        # Snapshot locale-sensitive dependencies. A config update can replace
        # the container's live services while this coroutine is running; these
        # instances keep generated content coherent for this operation.
        operation_rules = (
            self._rules.for_operation(config)
            if isinstance(self._rules, RuleEngineService)
            else self._rules
        )
        operation_ai = (
            self._ai.for_operation(config) if isinstance(self._ai, AITaggingService) else self._ai
        )
        operation_classifier = (
            self._classifier.for_operation(config)
            if isinstance(self._classifier, CategoryClassifierService)
            else self._classifier
        )

        # Per-file phase — reset the counter so the bar restarts cleanly from 0.
        if not cancel_signal.is_set():
            _transition_task(task, "sorting", total=len(units))

        if execution is not None:
            execution.emit("operation.phase_changed", phase="sorting", total=len(units))

        for rank, idx in enumerate(order):
            if cancel_signal.is_set():
                logger.info("Sort cancelled by user", processed=rank, total=len(units))
                if execution is not None:
                    execution.emit(
                        "operation.cancellation_observed",
                        phase="sorting",
                        processed=rank,
                        total=len(units),
                    )
                if rich_task is not None:
                    rich_task.observe_cancellation()
                break

            # Dispatch the blocking per-file work off the event loop.
            unit_records = await asyncio.to_thread(
                self._process_unit,
                unit=units[idx],
                source_root=root_of.get(primary_files[idx], source_root),
                dest_root=dest_root,
                config=config,
                dry_run=dry_run,
                registry=registry,
                operation_id=operation_id,
                dest_registry=dest_registry,
                reserved_destinations=reserved_destinations,
                planned_destinations=planned_destinations,
                planned_keepers=planned_keepers,
                operation_rules=operation_rules,
                operation_ai=operation_ai,
                operation_classifier=operation_classifier,
                use_operation_services=True,
                cancel_signal=cancel_signal,
                execution=execution,
                force_distinct=str(units[idx].primary) in distinct_sources,
                left_unresolved=path_identity_key(str(units[idx].primary)) in unresolved_sources,
            )
            record = unit_records[0]
            if record["status"] == "cancelled":
                break
            records[idx] = unit_records

            status = record["status"]
            if status == "success":
                stats["sorted"] += 1
            elif status == "kept_in_place":
                stats["kept_in_place"] += 1
            elif status == "duplicate":
                stats["duplicates"] += 1
            elif status == "future_date":
                stats["future_dates"] += 1
            elif status == "unknown_date":
                stats["unknown_dates"] += 1
            elif status == "corrupted":
                stats["corrupted"] += 1
            elif status == "junk":
                stats["junk"] += 1
            elif status == "already_in_destination":
                stats["already_in_destination"] += 1
                stats["already_in_reference"] += int(
                    is_covered_by(str(record["duplicate_of"]), protected_roots)
                )
            else:
                stats["failed"] += 1
            if status == "already_in_destination":
                stats["uncovered_companions"] += sum(
                    item["status"] == "companion_left_in_place" for item in unit_records
                )
            if any(item["status"] == "incomplete_unit" for item in unit_records):
                stats["incomplete_units"] += 1

            if rich_task is not None:
                rich_task.record_outcome(status)
                if self._collisions_planned > collisions_reported:
                    rich_task.record_outcome(
                        "name_collision",
                        count=self._collisions_planned - collisions_reported,
                    )
                    collisions_reported = self._collisions_planned
                # Every completed file is a point a restart could resume from:
                # its placement is already verified and journalled.
                rich_task.checkpoint(f"file:{rank + 1}")

            # Progress + ETA
            elapsed = time.monotonic() - start_time
            eta: float | None = None
            if elapsed > 0 and rank > 0:
                rate = (rank + 1) / elapsed
                remaining = len(units) - (rank + 1)
                eta = remaining / rate
            bytes_done += int(record.get("file_size") or 0)
            _update_task(task, rank + 1, eta_seconds=eta, bytes_done=bytes_done)

        # Drop any unprocessed slots (e.g. after a cancel); keep original order.
        file_records = [
            record
            for unit_records in records
            if unit_records is not None
            for record in unit_records
        ]
        file_records.extend(
            {
                "id": str(uuid.uuid4()),
                "operation_id": operation_id,
                "source_path": str(finding.path),
                "dest_path": None,
                "extracted_date": None,
                "metadata_source": "none",
                "action": "none",
                "status": "unmatched_companion",
                "error_message": finding.reason,
                "file_size": self._safe_stat(finding.path),
                "file_type": finding.path.suffix.lower(),
                "tags": [],
                "category": None,
                "camera_model": None,
                "duplicate_type": None,
                "duplicate_similarity": None,
                "duplicate_of": None,
                "suspicious": False,
                "unit_id": None,
                "companion_role": finding.companion_role,
                "unit_primary_path": None,
            }
            for finding in traversal.unmatched_companions
        )
        if (
            execution is not None
            and execution.plan_guard is not None
            and not cancel_signal.is_set()
        ):
            unprocessed = await asyncio.to_thread(
                self._unprocessed_plan_records,
                execution.plan_guard.remaining,
                file_records,
                traversal.issues,
                operation_id,
                execution,
            )
            file_records.extend(unprocessed)
            missing = sum(record["status"] == "failed" for record in unprocessed)
            stats["failed"] += missing
            stats["incomplete_units"] += len(
                {record["unit_id"] for record in unprocessed if record["companion_role"]}
            )
            stats["not_processed"] = len(unprocessed)
            # They were part of the reviewed run although the scan never saw them.
            stats["total"] += len(unprocessed)
            if rich_task is not None and missing:
                rich_task.record_outcome("failed", count=missing)
        # Every reported record is either changed, deliberately left alone, or
        # needs attention. A cancellation leaves no record for work that never
        # started, which makes this an honest remaining-work count.
        stats["remaining"] = max(0, stats["total"] - len(file_records))
        stats["unknown_size_count"] = self._unknown_size_count(file_records)

        duration = int(time.monotonic() - start_time)
        stats["operation_id"] = operation_id

        if execution is not None:
            operation_outcome = (
                "partial"
                if execution.unresolved and not cancel_signal.is_set()
                else _operation_outcome(stats, cancelled=cancel_signal.is_set())
            )
            report_path = await asyncio.to_thread(execution.store_report, operation_outcome)
            execution.finish(operation_outcome)
            stats["outcome"] = operation_outcome
            stats["integrity_report"] = str(report_path) if report_path else None

        if not dry_run:
            await asyncio.to_thread(
                self._persist_operation,
                operation_id=operation_id,
                config=config,
                stats=stats,
                duration=duration,
                file_records=file_records,
                started_at=started_at,
            )

        logger.info("Sort completed", **{k: v for k, v in stats.items() if k != "operation_id"})
        return stats

    # ------------------------------------------------------------------ #
    # Per-file processing                                                   #
    # ------------------------------------------------------------------ #

    def _process_unit(
        self,
        *,
        unit: MediaUnit,
        source_root: Path,
        dest_root: Path,
        config: Config,
        dry_run: bool,
        registry: DuplicateRegistry,
        operation_id: str,
        dest_registry: DuplicateRegistry | None,
        reserved_destinations: set[str],
        planned_destinations: dict[str, Path] | None = None,
        operation_rules: RuleEngineService | None,
        operation_ai: AITaggingService | None,
        operation_classifier: CategoryClassifierService | None,
        use_operation_services: bool,
        cancel_signal: Any,
        execution: OperationExecution | None,
        force_distinct: bool = False,
        left_unresolved: bool = False,
        planned_keepers: Mapping[str, str | None] | None = None,
    ) -> list[dict[str, Any]]:
        """Process a primary first, then place its companions beside the result."""
        if left_unresolved:
            # The reviewed plan promised no destination for this unit, so the
            # run must not invent one. Nothing is read, written or moved.
            return self._unresolved_unit_records(unit, operation_id, config, source_root)
        if planned_destinations is None:
            planned_destinations = {}
        primary_was_planned = str(unit.primary) in planned_destinations
        primary = self._process_file(
            file_path=unit.primary,
            source_root=source_root,
            dest_root=dest_root,
            config=config,
            dry_run=dry_run,
            registry=registry,
            operation_id=operation_id,
            dest_registry=dest_registry,
            reserved_destinations=reserved_destinations,
            planned_destinations=planned_destinations,
            planned_keepers=planned_keepers,
            operation_rules=operation_rules,
            operation_ai=operation_ai,
            operation_classifier=operation_classifier,
            use_operation_services=use_operation_services,
            cancel_signal=cancel_signal,
            execution=execution,
            unit_id=unit.unit_id,
            unit_primary_path=str(unit.primary),
            force_distinct=force_distinct,
            companions=(
                [member.path for member in unit.companions]
                if config.companion_handling == "keep_with_primary"
                else ()
            ),
            preserve_tag_sidecar=config.companion_handling == "keep_with_primary"
            and any(
                path_identity_key(str(member.path)) == path_identity_key(str(unit.primary) + ".xmp")
                for member in unit.companions
            ),
        )
        primary.update(
            unit_id=unit.unit_id,
            companion_role=None,
            unit_primary_path=str(unit.primary),
        )
        records = [primary]
        if not unit.companions:
            return records

        primary_destination = primary.get("dest_path")
        can_place = primary["status"] not in {"failed", "cancelled", "corrupted"} and bool(
            primary_destination
        )
        coverage: dict[Path, CompanionCoverage] = {}
        if (
            primary["status"] == "already_in_destination"
            and config.companion_handling == "keep_with_primary"
        ):
            would_be = primary["would_be_destination"]
            coverage = companion_coverage(
                unit.primary,
                [member.path for member in unit.companions],
                Path(str(primary["duplicate_of"])),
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
            repair = (
                planned_destinations.get(str(member.path))
                if coverage and not primary_was_planned
                else None
            )
            if repair is None and primary["status"] in {"already_in_destination", "kept_in_place"}:
                covered = coverage.get(member.path)
                companion["status"] = "kept_in_place"
                if covered is not None and covered.state != "covered":
                    companion.update(
                        status="companion_left_in_place",
                        error_message=(
                            "The main file is already in the library but this companion is "
                            "not; preview again to add it."
                            if covered.state == "missing"
                            else covered.explanation
                        ),
                    )
                continue
            if config.companion_handling == "leave_in_place":
                companion.update(
                    status="companion_left_in_place",
                    error_message="Companion intentionally left in source; unit split.",
                )
                continue
            if (not can_place and repair is None) or cancel_signal.is_set():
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

            destination = repair or companion_destination(
                Path(str(primary_destination)), member.path, unit.primary
            )
            if repair is not None:
                companion["action"] = "copy"
            companion["dest_path"] = str(destination)
            companion["would_be_destination"] = str(destination)
            if dry_run:
                companion["status"] = "success"
                continue
            try:
                placement = self._place(
                    member.path,
                    destination,
                    kind="copy" if repair is not None or config.copy_instead_of_move else "move",
                    config=config,
                    execution=execution,
                    source_root=source_root,
                    move=False if repair is not None else None,
                    unit_id=unit.unit_id,
                    companion_role=member.companion_role,
                    unit_primary_path=str(unit.primary),
                )
                companion.update(
                    status="success",
                    content_sha256=_result_sha256(placement),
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

    def _process_file(
        self,
        file_path: Path,
        source_root: Path,
        dest_root: Path,
        config: Config,
        dry_run: bool,
        registry: DuplicateRegistry,
        operation_id: str,
        dest_registry: DuplicateRegistry | None = None,
        reserved_destinations: set[str] | None = None,
        planned_destinations: dict[str, Path] | None = None,
        operation_rules: RuleEngineService | None = None,
        operation_ai: AITaggingService | None = None,
        operation_classifier: CategoryClassifierService | None = None,
        use_operation_services: bool = False,
        cancel_signal: Any | None = None,
        execution: OperationExecution | None = None,
        unit_id: str | None = None,
        unit_primary_path: str | None = None,
        force_distinct: bool = False,
        preserve_tag_sidecar: bool = False,
        planned_keepers: Mapping[str, str | None] | None = None,
        companions: Sequence[Path] = (),
    ) -> dict[str, Any]:
        """Process a single file through the full sort pipeline.

        This is a *synchronous* method — it performs blocking I/O (copy,
        ffmpeg, Pillow, SHA-256, subprocess) and must be dispatched via
        asyncio.to_thread from the async run() loop.

        One bad file never aborts the batch: the outer except always sets the
        file aside under _corrupted/ and records a non-empty error_message.
        """
        record: dict[str, Any] = {
            "id": str(uuid.uuid4()),
            "operation_id": operation_id,
            "source_path": str(file_path),
            "dest_path": None,
            "extracted_date": None,
            "metadata_source": None,
            "action": "copy" if config.copy_instead_of_move else "move",
            "status": "failed",
            "error_message": None,
            "file_size": self._safe_stat(file_path),
            "file_type": file_path.suffix.lower(),
            "tags": [],
            "category": None,
            "camera_model": None,
            "duplicate_type": None,
            "duplicate_similarity": None,
            "duplicate_of": None,
            "suspicious": False,
            "content_sha256": None,
            "commit_method": None,
            "source_safety": None,
            "preservation_warnings": [],
            "derived_date_applied": False,
            "tags_written": "",
            "source_root": str(source_root),
            "would_be_destination": None,
        }
        preservation = config.preservation_profile
        authorization = (
            execution.authorization if execution is not None else authorize_config_mutations(config)
        )

        try:
            rules = operation_rules if use_operation_services else self._rules
            ai = operation_ai if use_operation_services else self._ai
            classifier = operation_classifier if use_operation_services else self._classifier
            rule_tags: list[str] = []
            route_suffix: str | None = None
            evaluation: Any | None = None
            if rules is not None:
                try:
                    evaluation = rules.evaluate_all(file_path)
                    rule_tags = list(evaluation.tags)
                    route_suffix = evaluation.route
                except Exception as exc:
                    logger.warning("Rule evaluation failed", path=str(file_path), error=str(exc))
            record["tags"] = rule_tags

            # Classify cheaply up front, but let duplicate identity win first.
            # This permits a junk item to keep its copies together under
            # `_copies/_junk` while preserving the non-destructive junk outcome.
            junk_reason = classify_junk(file_path, config)
            try:
                result = self._extraction.extract_detailed(
                    file_path, check_suspicious=config.exif_sanity_check_enabled
                )
            except Exception:
                if junk_reason is None:
                    raise
                planned_junk = (
                    planned_destinations.get(str(file_path))
                    if planned_destinations is not None
                    else None
                )
                if self._recognise_set_aside(
                    record,
                    file_path,
                    "junk",
                    dest_root,
                    source_root,
                    config,
                    planned_junk,
                    planned_destinations,
                ):
                    return record
                dest = self._quarantine_auto(
                    file_path,
                    "junk",
                    dest_root,
                    dry_run,
                    config,
                    source_root,
                    execution,
                    planned_destination=planned_junk,
                    unit_id=unit_id,
                )
                record.update(
                    status="junk",
                    dest_path=str(dest),
                    would_be_destination=str(dest),
                    error_message=junk_reason,
                )
                return record
            extracted_date = result.extracted_date
            meta_source = result.source
            record["metadata_source"] = meta_source
            record["suspicious"] = bool(result.suspicious)
            if result.suspicious:
                logger.warning(
                    "Suspicious EXIF date",
                    path=str(file_path),
                    reason=result.suspicious_reason,
                    fallback=str(result.fallback_date) if result.fallback_date else None,
                )
                record["error_message"] = f"Suspicious EXIF: {result.suspicious_reason}"

            record["extracted_date"] = str(extracted_date) if extracted_date else None

            # Duplicate identity exists independently of date. Checking it
            # before the date branches lets an undated keeper hold its copies
            # under `_copies/_undated/` instead of splitting the set.
            match = DuplicateMatch(False)
            if config.remove_duplicates:
                # A binding "not duplicates" decision exempts the complete set
                # from comparisons against this run, while destination matches
                # still count. A private registry preserves that distinction
                # and deliberately contributes no signature to later run-local
                # matches.
                comparison_registry = DuplicateRegistry() if force_distinct else registry
                match = self._duplicates.check_duplicate(
                    file_path,
                    comparison_registry,
                    exact=config.duplicate_exact_enabled,
                    perceptual=config.duplicate_perceptual_enabled,
                    threshold=config.duplicate_perceptual_threshold,
                    destination_registry=dest_registry,
                    cancel_token=cancel_signal,
                )
                # Reuse the hash the duplicate check already paid for, so
                # authorizing the placement costs no second full read.
                record["content_sha256"] = match.content_sha256

            if match.is_duplicate:
                # Evidence is recorded either way — the relationship is real and
                # the report shows it. What changes is whether it may *place* a
                # file (DEC-01).
                record["duplicate_type"] = match.match_type
                record["duplicate_similarity"] = match.similarity
                record["duplicate_of"] = match.original_path

            # DEC-01: only exact byte-identity may move a file out of its
            # ordinary destination. A perceptual match is a *suggestion* — it
            # looks alike, which is not the same as being the same file — and
            # acting on it destroyed originals that were merely similar. The
            # match keeps its evidence fields above and the file sorts normally,
            # so nothing new enters the frozen-plan status vocabulary.
            if match.is_duplicate and match.match_type != "exact":
                logger.info(
                    "Perceptual match recorded as evidence, not as placement",
                    path=str(file_path),
                    similarity=match.similarity,
                    original=match.original_path,
                    scope=match.scope or "run",
                )
                match = DuplicateMatch(
                    False,
                    match_type=match.match_type,
                    similarity=match.similarity,
                    original_path=match.original_path,
                    evaluation=match.evaluation,
                    unknown_reason=match.unknown_reason,
                    content_sha256=match.content_sha256,
                )

            if planned_keepers and str(file_path) in planned_keepers:
                match = _as_reviewed(match, planned_keepers[str(file_path)])
                if match.is_duplicate:
                    record["duplicate_of"] = match.original_path

            if match.is_duplicate:
                duplicate_category_result = CategoryResult(None, 0.0, 0.0)
                duplicate_category: str | None = None
                duplicate_camera = ""
                if junk_reason is not None:
                    would_be = (
                        quarantine_dir(dest_root, "junk", file_path, source_root) / file_path.name
                    )
                elif extracted_date is None:
                    would_be = (
                        quarantine_dir(dest_root, "unknown", file_path, source_root)
                        / file_path.name
                    )
                elif DateExtractionService.is_future_date(extracted_date):
                    would_be = (
                        quarantine_dir(dest_root, "future", file_path, source_root) / file_path.name
                    )
                else:
                    if config.categorize_enabled and classifier is not None:
                        duplicate_category_result = planned_category(
                            execution, file_path, own=True
                        ) or classifier.classify_file(file_path, stop_check(cancel_signal))
                        duplicate_category = duplicate_category_result.category
                    if config.camera_subfolder_enabled:
                        duplicate_camera = sanitize_path_segment(
                            self._extraction.extract_camera_model(file_path) or ""
                        )
                    would_be = build_dest_dir(
                        file_path,
                        extracted_date,
                        source_root,
                        dest_root,
                        config,
                        duplicate_category,
                        duplicate_camera,
                        route_suffix,
                    ) / predicted_filename(file_path, extracted_date, config)
                record["would_be_destination"] = str(would_be)
                record["category"] = duplicate_category

                logger.info(
                    "Duplicate detected",
                    path=str(file_path),
                    match_type=match.match_type,
                    similarity=match.similarity,
                    original=match.original_path,
                    scope=match.scope or "run",
                )

                provenance = build_outcome_provenance(
                    file_path=file_path,
                    source_root=source_root,
                    destination=None,
                    config=config,
                    extraction=result,
                    rules=evaluation,
                    category=duplicate_category_result,
                    duplicate_evaluated=True,
                    duplicate_type=match.match_type,
                    duplicate_similarity=match.similarity,
                    duplicate_of=match.original_path,
                    duplicate_evaluation=match.evaluation,
                    route_suffix=route_suffix,
                    camera=duplicate_camera,
                    unit_id=unit_id,
                    unit_members=(str(file_path),),
                )

                if match.scope == "destination":
                    # D-09: "already in the destination" is a claim about the
                    # filesystem *now*, and the index that produced it was built
                    # earlier in this run. If the keeper has since been deleted
                    # or rewritten, skipping leaves the source unsorted while
                    # telling the user it was already handled — the file simply
                    # never arrives, and nothing says so.
                    #
                    # I-02: a cached hash is a candidate hint, never proof. So
                    # the keeper is re-read here rather than trusted.
                    keeper_path = Path(str(match.original_path))
                    if destination_keeper_still_holds(keeper_path, record.get("content_sha256")):
                        # Identical verified content is already present. Report
                        # the skip, but do not manufacture another copy of it.
                        record.update(
                            status="already_in_destination",
                            dest_path=None,
                            provenance=provenance.model_dump(mode="json"),
                        )
                        return record

                    logger.warning(
                        "Destination keeper no longer verifiable; sorting the file normally",
                        path=str(file_path),
                        keeper=str(keeper_path),
                    )
                    record["duplicate_evaluation"] = "unknown"
                    record["duplicate_unknown_reason"] = "destination_keeper_unverified"
                    match = DuplicateMatch(
                        False,
                        match_type=match.match_type,
                        similarity=match.similarity,
                        original_path=match.original_path,
                        evaluation="unknown",
                        unknown_reason="destination_keeper_unverified",
                        content_sha256=match.content_sha256,
                    )

                keeper = Path(str(match.original_path))
                reviewed_copy = (
                    planned_destinations.get(str(file_path))
                    if planned_destinations is not None
                    else None
                )
                if reviewed_copy is not None:
                    dest = reviewed_copy
                    if reserved_destinations is not None:
                        reserved_destinations.add(reservation_key(dest))
                else:
                    keeper_destination = (planned_destinations or {}).get(str(keeper))
                    if keeper_destination is None:
                        keeper_destination = self._predict_keeper_destination(
                            keeper,
                            source_root,
                            dest_root,
                            config,
                            rules,
                            classifier,
                        )
                    proposed = copy_destination(
                        keeper_destination,
                        keeper,
                        file_path,
                        source_root,
                        destination_root=dest_root,
                    )
                    if self._already_placed(
                        record, file_path, proposed, config, planned_destinations
                    ):
                        return record
                    reservations = (
                        reserved_destinations if reserved_destinations is not None else set()
                    )
                    dest = reserve_destination(
                        proposed, reservations, source=file_path, companions=companions
                    )

                provenance = contextualize_copy(
                    provenance,
                    destination=dest,
                    destination_root=dest_root,
                    keeper=keeper,
                )
                if not dry_run:
                    self._quarantine_transfer(
                        file_path,
                        dest,
                        source_root,
                        execution,
                        move=not config.copy_instead_of_move,
                        provenance=provenance,
                        unit_id=unit_id,
                    )
                if planned_destinations is not None:
                    planned_destinations[str(file_path)] = dest
                record.update(
                    status="duplicate",
                    dest_path=str(dest),
                    provenance=provenance.model_dump(mode="json"),
                )
                return record

            if junk_reason is not None:
                reviewed_junk = (
                    planned_destinations.get(str(file_path))
                    if planned_destinations is not None
                    else None
                )
                if self._recognise_set_aside(
                    record,
                    file_path,
                    "junk",
                    dest_root,
                    source_root,
                    config,
                    reviewed_junk,
                    planned_destinations,
                ):
                    return record
                dest = self._quarantine_auto(
                    file_path,
                    "junk",
                    dest_root,
                    dry_run,
                    config,
                    source_root,
                    execution,
                    planned_destination=reviewed_junk,
                    unit_id=unit_id,
                )
                if planned_destinations is not None:
                    planned_destinations[str(file_path)] = dest
                record.update(
                    status="junk",
                    dest_path=str(dest),
                    would_be_destination=str(dest),
                    error_message=junk_reason,
                )
                return record

            # Unknown date — quarantined respecting the copy-mode invariant.
            if extracted_date is None:
                reviewed_unknown = (
                    planned_destinations.get(str(file_path))
                    if planned_destinations is not None
                    else None
                )
                if self._recognise_set_aside(
                    record,
                    file_path,
                    "unknown",
                    dest_root,
                    source_root,
                    config,
                    reviewed_unknown,
                    planned_destinations,
                ):
                    return record
                dest = self._quarantine_auto(
                    file_path,
                    "unknown",
                    dest_root,
                    dry_run,
                    config,
                    source_root,
                    execution,
                    planned_destination=reviewed_unknown,
                    unit_id=unit_id,
                )
                if planned_destinations is not None:
                    planned_destinations[str(file_path)] = dest
                record.update(
                    status="unknown_date",
                    dest_path=str(dest),
                    would_be_destination=str(dest),
                )
                return record

            # Future date — the same merged `_undated` destination.
            if DateExtractionService.is_future_date(extracted_date):
                reviewed_future = (
                    planned_destinations.get(str(file_path))
                    if planned_destinations is not None
                    else None
                )
                if self._recognise_set_aside(
                    record,
                    file_path,
                    "future",
                    dest_root,
                    source_root,
                    config,
                    reviewed_future,
                    planned_destinations,
                ):
                    return record
                dest = self._quarantine_auto(
                    file_path,
                    "future",
                    dest_root,
                    dry_run,
                    config,
                    source_root,
                    execution,
                    planned_destination=reviewed_future,
                    unit_id=unit_id,
                )
                if planned_destinations is not None:
                    planned_destinations[str(file_path)] = dest
                record.update(
                    status="future_date",
                    dest_path=str(dest),
                    would_be_destination=str(dest),
                )
                return record

            # Smart Categorization: classify the SOURCE file (it hasn't moved
            # yet) into a topic folder before building the destination. Runs in
            # this worker thread, so model inference never blocks the event loop.
            category: str | None = None
            category_result = CategoryResult(None, 0.0, 0.0)
            if config.categorize_enabled and classifier is not None:
                category_result = planned_category(
                    execution, file_path
                ) or classifier.classify_file(file_path, stop_check(cancel_signal))
                category = category_result.category
            record["category"] = category

            # Extract camera model once; raw value goes to the report, sanitized
            # value is used for the folder name inside _build_dest.
            raw_camera: str | None = None
            if config.camera_subfolder_enabled:
                raw_camera = self._extraction.extract_camera_model(file_path)
                record["camera_model"] = raw_camera

            if config.run_mode == "deduplicate_only":
                # This file is not a duplicate and not junk — those paths return
                # before here — so in this mode it does not move at all. No
                # copy, no move, no journal entry: the input tree is left byte
                # for byte as it was found.
                record["status"] = "kept_in_place"
                record["dest_path"] = None
                return record

            # A frozen plan owns the exact reviewed path, including a keeper
            # promotion and all collision suffixes. Without one, derive and
            # reserve the path exactly as preview does.
            reviewed_final = (
                planned_destinations.get(str(file_path))
                if planned_destinations is not None
                else None
            )
            if reviewed_final is not None:
                planned_final = reviewed_final
                if reserved_destinations is not None:
                    reserved_destinations.add(reservation_key(planned_final))
                initial_dest = initial_transfer_destination(planned_final, file_path)
            else:
                initial_dest, planned_final = self._plan_dest(
                    file_path,
                    extracted_date,
                    source_root,
                    dest_root,
                    config,
                    category,
                    sanitize_path_segment(raw_camera or ""),
                    route_suffix,
                    reserved_destinations,
                    companions,
                )
            dest = initial_dest
            record["would_be_destination"] = str(planned_final)
            if planned_destinations is not None:
                planned_destinations[str(file_path)] = planned_final
            provenance = build_outcome_provenance(
                file_path=file_path,
                source_root=source_root,
                destination=planned_final,
                config=config,
                extraction=result,
                rules=evaluation,
                category=category_result,
                duplicate_evaluated=config.remove_duplicates,
                duplicate_type=match.match_type,
                duplicate_similarity=match.similarity,
                duplicate_of=match.original_path,
                duplicate_evaluation=match.evaluation,
                route_suffix=route_suffix,
                camera=sanitize_path_segment(raw_camera or ""),
                unit_id=unit_id,
                unit_members=(str(file_path),),
            )
            record["provenance"] = provenance.model_dump(mode="json")

            if not dry_run:
                if cancel_signal is not None and cancel_signal.is_set():
                    raise DuplicateCheckCancelled
                if execution is not None:
                    execution.verify_reviewed_destination(
                        file_path,
                        planned_final,
                        unit_id=unit_id,
                    )
                # Destination contents may have changed since planning. Recheck
                # immediately before writing and never open an existing path.
                dest = self._fs.find_available_filename(dest)
                placement = self._place(
                    file_path,
                    dest,
                    kind="copy" if config.copy_instead_of_move else "move",
                    config=config,
                    execution=execution,
                    source_root=source_root,
                    known_sha256=record.get("content_sha256"),
                    unit_id=unit_id,
                    unit_primary_path=unit_primary_path,
                    provenance=provenance,
                )
                dest = placement.destination_path
                record["content_sha256"] = _result_sha256(placement)
                record["commit_method"] = placement.commit_method
                record["source_safety"] = placement.source_safety
                record["preservation_warnings"] = list(placement.warnings)
                record["timestamps_requested_ns"] = placement.requested_metadata.mtime_ns
                record["timestamps_observed_ns"] = placement.observed_metadata.mtime_ns

                # Apply image conversion if configured. Conversion replaces media
                # bytes, so it may only run against a reviewed profile — the
                # policy guard, never a bare config boolean, is the boundary.
                if config.convert_images and is_image(dest):
                    authorization.require("conversion")
                    dest, publication = self._publish_conversion(
                        dest,
                        media="image",
                        operation_id=operation_id,
                        execution=execution,
                        planned_final=planned_final,
                        convert=lambda source, stage: self._conversion.convert_image(
                            source=source,
                            target_format=config.image_format,
                            quality=config.image_quality,
                            preserve_exif=True,
                            output_dir=stage,
                        ),
                        expected_suffix=predicted_image_suffix(dest.suffix, config.image_format),
                    )
                    record_conversion(record, publication)

                # Apply video conversion if configured
                if config.convert_videos and is_video(dest):
                    authorization.require("conversion")
                    dest, publication = self._publish_conversion(
                        dest,
                        media="video",
                        operation_id=operation_id,
                        execution=execution,
                        planned_final=planned_final,
                        convert=lambda source, stage: self._conversion.convert_video(
                            source=source,
                            target_format=config.video_format,
                            quality=config.video_quality,
                            output_dir=stage,
                        ),
                        expected_suffix=predicted_video_suffix(dest.suffix, config.video_format),
                    )
                    record_conversion(record, publication)

                # Conversion/rename planning chooses the final name before any
                # mutation. When conversion already published onto the planned
                # name there is nothing left to do; otherwise move to the
                # reserved name with the same no-clobber promise the
                # publication uses, because `Path.rename` would silently
                # replace a file that appeared after the precheck (C-09).
                if (
                    dest.suffix.casefold() == planned_final.suffix.casefold()
                    and dest != planned_final
                ):
                    dest = promote_no_clobber(dest, self._fs.find_available_filename(planned_final))

                # Override EXIF creation date if configured. This rewrites media
                # bytes, so Organize Only records the correction in the report
                # instead — see the derived-metadata handling below.
                if config.override_metadata:
                    authorization.require("embedded_metadata")
                    dt = datetime(extracted_date.year, extracted_date.month, extracted_date.day)
                    self._metadata.set_creation_date(dest, dt)

                # AI tagging (best-effort) on the final placed file: analyse the
                # content, merge the tags into the record, and optionally embed
                # them into the file itself (EXIF / video metadata / XMP sidecar).
                # Runs before the utime sync (a metadata rewrite changes mtime)
                # and before validation (so a bad write is still caught).
                reviewed_tags = reviewed_ai_tags(execution, file_path)
                if reviewed_tags is not None:
                    record["tags"] = _merge_tags([*record["tags"], *reviewed_tags])
                elif config.ai_tagging_enabled and ai is not None:
                    try:
                        ai_tags = ai.tag_file(dest, stop_check(cancel_signal))
                        if ai_tags:
                            record["tags"] = _merge_tags([*record["tags"], *ai_tags])
                    except InferenceCancelled:
                        logger.info("AI tagging skipped after cancellation", path=str(dest))
                    except Exception as exc:
                        logger.warning("AI tagging step failed", path=str(dest), error=str(exc))
                record["tags_written"] = self._write_derived_tags(
                    dest,
                    record["tags"],
                    config=config,
                    preservation=preservation,
                    authorization=authorization,
                    preserve_tag_sidecar=preserve_tag_sidecar,
                )

                # Filesystem timestamps: Organize Only keeps the originals and
                # reports the derived media date instead of overwriting evidence
                # of when the file was actually created on disk.
                if preservation.preserve_filesystem_timestamps:
                    record["derived_date_applied"] = False
                else:
                    try:
                        extracted_ts = datetime(
                            extracted_date.year,
                            extracted_date.month,
                            extracted_date.day,
                        ).timestamp()
                        os.utime(dest, (extracted_ts, extracted_ts))
                        record["derived_date_applied"] = True
                    except Exception as exc:
                        logger.debug(
                            "Could not set file timestamps", path=str(dest), error=str(exc)
                        )

                # Validate + repair if enabled (skipped entirely when repair_enabled=False)
                if config.repair_enabled:
                    authorization.require("repair")
                    is_valid, err = self._repair.validate_file(dest)
                    if not is_valid:
                        repaired = self._repair.repair_file(dest)
                        if not repaired:
                            dest = self._quarantine(
                                dest, "corrupted", dest_root, False, source_root, execution
                            )
                            record.update(
                                status="corrupted", dest_path=str(dest), error_message=err
                            )
                            return record
                        logger.info("Repaired file after validation failure", path=str(dest))
            else:
                dest = planned_final

            # A suspicious-EXIF file that recovered via a fallback date may have
            # set error_message above — clear it so success records never carry
            # failure evidence (the `suspicious` fields keep the reason).
            record.update(status="success", dest_path=str(dest), error_message=None)

        except (DuplicateCheckCancelled, InferenceCancelled):
            record["status"] = "cancelled"
            return record
        except PlanAuthorizationError as exc:
            record_plan_authorization_failure(
                exc,
                file_path=file_path,
                record=record,
                execution=execution,
                action_id=f"unplanned_{_digest(file_path)}",
            )
            return record
        except IntegrityTransferError as exc:
            record_integrity_transfer_failure(
                exc,
                file_path=file_path,
                record=record,
                execution=execution,
                fallback_action_id=f"integrity_{_digest(file_path)}",
            )
            return record
        except Exception as exc:
            logger.error("Failed to process file", path=str(file_path), error=str(exc))
            if execution is not None:
                execution.emit(
                    "action.issue",
                    phase="sorting",
                    source_path=str(file_path),
                    reason=type(exc).__name__,
                )
            try:
                # Copy mode: quarantine a *copy* — the source must survive even
                # a failed run (the failure may have struck after the file was
                # already placed, in which case the source is all the user has).
                reviewed_failed = (
                    planned_destinations.get(str(file_path))
                    if planned_destinations is not None
                    else None
                )
                if self._recognise_set_aside(
                    record,
                    file_path,
                    "failed",
                    dest_root,
                    source_root,
                    config,
                    reviewed_failed,
                    planned_destinations,
                ):
                    return record
                dest = self._quarantine_auto(
                    file_path,
                    "failed",
                    dest_root,
                    dry_run,
                    config,
                    source_root,
                    execution,
                    planned_destination=reviewed_failed,
                    unit_id=unit_id,
                )
                record.update(
                    status="corrupted",
                    dest_path=str(dest),
                    would_be_destination=str(dest),
                )
            except Exception:
                pass
            record["error_message"] = str(exc)

        return record
