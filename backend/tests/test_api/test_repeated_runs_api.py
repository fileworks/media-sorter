"""Copying the same folder again adds nothing, in the review folders either."""

from __future__ import annotations

import os
from datetime import datetime
from pathlib import Path

from tests.library_scenario import Library, copy, photo


def _without_date(path: Path, seed: int, *, modified: str = "1980-01-01") -> Path:
    """No date in the file, and a file date the app does not believe either."""
    photo(path, seed, date=None)
    stamp = datetime.fromisoformat(f"{modified}T12:00:00+00:00").timestamp()
    os.utime(path, (stamp, stamp))
    return path


def _fill(library: Library) -> None:
    undated = _without_date(library.source / "scans" / "x.jpg", 1)
    undated.with_suffix(".xmp").write_text("edits")
    copy(undated, library.source / "scans" / "y.jpg")
    # The same name from the same relative folder forces a suffix.
    other = _without_date(library.root / "second" / "scans" / "x.jpg", 2)
    copy(other, other.with_name("z.jpg"))
    _without_date(library.source / "future.jpg", 3, modified="2090-01-01")
    photo(library.source / "dated.jpg", 4)
    (library.source / "broken.jpg").write_bytes(b"not a picture")


def test_a_second_copy_run_adds_no_files(tmp_path: Path) -> None:
    library = Library(tmp_path)
    _fill(library)
    with library.running(
        library.config(inputs=[tmp_path / "second"], duplicate_perceptual_enabled=False)
    ):
        library.run(library.preview())
        before = library.placed()
        assert {"_undated/scans/x_001.jpg", "_undated/future.jpg"} < before
        assert sum(name.startswith("_copies/_undated/") for name in before) == 2
        preview = library.preview()
        assert {item["status"] for item in preview["items"]} == {"already_in_destination"}
        assert preview["impact"]["actionable_groups"] == 0
        result = library.run(preview)

    assert library.placed() == before
    assert (result["outcome"], result["failed"]) == ("completed", 0)
    assert result["already_in_destination"] == 7


def test_different_content_under_the_same_name_is_still_set_aside(tmp_path: Path) -> None:
    library = Library(tmp_path)
    path = library.source / "x.jpg"
    _without_date(path, 1)
    with library.running(library.config()):
        library.run(library.preview())
        _without_date(path, 2)
        library.run(library.preview())
        assert library.placed() == {"_undated/x.jpg", "_undated/x_001.jpg"}
        library.run(library.preview())

    assert library.placed() == {"_undated/x.jpg", "_undated/x_001.jpg"}
