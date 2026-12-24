"""File names of "Compare only" folders stay on this computer, and nothing is written there."""

from __future__ import annotations

from pathlib import Path

import pytest

from app.core.exceptions import LibraryProfileError
from app.core.library_validation import validate_configured_library
from app.services.dedup_index import DEFAULT_INDEX_FILENAME, DedupIndex, reference_index_path
from app.services.duplicate_service import DuplicateService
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
    assert b"medical-history" in _names_in(reference_index_path())


def test_an_index_elsewhere_keeps_the_files_of_another_destination(tmp_path: Path) -> None:
    index = DedupIndex(tmp_path / "state" / "index.sqlite3")
    photo(tmp_path / "first" / "a.jpg", 1)
    index.refresh(tmp_path / "first", DuplicateService(), perceptual=False, sample_video=False)
    index.forget_outside(tmp_path / "second")
    assert len(index.load_registry().exact) == 1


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

    config = library.config(references=[reference], dedup_index_path=str(tmp_path / "i.sqlite3"))
    assert validate_configured_library(config).references
