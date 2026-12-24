"""Videos are sorted like photos, and a repeated conversion adds nothing twice."""

from __future__ import annotations

import os
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pytest
from PIL import Image

from app.core.integrity import OptimizationProfile, PreservationProfile
from app.core.paths import resolve_app_paths
from app.services.dedup_index import DedupIndex, resolve_index_path
from app.services.filesystem_service import TraversalIssue
from app.services.sorting_support import (
    DATE_NOT_CORRECTED,
    MADE_FROM_SOURCE,
    NOT_CONVERTED,
    NOT_REPAIRED,
)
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


def test_a_look_alike_is_remembered_after_its_conversion(tmp_path: Path) -> None:
    library = Library(tmp_path)
    original = photo(library.source / "a.jpg", 1)
    with library.running(library.config()):
        library.run(library.preview())
    with Image.open(original) as image:
        image.save(library.source / "b.jpg", quality=70)
    original.unlink()
    with library.running(library.config(**_converting(), duplicate_perceptual_enabled=True)):
        library.run(library.preview())
        made = _library_files(library)
        assert any(name.endswith(".webp") for name in made)
        assert set(statuses(library.preview()).values()) == {"already_in_destination"}


@pytest.mark.parametrize("converted", [True, False])
@pytest.mark.parametrize("change", ["same size and date", "deleted beside an unreadable folder"])
def test_only_a_library_file_that_is_still_there_counts(
    tmp_path: Path, change: str, converted: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    library = Library(tmp_path)
    photo(library.source / "a.jpg", 1)
    with library.running(library.config(**(_converting() if converted else {}))):
        library.run(library.preview())
        library.run(library.preview())
        (made,) = (library.destination / name for name in _library_files(library))
        before = made.stat()
        if change.startswith("same"):
            made.write_bytes(made.read_bytes()[::-1])
            os.utime(made, ns=(before.st_atime_ns, before.st_mtime_ns))
        else:
            made.unlink()
            listing = DedupIndex._destination_media

            def unreadable(self: DedupIndex, *args: Any, **kwargs: Any) -> Any:
                media, issues, cancelled = listing(self, *args, **kwargs)
                return media, [*issues, TraversalIssue("x", "PermissionError", "no")], cancelled

            monkeypatch.setattr(DedupIndex, "_destination_media", unreadable)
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


def test_a_photo_that_cannot_be_converted_is_named_in_the_report(tmp_path: Path) -> None:
    library = Library(tmp_path)
    photo(library.source / "good.jpg", 1)
    (library.source / "20240310_120000.jpg").write_bytes(b"\xff\xd8\xff\xe0 cut off")
    with library.running(library.config(**_converting())):
        records = library.records(library.run(library.preview()))

    notes = {Path(name).name: row["error_message"] for name, row in records.items()}
    assert notes == {"good.jpg": None, "20240310_120000.jpg": NOT_CONVERTED}
    assert {Path(name).name for name in _library_files(library)} == {
        "good.webp",
        "20240310_120000.jpg",
    }


def test_a_new_preview_removes_plans_nobody_needs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("app.core.plan_store.MAX_STORED_PLANS", 1)
    library = Library(tmp_path)
    photo(library.source / "a.jpg", 1)
    with library.running(library.config()):
        library.preview()
        newest = library.preview()
        kept = list((resolve_app_paths().data_dir / "plans").glob("*.plan.json"))
        assert [path.name for path in kept] == [f"{newest['plan_id']}.plan.json"]


def test_the_interface_translates_every_note_on_a_sorted_file() -> None:
    known = (Path(__file__).parents[3] / "frontend/src/lib/runLog.ts").read_text("utf8")
    for note in (DATE_NOT_CORRECTED, MADE_FROM_SOURCE, NOT_CONVERTED, NOT_REPAIRED):
        assert f'"{note}"' in known


def test_a_photo_is_converted_beside_another_with_its_old_name(tmp_path: Path) -> None:
    """The library holds another IMG_1.jpg, and the photo arrives as jpg before conversion."""
    library = Library(tmp_path)
    photo(library.source / "IMG_1.jpg", 1)
    with library.running(library.config()):
        library.run(library.preview())
        (kept,) = _library_files(library)
    photo(library.source / "IMG_1.jpg", 2)
    with library.running(library.config(**_converting())):
        records = library.records(library.run(library.preview()))

    assert [(r["status"], r["error_message"]) for r in records.values()] == [("success", None)]
    assert _library_files(library) == {kept, kept.replace(".jpg", "_001.webp")}


def test_a_converted_file_is_never_called_the_original(tmp_path: Path) -> None:
    library = Library(tmp_path)
    original = photo(library.source / "a.jpg", 1)
    with library.running(library.config(**_converting())):
        library.run(library.preview())
        again = library.preview()
        (item,) = again["items"]
        assert item["status"] == "already_in_destination"
        assert (item["duplicate_type"], item["duplicate_similarity"]) == ("derived", None)
        assert item["provenance"]["duplicate"]["match_kind"] == "derived"
        (record,) = library.records(library.run(again)).values()
        assert record["error_message"] == MADE_FROM_SOURCE
        assert (record["duplicate_type"], record["duplicate_similarity"]) == ("derived", None)
        tried = library.dry_run()
        assert (tried["sorted"], tried["already_in_destination"]) == (0, 1)
    # Without the conversion the original is wanted, and the library does not have it.
    with library.running(library.config()):
        preview = library.preview()
        assert set(statuses(preview).values()) == {"sort"}
        library.run(preview)
        kept = [library.destination / name for name in _library_files(library)]
        assert original.read_bytes() in [path.read_bytes() for path in kept]
        (item,) = library.preview()["items"]
        assert item["status"] == "already_in_destination"
        assert (item["duplicate_type"], item["duplicate_similarity"]) == ("exact", 100)


@pytest.mark.parametrize("first", ["png", "webp"])
def test_every_format_made_from_a_photo_is_remembered(tmp_path: Path, first: str) -> None:
    library = Library(tmp_path)
    photo(library.source / "a.jpg", 1)
    second = "webp" if first == "png" else "png"
    for wanted, expected in ((first, "sort"), (second, "sort"), (first, None), (second, None)):
        settings = {**_converting(), "image_format": wanted}
        with library.running(library.config(**settings)):
            preview = library.preview()
            assert set(statuses(preview).values()) == {expected or "already_in_destination"}
            library.run(preview)
    assert {Path(name).suffix for name in _library_files(library)} == {".png", ".webp"}


def test_a_changed_copy_does_not_stand_for_a_wanted_conversion(tmp_path: Path) -> None:
    library = Library(tmp_path)
    photo(library.source / "20240310_120000.jpg", 1, date="1902:01:01 00:00:00")
    profile = PreservationProfile(
        mode="explicit_mutation",
        allow_embedded_metadata_edits=True,
        authorization_origin="run_override",
        acknowledged_at=datetime.now(timezone.utc),
    )
    corrected = library.config(override_metadata=True, preservation_profile=profile)
    with library.running(corrected):
        library.run(library.preview())
        (item,) = library.preview()["items"]
        assert item["duplicate_type"] == "derived"
    with library.running(library.config(**_converting())):
        library.run(library.preview())
    assert {Path(name).suffix for name in _library_files(library)} == {".jpg", ".webp"}


@pytest.mark.parametrize("second", [".jpg", ".jpeg", ".JPG"])
def test_a_photo_the_camera_saved_twice_keeps_both_files(tmp_path: Path, second: str) -> None:
    """RAW beside a JPEG: converting the first would take the second one's name."""
    library = Library(tmp_path)
    whole = library.source / "20240310_120000.dng"
    whole.write_bytes(b"raw picture" * 50)
    beside = photo(library.source / f"20240310_120000{second}", 1)
    wanted = {**_converting(), "image_format": "jpeg", "copy_instead_of_move": False}
    contents = {whole.name: whole.read_bytes(), beside.name: beside.read_bytes()}
    with library.running(library.config(**wanted)):
        preview = library.preview()
        assert Path(preview["items"][0]["destination"]).suffix == ".dng"
        records = library.records(library.run(preview))
    assert {record["status"] for record in records.values()} == {"success"}
    assert {path.name: path.read_bytes() for path in library.destination.glob("2024/*")} == contents
    assert not list(library.source.iterdir())


def test_a_sidecar_stays_with_a_photo_that_cannot_be_converted(tmp_path: Path) -> None:
    library = Library(tmp_path)
    broken = library.source / "20240310_120000.jpg"
    broken.write_bytes(b"\xff\xd8\xff\xe0 cut off")
    broken.with_name(f"{broken.name}.xmp").write_text("edits", "utf8")
    with library.running(library.config(**_converting(), copy_instead_of_move=False)):
        records = library.records(library.run(library.preview()))
    assert {record["status"] for record in records.values()} == {"success"}
    assert _library_files(library) == {
        "2024/20240310_120000.jpg",
        "2024/20240310_120000.jpg.xmp",
    }
    assert not list(library.source.iterdir())


def test_a_failed_conversion_does_not_meet_the_edits_of_another_photo(tmp_path: Path) -> None:
    library = Library(tmp_path)
    broken = library.source / "20240310_120000.jpg"
    broken.write_bytes(b"\xff\xd8\xff\xe0 cut off")
    broken.with_name(f"{broken.name}.xmp").write_text("edits", "utf8")
    other = library.destination / "2024" / f"{broken.name}.xmp"
    other.parent.mkdir()
    other.write_text("edits of another photo", "utf8")
    with library.running(library.config(**_converting(), copy_instead_of_move=False)):
        records = library.records(library.run(library.preview()))
    assert {record["status"] for record in records.values()} == {"success"}
    placed = other.with_name("20240310_120000_001.jpg.xmp")
    assert placed.with_suffix("").is_file()
    assert (placed.read_text("utf8"), other.read_text("utf8")) == (
        "edits",
        "edits of another photo",
    )


def test_a_later_sidecar_is_added_as_preview_and_dry_run_say(tmp_path: Path) -> None:
    library = Library(tmp_path)
    original = photo(library.source / "a.jpg", 1)
    with library.running(library.config(**_converting())):
        library.run(library.preview())
        original.with_name("a.xmp").write_text("edits", "utf8")
        preview = library.preview()
        tried = library.dry_run()
        done = library.run(preview)
    (companion,) = preview["items"][0]["companions"]
    assert [result["uncovered_companions"] for result in (tried, done)] == [0, 0]
    assert Path(companion["destination"]).read_text("utf8") == "edits"


def test_a_companion_of_a_converted_photo_is_not_told_about_an_identical_one(
    tmp_path: Path,
) -> None:
    library = Library(tmp_path)
    original = photo(library.source / "a.jpg", 1)
    with library.running(library.config(**_converting())):
        library.run(library.preview())
        renamed = original.rename(library.source / "other.jpg")
        renamed.with_name("other.xmp").write_text("edits", "utf8")
        (item,) = library.preview()["items"]
    assert item["duplicate_type"] == "derived"
    assert "identical" not in item["companions"][0]["warning"].lower()


def test_a_preview_knows_what_an_interrupted_run_wrote_last(tmp_path: Path) -> None:
    library = Library(tmp_path)
    photo(library.source / "a.jpg", 1)
    config = library.config(**_converting())
    index = resolve_index_path(config)
    # Another reader keeps the newest changes in the file beside the index.
    with library.running(config):
        library.run(library.preview())
        photo(library.source / "b.jpg", 2)
        reader = sqlite3.connect(index)
        reader.execute("SELECT count(*) FROM files").fetchone()
        preview = library.preview()
        library.run(preview)
        assert index.with_name(f"{index.name}-wal").stat().st_size
        again = library.preview()
        reader.close()
    assert set(statuses(again).values()) == {"already_in_destination"}


def test_the_plan_counts_only_files_it_changes(tmp_path: Path) -> None:
    library = Library(tmp_path)
    photo(library.source / "20240310_120000.jpg", 1)
    (library.source / "20240310_120000.dng").write_bytes(b"raw picture" * 50)
    Image.new("RGB", (64, 64), "red").save(library.source / "20240311_120000.png")
    with library.running(library.config(**{**_converting(), "image_format": "jpeg"})):
        impact = library.preview()["impact"]
    assert impact["conversion_originals_retained"] == 1
