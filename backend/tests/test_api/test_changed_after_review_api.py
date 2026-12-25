"""A run acts only on what Review saw, and never adds the same copy twice."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import pytest

from tests.library_scenario import Library, copy, photo, similar, statuses


def _decide(keep: Path, demote: Path) -> dict[str, Any]:
    return {"keep": str(keep), "demote": [str(demote)], "keep_all": False}


def _rewrite_unnoticed(path: Path, seed: int) -> bytes:
    """Another photo of the same size, with the old date put back."""
    before = path.stat()
    other = photo(path.with_name("other.tmp"), seed)
    content = other.read_bytes()[: before.st_size].ljust(before.st_size, b"\0")
    other.unlink()
    path.write_bytes(content)
    os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
    return content


@pytest.mark.parametrize("move", [False, True])
def test_a_copy_that_became_another_photo_is_not_set_aside(tmp_path: Path, move: bool) -> None:
    library = Library(tmp_path)
    kept = photo(library.source / "a.jpg", 1)
    extra = copy(kept, library.source / "b.jpg")
    with library.running(library.config(copy_instead_of_move=not move)):
        preview = library.preview()
        planned = {Path(i["source"]).name: i["status"] for i in preview["items"]}
        changed = extra if planned["b.jpg"] == "duplicate" else kept
        content = _rewrite_unnoticed(changed, 2)
        result = library.run(preview)

    assert (result["sorted"], result["duplicates"], result["failed"]) == (1, 0, 1)
    assert changed.read_bytes() == content
    assert not any(name.startswith("_copies") for name in library.placed())


@pytest.mark.parametrize("fault", ["removed", "changed"])
def test_a_copy_stays_when_the_kept_file_could_not_be_placed(tmp_path: Path, fault: str) -> None:
    library = Library(tmp_path)
    first = photo(library.source / "a.jpg", 1)
    second = copy(first, library.source / "b.jpg")
    with library.running(library.config(copy_instead_of_move=False)):
        preview = library.preview()
        planned = next(item for item in preview["items"] if item["status"] == "duplicate")
        kept, extra = Path(planned["duplicate_of"]), Path(planned["source"])
        assert {kept, extra} == {first, second}
        if fault == "removed":
            kept.unlink()
        else:
            _rewrite_unnoticed(kept, 2)
        result = library.run(preview)
        record = library.records(result)[library.name(extra)]

    assert extra.is_file()
    assert library.placed() == set()
    assert record["status"] == "blocked"
    assert "stays where it is" in record["error_message"]


@pytest.mark.parametrize("sidecar", [False, True])
def test_repeating_a_similar_decision_adds_no_further_copy(tmp_path: Path, sidecar: bool) -> None:
    library = Library(tmp_path)
    kept = photo(library.source / "a.jpg", 1)
    extra = similar(kept, library.source / "b.jpg")
    if sidecar:
        kept.with_suffix(".xmp").write_text("edits a")
        extra.with_suffix(".xmp").write_text("edits b")
    contents: list[set[str]] = []
    config = library.config(duplicate_perceptual_enabled=True)
    with library.running(config):
        for _ in range(3):
            preview = library.preview()
            result = library.run(preview, reviewed_sets=[_decide(kept, extra)])
            assert result["outcome"] == "completed", library.records(result)
            contents.append(library.placed())

    assert contents[0] == contents[1] == contents[2]
    assert len(contents[0]) == (4 if sidecar else 2)


def test_the_notes_of_another_folder_are_not_added_to_an_identical_photo(tmp_path: Path) -> None:
    library = Library(tmp_path)
    first = photo(library.source / "A.jpg", 1)
    with library.running(library.config()):
        library.run(library.preview())
    second = copy(first, tmp_path / "second" / "A.jpg")
    second.with_suffix(".xmp").write_text("notes about the second one")
    library.source = second.parent
    with library.running(library.config()):
        preview = library.preview()
        library.run(preview)

    assert library.placed() == {"2024/A.jpg"}


def test_notes_written_later_are_not_added(tmp_path: Path) -> None:
    library = Library(tmp_path)
    first = photo(library.source / "A.jpg", 1)
    with library.running(library.config()):
        library.run(library.preview())
        first.with_suffix(".xmp").write_text("written later")
        result = library.run(library.preview())

    assert library.placed() == {"2024/A.jpg"}
    assert result["uncovered_companions"] == 1


def test_a_photo_replaced_in_the_library_is_recognised_by_its_new_content(tmp_path: Path) -> None:
    library = Library(tmp_path)
    archive = photo(library.destination / "2024" / "archive.jpg", 1)
    photo(library.source / "first.jpg", 5)
    with library.running(library.config()):
        library.run(library.preview())
        content = _rewrite_unnoticed(archive, 2)
        (library.source / "second.jpg").write_bytes(content)
        assert statuses(library.preview())["second.jpg"] == "already_in_destination"


@pytest.mark.parametrize("plain_name_taken", [True, False])
def test_an_undated_file_is_recognised_behind_a_gap_in_the_names(
    tmp_path: Path, plain_name_taken: bool
) -> None:
    library = Library(tmp_path)
    source = photo(library.source / "A.jpg", 1, date=None)
    undated = library.destination / "_undated"
    undated.mkdir()
    if plain_name_taken:
        photo(undated / "A.jpg", 2, date=None)
    os.utime(source, (315_576_000, 315_576_000))
    copy(source, undated / "A_002.jpg")
    before = library.placed()
    with library.running(library.config()):
        library.run(library.preview())

    assert library.placed() == before


def test_a_dry_run_works_before_the_destination_exists(tmp_path: Path) -> None:
    library = Library(tmp_path)
    photo(library.source / "a.jpg", 1)
    library.destination.rmdir()
    with library.running(library.config()):
        result = library.run(library.preview(), dry_run=True)

    assert result["sorted"] == 1
    assert not library.destination.exists()


def test_a_corrected_date_does_not_reach_a_reference(tmp_path: Path) -> None:
    """A move on one drive gives the photo a second name; the first may be protected."""
    from app.services.safe_rewrite import detach

    protected = photo(tmp_path / "protected.jpg", 1)
    placed = tmp_path / "placed.jpg"
    os.link(protected, placed)
    before = protected.stat().st_mtime_ns

    detach(placed)
    os.utime(placed, (1, 1))

    assert protected.stat().st_mtime_ns == before
    assert placed.read_bytes() == protected.read_bytes()
    assert sorted(tmp_path.iterdir()) == [placed, protected]
