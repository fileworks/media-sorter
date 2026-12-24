"""Rewrite a media file without a moment in which it is incomplete or lost."""

from __future__ import annotations

import errno
import filecmp
import os
import secrets
import shutil
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from app.core.logging_config import get_logger
from app.services.verified_transfer import _rename_no_replace
from app.utils.change_time import change_time_ns

logger = get_logger(__name__)

#: What a file system answers that cannot rename or link without replacing.
_UNSUPPORTED = frozenset(
    code
    for name in ("ENOTSUP", "EOPNOTSUPP", "EINVAL", "ENOSYS", "EPERM", "EMLINK")
    if (code := getattr(errno, name, None)) is not None
)


@dataclass(frozen=True)
class Rewrite:
    """A new version of *path*, written to *candidate* before it takes its place."""

    path: Path
    candidate: Path
    _size_and_date: tuple[int, int]
    _changed: int

    def publish(self) -> None:
        """Put the finished candidate in the place of the file it was made from.

        Encoding a video takes minutes in which another program can save the same
        photo. The file is therefore moved aside first and looked at there: a newer
        one goes back, and at no point are bytes replaced that nobody checked.
        """
        with self.candidate.open("rb+") as handle:
            os.fsync(handle.fileno())
        shutil.copystat(self.path, self.candidate)
        if change_time_ns(self.path) != self._changed:
            raise OSError(f"{self.path} changed while it was being rewritten")
        previous = self.candidate.with_name(f"previous{self.path.suffix}")
        os.rename(self.path, previous)
        try:
            if _size_and_date(previous) != self._size_and_date:
                raise OSError(f"{self.path} changed while it was being rewritten")
            _move_to_free_name(self.candidate, self.path)
        except BaseException:
            _put_back(previous, self.path)
            raise


@contextmanager
def rewrite(path: Path) -> Iterator[Rewrite]:
    """Prepare a new version of *path*, alone in a new hidden folder beside it.

    A fixed name such as ``clip.repair.tmp.mp4`` can belong to somebody else's
    file, which an encoder would replace and the cleanup would delete.
    """
    size_and_date, changed = _size_and_date(path), change_time_ns(path)
    with tempfile.TemporaryDirectory(
        prefix=".mediasort-rewrite-", dir=path.parent, ignore_cleanup_errors=True
    ) as stage:
        yield Rewrite(path, Path(stage) / path.name, size_and_date, changed)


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


def _size_and_date(path: Path) -> tuple[int, int]:
    observed = path.stat()
    return observed.st_size, observed.st_mtime_ns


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
    """Return the file moved aside; beside a newer one when that took its name."""
    try:
        _move_to_free_name(previous, path)
    except OSError:
        kept = path.with_name(f"{path.stem} (kept {secrets.token_hex(4)}){path.suffix}")
        _move_to_free_name(previous, kept)
        logger.warning("Two versions of a file were kept", path=str(path), other=str(kept))
