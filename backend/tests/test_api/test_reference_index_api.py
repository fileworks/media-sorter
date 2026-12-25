"""File names of "Compare only" folders stay on this computer, and nothing is written there."""

from __future__ import annotations

import os
import sqlite3
import subprocess
import sys
from collections.abc import Iterator
from contextlib import closing, contextmanager
from pathlib import Path
from typing import Any

import pytest

from app.core.exceptions import LibraryProfileError
from app.core.library_validation import validate_configured_library
from app.core.run_scope import apply_run_scope
from app.services.dedup_index import (
    DEFAULT_INDEX_FILENAME,
    DedupIndex,
    reference_index_path,
    resolve_index_path,
)
from app.services.duplicate_service import DuplicateService
from tests.capabilities import link_directory
from tests.library_scenario import Library, copy, photo, statuses

PRIVATE = b"medical-history"


def _names_in(index: Path) -> bytes:
    return b"".join(path.read_bytes() for path in index.parent.glob(f"{index.name}*"))


def _earlier_index(index: Path, folder: Path) -> None:
    """An index of an earlier version, which also lists a folder it only compared."""
    DedupIndex(index).refresh(folder, DuplicateService(), perceptual=False, sample_video=False)
    with closing(sqlite3.connect(index)) as connection:
        connection.execute("PRAGMA user_version = 0")
    assert PRIVATE in _names_in(index)


def test_a_shared_destination_does_not_name_files_of_other_folders(tmp_path: Path) -> None:
    library = Library(tmp_path)
    reference = tmp_path / "old-library"
    photo(library.source / "new.jpg", 1)
    known = photo(library.source / "known.jpg", 9)
    copy(known, reference / "medical-history.jpg")
    index = library.destination / DEFAULT_INDEX_FILENAME
    _earlier_index(index, reference)

    with library.running(library.config(references=[reference])):
        preview = library.preview()
        assert statuses(preview) == {"new.jpg": "sort", "known.jpg": "already_in_destination"}
        assert {item["covered_by"] for item in preview["items"]} == {None, "reference"}
        library.run(preview)
        assert statuses(library.preview()) == {
            "new.jpg": "already_in_destination",
            "known.jpg": "already_in_destination",
        }

    assert b"medical-history" not in _names_in(index)
    assert b"medical-history" in _names_in(reference_index_path(reference))


@pytest.mark.parametrize("change", ["no duplicate check", "index elsewhere"])
def test_an_old_index_is_renewed_whatever_the_run_uses(tmp_path: Path, change: str) -> None:
    library = Library(tmp_path)
    photo(library.source / "new.jpg", 1)
    photo(tmp_path / "old-library" / "medical-history.jpg", 2)
    index = library.destination / DEFAULT_INDEX_FILENAME
    _earlier_index(index, tmp_path / "old-library")
    settings = (
        {"remove_duplicates": False}
        if change == "no duplicate check"
        else {"dedup_index_path": str(tmp_path / "elsewhere" / "index.sqlite3")}
    )
    with library.running(library.config(**settings)):
        preview = library.preview()
        assert b"medical-history" in _names_in(index)
        library.run(preview)
    assert b"medical-history" not in _names_in(index)


def test_another_library_with_a_similar_name_covers_nothing(tmp_path: Path) -> None:
    for name, expected in (("straße", "already_in_destination"), ("strasse", "sort")):
        library = Library(tmp_path / name)
        original = photo(library.source / "a.jpg", 1)
        reference = tmp_path / "references" / name
        reference.mkdir(parents=True)
        if name == "straße":
            copy(original, reference / "known.jpg")
        with library.running(library.config(references=[reference])):
            assert statuses(library.preview()) == {"a.jpg": expected}
            library.run(library.preview())


@pytest.mark.parametrize("target", ["reference", "folder around it"])
@pytest.mark.parametrize("excluded", [False, True])
@pytest.mark.parametrize("elsewhere", [False, True])
def test_a_link_to_a_reference_is_not_read_as_the_destination(
    tmp_path: Path, target: str, excluded: bool, elsewhere: bool
) -> None:
    library = Library(tmp_path)
    reference = tmp_path / "archive" / "old-library"
    copy(photo(library.source / "known.jpg", 9), reference / "medical-history.jpg")
    link_directory(
        library.destination / "mount", reference if target == "reference" else reference.parent
    )
    index = library.destination / ("own.sqlite3" if elsewhere else DEFAULT_INDEX_FILENAME)
    DedupIndex(index).refresh(
        library.destination, DuplicateService(), perceptual=False, sample_video=False
    )
    assert b"medical-history" in _names_in(index)
    settings: dict[str, Any] = {"dedup_index_path": str(index)} if elsewhere else {}
    skipped = ["reference-1"] if excluded else []
    with library.running(library.config(references=[reference], **settings)):
        preview = library.preview(skipped)
        assert [item["covered_by"] for item in preview["items"]] == [
            None if excluded else "reference"
        ]
        library.run(preview, excluded_roots=skipped)
    assert b"medical-history" not in _names_in(index)


def test_a_chosen_index_in_the_destination_loses_old_names_too(tmp_path: Path) -> None:
    library = Library(tmp_path)
    photo(library.source / "new.jpg", 1)
    photo(tmp_path / "old-library" / "medical-history.jpg", 2)
    index = library.destination / "own.sqlite3"
    _earlier_index(index, tmp_path / "old-library")
    with library.running(library.config(dedup_index_path=str(index))):
        library.run(library.preview())
    assert b"medical-history" not in _names_in(index)


@pytest.mark.parametrize("inside", ["destination", "reference"])
def test_a_skipped_reference_is_still_kept_apart_from_the_destination(
    tmp_path: Path, inside: str
) -> None:
    library = Library(tmp_path)
    if inside == "destination":
        reference = tmp_path / "old-library"
        library.destination = reference / "new"
        library.destination.mkdir(parents=True)
    else:
        reference = library.destination / "old-library"
        reference.mkdir()
    config = library.config(references=[reference])
    with pytest.raises(LibraryProfileError, match="must be separate"):
        apply_run_scope(config, ["reference-1"])


@pytest.mark.parametrize("folder", ["", "inside"])
def test_the_index_may_not_lie_in_a_reference(tmp_path: Path, folder: str) -> None:
    library = Library(tmp_path)
    reference = tmp_path / "old-library"
    photo(reference / "a.jpg", 1)
    location = reference / folder / "index.sqlite3"
    config = library.config(references=[reference], dedup_index_path=str(location))
    with pytest.raises(LibraryProfileError, match="duplicate index"):
        validate_configured_library(config)
    assert [path.name for path in reference.iterdir()] == ["a.jpg"]

    # Leaving the folder out of one run does not open it for writing.
    for excluded in ([], ["reference-1"]):
        with pytest.raises(LibraryProfileError, match="duplicate index"):
            apply_run_scope(config, excluded)

    config = library.config(references=[reference], dedup_index_path=str(tmp_path / "i.sqlite3"))
    assert validate_configured_library(config).references


@pytest.mark.parametrize("compare", [True, False])
@pytest.mark.parametrize("table", ["files", "derived"])
def test_a_database_of_another_program_is_left_alone(
    tmp_path: Path, compare: bool, table: str
) -> None:
    library = Library(tmp_path)
    photo(library.source / "a.jpg", 1)
    other = library.destination / "photos.db"
    with closing(sqlite3.connect(other)) as connection:
        connection.execute(f"CREATE TABLE {table} (path TEXT PRIMARY KEY, sha256 TEXT, edits TEXT)")
        connection.execute(
            f"INSERT INTO {table} (path, sha256, edits) VALUES ('2021/family.jpg', '', 'crop')"
        )
        connection.commit()
    before = other.read_bytes()
    with library.running(library.config(dedup_index_path=str(other), remove_duplicates=compare)):
        started = library.client.post("/api/preview/start", json={}).json()
        status = library._finished(f"/api/preview/{started['task_id']}")
        if compare:
            assert status["status"] == "failed"
            assert "not a duplicate index" in str(status)
        else:
            library.run(status["result"])
    assert other.read_bytes() == before
    assert [path.name for path in library.destination.glob("photos.db*")] == ["photos.db"]


def test_the_index_location_is_read_the_same_way_everywhere(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    library = Library(tmp_path)
    reference = tmp_path / "old-library"
    photo(reference / "a.jpg", 1)
    photo(library.source / "b.jpg", 2)
    monkeypatch.chdir(reference)
    config = library.config(references=[reference], dedup_index_path="~/cache/index.sqlite3")
    assert resolve_index_path(config) == Path("~/cache/index.sqlite3").expanduser().resolve()
    with pytest.raises(LibraryProfileError, match="duplicate index"):
        apply_run_scope(
            library.config(references=[reference], dedup_index_path="cache/index.sqlite3"),
            ["reference-1"],
        )


def test_only_files_seen_in_this_run_cover_anything(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A folder that cannot be read keeps the rest of the old index, but it covers nothing."""
    library = Library(tmp_path)
    first, second = tmp_path / "a", tmp_path / "b"
    copy(photo(library.source / "known.jpg", 9), second / "medical-history.jpg")
    photo(first / "locked" / "c.jpg", 3)
    link_directory(first / "link", second)
    DedupIndex(reference_index_path(first)).refresh(
        first, DuplicateService(), perceptual=False, sample_video=False
    )
    real = Path.iterdir

    def unreadable(folder: Path) -> Iterator[Path]:
        if folder.name == "locked":
            raise PermissionError("no")
        return real(folder)

    monkeypatch.setattr(Path, "iterdir", unreadable)
    with library.running(library.config(references=[first, second])):
        preview = library.preview(["reference-2"])
        assert statuses(preview) == {"known.jpg": "sort"}
        (record,) = library.records(library.run(preview, excluded_roots=["reference-2"])).values()
    assert record["status"] == "success"


@contextmanager
def _in_use(path: Path) -> Iterator[None]:
    """Another program holds the file, so nobody else can read it."""
    if sys.platform == "win32":
        import msvcrt

        with path.open("r+b") as stream:
            msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, path.stat().st_size)
            yield
            stream.seek(0)
            msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, path.stat().st_size)
    else:
        mode = path.stat().st_mode
        path.chmod(0)
        try:
            yield
        finally:
            path.chmod(mode)


def test_a_known_file_in_use_is_named_too(tmp_path: Path) -> None:
    """The index remembers it, so only the comparison itself notices."""
    library = Library(tmp_path)
    held = photo(tmp_path / "compared" / "held.jpg", 1)
    copy(held, library.source / "twin.jpg")
    with library.running(library.config(references=[held.parent])):
        library.run(library.preview())
        with _in_use(held):
            preview = library.preview()
            result = library.run(preview)
    assert [issue["path"] for issue in preview["issues"]] == [str(held)]
    assert [issue["path"] for issue in result["issues"]] == [str(held)]
    assert (result["outcome"], result["sorted"]) == ("completed_with_warnings", 1)


@pytest.mark.parametrize("place", ["destination", "reference"])
def test_one_file_in_use_does_not_keep_the_others_from_being_sorted(
    tmp_path: Path, place: str
) -> None:
    library = Library(tmp_path)
    compared = tmp_path / "compared"
    known = photo(compared / "known.jpg", 2)
    photo(library.source / "new.jpg", 1)
    copy(known, library.source / "twin.jpg")
    held = photo((compared if place == "reference" else library.destination) / "held.jpg", 3)
    with library.running(library.config(references=[compared])):
        with _in_use(held):
            preview = library.preview()
            assert statuses(preview) == {"new.jpg": "sort", "twin.jpg": "already_in_destination"}
            assert [issue["path"] for issue in preview["issues"]] == [str(held)]
            assert (preview["partial"], preview["stats"]["issue_count"]) == (True, 1)
            result = library.run(preview)
        assert (result["sorted"], result["failed"]) == (1, 0)
        # Something may lie in the library that this run could not see.
        assert result["outcome"] == "completed_with_warnings"
        assert [issue["path"] for issue in result["issues"]] == [str(held)]
        assert library.placed() - {"held.jpg"} == {"2024/new.jpg"}
        # It counts again as soon as it can be read.
        copy(held, library.source / "again.jpg")
        assert statuses(library.preview())["again.jpg"] == "already_in_destination"


def test_a_journal_of_another_program_is_left_alone(tmp_path: Path) -> None:
    """Another program was closed hard; its last changes are still in the journal."""
    folder = tmp_path / "Fotos #1 50% ä"
    folder.mkdir()
    index = folder / "photos.db"
    script = (
        "import os, sqlite3, sys; c = sqlite3.connect(sys.argv[1]);"
        "c.execute('PRAGMA journal_mode=WAL'); c.execute('CREATE TABLE photos (edits TEXT)');"
        "c.commit(); os._exit(0)"
    )
    subprocess.run([sys.executable, "-c", script, str(index)], check=True)
    before = {path.name: path.read_bytes() for path in folder.glob("*[!m]")}
    assert len(before) == 2
    with pytest.raises(LibraryProfileError, match="not a duplicate index"):
        DedupIndex(index)
    assert {path.name: path.read_bytes() for path in folder.glob("*[!m]")} == before


def test_a_destination_in_the_home_folder_holds_its_own_index(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home, elsewhere = tmp_path / "home", tmp_path / "elsewhere"
    (home / "sorted").mkdir(parents=True)
    elsewhere.mkdir()
    for name in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(name, str(home))
    monkeypatch.chdir(elsewhere)
    library = Library(tmp_path)
    photo(library.source / "a.jpg", 1)
    config = library.config()
    assert config.library_profile is not None
    roots = [
        root.model_copy(update={"path": "~/sorted"}) if root.role == "destination" else root
        for root in config.library_profile.roots
    ]
    config.library_profile = config.library_profile.model_copy(update={"roots": roots})
    config.target_directory = "~/sorted"
    with library.running(config):
        assert library.run(library.preview())["sorted"] == 1
        assert statuses(library.preview()) == {"a.jpg": "already_in_destination"}
    assert (home / "sorted" / DEFAULT_INDEX_FILENAME).is_file()
    assert not list(elsewhere.iterdir())


@pytest.mark.parametrize("steps", range(1, 12))
def test_an_interrupted_renewal_continues(tmp_path: Path, steps: int) -> None:
    """The program may end after any single statement that renews an old index."""
    index = tmp_path / "index.sqlite3"
    folder = tmp_path / "library"
    photo(folder / "a.jpg", 1)
    DedupIndex(index).refresh(folder, DuplicateService(), perceptual=False, sample_video=False)
    with closing(sqlite3.connect(index)) as connection:
        connection.execute(
            "CREATE TABLE derived (source_sha256 TEXT NOT NULL, path TEXT NOT NULL,"
            " result_sha256 TEXT NOT NULL)"
        )
        connection.execute("PRAGMA user_version = 0")
    script = (
        "import os, sqlite3, sys; from pathlib import Path; from app.services import dedup_index;"
        "left = int(sys.argv[2]); real = sqlite3.connect\n"
        "def seen(text):\n"
        "    global left\n"
        "    if text.startswith(('DROP', 'CREATE', 'PRAGMA user_version =')):\n"
        "        left -= 1\n"
        "        if left < 0: os._exit(7)\n"
        "def connect(*args, **kwargs):\n"
        "    made = real(*args, **kwargs); made.set_trace_callback(lambda s: seen(s.strip()))\n"
        "    return made\n"
        "sqlite3.connect = connect; dedup_index.DedupIndex(Path(sys.argv[1]))"
    )
    ended = subprocess.run([sys.executable, "-c", script, str(index), str(steps - 1)], check=False)
    assert ended.returncode == (7 if steps <= 8 else 0)
    assert DedupIndex(index).load_registry().exact == {}


@pytest.mark.parametrize(
    "sign",
    [
        "edits TEXT",
        "changed TEXT",
        "table",
        "column",
        "user_version = 9",
        "nothing in it",
        "application_id = 1346916180",
    ],
)
def test_a_database_that_only_resembles_an_index_is_left_alone(tmp_path: Path, sign: str) -> None:
    other = tmp_path / "photos.db"
    DedupIndex(other)
    with closing(sqlite3.connect(other)) as connection:
        connection.execute("INSERT INTO files VALUES ('a.jpg', 1, 1, '', '', '', '', '', '', 1)")
        if sign.endswith("TEXT"):
            connection.execute("ALTER TABLE files DROP COLUMN changed")
            connection.execute(f"ALTER TABLE files ADD COLUMN {sign}")
        elif sign == "table":
            connection.execute("CREATE TABLE derived (photo TEXT, edit TEXT)")
        elif sign == "nothing in it":
            for name in ("files", "made_files"):
                connection.execute(f"DROP TABLE {name}")
        elif sign == "column":
            connection.execute(
                "ALTER TABLE made_files ADD COLUMN rating INTEGER AS (length(source_sha256))"
            )
        else:
            connection.execute(f"PRAGMA {sign}")
        connection.execute("PRAGMA journal_mode=WAL")
        connection.commit()
    before = other.read_bytes()
    with pytest.raises(LibraryProfileError, match="not a duplicate index"):
        DedupIndex(other)
    # Nothing was changed, and nothing was put beside it.
    assert other.read_bytes() == before
    assert [path.name for path in tmp_path.iterdir()] == ["photos.db"]


@pytest.mark.skipif(os.name != "nt", reason="Windows' long spelling of a path")
@pytest.mark.parametrize("what", ["destination", "index", "source"])
def test_the_long_spelling_of_a_path_changes_nothing(tmp_path: Path, what: str) -> None:
    library = Library(tmp_path)
    reference = tmp_path / "old-library"
    photo(reference / "a.jpg", 1)
    parent = library.source if what == "source" else reference
    photo(library.source / "b.jpg", 2)
    long = f"\\\\?\\{parent}\\new"
    index = f"{long}.db" if what == "index" else None
    config = library.config(references=[reference], dedup_index_path=index)
    if what != "index":
        assert config.library_profile is not None
        config.library_profile = config.library_profile.model_copy(
            update={
                "roots": [
                    root.model_copy(update={"path": long}) if root.role == "destination" else root
                    for root in config.library_profile.roots
                ]
            }
        )
        config.target_directory = long
    before = sorted(tmp_path.rglob("*"))
    with library.running(config):
        body = {"excluded_roots": ["reference-1"]}
        started = library.client.post("/api/preview/start", json=body)
        if started.status_code == 200:
            status = library._finished(f"/api/preview/{started.json()['task_id']}")
            assert status["status"] == "failed", status
    assert sorted(tmp_path.rglob("*")) == before


@pytest.mark.skipif(sys.platform == "darwin", reason="macOS takes both spellings for one folder")
def test_two_spellings_of_an_umlaut_are_two_folders(tmp_path: Path) -> None:
    library = Library(tmp_path)
    library.destination = tmp_path / "B\u00e4r"
    reference = tmp_path / "Ba\u0308r"
    library.destination.mkdir()
    reference.mkdir()
    kept = photo(library.source / "a.jpg", 1)
    copy(kept, library.destination / "2024" / "a.jpg")
    with library.running(library.config(references=[reference])):
        tried = library.dry_run()
        result = library.run(library.preview())
    assert (tried["already_in_reference"], result["already_in_reference"]) == (0, 0)
    assert result["already_in_destination"] == 1


def test_file_links_do_not_reach_into_a_compared_folder(tmp_path: Path) -> None:
    library = Library(tmp_path)
    reference = tmp_path / "old-library"
    copy(photo(library.source / "a.jpg", 1), reference / f"{PRIVATE.decode()}.jpg")
    earlier = reference / "index.sqlite3"
    _earlier_index(earlier, reference)
    try:
        (library.destination / "alias.jpg").symlink_to(reference / f"{PRIVATE.decode()}.jpg")
        (library.destination / DEFAULT_INDEX_FILENAME).symlink_to(earlier)
    except OSError:
        pytest.skip("links to files need a permission here")
    before = {path: path.read_bytes() for path in reference.iterdir()}
    with library.running(library.config(references=[reference], remove_duplicates=False)):
        library.run(library.preview(["reference-1"]), excluded_roots=["reference-1"])
    assert {path: path.read_bytes() for path in reference.iterdir()} == before
    (library.destination / DEFAULT_INDEX_FILENAME).unlink()
    photo(library.source / "b.jpg", 2)
    with library.running(library.config(references=[reference])):
        preview = library.preview(["reference-1"])
        library.run(preview, excluded_roots=["reference-1"])
    assert PRIVATE not in _names_in(library.destination / DEFAULT_INDEX_FILENAME)
