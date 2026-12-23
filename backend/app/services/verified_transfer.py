"""Content-verified staged copy, atomic commit, and move protocols.

Two entry points share one contract. :func:`execute_transfer` runs an authorized
:class:`MutationManifestAction` and additionally proves that the bytes on disk
still match the hash the plan was built from. :func:`transfer_path` serves
callers that have no manifest yet; it proves the weaker but still cryptographic
statement that the destination holds exactly the bytes read from a source that
did not change while it was read. Neither entry point accepts size equality as
evidence, and neither removes a source before the destination is verified and
the commit is durably journalled.
"""

from __future__ import annotations

import contextlib
import errno
import hashlib
import os
import shutil
import stat
import sys
import time
import uuid
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, BinaryIO, Literal, NoReturn

from app.core.action_journal import DurableActionJournal
from app.core.exceptions import IntegrityTransferError
from app.core.integrity import (
    ActionStage,
    FilesystemMetadataSnapshot,
    IntegrityEvidence,
    MutationManifestAction,
    SourceSafetyState,
    utc_now,
)
from app.core.paths import paths_refer_to_same_file

TRANSFER_CHUNK_BYTES = 1024 * 1024
ProgressCallback = Callable[[int, int], None]

CommitMethod = Literal["atomic_rename", "staged_atomic_promote"]
TransferProtocol = Literal[
    "same_volume_link",
    "staged_atomic_promote",
]
IntegritySource = Literal["measured", "revalidated_identity", "same_inode"]
_PUBLISHED_STAGES: tuple[ActionStage, ...] = ("committed", "journal_durable")

#: Waits between attempts to remove a published stage. Virus scanners and
#: indexers usually let go of a new file within a second.
_STAGE_CLEANUP_DELAYS: tuple[float, ...] = (0.05, 0.2, 0.75)
#: Prefix of the warning on a verified placement whose stage is still there.
LEFTOVER_STAGE_WARNING = "leftover_stage"
STAGED_TRANSFER_KINDS = frozenset({"copy", "move", "quarantine", "restore", "replace"})

#: Errno values that mean "this filesystem cannot publish atomically without
#: clobbering", as opposed to a genuine I/O failure that must propagate.
_ATOMIC_UNAVAILABLE_ERRNOS = frozenset(
    value
    for value in (
        errno.EXDEV,
        errno.EPERM,
        errno.EACCES,
        errno.EINVAL,
        errno.ENOSYS,
        getattr(errno, "ENOTSUP", None),
        getattr(errno, "EOPNOTSUPP", None),
        getattr(errno, "EMLINK", None),
    )
    if value is not None
)

#: Environment failures a user can act on, mapped to stable diagnostic reasons.
#: Anything unmapped stays ``transfer_io_error`` rather than being guessed at.
_OS_ERROR_REASONS: dict[int, str] = {
    value: reason
    for value, reason in (
        (errno.ENOSPC, "insufficient_space"),
        (getattr(errno, "EDQUOT", None), "quota_exceeded"),
        (errno.EACCES, "permission_denied"),
        (errno.EPERM, "permission_denied"),
        (errno.EROFS, "destination_read_only"),
        (errno.ENAMETOOLONG, "path_too_long"),
        (errno.ELOOP, "unsafe_path_link"),
        (errno.EBUSY, "resource_locked"),
        (getattr(errno, "ETXTBSY", None), "resource_locked"),
        (errno.EAGAIN, "resource_locked"),
        (errno.EIO, "volume_unavailable"),
        (errno.ENODEV, "volume_unavailable"),
        (errno.ENXIO, "volume_unavailable"),
        (getattr(errno, "ESTALE", None), "volume_unavailable"),
        (getattr(errno, "EREMOTEIO", None), "volume_unavailable"),
        (errno.ENOENT, "path_disappeared"),
        (errno.ENOTDIR, "destination_parent_unusable"),
        (errno.EISDIR, "destination_parent_unusable"),
        (errno.EMFILE, "resource_exhausted"),
        (errno.ENFILE, "resource_exhausted"),
    )
    if value is not None
}

#: Windows reports antivirus and backup-agent locks through ``winerror`` rather
#: than a distinctive errno: sharing violation, lock violation, and delete
#: pending on a handle another process still holds.
_WINDOWS_LOCK_ERRORS = frozenset({32, 33, 1224})
_WINDOWS_PATH_LENGTH_ERRORS = frozenset({206, 3})


@dataclass(frozen=True)
class StagedTransfer:
    action_id: str
    source_path: Path
    stage_path: Path
    destination_path: Path
    integrity: IntegrityEvidence
    requested_metadata: FilesystemMetadataSnapshot
    observed_metadata: FilesystemMetadataSnapshot
    metadata_warnings: tuple[str, ...]


@dataclass(frozen=True)
class CommittedTransfer:
    staged: StagedTransfer
    destination_path: Path
    commit_method: CommitMethod = "staged_atomic_promote"
    #: The stage, if its name could not be removed after publication.
    leftover_stage: Path | None = None


@dataclass(frozen=True)
class TransferResult:
    """The auditable outcome of one completed transfer."""

    action_id: str
    source_path: Path
    destination_path: Path
    protocol: TransferProtocol
    commit_method: CommitMethod
    integrity: IntegrityEvidence | None
    integrity_source: IntegritySource
    source_safety: SourceSafetyState
    source_removed: bool
    requested_metadata: FilesystemMetadataSnapshot
    observed_metadata: FilesystemMetadataSnapshot
    warnings: tuple[str, ...] = ()
    reduced_guarantee: str | None = None
    #: A redundant second name of the published file that is still held open.
    leftover_stage: Path | None = None


@dataclass(frozen=True)
class _TransferRequest:
    """What both entry points agree on before any byte is touched."""

    action_id: str
    source: Path
    destination: Path
    removes_source: bool
    expected_sha256: str | None = None
    expected_size_bytes: int | None = None
    expected_metadata: FilesystemMetadataSnapshot | None = None
    expected_file_id: str | None = None

    @property
    def is_authorized(self) -> bool:
        return self.expected_sha256 is not None


# ---------------------------------------------------------------------- #
# Hashing and staging                                                      #
# ---------------------------------------------------------------------- #


def stream_sha256(
    path: Path,
    *,
    chunk_bytes: int = TRANSFER_CHUNK_BYTES,
    on_progress: ProgressCallback | None = None,
) -> tuple[str, int]:
    """Hash a regular file with bounded memory."""
    if chunk_bytes < 4096:
        raise ValueError("hash chunk size must be at least 4096 bytes")
    digest = hashlib.sha256()
    size = 0
    expected_size = path.stat().st_size
    with _open_regular_source(path) as handle:
        while chunk := handle.read(chunk_bytes):
            digest.update(chunk)
            size += len(chunk)
            if on_progress is not None:
                on_progress(size, max(size, expected_size))
    return digest.hexdigest(), size


def revalidate_sha256(
    path: Path,
    *,
    expected_sha256: str | None = None,
    on_progress: ProgressCallback | None = None,
) -> tuple[str, int]:
    """Measure complete bytes and reject a file that changes during the read."""
    request = _TransferRequest(
        action_id=f"validate-{uuid.uuid4().hex}",
        source=path,
        destination=path.with_name(f".{path.name}.validation-only"),
        removes_source=False,
        expected_sha256=expected_sha256,
        expected_size_bytes=None,
    )
    before = _snapshot_source(request, path)
    observed_sha256, observed_size = stream_sha256(path, on_progress=on_progress)
    _assert_source_unchanged(request, path, before)
    if expected_sha256 is not None and observed_sha256 != expected_sha256:
        raise _error(
            request,
            "source_drift",
            "Current content no longer matches the reviewed digest.",
            observed_size=observed_size,
            observed_sha256=observed_sha256,
        )
    return observed_sha256, observed_size


def stage_verified_copy(
    action: MutationManifestAction,
    *,
    on_progress: ProgressCallback | None = None,
) -> StagedTransfer:
    """Copy an authorized source to a private destination-directory stage.

    The source is hashed while copying, the staged file is flushed and fsynced,
    and the closed stage is hashed independently. The visible final path is not
    created by this function.
    """
    return _stage_copy(_request_from_action(action), on_progress=on_progress)


def stage_measured_copy(
    source: Path,
    destination: Path,
    *,
    action_id: str,
    on_progress: ProgressCallback | None = None,
) -> StagedTransfer:
    """Stage a copy whose integrity contract is measured rather than authorized.

    Used by callers that have no plan-time hash. The staged bytes are still
    hashed twice — once while reading the source, once by rereading the closed
    stage — and the source must be unchanged across the whole read.
    """
    return _stage_copy(
        _TransferRequest(
            action_id=action_id,
            source=source,
            destination=destination,
            removes_source=False,
        ),
        on_progress=on_progress,
    )


def _stage_copy(
    request: _TransferRequest,
    *,
    on_progress: ProgressCallback | None,
) -> StagedTransfer:
    source = request.source
    destination = request.destination
    _prepare_destination_directory(request)
    if destination.exists() or destination.is_symlink():
        raise _error(request, "destination_exists", "Destination already exists.")

    before = _snapshot_source(request, source)
    requested_metadata = request.expected_metadata or _metadata_snapshot_of(before)
    _require_free_space(request, before.st_size)
    stage = _stage_path(destination, request.action_id)
    copied_digest = hashlib.sha256()
    copied_bytes = 0
    try:
        with (
            _guard(request, "staging"),
            _open_regular_source(source) as source_handle,
            stage.open("xb") as stage_handle,
        ):
            copied_bytes = _copy_and_hash(
                source_handle,
                stage_handle,
                request.expected_size_bytes if request.expected_size_bytes is not None else 0,
                copied_digest,
                on_progress,
            )
            stage_handle.flush()
            os.fsync(stage_handle.fileno())

        source_digest = copied_digest.hexdigest()
        if request.is_authorized and (
            copied_bytes != request.expected_size_bytes or source_digest != request.expected_sha256
        ):
            raise _error(
                request,
                "source_drift",
                "Source content no longer matches the authorized manifest.",
                observed_size=copied_bytes,
                observed_sha256=source_digest,
            )
        _assert_source_unchanged(request, source, before)

        with _guard(request, "integrity_verifying"):
            stage_digest, stage_size = stream_sha256(stage)
        if stage_digest != source_digest or stage_size != copied_bytes:
            raise _error(
                request,
                "stage_hash_mismatch",
                "Staged content failed independent integrity verification.",
                observed_size=stage_size,
                observed_sha256=stage_digest,
            )

        warnings = _apply_supported_metadata(stage, requested_metadata)
        with _guard(request, "metadata_applying"):
            observed_metadata = _metadata_snapshot(stage)
        integrity = IntegrityEvidence(
            expected_sha256=request.expected_sha256 or source_digest,
            observed_source_sha256=source_digest,
            observed_result_sha256=stage_digest,
            expected_size_bytes=(
                request.expected_size_bytes
                if request.expected_size_bytes is not None
                else copied_bytes
            ),
            observed_source_size_bytes=copied_bytes,
            observed_result_size_bytes=stage_size,
            verified=True,
            verified_at=utc_now(),
        )
        return StagedTransfer(
            action_id=request.action_id,
            source_path=source,
            stage_path=stage,
            destination_path=destination,
            integrity=integrity,
            requested_metadata=requested_metadata,
            observed_metadata=observed_metadata,
            metadata_warnings=warnings,
        )
    except BaseException:
        # BaseException, not Exception: a KeyboardInterrupt or SystemExit during
        # the copy must not leave an unverified stage behind either. The stage
        # was never published and the source is untouched, so removing it loses
        # nothing.
        stage.unlink(missing_ok=True)
        raise


# ---------------------------------------------------------------------- #
# Committing                                                               #
# ---------------------------------------------------------------------- #


def commit_staged_no_replace(
    staged: StagedTransfer,
    *,
    on_published: Callable[[], None] | None = None,
) -> CommittedTransfer:
    """Atomically publish a verified stage without replacing an existing path.

    A same-directory hard link is an atomic no-clobber publication on supported
    filesystems. Unsupported filesystems fail closed rather than falling back to
    a check followed by a replacement race.

    The transfer has succeeded once the destination is durable. *on_published*
    records that before the stage name is cleaned up, so a scanner holding the
    stage open can delay the cleanup but never turn a published file into a
    reported failure.
    """
    stage = staged.stage_path
    destination = staged.destination_path
    _require_intact_stage(staged)
    if destination.exists() or destination.is_symlink():
        raise IntegrityTransferError(
            "Destination changed after staging; nothing was replaced.",
            reason="destination_changed",
            action_id=staged.action_id,
            destination_path=str(destination),
            source_safety="source_retained",
        )
    try:
        os.link(stage, destination, follow_symlinks=False)
    except FileExistsError as exc:
        raise IntegrityTransferError(
            "Destination appeared during commit; nothing was replaced.",
            reason="destination_changed",
            action_id=staged.action_id,
            destination_path=str(destination),
            source_safety="source_retained",
        ) from exc
    except OSError as exc:
        if exc.errno in _ATOMIC_UNAVAILABLE_ERRNOS:
            raise IntegrityTransferError(
                "Atomic no-replace publication is unavailable on this filesystem.",
                reason="atomic_commit_unavailable",
                action_id=staged.action_id,
                stage_path=str(stage),
                source_safety="source_retained",
                os_error=exc.errno,
            ) from exc
        raise

    _fsync_directory(destination.parent)
    if on_published is not None:
        on_published()
    removed = remove_published_stage(stage, destination)
    return CommittedTransfer(
        staged=staged,
        destination_path=destination,
        leftover_stage=None if removed else stage,
    )


def commit_staged(
    staged: StagedTransfer,
    *,
    on_published: Callable[[], None] | None = None,
) -> CommittedTransfer:
    """Publish a verified stage atomically, failing closed when unsupported."""
    return commit_staged_no_replace(staged, on_published=on_published)


def remove_published_stage(
    stage: Path,
    destination: Path,
    *,
    delays: Sequence[float] = _STAGE_CLEANUP_DELAYS,
) -> bool:
    """Remove the stage name of a published file; True once it is gone.

    Only a stage whose bytes the destination also holds is removed. If the
    destination was replaced meanwhile, the stage may be the last verified copy.
    """
    for delay in (*delays, None):
        try:
            # Two names of one file, unless a network share invents file ids.
            if not os.path.samestat(stage.lstat(), destination.lstat()) and (
                stream_sha256(stage) != stream_sha256(destination)
            ):
                return False
            stage.unlink()
        except FileNotFoundError:
            return not os.path.lexists(stage)
        except (OSError, IntegrityTransferError):
            if delay is not None:
                time.sleep(delay)
            continue
        with contextlib.suppress(OSError):
            _fsync_directory(stage.parent)
        return True
    return False


# ---------------------------------------------------------------------- #
# Whole transfers                                                          #
# ---------------------------------------------------------------------- #


def execute_transfer(
    action: MutationManifestAction,
    *,
    journal: DurableActionJournal | None = None,
    on_progress: ProgressCallback | None = None,
    rehash_source: bool = False,
) -> TransferResult:
    """Run an authorized manifest action through the protocol its volumes support.

    A move whose destination shares the source volume is published by adding a
    second name for the same content after a fresh full-content digest. Every
    other transfer hashes while staging, verifies, and commits a copy. In both
    cases the source is removed only after the destination is verified and the
    commit is durably journalled.
    """
    return _run(
        _request_from_action(action),
        journal=journal,
        on_progress=on_progress,
        rehash_source=(rehash_source or action.effects.source == "remove_after_verification"),
    )


def transfer_path(
    source: Path,
    destination: Path,
    *,
    move: bool,
    action_id: str | None = None,
    journal: DurableActionJournal | None = None,
    on_progress: ProgressCallback | None = None,
    expected_sha256: str | None = None,
    expected_size_bytes: int | None = None,
) -> TransferResult:
    """Copy or move a file under a measured or frozen identity contract."""
    if (expected_sha256 is None) != (expected_size_bytes is None):
        raise ValueError("an expected digest and size must be supplied together")
    return _run(
        _TransferRequest(
            action_id=action_id or uuid.uuid4().hex,
            source=source,
            destination=destination,
            removes_source=move,
            expected_sha256=expected_sha256,
            expected_size_bytes=expected_size_bytes,
        ),
        journal=journal,
        on_progress=on_progress,
        rehash_source=move,
    )


def _run(
    request: _TransferRequest,
    *,
    journal: DurableActionJournal | None,
    on_progress: ProgressCallback | None,
    rehash_source: bool,
) -> TransferResult:
    _validate_request_paths(request)
    _record(journal, request, "authorized", "source_retained")
    _prepare_destination_directory(request)

    if request.removes_source and _same_volume(request.source, request.destination.parent):
        return _transfer_same_volume(
            request,
            journal=journal,
            rehash_source=rehash_source,
            on_progress=on_progress,
        )
    return _transfer_staged(request, journal=journal, on_progress=on_progress)


def _transfer_same_volume(
    request: _TransferRequest,
    *,
    journal: DurableActionJournal | None,
    rehash_source: bool,
    on_progress: ProgressCallback | None,
) -> TransferResult:
    source = request.source
    destination = request.destination
    if destination.exists() or destination.is_symlink():
        raise _error(request, "destination_exists", "Destination already exists.")
    before = _snapshot_source(request, source)
    requested_metadata = request.expected_metadata or _metadata_snapshot_of(before)

    integrity_source: IntegritySource = (
        "revalidated_identity" if request.is_authorized else "same_inode"
    )
    observed_hash: str | None = None
    observed_size: int | None = None
    if rehash_source:
        observed_hash, observed_size = stream_sha256(source, on_progress=on_progress)
        if request.is_authorized and (
            observed_hash != request.expected_sha256 or observed_size != request.expected_size_bytes
        ):
            raise _error(
                request,
                "source_drift",
                "Source content no longer matches the authorized manifest.",
                observed_size=observed_size,
                observed_sha256=observed_hash,
            )
        _assert_source_unchanged(request, source, before)
        integrity_source = "measured"
    integrity = _identity_evidence(
        request,
        observed_sha256=observed_hash,
        observed_size_bytes=observed_size,
    )
    _record(journal, request, "integrity_verified", "source_verified", integrity=integrity)

    _record(journal, request, "committing", "source_verified")
    with _guard(request, "committing"):
        protocol, commit_method, reduced = _publish_same_volume(request)
    after = destination.stat()
    if after.st_size != before.st_size or (
        before.st_ino and after.st_ino and after.st_ino != before.st_ino
    ):
        raise _error(
            request,
            "destination_identity_mismatch",
            "Published destination does not match the verified source identity.",
        )
    _fsync_directory(destination.parent)
    # Both names exist until the commit is durable, on every platform. Moving the
    # name in one step would take the original away before any record said so.
    _record(journal, request, "committed", "redundant_verified_copies", integrity=integrity)
    _record(journal, request, "journal_durable", "redundant_verified_copies", integrity=integrity)

    warnings: list[str] = []
    if reduced is not None:
        warnings.append(reduced)
    _record(journal, request, "source_removing", "redundant_verified_copies")
    if _deletes_through_a_handle():
        _remove_verified_source(
            request,
            journal=journal,
            warnings=warnings,
            authorized_sha256=integrity.expected_sha256 if integrity is not None else None,
            authorized_size_bytes=integrity.expected_size_bytes if integrity is not None else None,
        )
    else:
        _remove_linked_source_name(request, before, journal=journal)
    _record(journal, request, "source_removed", "destination_verified", integrity=integrity)
    _record(journal, request, "terminal", "destination_verified", integrity=integrity)
    return TransferResult(
        action_id=request.action_id,
        source_path=source,
        destination_path=destination,
        protocol=protocol,
        commit_method=commit_method,
        integrity=integrity,
        integrity_source=integrity_source,
        source_safety="destination_verified",
        source_removed=True,
        requested_metadata=requested_metadata,
        observed_metadata=_metadata_snapshot(destination),
        warnings=tuple(warnings),
        reduced_guarantee=reduced,
    )


def _transfer_staged(
    request: _TransferRequest,
    *,
    journal: DurableActionJournal | None,
    on_progress: ProgressCallback | None,
) -> TransferResult:
    _record(journal, request, "staging", "source_retained")
    staged = _stage_copy(request, on_progress=on_progress)
    staged_stages: tuple[ActionStage, ...] = ("staged", "integrity_verified")
    for stage in staged_stages:
        _record(
            journal,
            request,
            stage,
            "source_retained",
            staged_path=staged.stage_path,
            integrity=staged.integrity,
        )
    _record(journal, request, "committing", "source_retained", staged_path=staged.stage_path)
    published = False

    def record_publication() -> None:
        nonlocal published
        published = True
        for stage in _PUBLISHED_STAGES:
            _record(
                journal,
                request,
                stage,
                "redundant_verified_copies",
                integrity=staged.integrity,
            )

    try:
        with _guard(request, "committing"):
            committed = commit_staged(staged, on_published=record_publication)
    except BaseException:
        if not published:
            # Nothing is visible yet and the source is untouched. A stage that
            # cannot be removed must not replace the reason the commit failed.
            with contextlib.suppress(OSError):
                staged.stage_path.unlink(missing_ok=True)
        raise
    protocol: TransferProtocol = "staged_atomic_promote"
    reduced = None

    warnings = list(staged.metadata_warnings)
    if reduced is not None:
        warnings.append(reduced)
    if committed.leftover_stage is not None:
        warnings.append(f"{LEFTOVER_STAGE_WARNING}:{committed.leftover_stage.name}")
    if not request.removes_source:
        _record(
            journal,
            request,
            "terminal",
            "redundant_verified_copies",
            integrity=staged.integrity,
        )
        return TransferResult(
            action_id=request.action_id,
            source_path=request.source,
            destination_path=committed.destination_path,
            protocol=protocol,
            commit_method=committed.commit_method,
            integrity=staged.integrity,
            integrity_source="measured",
            source_safety="redundant_verified_copies",
            source_removed=False,
            requested_metadata=staged.requested_metadata,
            observed_metadata=staged.observed_metadata,
            warnings=tuple(warnings),
            reduced_guarantee=reduced,
            leftover_stage=committed.leftover_stage,
        )

    _record(journal, request, "source_removing", "redundant_verified_copies")
    _remove_verified_source(
        request,
        journal=journal,
        warnings=warnings,
        authorized_sha256=staged.integrity.expected_sha256,
        authorized_size_bytes=staged.integrity.expected_size_bytes,
    )
    _record(journal, request, "source_removed", "destination_verified", integrity=staged.integrity)
    _record(journal, request, "terminal", "destination_verified", integrity=staged.integrity)
    return TransferResult(
        action_id=request.action_id,
        source_path=request.source,
        destination_path=committed.destination_path,
        protocol=protocol,
        commit_method=committed.commit_method,
        integrity=staged.integrity,
        integrity_source="measured",
        source_safety="destination_verified",
        source_removed=True,
        requested_metadata=staged.requested_metadata,
        observed_metadata=staged.observed_metadata,
        warnings=tuple(warnings),
        reduced_guarantee=reduced,
        leftover_stage=committed.leftover_stage,
    )


def _publish_same_volume(
    request: _TransferRequest,
) -> tuple[TransferProtocol, CommitMethod, str | None]:
    source = request.source
    destination = request.destination
    try:
        os.link(source, destination, follow_symlinks=False)
    except FileExistsError as exc:
        raise _error(
            request,
            "destination_changed",
            "Destination appeared during commit; nothing was replaced.",
        ) from exc
    except OSError as exc:
        if exc.errno in _ATOMIC_UNAVAILABLE_ERRNOS:
            raise _error(
                request,
                "atomic_commit_unavailable",
                "Atomic no-replace publication is unavailable on this filesystem.",
                os_error=exc.errno,
            ) from exc
        raise
    else:
        return "same_volume_link", "atomic_rename", None


def _rename_no_replace(source: Path, destination: Path) -> None:
    """Move a name atomically without a check-then-replace or unlink window."""
    import ctypes

    library = ctypes.CDLL(None, use_errno=True)
    result: int
    if sys.platform == "darwin":
        rename = getattr(library, "renamex_np", None)
        if rename is None:
            raise OSError(errno.ENOTSUP, "Atomic no-replace rename is unavailable")
        rename.argtypes = (ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint)
        rename.restype = ctypes.c_int
        result = rename(os.fsencode(source), os.fsencode(destination), 4)  # RENAME_EXCL
    elif sys.platform.startswith("linux"):
        rename = getattr(library, "renameat2", None)
        if rename is None:
            raise OSError(errno.ENOTSUP, "Atomic no-replace rename is unavailable")
        rename.argtypes = (
            ctypes.c_int,
            ctypes.c_char_p,
            ctypes.c_int,
            ctypes.c_char_p,
            ctypes.c_uint,
        )
        rename.restype = ctypes.c_int
        result = rename(-100, os.fsencode(source), -100, os.fsencode(destination), 1)
    else:
        raise OSError(errno.ENOTSUP, "Atomic no-replace rename is unavailable")
    if result:
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code), str(destination))


def _deletes_through_a_handle() -> bool:
    """Whether a proven file can be held against writers and then deleted."""
    return os.name == "nt"


def _remove_linked_source_name(
    request: _TransferRequest,
    before: os.stat_result,
    *,
    journal: DurableActionJournal | None,
) -> None:
    """Drop the source name of content already published as a second hard link.

    POSIX cannot lock a pathname, so checking the source and then unlinking it
    could delete a file that replaced it in between. The name is first moved
    atomically to a private one, and whatever that captured is unlinked only if
    it is the published file itself. Anything else is put back.

    The private name is one of this action's own stage names. A crash before the
    unlink therefore leaves a leftover that recovery already knows how to prove
    redundant and discard.
    """
    source, destination = request.source, request.destination
    captured = _stage_path(destination, request.action_id)

    def refuse(reason: str, message: str, cause: OSError | None = None) -> NoReturn:
        details: dict[str, Any] = {}
        if cause is not None:
            details["os_error"] = cause.errno
        if captured.exists():
            details["stage_path"] = str(captured)
        _record(journal, request, "terminal", "redundant_verified_copies", diagnostic_code=reason)
        raise _error(
            request, reason, message, source_safety="redundant_verified_copies", **details
        ) from cause

    not_removed = "The destination is verified but the source could not be removed."
    try:
        _rename_no_replace(source, captured)
    except OSError as exc:
        refuse("source_removal_failed", not_removed, exc)
    try:
        held, published = captured.lstat(), destination.lstat()
        is_published_file = (
            stat.S_ISREG(held.st_mode)
            and (held.st_dev, held.st_ino) == (published.st_dev, published.st_ino)
            and (held.st_dev, held.st_ino) == (before.st_dev, before.st_ino)
            and held.st_size == before.st_size
            and held.st_mtime_ns == before.st_mtime_ns
        )
        if is_published_file:
            captured.unlink()
    except OSError as exc:
        _restore_source_name(captured, source)
        refuse("source_removal_failed", not_removed, exc)
    if not is_published_file:
        _restore_source_name(captured, source)
        refuse(
            "source_or_destination_drift_before_unlink",
            "Source or destination changed before the source name was removed; "
            "nothing was deleted.",
        )
    _fsync_directory(source.parent)
    _fsync_directory(destination.parent)


def _restore_source_name(captured: Path, source: Path) -> None:
    """Put a captured file back without replacing anything that arrived since."""
    with contextlib.suppress(OSError):
        _rename_no_replace(captured, source)
        _fsync_directory(source.parent)


def _remove_verified_source(
    request: _TransferRequest,
    *,
    journal: DurableActionJournal | None,
    warnings: list[str],
    authorized_sha256: str | None,
    authorized_size_bytes: int | None,
) -> None:
    """Remove only bytes freshly authorized on both sides of the boundary.

    The copy/link checks earlier in the protocol are not enough: another
    process can rewrite the source after ``journal_durable`` and immediately
    before this unlink.  Re-read both closed files here, using the immutable
    manifest hash (or the measured transfer hash for an unplanned move).
    """
    if authorized_sha256 is None or authorized_size_bytes is None:
        raise IntegrityTransferError(
            "A source removal needs a complete authorized identity.",
            reason="source_identity_unavailable",
            action_id=request.action_id,
            source_path=str(request.source),
            destination_path=str(request.destination),
            source_safety="source_retained",
        )
    try:
        # The helper owns the open-handle validation *and* the unlink. Returning
        # validated facts to this caller and unlinking afterward reopened a
        # destructive callback window in which the pathname could be rewritten.
        # Keep destination-first ordering, then make the source's final fstat,
        # pathname identity check, and unlink one indivisible call boundary.
        unlink_revalidated_pair(
            request.source,
            request.destination,
            expected_sha256=authorized_sha256,
            expected_size_bytes=authorized_size_bytes,
        )
    except IntegrityTransferError as exc:
        if exc.details.get("reason") == "destination_protection_unavailable":
            _record(
                journal,
                request,
                "terminal",
                "source_retained",
                diagnostic_code="destination_protection_unavailable",
            )
            raise _error(
                request,
                "destination_protection_unavailable",
                "The source was retained because this platform cannot protect the "
                "destination during removal. Use Copy mode for this transfer.",
            ) from exc
        if exc.details.get("reason") == "source_removal_failed":
            _record(
                journal,
                request,
                "terminal",
                "redundant_verified_copies",
                diagnostic_code="source_removal_failed",
            )
            raise IntegrityTransferError(
                "The destination is verified but the source could not be removed.",
                reason="source_removal_failed",
                action_id=request.action_id,
                source_path=str(request.source),
                destination_path=str(request.destination),
                source_safety="redundant_verified_copies",
                os_error=exc.details.get("os_error"),
            ) from exc
        _record(
            journal,
            request,
            "terminal",
            "source_retained",
            diagnostic_code="source_or_destination_drift_before_unlink",
        )
        raise IntegrityTransferError(
            "Source or destination changed before the destructive unlink; both files remain.",
            reason="source_or_destination_drift_before_unlink",
            action_id=request.action_id,
            source_path=str(request.source),
            destination_path=str(request.destination),
            source_safety="source_retained",
            causal_reason=exc.details.get("reason"),
        ) from exc
    except OSError as exc:
        _record(
            journal,
            request,
            "terminal",
            "source_retained",
            diagnostic_code="source_or_destination_drift_before_unlink",
        )
        raise IntegrityTransferError(
            "Source or destination changed before the destructive unlink; both files remain.",
            reason="source_or_destination_drift_before_unlink",
            action_id=request.action_id,
            source_path=str(request.source),
            destination_path=str(request.destination),
            source_safety="source_retained",
            causal_reason=type(exc).__name__,
        ) from exc


def unlink_revalidated_pair(
    source: Path,
    destination: Path,
    *,
    expected_sha256: str,
    expected_size_bytes: int,
    before_unlink: Callable[[], None] | None = None,
) -> None:
    """Keep both proven files protected through the destructive boundary.

    *before_unlink* runs after both files were hashed, directly before the
    removal; raising there keeps the source.
    """
    with _protect_removal_destination(destination, source) as destination_handle:
        destination_sha256, destination_size = revalidate_sha256(
            destination,
            expected_sha256=expected_sha256,
        )
        if destination_sha256 != expected_sha256 or destination_size != expected_size_bytes:
            raise IntegrityTransferError(
                "Destination changed before the destructive unlink.",
                reason="destination_drift_before_unlink",
                source_path=str(source),
                destination_path=str(destination),
                source_safety="source_retained",
            )

        with _open_pair_source(source, destination_handle) as source_handle:
            _unlink_open_pair(
                source,
                destination,
                source_handle,
                destination_handle,
                expected_sha256=expected_sha256,
                expected_size_bytes=expected_size_bytes,
                before_unlink=before_unlink,
            )
    _fsync_directory(source.parent)


def _unlink_open_pair(
    source: Path,
    destination: Path,
    source_handle: BinaryIO,
    destination_handle: BinaryIO | None,
    *,
    expected_sha256: str,
    expected_size_bytes: int,
    before_unlink: Callable[[], None] | None,
) -> None:
    before = os.fstat(source_handle.fileno())
    source_sha256, source_size = _hash_open_source(source_handle)
    after = os.fstat(source_handle.fileno())
    try:
        named = source.lstat()
    except OSError as exc:
        raise IntegrityTransferError(
            "Source pathname changed before the destructive unlink.",
            reason="source_drift_before_unlink",
            source_path=str(source),
            destination_path=str(destination),
            source_safety="source_retained",
        ) from exc
    stable_descriptor = (
        before.st_dev == after.st_dev
        and before.st_ino == after.st_ino
        and before.st_size == after.st_size
        and before.st_mtime_ns == after.st_mtime_ns
        and (os.name == "nt" or before.st_ctime_ns == after.st_ctime_ns)
    )
    same_named_file = (
        stat.S_ISREG(named.st_mode)
        and not stat.S_ISLNK(named.st_mode)
        and named.st_dev == after.st_dev
        and named.st_ino == after.st_ino
        and named.st_size == after.st_size
        and named.st_mtime_ns == after.st_mtime_ns
    )
    if (
        not stable_descriptor
        or not same_named_file
        or source_sha256 != expected_sha256
        or source_size != expected_size_bytes
    ):
        raise IntegrityTransferError(
            "Source changed at the destructive unlink boundary.",
            reason="source_drift_before_unlink",
            source_path=str(source),
            destination_path=str(destination),
            source_safety="source_retained",
            observed_sha256=source_sha256,
            observed_size=source_size,
        )
    _require_protected_destination(destination, destination_handle)
    if before_unlink is not None:
        before_unlink()
    try:
        if os.name == "nt":
            _delete_windows_handle(source_handle)
            source_handle.close()
        else:
            source.unlink()
    except OSError as exc:
        raise IntegrityTransferError(
            "The destination is verified but the source could not be removed.",
            reason="source_removal_failed",
            source_path=str(source),
            destination_path=str(destination),
            source_safety="redundant_verified_copies",
            os_error=exc.errno,
        ) from exc


@contextmanager
def _protect_removal_destination(destination: Path, source: Path) -> Iterator[BinaryIO | None]:
    # POSIX advisory locks cannot exclude unrelated writers or pathname swaps.
    # Validation still runs, but the destructive boundary below fails closed.
    if os.name != "nt":
        yield None
        return
    if source.samefile(destination):
        # Protect both links with one handle, opened through the name removed.
        with _open_removal_source(source) as handle:
            yield handle
    else:
        with _open_windows_source(destination, for_removal=False, protect=True) as handle:
            yield handle


@contextmanager
def _open_pair_source(source: Path, destination_handle: BinaryIO | None) -> Iterator[BinaryIO]:
    if destination_handle is not None:
        held = os.fstat(destination_handle.fileno())
        named = source.lstat()
        if (held.st_dev, held.st_ino) == (named.st_dev, named.st_ino):
            yield destination_handle
            return
    with _open_removal_source(source) as handle:
        yield handle


def _require_protected_destination(destination: Path, handle: BinaryIO | None) -> None:
    if handle is None:
        raise IntegrityTransferError(
            "This platform cannot protect the destination during source removal. "
            "The source was retained; use Copy mode.",
            reason="destination_protection_unavailable",
            destination_path=str(destination),
            source_safety="source_retained",
        )
    held = os.fstat(handle.fileno())
    named = destination.lstat()
    if (
        not stat.S_ISREG(named.st_mode)
        or stat.S_ISLNK(named.st_mode)
        or (held.st_dev, held.st_ino) != (named.st_dev, named.st_ino)
    ):
        raise IntegrityTransferError(
            "Destination pathname changed before source removal.",
            reason="destination_drift_before_unlink",
            destination_path=str(destination),
            source_safety="source_retained",
        )


def _hash_open_source(source: BinaryIO) -> tuple[str, int]:
    """Hash a freshly opened source descriptor without reopening its path."""
    source.seek(0)
    digest = hashlib.sha256()
    size = 0
    while chunk := source.read(TRANSFER_CHUNK_BYTES):
        digest.update(chunk)
        size += len(chunk)
    return digest.hexdigest(), size


def _identity_evidence(
    request: _TransferRequest,
    *,
    observed_sha256: str | None = None,
    observed_size_bytes: int | None = None,
) -> IntegrityEvidence | None:
    """Evidence for content published without a byte copy.

    The destination is a second name for the revalidated source inode, so an
    authorized manifest hash describes both sides and no separate read can
    disagree with it. Without a manifest there is no hash to attest, and the
    inode identity is reported through ``integrity_source`` instead.
    """
    if observed_sha256 is not None and observed_size_bytes is not None:
        return IntegrityEvidence(
            expected_sha256=request.expected_sha256 or observed_sha256,
            observed_source_sha256=observed_sha256,
            observed_result_sha256=observed_sha256,
            expected_size_bytes=(
                request.expected_size_bytes
                if request.expected_size_bytes is not None
                else observed_size_bytes
            ),
            observed_source_size_bytes=observed_size_bytes,
            observed_result_size_bytes=observed_size_bytes,
            verified=True,
            verified_at=utc_now(),
        )
    if request.expected_sha256 is None or request.expected_size_bytes is None:
        return None
    return IntegrityEvidence(
        expected_sha256=request.expected_sha256,
        observed_source_sha256=request.expected_sha256,
        observed_result_sha256=request.expected_sha256,
        expected_size_bytes=request.expected_size_bytes,
        observed_source_size_bytes=request.expected_size_bytes,
        observed_result_size_bytes=request.expected_size_bytes,
        verified=True,
        verified_at=utc_now(),
    )


# ---------------------------------------------------------------------- #
# Internals                                                                #
# ---------------------------------------------------------------------- #


def _request_from_action(action: MutationManifestAction) -> _TransferRequest:
    if action.kind not in STAGED_TRANSFER_KINDS:
        raise IntegrityTransferError(
            "Action is not a staged content transfer.",
            reason="unsupported_action",
            action_id=action.action_id,
            source_path=action.source.observed_path,
            destination_path=action.destination_path,
            source_safety="source_retained",
        )
    return _TransferRequest(
        action_id=action.action_id,
        source=Path(action.source.observed_path),
        destination=Path(action.destination_path),
        removes_source=action.effects.source == "remove_after_verification",
        expected_sha256=action.expected_sha256,
        expected_size_bytes=action.expected_size_bytes,
        expected_metadata=action.source.metadata,
        expected_file_id=action.source.file_id,
    )


def _validate_request_paths(request: _TransferRequest) -> None:
    """Reject a transfer whose endpoints are the same file under another name.

    Case-insensitive volumes, hard links, and resolved aliases all make two
    different strings address one file; treating that as a transfer would
    destroy the only copy.
    """
    if paths_refer_to_same_file(request.source, request.destination):
        raise _error(request, "same_path", "Source and destination must be different.")


def _prepare_destination_directory(request: _TransferRequest) -> None:
    """Ensure the destination folder exists without mistaking a file for one."""
    parent = request.destination.parent
    with _guard(request, "preflight"):
        if not parent.exists():
            parent.mkdir(parents=True, exist_ok=True)
    if not parent.is_dir():
        raise _error(
            request,
            "destination_parent_unusable",
            "The destination folder is not a usable directory.",
            phase="preflight",
        )


def _require_free_space(request: _TransferRequest, needed_bytes: int) -> None:
    """Fail before writing when the destination volume cannot hold the content."""
    try:
        available = shutil.disk_usage(request.destination.parent).free
    except OSError:
        return  # An unmeasurable volume is reported by the write itself.
    if available < needed_bytes:
        raise _error(
            request,
            "insufficient_space",
            f"Not enough space in {request.destination.parent}: "
            f"need {needed_bytes} B, have {available} B",
            available_bytes=available,
            required_bytes=needed_bytes,
        )


@contextmanager
def _guard(
    request: _TransferRequest,
    phase: str,
    *,
    source_safety: SourceSafetyState = "source_retained",
) -> Iterator[None]:
    """Translate environment failures into stable, actionable diagnostics."""
    try:
        yield
    except IntegrityTransferError:
        raise
    except OSError as exc:
        raise _error(
            request,
            _os_error_reason(exc),
            _os_error_message(exc),
            phase=phase,
            os_error=exc.errno,
            os_error_name=errno.errorcode.get(exc.errno or 0, "UNKNOWN"),
            source_safety=source_safety,
        ) from exc


def _os_error_reason(exc: OSError) -> str:
    winerror = getattr(exc, "winerror", None)
    if winerror in _WINDOWS_LOCK_ERRORS:
        return "resource_locked"
    if winerror in _WINDOWS_PATH_LENGTH_ERRORS:
        return "path_too_long"
    return _OS_ERROR_REASONS.get(exc.errno or 0, "transfer_io_error")


def _os_error_message(exc: OSError) -> str:
    return {
        "insufficient_space": "The destination volume ran out of space.",
        "quota_exceeded": "The destination quota was exceeded.",
        "permission_denied": "The transfer was not permitted by the filesystem.",
        "destination_read_only": "The destination is read-only.",
        "path_too_long": "The destination path is too long for this filesystem.",
        "unsafe_path_link": "The path resolves through too many links.",
        "resource_locked": "Another process is holding the file open.",
        "volume_unavailable": "The volume became unavailable during the transfer.",
        "path_disappeared": "A path involved in the transfer disappeared.",
        "destination_parent_unusable": "The destination folder is not a usable directory.",
        "resource_exhausted": "The process ran out of file handles.",
    }.get(_os_error_reason(exc), "The transfer failed with a filesystem error.")


def _copy_and_hash(
    source: BinaryIO,
    destination: BinaryIO,
    expected_size: int,
    digest: hashlib._Hash,
    progress: ProgressCallback | None,
) -> int:
    copied = 0
    while chunk := source.read(TRANSFER_CHUNK_BYTES):
        destination.write(chunk)
        digest.update(chunk)
        copied += len(chunk)
        if progress is not None:
            progress(copied, expected_size or copied)
    return copied


def _open_regular_source(path: Path) -> BinaryIO:
    try:
        source_stat = path.lstat()
    except OSError as exc:
        raise IntegrityTransferError(
            "Source cannot be inspected.",
            reason="source_unavailable",
            source_path=str(path),
            source_safety="ambiguous",
        ) from exc
    if not stat.S_ISREG(source_stat.st_mode) or stat.S_ISLNK(source_stat.st_mode):
        raise IntegrityTransferError(
            "Source must be a regular file and cannot be a symbolic link.",
            reason="unsafe_source_type",
            source_path=str(path),
            source_safety="source_retained",
        )
    if os.name == "nt":
        return _open_windows_delete_shared_source(path)
    return path.open("rb")


def _open_windows_delete_shared_source(path: Path) -> BinaryIO:
    return _open_windows_source(path, for_removal=False)


def _open_removal_source(path: Path) -> BinaryIO:
    if os.name == "nt":
        return _open_windows_source(path, for_removal=True)
    return _open_regular_source(path)


def _open_windows_source(
    path: Path, *, for_removal: bool, write_metadata: bool = False, protect: bool = False
) -> BinaryIO:
    """Keep writers and renames out of a final proof until handle deletion.

    DELETE access plus FILE_SHARE_READ excludes existing and new writable or
    deleting handles. OPEN_REPARSE_POINT keeps a raced symlink from redirecting
    the proof; the final descriptor/path regular-file checks reject it.
    """
    import ctypes
    import msvcrt
    from ctypes import wintypes

    generic_read = 0x80000000
    share_all = 0x00000001 | 0x00000002 | 0x00000004
    delete_access = 0x00010000
    write_attributes = 0x00000100
    share_read = 0x00000001
    open_reparse_point = 0x00200000
    open_existing = 3
    sequential_scan = 0x08000000
    invalid_handle = ctypes.c_void_p(-1).value

    ctypes_namespace: Any = ctypes
    windows_dll: Any = ctypes_namespace.WinDLL
    windows_error: Any = ctypes_namespace.WinError
    last_error: Any = ctypes_namespace.get_last_error
    windows_runtime: Any = msvcrt
    kernel32 = windows_dll("kernel32", use_last_error=True)
    create_file = kernel32.CreateFileW
    create_file.argtypes = (
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.LPVOID,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.HANDLE,
    )
    create_file.restype = wintypes.HANDLE
    close_handle = kernel32.CloseHandle
    close_handle.argtypes = (wintypes.HANDLE,)
    close_handle.restype = wintypes.BOOL

    handle = create_file(
        str(path),
        generic_read
        | (delete_access if for_removal else 0)
        | (write_attributes if write_metadata else 0),
        share_read if for_removal or write_metadata or protect else share_all,
        None,
        open_existing,
        sequential_scan | open_reparse_point,
        None,
    )
    if handle == invalid_handle:
        raise windows_error(last_error())
    try:
        source_fd = windows_runtime.open_osfhandle(
            int(handle), os.O_RDONLY | getattr(os, "O_BINARY", 0)
        )
    except BaseException:
        close_handle(handle)
        raise
    return os.fdopen(source_fd, "rb")


def _delete_windows_handle(source: BinaryIO) -> None:
    """Remove the proved object, without releasing ownership to a pathname."""
    import ctypes
    import msvcrt
    from ctypes import wintypes

    namespace: Any = ctypes
    runtime: Any = msvcrt
    kernel32 = namespace.WinDLL("kernel32", use_last_error=True)
    disposition = kernel32.SetFileInformationByHandle
    disposition.argtypes = (wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD)
    disposition.restype = wintypes.BOOL
    delete = wintypes.BOOL(True)
    if not disposition(
        runtime.get_osfhandle(source.fileno()), 4, ctypes.byref(delete), ctypes.sizeof(delete)
    ):
        raise namespace.WinError(namespace.get_last_error())


def _snapshot_source(request: _TransferRequest, source: Path) -> os.stat_result:
    observed = source.lstat()
    if not stat.S_ISREG(observed.st_mode) or stat.S_ISLNK(observed.st_mode):
        raise IntegrityTransferError(
            "Source must be a regular file and cannot be a symbolic link.",
            reason="unsafe_source_type",
            source_path=str(source),
            source_safety="source_retained",
        )
    expected = request.expected_metadata
    if expected is not None and (
        observed.st_size != expected.size_bytes or observed.st_mtime_ns != expected.mtime_ns
    ):
        raise _error(request, "source_drift", "Source metadata changed after authorization.")
    if request.expected_file_id is not None and str(observed.st_ino) != request.expected_file_id:
        raise _error(request, "source_identity_changed", "Source file identity changed.")
    return observed


def _assert_source_unchanged(
    request: _TransferRequest,
    source: Path,
    before: os.stat_result,
) -> None:
    after = source.stat()
    if (
        after.st_size != before.st_size
        or after.st_mtime_ns != before.st_mtime_ns
        or after.st_ino != before.st_ino
    ):
        raise _error(request, "source_changed_during_copy", "Source changed while it was copied.")


def _apply_supported_metadata(
    stage: Path,
    requested: FilesystemMetadataSnapshot,
) -> tuple[str, ...]:
    warnings: list[str] = []
    try:
        _set_timestamps(stage, requested.atime_ns, requested.mtime_ns)
    except (NotImplementedError, OSError) as exc:
        warnings.append(f"timestamps:{type(exc).__name__}:{getattr(exc, 'errno', None)}")
    if requested.mode is not None and stat.S_IMODE(stage.lstat().st_mode) != stat.S_IMODE(
        requested.mode
    ):
        try:
            stage.chmod(stat.S_IMODE(requested.mode), follow_symlinks=False)
        except (NotImplementedError, OSError) as exc:
            warnings.append(f"mode:{type(exc).__name__}")
    return tuple(warnings)


def _set_timestamps(path: Path, atime_ns: int, mtime_ns: int) -> None:
    if os.name != "nt" or os.utime in os.supports_follow_symlinks:
        os.utime(path, ns=(atime_ns, mtime_ns), follow_symlinks=False)
        return

    # Python 3.12 on Windows cannot use utime(follow_symlinks=False). Set the
    # timestamps on a no-follow handle instead of falling back to following a
    # potentially replaced stage pathname.
    import ctypes
    import msvcrt
    from ctypes import wintypes

    namespace: Any = ctypes
    runtime: Any = msvcrt
    kernel32 = namespace.WinDLL("kernel32", use_last_error=True)
    set_time = kernel32.SetFileTime
    pointer = ctypes.POINTER(wintypes.FILETIME)
    set_time.argtypes = (wintypes.HANDLE, pointer, pointer, pointer)
    set_time.restype = wintypes.BOOL

    def filetime(nanoseconds: int) -> wintypes.FILETIME:
        ticks = nanoseconds // 100 + 116444736000000000
        return wintypes.FILETIME(ticks & 0xFFFFFFFF, ticks >> 32)

    accessed, modified = filetime(atime_ns), filetime(mtime_ns)
    with _open_windows_source(path, for_removal=False, write_metadata=True) as handle:
        if not set_time(
            runtime.get_osfhandle(handle.fileno()),
            None,
            ctypes.byref(accessed),
            ctypes.byref(modified),
        ):
            raise namespace.WinError(namespace.get_last_error())


def _metadata_snapshot(path: Path) -> FilesystemMetadataSnapshot:
    return _metadata_snapshot_of(path.stat())


def _metadata_snapshot_of(observed: os.stat_result) -> FilesystemMetadataSnapshot:
    return FilesystemMetadataSnapshot(
        size_bytes=observed.st_size,
        mtime_ns=observed.st_mtime_ns,
        atime_ns=observed.st_atime_ns,
        mode=stat.S_IMODE(observed.st_mode),
    )


def _same_volume(source: Path, destination_parent: Path) -> bool:
    try:
        return source.stat().st_dev == destination_parent.stat().st_dev
    except OSError:
        return False


def stage_token(action_id: str) -> str:
    """A bounded, filesystem-safe token naming the action that owns a stage.

    Derived rather than embedded because an action id has no length or charset
    guarantee, and a stage name has both.
    """
    return hashlib.sha256(action_id.encode("utf-8")).hexdigest()[:10]


def stage_glob(action_id: str) -> str:
    """Match only the stages belonging to ``action_id``.

    Recovery used `.*.ms-stage-*.tmp`, which matches every action's stage in the
    directory — so one action's recovery could discard another's (C-08). The
    token makes ownership readable from the name, which is what a directory
    scan has to work with.
    """
    return f".*.ms-stage-{stage_token(action_id)}-*.tmp"


def _stage_path(destination: Path, action_id: str) -> Path:
    """Return a hidden, collision-free stage name in the destination directory.

    The name is deliberately short and bounded: a stage that inherited the full
    destination name would push long paths past the limit on the very
    filesystems where staging matters most. It now carries a 12-character token
    for its owning action as well, because the journal alone cannot tell a
    directory scan which leftover stage belongs to which action. The random
    suffix stays: one action may legitimately stage more than once.
    """
    prefix = "".join(character for character in destination.stem if character.isalnum())[:12]
    return destination.parent / (
        f".{prefix}.ms-stage-{stage_token(action_id)}-{uuid.uuid4().hex[:8]}.tmp"
    )


def _fsync_directory(directory: Path) -> None:
    if os.name == "nt":
        return
    descriptor = os.open(directory, os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _record(
    journal: DurableActionJournal | None,
    request: _TransferRequest,
    stage: ActionStage,
    source_safety: SourceSafetyState,
    *,
    staged_path: Path | None = None,
    integrity: IntegrityEvidence | None = None,
    diagnostic_code: str | None = None,
) -> None:
    if journal is None:
        return
    journal.record(
        request.action_id,
        stage,
        source_safety=source_safety,
        staged_path=staged_path,
        integrity=integrity,
        diagnostic_code=diagnostic_code,
    )


def _require_intact_stage(staged: StagedTransfer) -> None:
    stage = staged.stage_path
    if not stage.is_file() or stage.is_symlink():
        raise IntegrityTransferError(
            "Verified stage is missing or no longer a regular file.",
            reason="stage_missing",
            action_id=staged.action_id,
            stage_path=str(stage),
            source_safety="source_retained",
        )
    observed_hash, observed_size = stream_sha256(stage)
    if (
        observed_hash != staged.integrity.observed_result_sha256
        or observed_size != staged.integrity.observed_result_size_bytes
    ):
        raise IntegrityTransferError(
            "Stage changed after verification; commit was blocked.",
            reason="stage_drift",
            action_id=staged.action_id,
            source_safety="source_retained",
        )


def _error(
    request: _TransferRequest,
    reason: str,
    message: str,
    **details: Any,
) -> IntegrityTransferError:
    return IntegrityTransferError(
        message,
        reason=reason,
        action_id=request.action_id,
        source_path=str(request.source),
        destination_path=str(request.destination),
        source_safety=details.pop("source_safety", "source_retained"),
        **details,
    )
