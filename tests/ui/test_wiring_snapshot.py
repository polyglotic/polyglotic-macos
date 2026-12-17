"""Capture the Qt object tree in a fresh process. Stable paths, receiver counts, event
filters and timer properties expose wiring changes. Refresh intentional changes under
the Qt lock with uv run python -m tests.ui.wiring_snapshot --update."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from tests.ui.wiring_snapshot import GOLDEN, Snapshot, read_records, update_record

ROOT = Path(__file__).parents[2]
QUIT = "/DesktopApp[0]/app.quit "


def capture(tmp_path: Path, plant: str | None = None) -> Snapshot:
    out = tmp_path / f"wiring-{plant or 'as-is'}.json"
    command = [sys.executable, "-m", "tests.ui.wiring_snapshot", "--out", str(out)]
    if plant:
        command += ["--plant", plant]
    subprocess.run(
        command,
        cwd=ROOT,
        env={**os.environ, "QT_QPA_PLATFORM": "offscreen"},
        check=True,
        capture_output=True,
        timeout=120,
    )
    return json.loads(out.read_text(encoding="utf-8"))


def differences(before: Snapshot, after: Snapshot) -> list[str]:
    """One line per object or field that differs, naming the object path."""
    lines = []
    for path in sorted(before.keys() | after.keys()):
        old, new = before.get(path), after.get(path)
        if old is None or new is None:
            lines.append(f"{path}: {'added' if old is None else 'gone'}")
            continue
        for field in sorted(old.keys() | new.keys()):
            if field == "receivers":
                signals = old.get(field, {}), new.get(field, {})
                assert isinstance(signals[0], dict) and isinstance(signals[1], dict)
                for signal in sorted(signals[0].keys() | signals[1].keys()):
                    a, b = signals[0].get(signal, 0), signals[1].get(signal, 0)
                    if a != b:
                        lines.append(f"{path} {signal}: {a} -> {b} receivers")
            elif old.get(field) != new.get(field):
                lines.append(f"{path} {field}: {old.get(field)} -> {new.get(field)}")
    return lines


RECORDED = ("linux", "win32")
"""Require a platform record on Linux and Windows. Skip other platforms if none
exists."""


def expected_record(path: Path, system: str) -> Snapshot:
    records = read_records(path)
    if system not in records:
        message = f"no wiring record for {system} ({path.name})"
        if system in RECORDED:
            pytest.fail(message)
        pytest.skip(message)
    assert records[system], f"empty wiring record for {system} ({path.name})"
    return records[system]


@pytest.mark.parametrize(("system", "other"), [("linux", "win32"), ("win32", "linux")])
def test_update_preserves_the_other_record(
    tmp_path: Path, system: str, other: str
) -> None:
    path = tmp_path / GOLDEN.name
    idle = {
        "class": "Button",
        "children": 0,
        "filters": [],
        "name": "",
        "receivers": {},
    }
    wired = {
        "class": "Button",
        "children": 1,
        "filters": ["watcher"],
        "name": "save",
        "receivers": {"clicked()": 1},
    }
    before: Snapshot = {"/button": wired, "/old": idle}
    after: Snapshot = {"/button": idle, "/new": wired}
    update_record(path, system, before)
    update_record(path, other, before)
    original = path.read_bytes()
    assert json.loads(original)["shared"] == {
        "/button": wired,
        "/old": {"class": "Button"},
    }
    assert read_records(path) == {system: before, other: before}

    update_record(path, system, after)
    assert read_records(path) == {system: after, other: before}
    update_record(path, system, before)
    assert path.read_bytes() == original


def test_shared_rows_do_not_count_as_a_platform_record(tmp_path: Path) -> None:
    path = tmp_path / GOLDEN.name
    update_record(path, "linux", {"/button": {"children": 1}})
    with pytest.raises(pytest.fail.Exception, match="no wiring record for win32"):
        expected_record(path, "win32")
    with pytest.raises(pytest.skip.Exception, match="no wiring record for darwin"):
        expected_record(path, "darwin")


@pytest.fixture(scope="module")
def golden() -> Snapshot:
    return expected_record(GOLDEN, sys.platform)


@pytest.fixture(scope="module")
def as_is(tmp_path_factory: pytest.TempPathFactory) -> Snapshot:
    """A capture of today's wiring in its own process, on any system."""
    return capture(tmp_path_factory.mktemp("wiring"))


def test_the_wiring_is_today_s(golden: Snapshot, as_is: Snapshot) -> None:
    changed = differences(golden, as_is)
    assert not changed, "\n".join(
        [*changed, "If meant: uv run python -m tests.ui.wiring_snapshot --update"]
    )


@pytest.mark.parametrize(
    ("plant", "change"), [("double", "3 -> 4"), ("drop", "3 -> 0")]
)
def test_a_planted_doubled_or_dropped_connect_fails(
    tmp_path: Path, as_is: Snapshot, plant: str, change: str
) -> None:
    """Against a fresh capture, so it holds on every system, and so it also
    shows two processes give the same record apart from the plant."""
    changed = differences(as_is, capture(tmp_path, plant))
    quits = [line for line in changed if line.startswith(QUIT)]
    assert quits and all(change in line for line in quits), changed
    assert len(changed) == len(quits), changed


CONNECTED = "toggled(bool)"
"""The Quit action's signal the `connect` plant connects: no receivers in
the record (its `triggered` has three, `changed` and `hovered` one)."""


def test_a_new_connection_missing_from_the_record_fails(
    tmp_path: Path, as_is: Snapshot
) -> None:
    """Report a new connection even when the recorded signal had no receivers."""
    quit_row = as_is[QUIT.strip()]
    receivers = quit_row["receivers"]
    assert isinstance(receivers, dict) and CONNECTED not in receivers
    changed = differences(as_is, capture(tmp_path, "connect"))
    assert changed == [f"{QUIT}{CONNECTED}: 0 -> 1 receivers"], changed
