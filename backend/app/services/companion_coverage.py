"""Whether the companions of an already sorted file reached the library too.

Finding a primary's bytes in the destination says nothing about its sidecar,
motion part or audio note. This compares every companion by content with the
place it would have beside that primary, and tells apart what may be completed
and what must be left alone.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from app.core.destination_paths import (
    CONTEXTUAL_COPY_FOLDER,
    companion_destination,
    copy_destination,
    reservation_key,
)
from app.core.root_guard import is_within
from app.services.verified_transfer import stream_sha256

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
            "An identical main file is in the library, but not from this folder; "
            "this companion stays in the source."
        )


def companion_coverage(
    primary: Path,
    companions: Sequence[Path],
    found: Path,
    *,
    would_be: Path | None,
    source_root: Path,
    destination_root: Path,
) -> dict[Path, CompanionCoverage]:
    """Compare ``companions`` with the library copy ``found`` of their primary."""
    if would_be is not None and found != would_be and same_content(primary, would_be):
        # Several identical files exist; this unit's own name is the better witness.
        found = would_be
    if is_within(destination_root / CONTEXTUAL_COPY_FOLDER, found) or _is_own_placement(
        # The index never offers a set-aside copy. A match among them was looked
        # up under this unit's own name.
        primary,
        companions,
        found,
        would_be,
    ):
        return _compare(primary, companions, found, own=True)
    set_aside = _earlier_copies(primary, found, source_root, destination_root)
    for placement in (found, *set_aside):
        compared = _compare(primary, companions, placement, own=False)
        if all(item.state == "covered" for item in compared.values()):
            return compared
    if len(set_aside) == 1:
        return _compare(primary, companions, set_aside[0], own=True)
    return _compare(primary, companions, found, own=False)


def existing_placement(source: Path, planned: Path) -> Path | None:
    """The identical file an earlier run already put at ``planned``, if any.

    The review folders are not part of the comparison index, so nothing else
    recognises them; without this every further run added one more suffixed copy.
    """
    candidate = planned
    number = 0
    while True:
        if same_content(source, candidate):
            return candidate
        # The first suffix is checked even when the plain name is free again.
        if number and not candidate.exists():
            return None
        number += 1
        candidate = planned.with_name(f"{planned.stem}_{number:03d}{planned.suffix}")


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


def _is_own_placement(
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
