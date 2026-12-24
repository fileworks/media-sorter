"""Tests for MetadataService — EXIF read/write."""

from __future__ import annotations

import shutil
import subprocess
from collections import Counter
from datetime import datetime
from pathlib import Path

import pytest

from app.services.metadata_service import MetadataService
from app.utils.ffmpeg_utils import run_ffprobe_json, stream_inventory
from tests.capabilities import requires_symlinks


@pytest.fixture()
def svc() -> MetadataService:
    return MetadataService()


@pytest.fixture()
def jpeg_no_exif(tmp_path: Path) -> Path:
    PIL_Image = pytest.importorskip("PIL.Image")
    p = tmp_path / "plain.jpg"
    PIL_Image.new("RGB", (100, 100), color=(200, 100, 50)).save(p, format="JPEG")
    return p


@pytest.fixture()
def jpeg_with_exif(tmp_path: Path) -> Path:
    """JPEG with DateTimeOriginal = 2024-06-15."""
    piexif = pytest.importorskip("piexif")
    PIL_Image = pytest.importorskip("PIL.Image")
    p = tmp_path / "dated.jpg"
    PIL_Image.new("RGB", (100, 100), color=(50, 100, 200)).save(p, format="JPEG")
    exif_dict = {"Exif": {piexif.ExifIFD.DateTimeOriginal: b"2024:06:15 10:00:00"}}
    piexif.insert(piexif.dump(exif_dict), str(p))
    return p


# ------------------------------------------------------------------ #
# set_creation_date + write_exif                                        #
# ------------------------------------------------------------------ #


def test_set_creation_date_writes_exif(svc: MetadataService, jpeg_no_exif: Path) -> None:
    piexif = pytest.importorskip("piexif")
    target_dt = datetime(2023, 8, 20, 14, 30, 0)
    svc.set_creation_date(jpeg_no_exif, target_dt)

    data = piexif.load(str(jpeg_no_exif))
    raw = data["Exif"].get(piexif.ExifIFD.DateTimeOriginal)
    assert raw == b"2023:08:20 14:30:00"


def test_set_creation_date_overwrites_existing(svc: MetadataService, jpeg_with_exif: Path) -> None:
    piexif = pytest.importorskip("piexif")
    new_dt = datetime(2020, 1, 1, 0, 0, 0)
    svc.set_creation_date(jpeg_with_exif, new_dt)

    data = piexif.load(str(jpeg_with_exif))
    raw = data["Exif"].get(piexif.ExifIFD.DateTimeOriginal)
    assert raw == b"2020:01:01 00:00:00"


def test_set_creation_date_no_op_for_non_exif_format(svc: MetadataService, tmp_path: Path) -> None:
    """Non-JPEG/TIFF files should be silently ignored."""
    p = tmp_path / "shot.png"
    p.write_bytes(b"\x89PNG\r\n\x1a\n")
    svc.set_creation_date(p, datetime(2024, 1, 1))  # must not raise


def test_write_exif_returns_true_on_success(jpeg_no_exif: Path) -> None:
    piexif = pytest.importorskip("piexif")
    exif_dict = {"Exif": {piexif.ExifIFD.DateTimeOriginal: b"2024:03:10 09:00:00"}}
    result = MetadataService.write_exif(jpeg_no_exif, exif_dict)
    assert result is True


def test_write_exif_returns_false_on_bad_path(tmp_path: Path) -> None:
    piexif = pytest.importorskip("piexif")
    exif_dict = {"Exif": {piexif.ExifIFD.DateTimeOriginal: b"2024:01:01 00:00:00"}}
    result = MetadataService.write_exif(tmp_path / "ghost.jpg", exif_dict)
    assert result is False


# ------------------------------------------------------------------ #
# write_keywords — embed tags into media files                          #
# ------------------------------------------------------------------ #


def _read_xpkeywords(path: Path) -> str:
    piexif = pytest.importorskip("piexif")
    data = piexif.load(str(path))
    raw = data["0th"][piexif.ImageIFD.XPKeywords]
    return bytes(raw).decode("utf-16le").rstrip("\x00")


def test_write_keywords_empty_is_noop(svc: MetadataService, jpeg_no_exif: Path) -> None:
    assert svc.write_keywords(jpeg_no_exif, []) == ""
    assert svc.write_keywords(jpeg_no_exif, ["   "]) == ""  # whitespace-only stripped


def test_write_keywords_jpeg_embeds_xpkeywords(svc: MetadataService, jpeg_no_exif: Path) -> None:
    result = svc.write_keywords(jpeg_no_exif, ["beach", "sunset"])
    assert result == "embedded"
    assert _read_xpkeywords(jpeg_no_exif) == "beach;sunset"


def test_write_keywords_jpeg_preserves_existing_exif(
    svc: MetadataService, jpeg_with_exif: Path
) -> None:
    piexif = pytest.importorskip("piexif")
    assert svc.write_keywords(jpeg_with_exif, ["dog"]) == "embedded"
    data = piexif.load(str(jpeg_with_exif))
    # The pre-existing DateTimeOriginal must survive the keyword write.
    assert data["Exif"][piexif.ExifIFD.DateTimeOriginal] == b"2024:06:15 10:00:00"
    assert _read_xpkeywords(jpeg_with_exif) == "dog"


def test_keywords_join_what_a_photo_already_says(svc: MetadataService, jpeg_no_exif: Path) -> None:
    piexif = pytest.importorskip("piexif")
    caption = b"Grandma's wedding, May 1970"
    before = {
        "0th": {
            piexif.ImageIFD.ImageDescription: caption,
            piexif.ImageIFD.XPKeywords: "family;Scans".encode("utf-16le") + b"\x00\x00",
        }
    }
    piexif.insert(piexif.dump(before), str(jpeg_no_exif))

    assert svc.write_keywords(jpeg_no_exif, ["Beach", "scans"]) == "embedded"

    assert _read_xpkeywords(jpeg_no_exif) == "family;Scans;Beach"
    after = piexif.load(str(jpeg_no_exif))
    assert after["0th"][piexif.ImageIFD.ImageDescription] == caption


def test_a_photo_with_unreadable_exif_is_not_rewritten(
    svc: MetadataService, jpeg_with_exif: Path
) -> None:
    broken = jpeg_with_exif.read_bytes().replace(b"Exif\x00\x00", b"Exif\x00\x00??????", 1)
    jpeg_with_exif.write_bytes(broken)

    assert svc.write_keywords(jpeg_with_exif, ["dog"]) == ""
    assert not svc.set_creation_date(jpeg_with_exif, datetime(2020, 1, 2))
    assert jpeg_with_exif.read_bytes() == broken


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="needs ffmpeg")
@pytest.mark.parametrize("name", ["clip.mp4", "clip.mkv"])
def test_keywords_join_those_of_a_video(svc: MetadataService, tmp_path: Path, name: str) -> None:
    clip = tmp_path / name
    source = ["-f", "lavfi", "-i", "testsrc=size=64x64:duration=1:rate=5"]
    tags = ["-movflags", "use_metadata_tags"] if name.endswith("mp4") else []
    tags += ["-metadata", "keywords=family,scans", "-metadata", "title=Wedding"]
    subprocess.run(["ffmpeg", "-v", "error", *source, *tags, str(clip)], check=True, timeout=60)

    assert svc.write_keywords(clip, ["Beach", "Family"]) == "embedded"

    data = run_ffprobe_json(clip, "format_tags", timeout=30)
    assert data is not None
    found = {key.lower(): value for key, value in data["format"]["tags"].items()}
    assert (found["keywords"], found["title"]) == ("family,scans,Beach", "Wedding")


def test_write_keywords_png_writes_xmp_sidecar(svc: MetadataService, tmp_path: Path) -> None:
    PIL_Image = pytest.importorskip("PIL.Image")
    p = tmp_path / "shot.png"
    PIL_Image.new("RGB", (40, 40), color=(10, 20, 30)).save(p, format="PNG")

    result = svc.write_keywords(p, ["cat", "garden & yard"])
    assert result == "sidecar"
    # Double-extension sidecar: shot.png → shot.png.xmp (never collides with a
    # same-stem sibling like shot.heic).
    sidecar = p.with_name(p.name + ".xmp")
    assert sidecar.exists()
    text = sidecar.read_text(encoding="utf-8")
    assert "<dc:subject>" in text
    assert "<rdf:li>cat</rdf:li>" in text
    assert "garden &amp; yard" in text  # XML-escaped


def test_write_keywords_sidecars_do_not_collide_across_extensions(
    svc: MetadataService, tmp_path: Path
) -> None:
    """IMG_1.png and IMG_1.heic must get separate sidecars."""
    PIL_Image = pytest.importorskip("PIL.Image")
    png = tmp_path / "IMG_1.png"
    PIL_Image.new("RGB", (20, 20)).save(png, format="PNG")
    heic = tmp_path / "IMG_1.heic"
    heic.write_bytes(b"fake-heic")

    assert svc.write_keywords(png, ["png-tag"]) == "sidecar"
    assert svc.write_keywords(heic, ["heic-tag"]) == "sidecar"

    assert "png-tag" in (tmp_path / "IMG_1.png.xmp").read_text(encoding="utf-8")
    assert "heic-tag" in (tmp_path / "IMG_1.heic.xmp").read_text(encoding="utf-8")


@pytest.mark.parametrize("symlink", [False, pytest.param(True, marks=requires_symlinks)])
def test_generated_sidecar_never_replaces_existing_evidence(
    svc: MetadataService, tmp_path: Path, symlink: bool
) -> None:
    media = tmp_path / "photo.jpg"
    media.write_bytes(b"media stays unchanged")
    sidecar = tmp_path / "photo.jpg.xmp"
    original = b"existing editing instructions and manually curated tags"
    if symlink:
        protected = tmp_path / "reference.xmp"
        protected.write_bytes(original)
        sidecar.symlink_to(protected)
    else:
        sidecar.write_bytes(original)

    assert svc.write_sidecar(media, ["new prediction"]) is False
    assert sidecar.read_bytes() == original
    assert sidecar.is_symlink() is symlink
    assert media.read_bytes() == b"media stays unchanged"
    assert not list(tmp_path.glob(".mediasort-tags-*"))


def test_interrupted_sidecar_publication_cleans_only_its_private_stage(
    svc: MetadataService, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.services import metadata_service as module

    media = tmp_path / "photo.jpg"
    media.write_bytes(b"original media")

    def interrupt(candidate: Path, target: Path) -> Path:
        assert candidate.read_text(encoding="utf-8").endswith("</x:xmpmeta>\n")
        assert not target.exists()
        raise KeyboardInterrupt

    monkeypatch.setattr(module, "promote_no_clobber", interrupt)
    with pytest.raises(KeyboardInterrupt):
        svc.write_sidecar(media, ["tag"])
    assert list(tmp_path.iterdir()) == [media]
    assert media.read_bytes() == b"original media"


def test_write_keywords_video_invokes_ffmpeg(
    svc: MetadataService, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.services import metadata_service as mod

    src = tmp_path / "clip.mp4"
    src.write_bytes(b"original-bytes")
    captured: dict[str, list[str]] = {}

    class _Result:
        returncode = 0
        stderr = b""

    def fake_run(cmd: list[str], **kwargs: object) -> _Result:
        captured["cmd"] = cmd
        # Simulate ffmpeg writing the remuxed temp output.
        Path(cmd[-1]).write_bytes(b"remuxed-with-tags")
        return _Result()

    monkeypatch.setattr(mod.subprocess, "run", fake_run)  # type: ignore[attr-defined]  # monkeypatching a module attribute the module imported but does not re-export
    monkeypatch.setattr(mod, "stream_inventory", lambda _path: Counter({("video", "h264"): 1}))
    tags = {"format": {"tags": {"KEYWORDS": "beach,vacation"}}}
    monkeypatch.setattr(mod, "run_ffprobe_json", lambda *_args, **_options: tags)
    result = svc.write_keywords(src, ["beach", "vacation"])
    assert result == "embedded"
    assert "-metadata" in captured["cmd"]
    assert "keywords=beach,vacation" in captured["cmd"]
    assert "use_metadata_tags" in captured["cmd"]  # mp4 needs this flag
    assert src.read_bytes() == b"remuxed-with-tags"  # temp replaced the original


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="needs ffmpeg")
@pytest.mark.parametrize(
    ("name", "expected"),
    [("clip.mp4", "embedded"), ("clip.mkv", "embedded"), ("clip.avi", "sidecar")],
)
def test_a_video_format_without_keywords_gets_a_sidecar(
    svc: MetadataService, tmp_path: Path, name: str, expected: str
) -> None:
    clip = tmp_path / name
    source = ["-f", "lavfi", "-i", "testsrc=size=64x64:duration=1:rate=5"]
    subprocess.run(["ffmpeg", "-v", "error", *source, str(clip)], check=True, timeout=60)
    before = clip.read_bytes()

    assert svc.write_keywords(clip, ["beach"]) == expected
    assert (clip.read_bytes() == before) == (expected == "sidecar")
    assert clip.with_name(f"{name}.xmp").exists() == (expected == "sidecar")


def test_a_video_that_cannot_be_rewritten_gets_a_sidecar(
    svc: MetadataService, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.services import metadata_service as mod

    src = tmp_path / "clip.mkv"
    src.write_bytes(b"original")

    def fake_run(cmd: list[str], **kwargs: object) -> object:
        raise FileNotFoundError("ffmpeg not installed")

    monkeypatch.setattr(mod.subprocess, "run", fake_run)  # type: ignore[attr-defined]  # monkeypatching a module attribute the module imported but does not re-export
    assert svc.write_keywords(src, ["x"]) == "sidecar"
    assert src.read_bytes() == b"original"  # original untouched on failure
    assert src.with_name("clip.mkv.xmp").is_file()


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="needs ffmpeg")
def test_writing_tags_keeps_every_stream_of_a_video(svc: MetadataService, tmp_path: Path) -> None:
    clip = tmp_path / "clip.mp4"
    command = ["ffmpeg", "-v", "error"]
    for colour in ("red", "blue"):
        command += ["-f", "lavfi", "-i", f"color={colour}:size=32x32:duration=1"]
    command += ["-f", "lavfi", "-i", "sine=duration=1"]
    command += ["-map", "0", "-map", "1", "-map", "2", "-c:v", "mpeg4", "-c:a", "aac", str(clip)]
    subprocess.run(command, check=True)
    before = stream_inventory(clip)
    assert before is not None and before.total() == 3

    assert svc.write_keywords(clip, ["beach"]) == "embedded"

    assert stream_inventory(clip) == before


def test_write_keywords_video_never_touches_a_neighbour(
    svc: MetadataService, tmp_path: Path
) -> None:
    src = tmp_path / "clip.mp4"
    src.write_bytes(b"not a video")
    neighbour = tmp_path / "clip.tagtmp.mp4"
    neighbour.write_bytes(b"somebody else's video")

    assert svc.write_keywords(src, ["x"]) == "sidecar"
    assert src.read_bytes() == b"not a video"
    assert neighbour.read_bytes() == b"somebody else's video"
    assert sorted(tmp_path.iterdir()) == [src, tmp_path / "clip.mp4.xmp", neighbour]


def test_write_keywords_tiff_uses_a_sidecar(svc: MetadataService, tmp_path: Path) -> None:
    from PIL import Image

    photo = tmp_path / "scan.tif"
    Image.new("RGB", (8, 8)).save(photo)
    before = photo.read_bytes()

    assert svc.write_keywords(photo, ["family"]) == "sidecar"
    assert photo.read_bytes() == before
    assert "family" in (tmp_path / "scan.tif.xmp").read_text("utf-8")


def test_an_interrupted_date_or_tag_write_leaves_the_photo_whole(
    svc: MetadataService, jpeg_with_exif: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Power loss while writing: after a move this file is the only copy."""
    from app.services import safe_rewrite

    before = jpeg_with_exif.read_bytes()

    def stop(_rewrite: object) -> None:
        raise OSError("the computer stopped")

    monkeypatch.setattr(safe_rewrite.Rewrite, "publish", stop)
    assert svc.set_creation_date(jpeg_with_exif, datetime(2020, 1, 2)) is False
    assert svc.write_keywords(jpeg_with_exif, ["dog"]) == ""
    assert jpeg_with_exif.read_bytes() == before
    assert list(jpeg_with_exif.parent.glob(".mediasort-*")) == []


def test_writing_tags_keeps_the_file_date(svc: MetadataService, jpeg_with_exif: Path) -> None:
    import os

    os.utime(jpeg_with_exif, (1_000_000_000, 1_000_000_000))
    assert svc.write_keywords(jpeg_with_exif, ["dog"]) == "embedded"
    assert int(jpeg_with_exif.stat().st_mtime) == 1_000_000_000
