"""Tests for manifest-bound staged copy, atomic commit, and move protocols."""

from __future__ import annotations

import errno
import hashlib
import os
import shutil
import stat
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from app.core.action_journal import DurableActionJournal, read_journal
from app.core.exceptions import IntegrityTransferError
from app.core.integrity import (
    ActionStage,
    FilesystemMetadataSnapshot,
    MutationEffects,
    MutationManifest,
    MutationManifestAction,
    SourceEffect,
    SourceIdentity,
)
from app.services import verified_transfer
from app.services.manifest_execution import execute_manifest
from app.services.verified_transfer import (
    commit_staged_no_replace,
    execute_transfer,
    stage_verified_copy,
    unlink_revalidated_pair,
)


def _action(
    source: Path,
    destination: Path,
    *,
    kind: str = "copy",
    source_effect: SourceEffect = "retained",
) -> MutationManifestAction:
    observed = source.stat()
    digest = hashlib.sha256(source.read_bytes()).hexdigest()
    return MutationManifestAction(
        action_id="transfer-1",
        kind=kind,  # type: ignore[arg-type]
        source=SourceIdentity(
            root_id="input-1",
            relative_path=source.name,
            observed_path=str(source),
            file_id=str(observed.st_ino),
            sha256=digest,
            metadata=FilesystemMetadataSnapshot(
                size_bytes=observed.st_size,
                mtime_ns=observed.st_mtime_ns,
                atime_ns=observed.st_atime_ns,
                mode=stat.S_IMODE(observed.st_mode),
            ),
        ),
        destination_path=str(destination),
        expected_sha256=digest,
        expected_size_bytes=observed.st_size,
        effects=MutationEffects(source=source_effect),
        preservation_profile_id="organize-only",
        preservation_profile_version=1,
        authorization_origin="default",
    )


def _move_action(source: Path, destination: Path) -> MutationManifestAction:
    return _action(
        source,
        destination,
        kind="move",
        source_effect="remove_after_verification",
    )


def _manifest(action: MutationManifestAction) -> MutationManifest:
    return MutationManifest(
        manifest_id="manifest-1",
        operation_id="operation-1",
        plan_id="plan-1",
        profile_id="organize-only",
        effective_config_sha256=hashlib.sha256(b"config").hexdigest(),
        actions=(action,),
    )


def _journal(root: Path, action: MutationManifestAction) -> DurableActionJournal:
    return DurableActionJournal.open(root, _manifest(action))


def _stages(root: Path) -> list[ActionStage]:
    journals = sorted((root / "journals").glob("*.journal.jsonl"))
    return [entry.stage for entry in read_journal(journals[0]).entries]


def test_stage_copy_is_private_verified_flushed_and_metadata_preserving(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = tmp_path / "source.bin"
    destination = tmp_path / "nested" / "destination.bin"
    source.write_bytes(b"verified transfer" * 100_000)
    timestamp = 1_650_000_000_123_456_789
    os.utime(source, ns=(timestamp, timestamp))
    action = _action(source, destination)
    fsync_calls: list[int] = []
    real_fsync = os.fsync

    def observe_fsync(descriptor: int) -> None:
        fsync_calls.append(descriptor)
        real_fsync(descriptor)

    monkeypatch.setattr(os, "fsync", observe_fsync)
    progress: list[tuple[int, int]] = []

    staged = stage_verified_copy(
        action,
        on_progress=lambda done, total: progress.append((done, total)),
    )

    assert source.exists()
    assert destination.exists() is False
    assert staged.stage_path.parent == destination.parent
    assert staged.stage_path.name.startswith(".destination.ms-stage-")
    assert len(staged.stage_path.name) < len(destination.name) + 40
    assert staged.integrity.verified is True
    assert staged.stage_path.read_bytes() == source.read_bytes()
    assert not any(warning.startswith("timestamps:") for warning in staged.metadata_warnings)
    assert staged.observed_metadata.mtime_ns == action.source.metadata.mtime_ns
    assert progress[-1] == (source.stat().st_size, source.stat().st_size)
    assert fsync_calls


def test_commit_publishes_verified_stage_without_removing_source(tmp_path: Path) -> None:
    source = tmp_path / "source.bin"
    destination = tmp_path / "destination.bin"
    source.write_bytes(b"commit")
    staged = stage_verified_copy(_action(source, destination))

    committed = commit_staged_no_replace(staged)

    assert committed.destination_path == destination
    assert destination.read_bytes() == source.read_bytes()
    assert source.exists()
    assert staged.stage_path.exists() is False


def test_destination_race_is_blocked_without_overwrite(tmp_path: Path) -> None:
    source = tmp_path / "source.bin"
    destination = tmp_path / "destination.bin"
    source.write_bytes(b"source")
    staged = stage_verified_copy(_action(source, destination))
    destination.write_bytes(b"someone else")

    with pytest.raises(IntegrityTransferError) as error:
        commit_staged_no_replace(staged)

    assert error.value.details["reason"] == "destination_changed"
    assert destination.read_bytes() == b"someone else"
    assert staged.stage_path.exists()
    assert source.exists()


def test_source_drift_is_blocked_and_stage_is_removed(tmp_path: Path) -> None:
    source = tmp_path / "source.bin"
    destination = tmp_path / "destination.bin"
    source.write_bytes(b"before")
    action = _action(source, destination)
    source.write_bytes(b"after!")

    with pytest.raises(IntegrityTransferError) as error:
        stage_verified_copy(action)

    assert error.value.details["reason"] == "source_drift"
    assert not list(tmp_path.glob(".*.ms-stage-*.tmp"))
    assert destination.exists() is False
    assert source.read_bytes() == b"after!"


def test_symbolic_link_source_is_rejected(tmp_path: Path) -> None:
    target = tmp_path / "target.bin"
    source = tmp_path / "source-link.bin"
    destination = tmp_path / "destination.bin"
    target.write_bytes(b"target")
    try:
        source.symlink_to(target)
    except OSError:
        pytest.skip("symlinks unavailable")
    action = _action(target, destination).model_copy(
        update={
            "source": _action(target, destination).source.model_copy(
                update={"observed_path": str(source)}
            )
        }
    )

    with pytest.raises(IntegrityTransferError) as error:
        stage_verified_copy(action)

    assert error.value.details["reason"] == "unsafe_source_type"


def test_same_volume_move_publishes_without_copying_after_full_revalidation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    state = tmp_path / "state"
    source = tmp_path / "library" / "source.bin"
    destination = tmp_path / "sorted" / "2024" / "destination.bin"
    source.parent.mkdir(parents=True)
    source.write_bytes(b"same volume" * 10_000)
    action = _move_action(source, destination)

    def fail_on_copy(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("a same-volume move must not copy bytes")

    monkeypatch.setattr(verified_transfer, "stage_verified_copy", fail_on_copy)
    hashed: list[Path] = []
    real_hash = verified_transfer.stream_sha256

    def observe_hash(path: Path, **kwargs: object) -> tuple[str, int]:
        hashed.append(path)
        return real_hash(path, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(verified_transfer, "stream_sha256", observe_hash)

    with _journal(state, action) as journal:
        result = execute_transfer(action, journal=journal)

    assert result.protocol == "same_volume_link"
    assert result.commit_method == "atomic_rename"
    assert result.integrity_source == "measured"
    assert result.integrity is not None
    assert result.integrity.verified is True
    # The final source proof now reads the already-open descriptor inside the
    # unlink helper, so the path-based calls are only the initial source and
    # destination-first boundary checks.
    assert hashed == ([source, destination] if os.name == "nt" else [source])
    assert result.source_removed is True
    assert result.source_safety == "destination_verified"
    assert result.reduced_guarantee is None
    assert destination.read_bytes() == b"same volume" * 10_000
    assert source.exists() is False


def test_same_volume_move_removes_the_source_only_after_a_durable_commit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    state = tmp_path / "state"
    source = tmp_path / "source.bin"
    destination = tmp_path / "sorted" / "destination.bin"
    source.write_bytes(b"ordering")
    action = _move_action(source, destination)

    real_record = DurableActionJournal.record

    def observe(self: DurableActionJournal, action_id: str, stage: Any, **kwargs: Any) -> Any:
        if stage in {"committed", "journal_durable", "source_removing"}:
            assert source.read_bytes() == destination.read_bytes() == b"ordering"
        return real_record(self, action_id, stage, **kwargs)

    monkeypatch.setattr(DurableActionJournal, "record", observe)

    with _journal(state, action) as journal:
        execute_transfer(action, journal=journal)

    stages = _stages(state)
    assert stages.index("committed") < stages.index("journal_durable")
    assert stages.index("journal_durable") < stages.index("source_removing")
    assert stages.index("source_removing") < stages.index("source_removed")
    assert not source.exists()
    assert stages[-1] == "terminal"


def test_same_volume_move_fails_closed_when_atomic_publication_is_unavailable(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = tmp_path / "source.bin"
    destination = tmp_path / "sorted" / "destination.bin"
    source.write_bytes(b"no hard links here")
    action = _move_action(source, destination)

    def unsupported_link(*_args: object, **_kwargs: object) -> None:
        raise OSError(errno.EPERM, "hard links are not supported")

    monkeypatch.setattr(os, "link", unsupported_link)
    monkeypatch.setattr(verified_transfer, "_rename_no_replace", unsupported_link)

    with pytest.raises(IntegrityTransferError) as error:
        execute_transfer(action)

    assert error.value.details["reason"] == "atomic_commit_unavailable"
    assert source.read_bytes() == b"no hard links here"
    assert destination.exists() is False


def test_same_volume_move_never_replaces_an_existing_destination(tmp_path: Path) -> None:
    source = tmp_path / "source.bin"
    destination = tmp_path / "destination.bin"
    source.write_bytes(b"mine")
    destination.write_bytes(b"someone else")
    action = _move_action(source, destination)

    with pytest.raises(IntegrityTransferError) as error:
        execute_transfer(action)

    assert error.value.details["reason"] == "destination_exists"
    assert destination.read_bytes() == b"someone else"
    assert source.read_bytes() == b"mine"


def test_same_volume_move_rehashes_the_source_when_asked(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = tmp_path / "source.bin"
    destination = tmp_path / "destination.bin"
    source.write_bytes(b"rehash me")
    action = _move_action(source, destination)
    hashed: list[Path] = []
    real_hash = verified_transfer.stream_sha256

    def observe(path: Path, **kwargs: object) -> tuple[str, int]:
        hashed.append(path)
        return real_hash(path, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(verified_transfer, "stream_sha256", observe)

    result = execute_transfer(action, rehash_source=True)

    assert hashed == ([source, destination] if os.name == "nt" else [source])
    assert result.integrity_source == "measured"
    assert destination.read_bytes() == b"rehash me"


def test_unplanned_move_records_measured_content_evidence(tmp_path: Path) -> None:
    source = tmp_path / "source.bin"
    destination = tmp_path / "destination.bin"
    source.write_bytes(b"measure before deleting")
    digest = hashlib.sha256(source.read_bytes()).hexdigest()

    result = verified_transfer.transfer_path(source, destination, move=True)

    assert result.integrity_source == "measured"
    assert result.integrity is not None
    assert result.integrity.expected_sha256 == digest
    assert result.integrity.observed_source_sha256 == digest
    assert result.integrity.observed_result_sha256 == digest
    assert result.integrity.verified is True


def test_move_blocks_if_source_changes_while_being_revalidated(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = tmp_path / "source.bin"
    destination = tmp_path / "destination.bin"
    source.write_bytes(b"before")
    action = _move_action(source, destination)
    real_hash = verified_transfer.stream_sha256

    def mutate_after_hash(path: Path, **kwargs: object) -> tuple[str, int]:
        result = real_hash(path, **kwargs)  # type: ignore[arg-type]
        path.write_bytes(b"after!")
        os.utime(
            path,
            ns=(action.source.metadata.atime_ns, action.source.metadata.mtime_ns + 2_000_000_000),
        )
        return result

    monkeypatch.setattr(verified_transfer, "stream_sha256", mutate_after_hash)

    with pytest.raises(IntegrityTransferError) as error:
        execute_transfer(action)

    assert error.value.details["reason"] == "source_changed_during_copy"
    assert source.read_bytes() == b"after!"
    assert destination.exists() is False


def test_same_volume_move_blocks_when_the_source_drifted_before_rehashing(
    tmp_path: Path,
) -> None:
    source = tmp_path / "source.bin"
    destination = tmp_path / "destination.bin"
    source.write_bytes(b"authorized")
    action = _move_action(source, destination)
    os.utime(source, ns=(action.source.metadata.atime_ns, action.source.metadata.mtime_ns))
    source.write_bytes(b"tamper!!!!")
    os.utime(source, ns=(action.source.metadata.atime_ns, action.source.metadata.mtime_ns))

    with pytest.raises(IntegrityTransferError) as error:
        execute_transfer(action, rehash_source=True)

    assert error.value.details["reason"] == "source_drift"
    assert destination.exists() is False
    assert source.read_bytes() == b"tamper!!!!"


def test_cross_volume_move_stages_verifies_and_then_removes_the_source(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    state = tmp_path / "state"
    source = tmp_path / "source.bin"
    destination = tmp_path / "sorted" / "destination.bin"
    source.write_bytes(b"cross volume" * 5_000)
    action = _move_action(source, destination)
    monkeypatch.setattr(verified_transfer, "_same_volume", lambda *_: False)
    progress: list[tuple[int, int]] = []

    with _journal(state, action) as journal:
        if os.name != "nt":
            with pytest.raises(IntegrityTransferError) as error:
                execute_transfer(action, journal=journal)
            assert error.value.details["reason"] == "destination_protection_unavailable"
            assert error.value.details["source_safety"] == "source_retained"
            assert source.read_bytes() == destination.read_bytes() == b"cross volume" * 5_000
            assert "source_removed" not in _stages(state)
            assert _stages(state)[-1] == "terminal"
            return
        result = execute_transfer(
            action,
            journal=journal,
            on_progress=lambda done, total: progress.append((done, total)),
        )

    assert result.protocol == "staged_atomic_promote"
    assert result.commit_method == "staged_atomic_promote"
    assert result.integrity_source == "measured"
    assert result.source_removed is True
    assert result.source_safety == "destination_verified"
    assert destination.read_bytes() == b"cross volume" * 5_000
    assert source.exists() is False
    assert progress[-1] == (action.expected_size_bytes, action.expected_size_bytes)

    stages = _stages(state)
    assert stages.index("staged") < stages.index("integrity_verified")
    assert stages.index("integrity_verified") < stages.index("committed")
    assert stages.index("committed") < stages.index("journal_durable")
    assert stages.index("journal_durable") < stages.index("source_removing")


def test_cross_volume_copy_keeps_both_verified_copies(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = tmp_path / "source.bin"
    destination = tmp_path / "sorted" / "destination.bin"
    source.write_bytes(b"retained")
    action = _action(source, destination)
    monkeypatch.setattr(verified_transfer, "_same_volume", lambda *_: False)

    result = execute_transfer(action)

    assert result.source_removed is False
    assert result.source_safety == "redundant_verified_copies"
    assert source.read_bytes() == b"retained"
    assert destination.read_bytes() == b"retained"


def test_staged_commit_fails_closed_when_hard_links_are_unavailable(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = tmp_path / "source.bin"
    destination = tmp_path / "sorted" / "destination.bin"
    source.write_bytes(b"no links")
    action = _action(source, destination)

    def unsupported_link(*_args: object, **_kwargs: object) -> None:
        raise OSError(errno.EOPNOTSUPP, "hard links are not supported")

    monkeypatch.setattr(os, "link", unsupported_link)

    with pytest.raises(IntegrityTransferError) as error:
        execute_transfer(action)

    assert error.value.details["reason"] == "atomic_commit_unavailable"
    assert source.read_bytes() == b"no links"
    assert destination.exists() is False
    assert list(destination.parent.glob(".*ms-stage-*")) == []


def test_failed_staged_commit_leaves_no_stage_and_keeps_the_source(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = tmp_path / "source.bin"
    destination = tmp_path / "sorted" / "destination.bin"
    source.write_bytes(b"keep me")
    action = _move_action(source, destination)
    monkeypatch.setattr(verified_transfer, "_same_volume", lambda *_: False)

    def refuse_commit(_staged: object, **_kwargs: object) -> None:
        raise IntegrityTransferError("commit refused", reason="destination_changed")

    monkeypatch.setattr(verified_transfer, "commit_staged", refuse_commit)

    with pytest.raises(IntegrityTransferError):
        execute_transfer(action)

    assert source.read_bytes() == b"keep me"
    assert destination.exists() is False
    assert list(destination.parent.glob(".*ms-stage-*")) == []


@pytest.fixture()
def locked_stage(monkeypatch: pytest.MonkeyPatch) -> dict[str, int]:
    """Refuse the first ``left`` attempts to remove a stage, like a scanner would."""
    lock = {"left": 0, "refused": 0}
    real_unlink = Path.unlink

    def unlink(path: Path, missing_ok: bool = False) -> None:
        if ".ms-stage-" in path.name and lock["left"] > 0:
            lock["left"] -= 1
            lock["refused"] += 1
            raise PermissionError(errno.EACCES, "sharing violation", str(path))
        real_unlink(path, missing_ok=missing_ok)

    monkeypatch.setattr(Path, "unlink", unlink)
    monkeypatch.setattr("time.sleep", lambda _seconds: None)
    return lock


def test_a_briefly_locked_stage_is_cleaned_up_after_publication(
    tmp_path: Path, locked_stage: dict[str, int]
) -> None:
    source = tmp_path / "source.bin"
    destination = tmp_path / "sorted" / "destination.bin"
    source.write_bytes(b"scanned while new")
    locked_stage["left"] = 2

    result = execute_transfer(_action(source, destination))

    assert locked_stage["refused"] == 2
    assert result.warnings == ()
    assert result.leftover_stage is None
    assert [path.name for path in destination.parent.iterdir()] == ["destination.bin"]


@pytest.mark.parametrize("move", [False, True])
def test_a_stage_that_stays_locked_never_turns_a_published_file_into_a_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    locked_stage: dict[str, int],
    move: bool,
) -> None:
    if move and os.name != "nt":
        pytest.skip("a cross-volume move keeps its source on this platform")
    state = tmp_path / "state"
    source = tmp_path / "source.bin"
    destination = tmp_path / "sorted" / "destination.bin"
    source.write_bytes(b"published and verified")
    monkeypatch.setattr(verified_transfer, "_same_volume", lambda *_: False)
    action = (_move_action if move else _action)(source, destination)
    locked_stage["left"] = 99

    with _journal(state, action) as journal:
        result = execute_transfer(action, journal=journal)

    assert destination.read_bytes() == b"published and verified"
    assert source.exists() is not move
    assert result.leftover_stage is not None and result.leftover_stage.is_file()
    assert result.warnings == (f"leftover_stage:{result.leftover_stage.name}",)
    stages = _stages(state)
    assert stages.index("committed") < stages.index("journal_durable") < stages.index("terminal")


def test_publication_is_durable_before_the_stage_is_touched(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state = tmp_path / "state"
    source = tmp_path / "source.bin"
    source.write_bytes(b"order matters")
    action = _action(source, tmp_path / "sorted" / "destination.bin")
    seen: list[str] = []

    def observe(_stage: Path, _destination: Path) -> bool:
        seen.extend(_stages(state))
        return True

    monkeypatch.setattr(verified_transfer, "remove_published_stage", observe)
    with _journal(state, action) as journal:
        execute_transfer(action, journal=journal)

    assert seen[-2:] == ["committed", "journal_durable"]


def test_a_leftover_stage_is_kept_when_the_destination_no_longer_holds_its_bytes(
    tmp_path: Path,
) -> None:
    stage, destination = tmp_path / ".a.ms-stage-x.tmp", tmp_path / "a.bin"
    stage.write_bytes(b"last verified copy")
    destination.write_bytes(b"replaced")

    assert verified_transfer.remove_published_stage(stage, destination, delays=()) is False
    assert stage.read_bytes() == b"last verified copy"


def test_unremovable_source_is_retained_with_actionable_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    state = tmp_path / "state"
    source = tmp_path / "source.bin"
    destination = tmp_path / "sorted" / "destination.bin"
    source.write_bytes(b"undeletable")
    action = _move_action(source, destination)

    def refuse_unlink(_self: Path, **_kwargs: object) -> None:
        raise OSError(errno.EACCES, "source is locked")

    monkeypatch.setattr(Path, "unlink", refuse_unlink)
    monkeypatch.setattr(verified_transfer, "_delete_windows_handle", refuse_unlink)
    monkeypatch.setattr(
        verified_transfer, "_rename_no_replace", lambda *_args: refuse_unlink(source)
    )

    with _journal(state, action) as journal:
        with pytest.raises(IntegrityTransferError) as error:
            execute_transfer(action, journal=journal)

    assert source.read_bytes() == b"undeletable"
    assert error.value.details["reason"] == "source_removal_failed"
    assert error.value.details["source_safety"] == "redundant_verified_copies"
    assert destination.read_bytes() == b"undeletable"
    assert _stages(state)[-1] == "terminal"


@pytest.fixture()
def posix_source_removal(monkeypatch: pytest.MonkeyPatch) -> None:
    """Exercise the POSIX removal everywhere; ``os.rename`` never replaces on Windows."""
    monkeypatch.setattr(verified_transfer, "_deletes_through_a_handle", lambda: False)
    if os.name == "nt":
        monkeypatch.setattr(verified_transfer, "_rename_no_replace", os.rename)


@pytest.mark.usefixtures("posix_source_removal")
def test_posix_same_volume_move_keeps_the_original_until_the_commit_is_durable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A crash right before the commit record must find the original in place."""
    state = tmp_path / "state"
    source = tmp_path / "source.bin"
    destination = tmp_path / "sorted" / "destination.bin"
    source.write_bytes(b"not journalled yet")
    action = _move_action(source, destination)
    real_record = DurableActionJournal.record

    def crash(self: DurableActionJournal, action_id: str, stage: Any, **kwargs: Any) -> Any:
        if stage == "committed":
            raise KeyboardInterrupt("power loss before the commit record")
        return real_record(self, action_id, stage, **kwargs)

    journal = _journal(state, action)
    monkeypatch.setattr(DurableActionJournal, "record", crash)
    with pytest.raises(KeyboardInterrupt):
        execute_transfer(action, journal=journal)
    journal.close()

    assert _stages(state)[-1] == "committing"
    assert source.read_bytes() == destination.read_bytes() == b"not journalled yet"


@pytest.mark.usefixtures("posix_source_removal")
def test_posix_same_volume_move_removes_only_the_source_name(tmp_path: Path) -> None:
    state = tmp_path / "state"
    source = tmp_path / "source.bin"
    destination = tmp_path / "sorted" / "destination.bin"
    source.write_bytes(b"one inode, two names")
    action = _move_action(source, destination)

    with _journal(state, action) as journal:
        result = execute_transfer(action, journal=journal)

    assert result.source_removed is True
    assert not source.exists()
    assert [path.name for path in destination.parent.iterdir()] == ["destination.bin"]
    assert destination.read_bytes() == b"one inode, two names"


@pytest.mark.parametrize("raced", ["source", "destination"])
@pytest.mark.usefixtures("posix_source_removal")
def test_posix_same_volume_move_puts_back_a_file_it_did_not_publish(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, raced: str
) -> None:
    state = tmp_path / "state"
    source = tmp_path / "source.bin"
    destination = tmp_path / "sorted" / "destination.bin"
    source.write_bytes(b"authorized")
    action = _move_action(source, destination)
    rename = verified_transfer._rename_no_replace
    changed = False

    def replace_first(origin: Path, target: Path) -> None:
        nonlocal changed
        if not changed:
            changed = True
            swapped = source if raced == "source" else destination
            swapped.unlink()
            swapped.write_bytes(b"somebody else")
        rename(origin, target)

    monkeypatch.setattr(verified_transfer, "_rename_no_replace", replace_first)

    with _journal(state, action) as journal, pytest.raises(IntegrityTransferError) as error:
        execute_transfer(action, journal=journal)

    assert error.value.details["reason"] == "source_or_destination_drift_before_unlink"
    kept = {"source": source, "destination": destination}
    assert kept.pop(raced).read_bytes() == b"somebody else"
    assert next(iter(kept.values())).read_bytes() == b"authorized"
    assert list(destination.parent.glob(".*ms-stage-*")) == []


def test_revalidated_pair_ignores_unreliable_ctime_difference(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = tmp_path / "source.bin"
    destination = tmp_path / "destination.bin"
    source.write_bytes(b"verified source")
    destination.write_bytes(b"verified source")
    expected_sha256 = hashlib.sha256(source.read_bytes()).hexdigest()
    real_lstat = Path.lstat

    def ctime_differs(path: Path, *args: Any, **kwargs: Any) -> Any:
        observed = real_lstat(path, *args, **kwargs)
        if path != source:
            return observed
        return SimpleNamespace(
            st_mode=observed.st_mode,
            st_dev=observed.st_dev,
            st_ino=observed.st_ino,
            st_size=observed.st_size,
            st_mtime_ns=observed.st_mtime_ns,
            st_ctime_ns=observed.st_ctime_ns + 1,
        )

    monkeypatch.setattr(Path, "lstat", ctime_differs)

    if os.name == "nt":
        unlink_revalidated_pair(
            source,
            destination,
            expected_sha256=expected_sha256,
            expected_size_bytes=source.stat().st_size,
        )
        assert not source.exists()
    else:
        with pytest.raises(IntegrityTransferError) as error:
            unlink_revalidated_pair(
                source,
                destination,
                expected_sha256=expected_sha256,
                expected_size_bytes=source.stat().st_size,
            )
        assert error.value.details["reason"] == "destination_protection_unavailable"
        assert source.read_bytes() == b"verified source"
    assert destination.read_bytes() == b"verified source"


def test_unsupported_timestamp_updates_become_warnings(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stage = tmp_path / "stage.bin"
    stage.write_bytes(b"stage")
    requested = FilesystemMetadataSnapshot(
        size_bytes=5,
        mtime_ns=1,
        atime_ns=1,
    )

    def unsupported(*_args: Any, **_kwargs: Any) -> None:
        raise NotImplementedError

    monkeypatch.setattr(verified_transfer, "_set_timestamps", unsupported)

    assert verified_transfer._apply_supported_metadata(stage, requested) == (
        "timestamps:NotImplementedError:None",
    )


def test_source_rewritten_while_destination_is_revalidated_survives_unlink(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The final source check must be the last read before unlink.

    Checking the source first leaves a full destination-hash window in which
    replacement bytes can acquire the already-authorized path and then be
    deleted. This mutation forces that exact interleaving.
    """
    state = tmp_path / "state"
    source = tmp_path / "source.bin"
    destination = tmp_path / "sorted" / "destination.bin"
    source.write_bytes(b"authorized-old")
    action = _move_action(source, destination)
    monkeypatch.setattr(verified_transfer, "_same_volume", lambda *_: False)
    original_revalidate = verified_transfer.revalidate_sha256

    def rewrite_during_destination_check(path: Path, **kwargs: object) -> tuple[str, int]:
        if path == destination:
            source.write_bytes(b"new user bytes")
        return original_revalidate(path, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(verified_transfer, "revalidate_sha256", rewrite_during_destination_check)

    with _journal(state, action) as journal:
        with pytest.raises(IntegrityTransferError):
            execute_transfer(action, journal=journal)

    assert source.read_bytes() == b"new user bytes"
    assert destination.read_bytes() == b"authorized-old"
    assert _stages(state)[-1] == "terminal"


def test_source_rewritten_after_final_hash_callback_survives_unlink(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Validation cannot return to a caller that still owns the unlink."""
    source = tmp_path / "source.bin"
    destination = tmp_path / "sorted" / "destination.bin"
    source.write_bytes(b"authorized-old")
    action = _move_action(source, destination)
    monkeypatch.setattr(verified_transfer, "_same_volume", lambda *_: False)
    original_hash = verified_transfer._hash_open_source

    def rewrite_after_hash(handle: object) -> tuple[str, int]:
        observed = original_hash(handle)  # type: ignore[arg-type]
        source.write_bytes(b"new user bytes")
        return observed

    monkeypatch.setattr(verified_transfer, "_hash_open_source", rewrite_after_hash)

    with pytest.raises(IntegrityTransferError, match="changed"):
        execute_transfer(action)

    # Windows excludes the competing write; POSIX observes and refuses it.
    assert source.read_bytes() == (b"authorized-old" if os.name == "nt" else b"new user bytes")
    assert destination.read_bytes() == b"authorized-old"


def test_interrupted_move_leaves_a_recoverable_journal_and_both_copies(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    state = tmp_path / "state"
    source = tmp_path / "source.bin"
    destination = tmp_path / "sorted" / "destination.bin"
    source.write_bytes(b"power loss")
    action = _move_action(source, destination)

    def crash(*_args: object, **_kwargs: object) -> None:
        raise KeyboardInterrupt("power loss after commit")

    journal = _journal(state, action)
    monkeypatch.setattr(verified_transfer, "_same_volume", lambda *_args: False)
    monkeypatch.setattr(verified_transfer, "_remove_verified_source", crash)
    with pytest.raises(KeyboardInterrupt):
        execute_transfer(action, journal=journal)
    journal.close()  # the process died before any terminal record

    stored = read_journal(journal.path)
    assert stored.state == "active"
    assert [entry.stage for entry in stored.entries][-1] == "source_removing"
    assert source.read_bytes() == b"power loss"
    assert destination.read_bytes() == b"power loss"


# ------------------------------------------------------------------ #
# Environment defenses                                                 #
# ------------------------------------------------------------------ #


def test_case_aliased_endpoints_are_refused_as_the_same_file(tmp_path: Path) -> None:
    source = tmp_path / "Photo.JPG"
    source.write_bytes(b"one copy only")
    alias = tmp_path / "photo.jpg"
    if not alias.exists():
        pytest.skip("case-insensitive filesystem required")

    with pytest.raises(IntegrityTransferError) as error:
        execute_transfer(_move_action(source, alias))

    assert error.value.details["reason"] == "same_path"
    assert source.read_bytes() == b"one copy only"


def test_hard_linked_alias_is_refused_as_the_same_file(tmp_path: Path) -> None:
    source = tmp_path / "source.bin"
    alias = tmp_path / "alias.bin"
    source.write_bytes(b"one inode")
    os.link(source, alias)

    with pytest.raises(IntegrityTransferError) as error:
        execute_transfer(_move_action(source, alias))

    assert error.value.details["reason"] == "same_path"
    assert source.read_bytes() == b"one inode"


def test_full_destination_volume_is_refused_before_writing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = tmp_path / "source.bin"
    destination = tmp_path / "sorted" / "destination.bin"
    source.write_bytes(b"too big for this volume")
    action = _action(source, destination)
    usage = shutil.disk_usage(tmp_path)
    monkeypatch.setattr(
        verified_transfer.shutil,  # type: ignore[attr-defined]  # monkeypatching a module attribute the module imported but does not re-export
        "disk_usage",
        lambda _path: shutil._ntuple_diskusage(usage.total, usage.used, 1),
    )

    with pytest.raises(IntegrityTransferError) as error:
        execute_transfer(action)

    assert error.value.details["reason"] == "insufficient_space"
    assert error.value.details["required_bytes"] == action.expected_size_bytes
    assert destination.exists() is False
    assert list(tmp_path.glob("sorted/.*ms-stage-*")) == []


@pytest.mark.parametrize(
    "error_number,expected_reason",
    [
        (errno.ENOSPC, "insufficient_space"),
        (errno.EACCES, "permission_denied"),
        (errno.EROFS, "destination_read_only"),
        (errno.ENAMETOOLONG, "path_too_long"),
        (errno.EBUSY, "resource_locked"),
        (errno.EIO, "volume_unavailable"),
        (errno.ELOOP, "unsafe_path_link"),
    ],
)
def test_environment_failures_get_stable_diagnostic_reasons(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    error_number: int,
    expected_reason: str,
) -> None:
    source = tmp_path / "source.bin"
    destination = tmp_path / "sorted" / "destination.bin"
    source.write_bytes(b"environment failure")
    action = _action(source, destination)
    real_open = Path.open

    def failing_open(path: Path, mode: str = "r", *args: object, **kwargs: object) -> Any:
        if mode == "xb":
            raise OSError(error_number, os.strerror(error_number))
        return real_open(path, mode, *args, **kwargs)  # type: ignore[call-overload]  # forwarding a caller's *args to an overloaded builtin

    monkeypatch.setattr(Path, "open", failing_open)

    with pytest.raises(IntegrityTransferError) as error:
        execute_transfer(action)

    assert error.value.details["reason"] == expected_reason
    assert error.value.details["phase"] == "staging"
    assert error.value.details["source_safety"] == "source_retained"
    assert source.read_bytes() == b"environment failure"
    assert destination.exists() is False


def test_windows_sharing_violation_is_reported_as_a_lock(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = tmp_path / "source.bin"
    destination = tmp_path / "sorted" / "destination.bin"
    source.write_bytes(b"antivirus holds this open")
    real_open = Path.open

    def locked_open(path: Path, mode: str = "r", *args: object, **kwargs: object) -> Any:
        if mode == "xb":
            locked = OSError(errno.EACCES, "sharing violation", None, 32)
            if sys.platform != "win32":
                locked.winerror = 32  # type: ignore[attr-defined]
            raise locked
        return real_open(path, mode, *args, **kwargs)  # type: ignore[call-overload]  # forwarding a caller's *args to an overloaded builtin

    monkeypatch.setattr(Path, "open", locked_open)

    with pytest.raises(IntegrityTransferError) as error:
        execute_transfer(_action(source, destination))

    assert error.value.details["reason"] == "resource_locked"


def test_stage_name_stays_short_for_long_destination_names(tmp_path: Path) -> None:
    source = tmp_path / "source.bin"
    destination = tmp_path / ("a" * 180 + ".bin")
    source.write_bytes(b"long name")

    staged = stage_verified_copy(_action(source, destination))

    assert len(staged.stage_path.name) < 48
    assert len(staged.stage_path.name) < len(destination.name)
    staged.stage_path.unlink()


def test_unusable_destination_parent_is_reported_before_staging(tmp_path: Path) -> None:
    source = tmp_path / "source.bin"
    blocker = tmp_path / "not-a-directory"
    source.write_bytes(b"blocked")
    blocker.write_bytes(b"I am a file")

    with pytest.raises(IntegrityTransferError) as error:
        execute_transfer(_action(source, blocker / "destination.bin"))

    assert error.value.details["reason"] == "destination_parent_unusable"
    assert source.read_bytes() == b"blocked"


@pytest.mark.parametrize("refusals", [4, 99])
def test_a_reviewed_manifest_retries_locked_stages_at_its_end(
    tmp_path: Path, locked_stage: dict[str, int], refusals: int
) -> None:
    source = tmp_path / "source.bin"
    source.write_bytes(b"held by a scanner")
    manifest = _manifest(_action(source, tmp_path / "sorted" / "destination.bin"))
    locked_stage["left"] = refusals

    (result,) = execute_manifest(manifest, state_root=tmp_path / "state", protected_roots=())

    cleaned = refusals == 4
    assert (result.leftover_stage is None) is cleaned
    assert (result.warnings == ()) is cleaned
    assert result.destination_path.read_bytes() == b"held by a scanner"
