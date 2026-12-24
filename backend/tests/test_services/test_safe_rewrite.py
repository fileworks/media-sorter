"""A photo is replaced by its new version only while it is still the same photo."""

from __future__ import annotations

import errno
import os
import time
from pathlib import Path

import pytest

from app.services import safe_rewrite
from app.services.safe_rewrite import rewrite


def _photo(tmp_path: Path) -> Path:
    path = tmp_path / "a.jpg"
    path.write_bytes(b"original")
    os.utime(path, (1_600_000_000, 1_600_000_000))
    return path


def test_the_new_version_takes_the_place_and_the_date(tmp_path: Path) -> None:
    path = _photo(tmp_path)
    with rewrite(path) as new:
        new.candidate.write_bytes(b"new version")
        new.publish()

    assert path.read_bytes() == b"new version"
    assert path.stat().st_mtime == 1_600_000_000
    assert list(tmp_path.iterdir()) == [path]


@pytest.mark.parametrize("keeps_date", [False, True])
def test_a_photo_saved_meanwhile_stays(tmp_path: Path, keeps_date: bool) -> None:
    path = _photo(tmp_path)
    with (
        pytest.raises(OSError, match="changed while"),
        rewrite(path) as new,
    ):
        new.candidate.write_bytes(b"new version")
        time.sleep(0.05)  # longer than one tick of the clock that dates the change
        path.write_bytes(b"0riginal" if keeps_date else b"edited by another program")
        if keeps_date:
            os.utime(path, (1_600_000_000, 1_600_000_000))
        new.publish()

    assert path.read_bytes() == (b"0riginal" if keeps_date else b"edited by another program")
    assert list(tmp_path.iterdir()) == [path]


def test_a_photo_saved_at_the_last_moment_goes_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _photo(tmp_path)
    rename = os.rename

    def save_first(source: Path, target: Path) -> None:
        if source == path:
            path.write_bytes(b"edited by another program")
        rename(source, target)

    monkeypatch.setattr("os.rename", save_first)
    with (
        pytest.raises(OSError, match="changed while"),
        rewrite(path) as new,
    ):
        new.candidate.write_bytes(b"new version")
        new.publish()

    assert path.read_bytes() == b"edited by another program"
    assert list(tmp_path.iterdir()) == [path]


def test_both_stay_when_the_name_is_taken_in_between(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _photo(tmp_path)
    move = safe_rewrite._move_to_free_name

    def take_the_name(source: Path, target: Path) -> None:
        if source.name == path.name:
            path.write_bytes(b"from another program")
        move(source, target)

    monkeypatch.setattr(safe_rewrite, "_move_to_free_name", take_the_name)
    with pytest.raises(FileExistsError), rewrite(path) as new:
        new.candidate.write_bytes(b"new version")
        new.publish()

    contents = {entry.read_bytes() for entry in tmp_path.iterdir()}
    assert contents == {b"from another program", b"original"}


@pytest.mark.skipif(os.name == "nt", reason="Windows renames without replacing anyway")
@pytest.mark.parametrize("links", [True, False])
def test_a_simple_file_system_is_enough(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, links: bool
) -> None:
    def refuse(*_args: object) -> None:
        raise OSError(errno.EINVAL, "not supported")

    monkeypatch.setattr(safe_rewrite, "_rename_no_replace", refuse)
    if not links:
        monkeypatch.setattr("os.link", refuse)
    path = _photo(tmp_path)
    with rewrite(path) as new:
        new.candidate.write_bytes(b"new version")
        new.publish()

    assert path.read_bytes() == b"new version"
    assert list(tmp_path.iterdir()) == [path]
