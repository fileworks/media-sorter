"""Rewrite a media file without a moment in which it is incomplete."""

import filecmp
import os
import shutil
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path


@contextmanager
def private_candidate(path: Path) -> Iterator[Path]:
    """Yield the name for a rewritten *path*, alone in a new hidden folder beside it.

    A fixed name such as ``clip.repair.tmp.mp4`` can belong to somebody else's
    file, which an encoder would replace and the cleanup would delete.
    """
    with tempfile.TemporaryDirectory(
        prefix=".mediasort-rewrite-", dir=path.parent, ignore_cleanup_errors=True
    ) as stage:
        yield Path(stage) / path.name


def swap_in(candidate: Path, path: Path) -> None:
    """Put the finished *candidate* in the place of *path*, keeping its timestamps.

    Writing into the file itself would leave a broken photo behind if the computer
    stopped halfway, and after a move there is no second copy.
    """
    with candidate.open("rb+") as handle:
        os.fsync(handle.fileno())
    shutil.copystat(path, candidate)
    os.replace(candidate, path)


def detach(path: Path) -> None:
    """Give *path* storage of its own when another name shares its content.

    Even a new date would otherwise appear on the other name too, which can lie in a
    protected reference folder.
    """
    if path.stat().st_nlink < 2:
        return
    with private_candidate(path) as candidate:
        shutil.copyfile(path, candidate)
        if not filecmp.cmp(path, candidate, shallow=False):
            raise OSError(f"The independent copy of {path} differs from it")
        swap_in(candidate, path)
