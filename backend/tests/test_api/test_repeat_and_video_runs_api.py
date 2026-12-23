"""Videos are sorted like photos, and a repeated conversion adds nothing twice."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pytest

from app.core.integrity import OptimizationProfile, PreservationProfile
from tests.library_scenario import Library, copy, photo, statuses


def _converting() -> dict[str, Any]:
    now = datetime.now(timezone.utc)
    return {
        "convert_images": True,
        "image_format": "webp",
        "preservation_profile": PreservationProfile(
            mode="explicit_mutation",
            allow_conversion=True,
            allow_compression=True,
            authorization_origin="run_override",
            acknowledged_at=now,
        ),
        "optimization_profile": OptimizationProfile(
            mode="visually_lossless",
            acknowledged_at=now,
            tool="bundled",
            tool_version="managed",
            validation_contract="recipe-preview-v1",
        ),
    }


def _library_files(library: Library) -> set[str]:
    return {
        path.relative_to(library.destination).as_posix()
        for path in library.destination.rglob("*")
        if path.is_file() and not path.name.startswith(".")
    }


def test_a_video_and_its_copy_are_handled_with_look_alike_detection_on(tmp_path: Path) -> None:
    library = Library(tmp_path)
    video = library.source / "20240310_120000.mp4"
    video.write_bytes(b"no frames in here" * 100)
    copy(video, library.source / "sub" / "20240310_120001.mp4")
    with library.running(library.config(duplicate_perceptual_enabled=True)):
        preview = library.preview()
        assert sorted(statuses(preview).values()) == ["duplicate", "sort"]
        library.run(preview)

    placed = {name for name in _library_files(library) if not name.startswith("_")}
    assert len(placed) == 1


@pytest.mark.parametrize("run_again", [1, 2])
def test_converting_the_same_photos_again_adds_nothing(tmp_path: Path, run_again: int) -> None:
    library = Library(tmp_path)
    photo(library.source / "a.jpg", 1)
    photo(library.source / "b.jpg", 2)
    with library.running(library.config(**_converting())):
        library.run(library.preview())
        first = _library_files(library)
        assert first and all(name.endswith(".webp") for name in first)
        for _ in range(run_again):
            preview = library.preview()
            assert set(statuses(preview).values()) == {"already_in_destination"}
            library.run(preview)

    assert _library_files(library) == first


def test_an_edited_converted_file_no_longer_stands_for_the_original(tmp_path: Path) -> None:
    library = Library(tmp_path)
    photo(library.source / "a.jpg", 1)
    with library.running(library.config(**_converting(), duplicate_perceptual_enabled=False)):
        library.run(library.preview())
        (made,) = _library_files(library)
        photo(library.destination / made, 7)
        assert set(statuses(library.preview()).values()) == {"sort"}


def test_a_preview_leaves_the_library_index_untouched(tmp_path: Path) -> None:
    library = Library(tmp_path)
    photo(library.source / "a.jpg", 1)
    with library.running(library.config()):
        library.run(library.preview())
        index = library.destination / ".mediasort-dedup-index.sqlite3"
        before = index.read_bytes()
        assert set(statuses(library.preview()).values()) == {"already_in_destination"}
        assert index.read_bytes() == before
