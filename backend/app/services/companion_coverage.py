"""Whether the companions of an already sorted file reached the library too.

Finding a primary's bytes in the destination says nothing about its sidecar,
motion part or audio note. This compares every companion by content with the
place it would have beside that primary. It only looks: a companion that is not
there stays in the source and is reported.
"""

from __future__ import annotations

import os
import re
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Literal

from app.core.destination_paths import (
    companion_destination,
    copy_destination,
    reservation_key,
)
from app.core.paths import path_identity_key
from app.core.root_guard import is_within
from app.core.sort_plan import source_fingerprint
from app.services.verified_transfer import stream_sha256
from app.utils.change_time import change_time_ns, is_settled

CoverageState = Literal["covered", "missing", "conflict"]

#: The interface translates this sentence, see ``runLog.ts``.
COMPANION_NOT_THERE = (
    "The main file is already in the library, but this companion is not; it stays in the source."
)


@dataclass(frozen=True)
class CompanionCoverage:
    state: CoverageState
    path: Path

    @property
    def explanation(self) -> str | None:
        if self.state == "covered":
            return None
        if self.state == "conflict":
            return (
                f"The library already has a {self.path.name} that is different or cannot be read; "
                "this companion stays in the source."
            )
        return COMPANION_NOT_THERE


def companion_coverage(
    primary: Path,
    companions: Sequence[Path],
    found: Path,
    *,
    run: str,
    would_be: Path | None,
    source_root: Path,
    destination_root: Path,
) -> dict[Path, CompanionCoverage]:
    """Compare ``companions`` with the library copy ``found`` of their primary.

    Identical photos can lie in several places, each with its own notes. A companion
    that lies beside any of them is there. One that lies beside none is never added:
    nothing proves which of them it belongs to. ``run`` names the preview or run that asks.
    """

    def places() -> Iterator[Path]:
        yield found
        if is_within(destination_root, found):
            if would_be is not None:
                yield from (place for place in _numbered(would_be) if same_content(place, found))
            yield from _earlier_copies(primary, found, source_root, destination_root, run)

    seen: list[dict[Path, CompanionCoverage]] = []
    for place in places():
        seen.append(_compare(primary, companions, place))
        if all(each.state == "covered" for each in seen[-1].values()):
            # Nothing is left to look for, and a review folder can be large.
            break
    result: dict[Path, CompanionCoverage] = {}
    for companion in companions:
        # ``a.jpg.xmp`` belongs to ``a.jpg`` and counts only beside that very file.
        host = next((each for each in companions if _names(companion, each)), None)
        result[companion] = next(
            (
                each[companion]
                for each in seen
                if each[companion].state == "covered"
                and (host is None or each[host].state == "covered")
            ),
            # Beside another file of that name, equal edits are not these edits.
            CompanionCoverage("missing", seen[0][companion].path)
            if seen[0][companion].state == "covered"
            else seen[0][companion],
        )
    return result


def _names(sidecar: Path, media: Path) -> bool:
    return path_identity_key(sidecar.name).startswith(f"{path_identity_key(media.name)}.")


def _numbered(planned: Path) -> list[Path]:
    """The file at ``planned`` and those that got a number because of it."""
    try:
        names = _numbered_names_of(planned.parent).get(planned.name.casefold(), [])
    except OSError:
        return []
    return [planned, *(planned.with_name(name) for name in names)]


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
    return _same(left, right, _digest)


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
    return _same(left, right, lambda path: stream_sha256(path)[0])


def _same(left: Path, right: Path, digest: Callable[[Path], str]) -> bool:
    try:
        if left.stat().st_size != right.stat().st_size:
            return False
        before = source_fingerprint(left), source_fingerprint(right)
        # A file replaced while the other one was read is not what was compared.
        return digest(left) == digest(right) and before == (
            source_fingerprint(left),
            source_fingerprint(right),
        )
    except (OSError, ValueError):
        return False


def _compare(
    primary: Path, companions: Sequence[Path], placement: Path
) -> dict[Path, CompanionCoverage]:
    compared: dict[Path, CompanionCoverage] = {}
    for companion in companions:
        path = companion_destination(placement, companion, primary)
        state: CoverageState
        if path.exists():
            state = "covered" if same_content(companion, path) else "conflict"
        else:
            state = "missing"
        compared[companion] = CompanionCoverage(state, path)
    return compared


def is_own_placement(
    primary: Path, companions: Sequence[Path], found: Path, would_be: Path | None
) -> bool:
    """Whether an earlier run of this unit put ``found`` there.

    A library may hold the same bytes for unrelated reasons, and a sidecar must
    never be attached to such a file. Only the unit's own reviewed name counts,
    or its collision suffix while the plain name is still taken.
    """
    if would_be is None:
        return False
    if reservation_key(found) == reservation_key(would_be):
        return True
    if (
        reservation_key(found.parent) != reservation_key(would_be.parent)
        or found.suffix.casefold() != would_be.suffix.casefold()
        or not re.fullmatch(re.escape(would_be.stem) + r"_\d{3,}", found.stem, flags=re.IGNORECASE)
    ):
        return False
    return would_be.exists() or any(
        companion_destination(would_be, companion, primary).exists() for companion in companions
    )


def _earlier_copies(
    primary: Path, found: Path, source_root: Path, destination_root: Path, run: str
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
        names = _names_by_size(copied.parent, run).get(primary.stat().st_size, ())
    except OSError:
        return []
    return [
        entry
        for entry in map(copied.parent.joinpath, names)
        if entry.suffix.casefold() == primary.suffix.casefold()
        and pattern.fullmatch(entry.stem)
        and _same_remembered(entry, primary)
    ]


def _names_by_size(folder: Path, run: str) -> dict[int, list[str]]:
    """The names in a folder by file size, so that only possible copies are read.

    Remembered for one preview or run only: a file rewritten in place leaves no
    trace on its folder.
    """
    changed = change_time_ns(folder)
    remembered = _listings(run)
    if folder in remembered and remembered[folder][0] == changed:
        return remembered[folder][1]
    sizes: dict[int, list[str]] = {}
    with os.scandir(folder) as entries:
        for entry in entries:
            if entry.is_file():
                sizes.setdefault(entry.stat().st_size, []).append(entry.name)
    for names in sizes.values():
        names.sort()
    if is_settled(changed):
        remembered[folder] = (changed, sizes)
    return sizes


@lru_cache(maxsize=2)
def _listings(_run: str) -> dict[Path, tuple[int, dict[int, list[str]]]]:
    return {}
