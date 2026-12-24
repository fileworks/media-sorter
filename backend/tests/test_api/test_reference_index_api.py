"""File names of "Compare only" folders stay on this computer, and nothing is written there."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from app.core.exceptions import LibraryProfileError
from app.core.library_validation import validate_configured_library
from app.core.run_scope import apply_run_scope
from app.services.dedup_index import DEFAULT_INDEX_FILENAME, DedupIndex, reference_index_path
from app.services.duplicate_service import DuplicateService
from tests.capabilities import link_directory
from tests.library_scenario import Library, copy, photo, statuses


def _names_in(index: Path) -> bytes:
    return b"".join(path.read_bytes() for path in index.parent.glob(f"{index.name}*"))


def test_a_shared_destination_does_not_name_files_of_other_folders(tmp_path: Path) -> None:
    library = Library(tmp_path)
    reference = tmp_path / "old-library"
    photo(library.source / "new.jpg", 1)
    known = photo(library.source / "known.jpg", 9)
    copy(known, reference / "medical-history.jpg")
    index = library.destination / DEFAULT_INDEX_FILENAME
    # An index an earlier version filled with the reference as well.
    DedupIndex(index).refresh(reference, DuplicateService(), perceptual=False, sample_video=False)
    assert b"medical-history" in _names_in(index)

    with library.running(library.config(references=[reference])):
        preview = library.preview()
        assert statuses(preview) == {"new.jpg": "sort", "known.jpg": "already_in_destination"}
        assert {item["covered_by"] for item in preview["items"]} == {None, "reference"}
        library.run(preview)
        assert statuses(library.preview()) == {
            "new.jpg": "already_in_destination",
            "known.jpg": "already_in_destination",
        }

    assert b"medical-history" not in _names_in(index)
    assert b"medical-history" in _names_in(reference_index_path(reference))


@pytest.mark.parametrize("change", ["no duplicate check", "index elsewhere"])
def test_an_old_index_is_cleaned_whatever_the_run_uses(tmp_path: Path, change: str) -> None:
    library = Library(tmp_path)
    photo(library.source / "new.jpg", 1)
    photo(tmp_path / "old-library" / "medical-history.jpg", 2)
    index = library.destination / DEFAULT_INDEX_FILENAME
    DedupIndex(index).refresh(
        tmp_path / "old-library", DuplicateService(), perceptual=False, sample_video=False
    )
    settings = (
        {"remove_duplicates": False}
        if change == "no duplicate check"
        else {"dedup_index_path": str(tmp_path / "elsewhere" / "index.sqlite3")}
    )
    with library.running(library.config(**settings)):
        preview = library.preview()
        assert b"medical-history" in _names_in(index)
        library.run(preview)
    assert b"medical-history" not in _names_in(index)


def test_another_library_with_a_similar_name_covers_nothing(tmp_path: Path) -> None:
    for name, expected in (("straße", "already_in_destination"), ("strasse", "sort")):
        library = Library(tmp_path / name)
        original = photo(library.source / "a.jpg", 1)
        reference = tmp_path / "references" / name
        reference.mkdir(parents=True)
        if name == "straße":
            copy(original, reference / "known.jpg")
        with library.running(library.config(references=[reference])):
            assert statuses(library.preview()) == {"a.jpg": expected}
            library.run(library.preview())


@pytest.mark.parametrize("target", ["reference", "folder around it"])
@pytest.mark.parametrize("excluded", [False, True])
@pytest.mark.parametrize("elsewhere", [False, True])
def test_a_link_to_a_reference_is_not_read_as_the_destination(
    tmp_path: Path, target: str, excluded: bool, elsewhere: bool
) -> None:
    library = Library(tmp_path)
    reference = tmp_path / "archive" / "old-library"
    copy(photo(library.source / "known.jpg", 9), reference / "medical-history.jpg")
    link_directory(
        library.destination / "mount", reference if target == "reference" else reference.parent
    )
    index = library.destination / ("own.sqlite3" if elsewhere else DEFAULT_INDEX_FILENAME)
    DedupIndex(index).refresh(
        library.destination, DuplicateService(), perceptual=False, sample_video=False
    )
    assert b"medical-history" in _names_in(index)
    settings: dict[str, Any] = {"dedup_index_path": str(index)} if elsewhere else {}
    skipped = ["reference-1"] if excluded else []
    with library.running(library.config(references=[reference], **settings)):
        preview = library.preview(skipped)
        assert [item["covered_by"] for item in preview["items"]] == [
            None if excluded else "reference"
        ]
        library.run(preview, excluded_roots=skipped)
    assert b"medical-history" not in _names_in(index)


def test_a_chosen_index_in_the_destination_loses_old_names_too(tmp_path: Path) -> None:
    library = Library(tmp_path)
    photo(library.source / "new.jpg", 1)
    photo(tmp_path / "old-library" / "medical-history.jpg", 2)
    index = library.destination / "own.sqlite3"
    DedupIndex(index).refresh(
        tmp_path / "old-library", DuplicateService(), perceptual=False, sample_video=False
    )
    with library.running(library.config(dedup_index_path=str(index))):
        library.run(library.preview())
    assert b"medical-history" not in _names_in(index)


@pytest.mark.parametrize("inside", ["destination", "reference"])
def test_a_skipped_reference_is_still_kept_apart_from_the_destination(
    tmp_path: Path, inside: str
) -> None:
    library = Library(tmp_path)
    if inside == "destination":
        reference = tmp_path / "old-library"
        library.destination = reference / "new"
        library.destination.mkdir(parents=True)
    else:
        reference = library.destination / "old-library"
        reference.mkdir()
    config = library.config(references=[reference])
    with pytest.raises(LibraryProfileError, match="must be separate"):
        apply_run_scope(config, ["reference-1"])


@pytest.mark.parametrize("folder", ["", "inside"])
def test_the_index_may_not_lie_in_a_reference(tmp_path: Path, folder: str) -> None:
    library = Library(tmp_path)
    reference = tmp_path / "old-library"
    photo(reference / "a.jpg", 1)
    location = reference / folder / "index.sqlite3"
    config = library.config(references=[reference], dedup_index_path=str(location))
    with pytest.raises(LibraryProfileError, match="duplicate index"):
        validate_configured_library(config)
    assert [path.name for path in reference.iterdir()] == ["a.jpg"]

    # Leaving the folder out of one run does not open it for writing.
    for excluded in ([], ["reference-1"]):
        with pytest.raises(LibraryProfileError, match="duplicate index"):
            apply_run_scope(config, excluded)

    config = library.config(references=[reference], dedup_index_path=str(tmp_path / "i.sqlite3"))
    assert validate_configured_library(config).references
