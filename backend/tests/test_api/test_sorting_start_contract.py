"""What `POST /sorting/start` promises: one run per key, judged on fresh evidence."""

from __future__ import annotations

import os
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.api.routes import sorting
from app.core import sort_plan
from app.core.bootstrap import AppFactory
from app.core.config import Config
from app.core.sort_plan import measure_destination
from app.services import sorting_support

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


def test_a_destination_that_does_not_exist_yet_can_be_used_right_away(library: Library) -> None:
    """The run creates it, which must not count as drift of the reviewed plan."""
    library.target.rmdir()
    plan_id = library.preview()

    status = library.run(plan_id)

    assert status["status"] == "completed", status["failure"]
    assert status["result"]["sorted"] == 1
    assert len(list(library.target.rglob("*.jpg"))) == 1


def test_a_new_destination_that_is_not_empty_is_still_drift(library: Library) -> None:
    library.target.rmdir()
    plan_id = library.preview()
    library.target.mkdir()
    (library.target / "stranger.jpg").write_bytes(b"not reviewed")

    response = library.start(plan_id)

    assert response.status_code == 409
    assert response.json()["details"]["reason"] == "stale_destination"


@pytest.mark.parametrize("with_shape", [True, False])
def test_an_existing_destination_that_disappears_is_never_recreated(
    library: Library, monkeypatch: pytest.MonkeyPatch, with_shape: bool
) -> None:
    """Even an empty one: a disconnected volume looks exactly like this."""
    plan_id = library.preview()
    if not with_shape:
        _forget_shape(library, monkeypatch)
    library.target.rmdir()

    response = library.start(plan_id)

    assert response.status_code == 409
    assert response.json()["details"]["reason"] == "stale_destination"
    assert not library.target.exists()


def _forget_shape(library: Library, monkeypatch: pytest.MonkeyPatch) -> None:
    """A plan stored before the cheap start check existed."""
    service = library.client.app.state.container.preview_service  # type: ignore[attr-defined]
    real = service.frozen_plan
    monkeypatch.setattr(
        service,
        "frozen_plan",
        lambda plan_id: real(plan_id).model_copy(update={"destination_shape": None}),
    )


def test_a_same_size_rewrite_with_its_old_time_is_caught_before_any_change(
    library: Library,
) -> None:
    """Size and time say nothing changed. Only the content does."""
    existing = library.target / "kept.jpg"
    existing.write_bytes(b"reviewed")
    before = existing.stat()
    plan_id = library.preview()
    existing.write_bytes(b"REWRITTN")
    os.utime(existing, ns=(before.st_atime_ns, before.st_mtime_ns))

    status = library.run(plan_id)

    assert status["status"] == "failed"
    assert status["failure"]["code"] == "CONFLICT"
    assert status["failure"]["details"] == {"reason": "stale_destination", "plan_id": plan_id}
    assert [path.name for path in library.target.rglob("*")] == ["kept.jpg"]


def test_a_start_reads_the_destination_once_and_never_in_the_request(
    library: Library, monkeypatch: pytest.MonkeyPatch
) -> None:
    (library.target / "kept.jpg").write_bytes(b"reviewed")
    plan_id = library.preview()
    release = threading.Event()
    reads: list[Path] = []

    def held(root: Path, **kwargs: Any) -> Any:
        reads.append(root)
        assert release.wait(20)
        return measure_destination(root, **kwargs)

    monkeypatch.setattr(sort_plan, "measure_destination", held)
    monkeypatch.setattr(sorting_support, "measure_destination", held)

    recovered = library.client.get(f"/api/sorting/plans/{plan_id}/recovery")
    response = library.start(plan_id)

    assert recovered.status_code == 200, recovered.text
    assert response.status_code == 200, response.text
    release.set()
    assert library.wait(response.json()["task_id"])["status"] == "completed"
    assert len(reads) == 1


def test_the_destination_check_can_be_cancelled_before_anything_changes(
    library: Library, monkeypatch: pytest.MonkeyPatch
) -> None:
    (library.target / "kept.jpg").write_bytes(b"reviewed")
    plan_id = library.preview()
    started = threading.Event()

    def endless(root: Path, *, is_cancelled: Any, on_progress: Any) -> Any:
        started.set()
        while not is_cancelled():
            time.sleep(0.01)
        return measure_destination(root, is_cancelled=is_cancelled, on_progress=on_progress)

    monkeypatch.setattr(sorting_support, "measure_destination", endless)
    task_id = library.start(plan_id).json()["task_id"]
    assert started.wait(20)

    library.client.post(f"/api/sorting/{task_id}/cancel")

    assert library.wait(task_id)["status"] == "cancelled"
    assert [path.name for path in library.target.rglob("*")] == ["kept.jpg"]


def test_a_recovered_plan_still_reports_a_destination_that_visibly_changed(
    library: Library,
) -> None:
    plan_id = library.preview()
    (library.target / "added.jpg").write_bytes(b"new")

    response = library.client.get(f"/api/sorting/plans/{plan_id}/recovery")

    assert response.status_code == 409
    assert response.json()["details"]["reason"] == "stale_recovery"


def test_a_touched_file_that_cannot_be_read_makes_the_recovered_plan_stale(
    library: Library, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = library.source / "locked.jpg"
    Image.new("RGB", (16, 16), "teal").save(source)
    plan_id = library.preview()
    os.utime(source, (1_700_000_000, 1_700_000_000))

    def locked(path: Path) -> tuple[str, int]:
        raise PermissionError(path)

    monkeypatch.setattr(sorting, "stream_sha256", locked)
    response = library.client.get(f"/api/sorting/plans/{plan_id}/recovery")

    assert response.status_code == 409, response.text
    assert response.json()["details"]["reason"] == "stale_recovery"
