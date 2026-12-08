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
from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QEnterEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication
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
from polyglotic_desktop.ui_next.toast import current_toast

NEIGHBOUR = "Synthetic neighbour.exe"
TARGET = "Synthetic recording.exe"
OLD = "older-synthetic-history"
OLDER_TEXT = "The older synthetic transcript remains readable."
CONTINUED = "Synthetic caption after recording has stopped."
RETRY_CASES = {"discard-precommit", "discard-keep", "discard-settings", "discard-undo"}
RETAINED_CASES = {"discard-keep", "discard-undo"}
SIGNAL = PCM.astype(np.float32) / 32768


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
                "audio_clip_mode": ClipMode.SESSION.value,
                "audio_clip_notice_seen": True,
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

    def observe_recorder(self, *args, **kwargs) -> None:
        real_init(self, *args, clock=lambda: clock[0], **kwargs)
        captures.append(self)

    def immediate_failure(self, *args, **kwargs) -> None:
        real_start(self, *args, **kwargs)
        if case == "open" and failing[0]:
            self.drain()

    def available_space(self) -> float:
        if failing[0] and case == "disk-query":
            raise PermissionError("Synthetic recording directory unavailable")
        if failing[0] and case == "floor":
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
            case == "discard"
            and not reopening
            and target_session.is_file()
            and session_id == target_session.read_text(encoding="utf-8")
        ):
            raise PermissionError("Synthetic temporarily locked recording")
        delete_recording(self, session_id)

    def write_with_fault(self, samples: np.ndarray) -> None:
        if (
            case == "write"
            and failing[0]
            and self.metadata["source"] == target_source[0]
        ):
            raise OSError(errno.ENOSPC, "Synthetic recording write is out of space")
        write_recording(self, samples)

    def install(main_mod, log, state, *, on_exec, **kwargs) -> None:
        assert on_exec is not None

        def exercise(app: QApplication) -> None:
            try:
                interface = state["interface"]
                archive = interface.history_archive
                assert archive is not None
                assert archive.open_at(OLD, 1)[0].original == OLDER_TEXT
                if reopening:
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
                    lambda: any(
                        hello.get("purpose", "listen") == "listen"
                        for hello in server.hellos
                    ),
                    "no real listening connection",
                )
                interface.hub.show(picker=False)
                interface.hub.window.go_to("home")
                separate = interface.hub.home.join
                assert separate.isVisible() and separate.text() == "Separate windows"
                QTest.mouseClick(separate, Qt.MouseButton.LeftButton)
                assert interface.windows.joined_window is None
                neighbour = interface.windows.windows[NEIGHBOUR]
                target = interface.windows.windows[TARGET]
                target_source[0] = target.source

                def start(window) -> None:
                    local = QPointF(window.width() // 2, 25)
                    global_point = QPointF(window.mapToGlobal(local.toPoint()))
                    QApplication.sendEvent(
                        window, QEnterEvent(local, local, global_point)
                    )
                    button = window.record_button
                    _wait_for(button.isVisible, "the Caption Record button is hidden")
                    QTest.mouseClick(button, Qt.MouseButton.LeftButton)

                def publish() -> None:
                    server.send_to_all(
                        {
                            "type": "caption_update",
                            "caption_id": "synthetic-after-storage-error",
                            "source_id": str(target.source),
                            "kind": "finished",
                            "language": "en",
                            "languages_heard": ["en"],
                            "clauses": [{"original": CONTINUED}],
                        }
                    )
                    _wait_for(
                        lambda: (
                            history.line_for("synthetic-after-storage-error")
                            is not None
                        ),
                        "the next caption did not reach History",
                    )

                start(neighbour)
                assert neighbour.record_button.isChecked()
                capture.frame(neighbour.source, clock[0], SIGNAL)
                capture.drain()
                if case in {"floor", "disk-query"}:
                    clock[0] += 61
                failing[0] = case == "open"
                start(target)
                target_id = history.session_id_for(target.source)
                if case in {"discard", *RETRY_CASES}:
                    target_session.write_text(target_id, encoding="utf-8")
                    capture.frame(target.source, clock[0], SIGNAL)
                    capture.drain()
                    publish()
                    _wait_for(
                        target.kept_discard.isVisible, "first-kept button is hidden"
                    )
                    notices: list[str] = []
                    state["desktop"].home_notice.connect(notices.append)
                    if case in RETRY_CASES:
                        archive._db.execute(
                            "CREATE TRIGGER synthetic_block_discard BEFORE DELETE ON sessions "
                            f"WHEN OLD.id = '{target_id}' "
                            "BEGIN SELECT RAISE(ABORT, 'synthetic deletion failure'); END;"
                        )
                    QTest.mouseClick(target.kept_discard, Qt.MouseButton.LeftButton)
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
                            # Allow repeated timer ticks against the history error.
                            QTest.qWait(10_100)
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
                            assert page.delete.isVisible()
                            QTest.mouseClick(page.delete, Qt.MouseButton.LeftButton)
                            assert archive.get_session(target_id) is None
                            toast = current_toast()
                            assert toast is not None and toast.isVisible()
                            QTest.mouseClick(toast, Qt.MouseButton.LeftButton)
                        if case in RETAINED_CASES:
                            QTest.qWait(5_100)
                            assert archive.get_session(target_id) is not None, (
                                "the earlier discard overrode the later Keep or Undo"
                            )
                            assert not archive.pending_audio_deletions()
                            assert (data / "session-recordings" / target_id).is_dir()
                            return
                        deadline = time.monotonic() + 8
                        while archive.get_session(target_id) is not None:
                            assert time.monotonic() < deadline, (
                                "a healthy retry did not apply the confirmed discard"
                            )
                            QTest.qWait(20)
                        assert history.recorder.flush()
                        capture.drain()
                    assert not target.record_button.isChecked()
                    assert capture.mode(target.source) is None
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
                if case != "open":
                    assert target.record_button.isChecked()
                    if case == "write":
                        capture.frame(target.source, clock[0], SIGNAL)
                        capture.drain()
                        clock[0] += len(SIGNAL) / VAD_SAMPLE_RATE
                    failing[0] = True
                    capture.frame(target.source, clock[0], SIGNAL)
                capture.drain()
                _wait_for(
                    lambda: (
                        target.notice.isVisible()
                        and target.notice.text() == "Recording stopped."
                    ),
                    "a failed Record action did not tell the learner recording stopped",
                )
                assert not target.record_button.isChecked()
                assert capture.mode(target.source) is None
                assert neighbour.record_button.isChecked()
                assert capture.mode(neighbour.source) is ClipMode.SESSION
                audio = capture.session_audio
                assert audio is not None
                if case == "write":
                    partial = audio.recorded_session(target_id)
                    assert partial is not None and partial.duration_ms > 0
                else:
                    assert not (audio.root / target_id).exists()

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
    store = ClipStore(data / "audio-clips.sqlite")
    assert list(store.playback("saved")) == [(PCM.tobytes(), VAD_SAMPLE_RATE)]


@pytest.mark.parametrize(
    "case", ["floor", "disk-query", "open", "write", "discard", *sorted(RETRY_CASES)]
)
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


if __name__ == "__main__":
    probe(Path(sys.argv[1]), sys.argv[2], reopening=sys.argv[3] == "reopen")
