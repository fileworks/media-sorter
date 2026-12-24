"""CLI transport and command behavior for long-running tasks."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import httpx
import pytest
from click.testing import CliRunner

_REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(_REPO_ROOT))

from cli.main import cli  # noqa: E402
from cli.utils.api_client import APIClient, APIClientError  # noqa: E402


def _response(request: httpx.Request, status: int, payload: dict[str, Any]) -> httpx.Response:
    return httpx.Response(status, request=request, content=json.dumps(payload).encode())


def test_client_sends_capability_from_environment() -> None:
    token = "headless-capability"
    with patch.dict(os.environ, {"MEDIASORT_API_CAPABILITY": token}):
        client = APIClient()
    request = client._http.build_request("GET", "/api/health")
    assert request.headers["X-MediaSorter-Capability"] == token
    client._http.close()


def test_cli_option_passes_capability_without_echoing_it() -> None:
    token = "option-capability"
    fake = MagicMock()
    fake.get_health.return_value = {"status": "ok"}
    with patch("cli.main.APIClient", return_value=fake) as client_class:
        result = CliRunner().invoke(
            cli,
            ["--api-capability", token, "health"],
        )
    assert result.exit_code == 0
    client_class.assert_called_once_with(
        "http://localhost:8000",
        capability=token,
    )
    assert token not in result.output


def test_start_retry_reuses_one_idempotency_key() -> None:
    attempts: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        attempts.append(json.loads(request.content))
        if len(attempts) == 1:
            raise httpx.ReadTimeout("lost", request=request)
        return _response(request, 200, {"task_id": "task-1"})

    client = APIClient()
    client._http.close()
    client._http = httpx.Client(
        base_url=client.base_url,
        transport=httpx.MockTransport(handler),
        timeout=0.1,
    )
    with patch("cli.utils.api_client.time.sleep"):
        assert client.start_scan("stable") == "task-1"
    assert [body["idempotency_key"] for body in attempts] == ["stable", "stable"]


def test_status_timeout_retries_poll_without_starting_again() -> None:
    paths: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        paths.append(request.url.path)
        if len(paths) == 1:
            raise httpx.ReadTimeout("slow poll", request=request)
        assert request.headers["X-MediaSorter-Retry-Attempt"] == "1"
        return _response(
            request,
            200,
            {
                "task_id": "task-1",
                "status": "running",
                "last_event_sequence": 9,
            },
        )

    client = APIClient()
    client._http.close()
    client._http = httpx.Client(
        base_url=client.base_url,
        transport=httpx.MockTransport(handler),
    )
    with patch("cli.utils.api_client.time.sleep"):
        status = client.get_scan_progress("task-1", after_sequence=8)
    assert status["status"] == "running"
    assert paths == ["/api/scan/task-1", "/api/scan/task-1"]


def test_cancel_timeout_retries_only_the_cancel_request() -> None:
    paths: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        paths.append(request.url.path)
        if len(paths) == 1:
            raise httpx.ReadTimeout("slow cancel", request=request)
        return _response(
            request,
            200,
            {
                "task_id": "task-1",
                "status": "running",
                "cancellation_requested": True,
            },
        )

    client = APIClient()
    client._http.close()
    client._http = httpx.Client(
        base_url=client.base_url,
        transport=httpx.MockTransport(handler),
    )
    with patch("cli.utils.api_client.time.sleep"):
        result = client.cancel_scan("task-1")
    assert result["cancellation_requested"] is True
    assert paths == ["/api/scan/task-1/cancel", "/api/scan/task-1/cancel"]


def test_active_task_conflict_is_actionable() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return _response(
            request,
            409,
            {
                "error": "An analysis operation is already active.",
                "code": "CONFLICT",
                "details": {
                    "active_task_id": "active-1",
                    "active_operation_kind": "analysis",
                },
            },
        )

    client = APIClient()
    client._http.close()
    client._http = httpx.Client(
        base_url=client.base_url,
        transport=httpx.MockTransport(handler),
    )
    with pytest.raises(APIClientError, match="active analysis task: active-1"):
        client.start_preview("new")


def test_scan_command_polls_phases_and_surfaces_partial_result() -> None:
    fake = MagicMock()
    fake.start_scan.return_value = "scan-1"
    fake.get_scan_progress.side_effect = [
        {
            "status": "running",
            "progress": {"phase": "scanning_source"},
            "last_event_sequence": 2,
        },
        {
            "status": "completed",
            "progress": {"phase": "scanning_source"},
            "last_event_sequence": 3,
            "partial": True,
            "issues": [{"path": "/offline", "error_class": "OSError"}],
            "result": {
                "total": 0,
                "files": [],
                "excluded_files": 2,
                "partial": True,
                "issues": [],
            },
        },
    ]
    with (
        patch("cli.main.APIClient", return_value=fake),
        patch("cli.main.time.sleep"),
    ):
        result = CliRunner().invoke(cli, ["scan"])
    assert result.exit_code == 0
    assert "Scanning source" in result.output
    assert "Found 0 media file(s)" in result.output
    assert "result is partial" in result.output
    fake.start_scan.assert_called_once()


def test_analysis_command_surfaces_cancelled_terminal_state() -> None:
    fake = MagicMock()
    fake.start_analysis.return_value = "analysis-1"
    fake.get_analysis_progress.return_value = {
        "status": "cancelled",
        "progress": {"phase": "analyzing"},
        "last_event_sequence": 2,
    }
    with patch("cli.main.APIClient", return_value=fake):
        result = CliRunner().invoke(cli, ["analyze"])
    assert result.exit_code == 1
    assert "Analysis was cancelled" in result.output
    fake.start_analysis.assert_called_once()


def test_analysis_command_surfaces_actionable_source_failure() -> None:
    fake = MagicMock()
    fake.start_analysis.return_value = "analysis-1"
    fake.get_analysis_progress.return_value = {
        "status": "failed",
        "progress": {"phase": "validating"},
        "last_event_sequence": 2,
        "failure": {
            "code": "SOURCE_UNAVAILABLE",
            "message": "Source folder is unavailable; check that the drive is mounted.",
        },
    }
    with patch("cli.main.APIClient", return_value=fake):
        result = CliRunner().invoke(cli, ["analyze"])
    assert result.exit_code == 1
    assert "check that the drive is mounted" in result.output
    assert "SOURCE_UNAVAILABLE" in result.output


class _FakeBackend:
    def _client(self, **preview: Any) -> MagicMock:
        client = MagicMock(spec=APIClient)
        client.start_preview.return_value = "preview-task"
        client.get_preview_progress.return_value = {
            "status": "completed",
            "result": {"plan_id": "plan-abc", "stats": {"total": 3}},
        } | preview
        client.start_sorting.return_value = "sort-task"
        return client

    def _invoke(self, client: MagicMock, *args: str, answer: str | None = None) -> Any:
        # The group callback builds its own `APIClient`, so the constructor is
        # what has to be replaced — passing `obj=` would be overwritten.
        with patch("cli.main.APIClient", return_value=client):
            return CliRunner().invoke(cli, list(args), input=answer)


class TestLiveSortHandshake(_FakeBackend):
    """A live run executes a plan somebody has seen.

    `sort start` used to calculate a plan of its own and call it reviewed, so files
    added after the documented `preview` step were sorted without anybody seeing them.
    """

    def test_preview_names_the_plan_that_can_be_run(self) -> None:
        result = self._invoke(self._client(), "preview")

        assert result.exit_code == 0, result.output
        assert "sort start --plan plan-abc" in result.output

    def test_the_reviewed_plan_runs_without_a_new_preview(self) -> None:
        client = self._client()

        result = self._invoke(client, "sort", "start", "--plan", "plan-seen")

        assert result.exit_code == 0, result.output
        client.start_preview.assert_not_called()
        client.start_sorting.assert_called_once_with(dry_run=False, plan_id="plan-seen")

    @pytest.mark.parametrize(("args", "answer"), [((), "y\n"), (("--yes",), None)])
    def test_a_new_plan_is_shown_and_confirmed(
        self, args: tuple[str, ...], answer: str | None
    ) -> None:
        client = self._client()

        result = self._invoke(client, "sort", "start", *args, answer=answer)

        assert result.exit_code == 0, result.output
        assert "Total files:   3" in result.output
        client.start_sorting.assert_called_once_with(dry_run=False, plan_id="plan-abc")

    @pytest.mark.parametrize("answer", ["n\n", ""])
    def test_no_answer_or_a_refusal_starts_nothing(self, answer: str) -> None:
        client = self._client()

        result = self._invoke(client, "sort", "start", answer=answer)

        assert result.exit_code == 1
        assert "--plan plan-abc" in result.output
        client.start_sorting.assert_not_called()

    def test_an_interrupted_preview_is_cancelled_and_starts_nothing(self) -> None:
        client = self._client()
        client.start_preview.return_value = "preview-task"
        client.get_preview_progress.side_effect = KeyboardInterrupt

        result = self._invoke(client, "sort", "start")

        assert result.exit_code == 1
        client.cancel_preview.assert_called_once_with("preview-task")
        client.start_sorting.assert_not_called()

    def test_a_dry_run_needs_no_preview(self) -> None:
        """A preview mutates nothing, so requiring a plan for it would be circular."""
        client = self._client()

        result = self._invoke(client, "sort", "start", "--dry-run")

        assert result.exit_code == 0, result.output
        client.start_preview.assert_not_called()
        client.start_sorting.assert_called_once_with(dry_run=True, plan_id=None)

    def test_a_dry_run_refuses_a_plan(self) -> None:
        client = self._client()

        result = self._invoke(client, "sort", "start", "--dry-run", "--plan", "x")

        assert result.exit_code == 2
        client.start_sorting.assert_not_called()

    @pytest.mark.parametrize(
        "preview",
        [{"result": {}}, {"status": "failed", "error": "disk gone"}, {"status": "cancelled"}],
    )
    def test_a_preview_without_a_plan_starts_nothing(self, preview: dict[str, Any]) -> None:
        client = self._client(**preview)

        result = self._invoke(client, "sort", "start", "--yes")

        assert result.exit_code == 1
        client.start_sorting.assert_not_called()

    @pytest.mark.parametrize(
        "report",
        [
            {"failed": 0, "outcome": "partial", "incomplete_units": 1},
            {"failed": 0, "outcome": "completed_with_warnings", "partial": True},
            {"failed": 0, "outcome": "completed_with_warnings", "uncovered_companions": 1},
            {"failed": 0, "outcome": "completed_with_warnings", "unmatched_companions": 1},
        ],
    )
    def test_a_run_that_left_something_behind_is_not_a_success(
        self, report: dict[str, Any]
    ) -> None:
        client = self._client()
        client.get_sorting_progress.return_value = {"status": "completed"}
        client.get_sorting_report.return_value = report

        result = self._invoke(client, "sort", "start", "--plan", "p", "--watch")

        assert result.exit_code == 1, result.output
        assert "successfully" not in result.output

    @pytest.mark.parametrize(
        ("status", "failed", "code"),
        [
            ("completed", 0, 0),
            ("completed", 2, 1),
            ("cancelled", 0, 1),
            ("failed", 0, 1),
        ],
    )
    def test_the_exit_code_tells_whether_every_file_was_handled(
        self, status: str, failed: int, code: int
    ) -> None:
        client = self._client()
        client.get_sorting_progress.return_value = {"status": status}
        client.get_sorting_report.return_value = {"failed": failed}

        result = self._invoke(client, "sort", "start", "--plan", "p", "--watch")

        assert result.exit_code == code, result.output
        assert (f"Failed:         {failed}" in result.output) == (status == "completed")


class TestSmallCommands(_FakeBackend):
    def test_the_preview_names_extra_copies_and_what_happens_to_the_originals(self) -> None:
        items = [
            {"source": f"/in/{number}.jpg", "destination": f"/out/{number}.jpg", "status": "sort"}
            for number in range(25)
        ]
        items[0] |= {"status": "duplicate", "duplicate_of": "/in/1.jpg"}
        result = {"stats": {"will_skip_duplicate": 1}, "items": items}
        result["impact"] = {"source_mutations": 25}
        client = self._client(result=result)

        short = self._invoke(client, "preview").output
        assert "Extra copies:  1" in short
        assert "as a copy of /in/1.jpg" in short
        assert "are removed" in short
        assert "/in/24.jpg" not in short
        assert "/in/24.jpg" in self._invoke(client, "preview", "--all").output

    @pytest.mark.parametrize("move", [False, True])
    def test_the_preview_names_every_companion(self, move: bool) -> None:
        companions = [
            {"source": "/in/a.xmp", "destination": "/out/a.xmp"},
            {"source": "/in/a.aae", "destination": "/out/a.aae", "repair": True},
            {"source": "/in/a.wav", "destination": None, "warning": "Another one is there."},
        ]
        item = {"source": "/in/a.jpg", "destination": "/out/a.jpg", "companions": companions}
        client = self._client(
            result={"items": [item], "impact": {"source_mutations": 2 if move else 0}}
        )

        output = self._invoke(client, "preview", "--all").output

        assert "2 placed beside their main file, 1 stay" in output
        assert f"/out/a.xmp  ({'move' if move else 'copy'})" in output
        assert "/out/a.aae  (added to the library, copy)" in output
        assert "with /in/a.wav" in output
        assert "Another one is there." in output

    def test_an_export_does_not_replace_a_file(self, tmp_path: Path) -> None:
        client = self._client()
        client.export_report.return_value = b"{}"
        target = tmp_path / "photo.jpg"
        target.write_bytes(b"photo")
        command = ("report", "export", "op-1", "-o", str(target))

        assert self._invoke(client, *command).exit_code == 1
        assert target.read_bytes() == b"photo"
        assert self._invoke(client, *command, "--force").exit_code == 0
        assert target.read_bytes() == b"{}"

    def test_an_audit_accepts_a_folder_only_the_server_has(self) -> None:
        client = self._client()
        client.start_audit.return_value = "audit-task"
        client.get_audit_progress.return_value = {"status": "completed", "result": {}}

        result = self._invoke(client, "audit", "/media/only-in-docker")

        assert result.exit_code == 0, result.output
        assert client.start_audit.call_args.args == ("/media/only-in-docker",)

    def test_leaving_the_live_view_is_not_a_success(self) -> None:
        client = self._client()
        client.get_sorting_progress.side_effect = KeyboardInterrupt
        assert self._invoke(client, "sort", "status", "t", "--watch").exit_code == 130


@pytest.mark.parametrize(
    "url",
    ["http://localhost:8000", "http://localhost.:8000", "http://127.1", "https://nas.example:8443"],
)
def test_the_server_is_never_reached_through_a_proxy(
    monkeypatch: pytest.MonkeyPatch, url: str
) -> None:
    for name in ("HTTP_PROXY", "HTTPS_PROXY"):
        monkeypatch.setenv(name, "http://proxy.example:3128")
    monkeypatch.setenv("NO_PROXY", "")
    client = APIClient(url)
    assert client._http._transport_for_url(httpx.URL(url)) is client._http._transport


def _client_with(handler: Any) -> APIClient:
    client = APIClient()
    client._http.close()
    client._http = httpx.Client(
        base_url=client.base_url, transport=httpx.MockTransport(handler), timeout=0.1
    )
    return client


def test_the_api_client_omits_plan_id_when_there_is_none() -> None:
    """A dry run must not send `plan_id: null` and imply one was considered."""
    captured: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured.update(json.loads(request.content))
        return _response(request, 200, {"task_id": "t1"})

    with patch("cli.utils.api_client.time.sleep"):
        assert _client_with(handler).start_sorting(dry_run=True) == "t1"

    assert captured["dry_run"] is True
    assert "plan_id" not in captured


def test_the_api_client_sends_plan_id_for_a_live_run() -> None:
    captured: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured.update(json.loads(request.content))
        return _response(request, 200, {"task_id": "t1"})

    with patch("cli.utils.api_client.time.sleep"):
        assert _client_with(handler).start_sorting(dry_run=False, plan_id="plan-abc") == "t1"

    assert captured["dry_run"] is False
    assert captured["plan_id"] == "plan-abc"


def _run_with_code_page(script: str) -> subprocess.CompletedProcess[bytes]:
    """Run the CLI as Windows does when its output is redirected."""
    return subprocess.run(
        [sys.executable, "-c", script],
        cwd=_REPO_ROOT,
        env={**os.environ, "PYTHONIOENCODING": "cp1252", "PYTHONUTF8": "0"},
        capture_output=True,
        timeout=60,
        check=False,
    )


_STUB = """
from unittest.mock import MagicMock, patch
from cli.main import cli
client = MagicMock()
client.start_sorting.return_value = "task-1"
client.export_report.return_value = "Ordner/\\u732b \\u2713.jpg".encode()
client.get_health.side_effect = RuntimeError("caf\\u00e9 \\u732b")
with patch("cli.main.APIClient", return_value=client):
    cli({args!r})
"""


def test_a_started_sort_is_not_reported_as_an_error_on_a_legacy_console() -> None:
    result = _run_with_code_page(_STUB.format(args=["sort", "start", "--dry-run"]))
    assert result.returncode == 0, result.stderr
    assert b"OK Sort started (dry-run): task-1" in result.stdout


def test_a_failure_stays_readable_on_a_legacy_console() -> None:
    result = _run_with_code_page(_STUB.format(args=["health"]))
    assert result.returncode == 1
    assert "X Backend unreachable: café \\u732b".encode("cp1252") in result.stderr


def test_a_redirected_report_keeps_its_bytes() -> None:
    result = _run_with_code_page(_STUB.format(args=["report", "export", "op-1"]))
    assert result.returncode == 0, result.stderr
    assert result.stdout == "Ordner/猫 ✓.jpg".encode()
