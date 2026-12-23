"""A link inside an input never opens a way into another configured folder."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from app.services.dedup_index import DedupIndex
from app.services.discovery import DiscoveryStats, TraversalRules, walk
from app.services.duplicate_service import DuplicateService
from tests.capabilities import link_directory
from tests.library_scenario import Library, photo, statuses


@pytest.mark.parametrize("skipped", [False, True])
@pytest.mark.parametrize("target", ["reference", "."])
def test_a_link_into_a_reference_is_not_followed(
    tmp_path: Path, skipped: bool, target: str
) -> None:
    """Skipping a reference leaves it out of the comparison, not unprotected."""
    library = Library(tmp_path / "library")
    outside = tmp_path / "outside"
    kept = photo(outside / "reference" / "x.jpg", 1)
    photo(library.source / "a.jpg", 2)
    link_directory(library.source / "link", outside / target)
    config = library.config(references=[outside / "reference"], copy_instead_of_move=False)
    skip = ["reference-1"] if skipped else []
    with library.running(config):
        preview = library.preview(excluded_roots=skip)
        result = library.run(preview, excluded_roots=skip)

    assert statuses(preview) == {"a.jpg": "sort"}
    assert preview["skipped_directories"] == [
        {"path": str(library.source / "link"), "reason": "configured_folder"}
    ]
    assert kept.exists()
    assert (result["outcome"], library.placed()) == ("completed", {"2024/a.jpg"})


def test_the_run_itself_protects_a_skipped_reference(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The last check before a file moves does not depend on the traversal."""
    library = Library(tmp_path / "library")
    kept = photo(tmp_path / "reference" / "x.jpg", 1)
    link_directory(library.source / "link", tmp_path / "reference")
    monkeypatch.setattr(
        "app.services.filesystem_service._leads_into", lambda *_args: False, raising=False
    )
    config = library.config(references=[tmp_path / "reference"], copy_instead_of_move=False)
    with library.running(config):
        preview = library.preview(excluded_roots=["reference-1"])
        assert statuses(preview) == {"x.jpg": "sort"}
        result = library.run(preview, excluded_roots=["reference-1"])

    assert kept.exists()
    assert (result["outcome"], library.placed()) == ("failed", set())


def test_a_link_to_an_unconfigured_folder_is_still_followed(tmp_path: Path) -> None:
    library = Library(tmp_path / "library")
    photo(tmp_path / "elsewhere" / "x.jpg", 1)
    link_directory(library.source / "link", tmp_path / "elsewhere")
    with library.running(library.config()):
        assert statuses(library.preview()) == {"x.jpg": "sort"}


def test_the_comparison_index_visits_a_linked_folder_once(tmp_path: Path) -> None:
    """A cycle is walked once, under its real name, and does not stop pruning."""
    root = tmp_path / "reference"
    real = photo(root / "z" / "x.jpg", 1)
    gone = photo(root / "z" / "gone.jpg", 2)
    link_directory(root / "a", root / "z")
    link_directory(root / "z" / "loop", root)
    index = DedupIndex(tmp_path / "index.sqlite3")

    def refresh() -> set[str]:
        stats = index.refresh(root, DuplicateService(), perceptual=False, sample_video=False)
        assert not stats.partial
        with sqlite3.connect(tmp_path / "index.sqlite3") as connection:
            return {str(row[0]) for row in connection.execute("SELECT path FROM files")}

    assert refresh() == {str(real), str(gone)}
    gone.unlink()
    assert refresh() == {str(real)}


def test_the_catalog_does_not_follow_a_linked_folder(tmp_path: Path) -> None:
    root = tmp_path / "input"
    photo(root / "x.jpg", 1)
    link_directory(root / "loop", root)
    stats = DiscoveryStats()

    found = [item.relative_path for item in walk(root, TraversalRules(), stats)]

    assert found == ["x.jpg"]
    assert (stats.excluded, stats.issues) == (1, [])
