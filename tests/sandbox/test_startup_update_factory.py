"""The normal startup journey through the update composition boundary."""

import gzip
import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from threading import Event, Thread, current_thread

import PySide6.QtWidgets  # noqa: F401 - the subprocesses need the Qt lock
from tests.releases.test_updates import FakeUpdater
from tests.shell.recorder import seed_data_folder
from tests.shell.test_shell_net import record_in_subprocess

from polyglotic_desktop.core.releases.updates import Found
from polyglotic_desktop.ports.updates import Update
from polyglotic_desktop.startup_updates import start_updates


def test_startup_checks_for_updates_before_paint_and_quits(tmp_path: Path) -> None:
    """An injected backend starts before the real window and the app quits cleanly."""
    from tests.shell.test_shell_net import record_in_subprocess

    startup = record_in_subprocess("linux_start_to_quit", tmp_path)
    started = startup["start"]
    grab = startup["notes"]["main_window_grab"]

    assert started.index("updater") < started.index("updates.check")
    assert started.index("updates.check") < started.index("desktop.show_window")
    assert grab["is_null"] is False
    assert (grab["width"], grab["height"]) > (0, 0)
    assert startup["exit_code"] == 0
    assert "updates.at_exit" in startup["stop"]
    assert "windows_deleted" in startup["stop"]


def test_a_legacy_profile_keeps_its_history_and_settings_after_restart(
    tmp_path: Path,
) -> None:
    data = tmp_path / "run" / "data"
    before = {
        "first_run_step": "done",
        "learning": "es",
        "whole_system": False,
        "apps": [],
        "history_enabled": True,
        "history_keep_for": 30,
        "window_theme": "dark",
        "interface_text_size": "normal",
        "spelling_hints": ["saludo"],
    }
    seed_data_folder(data, settings={**before, "changed": sorted(before)})
    # Written by b4eb661adc22, the schema 4 writer before timing was added.
    fixture = Path(__file__).with_name("history-v4.sqlite.fixture.gz")
    (data / "history.db").write_bytes(gzip.decompress(fixture.read_bytes()))

    for starting_size in ("normal", "larger"):
        run = record_in_subprocess("legacy_profile_restart", tmp_path)
        assert run["exit_code"] == 0
        assert not run["running_note_left"]
        assert "windows_deleted" in run["stop"]
        notes = run.get("notes", {})
        assert "legacy_profile" in notes, notes.get("legacy_profile_failure", run)
        seen = notes["legacy_profile"]
        assert seen["starting_size"] == starting_size
        kept = seen["sessions"]["legacy-session"]
        assert kept["title"] == "An earlier lesson"
        assert len(kept["lines"]) == 2
        assert "Buenas tardes" in kept["lines"][0]
        assert "Good afternoon" in kept["lines"][0]
        assert "Hasta manana" in kept["lines"][1]
        assert "See you tomorrow" in kept["lines"][1]
        unmarked = seen["sessions"]["legacy-unmarked"]
        assert unmarked["title"] == "An unmarked lesson"
        assert len(unmarked["lines"]) == 1
        assert "Esta linea se conserva" in unmarked["lines"][0]
        assert "This line is preserved" in unmarked["lines"][0]
        with closing(sqlite3.connect(data / "history.db")) as archive:
            assert archive.execute("PRAGMA user_version").fetchone() == (5,)
            assert archive.execute(
                "SELECT original, translation FROM lines WHERE session_id = ?",
                ("legacy-unmarked",),
            ).fetchall() == [("Esta linea se conserva", "This line is preserved")]
        saved = json.loads((data / "settings.json").read_text(encoding="utf-8"))
        assert saved["interface_text_size"] == "larger"
        assert saved["window_theme"] == before["window_theme"]
        assert saved["history_keep_for"] == before["history_keep_for"]
        assert saved["spelling_hints"] == before["spelling_hints"]


def test_startup_replay_precedes_the_next_check_on_the_updater_thread() -> None:
    timeout = 5
    ready = Update("0.2.0")
    results = iter((None, ready))
    find_started = Event()
    backend_threads: list[Thread] = []

    class ConsecutiveUpdates(FakeUpdater):
        def find(self, channel: str | None, allow_downgrade: bool) -> Update | None:
            backend_threads.append(current_thread())
            find_started.set()
            return next(results)

    startup_cached = Event()
    replay_started = Event()
    check_submitted = Event()
    release_replay = Event()
    replay_finished = Event()
    outcomes: list[tuple[Found, Update | None, Update | None]] = []
    listener_threads: list[Thread] = []

    def listen(found: Found, downloaded: Update | None, held: Update | None) -> None:
        if found is Found.UP_TO_DATE:
            replay_started.set()
            assert check_submitted.wait(timeout), "the second check was not submitted"
            assert release_replay.wait(timeout), "the first callback was not released"
        outcomes.append((found, downloaded, held))
        listener_threads.append(current_thread())
        if found is Found.UP_TO_DATE:
            replay_finished.set()
        else:
            release_replay.set()

    updates = start_updates(
        store_copy=False,
        feed="unused",
        channel="win-x64-alpha",
        metered=lambda: False,
        apply_on_quit=False,
        make_updater=lambda _feed: ConsecutiveUpdates({}),
    )

    def register() -> None:
        updates.tell(listen)
        release_replay.set()

    try:
        assert find_started.wait(timeout), "the startup check did not start"
        updates.tell(lambda *_: startup_cached.set())
        assert startup_cached.wait(timeout), "the startup outcome was not cached"

        with ThreadPoolExecutor(1) as registrar:
            registered = registrar.submit(register)
            try:
                assert replay_started.wait(timeout), "the startup replay did not start"
                updates.check()
                check_submitted.set()
                # A caller-thread replay blocks registration, so the newer
                # callback runs and releases it before the first can finish.
                assert replay_finished.wait(timeout), "startup replay did not finish"
                registered.result(timeout)
            finally:
                check_submitted.set()
                release_replay.set()
    finally:
        updates.at_exit()

    assert outcomes == [(Found.UP_TO_DATE, None, None), (Found.READY, ready, None)]
    assert listener_threads == backend_threads == [backend_threads[0]] * 2
