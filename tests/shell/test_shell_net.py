"""Pin startup, Qt signal wiring and shutdown order in `polyglotic_desktop.main`.

- a normal start-to-quit run (identical on three runs);
- Linux start-to-quit (runs in Linux CI);
- a normal run with a second (`beside`) learning store;
- language-change relaunch (`packs.close`, `windows_deleted`, `copy_lock.release`,
  `relaunch_app`);
- the three early exits (`moved_to_applications`, `RestartForLanguage`,
  `NotAgreed`);
- each `--check-*` path (`--check-install`, `--check-capture`, `--check-parity`,
  `--check-tls`, `--check-release`);
- every quit path (tray Quit, closing the last window, a second copy asking the
  first to quit, an update's ordinary and forced restart, Windows' session
  end and Ctrl+C);
- planted faults (a swapped close, a doubled `aboutToQuit` connection, and a
  doubled settings connection) that must each fail the net;
- shutdown order for each quit source, including when
  the running note is removed, and the 3 s limit for a hung part through Qt's
  event loop and Windows' direct session-end callback;
- the freeze watch as `main` installs it, and an improper exit end to end:
  the next start's offer, what it would send, and Report a problem sending
  it only after the learner's yes.

Each scenario executes `polyglotic_desktop.main.main` in a clean offscreen
subprocess against a temporary data folder, sample dictionaries and a local
stand-in server, leaving no global Qt state behind in pytest.
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
import subprocess
import sys
import time
from collections.abc import Iterator
from contextlib import closing
from functools import cache
from pathlib import Path
from typing import Any

# Keep `tests/conftest.py`'s `NEEDS_QT` detector aware that this file runs Qt
# (in offscreen subprocesses) so environments without libGL/libEGL skip it.
import PySide6.QtWidgets  # noqa: F401
import pytest
from tests.shell.probe import read_result
from tests.shell.recorder import (
    ALL_SCENARIOS,
    CONSENT_ID,
    HANG_STARTED,
    HISTORY_TEMPLATE_ENV,
    OTHER_LINE,
    PLANTED,
    QUIT_STARTED,
    SHARED_FIELDS,
    baseline_json,
    make_sample_dictionaries,
    recorder_command,
    seed_data_folder,
)

from polyglotic_desktop.adapters.run_health import QUIT_DEADLINE_SECONDS
from polyglotic_desktop.adapters.sqlite_outbox import VERSION, SqliteOutbox


@cache
def _baseline() -> str:
    # Other journeys import the launcher without comparing lifecycle traces.
    return Path(__file__).with_name("recorded_order.json").read_text(encoding="utf-8")


@pytest.fixture(scope="module", autouse=True)
def lifecycle_history(recording_seed: Path) -> Iterator[None]:
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv(HISTORY_TEMPLATE_ENV, str(recording_seed / "history.db"))
        yield


def load_recorded(payload: str | None = None) -> dict[str, dict[str, Any]]:
    recorded: dict[str, dict[str, Any]] = json.loads(
        _baseline() if payload is None else payload
    )
    for row in recorded.values():
        for field in SHARED_FIELDS:
            if isinstance(source := row.get(field), str):
                row[field] = recorded[source][field].copy()
    return recorded


def record_in_subprocess(
    scenario: str,
    work_dir: Path,
    *,
    record_quit: bool = False,
    fault: str | None = None,
    pack_feed: str | None = None,
) -> dict[str, Any]:
    """Run `tests.shell.recorder` in a fresh offscreen Python subprocess."""
    done, _ = run_recorder(
        scenario, work_dir, record_quit=record_quit, fault=fault, pack_feed=pack_feed
    )
    assert done.returncode == 0, (
        f"recorder failed for {scenario!r} (fault={fault!r}, exit={done.returncode}):\n"
        f"STDOUT:\n{done.stdout[-2000:]}\nSTDERR:\n{done.stderr[-2000:]}"
    )
    return read_result(done.stdout)


def assert_matches_net(
    recorded: dict[str, Any],
    expected: dict[str, Any],
) -> None:
    """Assert a recorded trace matches the committed shell-net baseline."""
    name = expected["scenario"]
    assert recorded["exit_code"] == expected["exit_code"], (
        f"{name}: exit_code mismatch: got {recorded['exit_code']!r}, "
        f"expected {expected['exit_code']!r}"
    )
    assert recorded["start"] == expected["start"], (
        f"{name}: start order mismatch:\n"
        f"  got:      {recorded['start']}\n"
        f"  expected: {expected['start']}"
    )
    assert recorded["stop"] == expected["stop"], (
        f"{name}: stop order mismatch:\n"
        f"  got:      {recorded['stop']}\n"
        f"  expected: {expected['stop']}"
    )
    if "connections" in expected:
        got_conn = recorded.get("connections", {})
        exp_conn = expected["connections"]
        if got_conn != exp_conn:
            diffs = [
                f"  {key}: got {got_conn.get(key)!r}, expected {exp_conn.get(key)!r}"
                for key in sorted(set(got_conn) | set(exp_conn))
                if got_conn.get(key) != exp_conn.get(key)
            ]
            raise AssertionError(f"{name}: connections mismatch:\n" + "\n".join(diffs))
    if "notes" in expected:
        assert recorded.get("notes") == expected["notes"], (
            f"{name}: notes mismatch:\n"
            f"  got:      {recorded.get('notes')}\n"
            f"  expected: {expected['notes']}"
        )
    if "running_note_left" in expected:
        assert recorded.get("running_note_left") == expected["running_note_left"], (
            f"{name}: running note left: got {recorded.get('running_note_left')!r}"
        )


def test_sample_dictionaries_are_independent_and_replace_only_the_samples(
    tmp_path: Path,
) -> None:
    first = make_sample_dictionaries(tmp_path / "first")
    second = make_sample_dictionaries(tmp_path / "second")
    extra = first / "installed.sqlite"
    extra.write_bytes(b"installed pack")
    names = ("cedict.sqlite", "ecdict.sqlite")
    for name in names:
        sample = first / name
        original = sample.read_bytes()
        sample.write_bytes(b"changed")
        assert (second / name).read_bytes() == original
        # An in-place rewrite would also overwrite this other name for the old file.
        (tmp_path / name).hardlink_to(sample)

    assert make_sample_dictionaries(first) == first
    for name in names:
        assert (first / name).read_bytes() == (second / name).read_bytes()
        assert (tmp_path / name).read_bytes() == b"changed"
    assert extra.read_bytes() == b"installed pack"


@pytest.mark.usefixtures("shell_consent")
def test_consent_seed_is_private_and_preserves_existing_outbox(tmp_path: Path) -> None:
    first = tmp_path / "first"
    second = tmp_path / "second"
    path = first / "outbox.sqlite"
    seed_data_folder(first)
    # Check before the adapter can enable WAL or migrate an incomplete seed.
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("PRAGMA journal_mode").fetchone() == ("wal",)
        assert db.execute("PRAGMA user_version").fetchone() == (VERSION,)
    with closing(SqliteOutbox(path)) as outbox:
        choice = outbox.consent()
        assert choice is not None and choice.id == CONSENT_ID
        outbox.save_note("cursor", "saved")

    seed_data_folder(second, with_consent=False)
    assert not (second / "outbox.sqlite").exists()
    seed_data_folder(second)
    with closing(SqliteOutbox(second / "outbox.sqlite")) as other:
        assert other.consent() == choice
        assert other.note("cursor") is None

    seed_data_folder(first)
    with closing(SqliteOutbox(path)) as reopened:
        assert reopened.note("cursor") == "saved"
        assert reopened.consent() == choice


def test_recorded_baseline_covers_all_scenarios() -> None:
    recorded = load_recorded()
    assert tuple(recorded) == ALL_SCENARIOS
    assert baseline_json(recorded) == _baseline()


def test_shared_traces_keep_each_scenarios_own_observations() -> None:
    recorded: dict[str, dict[str, Any]] = {
        "first": {"start": ["open"], "stop": [], "connections": {"quit": 1}},
        "early": {"start": [], "stop": []},
        "changed": {"start": ["open"], "stop": [], "connections": {"quit": 2}},
        "again": {"start": ["open"], "stop": [], "connections": {"quit": 1}},
    }
    loaded = load_recorded(baseline_json(recorded))
    assert loaded == recorded
    loaded["again"]["connections"]["quit"] = 3
    loaded["again"]["start"].append("extra")
    loaded["again"]["stop"].append("close")
    assert loaded["first"] == recorded["first"]


def test_normal_run_is_identical_across_three_runs(tmp_path: Path) -> None:
    """Criterion 0.11: the normal start-to-quit order is identical on three
    independent runs and matches the committed shell-net baseline."""
    expected = load_recorded()["normal_tray_quit"]
    runs = [
        record_in_subprocess(
            "normal_tray_quit", tmp_path / f"run-{index}", record_quit=index == 0
        )
        for index in range(3)
    ]
    assert runs[0] == runs[1] == runs[2]
    assert_matches_net(runs[0], expected)
    _assert_quit(tmp_path / "run-0", runs[0])

    stop = runs[0]["stop"]
    assert stop.index("second_starts.close") < stop.index("timer.resending.stop")
    assert stop.index("pipeline.stop") < stop.index("connection.close")
    assert stop.index("interface.close") < stop.index("store.close")
    assert stop.count("hotkeys.stop") == 1
    assert stop.count("dictation_key.stop") == 1
    assert stop.index("connection.close") < stop.index("outbox.close")
    assert stop.index("outbox.close") < stop.index("learning_store.close")
    assert stop.index("learning_store.close") < stop.index("packs.close")
    assert stop.index("packs.close") < stop.index("windows_deleted")
    # The learner's Quit ends the event loop before the one guarded close.
    assert stop.count("desktop.close") == 1
    assert stop.index("app.exit(0)") < stop.index("desktop.close")


def test_linux_start_to_quit(tmp_path: Path) -> None:
    expected = load_recorded()["linux_start_to_quit"]
    recorded = record_in_subprocess("linux_start_to_quit", tmp_path)
    assert_matches_net(recorded, expected)
    assert recorded["exit_code"] == 0
    assert "packs.close" in recorded["stop"]
    assert "windows_deleted" in recorded["stop"]


def test_normal_run_with_beside_closes_beside_after_primary_and_before_packs(
    tmp_path: Path,
) -> None:
    expected = load_recorded()["normal_with_beside"]
    recorded = record_in_subprocess("normal_with_beside", tmp_path)
    assert_matches_net(recorded, expected)
    stop = recorded["stop"]
    assert (
        stop.index("learning_store.close")
        < stop.index("beside_learning_store_1.close")
        < stop.index("packs.close")
    )


def test_language_relaunch_releases_lock_and_relaunches_after_windows_deleted(
    tmp_path: Path,
) -> None:
    expected = load_recorded()["language_relaunch"]
    recorded = record_in_subprocess("language_relaunch", tmp_path)
    assert_matches_net(recorded, expected)
    stop = recorded["stop"]
    assert (
        stop.index("packs.close")
        < stop.index("windows_deleted")
        < stop.index("copy_lock.release")
        < stop.index("relaunch_app")
    )
    assert stop.count("copy_lock.release") == stop.count("relaunch_app") == 1


@pytest.mark.parametrize(
    "scenario",
    [
        "early_exit_moved_to_applications",
        "early_exit_restart_for_language",
        "early_exit_not_agreed",
    ],
)
def test_early_exits_match_recorded_order(scenario: str, tmp_path: Path) -> None:
    expected = load_recorded()[scenario]
    recorded = record_in_subprocess(scenario, tmp_path)
    assert_matches_net(recorded, expected)


@pytest.mark.parametrize(
    "scenario",
    [
        "check_install",
        "check_capture_non_windows",
        "check_capture_windows",
        "check_parity_non_macos",
        "check_tls",
        "check_release",
    ],
)
def test_check_paths_match_recorded_order(scenario: str, tmp_path: Path) -> None:
    expected = load_recorded()[scenario]
    recorded = record_in_subprocess(scenario, tmp_path)
    assert_matches_net(recorded, expected)


@pytest.mark.parametrize(
    "scenario",
    [
        "quit_close_last_window_with_tray",
        "quit_close_last_window_no_tray_keep",
        "quit_close_last_window_neither",
        "quit_second_copy_asks_quit",
        "quit_second_copy_second_process_show",
        "quit_second_copy_cli_flag",
        "quit_update_restart_linux",
        "quit_update_restart_forced",
    ],
)
def test_quit_paths_match_recorded_order(scenario: str, tmp_path: Path) -> None:
    expected = load_recorded()[scenario]
    recorded = record_in_subprocess(scenario, tmp_path)
    assert_matches_net(recorded, expected)


QUIT_SOURCES = {
    "tray Quit": "normal_tray_quit",
    "closing the last window": "quit_close_last_window_no_tray_quit",
    "Windows session end": "quit_windows_session_end",
    "an update's restart": "quit_update_restart_windows",
    "Ctrl+C": "quit_ctrl_c",
}
ONE_PATH = (
    "interface.close",
    "store.close",
    "connection.close",
    "outbox.close",
    "learning_store.close",
    "packs.close",
    "running_note.finish",
    "windows_deleted",
)
"""The one quit path's parts the net sees, in their order."""
LIMIT_SLACK_SECONDS = 1.5
"""Past the 3 s limit, the time a forced exit may take to end the process
and the test to see it end (seconds): a loaded runner's slowest."""


def run_recorder(
    scenario: str,
    work_dir: Path,
    *,
    hang: str | None = None,
    record_quit: bool = False,
    fault: str | None = None,
    pack_feed: str | None = None,
    timeout: float = 120,
) -> tuple[subprocess.CompletedProcess[str], float]:
    """The recorder as `record_in_subprocess` runs it, for a run that may
    end without writing its trace; and the time it ended."""
    cmd = recorder_command(scenario, work_dir / "run")
    if record_quit:
        cmd.append("--record-quit")
    if fault is not None:
        cmd.extend(["--fault", fault])
    if pack_feed is not None:
        cmd.extend(["--pack-feed", pack_feed])
    if hang is not None:
        cmd.extend(["--hang", hang])
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen")
    done = subprocess.run(
        cmd, env=env, capture_output=True, text=True, timeout=timeout, check=False
    )
    return done, time.time()


def _assert_quit(work: Path, recorded: dict[str, Any]) -> None:
    assert (work / "run" / QUIT_STARTED).exists()
    stop = recorded["stop"]
    places = [stop.index(part) for part in ONE_PATH]
    assert places == sorted(places), stop
    assert stop.count("running_note.finish") == 1
    assert recorded["exit_code"] == 0
    assert not recorded["running_note_left"]


# The repeatability test already checks this path for tray Quit.
@pytest.mark.parametrize(
    "source", [name for name in QUIT_SOURCES if name != "tray Quit"]
)
def test_each_quit_source_takes_the_one_path_and_removes_the_note(
    source: str, tmp_path: Path
) -> None:
    scenario = QUIT_SOURCES[source]
    recorded = record_in_subprocess(scenario, tmp_path, record_quit=True)
    assert_matches_net(recorded, load_recorded()[scenario])
    _assert_quit(tmp_path, recorded)
    if scenario == "quit_windows_session_end":
        # Another app can cancel a shutdown after the query. Close only
        # when Windows says the session ends.
        notes = recorded["notes"]
        assert notes["after_query"] == {"stop": [], "note": True}
        assert notes["after_cancelled_end"] == {"stop": [], "note": True}
        assert notes["note_after_end"] is False
        assert notes["commitDataRequest_receivers"] == 0  # Qt answers yes


@pytest.mark.parametrize("source", ["tray Quit", "Windows session end"])
def test_shutdown_ends_within_the_limit_when_a_part_hangs(
    source: str, tmp_path: Path
) -> None:
    """Qt and Windows' synchronous session end share the quit deadline.

    The other sources reach the same cleanup, covered by their normal quit
    tests. A hung session close must report the stopped part and clear the
    running note before the deadline forces exit.
    """
    done, ended = run_recorder(QUIT_SOURCES[source], tmp_path, hang="connection.close")
    run = tmp_path / "run"
    assert done.returncode == 1, done.stderr[-2000:]
    assert (run / HANG_STARTED).exists()
    began = float((run / QUIT_STARTED).read_text("utf-8"))
    assert ended - began < QUIT_DEADLINE_SECONDS + LIMIT_SLACK_SECONDS
    assert not (run / "data" / "running.json").exists()
    said = (run / "data" / "logs" / "polyglotic.log").read_text("utf-8")
    assert "the 3 second limit ended the app while closing application parts" in said
    timing_lines = [
        line
        for line in said.splitlines()
        if "quit: shutdown callback timings (" in line
    ]
    assert len(timing_lines) == 1, said
    timing = timing_lines[0]
    assert "part=application parts active=" in timing
    assert re.search(r"active=[^;]*close \(\d+\.\d+ ms\)", timing), timing
    assert "; completed=" in timing
    assert "; completed=none" not in timing
    assert "stop_live_controls=" in timing


def details_of(work: Path) -> dict[str, Any]:
    """A run that freezes and quits cleanly (A), then one that crashes (B),
    then the start after (C) that sends B's details: C's notes."""
    a = record_in_subprocess("freeze_traced", work)
    assert a["notes"]["trace_has_blocker"]
    assert a["notes"]["trace_names_its_run"]
    assert not a["running_note_left"]
    done, _ = run_recorder("crash_fatal", work)
    assert done.returncode != 0, "the fault ended the run"
    assert (work / "run" / "data" / "running.json").exists()
    return dict(record_in_subprocess("crash_offer_send", work)["notes"])


def test_an_improper_exit_is_offered_and_sends_that_runs_details_alone(
    tmp_path: Path,
) -> None:
    """After a crash, the next start offers
    to send; See what's sent shows the exact text; Send opens Report a
    problem, which sends that text as its log - B's version, B's own
    records and B's frames, never A's, a library's line, a planted caption,
    the home folder or a run id; nothing before the learner's yes; and the
    start after that offers nothing."""
    notes = details_of(tmp_path)
    assert notes["offer_shown"] and notes["preview_shown"]
    assert notes["sent_before_a_choice"] == []
    preview = notes["preview"]
    assert "in crash_with_fatal_error" in preview  # B's trace
    assert "shell net: run B" in preview  # B's own records
    assert "block_interface_thread" not in preview  # A's trace
    assert "shell net: run A" not in preview  # A's records
    assert PLANTED not in preview
    assert OTHER_LINE not in preview
    assert str(Path.home()).casefold() not in preview.casefold()
    assert "%USERPROFILE%" in preview
    assert "Polyglotic run " not in preview
    assert not re.search(r"\brun [0-9a-f]{16}\b", preview)
    assert notes["report_dialog_shown"]
    assert len(notes["submitted"]) == 1
    sent = notes["submitted"][0]
    assert sent["mode"] == "problem" and "log" in sent["ticked"]
    assert sent["log_text"] == preview
    after = record_in_subprocess("crash_offer_dont_send", tmp_path)["notes"]
    assert not after["offer_shown"]  # once per improper exit
    assert after["submitted"] == []


def test_a_crash_while_the_window_is_built_is_offered_at_the_next_start(
    tmp_path: Path,
) -> None:
    """The running note must precede window construction so the next start
    can offer a crash report even for a fault before the first paint."""
    done, _ = run_recorder("crash_before_paint", tmp_path)
    assert done.returncode != 0, "the fault ended the run"
    assert (tmp_path / "run" / "data" / "running.json").exists()
    notes = record_in_subprocess("crash_offer_dont_send", tmp_path)["notes"]
    assert notes["offer_shown"]
    assert "in crash_with_fatal_error" in notes["preview"]
    assert "shell net: run early" in notes["preview"]


@pytest.mark.parametrize("old_trace", [False, True])
def test_a_required_update_exit_does_not_offer_a_crash_report(
    tmp_path: Path, old_trace: bool
) -> None:
    # Unlike ordinary Restart now, the updater's forced-restart API exits
    # the process before Qt gets to run the close path.
    done = subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "import sys\n"
                "from pathlib import Path\n"
                "from tests.shell import recorder\n"
                "from polyglotic_desktop.adapters.run_health import hard_exit\n"
                "recorder._FakeUpdater.restart_into = lambda *_: hard_exit(0)\n"
                "recorder.run_scenario('quit_update_restart_forced', Path(sys.argv[1]), record_quit=True)"
            ),
            str(tmp_path / "run"),
        ],
        env=dict(os.environ, QT_QPA_PLATFORM="offscreen"),
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert done.returncode == 0, done.stderr[-2000:]
    data = tmp_path / "run" / "data"
    running = data / "running.json"
    assert running.exists()
    assert not (tmp_path / "run" / QUIT_STARTED).exists()
    if old_trace:
        # Model a recovered Windows exception earlier in the old version.
        note = json.loads(running.read_text(encoding="utf-8"))
        note["version"] = "0.1.17"
        running.write_text(json.dumps(note), encoding="utf-8")
        (data / "crashed.json").write_text(
            json.dumps({"at_start": True, "session_id": None}),
            encoding="utf-8",
        )
        (data / "logs" / "crash.log").write_text(
            f"Polyglotic run {note['run_id']}\n"
            "Windows fatal exception: access violation\n"
            '  File "synthetic.py", line 1 in recovered_callback\n',
            encoding="utf-8",
        )
    notes = record_in_subprocess("crash_offer_dont_send", tmp_path)["notes"]
    assert not notes["offer_shown"]
    assert not notes["home_crash_offer_shown"]


@pytest.mark.parametrize("before_paint", [False, True])
def test_clean_quit_after_a_qt_callback_error_does_not_offer_a_crash_report(
    tmp_path: Path,
    before_paint: bool,
) -> None:
    scenario = "crash_recoverable_before_paint" if before_paint else "crash_recoverable"
    recovered = record_in_subprocess(scenario, tmp_path)
    assert recovered["exit_code"] == 0
    assert not recovered["running_note_left"]
    marker = tmp_path / "run" / "data" / "crashed.json"
    noted = json.loads(marker.read_text(encoding="utf-8"))
    assert noted["at_start"] is before_paint
    assert noted["run_id"]
    notes = record_in_subprocess("crash_offer_dont_send", tmp_path)["notes"]
    assert not notes["offer_shown"]
    assert not notes["home_crash_offer_shown"]


@pytest.mark.parametrize(("at_start", "offered"), [(True, True), ("false", False)])
def test_only_an_explicit_start_failure_offers_the_home_report(
    tmp_path: Path, at_start: bool | str, offered: bool
) -> None:
    data = tmp_path / "run" / "data"
    data.mkdir(parents=True)
    (data / "crashed.json").write_text(
        json.dumps({"at_start": at_start, "session_id": None}),
        encoding="utf-8",
    )

    notes = record_in_subprocess("crash_offer_dont_send", tmp_path)["notes"]
    assert notes["home_crash_offer_shown"] is offered
    assert not (data / "crashed.json").exists()


def test_dont_send_sends_nothing(tmp_path: Path) -> None:
    done, _ = run_recorder("crash_fatal", tmp_path)
    assert done.returncode != 0
    notes = record_in_subprocess("crash_offer_dont_send", tmp_path)["notes"]
    assert notes["offer_shown"]
    assert not notes["report_dialog_shown"]
    assert notes["submitted"] == []


def test_planted_swapped_close_fails(tmp_path: Path) -> None:
    expected = load_recorded()["normal_tray_quit"]
    mutated = record_in_subprocess("normal_tray_quit", tmp_path, fault="swapped_close")
    with pytest.raises(AssertionError, match="stop order mismatch"):
        assert_matches_net(mutated, expected)


def test_planted_doubled_about_to_quit_fails(tmp_path: Path) -> None:
    """A duplicate clean-shutdown receiver is caught even though the
    idempotent shutdown correctly prevents a duplicated stop order."""
    expected = load_recorded()["normal_tray_quit"]
    mutated = record_in_subprocess(
        "normal_tray_quit", tmp_path, fault="doubled_about_to_quit"
    )
    assert (
        mutated["connections"]["app.aboutToQuit()"]
        == expected["connections"]["app.aboutToQuit()"] + 1
    )
    assert mutated["stop"] == expected["stop"]
    with pytest.raises(AssertionError, match="connections mismatch"):
        assert_matches_net(mutated, expected)


def test_planted_doubled_connection_fails(tmp_path: Path) -> None:
    """Duplicate connections must fail even when shutdown order is unchanged."""
    expected = load_recorded()["normal_tray_quit"]
    mutated = record_in_subprocess(
        "normal_tray_quit", tmp_path, fault="doubled_connection"
    )
    assert mutated["stop"] == expected["stop"]
    with pytest.raises(AssertionError, match=r"desktop\.settings\.changed\(\)"):
        assert_matches_net(mutated, expected)
