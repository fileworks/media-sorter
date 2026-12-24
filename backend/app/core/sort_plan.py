"""Frozen preview plan consumed by the sort executor.

The preview is the point at which a user reviews destinations and consequences.
This contract keeps those decisions immutable and gives the transfer boundary a
small, exact authorization record to check before it writes anything.
"""

from __future__ import annotations

import contextlib
import hashlib
import os
import stat
import uuid
from collections.abc import Callable, Iterator, Sequence
from pathlib import Path
from typing import Any, Literal, NamedTuple

from pydantic import BaseModel, ConfigDict, Field

from app.core.config import Config
from app.core.config_fingerprint import config_fingerprint
from app.core.destination_paths import (
    CONTEXTUAL_COPY_FOLDER,
    QUARANTINE_FOLDERS,
    CountedReservations,
    companion_destination,
    contextualize_copy,
    copy_destination,
    initial_transfer_destination,
    reservation_key,
    reserve_destination,
)
from app.core.exceptions import ConflictError, PlanAuthorizationError
from app.core.integrity import MutationActionKind, SourceEffect
from app.core.media_units import JPEG_EXTENSIONS, primary_rank
from app.core.paths import path_identity_key
from app.core.provenance import OutcomeProvenance
from app.utils.change_time import change_time_ns, is_settled
from app.utils.path_utils import is_windows_system_directory

PlannedDisposition = Literal[
    "sort",
    "quarantine",
]

#: Preview statuses that carry a review-folder destination.
#:
#: This is the one list, read rather than restated wherever the question "does
#: this file go to a review folder?" is asked — `preview_service` derives its
#: own set from it, and the frontend is pinned to it through a generated
#: artifact rather than through a TypeScript union, which is erased at build
#: time and so could never be compared with anything:
#:
#: * `app/core/review_status_contract.py` exports this set plus the four
#:   deliberately non-quarantining statuses;
#: * `scripts/generate_review_status_contract.py` freezes both into
#:   `contracts/review-statuses.json` and gates staleness in CI with `--check`;
#: * `backend/tests/test_review_status_contract.py` and
#:   `frontend/src/lib/__tests__/reviewStatuses.test.ts` both assert against
#:   that one artifact.
#:
#: Restating it was how `suspicious_date` came to be previewed into the undated
#: folder while the plan authorized nothing: the run then reached the
#: whitelist with an unplanned placement, recorded the file as *failed*, and
#: told the user to generate the preview again — which produced the same plan
#: and the same failure every time.
#:
#: ``failed`` is a previewed unreadable outcome with a concrete `_corrupted/`
#: destination. It must be frozen like every other reviewed placement; the run
#: reports it as ``corrupted`` once that protective copy/move succeeds.
PLANNED_QUARANTINE_STATUSES = frozenset(
    {
        "already_in_destination",
        "duplicate",
        "failed",
        "future_date",
        "junk",
        # No usable date, and the EXIF that was there failed the sanity check.
        # The preview sends it to `_undated/` exactly like `unknown_date`,
        # so it needs exactly the same planned action.
        "suspicious_date",
        "unknown_date",
    }
)


def source_fingerprint(path: Path) -> str:
    """What the file system says about a file, to notice a change after preview.

    The change time comes last. It also moves when only a name or an attribute
    changed, so on its own it does not prove other content.
    """
    return measured_identity(path)[0]


def measured_identity(path: Path) -> tuple[str, int]:
    """The drift fingerprint and the size, from **one** stat.

    They have to agree, and they used to come from different places: the
    fingerprint from a stat here, the size from whatever the preview recorded
    minutes earlier. When the preview could not stat a file it recorded `0`, and
    that `0` was frozen into the plan even though this stat had just succeeded —
    so execution measured the real size, the drift guard compared it against
    `0`, and refused the file as `source_resized`. Nothing had resized; the plan
    had simply written down a size nobody measured.
    """
    observed = path.stat()
    fingerprint = (
        f"v3:{observed.st_size}:{observed.st_mtime_ns}:{observed.st_ino}:{change_time_ns(path)}"
    )
    return fingerprint, observed.st_size


def _changes_are_visible(fingerprint: str) -> bool:
    """Whether the fingerprint shows a change behind a restored modification time."""
    return not fingerprint.endswith(":0")


def reviewed_identity(path: Path, *, digest: bool = True) -> dict[str, object]:
    """What a preview has to note about a file before it draws conclusions from it.

    The plan is bound to these facts, so a file that changes while the preview still
    runs is refused later like one that changes afterwards. The content is read only
    where its next change might not show in the change time; without *digest* the
    caller reads it anyway.
    """
    fingerprint, size = measured_identity(path)
    content: str | None = None
    if digest and not is_settled(int(fingerprint.rpartition(":")[2])):
        with path.open("rb") as stream:
            content = hashlib.file_digest(stream, "sha256").hexdigest()
    return {"source_version": fingerprint, "source_size": size, "content_sha256": content}


def _identity_of(item: dict[str, Any], path: Path) -> tuple[str, int, str | None]:
    """The facts noted by the preview, or those of now where it noted none."""
    noted = item if isinstance(item.get("source_version"), str) else reviewed_identity(path)
    content = item.get("content_sha256") or noted["content_sha256"]
    return (
        str(noted["source_version"]),
        int(str(noted["source_size"])),
        content if isinstance(content, str) else None,
    )


#: Tokens of a destination that does not exist, for contents and for shape.
MISSING_DESTINATION = "destination-v1:missing"
_MISSING_SHAPE = "destination-shape-v1:missing"


class DestinationCheckCancelled(Exception):
    """The destination check was cancelled, so it says nothing either way."""


class DestinationEvidence(NamedTuple):
    #: Every entry with the hash of its bytes. This alone proves freshness.
    fingerprint: str
    #: Every entry with its size. A difference proves drift, equality proves
    #: nothing: a same-size rewrite is only visible in the fingerprint.
    shape: str


def destination_fingerprint(root: Path) -> str:
    """Hash every destination entry and its current bytes.

    The destination is intentionally outside the input catalog. A generation
    number from that catalog cannot prove that a destination file was not
    added, rewritten, deleted, or renamed. This token covers regular files,
    directories, symlinks, and the identity of special filesystem nodes, so
    those changes invalidate a frozen plan before execution.
    """
    return measure_destination(root).fingerprint


def measure_destination(
    root: Path,
    *,
    is_cancelled: Callable[[], bool] | None = None,
    on_progress: Callable[[int, int], None] | None = None,
) -> DestinationEvidence:
    """Read the whole destination once and return both freshness tokens.

    Reading every byte can take hours, so it is cancellable between chunks and
    reports ``(files read, bytes read)``.
    """
    contents: list[str] = []
    shapes: list[str] = []
    files = done = 0
    if not _is_destination_directory(root):
        return DestinationEvidence(MISSING_DESTINATION, _MISSING_SHAPE)
    for entry, relative, described in _destination_entries(root):
        if described is not None:
            contents.append(described)
            shapes.append(described)
            continue
        size = entry.stat(follow_symlinks=False).st_size
        digest = hashlib.sha256()
        with open(entry.path, "rb") as handle:
            while chunk := handle.read(1024 * 1024):
                if is_cancelled is not None and is_cancelled():
                    raise DestinationCheckCancelled
                digest.update(chunk)
                done += len(chunk)
                if on_progress is not None:
                    on_progress(files, done)
        files += 1
        contents.append(f"file:{relative}:{digest.hexdigest()}")
        shapes.append(f"file:{relative}:{size}")
    return DestinationEvidence(
        _destination_token("destination-v1", contents),
        _destination_token("destination-shape-v1", shapes),
    )


def destination_shape(root: Path) -> str:
    """The names, kinds and sizes in the destination, without reading a file."""
    if not _is_destination_directory(root):
        return _MISSING_SHAPE
    return _destination_token(
        "destination-shape-v1",
        [
            described or f"file:{relative}:{entry.stat(follow_symlinks=False).st_size}"
            for entry, relative, described in _destination_entries(root)
        ],
    )


def destination_still_as_planned(planned: str, live: str) -> bool:
    """Whether *live* is the planned destination, comparing tokens of one kind.

    A destination that did not exist may exist by now if it is empty: starting
    the run creates it. The opposite is never accepted, because an existing
    destination that disappeared is drift, or a disconnected volume.
    """
    if live == planned:
        return True
    version, _, state = planned.partition(":")
    return state == "missing" and live == _destination_token(version, [])


def stale_destination_error(plan_id: str) -> ConflictError:
    """The one refusal for destination drift, at the start route and in the task."""
    return ConflictError(
        "The destination changed after preview; generate and review a new plan.",
        details={"reason": "stale_destination", "plan_id": plan_id},
    )


def _is_destination_directory(root: Path) -> bool:
    if not root.exists():
        return False
    if not root.is_dir() or root.is_symlink():
        raise OSError(f"destination is not a directory: {root}")
    return True


def _destination_token(version: str, entries: list[str]) -> str:
    payload = "\n".join(sorted(entries)).encode("utf-8")
    return f"{version}:" + hashlib.sha256(payload).hexdigest()


def _destination_entries(
    root: Path,
) -> Iterator[tuple[os.DirEntry[str], str, str | None]]:
    """Every entry with its description, or ``None`` for a regular file."""
    pending = [root]
    while pending:
        directory = pending.pop()
        with os.scandir(directory) as iterator:
            children = sorted(iterator, key=lambda entry: entry.name)
        for entry in children:
            path = Path(entry.path)
            relative = path.relative_to(root).as_posix()
            if entry.is_symlink():
                yield entry, relative, f"link:{relative}:{os.readlink(path)}"
            elif entry.is_dir(follow_symlinks=False):
                if is_windows_system_directory(path):
                    # Windows keeps these for itself: they are often unreadable
                    # and change without the library changing.
                    continue
                # Empty directories are real destination occupants. A newly
                # created one can block a planned file path, and a rename or
                # deletion is still freshness drift even when it has no files.
                pending.append(path)
                yield entry, relative, f"dir:{relative}"
            elif entry.is_file(follow_symlinks=False):
                yield entry, relative, None
            else:
                observed = entry.stat(follow_symlinks=False)
                yield (
                    entry,
                    relative,
                    f"other:{relative}:{stat.S_IFMT(observed.st_mode):o}:"
                    f"{observed.st_dev}:{observed.st_ino}:"
                    f"{getattr(observed, 'st_rdev', 0)}:{observed.st_size}",
                )


class FrozenSortAction(BaseModel):
    model_config = ConfigDict(frozen=True)

    source_path: str
    source_fingerprint: str
    destination_path: str
    reviewed_destination_path: str
    kind: MutationActionKind
    source_effect: SourceEffect
    expected_size_bytes: int = Field(ge=0)
    disposition: PlannedDisposition
    unit_id: str | None = None
    companion_role: str | None = None
    #: The file a companion travels with. Optional for old plans.
    unit_primary_path: str | None = None
    provenance: OutcomeProvenance | None = None
    #: The explanation for this file's own destination before duplicate
    #: placement made it follow a keeper. Needed when Review promotes a copy.
    would_be_provenance: OutcomeProvenance | None = None
    #: Audit context for keeper-relative placement. Optional for old plans.
    source_root: str | None = None
    destination_root: str | None = None
    resolved_date: str | None = None
    would_be_destination_path: str | None = None
    keeper_path: str | None = None
    #: Content tags the local model proposed during preview, as Review shows
    #: them (AI-05). The run writes exactly these, after Review's edits, and
    #: never runs the model again. ``None``: tagging was off for this file, or
    #: the plan predates reviewed tags; either way no AI tag is written.
    ai_tags: tuple[str, ...] | None = None
    #: The content Review decided about. Without one, `source_fingerprint` alone
    #: shows a change, which is why it is always set where that shows too little.
    content_sha256: str | None = None

    @property
    def identity(self) -> str:
        payload = (
            self.source_path,
            self.destination_path,
            self.kind,
            self.source_effect,
            self.unit_id,
            self.companion_role,
        )
        return hashlib.sha256(repr(payload).encode("utf-8")).hexdigest()


NoActionReason = Literal[
    "already_in_destination",
    "already_in_reference",
    "duplicate_check_unresolved",
    "keep_in_place",
    "not_placed",
]


class PlannedNoAction(BaseModel):
    """A reviewed file for which the plan deliberately contains no transfer.

    Review can still name such a file in a duplicate decision. Recording it lets
    the plan tell "nothing happens to this file" from "nobody reviewed this
    file", and honour the first without inventing a transfer for it.
    """

    model_config = ConfigDict(frozen=True)

    source_path: str
    reason: NoActionReason
    #: Where preview found the identical content that makes a transfer needless.
    covered_by: str | None = None
    #: The place this file would have had. Copies set aside for it mirror this.
    would_be_destination_path: str | None = None
    #: What Review saw. Copies are set aside behind this file, so it has to be the
    #: same one during the run. Optional for old plans.
    source_fingerprint: str | None = None
    content_sha256: str | None = None


def matches_review(
    reviewed: FrozenSortAction | PlannedNoAction, current: str, content_sha256: str | None = None
) -> bool:
    """Whether a file with the *current* fingerprint is still the reviewed one.

    A digest settles it. Without one every recorded fact has to be the same.
    """
    if content_sha256 is not None and reviewed.content_sha256 is not None:
        return content_sha256 == reviewed.content_sha256
    if reviewed.source_fingerprint is None:
        return True
    return reviewed.source_fingerprint == current and _changes_are_visible(current)


def may_transfer(reviewed: FrozenSortAction, current: str) -> bool:
    """Whether a file with the *current* fingerprint may be handed to the transfer.

    An action with a digest binds the transfer to it. There a different change time
    alone, for example from a new second name, does not matter: the transfer reads
    the content anyway and refuses any other.
    """
    if matches_review(reviewed, current):
        return True
    known = reviewed.source_fingerprint.rpartition(":")[0]
    return reviewed.content_sha256 is not None and known == current.rpartition(":")[0]


class FrozenSortImpact(BaseModel):
    model_config = ConfigDict(frozen=True)

    actionable_groups: int
    copy_count: int
    move_count: int
    quarantine_count: int
    quarantine_bytes: int
    skip_count: int
    source_mutations: int
    required_bytes: int
    #: Permanently 0 since `P0-SAFE-001`. Conversion no longer discards the
    #: file it replaces: the original is quarantined, recorded and restorable
    #: before the converted file is published. The field is kept rather than
    #: removed because older persisted plans carry it, and a preflight that
    #: silently dropped a warning field would be indistinguishable from one
    #: that never had it.
    conversion_without_originals: int
    #: Originals retained in quarantine because conversion replaced them.
    conversion_originals_retained: int = 0
    #: Deterministic plan-time estimate of the bytes conversion will write.
    #: Execution journals the candidate's actual size; this is what preflight
    #: budgets against, and `source_size_bytes` is the honest estimate because
    #: a transcode may grow a file.
    estimated_converted_bytes: int = 0
    companions_left_in_place: int
    embedded_tag_count: int
    unresolved_count: int


#: Bounds for Review's tag edits: generous for people, finite for a request.
MAX_REVIEWED_TAGS_PER_FILE = 50
MAX_REVIEWED_TAG_LENGTH = 100


class ReviewedTags(BaseModel):
    """The content tags Review settled on for one file, replacing the proposal."""

    model_config = ConfigDict(frozen=True)

    source: str = Field(min_length=1, max_length=4096)
    tags: tuple[str, ...] = Field(default=(), max_length=MAX_REVIEWED_TAGS_PER_FILE)


def clean_reviewed_tags(tags: Sequence[str]) -> tuple[str, ...]:
    """Trimmed, non-empty, case-insensitively unique tags in the order given."""
    cleaned: list[str] = []
    seen: set[str] = set()
    for raw in tags:
        tag = " ".join(str(raw).split())
        if not tag:
            continue
        if len(tag) > MAX_REVIEWED_TAG_LENGTH or any(ord(char) < 32 for char in tag):
            raise ValueError("a reviewed tag is too long or contains control characters")
        key = tag.casefold()
        if key in seen:
            continue
        seen.add(key)
        cleaned.append(tag)
    return tuple(cleaned)


class ReviewedSet(BaseModel):
    """One duplicate set, and which copy Review decided to keep.

    Set-level rather than hash-keyed because the swap needs both sides:
    `{sha256: path}` could name the winner but never the losers whose actions
    have to change with it, and a set of similar files has no common hash.
    """

    model_config = ConfigDict(frozen=True)

    keep: str
    demote: tuple[str, ...] = ()
    #: The user decided these files are independent rather than copies. ``keep``
    #: remains the stable representative and ``demote`` carries the rest of the
    #: complete set, but no member is demoted when this flag is true.
    keep_all: bool = False


class FrozenSortPlan(BaseModel):
    model_config = ConfigDict(frozen=True)

    plan_id: str
    config_fingerprint: str
    actions: tuple[FrozenSortAction, ...]
    impact: FrozenSortImpact
    #: The keeper Review chose for each duplicate set it decided, applied to a
    #: derived plan by `with_reviewed_sets`. One run's decisions, never the
    #: stored plan's.
    reviewed_sets: tuple[ReviewedSet, ...] = ()
    #: Counters the item scan produced: a file the preview skipped stays
    #: skipped, and one it could not resolve stays unresolved.
    skip_count: int = 0
    unresolved_count: int = 0
    #: Sources whose duplicate check could not finish during preview. The run
    #: leaves each one, with its companions, exactly where it is instead of
    #: choosing a destination nobody reviewed. Empty for plans written before
    #: this field existed, which therefore keep their former behavior.
    unresolved_sources: tuple[str, ...] = ()
    #: Reviewed files without a transfer. Empty for plans written before this
    #: field existed; those keep refusing decisions about such files.
    no_action_files: tuple[PlannedNoAction, ...] = ()
    #: Deduplicate-only: a file that is not a copy stays where it is.
    unique_files_stay: bool = False
    companions_left_in_place: int = 0
    #: The three configuration answers the impact depends on, carried so a
    #: derived plan can recompute its own impact without the Config.
    copy_mode: bool = True
    converts_media: bool = False
    embeds_tags: bool = False
    #: The catalog generation this plan was computed against (C-04).
    #:
    #: The configuration fingerprint answers "did the user change the settings?"
    #: and nothing else. A file appearing in the *destination* after the preview
    #: changes neither the settings nor the source, so a plan built before it
    #: arrived was accepted and then failed that one file at execution time,
    #: mid-run, with a per-file `destination_exists` report. The destination is
    #: half of what a sort plan is about, and staleness has to mean both halves.
    #:
    #: `0` means "no catalog generation was recorded", which is how plans from
    #: before this field are read: they are not refused, because refusing every
    #: older plan is a worse answer than the one defect this prevents.
    catalog_generation: int = 0
    #: Complete destination token, separate from the input/reference catalog.
    destination_fingerprint: str | None = None
    #: Names, kinds and sizes only. Lets a start refuse obvious drift at once;
    #: the fingerprint above stays the only proof that nothing changed.
    destination_shape: str | None = None

    def action_map(self) -> dict[str, FrozenSortAction]:
        return {action.identity: action for action in self.actions}

    def with_reviewed_tags(self, edits: Sequence[ReviewedTags]) -> FrozenSortPlan:
        """A new plan whose files carry the tags Review settled on.

        Only a file the plan proposed tags for can be edited, and only its
        primary action; companions never carry content tags. The stored plan is
        never mutated: edits belong to one run, like duplicate decisions.
        """
        if not edits:
            return self
        wanted: dict[str, tuple[str, ...]] = {}
        for edit in edits:
            key = path_identity_key(edit.source)
            if key in wanted:
                raise ValueError("each file may have only one reviewed tag list")
            wanted[key] = clean_reviewed_tags(edit.tags)
        rewritten = list(self.actions)
        found: set[str] = set()
        for index, action in enumerate(rewritten):
            key = path_identity_key(action.source_path)
            if key not in wanted or action.companion_role is not None:
                continue
            if action.ai_tags is None:
                raise ValueError("reviewed tags name a file the plan does not tag")
            rewritten[index] = action.model_copy(update={"ai_tags": wanted[key]})
            found.add(key)
        if found != set(wanted):
            raise ValueError("reviewed tags name a file that is not in the plan")
        return self.model_copy(update={"actions": tuple(rewritten)})

    def with_reviewed_sets(
        self,
        sets: Sequence[ReviewedSet],
        *,
        source_root: Path | str,
        already_placed: AlreadyPlaced | None = None,
    ) -> FrozenSortPlan:
        """A new plan in which Review's chosen copy is the one that gets placed.

        The run derives every destination itself, so a plan that merely *said*
        the other copy wins would be a plan the run then contradicts — and
        `FrozenPlanGuard` would abort it as an unplanned action. This therefore
        rewrites the complete set into exactly what a run seeded with the same
        decision will compute: the chosen copy takes its own predicted outcome,
        every other member follows its relative folder under root-level ``_copies``, and
        companions follow their primary.

        A member without a planned transfer may take part as long as the
        decision leaves it alone. A decision that would need a transfer nobody
        reviewed is refused, and a set in which nothing is transferred at all
        has no effect.

        ``already_placed`` finds the copy an earlier run set aside for the same
        decision. That file then needs no transfer instead of one more copy.

        The stored plan is never mutated. Decisions belong to one run.
        """
        if not sets:
            return self
        _refuse_contradictory_decisions(sets)
        root = Path(source_root)
        draft = _PlanDraft(self.actions, already_placed)
        anchors = {item.source_path: item for item in self.no_action_files}
        stays: list[PlannedNoAction] = []
        effective: list[ReviewedSet] = []
        left_companions = 0
        followed_by = {
            source: reviewed.keep
            for reviewed in sets
            if not reviewed.keep_all
            for source in reviewed.demote
        }
        for reviewed in sets:
            members = tuple(dict.fromkeys((reviewed.keep, *reviewed.demote)))
            group_indices = [
                draft.primary_index(source)
                for source in members
                if source not in anchors or source in draft
            ]
            if not group_indices:
                # Nothing in this set is transferred whichever way it is decided.
                continue
            effective.append(reviewed)
            if reviewed.keep_all:
                if self.unique_files_stay:
                    before = len(draft.dropped)
                    left = _leave_unique_files(draft, group_indices)
                    left_companions += len(draft.dropped) - before - len(left)
                    stays.extend(left)
                    anchors.update((item.source_path, item) for item in left)
                _rewrite_distinct_set(
                    draft,
                    [index for index in group_indices if index not in draft.dropped],
                    copy_mode=self.copy_mode,
                )
                continue

            idle = {
                source for source in members if source not in draft and source not in draft.settled
            }
            if reviewed.keep in idle:
                _follow_idle_keeper(draft, group_indices, anchors[reviewed.keep], root)
                continue
            keeper_index = draft.primary_index(reviewed.keep)
            planned_keeper = draft.actions[keeper_index].keeper_path
            if planned_keeper is not None and followed_by.get(planned_keeper) != reviewed.keep:
                raise ConflictError(
                    "This decision keeps a copy but does not say what happens to the file "
                    "it is a copy of; decide the complete set.",
                    details={
                        "reason": "incomplete_review_decision",
                        "source_path": reviewed.keep,
                        "missing_path": planned_keeper,
                    },
                )
            if idle:
                # A file that needs no transfer, for example because the library
                # already has it, cannot be set aside: nobody planned that.
                raise _unsupported_no_action(
                    anchors[next(source for source in members if source in idle)], reviewed.keep
                )

            planned_index = _planned_keeper_index(draft, reviewed)
            if planned_index is None or (
                planned_index == keeper_index
                and all(
                    index == keeper_index or draft.actions[index].keeper_path == reviewed.keep
                    for index in group_indices
                )
            ):
                # Already the keeper, or the set holds nothing else to demote.
                continue
            promoted = draft.actions[keeper_index]
            for group_index in group_indices:
                if group_index != keeper_index:
                    _refuse_incompatible_units(draft, promoted, draft.actions[group_index])
            _rewrite_reviewed_set(draft, group_indices, keeper_index, planned_index, root)

        derived = self.model_copy(
            update={
                "actions": tuple(draft.result()),
                "reviewed_sets": tuple(effective),
                "no_action_files": (*self.no_action_files, *stays, *draft.settled.values()),
                "skip_count": self.skip_count + len(stays) + len(draft.settled),
                "companions_left_in_place": self.companions_left_in_place + left_companions,
            }
        )
        return derived.model_copy(update={"impact": derived._impact()})

    def settled_copies(self) -> dict[str, Path]:
        """Files a decision sets aside that an earlier run already set aside."""
        demoted = {
            source
            for reviewed in self.reviewed_sets
            if not reviewed.keep_all
            for source in reviewed.demote
            if source != reviewed.keep
        }
        return {
            item.source_path: Path(item.covered_by)
            for item in self.no_action_files
            if item.source_path in demoted and item.covered_by is not None
        }

    def _impact(self) -> FrozenSortImpact:
        return build_impact(
            self.actions,
            skip_count=self.skip_count,
            unresolved_count=self.unresolved_count,
            companions_left_in_place=self.companions_left_in_place,
            copy_mode=self.copy_mode,
            converts_media=self.converts_media,
            embeds_tags=self.embeds_tags,
        )


def _refuse_contradictory_decisions(sets: Sequence[ReviewedSet]) -> None:
    """Refuse decisions that give one file two different outcomes.

    A file can belong to an exact and a similar set at once. Applying two
    opposite answers one after the other would let their order decide what
    happens to an original.
    """
    kept: set[str] = set()
    follows: dict[str, str] = {}
    for reviewed in sets:
        kept.add(reviewed.keep)
        if reviewed.keep_all:
            kept.update(reviewed.demote)
    for reviewed in sets:
        if reviewed.keep_all:
            continue
        for source in reviewed.demote:
            if source == reviewed.keep:
                continue
            other = follows.setdefault(source, reviewed.keep)
            if source in kept or other != reviewed.keep:
                raise ConflictError(
                    "Two duplicate decisions disagree about the same file; "
                    "decide its sets the same way.",
                    details={
                        "reason": "contradictory_review_decisions",
                        "source_path": source,
                        "keeper_path": reviewed.keep,
                        "conflicting_path": source if source in kept else other,
                    },
                )


def _unsupported_no_action(anchor: PlannedNoAction, keep: str) -> ConflictError:
    return ConflictError(
        "This decision would need a transfer the reviewed plan does not contain.",
        details={
            "reason": "unsupported_no_action_decision",
            "source_path": anchor.source_path,
            "keeper_path": keep,
            "no_action_reason": anchor.reason,
        },
    )


def _unit_primaries(actions: Sequence[FrozenSortAction]) -> list[str | None]:
    """Name the media file whose unit each action belongs to.

    The stored unit id is neither unique across inputs nor between two
    unrelated files of one name, such as IMG_001.jpg and a standalone
    IMG_001.mp4. Their companions must not be mixed. Plans written before
    ``unit_primary_path`` was recorded are resolved the way units are bound.
    """
    named: dict[tuple[str, str], list[str]] = {}
    for action in actions:
        if action.unit_id is not None and action.companion_role is None:
            key = (os.path.dirname(action.source_path), action.unit_id)
            named.setdefault(key, []).append(action.source_path)

    def primary_of(action: FrozenSortAction) -> str | None:
        if action.unit_id is None:
            return None
        if action.companion_role is None:
            return action.source_path
        if action.unit_primary_path is not None:
            return action.unit_primary_path
        folder, name = os.path.split(action.source_path)
        candidates = named.get((folder, action.unit_id))
        if not candidates:
            return os.path.join(folder, action.unit_id)
        # A sidecar can name its file completely: IMG_001.mp4.xmp.
        identity = path_identity_key(name)
        exact = [
            path
            for path in candidates
            if identity.startswith(f"{path_identity_key(os.path.basename(path))}.")
        ]
        return min(exact or candidates, key=lambda path: primary_rank(Path(path)))

    return [primary_of(action) for action in actions]


#: Finds a file, with its companions, that an earlier run put at a planned place.
AlreadyPlaced = Callable[[Path, Path, Sequence[Path]], "Path | None"]


class _PlanDraft:
    """The actions while Review's decisions are applied, indexed once.

    A library can carry thousands of actions and hundreds of decisions. Lookup
    by file, by media unit and by reserved name is therefore built a single
    time and kept current, so one decision costs only the files it names.
    """

    def __init__(
        self,
        actions: Sequence[FrozenSortAction],
        already_placed: AlreadyPlaced | None = None,
    ) -> None:
        self.actions = list(actions)
        self._already_placed = already_placed
        #: Files an earlier run already set aside, by source.
        self.settled: dict[str, PlannedNoAction] = {}
        self._primaries: dict[str, int] = {}
        self._units: dict[str, list[int]] = {}
        #: The unit of each action. A decision never moves a file to another one.
        self._unit_of = _unit_primaries(self.actions)
        for index, action in enumerate(self.actions):
            if action.companion_role is None:
                self._primaries.setdefault(action.source_path, index)
            key = self._unit_of[index]
            if key is not None:
                self._units.setdefault(key, []).append(index)
        #: Actions a decision withdrew. Indices stay valid until `result`.
        self.dropped: set[int] = set()
        self._reserved: CountedReservations | None = None
        self._folders: dict[Path, Path] = {}

    def __contains__(self, source: str) -> bool:
        return source in self._primaries

    def result(self) -> list[FrozenSortAction]:
        return [action for index, action in enumerate(self.actions) if index not in self.dropped]

    def drop(self, primary_index: int) -> None:
        """Withdraw one unit's transfers; its files stay at their source."""
        self.release([primary_index])
        self._withdraw(primary_index)

    def settle(self, primary_index: int, proposed: Path) -> bool:
        """Withdraw a file that already lies at *proposed*; its names are released."""
        primary = self.actions[primary_index]
        found = (
            None
            if self._already_placed is None
            else self._already_placed(
                Path(primary.source_path),
                proposed,
                [Path(self.actions[index].source_path) for index in self.companions(primary)],
            )
        )
        if found is None:
            return False
        self._withdraw(primary_index)
        self.settled[primary.source_path] = PlannedNoAction(
            source_path=primary.source_path,
            reason="already_in_destination",
            covered_by=str(found),
            would_be_destination_path=str(proposed),
            source_fingerprint=primary.source_fingerprint,
            content_sha256=primary.content_sha256,
        )
        return True

    def _withdraw(self, primary_index: int) -> None:
        self.dropped |= self._members([primary_index])
        del self._primaries[self.actions[primary_index].source_path]

    def primary_index(self, source: str) -> int:
        """The reviewed file's own action, never one of its companions."""
        index = self._primaries.get(source)
        if index is None:
            raise ConflictError(
                "A reviewed duplicate names a file the plan has no action for; "
                "generate preview again.",
                details={"reason": "unplanned_review_decision", "source_path": source},
            )
        return index

    def companions(self, primary: FrozenSortAction) -> list[int]:
        """Every companion action travelling with this file."""
        return [
            index
            for index in self._units.get(primary.source_path, ())
            if self.actions[index].companion_role is not None
        ]

    def release(self, primary_indices: Sequence[int]) -> CountedReservations:
        """Free the names held by these units and return everybody else's."""
        if self._reserved is None:
            self._reserved = CountedReservations()
            for action in self.actions:
                for key in self._reviewed_keys(action):
                    self._reserved.add(key)
        for index in self._members(primary_indices):
            for key in self._reviewed_keys(self.actions[index]):
                self._reserved.release(key)
        return self._reserved

    def reserve(self, path: Path, primary_index: int, reserved: CountedReservations) -> Path:
        """Take the first name that is free for this file and all its companions."""
        primary = self.actions[primary_index]
        return reserve_destination(
            path,
            reserved,
            source=Path(primary.source_path),
            companions=[
                Path(self.actions[index].source_path) for index in self.companions(primary)
            ],
        )

    def _reviewed_keys(self, action: FrozenSortAction) -> set[str]:
        """The final name, and before a conversion also the one it arrives under."""
        return {
            reservation_key(Path(path), self._folders)
            for path in (action.reviewed_destination_path, action.destination_path)
        }

    def _members(self, primary_indices: Sequence[int]) -> set[int]:
        members = set(primary_indices)
        for index in primary_indices:
            key = self._unit_of[index]
            if key is not None:
                members.update(self._units[key])
        return members


def _planned_keeper_index(draft: _PlanDraft, reviewed: ReviewedSet) -> int | None:
    """Return the member that every currently planned copy follows."""
    actions = draft.actions
    members = (reviewed.keep, *reviewed.demote)
    referenced_keepers = {actions[draft.primary_index(source)].keeper_path for source in members}
    for source in members:
        if source in referenced_keepers:
            return draft.primary_index(source)

    # Backward-compatible fallback for plans created before keeper_path was
    # recorded. A normal dated keeper is the one sortable primary in the set.
    for source in (reviewed.keep, *reviewed.demote):
        index = draft.primary_index(source)
        if actions[index].disposition == "sort":
            return index
    # An undated/junk keeper is itself set aside, so no member is sortable. It
    # is still the only primary that is not recorded as following another copy.
    for source in members:
        index = draft.primary_index(source)
        if actions[index].keeper_path is None:
            return index
    return None


def _companion_roles(draft: _PlanDraft, primary: FrozenSortAction) -> list[str]:
    """Every companion travelling with one file, by role."""
    return sorted(str(draft.actions[index].companion_role) for index in draft.companions(primary))


def _refuse_incompatible_units(
    draft: _PlanDraft,
    promoted: FrozenSortAction,
    demoted: FrozenSortAction,
) -> None:
    """Refuse a swap whose two sides do not carry the same companion files.

    A RAW+JPEG pair demoted under a lone JPEG would leave its sidecar bound to a
    primary that is now set aside as a copy. Half-swapping is worse than refusing:
    the user believes the set is resolved either way, and only one of those two
    beliefs can still be corrected.

    Duplicate primaries retain their unit ids, so both sides can be compared and
    their companions can be rewritten atomically with the selected primary.
    """
    promoted_roles = _companion_roles(draft, promoted)
    demoted_roles = _companion_roles(draft, demoted)
    if promoted_roles != demoted_roles:
        raise ConflictError(
            "These copies do not carry the same companion files, so one cannot take "
            "the other's place; exclude one of them instead.",
            details={
                "reason": "incompatible_companions",
                "source_path": promoted.source_path,
                "conflicting_path": demoted.source_path,
            },
        )


def _is_root_set_aside_destination(path: Path, destination_root: str | None = None) -> bool:
    """Whether a keeper's own outcome is one of the three root categories."""
    root_folders = frozenset(QUARANTINE_FOLDERS.values())
    if destination_root is not None:
        # A parent folder that merely looks like a category is not one.
        with contextlib.suppress(ValueError):
            path = path.relative_to(destination_root)
    return any(part in root_folders for part in path.parts)


def _keeper_provenance(action: FrozenSortAction) -> OutcomeProvenance | None:
    """Restore the selected member's own explanation and duplicate status."""
    provenance = action.would_be_provenance or action.provenance
    if provenance is None:
        return None
    duplicate = provenance.duplicate.model_copy(
        update={
            "status": "unique",
            "match_kind": None,
            "matched_path": None,
            "perceptual_distance": None,
        }
    )
    return provenance.model_copy(update={"duplicate": duplicate})


def _rewrite_reviewed_set(
    draft: _PlanDraft,
    primary_indices: Sequence[int],
    keeper_index: int,
    planned_keeper_index: int,
    source_root: Path,
) -> None:
    """Rewrite a complete duplicate set around Review's selected keeper.

    The selected file uses the own destination recorded during preview. Every
    loser is then derived from that exact path with the same shared reservation
    function used by preview and execution. This works across dates, input
    folders, and root set-aside categories without guessing configuration.
    """
    actions = draft.actions
    reserved = draft.release(primary_indices)
    selected = actions[keeper_index]
    own_destination = Path(selected.would_be_destination_path or selected.reviewed_destination_path)
    keeper_destination = draft.reserve(own_destination, keeper_index, reserved)
    keeper_is_set_aside = _is_root_set_aside_destination(
        keeper_destination, selected.destination_root
    )
    reviewed_keeper = selected.model_copy(
        update={
            "destination_path": str(
                keeper_destination
                if keeper_is_set_aside
                else initial_transfer_destination(keeper_destination, Path(selected.source_path))
            ),
            "reviewed_destination_path": str(keeper_destination),
            "kind": (
                "quarantine"
                if keeper_is_set_aside
                else (
                    "copy" if actions[planned_keeper_index].source_effect == "retained" else "move"
                )
            ),
            "source_effect": actions[planned_keeper_index].source_effect,
            "disposition": "quarantine" if keeper_is_set_aside else "sort",
            "keeper_path": None,
            "provenance": _keeper_provenance(selected),
        }
    )
    actions[keeper_index] = reviewed_keeper

    _set_aside_behind(
        draft,
        [index for index in primary_indices if index != keeper_index],
        keeper_source=selected.source_path,
        keeper_destination=keeper_destination,
        recorded_root=selected.destination_root,
        source_root=source_root,
        reserved=reserved,
    )
    _companions_follow(draft, primary_indices)


def _set_aside_behind(
    draft: _PlanDraft,
    loser_indices: Sequence[int],
    *,
    keeper_source: str,
    keeper_destination: Path,
    recorded_root: str | None,
    source_root: Path,
    reserved: CountedReservations,
) -> None:
    """Place every demoted copy beneath ``_copies``, mirroring its keeper."""
    actions = draft.actions
    for loser_index in sorted(loser_indices, key=lambda index: actions[index].source_path):
        loser = actions[loser_index]
        loser_root = Path(loser.source_root or source_root)
        recorded_root = recorded_root or loser.destination_root
        destination_root = Path(recorded_root) if recorded_root else None
        proposed = copy_destination(
            keeper_destination,
            Path(keeper_source),
            Path(loser.source_path),
            loser_root,
            destination_root=destination_root,
        )
        if draft.settle(loser_index, proposed):
            continue
        copy_path = draft.reserve(proposed, loser_index, reserved)
        provenance = (
            contextualize_copy(
                loser.provenance,
                destination=copy_path,
                destination_root=destination_root or _destination_root(keeper_destination),
                keeper=Path(keeper_source),
            )
            if loser.provenance is not None
            else None
        )
        actions[loser_index] = loser.model_copy(
            update={
                "destination_path": str(copy_path),
                "reviewed_destination_path": str(copy_path),
                "kind": "quarantine",
                "disposition": "quarantine",
                "keeper_path": keeper_source,
                "provenance": provenance,
            }
        )


def _follow_idle_keeper(
    draft: _PlanDraft,
    primary_indices: Sequence[int],
    keeper: PlannedNoAction,
    source_root: Path,
) -> None:
    """Keep a file that needs no transfer and set the others aside for it.

    Allowed when that is what the plan already does, or when preview verified
    the kept content in the library: then only the other members move, each to
    a path Review shows before the run. Everything else would need a transfer
    for a file whose own outcome is "stays where it is".
    """
    actions = draft.actions
    if all(actions[index].keeper_path == keeper.source_path for index in primary_indices):
        return
    if keeper.covered_by is None or keeper.would_be_destination_path is None:
        raise _unsupported_no_action(keeper, keeper.source_path)
    reserved = draft.release(primary_indices)
    _set_aside_behind(
        draft,
        primary_indices,
        keeper_source=keeper.source_path,
        keeper_destination=Path(keeper.would_be_destination_path),
        recorded_root=None,
        source_root=source_root,
        reserved=reserved,
    )
    _companions_follow(draft, primary_indices)


def _leave_unique_files(draft: _PlanDraft, primary_indices: Sequence[int]) -> list[PlannedNoAction]:
    """In deduplicate-only mode a file that is not a copy is not transferred.

    Junk and undated files keep the review folder that mode gives them anyway.
    """
    left: list[PlannedNoAction] = []
    for index in primary_indices:
        action = draft.actions[index]
        own = Path(action.would_be_destination_path or action.reviewed_destination_path)
        if _is_root_set_aside_destination(own, action.destination_root):
            continue
        draft.drop(index)
        left.append(
            PlannedNoAction(
                source_path=action.source_path,
                reason="keep_in_place",
                would_be_destination_path=str(own),
                source_fingerprint=action.source_fingerprint,
                content_sha256=action.content_sha256,
            )
        )
    return left


def _companions_follow(draft: _PlanDraft, primary_indices: Sequence[int]) -> None:
    """Send every companion beside the place its primary was just given."""
    for primary_index in primary_indices:
        primary = draft.actions[primary_index]
        for index in draft.companions(primary):
            companion = draft.actions[index]
            destination = companion_destination(
                Path(primary.reviewed_destination_path),
                Path(companion.source_path),
                Path(primary.source_path),
            )
            draft.actions[index] = companion.model_copy(
                update={
                    "destination_path": str(destination),
                    "reviewed_destination_path": str(destination),
                    "keeper_path": primary.keeper_path,
                }
            )


def _rewrite_distinct_set(
    draft: _PlanDraft,
    primary_indices: Sequence[int],
    *,
    copy_mode: bool,
) -> None:
    """Restore every member's own reviewed destination for a keep-all answer.

    Preview already recorded the independent destination before duplicate
    placement made a copy follow its keeper. Reusing that record is both more
    accurate and safer than re-running rules during execution. Reservations are
    rebuilt across the whole set so two independent files that want one name
    still receive the deterministic collision suffix the preview contract uses.
    """
    actions = draft.actions
    reserved = draft.release(primary_indices)

    for primary_index in sorted(primary_indices, key=lambda index: actions[index].source_path):
        action = actions[primary_index]
        own = Path(action.would_be_destination_path or action.reviewed_destination_path)
        reviewed_destination = draft.reserve(own, primary_index, reserved)
        set_aside = _is_root_set_aside_destination(reviewed_destination, action.destination_root)
        actions[primary_index] = action.model_copy(
            update={
                "destination_path": str(
                    reviewed_destination
                    if set_aside
                    else initial_transfer_destination(
                        reviewed_destination, Path(action.source_path)
                    )
                ),
                "reviewed_destination_path": str(reviewed_destination),
                "kind": "quarantine" if set_aside else ("copy" if copy_mode else "move"),
                "source_effect": "retained" if copy_mode else "remove_after_verification",
                "disposition": "quarantine" if set_aside else "sort",
                "keeper_path": None,
                "provenance": _keeper_provenance(action),
            }
        )

    _companions_follow(draft, primary_indices)


def _destination_root(destination: Path) -> Path:
    """Best-effort root used only to make contextual provenance relative."""
    parts = destination.parts
    markers = (*sorted(set(QUARANTINE_FOLDERS.values())), CONTEXTUAL_COPY_FOLDER)
    for marker in markers:
        if marker in parts:
            return Path(*parts[: parts.index(marker)])
    # For an ordinary dated path there is no self-describing root boundary.
    # Returning the anchor preserves every segment and never misattributes it.
    return Path(destination.anchor)


def build_impact(
    actions: Sequence[FrozenSortAction],
    *,
    skip_count: int,
    unresolved_count: int,
    companions_left_in_place: int,
    copy_mode: bool,
    converts_media: bool,
    embeds_tags: bool,
) -> FrozenSortImpact:
    """Describe exactly the given actions.

    The one place these totals are produced, so a stored plan and a plan derived
    from duplicate decisions cannot count differently.
    """
    quarantines = [action for action in actions if action.kind == "quarantine"]
    primaries = [action for action in actions if action.companion_role is None]
    companion_only = set(_unit_primaries(actions)) - {
        action.source_path if action.unit_id is not None else None for action in primaries
    }
    sorted_files = [action for action in primaries if action.disposition == "sort"]
    converted = [
        action
        for action in sorted_files
        if converts_media
        and Path(action.reviewed_destination_path).suffix.casefold()
        != Path(action.source_path).suffix.casefold()
    ]
    return FrozenSortImpact(
        # A count of reviewed primary files the run will act on, not a flag.
        # Companions are separate actions but remain part of their primary's
        # group, so preflight must not count them twice. A companion added to an
        # already sorted unit has no primary action and counts for itself.
        actionable_groups=len(primaries) + len(companion_only),
        copy_count=sum(action.kind == "copy" for action in actions),
        move_count=sum(action.kind == "move" for action in actions),
        quarantine_count=len(quarantines),
        quarantine_bytes=sum(action.expected_size_bytes for action in quarantines),
        skip_count=skip_count,
        source_mutations=sum(action.source_effect != "retained" for action in actions),
        required_bytes=(sum(action.expected_size_bytes for action in actions) if copy_mode else 0),
        # Permanently 0: `P0-SAFE-001` routes conversion through quarantine, so
        # no conversion discards its original. The counter that drove the
        # "originals will not be retained" warning now drives nothing.
        conversion_without_originals=0,
        conversion_originals_retained=len(converted),
        estimated_converted_bytes=sum(action.expected_size_bytes for action in converted),
        companions_left_in_place=companions_left_in_place,
        # Only a JPEG is ever changed, and one that cannot be converted stays a JPEG.
        embedded_tag_count=sum(
            embeds_tags
            and any(
                Path(path).suffix.lower() in JPEG_EXTENSIONS
                for path in (action.source_path, action.reviewed_destination_path)
            )
            for action in sorted_files
        ),
        unresolved_count=unresolved_count,
    )


def build_frozen_sort_plan(
    items: list[dict[str, Any]],
    config: Config,
    *,
    catalog_generation: int = 0,
    destination_token: str | None = None,
    is_cancelled: Callable[[], bool] | None = None,
) -> FrozenSortPlan:
    """Freeze preview outcomes and derive their impact from those same actions."""
    actions: list[FrozenSortAction] = []
    skipped = 0
    unresolved = 0
    unresolved_sources: list[str] = []
    no_action: list[PlannedNoAction] = []
    companions_left = 0
    quarantine_statuses = PLANNED_QUARANTINE_STATUSES
    for item in items:
        status = str(item.get("status") or "")
        destination = item.get("destination")
        source = item.get("source")
        if status == "duplicate_unknown":
            unresolved += 1
            if source:
                unresolved_sources.append(str(source))
        elif not source or not destination or status not in {"sort", *quarantine_statuses}:
            skipped += 1
        if source and (not destination or status not in {"sort", *quarantine_statuses}):
            no_action.append(_planned_no_action(item, status))
        if source and destination and status in {"sort", *quarantine_statuses}:
            source_path = Path(str(source))
            reviewed_destination = Path(str(destination))
            # Conversion happens only after a byte-identical verified placement.
            # The transfer executor therefore authorizes the source-suffix
            # staging name while provenance continues to explain the final name.
            transfer_destination = (
                initial_transfer_destination(reviewed_destination, source_path)
                if status == "sort"
                else reviewed_destination
            )
            action_kind: MutationActionKind = (
                "quarantine"
                if status in quarantine_statuses
                else ("copy" if config.copy_instead_of_move else "move")
            )
            provenance = item.get("provenance")
            planned_fingerprint, measured_size, content_sha256 = _identity_of(item, source_path)
            actions.append(
                FrozenSortAction(
                    source_path=str(source_path),
                    source_fingerprint=planned_fingerprint,
                    destination_path=str(transfer_destination),
                    reviewed_destination_path=str(reviewed_destination),
                    kind=action_kind,
                    source_effect=(
                        "retained" if config.copy_instead_of_move else "remove_after_verification"
                    ),
                    # From the same moment as the fingerprint, never the size
                    # shown in the preview: that one is empty for a file whose
                    # size could not be read.
                    expected_size_bytes=measured_size,
                    disposition="quarantine" if status in quarantine_statuses else "sort",
                    unit_id=item.get("unit_id"),
                    provenance=(
                        OutcomeProvenance.model_validate(provenance)
                        if isinstance(provenance, dict)
                        else None
                    ),
                    would_be_provenance=(
                        OutcomeProvenance.model_validate(item["would_be_provenance"])
                        if isinstance(item.get("would_be_provenance"), dict)
                        else None
                    ),
                    source_root=str(item.get("source_root") or config.source_directory),
                    destination_root=str(config.target_directory),
                    resolved_date=(
                        str(item["extracted_date"])
                        if item.get("extracted_date") is not None
                        else None
                    ),
                    would_be_destination_path=str(
                        item.get("would_be_destination") or reviewed_destination
                    ),
                    # Gated on status, not merely on `duplicate_of` being set.
                    # Under DEC-01 a perceptual match keeps `duplicate_of` as
                    # *report evidence* while sorting normally, so an ungated
                    # copy would put `keeper_path` on a `disposition="sort"`
                    # action for the first time — and `_planned_keeper_index`
                    # uses `keeper_path is None` as its last-resort keeper test.
                    # `keeper_path` means "this file follows another copy". Junk and
                    # undated files may look like another one and follow none.
                    keeper_path=(
                        str(item["duplicate_of"])
                        if status == "duplicate" and item.get("duplicate_of") is not None
                        else None
                    ),
                    ai_tags=(
                        tuple(str(tag) for tag in item["ai_tags"])
                        if isinstance(item.get("ai_tags"), list)
                        else None
                    ),
                    content_sha256=content_sha256,
                )
            )
        for companion in item.get("companions") or []:
            if companion.get("status") == "left_in_place":
                companions_left += 1
                continue
            # Completing an already sorted unit always copies: its main file
            # stays in the source, and moving only the companion would split it.
            copies_companion = config.copy_instead_of_move or bool(companion.get("repair"))
            companion_source = companion.get("source")
            companion_destination = companion.get("destination")
            if not companion_source or not companion_destination:
                continue
            source_path = Path(str(companion_source))
            try:
                companion_fingerprint, companion_size, companion_content = _identity_of(
                    companion, source_path
                )
            except OSError:
                # A scan and a preview are not the same instant. A sidecar that
                # went in between is one companion the run cannot place, not a
                # reason to lose the whole preview — and freezing an action for
                # a file that is gone would only fail later, at the transfer.
                companions_left += 1
                continue
            actions.append(
                FrozenSortAction(
                    source_path=str(source_path),
                    source_fingerprint=companion_fingerprint,
                    destination_path=str(companion_destination),
                    reviewed_destination_path=str(companion_destination),
                    kind="copy" if copies_companion else "move",
                    source_effect="retained" if copies_companion else "remove_after_verification",
                    expected_size_bytes=companion_size,
                    disposition="sort",
                    unit_id=item.get("unit_id"),
                    companion_role=companion.get("role"),
                    unit_primary_path=str(item["source"]),
                    source_root=str(item.get("source_root") or config.source_directory),
                    destination_root=str(config.target_directory),
                    resolved_date=(
                        str(companion["extracted_date"])
                        if companion.get("extracted_date") is not None
                        else None
                    ),
                    would_be_destination_path=str(companion_destination),
                    content_sha256=companion_content,
                    keeper_path=(
                        str(item["duplicate_of"])
                        if status == "duplicate" and item.get("duplicate_of") is not None
                        else None
                    ),
                )
            )

    converts_media = config.convert_images or config.convert_videos
    shape_token: str | None = None
    if destination_token is None and config.target_directory:
        try:
            destination_token, shape_token = measure_destination(
                Path(config.target_directory), is_cancelled=is_cancelled
            )
        except (OSError, DestinationCheckCancelled):
            # The plan remains reviewable, but a live start will fail closed
            # because it has no complete destination evidence.
            destination_token = None
    return FrozenSortPlan(
        plan_id=f"sortplan_{uuid.uuid4().hex[:20]}",
        config_fingerprint=config_fingerprint(config),
        catalog_generation=catalog_generation,
        destination_fingerprint=destination_token,
        destination_shape=shape_token,
        actions=tuple(actions),
        impact=build_impact(
            actions,
            skip_count=skipped,
            unresolved_count=unresolved,
            companions_left_in_place=companions_left,
            copy_mode=config.copy_instead_of_move,
            converts_media=converts_media,
            embeds_tags=config.ai_tagging_enabled and config.embed_tags_in_files,
        ),
        skip_count=skipped,
        unresolved_count=unresolved,
        unresolved_sources=tuple(unresolved_sources),
        no_action_files=tuple(no_action),
        unique_files_stay=config.run_mode == "deduplicate_only",
        companions_left_in_place=companions_left,
        copy_mode=config.copy_instead_of_move,
        converts_media=converts_media,
        embeds_tags=config.ai_tagging_enabled and config.embed_tags_in_files,
    )


def _planned_no_action(item: dict[str, Any], status: str) -> PlannedNoAction:
    """Record why one previewed file has no transfer."""
    reasons: dict[str, NoActionReason] = {
        "already_in_destination": "already_in_destination",
        "duplicate_unknown": "duplicate_check_unresolved",
        "keep_in_place": "keep_in_place",
    }
    reason = reasons.get(status, "not_placed")
    covered_by = item.get("duplicate_of") if status == "already_in_destination" else None
    if covered_by is not None and item.get("covered_by") == "reference":
        reason = "already_in_reference"
    would_be = item.get("would_be_destination")
    source = Path(str(item["source"]))
    fingerprint = content = None
    with contextlib.suppress(OSError):
        fingerprint, _size, content = _identity_of(item, source)
    return PlannedNoAction(
        source_path=str(source),
        reason=reason,
        covered_by=str(covered_by) if covered_by is not None else None,
        would_be_destination_path=str(would_be) if would_be is not None else None,
        source_fingerprint=fingerprint,
        content_sha256=content,
    )


class FrozenPlanGuard:
    """Mutable consumption state around an immutable plan."""

    def __init__(self, plan: FrozenSortPlan) -> None:
        self.plan = plan
        self._remaining = plan.action_map()
        self._by_file: dict[tuple[str, str | None, str | None], str] = {}
        for identity, action in self._remaining.items():
            self._by_file.setdefault(
                (action.source_path, action.unit_id, action.companion_role), identity
            )
        self._previewed = {
            *(action.source_path for action in plan.actions),
            *(item.source_path for item in plan.no_action_files),
            *plan.unresolved_sources,
        }

    def authorize(
        self,
        source: Path,
        destination: Path,
        *,
        kind: MutationActionKind,
        move: bool,
        unit_id: str | None,
        companion_role: str | None,
    ) -> FrozenSortAction:
        """Return the exact planned action or refuse the mutation."""
        source_effect: SourceEffect = "remove_after_verification" if move else "retained"
        candidate = FrozenSortAction(
            source_path=str(source),
            source_fingerprint=source_fingerprint(source),
            destination_path=str(destination),
            reviewed_destination_path=str(destination),
            kind=kind,
            source_effect=source_effect,
            expected_size_bytes=source.stat().st_size,
            disposition="quarantine" if kind == "quarantine" else "sort",
            unit_id=unit_id,
            companion_role=companion_role,
        )
        planned = self._remaining.get(candidate.identity) or self._beside_unconverted(candidate)
        if planned is None:
            raise PlanAuthorizationError(
                "The executable action differs from the reviewed plan; generate preview again.",
                reason="unplanned_action",
                source_path=str(source),
                destination_path=str(destination),
            )
        if not may_transfer(planned, candidate.source_fingerprint):
            raise PlanAuthorizationError(
                "A planned source changed after preview; generate preview again.",
                reason="source_changed",
                source_path=str(source),
            )
        if planned.expected_size_bytes != candidate.expected_size_bytes:
            raise PlanAuthorizationError(
                "A planned source changed size after preview; generate preview again.",
                reason="source_resized",
                source_path=str(source),
            )
        self._remaining.pop(planned.identity)
        return planned

    def _beside_unconverted(self, candidate: FrozenSortAction) -> FrozenSortAction | None:
        """The action of a sidecar whose main file could not be converted.

        `IMG.jpg.xmp` carries the format of its main file. That file may stay at
        the authorized name it arrives with, so its sidecar may stay beside it.
        """
        planned = self._remaining.get(
            self._by_file.get(
                (candidate.source_path, candidate.unit_id, candidate.companion_role), ""
            )
        )
        if planned is None or planned.unit_primary_path is None:
            return None
        primary = next(
            action
            for action in self.plan.actions
            if action.source_path == planned.unit_primary_path and action.companion_role is None
        )
        beside = companion_destination(
            Path(primary.destination_path), Path(candidate.source_path), Path(primary.source_path)
        )
        same = str(beside) == candidate.destination_path and planned.kind == candidate.kind
        return planned if same and planned.source_effect == candidate.source_effect else None

    def verify_final_destination(
        self,
        source: Path,
        destination: Path,
        *,
        unit_id: str | None,
        companion_role: str | None,
    ) -> None:
        """Refuse a recomputed final path that differs from the reviewed path."""
        if str(source) not in self._previewed:
            raise PlanAuthorizationError(
                "This file was added after the preview and stays where it is; "
                "generate preview again to include it.",
                reason="unplanned_action",
                source_path=str(source),
            )
        planned = self._remaining.get(self._by_file.get((str(source), unit_id, companion_role), ""))
        if planned is None or planned.reviewed_destination_path != str(destination):
            raise PlanAuthorizationError(
                "The final destination differs from the reviewed plan; generate preview again.",
                reason="destination_changed",
                source_path=str(source),
                destination_path=str(destination),
            )

    @property
    def remaining(self) -> tuple[FrozenSortAction, ...]:
        return tuple(self._remaining.values())
