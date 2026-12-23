"""The readable lines of the live log: one per file, for the window only."""

from __future__ import annotations

import pytest

from app.core.log_queue import subscribe, unsubscribe
from app.services.run_log import publish_file_lines, publish_phase


def _record(status: str, **extra: object) -> dict[str, object]:
    return {"status": status, "source_path": "C:/in/a.jpg", "dest_path": None, **extra}


def test_each_file_and_phase_becomes_one_line() -> None:
    queue = subscribe()
    try:
        publish_phase("sorting", 2)
        publish_file_lines(
            [
                _record("success", dest_path="C:/out/2025/a.jpg"),
                _record("failed", error_message="disk full"),
            ]
        )
        phase, sorted_line, failed = (queue.get_nowait() for _ in range(3))
    finally:
        unsubscribe(queue)

    assert (phase["message"], phase["context"]) == ("run.phase", {"phase": "sorting", "total": 2})
    assert sorted_line["message"] == failed["message"] == "run.file"
    assert sorted_line["level"] == "info"
    assert sorted_line["context"]["destination"] == "C:/out/2025/a.jpg"
    assert failed["level"] == "error"
    assert failed["context"]["error"] == "disk full"


def test_the_lines_with_file_names_stay_out_of_the_log_file(
    caplog: pytest.LogCaptureFixture,
) -> None:
    publish_file_lines([_record("success")])
    assert "a.jpg" not in caplog.text


def test_a_date_that_could_not_be_corrected_is_a_warning() -> None:
    queue = subscribe()
    try:
        publish_file_lines([_record("success", error_message="date not written")])
        line = queue.get_nowait()
    finally:
        unsubscribe(queue)
    assert line["level"] == "warning"
