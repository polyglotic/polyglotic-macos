"""Crash, recovery and acknowledgement through the live Home and tray controls."""

from __future__ import annotations

import json
import shutil
import sys
import time
import traceback
from collections.abc import Callable
from functools import partial
from pathlib import Path
from threading import Event, get_ident
from typing import Any

import numpy as np
import pytest
from PySide6.QtCore import QPointF, Qt, QTimer
from PySide6.QtGui import QEnterEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (
    QApplication,
    QLabel,
    QMessageBox,
    QPushButton,
    QToolButton,
)
from tests.shell import recorder
from tests.shell.probe import read_result, run_probe, send_result
from tests.shell.recording_schemas import clip_schema, learning_schema
from tests.shell.test_live_retention import OTHER, PLAYER, choose
from tests.shell.test_recording_retention_quit import PCM, _wait_for
from tests.ui_next.history_delete import confirm_delete

import polyglotic_desktop.main.capture_setup as capture_module
import polyglotic_desktop.main.session_retention as live_retention
from polyglotic_desktop.adapters.run_health import CleanShutdown, hard_exit
from polyglotic_desktop.adapters.sqlite_history import SqliteHistory
from polyglotic_desktop.connection.reconnect import LISTENING_MOVED
from polyglotic_desktop.core.history import KeepFor
from polyglotic_desktop.core.learning.lookups import LookupContext
from polyglotic_desktop.core.listening.timing import VAD_SAMPLE_RATE
from polyglotic_desktop.platform.clip_recorder import ClipRecorder
from polyglotic_desktop.platform.clip_store import ClipStore
from polyglotic_desktop.platform.session_audio import SessionAudio, SessionAudioWriter
from polyglotic_desktop.ports.capture import PlayingApp, SourceCategory
from polyglotic_desktop.ports.clips import ClipMode
from polyglotic_desktop.ports.history import HistoryDeleteError
from polyglotic_desktop.ui.app import ConnectionState
from polyglotic_desktop.ui_next.end_session import EndSessionCard
from polyglotic_desktop.ui_next.kit.toast import current_toast
from polyglotic_desktop.ui_next.views.caption_window import END_CARD_SEC

BURST = np.tile(PCM.astype(np.float32) / 32768, 12)
ABRUPT_EXIT = 73
PLAYER_KNOWN = "Synthetic Video"
SAVE_LEARNING = {"crash", "crash-undo", "quit-keep", "quit-discard"}
EXCLUSION_EDITS = {
    "exclude-home": (),
    "exclude-settings": (PLAYER,),
    "remove-exclusion": (PLAYER, OTHER),
    "check-exclusion": (OTHER,),
}


def _press_record(window) -> None:
    point = QPointF(window.width() // 2, 25)
    global_point = QPointF(window.mapToGlobal(point.toPoint()))
    QApplication.sendEvent(window, QEnterEvent(point, point, global_point))
    _wait_for(window.record_button.isVisible, "Record did not appear")
    if not window.record_button.isChecked():
        QTest.mouseClick(window.record_button, Qt.MouseButton.LeftButton)
    assert window.record_button.isChecked()


def _expire_cards(*windows) -> None:
    # Advance the actual single-shot timers after the click. Both cards
    # must finish so a stray deletion of the neighbour is observable.
    for window in windows:
        card = window.findChild(EndSessionCard)
        assert card is not None and card._timer.isActive()
        card._timer.setInterval(0)
    _wait_for(
        lambda: all(window.findChild(EndSessionCard) is None for window in windows),
        "Session cards did not close",
    )


def _recording_files(data: Path, session: str) -> dict[str, Path]:
    return {
        path.name: path
        for path in (data / "session-recordings" / session).glob("*")
        if path.is_file()
    }


def _recording_bytes(data: Path, session: str) -> dict[str, bytes]:
    # Only the Undo snapshots need to detect changes inside an existing file.
    return {
        name: path.read_bytes()
        for name, path in _recording_files(data, session).items()
    }


def _play_session(clips: ClipRecorder, session: str) -> bytes:
    assert clips.session_audio is not None
    audio = clips.session_audio.recorded_session(session)
    assert audio is not None, f"session recording vanished: {session}"
    chunks = list(audio.playback(0, Event(), lambda _: None))
    assert {rate for _, rate in chunks} == {VAD_SAMPLE_RATE}
    pcm = b"".join(chunk for chunk, _ in chunks)
    assert len(pcm) >= PCM.nbytes
    return pcm


def _callback_name(step: Callable[[], None]) -> str:
    if isinstance(step, partial):
        return f"partial({_callback_name(step.func)})"
    owner = getattr(step, "__self__", None)
    name = getattr(step, "__name__", None)
    if owner is not None and name:
        return f"{type(owner).__name__}.{name}"
    return getattr(step, "__qualname__", None) or repr(step)


def probe(
    work: Path, case: str, *, reopened: bool, identities: dict[str, Any], abrupt: bool
) -> None:
    seed = recorder.seed_data_folder
    install_wrappers = recorder._install_main_wrappers
    make_server = recorder.FakeServer
    make_clips = ClipRecorder.__init__
    make_shutdown = CleanShutdown.__init__
    set_kept = SqliteHistory.set_session_kept
    discard_clip = ClipStore.discard_session
    servers: list[recorder.FakeServer] = []
    recordings: list[ClipRecorder] = []
    errors: list[Exception] = []
    prompts: list[str] = []
    keep_attempts: list[str] = []
    io_threads: dict[str, set[int]] = {}
    caption_thread = get_ident()
    data = work / "data"

    def remember(**values: Any) -> None:
        identities.update(values)
        # Publish before arming the fault. The child must still exit at the
        # exact crash boundary, even when it is on the audio worker.
        if abrupt:
            send_result(identities)

    two_apps = case in EXCLUSION_EDITS or case in {
        "crash",
        "crash-undo",
        "mixed",
        "mixed-once",
        "mixed-cross-delete",
        "mixed-keep-neighbor",
        "deadline-two-apps",
        "quit-keep",
        "quit-discard",
    }
    two_apps = two_apps or case in {
        "desk-card-failure",
        "never-before-play-set",
        "never-before-play-use",
        "never-before-play-check",
        "absent-excluded-record",
        "known-name-stops-record",
        "excluded-sqlite-crash",
        "mid-session-unexclude-record",
    }
    whole_system = case in {"non-app-whole-system", "non-app-stored-keys"}
    everything_else = case == "non-app-everything-else"
    replay_entered, release_replay = Event(), Event()
    crash_armed = Event()
    left = Event()
    if case in {
        "never-before-play-set",
        "absent-excluded-record",
        "known-name-stops-record",
        "excluded-sqlite-crash",
    }:
        left.set()
    ask = case.startswith("quit-") or case == "keep-failure"
    initial_excluded = (
        [PLAYER]
        if case == "absent-excluded-record"
        else [PLAYER_KNOWN]
        if case in {"known-name-stops-record", "excluded-sqlite-crash"}
        else ["system", "everything_else"]
        if case == "non-app-stored-keys"
        else []
    )

    checking_restart = (
        reopened
        and case not in EXCLUSION_EDITS
        and case not in {"excluded-record", "desk-away", "never-before-play-use"}
    )
    save_learning = case in SAVE_LEARNING

    def seed_profile(path, *, settings=None, **kwargs) -> None:
        if not reopened:
            seed(
                path,
                settings={
                    **(settings or {}),
                    "apps": []
                    if whole_system
                    else ([PLAYER, OTHER] if two_apps else [PLAYER]),
                    "audio_clipping": True,
                    "audio_clip_notice_seen": True,
                    "everything_else": everything_else,
                    "history_enabled": True,
                    "history_keep_for": (KeepFor.ASK if ask else KeepFor.FOREVER).value,
                    **(
                        {"history_never_keep_from": initial_excluded}
                        if initial_excluded
                        else {}
                    ),
                    "kept_session_notice_shown": True,
                    "source_chosen": True,
                    "whole_system": whole_system,
                },
                **kwargs,
            )

    def playing_apps(_self) -> list[PlayingApp]:
        if left.is_set():
            return [PlayingApp(102, OTHER, True, SourceCategory.MUSIC)]
        known = (
            PLAYER_KNOWN
            if case in {"known-name-stops-record", "excluded-sqlite-crash"}
            else None
        )
        return [
            PlayingApp(101, PLAYER, True, SourceCategory.BROWSER, known),
            PlayingApp(102, OTHER, True, SourceCategory.MUSIC),
        ]

    def observe_server():
        server = make_server()
        servers.append(server)
        return server

    def observe_clips(self, *args, **kwargs) -> None:
        make_clips(self, *args, **kwargs)
        recordings.append(self)

    def observe_shutdown(self, steps, *args, before_force_exit=None, **kwargs) -> None:
        completed: list[tuple[str, float]] = []
        active: list[tuple[str, float] | None] = [None]

        def wrap_step(part: str, step: Callable[[], None]):
            label = f"{part}:{_callback_name(step)}"

            def run_step() -> None:
                started = time.monotonic()
                active[0] = (label, started)
                try:
                    step()
                finally:
                    completed.append((label, (time.monotonic() - started) * 1000))
                    active[0] = None

            return (part, run_step)

        def report_timeout() -> None:
            current = active[0]
            current_text = (
                f"{current[0]} ({(time.monotonic() - current[1]) * 1000:.0f} ms)"
                if current is not None
                else "none"
            )
            slowest = ", ".join(
                f"{name}={ms:.0f}ms"
                for name, ms in sorted(
                    completed, key=lambda item: item[1], reverse=True
                )[:5]
            )
            print(
                f"CleanShutdown timeout (case={case}, reopened={reopened}): "
                f"active={current_text}; completed={len(completed)}/{len(steps)}; "
                f"slowest=[{slowest}]",
                file=sys.stderr,
                flush=True,
            )
            if before_force_exit is not None:
                before_force_exit()

        traced = [wrap_step(part, step) for part, step in steps]
        make_shutdown(self, traced, *args, before_force_exit=report_timeout, **kwargs)

    def watch_io(owner, name):
        method = getattr(owner, name)

        def observed(*args, **kwargs):
            if name != "__init__" or kwargs.get("existing"):
                io_threads.setdefault(f"{owner.__name__}.{name}", set()).add(
                    get_ident()
                )
            return method(*args, **kwargs)

        return observed

    def fail_first_keep(self, session: str) -> bool:
        keep_attempts.append(session)
        if len(keep_attempts) == 1:
            raise OSError("synthetic failed History commit")
        return set_kept(self, session)

    def interrupt_before_clip_cleanup(self, session: str) -> None:
        if (
            crash_armed.is_set()
            and not errors
            and identities
            and session == identities["a"]
        ):
            hard_exit(ABRUPT_EXIT)
        discard_clip(self, session)

    def install(main_mod, log, state, *, on_exec, **kwargs) -> None:
        # Exercise the production scan and queued delivery. The poll interval
        # is unrelated to whether a changed app list enforces the exclusion.
        if case in {
            "absent-excluded-record",
            "known-name-stops-record",
            "excluded-sqlite-crash",
            "desk-away",
        }:
            patch.setattr(capture_module, "APP_CHECK_MS", 150)

        def answer_quit() -> None:
            modal = QApplication.activeModalWidget()
            if not isinstance(modal, QMessageBox):
                return
            prompts.append(modal.objectName())
            role = (
                QMessageBox.ButtonRole.DestructiveRole
                if case == "quit-discard"
                else QMessageBox.ButtonRole.AcceptRole
            )
            for button in modal.buttons():
                if modal.buttonRole(button) is role:
                    button.click()
                    return
            modal.reject()

        def exercise(app) -> None:
            try:
                run(state)
            except Exception as error:  # noqa: BLE001 - errors must leave the Qt callback
                errors.append(error)
            finally:
                QTimer.singleShot(100, answer_quit)
                on_exec(app)

        install_wrappers(main_mod, log, state, on_exec=exercise, **kwargs)

    def run(state) -> None:
        desktop = state["desktop"]
        interface = state["interface"]
        hub = interface.hub
        archive = interface.history_archive
        history = interface.history
        assert archive is not None and history is not None
        (clips,) = recordings
        (server,) = servers
        if checking_restart:
            if case == "excluded-sqlite-crash":
                excluded_id = identities["excluded"]
                second_now = interface.windows.windows.get(OTHER)
                neighbor_now = (
                    history.session_id_for(second_now.source)
                    if second_now is not None
                    else None
                )
                recordings_root = data / "session-recordings"
                assert not (recordings_root / excluded_id).exists(), (
                    f"Excluded recording directory survived crash: {excluded_id}"
                )
                remaining_files = (
                    sorted(
                        str(path.relative_to(recordings_root))
                        for path in recordings_root.rglob("*")
                        if path.is_file() and path.parent.name != neighbor_now
                    )
                    if recordings_root.exists()
                    else []
                )
                assert remaining_files == [], (
                    "Excluded recording survived SQLite discard failure and crash: "
                    f"{remaining_files!r}"
                )
                return
            ids = identities
            if case == "never-before-play-check":
                desktop.show_window()
                hub.window.go_to("home")
                QApplication.processEvents()
                row = hub.home.picker_card.rows[PLAYER]
                pill = row.findChild(QToolButton, "picker.keep_session")
                assert pill is not None and pill.text() == "Not kept", (
                    f"Home chip after reopen was {pill.text() if pill else None!r}"
                )
                first = interface.windows.windows[PLAYER]
                point = QPointF(first.width() // 2, 25)
                QApplication.sendEvent(
                    first,
                    QEnterEvent(
                        point, point, QPointF(first.mapToGlobal(point.toPoint()))
                    ),
                )
                QApplication.processEvents()
                assert not first.record_button.isEnabled()
                assert archive.get_session(ids["a"]) is None
                assert archive.lines_after(ids["a"], None, limit=8) == []
                assert _recording_files(data, ids["a"]) == {}
                assert [s.id for s in archive.list_sessions()] == [ids["b"]]
                return
            if case == "sqlite-undo-retry":
                assert archive.get_session(ids["a"]) is None
                return
            if case == "desk-away-check":
                lines = archive.lines_after(ids["a"], None, limit=8)
                audio_paths = sorted(_recording_files(data, ids["a"]))
                assert archive.get_session(ids["b"]) is not None
                _play_session(clips, ids["b"])
                received = [line.original for line in lines]
                assert (
                    archive.get_session(ids["a"]) is None
                    and not received
                    and not audio_paths
                    and not ids["record"]
                ), (
                    f"Persistently excluded app after leaving capture: retained {received!r}, "
                    f"record started={ids['record']}, session files={audio_paths!r}"
                )
                return
            if case == "desk-card-failure":
                assert archive.get_session(ids["a"]) is not None
                assert archive.get_session(ids["b"]) is None
                assert not _recording_files(data, ids["b"])
                return
            expect_a = case in {
                "crash-undo",
                "keep-failure",
                "undo-quit",
                "deadline-two-apps",
            }
            expect_b = two_apps and case != "quit-discard"
            if case.startswith("undo-ack-"):
                lines = archive.lines_after(ids["a"], None, limit=4)
                assert [(line.number, line.original) for line in lines] == [
                    (1, "我的电脑"),
                    (2, "Second archived caption"),
                ], (
                    f"Home confirmed Undo but restart recovered {len(lines)} of 2 captions"
                )
                pcm: np.ndarray[Any, Any] = np.frombuffer(
                    _play_session(clips, ids["a"]), dtype=np.int16
                )
                voiced = np.count_nonzero(np.abs(pcm.astype(np.int32)) > 500)
                assert voiced > len(BURST) * 1.6, (
                    f"Home confirmed Undo but restart lost the held audio ({voiced} voiced frames)"
                )
                return
            if case == "desk-retry-seal":
                lines = archive.lines_after(ids["a"], None, limit=8)
                assert [(line.number, line.original) for line in lines] == [
                    (1, "我的电脑"),
                    (2, "Second archived caption"),
                ], (
                    f"Retry after one transient seal failure recovered {len(lines)} of 2 captions"
                )
                pcm = np.frombuffer(_play_session(clips, ids["a"]), dtype=np.int16)
                voiced = np.count_nonzero(np.abs(pcm.astype(np.int32)) > 500)
                assert voiced > len(BURST) * 2.4, (
                    f"Retry after seal failure lost the third burst ({voiced} voiced frames)"
                )
                return
            if case == "desk-restart":
                fresh = [
                    line.original
                    for line in archive.lines_after(ids["fresh"], None, limit=9)
                ]
                old = [
                    line.original
                    for line in archive.lines_after(ids["a"], None, limit=9)
                ]
                assert ids["a"] != ids["fresh"], (
                    f"New listening session reused the previous History row; reopened rows contain {old!r}"
                )
                assert old == ["我的电脑", "Old held caption"]
                assert fresh == ["New listening session caption"]
                page = interface.history_page
                assert page is not None
                hub.window.go_to("history")
                page.refresh()
                old_row = next(
                    item
                    for index in range(page.list.count())
                    if (item := page.list.item(index)).data(Qt.ItemDataRole.UserRole)
                    == ids["a"]
                )
                page.list.setCurrentItem(old_row)

                confirm_delete()
                page.tile_actions.delete_button.click()
                _wait_for(
                    lambda: archive.get_session(ids["a"]) is None,
                    "History did not delete the old session",
                )
                assert archive.get_session(ids["fresh"]) is not None
                return
            for name, expected in [("a", expect_a), ("b", expect_b)]:
                if (session := ids.get(name)) is None:
                    continue
                header = archive.get_session(session)
                assert (header is not None) == expected, f"History retention for {name}"
                if expected:
                    assert header is not None
                    assert header.keep or case != "keep-failure"
                    assert archive.lines_after(session, None, limit=4)
                    _play_session(clips, session)
                else:
                    assert archive.lines_after(session, None, limit=4) == []
                    assert _recording_files(data, session) == {}, (
                        f"Discarded recording remained for {name}"
                    )
                    assert clips.store.session_audio(session) is None
            if "word" in ids:
                assert desktop.tools is not None
                vocabulary = desktop.tools.vocabulary
                assert vocabulary.saved_word(ids["word"]) is not None
                assert vocabulary.sentence(ids["sentence"]) is not None
                assert list(clips.store.playback(ids["sentence"]))
            return

        _wait_for(
            lambda: (
                desktop.connection is ConnectionState.LISTENING
                and any(
                    hello.get("purpose", "listen") == "listen"
                    for hello in server.hellos
                )
            ),
            "listener did not start",
        )
        desktop.show_window()
        hub.window.go_to("home")
        QApplication.processEvents()
        if interface.windows.joined_window is not None:
            QTest.mouseClick(hub.home.join, Qt.MouseButton.LeftButton)
            assert interface.windows.joined_window is None
        if case in {
            "non-app-whole-system",
            "non-app-everything-else",
            "non-app-stored-keys",
        }:
            if case == "non-app-stored-keys":
                assert desktop.settings.value.history_never_keep_from == (), (
                    f"Non-app keys were not ignored: {desktop.settings.value.history_never_keep_from!r}"
                )
                hub.open_caption_settings("sessions")
                QApplication.processEvents()
                chips = [
                    button.text()
                    for button in hub.settings.findChildren(
                        QToolButton, "settings.never_keep.remove"
                    )
                    if button.isVisible()
                ]
                assert chips == [], f"Settings showed raw non-app chips: {chips!r}"
                return
            row_key = "system" if case == "non-app-whole-system" else "everything_else"
            row = hub.home.picker_card.rows[row_key]
            pill = row.findChild(QToolButton, "picker.keep_session")
            assert pill is not None
            menu = pill.menu()
            assert menu is not None
            menu.popup(pill.mapToGlobal(pill.rect().bottomLeft()))
            QApplication.processEvents()
            actions = [action.text() for action in menu.actions()]
            menu.close()
            assert not any(
                text.startswith("Never keep sessions from ") for text in actions
            ), f"Non-app row {row_key!r} offered Never keep: {actions!r}"
            assert desktop.settings.value.history_never_keep_from == ()
            if case == "non-app-everything-else":
                app_row = hub.home.picker_card.rows[PLAYER]
                app_pill = app_row.findChild(QToolButton, "picker.keep_session")
                assert app_pill is not None and app_pill.menu() is not None
                app_pill.menu().popup(
                    app_pill.mapToGlobal(app_pill.rect().bottomLeft())
                )
                QApplication.processEvents()
                app_actions = [action.text() for action in app_pill.menu().actions()]
                app_pill.menu().close()
                assert any(
                    text.startswith("Never keep sessions from ") for text in app_actions
                ), (
                    f"Named app row beside everything_else omitted Never keep: {app_actions!r}"
                )
            return
        windows = interface.windows.windows
        first = windows[PLAYER]
        second = windows.get(OTHER)

        def publish(window, key: str, original: str):
            server.send_to_all(
                {
                    "type": "caption_update",
                    "caption_id": key,
                    "source_id": str(window.source),
                    "kind": "finished",
                    "language": "zh",
                    "languages_heard": ["zh"],
                    "clauses": [{"original": original}],
                }
            )
            _wait_for(
                lambda: any(
                    line.caption_id == key for line in window.canvas.lines_in_view()
                ),
                f"{key} was not displayed",
            )
            assert history.recorder.flush()
            return history.line_for(key)

        if case in EXCLUSION_EDITS:
            excluded = EXCLUSION_EDITS[case]
            assert desktop.settings.value.audio_clipping
            assert desktop.settings.value.history_keep_for == KeepFor.FOREVER.value
            assert desktop.settings.value.history_never_keep_from == excluded
            for key, window in ((PLAYER, first), (OTHER, second)):
                row = hub.home.picker_card.rows[key]
                pill = row.findChild(QToolButton, "picker.keep_session")
                assert (pill.text() == "Not kept") == (key in excluded)
                assert (publish(window, key, "New session") is None) == (
                    key in excluded
                )
            hub.open_caption_settings("sessions")
            remove = {
                button.text().removesuffix(" ×"): button
                for button in hub.settings.findChildren(
                    QToolButton, "settings.never_keep.remove"
                )
                if button.isVisible()
            }
            assert set(remove) == set(excluded)
            if case == "exclude-home":
                hub.window.go_to("home")
                row = hub.home.picker_card.rows[PLAYER]
                pill = row.findChild(QToolButton, "picker.keep_session")
                choose(pill, f"Never keep sessions from {row.row.label}")
            elif case == "exclude-settings":
                add = hub.settings.findChild(QToolButton, "settings.never_keep.add")
                choose(add, OTHER)
            elif case == "remove-exclusion":
                QTest.mouseClick(remove[PLAYER], Qt.MouseButton.LeftButton)
            return

        if case == "never-before-play-set":
            assert desktop.settings.value.history_never_keep_from == ()
            row = hub.home.picker_card.rows[PLAYER]
            pill = row.findChild(QToolButton, "picker.keep_session")
            assert pill is not None
            choose(pill, f"Never keep sessions from {row.row.label}")
            assert desktop.settings.value.history_never_keep_from == (PLAYER,), (
                f"Expected ({PLAYER!r},), saved "
                f"{desktop.settings.value.history_never_keep_from!r}"
            )
            assert pill.text() == "Not kept"
            return
        if case == "never-before-play-use":
            assert desktop.settings.value.history_never_keep_from == (PLAYER,)
            row = hub.home.picker_card.rows[PLAYER]
            pill = row.findChild(QToolButton, "picker.keep_session")
            assert pill is not None and pill.text() == "Not kept"
            point = QPointF(first.width() // 2, 25)
            QApplication.sendEvent(
                first,
                QEnterEvent(point, point, QPointF(first.mapToGlobal(point.toPoint()))),
            )
            QApplication.processEvents()
            assert not first.record_button.isEnabled()
            assert publish(first, "never-before-play", "Excluded after launch") is None
            clips.frame(first.source, clips.clock(), BURST)
            clips.drain()
            assert second is not None
            ref_b = publish(second, "never-before-play-b", "Eligible neighbor")
            assert ref_b is not None
            remember(a=history.session_id_for(first.source), b=ref_b.session_id)
            return

        def _visible_keep_pill(key: str) -> QToolButton | None:
            row = hub.home.picker_card.rows.get(key)
            if row is None:
                return None
            pill = row.findChild(QToolButton, "picker.keep_session")
            return pill if pill is not None and pill.isVisible() else None

        def set_playing(playing: bool) -> None:
            if playing:
                left.clear()
            else:
                left.set()
            expected = {PLAYER, OTHER} if playing else {OTHER}
            # The worker can answer before Qt applies its result. Check the
            # list consumed by the UI, including the positive control app.
            _wait_for(
                lambda: {app.name for app in desktop.apps.playing_apps()} == expected,
                f"Capture did not report the changed app list {expected}",
            )

        if case == "absent-excluded-record":
            assert desktop.settings.value.history_never_keep_from == (PLAYER,)
            _wait_for(
                lambda: _visible_keep_pill(PLAYER) is not None,
                "Home retention chip did not appear for excluded app absent at launch",
            )
            row = hub.home.picker_card.rows[PLAYER]
            pill = row.findChild(QToolButton, "picker.keep_session")
            assert (
                pill is not None and pill.isVisible() and pill.text() == "Not kept"
            ), f"Excluded app absent at launch showed {pill.text() if pill else None!r}"
            point = QPointF(first.width() // 2, 25)
            QApplication.sendEvent(
                first,
                QEnterEvent(point, point, QPointF(first.mapToGlobal(point.toPoint()))),
            )
            _wait_for(first.record_button.isVisible, "Record did not appear")
            assert not first.record_button.isEnabled(), (
                "Record was enabled for an excluded app absent at launch"
            )
            assert first.record_button.toolTip() == EndSessionCard.never_keep_reason()
            set_playing(True)
            clips.frame(first.source, clips.clock(), BURST)
            clips.drain()
            assert clips.mode(first.source) is None
            assert not first.record_button.isEnabled()
            assert first.record_button.toolTip() == EndSessionCard.never_keep_reason()
            recordings_root = data / "session-recordings"
            neighbor_session = (
                history.session_id_for(second.source) if second is not None else None
            )
            written = (
                [
                    p.name
                    for p in recordings_root.rglob("*")
                    if p.is_file()
                    and p.suffix in {".opus", ".json"}
                    and p.parent.name != neighbor_session
                ]
                if recordings_root.exists()
                else []
            )
            assert written == [], f"Excluded app wrote recording files: {written!r}"
            return
        if case == "known-name-stops-record":
            assert desktop.settings.value.history_never_keep_from == (PLAYER_KNOWN,)
            _press_record(first)
            assert clips.mode(first.source) == ClipMode.SESSION
            set_playing(True)
            QApplication.processEvents()
            clips.frame(first.source, clips.clock(), BURST)
            clips.drain()
            assert history.recorder.flush()
            assert clips.mode(first.source) is None, (
                f"Active session recording kept running: mode={clips.mode(first.source)!r}"
            )
            assert not first.record_button.isChecked()
            assert not first.record_button.isEnabled()
            assert first.record_button.toolTip() == EndSessionCard.never_keep_reason()
            recordings_root = data / "session-recordings"
            neighbor_session = (
                history.session_id_for(second.source) if second is not None else None
            )
            written = (
                [
                    p.name
                    for p in recordings_root.rglob("*")
                    if p.is_file()
                    and p.suffix in {".opus", ".json"}
                    and p.parent.name != neighbor_session
                ]
                if recordings_root.exists()
                else []
            )
            assert written == [], (
                f"Excluded app left recording files on disk: {written!r}"
            )
            return
        if case == "excluded-sqlite-crash":
            assert desktop.settings.value.history_never_keep_from == (PLAYER_KNOWN,)
            _press_record(first)
            assert clips.mode(first.source) == ClipMode.SESSION
            excluded_id = history.session_id_for(first.source)
            remember(excluded=excluded_id)
            clips.frame(first.source, clips.clock(), np.tile(BURST, 2))
            clips.drain()
            recordings_root = data / "session-recordings"
            excluded_dir = recordings_root / excluded_id
            before_files = (
                [
                    p.name
                    for p in excluded_dir.rglob("*")
                    if p.is_file() and p.suffix in {".opus", ".json"}
                ]
                if excluded_dir.exists()
                else []
            )
            assert any(name.endswith(".opus") for name in before_files)
            assert any(name.endswith(".json") for name in before_files)
            set_playing(True)
            QApplication.processEvents()
            assert history.recorder.flush()
            clips.drain()
            hard_exit(ABRUPT_EXIT)
        if case == "mid-session-unexclude-record":
            ref = publish(first, "unexclude-cap1", "Before exclude")
            assert ref is not None
            row = hub.home.picker_card.rows[PLAYER]
            pill = row.findChild(QToolButton, "picker.keep_session")
            assert pill is not None
            choose(pill, f"Never keep sessions from {row.row.label}")
            QApplication.processEvents()
            assert history.recorder.flush()
            assert not history.can_record_live(first.source)
            assert not first.record_button.isEnabled()
            hub.open_caption_settings("sessions")
            remove_btn = hub.settings.findChild(
                QToolButton, "settings.never_keep.remove"
            )
            assert remove_btn is not None
            QTest.mouseClick(remove_btn, Qt.MouseButton.LeftButton)
            QApplication.processEvents()
            hub.window.go_to("home")
            QApplication.processEvents()
            point = QPointF(first.width() // 2, 25)
            QApplication.sendEvent(
                first,
                QEnterEvent(point, point, QPointF(first.mapToGlobal(point.toPoint()))),
            )
            QApplication.processEvents()
            assert first.record_button.isEnabled() == history.can_record_live(
                first.source
            ), (
                f"Record enabled={first.record_button.isEnabled()} != "
                f"can_record_live={history.can_record_live(first.source)}"
            )
            assert not first.record_button.isEnabled()
            assert clips.mode(first.source) is None
            server.close_all(LISTENING_MOVED)
            listen_here = hub.home.findChild(QPushButton, "home.listen_here")
            assert listen_here is not None
            _wait_for(listen_here.isVisible, "Listen here did not appear")
            QTest.mouseClick(listen_here, Qt.MouseButton.LeftButton)
            _wait_for(
                lambda: history.can_record_live(first.source),
                "can_record_live did not recover for the next session",
            )
            _wait_for(
                first.record_button.isEnabled,
                "Record did not re-enable for the next session",
            )
            return
        if case == "desk-away":
            assert PLAYER in desktop.settings.value.history_never_keep_from
            assert publish(first, "visible-excluded", "Excluded while playing") is None
            assert not first.record_button.isEnabled()
            b = publish(second, "eligible", "Eligible positive control")
            assert b is not None
            _press_record(second)
            clips.frame(second.source, clips.clock(), BURST)
            QTest.mouseClick(second.record_button, Qt.MouseButton.LeftButton)
            clips.drain()
            _play_session(clips, b.session_id)
            set_playing(False)
            ref = publish(first, "late-excluded", "Late excluded caption")
            point = QPointF(first.width() // 2, 25)
            QApplication.sendEvent(
                first,
                QEnterEvent(point, point, QPointF(first.mapToGlobal(point.toPoint()))),
            )
            QApplication.processEvents()
            if first.record_button.isVisible() and first.record_button.isEnabled():
                QTest.mouseClick(first.record_button, Qt.MouseButton.LeftButton)
            recording = first.record_button.isChecked()
            session = ref.session_id if ref else history.session_id_for(first.source)
            set_playing(True)
            returned = publish(first, "returned-excluded", "Excluded after returning")
            assert returned is None or returned.session_id == session
            clips.frame(first.source, clips.clock(), BURST)
            clips.drain()
            QApplication.processEvents()
            remember(a=session, b=b.session_id, record=recording)
            return
        if case == "excluded-record":
            assert PLAYER in desktop.settings.value.history_never_keep_from
            assert publish(first, "new-excluded", "Captioned excluded source") is None
            assert second is not None
            assert (
                publish(second, "new-eligible", "Captioned eligible source") is not None
            )
            _press_record(second)
            clips.frame(second.source, clips.clock(), BURST)
            QTest.mouseClick(second.record_button, Qt.MouseButton.LeftButton)
            clips.drain()
            b_session = history.session_id_for(second.source)
            b_files = _recording_files(data, b_session)
            assert any(name.endswith(".json") for name in b_files)
            _play_session(clips, b_session)
            assert any(name.endswith(".opus") for name in b_files), (
                "Eligible B did not write the control recording"
            )
            pill = hub.home.picker_card.rows[PLAYER].findChild(
                QToolButton, "picker.keep_session"
            )
            assert pill.text() == "Not kept"
            point = QPointF(first.width() // 2, 25)
            global_point = QPointF(first.mapToGlobal(point.toPoint()))
            QApplication.sendEvent(first, QEnterEvent(point, point, global_point))
            deadline = time.monotonic() + 2.0
            while not first.record_button.isVisible() and time.monotonic() < deadline:
                QTest.qWait(10)
            visible = first.record_button.isVisible()
            enabled = first.record_button.isEnabled()
            if visible and enabled:
                QTest.mouseClick(first.record_button, Qt.MouseButton.LeftButton)
            observed = {
                "window_visible": first.isVisible(),
                "visible": visible,
                "enabled": enabled,
                "checked_after_click": first.record_button.isChecked(),
            }
            clips.frame(first.source, clips.clock(), BURST)
            clips.drain()
            files = _recording_files(data, history.session_id_for(first.source))
            observed["a_files"] = sorted(name.rsplit(".", 1)[-1] for name in files)
            observed["b_files"] = sorted(name.rsplit(".", 1)[-1] for name in b_files)
            print("RECORD OBSERVATION", json.dumps(observed), flush=True)
            assert not files, (
                f"Persistently excluded source wrote {sorted(path.split('.')[-1] for path in files)}"
            )
            if visible:
                assert not enabled
                assert "never-keep list" in first.record_button.toolTip()
            return
        if case != "audio-start":
            _press_record(first)
        start = clips.clock()
        clips.frame(first.source, start, BURST)
        clips.drain()
        session = history.session_id_for(first.source)
        ids = {"a": session}
        line = None
        if case != "crash-before-caption":
            line = publish(first, "learn", "我的电脑")
            assert line is not None and line.session_id == session
        else:
            assert archive.get_session(session) is None
            assert any(
                name.endswith(".opus") for name in _recording_files(data, session)
            )
        if second is not None:
            _press_record(second)
            clips.frame(second.source, clips.clock(), BURST)
            reference = publish(second, "neighbour", "另一句")
            assert reference is not None
            ids["b"] = reference.session_id
            clips.drain()

        if save_learning:
            assert desktop.tools is not None and line is not None
            vocabulary = desktop.tools.vocabulary
            word = "synthetic-computer"
            vocabulary.save(
                word,
                "电脑",
                "電腦",
                "diànnǎo",
                "computer",
                LookupContext("我的电脑", "My computer."),
            )
            # Speech timing comes from the synthetic audio source. The learner
            # save itself goes through the normal vocabulary and recorder.
            clips.mark(first.source, "learn", start + 0.1, start + 0.2)
            saved = vocabulary.save_sentence(
                (),
                "我的电脑",
                "My computer.",
                session_id=session,
                line_number=line.line_number,
                captions=((first.source, "learn"),),
            )
            clips.drain()
            assert any(
                item.id == saved.id for item in vocabulary._store.saved_sentences()
            )
            assert list(clips.store.playback(saved.id))
            ids.update(word=word, sentence=saved.id)
        remember(**ids)

        _wait_for(
            lambda: _visible_keep_pill(PLAYER) is not None,
            "Home retention chip did not appear",
        )
        row = hub.home.picker_card.rows[PLAYER]
        chip = row.findChild(QToolButton, "picker.keep_session")
        assert chip is not None and chip.isVisible()
        if case == "keep-failure":
            choose(chip, "Keep it until I delete it")
            _wait_for(
                lambda: (
                    (toast := current_toast()) is not None
                    and toast.text() == "History could not finish saving this session."
                ),
                "Home did not report the failed Keep",
            )
            assert chip.text() == "Ask before quitting", (
                "Failed Keep changed the Home pill"
            )
            assert archive.get_session(session).keep is False
            choose(chip, "Keep it until I delete it")
            _wait_for(lambda: chip.text() == "Kept", "The retry did not save")
            assert archive.get_session(session).keep
            page = interface.history_page
            hub.window.go_to("history")
            page.keep_for.setCurrentIndex(page.keep_for.findData(KeepFor.NEVER))
            assert page.delete_existing.isVisible()
            QTest.mouseClick(page.delete_existing, Qt.MouseButton.LeftButton)
            _wait_for(
                lambda: desktop.settings.value.history_keep_for == KeepFor.NEVER.value,
                "Delete unkept did not finish",
            )
            assert archive.get_session(session).keep
            return

        if case == "desk-card-failure":
            publish(first, "failed-caption", "Caption that fails to commit")
            assert [
                line.number for line in archive.lines_after(ids["a"], None, limit=4)
            ] == [1]
            assert archive.get_session(ids["b"]) is not None
            server.close_all(LISTENING_MOVED)
            listen_here = hub.home.findChild(QPushButton, "home.listen_here")
            _wait_for(listen_here.isVisible, "Listen here did not appear")
            QTest.mouseClick(listen_here, Qt.MouseButton.LeftButton)
            _wait_for(
                lambda: (
                    second.findChild(QPushButton, "caption.end_session.dont_keep")
                    is not None
                ),
                "A's failed write suppressed B's end-card discard control",
            )
            assert first.findChild(EndSessionCard) is None
            assert (
                second.findChild(QLabel, "caption.end_session.count").text()
                == "1 caption"
            )
            discard = second.findChild(QPushButton, "caption.end_session.dont_keep")
            assert discard is not None and discard.isVisible() and discard.isEnabled()
            QTest.mouseClick(discard, Qt.MouseButton.LeftButton)
            _expire_cards(second)
            _wait_for(
                lambda: archive.get_session(ids["b"]) is None,
                "B's end card did not discard B",
            )
            return
        if case.startswith("mixed"):
            if case == "mixed":
                choose(chip, f"Never keep sessions from {row.row.label}")
            elif case != "mixed-keep-neighbor":
                choose(chip, "Don't keep this session")
                _wait_for(
                    lambda: chip.text() == "Not kept · Undo", "Undo was not offered"
                )
                _wait_for(
                    lambda: archive.get_session(session) is None,
                    "Live discard did not expire",
                )
                assert history.recorder.flush()
                assert archive.get_session(session) is None
            server.close_all(LISTENING_MOVED)
            listen_here = hub.home.findChild(QPushButton, "home.listen_here")
            _wait_for(listen_here.isVisible, "Home did not offer Listen here")
            QTest.mouseClick(listen_here, Qt.MouseButton.LeftButton)
            _wait_for(
                lambda: all(
                    window.findChild(EndSessionCard) is not None
                    for window in (
                        (first, second)
                        if case in {"mixed", "mixed-keep-neighbor"}
                        else (second,)
                    )
                ),
                "Restart did not present the two end cards",
            )
            if case == "mixed-once":
                status = first.findChild(QLabel, "caption.end_session.status")
                if status is not None:
                    assert status.text() != "Session kept in History", (
                        f"Discarded A end card says {status.text()!r}"
                    )
                return
            if case == "mixed-cross-delete":
                button = first.findChild(QPushButton, "caption.end_session.dont_keep")
                if button is not None and button.isVisible() and button.isEnabled():
                    QTest.mouseClick(button, Qt.MouseButton.LeftButton)
                    _expire_cards(first, second)
                assert history.recorder.flush()
                assert archive.get_session(ids["b"]) is not None, (
                    "Discard on A's end card erased retained B"
                )
                return
            if case == "mixed-keep-neighbor":
                button = first.findChild(QPushButton, "caption.end_session.dont_keep")
                assert button is not None and button.isVisible()
                QTest.mouseClick(button, Qt.MouseButton.LeftButton)
                _expire_cards(first, second)
                assert history.recorder.flush()
                assert archive.get_session(session) is None, (
                    "A's end card did not discard A"
                )
                assert archive.get_session(ids["b"]) is not None, (
                    "A's end card also discarded B"
                )
                return
            assert (
                first.findChild(QLabel, "caption.end_session.status")
                .text()
                .startswith("Not kept:")
            )
            assert first.findChild(QLabel, "caption.end_session.count") is None
            assert (
                second.findChild(QLabel, "caption.end_session.status").text()
                == "Session kept in History"
            ), "The other app was labelled as excluded"
            assert (
                second.findChild(QPushButton, "caption.end_session.dont_keep")
                is not None
            )
            desktop.pause.trigger()
            assert desktop.pause.isChecked()
            desktop.pause.trigger()
            assert not desktop.pause.isChecked()
            QTest.mouseClick(
                hub.home.picker_card.rows[PLAYER].stop, Qt.MouseButton.LeftButton
            )
            _wait_for(
                lambda: desktop.settings.value.apps == (OTHER,),
                "Stop did not remove only the selected app",
            )
            return

        choose(chip, "Don't keep this session")
        _wait_for(lambda: chip.text() == "Not kept · Undo", "Undo was not offered")
        if case == "desk-retry-seal":
            publish(first, "retry-caption", "Second archived caption")
            clips.frame(first.source, start + len(BURST) / VAD_SAMPLE_RATE, BURST)
            QTest.mouseClick(chip, Qt.MouseButton.LeftButton)
            _wait_for(
                lambda: (
                    (toast := current_toast()) is not None
                    and toast.text() == "History could not finish saving this session."
                ),
                "First seal fault was not reported",
            )
            assert chip.text() == "Not kept · Undo"
            QTest.mouseClick(chip, Qt.MouseButton.LeftButton)
            _wait_for(lambda: chip.text() == "Kept", "The second Undo did not save")
            QApplication.processEvents()
            assert first.record_button.isChecked(), (
                "Record did not stay checked after transient seal retry"
            )
            assert clips.mode(first.source) == ClipMode.SESSION, (
                "Session recording stopped after transient seal retry"
            )
            clips.frame(first.source, start + 2 * len(BURST) / VAD_SAMPLE_RATE, BURST)
            clips.drain()
            QTest.qWait(5600)
            assert history.recorder.flush()
            return
        if case == "sqlite-undo-retry":
            publish(first, "sqlite-retry-caption", "Second archived caption")
            QTest.mouseClick(chip, Qt.MouseButton.LeftButton)
            _wait_for(
                lambda: (
                    (toast := current_toast()) is not None
                    and toast.text() == "History could not finish saving this session."
                ),
                "First SQLite Undo fault was not reported",
            )
            assert chip.text() == "Not kept · Undo"
            QTest.mouseClick(chip, Qt.MouseButton.LeftButton)
            _wait_for(lambda: chip.text() == "Kept", "The retried SQLite Undo failed")
            assert history.recorder.flush()
            assert len(archive.lines_after(session, None, limit=8)) == 2
            server.close_all(LISTENING_MOVED)
            listen_here = hub.home.findChild(QPushButton, "home.listen_here")
            _wait_for(listen_here.isVisible, "Listen here did not appear")
            QTest.mouseClick(listen_here, Qt.MouseButton.LeftButton)
            _wait_for(
                lambda: first.findChild(EndSessionCard) is not None,
                "EndSessionCard was suppressed after a retried SQLite Undo",
            )
            assert (
                first.findChild(QLabel, "caption.end_session.count").text()
                == "2 captions"
            )
            discard = first.findChild(QPushButton, "caption.end_session.dont_keep")
            assert discard is not None and discard.isVisible() and discard.isEnabled()
            QTest.mouseClick(discard, Qt.MouseButton.LeftButton)
            # Keep one end-to-end discard at the real 12-second card lifetime.
            _wait_for(
                lambda: archive.get_session(session) is None,
                "End card Don't keep did not discard the retried session",
                seconds=END_CARD_SEC.value + 3,
            )
            return
        if case == "desk-restart":
            publish(first, "old-held", "Old held caption")
            QTest.mouseClick(chip, Qt.MouseButton.LeftButton)
            _wait_for(replay_entered.is_set, "Replay never reached storage")
            try:
                hellos = sum(
                    h.get("purpose", "listen") == "listen" for h in server.hellos
                )
                server.close_all(LISTENING_MOVED)
                listen_here = hub.home.findChild(QPushButton, "home.listen_here")
                _wait_for(listen_here.isVisible, "Listen here did not appear")
                QTest.mouseClick(listen_here, Qt.MouseButton.LeftButton)
                _wait_for(
                    lambda: (
                        sum(
                            h.get("purpose", "listen") == "listen"
                            for h in server.hellos
                        )
                        > hellos
                    ),
                    "New connection did not send a listen hello",
                )
                server.send_to_all(
                    {
                        "type": "caption_update",
                        "caption_id": "fresh-caption",
                        "source_id": str(first.source),
                        "kind": "finished",
                        "language": "zh",
                        "languages_heard": ["zh"],
                        "clauses": [{"original": "New listening session caption"}],
                    }
                )
                _wait_for(
                    lambda: any(
                        line.caption_id == "fresh-caption"
                        for line in first.canvas.lines_in_view()
                    ),
                    "New session caption did not arrive",
                )
                fresh = history.line_for("fresh-caption")
                assert fresh is not None
                ids["fresh"] = fresh.session_id
                remember(**ids)
            finally:
                release_replay.set()
            _wait_for(lambda: chip.text() == "Kept", "Undo did not complete")
            assert history.recorder.flush()
            return
        if case == "deadline-two-apps":
            acknowledged = time.monotonic()
            before_a = _recording_bytes(data, session)
            before_b = _recording_bytes(data, ids["b"])
            publish(first, "hold-a", "A during Undo")
            publish(second, "advance-b", "B during Undo")
            clips.frame(first.source, start + len(BURST) / VAD_SAMPLE_RATE, BURST)
            clips.frame(
                second.source, clips.clock() + len(BURST) / VAD_SAMPLE_RATE, BURST
            )
            clips.drain()
            assert _recording_bytes(data, session) == before_a
            assert _recording_bytes(data, ids["b"]) != before_b
            assert len(archive.lines_after(session, None, limit=4)) == 1
            assert len(archive.lines_after(ids["b"], None, limit=4)) == 2
            remaining = 3.5 - (time.monotonic() - acknowledged)
            assert remaining > 0, "Setup missed the intended Undo window"
            QTest.qWait(round(1000 * remaining))
            QTest.mouseClick(chip, Qt.MouseButton.LeftButton)
            _wait_for(lambda: chip.text() == "Kept", "Undo lost to expiry")
            assert time.monotonic() - acknowledged > 5
            assert history.recorder.flush()
            clips.drain()
            assert len(archive.lines_after(session, None, limit=4)) == 2
            assert _recording_bytes(data, session) != before_a
            return
        if case.startswith("undo-ack-"):
            publish(first, "held-until-undo", "Second archived caption")
            clips.frame(first.source, start + len(BURST) / VAD_SAMPLE_RATE, BURST)
            QTest.mouseClick(chip, Qt.MouseButton.LeftButton)
            _wait_for(lambda: chip.text() == "Kept", "Home did not acknowledge Undo")
            hard_exit(ABRUPT_EXIT)
        if case == "crash":
            hard_exit(ABRUPT_EXIT)
        if case == "undo-quit":
            QTest.mouseClick(chip, Qt.MouseButton.LeftButton)
            return
        if case == "crash-before-caption":
            crash_armed.set()
            deadline = time.monotonic() + 15.0
            while chip.text() == "Not kept · Undo" and time.monotonic() < deadline:
                QTest.qWait(50)
            assert chip.text() != "Not kept · Undo", "Undo window did not expire"
            assert history.recorder.flush()
            clips.drain()
            raise AssertionError("crash point did not reach audio cleanup")

        if case.startswith("audio-"):
            before = _recording_bytes(data, session)
            if case == "audio-start":
                _press_record(first)
            clips.frame(first.source, start + len(BURST) / VAD_SAMPLE_RATE, BURST)
            clips.drain()
            if case == "audio-active":
                first.record_button.click()
                assert not first.record_button.isChecked()
                clips.drain()
            assert _recording_bytes(data, session) == before, (
                "Session audio reached disk while Undo was offered"
            )
            added = publish(first, "held", "留在内存")
            assert added is not None
            assert len(archive.lines_after(session, None, limit=4)) == 1
        if case.startswith("audio-") or case == "crash-undo":
            QTest.mouseClick(chip, Qt.MouseButton.LeftButton)
            _wait_for(lambda: chip.text() == "Kept", "Undo did not restore Keep")
            assert history.recorder.flush()
            clips.drain()
            assert _recording_files(data, session), (
                "Undo did not release recorded audio"
            )
            if case == "crash-undo":
                hard_exit(ABRUPT_EXIT)
            assert len(archive.lines_after(session, None, limit=4)) == 2
            # Close through the Record control to play the encoded recording.
            if first.record_button.isChecked():
                first.record_button.click()
            clips.drain()
            pcm = np.frombuffer(_play_session(clips, session), dtype=np.int16)
            expected_bursts = 2 if case == "audio-active" else 1
            assert np.count_nonzero(np.abs(pcm.astype(np.int32)) > 500) > (
                expected_bursts * len(BURST) * 0.8
            ), "Undo lost part of the held audio"

    observed = (
        (SqliteHistory, "__init__"),
        (SqliteHistory, "_insert_session"),
        (SqliteHistory, "add_lines"),
        (SqliteHistory, "set_live_discard"),
        (SqliteHistory, "end_session"),
        (SessionAudio, "open"),
        (SessionAudioWriter, "write"),
        (SessionAudioWriter, "close"),
    )
    with pytest.MonkeyPatch.context() as patch:
        # Only changes to the exclusion list, selected apps or retention
        # policy feed another launch. History and audio recover independently.
        recorder.recording_outputs(
            patch,
            persist_settings=case
            in {
                "exclude-home",
                "exclude-settings",
                "remove-exclusion",
                "never-before-play-set",
                "never-before-play-use",
            }
            or (not reopened and case in {"keep-failure", "mixed"}),
        )
        # Controls and exclusion edits consume no new audio. Restart checks
        # read prior sessions, except where unexpected recordings from an
        # excluded app must also be visible on disk.
        if (
            whole_system
            or everything_else
            or case in EXCLUSION_EDITS
            or case in {"never-before-play-set", "mid-session-unexclude-record"}
            or (
                checking_restart
                and case not in {"excluded-sqlite-crash", "never-before-play-check"}
            )
        ):
            recorder.memory_capture(patch)
        patch.setattr(recorder, "seed_data_folder", seed_profile)
        patch.setattr(recorder, "_install_main_wrappers", install)
        patch.setattr(recorder, "FakeServer", observe_server)
        patch.setattr(recorder._FakeAppList, "playing_apps", playing_apps)
        patch.setattr(ClipRecorder, "__init__", observe_clips)
        patch.setattr(CleanShutdown, "__init__", observe_shutdown)
        if case in {"mixed-once", "mixed-cross-delete"}:
            # These need an already expired discard, unlike the Undo race
            # and crash probes which run with the full production interval.
            patch.setattr(live_retention, "LIVE_DISCARD_UNDO_MS", 500)
        if not reopened and case == "desk-retry-seal":
            seal = SessionAudioWriter.seal
            failed_once = False

            def fail_once(self):
                nonlocal failed_once
                if identities and not failed_once:
                    failed_once = True
                    raise OSError("synthetic transient seal failure")
                return seal(self)

            patch.setattr(SessionAudioWriter, "seal", fail_once)
        if not reopened and case in {
            "desk-restart",
            "desk-card-failure",
            "sqlite-undo-retry",
        }:
            add_lines = SqliteHistory.add_lines
            sqlite_undo_failed = False

            def at_store(self, header, lines, heard=()):
                nonlocal sqlite_undo_failed
                if case == "desk-card-failure" and any(
                    line.original == "Caption that fails to commit" for line in lines
                ):
                    raise OSError("one source failed to commit")
                if (
                    case == "sqlite-undo-retry"
                    and not sqlite_undo_failed
                    and any(
                        line.original == "Second archived caption" for line in lines
                    )
                ):
                    sqlite_undo_failed = True
                    raise OSError("synthetic transient SQLite undo failure")
                if case == "desk-restart" and any(
                    line.original == "Old held caption" for line in lines
                ):
                    replay_entered.set()
                    assert release_replay.wait(20), "Test release never arrived"
                return add_lines(self, header, lines, heard)

            patch.setattr(SqliteHistory, "add_lines", at_store)
        if not reopened and case == "deadline-two-apps":
            set_live_discard = SqliteHistory.set_live_discard

            def slow_clear(self, session_id, pending):
                if not pending:
                    time.sleep(2.0)
                return set_live_discard(self, session_id, pending)

            patch.setattr(SqliteHistory, "set_live_discard", slow_clear)
        if not reopened and case == "undo-ack-caption":
            add_lines = SqliteHistory.add_lines

            def slow_second_line(self, header, lines, heard=()):
                if any(line.number == 2 for line in lines):
                    time.sleep(1.5)
                return add_lines(self, header, lines, heard)

            patch.setattr(SqliteHistory, "add_lines", slow_second_line)
        if not reopened and case == "undo-ack-audio":
            write = SessionAudioWriter.write

            def slow_replayed_audio(self, samples):
                if identities:
                    time.sleep(1.5)
                return write(self, samples)

            patch.setattr(SessionAudioWriter, "write", slow_replayed_audio)
        if not reopened and case == "excluded-sqlite-crash":

            def fail_discard(self, session_id, *args, **kwargs):
                raise HistoryDeleteError("synthetic sqlite discard failure")

            patch.setattr(SqliteHistory, "discard_session", fail_discard)
        if not reopened and case == "keep-failure":
            patch.setattr(SqliteHistory, "set_session_kept", fail_first_keep)
        if not reopened and case == "crash-before-caption":
            patch.setattr(ClipStore, "discard_session", interrupt_before_clip_cleanup)
        if case == "audio-active":
            for owner, method in observed:
                patch.setattr(owner, method, watch_io(owner, method))
        result = recorder.run_scenario(
            "normal_tray_quit",
            work,
            persist=("outbox", "learning") if save_learning else (),
            record_quit=False,
        )

    if errors:
        traceback.print_exception(errors[0])
        raise errors[0]
    assert result["exit_code"] == 0
    if case == "audio-active":
        for owner, method in observed:
            operation = f"{owner.__name__}.{method}"
            threads = io_threads.get(operation)
            assert threads, f"Did not observe {operation}"
            assert caption_thread not in threads, (
                f"{operation} ran on the caption thread"
            )
    expected = (
        []
        if reopened or case not in {"quit-keep", "quit-discard"}
        else ["history.ask_before_quit"]
    )
    if prompts != expected:
        message = f"Quit asked about a session already discarded: {prompts!r}"
        print(message, file=sys.stderr)
        raise AssertionError(message)


def _run_case(
    tmp_path: Path, case: str, *, abrupt: bool = False, reopen: bool = False
) -> None:
    identities = _run_child(tmp_path, case, "live", abrupt=abrupt)
    if reopen:
        _run_child(tmp_path, case, "reopen", identities=identities)


def _run_child(
    tmp_path: Path,
    case: str,
    stage: str,
    *,
    abrupt: bool = False,
    identities: dict[str, Any] | None = None,
) -> dict[str, Any]:
    child = run_probe(
        __file__,
        tmp_path,
        case,
        "interrupt" if abrupt else stage,
        stdin=json.dumps(identities or {}),
    )
    if case == "excluded-record":
        print(child.stdout)
    expected_code = ABRUPT_EXIT if abrupt else 0
    assert child.returncode == expected_code, (
        f"Child {case!r} ({stage}) exited {child.returncode} "
        f"(expected {expected_code})\n{child.stdout}{child.stderr}"
    )
    return read_result(child.stdout)


@pytest.fixture
def discard_work(
    shell_consent: None,
    recording_work: Path,
    case: str,
    empty_learning_store: bytes,
    empty_clip_store: bytes,
) -> Path:
    # Saved words and sentence audio must survive the interrupted process.
    if case in SAVE_LEARNING:
        data = recording_work / "data"
        (data / "learning.sqlite").write_bytes(learning_schema(empty_learning_store))
        (data / "audio-clips.sqlite").write_bytes(clip_schema(empty_clip_store))
    return recording_work


@pytest.mark.parametrize("case", ["crash", "crash-undo", "crash-before-caption"])
def test_restart_resolves_home_discard(discard_work: Path, case: str) -> None:
    _run_case(discard_work, case, abrupt=True, reopen=True)


@pytest.mark.parametrize("case", ["audio-active", "audio-start"])
def test_undo_holds_session_audio(recording_work: Path, case: str) -> None:
    _run_case(recording_work, case)


@pytest.mark.row(76)
def test_retry_failed_home_keep(recording_work: Path) -> None:
    _run_case(recording_work, "keep-failure", reopen=True)


def test_quit_immediately_after_undo(recording_work: Path) -> None:
    _run_case(recording_work, "undo-quit", reopen=True)


@pytest.mark.row(77)
def test_stop_after_excluding_one_of_two_apps(recording_work: Path) -> None:
    _run_case(recording_work, "mixed", reopen=True)


@pytest.fixture(scope="module")
def _excluded_profile(
    tmp_path_factory: pytest.TempPathFactory, recording_seed: Path
) -> Path:
    # Copy only the closed profile. Each restart owns all writable files.
    work = tmp_path_factory.mktemp("exclude-home")
    shutil.copytree(recording_seed, work / "data")
    _run_child(work, "exclude-home", "live")
    return work / "data"


@pytest.fixture
def excluded_home(tmp_path: Path, _excluded_profile: Path) -> Path:
    # Restart with all persisted state, including any leftover audio. The shell
    # opens fresh logs itself and has no use for the previous process's logs.
    shutil.copytree(
        _excluded_profile, tmp_path / "data", ignore=shutil.ignore_patterns("logs")
    )
    return tmp_path


@pytest.mark.row(49, 77)
def test_home_and_settings_share_exclusions_across_restarts(
    excluded_home: Path,
) -> None:
    for case in ("exclude-settings", "remove-exclusion", "check-exclusion"):
        _run_child(excluded_home, case, "reopen")


@pytest.mark.parametrize("case", ["quit-only", "quit-keep", "quit-discard"])
def test_quit_under_ask_with_pending_discard(discard_work: Path, case: str) -> None:
    _run_case(discard_work, case, reopen=True)


@pytest.mark.parametrize("case", ["undo-ack-caption", "undo-ack-audio"])
def test_desk_acknowledged_undo_recovers_held_content(recording_work, case):
    _run_case(recording_work, case, abrupt=True, reopen=True)


@pytest.mark.parametrize(
    "case", ["mixed-once", "mixed-cross-delete", "mixed-keep-neighbor"]
)
def test_desk_discarded_card_obeys_source(recording_work, case):
    _run_case(recording_work, case, reopen=True)


def test_desk_two_apps_and_undo_during_expiry(recording_work):
    _run_case(recording_work, "deadline-two-apps", reopen=True)


def test_desk_record_after_persistent_exclusion(excluded_home):
    _run_child(excluded_home, "excluded-record", "reopen")


@pytest.mark.parametrize(
    "case", ["desk-retry-seal", "desk-restart", "desk-card-failure"]
)
def test_2903_storage_and_restart(recording_work: Path, case: str) -> None:
    _run_case(recording_work, case, reopen=True)


def test_2903_excluded_app_stops_playing(excluded_home: Path) -> None:
    identities = _run_child(excluded_home, "desk-away", "reopen")
    _run_child(excluded_home, "desk-away-check", "reopen", identities=identities)


def test_home_never_keep_before_app_plays(recording_work: Path) -> None:
    _run_child(recording_work, "never-before-play-set", "live")
    identities = _run_child(recording_work, "never-before-play-use", "reopen")
    _run_child(
        recording_work, "never-before-play-check", "reopen", identities=identities
    )


def test_excluded_app_absent_at_launch_cannot_record(recording_work: Path) -> None:
    _run_child(recording_work, "absent-excluded-record", "live")


def test_excluded_by_known_name_stops_active_recording(recording_work: Path) -> None:
    _run_child(recording_work, "known-name-stops-record", "live")


def test_end_card_after_sqlite_undo_retry(recording_work: Path) -> None:
    _run_case(recording_work, "sqlite-undo-retry", reopen=True)


@pytest.fixture
def controls_work(disposable_store_dir: Path, recording_seed: Path) -> Path:
    # These single-launch checks inspect only menu and button state.
    shutil.copytree(recording_seed, disposable_store_dir / "data")
    return disposable_store_dir


@pytest.mark.row(76)
@pytest.mark.parametrize(
    "case",
    ["non-app-whole-system", "non-app-everything-else", "non-app-stored-keys"],
)
def test_whole_system_and_everything_else_never_keep(
    controls_work: Path, case: str
) -> None:
    _run_child(controls_work, case, "live")


def test_excluded_recording_deleted_despite_sqlite_failure_and_crash(
    recording_work: Path,
) -> None:
    _run_case(recording_work, "excluded-sqlite-crash", abrupt=True, reopen=True)


def test_record_button_matches_can_record_live_after_mid_session_unexclude(
    controls_work: Path,
) -> None:
    _run_child(controls_work, "mid-session-unexclude-record", "live")


if __name__ == "__main__":
    identities = json.load(sys.stdin)
    probe(
        Path(sys.argv[1]),
        sys.argv[2],
        reopened=sys.argv[3] == "reopen",
        identities=identities,
        abrupt=sys.argv[3] == "interrupt",
    )
    send_result(identities)
