"""End-to-end journey: recordings play everywhere under defaults with karaoke."""

from __future__ import annotations

import json
import math
import os
import sqlite3
import subprocess
import sys
import time
import traceback
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication, QMessageBox
from tests.shell import recorder
from tests.shell.test_recording_retention_quit import SOURCE, _wait_for

from polyglotic_desktop.core.listening.clip_limits import MARGIN
from polyglotic_desktop.core.listening.timing import VAD_SAMPLE_RATE, CaptionId
from polyglotic_desktop.platform import clip_recorder
from polyglotic_desktop.ports.clips import ClipMode
from polyglotic_desktop.ui.delete_learning import DeleteLearningDialog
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
                interface.windows.set_captioned([])
                history.finish_session()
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


def _synthetic_two_tone() -> np.ndarray:
    """3.5 s identifiable PCM:
    0.0..0.5 s: +0.85 guard
    0.5..1.5 s: 440 Hz tone (line 1)
    1.5..2.0 s: -0.85 guard
    2.0..3.0 s: 752 Hz tone (line 2)
    3.0..3.5 s: +0.85 guard
    """
    half = VAD_SAMPLE_RATE // 2
    sec = VAD_SAMPLE_RATE
    t = np.arange(sec, dtype=np.float32) / VAD_SAMPLE_RATE
    g1 = np.full(half, 0.85, dtype=np.float32)
    tone1 = (0.35 * np.sin(2 * np.pi * 440.0 * t)).astype(np.float32)
    g2 = np.full(half, -0.85, dtype=np.float32)
    tone2 = (0.35 * np.sin(2 * np.pi * 752.0 * t)).astype(np.float32)
    g3 = np.full(half, 0.85, dtype=np.float32)
    return np.concatenate((g1, tone1, g2, tone2, g3))


def _feed_frames(
    capture: clip_recorder.ClipRecorder, start: float, pcm: np.ndarray
) -> None:
    step = VAD_SAMPLE_RATE // 4
    for idx in range(0, len(pcm), step):
        capture.frame(SOURCE, start + idx / VAD_SAMPLE_RATE, pcm[idx : idx + step])
    capture.drain()


def _deliver_finished_caption(
    server: recorder.FakeServer,
    listening: object,
    capture: clip_recorder.ClipRecorder,
    caption_id: str,
    text: str,
    start: float,
    end: float,
    *,
    mark_clip: bool = True,
) -> None:
    if mark_clip:
        capture.mark(SOURCE, caption_id, start, end)
    listening._remember_sent(caption_id, "finished", start, end, end, None)  # type: ignore[attr-defined]
    server.send_to_all(
        {
            "type": "caption_update",
            "caption_id": caption_id,
            "source_id": SOURCE,
            "kind": "finished",
            "language": "en",
            "languages_heard": ["en"],
            "clauses": [{"original": text}],
            "processing_ms": 5,
        }
    )


def _click_modal_button(
    object_name: str,
    role: QMessageBox.ButtonRole | None = None,
    *,
    standard: QMessageBox.StandardButton | None = None,
    check_delete_saved: bool | None = None,
) -> None:
    def _act() -> None:
        dialog = QApplication.activeModalWidget()
        if not isinstance(dialog, QMessageBox) or dialog.objectName() != object_name:
            QTimer.singleShot(30, _act)
            return
        if check_delete_saved is not None and (box := dialog.checkBox()) is not None:
            assert box.isChecked() is check_delete_saved
        if standard is not None:
            button = dialog.button(standard)
            assert button is not None
            button.click()
            return
        assert role is not None
        button = next(b for b in dialog.buttons() if dialog.buttonRole(b) == role)
        button.click()

    QTimer.singleShot(30, _act)


def _answer_delete_learning(*, on_this_pc: bool) -> None:
    def _act() -> None:
        dialog = QApplication.activeModalWidget()
        if not isinstance(dialog, DeleteLearningDialog):
            QTimer.singleShot(30, _act)
            return
        dialog.on_this_pc.setChecked(on_this_pc)
        dialog.accept()

    QTimer.singleShot(30, _act)


def _clip_rows(data_dir: Path) -> list[tuple[int, str, str, float, str, bytes]]:
    db_path = data_dir / "audio-clips.sqlite"
    if not db_path.exists():
        return []
    with closing(sqlite3.connect(db_path)) as db:
        tables = {
            row[0]
            for row in db.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }
        if "recordings" not in tables or "blocks" not in tables:
            return []
        return [
            (int(r[0]), str(r[1]), str(r[2]), float(r[3]), str(r[4]), bytes(r[5]))
            for r in db.execute(
                "SELECT r.rowid, r.id, r.session, r.created, r.mode, b.audio "
                "FROM recordings r JOIN blocks b ON b.recording=r.id "
                "WHERE r.removed_at IS NULL ORDER BY r.id, b.position"
            ).fetchall()
        ]


def _run_shell_case(
    work: Path,
    *,
    seed: bool,
    exercise_fn,
    offline: bool = False,
    welcome_epoch: str | None = None,
    learning_states: list[dict[str, object]] | None = None,
    extra_settings: dict[str, object] | None = None,
) -> None:
    real_seed = recorder.seed_data_folder
    wrap = recorder._install_main_wrappers
    real_server = recorder.FakeServer
    real_recorder = clip_recorder.ClipRecorder.__init__
    servers: list[recorder.FakeServer] = []
    clips_list: list[clip_recorder.ClipRecorder] = []
    played: list[list[tuple[bytes, int]]] = []
    spoken: list[tuple[str, str]] = []
    failures: list[Exception] = []

    def seed_profile(path, *, settings=None, **kwargs) -> None:
        if not seed:
            return
        real_seed(
            path,
            settings={
                **(settings or {}),
                "source_chosen": True,
                "whole_system": True,
                "history_enabled": True,
                "kept_session_notice_shown": True,
                "audio_clip_notice_seen": True,
                **(extra_settings or {}),
            },
            **kwargs,
        )

    def observe_server():
        server = real_server()
        if welcome_epoch is not None:
            server.welcome = server.welcome | {"learning_epoch": welcome_epoch}
        if learning_states:
            server.learning_states.extend(learning_states)
        if offline:
            from tests.fake_server import refuse

            server.script = [refuse({"type": "error", "code": "offline"}, 1013)] * 5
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

    def observe_speak(self, text: str, voice: str, *args, **kwargs) -> None:
        spoken.append((text, voice))
        finished = args[1] if len(args) > 1 else kwargs.get("finished")
        if callable(finished):
            finished()

    def install_probe(main_mod, log, state, *, on_exec, **kwargs) -> None:
        assert on_exec is not None

        def run(app: QApplication) -> None:
            try:
                exercise_fn(
                    app,
                    state,
                    clips_list[-1],
                    servers[-1],
                    played,
                    spoken,
                )
            except Exception as error:  # noqa: BLE001 - propagate from Qt slot
                failures.append(error)
            finally:
                on_exec(app)

        wrap(main_mod, log, state, on_exec=run, **kwargs)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(recorder, "seed_data_folder", seed_profile)
        patch.setattr(recorder, "_install_main_wrappers", install_probe)
        patch.setattr(recorder, "FakeServer", observe_server)
        patch.setattr(
            recorder._FakeSpeaker, "play_clip", observe_play_clip, raising=False
        )
        patch.setattr(recorder._FakeSpeaker, "speak", observe_speak, raising=False)
        patch.setattr(clip_recorder.ClipRecorder, "__init__", observe_recorder)
        receipt = recorder.run_scenario("normal_tray_quit", work)
        if failures:
            traceback.print_exception(failures[0])
            raise failures[0]
        assert receipt["exit_code"] == 0 and not receipt["running_note_left"]


def _probe_case(work: Path, case: str, stage: str) -> None:
    data = work / "data"
    oracle_file = work / "oracles.json"

    if case == "survives":
        if stage == "save":

            def exercise(app, state, capture, server, played, spoken) -> None:
                interface = state["interface"]
                history = interface.history
                assert history is not None
                window = interface.windows.windows[SOURCE]
                _wait_for(
                    lambda: capture.mode(SOURCE) is ClipMode.SESSION,
                    "session recording did not start",
                )
                pcm = _synthetic_two_tone()
                start = capture.clock()
                _feed_frames(capture, start, pcm)

                listening = state["connection"].listening
                assert listening is not None
                t1_start, t1_end = start + 0.5, start + 1.5
                t2_start, t2_end = start + 2.0, start + 3.0
                _deliver_finished_caption(
                    server,
                    listening,
                    capture,
                    "cap-live-1",
                    "Live saved interval.",
                    t1_start,
                    t1_end,
                )
                _deliver_finished_caption(
                    server,
                    listening,
                    capture,
                    "cap-post-2",
                    "History saved interval.",
                    t2_start,
                    t2_end,
                )
                _wait_for(
                    lambda: (
                        history.line_for("cap-live-1") is not None
                        and history.line_for("cap-post-2") is not None
                    ),
                    "captions did not reach History",
                )
                ref1 = history.line_for("cap-live-1")
                ref2 = history.line_for("cap-post-2")
                assert ref1 is not None and ref2 is not None
                session_id = ref1.session_id

                # Save line 1 LIVE via visible CaptionWindow control.
                _wait_for(
                    lambda: any(
                        str(ln.caption_id) == "cap-live-1"
                        for ln in window.canvas.lines_in_view()
                    ),
                    "live line 1 did not appear",
                )
                live_line = next(
                    ln
                    for ln in window.canvas.lines_in_view()
                    if str(ln.caption_id) == "cap-live-1"
                )
                assert window.save_line(live_line.key)
                capture.drain()

                # Independent span oracle for live line 1 directly from synthetic PCM.
                margin_frames = round(MARGIN.value * VAD_SAMPLE_RATE)
                start_f = round(start * VAD_SAMPLE_RATE)
                l1_a = max(
                    0, round(t1_start * VAD_SAMPLE_RATE) - margin_frames - start_f
                )
                l1_b = min(
                    len(pcm), round(t1_end * VAD_SAMPLE_RATE) + margin_frames - start_f
                )
                oracle_live = np.rint(
                    np.clip(pcm[l1_a:l1_b], -1, 32767 / 32768) * 32768
                ).astype("<i2")

                # Finalise session cleanly so Opus seals on disk.
                capture.end_session()
                capture.drain()
                interface.windows.set_captioned([])
                history.finish_session()
                assert history.recorder.flush()

                # Read sealed Opus span oracle for line 2 independently (before History save).
                archive = interface.history_archive
                assert archive is not None
                (row2,) = archive.open_at(session_id, ref2.line_number, limit=1)
                assert row2.start_ms is not None and row2.end_ms is not None
                (sidecar,) = sorted(
                    (data / "session-recordings" / session_id).glob("*.json")
                )
                meta = json.loads(sidecar.read_text(encoding="utf-8"))
                st_start_f = round(meta["start_ms"] * VAD_SAMPLE_RATE / 1000)
                margin_ms = round(MARGIN.value * 1000)
                c2_start_f = round(
                    max(0, row2.start_ms - margin_ms) * VAD_SAMPLE_RATE / 1000
                )
                c2_end_f = round((row2.end_ms + margin_ms) * VAD_SAMPLE_RATE / 1000)
                opus_path = sidecar.with_suffix(".opus")
                opus_info = sf.info(opus_path)
                eff_a = max(c2_start_f, st_start_f)
                eff_b = min(c2_end_f, st_start_f + opus_info.frames)
                o2_f32, o2_rate = sf.read(
                    opus_path,
                    start=eff_a - st_start_f,
                    frames=eff_b - eff_a,
                    dtype="float32",
                )
                assert o2_rate == VAD_SAMPLE_RATE
                oracle_post = np.rint(
                    np.clip(o2_f32, -1, 32767 / 32768) * 32768
                ).astype("<i2")

                # Save line 2 AFTER FINALISATION via visible History SessionPage control.
                state["desktop"].show_window()
                interface.hub.window.go_to("history")
                history_page = interface.history_page
                assert history_page is not None
                history_page.refresh()
                assert history_page.open_session(session_id)
                session_page = history_page.session
                assert session_page is not None
                line2_obj = next(
                    session_page.transcript.lines[i]
                    for i in range(len(session_page.transcript.lines))
                    if session_page.transcript.lines[i].key == ref2.line_number
                )
                assert session_page.transcript.save_line(line2_obj)
                capture.drain()

                # Delete session audio via visible History SessionPage control.
                assert session_page.playback is not None
                _click_modal_button(
                    "history.confirm_delete_audio",
                    QMessageBox.ButtonRole.DestructiveRole,
                )
                session_page.playback.confirm_delete_audio()
                _wait_for(
                    lambda: not (data / "session-recordings" / session_id).exists(),
                    "session audio folder was not deleted",
                )
                capture.drain()

                # Persist independent oracles for the restarted process to check.
                (work / "oracle_live.pcm").write_bytes(oracle_live.tobytes())
                (work / "oracle_post.pcm").write_bytes(oracle_post.tobytes())
                oracle_file.write_text(
                    json.dumps({"session_id": session_id}), encoding="utf-8"
                )

            _run_shell_case(work, seed=True, exercise_fn=exercise)
        else:

            def verify(app, state, capture, server, played, spoken) -> None:
                info = json.loads(oracle_file.read_text(encoding="utf-8"))
                session_id = info["session_id"]
                assert not (data / "session-recordings" / session_id).exists()
                rows_in_db = _clip_rows(data)
                assert len(rows_in_db) == 2
                assert {r[4] for r in rows_in_db} == {ClipMode.SENTENCE}

                interface = state["interface"]
                state["desktop"].show_window()
                interface.hub.window.go_to("words")
                words = interface.hub.words
                assert words is not None
                words.refresh()
                app.processEvents()
                rows = words.sentences._row_list
                assert len(rows) == 2, f"expected 2 saved sentences, got {len(rows)}"

                by_text = {r.sentence.original: r for r in rows}
                expected_by_text = {
                    "Live saved interval.": (work / "oracle_live.pcm").read_bytes(),
                    "History saved interval.": (work / "oracle_post.pcm").read_bytes(),
                }
                spoken.clear()
                for text, expected_bytes in expected_by_text.items():
                    row = by_text[text]
                    assert row.has_clip, f"{text!r} lost its owned clip after restart"
                    assert not row.tts_label.isVisible()
                    played.clear()
                    row.play.click()
                    app.processEvents()
                    assert played and played[-1], f"{text!r} emitted no clip bytes"
                    actual_bytes = b"".join(b for b, _r in played[-1])
                    assert actual_bytes == expected_bytes, (
                        f"{text!r} bytes differed: got {len(actual_bytes)} vs {len(expected_bytes)}"
                    )
                assert spoken == [], f"unexpected voice fallback: {spoken}"

            _run_shell_case(work, seed=False, exercise_fn=verify)

    elif case == "deleted_resync":
        if stage == "delete":

            def exercise(app, state, capture, server, played, spoken) -> None:
                interface = state["interface"]
                history = interface.history
                assert history is not None
                window = interface.windows.windows[SOURCE]
                _wait_for(
                    lambda: capture.mode(SOURCE) is ClipMode.SESSION,
                    "session recording did not start",
                )
                pcm = _synthetic_two_tone()
                start = capture.clock()
                _feed_frames(capture, start, pcm)
                listening = state["connection"].listening
                assert listening is not None
                _deliver_finished_caption(
                    server,
                    listening,
                    capture,
                    "cap-del-1",
                    "Delete before finalise A.",
                    start + 0.5,
                    start + 1.5,
                )
                _deliver_finished_caption(
                    server,
                    listening,
                    capture,
                    "cap-del-2",
                    "Delete before finalise B.",
                    start + 2.0,
                    start + 3.0,
                )
                _wait_for(
                    lambda: (
                        history.line_for("cap-del-1") is not None
                        and history.line_for("cap-del-2") is not None
                    ),
                    "captions did not reach History",
                )
                # Save A via live clipping while capture is still open.
                _wait_for(
                    lambda: any(
                        str(ln.caption_id) == "cap-del-1"
                        for ln in window.canvas.lines_in_view()
                    ),
                    "cap-del-1 missing from window",
                )
                line1 = next(
                    ln
                    for ln in window.canvas.lines_in_view()
                    if str(ln.caption_id) == "cap-del-1"
                )
                assert window.save_line(line1.key)
                capture.drain()

                # Queue B as a pending live span while session writer is still open.
                ref2 = history.line_for("cap-del-2")
                assert ref2 is not None
                assert history.recorder.flush()
                vocab = interface.hub.words.learners[0].vocabulary
                sent_b = vocab.save_sentence(
                    (),
                    "Delete before finalise B.",
                    "",
                    session_id=ref2.session_id,
                    line_number=ref2.line_number,
                    spoken_language="en",
                )
                # Delete BOTH sentences BEFORE live finalisation.
                sent_ids = [s.id for s in list(vocab.sentences)]
                assert len(sent_ids) == 2 and sent_b.id in sent_ids
                for sid in sent_ids:
                    vocab.unsave_sentence(sid, keep_clip=False)
                capture.drain()

                # Now finish late capture (live finalisation).
                capture.end_session()
                capture.drain()
                assert history.recorder.flush()
                oracle_file.write_text(json.dumps({"ids": sent_ids}), encoding="utf-8")

            _run_shell_case(work, seed=True, exercise_fn=exercise)
        else:
            # Restart with stale sync & +30 s clock epoch.
            skewed_at = (datetime.now(UTC) + timedelta(seconds=30)).isoformat()
            stale_state: dict[str, object] = {
                "type": "learning_state",
                "cursor": "99",
                "statuses": [],
                "saved_words": [
                    {
                        "entry_id": "ecdict:run",
                        "saved_at": skewed_at,
                    }
                ],
            }

            def verify(app, state, capture, server, played, spoken) -> None:
                info = json.loads(oracle_file.read_text(encoding="utf-8"))
                sent_ids = info["ids"]
                _wait_for(
                    lambda: any(
                        m.get("type") == "learning_sync" for m in server.messages
                    ),
                    "resync did not run on restart",
                )
                capture.drain()
                # Finish any late capture on restart too.
                capture.end_session()
                capture.drain()
                interface = state["interface"]
                words = interface.hub.words
                assert words is not None
                words.refresh()
                app.processEvents()
                assert words.sentences._row_list == []
                assert all(not capture.has(sid) for sid in sent_ids)
                assert all(list(capture.playback(sid)) == [] for sid in sent_ids)
                sentence_rows = [
                    r for r in _clip_rows(data) if r[4] == ClipMode.SENTENCE
                ]
                assert sentence_rows == [], f"resurrected clip entries: {sentence_rows}"

            _run_shell_case(
                work,
                seed=False,
                exercise_fn=verify,
                welcome_epoch=f"epoch-{stage}",
                learning_states=[stale_state],
            )

    elif case == "undo":

        def exercise(app, state, capture, server, played, spoken) -> None:
            interface = state["interface"]
            history = interface.history
            assert history is not None
            window = interface.windows.windows[SOURCE]
            _wait_for(
                lambda: capture.mode(SOURCE) is ClipMode.SESSION,
                "session recording did not start",
            )
            pcm = _synthetic_two_tone()
            start = capture.clock()
            _feed_frames(capture, start, pcm)
            listening = state["connection"].listening
            assert listening is not None
            _deliver_finished_caption(
                server,
                listening,
                capture,
                "cap-undo-1",
                "Undo keeps owned clip.",
                start + 0.5,
                start + 1.5,
            )
            _wait_for(
                lambda: history.line_for("cap-undo-1") is not None,
                "caption did not reach History",
            )
            ref = history.line_for("cap-undo-1")
            assert ref is not None
            session_id = ref.session_id
            _wait_for(
                lambda: any(
                    str(ln.caption_id) == "cap-undo-1"
                    for ln in window.canvas.lines_in_view()
                ),
                "caption missing from window",
            )
            live_line = next(
                ln
                for ln in window.canvas.lines_in_view()
                if str(ln.caption_id) == "cap-undo-1"
            )
            assert window.save_line(live_line.key)
            capture.end_session()
            capture.drain()
            history.finish_session().complete.result(timeout=5)
            assert history.recorder.flush()

            before_rows = [r for r in _clip_rows(data) if r[4] == ClipMode.SENTENCE]
            assert len(before_rows) == 1

            # Baseline Words playback before delete.
            state["desktop"].show_window()
            interface.hub.window.go_to("words")
            words = interface.hub.words
            assert words is not None
            words.refresh()
            app.processEvents()
            (row,) = words.sentences._row_list
            assert row.has_clip
            played.clear()
            row.play.click()
            app.processEvents()
            baseline_pcm = b"".join(b for b, _r in played[-1])
            assert baseline_pcm

            # Delete session in History (saved sentences checkbox unticked -> Undo open).
            interface.hub.window.go_to("history")
            history_page = interface.history_page
            assert history_page is not None
            history_page.refresh()
            assert history_page.archive.get_session(session_id) is not None
            _click_modal_button(
                "history.confirm_delete_sessions",
                QMessageBox.ButtonRole.DestructiveRole,
                check_delete_saved=False,
            )
            history_page.delete_session(session_id)
            capture.drain()
            assert history_page.archive.get_session(session_id) is None

            # During Undo: owned clip identity, bytes and playback unchanged.
            during_rows = [r for r in _clip_rows(data) if r[4] == ClipMode.SENTENCE]
            assert during_rows == before_rows
            sentence_id = before_rows[0][1]
            assert capture.has(sentence_id)
            assert (
                b"".join(b for b, _r in capture.playback(sentence_id)) == baseline_pcm
            )

            # Undo recording removal in History (before leaving HistoryPage).
            assert history_page.undo_delete()
            capture.drain()
            assert history_page.archive.get_session(session_id) is not None

            # After Undo: exact same rowid, created, bytes and playback (never recut).
            after_rows = [r for r in _clip_rows(data) if r[4] == ClipMode.SENTENCE]
            assert after_rows == before_rows
            interface.hub.window.go_to("words")
            words.refresh()
            app.processEvents()
            (row_after,) = words.sentences._row_list
            assert row_after.has_clip
            played.clear()
            row_after.play.click()
            app.processEvents()
            assert b"".join(b for b, _r in played[-1]) == baseline_pcm

        _run_shell_case(work, seed=True, exercise_fn=exercise)

    elif case == "erasure":
        if stage == "erase":

            def exercise(app, state, capture, server, played, spoken) -> None:
                interface = state["interface"]
                history = interface.history
                assert history is not None
                window = interface.windows.windows[SOURCE]
                account = interface.hub.account
                _wait_for(
                    lambda: capture.mode(SOURCE) is ClipMode.SESSION,
                    "session recording did not start",
                )
                pcm = _synthetic_two_tone()
                start = capture.clock()
                _feed_frames(capture, start, pcm)
                listening = state["connection"].listening
                assert listening is not None
                _deliver_finished_caption(
                    server,
                    listening,
                    capture,
                    "cap-erase-1",
                    "Erasure sentence.",
                    start + 0.5,
                    start + 1.5,
                )
                _wait_for(
                    lambda: history.line_for("cap-erase-1") is not None,
                    "caption did not reach History",
                )
                _wait_for(
                    lambda: any(
                        str(ln.caption_id) == "cap-erase-1"
                        for ln in window.canvas.lines_in_view()
                    ),
                    "caption missing from window",
                )
                live_line = next(
                    ln
                    for ln in window.canvas.lines_in_view()
                    if str(ln.caption_id) == "cap-erase-1"
                )
                assert window.save_line(live_line.key)
                capture.end_session()
                capture.drain()
                assert history.recorder.flush()

                initial_rows = [
                    r for r in _clip_rows(data) if r[4] == ClipMode.SENTENCE
                ]
                assert len(initial_rows) == 1
                sentence_id = initial_rows[0][1]
                oracle_file.write_text(
                    json.dumps({"sentence_id": sentence_id}), encoding="utf-8"
                )

                # (a) Unticked Account -> Delete learning data preserves local owned clips.
                before_deletes = sum(
                    1 for m in server.messages if m.get("type") == "learning_delete"
                )
                _answer_delete_learning(on_this_pc=False)
                account.delete_learning.trigger()
                _wait_for(
                    lambda: (
                        sum(
                            1
                            for m in server.messages
                            if m.get("type") == "learning_delete"
                        )
                        > before_deletes
                    ),
                    "unticked learning_delete was not sent",
                )
                QApplication.processEvents()
                capture.drain()
                assert [
                    r for r in _clip_rows(data) if r[4] == ClipMode.SENTENCE
                ] == initial_rows
                assert capture.has(sentence_id)

                # (b) Confirmed Account -> Delete learning data WITH local deletion ticked
                # removes owned bytes and entries.
                before_deletes = sum(
                    1 for m in server.messages if m.get("type") == "learning_delete"
                )
                _answer_delete_learning(on_this_pc=True)
                account.delete_learning.trigger()
                _wait_for(
                    lambda: (
                        sum(
                            1
                            for m in server.messages
                            if m.get("type") == "learning_delete"
                        )
                        > before_deletes
                    ),
                    "ticked learning_delete was not sent",
                )
                _wait_for(
                    lambda: not _clip_rows(data),
                    "confirmed local erasure left owned clips on disk",
                )
                capture.drain()
                assert not capture.has(sentence_id)

            _run_shell_case(work, seed=True, exercise_fn=exercise)
        elif stage == "signout_keeps":

            def exercise(app, state, capture, server, played, spoken) -> None:
                interface = state["interface"]
                history = interface.history
                assert history is not None
                window = interface.windows.windows[SOURCE]
                account = interface.hub.account
                _wait_for(
                    lambda: capture.mode(SOURCE) is ClipMode.SESSION,
                    "session recording did not start",
                )
                pcm = _synthetic_two_tone()
                start = capture.clock()
                _feed_frames(capture, start, pcm)
                listening = state["connection"].listening
                assert listening is not None
                _deliver_finished_caption(
                    server,
                    listening,
                    capture,
                    "cap-signout-1",
                    "Sign-out preserves clip.",
                    start + 0.5,
                    start + 1.5,
                )
                _wait_for(
                    lambda: history.line_for("cap-signout-1") is not None,
                    "caption did not reach History",
                )
                _wait_for(
                    lambda: any(
                        str(ln.caption_id) == "cap-signout-1"
                        for ln in window.canvas.lines_in_view()
                    ),
                    "caption missing from window",
                )
                live_line = next(
                    ln
                    for ln in window.canvas.lines_in_view()
                    if str(ln.caption_id) == "cap-signout-1"
                )
                assert window.save_line(live_line.key)
                capture.end_session()
                capture.drain()
                assert history.recorder.flush()

                before_rows = [r for r in _clip_rows(data) if r[4] == ClipMode.SENTENCE]
                assert len(before_rows) == 1
                sentence_id = before_rows[0][1]

                _click_modal_button(
                    "SignOutQuestion", standard=QMessageBox.StandardButton.Yes
                )
                account.sign_out.trigger()
                _wait_for(
                    lambda: not account.sign_out.isEnabled(),
                    "sign-out did not complete",
                )
                capture.drain()
                assert [
                    r for r in _clip_rows(data) if r[4] == ClipMode.SENTENCE
                ] == before_rows
                assert capture.has(sentence_id)

            _run_shell_case(work, seed=True, exercise_fn=exercise)
        else:
            # Reopen offline, then resync: zero owned bytes or entries remain.
            def verify(app, state, capture, server, played, spoken) -> None:
                info = json.loads(oracle_file.read_text(encoding="utf-8"))
                sentence_id = info["sentence_id"]
                if stage == "resync":
                    _wait_for(
                        lambda: any(
                            m.get("type") == "learning_sync" for m in server.messages
                        ),
                        "resync did not run after erasure",
                    )
                capture.drain()
                assert _clip_rows(data) == []
                assert not capture.has(sentence_id)
                assert list(capture.playback(sentence_id)) == []
                words = state["interface"].hub.words
                assert words is not None
                words.refresh()
                app.processEvents()
                assert words.sentences._row_list == []

            _run_shell_case(
                work,
                seed=False,
                exercise_fn=verify,
                offline=(stage == "offline"),
                welcome_epoch="epoch-after-erase" if stage == "resync" else None,
            )

    elif case == "live_clipping_off":
        if stage == "save":

            def exercise(app, state, capture, server, played, spoken) -> None:
                interface = state["interface"]
                history = interface.history
                assert history is not None
                window = interface.windows.windows[SOURCE]
                _wait_for(
                    lambda: capture.mode(SOURCE) is ClipMode.SESSION,
                    "session recording did not start",
                )
                assert not capture.clipping
                pcm = _synthetic_two_tone()
                start = capture.clock()
                _feed_frames(capture, start, pcm)
                listening = state["connection"].listening
                assert listening is not None
                _deliver_finished_caption(
                    server,
                    listening,
                    capture,
                    "cap-live-off",
                    "Unflushed clipping-off sentence.",
                    start + 0.5,
                    start + 1.5,
                )
                _wait_for(
                    lambda: history.line_for("cap-live-off") is not None,
                    "caption did not reach History",
                )
                ref = history.line_for("cap-live-off")
                assert ref is not None
                session_id = ref.session_id
                _wait_for(
                    lambda: any(
                        str(ln.caption_id) == "cap-live-off"
                        for ln in window.canvas.lines_in_view()
                    ),
                    "caption missing from window",
                )
                live_line = next(
                    ln
                    for ln in window.canvas.lines_in_view()
                    if str(ln.caption_id) == "cap-live-off"
                )
                # Deliberately do NOT call history.recorder.flush() before saving (M2).
                assert window.save_line(live_line.key)
                capture.drain()

                # While still live (M1): Words must not claim has_clip=True with 0 clip bytes.
                state["desktop"].show_window()
                interface.hub.window.go_to("words")
                words = interface.hub.words
                assert words is not None
                words.refresh()
                app.processEvents()
                (row,) = words.sentences._row_list
                if row.has_clip:
                    played.clear()
                    row.play.click()
                    app.processEvents()
                    assert played and played[-1], (
                        "M1: Words showed has_clip=True while live but emitted 0 clip bytes"
                    )
                else:
                    assert row.tts_label.isVisible()

                # Delete the live session recording while the save sits in _pending_spans (H2).
                assert capture.session_audio is not None
                capture.session_audio.prevent_playback(session_id)
                capture.discard_session(session_id)
                _wait_for(
                    lambda: not (data / "session-recordings" / session_id).exists(),
                    "session audio folder was not deleted",
                )
                capture.drain()
                assert history.recorder.flush()
                oracle_file.write_text(
                    json.dumps({"session_id": session_id}), encoding="utf-8"
                )

            _run_shell_case(
                work,
                seed=True,
                exercise_fn=exercise,
                extra_settings={"audio_clipping": False},
            )
        else:

            def verify(app, state, capture, server, played, spoken) -> None:
                info = json.loads(oracle_file.read_text(encoding="utf-8"))
                session_id = info["session_id"]
                assert not (data / "session-recordings" / session_id).exists()
                rows_in_db = [r for r in _clip_rows(data) if r[4] == ClipMode.SENTENCE]
                assert len(rows_in_db) == 1, (
                    f"expected owned clip to survive live deletion, got {len(rows_in_db)}"
                )
                interface = state["interface"]
                state["desktop"].show_window()
                interface.hub.window.go_to("words")
                words = interface.hub.words
                assert words is not None
                words.refresh()
                app.processEvents()
                (row,) = words.sentences._row_list
                assert row.has_clip
                assert not row.tts_label.isVisible()
                spoken.clear()
                played.clear()
                row.play.click()
                app.processEvents()
                assert played and played[-1]
                assert spoken == []

            _run_shell_case(work, seed=False, exercise_fn=verify)


def _run_subprocess(work: Path, *extra: str) -> None:
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "tests.shell.test_recordings_play_everywhere_journey",
            str(work),
            *extra,
        ],
        env=dict(os.environ, QT_QPA_PLATFORM="offscreen"),
        capture_output=True,
        text=True,
        timeout=90,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_saved_span_survives_recording_delete(tmp_path: Path) -> None:
    _run_subprocess(tmp_path, "survives", "save")
    _run_subprocess(tmp_path, "survives", "verify")


def test_deleted_sentence_stays_silent_after_resync(tmp_path: Path) -> None:
    _run_subprocess(tmp_path, "deleted_resync", "delete")
    _run_subprocess(tmp_path, "deleted_resync", "restart-1")
    _run_subprocess(tmp_path, "deleted_resync", "restart-2")


def test_recording_undo_keeps_owned_file(tmp_path: Path) -> None:
    _run_subprocess(tmp_path, "undo", "run")


def test_learning_data_deletion_respects_owned_audio(tmp_path: Path) -> None:
    _run_subprocess(tmp_path / "signout", "erasure", "signout_keeps")
    erasure_work = tmp_path / "erase"
    _run_subprocess(erasure_work, "erasure", "erase")
    _run_subprocess(erasure_work, "erasure", "offline")
    _run_subprocess(erasure_work, "erasure", "resync")


def test_live_unflushed_save_with_clipping_off_survives_recording_delete_and_plays(
    tmp_path: Path,
) -> None:
    _run_subprocess(tmp_path, "live_clipping_off", "save")
    _run_subprocess(tmp_path, "live_clipping_off", "verify")


if __name__ == "__main__":
    if len(sys.argv) == 2:
        probe(Path(sys.argv[1]))
    else:
        _probe_case(Path(sys.argv[1]), sys.argv[2], sys.argv[3])
