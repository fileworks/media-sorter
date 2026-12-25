"""Where a planned file goes — pure path policy, no I/O and no services.

`core/sort_plan.py` imported these from `app.services.destination` and
`app.services.outcome_provenance`, which inverted the dependency the rest of the
codebase maintains: `core` holds the rules, `services` performs the work. The
cycle was type-only in practice, but it meant the plan model could not be
imported without dragging in the conversion service, the extraction service and
the AI classifier behind them.

Everything here is a pure function of its arguments or a constant. The only
exception is `reserve_destination`, which consults the filesystem to avoid
colliding with a file that already exists — that is a *read*, and the collision
rule it implements is policy rather than work.

`services/destination.py` and `services/outcome_provenance.py` re-export these
names, so every existing import keeps working.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from pathlib import Path
from typing import Protocol

from app.core.media_units import EDIT_SIDECAR_EXTENSIONS, JPEG_EXTENSIONS
from app.core.paths import path_identity_key
from app.core.provenance import OutcomeProvenance, PathSegmentProvenance
from app.utils.path_utils import sanitize_path_segment

#: Which review folder each non-sorting outcome is placed under. Read by
#: `quarantine_dir`, and by the catalog when recognising folders older versions
#: created.
QUARANTINE_FOLDERS: dict[str, str] = {
    "unknown": "_undated",
    "future": "_undated",
    "failed": "_corrupted",
    "corrupted": "_corrupted",
    "junk": "_junk",
}

#: Root-level branch for duplicate copies, mirroring their keeper's folders.
CONTEXTUAL_COPY_FOLDER = "_copies"


def copy_destination(
    keeper_destination: Path,
    keeper_source: Path,
    copy_source: Path,
    source_root: Path,
    *,
    destination_root: Path | None,
) -> Path:
    """Mirror the keeper's relative folder beneath root-level ``_copies``.

    The caller applies the shared collision reservation, exactly as for every
    other planned path. The leaf name makes both relationships readable on
    disk: which file won and which input root supplied this copy.

    ``None`` is reserved for old frozen plans without a recorded library root;
    their existing adjacent layout is retained rather than guessing a boundary.
    """
    if destination_root is None:
        relative = Path()
        base = keeper_destination.parent
    else:
        try:
            relative = keeper_destination.parent.relative_to(destination_root)
        except ValueError as exc:
            raise ValueError("the duplicate keeper must be inside the destination root") from exc
        if ".." in relative.parts:
            raise ValueError("the duplicate keeper must be inside the destination root")
        base = destination_root
    if CONTEXTUAL_COPY_FOLDER in relative.parts or (
        destination_root is None and keeper_destination.parent.name == CONTEXTUAL_COPY_FOLDER
    ):
        raise ValueError("a duplicate keeper cannot itself be inside _copies")

    root_label = sanitize_path_segment(source_root.name) or "source"
    keeper_label = sanitize_path_segment(keeper_source.stem) or "keeper"
    filename = f"{keeper_label} — from {root_label}{copy_source.suffix}"
    return base / CONTEXTUAL_COPY_FOLDER / relative / filename


class Reservations(Protocol):
    """The names already promised to planned files; a plain ``set`` will do."""

    def __contains__(self, key: object, /) -> bool: ...

    def add(self, key: str, /) -> None: ...


class CountedReservations:
    """Reservations that can be handed back when one decision changes.

    Applying a duplicate decision frees the names of one set and reserves new
    ones. Rebuilding every other file's reservation for that made each decision
    cost a path resolution per planned file; counting them does not.
    """

    def __init__(self) -> None:
        self._counts: Counter[str] = Counter()

    def __contains__(self, key: object, /) -> bool:
        return key in self._counts

    def add(self, key: str, /) -> None:
        self._counts[key] += 1

    def release(self, key: str) -> None:
        if self._counts[key] <= 1:
            del self._counts[key]
        else:
            self._counts[key] -= 1


def reserve_destination(
    path: Path,
    reserved: Reservations,
    *,
    source: Path | None = None,
    companions: Sequence[Path] = (),
) -> Path:
    """Return and reserve the first collision-free deterministic path.

    Companions inherit their primary's final stem, so a name is only free when
    every companion's name beside it is free as well. The whole unit takes the
    same suffix; otherwise one of two equally named sidecars would be lost.
    A file that will be converted first arrives in its own format, and stays that
    way when the conversion fails, so those names must be free too.

    The reservation set holds `path_identity_key` strings rather than `Path`
    objects (C-06). Keyed by `Path`, two spellings of one accented name — NFC
    from a camera, NFD from macOS — reserved separately and both planned onto
    the same file.

    Folding case here is deliberately the conservative direction: on a
    case-sensitive filesystem it can add a `_001` suffix that was not strictly
    needed, which is a cosmetic cost. Not folding it would let two planned
    files collide on the case-insensitive filesystems most users have.
    """
    candidate = path
    stem, suffix = path.stem, path.suffix
    counter = 0
    while True:
        names = [
            candidate,
            *(companion_destination(candidate, companion, source) for companion in companions),
        ]
        if source is not None and candidate.suffix.casefold() != source.suffix.casefold():
            unconverted = initial_transfer_destination(candidate, source)
            names.append(unconverted)
            names.extend(companion_destination(unconverted, item, source) for item in companions)
        keys = [reservation_key(name) for name in names]
        if not any(key in reserved or name.exists() for key, name in zip(keys, names, strict=True)):
            break
        counter += 1
        candidate = path.parent / f"{stem}_{counter:03d}{suffix}"
    for key in keys:
        reserved.add(key)
    return candidate


def reservation_key(path: Path, folders: dict[Path, Path] | None = None) -> str:
    """The one spelling under which a planned path is compared with the others.

    Only the folder is resolved: the planned file itself does not exist yet, and
    resolving a missing path is slow on Windows. ``folders`` lets a caller that
    asks about thousands of files resolve each folder once.
    """
    parent = None if folders is None else folders.get(path.parent)
    if parent is None:
        parent = path.parent.resolve(strict=False)
        if folders is not None:
            folders[path.parent] = parent
    return path_identity_key(str(parent / path.name))


def initial_transfer_destination(reviewed_destination: Path, source: Path) -> Path:
    """Use the reviewed spelling unless conversion needs a different input format."""
    if reviewed_destination.suffix.casefold() == source.suffix.casefold():
        return reviewed_destination
    return reviewed_destination.with_suffix(source.suffix)


def destination_beside(proposed: Path, source: Path, companions: Sequence[Path]) -> Path:
    """The place of a main file whose companion already has the wanted format.

    A camera that saves RAW and JPEG has done the conversion itself. Converting
    the RAW as well would give two files of one unit the same name, so it keeps
    its own format.
    """

    def name_and_format(path: Path) -> str:
        jpeg = path.suffix.lower() in JPEG_EXTENSIONS
        return reservation_key(path.with_suffix(".jpg") if jpeg else path)

    own = name_and_format(proposed)
    if proposed.suffix.casefold() != source.suffix.casefold() and any(
        name_and_format(companion_destination(proposed, companion, source)) == own
        for companion in companions
    ):
        return initial_transfer_destination(proposed, source)
    return proposed


def companion_destination(
    primary_destination: Path, companion: Path, primary_source: Path | None = None
) -> Path:
    """Place a member beside its primary, inheriting its final collision stem."""
    anchor = companion.with_suffix("")
    if (
        companion.suffix.lower() in EDIT_SIDECAR_EXTENSIONS
        and primary_source is not None
        and path_identity_key(anchor.stem) == path_identity_key(primary_source.stem)
        and anchor.suffix
    ):
        # Keep filename-qualified sidecars distinct from stem-only editor files.
        # A primary's suffix can change on rename/conversion; siblings keep theirs.
        suffix = (
            primary_destination.suffix
            if path_identity_key(str(anchor)) == path_identity_key(str(primary_source))
            else anchor.suffix
        )
        return primary_destination.with_name(primary_destination.stem + suffix + companion.suffix)
    return primary_destination.with_name(primary_destination.stem + companion.suffix)


def contextualize_copy(
    provenance: OutcomeProvenance,
    *,
    destination: Path,
    destination_root: Path,
    keeper: Path,
) -> OutcomeProvenance:
    """Attribute the actual keeper-relative path without borrowing the copy's date.

    A copy whose own metadata says 2021 can legitimately follow a keeper into
    2019. Reusing the ordinary date segments would therefore be a persuasive
    lie. Each inherited folder is explicitly attributed to the keeper instead.
    """
    try:
        relative = destination.relative_to(destination_root)
    except ValueError:
        relative = destination
    parts = relative.parts
    contextual = [
        PathSegmentProvenance(
            segment=segment,
            decision="quarantine",
            detail=f"follows kept copy {keeper.name}",
        )
        for segment in parts[:-1]
    ]
    if parts:
        contextual.append(
            PathSegmentProvenance(
                segment=parts[-1],
                decision="original_name",
                detail=f"named for kept copy {keeper.stem} and its source root",
            )
        )
    return provenance.model_copy(update={"path": tuple(contextual[:16])})
