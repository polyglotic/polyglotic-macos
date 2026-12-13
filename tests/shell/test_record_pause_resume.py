"""The desktop keeps a captioned interval between two intentional recordings."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from math import ceil
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf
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
from polyglotic_desktop.platform.session_audio import SessionAudio
from polyglotic_desktop.ports.clips import ClipMode
from polyglotic_desktop.ports.history import SessionLine
from polyglotic_desktop.ui_next.session_playback import SessionPlayback

TEXT = (
    "First recorded passage",
    "Caption during the recording pause",
    "Second recorded passage",
)
FRAME_COUNT = VAD_SAMPLE_RATE // 4
OTHER_SESSION = "neighbour-recording"
TEXT_ONLY = "text-only-session"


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


def _add_other_sessions(work: Path) -> None:
    data = work / "data"
    session_id = (work / "recorded-session.txt").read_text(encoding="utf-8")
    archive = SqliteHistory(
        data / "history.db", rules=Retention(), now=datetime.now(UTC)
    )
    try:
        target = archive.get_session(session_id)
        assert target is not None
        at = datetime.fromisoformat(target.started_at) + timedelta(minutes=1)
        for session, title, start in (
            (OTHER_SESSION, "Another recording", at),
            (TEXT_ONLY, "Transcript only", at - timedelta(minutes=2)),
        ):
            header = replace(
                target,
                id=session,
                title=title,
                started_at=start.isoformat(),
                ended_at=(start + timedelta(seconds=8)).isoformat(),
            )
            assert archive.add_lines(
                header, [SessionLine(session, 1, header.started_at, title, "")]
            )
    finally:
        archive.close()
    writer = SessionAudio(data / "session-recordings", recover_on_open=False).open(
        OTHER_SESSION, SOURCE, "System audio", 0
    )
    try:
        writer.write(np.tile(_tone(1320), 32))
    finally:
        writer.close()


def _check_footer(
    session, footer: SessionPlayback, encoded_bytes: int, end_ms: int
) -> None:
    from polyglotic_desktop.ui_next.session_review_panel import formatted_audio_size

    assert footer.timeline.maximum() == end_ms
    minutes, seconds = divmod(end_ms // 1000, 60)
    assert f"{minutes}:{seconds:02}" in [
        label.text() for label in footer.findChildren(QLabel) if label.isVisible()
    ]
    menu = session.more_menu()
    delete_action = next(
        (
            action
            for action in menu.actions()
            if action.objectName() == "history.delete_audio"
        ),
        None,
    )
    assert delete_action is not None
    assert formatted_audio_size(encoded_bytes) in delete_action.text()
    assert "MiB" not in delete_action.text()
    assert footer.timeline.width() > footer.timeline.minimumSizeHint().width()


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
    line_start = encoded_bytes = audio_end = 0
    if not listening:
        (session_id,) = captured
        root = data / "session-recordings"
        assert {folder.name for folder in root.iterdir()} == {session_id, OTHER_SESSION}
        folder = root / session_id
        encoded_bytes = sum(file.stat().st_size for file in folder.glob("*.opus"))
        (other_file,) = (root / OTHER_SESSION).glob("*.opus")
        assert abs(encoded_bytes - other_file.stat().st_size) > 1024
        sidecars = sorted(folder.glob("*.json"))
        stretches = [json.loads(sidecar.read_bytes()) for sidecar in sidecars]
        assert len(stretches) == len(list(folder.glob("*.opus"))) == 2
        for sidecar, timing in zip(sidecars, stretches, strict=True):
            info = sf.info(sidecar.with_suffix(".opus"))
            assert info.subtype == "OPUS"
            duration = 1000 * info.frames / info.samplerate
            assert timing["end_ms"] == timing["start_ms"] + round(duration)
            # The UI slider includes the last decoded fraction of a millisecond.
            audio_end = max(audio_end, ceil(timing["start_ms"] + duration))
        assert stretches[1]["start_ms"] - stretches[0]["end_ms"] >= 2000
        archive = SqliteHistory(
            data / "history.db", rules=Retention(), now=datetime.now(UTC)
        )
        try:
            lines = archive.lines_after(session_id, None, limit=4)
            assert tuple(line.original for line in lines) == TEXT
            assert lines[2].start_ms is not None
            line_start = lines[2].start_ms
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
                    # Default settings: a Record press alone keeps the
                    # session's audio in History (2875, #349).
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
                        if button.isChecked() != active:
                            QTest.mouseClick(button, Qt.MouseButton.LeftButton)
                        assert button.isChecked() == active
                        assert capture.mode(SOURCE) is (
                            ClipMode.SESSION if active else None
                        )
                        assert state["connection"].listening is not None

                    def publish(index: int, at: float):
                        key = f"synthetic-resume-{index}"
                        text = TEXT[index]
                        # The fake audio source bypasses VAD sends. A real reply
                        # gets its line range from the client's sent-speech record.
                        listening = state["connection"].listening
                        assert listening is not None
                        end = at + 0.04
                        listening._remember_sent(key, "finished", at, end, end, None)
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
                                                "end": end,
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

                    def open_row(index: int) -> None:
                        rows = [
                            item
                            for position in range(page.list.count())
                            if (item := page.list.item(position)).data(
                                Qt.ItemDataRole.UserRole
                            )
                        ]
                        assert [
                            item.data(Qt.ItemDataRole.UserRole) for item in rows
                        ] == [OTHER_SESSION, session_id, TEXT_ONLY]
                        page.list.setCurrentItem(rows[index])
                        QTest.keyClick(page.list, Qt.Key.Key_Return)
                        app.processEvents()

                    open_row(1)
                    assert (
                        page.session is not None
                        and page.session.header.id == session_id
                    )
                    assert page.session.playback is not None
                    transcript = page.session.transcript
                    assert any(
                        TEXT[1] in transcript.item(index).text()
                        for index in range(transcript.count())
                    ), "the caption in the gap is missing from the Transcript"
                    footer = page.session.playback
                    _check_footer(page.session, footer, encoded_bytes, audio_end)
                    assert footer.timeline.has_gaps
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
                    played.clear()

                    positions: list[int | None] = []
                    footer.playing_position.connect(positions.append)
                    timed_row = next(
                        transcript.item(index)
                        for index in range(transcript.count())
                        if TEXT[2] in transcript.item(index).text()
                    )
                    transcript.scrollToItem(timed_row)
                    QTest.mouseClick(
                        transcript.viewport(),
                        Qt.MouseButton.LeftButton,
                        pos=transcript.visualItemRect(timed_row).center(),
                    )
                    assert positions and positions[0] == max(
                        line_start, stretches[1]["start_ms"]
                    )
                    (chunks,) = played
                    heard = _frequencies(chunks)
                    assert heard and all(abs(freq - 880) <= 10 for freq in heard), heard
                    played.clear()

                    page.session.back.click()
                    interface.hub.window.go_to("settings")
                    interface.hub.settings.show_section("text_size")
                    size = interface.hub.settings.text_size
                    QTest.mouseClick(size.buttons[-1], Qt.MouseButton.LeftButton)
                    assert size.value() == "largest"
                    interface.hub.window.go_to("history")
                    open_row(1)
                    assert (
                        page.session is not None and page.session.playback is not None
                    )
                    page.session.resize(560, page.session.height())
                    app.processEvents()
                    _check_footer(
                        page.session, page.session.playback, encoded_bytes, audio_end
                    )
                    page.session.back.click()
                    open_row(2)
                    assert (
                        page.session is not None and page.session.header.id == TEXT_ONLY
                    )
                    assert (
                        page.session.playback is None
                        and page.session.transcript.count() == 1
                    )
                    assert not played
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


@pytest.mark.row(114)
@pytest.mark.row(112)
@pytest.mark.row(113)
def test_record_button_pause_and_resume_reopen_one_session_with_a_playable_gap(
    tmp_path: Path,
) -> None:
    neighbour = tmp_path / "data" / "session-recordings" / OTHER_SESSION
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
        if stage == "record":
            _add_other_sessions(tmp_path)
            before = {item.name: item.read_bytes() for item in neighbour.iterdir()}
    assert before and before == {
        item.name: item.read_bytes() for item in neighbour.iterdir()
    }


if __name__ == "__main__":
    probe(Path(sys.argv[1]), listening=sys.argv[2] == "record")
