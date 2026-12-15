"""Exercise storage failures while using the real Caption Record control."""

from __future__ import annotations

import errno
import os
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

import numpy as np
import pytest
from PySide6.QtCore import QEvent, QObject, QPointF, Qt, QTimer
from PySide6.QtGui import QEnterEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialog, QMessageBox, QPushButton
from tests.shell import recorder
from tests.shell.test_recording_retention_quit import PCM, _wait_for

from polyglotic_desktop.adapters.sqlite_history import SqliteHistory
from polyglotic_desktop.core.history import KeepFor, Retention
from polyglotic_desktop.core.listening.clip_limits import MIN_FREE_GIB
from polyglotic_desktop.core.listening.timing import VAD_SAMPLE_RATE
from polyglotic_desktop.platform import session_audio
from polyglotic_desktop.platform.clip_recorder import ClipRecorder
from polyglotic_desktop.platform.clip_store import ClipStore, flac
from polyglotic_desktop.platform.session_audio import SessionAudio, SessionAudioWriter
from polyglotic_desktop.ports.capture import PlayingApp, SourceCategory
from polyglotic_desktop.ports.clips import ClipMode, Recording
from polyglotic_desktop.ports.history import SessionHeader, SessionLine
from polyglotic_desktop.ui.app import ConnectionState
from polyglotic_desktop.ui_next.toast import current_toast
from polyglotic_desktop.ui_next.views.list_selection import UNDO_TOAST_SEC

NEIGHBOUR = "Synthetic neighbour.exe"
TARGET = "Synthetic recording.exe"
OLD = "older-synthetic-history"
OLDER_TEXT = "The older synthetic transcript remains readable."
CONTINUED = "Synthetic caption after recording has stopped."
QUIT_CASES = {"discard-quit-anyway", "discard-quit-recovered"}
RETRY_CASES = {
    "discard-precommit",
    "discard-keep",
    "discard-settings",
    "discard-undo",
    *QUIT_CASES,
}
RETAINED_CASES = {"discard-keep", "discard-undo", "discard-quit-anyway"}
END_CARD_UNDO_CASES = {"undo-before-card-closes", "undo-after-card-closes"}
ROW_CASES = {
    "row-delete-undo",
    "row-delete-timeout",
    "row-delete-restart",
    "row-delete-prior",
    *END_CARD_UNDO_CASES,
}
SIGNAL = PCM.astype(np.float32) / 32768


LOW_SPACE_NOTICE = (
    "Recording stopped. Free up disk space, then press Record again. "
    "Any saved audio is still there."
)


def probe(work: Path, case: str, *, reopening: bool) -> None:
    seed = recorder.seed_data_folder
    wrap = recorder._install_main_wrappers
    real_server = recorder.FakeServer
    real_init = ClipRecorder.__init__
    real_start = ClipRecorder.start
    open_recording = SessionAudio.open
    delete_recording = SessionAudio.delete
    write_recording = SessionAudioWriter.write
    sound_file = session_audio.sf.SoundFile
    captures: list[ClipRecorder] = []
    servers: list[recorder.FakeServer] = []
    errors: list[Exception] = []
    quit_choices: list[str] = []
    clock = [time.perf_counter()]
    target_source = [""]
    target_session = work / "confirmed-discard-id"
    failing = [False]
    now = datetime.now(UTC)
    data = work / "data"
    dates = now.isoformat()

    def seed_profiles(path, *, settings=None, **kwargs) -> None:
        if reopening:
            return
        seed(
            path,
            settings={
                **(settings or {}),
                "history_enabled": True,
                "kept_session_notice_shown": case not in {"discard", *RETRY_CASES},
                "audio_clip_notice_seen": case != "joined-notice",
                "source_chosen": True,
                "whole_system": False,
                "apps": [NEIGHBOUR, TARGET],
            },
            **kwargs,
        )
        archive = SqliteHistory(path / "history.db", rules=Retention(), now=now)
        try:
            archive.add_lines(
                SessionHeader(
                    OLD, dates, dates, "video", "lesson", "en", "", "", False
                ),
                [SessionLine(OLD, 1, dates, OLDER_TEXT, "")],
            )
        finally:
            archive.close()
        clips = ClipStore(path / "audio-clips.sqlite")
        clips.append(
            Recording("saved", OLD, 0, ClipMode.SENTENCE, "fixture", 0),
            [(0, flac(PCM))],
        )

    def fake_apps(self) -> list[PlayingApp]:
        return [
            PlayingApp(101, NEIGHBOUR, True, SourceCategory.BROWSER),
            PlayingApp(102, TARGET, True, SourceCategory.BROWSER),
        ]

    def observe_server() -> recorder.FakeServer:
        server = real_server()
        servers.append(server)
        return server

    desktop_ref: list[object] = []

    def observe_recorder(self, *args, space_failed=None, **kwargs) -> None:
        if case == "write-race" and space_failed is not None:
            real_space_failed = space_failed

            def raced_space_failed(source: str) -> None:
                if desktop_ref:
                    desktop_ref[0].connection_changed.emit(  # type: ignore[attr-defined]
                        ConnectionState.LISTENING, None
                    )
                real_space_failed(source)

            space_failed = raced_space_failed
        real_init(
            self,
            *args,
            clock=lambda: clock[0],
            space_failed=space_failed,
            **kwargs,
        )
        captures.append(self)

    def immediate_failure(self, *args, **kwargs) -> None:
        real_start(self, *args, **kwargs)
        if case in {"open", "floor-open"} and failing[0]:
            self.drain()

    def available_space(self) -> float:
        if failing[0] and case == "disk-query":
            raise PermissionError("Synthetic recording directory unavailable")
        if failing[0] and case in {"floor", "floor-open", "joined-notice"}:
            return MIN_FREE_GIB.value - 0.1
        return MIN_FREE_GIB.value + 1

    def open_with_fault(self, session: str, source: str, label: str, start_ms: int):
        if case != "open" or source != target_source[0] or not failing[0]:
            return open_recording(self, session, source, label, start_ms)

        def no_space(*args, **kwargs):
            if kwargs.get("subtype") == "OPUS":
                raise OSError(errno.ENOSPC, "Synthetic recording open is out of space")
            return sound_file(*args, **kwargs)

        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(session_audio.sf, "SoundFile", no_space)
            return open_recording(self, session, source, label, start_ms)

    def delete_with_fault(self, session_id: str) -> None:
        if (
            case in {"discard", "row-delete-restart"}
            and not reopening
            and target_session.is_file()
            and session_id == target_session.read_text(encoding="utf-8")
        ):
            raise PermissionError("Synthetic temporarily locked recording")
        delete_recording(self, session_id)

    def write_with_fault(self, samples: np.ndarray) -> None:
        if (
            case in {"write", "write-race"}
            and failing[0]
            and self.metadata["source"] == target_source[0]
        ):
            raise OSError(errno.ENOSPC, "Synthetic recording write is out of space")
        write_recording(self, samples)

    def install(main_mod, log, state, *, on_exec, **kwargs) -> None:
        assert on_exec is not None
        drive_retries = case in RETRY_CASES - QUIT_CASES and not reopening
        wire = main_mod.wire_history
        retry_timer: QTimer

        def observe_timer(*args, **options) -> QTimer:
            nonlocal retry_timer
            retry_timer = wire(*args, **options)
            return retry_timer

        if drive_retries:
            patch.setattr(main_mod, "wire_history", observe_timer)

        def exercise(app: QApplication) -> None:
            prompts = 0
            expected_prompts = 1

            class ObserveQuitPrompts(QObject):
                def eventFilter(self, watched: QObject, event: QEvent) -> bool:
                    nonlocal prompts
                    if (
                        event.type() == QEvent.Type.Show
                        and isinstance(watched, QMessageBox)
                        and watched.objectName() == "history.unresolved_discard_on_quit"
                    ):
                        prompts += 1
                        if prompts > expected_prompts:
                            QTimer.singleShot(0, watched.reject)
                    return False

            observer = ObserveQuitPrompts(app)
            app.installEventFilter(observer)

            def answer_quit(*, cancel: bool) -> None:
                deadline = time.monotonic() + 5

                def answer() -> None:
                    dialog = app.activeModalWidget()
                    if dialog is None:
                        if time.monotonic() < deadline:
                            QTimer.singleShot(10, answer)
                        return
                    try:
                        assert isinstance(dialog, QMessageBox)
                        assert (
                            dialog.objectName() == "history.unresolved_discard_on_quit"
                        )
                        assert "may still be in History" in dialog.text()
                        assert dialog.defaultButton().text() == "Cancel"
                        if cancel:
                            quit_choices.append("cancel")
                            QTest.keyClick(dialog, Qt.Key.Key_Escape)
                        else:
                            quit_choices.append("anyway")
                            anyway = next(
                                button
                                for button in dialog.buttons()
                                if button.text() == "Quit anyway"
                            )
                            QTest.mouseClick(anyway, Qt.MouseButton.LeftButton)
                    except Exception as error:  # noqa: BLE001 - report after actual Quit
                        errors.append(error)
                        if isinstance(dialog, QDialog):
                            dialog.reject()
                        else:
                            dialog.close()

                QTimer.singleShot(10, answer)

            try:
                desktop_ref.append(state["desktop"])
                interface = state["interface"]
                archive = interface.history_archive
                assert archive is not None
                assert archive.open_at(OLD, 1)[0].original == OLDER_TEXT
                if reopening:
                    if case == "joined-notice":
                        assert state["desktop"].settings.value.audio_clip_notice_seen
                        return
                    if case in ROW_CASES:
                        identity = target_session.read_text(encoding="utf-8")
                        retained = case in {
                            "row-delete-undo",
                            "row-delete-prior",
                            *END_CARD_UNDO_CASES,
                        }
                        assert (archive.get_session(identity) is not None) == retained
                        assert (data / "session-recordings" / identity).exists() == (
                            case in {"row-delete-undo", *END_CARD_UNDO_CASES}
                        )
                        assert not archive.pending_audio_deletions()
                        return
                    if case in {"discard", *RETRY_CASES}:
                        identity = target_session.read_text(encoding="utf-8")
                        assert archive.pending_audio_deletions() == ()
                        assert (archive.get_session(identity) is not None) == (
                            case in RETAINED_CASES
                        )
                        assert (data / "session-recordings" / identity).exists() == (
                            case in RETAINED_CASES
                        )
                        return
                    headers = archive.search_sessions(CONTINUED)
                    assert len(headers) == 1
                    assert archive.open_at(headers[0].id, 1)[0].original == CONTINUED
                    return
                history = interface.history
                assert history is not None
                (server,) = servers
                (capture,) = captures
                _wait_for(
                    lambda: (
                        state["desktop"].connection is ConnectionState.LISTENING
                        and any(
                            hello.get("purpose", "listen") == "listen"
                            for hello in server.hellos
                        )
                    ),
                    "no real listening connection",
                )
                interface.hub.show(picker=False)
                interface.hub.window.go_to("home")
                if case == "joined-notice":
                    joined = interface.windows.joined_window
                    assert joined is not None and joined.isVisible()
                    first, second = joined.columns
                    local = QPointF(joined.width() // 2, 25)
                    global_point = QPointF(joined.mapToGlobal(local.toPoint()))
                    QApplication.sendEvent(
                        joined, QEnterEvent(local, local, global_point)
                    )
                    _wait_for(
                        second.record_button.isVisible,
                        "the joined secondary Record control was hidden",
                    )
                    settings = state["desktop"].settings
                    assert not settings.value.audio_clip_notice_seen
                    if second.record_button.isChecked():
                        QTest.mouseClick(
                            second.record_button, Qt.MouseButton.LeftButton
                        )
                    QTest.mouseClick(second.record_button, Qt.MouseButton.LeftButton)
                    assert capture.mode(second.source) is ClipMode.SESSION
                    _wait_for(
                        lambda: (
                            joined.notice.isVisible()
                            and joined.notice.text()
                            in {
                                "Recordings stay on this PC.",
                                "Recordings stay on this Mac.",
                            }
                        ),
                        "the first local recording notice did not reach the joined window",
                    )
                    assert settings.value.audio_clip_notice_seen
                    assert first.record_button.isVisible()
                    if not first.record_button.isChecked():
                        QTest.mouseClick(first.record_button, Qt.MouseButton.LeftButton)
                    assert first.record_button.isChecked()
                    capture.drain()
                    clock[0] += 61
                    failing[0] = True
                    capture.frame(second.source, clock[0], SIGNAL)
                    _wait_for(
                        lambda: (
                            joined.notice.isVisible()
                            and joined.notice.text() == LOW_SPACE_NOTICE
                        ),
                        "the secondary recording failure did not reach the joined window",
                    )
                    assert joined.rect().contains(joined.notice.geometry())
                    assert not second.record_button.isChecked()
                    assert first.record_button.isChecked()
                    assert capture.mode(first.source) is ClipMode.SESSION
                    return
                separate = interface.hub.home.join
                assert separate.isVisible() and separate.text() == "Separate windows"
                QTest.mouseClick(separate, Qt.MouseButton.LeftButton)
                assert interface.windows.joined_window is None
                neighbour = interface.windows.windows[NEIGHBOUR]
                target = interface.windows.windows[TARGET]
                target_source_id = target.source
                target_source[0] = target_source_id

                def start(window, *, want: bool | None = None) -> None:
                    local = QPointF(window.width() // 2, 25)
                    global_point = QPointF(window.mapToGlobal(local.toPoint()))
                    QApplication.sendEvent(
                        window, QEnterEvent(local, local, global_point)
                    )
                    button = window.record_button
                    _wait_for(button.isVisible, "the Caption Record button is hidden")
                    if want is None or button.isChecked() != want:
                        QTest.mouseClick(button, Qt.MouseButton.LeftButton)

                def publish(
                    key: str = "synthetic-after-storage-error", text: str = CONTINUED
                ) -> None:
                    server.send_to_all(
                        {
                            "type": "caption_update",
                            "caption_id": key,
                            "source_id": str(target.source),
                            "kind": "finished",
                            "language": "en",
                            "languages_heard": ["en"],
                            "clauses": [{"original": text}],
                        }
                    )
                    _wait_for(
                        lambda: history.line_for(key) is not None,
                        "the next caption did not reach History",
                    )

                def choose_end_discard() -> None:
                    state["connection"].stop_listening()

                    def discard_button() -> QPushButton | None:
                        return target.findChild(
                            QPushButton, "caption.end_session.dont_keep"
                        )

                    _wait_for(
                        lambda: (
                            (button := discard_button()) is not None
                            and button.isVisible()
                        ),
                        "no end card",
                    )
                    button = discard_button()
                    assert button is not None
                    QTest.mouseClick(button, Qt.MouseButton.LeftButton)

                start(neighbour, want=True)
                assert neighbour.record_button.isChecked()
                capture.frame(neighbour.source, clock[0], SIGNAL)
                capture.drain()
                if case in {"open", "floor-open"}:
                    start(target, want=False)
                    capture.drain()
                failing[0] = case in {"open", "floor-open"}
                start(target, want=True)
                if case in {"floor", "disk-query"}:
                    capture.drain()
                    clock[0] += 61
                target_id = history.session_id_for(target.source)
                if case in ROW_CASES:
                    target_session.write_text(target_id, encoding="utf-8")
                    capture.frame(target.source, clock[0], SIGNAL)
                    capture.drain()
                    publish()
                    assert history.recorder.flush()
                    if case == "row-delete-prior":
                        assert archive.request_audio_deletion(target_id)
                    if case in END_CARD_UNDO_CASES:
                        choose_end_discard()

                    page = interface.history_page
                    interface.hub.window.go_to("history")
                    QTest.keyClicks(page.search, "Synthetic caption")

                    def select_original() -> None:
                        row = next(
                            item
                            for index in range(page.list.count())
                            if (item := page.list.item(index)).data(
                                Qt.ItemDataRole.UserRole
                            )
                            == target_id
                        )
                        page.list.setCurrentItem(row)

                    def confirm_delete() -> None:
                        dialog = QApplication.activeModalWidget()
                        if isinstance(dialog, QMessageBox):
                            delete = next(
                                (
                                    btn
                                    for btn in dialog.buttons()
                                    if dialog.buttonRole(btn)
                                    == QMessageBox.ButtonRole.DestructiveRole
                                ),
                                None,
                            )
                            assert delete is not None
                            delete.click()

                    select_original()
                    assert page.tile_actions.delete_button.isVisible()
                    if case not in END_CARD_UNDO_CASES:
                        # A live session cannot be deleted from History.
                        QTest.mouseClick(
                            page.tile_actions.delete_button, Qt.MouseButton.LeftButton
                        )
                        assert archive.get_session(target_id) is not None
                        # End target's session, then keep neighbour recording.
                        state["connection"].stop_listening()
                        _wait_for(
                            lambda: not history.has_open_session(target_id),
                            "target session stayed live after stopping",
                        )
                        assert history.recorder.flush()
                        capture.drain()
                        desktop = state["desktop"]
                        desktop.settings.update(apps=[])
                        desktop.settings.update(apps=[NEIGHBOUR])
                        _wait_for(
                            lambda: state["connection"].listening is not None,
                            "the neighbouring capture did not restart",
                        )
                        neighbour = interface.windows.windows[NEIGHBOUR]
                        start(neighbour, want=True)
                        capture.frame(neighbour.source, clock[0], SIGNAL)
                        capture.drain()
                        page.refresh()
                        select_original()
                    QTimer.singleShot(0, confirm_delete)
                    QTest.mouseClick(
                        page.tile_actions.delete_button, Qt.MouseButton.LeftButton
                    )
                    assert archive.get_session(target_id) is None
                    assert archive.pending_audio_deletions() == (target_id,)
                    if case in END_CARD_UNDO_CASES:
                        if case == "undo-after-card-closes":
                            interface.windows.set_captioned([])
                            assert history.recorder.flush()
                            capture.drain()
                        toast = current_toast()
                        assert toast is not None and "Undo" in toast.text()
                        QTest.mouseClick(toast, Qt.MouseButton.LeftButton)
                        interface.windows.set_captioned([])
                        assert history.recorder.flush()
                        capture.drain()
                        assert archive.get_session(target_id) is not None, (
                            "end card erased restored row"
                        )
                        audio = capture.session_audio
                        assert audio is not None
                        assert audio.recorded_session(target_id) is not None, (
                            "end card erased Undo-held audio"
                        )
                        return
                    assert neighbour.record_button.isChecked()
                    assert capture.mode(neighbour.source) is ClipMode.SESSION
                    capture.drain()
                    audio = capture.session_audio
                    assert (
                        audio is not None
                        and audio.recorded_session(target_id) is not None
                    )
                    if case == "row-delete-timeout":
                        _wait_for(
                            lambda: not (audio.root / target_id).exists(),
                            "the recording remained after Undo expired",
                            seconds=UNDO_TOAST_SEC.value + 3.0,
                        )
                    if case in {"row-delete-undo", "row-delete-prior"}:
                        toast = current_toast()
                        assert toast is not None and "Undo" in toast.text()
                        QTest.mouseClick(toast, Qt.MouseButton.LeftButton)
                        assert archive.open_at(target_id, 1)[0].original == CONTINUED
                        assert archive.pending_audio_deletions() == (
                            (target_id,) if case == "row-delete-prior" else ()
                        )
                        select_original()
                        QTest.keyClick(page.list, Qt.Key.Key_Return)
                        assert page.session is not None
                        assert (page.session.playback is not None) == (
                            case == "row-delete-undo"
                        )
                    return
                if case in {"discard", *RETRY_CASES}:
                    target_session.write_text(target_id, encoding="utf-8")
                    capture.frame(target.source, clock[0], SIGNAL)
                    capture.drain()
                    publish()
                    notices: list[str] = []
                    desktop = state["desktop"]
                    desktop.home_notice.connect(notices.append)
                    if case in RETRY_CASES:
                        archive._db.execute(
                            "CREATE TRIGGER synthetic_block_discard BEFORE DELETE ON sessions "
                            f"WHEN OLD.id = '{target_id}' "
                            "BEGIN SELECT RAISE(ABORT, 'synthetic deletion failure'); END;"
                        )
                    if drive_retries:
                        # Keep main's actual connection, but control the retry order
                        # across Keep, Undo and the removal of the failing trigger.
                        assert retry_timer.isActive()
                        assert not retry_timer.isSingleShot()
                        assert 0 < retry_timer.interval() <= 5_000
                        retry_timer.stop()

                    choose_end_discard()
                    # 2895 puts OK and Change in the first-kept banner. 2894
                    # confirms Don't keep when the listening end card closes.
                    # Restart just the neighbour so the retry still has to
                    # leave an active, unrelated recording alone.
                    desktop.settings.update(apps=[])
                    desktop.settings.update(apps=[NEIGHBOUR])
                    _wait_for(
                        lambda: state["connection"].listening is not None,
                        "the neighbouring capture did not restart",
                    )
                    neighbour = interface.windows.windows[NEIGHBOUR]
                    start(neighbour, want=True)
                    assert capture.mode(neighbour.source) is ClipMode.SESSION
                    capture.frame(neighbour.source, clock[0], SIGNAL)
                    assert history.recorder.flush()
                    capture.drain()
                    if case in RETRY_CASES:
                        assert archive.get_session(target_id) is not None
                        assert archive.pending_audio_deletions() == ()
                        assert (data / "session-recordings" / target_id).is_dir()
                        _wait_for(
                            lambda: (
                                "Could not delete the session. Try again." in notices
                            ),
                            "the rejected discard did not tell the learner its deletion failed",
                        )
                        assert archive.open_at(OLD, 1)[0].original == OLDER_TEXT
                        assert capture.store.has("saved")
                        if case in QUIT_CASES:
                            answer_quit(cancel=True)
                            if case == "discard-quit-recovered":
                                interface.hub.open_caption_settings("app_language")
                                settings = interface.hub.settings
                                settings.language_picker.setCurrentIndex(
                                    settings.language_picker.findData("de")
                                )
                                assert settings.language_restart.isVisible()
                                QTest.mouseClick(
                                    settings.language_restart, Qt.MouseButton.LeftButton
                                )
                            else:
                                on_exec(app)
                            on_exec(app)
                            _wait_for(
                                lambda: quit_choices == ["cancel"],
                                "normal Quit hid an unresolved confirmed discard",
                            )
                            assert prompts == 1, (
                                "repeated Quit showed another failure prompt"
                            )
                            assert state["connection"].listening is not None
                            assert neighbour.record_button.isChecked()
                            assert capture.mode(neighbour.source) is ClipMode.SESSION
                            assert archive.get_session(target_id) is not None
                            assert not archive.pending_audio_deletions()
                            if case == "discard-quit-recovered":
                                archive._db.execute(
                                    "DROP TRIGGER synthetic_block_discard"
                                )
                            else:
                                expected_prompts = 2
                                answer_quit(cancel=False)
                            return

                        def retry() -> None:
                            retry_timer.timeout.emit()
                            assert history.recorder.flush()
                            capture.drain()
                            app.processEvents()  # deliver notices from the worker

                        if case in {"discard-keep", "discard-settings"}:
                            interface.hub.open_caption_settings("keep_sessions")
                            setting = interface.hub.settings.keep_for
                            assert setting.isVisible()
                            QTest.keyClick(setting, Qt.Key.Key_Home)
                            assert (
                                state["desktop"].settings.value.history_keep_for
                                == KeepFor.FOREVER.value
                            )
                            if case == "discard-keep":
                                QTest.keyClick(setting, Qt.Key.Key_End)
                                keep = interface.history_page.keep_existing
                                assert keep.isVisible()
                                QTest.mouseClick(keep, Qt.MouseButton.LeftButton)
                                _wait_for(
                                    lambda: (
                                        (stored := archive.get_session(target_id))
                                        is not None
                                        and stored.keep
                                    ),
                                    "Keep them was not saved for the selected archive",
                                )
                        if case in {"discard-keep", "discard-undo"}:
                            retry()
                            retry()
                            assert (
                                notices.count(
                                    "Could not delete the session. Try again."
                                )
                                == 1
                            )
                        archive._db.execute("DROP TRIGGER synthetic_block_discard")
                        if case == "discard-undo":
                            page = interface.history_page
                            interface.hub.window.go_to("history")
                            QTest.keyClicks(page.search, "Synthetic caption")
                            for row in range(page.list.count()):
                                if (
                                    page.list.item(row).data(Qt.ItemDataRole.UserRole)
                                    == target_id
                                ):
                                    page.list.setCurrentRow(row)
                                    break
                            assert page.tile_actions.delete_button.isVisible()

                            def confirm_discard_undo_delete() -> None:
                                dialog = QApplication.activeModalWidget()
                                if isinstance(dialog, QMessageBox):
                                    delete = next(
                                        (
                                            btn
                                            for btn in dialog.buttons()
                                            if dialog.buttonRole(btn)
                                            == QMessageBox.ButtonRole.DestructiveRole
                                        ),
                                        None,
                                    )
                                    assert delete is not None
                                    delete.click()

                            QTimer.singleShot(0, confirm_discard_undo_delete)
                            QTest.mouseClick(
                                page.tile_actions.delete_button,
                                Qt.MouseButton.LeftButton,
                            )
                            assert archive.get_session(target_id) is None
                            toast = current_toast()
                            assert toast is not None and toast.isVisible()
                            QTest.mouseClick(toast, Qt.MouseButton.LeftButton)
                        retry()
                        if case in RETAINED_CASES:
                            assert archive.get_session(target_id) is not None, (
                                "the earlier discard overrode the later Keep or Undo"
                            )
                            assert not archive.pending_audio_deletions()
                            assert (data / "session-recordings" / target_id).is_dir()
                            return
                        assert archive.get_session(target_id) is None, (
                            "a healthy retry did not apply the confirmed discard"
                        )
                    assert TARGET not in interface.windows.windows
                    assert capture.mode(target_source_id) is None
                    assert capture.mode(neighbour.source) is ClipMode.SESSION, (
                        "a locked file stopped the neighbouring recording"
                    )
                    assert neighbour.record_button.isChecked()
                    assert archive.pending_audio_deletions() == (target_id,)
                    assert archive.get_session(target_id) is None
                    assert (data / "session-recordings" / target_id).is_dir() == (
                        case == "discard"
                    )
                    return
                if case not in {"open", "floor-open"}:
                    assert target.record_button.isChecked()
                    if case in {"write", "write-race"}:
                        capture.frame(target.source, clock[0], SIGNAL)
                        capture.drain()
                        clock[0] += len(SIGNAL) / VAD_SAMPLE_RATE
                    failing[0] = True
                    capture.frame(target.source, clock[0], SIGNAL)
                capture.drain()
                expected_notice = (
                    LOW_SPACE_NOTICE
                    if case in {"floor", "floor-open", "open", "write", "write-race"}
                    else "Recording stopped."
                )
                _wait_for(
                    lambda: (
                        target.notice.isVisible()
                        and target.notice.text() == expected_notice
                    ),
                    "a failed Record action did not tell the learner recording stopped",
                )
                assert not target.record_button.isChecked()
                assert capture.mode(target.source) is None
                assert neighbour.record_button.isChecked()
                assert capture.mode(neighbour.source) is ClipMode.SESSION
                audio = capture.session_audio
                assert audio is not None
                if case in {"write", "write-race"}:
                    partial = audio.recorded_session(target_id)
                    assert partial is not None and partial.duration_ms > 0
                else:
                    assert not (audio.root / target_id).exists()

                if case == "floor-open":
                    target.resize(320, target.height())
                    app.processEvents()
                    assert target.rect().contains(target.notice.geometry())
                    assert target.notice.height() > target.notice.fontMetrics().height()
                    failing[0] = False
                    start(target)
                    capture.frame(target.source, clock[0], SIGNAL)
                    capture.drain()
                    assert target.record_button.isChecked()
                    start(target)  # Stop from the same control after retry.
                    capture.drain()
                    retried = audio.recorded_session(target_id)
                    assert retried is not None
                    (retry_stretch,) = retried.stretches
                    assert retry_stretch.frame_count == len(SIGNAL)

                publish()
                assert state["connection"].listening is not None
                assert history.recorder.flush()
            except Exception as error:  # noqa: BLE001 - report after real Quit
                errors.append(error)
            finally:
                on_exec(app)

        wrap(main_mod, log, state, on_exec=exercise, **kwargs)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(recorder, "seed_data_folder", seed_profiles)
        patch.setattr(recorder, "_install_main_wrappers", install)
        patch.setattr(recorder._FakeAppList, "playing_apps", fake_apps)
        patch.setattr(recorder, "FakeServer", observe_server)
        patch.setattr(ClipRecorder, "__init__", observe_recorder)
        patch.setattr(ClipRecorder, "start", immediate_failure)
        patch.setattr(SessionAudio, "free_gib", available_space)
        patch.setattr(SessionAudio, "open", open_with_fault)
        patch.setattr(SessionAudio, "delete", delete_with_fault)
        patch.setattr(SessionAudioWriter, "write", write_with_fault)
        receipt = recorder.run_scenario("normal_tray_quit", work)
    if errors:
        print(f"Recording storage fixture: {errors[0]}", file=sys.stderr)
        raise errors[0]
    assert receipt["exit_code"] == 0
    if not reopening and case in QUIT_CASES:
        assert "relaunch_app" not in receipt["stop"], (
            "Cancel left a later relaunch armed"
        )
        assert quit_choices == (
            ["cancel", "anyway"] if case == "discard-quit-anyway" else ["cancel"]
        )
    store = ClipStore(data / "audio-clips.sqlite")
    assert list(store.playback("saved")) == [(PCM.tobytes(), VAD_SAMPLE_RATE)]


@pytest.mark.parametrize(
    "case",
    [
        "floor",
        "floor-open",
        "disk-query",
        "open",
        "write",
        "discard",
        "joined-notice",
        *sorted(RETRY_CASES | ROW_CASES),
    ],
)
@pytest.mark.row(119)
def test_caption_record_failure_keeps_listening_and_preserves_saved_history(
    tmp_path: Path, case: str
) -> None:
    for stage in ("first", "reopen"):
        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "tests.shell.test_recording_storage_failure",
                str(tmp_path),
                case,
                stage,
            ],
            env=dict(os.environ, QT_QPA_PLATFORM="offscreen"),
            capture_output=True,
            text=True,
            timeout=70,
            check=False,
        )
        assert result.returncode == 0, result.stdout + result.stderr


def test_write_failure_notice_survives_listening_auto_record_race(
    tmp_path: Path,
) -> None:
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "tests.shell.test_recording_storage_failure",
            str(tmp_path),
            "write-race",
            "first",
        ],
        env=dict(os.environ, QT_QPA_PLATFORM="offscreen"),
        capture_output=True,
        text=True,
        timeout=70,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr


if __name__ == "__main__":
    probe(Path(sys.argv[1]), sys.argv[2], reopening=sys.argv[3] == "reopen")
