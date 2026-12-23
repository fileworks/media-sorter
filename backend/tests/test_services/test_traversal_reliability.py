"""Shared source-validation and traversal reliability contracts."""

from __future__ import annotations

import asyncio
import os
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from app.background_tasks.task_manager import CancellationToken, Task
from app.core.exceptions import SourceUnavailableError
from app.core.sort_plan import destination_shape, measure_destination
from app.services.dedup_index import DedupIndex
from app.services.discovery import DiscoveryStats, TraversalRules, walk
from app.services.duplicate_service import DuplicateService
from app.services.filesystem_service import FileSystemService
from app.utils.path_utils import is_volume_root, validate_source_root
from tests.capabilities import requires_symlinks


def test_valid_empty_source_is_not_an_error(tmp_path: Path) -> None:
    root = validate_source_root(str(tmp_path))
    result = asyncio.run(FileSystemService().traverse(root))
    assert result.files == []
    assert result.partial is False
    assert result.cancelled is False


@pytest.mark.parametrize("value", ["", "   ", None])
def test_unset_source_has_one_structured_error(value: str | None) -> None:
    with pytest.raises(SourceUnavailableError) as excinfo:
        validate_source_root(value)
    assert excinfo.value.code == "SOURCE_UNAVAILABLE"
    assert excinfo.value.details["reason"] == "unset"


def test_missing_and_non_directory_sources_have_structured_reasons(tmp_path: Path) -> None:
    missing = tmp_path / "offline"
    with pytest.raises(SourceUnavailableError) as missing_error:
        validate_source_root(str(missing))
    assert missing_error.value.details == {
        "path": str(missing),
        "reason": "missing",
    }

    file_path = tmp_path / "photo.jpg"
    file_path.write_bytes(b"x")
    with pytest.raises(SourceUnavailableError) as file_error:
        validate_source_root(str(file_path))
    assert file_error.value.details == {
        "path": str(file_path),
        "reason": "not_directory",
    }


def test_root_probe_failure_is_terminal(tmp_path: Path) -> None:
    with patch("app.utils.path_utils.os.scandir", side_effect=PermissionError("denied")):
        with pytest.raises(SourceUnavailableError) as excinfo:
            validate_source_root(str(tmp_path))
    assert excinfo.value.details["reason"] == "root_inaccessible"


def test_recursion_depth_exclusions_and_size_use_one_contract(tmp_path: Path) -> None:
    root_file = tmp_path / "root.jpg"
    root_file.write_bytes(b"x" * 2048)
    child = tmp_path / "child"
    child.mkdir()
    (child / "included.jpg").write_bytes(b"x" * 2048)
    (child / "small.jpg").write_bytes(b"x")
    grandchild = child / "deep"
    grandchild.mkdir()
    (grandchild / "too-deep.jpg").write_bytes(b"x" * 2048)
    excluded = tmp_path / "skip"
    excluded.mkdir()
    (excluded / "hidden.jpg").write_bytes(b"x" * 2048)

    service = FileSystemService()
    flat = asyncio.run(service.traverse(tmp_path, recursive=False))
    assert flat.files == [root_file]

    bounded = asyncio.run(
        service.traverse(
            tmp_path,
            recursive=True,
            max_depth=1,
            exclude_patterns=["skip"],
            min_file_size_kb=1,
        )
    )
    assert bounded.files == [child / "included.jpg", root_file]
    assert bounded.excluded_by_size == 1
    assert bounded.excluded_directories == 1


def test_cancellation_during_directory_iteration_is_observed(tmp_path: Path) -> None:
    for number in range(20):
        (tmp_path / f"{number:02}.jpg").write_bytes(b"x")
    token = CancellationToken()
    real_iterdir = Path.iterdir

    def cancelling_iterdir(path: Path) -> Iterator[Path]:
        for index, entry in enumerate(real_iterdir(path)):
            if index == 3:
                token.set()
            yield entry

    with patch.object(Path, "iterdir", cancelling_iterdir):
        result = FileSystemService()._traverse_sync(tmp_path, True, None, [], None, None, token)
    assert result.cancelled is True
    assert len(result.files) < 20


@pytest.mark.asyncio
async def test_worker_thread_traversal_observes_cancellation(tmp_path: Path) -> None:
    (tmp_path / "photo.jpg").write_bytes(b"x")
    token = CancellationToken()
    entered = threading.Event()
    real_iterdir = Path.iterdir

    def waiting_iterdir(path: Path) -> Iterator[Path]:
        entered.set()
        while not token.is_set():
            time.sleep(0.001)
        return real_iterdir(path)

    service = FileSystemService()
    with patch.object(Path, "iterdir", waiting_iterdir):
        pending = asyncio.create_task(service.traverse(tmp_path, cancel_token=token))
        assert await asyncio.to_thread(entered.wait, 1)
        token.set()
        result = await pending

    assert result.cancelled is True
    assert result.files == []


def test_local_child_oserror_is_partial_but_root_oserror_fails(tmp_path: Path) -> None:
    good = tmp_path / "good"
    good.mkdir()
    photo = good / "photo.jpg"
    photo.write_bytes(b"x")
    bad = tmp_path / "bad"
    bad.mkdir()
    real_iterdir = Path.iterdir

    def flaky_iterdir(path: Path) -> Iterator[Path]:
        if path == bad:
            raise PermissionError("child denied")
        return real_iterdir(path)

    service = FileSystemService()
    with patch.object(Path, "iterdir", flaky_iterdir):
        result = asyncio.run(service.traverse(tmp_path))
    assert result.files == [photo]
    assert result.partial is True
    assert result.issues[0].path == str(bad)
    assert result.issues[0].error_class == "PermissionError"

    with (
        patch.object(Path, "iterdir", side_effect=OSError("root stale")),
        pytest.raises(SourceUnavailableError),
    ):
        asyncio.run(service.traverse(tmp_path))


@pytest.mark.asyncio
async def test_partial_issue_log_is_correlated_with_safe_path_context(
    tmp_path: Path,
) -> None:
    bad = tmp_path / "offline"
    bad.mkdir()
    real_iterdir = Path.iterdir

    def flaky_iterdir(path: Path) -> Iterator[Path]:
        if path == bad:
            raise PermissionError("child denied")
        return real_iterdir(path)

    task = Task(id="scan-partial", operation_kind="scan")
    task.transition("scanning_source")
    with (
        patch.object(Path, "iterdir", flaky_iterdir),
        patch("app.services.filesystem_service.logger") as traversal_logger,
    ):
        result = await FileSystemService().traverse(tmp_path, task=task)

    assert result.partial is True
    correlated = [
        call
        for call in traversal_logger.warning.call_args_list
        if call.args[0] == "operation.partial" and call.kwargs.get("task_id")
    ]
    assert len(correlated) == 1
    assert correlated[0].kwargs == {
        "task_id": "scan-partial",
        "operation_kind": "scan",
        "phase": "scanning_source",
        "path": str(bad),
        "error_class": "PermissionError",
        "error": "child denied",
    }


def _fail_stat_for(name: str) -> Callable[..., os.stat_result]:
    """An ``os.stat`` for which one entry cannot be inspected (over-long path, lost link)."""
    real_stat = os.stat

    def stat(path: Any, *args: Any, **kwargs: Any) -> os.stat_result:
        if Path(path).name == name:
            raise FileNotFoundError(2, "The system cannot find the path specified", str(path))
        return real_stat(path, *args, **kwargs)

    return stat


def test_an_entry_that_cannot_be_inspected_makes_the_scan_partial(tmp_path: Path) -> None:
    """`is_file()` and `is_dir()` both answer False here, which used to drop the photo."""
    (tmp_path / "good.jpg").write_bytes(b"good")
    (tmp_path / "unreachable.jpg").write_bytes(b"photo")

    with patch("os.stat", _fail_stat_for("unreachable.jpg")):
        result = asyncio.run(FileSystemService().traverse(tmp_path))

    assert result.files == [tmp_path / "good.jpg"]
    assert result.partial is True
    assert [(issue.path, issue.error_class) for issue in result.issues] == [
        (str(tmp_path / "unreachable.jpg"), "FileNotFoundError")
    ]


def test_an_uninspectable_entry_the_user_excluded_is_not_an_issue(tmp_path: Path) -> None:
    (tmp_path / "Thumbs.db").write_bytes(b"x")
    with patch("os.stat", _fail_stat_for("Thumbs.db")):
        result = asyncio.run(FileSystemService().traverse(tmp_path, exclude_patterns=["Thumbs.db"]))
    assert result.issues == []
    assert result.excluded_by_pattern == 1


@requires_symlinks
def test_a_dangling_link_is_reported(tmp_path: Path) -> None:
    (tmp_path / "photo.jpg").symlink_to(tmp_path / "gone.jpg")
    result = asyncio.run(FileSystemService().traverse(tmp_path))
    assert [issue.path for issue in result.issues] == [str(tmp_path / "photo.jpg")]


@pytest.mark.skipif(os.name != "nt", reason="the 260-character limit is a Windows limit")
def test_a_photo_beyond_the_windows_path_limit_is_found_or_reported(tmp_path: Path) -> None:
    """Whether the host enables long paths decides which one; silence is never an answer."""
    folder = tmp_path / ("d" * (240 - len(str(tmp_path))))
    folder.mkdir()
    photo = folder / f"{'p' * 40}.jpg"
    extended = f"\\\\?\\{photo}"
    with open(extended, "wb") as handle:
        handle.write(b"photo")
    try:
        result = asyncio.run(FileSystemService().traverse(tmp_path))
        assert [str(path) for path in result.files] + [i.path for i in result.issues] == [
            str(photo)
        ]
    finally:
        os.unlink(extended)


def test_hidden_directories_are_listed_without_making_the_scan_partial(tmp_path: Path) -> None:
    (tmp_path / ".phone-backup").mkdir()
    (tmp_path / ".phone-backup" / "a.jpg").write_bytes(b"a")
    (tmp_path / ".excluded").mkdir()

    result = asyncio.run(FileSystemService().traverse(tmp_path, exclude_patterns=[".excluded"]))

    assert result.files == []
    assert [item.to_dict() for item in result.skipped_directories] == [
        {"path": str(tmp_path / ".phone-backup"), "reason": "hidden"}
    ]
    assert result.partial is False
    # An exclusion the user configured stays an exclusion.
    assert result.excluded_directories == 1


def test_windows_system_folders_are_skipped_only_at_a_volume_root(tmp_path: Path) -> None:
    """An existing configuration without any matching pattern is protected as well."""
    drive = tmp_path / "drive"
    for folder in ("$Recycle.Bin", "SYSTEM VOLUME INFORMATION", "Trip/$RECYCLE.BIN"):
        (drive / folder).mkdir(parents=True)
        (drive / folder / "photo.jpg").write_bytes(folder.encode())

    with patch("app.utils.path_utils.is_volume_root", lambda path: path == drive):
        result = asyncio.run(FileSystemService().traverse(drive, exclude_patterns=[]))
        stats = DiscoveryStats()
        catalogued = [item.relative_path for item in walk(drive, TraversalRules(), stats)]
        index = DedupIndex(tmp_path / "dedup.sqlite3")
        index.refresh(drive, DuplicateService(), perceptual=False, sample_video=False)
        indexed = list(index.load_registry().exact.values())

    kept = drive / "Trip" / "$RECYCLE.BIN" / "photo.jpg"
    assert result.files == [kept]
    assert {(Path(i.path).name, i.reason) for i in result.skipped_directories} == {
        ("$Recycle.Bin", "windows_system"),
        ("SYSTEM VOLUME INFORMATION", "windows_system"),
    }
    assert result.partial is False
    assert catalogued == [str(kept.relative_to(drive))]
    assert indexed == [str(kept)]


def test_windows_system_folders_do_not_block_or_change_the_destination_check(
    tmp_path: Path,
) -> None:
    """They cannot be read and change on their own; the library did not change."""
    drive = tmp_path / "drive"
    drive.mkdir()
    (drive / "photo.jpg").write_bytes(b"photo")
    with patch("app.utils.path_utils.is_volume_root", lambda path: path == drive):
        before = measure_destination(drive)
        locked = drive / "System Volume Information"
        locked.mkdir()
        (locked / "tracking.log").write_bytes(b"x")
        real_scandir = os.scandir

        def guarded(path: object) -> object:
            if Path(str(path)) == locked:
                raise PermissionError("denied")
            return real_scandir(path)  # type: ignore[call-overload]

        with patch("app.core.sort_plan.os.scandir", guarded):
            assert measure_destination(drive) == before
            assert destination_shape(drive) == before.shape
        (drive / "Trip").mkdir()
        assert measure_destination(drive) != before


def test_volume_root_detection_matches_the_host() -> None:
    assert is_volume_root(Path(Path.cwd().anchor))
