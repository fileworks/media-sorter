"""Persistent destination dedup index — the cross-run memory behind
"also compare against media already in the destination".

A small standalone SQLite file (by default hidden inside the destination root,
so it travels with the library) stores one row per destination media file:
SHA-256 always, perceptual signatures when perceptual dedup is enabled.

The index is refreshed incrementally at the start of a run: a file whose size,
modification time and change time are the same keeps its stored signatures, so
re-runs over a large destination cost one look per file, not one hash. If only
the change time differs, the content is hashed again. Rows for files that
disappeared from the destination are dropped. This module never writes to the
destination tree itself — only to its own database file.
"""

from __future__ import annotations

import hashlib
import json
import os
import platform
import shutil
import sqlite3
import tempfile
from collections.abc import Collection, Iterator, Mapping, Sequence
from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal
from urllib.parse import quote

from app.background_tasks.task_manager import CancellationToken
from app.core.config import Config
from app.core.exceptions import LibraryProfileError
from app.core.logging_config import get_logger
from app.core.media_units import JPEG_EXTENSIONS
from app.core.paths import path_identity_key, resolve_app_paths
from app.core.root_guard import is_within, leads_into
from app.services.destination import (
    CONTEXTUAL_COPY_FOLDER,
    RECOGNIZED_SET_ASIDE_FOLDERS,
    converted_suffix,
)
from app.services.duplicate_service import (
    DuplicateCheckCancelled,
    DuplicateRegistry,
    DuplicateService,
    _ImageSig,
    _VideoSig,
)
from app.services.filesystem_service import TraversalIssue
from app.services.verified_transfer import stream_sha256
from app.utils.change_time import change_time_ns
from app.utils.media_utils import is_image, is_media, is_video
from app.utils.path_utils import (
    is_directory_link,
    is_windows_system_directory,
    path_relationship,
)

if TYPE_CHECKING:
    from app.background_tasks.task_manager import Task
    from app.core.library_validation import ValidatedLibraryProfile

logger = get_logger(__name__)

DEFAULT_INDEX_FILENAME = ".mediasort-dedup-index.sqlite3"
# Earlier indexes also list files of other folders. They are built anew.
_INDEX_VERSION = 4
# Name, type and whether a value is required, for every table a build has created.
_OWN_TABLES = {
    "files": {
        ("path", "TEXT", 0),
        ("size", "INTEGER", 1),
        ("mtime", "REAL", 1),
        ("sha256", "TEXT", 1),
        ("phash", "TEXT", 0),
        ("mean_rgb", "TEXT", 0),
        ("video_frames", "TEXT", 0),
        ("kind", "TEXT", 1),
        ("indexed_at", "TEXT", 1),
    },
    "derived": {("source_sha256", "TEXT", 1), ("path", "TEXT", 1), ("result_sha256", "TEXT", 1)},
    "made_files": {
        ("source_sha256", "TEXT", 1),
        ("result_sha256", "TEXT", 1),
        ("wanted_suffix", "TEXT", 1),
    },
}
_LATER_COLUMN = ("changed", "INTEGER", 0)

# Top-level quarantine folders are *outcomes* of previous runs, not library
# content — indexing them would make e.g. an already-quarantined duplicate
# block its own kept original from being recognised.
_EXCLUDED_TOP_LEVEL_DIRS = RECOGNIZED_SET_ASIDE_FOLDERS - {CONTEXTUAL_COPY_FOLDER}

_COMMIT_BATCH = 200


def resolve_index_path(config: Config) -> Path:
    """The index DB path: explicit config value, or hidden in the destination."""
    if config.dedup_index_path:
        return Path(config.dedup_index_path).expanduser().resolve()
    return _default_index_path(config)


def _default_index_path(config: Config) -> Path:
    return Path(config.target_directory).expanduser() / DEFAULT_INDEX_FILENAME


def _made_format(path: Path, config: Config) -> str:
    """The format a run makes of this file; every JPEG spelling is one format."""
    suffix = converted_suffix(path, config).lower()
    return ".jpg" if suffix in JPEG_EXTENSIONS else suffix


def reference_index_path(reference: Path) -> Path:
    """The index of one "Compare only" folder, private to this computer.

    Its file names have no business in the destination, which people share. One
    file per folder keeps libraries apart and costs nothing for unused ones.
    """
    name = hashlib.sha256(str(reference).encode("utf-8", "surrogatepass")).hexdigest()[:32]
    return resolve_app_paths().data_dir / "reference-index" / f"{name}.sqlite3"


def remember_derived_result(
    config: Config,
    record: Mapping[str, Any],
    source: Path,
    result: Path,
    made_sha256: str | None,
    *,
    repaired: bool,
) -> None:
    """Let later runs recognise an original whose library file was converted.

    Without this, running the same conversion again would add every photo a
    second time. The file is already placed, so a failure here only costs that
    recognition and never the result. A file another program put in its place
    was not made from the original: only `made_sha256` was, unless the run
    itself wrote a date, tags or a repair into the file afterwards.
    """
    source_sha256 = record["content_sha256"]
    if source_sha256 is None or made_sha256 is None:
        return
    edited = (
        repaired
        or record["tags_written"] == "embedded"
        or (config.override_metadata and record["suspicious"])
    )
    try:
        DedupIndex(resolve_index_path(config)).record_derived(
            source_sha256,
            result,
            wanted=_made_format(source, config),
            made_sha256=None if edited else made_sha256,
        )
    except (OSError, sqlite3.Error) as exc:
        logger.warning("Converted file not remembered", path=str(result), error=str(exc))


def renew_old_index(config: Config) -> None:
    """Empty the index an earlier version left in the destination.

    It names files of "Compare only" folders, also when this run compares
    nothing or keeps its index elsewhere.
    """
    index = _default_index_path(config)
    try:
        if index.is_file():
            DedupIndex(index)
    except (LibraryProfileError, OSError, sqlite3.Error) as exc:
        logger.warning("Old library index not renewed", path=str(index), error=str(exc))


def _others(folders: Sequence[Path], root: Path) -> tuple[Path, ...]:
    return tuple(folder for folder in folders if path_relationship(folder, root) != "equal")


@dataclass(frozen=True)
class RefreshStats:
    indexed: int = 0
    reused: int = 0
    removed: int = 0
    partial: bool = False
    issue_count: int = 0
    cancelled: bool = False
    #: Every file this refresh really found.
    seen: frozenset[str] = frozenset()
    #: What this refresh could not read.
    issues: tuple[TraversalIssue, ...] = ()


def _scope_key(path: str | Path) -> str:
    # Rows are written from canonical roots, so a spelling comparison is exact
    # and costs nothing, unlike resolving every indexed file again. ``straße``
    # and ``strasse`` are two folders, so nothing is folded beyond the system's own
    # rule. Only macOS takes the two ways to write an umlaut for one name.
    name = str(path)
    if platform.system() == "Darwin":
        name = path_identity_key(name, case_sensitive=True)
    name = os.path.normcase(name)
    return name.replace("\\", "/").rstrip("/")


def _scope_rank(path: str, roots: Sequence[str] | None, excluded: Sequence[str]) -> int | None:
    key = _scope_key(path)
    if any(key == item or key.startswith(f"{item}/") for item in excluded):
        return None
    if roots is None:
        return 0
    return next(
        (rank for rank, root in enumerate(roots) if key.startswith(f"{root}/")),
        None,
    )


def is_covered_by(path: str, roots: Sequence[Path]) -> bool:
    """Whether an indexed file lies in one of ``roots``."""
    return _scope_rank(path, [_scope_key(root) for root in roots], ()) is not None


def covered_by(path: str, references: Sequence[Path]) -> Literal["reference", "destination"]:
    """Where the file that makes a transfer unnecessary lies."""
    return "reference" if is_covered_by(path, references) else "destination"


def comparison_registry(
    config: Config,
    library: ValidatedLibraryProfile,
    duplicates: DuplicateService,
    folders: Sequence[Path],
    *,
    keep_index: bool,
    cancel_event: CancellationToken | None = None,
    task: Task | None = None,
) -> DuplicateRegistry:
    """Everything a file may already be covered by: the destination, then references.

    Preview and run both build it here. They once disagreed about references, so
    Review promised copies that the run then did not make. Without ``keep_index``
    the stored indexes are only read and the work happens in temporary copies.
    ``folders`` are all folders of the saved library, also those a run skips.
    """
    compared = [item.canonical_path for item in library.references]
    registry = DuplicateRegistry(
        result_suffix=lambda path: _made_format(path, config),
        in_reference=lambda path: is_covered_by(path, compared),
    )
    parts = [(item, reference_index_path(item.canonical_path)) for item in library.references]
    if library.destination is not None:
        parts.insert(0, (library.destination, resolve_index_path(config)))
    with tempfile.TemporaryDirectory(prefix="mediasort-preview-index-") as folder:
        for number, (item, stored) in enumerate(parts):
            if cancel_event is not None and cancel_event.is_set():
                break
            others = _others(folders, item.canonical_path)
            if keep_index:
                index = DedupIndex(stored)
            else:
                index = DedupIndex(Path(folder) / f"{number}.sqlite3")
                index.seed_from(stored)
            stats = index.refresh(
                item.canonical_path,
                duplicates,
                perceptual=config.duplicate_perceptual_enabled,
                sample_video=True,
                cancel_event=cancel_event,
                task=task,
                exclusions=item.exclusions,
                protected=others,
            )
            if stats.cancelled:
                break
            index.load_registry(only=stats.seen, into=registry)
            registry.unread |= {issue.path: issue.to_dict() for issue in stats.issues}
    return registry


class DedupIndex:
    """SQLite-backed store of destination file signatures."""

    def __init__(self, db_path: Path) -> None:
        self._path = db_path
        db_path.parent.mkdir(parents=True, exist_ok=True)
        self._require_own(db_path)
        self._init_schema()

    # ------------------------------------------------------------------ #
    # Schema / connection                                                   #
    # ------------------------------------------------------------------ #

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self._path, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA busy_timeout=5000")
        # Removed names would otherwise stay readable in the freed pages.
        conn.execute("PRAGMA secure_delete=ON")
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    @staticmethod
    def _require_own(path: Path) -> None:
        """Refuse a database of another program before anything is written to it."""
        if not path.is_symlink() and (not path.is_file() or not path.stat().st_size):
            return
        try:
            # Read only: closing a normal connection would already tidy up its journal.
            # Without a journal, "immutable" keeps SQLite from putting one beside it.
            mode = "ro" if path.with_name(f"{path.name}-wal").exists() else "ro&immutable=1"
            place = quote(path.resolve().as_posix(), safe="/:")
            uri = f"file://{'' if place.startswith('/') else '/'}{place}?mode={mode}"
            with closing(sqlite3.connect(uri, uri=True)) as conn:
                present = set(conn.execute("SELECT type, name FROM sqlite_master"))
                version = conn.execute("PRAGMA user_version").fetchone()[0]
                program = conn.execute("PRAGMA application_id").fetchone()[0]
                tables = {
                    name: {tuple(row[1:4]) for row in conn.execute(f'PRAGMA table_xinfo("{name}")')}
                    for kind, name in present
                    if kind == "table" and name in _OWN_TABLES
                }
            foreign = {name for kind, name in present if kind == "table"} - {
                *_OWN_TABLES,
                "sqlite_stat1",
            }
            own = (
                # A link could lead into a folder that is only compared.
                not path.is_symlink()
                and 0 <= version <= _INDEX_VERSION
                and program == 0
                and not foreign
                and ("files" in tables if present else version == 0)
                and all(
                    (cols - {_LATER_COLUMN} if name == "files" else cols) == _OWN_TABLES[name]
                    for name, cols in tables.items()
                )
            )
        except sqlite3.DatabaseError as exc:
            if isinstance(exc, sqlite3.OperationalError):
                raise
            own = False
        if not own:
            raise LibraryProfileError(
                f"This file is not a duplicate index and stays as it is: {path}. "
                "Choose another place for the index.",
                reason="index_not_recognized",
                path=str(path),
            )

    def _init_schema(self) -> None:
        with self._connect() as conn:
            if conn.execute("PRAGMA user_version").fetchone()[0] != _INDEX_VERSION:
                # ``files`` goes last: it is what tells our index from another database.
                # Without any table only version 0 is ours, also after an interruption.
                conn.execute("PRAGMA user_version = 0")
                for table in ("derived", "made_files", "files"):
                    conn.execute(f"DROP TABLE IF EXISTS {table}")
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS files (
                    path TEXT PRIMARY KEY,
                    size INTEGER NOT NULL,
                    mtime REAL NOT NULL,
                    sha256 TEXT NOT NULL,
                    phash TEXT,
                    mean_rgb TEXT,
                    video_frames TEXT,
                    kind TEXT NOT NULL,
                    indexed_at TEXT NOT NULL,
                    changed INTEGER
                );
                CREATE INDEX IF NOT EXISTS idx_files_sha256 ON files(sha256);
                CREATE TABLE IF NOT EXISTS made_files (
                    source_sha256 TEXT NOT NULL,
                    result_sha256 TEXT NOT NULL,
                    wanted_suffix TEXT NOT NULL,
                    PRIMARY KEY (source_sha256, result_sha256, wanted_suffix)
                );
                """
            )
            conn.execute(f"PRAGMA user_version = {_INDEX_VERSION}")

    def seed_from(self, library_index: Path) -> None:
        """Start a throw-away index from the library's own, which is only read.

        Unchanged files keep their signatures, so a preview neither reads the
        whole library again nor forgets which files were converted. What an
        interrupted run wrote last is still in the file beside it. An index that
        cannot be read is left out: the refresh then computes everything itself.
        """
        if not library_index.is_file():
            return
        copies = {
            library_index.with_name(library_index.name + suffix): self._path.with_name(
                self._path.name + suffix
            )
            for suffix in ("", "-wal")
        }
        try:
            self._require_own(library_index)
            for stored, copied in copies.items():
                copied.unlink(missing_ok=True)
                if stored.exists():
                    shutil.copyfile(stored, copied)
            self._init_schema()
            with self._connect() as conn:
                if conn.execute("PRAGMA quick_check(1)").fetchone()[0] != "ok":
                    raise sqlite3.DatabaseError("damaged copy")
        except (OSError, sqlite3.Error) as exc:
            logger.info("Library index not reused for the preview", error=str(exc))
            for suffix in ("", "-wal", "-shm"):
                self._path.with_name(self._path.name + suffix).unlink(missing_ok=True)
            self._init_schema()

    def record_derived(
        self, source_sha256: str, path: Path, *, wanted: str, made_sha256: str | None
    ) -> None:
        """Remember that the content of ``path`` was made from this original content.

        No path is kept, so it stays true when a folder or drive gets another name.
        ``wanted`` is the suffix the run was asked for. A failed conversion keeps
        the old one, and asking for the same again would change nothing.
        Nothing is remembered when ``path`` no longer holds ``made_sha256``.
        """
        result_sha256, _size = stream_sha256(path)
        if result_sha256 == source_sha256 or made_sha256 not in (None, result_sha256):
            return
        with self._connect() as conn:
            conn.execute(
                "INSERT OR IGNORE INTO made_files "
                "(source_sha256, result_sha256, wanted_suffix) VALUES (?, ?, ?)",
                (source_sha256, result_sha256, wanted.lower()),
            )

    # ------------------------------------------------------------------ #
    # Refresh                                                               #
    # ------------------------------------------------------------------ #

    def refresh(
        self,
        dest_root: Path,
        duplicates: DuplicateService,
        *,
        perceptual: bool,
        sample_video: bool,
        cancel_event: CancellationToken | None = None,
        task: Task | None = None,
        exclusions: Sequence[Path] = (),
        protected: Sequence[Path] = (),
    ) -> RefreshStats:
        """Bring the index in line with what is actually in the destination.

        Blocking (hashing + decoding) — callers dispatch via ``asyncio.to_thread``.
        Safe to interrupt: rows are upserted in batches, so a cancelled refresh
        leaves a valid (merely incomplete) index. ``sample_video=False`` skips
        *computing* missing video signatures (an ffmpeg subprocess per file)
        but keeps any already stored.
        """
        if task is not None:
            task.transition("indexing_destination")
        media, issues, enumeration_cancelled = self._destination_media(
            dest_root,
            cancel_event=cancel_event,
            exclusions=exclusions,
            protected=protected,
        )
        if task is not None:
            task.update_progress(0, total=len(media))
            task.add_event("operation.destination_total", total=len(media))
            logger.info(
                "operation.destination_total",
                task_id=task.id,
                operation_kind=task.operation_kind,
                phase="indexing_destination",
                total=len(media),
            )
            task.mark_partial([issue.to_dict() for issue in issues])
            for issue in issues:
                logger.warning(
                    "operation.partial",
                    task_id=task.id,
                    operation_kind=task.operation_kind,
                    phase="indexing_destination",
                    path=issue.path,
                    error_class=issue.error_class,
                    error=issue.message,
                )

        indexed = reused = 0
        with self._connect() as conn:
            conn.execute(
                "CREATE TEMP TABLE IF NOT EXISTS seen_paths (path TEXT PRIMARY KEY) WITHOUT ROWID"
            )
            conn.execute("DELETE FROM seen_paths")
            known = {
                row["path"]: row
                for row in conn.execute(
                    "SELECT path, size, mtime, phash, video_frames, changed, sha256 FROM files"
                )
            }
            pending = 0
            seen: set[str] = set()
            seen_batch: list[tuple[str]] = []
            for i, file_path in enumerate(media):
                if cancel_event is not None and cancel_event.is_set():
                    logger.info("Destination indexing cancelled", processed=i, total=len(media))
                    if seen_batch:
                        conn.executemany(
                            "INSERT OR IGNORE INTO seen_paths(path) VALUES (?)",
                            seen_batch,
                        )
                    return RefreshStats(
                        indexed=indexed,
                        reused=reused,
                        removed=0,
                        partial=bool(issues),
                        issue_count=len(issues),
                        cancelled=True,
                    )
                try:
                    stat = file_path.stat()
                    changed = change_time_ns(file_path)
                except OSError as exc:
                    issue = TraversalIssue(str(file_path), type(exc).__name__, str(exc))
                    issues.append(issue)
                    if task is not None:
                        task.mark_partial([issue.to_dict()])
                    continue
                key = str(file_path)
                seen.add(key)
                seen_batch.append((key,))
                prior = known.get(key)
                try:
                    if (
                        prior is not None
                        and prior["size"] == stat.st_size
                        and prior["mtime"] == stat.st_mtime
                        and self._same_file(
                            conn, prior, file_path, changed, duplicates, cancel_event
                        )
                    ):
                        # Unchanged file: only fill in a signature kind that is newly
                        # wanted (e.g. first perceptual-enabled run over an
                        # exact-only index).
                        needs_phash = perceptual and is_image(file_path) and prior["phash"] is None
                        needs_video = (
                            perceptual
                            and sample_video
                            and is_video(file_path)
                            and prior["video_frames"] is None
                        )
                        if not needs_phash and not needs_video:
                            reused += 1
                            self._report(task, i, len(media))
                            if len(seen_batch) >= _COMMIT_BATCH:
                                conn.executemany(
                                    "INSERT OR IGNORE INTO seen_paths(path) VALUES (?)",
                                    seen_batch,
                                )
                                seen_batch.clear()
                                conn.commit()
                            continue
                    row = self._build_row(
                        file_path,
                        stat.st_size,
                        stat.st_mtime,
                        changed,
                        duplicates,
                        perceptual,
                        sample_video,
                        cancel_event,
                    )
                except DuplicateCheckCancelled:
                    if seen_batch:
                        conn.executemany(
                            "INSERT OR IGNORE INTO seen_paths(path) VALUES (?)",
                            seen_batch,
                        )
                    return RefreshStats(
                        indexed=indexed,
                        reused=reused,
                        removed=0,
                        partial=bool(issues),
                        issue_count=len(issues),
                        cancelled=True,
                    )
                except OSError as exc:
                    # In use by another program, or damaged. Nothing is compared with
                    # it, and it must not keep every other file from being sorted.
                    issue = TraversalIssue(str(file_path), type(exc).__name__, str(exc))
                    issues.append(issue)
                    if task is not None:
                        task.mark_partial([issue.to_dict()])
                    seen.discard(key)
                    seen_batch.pop()
                    continue
                conn.execute(
                    """
                    INSERT INTO files (path, size, mtime, sha256, phash, mean_rgb,
                                       video_frames, kind, indexed_at, changed)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(path) DO UPDATE SET
                        size=excluded.size, mtime=excluded.mtime, sha256=excluded.sha256,
                        phash=excluded.phash, mean_rgb=excluded.mean_rgb,
                        video_frames=excluded.video_frames, kind=excluded.kind,
                        indexed_at=excluded.indexed_at, changed=excluded.changed
                    """,
                    row,
                )
                indexed += 1
                pending += 1
                if pending >= _COMMIT_BATCH:
                    conn.executemany(
                        "INSERT OR IGNORE INTO seen_paths(path) VALUES (?)",
                        seen_batch,
                    )
                    seen_batch.clear()
                    conn.commit()
                    pending = 0
                self._report(task, i, len(media))

            if seen_batch:
                conn.executemany(
                    "INSERT OR IGNORE INTO seen_paths(path) VALUES (?)",
                    seen_batch,
                )
            cancellation_observed = enumeration_cancelled or (
                cancel_event is not None and cancel_event.is_set()
            )
            complete = not issues and not cancellation_observed
            # C-16: the prune is scoped to the root this refresh walked.
            #
            # Unscoped, it deleted every row not seen *this time* — so indexing
            # the destination and then a reference library evicted the whole
            # destination, and a file already present there stopped being
            # recognised as a duplicate. The two refreshes share one index by
            # design; each is only authoritative about its own root.
            #
            # An index inside the root describes that root alone. Rows of another
            # place are left from before the folder or its drive got a new name.
            own_root = [_scope_key(dest_root)]
            inside = is_within(dest_root, self._path)
            stale = [
                (row["path"],)
                for row in conn.execute(
                    "SELECT path FROM files WHERE NOT EXISTS "
                    "(SELECT 1 FROM seen_paths WHERE seen_paths.path = files.path)"
                )
                # Rows are written from this spelling of the root.
                if (complete if _scope_rank(row["path"], own_root, ()) is not None else inside)
            ]
            conn.executemany("DELETE FROM files WHERE path = ?", stale)
            removed = len(stale)

        stats = RefreshStats(
            indexed=indexed,
            reused=reused,
            removed=removed,
            partial=bool(issues),
            issue_count=len(issues),
            cancelled=cancellation_observed,
            seen=frozenset(seen),
            issues=tuple(issues),
        )
        logger.info(
            "Destination index refreshed",
            path=str(self._path),
            indexed=indexed,
            reused=reused,
            removed=removed,
            partial=stats.partial,
            issue_count=stats.issue_count,
        )
        return stats

    @staticmethod
    def _report(task: Task | None, i: int, total: int) -> None:
        if task is not None:
            task.update_progress(i + 1, total=total)

    def _destination_media(
        self,
        dest_root: Path,
        *,
        cancel_event: CancellationToken | None = None,
        exclusions: Sequence[Path] = (),
        protected: Sequence[Path] = (),
    ) -> tuple[list[Path], list[TraversalIssue], bool]:
        """All media files under the destination, minus quarantine outcomes.

        A link that reaches a ``protected`` folder is not followed: those files
        belong to that folder and are compared there, or not at all.
        """
        if not dest_root.is_dir():
            return [], [], False
        results: list[Path] = []
        issues: list[TraversalIssue] = []
        stack: list[tuple[Path, bool]] = [(dest_root, True)]
        # Linked folders wait until every real one was read, so a file is
        # recorded under its real name and a link cycle ends where it began.
        links: list[Path] = []
        visited: set[tuple[int, int]] = set()
        excluded = {_scope_key(path) for path in exclusions}
        while stack or links:
            linked = () if stack else protected
            current, is_root = stack.pop() if stack else (links.pop(), False)
            if cancel_event is not None and cancel_event.is_set():
                return results, issues, True
            try:
                if linked and leads_into(current, linked):
                    continue
                marker = current.stat()
                if (marker.st_dev, marker.st_ino) in visited:
                    continue
                visited.add((marker.st_dev, marker.st_ino))
                entries: list[Path] = []
                for entry in current.iterdir():
                    if cancel_event is not None and cancel_event.is_set():
                        return results, issues, True
                    entries.append(entry)
                entries.sort()
            except OSError as exc:
                issues.append(TraversalIssue(str(current), type(exc).__name__, str(exc)))
                logger.warning(
                    "operation.partial",
                    phase="indexing_destination",
                    path=str(current),
                    error_class=type(exc).__name__,
                    error=str(exc),
                )
                continue
            for entry in entries:
                if cancel_event is not None and cancel_event.is_set():
                    return results, issues, True
                if (is_root and entry.name in _EXCLUDED_TOP_LEVEL_DIRS) or (
                    entry.name == CONTEXTUAL_COPY_FOLDER
                ):
                    continue
                if excluded and _scope_key(entry) in excluded:
                    continue
                try:
                    if entry.is_symlink() and protected and leads_into(entry, protected):
                        continue
                    if entry.is_file():
                        if is_media(entry):
                            results.append(entry)
                    elif entry.is_dir() and not is_windows_system_directory(entry):
                        if is_directory_link(entry):
                            links.append(entry)
                        else:
                            stack.append((entry, False))
                except OSError as exc:
                    issues.append(TraversalIssue(str(entry), type(exc).__name__, str(exc)))
        return sorted(results), issues, False

    def _build_row(
        self,
        file_path: Path,
        size: int,
        mtime: float,
        changed: int,
        duplicates: DuplicateService,
        perceptual: bool,
        sample_video: bool,
        cancel_event: CancellationToken | None,
    ) -> tuple[Any, ...]:
        sha256 = duplicates.compute_hash(file_path, cancel_token=cancel_event)
        phash: str | None = None
        mean_rgb: str | None = None
        video_frames: str | None = None
        kind = "other"
        if is_image(file_path):
            kind = "image"
            if perceptual:
                sig = duplicates.image_signature(file_path, cancel_token=cancel_event)
                if sig is not None:
                    phash = str(sig.phash)
                    if sig.mean_rgb is not None:
                        mean_rgb = ",".join(f"{c:.3f}" for c in sig.mean_rgb)
        elif is_video(file_path):
            kind = "video"
            if perceptual and sample_video:
                vsig = duplicates.video_signature(file_path, cancel_token=cancel_event)
                if vsig is not None:
                    video_frames = json.dumps(
                        [
                            None if f is None else [str(f[0]), list(f[1]) if f[1] else None]
                            for f in vsig.frames
                        ]
                    )
        return (
            str(file_path),
            size,
            mtime,
            sha256,
            phash,
            mean_rgb,
            video_frames,
            kind,
            datetime.now(timezone.utc).isoformat(),
            changed,
        )

    @staticmethod
    def _same_file(
        conn: sqlite3.Connection,
        prior: sqlite3.Row,
        file_path: Path,
        changed: int,
        duplicates: DuplicateService,
        cancel_event: CancellationToken | None,
    ) -> bool:
        """Whether a row of the same size and date still describes this content."""
        if changed != 0 and prior["changed"] == changed:
            return True
        try:
            digest = duplicates.compute_hash(file_path, cancel_token=cancel_event)
        except OSError:
            return False
        if digest != prior["sha256"]:
            return False
        conn.execute("UPDATE files SET changed = ? WHERE path = ?", (changed, prior["path"]))
        return True

    # ------------------------------------------------------------------ #
    # Loading                                                               #
    # ------------------------------------------------------------------ #

    def load_registry(
        self,
        roots: Sequence[Path] | None = None,
        *,
        exclusions: Sequence[Path] = (),
        only: Collection[str] | None = None,
        into: DuplicateRegistry | None = None,
    ) -> DuplicateRegistry:
        """Materialise the rows of the given roots as a read-only registry.

        The index outlives a configuration: it still holds rows of a reference
        that was removed or skipped, and of an earlier destination. Those files
        cover nothing any more, so a match against them would silently leave a
        source unsorted. Earlier roots win when content exists in several.
        Without ``roots`` every row is returned, whatever it belonged to; ``only``
        names the files the last refresh found.
        ``into`` adds the rows to a registry whose own entries come first.
        """
        import imagehash

        registry = DuplicateRegistry() if into is None else into
        scope = None if roots is None else [_scope_key(root) for root in roots]
        excluded = [_scope_key(path) for path in exclusions]
        with self._connect() as conn:
            rows = [
                (rank, row)
                for row in conn.execute(
                    "SELECT path, sha256, phash, mean_rgb, video_frames FROM files ORDER BY path"
                )
                if (only is None or row["path"] in only)
                and (rank := _scope_rank(row["path"], scope, excluded)) is not None
            ]
            for _rank, row in sorted(rows, key=lambda item: item[0]):
                path = row["path"]
                # Stable lexical order gives deterministic destination tie-breaking.
                registry.exact.setdefault(row["sha256"], path)
                if row["phash"]:
                    registry.images.append(
                        _ImageSig(
                            phash=imagehash.hex_to_hash(row["phash"]),
                            mean_rgb=self._parse_rgb(row["mean_rgb"]),
                            path=path,
                        )
                    )
                if row["video_frames"]:
                    frames: list[tuple[Any, tuple[float, float, float] | None] | None] = []
                    for item in json.loads(row["video_frames"]):
                        if item is None:
                            frames.append(None)
                        else:
                            hex_hash, rgb = item
                            frames.append(
                                (
                                    imagehash.hex_to_hash(hex_hash),
                                    tuple(rgb) if rgb else None,
                                )
                            )
                    registry.videos.append(_VideoSig(frames=frames, path=path))
            # Only while the made file still exists with the bytes the run wrote.
            # An edited or replaced file no longer stands for the original.
            for row in conn.execute(
                "SELECT source_sha256, files.path, result_sha256, wanted_suffix "
                "FROM made_files JOIN files ON files.sha256 = result_sha256 ORDER BY files.path"
            ):
                if (only is None or row["path"] in only) and _scope_rank(
                    row["path"], scope, excluded
                ) is not None:
                    registry.derived.setdefault(row["source_sha256"], []).append(
                        (row["path"], row["result_sha256"], row["wanted_suffix"])
                    )
        return registry

    @staticmethod
    def _parse_rgb(raw: str | None) -> tuple[float, float, float] | None:
        if not raw:
            return None
        parts = raw.split(",")
        if len(parts) != 3:
            return None
        return (float(parts[0]), float(parts[1]), float(parts[2]))
