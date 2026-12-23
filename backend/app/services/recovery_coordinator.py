"""Startup recovery as a background step with durable, answerable results.

Proving what an interrupted run left behind means hashing it, which can take
hours on a large library. The application therefore becomes ready first and
recovery runs beside it; until it ends, nothing else may change media, because
a new run could overwrite the evidence recovery is still reading.

A decision recovery cannot take is written down next to the journal it belongs
to. It is asked again after every restart until the evidence settles it
(``resolved``) or a person says they have seen it (``acknowledged``). The two
are different: acknowledging changes no file and proves nothing, it only stops
the interrupted run from holding up new work.
"""

from __future__ import annotations

import contextlib
import json
import os
import threading
from collections.abc import Sequence
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field

from app.core.action_journal import (
    JOURNAL_SUFFIX,
    DurableActionJournal,
    journal_is_closed,
    journal_path,
    list_journals,
    read_journal,
)
from app.core.exceptions import ConflictError, OperationNotFoundError
from app.core.integrity import ActionJournal, utc_now
from app.core.logging_config import get_logger
from app.services.reconciliation import (
    ActionReconciliation,
    ProgressCallback,
    ProtectedRoots,
    RecoveryInterrupted,
    RecoveryOutcome,
    apply_safe_recovery,
    is_protected,
    is_settled,
    reconcile_operation,
)

logger = get_logger(__name__)

RECOVERY_DIRECTORY_NAME = "recovery"
RECOVERY_SUFFIX = ".recovery.json"

RecoveryState = Literal["idle", "running", "completed", "interrupted", "failed"]
DecisionStatus = Literal["unresolved", "acknowledged", "resolved"]
DecisionReason = Literal["needs_decision", "recovery_failed", "authorization_missing"]


class RecoveryArtifact(BaseModel):
    action_id: str
    kind: Literal["original", "result", "stage"]
    path: str
    #: The content matched its authorized hash when it was last measured.
    verified: bool
    #: Another verified copy of the same content was found.
    redundant: bool


class RecoveryDecision(BaseModel):
    """One interrupted operation that recovery could not settle by itself."""

    schema_version: Literal[1] = 1
    operation_id: str
    manifest_id: str
    started_at: datetime
    detected_at: datetime
    state: Literal["reconciliation_required"] = "reconciliation_required"
    status: DecisionStatus = "unresolved"
    reason: DecisionReason = "needs_decision"
    acknowledged_at: datetime | None = None
    resolved_at: datetime | None = None
    unresolved_action_ids: tuple[str, ...] = ()
    artifacts: tuple[RecoveryArtifact, ...] = ()


class AutoResolvedOperation(BaseModel):
    """An interrupted operation this start settled without asking."""

    operation_id: str
    started_at: datetime
    #: ``completed``: everything authorized is verified in place.
    #: ``original_intact``: nothing was published for at least one file, and its
    #: original is verified, so a later run can simply sort it.
    resolution: Literal["completed", "original_intact"]
    #: Leftover staging files that were kept because nothing proved them redundant.
    kept_stages: tuple[str, ...] = ()


class RecoveryStatus(BaseModel):
    state: RecoveryState = "idle"
    #: While true, every start that would change media answers 409. ``failed``
    #: keeps it true until a retry succeeds or a person continues unchecked.
    blocks_mutations: bool = False
    started_at: datetime | None = None
    finished_at: datetime | None = None
    operations_total: int = 0
    operations_checked: int = 0
    #: Files known so far; it grows as each interrupted operation is opened.
    actions_total: int = 0
    actions_checked: int = 0
    acknowledged_operations: list[RecoveryDecision] = Field(default_factory=list)
    auto_resolved_operations: list[AutoResolvedOperation] = Field(default_factory=list)


class RecoveryCoordinator:
    """Owns startup recovery, its progress, and the decisions it leaves open."""

    def __init__(self, state_root: Path, *, protected_roots: ProtectedRoots) -> None:
        self._root = state_root
        # Required, so no caller can forget that references are read-only.
        self._protected_roots = protected_roots
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._status = RecoveryStatus()
        self._pending: tuple[Path, ...] = ()
        self._decisions: dict[str, RecoveryDecision] = {}

    # ---------------------------------------------------------------- #
    # Lifecycle                                                          #
    # ---------------------------------------------------------------- #

    def start(self) -> None:
        """Find interrupted work and, if there is any, settle it in the background.

        Only the end of each journal is read here, so this stays quick however
        large the interrupted run was. It returns with mutations already blocked
        when there is something to check: no request can slip in between.
        """
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            if self._status.state == "running":
                return
            self._stop.clear()
            self._decisions = {}
            self._status = RecoveryStatus(
                state="running", blocks_mutations=True, started_at=utc_now()
            )
        # Listed without the lock: a slow volume must not stall status requests.
        try:
            pending = self._find_pending()
        except Exception:
            # Startup must never fail because of this step, but what it would
            # have found is unknown, so nothing may change media either.
            logger.warning("Could not scan for interrupted operations", exc_info=True)
            with self._lock:
                self._status = RecoveryStatus(
                    state="failed", blocks_mutations=True, finished_at=utc_now()
                )
            return
        with self._lock:
            self._pending = pending
            if not self._pending:
                self._status = RecoveryStatus(state="completed", finished_at=utc_now())
                return
            self._status = RecoveryStatus(
                state="running",
                blocks_mutations=True,
                started_at=utc_now(),
                operations_total=len(self._pending),
            )
            # A daemon thread, not the shared executor: a read that hangs on a
            # disconnected volume must not keep the process from exiting. Being
            # killed is the same as a crash, which is what the journal is for.
            self._thread = threading.Thread(
                target=self._run, name="mediasorter-recovery", daemon=True
            )
            self._thread.start()

    def retry(self) -> RecoveryStatus:
        """Repeat a check that failed; anything else is left as it is.

        Media changes stay blocked from the failure until here, so no journal
        found now can belong to an operation that is still running.
        """
        with self._lock:
            failed = self._status.state == "failed" and self._status.blocks_mutations
        if failed:
            self.start()
        return self.status()

    def continue_unchecked(self) -> RecoveryStatus:
        """Let a person go on although the check failed. No file changes.

        Only for this process: every journal stays as it is, so the next start
        checks, and if necessary asks, again.
        """
        with self._lock:
            if self._status.state == "failed" and self._status.blocks_mutations:
                logger.warning("Continuing without the check for interrupted operations")
                self._status.blocks_mutations = False
        return self.status()

    def stop(self, timeout: float = 3.0) -> None:
        """Ask a running recovery to stop; its open journals continue next start."""
        self._stop.set()
        thread = self._thread
        if thread is not None:
            thread.join(timeout)

    def wait(self, timeout: float | None = None) -> bool:
        """Block until recovery ends. True when it is no longer running."""
        thread = self._thread
        if thread is not None:
            thread.join(timeout)
        return not self.status().blocks_mutations

    # ---------------------------------------------------------------- #
    # State                                                              #
    # ---------------------------------------------------------------- #

    def status(self) -> RecoveryStatus:
        with self._lock:
            return self._status.model_copy(
                update={
                    "acknowledged_operations": self._with_status("acknowledged"),
                    "auto_resolved_operations": list(self._status.auto_resolved_operations),
                }
            )

    def unresolved(self) -> list[RecoveryDecision]:
        with self._lock:
            return self._with_status("unresolved")

    def require_finished(self) -> None:
        """Refuse a media mutation while recovery still reads the evidence."""
        with self._lock:
            status = self._status
            if not status.blocks_mutations:
                return
            if status.state == "failed":
                raise ConflictError(
                    "MediaSorter could not check whether an earlier run was interrupted. "
                    "Repeat the check, or continue without it, before changing files.",
                    details={"reason": "recovery_check_failed"},
                )
            raise ConflictError(
                "MediaSorter is still checking an interrupted run. "
                "Changes to files can start when that has finished.",
                details={
                    "reason": "recovery_in_progress",
                    "operations_total": status.operations_total,
                    "operations_checked": status.operations_checked,
                    "actions_total": status.actions_total,
                    "actions_checked": status.actions_checked,
                },
            )

    def acknowledge(self, operation_id: str) -> RecoveryDecision:
        """Record that a person has seen this interrupted run. No file changes."""
        with self._lock:
            found = [
                item
                for item in self._decisions.values()
                if item.operation_id == operation_id and item.status != "resolved"
            ]
            if not found:
                raise OperationNotFoundError(operation_id)
            for item in found:
                if item.status == "unresolved":
                    self._save_or_hold(
                        item.model_copy(
                            update={"status": "acknowledged", "acknowledged_at": utc_now()}
                        )
                    )
            return self._decisions[found[0].manifest_id]

    def _with_status(self, status: DecisionStatus) -> list[RecoveryDecision]:
        return [item for item in self._decisions.values() if item.status == status]

    # ---------------------------------------------------------------- #
    # Recovery                                                           #
    # ---------------------------------------------------------------- #

    def _find_pending(self) -> tuple[Path, ...]:
        """Open journals, plus closed ones whose decision is still outstanding."""
        pending: list[Path] = []
        for path in list_journals(self._root):
            try:
                decision = self._load(path)
                closed = journal_is_closed(path)
            except (OSError, ValueError) as exc:
                # Unreadable is not settled: examine it, and nothing else less.
                logger.warning("Unreadable recovery record", path=str(path), error=str(exc))
                pending.append(path)
                continue
            if decision is not None and decision.status != "resolved":
                with self._lock:
                    self._decisions[decision.manifest_id] = decision
            if not closed or (decision is not None and decision.status == "unresolved"):
                pending.append(path)
        return tuple(pending)

    def _run(self) -> None:
        state: RecoveryState = "completed"
        try:
            for path in self._pending:
                try:
                    self._settle(path)
                except RecoveryInterrupted:
                    raise
                except Exception:
                    # One unreadable or failing operation must not hide the rest.
                    logger.warning(
                        "Could not recover an interrupted operation",
                        journal=str(path),
                        exc_info=True,
                    )
                    self._keep_failure(path)
                with self._lock:
                    self._status.operations_checked += 1
        except RecoveryInterrupted:
            state = "interrupted"
        except Exception:
            logger.warning("Recovery of interrupted operations failed", exc_info=True)
            state = "failed"
        finally:
            with self._lock:
                self._status.state = state
                self._status.finished_at = utc_now()
                # An interrupted recovery only happens while the process stops;
                # nothing may start in what is left of it. A failed one has left
                # operations unexamined, which a person has to know first.
                self._status.blocks_mutations = state != "completed"

    def _settle(self, path: Path) -> None:
        journal = read_journal(path)
        if journal.state == "active":
            self._recover(path, journal)
        else:
            self._reconsider(journal)

    def _recover(self, path: Path, journal: ActionJournal) -> None:
        """Apply the cleanup an interrupted run already justifies."""
        report = reconcile_operation(
            self._root,
            journal,
            should_stop=self._stop.is_set,
            on_progress=self._progress(),
        )
        if report is None:
            if journal.entries:
                self._keep(journal, reason="authorization_missing")
                return
            # Not one action was ever authorized, so no file was touched.
            reopened = DurableActionJournal.reopen(path)
            try:
                reopened.finish("cancelled")
            finally:
                reopened.close()
            return

        def keep_open_decisions(outcome: RecoveryOutcome) -> None:
            # Before the journal closes: a closed journal without a stored
            # decision would be a question nobody ever asks again.
            unresolved = set(outcome.unresolved_actions)
            if outcome.journal_unwritable:
                # Nothing could be concluded, not even what looks settled. The
                # next start finds the journal open and tries again.
                self._keep(
                    journal,
                    actions=[item for item in outcome.actions if not is_settled(item)],
                    reason="recovery_failed",
                )
            elif unresolved:
                self._keep(
                    journal,
                    actions=[item for item in outcome.actions if item.action_id in unresolved],
                )

        outcome = apply_safe_recovery(
            self._root,
            report,
            should_stop=self._stop.is_set,
            before_close=keep_open_decisions,
            protected_roots=self._protected_roots,
        )
        logger.info(
            "Reconciled interrupted operation",
            operation_id=report.operation_id,
            recovery_state=report.recovery_state,
            discarded_stages=len(outcome.discarded_stages),
            kept_stages=len(outcome.kept_stages),
            removed_sources=len(outcome.removed_sources),
            unresolved=len(outcome.unresolved_actions),
        )
        if outcome.unresolved_actions:
            return
        self._resolve(journal.manifest_id)
        with self._lock:
            self._status.auto_resolved_operations.append(
                AutoResolvedOperation(
                    operation_id=journal.operation_id,
                    started_at=journal.created_at,
                    resolution=(
                        "completed" if outcome.journal_state == "completed" else "original_intact"
                    ),
                    kept_stages=tuple(str(stage) for stage in outcome.kept_stages),
                )
            )

    def _reconsider(self, journal: ActionJournal) -> None:
        """Measure an earlier decision again. This never changes a file.

        Its journal is closed, so there is no timeline left to authorize a
        cleanup. The files may have settled the question themselves meanwhile.
        """
        with self._lock:
            stored = self._decisions.get(journal.manifest_id)
        # Without a readable decision nobody knows which files it was about.
        only = frozenset(stored.unresolved_action_ids) if stored is not None else None
        report = reconcile_operation(
            self._root,
            journal,
            only=only,
            should_stop=self._stop.is_set,
            on_progress=self._progress(),
        )
        if report is None:
            self._keep(journal, reason="authorization_missing")
            return
        open_items = [
            item
            for item in report.actions
            if not is_settled(item)
            # A redundant copy inside a reference was left for a person to remove.
            or any(is_protected(stage, self._protected_roots) for stage in item.verified_stages)
        ]
        if open_items:
            self._keep(journal, actions=open_items)
            return
        logger.info("Interrupted operation settled itself", operation_id=journal.operation_id)
        self._resolve(journal.manifest_id)

    def _progress(self) -> ProgressCallback:
        """Add one operation's own count to the totals of the whole recovery."""
        reported = (0, 0)

        def report(checked: int, total: int) -> None:
            nonlocal reported
            with self._lock:
                self._status.actions_checked += checked - reported[0]
                self._status.actions_total += total - reported[1]
            reported = (checked, total)

        return report

    # ---------------------------------------------------------------- #
    # Decisions                                                          #
    # ---------------------------------------------------------------- #

    def _keep(
        self,
        journal: ActionJournal,
        *,
        actions: Sequence[ActionReconciliation] = (),
        reason: DecisionReason = "needs_decision",
    ) -> None:
        self._remember(
            RecoveryDecision(
                operation_id=journal.operation_id,
                manifest_id=journal.manifest_id,
                started_at=journal.created_at,
                detected_at=utc_now(),
                reason=reason,
                unresolved_action_ids=tuple(item.action_id for item in actions),
                artifacts=tuple(artifact for item in actions for artifact in _artifacts(item)),
            )
        )

    def _keep_failure(self, path: Path) -> None:
        """Surface an operation recovery could not even examine."""
        now = utc_now()
        name = path.name.removesuffix(JOURNAL_SUFFIX)
        with self._lock:
            earlier = self._decisions.get(name)
        if earlier is not None and earlier.artifacts:
            return  # What is already known says more than "could not be checked".
        decision = RecoveryDecision(
            operation_id=name,
            manifest_id=name,
            started_at=now,
            detected_at=now,
            reason="recovery_failed",
        )
        with contextlib.suppress(OSError, ValueError):
            journal = read_journal(path)
            decision = decision.model_copy(
                update={
                    "operation_id": journal.operation_id,
                    "manifest_id": journal.manifest_id,
                    "started_at": journal.created_at,
                }
            )
        try:
            self._remember(decision)
        except OSError as exc:
            # In memory for now; the next start examines the operation again.
            logger.warning("Could not store recovery decision", error=str(exc))
            with self._lock:
                self._decisions[decision.manifest_id] = decision

    def _save_or_hold(self, decision: RecoveryDecision) -> None:
        """Save an answer; if storage refuses, keep it until the next start.

        Refusing the answer would leave a person with a question they cannot
        get past. Losing it at a restart only means being asked again.
        """
        try:
            self._save(decision)
        except OSError as exc:
            logger.warning("Could not store recovery decision", error=str(exc))
            self._decisions[decision.manifest_id] = decision

    def _remember(self, decision: RecoveryDecision) -> None:
        """Keep a decision open, without asking again about what was acknowledged."""
        with self._lock:
            earlier = self._decisions.get(decision.manifest_id)
            if earlier is not None:
                kept: dict[str, Any] = {"detected_at": earlier.detected_at}
                if (
                    earlier.status == "acknowledged"
                    and earlier.reason == decision.reason
                    and set(decision.unresolved_action_ids) <= set(earlier.unresolved_action_ids)
                ):
                    kept |= {
                        "status": "acknowledged",
                        "acknowledged_at": earlier.acknowledged_at,
                    }
                decision = decision.model_copy(update=kept)
            self._save(decision)

    def _resolve(self, manifest_id: str) -> None:
        with self._lock:
            decision = self._decisions.get(manifest_id)
            if decision is not None:
                self._save(
                    decision.model_copy(update={"status": "resolved", "resolved_at": utc_now()})
                )

    # ---------------------------------------------------------------- #
    # Storage                                                            #
    # ---------------------------------------------------------------- #

    def _path_for(self, journal: Path) -> Path:
        name = journal.name.removesuffix(JOURNAL_SUFFIX)
        return self._root / RECOVERY_DIRECTORY_NAME / f"{name}{RECOVERY_SUFFIX}"

    def _load(self, journal: Path) -> RecoveryDecision | None:
        path = self._path_for(journal)
        try:
            return RecoveryDecision.model_validate_json(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return None

    def _save(self, decision: RecoveryDecision) -> None:
        """Replace the stored decision atomically, then the one in memory."""
        path = self._path_for(journal_path(self._root, decision.manifest_id))
        temporary = path.with_name(f".{path.name}.tmp")
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            with temporary.open("w", encoding="utf-8", newline="\n") as handle:
                handle.write(json.dumps(decision.model_dump(mode="json"), indent=2))
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, path)
        except OSError:
            temporary.unlink(missing_ok=True)
            raise
        self._decisions[decision.manifest_id] = decision


def _artifacts(item: ActionReconciliation) -> list[RecoveryArtifact]:
    staged = bool(item.verified_stages)
    artifacts = [
        RecoveryArtifact(
            action_id=f"{item.action_id}:source",
            kind="original",
            path=str(item.source_path),
            verified=item.source_matches_manifest,
            redundant=item.destination_verified or staged,
        ),
        RecoveryArtifact(
            action_id=f"{item.action_id}:destination",
            kind="result",
            path=str(item.destination_path),
            verified=item.destination_verified,
            redundant=item.source_matches_manifest or staged,
        ),
    ]
    artifacts.extend(
        RecoveryArtifact(
            action_id=f"{item.action_id}:stage:{index}",
            kind="stage",
            path=str(path),
            verified=True,
            redundant=item.destination_verified or item.source_matches_manifest,
        )
        for index, path in enumerate(item.verified_stages)
    )
    artifacts.extend(
        RecoveryArtifact(
            action_id=f"{item.action_id}:stage-unverified:{index}",
            kind="stage",
            path=str(path),
            verified=False,
            redundant=False,
        )
        for index, path in enumerate(item.unverified_stages)
    )
    return artifacts
