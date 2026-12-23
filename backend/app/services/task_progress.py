"""Report progress to any task object, including the simple ones tests use."""

from __future__ import annotations

from typing import Any

from app.services.run_log import publish_phase


def transition_task(task: Any, phase: str, *, total: int = 0) -> None:
    publish_phase(phase, total or None)
    transition = getattr(task, "transition", None)
    if callable(transition):
        transition(phase, total=total)
        return
    task.progress.phase = phase
    task.progress.current = 0
    task.progress.total = max(0, total)
    task.progress.percentage = 0.0


def update_task(
    task: Any,
    current: int,
    *,
    total: int | None = None,
    eta_seconds: float | None = None,
    bytes_done: int | None = None,
) -> None:
    update = getattr(task, "update_progress", None)
    if callable(update):
        try:
            update(current, total=total, eta_seconds=eta_seconds, bytes_done=bytes_done)
        except TypeError:
            # A simpler task object (tests, CLI) may not accept byte counters.
            update(current, total=total, eta_seconds=eta_seconds)
        return
    if total is not None:
        task.progress.total = max(0, total)
    task.progress.current = max(0, current)
    task.progress.percentage = (
        round(task.progress.current / task.progress.total * 100, 1) if task.progress.total else 0.0
    )
    task.progress.estimated_time_remaining_seconds = eta_seconds
