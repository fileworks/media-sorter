"""Every reviewed duplicate decision is either carried out exactly or refused."""

from __future__ import annotations

import asyncio
import os
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest

from app.api.routes import sorting
from app.core import sort_plan
from app.services import companion_coverage, duplicate_service
from app.services.companion_coverage import known_placement
from app.services.duplicate_service import DuplicateService, destination_keeper_still_holds
from app.services.verified_transfer import execute_transfer, stream_sha256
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


def test_a_copy_of_a_demoted_photo_is_no_exact_copy_of_the_kept_look_alike(tmp_path: Path) -> None:
    """Both full pictures lie in ``_copies``, so nobody may take one for the other file."""
    library = Library(tmp_path)
    full = photo(library.source / "a.jpg", 1)
    twin = copy(full, library.source / "b.jpg")
    small = similar(full, library.source / "c.jpg")
    with library.running(library.config(duplicate_perceptual_enabled=True)):
        decision = _decide(small, full, twin)
        records = library.records(library.run(library.preview(), reviewed_sets=[decision]))
        again = library.records(library.run(library.preview(), reviewed_sets=[decision]))

    first, second = records["source/a.jpg"], records["source/b.jpg"]
    assert first["duplicate_of"] == second["duplicate_of"] == str(small)
    assert "exact" not in {first["duplicate_type"], second["duplicate_type"]}
    assert second["duplicate_similarity"] is None
    for name in ("source/a.jpg", "source/b.jpg"):
        record = again[name]
        assert record["status"] == "already_in_destination"
        assert Path(record["duplicate_of"]).read_bytes() == full.read_bytes()
        assert (record["duplicate_type"], record["duplicate_similarity"]) == ("exact", None)


@pytest.mark.parametrize("gone", [True, False])
def test_a_kept_photo_that_changed_is_not_named_as_the_same_picture(
    tmp_path: Path, gone: bool
) -> None:
    library = Library(tmp_path)
    kept = photo(library.source / "a.jpg", 1)
    twin = copy(kept, library.source / "b.jpg")
    with library.running(library.config()):
        preview = library.preview()
        if gone:
            kept.unlink()
        else:
            photo(kept, 2)
        record = library.records(library.run(preview))["source/b.jpg"]
    assert record["status"] == "blocked"
    assert twin.exists()
    assert (record["duplicate_type"], record["duplicate_similarity"]) == (None, None)
    assert record["duplicate_of"] is None


def test_a_copy_that_changes_during_its_transfer_is_not_named_as_the_same_picture(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    library = Library(tmp_path)
    twin = copy(photo(library.source / "a.jpg", 1), library.source / "b.jpg")
    real = execute_transfer

    def changing(action: Any, *args: Any, **kwargs: Any) -> Any:
        if Path(action.source.observed_path) == twin:
            photo(twin, 2)
        return real(action, *args, **kwargs)

    monkeypatch.setattr("app.services.operation_execution.execute_transfer", changing)
    with library.running(library.config()):
        records = library.records(library.run(library.preview()))
    record = records["source/b.jpg"]
    assert (records["source/a.jpg"]["status"], record["status"]) == ("success", "blocked")
    assert twin.exists()
    assert (record["duplicate_type"], record["duplicate_similarity"]) == (None, None)
    assert record["duplicate_of"] is None


def _replace_while_compared(
    monkeypatch: pytest.MonkeyPatch, source: Path, replacement: bytes
) -> None:
    """Another program rewrites ``source`` right after its content was read."""
    real = DuplicateService.compute_hash

    def replaced(path: Path, **kwargs: Any) -> str:
        digest = real(path, **kwargs)
        if path == source:
            path.write_bytes(replacement)
        return digest

    monkeypatch.setattr(DuplicateService, "compute_hash", staticmethod(replaced))


@pytest.mark.parametrize("case", ["replaced", "restored", "added"])
def test_a_photo_that_changes_while_it_is_compared_is_not_called_already_there(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    library = Library(tmp_path)
    known = photo(library.destination / "b.jpg", 1)
    new = photo(tmp_path / "new.jpg", 2).read_bytes()
    source = library.source / "a.jpg"
    if case != "added":
        source.write_bytes(known.read_bytes() if case == "replaced" else new)
    photo(library.source / "other.jpg", 3)
    with library.running(library.config()):
        preview = library.preview()
        copy(known, source)
        _replace_while_compared(monkeypatch, source, new)
        records = library.records(library.run(preview))
    record = records["source/a.jpg"]
    assert record["status"] == "blocked"
    assert (record["duplicate_type"], record["duplicate_of"]) == (None, None)
    assert source.read_bytes() == new
    assert records["source/other.jpg"]["status"] == "success"


@pytest.mark.parametrize("replaced", ["left", "right"])
def test_files_that_change_while_they_are_compared_are_not_the_same(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, replaced: str
) -> None:
    """Every other claim that a file is already there rests on these comparisons."""
    left = photo(tmp_path / "left.jpg", 1)
    right = copy(left, tmp_path / "right.jpg")
    original = copy(left, tmp_path / "original.jpg")
    new = photo(tmp_path / "new.jpg", 2).read_bytes()
    digest = stream_sha256(left)[0]
    assert companion_coverage.same_content(left, right)
    assert known_placement(left, right) == right
    assert destination_keeper_still_holds(right, digest)

    def rewriting(path: Path, *args: Any, **kwargs: Any) -> tuple[str, int]:
        measured = stream_sha256(path, *args, **kwargs)
        if path.stem == replaced:
            path.write_bytes(new)
        return measured

    for module in (companion_coverage, duplicate_service):
        monkeypatch.setattr(module, "stream_sha256", rewriting)
    for compare in (companion_coverage.same_content, known_placement):
        copy(original, left)
        copy(original, right)
        assert not compare(left, right)
    copy(original, right)
    assert destination_keeper_still_holds(right, digest) is (replaced == "left")


def test_preview_and_dry_run_do_not_call_a_replaced_photo_identical(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    library = Library(tmp_path)
    known = photo(library.destination / "b.jpg", 1)
    source = copy(known, library.source / "a.jpg")
    _replace_while_compared(monkeypatch, source, photo(tmp_path / "new.jpg", 2).read_bytes())
    with library.running(library.config()):
        assert statuses(library.preview()) == {"a.jpg": "sort"}
        copy(known, source)
        assert library.dry_run()["already_in_destination"] == 0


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


def test_copies_are_compared_without_stopping_the_server(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Reading large videos on the event loop froze every other request."""
    compared: list[bool] = []

    def observed(source: Path, planned: Path, companions: Sequence[Path] = ()) -> Path | None:
        try:
            asyncio.get_running_loop()
            compared.append(True)
        except RuntimeError:
            compared.append(False)
        return known_placement(source, planned, companions)

    monkeypatch.setattr(sorting, "known_placement", observed)
    library = Library(tmp_path)
    best = photo(library.source / "a.jpg", 1)
    lesser = similar(best, library.source / "b.jpg")
    with library.running(library.config(duplicate_perceptual_enabled=True)):
        library.run(library.preview(), reviewed_sets=[_decide(best, lesser)])

    assert compared == [False]


def test_review_reads_the_copies_of_an_earlier_run_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every decision asks for the placements again, and the client waits 30 seconds."""
    library = Library(tmp_path)
    best = photo(library.source / "a.jpg", 1)
    lesser = similar(best, library.source / "b.jpg")
    # Keeping the copy the plan would set aside is a decision of its own on each run.
    decision = _decide(lesser, best)
    with library.running(library.config(duplicate_perceptual_enabled=True)):
        library.run(library.preview(), reviewed_sets=[decision])
        preview = library.preview()
        read: list[str] = []

        def counted(path: Path) -> tuple[str, int]:
            read.append(path.name)
            return stream_sha256(path)

        monkeypatch.setattr(companion_coverage, "stream_sha256", counted)
        # As if nobody had written to the library for a few seconds.
        monkeypatch.setattr(companion_coverage, "is_settled", lambda _changed: True)
        first = _placements(library, preview, decision)
        once = len(read)
        assert _placements(library, preview, decision) == first

    assert once > 0
    assert len(read) == once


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


@pytest.mark.parametrize("move", [False, True])
@pytest.mark.parametrize("keep_all", [False, True])
def test_companions_of_equally_named_units_stay_with_their_own_photo(
    tmp_path: Path, move: bool, keep_all: bool
) -> None:
    """Two cameras number alike, so both inputs hold DCIM/IMG_001 with its own edits."""
    library = Library(tmp_path)
    second = tmp_path / "second"
    first = photo(library.source / "DCIM" / "IMG_001.jpg", 1)
    twin = copy(first, second / "DCIM" / "IMG_001.jpg")
    first.with_suffix(".xmp").write_text("edits one")
    twin.with_suffix(".xmp").write_text("edits two")
    with library.running(library.config(inputs=[second], copy_instead_of_move=not move)):
        preview = library.preview()
        planned = next(item for item in preview["items"] if item["status"] == "duplicate")
        other = Path(planned["duplicate_of"])
        decision = _decide(Path(planned["source"]), other, keep_all=keep_all)
        result = library.run(preview, reviewed_sets=[decision])

    assert (result["outcome"], result["incomplete_units"]) == ("completed", 0)
    texts = {
        name: (library.destination / name).read_text()
        for name in library.placed()
        if name.endswith(".xmp")
    }
    promoted = "edits two" if Path(planned["source"]) == twin else "edits one"
    demoted = ({"edits one", "edits two"} - {promoted}).pop()
    assert len(library.placed()) == 4
    assert sorted(texts.values()) == ["edits one", "edits two"]
    if not keep_all:
        assert texts["2024/IMG_001.xmp"] == promoted
        assert next(t for n, t in texts.items() if n.startswith("_copies/")) == demoted


@pytest.mark.parametrize("old_plan", [False, True])
def test_a_video_does_not_take_the_sidecar_of_a_photo_with_its_name(
    tmp_path: Path, old_plan: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """IMG_001.mp4 is a clip of its own, not the moving half of IMG_001.jpg."""
    library = Library(tmp_path)
    image = photo(library.source / "DCIM" / "IMG_001.jpg", 1)
    image.with_suffix(".xmp").write_text("edits of the photo")
    clip = image.with_suffix(".mp4")
    clip.write_bytes(b"clip" * 100)
    copy(clip, library.source / "Other" / "video.mp4")
    if old_plan:
        frozen = sort_plan.FrozenSortAction
        monkeypatch.setattr(
            sort_plan,
            "FrozenSortAction",
            lambda **fields: frozen(**{**fields, "unit_primary_path": None}),
        )
    with library.running(library.config(copy_instead_of_move=False)):
        preview = library.preview()
        monkeypatch.undo()
        planned = next(item for item in preview["items"] if item["status"] == "duplicate")
        result = library.run(
            preview,
            reviewed_sets=[_decide(Path(planned["source"]), Path(planned["duplicate_of"]))],
        )

    assert (result["outcome"], result["incomplete_units"]) == ("completed", 0)
    (sidecar,) = library.destination.rglob("*.xmp")
    assert sidecar.with_suffix(".jpg").is_file()


def test_not_duplicates_withdraws_only_its_own_unit(tmp_path: Path) -> None:
    library = Library(tmp_path)
    second = tmp_path / "second"
    first = photo(library.source / "DCIM" / "IMG_001.jpg", 1)
    twin = copy(first, second / "DCIM" / "IMG_001.jpg")
    for path in (first, twin):
        path.with_suffix(".xmp").write_text(str(path))
    # The same unit name again in a third input, planned as somebody else's copy.
    third = tmp_path / "third"
    other = photo(library.source / "other.jpg", 2)
    unrelated = copy(other, third / "DCIM" / "IMG_001.jpg")
    unrelated.with_suffix(".xmp").write_text("unrelated")
    config = library.config(inputs=[second, third], run_mode="deduplicate_only")
    with library.running(config):
        preview = library.preview()
        planned = next(
            item
            for item in preview["items"]
            if item["status"] == "duplicate" and item["source"] != str(unrelated)
        )
        decision = _decide(Path(planned["duplicate_of"]), Path(planned["source"]), keep_all=True)
        result = library.run(preview, reviewed_sets=[decision])

    assert result["outcome"] == "completed"
    assert len(library.placed()) == 2
    assert {p.read_text() for p in library.destination.rglob("*.xmp")} == {"unrelated"}


@pytest.mark.parametrize("endpoint", ["impact", "placements", "start"])
def test_a_library_file_cannot_be_demoted_by_a_new_one(tmp_path: Path, endpoint: str) -> None:
    """The other keeper direction of the test above: known, but not possible."""
    library = Library(tmp_path)
    settled = photo(library.source / "a.jpg", 1)
    with library.running(library.config(duplicate_perceptual_enabled=True)):
        library.run(library.preview())
        newer = similar(settled, library.source / "b.jpg")
        preview = library.preview()
        response = library.client.post(
            f"/api/sorting/{endpoint}",
            json={"plan_id": preview["plan_id"], "reviewed_sets": [_decide(newer, settled)]},
        )
        # "Not duplicates" stays available and needs no change to the library.
        apart = _decide(newer, settled, keep_all=True)
        assert _placements(library, preview, apart) == {"b.jpg": "2024/b.jpg"}

    assert response.status_code == 409, response.text
    details = response.json()["details"]
    assert details["reason"] == "unsupported_no_action_decision"
    assert (details["source_path"], details["no_action_reason"]) == (
        str(settled),
        "already_in_destination",
    )


class TestDeduplicateOnly:
    def test_a_file_with_an_unbelievable_date_stays_as_previewed(self, tmp_path: Path) -> None:
        """Preview kept it in place while the run tried to set it aside."""
        library = Library(tmp_path)
        original = photo(library.source / "a.jpg", 1, date="1980:01:01 12:00:00")
        os.utime(original, (315576000, 315576000))
        with library.running(library.config(run_mode="deduplicate_only")):
            preview = library.preview()
            assert statuses(preview) == {"a.jpg": "keep_in_place"}
            result = library.run(preview)

        assert (result["outcome"], result["kept_in_place"]) == ("completed", 1)
        assert library.placed() == set()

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
