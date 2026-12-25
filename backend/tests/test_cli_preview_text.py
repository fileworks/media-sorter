"""The preview of the command line is what a person agrees to."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from cli.utils.formatters import format_preview  # noqa: E402


def _item(name: str, **companion: Any) -> dict[str, Any]:
    entry = {"source": f"in/{name}.xmp", "destination": f"out/{name}.xmp", **companion}
    return {"source": f"in/{name}.jpg", "destination": f"out/{name}.jpg", "companions": [entry]}


def test_nothing_that_is_left_behind_hides_behind_the_limit() -> None:
    preview = {
        "impact": {"copy_count": 5},
        "items": [*(_item(f"p{number}") for number in range(3)), _item("last")],
        "unmatched_companions": [{"source": "in/orphan.xmp"}],
    }
    text = format_preview(preview, limit=1)
    assert "in/p1.jpg" not in text
    assert "in/orphan.xmp" in text
    assert "4 placed beside their main file, 1 stay where they are" in text


def test_the_command_line_says_when_tags_change_the_files() -> None:
    assert "written into up to 3 files" in format_preview({"impact": {"embedded_tag_count": 3}})
    assert "Tags:" not in format_preview({"impact": {"embedded_tag_count": 0}})
