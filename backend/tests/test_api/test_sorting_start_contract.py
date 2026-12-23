"""What `POST /sorting/start` promises: one run per key, judged on fresh evidence."""

from __future__ import annotations

import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.core.bootstrap import AppFactory
from app.core.config import Config

Image = pytest.importorskip("PIL.Image")


class Library:
    """A running app over one disposable input folder and destination."""

    def __init__(self, client: TestClient, source: Path, target: Path) -> None:
        self.client = client
        self.source = source
        self.target = target

    def preview(self) -> str:
        response = self.client.post("/api/preview")
        assert response.status_code == 200, response.text
        return str(response.json()["plan_id"])

    def start(self, plan_id: str, key: str = "run", **body: Any) -> Any:
        return self.client.post(
            "/api/sorting/start",
            json={"dry_run": False, "plan_id": plan_id, "idempotency_key": key, **body},
        )

    def wait(self, task_id: str) -> dict[str, Any]:
        deadline = time.time() + 20
        while time.time() < deadline:
            status: dict[str, Any] = self.client.get(f"/api/sorting/{task_id}").json()
            if status["status"] not in {"pending", "running"}:
                return status
            time.sleep(0.02)
        raise AssertionError("the run did not finish")

    def run(self, plan_id: str, key: str = "run") -> dict[str, Any]:
        response = self.start(plan_id, key)
        assert response.status_code == 200, response.text
        return self.wait(response.json()["task_id"])


@pytest.fixture()
def library(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Library]:
    state = tmp_path / "state"
    monkeypatch.setenv("MEDIASORT_CONFIG_DIR", str(state))
    monkeypatch.setenv("MEDIASORT_DATA_DIR", str(state))
    source, target = tmp_path / "source", tmp_path / "target"
    source.mkdir()
    target.mkdir()
    Image.new("RGB", (16, 16), "navy").save(source / "2024-01-02-a.jpg")
    app = AppFactory.create(
        Config(
            source_directory=str(source),
            target_directory=str(target),
            copy_instead_of_move=True,
            remove_duplicates=False,
        )
    )
    with TestClient(app) as client:
        yield Library(client, source, target)


def test_a_lost_start_response_is_answered_with_the_run_it_started(library: Library) -> None:
    """The run changed the destination, which must not disown its own retry."""
    plan_id = library.preview()
    first = library.start(plan_id)
    assert first.status_code == 200
    assert library.wait(first.json()["task_id"])["status"] == "completed"

    retry = library.start(plan_id)

    assert retry.status_code == 200, retry.text
    assert retry.json()["task_id"] == first.json()["task_id"]
    assert retry.json()["replayed"] is True
