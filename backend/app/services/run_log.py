"""The lines a person reads in the live log while a run is going on.

They name the user's own files, so they go to the connected window only and never
into the log file, which people attach to bug reports. Message codes and their
context are the contract; the interface owns the wording.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from app.background_tasks.task_manager import Task
from app.core.log_queue import publish_live

_LEVEL_BY_STATUS = {
    "failed": "error",
    "blocked": "error",
    "incomplete_unit": "error",
    "corrupted": "warning",
    "companion_left_in_place": "warning",
    "unmatched_companion": "warning",
}


def publish_phase(phase: str, total: int | None = None) -> None:
    """Say which pass of the run begins. Call it on the event loop."""
    publish_live("run.phase", phase=phase, total=total)


def publish_file_lines(records: Iterable[Mapping[str, Any]], task: Task | None = None) -> None:
    """Say what became of each file, and count it on the task. Call it on the event loop.

    Companions are records of their own here exactly as in the report, so the
    counters of a run going on end at the numbers its report opens with.
    """
    for record in records:
        if task is not None:
            task.record_outcome(record["status"])
        level = _LEVEL_BY_STATUS.get(record["status"], "info")
        if level == "info" and record["status"] == "success" and record.get("error_message"):
            # Organized, but something that was asked for could not be done.
            level = "warning"
        publish_live(
            "run.file",
            level=level,
            status=record["status"],
            source=record["source_path"],
            destination=record.get("dest_path"),
            duplicate_of=record.get("duplicate_of"),
            covered_by=record.get("covered_by"),
            error=record.get("error_message"),
        )
