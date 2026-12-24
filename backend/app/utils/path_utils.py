"""Path matching helpers shared by the filesystem and analysis services."""

import fnmatch
import os
import re
import stat
from pathlib import Path
from typing import Literal

from app.core.exceptions import PathOverlapError, SourceUnavailableError

# Characters that are illegal in a path segment on Windows (a superset of what
# POSIX forbids), plus ASCII control characters. Stripped from any user-supplied
# folder name before it becomes a directory.
_INVALID_SEGMENT_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')

# Reserved Windows device names — a folder named exactly one of these (optionally
# with an extension) is unusable on Windows, so we reject it outright.
_RESERVED_SEGMENT_NAMES: frozenset[str] = frozenset(
    {"CON", "PRN", "AUX", "NUL"}
    | {f"COM{i}" for i in range(1, 10)}
    | {f"LPT{i}" for i in range(1, 10)}
)

# Cap a sanitized segment so a pathological category/camera name can't blow past
# filesystem name limits (255 is the common max; 64 is generous for a label).
_MAX_SEGMENT_LENGTH = 64

# Leave ample room for an extension and collision suffix below the common
# 255-character filename limit. Full path limits are filesystem-dependent and
# are still handled as per-file execution failures; this bound prevents a
# user-supplied rename pattern from creating an overlong leaf by itself.
MAX_FILENAME_STEM_BYTES = 180


def sanitize_path_segment(name: str, max_length: int = _MAX_SEGMENT_LENGTH) -> str:
    """Return a filesystem-safe single path segment derived from *name*, or ``""``.

    Used for user-supplied folder names (Smart Categorization categories, the
    camera-model subfolder) at both validation time (reject bad input) and build
    time (defence in depth). The transform is deterministic and idempotent:

    - strip surrounding whitespace;
    - drop characters illegal on Windows/POSIX and ASCII control chars;
    - neutralise ``..`` parent-traversal sequences;
    - collapse internal whitespace to single spaces;
    - strip leading/trailing dots and spaces (invalid/awkward on Windows);
    - reject reserved Windows device names (``CON``, ``COM1`` …) → ``""``;
    - cap the length to *max_length*.

    Returns ``""`` when nothing safe remains, so callers can fall back to a fixed
    constant (e.g. ``_uncategorized``).
    """
    if not name:
        return ""
    s = _INVALID_SEGMENT_CHARS.sub("", name.strip())
    s = s.replace("..", "")  # neutralise parent-traversal even after char stripping
    s = re.sub(r"\s+", " ", s)  # collapse internal whitespace
    s = s.strip(" .")  # leading/trailing dots and spaces are invalid on Windows
    if not s:
        return ""
    # Reserved device names are matched on the stem (the part before any ".").
    if s.split(".", 1)[0].upper() in _RESERVED_SEGMENT_NAMES:
        return ""
    return s[:max_length].strip(" .")


def sanitize_filename_stem(name: str) -> str:
    """Return a portable, contained filename stem derived from *name*.

    Rename templates can include both user-authored literals and an original
    filename. Apply the same cross-platform rules used for generated folders,
    but retain a larger bound suitable for a filename leaf.
    """
    safe = sanitize_path_segment(name, max_length=MAX_FILENAME_STEM_BYTES)
    # POSIX filesystems commonly impose the leaf limit in bytes, while Python
    # slicing counts Unicode code points. Trim whole characters until the UTF-8
    # representation satisfies the same portable budget the UI previews.
    while len(safe.encode("utf-8")) > MAX_FILENAME_STEM_BYTES:
        safe = safe[:-1]
    return safe.rstrip(" .")


def is_reserved_device_name(name: str) -> bool:
    """Whether *name* is a Windows device name, with or without an extension.

    `CON.jpg` is not a file on Windows — it is the console. Creating one fails
    with an OS error the sort surfaces as an unmapped per-file failure, and the
    photograph is simply not sorted (`C-12`).
    """
    return name.split(".", 1)[0].strip().upper() in _RESERVED_SEGMENT_NAMES


def safe_destination_name(name: str) -> str:
    """The original filename, made writable where the platform forbids it.

    Only device names are touched, and only by appending an underscore to the
    stem: `CON.jpg` becomes `CON_.jpg`, and every other name is returned
    unchanged. Deterministic and idempotent, because a rename that differed
    between two runs would make the destination depend on run order.

    Deliberately *not* the full `sanitize_filename_stem` treatment. That one is
    for names this program composes; an original filename belongs to the person
    who took the photograph, and rewriting more of it than the filesystem
    actually refuses is not this function's business.
    """
    if not is_reserved_device_name(name):
        return name
    stem, dot, extension = name.partition(".")
    return f"{stem.rstrip()}_{dot}{extension}"


def is_excluded_by_pattern(path: Path, source_root: Path, patterns: list[str]) -> bool:
    """Return True if any component of *path* (relative to *source_root*) matches a glob.

    Each component of the path *relative to* ``source_root`` is tested against
    every glob in ``patterns`` with :func:`fnmatch.fnmatch`, so a pattern like
    ``"thumbnails"`` excludes both ``thumbnails/a.jpg`` and ``a/thumbnails/b.jpg``.

    Behaviour notes (the single source of truth previously duplicated in
    ``FileSystemService`` and ``AnalysisService``):

    - An empty ``patterns`` list short-circuits to ``False`` (nothing excluded).
    - If *path* is not under *source_root* (``relative_to`` raises ``ValueError``)
      the file is treated as **not** excluded. In every real call site files are
      enumerated from within ``source_root``, so this branch is defensive only.
    """
    if not patterns:
        return False
    try:
        rel = path.relative_to(source_root)
    except ValueError:
        return False
    return any(fnmatch.fnmatch(part, pattern) for part in rel.parts for pattern in patterns)


#: Folders Windows keeps at the root of every volume. They hold deleted files and
#: restore data, never a library, and are matched without regard to case because
#: the same folder is spelled differently across Windows versions.
_WINDOWS_SYSTEM_DIRECTORIES = frozenset(
    {"$recycle.bin", "recycler", "recycled", "system volume information"}
)


def is_volume_root(path: Path) -> bool:
    """Whether *path* is where a volume is mounted: a drive, a share, or a mount point."""
    return os.path.ismount(path)


def is_windows_system_directory(path: Path) -> bool:
    """Whether *path* is a Windows system folder at the root of its volume.

    Built in rather than an ``exclude_patterns`` default, so configurations saved
    before this rule are protected too. Only a volume root qualifies: a folder a
    user copied elsewhere under one of these names is still theirs to sort.
    """
    return path.name.casefold() in _WINDOWS_SYSTEM_DIRECTORIES and is_volume_root(path.parent)


def is_directory_link(path: Path) -> bool:
    """Whether *path* is a symlink or a Windows junction, itself never followed.

    ``Path.is_symlink`` is false for a junction, which any user can create.
    """
    observed = path.lstat()
    return stat.S_ISLNK(observed.st_mode) or (
        os.name == "nt"
        and getattr(observed, "st_reparse_tag", 0) == getattr(stat, "IO_REPARSE_TAG_MOUNT_POINT", 1)
    )


def validate_source_root(directory: str | None) -> Path:
    """Resolve and probe a source directory, raising one actionable error shape."""
    raw = (directory or "").strip()
    if not raw:
        raise SourceUnavailableError(
            "No source folder is set. Choose the folder that contains your media.",
            reason="unset",
        )
    candidate = Path(raw)
    try:
        root = candidate.resolve(strict=True)
    except (FileNotFoundError, OSError) as exc:
        raise SourceUnavailableError(
            f"Source folder was not found or is unavailable: {candidate}. "
            "If it is on an external drive or "
            "network share, check that it is connected and mounted.",
            path=str(candidate),
            reason="missing",
        ) from exc
    if not root.is_dir():
        raise SourceUnavailableError(
            f"The source path is a file, not a folder: {root}.",
            path=str(root),
            reason="not_directory",
        )
    try:
        # An access-bit check is insufficient for removable/network storage:
        # probe the root enumeration every operation actually needs.
        with os.scandir(root) as entries:
            next(entries, None)
    except OSError as exc:
        raise SourceUnavailableError(
            f"Source folder cannot be read: {root}. Check its permissions or connection.",
            path=str(root),
            reason="root_inaccessible",
        ) from exc
    return root


def canonicalize_target(directory: str) -> Path:
    """Resolve existing target identity while preserving a non-existent tail."""
    candidate = Path(directory).expanduser()
    tail: list[str] = []
    current = candidate
    while True:
        try:
            if current.exists():
                resolved = current.resolve(strict=True)
                break
        except OSError as exc:
            raise SourceUnavailableError(
                f"Destination path cannot be inspected: {candidate}.",
                path=str(candidate),
                reason="target_inaccessible",
            ) from exc
        if current.parent == current:
            resolved = current.resolve(strict=False)
            break
        tail.append(current.name)
        current = current.parent
    for component in reversed(tail):
        resolved /= component
    return resolved


def _identity_parts(path: Path) -> tuple[str, ...]:
    if os.name == "nt":
        name = str(path)
        # ``\\?\C:\Photos`` is Windows' long spelling of ``C:\Photos``.
        if name.startswith("\\\\?\\UNC\\"):
            path = Path("\\\\" + name[8:])
        elif name.startswith("\\\\?\\"):
            path = Path(name[4:])
        return tuple(os.path.normcase(part) for part in path.parts)
    return path.parts


def _is_component_prefix(parent: tuple[str, ...], child: tuple[str, ...]) -> bool:
    return len(parent) <= len(child) and child[: len(parent)] == parent


PathRelationship = Literal["equal", "left_contains_right", "right_contains_left"]


def path_relationship(left: Path, right: Path) -> PathRelationship | None:
    """Return the canonical containment relationship between two paths."""
    try:
        same = left.exists() and right.exists() and os.path.samefile(left, right)
    except OSError:
        same = False
    left_parts = _identity_parts(left)
    right_parts = _identity_parts(right)
    if same or left_parts == right_parts:
        return "equal"
    if _is_component_prefix(left_parts, right_parts):
        return "left_contains_right"
    if _is_component_prefix(right_parts, left_parts):
        return "right_contains_left"
    return None


def validate_source_target_overlap(source: Path, target: str | Path) -> tuple[Path, Path]:
    """Return canonical paths, rejecting equality and nesting in either direction."""
    canonical_source = source.resolve(strict=True)
    canonical_target = canonicalize_target(str(target))

    relationship = path_relationship(canonical_source, canonical_target)
    if relationship == "equal":
        raise PathOverlapError(str(canonical_source), str(canonical_target), "equal")
    if relationship == "left_contains_right":
        raise PathOverlapError(str(canonical_source), str(canonical_target), "target_inside_source")
    if relationship == "right_contains_left":
        raise PathOverlapError(str(canonical_source), str(canonical_target), "source_inside_target")
    return canonical_source, canonical_target
