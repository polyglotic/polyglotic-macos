"""Exercise recording retention through the real desktop startup and Quit."""

from __future__ import annotations

import os
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from threading import Event

import numpy as np
import pytest
from PySide6.QtCore import Qt, QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QMessageBox, QPushButton
from tests.shell import recorder

from polyglotic_desktop.adapters.json_settings import JsonSettingsStore
from polyglotic_desktop.adapters.sqlite_history import SqliteHistory
from polyglotic_desktop.core.history import KeepFor, Retention
from polyglotic_desktop.core.listening.sources import WHOLE_SYSTEM
from polyglotic_desktop.core.listening.timing import VAD_SAMPLE_RATE, CaptionId
from polyglotic_desktop.platform import clip_recorder
from polyglotic_desktop.platform.clip_store import ClipStore, flac
from polyglotic_desktop.platform.session_audio import SessionAudio
from polyglotic_desktop.ports.clips import ClipMode, Recording
from polyglotic_desktop.ui.settings import Settings

CAPTION = CaptionId("synthetic-retention-1")
ORIGINAL = "A synthetic lesson that may be kept."
FREQUENCY_HZ = 440
PCM = np.asarray(
    8192 * np.sin(2 * np.pi * FREQUENCY_HZ * np.arange(4000) / VAD_SAMPLE_RATE),
    dtype=np.int16,
)
SAVED_PCM = -PCM
SOURCE = str(WHOLE_SYSTEM)


def _wait_for(check, explanation: str, *, seconds: float = 5.0) -> None:
    cutoff = time.monotonic() + seconds
    while not check():
        assert time.monotonic() < cutoff, explanation
        QTest.qWait(10)


def probe(work: Path, case: str, *, stop_first: bool) -> None:
    seed = recorder.seed_data_folder
    wrap = recorder._install_main_wrappers
    server_factory = recorder.FakeServer
    init_clips = clip_recorder.ClipRecorder.__init__
    servers: list[recorder.FakeServer] = []
    captures: list[clip_recorder.ClipRecorder] = []
    rejected: list[Exception] = []
    session_ids: list[str] = []
    prompts: list[str] = []
    asks = case in {"ask-keep", "ask-discard"}
    expected = (
        KeepFor.ASK if asks else (KeepFor.NEVER if case == "never" else KeepFor.FOREVER)
    )

    def observe_server() -> recorder.FakeServer:
        server = server_factory()
        servers.append(server)
        return server

    def observe_clips(self, *args, **kwargs) -> None:
        init_clips(self, *args, **kwargs)
        captures.append(self)

    def seed_history(data, *, settings=None, **kwargs) -> None:
        seed(
            data,
            settings={
                **(settings or {}),
                "source_chosen": True,
                "whole_system": True,
                "history_enabled": True,
                "kept_session_notice_shown": True,
                "audio_clip_notice_seen": True,
            },
            **kwargs,
        )

    def install_probe(main_mod, log, state, *, on_exec, **kwargs) -> None:
        assert on_exec is not None

        def answer() -> None:
            dialog = QApplication.activeModalWidget()
            if dialog is None:
                return
            assert isinstance(dialog, QMessageBox)
            assert dialog.objectName() == "history.ask_before_quit"
            role = (
                QMessageBox.ButtonRole.DestructiveRole
                if case == "ask-discard"
                else QMessageBox.ButtonRole.AcceptRole
            )
            button = next(
                each for each in dialog.buttons() if dialog.buttonRole(each) == role
            )
            prompts.append(button.text())
            QTest.mouseClick(button, Qt.MouseButton.LeftButton)

        def start(app: QApplication) -> None:
            try:
                interface = state["interface"]
                desktop = state["desktop"]
                history = interface.history
                assert history is not None
                (clips,) = captures
                (server,) = servers
                desktop.show_window()
                interface.hub.window.go_to("settings")
                interface.hub.settings.show_section("keep_sessions")
                combo = interface.hub.settings.keep_for
                assert combo.isVisible() and combo.findData(expected) >= 0
                combo.setFocus()
                if case != "empty":
                    key = Qt.Key.Key_End if case == "never" else Qt.Key.Key_Down
                    QTest.keyClick(combo, key)
                assert desktop.settings.value.history_keep_for == expected.value

                window = interface.windows.windows[SOURCE]
                if not window.record_button.isChecked():
                    window.record_button.click()
                assert clips.mode(SOURCE) is ClipMode.SESSION
                session_id = history.session_id_for(SOURCE)
                session_ids.append(session_id)
                clips.frame(SOURCE, clips.clock(), PCM.astype(np.float32) / 32768)
                clips.drain()
                # The Saved clip is already intentional local data for this session.
                clips.store.append(
                    Recording(
                        "saved-copy", session_id, 0.0, ClipMode.SENTENCE, SOURCE, 0
                    ),
                    [(0, flac(SAVED_PCM))],
                )

                _wait_for(
                    lambda: any(
                        hello.get("purpose", "listen") == "listen"
                        for hello in server.hellos
                    ),
                    "the app did not open a listening session",
                )
                if case != "empty":
                    server.send_to_all(
                        {
                            "type": "caption_update",
                            "caption_id": str(CAPTION),
                            "source_id": SOURCE,
                            "kind": "finished",
                            "language": "en",
                            "languages_heard": ["en"],
                            "clauses": [{"original": ORIGINAL}],
                            "processing_ms": 5,
                        }
                    )
                    if case != "never":
                        _wait_for(
                            lambda: history.line_for(CAPTION) is not None,
                            "no archived line",
                        )
                        assert history.line_for(CAPTION).session_id == session_id
                    else:
                        _wait_for(
                            lambda: any(
                                line.caption_id == CAPTION
                                for line in window.canvas.lines_in_view()
                            ),
                            "the final caption did not reach the display",
                        )
                        assert history.line_for(CAPTION) is None

                if stop_first:
                    interface.hub.window.go_to("home")
                    stop = interface.hub.home.findChild(QPushButton, "picker.stop.0")
                    assert stop is not None and stop.isVisible() and stop.isEnabled()
                    QTest.mouseClick(stop, Qt.MouseButton.LeftButton)
                    _wait_for(
                        lambda: state["connection"].listening is None,
                        "Stop left listening active",
                    )
                    _wait_for(
                        lambda: clips.mode(SOURCE) is None, "recording did not seal"
                    )

                # The real tray Quit enters a modal loop in Ask mode only.
                QTimer.singleShot(0, answer)
            except (
                AssertionError,
                AttributeError,
                RuntimeError,
                TypeError,
                ValueError,
            ) as error:
                rejected.append(error)
                QTimer.singleShot(0, answer)
            finally:
                on_exec(app)

        wrap(main_mod, log, state, on_exec=start, **kwargs)

    with pytest.MonkeyPatch.context() as patches:
        patches.setattr(recorder, "seed_data_folder", seed_history)
        patches.setattr(recorder, "_install_main_wrappers", install_probe)
        patches.setattr(recorder, "FakeServer", observe_server)
        patches.setattr(clip_recorder.ClipRecorder, "__init__", observe_clips)
        receipt = recorder.run_scenario("normal_tray_quit", work)

    if rejected:
        raise rejected[0]
    assert receipt["exit_code"] == 0
    assert not receipt["running_note_left"]
    assert len(prompts) == int(asks)
    if asks:
        assert prompts == ["Don't keep" if case == "ask-discard" else "Keep them"]
    (session_id,) = session_ids
    data = work / "data"
    reopened = Settings(JsonSettingsStore(data / "settings.json"))
    assert reopened.value.history_keep_for == expected.value
    history = SqliteHistory(
        data / "history.db", rules=Retention(expected), now=datetime.now(UTC)
    )
    try:
        header = history.get_session(session_id)
        if case == "ask-keep":
            assert header is not None and header.ended_at is not None
            assert [
                line.original for line in history.lines_after(session_id, None, limit=2)
            ] == [ORIGINAL]
        else:
            assert header is None
    finally:
        history.close()

    store = ClipStore(data / "audio-clips.sqlite")
    assert store.session_audio(session_id) is None
    audio = SessionAudio(data / "session-recordings")
    folder = audio.root / session_id
    if case == "ask-keep":
        assert len(list(folder.glob("*.json"))) == 1
        assert len(list(folder.glob("*.opus"))) == 1
        session = audio.recorded_session(session_id)
        assert session is not None and session.has_history_timing
        chunks = list(session.playback(0, Event(), lambda _at: None))
        assert {rate for _, rate in chunks} == {VAD_SAMPLE_RATE}
        decoded = np.frombuffer(b"".join(chunk for chunk, _ in chunks), dtype="<i2")
        assert len(decoded) >= len(PCM)
        assert np.argmax(abs(np.fft.rfft(decoded[-len(PCM) :]))) == 110
    else:
        assert not folder.exists()
    saved = list(store.playback("saved-copy"))
    assert {sample_rate for _, sample_rate in saved} == {VAD_SAMPLE_RATE}
    assert b"".join(chunk for chunk, _ in saved) == SAVED_PCM.tobytes()


@pytest.mark.parametrize(
    ("case", "stop_first"),
    [
        ("ask-keep", True),
        ("ask-discard", True),
        ("never", True),
        ("empty", True),
        ("ask-keep", False),
        ("ask-discard", False),
    ],
)
@pytest.mark.row(117)
def test_real_quit_keeps_only_the_chosen_session_audio(
    tmp_path: Path, case: str, stop_first: bool
) -> None:
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "tests.shell.test_recording_retention_quit",
            str(tmp_path),
            case,
            "stop" if stop_first else "active",
        ],
        env=dict(os.environ, QT_QPA_PLATFORM="offscreen"),
        capture_output=True,
        text=True,
        timeout=70,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr


if __name__ == "__main__":
    probe(Path(sys.argv[1]), sys.argv[2], stop_first=sys.argv[3] == "stop")
