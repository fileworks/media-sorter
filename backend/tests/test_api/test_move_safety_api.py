"""Runs that remove their sources: what is moved is exactly what Review showed."""

from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest
from PIL import Image

from app.core import plan_store
from app.core.integrity import PreservationProfile
from app.services.sorting_support import SortingSupportMixin
from tests.library_scenario import Library, copy, photo, similar


def _edit_unnoticed(path: Path) -> bytes:
    """Change bytes in the middle, keep the size and put the old date back."""
    before = path.stat()
    content = bytearray(path.read_bytes())
    middle = len(content) // 2
    content[middle : middle + 4] = bytes(255 - value for value in content[middle : middle + 4])
    path.write_bytes(content)
    os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
    return bytes(content)


def _decide(keep: Path, demote: Path) -> list[dict[str, Any]]:
    return [{"keep": str(keep), "demote": [str(demote)], "keep_all": False}]


def test_a_move_takes_the_photo_with_its_notes_and_empties_the_source(tmp_path: Path) -> None:
    library = Library(tmp_path)
    source = photo(library.source / "a.jpg", 1)
    notes = source.with_suffix(".xmp")
    notes.write_text("my edits")
    content = source.read_bytes()
    with library.running(library.config(copy_instead_of_move=False)):
        result = library.run(library.preview())

    assert result["outcome"] == "completed"
    assert not source.exists()
    assert not notes.exists()
    assert (library.destination / "2024/a.jpg").read_bytes() == content
    assert (library.destination / "2024/a.xmp").read_text() == "my edits"


@pytest.mark.parametrize("changed", ["photo", "notes"])
def test_a_unit_stays_together_when_a_part_of_it_changed(tmp_path: Path, changed: str) -> None:
    library = Library(tmp_path)
    source = photo(library.source / "a.jpg", 1)
    notes = source.with_suffix(".xmp")
    notes.write_text("my old edits")
    # Without the search for duplicates the plan holds no digest of the photo.
    config = library.config(copy_instead_of_move=False, remove_duplicates=False)
    with library.running(config):
        preview = library.preview()
        content = _edit_unnoticed(source if changed == "photo" else notes)
        result = library.run(preview)

    assert result["failed"] == 1
    assert library.placed() == set()
    assert source.is_file()
    assert notes.is_file()
    assert (source if changed == "photo" else notes).read_bytes() == content


def test_only_removing_copies_leaves_them_when_the_kept_photo_changed(tmp_path: Path) -> None:
    library = Library(tmp_path)
    first = photo(library.source / "a.jpg", 1)
    second = copy(first, library.source / "b.jpg")
    original = first.read_bytes()
    config = library.config(copy_instead_of_move=False, run_mode="deduplicate_only")
    with library.running(config):
        preview = library.preview()
        planned = next(item for item in preview["items"] if item["status"] == "duplicate")
        kept, extra = Path(planned["duplicate_of"]), Path(planned["source"])
        assert {kept, extra} == {first, second}
        photo(kept, 2)
        library.run(preview)

    assert library.placed() == set()
    assert extra.read_bytes() == original


def test_a_similar_photo_that_changed_is_not_set_aside(tmp_path: Path) -> None:
    library = Library(tmp_path)
    kept = photo(library.source / "a.jpg", 1)
    extra = similar(kept, library.source / "b.jpg")
    config = library.config(
        copy_instead_of_move=False,
        duplicate_exact_enabled=False,
        duplicate_perceptual_enabled=True,
    )
    with library.running(config):
        preview = library.preview()
        content = _edit_unnoticed(extra)
        result = library.run(preview, reviewed_sets=_decide(kept, extra))

    assert result["failed"] == 1
    assert extra.read_bytes() == content
    assert library.placed() == {"2024/a.jpg"}


def test_a_copy_that_changes_at_the_last_moment_stays(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    library = Library(tmp_path)
    first = photo(library.source / "a.jpg", 1)
    copy(first, library.source / "b.jpg")
    edited: dict[Path, bytes] = {}
    transfer = SortingSupportMixin._quarantine_transfer

    def rewrite_first(self: Any, source: Path, *args: Any, **kwargs: Any) -> None:
        edited[source] = _edit_unnoticed(source)
        transfer(self, source, *args, **kwargs)

    monkeypatch.setattr(SortingSupportMixin, "_quarantine_transfer", rewrite_first)
    with library.running(library.config(copy_instead_of_move=False)):
        result = library.run(library.preview())

    assert result["failed"] == 1
    assert len(edited) == 1
    assert all(path.read_bytes() == content for path, content in edited.items())
    assert not any(name.startswith("_copies") for name in library.placed())


def test_names_that_differ_only_in_spelling_are_two_photos(tmp_path: Path) -> None:
    library = Library(tmp_path)
    photo(library.source / "straße.jpg", 1)
    photo(library.source / "strasse.jpg", 2)
    with library.running(library.config(copy_instead_of_move=False)):
        result = library.run(library.preview())

    assert (result["sorted"], result["failed"]) == (2, 0)
    assert list(library.source.iterdir()) == []


def test_a_damaged_animation_keeps_all_its_pictures(tmp_path: Path) -> None:
    library = Library(tmp_path)
    source = library.source / "a.png"
    frames = [Image.new("RGB", (64, 64), color) for color in ("red", "blue")]
    frames[0].save(source, save_all=True, append_images=frames[1:], duration=100)
    broken = bytearray(source.read_bytes())
    last = broken.rindex(b"fdAT")
    length = int.from_bytes(broken[last - 4 : last], "big")
    broken[last + 4 + length] ^= 0xFF
    source.write_bytes(broken)
    os.utime(source, (1_700_000_000, 1_700_000_000))
    allowed = PreservationProfile(
        profile_id="repair",
        mode="explicit_mutation",
        allow_repair=True,
        acknowledged_at=datetime.now(timezone.utc),
    )
    config = library.config(
        copy_instead_of_move=False, preservation_profile=allowed, repair_enabled=True
    )
    with library.running(config):
        result = library.run(library.preview())

    [placed] = library.placed()
    assert (library.destination / placed).read_bytes() == bytes(broken)
    assert result["outcome"] == "completed_with_warnings"


def test_a_preview_left_open_for_two_days_cannot_be_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    library = Library(tmp_path)
    source = photo(library.source / "a.jpg", 1)
    with library.running(library.config(copy_instead_of_move=False)):
        preview = library.preview()
        later = datetime.now(timezone.utc) + timedelta(days=2)
        monkeypatch.setattr(plan_store, "utc_now", lambda: later)
        refused = library.client.post("/api/sorting/start", json={"plan_id": preview["plan_id"]})

    assert refused.status_code == 409
    assert refused.json()["details"]["reason"] == "expired_plan"
    assert source.is_file()
