"""Rewrite a media file without a moment in which it is incomplete or lost."""

from __future__ import annotations

import contextlib
import errno
import filecmp
import hashlib
import os
import secrets
import shutil
import stat
import sys
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from app.core.logging_config import get_logger
from app.services.verified_transfer import _rename_no_replace, stream_sha256

logger = get_logger(__name__)

#: What a file system answers that cannot rename or link without replacing.
_UNSUPPORTED = frozenset(
    code
    for name in ("ENOTSUP", "EOPNOTSUPP", "EINVAL", "ENOSYS", "EPERM", "EMLINK")
    if (code := getattr(errno, name, None)) is not None
)


#: What this thread rewrote since `track_rewrites`: the digests before and after.
_rewrites: ContextVar[list[tuple[str, str]] | None] = ContextVar("rewrites", default=None)


def track_rewrites() -> list[tuple[str, str]]:
    """Start a new list of what is rewritten from here on, and return it."""
    made: list[tuple[str, str]] = []
    _rewrites.set(made)
    return made


def after_rewrites(sha256: str | None, rewrites: list[tuple[str, str]]) -> str | None:
    """The digest a file has after *rewrites*, or `None` when one began from another file."""
    for before, after in rewrites:
        if before != sha256:
            return None
        sha256 = after
    return sha256


@dataclass(frozen=True)
class Rewrite:
    """A new version of *path*, written to *candidate* before it takes its place."""

    path: Path
    candidate: Path
    _previous: Path
    _sha256: str

    def publish(self) -> None:
        """Put the finished candidate in the place of the file it was made from.

        Encoding a video takes minutes in which another program can save the same
        photo. The file is therefore moved aside first and read there: anything but
        the content the new version was made from goes back.
        """
        with self.candidate.open("rb+") as handle:
            os.fsync(handle.fileno())
        made = _rewrites.get()
        published = None if made is None else stream_sha256(self.candidate)[0]
        os.rename(self.path, self._previous)
        try:
            if stream_sha256(self._previous)[0] != self._sha256:
                raise OSError(f"{self.path} changed while it was being rewritten")
            shutil.copystat(self._previous, self.candidate)
            _move_to_free_name(self.candidate, self.path)
        except BaseException:
            _put_back(self._previous, self.path)
            raise
        if made is not None and published is not None:
            made.append((self._sha256, published))
        # A program that had the file open could still save into it until now.
        if not _discard_unchanged(self._previous, self._sha256):
            _put_back(self._previous, self.path)


@contextmanager
def rewrite(path: Path) -> Iterator[Rewrite]:
    """Prepare a new version of *path*, alone in a new hidden folder beside it.

    A fixed name such as ``clip.repair.tmp.mp4`` can belong to somebody else's
    file, which an encoder would replace and the cleanup would delete. Everything
    the new version is made from has to be read inside this block.
    """
    digest = stream_sha256(path)[0]
    stage = Path(tempfile.mkdtemp(prefix=".mediasort-rewrite-", dir=path.parent))
    previous = stage / f"previous{path.suffix}"
    try:
        yield Rewrite(path, stage / f"new{path.suffix}", previous, digest)
    finally:
        _discard(stage / f"new{path.suffix}")
        # Still there only when it could not go back to any name, or when the new
        # version is in place and Windows did not let go of the old one yet.
        if os.path.lexists(previous):
            logger.error("The file from before a rewrite was kept", path=str(previous))
        else:
            shutil.rmtree(stage, ignore_errors=True)


def _discard_unchanged(file: Path, sha256: str) -> bool:
    """Delete the old version, unless somebody saved into it or still could.

    Windows can keep every writer out from the last look until the deletion.
    Elsewhere no such lock exists, so there a moment between the two remains.
    """
    if sys.platform != "win32":
        with contextlib.suppress(OSError):
            if stream_sha256(file)[0] == sha256:
                _discard(file)
                return True
        return False
    import msvcrt

    handle = _open_without_writers(file)
    if handle is None:
        return False
    with os.fdopen(msvcrt.open_osfhandle(handle, os.O_RDONLY), "rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != sha256:
            return False
        deleted = _delete_by_handle(handle)
    if not deleted:
        _discard(file)
    return True


def _discard(file: Path) -> None:
    """Delete a file of the private folder, also a write-protected one on Windows."""
    try:
        file.unlink(missing_ok=True)
    except OSError:
        with contextlib.suppress(OSError):
            # Other names of the file share the protection and have to keep it.
            if sys.platform == "win32" and file.stat().st_nlink == 1:
                file.chmod(stat.S_IWRITE)
                file.unlink()


def _open_without_writers(file: Path) -> int | None:
    """A Windows handle to read and delete the file while nobody can write to it."""
    import ctypes
    from ctypes import wintypes

    read_and_delete, share_read, open_existing = 0x80000000 | 0x00010000, 0x00000001, 3
    namespace: Any = ctypes
    kernel32 = namespace.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateFileW.argtypes = (
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.LPVOID,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.HANDLE,
    )
    kernel32.CreateFileW.restype = wintypes.HANDLE
    handle = kernel32.CreateFileW(
        str(file), read_and_delete, share_read, None, open_existing, 0, None
    )
    return None if handle in (None, ctypes.c_void_p(-1).value) else int(handle)


def _delete_by_handle(handle: int) -> bool:
    """Delete the opened name. A write protection stays with the file's other names."""
    import ctypes
    from ctypes import wintypes

    disposition_ex = 21
    now_and_ignore_protection = 0x1 | 0x2 | 0x10
    namespace: Any = ctypes
    kernel32 = namespace.WinDLL("kernel32", use_last_error=True)
    kernel32.SetFileInformationByHandle.argtypes = (
        wintypes.HANDLE,
        ctypes.c_int,
        wintypes.LPVOID,
        wintypes.DWORD,
    )
    kernel32.SetFileInformationByHandle.restype = wintypes.BOOL
    flags = wintypes.DWORD(now_and_ignore_protection)
    return bool(
        kernel32.SetFileInformationByHandle(
            handle, disposition_ex, ctypes.byref(flags), ctypes.sizeof(flags)
        )
    )


def detach(path: Path) -> None:
    """Give *path* storage of its own when another name shares its content.

    Even a new date would otherwise appear on the other name too, which can lie in a
    protected reference folder.
    """
    if path.stat().st_nlink < 2:
        return
    with rewrite(path) as new:
        shutil.copyfile(path, new.candidate)
        if not filecmp.cmp(path, new.candidate, shallow=False):
            raise OSError(f"The independent copy of {path} differs from it")
        new.publish()


def _move_to_free_name(source: Path, target: Path) -> None:
    """Move a file to a name that nothing else may have taken by now."""
    if os.name == "nt":
        os.rename(source, target)
        return
    try:
        _rename_no_replace(source, target)
        return
    except OSError as exc:
        if exc.errno not in _UNSUPPORTED:
            raise
    try:
        os.link(source, target)
    except OSError as exc:
        if exc.errno not in _UNSUPPORTED:
            raise
        with source.open("rb") as content, target.open("xb") as copy:
            shutil.copyfileobj(content, copy)
            copy.flush()
            os.fsync(copy.fileno())
        shutil.copystat(source, target)
    source.unlink()


def _put_back(previous: Path, path: Path) -> None:
    """Return the file moved aside; beside a newer one when that took its name.

    The second name is short, so that it fits wherever the first one did. Without
    either the file stays where it is, and ``rewrite`` does not clear that folder.
    """
    for name in (path.name, f"kept-{secrets.token_hex(4)}{path.suffix}"):
        try:
            _move_to_free_name(previous, path.with_name(name))
        except OSError:
            continue
        if name != path.name:
            logger.warning("Two versions of a file were kept", path=str(path), other=name)
        return
