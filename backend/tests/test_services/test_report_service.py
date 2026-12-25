"""Tests for ReportService — get_report, list_operations, and export."""

from __future__ import annotations

import json
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from app.core.database import DatabaseManager
from app.services.report_service import ReportService


@pytest.fixture()
def report_service(db_with_operation: tuple[str, DatabaseManager]) -> tuple[ReportService, str]:
    operation_id, test_db = db_with_operation
    return ReportService(db_manager=test_db), operation_id


# ------------------------------------------------------------------ #
# get_report — new data contract                                        #
# ------------------------------------------------------------------ #


@pytest.mark.asyncio
async def test_get_report_returns_operation_id(report_service: tuple[ReportService, str]) -> None:
    svc, operation_id = report_service
    report = await svc.get_report(operation_id)

    assert report["operation_id"] == operation_id


@pytest.mark.asyncio
async def test_get_report_returns_source_and_dest(
    report_service: tuple[ReportService, str],
) -> None:
    svc, operation_id = report_service
    report = await svc.get_report(operation_id)

    assert report["source_path"] == "/source"
    assert report["dest_path"] == "/dest"


@pytest.mark.asyncio
async def test_get_report_names_the_roots_deliberately_skipped_for_the_run(
    db_with_operation: tuple[str, DatabaseManager],
) -> None:
    operation_id, test_db = db_with_operation
    skipped = ["/media/offline-camera", "/media/archive"]
    with test_db._connect() as conn:
        conn.execute(
            "UPDATE operations SET excluded_roots = ? WHERE id = ?",
            (json.dumps(skipped), operation_id),
        )

    report = await ReportService(test_db).get_report(operation_id)

    assert report["excluded_roots"] == skipped


@pytest.mark.asyncio
async def test_get_report_preserves_outcome_timing_sources_and_remaining_work(
    db_with_operation: tuple[str, DatabaseManager],
) -> None:
    operation_id, test_db = db_with_operation
    sources = [
        {"root_id": "camera", "role": "input", "path": "/media/camera", "display_name": "Camera"},
        {
            "root_id": "archive",
            "role": "reference",
            "path": "/media/archive",
            "display_name": None,
        },
    ]
    with test_db._connect() as conn:
        conn.execute(
            """
            UPDATE operations
               SET outcome = ?, source_roots = ?, started_at = ?, finished_at = ?,
                   files_skipped = ?, remaining_files = ?, unmatched_companions = ?
             WHERE id = ?
            """,
            (
                "cancelled",
                json.dumps(sources),
                "2026-08-09T10:00:00+00:00",
                "2026-08-09T10:01:00+00:00",
                3,
                7,
                2,
                operation_id,
            ),
        )

    report = await ReportService(test_db).get_report(operation_id)

    assert report["outcome"] == "cancelled"
    assert report["source_roots"] == sources
    assert report["started_at"] == "2026-08-09T10:00:00+00:00"
    assert report["finished_at"] == "2026-08-09T10:01:00+00:00"
    assert report["summary"]["skipped"] == 3
    assert report["summary"]["remaining"] == 7
    assert report["summary"]["unmatched_companions"] == 2


@pytest.mark.asyncio
async def test_get_report_returns_summary(report_service: tuple[ReportService, str]) -> None:
    svc, operation_id = report_service
    report = await svc.get_report(operation_id)

    summary = report["summary"]
    assert summary["total"] == 100
    assert summary["sorted"] == 95
    assert "failed" in summary
    assert "duplicates" in summary
    assert "future_dates" in summary
    assert "unknown_dates" in summary
    assert "corrupted" in summary
    # P0-engine outcome buckets are surfaced too (0 when the features are off).
    assert "junk" in summary
    assert "already_in_destination" in summary


@pytest.mark.asyncio
async def test_get_report_includes_files(report_service: tuple[ReportService, str]) -> None:
    svc, operation_id = report_service
    report = await svc.get_report(operation_id)

    files = report["files"]
    assert len(files) == 2
    assert any(f["status"] == "success" for f in files)
    assert any(f["status"] == "unknown_date" for f in files)


@pytest.mark.asyncio
async def test_get_report_files_have_tags_list(report_service: tuple[ReportService, str]) -> None:
    """Each file entry has a 'tags' field that is a list."""
    svc, operation_id = report_service
    report = await svc.get_report(operation_id)

    for f in report["files"]:
        assert "tags" in f
        assert isinstance(f["tags"], list)


# ------------------------------------------------------------------ #
# suspicious flag round-trip (Cycle 2 — dead-UI contract fix)           #
# ------------------------------------------------------------------ #


@pytest.mark.asyncio
async def test_get_report_suspicious_flag_is_real_bool(
    db_with_operation: tuple[str, DatabaseManager],
) -> None:
    """The stored 0/1 suspicious flag is surfaced as a Python bool.

    The frontend keys on `f.suspicious === true`, and in JS `1 === true` is
    False — so the report must return real booleans, not SQLite's 0/1 ints.
    """
    operation_id, test_db = db_with_operation
    with test_db._connect() as conn:
        conn.execute(
            """
            INSERT INTO file_operations
                (id, operation_id, source_path, dest_path, extracted_date,
                 metadata_source, action, status, error_message, file_size,
                 file_type, suspicious)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "file_op_susp",
                operation_id,
                "/source/clock_reset.jpg",
                "/dest/2000/01/clock_reset.jpg",
                "2000-01-01",
                "filename",
                "copy",
                "success",
                "Suspicious EXIF: year before 2000",
                2048,
                ".jpg",
                1,
            ),
        )

    svc = ReportService(db_manager=test_db)
    report = await svc.get_report(operation_id)

    by_id = {f["id"]: f for f in report["files"]}
    assert by_id["file_op_susp"]["suspicious"] is True
    # The pre-seeded non-suspicious records must read back as a real False.
    assert by_id["file_op_001"]["suspicious"] is False


@pytest.mark.asyncio
async def test_export_csv_includes_suspicious_column(
    report_service: tuple[ReportService, str],
) -> None:
    svc, operation_id = report_service
    content, _, _ = await svc.export(operation_id, "csv")
    header = content.splitlines()[0]
    assert "suspicious" in header


# ------------------------------------------------------------------ #
# Fix 6 regression: 404 for missing operation                          #
# ------------------------------------------------------------------ #


@pytest.mark.asyncio
async def test_get_report_raises_for_unknown_id(
    db_with_operation: tuple[str, DatabaseManager],
) -> None:
    """get_report raises OperationNotFoundError for an unknown operation_id."""
    from app.core.exceptions import OperationNotFoundError

    _, test_db = db_with_operation
    svc = ReportService(db_manager=test_db)
    with pytest.raises(OperationNotFoundError, match="not found"):
        await svc.get_report("nonexistent_id")


# ------------------------------------------------------------------ #
# export — JSON                                                          #
# ------------------------------------------------------------------ #


@pytest.mark.asyncio
async def test_export_json_is_valid_json(report_service: tuple[ReportService, str]) -> None:
    svc, operation_id = report_service
    content, media_type, filename = await svc.export(operation_id, "json")

    data = json.loads(content)
    assert data["operation_id"] == operation_id
    assert "files" in data
    assert media_type == "application/json"
    assert filename.endswith(".json")


@pytest.mark.asyncio
async def test_export_json_contains_operation_id(report_service: tuple[ReportService, str]) -> None:
    svc, operation_id = report_service
    content, _, _ = await svc.export(operation_id, "json")
    assert operation_id in content


@pytest.mark.asyncio
async def test_export_raises_for_unknown_id(db_with_operation: tuple[str, DatabaseManager]) -> None:
    """export raises OperationNotFoundError for an unknown operation_id."""
    from app.core.exceptions import OperationNotFoundError

    _, test_db = db_with_operation
    svc = ReportService(db_manager=test_db)
    with pytest.raises(OperationNotFoundError, match="not found"):
        await svc.export("no_such_op", "json")


# ------------------------------------------------------------------ #
# export — CSV                                                           #
# ------------------------------------------------------------------ #


@pytest.mark.asyncio
async def test_export_csv_has_correct_media_type(report_service: tuple[ReportService, str]) -> None:
    svc, operation_id = report_service
    content, media_type, filename = await svc.export(operation_id, "csv")

    assert media_type == "text/csv"
    assert filename.endswith(".csv")


@pytest.mark.asyncio
async def test_export_csv_contains_header_row(report_service: tuple[ReportService, str]) -> None:
    svc, operation_id = report_service
    content, _, _ = await svc.export(operation_id, "csv")

    # CSV should have a header line
    lines = [line for line in content.splitlines() if line.strip()]
    assert len(lines) >= 1
    header = lines[0]
    assert "source_path" in header


@pytest.mark.asyncio
async def test_export_csv_has_data_rows(report_service: tuple[ReportService, str]) -> None:
    svc, operation_id = report_service
    content, _, _ = await svc.export(operation_id, "csv")

    lines = [line for line in content.splitlines() if line.strip()]
    # header + at least 2 file_operation rows
    assert len(lines) >= 3


# ------------------------------------------------------------------ #
# Filename conventions                                                   #
# ------------------------------------------------------------------ #


@pytest.mark.asyncio
async def test_export_filename_includes_operation_id(
    report_service: tuple[ReportService, str],
) -> None:
    svc, operation_id = report_service
    _, _, json_filename = await svc.export(operation_id, "json")
    _, _, csv_filename = await svc.export(operation_id, "csv")

    assert operation_id in json_filename
    assert operation_id in csv_filename


# ------------------------------------------------------------------ #
# list_operations                                                        #
# ------------------------------------------------------------------ #


@pytest.mark.asyncio
async def test_list_operations_returns_paginated_result(
    db_with_operation: tuple[str, DatabaseManager],
) -> None:
    _, test_db = db_with_operation
    svc = ReportService(db_manager=test_db)
    result = await svc.list_operations(limit=10, offset=0)

    assert "operations" in result
    assert "total" in result
    assert "limit" in result
    assert "offset" in result
    assert result["total"] >= 1
    assert result["limit"] == 10
    assert result["offset"] == 0


@pytest.mark.asyncio
async def test_list_operations_includes_inserted_operation(
    db_with_operation: tuple[str, DatabaseManager],
) -> None:
    operation_id, test_db = db_with_operation
    svc = ReportService(db_manager=test_db)
    result = await svc.list_operations()

    ids = [op["id"] for op in result["operations"]]
    assert operation_id in ids
    operation = next(op for op in result["operations"] if op["id"] == operation_id)
    assert operation["outcome"] == "unknown"
    assert operation["source_roots"] == []
    assert operation["files_skipped"] == 2
    assert operation["remaining_files"] == 0


def _store_runs(
    db: DatabaseManager, runs: Sequence[tuple[str, str, str, Sequence[dict[str, str]]]]
) -> None:
    with db._connect() as conn:
        for index, (run_id, source, dest, roots) in enumerate(runs):
            conn.execute(
                "INSERT INTO operations (id, execution_date, source_path, dest_path, source_roots)"
                " VALUES (?, ?, ?, ?, ?)",
                (run_id, f"2024-01-01T00:{index:02d}:00", source, dest, json.dumps(roots)),
            )


@pytest.mark.asyncio
async def test_history_search_covers_runs_beyond_the_first_page(test_db: DatabaseManager) -> None:
    """The oldest run matches, and paging counts the matches rather than the history."""
    _store_runs(
        test_db,
        [("old", "/phone/Österreich", "/sorted", [])]
        + [(f"run{index}", "/camera", "/sorted", []) for index in range(25)]
        + [("new", "/phone/österreich 2", "/sorted", [])],
    )
    service = ReportService(test_db)

    first = await service.list_operations(limit=1, offset=0, search=" ÖSTERREICH ")
    second = await service.list_operations(limit=1, offset=1, search="österreich")

    assert [item["id"] for item in first["operations"]] == ["new"]
    assert [item["id"] for item in second["operations"]] == ["old"]
    assert first["total"] == second["total"] == 2
    assert (await service.list_operations(search="  "))["total"] == 27


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("search", "found"),
    [
        ("Mum's", True),
        (r"d:\backup\phone", True),
        ("root_id", False),
        ("%", False),
        ("' OR 1=1 --", False),
    ],
)
async def test_history_search_reads_every_input_root_literally(
    test_db: DatabaseManager, search: str, found: bool
) -> None:
    roots = [
        {"root_id": "a", "path": "C:\\one"},
        {"root_id": "b", "path": r"D:\Backup\Phone", "display_name": "Mum's phone"},
    ]
    _store_runs(test_db, [("run", "C:\\one", "E:\\sorted", roots)])
    result = await ReportService(test_db).list_operations(search=search)
    assert result["total"] == int(found)
    assert len(result["operations"]) == int(found)


@pytest.mark.asyncio
async def test_history_filters_by_result_and_period_and_sums_every_match(
    test_db: DatabaseManager,
) -> None:
    """The totals describe all matching runs, not the page that was asked for."""
    now = datetime.now(tz=UTC)
    runs = [
        ("fresh", now.isoformat(), "completed", 10, 0),
        ("also", (now - timedelta(days=2)).isoformat(), "completed", 5, 0),
        ("broken", (now - timedelta(days=3)).isoformat(), "partial", 2, 1),
        ("stopped", (now - timedelta(days=4)).isoformat(), "cancelled", 1, 0),
        ("ancient", "2020-01-05T10:00:00", "completed", 100, 0),
        ("legacy", "2019-01-05T10:00:00", "unknown", 7, 0),
    ]
    with test_db._connect() as conn:
        conn.executemany(
            "INSERT INTO operations (id, execution_date, source_path, dest_path, outcome,"
            " files_sorted, files_failed) VALUES (?, ?, '/camera', '/sorted', ?, ?, ?)",
            runs,
        )
    service = ReportService(test_db)

    async def ids(**filters: Any) -> list[str]:
        found = await service.list_operations(**filters)
        assert found["total"] == found["totals"]["runs"] == len(found["operations"])
        return [item["id"] for item in found["operations"]]

    assert await ids(result="success") == ["fresh", "also", "ancient"]
    assert await ids(result="attention") == ["broken", "legacy"]
    assert await ids(result="cancelled") == ["stopped"]
    assert await ids(result="success", days=30, search="CAMERA") == ["fresh", "also"]

    page = await service.list_operations(limit=1, days=30)
    assert len(page["operations"]) == 1
    assert (page["totals"]["runs"], page["totals"]["sorted"]) == (4, 18)
    assert page["totals"]["attention"] == 1
    assert sum(month["sorted"] for month in page["totals"]["timeline"]["points"]) == 18
    everything = (await service.list_operations())["totals"]["timeline"]
    assert everything["unit"] == "month"
    assert [month["start"] for month in everything["points"][:2]] == ["2019-01", "2020-01"]
    empty = await service.list_operations(search="nowhere")
    assert empty["totals"]["runs"] == empty["totals"]["sorted"] == 0


@pytest.mark.asyncio
async def test_history_counts_a_run_exactly_as_its_records_do(test_db: DatabaseManager) -> None:
    """A photo with its sidecar is two records; the unit totals would say one."""
    statuses = ["success", "success", "already_in_destination", "unmatched_companion"]
    with test_db._connect() as conn:
        conn.execute(
            "INSERT INTO operations (id, execution_date, source_path, dest_path, outcome,"
            " files_sorted, already_in_destination, unmatched_companions, files_skipped)"
            " VALUES ('run', '2026-01-05T10:00:00', '/camera', '/sorted', 'partial', 1, 1, 0, 9)"
        )
        conn.executemany(
            "INSERT INTO file_operations (id, operation_id, source_path, status)"
            " VALUES (?, 'run', ?, ?)",
            [(str(i), f"/camera/{i}", status) for i, status in enumerate(statuses)],
        )
    found = await ReportService(test_db).list_operations()
    expected = {"sorted": 2, "duplicates": 1, "quarantined": 0, "skipped": 0, "attention": 1}
    assert found["operations"][0]["counts"] == expected
    assert expected.items() <= found["totals"].items()
    assert found["totals"]["timeline"]["points"] == [
        {
            "start": "2026-01-05",
            "sorted": 2,
            "duplicates": 1,
            "quarantined": 0,
            "attention": 1,
        }
    ]


@pytest.mark.asyncio
async def test_csv_text_cannot_run_as_a_spreadsheet_formula(
    db_with_operation: tuple[str, DatabaseManager],
) -> None:
    operation_id, test_db = db_with_operation
    with test_db._connect() as conn:
        conn.execute("""UPDATE file_operations SET tags = '["=1+1"]', category = '@home'""")
    svc = ReportService(db_manager=test_db)

    csv_text, _, _ = await svc.export(operation_id, "csv")
    json_text, _, _ = await svc.export(operation_id, "json")

    assert "'=1+1" in csv_text and "'@home" in csv_text
    assert '"=1+1"' in json_text and '"@home"' in json_text


@pytest.mark.asyncio
async def test_an_older_report_names_no_place_and_no_match_for_a_blocked_file(
    report_service: tuple[ReportService, str], test_db: DatabaseManager
) -> None:
    """Version 2 noted what was intended and assumed, also when the transfer refused it."""
    service, operation_id = report_service
    with test_db._connect() as conn:
        conn.execute(
            "UPDATE file_operations SET status = 'blocked', dest_path = '/out/a.xmp',"
            " would_be_destination = NULL, duplicate_type = 'exact', duplicate_similarity = 100,"
            " duplicate_of = '/out/b.xmp' WHERE operation_id = ?",
            (operation_id,),
        )
    report = await service.get_report(operation_id)
    assert {file["dest_path"] for file in report["files"]} == {None}
    assert {file["would_be_destination"] for file in report["files"]} == {"/out/a.xmp"}
    matches = {
        (file["duplicate_type"], file["duplicate_similarity"], file["duplicate_of"])
        for file in report["files"]
    }
    assert matches == {(None, None, None)}
    assert report["statistics"]["largest_files"] == []
