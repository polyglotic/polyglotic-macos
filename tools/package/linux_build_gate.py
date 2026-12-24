"""Hosted Linux may pack after a measured startup miss and no other error."""

import json
import math
import sys
from pathlib import Path

from polyglotic_desktop.perf.budgets import START_PACKED


def _unique_fields(pairs: list[tuple[str, object]]) -> dict[str, object]:
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("duplicate field in build evidence")
    return fields


def _seconds(value: object) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise TypeError("missing or invalid time")
    if not math.isfinite(value) or value < 0:
        raise ValueError("invalid time")
    return value


def check_build(out: Path, status: int) -> None:
    with (out / "summary.json").open(encoding="utf-8") as source:
        summary = json.load(source, object_pairs_hook=_unique_fields)
    with (out / "check-install.json").open(encoding="utf-8") as source:
        report = json.load(source, object_pairs_hook=_unique_fields)
    check = summary["check_install"]
    if not isinstance(report, dict) or not isinstance(check, dict):
        raise TypeError("invalid check-install report")
    # build.check_install adds these two fields to the app's report.
    _seconds(check.pop("wall_seconds"))
    exit_code = check.pop("exit_code")
    if type(exit_code) is not int or exit_code != 0 or check != report:
        raise ValueError("failed or inconsistent check-install report")

    # Match build.over_start_budget exactly without loading the Qt build tools.
    limit = summary["start_judged_against_ms"]
    if limit != START_PACKED.ms:
        raise ValueError("unexpected Linux startup budget")
    if check.get("launch_seconds") is None:
        seconds = _seconds(check.get("window_seconds"))
        measured = "from the check's start (launch time unread)"
    else:
        seconds = _seconds(check["launch_seconds"])
        measured = "from launch"
    expected = []
    if seconds > limit / 1000:
        expected.append(
            f"the main window took {seconds} s {measured}, over {limit:.0f} ms"
        )
    problems = summary["problems"]
    expected_status = 1 if expected else 0
    if problems != expected or status != expected_status:
        raise ValueError(f"build exited {status} with problems {problems!r}")
    if expected:
        print("budgets missed:", expected)


if __name__ == "__main__":
    try:
        check_build(Path(sys.argv[1]), int(sys.argv[2]))
    except (OSError, ValueError, KeyError, TypeError) as error:
        sys.exit(f"the build check: {error}")
