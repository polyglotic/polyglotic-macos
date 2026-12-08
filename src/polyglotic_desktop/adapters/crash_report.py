"""Build the exact, content-free text offered after an improper exit.

Everything in it is from the run that ended improperly, found by its run
id (`run_health.RunningNote`): that run's version, its own log records
(`app_log.run_log`) and the frames of its crash trace
(`crash_trace.trace_of`) - never another run's, and never the id itself.
"""

from __future__ import annotations

import re
from pathlib import Path

from polyglotic_desktop.adapters.app_log import hide_home, run_log
from polyglotic_desktop.adapters.crash_trace import trace_of

_FRAME = re.compile(r'^\s*File "([^"]+)", line (\d+) in (.+)$')
_FATAL_HEADERS = ("Fatal Python error: ", "Windows fatal exception: ")


def crash_report_text(
    logs: Path,
    *,
    run: str,
    app_version: str,
    os_version: str,
    home: Path | None = None,
) -> str | None:
    """Return one run's evidence when it left a fatal trace with frames.

    An abandoned running note, routine log lines or a watchdog stack dump
    can also be left by an intentional exit.
    """
    raw_trace = trace_of(logs, run)
    if raw_trace is None or not any(
        line.startswith(_FATAL_HEADERS) for line in raw_trace.splitlines()
    ):
        return None
    home = Path.home() if home is None else home
    trace = _frames(raw_trace, home)
    if not trace:
        return None
    records = run_log(logs, run, home=home)
    parts = [f"Polyglotic: {app_version}", f"OS: {os_version}"]
    if records:
        parts.extend(("", "Log:", records.rstrip()))
    parts.extend(("", "Stack frames:", trace))
    return "\n".join(parts) + "\n"


def _frames(text: str, home: Path) -> str:
    frames: list[str] = []
    for line in text.splitlines():
        match = _FRAME.match(line)
        if match:
            filename = hide_home(match.group(1), home)
            frames.append(f"{filename}:{match.group(2)} in {match.group(3)}")
    return "\n".join(frames)
