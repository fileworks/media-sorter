"""A reviewed transfer that does not happen is reported, never forgotten."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from app.services.sorting_support import SortingSupportMixin
from tests.library_scenario import Library, copy, photo


def test_a_file_that_vanished_after_preview_is_reported(tmp_path: Path) -> None:
    library = Library(tmp_path)
    photo(library.source / "a.jpg", 1)
    gone = photo(library.source / "b.jpg", 2)
    with library.running(library.config()):
        preview = library.preview()
        gone.unlink()
        result = library.run(preview)
        record = library.records(result)["source/b.jpg"]

    assert (record["status"], record["dest_path"]) == ("failed", None)
    assert "no longer where preview found it" in record["error_message"]
    assert (result["outcome"], result["sorted"], result["failed"]) == ("partial", 1, 1)
    assert (result["total"], result["remaining"], result["not_processed"]) == (2, 0, 1)
    assert library.placed() == {"2024/a.jpg"}


def test_a_vanished_companion_makes_the_unit_incomplete(tmp_path: Path) -> None:
    library = Library(tmp_path)
    sidecar = photo(library.source / "a.jpg", 1).with_suffix(".xmp")
    sidecar.write_text("edits")
    with library.running(library.config()):
        preview = library.preview()
        sidecar.unlink()
        result = library.run(preview)
        record = library.records(result)["source/a.xmp"]

    assert record["status"] == "incomplete_unit"
    assert (result["outcome"], result["failed"], result["incomplete_units"]) == ("partial", 0, 1)


def test_deliberate_skips_and_failures_are_not_reported_twice(tmp_path: Path) -> None:
    """A changed source is already blocked by name; a kept copy is no failure."""
    library = Library(tmp_path)
    changed = photo(library.source / "a.jpg", 1)
    original = photo(library.source / "b.jpg", 2)
    copy(original, library.source / "c.jpg")
    with library.running(library.config()):
        preview = library.preview()
        changed.write_bytes(changed.read_bytes() + b"x")
        result = library.run(preview)
        records = library.records(result)

    assert records["source/a.jpg"]["status"] == "blocked"
    assert (result["failed"], result["not_processed"], len(records)) == (1, 0, 3)


def test_a_vanished_file_is_not_hidden_by_one_that_differs_only_in_case() -> None:
    """On a case-sensitive disk these are two files, and one of them is gone."""
    paths = ("/in/Photo.jpg", "/in/photo.jpg", "/in/caf\u00e9.jpg")
    actions = [
        SimpleNamespace(
            source_path=path,
            identity=path,
            unit_id=None,
            companion_role=None,
            source_effect="retained",
            resolved_date=None,
            expected_size_bytes=1,
            source_root="/in",
            reviewed_destination_path="/out/x.jpg",
        )
        for path in paths
    ]
    execution = SimpleNamespace(
        plan_guard=SimpleNamespace(plan=SimpleNamespace(actions=actions)),
        record_failure=lambda **_: None,
    )
    # The accented name came back in the other Unicode form; that is still it.
    records = [{"source_path": "/in/photo.jpg"}, {"source_path": "/in/cafe\u0301.jpg"}]

    missing = SortingSupportMixin()._unprocessed_plan_records(
        actions,  # type: ignore[arg-type]
        records,
        [],
        "operation",
        execution,  # type: ignore[arg-type]
    )

    assert [record["source_path"] for record in missing] == ["/in/Photo.jpg"]
