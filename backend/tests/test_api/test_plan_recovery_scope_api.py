"""A plan made with "skip this run" survives a restart with the same scope."""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.library_scenario import Library, photo


@pytest.mark.parametrize("skipped", ["input-2", "reference-1"])
def test_recovery_reapplies_and_returns_the_skipped_folder(tmp_path: Path, skipped: str) -> None:
    library = Library(tmp_path)
    second, reference = tmp_path / "second", tmp_path / "reference"
    photo(library.source / "a.jpg", 1)
    photo(second / "b.jpg", 2)
    photo(reference / "c.jpg", 3)
    config = library.config(inputs=[second], references=[reference])
    with library.running(config):
        preview = library.preview(excluded_roots=[skipped])
    with library.running(config):
        recovered = library.client.get(f"/api/sorting/plans/{preview['plan_id']}/recovery")
        assert recovered.status_code == 200, recovered.text
        scope = recovered.json()["excluded_root_ids"]
        assert scope == [skipped]
        assert recovered.json()["excluded_roots"] == preview["excluded_roots"]
        result = library.run(preview, excluded_roots=scope)

    assert result["outcome"] == "completed"
    assert library.placed() == (
        {"2024/a.jpg"} if skipped == "input-2" else {"2024/a.jpg", "2024/b.jpg"}
    )


@pytest.mark.parametrize("change", ["removed", "moved"])
def test_recovery_refuses_a_scope_that_no_longer_exists(tmp_path: Path, change: str) -> None:
    library = Library(tmp_path)
    second, other = tmp_path / "second", tmp_path / "other"
    photo(library.source / "a.jpg", 1)
    photo(second / "b.jpg", 2)
    other.mkdir()
    with library.running(library.config(inputs=[second])):
        preview = library.preview(excluded_roots=["input-2"])
    changed = library.config(inputs=[] if change == "removed" else [other])
    with library.running(changed):
        refused = library.client.get(f"/api/sorting/plans/{preview['plan_id']}/recovery")

    assert refused.status_code == 409
    assert refused.json()["details"]["reason"] == "stale_plan_scope"
