"""Report service — retrieve and export operation reports.

GET /api/reports/{operation_id} response shape:

{
  "operation_id": "sort_abc123",
  "execution_date": "2026-05-24T14:30:00",
  "source_path": "/home/user/photos",
  "dest_path": "/home/user/sorted",
  "duration_seconds": 42,
  "summary": {
    "total": 100,
    "sorted": 85,
    "failed": 3,
    "duplicates": 5,
    "future_dates": 2,
    "unknown_dates": 5,
    "corrupted": 0
  },
  "statistics": {
    "files_per_year": {"2024": 85},
    "files_per_type": {"jpeg": 70, "mp4": 15},
    "largest_files": [...],
    "camera_models": {"Unknown": 85}
  },
  "files": [
    {
      "id": "uuid",
      "source_path": "/...",
      "dest_path": "/...",
      "extracted_date": "2024-01-15",
      "metadata_source": "exif",
      "action": "copy",
      "status": "success",
      "error_message": null,
      "file_size": 2048576,
      "file_type": ".jpg",
      "tags": ["landscape"],
      "category": "nature",
      "camera_model": null,
      "duplicate_type": null,
      "duplicate_similarity": null,
      "duplicate_of": null,
      "suspicious": false
    },
    ...
  ]
}
"""

import asyncio
import csv
import io
import json
import os
import sqlite3
import threading
import unicodedata
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

from app.core.database import DatabaseManager
from app.core.exceptions import OperationNotFoundError
from app.core.review_status_contract import RECORD_STATUS_GROUPS
from app.core.serializers import serialize_file_operation
from app.services.dedup_index import covered_by
from app.services.filesystem_service import categorize_media_type

# What a run without records per file is counted by.
_SUMMARY_COUNTS = {
    "sorted": "files_sorted",
    "duplicates": "duplicates_found + already_in_destination",
    "quarantined": "future_dates + unknown_dates + corrupted_files + junk_files",
    "skipped": "files_skipped",
    "attention": "files_failed + incomplete_units + unmatched_companions",
}


_RECORD_COUNTS = ", ".join(
    "SUM(status IN ({})) AS {}".format(", ".join(f"'{s}'" for s in statuses), group)
    for group, statuses in RECORD_STATUS_GROUPS.items()
)
#: What the timeline counts: everything a run dealt with, as in the totals beside it.
_TIMELINE_PARTS = ("sorted", "duplicates", "quarantined", "attention")
#: SQLite takes a limited number of parameters per statement.
_IDS_PER_QUERY = 500


def _csv_text(value: Any) -> Any:
    """Keep a spreadsheet from running text that starts like a formula."""
    if isinstance(value, str) and value.startswith(("=", "+", "-", "@", "\t", "\r")):
        return f"'{value}"
    return value


#: Outcomes that confirm neither a place nor a match.
_NOT_PLACED = frozenset({"failed", "incomplete_unit", "blocked", "cancelled"})


def _local_time(stored: Any) -> str:
    """The moment in this computer's own time, the day a person saw the run finish."""
    try:
        moment = datetime.fromisoformat(str(stored))
    except ValueError:
        return str(stored)
    return moment.astimezone().isoformat() if moment.tzinfo else moment.isoformat()


def _timeline(runs: list[dict[str, Any]]) -> dict[str, Any]:
    """The newest periods with a run: months, or days while everything is in one month."""

    def periods(length: int, limit: int) -> list[dict[str, Any]]:
        points: dict[str, dict[str, Any]] = {}
        for run in runs:
            start = _local_time(run["execution_date"])[:length]
            point = points.setdefault(start, {"start": start, **dict.fromkeys(_TIMELINE_PARTS, 0)})
            for part in _TIMELINE_PARTS:
                point[part] += run[part]
        return [points[start] for start in sorted(points)[-limit:]]

    months = periods(7, 12)
    if len(months) > 1:
        return {"unit": "month", "points": months}
    return {"unit": "day", "points": periods(10, 31)}


class ReportService:
    def __init__(self, db_manager: DatabaseManager) -> None:
        self._db = db_manager
        # A finished run never changes, so its records are counted once.
        self._counts: dict[str, dict[str, int]] = {}
        # Listing and clearing take turns, so no list mixes before and after.
        self._history_lock = threading.Lock()

    # ------------------------------------------------------------------ #
    # Single operation report                                               #
    # ------------------------------------------------------------------ #

    def _get_report_sync(self, operation_id: str) -> dict[str, Any]:
        """Synchronous core for get_report — must be called via asyncio.to_thread."""
        with self._db._connect() as conn:
            row = conn.execute("SELECT * FROM operations WHERE id = ?", (operation_id,)).fetchone()
            if row is None:
                raise OperationNotFoundError(operation_id)
            op = dict(row)
            file_rows = conn.execute(
                "SELECT * FROM file_operations WHERE operation_id = ? ORDER BY timestamp",
                (operation_id,),
            ).fetchall()

        # serialize_file_operation centralises the tags-string → list and
        # suspicious 0/1 → bool coercions so any reader is consistent.
        files: list[dict[str, Any]] = [serialize_file_operation(dict(r)) for r in file_rows]

        # Compute statistics
        stats_files_per_year: dict[str, int] = {}
        stats_files_per_type: dict[str, int] = {}
        stats_camera_models: dict[str, int] = {}
        largest_files = []

        for f in files:
            if f.get("status") in _NOT_PLACED:
                # Version 2 noted the place such a file was meant for as its place,
                # and kept a match that the refused transfer had disproved.
                f["would_be_destination"] = f.get("would_be_destination") or f.get("dest_path")
                f.update(dest_path=None, duplicate_type=None)
                f.update(duplicate_similarity=None, duplicate_of=None)

            # files_per_year
            ed = f.get("extracted_date")
            if ed:
                try:
                    year = str(ed)[:4]
                    stats_files_per_year[year] = stats_files_per_year.get(year, 0) + 1
                except (ValueError, TypeError):
                    pass

            # files_per_type
            ft = f.get("file_type") or ""
            cat = categorize_media_type(ft)
            stats_files_per_type[cat] = stats_files_per_type.get(cat, 0) + 1

            # camera_models
            cm = f.get("camera_model") or "Unknown"
            stats_camera_models[cm] = stats_camera_models.get(cm, 0) + 1

            # largest files tracking
            fs = f.get("file_size") or 0
            if fs and f.get("dest_path"):
                # The size is that of the original; a converted file has another one.
                largest_files.append({"path": f["source_path"], "size_bytes": fs})

        largest_files.sort(key=lambda x: x["size_bytes"], reverse=True)

        statistics = {
            "files_per_year": stats_files_per_year,
            "files_per_type": stats_files_per_type,
            "largest_files": largest_files[:10],
            "camera_models": stats_camera_models,
        }

        source_roots = _json_objects(op.get("source_roots"))
        references = [
            Path(root.get("resolved_path") or os.path.normpath(str(root["path"])))
            for root in source_roots
            if root.get("role") == "reference"
        ]
        for f in files:
            f["covered_by"] = (
                covered_by(str(f["duplicate_of"]), references)
                if f.get("status") == "already_in_destination" and f.get("duplicate_of")
                else None
            )

        file_counts = {
            group: sum(f.get("status") in statuses for f in files)
            for group, statuses in RECORD_STATUS_GROUPS.items()
        }

        return {
            "operation_id": op["id"],
            "execution_date": op["execution_date"],
            "started_at": op.get("started_at"),
            "finished_at": op.get("finished_at") or op["execution_date"],
            "outcome": op.get("outcome") or "unknown",
            "run_mode": op.get("run_mode") or "unknown",
            "transfer_mode": op.get("transfer_mode") or "unknown",
            "source_path": op["source_path"],
            "source_roots": source_roots,
            "dest_path": op["dest_path"],
            "excluded_roots": _json_list(op.get("excluded_roots")),
            "duration_seconds": op.get("duration_seconds"),
            "summary": {
                "total": op["total_files"],
                "sorted": op["files_sorted"],
                "failed": op["files_failed"],
                "skipped": op.get("files_skipped", 0) or 0,
                "remaining": op.get("remaining_files", 0) or 0,
                "duplicates": op["duplicates_found"],
                "future_dates": op.get("future_dates", 0) or 0,
                "unknown_dates": op.get("unknown_dates", 0) or 0,
                "corrupted": op.get("corrupted_files", 0) or 0,
                "junk": op.get("junk_files", 0) or 0,
                "already_in_destination": op.get("already_in_destination", 0) or 0,
                "companions": op.get("companion_files", 0) or 0,
                "incomplete_units": op.get("incomplete_units", 0) or 0,
                "unmatched_companions": op.get("unmatched_companions", 0) or 0,
            },
            # `summary` counts photos and videos with their companions apart; this
            # counts every listed file, as the history and the report show it.
            "file_counts": file_counts,
            "statistics": statistics,
            "files": files,
        }

    async def get_report(self, operation_id: str) -> dict[str, Any]:
        """Return full operation report.

        Raises:
            OperationNotFoundError: if *operation_id* does not exist.
        """
        return await asyncio.to_thread(self._get_report_sync, operation_id)

    # ------------------------------------------------------------------ #
    # Export                                                                #
    # ------------------------------------------------------------------ #

    async def export(
        self,
        operation_id: str,
        fmt: Literal["csv", "json"],
    ) -> tuple[str, str, str]:
        """Export report as CSV or JSON.

        Raises:
            OperationNotFoundError: if *operation_id* does not exist.
        """
        # Use the sync core directly (not self.get_report) to avoid a nested
        # thread hop — to_thread already runs us in a thread here.
        report = await asyncio.to_thread(self._get_report_sync, operation_id)
        files = report.get("files", [])

        if fmt == "json":
            content = json.dumps(report, indent=2, default=str)
            return content, "application/json", f"report_{operation_id}.json"

        buf = io.StringIO()
        if files:
            # Mirror the JSON-report column set so CSV exports are not less
            # rich than what the UI shows.
            fieldnames = [
                "source_path",
                "source_root",
                "dest_path",
                "would_be_destination",
                "extracted_date",
                "metadata_source",
                "action",
                "status",
                "error_message",
                "file_size",
                "file_type",
                "tags",
                "category",
                "camera_model",
                "duplicate_type",
                "duplicate_similarity",
                "duplicate_of",
                "covered_by",
                "suspicious",
                "unit_id",
                "companion_role",
                "unit_primary_path",
            ]
            writer = csv.DictWriter(buf, fieldnames=fieldnames, extrasaction="ignore")
            writer.writeheader()
            for f in files:
                row = {k: f.get(k, "") for k in fieldnames}
                if isinstance(row.get("tags"), list):
                    row["tags"] = ",".join(row["tags"])
                writer.writerow({key: _csv_text(value) for key, value in row.items()})
        return buf.getvalue(), "text/csv", f"report_{operation_id}.csv"

    # ------------------------------------------------------------------ #
    # List operations (History panel)                                       #
    # ------------------------------------------------------------------ #

    def _count_records(self, conn: sqlite3.Connection, run_ids: list[str]) -> None:
        """Count the file records of runs not counted yet, exactly as the report does.

        A run shows the same numbers in the history and once it is opened. One
        without records keeps the totals stored with it.
        """
        missing = [run_id for run_id in run_ids if run_id not in self._counts]
        for start in range(0, len(missing), _IDS_PER_QUERY):
            ids = missing[start : start + _IDS_PER_QUERY]
            rows = conn.execute(
                f"""
                SELECT operation_id, {_RECORD_COUNTS} FROM file_operations
                WHERE operation_id IN ({", ".join("?" * len(ids))})
                GROUP BY operation_id
                """,
                ids,
            )
            counted = {row["operation_id"]: dict(row) for row in rows}
            for run_id in ids:
                counts = counted.get(run_id, {})
                counts.pop("operation_id", None)
                self._counts[run_id] = counts

    def _list_operations_sync(
        self,
        limit: int,
        offset: int,
        search: str | None = None,
        result: str | None = None,
        days: int | None = None,
    ) -> dict[str, Any]:
        """Synchronous core for list_operations — must be called via asyncio.to_thread."""
        needle = _search_key(search or "")
        conditions: list[str] = []
        values: list[Any] = []
        if needle:
            conditions.append("history_matches(source_path, dest_path, source_roots)")
        if result == "attention":
            conditions.append("outcome NOT IN ('completed', 'cancelled')")
        elif result is not None:
            conditions.append("outcome = ?")
            values.append({"success": "completed", "cancelled": "cancelled"}[result])
        if days is not None:
            conditions.append("datetime(execution_date) >= datetime('now', ?)")
            values.append(f"-{days} days")
        where = f"WHERE {' AND '.join(conditions)}" if conditions else ""
        with self._history_lock, self._db._connect() as conn:
            if needle:
                # LIKE folds only ASCII and would see the JSON-escaped root paths.
                conn.create_function(
                    "history_matches",
                    3,
                    lambda source, dest, roots: _history_matches(needle, source, dest, roots),
                )
            # Newest first. One small row per run is enough for every sum.
            stored = ", ".join(f"{sql} AS {group}" for group, sql in _SUMMARY_COUNTS.items())
            runs = [
                dict(row)
                for row in conn.execute(
                    f"SELECT id, execution_date, {stored} FROM operations {where}"
                    " ORDER BY execution_date DESC, id",
                    values,
                )
            ]
            self._count_records(conn, [run["id"] for run in runs])
            for run in runs:
                run.update(self._counts.get(run["id"], {}))
            page = {run["id"]: run for run in runs[offset : offset + limit]}
            rows = conn.execute(
                f"""
                SELECT id, execution_date, started_at, finished_at, outcome,
                       run_mode, transfer_mode,
                       source_path, source_roots, dest_path,
                       total_files, files_sorted, files_failed, files_skipped,
                       duplicates_found, future_dates, unknown_dates, corrupted_files,
                       junk_files, already_in_destination,
                       incomplete_units, unmatched_companions,
                       remaining_files, duration_seconds
                FROM operations
                WHERE id IN ({", ".join("?" * len(page))})
                """,
                list(page),
            ).fetchall()

        found = {}
        for row in rows:
            operation = dict(row)
            operation["source_roots"] = _json_objects(operation.get("source_roots"))
            operation["counts"] = {group: page[row["id"]][group] for group in RECORD_STATUS_GROUPS}
            found[row["id"]] = operation
        operations = [found[run_id] for run_id in page if run_id in found]
        totals = {group: sum(run[group] for run in runs) for group in RECORD_STATUS_GROUPS}

        return {
            "operations": operations,
            "total": len(runs),
            "totals": {"runs": len(runs), **totals, "timeline": _timeline(runs)},
            "limit": limit,
            "offset": offset,
        }

    async def list_operations(
        self,
        limit: int = 20,
        offset: int = 0,
        search: str | None = None,
        result: str | None = None,
        days: int | None = None,
    ) -> dict[str, Any]:
        """Return paginated list of past sorting operations, newest first."""
        return await asyncio.to_thread(
            self._list_operations_sync, limit, offset, search, result, days
        )

    def _clear_all_history_sync(self) -> dict[str, Any]:
        """Synchronous core for clear_all_history — must be called via asyncio.to_thread."""
        with self._history_lock:
            with self._db._connect() as conn:
                conn.execute("DELETE FROM file_operations")
                conn.execute("DELETE FROM operations")
            self._counts.clear()
        return {"cleared": True}

    async def clear_all_history(self) -> dict[str, Any]:
        """Delete every operation and its file records from the database."""
        return await asyncio.to_thread(self._clear_all_history_sync)


def _search_key(value: str) -> str:
    # macOS hands out decomposed paths, keyboards type composed ones.
    return unicodedata.normalize("NFC", value).casefold().strip()


def _history_matches(needle: str, source: Any, dest: Any, roots: Any) -> bool:
    haystack = [source, dest]
    for root in _json_objects(roots):
        haystack += [root.get("path"), root.get("display_name")]
    return any(needle in _search_key(str(item)) for item in haystack if item)


def _json_list(value: Any) -> list[str]:
    if not value:
        return []
    try:
        decoded = json.loads(str(value))
    except (TypeError, ValueError):
        return []
    return [str(item) for item in decoded] if isinstance(decoded, list) else []


def _json_objects(value: Any) -> list[dict[str, Any]]:
    if not value:
        return []
    try:
        decoded = json.loads(str(value))
    except (TypeError, ValueError):
        return []
    if not isinstance(decoded, list):
        return []
    return [item for item in decoded if isinstance(item, dict)]
