"""Plan Linux pytest batches and aggregate their JUnit reports."""

from __future__ import annotations

import json
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

NEEDS_RELEASE_TAGS = ("tests/test_schema_versions.py",)
"""The Windows and macOS jobs fetch the release history for these checks."""


SERIAL_QUIT = "tests/shell/test_stalled_scan.py"
"""A correctness deadline that needs a batch of its own after parallel work."""


# Shell journeys repeatedly start fresh apps. In the December 2026 Linux
# profile they took 683 s per 333 kB of source versus 2,034 s per 8,777 kB
# elsewhere. Use a fixed weight so both lanes agree even on a cold runner.
SHELL_WEIGHT = 8


def make_plan(root: Path, batches: int) -> list[list[str]]:
    """Keep whole files in pytest collection order, balanced by source size."""
    files = {
        p.relative_to(root).as_posix()
        for pattern in ("test_*.py", "*_test.py")
        for p in (root / "tests").rglob(pattern)
        if "__pycache__" not in p.parts
    }
    # Sort by component like pytest so a directory precedes a sibling
    # module of the same name. Historical durations only order these batches.
    items = [
        (
            name,
            (root / name).stat().st_size
            * (SHELL_WEIGHT if name.startswith("tests/shell/") else 1),
        )
        for name in sorted(
            files.difference(NEEDS_RELEASE_TAGS, {SERIAL_QUIT}),
            key=lambda s: s.split("/"),
        )
    ]
    total = sum(weight for _, weight in items) or 1
    count = max(1, min(batches, len(items)))
    plan: list[list[str]] = [[] for _ in range(count)]
    done = 0
    for name, weight in items:
        # Assign the file to the batch containing its midpoint.
        index = min(count - 1, (2 * done + weight) * count // (2 * total))
        plan[index].append(name)
        done += weight
    if SERIAL_QUIT in files:
        plan.append([SERIAL_QUIT])
    return [batch for batch in plan if batch]


@dataclass
class Results:
    passed: int = 0
    skipped: int = 0
    failed: list[tuple[str, str, str]] = field(
        default_factory=list
    )  # node id, message, text
    file_times: dict[str, float] = field(default_factory=dict)
    # Only normal verdicts can validate a process exit for timing discovery.
    # Setup, teardown and collection errors also exit 1 but are not test failures.
    verdicts: dict[Path, int | None] = field(default_factory=dict)


def node_id(case: ET.Element) -> str:
    file = (case.get("file") or "").replace("\\", "/")
    classname = case.get("classname") or ""
    name = case.get("name") or ""
    if file and classname:
        stem = file.removesuffix(".py")
        inner = classname[len(stem.replace("/", ".")) :].lstrip(".")
        return "::".join(part for part in (file, inner, name) if part)
    return f"{classname.replace('.', '/')}.py::{name}" if classname else name


def read_reports(paths: list[Path]) -> Results:
    results = Results()
    for path in paths:
        results.verdicts[path] = 0
        for case in ET.parse(path).getroot().iter("testcase"):
            nid = node_id(case)
            seconds = float(case.get("time") or 0)
            file = nid.split("::")[0]
            results.file_times[file] = results.file_times.get(file, 0.0) + seconds
            outcome = next(
                (c for c in case if c.tag in ("failure", "error", "skipped")), None
            )
            if outcome is None:
                results.passed += 1
            elif outcome.tag == "skipped":
                results.skipped += 1
            else:
                if outcome.tag == "error":
                    results.verdicts[path] = None
                elif results.verdicts[path] == 0:
                    results.verdicts[path] = 1
                text = outcome.text or ""
                for extra in ("system-out", "system-err"):
                    for part in case.iter(extra):
                        if part.text and part.text.strip():
                            text += f"\n----- {extra} -----\n{part.text.rstrip()}"
                message = (outcome.get("message") or "").splitlines()
                results.failed.append((nid, message[0][:200] if message else "", text))
    return results


def report(results: Results, missing: list[str]) -> int:
    for nid, _, text in results.failed:
        print(f"::group::FAILED {nid}\n{text.rstrip()[-6000:]}\n::endgroup::")
    for nid, message, _ in results.failed:
        print(f"FAILED {nid} - {message}")
    for name in missing:
        print(f"NO REPORT {name}")
    print(summary(results, missing))
    return 1 if (results.failed or missing) else 0


def summary(results: Results, missing: list[str]) -> str:
    parts = [f"{len(results.failed)} failed"] if results.failed else []
    parts.append(f"{results.passed} passed")
    if results.skipped:
        parts.append(f"{results.skipped} skipped")
    if missing:
        parts.append(f"{len(missing)} reports missing")
    return ", ".join(parts)


def load(path: Path) -> dict[str, Any]:
    try:
        loaded = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return loaded if isinstance(loaded, dict) else {}
