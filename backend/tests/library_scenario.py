"""A disposable library driven through the real HTTP API and a real run."""

from __future__ import annotations

import random
import shutil
import time
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import piexif
from fastapi.testclient import TestClient
from PIL import Image

from app.core.bootstrap import AppFactory
from app.core.config import Config
from app.core.library_profiles import LibraryProfile, LibraryRoot


def photo(path: Path, seed: int, *, date: str | None = "2024:03:10 12:00:00") -> Path:
    """Write a small JPEG whose pixels depend only on ``seed``."""
    path.parent.mkdir(parents=True, exist_ok=True)
    pixels = random.Random(seed)
    image = Image.new("RGB", (8, 8))
    for x in range(8):
        for y in range(8):
            image.putpixel((x, y), tuple(pixels.randrange(256) for _ in range(3)))
    options: dict[str, Any] = {}
    if date is not None:
        options["exif"] = piexif.dump({"Exif": {piexif.ExifIFD.DateTimeOriginal: date.encode()}})
    image.resize((128, 128)).save(path, "JPEG", quality=95, **options)
    return path


def similar(original: Path, path: Path) -> Path:
    """The same picture at another quality: looks alike, different bytes."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with Image.open(original) as image:
        image.save(path, "JPEG", quality=70, exif=image.info.get("exif", b""))
    return path


def copy(original: Path, path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(original, path)
    return path


class Library:
    """One input folder and one destination behind a running backend."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.source = root / "source"
        self.destination = root / "destination"
        self.source.mkdir(parents=True, exist_ok=True)
        self.destination.mkdir(exist_ok=True)
        self.client: TestClient

    def config(
        self,
        *,
        references: Sequence[Path] = (),
        inputs: Sequence[Path] = (),
        **overrides: Any,
    ) -> Config:
        roots = [LibraryRoot(root_id="input-1", role="input", path=str(self.source))]
        roots += [
            LibraryRoot(root_id=f"input-{number}", role="input", path=str(path))
            for number, path in enumerate(inputs, start=2)
        ]
        roots += [
            LibraryRoot(root_id=f"reference-{number}", role="reference", path=str(path))
            for number, path in enumerate(references, start=1)
        ]
        copies = overrides.setdefault("copy_instead_of_move", True)
        roots.append(
            LibraryRoot(root_id="destination", role="destination", path=str(self.destination))
        )
        values: dict[str, Any] = {
            "source_directory": str(self.source),
            "target_directory": str(self.destination),
            "sort_criteria": ["year"],
            # The profile decides; the older switch follows it.
            "library_profile": LibraryProfile(
                roots=roots, transfer_mode="copy" if copies else "move"
            ),
        }
        config = Config(**{**values, **overrides})
        assert config.copy_instead_of_move is copies
        return config

    @contextmanager
    def running(self, config: Config) -> Iterator[Library]:
        with TestClient(AppFactory.create(config=config)) as client:
            self.client = client
            yield self

    def preview(self, excluded_roots: Sequence[str] = ()) -> dict[str, Any]:
        started = self.client.post(
            "/api/preview/start", json={"excluded_roots": list(excluded_roots)}
        )
        assert started.status_code == 200, started.text
        status = self._finished(f"/api/preview/{started.json()['task_id']}")
        assert status["status"] == "completed", status
        result: dict[str, Any] = status["result"]
        return result

    def run(self, preview: dict[str, Any], **body: Any) -> dict[str, Any]:
        started = self.client.post(
            "/api/sorting/start", json={"plan_id": preview["plan_id"], **body}
        )
        assert started.status_code == 200, started.text
        status = self._finished(f"/api/sorting/{started.json()['task_id']}")
        assert status["status"] == "completed", status
        result: dict[str, Any] = status["result"]
        return result

    def dry_run(self) -> dict[str, Any]:
        started = self.client.post("/api/sorting/start", json={"dry_run": True})
        assert started.status_code == 200, started.text
        result: dict[str, Any] = self._finished(f"/api/sorting/{started.json()['task_id']}")[
            "result"
        ]
        return result

    def records(self, result: dict[str, Any]) -> dict[str, dict[str, Any]]:
        """The stored report, keyed by path below the scenario folder."""
        report = self.client.get(f"/api/reports/{result['operation_id']}").json()
        return {self.name(record["source_path"]): record for record in report["files"]}

    def name(self, path: str | Path) -> str:
        return Path(path).relative_to(self.root).as_posix()

    def placed(self) -> set[str]:
        return {
            path.relative_to(self.destination).as_posix()
            for path in self.destination.rglob("*")
            if path.is_file() and not path.name.startswith(".mediasort")
        }

    def _finished(self, url: str) -> dict[str, Any]:
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            status: dict[str, Any] = self.client.get(url).json()
            if status["status"] not in {"pending", "running"}:
                return status
            time.sleep(0.02)
        raise AssertionError(f"{url} did not finish")


def statuses(preview: dict[str, Any]) -> dict[str, str]:
    return {Path(item["source"]).name: item["status"] for item in preview["items"]}
