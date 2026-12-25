"""What MediaSorter promises has to hold for every combination of settings."""

from __future__ import annotations

import hashlib
import shutil
import subprocess
from collections.abc import Iterable
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import piexif
import pytest
from PIL import Image

from app.core.integrity import OptimizationProfile, PreservationProfile
from app.core.paths import resolve_app_paths
from app.core.rules import ExtensionCondition, RuleSet, TagRule
from tests.library_scenario import Library, copy, photo, similar

SETTINGS = (
    "move",
    "convert",
    "embed",
    "override",
    "repair",
    "rename",
    "look_alikes",
    "reference",
    "junk",
    "no_duplicate_check",
)
CAPTION = b"Grandma's wedding, May 1970"
PRIVATE_NAME = "medical-history"
PROBLEMS = {"failed", "cancelled", "incomplete_unit"}
DAMAGED = ("source/20240310_120009.jpg", "source/IMG_6.jpg", "source/20240315_120000.dng")


def _combination(row: int) -> frozenset[str]:
    """An orthogonal array: 16 rows hold every pair of settings on and off together."""
    return frozenset(
        name for number, name in enumerate(SETTINGS, start=1) if (row & number).bit_count() % 2
    )


#: What the array cannot reach: in it a Move always comes with one of the first settings.
ALONE = (
    frozenset[str](),
    frozenset({"move"}),
    frozenset({"move", "convert"}),
    frozenset({"move", "rename", "junk"}),
    frozenset({"move", "convert", "embed"}),
)


def _digests(folder: Path) -> dict[Path, str]:
    return {
        path.relative_to(folder): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in folder.rglob("*")
        if path.is_file()
    }


def _fill(library: Library, reference: Path) -> None:
    source = library.source
    captioned = photo(source / "IMG_1.jpg", 1)
    exif = piexif.load(str(captioned))
    exif["0th"][piexif.ImageIFD.ImageDescription] = CAPTION
    exif["0th"][piexif.ImageIFD.XPKeywords] = "family;scans".encode("utf-16le") + b"\x00\x00"
    piexif.insert(piexif.dump(exif), str(captioned))
    (source / "IMG_1.xmp").write_text("<x:xmpmeta xmlns:x='adobe:ns:meta/'/>", "utf8")
    copy(captioned, source / "sub" / "IMG_1 copy.jpeg")
    # One photo in two folders, each with edits of its own.
    twin = photo(source / "20240316_120000.jpg", 9)
    copy(twin, source / "sub" / twin.name)
    for number, folder in enumerate((source, source / "sub")):
        (folder / "20240316_120000.xmp").write_text(f"edits {number}", "utf8")
    similar(photo(source / "IMG_2.jpg", 2), source / "sub" / "IMG_2.jpg")
    known = photo(source / "IMG_3.jpg", 3)
    copy(known, reference / f"{PRIVATE_NAME}.jpg")
    photo(source / "undated.jpg", 4, date=None)
    described = photo(source / "20240311_120000.jpg", 5, date="1902:01:01 00:00:00")
    xmp = b"http://ns.adobe.com/xap/1.0/\x00<dc:description>By the sea</dc:description>"
    whole = described.read_bytes()
    segment = b"\xff\xe1" + (len(xmp) + 2).to_bytes(2, "big") + xmp
    described.write_bytes(whole[:2] + segment + whole[2:])
    whole = photo(source / "IMG_6.jpg", 6).read_bytes()
    (source / "IMG_6.jpg").write_bytes(whole[: len(whole) // 2])
    (source / "20240310_120009.jpg").write_bytes(b"\xff\xd8\xff\xe0 not a picture")
    (source / "20240310_120009.jpg.xmp").write_text("edits of a damaged photo", "utf8")
    # A camera that saves every photo in two formats.
    (source / "20240315_120000.dng").write_bytes(b"raw picture" * 50)
    photo(source / "20240315_120000.jpeg", 8)
    photo(source / "20240314_120000_thumb.jpg", 7)
    Image.new("RGB", (300, 300), "teal").save(source / "20240312_120000.png")
    # A different photo already has a name one of the new ones wants.
    photo(library.destination / "2024" / "IMG_1.jpg", 90)
    if shutil.which("ffmpeg"):
        clip = str(source / "20240313_120000.mp4")
        picture = ["-f", "lavfi", "-i", "testsrc=size=64x64:duration=1:rate=5"]
        subprocess.run(["ffmpeg", "-v", "error", *picture, clip], check=True, timeout=60)


def _settings(chosen: frozenset[str]) -> dict[str, Any]:
    now = datetime.now(timezone.utc)
    changes = chosen & {"convert", "embed", "override", "repair"}
    values: dict[str, Any] = {
        "copy_instead_of_move": "move" not in chosen,
        "ai_tagging_enabled": "embed" in chosen,
        "embed_tags_in_files": "embed" in chosen,
        "rule_set": RuleSet(
            tag_rules=[
                TagRule(
                    id="beach",
                    name="Beach",
                    condition=ExtensionCondition(type="extension", value="jpg"),
                    tag="Beach",
                )
            ]
        ),
        "override_metadata": "override" in chosen,
        "repair_enabled": "repair" in chosen,
        "convert_images": "convert" in chosen,
        "image_format": "jpeg" if "rename" in chosen else "webp",
        "rename": "rename" in chosen,
        "duplicate_perceptual_enabled": "look_alikes" in chosen,
        "junk_filter_enabled": "junk" in chosen,
        "junk_min_file_size_kb": 0,
        "junk_min_image_dimension": 100,
        "remove_duplicates": "no_duplicate_check" not in chosen,
    }
    if changes:
        values["preservation_profile"] = PreservationProfile(
            mode="explicit_mutation",
            allow_conversion="convert" in chosen,
            allow_compression="convert" in chosen,
            allow_embedded_metadata_edits=bool(chosen & {"embed", "override"}),
            allow_repair="repair" in chosen,
            authorization_origin="run_override",
            acknowledged_at=now,
        )
    if "convert" in chosen:
        values["optimization_profile"] = OptimizationProfile(
            mode="visually_lossless",
            acknowledged_at=now,
            tool="bundled",
            tool_version="managed",
            validation_contract="recipe-preview-v1",
        )
    return values


def _claims_are_true(items: Iterable[dict[str, Any]]) -> None:
    for item in items:
        for companion in item.get("companions") or []:
            assert "identical" not in (companion["warning"] or "").lower(), companion
        if item["status"] == "already_in_destination":
            same = Path(item["duplicate_of"]).read_bytes() == Path(item["source"]).read_bytes()
            assert same == (item["duplicate_type"] == "exact"), item
            assert same or (item["duplicate_type"], item["duplicate_similarity"]) == (
                "derived",
                None,
            ), item


def _totals(result: dict[str, Any]) -> dict[str, int]:
    """What a run did. Whether a conversion works only shows when it is tried."""
    return {
        name: value
        for name, value in result.items()
        if isinstance(value, int) and name != "sorted_with_note"
    }


def check(root: Path, chosen: frozenset[str]) -> None:
    library, reference = Library(root), root / "old-library"
    _fill(library, reference)
    config = library.config(
        references=[reference] if "reference" in chosen else [], **_settings(chosen)
    )
    originals, compared = _digests(library.source), _digests(reference)
    earlier = _digests(library.destination)

    with library.running(config):
        preview = library.preview()
        assert _digests(library.source) == originals
        assert _digests(library.destination) == earlier, "the preview wrote something"
        _claims_are_true(preview["items"])
        tried = _totals(library.dry_run())
        assert _digests(library.destination) == earlier, "the dry run wrote something"
        result = library.run(preview)
        assert tried == _totals(result)
        records = library.records(result)

        # The run did what the preview said, for every file.
        planned = {
            library.name(entry["source"]): entry["destination"]
            for item in preview["items"]
            for entry in (item, *(item.get("companions") or []))
        }
        assert set(planned) == set(records)
        places = [record["dest_path"] for record in records.values() if record["dest_path"]]
        assert len(places) == len(set(places))
        for name, record in records.items():
            assert record["status"] not in PROBLEMS, record
            if planned[name] is None:
                assert record["dest_path"] is None, record
            else:
                place = Path(planned[name])
                if name.startswith(DAMAGED):
                    # It keeps its format when it cannot be converted, as does its sidecar.
                    place = place.with_name(place.name.replace(".webp", Path(name).suffixes[0], 1))
                assert record["dest_path"] == str(place), record
                assert Path(record["dest_path"]).is_file(), record

        # Nothing that existed is gone or changed.
        assert _digests(reference) == compared
        now = _digests(library.destination)
        assert {path: now.get(path) for path in earlier} == earlier
        left = _digests(library.source)
        if "move" not in chosen:
            assert left == originals
        elif not chosen & {"embed", "override", "repair"}:
            # A conversion keeps its original where History can bring it back.
            stored = _digests(resolve_app_paths().data_dir)
            kept = {*left.values(), *now.values(), *compared.values(), *stored.values()}
            lost = {str(name) for name, digest in originals.items() if digest not in kept}
            assert lost == set()
        assert set(left.items()) <= set(originals.items())

        # A caption and keywords somebody wrote are still there.
        placed = records["source/IMG_1.jpg"]["dest_path"]
        if placed is not None:
            with Image.open(placed) as image:
                exif = piexif.load(image.info["exif"])["0th"]
            assert exif[piexif.ImageIFD.ImageDescription] == CAPTION
            words = bytes(exif[piexif.ImageIFD.XPKeywords]).decode("utf-16le").rstrip("\x00")
            assert words.split(";")[:2] == ["family", "scans"]
            embedded = "embed" in chosen and placed.endswith(".jpg")
            assert ("Beach" in words) == embedded
        if "embed" in chosen:
            # Tags of a format without EXIF keywords go into a sidecar.
            lone = Path(records["source/20240311_120000.jpg"]["dest_path"])
            if lone.suffix == ".jpg":
                # The caption stands in the XMP part, so none is made up for the EXIF part.
                exif = piexif.load(str(lone))["0th"]
                assert piexif.ImageIFD.ImageDescription not in exif
                assert b"By the sea" in lone.read_bytes()
            else:
                assert "Beach" in lone.with_name(f"{lone.name}.xmp").read_text("utf8")

        # No working files stay behind, and no private name travels along.
        for path in library.destination.rglob("*"):
            if path.is_dir():
                continue
            assert path.stat().st_size, path
            assert PRIVATE_NAME.encode() not in path.read_bytes(), path
            if path.name.startswith("."):
                assert path.name.startswith(".mediasort-dedup-index.sqlite3"), path

        # Another run finds everything done.
        again = library.preview()
        _claims_are_true(again["items"])
        if "no_duplicate_check" not in chosen:
            tried = _totals(library.dry_run())
            assert tried == _totals(library.run(again))
            assert tried["uncovered_companions"] == 0
            added = {str(path) for path in _digests(library.destination) if path not in now}
            assert {name for name in added if not name.startswith(".")} == set()

    if "move" in chosen:
        return
    # The next run has everything the other way round, and nothing already there suffers.
    other = library.config(**_settings(frozenset(SETTINGS) - chosen - {"move"}))
    before = _digests(library.destination)
    with library.running(other):
        preview = library.preview()
        _claims_are_true(preview["items"])
        tried, result = _totals(library.dry_run()), library.run(preview)
        assert tried == _totals(result)
        for record in library.records(result).values():
            assert record["status"] not in PROBLEMS, record
    after = _digests(library.destination)
    assert {path: after.get(path) for path in before if path.name[0] != "."} == {
        path: digest for path, digest in before.items() if path.name[0] != "."
    }
    assert _digests(library.source) == originals
    assert _digests(reference) == compared


@pytest.mark.parametrize(
    "chosen",
    [*ALONE, *(_combination(row) for row in range(1, 16))],
    ids=lambda chosen: "+".join(sorted(chosen)) or "defaults",
)
def test_the_promises_hold_whatever_is_switched_on(tmp_path: Path, chosen: frozenset[str]) -> None:
    check(tmp_path, chosen)
