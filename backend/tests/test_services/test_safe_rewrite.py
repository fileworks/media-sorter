"""A photo is replaced by its new version only while it is still the same photo."""

from __future__ import annotations

import errno
import os
import sys
from pathlib import Path
from typing import Any

import piexif
import pytest
from PIL import Image

from app.services import safe_rewrite
from app.services.exif_edit import with_keywords
from app.services.metadata_service import MetadataService
from app.services.safe_rewrite import detach, rewrite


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
        if source.name == "new.jpg":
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


def test_a_file_that_can_go_nowhere_is_not_deleted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _photo(tmp_path)

    def refuse(_source: Path, _target: Path) -> None:
        raise PermissionError("no new names here")

    monkeypatch.setattr(safe_rewrite, "_move_to_free_name", refuse)
    with pytest.raises(PermissionError), rewrite(path) as new:
        new.candidate.write_bytes(b"new version")
        new.publish()

    assert [entry.read_bytes() for entry in tmp_path.rglob("previous.jpg")] == [b"original"]


def test_a_long_name_and_the_name_of_the_backup_are_no_problem(tmp_path: Path) -> None:
    for name in ("previous.jpg", "new.jpg", f"{'n' * 150}.jpg"):
        path = _photo(tmp_path).rename(tmp_path / name)
        with rewrite(path) as new:
            new.candidate.write_bytes(b"new version")
            new.publish()
        assert path.read_bytes() == b"new version"
        path.unlink()
    assert not list(tmp_path.iterdir())


def test_an_edit_through_an_open_file_during_the_swap_is_kept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _photo(tmp_path)
    move = safe_rewrite._move_to_free_name

    def save_late(source: Path, target: Path) -> None:
        if source.name.startswith("new"):
            (source.parent / f"previous{path.suffix}").write_bytes(b"late edit")
        move(source, target)

    monkeypatch.setattr(safe_rewrite, "_move_to_free_name", save_late)
    with rewrite(path) as new:
        new.candidate.write_bytes(b"new version")
        new.publish()
    assert path.read_bytes() == b"new version"
    (kept,) = (other for other in tmp_path.iterdir() if other != path)
    assert kept.name.startswith("kept-")
    assert kept.read_bytes() == b"late edit"


@pytest.mark.skipif(sys.platform != "win32", reason="only Windows keeps writers out")
@pytest.mark.parametrize("still_open", [True, False])
def test_the_old_version_stays_while_a_program_can_write_to_it(
    tmp_path: Path, still_open: bool
) -> None:
    import ctypes
    from ctypes import wintypes

    kernel32: Any = ctypes.WinDLL("kernel32")  # type: ignore[attr-defined,unused-ignore]
    kernel32.CreateFileW.restype = wintypes.HANDLE
    kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
    path = _photo(tmp_path)
    old = path.read_bytes()
    # Reads and writes, and allows everybody everything, a new name included.
    writer = kernel32.CreateFileW(str(path), 0xC0000000, 7, None, 3, 0, None)
    try:
        if not still_open:
            kernel32.CloseHandle(writer)
        with rewrite(path) as new:
            new.candidate.write_bytes(b"new version")
            new.publish()
    finally:
        if still_open:
            kernel32.CloseHandle(writer)
    assert path.read_bytes() == b"new version"
    kept = [other.read_bytes() for other in tmp_path.iterdir() if other != path]
    assert kept == ([old] if still_open else [])


def test_a_write_protected_photo_leaves_nothing_behind(tmp_path: Path) -> None:
    path = _photo(tmp_path)
    path.chmod(0o444)
    with rewrite(path) as new:
        new.candidate.write_bytes(b"new version")
        new.publish()
    assert path.read_bytes() == b"new version"
    assert not os.access(path, os.W_OK) or os.name != "nt"

    with rewrite(path) as new:
        new.candidate.write_bytes(b"not wanted after all")
    assert path.read_bytes() == b"new version"
    assert list(tmp_path.iterdir()) == [path]


def test_another_name_of_a_write_protected_photo_keeps_its_protection(tmp_path: Path) -> None:
    path = _photo(tmp_path)
    other = tmp_path / "reference.jpg"
    os.link(path, other)
    path.chmod(0o444)
    detach(path)
    assert path.stat().st_nlink == other.stat().st_nlink == 1
    assert not path.stat().st_mode & 0o222
    assert not other.stat().st_mode & 0o222
    assert sorted(tmp_path.iterdir()) == sorted([path, other])


def test_a_change_before_the_details_are_read_is_kept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The keywords go into the version of the photo that they were read from."""
    path = tmp_path / "a.jpg"
    Image.new("RGB", (8, 8)).save(path)
    change = with_keywords

    def edit_after_reading(data: bytes, *options: Any) -> bytes:
        changed = change(data, *options)
        piexif.insert(piexif.dump({"0th": {piexif.ImageIFD.Artist: b"new artist"}}), str(path))
        return changed

    monkeypatch.setattr("app.services.metadata_service.with_keywords", edit_after_reading)
    assert MetadataService().write_keywords(path, ["beach"]) == "sidecar"
    monkeypatch.undo()
    assert piexif.load(str(path))["0th"] == {piexif.ImageIFD.Artist: b"new artist"}
