"""Execute an already-reviewed immutable manifest without re-planning it."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

from app.core.action_journal import DurableActionJournal
from app.core.integrity import MutationManifest
from app.core.root_guard import refuse_protected_actions
from app.services.verified_transfer import TransferResult, execute_transfer


def execute_manifest(
    manifest: MutationManifest,
    *,
    state_root: Path,
    protected_roots: Sequence[Path],
) -> tuple[TransferResult, ...]:
    """Journal and verify every frozen action in order.

    ``protected_roots`` is required so that no caller can forget it: the roots
    configured *now* are checked again before the first action runs.
    """
    refuse_protected_actions(manifest, protected_roots)
    results: list[TransferResult] = []
    with DurableActionJournal.open(state_root, manifest) as journal:
        for action in manifest.actions:
            results.append(execute_transfer(action, journal=journal))
    return tuple(results)
