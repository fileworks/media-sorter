"""Preview, run and Review compare against the same, currently configured folders."""

from __future__ import annotations

from pathlib import Path

from app.core.library_profiles import LibraryProfile
from app.services.dedup_index import DedupIndex
from app.services.duplicate_service import DuplicateService
from tests.library_scenario import Library, copy, photo, statuses


def test_preview_and_run_agree_about_files_a_reference_covers(tmp_path: Path) -> None:
    library = Library(tmp_path)
    reference = tmp_path / "reference"
    known = photo(reference / "old" / "x.jpg", 1)
    copy(known, library.source / "a.jpg")
    photo(library.source / "b.jpg", 2)
    with library.running(library.config(references=[reference])):
        preview = library.preview()
        item = next(item for item in preview["items"] if item["source"].endswith("a.jpg"))
        result = library.run(preview)

    assert statuses(preview) == {"a.jpg": "already_in_destination", "b.jpg": "sort"}
    assert (item["covered_by"], item["duplicate_of"]) == ("reference", str(known))
    assert preview["impact"]["copy_count"] == 1
    assert preview["stats"]["will_skip_already_in_reference"] == 1
    assert (result["sorted"], result["already_in_reference"]) == (1, 1)
    assert library.placed() == {"2024/b.jpg"}


def test_a_removed_or_skipped_reference_covers_nothing(tmp_path: Path) -> None:
    library = Library(tmp_path)
    reference = tmp_path / "reference"
    known = photo(reference / "x.jpg", 1)
    copy(known, library.source / "a.jpg")
    with library.running(library.config(references=[reference])):
        assert library.run(library.preview())["already_in_reference"] == 1
        skipped = library.preview(excluded_roots=["reference-1"])
        assert statuses(skipped) == {"a.jpg": "sort"}
    # The index file still knows the reference; the configuration does not.
    with library.running(library.config()):
        result = library.run(library.preview())

    assert (result["sorted"], result["already_in_destination"]) == (1, 0)
    assert library.placed() == {"2024/a.jpg"}


def test_an_excluded_reference_folder_covers_nothing(tmp_path: Path) -> None:
    library = Library(tmp_path)
    reference = tmp_path / "reference"
    known = photo(reference / "private" / "x.jpg", 1)
    copy(known, library.source / "a.jpg")
    config = library.config(references=[reference])
    assert config.library_profile is not None
    config.library_profile = LibraryProfile(
        roots=[
            root.model_copy(update={"exclusions": ["private"]})
            if root.role == "reference"
            else root
            for root in config.library_profile.roots
        ]
    )
    with library.running(config):
        preview = library.preview()
        result = library.run(preview)

    assert statuses(preview) == {"a.jpg": "sort"}
    assert result["sorted"] == 1


def test_the_index_filters_every_signature_kind_by_root(tmp_path: Path) -> None:
    index = DedupIndex(tmp_path / "index.sqlite3")
    # "library-old" must not count as inside "library".
    current, removed = tmp_path / "library", tmp_path / "library-old"
    for number, root in enumerate((current, removed), start=1):
        photo(root / "x.jpg", number)
        index.refresh(root, DuplicateService(), perceptual=True, sample_video=False)

    registry = index.load_registry([current])

    assert set(registry.exact.values()) == {str(current / "x.jpg")}
    assert [signature.path for signature in registry.images] == [str(current / "x.jpg")]
