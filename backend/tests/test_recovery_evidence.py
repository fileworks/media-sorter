"""Recovery deletes only on durable evidence, outside references, and never silently.

Every test here describes an interruption after which an earlier version either
removed a file it could not justify removing, or said nothing about a question
it had left open.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from test_recovery_coordinator import Interrupted, _ambiguous
from test_recovery_scoping import _COMMITTED, _action, _interrupt, _manifest

from app.core import action_journal
from app.core.action_journal import (
    DurableActionJournal,
    JournalDurabilityError,
    journal_is_closed,
    journal_path,
    list_journals,
    read_journal,
    read_manifest_actions,
    store_manifest_action,
)
from app.core.bootstrap import AppFactory
from app.core.config import Config
from app.core.exceptions import ConflictError
from app.core.library_profiles import LibraryProfile, LibraryRoot
from app.services import reconciliation, recovery_coordinator, verified_transfer
from app.services.reconciliation import apply_safe_recovery, reconcile_pending_operations
from app.services.recovery_coordinator import RecoveryCoordinator
from app.services.verified_transfer import stage_token

BYTES = b"irreplaceable"


def _start(root: Path, *protected: Path) -> RecoveryCoordinator:
    recovery = RecoveryCoordinator(root, protected_roots=lambda: protected)
    recovery.start()
    recovery.wait(10)
    return recovery


def _append_unterminated(path: Path, payload: dict[str, Any]) -> None:
    with path.open("ab") as handle:
        handle.write(json.dumps(payload, separators=(",", ":")).encode())


def _own_stage(case: Interrupted, content: bytes = BYTES) -> Path:
    stage: Path = (
        case.destination.parent / f".photo.ms-stage-{stage_token('action-1')}-0000ffff.tmp"
    )
    stage.write_bytes(content)
    return stage


# ------------------------------------------------------------------ #
# Durable evidence                                                     #
# ------------------------------------------------------------------ #


def test_an_unterminated_commit_record_does_not_authorize_removal(tmp_path: Path) -> None:
    case = Interrupted(tmp_path, stages=("staging", "staged", "committing"), published=BYTES)
    path = journal_path(case.root, case.name)
    committed = (
        read_journal(path).entries[-1].model_copy(update={"sequence": 4, "stage": "committed"})
    )
    _append_unterminated(path, {**json.loads(committed.model_dump_json()), "record": "entry"})

    recovery = _start(case.root)

    assert case.source.read_bytes() == BYTES
    assert case.destination.read_bytes() == BYTES
    assert [item.operation_id for item in recovery.unresolved()] == [case.name]


def test_removal_needs_the_commit_in_the_reopened_journal(tmp_path: Path) -> None:
    """The report may claim more than the journal durably holds."""
    case = Interrupted(tmp_path, stages=("staging", "staged", "committing"), published=BYTES)
    (report,) = reconcile_pending_operations(case.root)
    claimed = replace(
        report.actions[0],
        recommended="remove_verified_source",
        journal=reconciliation.JournalEvidence(commit_attempted=True, commit_recorded=True),
    )

    outcome = apply_safe_recovery(case.root, replace(report, actions=(claimed,)))

    assert case.source.read_bytes() == BYTES
    assert outcome.removed_sources == []
    assert outcome.unresolved_actions == ["action-1"]


def test_an_unterminated_closing_record_leaves_the_journal_open(tmp_path: Path) -> None:
    case = _ambiguous(tmp_path)
    path = journal_path(case.root, case.name)
    _append_unterminated(path, {"record": "state", "state": "completed"})

    assert not journal_is_closed(path)
    assert read_journal(path).state == "active"
    assert [item.operation_id for item in _start(case.root).unresolved()] == [case.name]


def test_an_unterminated_authorization_is_not_an_authorization(tmp_path: Path) -> None:
    source = tmp_path / "a.bin"
    source.write_bytes(BYTES)
    first = _action("action-1", source, tmp_path / "sorted" / "a.bin")
    store_manifest_action(tmp_path, "operation-1", first)
    log = action_journal.action_log_path(tmp_path, "operation-1")
    with log.open("ab") as handle:
        handle.write(first.model_copy(update={"action_id": "action-2"}).model_dump_json().encode())

    assert [item.action_id for item in read_manifest_actions(tmp_path, "operation-1")] == [
        "action-1"
    ]


def test_a_unicode_line_separator_in_a_name_does_not_split_an_authorization(
    tmp_path: Path,
) -> None:
    source = tmp_path / "holiday\u2028photo.bin"
    source.write_bytes(BYTES)
    action = _action("action-1", source, tmp_path / "sorted" / source.name)
    store_manifest_action(tmp_path, "operation-1", action)

    assert read_manifest_actions(tmp_path, "operation-1") == (action,)


def test_a_damaged_authorization_log_does_not_hide_the_later_actions(tmp_path: Path) -> None:
    """Reading only the part before the damage would close the run without them."""
    root = tmp_path / "state"
    source = tmp_path / "a.bin"
    source.write_bytes(BYTES)
    journal = DurableActionJournal.open_operation(
        root,
        operation_id="sort_1",
        plan_id="plan",
        profile_id="organize-only",
        effective_config_sha256="0" * 64,
    )
    journal.authorize(_action("action-1", source, tmp_path / "sorted" / "a.bin"))
    log = action_journal.action_log_path(root, "sort_1")
    with log.open("ab") as handle:
        handle.write(b"damaged\n")
    journal.authorize(_action("action-2", source, tmp_path / "sorted" / "b.bin"))
    journal.close()

    (decision,) = _start(root).unresolved()

    assert decision.reason == "recovery_failed"
    assert not journal_is_closed(journal_path(root, "sort_1"))


def test_a_stage_is_kept_when_the_destination_changes_while_the_stage_is_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    case = Interrupted(tmp_path, stages=_COMMITTED, published=BYTES, effect="retained")
    stage = _own_stage(case)
    (report,) = reconcile_pending_operations(case.root)
    real = verified_transfer.stream_sha256

    def rewrite_destination(path: Path, **kwargs: Any) -> tuple[str, int]:
        if path == stage:
            case.destination.write_bytes(b"rewritten now")
        return real(path, **kwargs)

    monkeypatch.setattr(reconciliation, "stream_sha256", rewrite_destination)
    outcome = apply_safe_recovery(case.root, report)

    assert stage.read_bytes() == BYTES
    assert outcome.actions[0].destination_verified is False
    assert outcome.discarded_stages == []
    assert outcome.unresolved_actions == ["action-1"]


# ------------------------------------------------------------------ #
# Protected references                                                 #
# ------------------------------------------------------------------ #


def test_an_original_in_a_folder_that_became_a_reference_is_kept(tmp_path: Path) -> None:
    case = Interrupted(tmp_path, stages=_COMMITTED, published=BYTES)

    recovery = _start(case.root, case.source.parent)

    assert case.source.read_bytes() == BYTES
    (decision,) = recovery.unresolved()
    assert decision.unresolved_action_ids == ("action-1",)
    assert recovery.acknowledge(case.name).status == "acknowledged"


def test_an_original_whose_folder_now_leads_into_a_reference_is_kept(tmp_path: Path) -> None:
    case = Interrupted(tmp_path, stages=_COMMITTED, published=BYTES)
    reference = tmp_path / "reference"
    case.source.parent.rename(reference)
    if sys.platform == "win32":
        subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(case.source.parent), str(reference)],
            check=True,
            capture_output=True,
        )
    else:
        case.source.parent.symlink_to(reference, target_is_directory=True)

    recovery = _start(case.root, reference)

    assert (reference / "photo.bin").read_bytes() == BYTES
    assert len(recovery.unresolved()) == 1


def test_a_stage_inside_a_reference_is_kept(tmp_path: Path) -> None:
    case = Interrupted(tmp_path, stages=_COMMITTED, published=BYTES, effect="retained")
    stage = _own_stage(case)

    recovery = _start(case.root, case.destination.parent)

    assert stage.read_bytes() == BYTES
    assert len(recovery.unresolved()) == 1

    again = _start(case.root, case.destination.parent)
    assert len(again.unresolved()) == 1
    stage.unlink()
    assert _start(case.root, case.destination.parent).unresolved() == []


@pytest.mark.skipif(os.name != "nt", reason="other systems never remove an original in recovery")
def test_a_reference_added_while_the_copies_are_hashed_still_protects(tmp_path: Path) -> None:
    """Settings stay editable during recovery, so the last look must be the latest."""
    case = Interrupted(tmp_path, stages=_COMMITTED, published=BYTES)
    looks: list[tuple[Path, ...]] = [()]

    def protected() -> tuple[Path, ...]:
        return looks.pop() if looks else (case.source.parent,)

    recovery = RecoveryCoordinator(case.root, protected_roots=protected)
    recovery.start()
    assert recovery.wait(10)

    assert case.source.read_bytes() == BYTES
    assert len(recovery.unresolved()) == 1


def test_unknown_protection_removes_nothing(tmp_path: Path) -> None:
    case = Interrupted(tmp_path, stages=_COMMITTED, published=BYTES)

    def unavailable() -> tuple[Path, ...]:
        raise OSError("the reference drive does not answer")

    recovery = RecoveryCoordinator(case.root, protected_roots=unavailable)
    recovery.start()
    assert recovery.wait(10)

    assert case.source.read_bytes() == BYTES
    assert len(recovery.unresolved()) == 1


def test_the_application_supplies_its_current_references(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    case = Interrupted(tmp_path, stages=_COMMITTED, published=BYTES)
    monkeypatch.setenv("MEDIASORT_CONFIG_DIR", str(case.root))
    monkeypatch.setenv("MEDIASORT_DATA_DIR", str(case.root))
    inbox = tmp_path / "inbox"
    inbox.mkdir()
    profile = LibraryProfile(
        profile_id="library",
        roots=[
            LibraryRoot(root_id="input", role="input", path=str(inbox)),
            LibraryRoot(
                root_id="destination", role="destination", path=str(case.destination.parent)
            ),
            LibraryRoot(root_id="reference", role="reference", path=str(case.source.parent)),
        ],
    )
    config = Config(
        source_directory=str(inbox),
        target_directory=str(case.destination.parent),
        library_profile=profile,
    )
    app = AppFactory.create(config)

    with TestClient(app):
        assert app.state.container.recovery.wait(10)

    assert case.source.read_bytes() == BYTES


# ------------------------------------------------------------------ #
# Nothing is lost silently                                             #
# ------------------------------------------------------------------ #


def test_an_unwritable_journal_still_asks_its_question(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    case = _ambiguous(tmp_path)

    def locked(_path: Path) -> DurableActionJournal:
        raise JournalDurabilityError("another process holds the journal")

    with monkeypatch.context() as broken:
        broken.setattr(DurableActionJournal, "reopen", locked)
        recovery = _start(case.root)
        (decision,) = recovery.unresolved()
        assert decision.reason == "recovery_failed"
        assert {item.path for item in decision.artifacts} == {
            str(case.source),
            str(case.destination),
        }
        assert recovery.acknowledge(case.name).status == "acknowledged"
        assert _start(case.root).unresolved() == [], "an acknowledged question is not repeated"

    assert read_journal(journal_path(case.root, case.name)).state == "active"
    (decision,) = _start(case.root).unresolved()
    assert decision.reason == "needs_decision"


def test_an_unwritable_state_folder_keeps_the_question_in_memory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    case = _ambiguous(tmp_path)

    def refuse(*_args: object, **_kwargs: object) -> Any:
        raise PermissionError("read-only")

    monkeypatch.setattr(DurableActionJournal, "reopen", refuse)
    monkeypatch.setattr(os, "replace", refuse)

    recovery = _start(case.root)

    assert [item.reason for item in recovery.unresolved()] == ["recovery_failed"]
    assert recovery.acknowledge(case.name).status == "acknowledged"
    assert recovery.unresolved() == []


# ------------------------------------------------------------------ #
# The scan itself fails                                                #
# ------------------------------------------------------------------ #


def _break_scan(patch: pytest.MonkeyPatch) -> None:
    def denied(_root: Path) -> tuple[Path, ...]:
        raise PermissionError("journals cannot be listed")

    patch.setattr(recovery_coordinator, "list_journals", denied)


def test_a_journal_folder_that_cannot_be_listed_is_an_error(tmp_path: Path) -> None:
    assert list_journals(tmp_path) == ()
    (tmp_path / "journals").write_text("not a folder", encoding="utf-8")

    with pytest.raises(OSError):
        list_journals(tmp_path)


def test_a_failed_scan_blocks_until_a_retry_succeeds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    case = _ambiguous(tmp_path)
    with monkeypatch.context() as broken:
        _break_scan(broken)
        recovery = _start(case.root)
        assert recovery.status().state == "failed"
        assert recovery.retry().blocks_mutations is True
        with pytest.raises(ConflictError) as refused:
            recovery.require_finished()
        assert refused.value.details["reason"] == "recovery_check_failed"

    recovery.retry()
    assert recovery.wait(10)

    assert recovery.status().state == "completed"
    assert [item.operation_id for item in recovery.unresolved()] == [case.name]
    recovery.require_finished()


def test_a_permanently_failing_scan_can_be_passed_without_changing_a_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    case = _ambiguous(tmp_path)
    _break_scan(monkeypatch)
    recovery = _start(case.root)

    status = recovery.continue_unchecked()

    assert (status.state, status.blocks_mutations) == ("failed", False)
    recovery.require_finished()
    assert case.source.read_bytes() == BYTES
    assert _start(case.root).status().blocks_mutations is True, "the next start asks again"


def test_a_retry_never_examines_the_journal_of_a_running_operation(tmp_path: Path) -> None:
    """Only a failed check is repeated; by then nothing new can have started."""
    root = tmp_path / "state"
    recovery = _start(root)
    source = tmp_path / "a.bin"
    source.write_bytes(BYTES)
    _interrupt(
        root, _manifest(_action("action-1", source, tmp_path / "b.bin")), {"action-1": ("staging",)}
    )

    recovery.retry()

    assert recovery.wait(10)
    assert read_journal(journal_path(root, "manifest-1")).state == "active"


def test_a_recovery_that_breaks_off_does_not_unblock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    case = _ambiguous(tmp_path)

    def broken(*_args: object) -> None:
        raise RuntimeError("cannot even report the failure")

    monkeypatch.setattr(RecoveryCoordinator, "_settle", broken)
    monkeypatch.setattr(RecoveryCoordinator, "_keep_failure", broken)

    status = _start(case.root).status()

    assert (status.state, status.blocks_mutations) == ("failed", True)


def test_a_failed_check_is_visible_and_can_be_left_over_http(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    case = _ambiguous(tmp_path)
    monkeypatch.setenv("MEDIASORT_CONFIG_DIR", str(case.root))
    monkeypatch.setenv("MEDIASORT_DATA_DIR", str(case.root))
    for name in ("library", "target"):
        (tmp_path / name).mkdir()
    config = Config(
        source_directory=str(tmp_path / "library"), target_directory=str(tmp_path / "target")
    )
    _break_scan(monkeypatch)

    with TestClient(AppFactory.create(config)) as client:
        shown = client.get("/api/diagnostics").json()["recovery"]
        assert (shown["state"], shown["blocks_mutations"]) == ("failed", True)
        refused = client.post("/api/quarantine/cleanup", json={"record_ids": ["any"]})
        assert refused.status_code == 409
        assert refused.json()["details"]["reason"] == "recovery_check_failed"

        retried = client.post("/api/recovery/retry")
        assert retried.status_code == 200, retried.text
        assert retried.json()["blocks_mutations"] is True

        passed = client.post("/api/recovery/continue-unchecked")
        assert passed.status_code == 200, passed.text
        assert passed.json()["blocks_mutations"] is False
        assert client.get("/api/diagnostics").json()["recovery"]["state"] == "failed"
