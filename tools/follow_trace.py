"""Read content-free caption-window actions from a detail trace."""

import argparse
import json
from collections.abc import Iterable
from datetime import datetime, time
from pathlib import Path
from typing import Any


def records(
    lines: Iterable[str], since: time | None = None
) -> Iterable[tuple[str, dict[str, Any]]]:
    """Yield the trace timestamp and each follow record at or after ``since``."""
    for line in lines:
        start = line.find("{")
        if start < 0:
            continue
        try:
            item = json.loads(line[start:])
        except ValueError:
            continue
        if item.get("kind") != "follow":
            continue
        stamp = line[:start].strip()
        if since is not None:
            try:
                at = datetime.strptime(stamp, "%Y-%m-%d %H:%M:%S,%f").time()
            except ValueError:
                continue
            if at < since:
                continue
        yield stamp, item


def problems(item: dict[str, Any]) -> list[str]:
    """Return broken follow-view invariants described by a record."""
    following = bool(item.get("following"))
    pill = bool(item.get("pill"))
    found: list[str] = []
    if following and pill:
        found.append("following with pill shown")
    if not following and not pill:
        found.append("not following with pill hidden")
    bottom = float(item.get("newest_bottom", 0))
    height = float(item.get("view_height", 0))
    if following and abs(bottom - height) > 1:
        found.append("following but not at bottom")
    line_height = max(1.0, float(item.get("line_height", 1)))
    if height - bottom > line_height:
        found.append("more than one line empty below newest content")
    return found


def format_record(stamp: str, item: dict[str, Any]) -> str:
    fields = " ".join(
        f"{key}={value}"
        for key, value in item.items()
        if key not in {"kind", "window", "action"}
    )
    warnings = problems(item)
    flag = f" ! {'; '.join(warnings)}" if warnings else ""
    return f"{stamp} window={item['window']} {item['action']} {fields}{flag}".rstrip()


def replay(items: Iterable[dict[str, Any]]) -> str:
    """Render a trace slice as pasteable pytest steps for an offscreen window."""
    lines = ["def test_replayed_follow_sighting(window, qapp):"]
    actions = {
        "scrolled_back": "window.canvas.scroll_by(48)",  # one wheel notch back
        "back_to_live": "window.go_live()",
        "pill_shown": "window._refresh()",
        "pill_hidden": "window.go_live()",
        "resized": "window.resize(960, 320)",
        "focus_gained": "window.activateWindow(); window.setFocus()",
        "focus_lost": "window.clearFocus()",
        "source_filter_changed": "window.set_show_mic(not window.choices.show_mic)",
        "opened": "window.show()",
        "closed": "window.close()",
    }
    found = False
    for item in items:
        action = str(item.get("action", ""))
        if action not in actions:
            continue
        found = True
        lines.append(f"    {actions[action]}  # {action}")
        lines.append("    qapp.processEvents()")
    if not found:
        lines.append("    pass  # no replayable actions in this slice")
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("trace", type=Path)
    parser.add_argument("--since", type=time.fromisoformat)
    parser.add_argument("--replay", action="store_true")
    args = parser.parse_args()
    found = list(
        records(
            args.trace.read_text(encoding="utf-8", errors="replace").splitlines(),
            args.since,
        )
    )
    if args.replay:
        print(replay(item for _stamp, item in found))
    else:
        for stamp, item in found:
            print(format_record(stamp, item))


if __name__ == "__main__":
    main()
