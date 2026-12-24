"""Listening starts before sync so one launch cannot occupy two server slots.
An idle desktop leaves its listening slot free.
"""

import os
import subprocess
import sys
import time
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Any, cast
from unittest.mock import sentinel

import pytest
from PySide6.QtWidgets import QApplication
from tests.fake_server import FakeServer, wait_until
from tests.shell.probe import read_result, send_result
from tests.test_connection import AT, WORD, App
from tests.test_session import SETTINGS
from tests.ui.fakes import FakeAppList, MemorySettingsStore

from polyglotic_desktop.connection.client import Connection
from polyglotic_desktop.connection.session import ListeningSession
from polyglotic_desktop.core.shared import WordSaved
from polyglotic_desktop.main.listening_control import captioning
from polyglotic_desktop.ui.app import ConnectionState, DesktopApp
from polyglotic_desktop.ui.settings import AppSettings

CHOSEN = AppSettings(whole_system=False, apps=("Web Browser",))
NOTHING = AppSettings(whole_system=False)


class Recording(Connection):
    """A connection that only records what's asked of it, in order."""

    def __init__(self, listening: bool = False) -> None:
        self._test_listening = sentinel.listening if listening else None
        self.calls: list[str] = []

    @property
    def listening(self) -> ListeningSession | None:
        return cast(ListeningSession | None, self._test_listening)

    def start(self) -> None:
        self.calls.append("start")

    def listen(self) -> None:
        self.calls.append("listen")
        self._test_listening = sentinel.listening

    def stop_listening(self) -> None:
        self.calls.append("stop listening")
        self._test_listening = None


def test_listening_is_asked_for_before_the_sync() -> None:
    connection = Recording()
    assert connection.follow_listening(
        captioning(CHOSEN), connection.listen, starting=True
    )
    assert connection.calls == ["listen", "start"]


def test_already_listening_it_isnt_asked_for_again() -> None:
    connection = Recording(listening=True)
    connection.follow_listening(captioning(CHOSEN), connection.listen, starting=True)
    assert connection.calls == ["start"]


def test_with_nothing_chosen_to_caption_only_the_sync() -> None:
    """Nothing picked - no app, not everything the PC plays, not the mic:
    no listening session; `start` syncs learning in a sync session."""
    assert not captioning(NOTHING)
    assert captioning(CHOSEN)
    assert captioning(AppSettings(whole_system=True))
    assert captioning(AppSettings(caption_mic=True))  # the mic alone is captioned
    connection = Recording()
    assert not connection.follow_listening(
        captioning(NOTHING), connection.listen, starting=True
    )
    assert connection.calls == ["start"]


def test_the_session_opens_once_something_is_chosen_and_closes_when_nothing_is() -> (
    None
):
    connection = Recording()
    connection.follow_listening(captioning(NOTHING), connection.listen)
    assert connection.calls == []  # any other setting changed: nothing to do
    connection.follow_listening(captioning(CHOSEN), connection.listen)
    assert connection.calls == ["listen", "start"]
    both = AppSettings(whole_system=False, apps=("Web Browser",), caption_mic=True)
    connection.follow_listening(captioning(both), connection.listen)
    assert connection.calls == ["listen", "start"]  # already listening
    connection.follow_listening(captioning(NOTHING), connection.listen)
    assert connection.calls == ["listen", "start", "stop listening"]


def test_dictation_opens_a_session_while_it_needs_one_and_lets_it_go() -> None:
    """A dictation-only session closes when dictation finishes."""
    connection = Recording()
    dictating = True
    connection.follow_listening(
        captioning(NOTHING, dictating=dictating), connection.listen
    )
    assert connection.calls == ["listen", "start"]
    connection.follow_listening(
        captioning(NOTHING, dictating=dictating), connection.listen
    )
    assert connection.calls == ["listen", "start"]  # a setting changed meanwhile
    dictating = False
    connection.follow_listening(
        captioning(NOTHING, dictating=dictating), connection.listen
    )
    assert connection.calls == ["listen", "start", "stop listening"]
    # captioning, dictation letting go changes nothing
    connection.follow_listening(captioning(CHOSEN), connection.listen)
    connection.follow_listening(
        captioning(CHOSEN, dictating=dictating), connection.listen
    )
    assert connection.calls[-1] == "start"


def test_a_session_opened_by_picking_an_app_says_connecting_at_once(
    qapp: QApplication,
) -> None:
    """Clear Stopped as soon as a source is added."""
    desktop = DesktopApp(
        MemorySettingsStore({"whole_system": False}), None, FakeAppList()
    )
    connection = Recording()
    desktop.set_connection(ConnectionState.STOPPED)  # the last app went
    connection.follow_listening(
        captioning(CHOSEN), connection.listen, opened=desktop.source_listening_opened
    )
    assert desktop.connection is ConnectionState.CONNECTING
    connection = Recording()
    desktop.set_connection(ConnectionState.SIGN_IN_NEEDED)  # says what's needed
    connection.follow_listening(
        captioning(CHOSEN), connection.listen, opened=desktop.source_listening_opened
    )
    assert desktop.connection is ConnectionState.SIGN_IN_NEEDED
    desktop.close()


def test_only_the_listening_session_opens_and_it_syncs(server: FakeServer) -> None:
    """Against a stand-in server: one session, `listen`, never a `sync` -
    and what waited goes out on it, learning synced."""
    app = App(server.url)
    app.exchange.choose_consent(usage=False, crashes=False, exposures=False)
    app.exchange.learning(WordSaved(WORD, AT))

    def listen() -> None:
        app.connection.start_listening(SETTINGS, app.speech.take)

    app.connection.follow_listening(captioning(CHOSEN), listen, starting=True)

    wait_until(lambda: "learning_sync" in server.types())
    time.sleep(0.3)  # a sync session, had one been started, would be here by now
    assert [hello["purpose"] for hello in server.hellos] == ["listen"]
    assert server.connections == 1
    assert {"consent", "learning", "learning_sync"} <= set(server.types())
    app.connection.close()


def test_nothing_chosen_only_a_sync_session_opens(server: FakeServer) -> None:
    """A paused start sends waiting data and syncs learning in one short
    session without taking a listening slot."""
    app = App(server.url)
    app.exchange.choose_consent(usage=False, crashes=False, exposures=False)
    app.exchange.learning(WordSaved(WORD, AT))

    def listen() -> None:
        app.connection.start_listening(SETTINGS, app.speech.take)

    try:
        assert not app.connection.follow_listening(
            captioning(NOTHING), listen, starting=True
        )

        wait_until(lambda: bool(server.app_closes))
        wait_until(lambda: app.connection.idle)
        assert app.connection.listening is None
        assert [hello["purpose"] for hello in server.hellos] == ["sync"]
        assert server.connections == 1
        assert server.app_closes == [1000]
        assert server.types() == ["consent", "learning", "learning_sync"]
        assert not app.exchange.has_waiting()
    finally:
        app.connection.close()


_FIRST = [
    "boot",
    "copy_lock.take",
    "crash_trace.start",
    "QApplication.init",
    "store.init",
    "outbox.init",
    "first window",
    "learning_store.init",
]
_EARLY = ["learning_store.close", "outbox.close", "store.close"]
_LAUNCHES = {
    "diagnostic": ["boot", "check_release.feed", "exit 0"],
    "second": ["boot", "copy_lock.take", "asked to show", "exit 0"],
    "refusal": [*_FIRST, "refuse", *_EARLY, "running_note.finish", "returned"],
    "restart": [
        *_FIRST,
        "change language",
        *_EARLY,
        "windows_deleted",
        "copy_lock.release",
        "running_note.finish",
        "relaunch_app",
        "returned",
    ],
    "normal": [
        *_FIRST,
        "new_interface",
        "desktop.show_window",
        "first_paint",
        "shown",
        "refresh",
        "what's new",
        "recording",
        "pipeline.init",
        "listener.init",
        "connection.init",
        "capture",
        "auth.start",
        "app.exec",
        "answered",
        "app.exit(0)",
        "pipeline.stop",
        "interface.close",
        "store.close",
        "connection.close",
        "outbox.close",
        "learning_store.close",
        "packs.close",
        "running_note.finish",
        "windows_deleted",
        "exit 0",
    ],
}


@pytest.mark.parametrize("case", _LAUNCHES)
def test_diagnostics_and_normal_start_keep_the_paint_boundary(
    case: str, tmp_path: Path
) -> None:
    # Each real launch owns QApplication, process hooks and a private profile.
    from tests.shell.recorder import prepare_dictionaries

    if case not in {"diagnostic", "second"}:
        prepare_dictionaries(case, tmp_path)
    child = subprocess.run(
        [sys.executable, "-m", "tests.ui.test_main_start", case, str(tmp_path)],
        env=dict(os.environ, QT_QPA_PLATFORM="offscreen", ORT_DISABLE_TELEMETRY="1"),
        capture_output=True,
        text=True,
        timeout=70,
        check=False,
    )
    assert child.returncode == 0, child.stderr[-2000:]
    assert read_result(child.stdout)["events"] == _LAUNCHES[case]


def _record_launch(case: str, work: Path) -> None:
    from PySide6.QtCore import QTimer
    from tests.shell import recorder

    import polyglotic_desktop.main.auth as auth_module
    import polyglotic_desktop.main.boot as boot_module
    import polyglotic_desktop.main.capture_setup as capture
    import polyglotic_desktop.main.first_window as first
    import polyglotic_desktop.main.recording_setup as recording
    from polyglotic_desktop import main
    from polyglotic_desktop.adapters.sqlite_outbox import SqliteOutbox
    from polyglotic_desktop.dialog_widgets import asked
    from polyglotic_desktop.perf import start_parts
    from polyglotic_desktop.ui import one_copy

    milestones = {event for path in _LAUNCHES.values() for event in path}
    events: list[str] = []

    class Trace(recorder.EventLog):
        def record(self, name: str, *, phase: str | None = None) -> None:
            if name in milestones:
                events.append(name)
            super().record(name, phase=phase)

    log = Trace()
    state: dict[str, Any] = {}
    patch = pytest.MonkeyPatch()
    data = work / "data"
    system = recorder._make_os_adapters(main, log, data, lock_held=case == "second")
    patch.setattr(boot_module, "os_adapters", lambda: system)
    recorder.use_memory_stores(main)

    def quit_from_tray(_app: QApplication) -> None:
        log.record("answered")
        state["desktop"].quit.trigger()

    recorder._install_main_wrappers(
        main,
        log,
        state,
        fake_updater=recorder._FakeUpdater(log, installed=False),
        on_linux_override=False,
        tray_available=True,
        on_exec=quit_from_tray,
    )
    recorder._install_run_health_wrappers(main, log, state, None, short_freeze=False)

    def observe(name: str, call: Callable[..., Any]) -> Callable[..., Any]:
        def measured(*args: Any, **kwargs: Any) -> Any:
            log.record(name)
            return call(*args, **kwargs)

        return measured

    done = start_parts.done

    def mark(part: str) -> None:
        if part == "first_paint":
            log.record(part)
        done(part)

    def show(
        prepared: boot_module.Boot, shown: Callable[[], None], **kwargs: Any
    ) -> first.FirstWindow | None:
        log.record("first window")
        opened = first.show_first_window(prepared, observe("shown", shown), **kwargs)
        if opened is not None:
            interface = opened.interface
            interface.refresh_recent_sessions = observe(
                "refresh", interface.refresh_recent_sessions
            )
            # A launch-specific observer installed as late as the first paint.
            patch.setattr(
                main, "show_whats_new", observe("what's new", main.show_whats_new)
            )
        return opened

    wire = auth_module.wire_auth

    def observe_auth(*args: Any, **kwargs: Any) -> auth_module.Auth:
        wired = wire(*args, **kwargs)
        return replace(wired, start=observe("auth.start", wired.start))

    patch.setattr(main, "prepare_start", observe("boot", boot_module.prepare_start))
    patch.setattr(main, "show_first_window", show)
    patch.setattr(start_parts, "done", mark)
    patch.setattr(
        recording, "setup_recording", observe("recording", recording.setup_recording)
    )
    patch.setattr(capture, "start_capture", observe("capture", capture.start_capture))
    patch.setattr(auth_module, "wire_auth", observe_auth)

    def answer(dialog: Any, back: Any, with_back: bool) -> int:
        if case == "restart":
            assert isinstance(dialog, first.LanguagePicker)
            log.record("change language")
            dialog.choose("de")
            QTimer.singleShot(0, dialog.ok.click)
        else:
            assert isinstance(dialog, first.ConsentDialog)
            log.record("refuse")
            QTimer.singleShot(0, dialog.reject)
        return asked(dialog, back, with_back)

    argv = ["--data", str(data), "--dictionaries", str(work / "dictionaries")]
    server = None
    if case == "diagnostic":
        recorder._install_check_network_standins(main, log)
        argv += [
            "--check-release",
            str(work / "check.json"),
            "--server",
            "https://api.example",
            "--updates",
            "https://updates.example/",
        ]
    elif case == "second":
        patch.setattr(
            one_copy, "ask_to_show", observe("asked to show", lambda *_: True)
        )
    elif case in {"refusal", "restart"}:
        argv += ["--server", "http://127.0.0.1:9"]
        patch.setattr(boot_module, "open_outbox", lambda _: SqliteOutbox(":memory:"))
        patch.setattr(first, "asked", answer)
        if case == "refusal":
            recorder.seed_data_folder(
                data, settings={"first_run_step": "consent"}, with_consent=False
            )
    else:
        recorder.seed_data_folder(
            data,
            settings={
                "learning": "zh",
                "whole_system": False,
                "apps": [],
                "first_run_step": "done",
            },
            with_consent=False,
        )
        server = FakeServer()
        argv += ["--server", server.url]
    try:
        main.main(argv)
        log.record("returned")
    except SystemExit as ended:
        assert ended.code == 0
        log.record("exit 0")
    finally:
        # First-run exits can leave the update worker and trace to process exit.
        if case in {"restart", "refusal"} and "updates" in state:
            state["updates"]._worker.shutdown(wait=True, cancel_futures=True)
        if trace := state.get("crash_trace"):
            trace.stop()
        if server is not None:
            server.stop()
    send_result({"events": events})


if __name__ == "__main__":
    _record_launch(sys.argv[1], Path(sys.argv[2]))
