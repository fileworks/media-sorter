"""Videos are sorted like photos, and a repeated conversion adds nothing twice."""

from __future__ import annotations

import os
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pytest
from PIL import Image

from app.background_tasks.task_manager import Task
from app.core.integrity import OptimizationProfile, PreservationProfile
from app.core.paths import resolve_app_paths
from app.core.rules import ExtensionCondition, RuleSet, TagRule
from app.services import companion_coverage
from app.services.companion_coverage import COMPANION_NOT_THERE
from app.services.dedup_index import DEFAULT_INDEX_FILENAME, DedupIndex, resolve_index_path
from app.services.filesystem_service import TraversalIssue
from app.services.repair_service import RepairService
from app.services.sorting_service import SortingService
from app.services.sorting_support import (
    DATE_NOT_CORRECTED,
    MADE_FROM_SOURCE,
    NOT_CONVERTED,
    NOT_REPAIRED,
)
from app.services.verified_transfer import stream_sha256
from tests.capabilities import link_directory
from tests.library_scenario import Library, copy, photo, similar, statuses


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


def _editing(**allowed: Any) -> dict[str, Any]:
    profile = PreservationProfile(
        mode="explicit_mutation", acknowledged_at=datetime.now(timezone.utc), **allowed
    )
    return {"preservation_profile": profile}


def _damaged(path: Path, color: str) -> Path:
    """A PNG with a wrong checksum, which a repair can write anew."""
    Image.new("RGB", (64, 64), color).save(path)
    data = bytearray(path.read_bytes())
    data[data.index(b"IEND") - 5] ^= 0xFF
    path.write_bytes(data)
    os.utime(path, (1_700_000_000, 1_700_000_000))
    return path


@pytest.mark.parametrize("exchanged", [False, True])
@pytest.mark.parametrize("change", ["convert", "convert, then tag", "tag", "date", "repair"])
def test_only_what_the_run_made_of_a_photo_is_remembered_for_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, change: str, exchanged: bool
) -> None:
    """Another program can put its own file there while the run still works on it."""
    library = Library(tmp_path)
    source, other = library.source / "20240310_120000.jpg", tmp_path / "other.jpg"
    step: tuple[Any, str] = (SortingService, "_write_derived_tags")
    if change == "repair":
        source, other = source.with_suffix(".png"), other.with_suffix(".png")
        _damaged(source, "red")
        _damaged(other, "blue")
        settings = {**_editing(allow_repair=True), "repair_enabled": True}
        step = (RepairService, "repair_file")
    else:
        taken = "1970:01:01 00:00:00" if change == "date" else "2024:03:10 12:00:00"
        photo(source, 1, date=taken)
        photo(other, 2, date=taken)
        settings = _converting()
    if change == "convert":
        step = (SortingService, "_publish_conversion")
    elif change == "convert, then tag":
        with Image.open(other) as image:
            other = other.with_suffix(".webp")
            image.save(other)
    elif change == "date":
        settings = {**_editing(allow_embedded_metadata_edits=True), "override_metadata": True}
        step = (SortingService, "_correct_date")
    elif change == "tag":
        rule = TagRule(
            id="beach",
            name="Beach",
            condition=ExtensionCondition(type="extension", value="jpg"),
            tag="Beach",
        )
        settings = {
            **_editing(allow_embedded_metadata_edits=True),
            "ai_tagging_enabled": True,
            "embed_tags_in_files": True,
            "rule_set": RuleSet(tag_rules=[rule]),
        }
    real = getattr(*step)
    worked_on: list[Path] = []

    def working(self: Any, dest: Path, *args: Any, **kwargs: Any) -> Any:
        worked_on.append(dest)
        if exchanged:
            copy(other, dest)
        return real(self, dest, *args, **kwargs)

    with library.running(library.config(**settings, duplicate_perceptual_enabled=False)):
        preview = library.preview()
        with monkeypatch.context() as patch:
            patch.setattr(*step, working)
            library.run(preview)
        assert len(worked_on) == 1
        (made,) = _library_files(library)
        assert (library.destination / made).read_bytes() not in (
            source.read_bytes(),
            b"" if change == "convert, then tag" else other.read_bytes(),
        )
        known = set(statuses(library.preview()).values()) == {"already_in_destination"}
        assert known is not exchanged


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
    for note in (
        COMPANION_NOT_THERE,
        DATE_NOT_CORRECTED,
        MADE_FROM_SOURCE,
        NOT_CONVERTED,
        NOT_REPAIRED,
    ):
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
    copy(original, library.source / "b.jpg")
    with library.running(library.config(**_converting())):
        # The second one lies unchanged among the copies, so nobody may say it is not there.
        library.run(library.preview())
        (library.source / "b.jpg").unlink()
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


def test_the_report_plans_every_raw_beside_its_jpeg_in_its_own_format(tmp_path: Path) -> None:
    library = Library(tmp_path)
    first, second = _same_raw_in_two_folders(library)
    photo(first, 1)
    photo(second, 1)
    wanted = {**_converting(), "image_format": "jpeg"}
    with library.running(library.config(inputs=[second.parent], **wanted)):
        for _ in range(2):
            preview = library.preview()
            result = library.run(preview)
            planned = [
                *(item["would_be_destination"] for item in preview["items"]),
                *(
                    record["would_be_destination"]
                    for record in library.records(result).values()
                    if record["file_type"] == ".dng"
                ),
            ]
            assert [Path(path).suffix for path in planned] == [".dng"] * 4
            assert preview["stats"]["conversion_companion_warnings"] == 0
            for item in preview["items"]:
                for key in ("provenance", "would_be_provenance"):
                    steps = (item.get(key) or {}).get("path", [])
                    assert "conversion" not in {step["decision"] for step in steps}


def test_a_sidecar_stays_with_a_photo_that_cannot_be_converted(tmp_path: Path) -> None:
    library = Library(tmp_path)
    broken = library.source / "20240310_120000.jpg"
    broken.write_bytes(b"\xff\xd8\xff\xe0 cut off")
    broken.with_name(f"{broken.name}.xmp").write_text("edits", "utf8")
    with library.running(library.config(**_converting(), copy_instead_of_move=False)):
        preview = library.preview()
        assert preview["stats"]["conversion_companion_warnings"] == 1
        records = library.records(library.run(preview))
    assert {record["status"] for record in records.values()} == {"success"}
    assert _library_files(library) == {
        "2024/20240310_120000.jpg",
        "2024/20240310_120000.jpg.xmp",
    }
    # The report still says what was planned.
    assert {Path(record["would_be_destination"]).name for record in records.values()} == {
        "20240310_120000.webp",
        "20240310_120000.webp.xmp",
    }
    assert not list(library.source.iterdir())


@pytest.mark.parametrize("case", ["already there", "only reviewed"])
def test_a_conversion_that_is_not_planned_is_not_counted(tmp_path: Path, case: str) -> None:
    library = Library(tmp_path)
    source = photo(library.source / "a.jpg", 1)
    source.with_suffix(".xmp").write_text("edits", encoding="utf-8")
    if case == "already there":
        copy(source, library.destination / "2024" / "a.jpg")
    config = library.config(**_converting(), sort=case == "already there")
    with library.running(config):
        assert library.preview()["stats"]["conversion_companion_warnings"] == 0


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


@pytest.mark.parametrize("copy_files", [True, False])
def test_companions_left_by_choice_are_counted_wherever_their_photo_goes(
    tmp_path: Path, copy_files: bool
) -> None:
    library = Library(tmp_path)
    photo(library.source / "a.jpg", 1).with_name("a.xmp").write_text("edits", "utf8")
    config = library.config(companion_handling="leave_in_place", copy_instead_of_move=copy_files)
    with library.running(config):
        for _ in range(2):
            preview = library.preview()
            results = [library.dry_run(), library.run(preview)]
            assert preview["impact"]["companions_left_in_place"] == 1
            assert [result["uncovered_companions"] for result in results] == [1, 1]
            assert results[1]["outcome"] == "completed_with_warnings"
            assert library.records(results[1])["source/a.xmp"]["status"] == (
                "companion_left_in_place"
            )
            # The same photo again: now it is already in the destination.
            photo(library.source / "a.jpg", 1)
    assert (library.source / "a.xmp").read_text("utf8") == "edits"
    assert not [name for name in library.placed() if name.endswith(".xmp")]


@pytest.mark.parametrize("copy_files", [True, False])
def test_a_cancelled_run_counts_every_file_it_did_not_reach(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, copy_files: bool
) -> None:
    library = Library(tmp_path)
    for number in range(4):
        photo(library.source / f"{number}.jpg", number).with_suffix(".xmp").write_text("edits")
    (library.source / "alone.xmp").write_text("edits")

    def cancel_after_two(task: Task, code: str) -> None:
        if code == "file:2":
            task.cancel()

    with library.running(library.config(copy_instead_of_move=copy_files)):
        preview = library.preview()
        with monkeypatch.context() as patched:
            patched.setattr(Task, "checkpoint", cancel_after_two)
            started = library.client.post(
                "/api/sorting/start", json={"plan_id": preview["plan_id"]}
            ).json()
            assert library._finished(f"/api/sorting/{started['task_id']}")["status"] == "cancelled"
        run = library.client.get("/api/reports").json()["operations"][0]
        assert (run["outcome"], run["remaining_files"]) == ("cancelled", 4)
        library.run(library.preview())
    assert len(library.placed()) == 8


@pytest.mark.parametrize("spelling", ["x/../compared", "link"])
def test_a_photo_only_in_a_compared_folder_is_not_called_sorted(
    tmp_path: Path, spelling: str
) -> None:
    library = Library(tmp_path)
    compared = tmp_path / "compared"
    copy(photo(library.source / "a.jpg", 1), compared / "a.jpg")
    copy(photo(library.source / "b.jpg", 2), library.destination / "b.jpg")
    if spelling == "link":
        link_directory(tmp_path / "link", compared)
    else:
        (tmp_path / "x").mkdir()
    # A folder reached another way is still that folder.
    with library.running(library.config(references=[tmp_path / spelling])):
        records = library.records(library.run(library.preview()))
    assert {name: record["covered_by"] for name, record in records.items()} == {
        "source/a.jpg": "reference",
        "source/b.jpg": "destination",
    }


def test_a_repeated_run_reads_a_set_aside_copy_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every photo with a side file read every copy of the same size again."""
    library = Library(tmp_path)
    pairs = 6
    for number in range(pairs):
        kept = photo(
            library.source / f"{number}.jpg", number, date=f"2024:03:{10 + number} 12:00:00"
        )
        twin = copy(kept, library.source / f"{number}b.jpg")
        kept.with_suffix(".xmp").write_text(f"edits {number}")
        twin.with_suffix(".xmp").write_text(f"other edits {number}")
        for path in (kept, twin):
            # Photos of one size are the worst case.
            path.write_bytes(path.read_bytes().ljust(40_000, b"\0"))
    reads: list[Path] = []
    real = stream_sha256

    def counted(path: Path, *args: Any, **kwargs: Any) -> Any:
        if "_copies" in path.parts and path.suffix == ".jpg":
            reads.append(path)
        return real(path, *args, **kwargs)

    with library.running(library.config()):
        library.run(library.preview())
        copies = library.destination / "_copies"
        assert len(list(copies.rglob("*.jpg"))) == pairs
        # Folders and files changed a moment ago are always read again.
        monkeypatch.setattr(companion_coverage, "is_settled", lambda _changed: True)
        monkeypatch.setattr(companion_coverage, "stream_sha256", counted)
        result = library.run(library.preview())
    assert (result["outcome"], result["uncovered_companions"]) == ("completed", 0)
    assert len(reads) <= pairs * 4


def test_a_restored_copy_counts_again(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A file rewritten in place does not change its folder."""
    library = Library(tmp_path)
    kept = photo(library.source / "a.jpg", 1)
    copy(kept, library.source / "b.jpg").with_suffix(".xmp").write_text("edits")
    with library.running(library.config()):
        library.run(library.preview())
        (aside,) = (library.destination / "_copies").rglob("*.jpg")
        content = aside.read_bytes()
        monkeypatch.setattr(companion_coverage, "is_settled", lambda _changed: True)
        monkeypatch.setattr(companion_coverage, "change_time_ns", lambda _path: 1)
        aside.write_bytes(content + b"changed")
        assert library.run(library.preview())["uncovered_companions"] == 1
        aside.write_bytes(content)
        result = library.run(library.preview())
    assert (result["outcome"], result["uncovered_companions"]) == ("completed", 0)


@pytest.mark.parametrize("handling", ["leave_in_place", "keep_with_primary"])
def test_a_side_file_beside_a_photo_that_stays_is_not_called_split(
    tmp_path: Path, handling: str
) -> None:
    library = Library(tmp_path)
    photo(library.source / "a.jpg", 1).with_suffix(".xmp").write_text("edits")
    if handling == "keep_with_primary":
        copy(library.source / "a.jpg", library.source / "b.jpg")
    config = library.config(run_mode="deduplicate_only", companion_handling=handling)
    with library.running(config):
        preview = library.preview()
        assert preview["impact"]["companions_left_in_place"] == 0
        distinct = {
            "keep": str(library.source / "a.jpg"),
            "demote": [str(library.source / "b.jpg")],
            "keep_all": True,
        }
        decisions = [distinct] if handling == "keep_with_primary" else []
        reviewed = library.client.post(
            "/api/sorting/impact",
            json={"plan_id": preview["plan_id"], "reviewed_sets": decisions},
        ).json()
        assert reviewed["companions_left_in_place"] == 0, reviewed
        result = library.run(preview, reviewed_sets=decisions)
    assert (result["outcome"], result["uncovered_companions"]) == ("completed", 0)
    assert library.placed() == set()


def test_the_totals_include_reviewed_files_that_went_away(tmp_path: Path) -> None:
    library = Library(tmp_path)
    for number in (1, 2):
        photo(library.source / f"{number}.jpg", number).with_suffix(".xmp").write_text("edits")
    with library.running(library.config()):
        preview = library.preview()
        for name in ("1.jpg", "1.xmp", "2.xmp"):
            (library.source / name).unlink()
        result = library.run(preview)
    assert (result["media_units"], result["companion_files"]) == (2, 2)


def test_a_blocked_photo_and_its_side_file_are_both_counted(tmp_path: Path) -> None:
    library = Library(tmp_path)
    sidecar = photo(library.source / "a.jpg", 1).with_suffix(".xmp")
    sidecar.write_text("edits")
    with library.running(library.config()):
        preview = library.preview()
        sidecar.write_text("other edits")
        result = library.run(preview)
    assert (result["incomplete_units"], result["uncovered_companions"]) == (1, 1)


def test_a_later_sidecar_stays_as_preview_and_dry_run_say(tmp_path: Path) -> None:
    library = Library(tmp_path)
    original = photo(library.source / "a.jpg", 1)
    with library.running(library.config(**_converting())):
        library.run(library.preview())
        before = library.placed()
        original.with_name("a.xmp").write_text("edits", "utf8")
        preview = library.preview()
        tried = library.dry_run()
        done = library.run(preview)
    (companion,) = preview["items"][0]["companions"]
    assert (companion["destination"], companion["warning"]) == (None, COMPANION_NOT_THERE)
    assert [result["uncovered_companions"] for result in (tried, done)] == [1, 1]
    assert library.records(done)["source/a.xmp"]["error_message"] == COMPANION_NOT_THERE
    assert library.placed() == before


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


@pytest.mark.parametrize("wanted", ["jpeg", "webp"])
def test_a_companion_is_known_beside_a_photo_that_kept_its_format(
    tmp_path: Path, wanted: str
) -> None:
    library = Library(tmp_path)
    if wanted == "jpeg":
        main = library.source / "20240310_120000.dng"
        main.write_bytes(b"raw picture" * 50)
        companions = [photo(library.source / "20240310_120000.jpeg", 1)]
    else:
        main = library.source / "20240310_120000.jpg"
        main.write_bytes(b"\xff\xd8\xff\xe0 cut off")
        companions = [main.with_name(f"{main.name}.xmp")]
        companions[0].write_text("edits", "utf8")
    with library.running(library.config(**{**_converting(), "image_format": wanted})):
        library.run(library.preview())
        beside = library.destination / "2024" / companions[0].name
        assert beside.read_bytes() == companions[0].read_bytes()
        placed = library.placed()
        tried, result = library.dry_run(), library.run(library.preview())
    assert (tried["uncovered_companions"], result["uncovered_companions"]) == (0, 0)
    assert library.placed() == placed


def test_the_plan_warns_about_tags_in_a_photo_that_may_stay_a_jpeg(tmp_path: Path) -> None:
    library = Library(tmp_path)
    photo(library.source / "a.jpg", 1)
    Image.new("RGB", (64, 64), "red").save(library.source / "b.png")
    settings = _converting()
    settings["preservation_profile"] = settings["preservation_profile"].model_copy(
        update={"allow_embedded_metadata_edits": True}
    )
    with library.running(
        library.config(**settings, ai_tagging_enabled=True, embed_tags_in_files=True)
    ):
        assert library.preview()["impact"]["embedded_tag_count"] == 1


@pytest.mark.parametrize("kind", ["junk", "future_date"])
def test_a_set_aside_file_that_looks_like_another_keeps_its_reason(
    tmp_path: Path, kind: str
) -> None:
    library = Library(tmp_path)
    photo(library.destination / "2024" / "a.jpg", 1)
    # A date written out in the name is taken as it is, also one that lies ahead.
    name = "20240314_120000_thumb.jpg" if kind == "junk" else "2999-01-15.jpg"
    similar(photo(tmp_path / "other.jpg", 1, date=None), library.source / name)
    config = library.config(duplicate_perceptual_enabled=True, junk_filter_enabled=kind == "junk")
    with library.running(config):
        preview = library.preview()
        assert preview["items"][0]["duplicate_type"] == "perceptual"
        (record,) = library.records(library.run(preview)).values()
    assert (preview["items"][0]["status"], record["status"]) == (kind, kind)


@pytest.mark.parametrize("change", ["copy", "rename"])
def test_every_jpeg_spelling_is_recognised_after_tags_were_written(
    tmp_path: Path, change: str
) -> None:
    library = Library(tmp_path)
    original = photo(library.source / "a.jpg", 1)
    if change == "copy":
        copy(original, library.source / "b.jpeg")
    settings = _converting()
    settings["preservation_profile"] = settings["preservation_profile"].model_copy(
        update={"allow_embedded_metadata_edits": True}
    )
    rule = TagRule(
        id="beach",
        name="Beach",
        condition=ExtensionCondition(type="extension", value="jpg"),
        tag="Beach",
    )
    settings.update(
        convert_images=False,
        ai_tagging_enabled=True,
        embed_tags_in_files=True,
        rule_set=RuleSet(tag_rules=[rule]),
    )
    with library.running(library.config(**settings)):
        library.run(library.preview())
        assert (library.destination / "2024" / "a.jpg").read_bytes() != original.read_bytes()
        placed = library.placed()
        if change == "rename":
            original.rename(library.source / "a.jpeg")
        library.run(library.preview())
        assert library.placed() == placed


@pytest.mark.parametrize("taken_name", ["20240310_120000.webp", "20240310_120000.webp.xmp"])
def test_edits_follow_an_unconverted_photo_whose_name_was_taken(
    tmp_path: Path, taken_name: str
) -> None:
    library = Library(tmp_path)
    main = library.source / "20240310_120000.jpg"
    main.write_bytes(b"\xff\xd8\xff\xe0 cut off")
    edits = main.with_name(f"{main.name}.xmp")
    edits.write_text("edits", "utf8")
    taken = library.destination / "2024" / taken_name
    taken.parent.mkdir()
    if taken.suffix == ".webp":
        Image.new("RGB", (64, 64), "red").save(taken)
    else:
        taken.write_text("of another photo", "utf8")
    with library.running(library.config(**_converting())):
        library.run(library.preview())
        again = library.run(library.preview())
    assert again["uncovered_companions"] == 0
    assert (taken.parent / "20240310_120000_001.jpg.xmp").read_text("utf8") == "edits"


def test_a_renamed_destination_keeps_what_it_knows(tmp_path: Path) -> None:
    """Another folder name or drive letter must not add every converted photo again."""
    library = Library(tmp_path)
    for number in range(2):
        photo(library.source / f"{number}.jpg", number)
    settings = _converting()
    with library.running(library.config(**settings)):
        assert library.run(library.preview())["sorted"] == 2
    placed = library.placed()
    library.destination = library.destination.rename(tmp_path / "Bilder")
    with library.running(library.config(**settings)):
        preview = library.preview()
        assert set(statuses(preview).values()) == {"already_in_destination"}
        library.run(preview)
    assert library.placed() == placed
    # The index inside the folder lists this folder and no earlier one.
    with closing(sqlite3.connect(library.destination / DEFAULT_INDEX_FILENAME)) as connection:
        names = [row[0] for row in connection.execute("SELECT path FROM files")]
    assert len(names) == 2
    assert all(Path(name).is_file() for name in names)


@pytest.mark.parametrize(
    "change",
    ["taken name", "no record", "second album", "same picture", "moved", "name used again"],
)
def test_edits_beside_a_converted_photo_are_known_later(tmp_path: Path, change: str) -> None:
    library = Library(tmp_path)
    main = photo(library.source / "b.jpg", 1)
    year = library.destination / "2024"
    if change in {"taken name", "no record", "name used again"}:
        photo(year / "b.jpg", 9)
    if change == "same picture":
        # Another comment in the file, but the same pixels.
        other = library.source / "a.jpg"
        other.write_bytes(main.read_bytes()[:2] + b"\xff\xfe\x00\x06note" + main.read_bytes()[2:])
        other.with_name("a.jpg.xmp").write_text("edits of a", "utf8")
    edits = library.source / "b.jpg.xmp"
    edits.write_text("edits of b", "utf8")
    with library.running(library.config(**_converting())):
        result = library.run(library.preview())
        placed = Path(library.records(result)["source/b.jpg"]["dest_path"])
        assert placed.suffix == ".webp"
        if change == "no record":
            # As after a power cut: the history is only written at the end of a run.
            with closing(sqlite3.connect(resolve_app_paths().db_path)) as connection:
                assert connection.execute("DELETE FROM file_operations").rowcount
                connection.commit()
        if change == "name used again":
            # The camera starts counting anew: another photo has the name for a while.
            first = main.read_bytes()
            edits.unlink()
            photo(main, 5)
            library.run(library.preview())
            main.write_bytes(first)
            edits.write_text("edits of b", "utf8")
        if change in {"second album", "name used again"}:
            copy(placed, library.destination / "000" / "other.webp")
        if change == "moved":
            (library.destination / "Trip").mkdir()
            placed.rename(library.destination / "Trip" / placed.name)
        before = library.placed()
        tried = library.dry_run()
        result = library.run(library.preview())
        records = library.records(result)
    record = records["source/b.jpg.xmp"]
    # Edits left behind by a photo that somebody moved are not beside it any more.
    there = change != "moved"
    assert record["status"] == ("kept_in_place" if there else "companion_left_in_place")
    assert [each["uncovered_companions"] for each in (tried, result)] == [int(not there)] * 2
    assert library.placed() == before


def test_nothing_is_planned_into_a_compared_folder(tmp_path: Path) -> None:
    """Two folder names that only differ in how a letter is written."""
    library = Library(tmp_path)
    library.destination = tmp_path / "strasse"
    reference = tmp_path / "stra\u00dfe"
    library.destination.mkdir()
    main = photo(library.source / "a.jpg", 1)
    copy(main, reference / "2024" / "a.jpg")
    (library.source / "a.jpg.xmp").write_text("edits", "utf8")
    with library.running(library.config(references=[reference])):
        preview = library.preview()
        records = library.records(library.run(preview))
    assert preview["items"][0]["companions"][0]["destination"] is None
    assert records["source/a.jpg.xmp"]["status"] == "companion_left_in_place"


@pytest.mark.parametrize("convert", [True, False])
def test_two_identical_photos_keep_their_own_edits(tmp_path: Path, convert: bool) -> None:
    library = Library(tmp_path)
    second = library.root / "second"
    first = photo(library.source / "a.jpg", 1)
    copy(first, second / "a.jpg")
    first.with_suffix(".xmp").write_text("edits of the first", "utf8")
    (second / "a.xmp").write_text("edits of the second", "utf8")
    settings = _converting() if convert else {}
    with library.running(library.config(inputs=[second], **settings)):
        library.run(library.preview())
        placed = library.placed()
        assert len(placed) == 4
        tried, result = library.dry_run(), library.run(library.preview())
    assert (tried["uncovered_companions"], result["uncovered_companions"]) == (0, 0)
    assert library.placed() == placed


def test_a_later_compared_folder_does_not_hide_what_is_there(tmp_path: Path) -> None:
    library = Library(tmp_path)
    main = photo(library.source / "a.jpg", 1)
    main.with_name("a.jpg.xmp").write_text("edits", "utf8")
    reference = tmp_path / "old-library"
    with library.running(library.config(**_converting())):
        library.run(library.preview())
    copy(main, reference / "a.jpg")
    with library.running(library.config(references=[reference], **_converting())):
        tried, result = library.dry_run(), library.run(library.preview())
    assert (tried["uncovered_companions"], result["uncovered_companions"]) == (0, 0)
    # What the library itself holds is named first.
    assert (result["already_in_destination"], result["already_in_reference"]) == (1, 0)


@pytest.mark.parametrize("place", ["beside the first", "beside its own", "nowhere"])
def test_edits_of_numbered_copies_are_not_mixed_up(tmp_path: Path, place: str) -> None:
    library = Library(tmp_path)
    second = library.root / "second"
    copy(photo(library.source / "a.jpg", 1), second / "a.jpg")
    with library.running(library.config(inputs=[second], remove_duplicates=False)):
        library.run(library.preview())
    assert library.placed() == {"2024/a.jpg", "2024/a_001.jpg"}
    (second / "a.xmp").write_text("edits", "utf8")
    if place != "nowhere":
        name = "a.xmp" if place == "beside the first" else "a_001.xmp"
        (library.destination / "2024" / name).write_text("edits", "utf8")
    before = library.placed()
    with library.running(library.config(inputs=[second])):
        result = library.run(library.preview())
    assert library.placed() == before
    assert result["uncovered_companions"] == int(place == "nowhere")


def test_edits_of_an_earlier_photo_do_not_count_for_the_next(tmp_path: Path) -> None:
    library = Library(tmp_path)
    main = photo(library.source / "a.jpg", 1)
    preset = main.with_suffix(".xmp")
    preset.write_text("the same preset", "utf8")
    with library.running(library.config()):
        library.run(library.preview())
        preset.unlink()
        photo(main, 2)
        library.run(library.preview())
        preset.write_text("the same preset", "utf8")
        result = library.run(library.preview())
    assert result["uncovered_companions"] == 1
    assert library.placed() == {"2024/a.jpg", "2024/a.xmp", "2024/a_001.jpg"}


def test_edits_of_another_camera_jpeg_stay_with_it(tmp_path: Path) -> None:
    library = Library(tmp_path)
    raw = library.source / "20240310_120000.dng"
    raw.write_bytes(b"raw picture" * 50)
    camera = photo(raw.with_suffix(".jpg"), 1)
    with library.running(library.config()):
        library.run(library.preview())
        photo(camera, 2)
        camera.with_name(f"{camera.name}.xmp").write_text("edits of the new one", "utf8")
        before = library.placed()
        result = library.run(library.preview())
    assert library.placed() == before
    assert result["uncovered_companions"] == 2


def _same_raw_in_two_folders(library: Library) -> tuple[Path, Path]:
    raws = [folder / "20240310_120000.dng" for folder in (library.source, library.root / "second")]
    for raw in raws:
        raw.parent.mkdir(exist_ok=True)
        raw.write_bytes(b"raw picture" * 50)
    return raws[0].with_suffix(".jpg"), raws[1].with_suffix(".jpg")


def test_edits_beside_another_camera_jpeg_do_not_count(tmp_path: Path) -> None:
    library = Library(tmp_path)
    first, second = _same_raw_in_two_folders(library)
    photo(first, 1).with_name(f"{first.name}.xmp").write_text("a preset", "utf8")
    photo(second, 2)
    with library.running(library.config(inputs=[second.parent])):
        library.run(library.preview())
        edits = second.with_name(f"{second.name}.xmp")
        edits.write_text("a preset", "utf8")
        records = library.records(library.run(library.preview()))
    (record,) = [entry for entry in records.values() if entry["source_path"] == str(edits)]
    assert record["status"] == "companion_left_in_place", record


def test_edits_never_arrive_without_their_jpeg(tmp_path: Path) -> None:
    library = Library(tmp_path)
    first, second = _same_raw_in_two_folders(library)
    photo(second, 2)
    with library.running(library.config(inputs=[second.parent], remove_duplicates=False)):
        library.run(library.preview())
    copy(second, first)
    first.with_name(f"{first.name}.xmp").write_text("edits", "utf8")
    with library.running(library.config(inputs=[second.parent])):
        result = library.run(library.preview())
    assert result["uncovered_companions"] == 1
    assert not list(library.destination.rglob("*.xmp"))


def test_later_edits_do_not_reach_another_export_with_the_same_name(tmp_path: Path) -> None:
    """The RAW is in the library, and two exports of it compete for one name."""
    library = Library(tmp_path)
    first, second = _same_raw_in_two_folders(library)
    first.with_suffix(".dng").unlink()
    with library.running(library.config(inputs=[second.parent])):
        library.run(library.preview())
        photo(first, 1)
        photo(second, 2).with_name(f"{second.name}.xmp").write_text("edits", "utf8")
        result = library.run(library.preview())
    assert not list(library.destination.rglob("*.xmp"))
    assert result["uncovered_companions"] == 2
