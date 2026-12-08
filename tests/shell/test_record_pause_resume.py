"""The desktop keeps a captioned interval between two intentional recordings."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

import numpy as np
import pytest
from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtGui import QEnterEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLabel
from tests.shell import recorder
from tests.shell.test_recording_retention_quit import SOURCE, _wait_for

from polyglotic_desktop.adapters.sqlite_history import SqliteHistory
from polyglotic_desktop.core.history import Retention
from polyglotic_desktop.core.listening.timing import VAD_SAMPLE_RATE
from polyglotic_desktop.platform import clip_recorder
from polyglotic_desktop.ports.clips import ClipMode

TEXT = (
    "First recorded passage",
    "Caption during the recording pause",
    "Second recorded passage",
)
FRAME_COUNT = VAD_SAMPLE_RATE // 4


def _tone(hz: int) -> np.ndarray:
    return (
        0.25 * np.sin(np.arange(FRAME_COUNT) * (2 * np.pi * hz / VAD_SAMPLE_RATE))
    ).astype(np.float32)


def _frequencies(chunks: list[tuple[bytes, int]]) -> list[float]:
    result = []
    for data, rate in chunks:
        assert rate == VAD_SAMPLE_RATE
        pcm = np.frombuffer(data, dtype="<i2")
        if len(pcm) >= 1600 and np.max(np.abs(pcm)) > 1000:
            bins = np.fft.rfftfreq(len(pcm), 1 / rate)
            result.append(float(bins[np.argmax(np.abs(np.fft.rfft(pcm)))]))
    return result


def probe(work: Path, *, listening: bool) -> None:
    seed = recorder.seed_data_folder
    wrap = recorder._install_main_wrappers
    real_server = recorder.FakeServer
    real_recorder = clip_recorder.ClipRecorder.__init__
    servers: list[recorder.FakeServer] = []
    clips: list[clip_recorder.ClipRecorder] = []
    failures: list[Exception] = []
    data = work / "data"
    identity = work / "recorded-session.txt"
    captured = [] if listening else [identity.read_text(encoding="utf-8")]
    played: list[list[tuple[bytes, int]]] = []
    stretches: list[dict[str, int]] = []
    if not listening:
        (session_id,) = captured
        root = data / "session-recordings"
        assert [folder.name for folder in root.iterdir()] == [session_id]
        folder = root / session_id
        stretches = [
            json.loads(sidecar.read_bytes())
            for sidecar in sorted(folder.glob("*.json"))
        ]
        assert len(stretches) == len(list(folder.glob("*.opus"))) == 2
        assert stretches[1]["start_ms"] - stretches[0]["end_ms"] >= 2000
        archive = SqliteHistory(
            data / "history.db", rules=Retention(), now=datetime.now(UTC)
        )
        try:
            lines = archive.lines_after(session_id, None, limit=4)
            assert tuple(line.original for line in lines) == TEXT
            gap_at = json.loads(lines[1].words_json)[0]["start_ms"]
            assert stretches[0]["end_ms"] < gap_at < stretches[1]["start_ms"]
        finally:
            archive.close()

    def seed_profile(path, *, settings=None, **kwargs) -> None:
        if not listening:
            return  # Reopen the same profile and its original settings.
        seed(
            path,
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

    def observe_server():
        server = real_server()
        servers.append(server)
        return server

    def observe_recorder(self, *args, **kwargs) -> None:
        real_recorder(self, *args, **kwargs)
        clips.append(self)

    def observe_sound(self, chunks, _hush, finished, _fallback=None) -> None:
        played.append(list(chunks()))
        finished(True)

    def install_probe(main_mod, log, state, *, on_exec, **kwargs) -> None:
        assert on_exec is not None

        def exercise(app) -> None:
            try:
                interface = state["interface"]
                capture = clips[-1]
                server = servers[-1]
                if listening:
                    history = interface.history
                    assert history is not None
                    window = interface.windows.windows[SOURCE]
                    button = window.record_button
                    _wait_for(
                        lambda: any(
                            hello.get("purpose", "listen") == "listen"
                            for hello in server.hellos
                        ),
                        "the desktop did not start listening",
                    )
                    desktop = state["desktop"]
                    desktop.show_window()
                    interface.hub.window.go_to("settings")
                    interface.hub.settings.show_section("recording_mode")
                    chooser = interface.hub.settings.audio_clips.mode
                    assert chooser.isVisible()
                    QTest.keyClick(chooser, Qt.Key.Key_End)
                    assert (
                        desktop.settings.value.audio_clip_mode == ClipMode.SESSION.value
                    )
                    interface.hub.window.go_to("home")
                    assert not button.isHidden(), (
                        "History did not enable Caption Record"
                    )

                    def press(active: bool) -> None:
                        local = QPointF(window.width() // 2, 25)
                        global_point = QPointF(window.mapToGlobal(local.toPoint()))
                        QApplication.sendEvent(
                            window, QEnterEvent(local, local, global_point)
                        )
                        _wait_for(
                            button.isVisible, "the Caption Record control is hidden"
                        )
                        QTest.mouseClick(button, Qt.MouseButton.LeftButton)
                        assert button.isChecked() == active
                        assert capture.mode(SOURCE) is (
                            ClipMode.SESSION if active else None
                        )
                        assert state["connection"].listening is not None

                    def publish(index: int, at: float):
                        key = f"synthetic-resume-{index}"
                        text = TEXT[index]
                        server.send_to_all(
                            {
                                "type": "caption_update",
                                "caption_id": key,
                                "source_id": SOURCE,
                                "kind": "finished",
                                "language": "en",
                                "languages_heard": ["en"],
                                "clauses": [
                                    {
                                        "original": text,
                                        "words": [
                                            {
                                                "original": [0, len(text.split()[0])],
                                                "start": at,
                                                "end": at + 0.04,
                                            }
                                        ],
                                    }
                                ],
                                "processing_ms": 5,
                            }
                        )
                        _wait_for(lambda: history.line_for(key) is not None, text)
                        return history.line_for(key)

                    press(True)
                    start = capture.clock()
                    capture.frame(SOURCE, start, _tone(440))
                    first = publish(0, start + 0.02)
                    assert first is not None
                    QTest.qWait(280)
                    press(False)
                    capture.drain()

                    QTest.qWait(300)
                    gap = publish(1, capture.clock())
                    assert gap is not None and gap.session_id == first.session_id
                    QTest.qWait(2100)

                    press(True)
                    start = capture.clock()
                    capture.frame(SOURCE, start, _tone(880))
                    last = publish(2, start + 0.02)
                    assert last is not None and last.session_id == first.session_id
                    captured.append(first.session_id)
                else:
                    (session_id,) = captured
                    page = interface.history_page
                    assert page is not None
                    state["desktop"].show_window()
                    interface.hub.window.go_to("history")
                    row = next(
                        item
                        for index in range(page.list.count())
                        if (item := page.list.item(index)).data(
                            Qt.ItemDataRole.UserRole
                        )
                        == session_id
                    )
                    page.list.setCurrentItem(row)
                    QTest.keyClick(page.list, Qt.Key.Key_Return)
                    assert (
                        page.session is not None and page.session.playback is not None
                    )
                    transcript = page.session.transcript
                    assert any(
                        TEXT[1] in transcript.item(index).text()
                        for index in range(transcript.count())
                    ), "the caption in the gap is missing from the Transcript"
                    footer = page.session.playback
                    assert any(
                        label.isVisible() and label.text() == "Gaps not recorded"
                        for label in footer.findChildren(QLabel)
                    )
                    QTest.mouseClick(footer.play, Qt.MouseButton.LeftButton)
                    (chunks,) = played
                    heard = _frequencies(chunks)
                    assert any(abs(freq - 440) <= 10 for freq in heard), heard
                    assert any(abs(freq - 880) <= 10 for freq in heard), heard
                    assert sum(len(pcm) for pcm, _ in chunks) < 2 * VAD_SAMPLE_RATE
                    played.clear()

                    gap_center = (stretches[0]["end_ms"] + stretches[1]["start_ms"]) / 2
                    timeline = footer.timeline
                    ratio = gap_center / timeline.maximum()
                    QTest.mouseClick(
                        timeline,
                        Qt.MouseButton.LeftButton,
                        pos=QPoint(
                            round(timeline.width() * ratio), timeline.height() // 2
                        ),
                    )
                    assert (
                        stretches[0]["end_ms"]
                        < timeline.value()
                        < stretches[1]["start_ms"]
                    )
                    QTest.mouseClick(footer.play, Qt.MouseButton.LeftButton)
                    (chunks,) = played
                    heard = _frequencies(chunks)
                    assert any(abs(freq - 880) <= 10 for freq in heard), heard
                    assert all(abs(freq - 440) > 10 for freq in heard), heard
            except (
                AssertionError,
                AttributeError,
                RuntimeError,
                StopIteration,
            ) as error:
                failures.append(error)
            finally:
                on_exec(app)

        wrap(main_mod, log, state, on_exec=exercise, **kwargs)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(recorder, "seed_data_folder", seed_profile)
        patch.setattr(recorder, "_install_main_wrappers", install_probe)
        patch.setattr(recorder, "FakeServer", observe_server)
        patch.setattr(recorder._FakeSpeaker, "play_clip", observe_sound, raising=False)
        patch.setattr(clip_recorder.ClipRecorder, "__init__", observe_recorder)
        receipt = recorder.run_scenario("normal_tray_quit", work)
        if failures:
            print(f"Private journey assertion: {failures[0]}", file=sys.stderr)
            raise failures[0]
        assert receipt["exit_code"] == 0 and not receipt["running_note_left"]
        if listening:
            (session_id,) = captured
            identity.write_text(session_id, encoding="utf-8")


def test_record_button_pause_and_resume_reopen_one_session_with_a_playable_gap(
    tmp_path: Path,
) -> None:
    for stage in ("record", "reopen"):
        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "tests.shell.test_record_pause_resume",
                str(tmp_path),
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
    probe(Path(sys.argv[1]), listening=sys.argv[2] == "record")
