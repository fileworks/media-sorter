"""The settings page names every setting with the default the code really uses."""

import json
import re
from dataclasses import fields
from pathlib import Path

import pytest

from app.core.config import Config

PAGE = Path(__file__).resolve().parents[2] / "docs" / "settings-reference.md"
ROW = re.compile(r"^\| [^|]+ \| `(\w+)` \| `([^`|]+)` \|", re.MULTILINE)


def test_every_setting_is_documented() -> None:
    page = PAGE.read_text("utf-8")
    missing = [field.name for field in fields(Config) if f"`{field.name}`" not in page]
    assert missing == []


def test_documented_defaults_are_the_real_ones() -> None:
    config = Config()
    checked = 0
    for key, shown in ROW.findall(PAGE.read_text("utf-8")):
        try:
            documented = json.loads(shown)
        except ValueError:
            continue  # prose such as an abbreviated list
        if not hasattr(config, key):
            continue  # a field of a nested profile with its own table
        checked += 1
        assert documented == getattr(config, key), key
    if checked < 30:
        pytest.fail(f"only {checked} defaults were compared; the table format changed")
