"""Frozen preview plan consumed by the sort executor.

The preview is the point at which a user reviews destinations and consequences.
This contract keeps those decisions immutable and gives the transfer boundary a
small, exact authorization record to check before it writes anything.
"""

from __future__ import annotations

import hashlib
import os
import stat
import uuid
from collections.abc import Sequence
from pathlib import Path
from typing import Any, Literal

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
from app.core.paths import path_identity_key
from app.core.provenance import OutcomeProvenance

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
    """Versioned non-destructive hint used only to detect preview drift."""
    return _fingerprint_of(path.stat())


def _fingerprint_of(observed: os.stat_result) -> str:
    return (
        "v2:cache_hint:"
        f"{observed.st_size}:{observed.st_mtime_ns}:"
        f"{getattr(observed, 'st_ctime_ns', 0)}:{observed.st_ino}"
    )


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
    return _fingerprint_of(observed), observed.st_size


def destination_fingerprint(root: Path) -> str:
    """Hash every destination entry and its current bytes.

    The destination is intentionally outside the input catalog. A generation
    number from that catalog cannot prove that a destination file was not
    added, rewritten, deleted, or renamed. This token covers regular files,
    directories, symlinks, and the identity of special filesystem nodes, so
    those changes invalidate a frozen plan before execution.
    """
    if not root.exists():
        return "destination-v1:missing"
    if not root.is_dir() or root.is_symlink():
        raise OSError(f"destination is not a directory: {root}")
    entries: list[str] = []
    pending = [root]
    while pending:
        directory = pending.pop()
        with os.scandir(directory) as iterator:
            children = sorted(iterator, key=lambda entry: entry.name)
        for entry in children:
            path = Path(entry.path)
            relative = path.relative_to(root).as_posix()
            if entry.is_symlink():
                entries.append(f"link:{relative}:{os.readlink(path)}")
            elif entry.is_dir(follow_symlinks=False):
                # Empty directories are real destination occupants. A newly
                # created one can block a planned file path, and a rename or
                # deletion is still freshness drift even when it has no files.
                entries.append(f"dir:{relative}")
                pending.append(path)
            elif entry.is_file(follow_symlinks=False):
                digest = hashlib.sha256()
                with path.open("rb") as handle:
                    while chunk := handle.read(1024 * 1024):
                        digest.update(chunk)
                entries.append(f"file:{relative}:{digest.hexdigest()}")
            else:
                observed = entry.stat(follow_symlinks=False)
                entries.append(
                    f"other:{relative}:{stat.S_IFMT(observed.st_mode):o}:"
                    f"{observed.st_dev}:{observed.st_ino}:"
                    f"{getattr(observed, 'st_rdev', 0)}:{observed.st_size}"
                )
    payload = "\n".join(sorted(entries)).encode("utf-8")
    return "destination-v1:" + hashlib.sha256(payload).hexdigest()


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

    Set-level rather than hash-keyed because the swap needs both sides. Nothing
    in a frozen action carries a content hash — `source_fingerprint` is a cache
    hint (size, mtime, ctime, inode), deliberately not proof of content — so
    `{sha256: path}` could name the winner but never the losers whose actions
    have to change with it.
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
    ) -> FrozenSortPlan:
        """A new plan in which Review's chosen copy is the one that gets placed.

        The run derives every destination itself, so a plan that merely *said*
        the other copy wins would be a plan the run then contradicts — and
        `FrozenPlanGuard` would abort it as an unplanned action. This therefore
        rewrites the complete set into exactly what a run seeded with the same
        decision will compute: the chosen copy takes its own predicted outcome,
        every other member follows its relative folder under root-level ``_copies``, and
        companions follow their primary.

        The stored plan is never mutated. Decisions belong to one run.
        """
        if not sets:
            return self
        root = Path(source_root)
        draft = _PlanDraft(self.actions)
        for reviewed in sets:
            keeper_index = draft.primary_index(reviewed.keep)
            group_indices = [
                draft.primary_index(source)
                for source in dict.fromkeys((reviewed.keep, *reviewed.demote))
            ]
            if reviewed.keep_all:
                _rewrite_distinct_set(draft, group_indices, copy_mode=self.copy_mode)
                continue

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
            update={"actions": tuple(draft.actions), "reviewed_sets": tuple(sets)}
        )
        return derived.model_copy(update={"impact": derived._impact()})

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


class _PlanDraft:
    """The actions while Review's decisions are applied, indexed once.

    A library can carry thousands of actions and hundreds of decisions. Lookup
    by file, by media unit and by reserved name is therefore built a single
    time and kept current, so one decision costs only the files it names.
    """

    def __init__(self, actions: Sequence[FrozenSortAction]) -> None:
        self.actions = list(actions)
        self._primaries: dict[str, int] = {}
        self._units: dict[str, list[int]] = {}
        for index, action in enumerate(self.actions):
            if action.companion_role is None:
                self._primaries.setdefault(action.source_path, index)
            if action.unit_id is not None:
                self._units.setdefault(action.unit_id, []).append(index)
        self._reserved: CountedReservations | None = None
        self._folders: dict[Path, Path] = {}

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

    def companions(self, unit_id: str | None) -> list[int]:
        """Every companion action travelling with one unit."""
        if unit_id is None:
            return []
        return [
            index
            for index in self._units.get(unit_id, ())
            if self.actions[index].companion_role is not None
        ]

    def release(self, primary_indices: Sequence[int]) -> CountedReservations:
        """Free the names held by these units and return everybody else's."""
        if self._reserved is None:
            self._reserved = CountedReservations()
            for action in self.actions:
                self._reserved.add(self._reviewed_key(action))
        for index in self._members(primary_indices):
            self._reserved.release(self._reviewed_key(self.actions[index]))
        return self._reserved

    def reserve_companions(self, primary_indices: Sequence[int]) -> None:
        """Take the final companion names; primaries reserve theirs when chosen."""
        assert self._reserved is not None
        for index in self._members(primary_indices) - set(primary_indices):
            self._reserved.add(self._reviewed_key(self.actions[index]))

    def _reviewed_key(self, action: FrozenSortAction) -> str:
        return reservation_key(Path(action.reviewed_destination_path), self._folders)

    def _members(self, primary_indices: Sequence[int]) -> set[int]:
        members = set(primary_indices)
        for index in primary_indices:
            unit_id = self.actions[index].unit_id
            if unit_id is not None:
                members.update(self._units[unit_id])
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


def _companion_roles(draft: _PlanDraft, unit_id: str | None) -> list[str]:
    """Every companion travelling with one unit, by role."""
    return sorted(str(draft.actions[index].companion_role) for index in draft.companions(unit_id))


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
    promoted_roles = _companion_roles(draft, promoted.unit_id)
    demoted_roles = _companion_roles(draft, demoted.unit_id)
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


def _is_root_set_aside_destination(path: Path) -> bool:
    """Whether a keeper's own outcome is one of the three root categories."""
    root_folders = frozenset(QUARANTINE_FOLDERS.values())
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
    keeper_destination = reserve_destination(own_destination, reserved)
    keeper_is_set_aside = _is_root_set_aside_destination(keeper_destination)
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

    loser_indices = sorted(
        (index for index in primary_indices if index != keeper_index),
        key=lambda index: actions[index].source_path,
    )
    for loser_index in loser_indices:
        loser = actions[loser_index]
        loser_root = Path(loser.source_root or source_root)
        recorded_root = selected.destination_root or loser.destination_root
        destination_root = Path(recorded_root) if recorded_root else None
        proposed = copy_destination(
            keeper_destination,
            Path(selected.source_path),
            Path(loser.source_path),
            loser_root,
            destination_root=destination_root,
        )
        copy_path = reserve_destination(proposed, reserved)
        provenance = (
            contextualize_copy(
                loser.provenance,
                destination=copy_path,
                destination_root=destination_root or _destination_root(keeper_destination),
                keeper=Path(selected.source_path),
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
                "keeper_path": selected.source_path,
                "provenance": provenance,
            }
        )

    _companions_follow(draft, primary_indices)


def _companions_follow(draft: _PlanDraft, primary_indices: Sequence[int]) -> None:
    """Send every companion beside the place its primary was just given."""
    for primary_index in primary_indices:
        primary = draft.actions[primary_index]
        for index in draft.companions(primary.unit_id):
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
    draft.reserve_companions(primary_indices)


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
        reviewed_destination = reserve_destination(own, reserved)
        set_aside = _is_root_set_aside_destination(reviewed_destination)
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
    sortable_primaries = sum(
        action.disposition == "sort" and action.companion_role is None for action in actions
    )
    return FrozenSortImpact(
        # A count of reviewed primary files the run will act on, not a flag.
        # Companions are separate actions but remain part of their primary's
        # group, so preflight must not count them twice.
        actionable_groups=sum(action.companion_role is None for action in actions),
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
        conversion_originals_retained=sortable_primaries if converts_media else 0,
        estimated_converted_bytes=(
            sum(
                action.expected_size_bytes
                for action in actions
                if action.disposition == "sort" and action.companion_role is None
            )
            if converts_media
            else 0
        ),
        companions_left_in_place=companions_left_in_place,
        embedded_tag_count=sortable_primaries if embeds_tags else 0,
        unresolved_count=unresolved_count,
    )


def build_frozen_sort_plan(
    items: list[dict[str, Any]],
    config: Config,
    *,
    catalog_generation: int = 0,
    destination_token: str | None = None,
) -> FrozenSortPlan:
    """Freeze preview outcomes and derive their impact from those same actions."""
    actions: list[FrozenSortAction] = []
    skipped = 0
    unresolved = 0
    unresolved_sources: list[str] = []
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
            planned_fingerprint, measured_size = measured_identity(source_path)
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
                    # Measured here, not carried over from the preview record:
                    # the stat above already succeeded, so there is no reason to
                    # trust a number taken minutes ago that may have been a
                    # fallback `0` for a file the preview could not read.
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
                    # `keeper_path` means "this file follows another copy", and
                    # only a quarantining status means that.
                    keeper_path=(
                        str(item["duplicate_of"])
                        if status in quarantine_statuses and item.get("duplicate_of") is not None
                        else None
                    ),
                    ai_tags=(
                        tuple(str(tag) for tag in item["ai_tags"])
                        if isinstance(item.get("ai_tags"), list)
                        else None
                    ),
                )
            )
        for companion in item.get("companions") or []:
            if companion.get("status") == "left_in_place":
                companions_left += 1
                continue
            companion_source = companion.get("source")
            companion_destination = companion.get("destination")
            if not companion_source or not companion_destination:
                continue
            source_path = Path(str(companion_source))
            try:
                companion_fingerprint, companion_size = measured_identity(source_path)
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
                    kind="copy" if config.copy_instead_of_move else "move",
                    source_effect=(
                        "retained" if config.copy_instead_of_move else "remove_after_verification"
                    ),
                    expected_size_bytes=companion_size,
                    disposition="sort",
                    unit_id=item.get("unit_id"),
                    companion_role=companion.get("role"),
                    source_root=str(item.get("source_root") or config.source_directory),
                    destination_root=str(config.target_directory),
                    resolved_date=(
                        str(companion["extracted_date"])
                        if companion.get("extracted_date") is not None
                        else None
                    ),
                    would_be_destination_path=str(companion_destination),
                    keeper_path=(
                        str(item["duplicate_of"])
                        if status == "duplicate" and item.get("duplicate_of") is not None
                        else None
                    ),
                )
            )

    converts_media = config.convert_images or config.convert_videos
    if destination_token is None and config.target_directory:
        try:
            destination_token = destination_fingerprint(Path(config.target_directory))
        except OSError:
            # The plan remains reviewable, but a live start will fail closed
            # because it has no complete destination evidence.
            destination_token = None
    return FrozenSortPlan(
        plan_id=f"sortplan_{uuid.uuid4().hex[:20]}",
        config_fingerprint=config_fingerprint(config),
        catalog_generation=catalog_generation,
        destination_fingerprint=destination_token,
        actions=tuple(actions),
        impact=build_impact(
            actions,
            skip_count=skipped,
            unresolved_count=unresolved,
            companions_left_in_place=companions_left,
            copy_mode=config.copy_instead_of_move,
            converts_media=converts_media,
            embeds_tags=config.embed_tags_in_files,
        ),
        skip_count=skipped,
        unresolved_count=unresolved,
        unresolved_sources=tuple(unresolved_sources),
        companions_left_in_place=companions_left,
        copy_mode=config.copy_instead_of_move,
        converts_media=converts_media,
        embeds_tags=config.embed_tags_in_files,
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
        planned = self._remaining.get(candidate.identity)
        if planned is None:
            raise PlanAuthorizationError(
                "The executable action differs from the reviewed plan; generate preview again.",
                reason="unplanned_action",
                source_path=str(source),
                destination_path=str(destination),
            )
        if planned.source_fingerprint != candidate.source_fingerprint:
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
        self._remaining.pop(candidate.identity)
        return planned

    def verify_final_destination(
        self,
        source: Path,
        destination: Path,
        *,
        unit_id: str | None,
        companion_role: str | None,
    ) -> None:
        """Refuse a recomputed final path that differs from the reviewed path."""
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
