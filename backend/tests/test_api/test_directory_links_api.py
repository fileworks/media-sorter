"""Links between folders, as symlinks or Windows junctions."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from app.services.dedup_index import DedupIndex
from app.services.discovery import DiscoveryStats, TraversalRules, walk
from app.services.duplicate_service import DuplicateService
from tests.capabilities import link_directory
from tests.library_scenario import photo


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
