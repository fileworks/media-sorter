"""Tests for MetadataService — EXIF read/write."""

from __future__ import annotations

import struct
from datetime import datetime
from pathlib import Path

import pytest
from PIL import Image

from app.services.metadata_service import MetadataService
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

    assert svc.write_keywords(jpeg_with_exif, ["dog"]) == "sidecar"
    assert not svc.set_creation_date(jpeg_with_exif, datetime(2020, 1, 2))
    assert jpeg_with_exif.read_bytes() == broken


def _tiff(order: str, fields: list[tuple[int, int, int, bytes]], extra: bytes = b"") -> bytes:
    """An EXIF block with exactly these raw fields; ``extra`` starts right behind them."""
    packed = b"".join(struct.pack(order + "HHI", *field[:3]) + field[3] for field in fields)
    head = (b"II" if order == "<" else b"MM") + struct.pack(order + "HI", 42, 8)
    return head + struct.pack(order + "H", len(fields)) + packed + b"\x00" * 4 + extra


def _with_exif(path: Path, tiff: bytes) -> bytes:
    """Give a JPEG this EXIF behind an XMP packet, as some programs write it."""
    data = path.read_bytes()
    xmp = b"http://ns.adobe.com/xap/1.0/\x00<x:xmpmeta>caption</x:xmpmeta>"
    segments = b"".join(
        b"\xff\xe1" + struct.pack(">H", len(content) + 2) + content
        for content in (xmp, b"Exif\x00\x00" + tiff)
    )
    whole = data[:20] + segments + data[20:]
    path.write_bytes(whole)
    return whole


@pytest.mark.parametrize("order", ["<", ">"])
def test_only_the_wanted_fields_of_a_photo_change(
    svc: MetadataService, jpeg_no_exif: Path, order: str
) -> None:
    piexif = pytest.importorskip("piexif")
    extra = b"maker note with its own offsets, " * 3
    fields = [
        (0x010F, 2, 4, b"Cam\x00"),
        # Unknown to every library, and kept all the same.
        (0xC7FF, 7, len(extra), struct.pack(order + "I", 8 + 2 + 24 + 4)),
    ]
    before = _with_exif(jpeg_no_exif, _tiff(order, fields, extra))

    assert svc.write_keywords(jpeg_no_exif, ["Küste", "dog"]) == "embedded"
    assert svc.set_creation_date(jpeg_no_exif, datetime(2020, 1, 2, 3, 4, 5))

    after = jpeg_no_exif.read_bytes()
    assert _read_xpkeywords(jpeg_no_exif) == "Küste;dog"
    exif = piexif.load(str(jpeg_no_exif))
    assert exif["0th"][piexif.ImageIFD.Make] == b"Cam"
    assert exif["Exif"][piexif.ExifIFD.DateTimeOriginal] == b"2020:01:02 03:04:05"
    # The old block is still in its old place, apart from the pointer to its directory.
    start = before.index(b"Exif\x00\x00") + 6
    old = before[start + 8 : before.index(extra) + len(extra)]
    assert after[start + 8 : start + 8 + len(old)] == old
    assert after[: start - 10] == before[: start - 10]
    assert after.endswith(before[before.index(extra) + len(extra) :])
    with Image.open(jpeg_no_exif) as image:
        assert image.getexif()[0xC7FF] == extra
        image.load()


@pytest.mark.parametrize(
    "tiff",
    [
        pytest.param(_tiff("<", [(0x010E, 2, 40, b"\x00\x90\x00\x00")]), id="caption elsewhere"),
        pytest.param(_tiff("<", [(0x9C9E, 1, 1, b"\x42\x00\x00\x00")]), id="half a letter"),
        pytest.param(_tiff("<", [(0x9C9E, 3, 1, b"\x42\x00\x00\x00")]), id="wrong type"),
        pytest.param(_tiff("<", [])[:9], id="cut off"),
        pytest.param(b"XX\x00\x00", id="no header"),
        # New bytes behind the block would have become the name of the camera.
        pytest.param(_tiff("<", [(0x010F, 2, 10, struct.pack("<I", 26))]), id="camera elsewhere"),
        pytest.param(_tiff("<", [(0x8769, 4, 1, struct.pack("<I", 9000))]), id="lost directory"),
        pytest.param(_tiff("<", [])[:-4] + struct.pack("<I", 999), id="lost next directory"),
        pytest.param(_tiff("<", [])[:-4] + struct.pack("<I", 8), id="circle"),
        pytest.param(
            _tiff("<", [(0x0201, 4, 1, struct.pack("<I", 30)), (0x0202, 4, 1, b"\x40\0\0\0")]),
            id="thumbnail elsewhere",
        ),
        pytest.param(
            _tiff("<", [])[:-4] + struct.pack("<IHI", 14, 0, 20), id="lost third directory"
        ),
        pytest.param(
            _tiff("<", [])[:-4]
            + struct.pack("<IH", 14, 1)
            + struct.pack("<HHII", 0x0111, 4, 1, 32)
            + b"\x00" * 4,
            id="raw thumbnail",
        ),
        pytest.param(
            struct.pack("<2sHIH", b"II", 42, 8, 2)
            + struct.pack("<HHII", 0x0111, 4, 1, 38)
            + struct.pack("<HHII", 0x0117, 4, 1, 12)
            + b"\x00" * 4,
            id="raw picture",
        ),
        pytest.param(
            _tiff("<", [])[:-4]
            + struct.pack("<IH", 14, 2)
            + struct.pack("<HHII", 0x0144, 4, 1, 44)
            + struct.pack("<HHII", 0x0145, 4, 1, 12)
            + b"\x00" * 4,
            id="tiled thumbnail",
        ),
    ],
)
def test_a_photo_with_damaged_exif_is_not_rewritten(
    svc: MetadataService, jpeg_no_exif: Path, tiff: bytes
) -> None:
    before = _with_exif(jpeg_no_exif, tiff)

    assert svc.write_keywords(jpeg_no_exif, ["dog"]) == "sidecar"

    assert jpeg_no_exif.read_bytes() == before
    assert "dog" in jpeg_no_exif.with_name("plain.jpg.xmp").read_text("utf8")


@pytest.mark.parametrize("kind", [2, 129])
def test_a_caption_stays_as_it_is(svc: MetadataService, jpeg_no_exif: Path, kind: int) -> None:
    caption = "Küste im Süden".encode()
    field = (0x010E, kind, len(caption), struct.pack("<I", 26))
    _with_exif(jpeg_no_exif, _tiff("<", [field], caption))
    assert svc.write_keywords(jpeg_no_exif, ["beach"]) == "embedded"
    assert jpeg_no_exif.read_bytes().count(caption) == 1


def test_no_caption_is_made_up(svc: MetadataService, jpeg_no_exif: Path) -> None:
    """It may already stand in the XMP part, where a second one would contradict it."""
    piexif = pytest.importorskip("piexif")
    assert svc.write_keywords(jpeg_no_exif, ["Küste", "東京"]) == "embedded"
    assert piexif.ImageIFD.ImageDescription not in piexif.load(str(jpeg_no_exif))["0th"]
    assert _read_xpkeywords(jpeg_no_exif) == "Küste;東京"


@pytest.mark.parametrize("order", ["exif first", "pictures first"])
def test_a_file_with_several_pictures_is_not_rewritten(
    svc: MetadataService, tmp_path: Path, order: str
) -> None:
    """Such a file stores where its other pictures start, and they would move."""
    path = tmp_path / "phone.jpg"
    first, second = (Image.new("RGB", (32, 32), color) for color in ("red", "blue"))
    exif = first.getexif()
    exif[0x010F] = "Cam"
    first.save(path, "MPO", save_all=True, append_images=[second], exif=exif)
    data = path.read_bytes()
    start = data.index(b"\xff\xe1")
    end = start + 2 + int.from_bytes(data[start + 2 : start + 4], "big")
    following = end + 2 + int.from_bytes(data[end + 2 : end + 4], "big")
    assert data[end : end + 2] == b"\xff\xe2"
    if order == "pictures first":
        data = data[:start] + data[end:following] + data[start:end] + data[following:]
        path.write_bytes(data)
    assert svc.write_keywords(path, ["Beach"]) == "sidecar"
    assert not svc.set_creation_date(path, datetime(2020, 1, 2))
    assert path.read_bytes() == data


def test_a_full_exif_block_is_not_cut(svc: MetadataService, jpeg_no_exif: Path) -> None:
    before = _with_exif(jpeg_no_exif, _tiff("<", [], b"x" * 65_500))
    assert svc.write_keywords(jpeg_no_exif, ["dog"]) == "sidecar"
    assert not svc.set_creation_date(jpeg_no_exif, datetime(2020, 1, 2))
    assert jpeg_no_exif.read_bytes() == before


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
    assert svc.write_keywords(jpeg_with_exif, ["dog"]) == "sidecar"
    assert jpeg_with_exif.read_bytes() == before
    assert list(jpeg_with_exif.parent.glob(".mediasort-*")) == []


def test_writing_tags_keeps_the_file_date(svc: MetadataService, jpeg_with_exif: Path) -> None:
    import os

    os.utime(jpeg_with_exif, (1_000_000_000, 1_000_000_000))
    assert svc.write_keywords(jpeg_with_exif, ["dog"]) == "embedded"
    assert int(jpeg_with_exif.stat().st_mtime) == 1_000_000_000
