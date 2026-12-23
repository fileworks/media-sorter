"""Whatever a scan did not look at is named in the preview and in the run."""

import os
from pathlib import Path
from typing import Any
from unittest.mock import patch

from fastapi.testclient import TestClient

from app.core.bootstrap import AppFactory
from app.core.config import Config
from tests.test_e2e.test_sorting_workflow import _create_dated_images, _wait_for_completion


def test_preview_and_run_name_hidden_folders_and_unreadable_entries(tmp_path: Path) -> None:
    source, target = tmp_path / "source", tmp_path / "target"
    hidden = source / ".phone"
    hidden.mkdir(parents=True)
    target.mkdir()
    _create_dated_images(source, [(b"2024:01:15 10:00:00", "seen.jpg")])
    _create_dated_images(source, [(b"2024:01:16 10:00:00", "unreachable.jpg")])
    _create_dated_images(hidden, [(b"2024:01:17 10:00:00", "hidden.jpg")])
    real_stat = os.stat

    def stat(path: Any, *args: Any, **kwargs: Any) -> os.stat_result:
        if str(path).endswith("unreachable.jpg"):
            raise FileNotFoundError(2, "The system cannot find the path specified", str(path))
        return real_stat(path, *args, **kwargs)

    config = Config(
        source_directory=str(source), target_directory=str(target), copy_instead_of_move=True
    )
    skipped = [{"path": str(hidden), "reason": "hidden"}]
    with TestClient(AppFactory.create(config=config)) as client, patch("os.stat", stat):
        analysis = client.post("/api/analysis").json()
        assert analysis["skipped_directories"] == skipped
        assert analysis["warnings"]

        plan = client.post("/api/preview").json()
        assert plan["skipped_directories"] == skipped
        assert plan["stats"]["skipped_directories"] == 1
        assert plan["partial"] is True
        assert [Path(issue["path"]).name for issue in plan["issues"]] == ["unreachable.jpg"]

        start = client.post(
            "/api/sorting/start", json={"dry_run": False, "plan_id": plan["plan_id"]}
        )
        assert start.status_code == 200, start.text
        task_id = start.json()["task_id"]
        _wait_for_completion(client, task_id)
        report = client.get(f"/api/sorting/{task_id}/report").json()

    assert report["outcome"] == "completed_with_warnings"
    assert report["skipped_directories"] == skipped
    assert (hidden / "hidden.jpg").exists() and (source / "unreachable.jpg").exists()
