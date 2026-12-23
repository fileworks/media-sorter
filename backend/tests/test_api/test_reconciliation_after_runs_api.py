"""Reconciliation agrees with what a real, reviewed run left in the library."""

from __future__ import annotations

from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from app.core.config import Config
from app.core.library_profiles import LibraryProfile
from app.services.destination_reconciliation import DestinationReconciliationService
from tests.library_scenario import Library, copy, photo, similar


def _compare(library: Library) -> dict[str, dict[str, Any]]:
    response = library.client.post("/api/reconciliation/compare", json={})
    assert response.status_code == 200, response.text
    report = response.json()
    assert (report["input_coverage"], report["destination_coverage"]) == ("full", "full")
    return {
        library.name(item["input_path"] or item["destination_path"]): item
        for item in report["findings"]
    }


def _classes(found: dict[str, dict[str, Any]]) -> dict[str, str]:
    return {name: item["classification"] for name, item in found.items()}


def test_everything_a_run_placed_is_matched_for_every_input(tmp_path: Path) -> None:
    library = Library(tmp_path)
    second = tmp_path / "second"
    original = photo(library.source / "a.jpg", 1)
    original.with_suffix(".xmp").write_text("edits")
    copy(original, library.source / "copy.jpg")
    look_alike = similar(original, library.source / "look.jpg")
    look_alike.with_suffix(".xmp").write_text("other edits")
    photo(second / "a.jpg", 2)
    copy(original, second / "again.jpg")
    decision = {"keep": str(original), "demote": [str(look_alike)]}
    with library.running(library.config(inputs=[second])):
        result = library.run(library.preview(), reviewed_sets=[decision])
        assert result["outcome"] == "completed"
        assert "2024/a_001.jpg" in library.placed()
        assert sum(name.startswith("_copies/") for name in library.placed()) == 4
        found = _compare(library)

    assert _classes(found) == dict.fromkeys(
        ("source/a.jpg", "source/copy.jpg", "source/look.jpg", "second/a.jpg", "second/again.jpg"),
        "matched",
    )


def test_an_input_that_was_never_sorted_is_missing_even_if_it_is_not_the_first(
    tmp_path: Path,
) -> None:
    library = Library(tmp_path)
    photo(library.source / "a.jpg", 1)
    with library.running(library.config()):
        library.run(library.preview())
    photo(tmp_path / "second" / "b.jpg", 2)
    with library.running(library.config(inputs=[tmp_path / "second"])):
        found = _compare(library)

    assert _classes(found) == {"source/a.jpg": "matched", "second/b.jpg": "missing"}


@pytest.mark.parametrize("place", ["_copies/2024/a — from elsewhere.jpg", "_undated/a.jpg"])
def test_a_special_folder_alone_does_not_make_a_file_matched(tmp_path: Path, place: str) -> None:
    library = Library(tmp_path)
    copy(photo(library.source / "a.jpg", 1), library.destination / place)
    with library.running(library.config()):
        found = _compare(library)

    assert _classes(found) == {"source/a.jpg": "misplaced"}


def test_a_different_sidecar_is_not_matched_and_never_overwritten(tmp_path: Path) -> None:
    """The same number of files is not the same unit."""
    library = Library(tmp_path)
    original = photo(library.source / "a.jpg", 1)
    original.with_suffix(".xmp").write_text("new edits")
    copy(original, library.destination / "2024" / "a.jpg")
    held = library.destination / "2024" / "a.xmp"
    held.write_text("old edits")
    with library.running(library.config()):
        finding = _compare(library)["source/a.jpg"]
        assert (finding["classification"], finding["actionable"]) == ("misplaced", False)
        held.unlink()
        # Now it is merely missing, and only it is planned.
        report = library.client.post("/api/reconciliation/compare", json={}).json()
        chosen = report["findings"][0]
        assert chosen["actionable"] is True
        held.write_text("appeared after the comparison")
        planned = library.client.post(
            "/api/reconciliation/plan",
            json={"report_id": report["report_id"], "finding_ids": [chosen["finding_id"]]},
        )

    assert planned.status_code == 409
    assert "a different a.xmp" in planned.json()["detail"]
    assert held.read_text() == "appeared after the comparison"


def test_a_missing_unit_takes_a_free_name_as_a_whole(tmp_path: Path) -> None:
    source, destination = tmp_path / "source", tmp_path / "destination"
    original = photo(source / "a.jpg", 1)
    original.with_suffix(".xmp").write_text("edits")
    photo(destination / "2024" / "a.jpg", 2)
    config = Config(
        source_directory=str(source), target_directory=str(destination), sort_criteria=["year"]
    )
    service = DestinationReconciliationService()
    report = service.compare(source, destination, config)
    finding = next(item for item in report.findings if item.classification == "missing")

    manifest = service.plan(report, (finding.finding_id,), config=config)

    assert {Path(action.destination_path).name for action in manifest.actions} == {
        "a_001.jpg",
        "a_001.xmp",
    }


def test_one_disconnected_input_does_not_hide_the_others(tmp_path: Path) -> None:
    source, destination = tmp_path / "source", tmp_path / "destination"
    destination.mkdir()
    photo(source / "a.jpg", 1)
    config = Config(source_directory=str(source), target_directory=str(destination))

    report = DestinationReconciliationService().compare(
        [tmp_path / "gone", source], destination, config
    )

    assert report.counts()["missing"] == 1
    assert report.input_coverage == "partial"
    assert "unknown, never missing" in report.issues[0]


def _with_exclusion(config: Config, folder: str) -> Config:
    assert config.library_profile is not None
    config.library_profile = LibraryProfile(
        roots=[
            root.model_copy(update={"exclusions": [folder]}) if root.root_id == "input-2" else root
            for root in config.library_profile.roots
        ]
    )
    return config


def test_media_an_ordinary_run_leaves_out_is_never_offered(tmp_path: Path) -> None:
    library = Library(tmp_path)
    second = tmp_path / "second"
    photo(second / "b.jpg", 1)
    for seed, folder in enumerate(("private/deep", ".hidden", "$RECYCLE.BIN", "skipme"), start=2):
        photo(second / folder / "x.jpg", seed)
    config = _with_exclusion(
        library.config(inputs=[second], exclude_patterns=["skipme"]), "private"
    )
    with (
        patch("app.utils.path_utils.is_volume_root", lambda path: path == second),
        library.running(config),
    ):
        assert len(library.preview()["items"]) == 1
        found = _compare(library)

    assert _classes(found) == {"second/b.jpg": "missing"}


def test_an_exclusion_added_after_the_comparison_blocks_the_plan(tmp_path: Path) -> None:
    library = Library(tmp_path)
    second = tmp_path / "second"
    photo(second / "private" / "x.jpg", 1)
    config = library.config(inputs=[second])
    service = DestinationReconciliationService()
    report = service.compare([library.source, second], library.destination, config)
    chosen = report.findings[0]
    changed = _with_exclusion(library.config(inputs=[second]), "private")

    with pytest.raises(ValueError, match="configuration changed"):
        service.plan(report, (chosen.finding_id,), config=changed)
    # A posted report may claim any fingerprint; the path itself is checked too.
    forged = report.model_copy(
        update={"config_fingerprint": service.compare([], second, changed).config_fingerprint}
    )
    with pytest.raises(ValueError, match="left out"):
        service.plan(forged, (chosen.finding_id,), config=changed)
