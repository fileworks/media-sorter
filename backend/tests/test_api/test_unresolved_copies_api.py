"""Copies of a video whose look-alike check is still open stay reviewable."""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.library_scenario import Library, copy, photo, statuses


@pytest.mark.parametrize("run_mode", ["organize", "deduplicate_only"])
def test_a_copy_of_an_unresolved_video_is_unresolved_not_failed(
    tmp_path: Path, run_mode: str
) -> None:
    library = Library(tmp_path)
    video = library.source / "20240310_120000.mp4"
    video.write_bytes(b"no frames in here" * 100)
    twin = copy(video, library.source / "sub" / "20240310_120001.mp4")
    photo(library.source / "a.jpg", 1)
    config = library.config(duplicate_perceptual_enabled=True, run_mode=run_mode)
    with library.running(config):
        preview = library.preview()

    assert preview["stats"]["will_fail"] == 0
    found = statuses(preview)
    copied = next(item for item in preview["items"] if item["duplicate_of"])
    assert found[Path(copied["source"]).name] == "duplicate_unknown"
    assert {copied["source"], copied["duplicate_of"]} == {str(video), str(twin)}
    assert (copied["destination"], copied["duplicate_type"]) == (None, "exact")
    assert copied["duplicate_unknown_reason"] == "video_perceptual_not_computed"
    assert video.exists() and twin.exists()
