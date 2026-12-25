"""No companion is lost to a name, and an incomplete earlier run is completed."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import pytest

from tests.library_scenario import Library, copy, photo, statuses


def _companions(preview: dict[str, Any], name: str) -> list[dict[str, Any]]:
    item = next(item for item in preview["items"] if Path(item["source"]).name == name)
    companions: list[dict[str, Any]] = item["companions"]
    return companions


@pytest.mark.parametrize("move", [False, True])
def test_two_units_with_the_same_sidecar_name_both_arrive_complete(
    tmp_path: Path, move: bool
) -> None:
    library = Library(tmp_path)
    for folder, name, seed in (("one", "IMG_1.jpg", 1), ("two", "IMG_1.jpeg", 2)):
        photo(library.source / folder / name, seed)
        (library.source / folder / "IMG_1.xmp").write_text(f"edits {folder}")
    with library.running(library.config(copy_instead_of_move=not move)):
        result = library.run(library.preview())

    assert (result["outcome"], result["incomplete_units"]) == ("completed", 0)
    assert library.placed() == {
        "2024/IMG_1.jpg",
        "2024/IMG_1.xmp",
        "2024/IMG_1_001.jpeg",
        "2024/IMG_1_001.xmp",
    }
    texts = {path.read_text() for path in library.destination.rglob("*.xmp")}
    assert texts == {"edits one", "edits two"}


def test_a_decision_moves_the_whole_unit_to_a_free_name(tmp_path: Path) -> None:
    library = Library(tmp_path)
    first = photo(library.source / "one" / "IMG_1.jpg", 1)
    twin = copy(first, library.source / "two" / "IMG_2.jpg")
    photo(library.source / "three" / "IMG_2.jpeg", 2)
    for folder, name in (("one", "IMG_1"), ("two", "IMG_2"), ("three", "IMG_2")):
        (library.source / folder / f"{name}.xmp").write_text(folder)
    decision = {"keep": str(twin), "demote": [str(first)]}
    with library.running(library.config()):
        result = library.run(library.preview(), reviewed_sets=[decision])

    assert (result["outcome"], result["incomplete_units"]) == ("completed", 0)
    assert {path.read_text() for path in library.destination.rglob("*.xmp")} == {
        "one",
        "two",
        "three",
    }


@pytest.mark.parametrize("move", [False, True])
def test_a_missing_companion_is_planned_and_added_by_copy(tmp_path: Path, move: bool) -> None:
    library = Library(tmp_path)
    original = photo(library.source / "a.jpg", 1)
    with library.running(library.config()):
        library.run(library.preview())
    sidecar = library.source / "a.xmp"
    sidecar.write_text("edits")
    with library.running(library.config(copy_instead_of_move=not move)):
        preview = library.preview()
        assert statuses(preview) == {"a.jpg": "already_in_destination"}
        assert preview["impact"]["actionable_groups"] == 1
        planned = _companions(preview, "a.jpg")[0]
        assert planned["repair"] is True
        assert planned["destination"] == str(library.destination / "2024" / "a.xmp")
        result = library.run(preview)
        assert result["outcome"] == "completed"
        # The next preview has nothing left to do and says so.
        assert library.preview()["impact"]["actionable_groups"] == 0

    assert (library.destination / "2024" / "a.xmp").read_text() == "edits"
    assert original.exists() and sidecar.exists()


@pytest.mark.parametrize("found", ["2024/a.jpg", "elsewhere/a.jpg", "2024/a.jpg alone"])
def test_a_companion_is_never_forced_onto_the_wrong_file(tmp_path: Path, found: str) -> None:
    """Different edits are not overwritten; a twin nobody recorded gets no sidecar."""
    library = Library(tmp_path)
    original = photo(library.source / "a.jpg", 1)
    existing = copy(original, library.destination / found.removesuffix(" alone"))
    if found == "2024/a.jpg":
        existing.with_suffix(".xmp").write_text("other edits")
    (library.source / "a.xmp").write_text("edits")
    before = library.placed()
    with library.running(library.config()):
        preview = library.preview()
        assert _companions(preview, "a.jpg")[0]["status"] == "left_in_place"
        assert preview["impact"]["companions_left_in_place"] == 1
        result = library.run(preview)
        record = library.records(result)["source/a.xmp"]

    assert record["status"] == "companion_left_in_place"
    assert record["error_message"]
    assert result["outcome"] == "completed_with_warnings"
    assert library.placed() == before


def test_a_copy_set_aside_with_its_sidecar_is_complete_on_the_next_run(tmp_path: Path) -> None:
    library = Library(tmp_path)
    original = photo(library.source / "a.jpg", 1)
    twin = copy(original, library.source / "b.jpg")
    original.with_suffix(".xmp").write_text("edits a")
    twin.with_suffix(".xmp").write_text("edits b")
    with library.running(library.config()):
        library.run(library.preview())
        before = library.placed()
        assert len(before) == 4
        result = library.run(library.preview())

    assert (result["outcome"], result["uncovered_companions"]) == ("completed", 0)
    assert library.placed() == before


def test_the_edits_of_a_folder_with_a_similar_name_are_not_mixed_up(tmp_path: Path) -> None:
    library = Library(tmp_path)
    first = photo(library.source / "straße" / "a.jpg", 1)
    with library.running(library.config()):
        library.run(library.preview())
        twin = copy(first, library.source / "strasse" / "a.jpg")
        twin.with_suffix(".xmp").write_text("edits of the other folder")
        first.unlink()
        [companion] = _companions(library.preview(), "a.jpg")

    assert (companion["status"], companion["destination"]) == ("left_in_place", None)


def test_a_plan_is_not_recovered_after_an_edit_that_hides(tmp_path: Path) -> None:
    library = Library(tmp_path)
    source = photo(library.source / "a.jpg", 1)
    with library.running(library.config()):
        plan = library.preview()["plan_id"]
        url = f"/api/sorting/plans/{plan}/recovery"
        assert library.client.get(url).status_code == 200
        before, content = source.stat(), bytearray(source.read_bytes())
        content[-10] ^= 1
        with source.open("r+b") as stream:
            stream.write(content)
        os.utime(source, ns=(before.st_atime_ns, before.st_mtime_ns))
        assert library.client.get(url).status_code == 409
