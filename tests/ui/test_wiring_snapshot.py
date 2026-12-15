"""Main's Qt wiring at run time (859's N5, S5).

`tests/ui/wiring_snapshot.py` builds the interface offscreen as
`test_main_wiring` does, plus a caption window, a transcript and Settings,
and records every QObject by a stable path: class, name, child count, each
signal's receiver count, event filters and each QTimer's interval, single
shot and state. A split that drops or doubles a `.connect`, loses a timer or
an event filter changes it; renaming a local or moving code does not.
Each capture runs in a fresh process (it needs its own QApplication).
Accept an intended change on the current system with
`uv run python -m tests.ui.wiring_snapshot --update` (Qt lock).
"""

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
"""Systems with a wiring record: Linux's is written on Linux, Windows' on
Windows (the train). Missing on one of these is the bug, not a skip (1995);
only another system (darwin) skips."""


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
    before: Snapshot = {"/button": {"children": 1}, "/timer": {"active": True}}
    after: Snapshot = {"/button": {"children": 0}, "/menu": {"children": 1}}
    update_record(path, system, before)
    update_record(path, other, before)
    original = path.read_bytes()
    assert json.loads(original)["shared"] == before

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
    """1995: one `.connect` on a signal with no receivers recorded is one
    difference, naming the object and the signal."""
    quit_row = as_is[QUIT.strip()]
    receivers = quit_row["receivers"]
    assert isinstance(receivers, dict) and CONNECTED not in receivers
    changed = differences(as_is, capture(tmp_path, "connect"))
    assert changed == [f"{QUIT}{CONNECTED}: 0 -> 1 receivers"], changed
