"""Whether the companions of an already sorted file reached the library too.

Finding a primary's bytes in the destination says nothing about its sidecar,
motion part or audio note. This compares every companion by content with the
place it would have beside that primary, and tells apart what may be completed
and what must be left alone.
"""

from __future__ import annotations

import os
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Literal

from app.core.destination_paths import (
    CONTEXTUAL_COPY_FOLDER,
    companion_destination,
    copy_destination,
    reservation_key,
)
from app.core.paths import path_identity_key, paths_refer_to_same_file
from app.core.root_guard import is_within
from app.services.verified_transfer import stream_sha256
from app.utils.change_time import change_time_ns, is_settled

CoverageState = Literal["covered", "missing", "conflict", "unrelated"]


@dataclass(frozen=True)
class CompanionCoverage:
    #: ``missing`` is the only state that may be repaired: the primary is this
    #: unit's own earlier placement and the companion's name is still free.
    state: CoverageState
    path: Path

    @property
    def explanation(self) -> str | None:
        if self.state == "covered":
            return None
        if self.state == "missing":
            return (
                "The main file is already in the library but this companion is not; "
                "it is added beside it."
            )
        if self.state == "conflict":
            return (
                f"The library already has a different {self.path.name}; "
                "this companion stays in the source."
            )
        return (
            "The main file is already in the library, but nothing shows that it came from "
            "here; this companion stays in the source."
        )


def companion_coverage(
    primary: Path,
    companions: Sequence[Path],
    found: Path,
    *,
    would_be: Path | None,
    source_root: Path,
    destination_root: Path,
    origin_of: Callable[[Path], str | None] = lambda _placement: None,
    placements_of: Callable[[Path], Sequence[str]] = lambda _source: (),
) -> dict[Path, CompanionCoverage]:
    """Compare ``companions`` with the library copy ``found`` of their primary.

    Identical photos can lie in several places, each with its own notes. So:

    1. Companions that lie beside any of this photo's places are in the library.
    2. One is added only beside the place a recorded run gave this very file, or,
       without a record, where the names leave no other choice.
    3. Otherwise it stays in the source, and the preview says so.

    ``origin_of`` names the file a recorded run put at a place in the library, and
    ``placements_of`` the places where runs put a file, the latest first.
    """

    def from_here(placement: Path) -> bool | None:
        origin = origin_of(placement)
        return None if origin is None else _is_same_place(Path(origin), primary)

    recorded = [
        place
        for place in map(Path, placements_of(primary))
        if is_within(destination_root, place) and place.is_file()
    ]
    inside = is_within(destination_root, found)
    if inside and would_be is not None and found != would_be and same_content(found, would_be):
        # Several identical files exist; this unit's own name is the better witness.
        found = would_be
    set_aside = _earlier_copies(primary, found, source_root, destination_root) if inside else []

    for place in (found, *recorded, *set_aside):
        compared = _compare(primary, companions, place, own=False)
        if all(item.state == "covered" for item in compared.values()):
            return compared
    if not inside:
        # A "Compare only" folder is never completed.
        return _compare(primary, companions, found, own=False)

    for place in recorded:
        if from_here(place) and (same_content(place, primary) or same_content(place, found)):
            return _compare(primary, companions, place, own=True)
    others = [place for place in set_aside if place != found]
    if is_within(destination_root / CONTEXTUAL_COPY_FOLDER, found) or is_own_placement(
        # The index never offers a set-aside copy. A match among them was looked
        # up under this unit's own name.
        primary,
        companions,
        found,
        would_be,
    ):
        candidates = [found, *others]
    else:
        candidates = others
    if len(candidates) == 1 and from_here(candidates[0]) is not False:
        return _compare(primary, companions, candidates[0], own=True)
    return _compare(primary, companions, found, own=False)


def _is_same_place(recorded: Path, current: Path) -> bool:
    """Whether a recorded source is this one, however its folder is written.

    The folders are compared on the disk: ``straße`` and ``strasse`` are two, a drive
    letter and the share behind it are one. Two names for one content are two files.
    """
    names = (path_identity_key(path.name, case_sensitive=True) for path in (recorded, current))
    return len({os.path.normcase(name) for name in names}) == 1 and paths_refer_to_same_file(
        recorded.parent, current.parent
    )


def existing_placement(
    source: Path,
    planned: Path,
    companions: Sequence[Path] = (),
    *,
    same: Callable[[Path, Path], bool] | None = None,
) -> Path | None:
    """The identical file an earlier run already put at ``planned``, if any.

    The review folders are not part of the comparison index, so nothing else
    recognises them; without this every further run added one more suffixed copy.
    With ``companions``, each of them must lie beside it as well.
    """
    same = same or same_content

    def holds(candidate: Path) -> bool:
        return same(source, candidate) and all(
            same(companion, companion_destination(candidate, companion, source))
            for companion in companions
        )

    if holds(planned):
        return planned
    # A deleted file leaves a gap, so the names are listed instead of counted.
    try:
        numbered = _numbered_names_of(planned.parent)
    except OSError:
        return None
    names = numbered.get(planned.name.casefold(), ())
    return next((path for name in names if holds(path := planned.with_name(name))), None)


def _numbered_names_of(folder: Path) -> dict[str, list[str]]:
    """The names like ``photo_002.jpg`` in a folder, by the name without the number.

    A review folder can hold thousands of files, and every one of them asks. The
    list is kept only while every further change of the folder would show.
    """
    changed = change_time_ns(folder)
    if not is_settled(changed):
        return _numbered_names.__wrapped__(folder, changed)
    return _numbered_names(folder, changed)


@lru_cache(maxsize=64)
def _numbered_names(folder: Path, _changed: int) -> dict[str, list[str]]:
    numbered: dict[str, list[str]] = {}
    with os.scandir(folder) as entries:
        for entry in entries:
            if match := re.fullmatch(r"(.+)_\d{3,}(\.[^.]*)?", entry.name):
                plain = f"{match[1]}{match[2] or ''}".casefold()
                numbered.setdefault(plain, []).append(entry.name)
    for names in numbered.values():
        names.sort()
    return numbered


def known_placement(source: Path, planned: Path, companions: Sequence[Path] = ()) -> Path | None:
    """``existing_placement`` for Review, which asks again after every decision.

    A file is read once and again only after it changed. The run itself compares the
    bytes anew before it relies on the answer.
    """
    return existing_placement(source, planned, companions, same=_same_remembered)


def _same_remembered(left: Path, right: Path) -> bool:
    try:
        if left.stat().st_size != right.stat().st_size:
            return False
        return _digest(left) == _digest(right)
    except (OSError, ValueError):
        return False


def _digest(path: Path) -> str:
    changed = change_time_ns(path)
    if not is_settled(changed):
        return stream_sha256(path)[0]
    stat = path.stat()
    return _remembered_digest(path, stat.st_size, stat.st_mtime_ns, changed)


@lru_cache(maxsize=20_000)
def _remembered_digest(path: Path, _size: int, _modified: int, _changed: int) -> str:
    return stream_sha256(path)[0]


def same_content(left: Path, right: Path) -> bool:
    """Byte identity; an unreadable file is never identical to anything."""
    try:
        if left.stat().st_size != right.stat().st_size:
            return False
        return stream_sha256(left)[0] == stream_sha256(right)[0]
    except (OSError, ValueError):
        return False


def _compare(
    primary: Path, companions: Sequence[Path], placement: Path, *, own: bool
) -> dict[Path, CompanionCoverage]:
    compared: dict[Path, CompanionCoverage] = {}
    for companion in companions:
        path = companion_destination(placement, companion, primary)
        state: CoverageState
        if path.exists():
            state = "covered" if same_content(companion, path) else "conflict"
        else:
            state = "missing" if own else "unrelated"
        compared[companion] = CompanionCoverage(state, path)
    return compared


def is_own_placement(
    primary: Path, companions: Sequence[Path], found: Path, would_be: Path | None
) -> bool:
    """Whether an earlier run of this unit put ``found`` there.

    A library may hold the same bytes for unrelated reasons, and a sidecar must
    never be attached to such a file. Only the unit's own reviewed name counts,
    or its collision suffix while the plain name is still taken. A file that was
    not converted, because it could not be or its unit has that format already,
    lies there under its own suffix.
    """
    if would_be is None:
        return False
    wanted = would_be
    if found.suffix.casefold() == primary.suffix.casefold():
        would_be = would_be.with_suffix(found.suffix)
    if reservation_key(found) == reservation_key(would_be):
        return True
    if (
        reservation_key(found.parent) != reservation_key(would_be.parent)
        or found.suffix.casefold() != would_be.suffix.casefold()
        or not re.fullmatch(re.escape(would_be.stem) + r"_\d{3,}", found.stem, flags=re.IGNORECASE)
    ):
        return False
    return any(
        place.exists()
        or any(companion_destination(place, each, primary).exists() for each in companions)
        # Before it was converted, the file lay there under its own suffix.
        for place in {would_be, wanted, wanted.with_suffix(primary.suffix)}
    )


def _earlier_copies(
    primary: Path, found: Path, source_root: Path, destination_root: Path
) -> list[Path]:
    """Identical files an earlier run set aside from this input behind ``found``."""
    try:
        copied = copy_destination(
            found, Path("k"), primary, source_root, destination_root=destination_root
        )
    except ValueError:
        return []
    # "<keeper> — from <input>": the keeper's source name is not known here.
    marker = copied.stem[1:]
    pattern = re.compile(r".*" + re.escape(marker) + r"(_\d{3,})?", flags=re.IGNORECASE)
    try:
        return sorted(
            entry
            for entry in copied.parent.iterdir()
            if entry.suffix.casefold() == primary.suffix.casefold()
            and pattern.fullmatch(entry.stem)
            and same_content(entry, primary)
        )
    except OSError:
        return []
