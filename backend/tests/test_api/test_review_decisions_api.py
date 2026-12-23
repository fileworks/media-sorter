"""Every reviewed duplicate decision is either carried out exactly or refused."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from tests.library_scenario import Library, copy, photo, similar, statuses


def _decide(keep: Path, *demote: Path, keep_all: bool = False) -> dict[str, Any]:
    return {"keep": str(keep), "demote": [str(path) for path in demote], "keep_all": keep_all}


def _placements(library: Library, preview: dict[str, Any], *sets: dict[str, Any]) -> dict[str, str]:
    response = library.client.post(
        "/api/sorting/placements",
        json={"plan_id": preview["plan_id"], "reviewed_sets": list(sets)},
    )
    assert response.status_code == 200, response.text
    return {
        Path(entry["source"]).name: Path(entry["destination"])
        .relative_to(library.destination)
        .as_posix()
        for entry in response.json()["placements"]
    }


def _refusal(library: Library, preview: dict[str, Any], *sets: dict[str, Any]) -> dict[str, Any]:
    response = library.client.post(
        "/api/sorting/start",
        json={"plan_id": preview["plan_id"], "reviewed_sets": list(sets)},
    )
    assert response.status_code == 409, response.text
    details: dict[str, Any] = response.json()["details"]
    return details


def test_a_demoted_look_alike_is_set_aside_as_reviewed(tmp_path: Path) -> None:
    """The run used to sort it normally and then block its own plan."""
    library = Library(tmp_path)
    best = photo(library.source / "a.jpg", 1)
    lesser = similar(best, library.source / "b.jpg")
    with library.running(library.config(duplicate_perceptual_enabled=True)):
        preview = library.preview()
        decision = _decide(best, lesser)
        placements = _placements(library, preview, decision)
        result = library.run(preview, reviewed_sets=[decision])

    assert placements == {"a.jpg": "2024/a.jpg", "b.jpg": "_copies/2024/a — from source.jpg"}
    assert library.placed() == set(placements.values())
    assert (result["outcome"], result["sorted"], result["duplicates"]) == ("completed", 1, 1)


def test_keeping_the_lower_ranked_look_alike_is_honoured(tmp_path: Path) -> None:
    library = Library(tmp_path)
    best = photo(library.source / "a.jpg", 1)
    lesser = similar(best, library.source / "b.jpg")
    with library.running(library.config(duplicate_perceptual_enabled=True)):
        preview = library.preview()
        result = library.run(preview, reviewed_sets=[_decide(lesser, best)])

    assert library.placed() == {"2024/b.jpg", "_copies/2024/b — from source.jpg"}
    assert result["outcome"] == "completed"


def test_a_second_run_accepts_decisions_about_files_already_sorted(tmp_path: Path) -> None:
    library = Library(tmp_path)
    first = photo(library.source / "a.jpg", 1)
    twin = copy(first, library.source / "b.jpg")
    with library.running(library.config()):
        library.run(library.preview())
        before = library.placed()
        photo(library.source / "new.jpg", 2)
        again = library.preview()
        assert statuses(again) == {
            "a.jpg": "already_in_destination",
            "b.jpg": "already_in_destination",
            "new.jpg": "sort",
        }
        for decision in (
            _decide(first, twin),
            _decide(twin, first),
            _decide(first, twin, keep_all=True),
        ):
            assert _placements(library, again, decision) == {"new.jpg": "2024/new.jpg"}
        result = library.run(again, reviewed_sets=[_decide(twin, first)])

    assert library.placed() == before | {"2024/new.jpg"}
    assert (result["outcome"], result["sorted"]) == ("completed", 1)


def test_a_new_look_alike_can_follow_a_file_already_in_the_library(tmp_path: Path) -> None:
    library = Library(tmp_path)
    kept = photo(library.source / "a.jpg", 1)
    with library.running(library.config(duplicate_perceptual_enabled=True)):
        library.run(library.preview())
        extra = similar(kept, library.source / "b.jpg")
        preview = library.preview()
        assert statuses(preview) == {"a.jpg": "already_in_destination", "b.jpg": "sort"}
        result = library.run(preview, reviewed_sets=[_decide(kept, extra)])

    assert library.placed() == {"2024/a.jpg", "_copies/2024/a — from source.jpg"}
    assert result["outcome"] == "completed"


class TestDeduplicateOnly:
    def _library(self, tmp_path: Path) -> tuple[Library, Path, Path]:
        library = Library(tmp_path)
        kept = photo(library.source / "a.jpg", 1)
        return library, kept, copy(kept, library.source / "b.jpg")

    def test_accepting_the_planned_keeper_leaves_it_in_place(self, tmp_path: Path) -> None:
        library, kept, twin = self._library(tmp_path)
        with library.running(library.config(run_mode="deduplicate_only")):
            preview = library.preview()
            assert statuses(preview) == {"a.jpg": "keep_in_place", "b.jpg": "duplicate"}
            result = library.run(preview, reviewed_sets=[_decide(kept, twin)])

        assert library.placed() == {"_copies/2024/a — from source.jpg"}
        assert (result["outcome"], result["kept_in_place"]) == ("completed", 1)

    def test_promoting_the_copy_is_refused_because_the_keeper_would_have_to_move(
        self, tmp_path: Path
    ) -> None:
        library, kept, twin = self._library(tmp_path)
        with library.running(library.config(run_mode="deduplicate_only")):
            details = _refusal(library, library.preview(), _decide(twin, kept))

        assert details["reason"] == "unsupported_no_action_decision"
        assert details["source_path"] == str(kept)
        assert library.placed() == set()

    def test_not_duplicates_leaves_both_files_where_they_are(self, tmp_path: Path) -> None:
        library, kept, twin = self._library(tmp_path)
        with library.running(library.config(run_mode="deduplicate_only")):
            preview = library.preview()
            decision = _decide(kept, twin, keep_all=True)
            assert _placements(library, preview, decision) == {}
            result = library.run(preview, reviewed_sets=[decision])

        assert library.placed() == set()
        assert (result["outcome"], result["kept_in_place"]) == ("completed", 2)


class TestRefusedDecisions:
    @pytest.fixture
    def files(self, tmp_path: Path) -> tuple[Library, Path, Path, Path]:
        library = Library(tmp_path)
        first = photo(library.source / "a.jpg", 1)
        twin = copy(first, library.source / "b.jpg")
        return library, first, twin, similar(first, library.source / "c.jpg")

    def test_a_kept_copy_needs_an_answer_for_the_file_it_copies(
        self, files: tuple[Library, Path, Path, Path]
    ) -> None:
        library, first, twin, other = files
        with library.running(library.config()):
            details = _refusal(library, library.preview(), _decide(twin, other))
        assert details["reason"] == "incomplete_review_decision"
        assert details["missing_path"] == str(first)

    def test_a_keeper_outside_the_preview_is_refused(
        self, files: tuple[Library, Path, Path, Path]
    ) -> None:
        library, first, twin, _other = files
        with library.running(library.config()):
            details = _refusal(
                library, library.preview(), _decide(library.source / "gone.jpg", first, twin)
            )
        assert details["reason"] == "unplanned_review_decision"

    @pytest.mark.parametrize("reverse", [False, True])
    def test_overlapping_sets_must_agree(
        self, files: tuple[Library, Path, Path, Path], reverse: bool
    ) -> None:
        library, first, twin, other = files
        decisions = [_decide(first, twin), _decide(other, first, twin)]
        if reverse:
            decisions.reverse()
        with library.running(library.config()):
            details = _refusal(library, library.preview(), *decisions)
        assert details["reason"] == "contradictory_review_decisions"
        assert library.placed() == set()

    def test_overlapping_sets_that_agree_are_applied_once(
        self, files: tuple[Library, Path, Path, Path]
    ) -> None:
        library, first, twin, other = files
        with library.running(library.config()):
            preview = library.preview()
            result = library.run(
                preview,
                reviewed_sets=[_decide(first, twin), _decide(first, twin, other)],
            )
        assert result["outcome"] == "completed"
        assert library.placed() == {
            "2024/a.jpg",
            "_copies/2024/a — from source.jpg",
            "_copies/2024/a — from source_001.jpg",
        }
