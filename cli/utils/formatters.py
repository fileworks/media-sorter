"""Output formatters for CLI display."""

from __future__ import annotations

from typing import Any, Dict


def format_progress(progress: Dict[str, Any]) -> str:
    """Format a sorting progress dict as a human-readable string."""
    status = progress.get("status", "unknown")
    p = progress.get("progress", {})
    current = p.get("current", 0)
    total = p.get("total", 0)
    pct = p.get("percentage", 0.0)
    eta = p.get("estimated_time_remaining_seconds")
    error = progress.get("error")

    lines = [
        f"Task:     {progress.get('task_id', 'N/A')}",
        f"Status:   {status}",
        f"Progress: {current}/{total} ({pct:.1f}%)",
    ]

    if eta is not None:
        mins, secs = divmod(int(eta), 60)
        lines.append(f"ETA:      {mins}m {secs}s")

    if error:
        lines.append(f"Error:    {error}")

    # Progress bar (40 chars wide)
    bar_width = 40
    filled = int(bar_width * pct / 100) if total else 0
    bar = "█" * filled + "░" * (bar_width - filled)
    lines.append(f"[{bar}]")

    return "\n".join(lines)


def left_behind(report: Dict[str, Any]) -> int:
    """Companions such as sidecars that did not get to their main file."""
    return sum(
        int(report.get(name) or 0)
        for name in ("uncovered_companions", "unmatched_companions")
    )


def format_report(report: Dict[str, Any]) -> str:
    """Format a sort result dict as a human-readable summary."""
    if not report:
        return "No report available."

    lines = [
        "=" * 50,
        "  MediaSorter — Sort Report",
        "=" * 50,
        f"  Total files:    {report.get('total', 0)}",
        f"  Sorted:         {report.get('sorted', 0)}",
        f"  Duplicates:     {report.get('duplicates', 0)}",
        f"  Future dates:   {report.get('future_dates', 0)}",
        f"  Unknown dates:  {report.get('unknown_dates', 0)}",
        f"  Corrupted:      {report.get('corrupted', 0)}",
        f"  Failed:         {report.get('failed', 0)}",
        f"  Incomplete:     {report.get('incomplete_units', 0)}",
        f"  Left behind:    {left_behind(report)} (companions that stayed in the source)",
        "=" * 50,
    ]

    op_id = report.get("operation_id")
    if op_id:
        lines.append(f"  Operation ID: {op_id}")

    return "\n".join(lines)


def _companion_lines(companion: Dict[str, Any], *, moves: bool) -> list[str]:
    """What happens to one sidecar, motion part or audio note."""
    target = companion.get("destination")
    lines = [f"      with {companion.get('source', '?')}"]
    if not target:
        lines.append("      → stays where it is")
    elif companion.get("repair"):
        # The main file is there already, so this one is always copied.
        lines.append(f"      → {target}  (added to the library, copy)")
    else:
        lines.append(f"      → {target}  ({'move' if moves else 'copy'})")
    if not target and companion.get("warning"):
        lines.append(f"        {companion['warning']}")
    return lines


def format_preview(preview: Dict[str, Any], limit: int | None = 20) -> str:
    """Format a preview result dict as a human-readable summary."""
    stats = preview.get("stats", {})
    items = preview.get("items", [])
    impact = preview.get("impact", {})
    moves = bool(impact.get("source_mutations"))
    companions = [entry for item in items for entry in item.get("companions") or []]
    placed = [entry for entry in companions if entry.get("destination")]
    unmatched = preview.get("unmatched_companions") or []
    embedded = impact.get("embedded_tag_count") or 0
    originals = (
        "are removed once their copy is verified"
        if moves
        else "stay where they are"
    )

    lines = [
        "=" * 50,
        "  MediaSorter — Dry-Run Preview",
        "=" * 50,
        f"  Total files:   {stats.get('total', 0)}",
        f"  Will sort:     {stats.get('will_sort', 0)}",
        f"  Extra copies:  {stats.get('will_skip_duplicate', 0)} (set aside in _copies)",
        f"  Companions:    {len(placed)} placed beside their main file, "
        f"{len(companions) - len(placed) + len(unmatched)} stay where they are",
        f"  Will fail:     {stats.get('will_fail', 0)}",
        f"  Originals:     {originals}",
        *(
            [f"  Tags:          written into up to {embedded} files, which changes them"]
            if embedded
            else []
        ),
        "=" * 50,
    ]

    if items:
        lines.append("")
        lines.append("  File destinations:")
        for item in items[:limit]:
            src = item.get("source", "?")
            dst = item.get("destination") or "stays where it is"
            date_str = item.get("extracted_date", "unknown")
            tags = item.get("tags", [])
            tag_str = f"  [{', '.join(tags)}]" if tags else ""
            lines.append(f"    {src}")
            lines.append(f"    → {dst}  ({date_str}){tag_str}")
            if item.get("status") == "duplicate":
                lines.append(f"      as a copy of {item.get('duplicate_of')}")
            for companion in item.get("companions") or []:
                lines.extend(_companion_lines(companion, moves=moves))
        if limit is not None and len(items) > limit:
            hidden = len(items) - limit
            lines.append(f"    ... and {hidden} more (preview --all lists them)")
            # These go to files that are in the library already, so nobody expects them.
            added = [
                companion
                for item in items[limit:]
                for companion in item.get("companions") or []
                if companion.get("repair") and companion.get("destination")
            ]
            for companion in added:
                lines.extend(_companion_lines(companion, moves=moves))
    if unmatched:
        lines.append("")
        lines.append("  Companions without a main file stay where they are:")
        shown = unmatched if limit is None else unmatched[:limit]
        lines.extend(f"    {entry.get('source', '?')}" for entry in shown)
        if len(unmatched) > len(shown):
            lines.append(f"    ... and {len(unmatched) - len(shown)} more (preview --all lists them)")

    return "\n".join(lines)


def format_config(config: Dict[str, Any]) -> str:
    """Format a config dict as a human-readable table."""
    lines = [
        "=" * 50,
        "  MediaSorter — Configuration",
        "=" * 50,
    ]
    for key, value in config.items():
        if key.startswith("_"):
            continue
        lines.append(f"  {key:<30} {value}")
    lines.append("=" * 50)
    return "\n".join(lines)


def format_health(health: Dict[str, Any]) -> str:
    """Format a health check response."""
    status = health.get("status", "unknown")
    version = health.get("version", "?")
    icon = "✓" if status == "ok" else "✗"
    return f"{icon} Backend status: {status}  (version {version})"
