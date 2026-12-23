"""Execute an already-reviewed immutable manifest without re-planning it."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path

from app.core.action_journal import DurableActionJournal
from app.core.integrity import MutationManifest
from app.core.logging_config import get_logger
from app.core.root_guard import refuse_protected_actions
from app.services.verified_transfer import (
    LEFTOVER_STAGE_WARNING,
    TransferResult,
    execute_transfer,
    remove_published_stage,
)

logger = get_logger(__name__)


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
    return tuple(_retry_leftover_stage(result) for result in results)


def _retry_leftover_stage(result: TransferResult) -> TransferResult:
    """Remove a stage that was locked right after its file was published."""
    stage = result.leftover_stage
    if stage is None:
        return result
    if not remove_published_stage(stage, result.destination_path, delays=()):
        logger.warning(
            "A redundant staging file could not be removed",
            stage=str(stage),
            destination=str(result.destination_path),
        )
        return result
    settled = f"{LEFTOVER_STAGE_WARNING}:{stage.name}"
    return replace(
        result,
        leftover_stage=None,
        warnings=tuple(warning for warning in result.warnings if warning != settled),
    )
