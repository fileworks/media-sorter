"""Startup classification of artifacts left behind by an interrupted operation.

Reconciliation reads what was authorized (the manifest) and how far execution
got (the journal), then measures what is actually on disk. It never guesses:
every classification is backed by a hash comparison, and the only artifact it
is ever allowed to delete is a stage whose content is already published at the
verified destination. Anything it cannot prove is preserved for the user.
"""

from __future__ import annotations

import stat
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Literal

from app.core.action_journal import (
    DurableActionJournal,
    JournalDurabilityError,
    journal_path,
    read_manifest,
    read_manifest_actions,
    unresolved_journals,
)
from app.core.events import EventRecorder, structlog_sink
from app.core.exceptions import IntegrityTransferError, MediaSortException
from app.core.integrity import (
    ActionJournal,
    ActionStage,
    MutationManifest,
    MutationManifestAction,
)
from app.core.logging_config import get_logger
from app.core.root_guard import ProtectedRootError, is_within
from app.services.verified_transfer import stage_glob, stream_sha256, unlink_revalidated_pair

logger = get_logger(__name__)

Classification = Literal[
    "completed",
    "redundant_verified_copies",
    "stage_recoverable",
    "resumable",
    "ambiguous",
]
RecoveryAction = Literal[
    "none",
    "remove_verified_source",
    "promote_stage",
    "retry",
    "manual_review",
]

#: Journal stages that prove the destination commit reached stable storage, and
#: therefore that removing the source was already authorized.
_COMMIT_PROVEN_STAGES: frozenset[ActionStage] = frozenset(
    {"committed", "journal_durable", "source_removing"}
)

#: Stages after which that authorization is spent. ``terminal`` says a run or an
#: earlier recovery *concluded* the action, including by leaving it for a person,
#: so it proves nothing about the commit. After ``source_removed`` a file at the
#: source path is a new one that nobody authorized removing.
_REMOVAL_CONCLUDED_STAGES: frozenset[ActionStage] = frozenset({"source_removed", "terminal"})


@dataclass(frozen=True)
class JournalEvidence:
    """What the journal durably says about one action's publication."""

    commit_attempted: bool = False
    commit_recorded: bool = False
    #: A run or an earlier recovery already finished with this action.
    concluded: bool = False

    @property
    def removal_authorized(self) -> bool:
        """The commit is durable and its source removal is still outstanding."""
        return self.commit_recorded and not self.concluded


@dataclass(frozen=True)
class ActionReconciliation:
    action_id: str
    classification: Classification
    recommended: RecoveryAction
    source_path: Path
    destination_path: Path
    source_present: bool
    source_matches_manifest: bool
    destination_verified: bool
    destination_present: bool
    last_journal_stage: ActionStage | None
    verified_stages: tuple[Path, ...] = ()
    unverified_stages: tuple[Path, ...] = ()
    journal: JournalEvidence = field(default_factory=lambda: JournalEvidence())
    #: Filesystem identity the verified destination had while it was hashed.
    destination_identity: tuple[int, ...] | None = None

    @property
    def nothing_published(self) -> bool:
        """The destination is absent and was never recorded as published.

        A missing folder proves nothing once a commit was attempted: it is also
        what a disconnected destination volume looks like.
        """
        return (
            not self.destination_present
            and not self.journal.commit_recorded
            and (not self.journal.commit_attempted or self.destination_path.parent.is_dir())
        )

    @property
    def has_verified_copy(self) -> bool:
        return (
            self.destination_verified or self.source_matches_manifest or bool(self.verified_stages)
        )


@dataclass(frozen=True)
class ReconciliationReport:
    journal_id: str
    manifest_id: str
    operation_id: str
    actions: tuple[ActionReconciliation, ...]

    @property
    def recovery_state(self) -> Literal["none", "available", "required"]:
        if any(item.classification == "ambiguous" for item in self.actions):
            return "required"
        if all(item.recommended == "none" for item in self.actions):
            return "none"
        return "available"


@dataclass
class RecoveryOutcome:
    manifest_id: str
    discarded_stages: list[Path] = field(default_factory=list)
    removed_sources: list[Path] = field(default_factory=list)
    unresolved_actions: list[str] = field(default_factory=list)
    #: Leftover stages that were kept because nothing proved them redundant.
    kept_stages: list[Path] = field(default_factory=list)
    #: The last measured state of every action, which may differ from the report.
    actions: tuple[ActionReconciliation, ...] = ()
    journal_state: Literal["completed", "cancelled", "reconciliation_required"] = "completed"
    #: The journal could not be continued, so nothing was cleaned up or closed.
    journal_unwritable: bool = False


class RecoveryInterrupted(RuntimeError):
    """Recovery was asked to stop; the journal stays open for the next start."""


StopCheck = Callable[[], bool]
#: Receives ``(actions checked, actions known)`` for one operation.
ProgressCallback = Callable[[int, int], None]
#: The reference folders configured *now*; asked again before every removal.
ProtectedRoots = Callable[[], Sequence[Path]]


def reconcile_pending_operations(root: Path) -> tuple[ReconciliationReport, ...]:
    """Classify every operation that never reached a terminal journal state."""
    reports: list[ReconciliationReport] = []
    for journal in unresolved_journals(root):
        report = reconcile_operation(root, journal)
        if report is not None:
            reports.append(report)
    return tuple(reports)


def reconcile_operation(
    root: Path,
    journal: ActionJournal,
    *,
    only: frozenset[str] | None = None,
    should_stop: StopCheck | None = None,
    on_progress: ProgressCallback | None = None,
) -> ReconciliationReport | None:
    """Classify one operation, or ``None`` without authorization.

    *only* limits the measurement to the named actions.
    """
    actions = tuple(
        action
        for action in _authorized_actions(root, journal)
        if only is None or action.action_id in only
    )
    if not actions:
        logger.warning(
            "Interrupted operation has no stored authorization; leaving artifacts untouched",
            manifest_id=journal.manifest_id,
            operation_id=journal.operation_id,
        )
        return None
    return reconcile_journal(journal, actions, should_stop=should_stop, on_progress=on_progress)


def _authorized_actions(
    root: Path,
    journal: ActionJournal,
) -> tuple[MutationManifestAction, ...]:
    """Read authorization from a whole manifest or a streaming action log."""
    manifest = read_manifest(root, journal.manifest_id)
    if manifest is not None:
        return manifest.actions
    return read_manifest_actions(root, journal.operation_id)


def reconcile_journal(
    journal: ActionJournal,
    actions: MutationManifest | Sequence[MutationManifestAction],
    *,
    should_stop: StopCheck | None = None,
    on_progress: ProgressCallback | None = None,
) -> ReconciliationReport:
    """Classify each authorized action against what survives on disk."""
    authorized = actions.actions if isinstance(actions, MutationManifest) else tuple(actions)
    last_stages = _last_stage_by_action(journal)
    evidence = _journal_evidence(journal)
    measured: list[ActionReconciliation] = []
    if on_progress is not None:
        on_progress(0, len(authorized))
    for action in authorized:
        measured.append(
            _reconcile_action(
                action,
                last_stages.get(action.action_id),
                evidence.get(action.action_id, JournalEvidence()),
                should_stop=should_stop,
            )
        )
        if on_progress is not None:
            on_progress(len(measured), len(authorized))
    return ReconciliationReport(
        journal_id=journal.journal_id,
        manifest_id=journal.manifest_id,
        operation_id=journal.operation_id,
        actions=tuple(measured),
    )


def apply_safe_recovery(
    root: Path,
    report: ReconciliationReport,
    *,
    should_stop: StopCheck | None = None,
    before_close: Callable[[RecoveryOutcome], None] | None = None,
    protected_roots: ProtectedRoots = tuple,
) -> RecoveryOutcome:
    """Perform only the cleanup the evidence already justifies.

    A stage is discarded only when it and the destination both hash to the
    authorized content. A source is removed only when the destination is
    verified *and* the journal recorded the commit, so an interruption before
    that record leaves both copies for the user to decide about. Nothing inside
    one of the *protected_roots* is removed at all.

    *before_close* sees the outcome while the journal is still open, so what a
    person has to decide can be made durable before the operation is closed. It
    also sees the outcome of a journal that cannot be written.
    An exception leaves the journal open: an unfinished recovery must be
    retried at the next start, never recorded as a concluded operation.
    """
    outcome = RecoveryOutcome(manifest_id=report.manifest_id, actions=report.actions)
    events = EventRecorder(report.operation_id, sink=structlog_sink(logger))
    events.emit(
        "recovery.scanned",
        phase="recovery",
        actions=len(report.actions),
        recovery_state=report.recovery_state,
    )
    path = journal_path(root, report.manifest_id)
    try:
        journal = DurableActionJournal.reopen(path)
    except (JournalDurabilityError, OSError, ValueError) as exc:
        logger.warning("Cannot reopen journal for recovery", journal=str(path), error=str(exc))
        outcome.journal_state = "reconciliation_required"
        outcome.unresolved_actions = [item.action_id for item in report.actions]
        outcome.journal_unwritable = True
        if before_close is not None:
            before_close(outcome)
        return outcome

    # Read from the stored authorization rather than the report: the report is
    # the thing that may be stale, so checking it against itself proves nothing.
    durable = _journal_evidence(journal.snapshot())
    current: list[ActionReconciliation] = []
    not_executed = False
    try:
        authorized = {action.action_id: action for action in _authorized_by_id(root, report)}
        for reported in report.actions:
            if should_stop is not None and should_stop():
                raise RecoveryInterrupted("recovery was asked to stop")
            reported = _with_durable_evidence(reported, durable.get(reported.action_id))
            action = authorized.get(reported.action_id)
            journal.record(
                reported.action_id,
                "reconciling",
                source_safety=_safety_of(reported),
                diagnostic_code=reported.classification,
            )
            item, resolved = _recover_action(
                action,
                reported,
                outcome,
                should_stop=should_stop,
                protected_roots=protected_roots,
            )
            current.append(item)
            if not resolved:
                outcome.unresolved_actions.append(item.action_id)
            elif not item.destination_verified:
                not_executed = True
            events.emit(
                "recovery.reconciled" if resolved else "recovery.review_required",
                action_id=item.action_id,
                phase="recovery",
                classification=item.classification,
                recommended=item.recommended,
                destination_path=str(item.destination_path),
            )
            journal.record(
                item.action_id,
                "terminal",
                source_safety=_safety_of(item),
                diagnostic_code=item.classification,
            )
        outcome.actions = tuple(current)
        if outcome.unresolved_actions:
            outcome.journal_state = "reconciliation_required"
        elif not_executed:
            # Nothing is wrong and nothing was published for some actions: the
            # run simply stopped early, which is not a completed operation.
            outcome.journal_state = "cancelled"
        if before_close is not None:
            before_close(outcome)
        journal.finish(outcome.journal_state)
    finally:
        journal.close()
    events.conclude(
        "completed" if outcome.journal_state == "completed" else "partial",
        discarded_stages=len(outcome.discarded_stages),
        removed_sources=len(outcome.removed_sources),
    )
    return outcome


def _with_durable_evidence(
    item: ActionReconciliation, evidence: JournalEvidence | None
) -> ActionReconciliation:
    """Rest the action on the reopened journal instead of the report's copy of it."""
    evidence = evidence or JournalEvidence()
    if item.recommended == "remove_verified_source" and not evidence.removal_authorized:
        return replace(item, journal=evidence, recommended="manual_review")
    return replace(item, journal=evidence)


def is_settled(item: ActionReconciliation) -> bool:
    """Whether this measurement alone leaves nothing for a person to decide."""
    if item.destination_verified:
        return item.classification == "completed" and not item.unverified_stages
    return item.source_matches_manifest and item.nothing_published


def _recover_action(
    action: MutationManifestAction | None,
    item: ActionReconciliation,
    outcome: RecoveryOutcome,
    *,
    should_stop: StopCheck | None,
    protected_roots: ProtectedRoots,
) -> tuple[ActionReconciliation, bool]:
    """Clean up one action and say whether nothing about it is left to decide.

    C-08: the report can be arbitrarily old by the time it is applied, so a
    sync client, a restore or a user may have changed what it describes. Every
    conclusion below rests on a fresh measurement, not only destructive ones.
    """
    if action is None:
        # Without its authorization nothing about this action can be proven.
        outcome.kept_stages.extend((*item.verified_stages, *item.unverified_stages))
        return replace(item, classification="ambiguous", recommended="manual_review"), False

    if item.destination_verified:
        destructive = bool(item.verified_stages) or item.recommended == "remove_verified_source"
        unchanged = (
            _destination_still_verified(action, item, should_stop=should_stop)
            if destructive
            else item.destination_identity is not None
            and _identity(item.destination_path) == item.destination_identity
        )
        if not unchanged:
            drifted = _reconcile_action(
                action,
                item.last_journal_stage,
                item.journal,
                should_stop=should_stop,
            )
            if destructive or not drifted.destination_verified:
                logger.warning(
                    "Destination no longer matches its authorization; keeping every artifact",
                    action_id=item.action_id,
                    destination=str(item.destination_path),
                )
                outcome.kept_stages.extend((*drifted.verified_stages, *drifted.unverified_stages))
                return drifted, False
            item = drifted
        kept = _discard(
            item, action, outcome, should_stop=should_stop, protected_roots=protected_roots
        )
        # A stage whose bytes differ from the authorization may hold the only
        # copy of something. A verified destination says nothing about it.
        outcome.kept_stages.extend(item.unverified_stages)
        open_stages = bool(kept or item.unverified_stages)
        if kept:
            # Something moved meanwhile; describe what is there now.
            item = _reconcile_action(
                action, item.last_journal_stage, item.journal, should_stop=should_stop
            )
            if not item.destination_verified:
                return item, False
        if item.recommended == "remove_verified_source":
            # A destination-only match is not destructive authority. The source
            # may have been rewritten after the journal was written.
            removed = (
                not _is_protected(item.source_path, protected_roots)
                and _source_still_verified(action, item, should_stop=should_stop)
                and _remove(action, item, outcome, protected_roots=protected_roots)
            )
            return item, removed and not open_stages
        return item, item.recommended == "none" and not open_stages

    if (
        item.source_matches_manifest
        and item.nothing_published
        and not _exists(item.destination_path)
        and _source_still_verified(action, item, should_stop=should_stop)
    ):
        # The original is intact and nothing was published, so there is nothing
        # to decide. A leftover stage stays on disk; the original supersedes it.
        outcome.kept_stages.extend((*item.verified_stages, *item.unverified_stages))
        return item, True
    outcome.kept_stages.extend((*item.verified_stages, *item.unverified_stages))
    return item, False


def _reconcile_action(
    action: MutationManifestAction,
    last_stage: ActionStage | None,
    evidence: JournalEvidence,
    *,
    should_stop: StopCheck | None = None,
) -> ActionReconciliation:
    source = Path(action.source.observed_path)
    destination = Path(action.destination_path)
    source_present, source_matches = _content_state(source, action, should_stop=should_stop)
    identity = _identity(destination)
    destination_present, destination_verified = _content_state(
        destination, action, should_stop=should_stop
    )
    verified_stages, unverified_stages = _classify_stages(
        destination, action, should_stop=should_stop
    )
    removes_source = action.effects.source == "remove_after_verification"

    classification: Classification
    recommended: RecoveryAction
    if destination_verified:
        if removes_source and source_present:
            classification = "redundant_verified_copies"
            recommended = (
                "remove_verified_source" if evidence.removal_authorized else "manual_review"
            )
        else:
            classification = "completed"
            recommended = "none"
    elif destination_present:
        classification = "ambiguous"
        recommended = "manual_review"
    elif verified_stages:
        classification = "stage_recoverable"
        recommended = "promote_stage"
    elif source_matches:
        classification = "resumable"
        recommended = "retry"
    else:
        classification = "ambiguous"
        recommended = "manual_review"

    return ActionReconciliation(
        action_id=action.action_id,
        classification=classification,
        recommended=recommended,
        source_path=source,
        destination_path=destination,
        source_present=source_present,
        source_matches_manifest=source_matches,
        destination_present=destination_present,
        destination_verified=destination_verified,
        last_journal_stage=last_stage,
        verified_stages=verified_stages,
        unverified_stages=unverified_stages,
        journal=evidence,
        destination_identity=identity,
    )


def _destination_still_verified(
    action: MutationManifestAction,
    item: ActionReconciliation,
    *,
    should_stop: StopCheck | None = None,
) -> bool:
    """Re-measure the destination against its stored authorization."""
    present, matches = _content_state(item.destination_path, action, should_stop=should_stop)
    return present and matches


def _source_still_verified(
    action: MutationManifestAction,
    item: ActionReconciliation,
    *,
    should_stop: StopCheck | None = None,
) -> bool:
    """Require the source to still be the reviewed bytes before relying on it."""
    present, matches = _content_state(item.source_path, action, should_stop=should_stop)
    return present and matches


def _identity(path: Path) -> tuple[int, ...] | None:
    """What a stat can say about one regular file, or ``None``."""
    try:
        observed = path.lstat()
    except OSError:
        return None
    if not stat.S_ISREG(observed.st_mode):
        return None
    return (
        observed.st_dev,
        observed.st_ino,
        observed.st_size,
        observed.st_mtime_ns,
        observed.st_ctime_ns,
    )


def _exists(path: Path) -> bool:
    """Whether anything at all occupies this name, including a broken link."""
    try:
        path.lstat()
    except FileNotFoundError:
        return False
    except OSError:
        return True  # Unreadable is not the same as absent.
    return True


def _authorized_by_id(
    root: Path, report: ReconciliationReport
) -> tuple[MutationManifestAction, ...]:
    manifest = read_manifest(root, report.manifest_id)
    if manifest is not None:
        return manifest.actions
    return read_manifest_actions(root, report.operation_id)


#: Stage names written before the name carried its owning action (C-08).
_LEGACY_STAGE_GLOB = ".*.ms-stage-*.tmp"


def _content_state(
    path: Path,
    action: MutationManifestAction,
    *,
    should_stop: StopCheck | None = None,
) -> tuple[bool, bool]:
    """Return ``(present, matches the authorized content)`` for one path."""

    def check(_done: int, _total: int) -> None:
        if should_stop is not None and should_stop():
            raise RecoveryInterrupted("recovery was asked to stop")

    try:
        if not path.is_file() or path.is_symlink():
            return path.exists() or path.is_symlink(), False
        if path.stat().st_size != action.expected_size_bytes:
            return True, False
        observed, _size = stream_sha256(path, on_progress=check)
    except (OSError, ValueError):
        return path.exists(), False
    return True, observed == action.expected_sha256


def _classify_stages(
    destination: Path,
    action: MutationManifestAction,
    *,
    should_stop: StopCheck | None = None,
) -> tuple[tuple[Path, ...], tuple[Path, ...]]:
    verified: list[Path] = []
    unverified: list[Path] = []
    try:
        # C-08: this globbed `.*.ms-stage-*.tmp`, every action's stage in the
        # directory. A verified action then discarded them all, including
        # another action's leftover — which may be that action's only surviving
        # copy if its source was already removed. Scoped to the owning action.
        candidates = sorted(destination.parent.glob(stage_glob(action.action_id)))
    except OSError:
        return (), ()
    for candidate in candidates:
        _present, matches = _content_state(candidate, action, should_stop=should_stop)
        (verified if matches else unverified).append(candidate)

    # Stages written before the name carried an owner cannot be attributed by
    # name. Content is the only evidence left, so one is adopted *only* when it
    # hashes to this action's authorized content — never merely because it sits
    # in the same directory, which is the mistake being fixed above.
    try:
        legacy = sorted(destination.parent.glob(_LEGACY_STAGE_GLOB))
    except OSError:
        return tuple(verified), tuple(unverified)
    for candidate in legacy:
        if candidate in verified or candidate in unverified:
            continue
        _present, matches = _content_state(candidate, action, should_stop=should_stop)
        if matches:
            verified.append(candidate)
    return tuple(verified), tuple(unverified)


def _last_stage_by_action(journal: ActionJournal) -> dict[str, ActionStage]:
    stages: dict[str, ActionStage] = {}
    for entry in journal.entries:
        stages[entry.action_id] = entry.stage
    return stages


def _journal_evidence(journal: ActionJournal) -> dict[str, JournalEvidence]:
    evidence: dict[str, JournalEvidence] = {}
    for entry in journal.entries:
        known = evidence.get(entry.action_id, JournalEvidence())
        if entry.stage == "committing":
            known = replace(known, commit_attempted=True)
        elif entry.stage in _COMMIT_PROVEN_STAGES:
            known = replace(known, commit_attempted=True, commit_recorded=True)
        elif entry.stage in _REMOVAL_CONCLUDED_STAGES:
            known = replace(known, concluded=True)
        evidence[entry.action_id] = known
    return evidence


def _safety_of(
    item: ActionReconciliation,
) -> Literal[
    "destination_verified",
    "redundant_verified_copies",
    "source_retained",
    "ambiguous",
]:
    if item.destination_verified and item.source_present:
        return "redundant_verified_copies"
    if item.destination_verified:
        return "destination_verified"
    if item.source_matches_manifest:
        return "source_retained"
    return "ambiguous"


def _is_protected(path: Path, protected_roots: ProtectedRoots) -> bool:
    """Whether removing *path* could change a reference; unknown counts as yes."""
    try:
        protected = any(is_within(root, path) for root in protected_roots())
    except (OSError, RuntimeError, ValueError, MediaSortException) as exc:
        logger.warning("Could not check reference folders", path=str(path), error=str(exc))
        return True
    if protected:
        logger.warning("Kept a file inside a protected reference", path=str(path))
    return protected


def _discard(
    item: ActionReconciliation,
    action: MutationManifestAction,
    outcome: RecoveryOutcome,
    *,
    should_stop: StopCheck | None = None,
    protected_roots: ProtectedRoots,
) -> list[Path]:
    """Unlink stages that still hold the published content.

    Returns the ones that need a person: their content is not proven to exist
    elsewhere, or they lie in a reference. A stage that is merely locked is
    reported as kept, but it is redundant and leaves nothing to decide.
    """
    changed: list[Path] = []
    for stage in item.verified_stages:
        before = _identity(stage)
        present, matches = _content_state(stage, action, should_stop=should_stop)
        if not present:
            continue
        # The destination last: it is the copy that stays, and hashing the stage
        # can take minutes in which it may change.
        if (
            not matches
            or not _destination_still_verified(action, item, should_stop=should_stop)
            or _identity(stage) != before
            or _is_protected(stage, protected_roots)
        ):
            changed.append(stage)
            outcome.kept_stages.append(stage)
            continue
        try:
            stage.unlink()
        except FileNotFoundError:
            continue
        except OSError as exc:
            logger.warning("Could not discard redundant stage", stage=str(stage), error=str(exc))
            outcome.kept_stages.append(stage)
            continue
        outcome.discarded_stages.append(stage)
    return changed


def _remove(
    action: MutationManifestAction,
    item: ActionReconciliation,
    outcome: RecoveryOutcome,
    *,
    protected_roots: ProtectedRoots,
) -> bool:
    """Revalidate both copies at the final recovery-unlink boundary."""

    def refuse_protected() -> None:
        # Hashing takes long enough for the settings or a link to change.
        if _is_protected(item.source_path, protected_roots):
            raise ProtectedRootError(f"{item.source_path} lies in a protected reference")

    try:
        unlink_revalidated_pair(
            item.source_path,
            item.destination_path,
            expected_sha256=action.source.sha256,
            expected_size_bytes=action.expected_size_bytes,
            before_unlink=refuse_protected,
        )
    except (OSError, IntegrityTransferError, ProtectedRootError) as exc:
        logger.warning(
            "Could not remove verified source", source=str(item.source_path), error=str(exc)
        )
        return False
    outcome.removed_sources.append(item.source_path)
    return True
