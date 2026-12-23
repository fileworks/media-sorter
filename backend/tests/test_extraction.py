"""Tests for date extraction fallback chain."""

import os
from datetime import date
from pathlib import Path

import piexif
import pytest
from PIL import Image

from app.services.extraction_service import DateExtractionService
from app.services.signature_extraction import extract_signature


def _extract(svc: DateExtractionService, path: Path) -> "tuple[date | None, str]":
    """Drive the real entry point and unpack to the legacy (date, source) pair."""
    r = svc.extract_detailed(path, check_suspicious=False)
    return r.extracted_date, r.source


@pytest.fixture
def service() -> DateExtractionService:
    return DateExtractionService()


def test_filename_pattern_dashes(tmp_path: Path, service: DateExtractionService) -> None:
    f = tmp_path / "2023-07-04_holiday.jpg"
    f.touch()
    d, source = _extract(service, f)
    assert d == date(2023, 7, 4)
    assert source == "filename"


def test_filename_pattern_underscores(tmp_path: Path, service: DateExtractionService) -> None:
    f = tmp_path / "2022_12_25_christmas.jpg"
    f.touch()
    d, source = _extract(service, f)
    assert d == date(2022, 12, 25)
    assert source == "filename"


def test_filename_compact(tmp_path: Path, service: DateExtractionService) -> None:
    f = tmp_path / "IMG_20210101.jpg"
    f.touch()
    d, source = _extract(service, f)
    assert d == date(2021, 1, 1)
    assert source == "filename"


def test_filesystem_fallback(tmp_path: Path, service: DateExtractionService) -> None:
    f = tmp_path / "no_date_in_name.jpg"
    f.touch()
    d, source = _extract(service, f)
    assert d is not None
    assert source == "filesystem"


@pytest.mark.parametrize(
    ("stem", "expected"),
    [
        # Genuine camera and messenger names.
        ("20240115", date(2024, 1, 15)),
        ("IMG_20240115_103000", date(2024, 1, 15)),
        ("PXL_20240115_103000123.MP", date(2024, 1, 15)),
        ("20240115103000", date(2024, 1, 15)),
        ("VID20240115103000123", date(2024, 1, 15)),
        ("202401151030", date(2024, 1, 15)),
        ("IMG-20240115-WA0001", date(2024, 1, 15)),
        ("photo_2024-01-15_10-30-00", date(2024, 1, 15)),
        # A scan is dated by the photograph, not by the scanner.
        ("1985-07-04 beach", date(1985, 7, 4)),
        ("19850704", date(1985, 7, 4)),
        # A number that is not a date does not hide the date after it.
        ("12345678_20240115", date(2024, 1, 15)),
        # Epoch seconds, milliseconds and microseconds; other identifiers.
        ("1512112800", None),
        ("1512112812345", None),
        ("FB_IMG_1512112812345", None),
        ("1512112812345678", None),
        ("15121128", None),
        ("99991231", None),
        ("20240115999999", None),
        ("0512-11-28", None),
    ],
)
def test_filename_dates_need_digit_boundaries_and_a_plausible_year(
    tmp_path: Path, service: DateExtractionService, stem: str, expected: date | None
) -> None:
    f = tmp_path / f"{stem}.jpg"
    f.touch()
    os.utime(f, (1_600_000_000, 1_600_000_000))  # 2020-09-13
    extracted, source = _extract(service, f)
    if expected is None:
        assert (extracted, source) == (date(2020, 9, 13), "filesystem")
    else:
        assert (extracted, source) == (expected, "filename")


def test_a_written_out_future_date_is_still_reported_as_one(
    tmp_path: Path, service: DateExtractionService
) -> None:
    f = tmp_path / "2999-01-15.jpg"
    f.touch()
    assert _extract(service, f) == (date(2999, 1, 15), "filename")


@pytest.mark.parametrize("bad", [b"0000:00:00 00:00:00", b"    :  :     :  :  ", b"\xff\xfe"])
def test_an_unreadable_exif_date_does_not_hide_a_later_tag(
    tmp_path: Path, service: DateExtractionService, bad: bytes
) -> None:
    exif = {
        "Exif": {
            piexif.ExifIFD.DateTimeOriginal: bad,
            piexif.ExifIFD.DateTimeDigitized: b"2018:03:04 05:06:07",
        },
        "0th": {piexif.ImageIFD.DateTime: b"2022:01:01 00:00:00"},
    }
    f = tmp_path / "scan.jpg"
    Image.new("RGB", (32, 32)).save(f, exif=piexif.dump(exif))

    result = service.extract_detailed(f)

    assert (result.extracted_date, result.source) == (date(2018, 3, 4), "exif")
    # Review still shows that a tag was set and could not be used.
    assert [(item.reason, item.accepted) for item in result.candidates] == [
        ("unparseable", False),
        ("selected", True),
    ]
    assert extract_signature(f).captured_at.value == "2018-03-04T05:06:07"


def test_only_unreadable_exif_dates_fall_through_to_the_filename(
    tmp_path: Path, service: DateExtractionService
) -> None:
    exif = {"0th": {piexif.ImageIFD.DateTime: b"0000:00:00 00:00:00"}}
    f = tmp_path / "2019-05-06.jpg"
    Image.new("RGB", (32, 32)).save(f, exif=piexif.dump(exif))
    result = service.extract_detailed(f)
    assert (result.extracted_date, result.source) == (date(2019, 5, 6), "filename")
    assert result.candidates[0].reason == "unparseable"
