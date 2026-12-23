"""Startup recovery runs beside the application and remembers open decisions."""

from __future__ import annotations

import os
import threading
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from test_recovery_scoping import _action, _interrupt, _manifest

from app.core.action_journal import (
    DurableActionJournal,
    journal_is_closed,
    journal_path,
    read_journal,
)
from app.core.bootstrap import AppFactory
from app.core.config import Config
from app.core.exceptions import ConflictError, OperationNotFoundError
from app.core.integrity import ActionStage, MutationManifest, SourceEffect
from app.services import reconciliation, recovery_coordinator, verified_transfer
from app.services.recovery_coordinator import RecoveryCoordinator


class Interrupted:
    """One interrupted action whose files a test can arrange."""

    def __init__(
        self,
        base: Path,
        *,
        stages: tuple[ActionStage, ...],
        published: bytes | None = None,
        effect: SourceEffect = "remove_after_verification",
        name: str = "operation-1",
    ) -> None:
        self.root = base / "state"
        self.name = name
        self.source = base / name / "photo.bin"
        self.destination = base / "sorted" / name / "photo.bin"
        self.source.parent.mkdir(parents=True)
        self.source.write_bytes(b"irreplaceable")
        self.destination.parent.mkdir(parents=True)
        if published is not None:
            self.destination.write_bytes(published)
        action = _action("action-1", self.source, self.destination, source_effect=effect)
        manifest = _manifest(action).model_copy(update={"manifest_id": name, "operation_id": name})
        _interrupt(self.root, MutationManifest.model_validate(manifest), {"action-1": stages})


def _ambiguous(base: Path, name: str = "operation-1") -> Interrupted:
    return Interrupted(base, stages=("staging", "committing"), published=b"unexpected", name=name)


def _start(root: Path) -> RecoveryCoordinator:
    recovery = RecoveryCoordinator(root, protected_roots=tuple)
    recovery.start()
    assert recovery.wait(10), recovery.status()
    return recovery


# ------------------------------------------------------------------ #
# Decisions                                                            #
# ------------------------------------------------------------------ #


def test_unresolved_artifacts_are_exposed(tmp_path: Path) -> None:
    case = _ambiguous(tmp_path)

    (decision,) = _start(case.root).unresolved()

    assert decision.operation_id == "operation-1"
    assert decision.state == "reconciliation_required"
    assert {item.kind for item in decision.artifacts} == {"original", "result"}
    assert [item.verified for item in decision.artifacts] == [True, False]


def test_an_open_decision_is_asked_again_after_every_restart(tmp_path: Path) -> None:
    case = _ambiguous(tmp_path)
    first = _start(case.root).unresolved()

    for _restart in range(2):
        (decision,) = _start(case.root).unresolved()
        assert decision.operation_id == "operation-1"
        assert decision.artifacts == first[0].artifacts
        assert decision.detected_at == first[0].detected_at


def test_acknowledging_survives_a_restart_without_claiming_a_resolution(tmp_path: Path) -> None:
    case = _ambiguous(tmp_path)

    acknowledged = _start(case.root).acknowledge("operation-1")
    restarted = _start(case.root)

    assert acknowledged.status == "acknowledged"
    assert acknowledged.resolved_at is None
    assert restarted.unresolved() == []
    (kept,) = restarted.status().acknowledged_operations
    assert kept.acknowledged_at == acknowledged.acknowledged_at
    assert restarted.acknowledge("operation-1") == kept
    assert case.source.read_bytes() == b"irreplaceable"
    assert case.destination.read_bytes() == b"unexpected"


def test_an_unknown_operation_cannot_be_acknowledged(tmp_path: Path) -> None:
    with pytest.raises(OperationNotFoundError):
        _start(tmp_path / "state").acknowledge("nothing")


def test_a_decision_resolves_itself_once_the_original_is_proven_untouched(tmp_path: Path) -> None:
    case = _ambiguous(tmp_path)
    _start(case.root)

    case.destination.unlink()
    recovery = _start(case.root)

    assert recovery.unresolved() == []
    assert recovery.status().acknowledged_operations == []
    assert _start(case.root).status().operations_total == 0, "a resolved run is not checked again"
    assert case.source.read_bytes() == b"irreplaceable"


def test_an_untouched_original_never_becomes_a_decision(tmp_path: Path) -> None:
    case = Interrupted(tmp_path, stages=("authorized", "staging"))

    status = _start(case.root).status()

    (settled,) = status.auto_resolved_operations
    assert settled.resolution == "original_intact"
    assert status.state == "completed"
    assert case.source.read_bytes() == b"irreplaceable"


def test_the_decision_is_durable_before_the_journal_closes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    case = _ambiguous(tmp_path)

    def disk_full(*_args: object, **_kwargs: object) -> None:
        raise OSError("no space for the decision")

    with monkeypatch.context() as broken:
        broken.setattr(os, "replace", disk_full)
        (failed,) = _start(case.root).unresolved()
    assert failed.reason == "recovery_failed"
    assert read_journal(journal_path(case.root, "operation-1")).state == "active"

    (decision,) = _start(case.root).unresolved()
    assert decision.reason == "needs_decision"


def test_one_failing_operation_does_not_hide_the_others(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """B20: the failure was raised outside any handler and aborted startup."""
    _ambiguous(tmp_path, "operation-1")
    case = _ambiguous(tmp_path, "operation-2")
    real = reconciliation.apply_safe_recovery

    def fail_first(root: Path, report: Any, **kwargs: Any) -> Any:
        if report.operation_id == "operation-1":
            raise RuntimeError("cannot recover this one")
        return real(root, report, **kwargs)

    monkeypatch.setattr(recovery_coordinator, "apply_safe_recovery", fail_first)

    recovery = _start(case.root)

    assert recovery.status().state == "completed"
    assert {item.operation_id: item.reason for item in recovery.unresolved()} == {
        "operation-1": "recovery_failed",
        "operation-2": "needs_decision",
    }


def test_an_unreadable_journal_is_reported(tmp_path: Path) -> None:
    case = _ambiguous(tmp_path)
    journal_path(case.root, "broken").write_text("not json\nstill not\n", encoding="utf-8")

    reasons = {item.operation_id: item.reason for item in _start(case.root).unresolved()}

    assert reasons == {"broken": "recovery_failed", "operation-1": "needs_decision"}


def test_a_damaged_decision_is_asked_again_instead_of_forgotten(tmp_path: Path) -> None:
    case = _ambiguous(tmp_path)
    _start(case.root)
    stored = case.root / "recovery" / "operation-1.recovery.json"
    stored.write_text("{", encoding="utf-8")

    (decision,) = _start(case.root).unresolved()

    assert decision.operation_id == "operation-1"
    assert decision.unresolved_action_ids == ("action-1",)


def test_a_journal_that_cannot_be_opened_does_not_hide_the_others(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _ambiguous(tmp_path, "operation-1")
    case = _ambiguous(tmp_path, "operation-2")

    def locked(path: Path) -> bool:
        if "operation-1" in path.name:
            raise PermissionError("locked")
        return journal_is_closed(path)

    monkeypatch.setattr(recovery_coordinator, "journal_is_closed", locked)

    recovery = _start(case.root)

    assert recovery.status().state == "completed"
    assert {item.operation_id for item in recovery.unresolved()} == {"operation-1", "operation-2"}


def test_a_run_that_authorized_nothing_is_closed_quietly(tmp_path: Path) -> None:
    root = tmp_path / "state"
    DurableActionJournal.open_operation(
        root,
        operation_id="sort_empty",
        plan_id="plan",
        profile_id="organize-only",
        effective_config_sha256="0" * 64,
    ).close()

    assert _start(root).unresolved() == []
    assert journal_is_closed(journal_path(root, "sort_empty"))


# ------------------------------------------------------------------ #
# Background execution                                                 #
# ------------------------------------------------------------------ #


@pytest.fixture()
def held_hash(monkeypatch: pytest.MonkeyPatch) -> threading.Event:
    """Recovery hashing that waits, like a large library would make it."""
    release = threading.Event()
    real = verified_transfer.stream_sha256

    def slow(path: Path, **kwargs: Any) -> tuple[str, int]:
        while not release.wait(0.01):
            kwargs["on_progress"](0, 1)
        return real(path, **kwargs)

    monkeypatch.setattr(reconciliation, "stream_sha256", slow)
    return release


def test_stopping_leaves_the_journal_open_for_the_next_start(
    tmp_path: Path, held_hash: threading.Event
) -> None:
    case = Interrupted(tmp_path, stages=("committed",), published=b"irreplaceable")
    recovery = RecoveryCoordinator(case.root, protected_roots=tuple)
    recovery.start()

    recovery.stop()

    assert recovery.status().state == "interrupted"
    with pytest.raises(ConflictError):
        recovery.require_finished()
    assert read_journal(journal_path(case.root, "operation-1")).state == "active"
    held_hash.set()
    assert _start(case.root).status().state == "completed"


def test_the_application_is_ready_while_recovery_still_hashes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, held_hash: threading.Event
) -> None:
    case = _ambiguous(tmp_path)
    monkeypatch.setenv("MEDIASORT_CONFIG_DIR", str(case.root))
    monkeypatch.setenv("MEDIASORT_DATA_DIR", str(case.root))
    library, target = tmp_path / "library", tmp_path / "target"
    library.mkdir()
    target.mkdir()
    app = AppFactory.create(
        Config(source_directory=str(library), target_directory=str(target), remove_duplicates=False)
    )

    with TestClient(app) as client:
        assert client.get("/api/health").json()["status"] == "ok"
        running = client.get("/api/diagnostics").json()["recovery"]
        assert running["state"] == "running"
        assert running["blocks_mutations"] is True
        assert (running["operations_checked"], running["operations_total"]) == (0, 1)

        for route, body in (
            ("/api/sorting/start", {"plan_id": "any"}),
            ("/api/audit/plans/any/execute", {"acknowledged": True}),
            ("/api/reconciliation/plans/any/execute", {"acknowledged": True}),
            ("/api/review/bursts/plans/any/execute", {"acknowledged": True}),
            ("/api/quarantine/cleanup", {"record_ids": ["any"]}),
        ):
            refused = client.post(route, json=body)
            assert refused.status_code == 409, (route, refused.text)
            assert refused.json()["details"]["reason"] == "recovery_in_progress", route
        assert client.post("/api/sorting/start", json={"dry_run": True}).status_code == 200

        held_hash.set()
        assert app.state.container.recovery.wait(10)
        finished = client.get("/api/diagnostics").json()
        assert finished["recovery"]["state"] == "completed"
        assert finished["recovery"]["blocks_mutations"] is False
        assert finished["recovery"]["actions_checked"] == 1
        assert finished["operations_needing_review"] == ["operation-1"]
        assert finished["recovery_operations"][0]["status"] == "unresolved"
        allowed = client.post("/api/sorting/start", json={"plan_id": "any"})
        assert allowed.json()["details"]["reason"] == "missing_plan"

        acknowledged = client.post("/api/recovery/operations/operation-1/acknowledge")
        assert acknowledged.status_code == 200, acknowledged.text
        assert acknowledged.json()["status"] == "acknowledged"
        after = client.get("/api/diagnostics").json()
        assert after["recovery_operations"] == []
        assert after["operations_needing_review"] == []
        assert [item["operation_id"] for item in after["recovery"]["acknowledged_operations"]] == [
            "operation-1"
        ]
        assert client.post("/api/recovery/operations/unknown/acknowledge").status_code == 404
