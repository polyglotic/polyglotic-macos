"""End-to-end journey: recordings play everywhere under defaults with karaoke."""

from __future__ import annotations

import math
import os
import subprocess
import sys
import time
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf
from PySide6.QtWidgets import QApplication
from tests.shell import recorder
from tests.shell.test_recording_retention_quit import SOURCE, _wait_for

from polyglotic_desktop.core.listening.timing import VAD_SAMPLE_RATE, CaptionId
from polyglotic_desktop.platform import clip_recorder
from polyglotic_desktop.ports.clips import ClipMode
from polyglotic_desktop.ui_next.archive_presentation import (
    PLAYING_LINE_ROLE,
    PLAYING_WORD_ROLE,
)

AUDIO_FIXTURE = (
    Path(__file__).resolve().parents[1] / "audio" / "fleurs-en-558-speech.opus"
)
LINE_TEXT = "This public recording plays back clearly."


def _rms_dbfs(chunks: list[tuple[bytes, int]]) -> float:
    pcm = np.concatenate(
        [np.frombuffer(data, dtype="<i2") for data, _ in chunks if data]
    )
    if pcm.size == 0:
        return -180.0
    rms = float(np.sqrt(np.mean((pcm.astype(np.float64) / 32768.0) ** 2)))
    return -180.0 if rms <= 1e-9 else 20.0 * math.log10(rms)


def _public_speech() -> np.ndarray:
    samples, rate = sf.read(str(AUDIO_FIXTURE), dtype="float32")
    if samples.ndim > 1:
        samples = samples.mean(axis=1)
    if rate != VAD_SAMPLE_RATE:
        n = round(len(samples) * VAD_SAMPLE_RATE / rate)
        x_old = np.linspace(0.0, 1.0, len(samples), endpoint=False)
        x_new = np.linspace(0.0, 1.0, n, endpoint=False)
        samples = np.interp(x_new, x_old, samples).astype(np.float32)
    return samples[: VAD_SAMPLE_RATE * 3]


def probe(work: Path) -> None:
    seed = recorder.seed_data_folder
    wrap = recorder._install_main_wrappers
    real_server = recorder.FakeServer
    real_recorder = clip_recorder.ClipRecorder.__init__
    servers: list[recorder.FakeServer] = []
    clips_list: list[clip_recorder.ClipRecorder] = []
    played: list[list[tuple[bytes, int]]] = []
    failures: list[Exception] = []

    def seed_profile(path, *, settings=None, **kwargs) -> None:
        # Fresh profile defaults with History active (as in Preview).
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
        clips_list.append(self)

    def observe_play_clip(self, chunks, sounding, finished, _fallback=None) -> None:
        blocks = list(chunks())
        played.append(blocks)
        if blocks:
            dur = sum(len(b) / (2 * r) for b, r in blocks)
            sounding(time.perf_counter(), dur)
        finished(bool(blocks))

    def install_probe(main_mod, log, state, *, on_exec, **kwargs) -> None:
        assert on_exec is not None

        def exercise(app: QApplication) -> None:
            try:
                interface = state["interface"]
                history = interface.history
                assert history is not None
                capture = clips_list[-1]
                server = servers[-1]
                window = interface.windows.windows[SOURCE]

                _wait_for(
                    lambda: any(
                        hello.get("purpose", "listen") == "listen"
                        for hello in server.hellos
                    ),
                    "listening did not start",
                )
                # Under defaults (KeepFor.FOREVER), session recording starts
                # automatically without needing a manual click on Record.
                _wait_for(
                    lambda: capture.mode(SOURCE) is ClipMode.SESSION,
                    "session recording did not start automatically under defaults",
                )
                assert window.record_button.isChecked()

                speech = _public_speech()
                start = capture.clock()
                step = VAD_SAMPLE_RATE // 4
                for idx in range(0, len(speech), step):
                    capture.frame(
                        SOURCE, start + idx / VAD_SAMPLE_RATE, speech[idx : idx + step]
                    )
                capture.drain()

                # Simulate CaptionTiming's 0.5 s LEAD_IN starting slightly before
                # capture opened (start - 0.25 < ring.first) to cover the ring bug.
                caption_id = "journey-cap-1"
                end = start + len(speech) / VAD_SAMPLE_RATE - 0.1
                capture.mark(SOURCE, caption_id, start - 0.25, end)
                listening = state["connection"].listening
                assert listening is not None
                listening._remember_sent(caption_id, "finished", start, end, end, None)
                server.send_to_all(
                    {
                        "type": "caption_update",
                        "caption_id": caption_id,
                        "source_id": SOURCE,
                        "kind": "finished",
                        "language": "en",
                        "languages_heard": ["en"],
                        "clauses": [
                            {
                                "original": LINE_TEXT,
                                "words": [
                                    {
                                        "original": [0, 4],
                                        "start": start,
                                        "end": start + 0.5,
                                    },
                                    {
                                        "original": [5, 11],
                                        "start": start + 0.5,
                                        "end": start + 1.2,
                                    },
                                    {
                                        "original": [12, 21],
                                        "start": start + 1.2,
                                        "end": end,
                                    },
                                ],
                            }
                        ],
                        "processing_ms": 5,
                    }
                )
                _wait_for(
                    lambda: history.line_for(caption_id) is not None,
                    "finished caption did not reach History",
                )
                ref = history.line_for(caption_id)
                assert ref is not None
                session_id = ref.session_id

                # Save one sentence from the live caption.
                _wait_for(
                    lambda: any(
                        str(ln.caption_id) == caption_id
                        for ln in window.canvas.lines_in_view()
                    ),
                    "caption did not reach caption window",
                )
                live_line = next(
                    ln
                    for ln in window.canvas.lines_in_view()
                    if str(ln.caption_id) == caption_id
                )
                assert window.save_line(live_line.key)
                capture.drain()

                # (d) Live Transcript playback during capture.
                interface.transcripts.show(SOURCE)
                live_win = interface.transcripts.shown[SOURCE]
                _wait_for(
                    lambda: live_win.live_player is not None,
                    "live transcript player did not appear",
                )
                assert live_win.live_player is not None
                played.clear()
                live_win.live_player.play.click()
                assert played and _rms_dbfs(played[-1]) > -45.0
                # Karaoke highlights word on seek while paused/stopped.
                live_win.live_player.timeline.setValue(
                    max(
                        1,
                        round((start - history.clock_origin.monotonic_s + 0.2) * 1000),
                    )
                )
                app.processEvents()
                assert live_win.list.said_now

                # End session cleanly so files seal on disk.
                capture.end_session()
                capture.drain()
                assert history.recorder.flush()

                # (a) History -> session -> play.
                state["desktop"].show_window()
                interface.hub.window.go_to("history")
                history_page = interface.history_page
                assert history_page is not None
                history_page.refresh()
                assert history_page.open_session(session_id)
                session_page = history_page.session
                assert session_page is not None and session_page.playback is not None
                played.clear()
                session_page.playback.play.click()
                assert played and _rms_dbfs(played[-1]) > -45.0

                # (b) Session transcript -> play a line (+ karaoke check).
                played.clear()
                assert session_page.play_recorded_line(ref.line_number)
                assert played and _rms_dbfs(played[-1]) > -45.0
                item = session_page.transcript.item(0)
                assert item is not None
                assert item.data(PLAYING_LINE_ROLE)
                assert item.data(PLAYING_WORD_ROLE) == (0, 4)

                # (c) Words -> saved sentences -> play real clip (not TTS).
                interface.hub.window.go_to("words")
                words = interface.hub.words
                assert words is not None
                words.refresh()
                app.processEvents()
                rows = words.sentences._row_list
                assert rows, "saved sentence missing from Words"
                row = rows[0]
                assert row.has_clip
                assert not row.tts_label.isVisible()
                played.clear()
                row.play.click()
                assert played and _rms_dbfs(played[-1]) > -45.0
                assert CaptionId(caption_id) is not None
            except Exception as error:  # noqa: BLE001 - propagate from Qt slot
                failures.append(error)
            finally:
                on_exec(app)

        wrap(main_mod, log, state, on_exec=exercise, **kwargs)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(recorder, "seed_data_folder", seed_profile)
        patch.setattr(recorder, "_install_main_wrappers", install_probe)
        patch.setattr(recorder, "FakeServer", observe_server)
        patch.setattr(
            recorder._FakeSpeaker, "play_clip", observe_play_clip, raising=False
        )
        patch.setattr(clip_recorder.ClipRecorder, "__init__", observe_recorder)
        receipt = recorder.run_scenario("normal_tray_quit", work)
        if failures:
            print(f"2941 journey failure: {failures[0]}", file=sys.stderr)
            raise failures[0]
        assert receipt["exit_code"] == 0 and not receipt["running_note_left"]


def test_recordings_play_everywhere_under_defaults(tmp_path: Path) -> None:
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "tests.shell.test_recordings_play_everywhere_journey",
            str(tmp_path),
        ],
        env=dict(os.environ, QT_QPA_PLATFORM="offscreen"),
        capture_output=True,
        text=True,
        timeout=90,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr


if __name__ == "__main__":
    probe(Path(sys.argv[1]))
