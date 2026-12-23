"""Integration test for the health endpoint."""

from typing import cast

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.background_tasks.task_manager import OperationKind, Task
from app.core.bootstrap import AppFactory
from app.core.config import Config


@pytest.fixture(scope="module")
def client() -> TestClient:
    app = AppFactory.create(config=Config.defaults())
    return TestClient(app)


def test_health_returns_ok(client: TestClient) -> None:
    response = client.get("/api/health")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert "version" in body


@pytest.mark.parametrize("kind", ["sort", "preview", "audit"])
def test_the_shell_can_ask_for_and_cancel_the_running_task(
    client: TestClient, kind: OperationKind
) -> None:
    """The desktop shell relies on both routes when its window is asked to close."""
    assert client.get("/api/health/active-task").json() is None
    manager = cast(FastAPI, client.app).state.container.task_manager
    task = Task(id="closing", operation_kind=kind, status="running")
    manager._tasks[task.id] = task  # noqa: SLF001 - fixture owns this in-memory manager
    try:
        active = client.get("/api/health/active-task").json()
        assert active == {
            "task_id": "closing",
            "operation_kind": kind,
            "status": "running",
            "started_at": None,
        }
        # One cancel route serves every kind of task.
        for _repeat in range(2):
            cancelled = client.post(f"/api/sorting/{active['task_id']}/cancel")
            assert cancelled.status_code == 200
        assert task.cancel_token.is_set()
    finally:
        manager._tasks.pop(task.id, None)  # noqa: SLF001


def test_diagnostics_exposes_only_active_task_identity(client: TestClient) -> None:
    app = cast(FastAPI, client.app)
    manager = app.state.container.task_manager
    task = Task(id="active-sort", operation_kind="sort", status="running")
    manager._tasks[task.id] = task  # noqa: SLF001 - fixture owns this in-memory manager
    try:
        response = client.get("/api/diagnostics")
    finally:
        manager._tasks.pop(task.id, None)  # noqa: SLF001

    assert response.status_code == 200
    assert response.json()["active_task"] == {
        "task_id": "active-sort",
        "operation_kind": "sort",
        "status": "running",
        "started_at": None,
    }
