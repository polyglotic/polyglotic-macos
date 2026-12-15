"""3351 (DECISIONS #386, #380): Stale recording clock_origin / session isolation & mixed system+MIC audio."""

from __future__ import annotations

import json
import math
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import numpy as np
import pytest
from PySide6.QtCore import QEvent, QObject, Signal
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication
from tests.ui.fakes import FakeAppList, MemorySettingsStore, chinese_tools

from polyglotic_desktop.adapters.sqlite_history import SqliteHistory
from polyglotic_desktop.app.sessions import (
    begin_history_listening,
    caption_archive,
)
from polyglotic_desktop.app.transcript_player import RecordedSession, Stretch
from polyglotic_desktop.connection.app import AppInfo
from polyglotic_desktop.connection.client import Connection
from polyglotic_desktop.core.history import KeepFor, Retention
from polyglotic_desktop.core.listening.captions import (
    CaptionKind,
    CaptionUpdate,
    Clause,
    Language,
    SpeechTimes,
)
from polyglotic_desktop.core.listening.sources import (
    MIC,
    WHOLE_SYSTEM,
    SourceId,
    SourceLabel,
)
from polyglotic_desktop.core.listening.summary import SessionSummary
from polyglotic_desktop.core.listening.timing import VAD_SAMPLE_RATE, CaptionId
from polyglotic_desktop.main import (
    new_interface,
    open_session_after_close,
    show_history_session_end,
    wire_caption_windows,
    wire_transcripts,
)
from polyglotic_desktop.main.sentence_audio import (
    bind_history_sources,
    mic_recording_sync,
    sync_mic_recording,
)
from polyglotic_desktop.main.sentence_playback import wire_sentence_playback
from polyglotic_desktop.main.settings_projection import stop_captioning
from polyglotic_desktop.platform.clip_recorder import ClipRecorder
from polyglotic_desktop.platform.clip_store import ClipStore
from polyglotic_desktop.platform.session_audio import SessionAudio
from polyglotic_desktop.ports.capture import SourceCategory
from polyglotic_desktop.ports.clips import ClipMode
from polyglotic_desktop.ports.history import LineRef, SessionHeader, SessionLine
from polyglotic_desktop.ports.speaker import Ended, LocalPlayback, Sounding, Voice
from polyglotic_desktop.ui.app import ConnectionState, DesktopApp
from polyglotic_desktop.ui_next.caption_windows import CaptionWindows
from polyglotic_desktop.ui_next.line_actions import LineSpeaker
from polyglotic_desktop.ui_next.panel_glass import merge_stream_coverage
from polyglotic_desktop.ui_next.session_page import SessionPage
from polyglotic_desktop.ui_next.session_playback import SessionPlayback
from polyglotic_desktop.ui_next.transcripts import Transcripts
from polyglotic_desktop.ui_next.views.placement import Rect
from polyglotic_desktop.ui_next.views.sentence_playback import PlaybackTarget
from polyglotic_desktop.ui_next.views.side_panel import Coverage
from polyglotic_desktop.ui_next.word_speech import WordSpeech

AREA = Rect(0, 0, 1920, 1040)
NOW = datetime(2026, 12, 16, 1, 0, tzinfo=UTC)
APP_B = SourceId("app-other")


def _tone(seconds: float, freq: float, rate: int = VAD_SAMPLE_RATE) -> np.ndarray:
    n = round(seconds * rate)
    t = np.arange(n, dtype=np.float32) / rate
    return (0.3 * np.sin(2.0 * math.pi * freq * t)).astype(np.float32)


def _frequencies_present(pcm: np.ndarray, rate: int = VAD_SAMPLE_RATE) -> set[int]:
    if not len(pcm):
        return set()
    samples = pcm.astype(np.float32)
    spectrum = np.abs(np.fft.rfft(samples))
    freqs = np.fft.rfftfreq(len(samples), 1.0 / rate)
    peak = float(spectrum.max())
    if peak <= 1e-6:
        return set()
    found: set[int] = set()
    for target in (440, 740, 880):
        band = (freqs >= target - 15) & (freqs <= target + 15)
        if np.any(band) and float(spectrum[band].max()) >= 0.25 * peak:
            found.add(target)
    return found


def _finished(
    cid: str,
    source: SourceId,
    text: str,
    start_s: float,
    end_s: float,
) -> CaptionUpdate:
    lang = Language("en")
    return CaptionUpdate(
        CaptionId(cid),
        source,
        CaptionKind.FINISHED,
        (Clause(text),),
        lang,
        (lang,),
        times=SpeechTimes(start_s, end_s, end_s, end_s),
    )


class _CollectingSpeaker:
    def __init__(self) -> None:
        self.voice = Voice("v-en", "Demo Voice", "en")
        self.clips: list[list[tuple[bytes, int]]] = []
        self.said: list[tuple[str, str]] = []

    def voices(self) -> tuple[Voice, ...]:
        return (self.voice,)

    def say(
        self,
        text: str,
        voice: Voice,
        rate: float,
        sounding: Sounding,
        ended: Ended,
    ) -> None:
        self.said.append((text, voice.language))
        ended(True)

    def play_clip(
        self,
        load: LocalPlayback,
        sounding: Sounding,
        ended: Ended,
        fallback: tuple[str, Voice] | None = None,
    ) -> None:
        blocks = list(load())
        self.clips.append(blocks)
        if blocks:
            sounding(1.0, sum(len(b) / (2 * r) for b, r in blocks))
            ended(True)
        else:
            ended(False)

    def stop(self) -> None:
        pass


def test_idle_75_minutes_new_session_starts_at_zero_not_stale_offset(
    tmp_path: Path,
) -> None:
    """Bug 1: Idling 75 minutes after startup or after an earlier session ends
    must start the new session at 0:00 (not 75:00+ stale clock_origin)."""
    now_mono = 10.0
    now_wall = NOW
    history_path = tmp_path / "history.db"
    audio = SessionAudio(tmp_path / "session-recordings")
    clips = ClipRecorder(
        ClipStore(tmp_path / "clips.db"),
        session_audio=audio,
        clock=lambda: now_mono,
    )
    history = caption_archive(
        lambda: SqliteHistory(history_path, rules=Retention(), now=now_wall),
        rules=Retention(),
        now=lambda: now_wall,
        enabled=True,
        perf_clock=lambda: now_mono,
        recording=clips,
    )
    assert history is not None
    try:
        # Idle 75 minutes after app startup without prior begin_listening().
        now_mono += 4_500.0
        now_wall += timedelta(seconds=4_500)
        sid1 = history.session_id_for(WHOLE_SYSTEM)
        assert history.clock_origin.monotonic_s == pytest.approx(4_510.0)
        clips.start(
            WHOLE_SYSTEM,
            "Everything the PC plays",
            ClipMode.SESSION,
            session_id=sid1,
            session_origin=history.clock_origin.monotonic_s,
        )
        clips.frame(WHOLE_SYSTEM, now_mono, _tone(0.5, 440.0))
        history(_finished("c1", WHOLE_SYSTEM, "First line", now_mono, now_mono + 0.5))
        clips.stop(WHOLE_SYSTEM)
        clips.drain()
        assert history.recorder.flush()

        [sc1] = (audio.root / sid1).glob("*.json")
        meta1 = json.loads(sc1.read_text(encoding="utf-8"))
        assert meta1["start_ms"] < 1_000
        rec1 = audio.recorded_session(sid1)
        assert rec1 is not None and rec1.duration_ms < 2_000

        # End session 1, then idle another 75 minutes before session 2.
        history.finish_session().complete.result(timeout=5)
        now_mono += 4_500.0
        now_wall += timedelta(seconds=4_500)
        begin_history_listening(history, clock=lambda: now_mono)
        assert history.clock_origin.monotonic_s == pytest.approx(9_010.0)
        assert history.session_origin == pytest.approx(9_010.0)

        sid2 = history.session_id_for(WHOLE_SYSTEM)
        assert sid2 != sid1
        clips.start(
            WHOLE_SYSTEM,
            "Everything the PC plays",
            ClipMode.SESSION,
            session_id=sid2,
            session_origin=history.clock_origin.monotonic_s,
        )
        clips.frame(WHOLE_SYSTEM, now_mono, _tone(0.5, 440.0))
        history(_finished("c2", WHOLE_SYSTEM, "Second line", now_mono, now_mono + 0.5))
        clips.stop(WHOLE_SYSTEM)
        clips.drain()
        history.finish_session().complete.result(timeout=5)

        [sc2] = (audio.root / sid2).glob("*.json")
        meta2 = json.loads(sc2.read_text(encoding="utf-8"))
        assert meta2["start_ms"] < 1_000
        rec2 = audio.recorded_session(sid2)
        assert rec2 is not None and rec2.duration_ms < 2_000

        reopened = SqliteHistory(history_path, rules=Retention(), now=now_wall)
        try:
            lines1 = reopened.lines_after(sid1, None, limit=10)
            lines2 = reopened.lines_after(sid2, None, limit=10)
            assert len(lines1) == 1 and lines1[0].start_ms == 0
            assert len(lines2) == 1 and lines2[0].start_ms == 0
        finally:
            reopened.close()
    finally:
        history.close()
        clips.close()


def test_window_close_and_reopen_isolates_history_recording_and_side_panel(
    qapp: QApplication, tmp_path: Path
) -> None:
    """Bug 1: Closing a caption window (while another stays open or standalone)
    finalizes its History session, never poisons record_wanted(False), gives a
    reopened window a fresh session_id at 0:00, and resets SidePanel state."""
    now_mono = 100.0
    now_wall = NOW
    history_path = tmp_path / "history.db"
    audio = SessionAudio(tmp_path / "session-recordings")
    clips = ClipRecorder(
        ClipStore(tmp_path / "clips.db"),
        session_audio=audio,
        clock=lambda: now_mono,
    )
    history = caption_archive(
        lambda: SqliteHistory(history_path, rules=Retention(), now=now_wall),
        rules=Retention(),
        now=lambda: now_wall,
        enabled=True,
        perf_clock=lambda: now_mono,
        recording=clips,
    )
    assert history is not None
    windows = CaptionWindows(
        MemorySettingsStore(), areas=lambda: [AREA], mic=MIC, learner=chinese_tools()
    )
    record_signals: list[tuple[object, bool]] = []
    closed_windows: list[object] = []
    windows.record_wanted.connect(
        lambda win, checked: record_signals.append((win, checked))
    )
    windows.window_closed.connect(closed_windows.append)
    transcripts = Transcripts(windows, MemorySettingsStore(), learner=chinese_tools())
    speaker = _CollectingSpeaker()
    archive = SqliteHistory(history_path, rules=Retention(), now=now_wall)
    try:
        windows.set_labels(
            {
                WHOLE_SYSTEM: SourceLabel("PC", "#669ce0"),
                APP_B: SourceLabel("Other", "#77aa66"),
            },
            "You",
        )
        windows.set_captioned([("system", WHOLE_SYSTEM), ("other", APP_B)])
        sys_win = windows.windows["system"]
        sys_win.record_button.show_mode(ClipMode.SESSION)

        begin_history_listening(history, clock=lambda: now_mono)
        sid_old = history.session_id_for(WHOLE_SYSTEM)
        history.session_id_for(APP_B)
        clips.start(
            WHOLE_SYSTEM,
            "PC",
            ClipMode.SESSION,
            session_id=sid_old,
            session_origin=history.clock_origin.monotonic_s,
        )
        clips.frame(WHOLE_SYSTEM, now_mono, _tone(0.5, 440.0))
        history(_finished("old-1", WHOLE_SYSTEM, "Old line", now_mono, now_mono + 0.5))
        history(_finished("b-1", APP_B, "Other line", now_mono, now_mono + 0.5))
        clips.drain()
        assert history.recorder.flush()

        # Open SidePanel on Transcript tab showing old recording.
        transcripts.use_live_recordings(
            archive,
            lambda sid, src: audio.recorded_session(sid, live_source=src),
            speaker,
            lambda *_: None,
        )
        transcripts.recording_started(WHOLE_SYSTEM, sid_old)
        sys_win.controls["transcript"].trigger()
        panel = transcripts.side_panels.shown[sys_win.host or sys_win]
        panel.tabs["transcript"].click()
        qapp.processEvents()

        # Close ONLY the system window while APP_B keeps listening active.
        windows.set_captioned([("other", APP_B)])
        qapp.processEvents()
        assert record_signals == []
        assert len(closed_windows) == 1 and closed_windows[0] is sys_win

        # Detach/finalize the closed source cleanly.
        clips.end_source_session(WHOLE_SYSTEM)
        transcripts.recording_started(WHOLE_SYSTEM, None)
        finished_old = history.finish_source(WHOLE_SYSTEM)
        assert finished_old is not None
        assert finished_old.complete.result(timeout=5) == {WHOLE_SYSTEM: (sid_old, 1)}
        clips.drain()
        assert WHOLE_SYSTEM not in transcripts._recording_sessions

        # Close APP_B too so no active sessions remain, then idle 75 minutes.
        finished_b = history.finish_source(APP_B)
        assert finished_b is not None
        finished_b.complete.result(timeout=5)
        now_mono += 4_500.0
        now_wall += timedelta(seconds=4_500)

        # Reopen system window: must get fresh session_id and 0:00 clock_origin.
        windows.set_captioned([("system", WHOLE_SYSTEM)])
        qapp.processEvents()
        begin_history_listening(history, clock=lambda: now_mono)
        sid_new = history.session_id_for(WHOLE_SYSTEM)
        assert sid_new != sid_old
        assert history.clock_origin.monotonic_s == pytest.approx(4_600.0)
        clips.start(
            WHOLE_SYSTEM,
            "PC",
            ClipMode.SESSION,
            session_id=sid_new,
            session_origin=history.clock_origin.monotonic_s,
        )
        clips.frame(WHOLE_SYSTEM, now_mono, _tone(0.5, 440.0))
        history(_finished("new-1", WHOLE_SYSTEM, "New line", now_mono, now_mono + 0.5))
        clips.stop(WHOLE_SYSTEM)
        clips.drain()
        assert history.recorder.flush()

        # Old folder & SQLite session untouched; new folder starts at 0 ms.
        assert len(archive.lines_after(sid_old, None, limit=10)) == 1
        new_lines = archive.lines_after(sid_new, None, limit=10)
        assert len(new_lines) == 1 and new_lines[0].start_ms == 0
        assert len(list((audio.root / sid_old).glob("*.opus"))) == 1
        [new_sc] = (audio.root / sid_new).glob("*.json")
        assert json.loads(new_sc.read_text(encoding="utf-8"))["start_ms"] == 0

        # SidePanel on the new window resets cleanly and shows fresh 0:00 recording.
        new_win = windows.windows["system"]
        transcripts.recording_started(WHOLE_SYSTEM, sid_new)
        new_win.controls["transcript"].trigger()
        new_panel = transcripts.side_panels.shown[new_win]
        new_panel.tabs["transcript"].click()
        new_panel._coverage = {WHOLE_SYSTEM: ((4_500_000.0, 4_500_500.0),)}
        new_panel._clear_recording()
        assert new_panel._coverage == {}
        assert new_panel._player is None
        new_panel._poll_recording()
        for _ in range(100):
            QTest.qWait(10)
            if new_panel._player is not None and new_panel._player.isVisible():
                break
        assert new_panel._player is not None
        assert new_panel._player.timeline.maximum() < 2_000
    finally:
        transcripts.close()
        windows.close()
        history.close()
        clips.close()
        archive.close()
        QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)


def test_superseded_stop_listening_does_not_end_new_session() -> None:
    """Bug 1: Rapid close -> reopen before async stop-listening completes must
    not fire session_ended on the listener and tear down the new session."""
    listener = SimpleNamespace(session_ended=Mock())
    exchange = SimpleNamespace(usage=Mock(), has_waiting=lambda: False)
    app = SimpleNamespace(platform="windows")
    conn: Any = Connection.__new__(Connection)
    conn._lock = threading.Lock()
    conn._listener = listener
    conn._exchange = exchange
    conn._app = app
    conn._stopping = 1
    conn._sync_delay = 1.0
    conn._sync_soon = Mock()

    old_session = Mock()
    old_session.hand_over.return_value = []
    old_session.ended.return_value = SessionSummary(
        live_interval=None, started=0.0
    ).ended(5.0)
    old_session.timelines.return_value = None

    new_session = Mock()
    conn._listening = new_session
    conn._finish_listening(old_session)

    # New active session must NOT receive session_ended from the superseded one.
    listener.session_ended.assert_not_called()
    exchange.usage.assert_called_once()
    assert conn._stopping == 0


def test_mixed_system_and_mic_recording_sync_wait_closed_and_session_page_playback(
    qapp: QApplication, tmp_path: Path
) -> None:
    """Bug 2: MIC ('You') records alongside system (before start, mid-session,
    and after MIC source restart), wait_closed prevents the async-close race
    from dropping MIC, TranscriptPlayer mixes {440, 740}, and SessionPage plays
    both full-session mixed audio and isolated You line audio."""
    now_mono = 50.0
    history_path = tmp_path / "history.db"
    audio = SessionAudio(tmp_path / "session-recordings")
    clips = ClipRecorder(
        ClipStore(tmp_path / "clips.db"),
        session_audio=audio,
        clock=lambda: now_mono,
    )
    history = caption_archive(
        lambda: SqliteHistory(history_path, rules=Retention(), now=NOW),
        rules=Retention(),
        now=lambda: NOW,
        enabled=True,
        perf_clock=lambda: now_mono,
        recording=clips,
    )
    assert history is not None
    windows = CaptionWindows(
        MemorySettingsStore(), areas=lambda: [AREA], mic=MIC, learner=chinese_tools()
    )
    transcripts = Transcripts(windows, MemorySettingsStore(), learner=chinese_tools())
    speaker = _CollectingSpeaker()
    archive = SqliteHistory(history_path, rules=Retention(), now=NOW)
    page: SessionPage | None = None
    try:
        windows.set_labels(
            {WHOLE_SYSTEM: SourceLabel("PC", "#669ce0")},
            "You",
        )
        windows.set_captioned([("system", WHOLE_SYSTEM)])
        win = windows.windows["system"]
        win.set_show_mic(False)

        begin_history_listening(history, clock=lambda: now_mono)
        sid = history.session_id_for(WHOLE_SYSTEM)
        clips.start(
            WHOLE_SYSTEM,
            "PC",
            ClipMode.SESSION,
            session_id=sid,
            session_origin=history.clock_origin.monotonic_s,
        )
        transcripts.recording_started(WHOLE_SYSTEM, sid)

        # 1) Mid-session toggle show_mic ON -> sync_mic_recording starts MIC.
        sync_mic_recording(windows, clips, history, audio, transcripts, lambda: "You")
        assert clips.mode(MIC) is None
        win.set_show_mic(True)
        sync_mic_recording(windows, clips, history, audio, transcripts, lambda: "You")
        assert clips.mode(MIC) == ClipMode.SESSION
        assert clips.session_of(MIC) == sid
        assert transcripts._recording_sessions.get(MIC) == sid

        # 2) Simulate Sources.follow restarting MIC (pipeline.remove_source calls clips.stop(MIC)).
        clips.stop(MIC)
        assert clips.mode(MIC) is None
        sync_mic_recording(windows, clips, history, audio, transcripts, lambda: "You")
        assert clips.mode(MIC) == ClipMode.SESSION
        assert clips.session_of(MIC) == sid

        # Feed overlapping system (440 Hz) and MIC (740 Hz) audio (>3s so an
        # open Ogg Opus page flushes while still live too).
        clips.frame(WHOLE_SYSTEM, now_mono, _tone(3.2, 440.0))
        clips.frame(MIC, now_mono, _tone(3.2, 740.0))
        clips.drain()

        # Live include_open=True includes both open system and MIC stretches.
        live_mixed = audio.recorded_session(sid, include_open=True)
        assert live_mixed is not None and len(live_mixed.stretches) == 2

        # 3) Async close race: stop system, hold MIC close behind a gate on clips._worker,
        # then call wait_closed(sid) as session_playback does in open_session_after_close.
        gate = threading.Event()
        mic_stopped_queued = threading.Event()
        clips.stop(WHOLE_SYSTEM)

        def hold_worker() -> None:
            mic_stopped_queued.set()
            gate.wait(timeout=5.0)

        clips._worker.submit(hold_worker)
        clips.stop(MIC)
        assert mic_stopped_queued.wait(timeout=5.0)

        # While MIC's close is still queued behind hold_worker, recorded_session(sid)
        # without wait_closed would miss MIC; release gate from background and verify
        # wait_closed(sid) waits so BOTH system and MIC are present!
        threading.Timer(0.05, gate.set).start()
        clips.wait_closed(sid)
        recorded = audio.recorded_session(sid)
        assert recorded is not None
        assert len(recorded.stretches) == 2

        # Verify TranscriptPlayer mixes BOTH 440 Hz (system) and 740 Hz (You/MIC).
        mixed_pcm = b"".join(
            pcm for pcm, _ in recorded.playback(0, threading.Event(), lambda _: None)
        )
        samples = np.frombuffer(mixed_pcm, dtype="<i2")
        assert _frequencies_present(samples) == {440, 740}

        # 4) Verify SessionPage plays full-session mixed audio AND isolated You line audio.
        header = SessionHeader(
            sid,
            NOW.isoformat(),
            NOW.isoformat(),
            "system",
            str(WHOLE_SYSTEM),
            "en",
            "Everything the PC plays 5",
            "",
            True,
        )
        archive.add_lines(
            header,
            [
                SessionLine(
                    sid,
                    1,
                    NOW.isoformat(),
                    "Other person speaking",
                    "",
                    spoken_language="en",
                    by_you=False,
                    source_id=str(WHOLE_SYSTEM),
                    start_ms=100,
                    end_ms=700,
                ),
                SessionLine(
                    sid,
                    2,
                    NOW.isoformat(),
                    "My own speech",
                    "",
                    spoken_language="en",
                    by_you=True,
                    source_id=str(MIC),
                    start_ms=100,
                    end_ms=700,
                ),
            ],
        )
        word_speech = WordSpeech(speaker)
        line_speaker = LineSpeaker(speaker, lambda _lang: speaker.voice)
        learner = chinese_tools()
        wire_sentence_playback(
            line_speaker=line_speaker,
            local_speaker=speaker,
            word_speech=word_speech,
            hush=lambda *_: None,
            clips=clips,
            session_audio=audio,
            archive=archive,
            every_learner=lambda: (learner,),
        )
        playback = SessionPlayback(recorded, speaker, lambda *_: None)
        page = SessionPage(
            archive,
            header,
            playback=playback,
            line_speaker=line_speaker,
            learner=learner,
            as_window=False,
        )
        page.resize(1000, 700)
        page.show()
        qapp.processEvents()

        # Full-session playback plays BOTH 440 Hz and 740 Hz.
        playback.play.click()
        qapp.processEvents()
        assert speaker.clips
        full_samples = np.frombuffer(
            b"".join(b for b, _ in speaker.clips[-1]), dtype="<i2"
        )
        assert _frequencies_present(full_samples) == {440, 740}

        # Clicking Listen on the You line plays isolated 740 Hz MIC audio only.
        speaker.clips.clear()
        you_line = page.transcript._line_at(1)
        assert page.transcript.listen_line(you_line)
        qapp.processEvents()
        assert speaker.clips
        you_samples = np.frombuffer(
            b"".join(b for b, _ in speaker.clips[-1]), dtype="<i2"
        )
        assert _frequencies_present(you_samples) == {740}
    finally:
        if page is not None:
            page.close()
            page.deleteLater()
        transcripts.close()
        windows.close()
        history.close()
        clips.close()
        archive.close()
        QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)


def test_merge_stream_coverage_includes_newly_joined_mic_beyond_stream_end() -> None:
    """Bug 2: When SidePanel playback starts before MIC flushes its first Opus page,
    merge_stream_coverage must include MIC stretches extending past stream end."""
    pc_tone = _tone(4.0, 440.0)
    mic_tone = _tone(2.0, 740.0)
    pc_stretch = Stretch(
        "pc.opus",
        0.0,
        VAD_SAMPLE_RATE,
        len(pc_tone),
        lambda off, cnt: pc_tone[off : off + cnt],
    )
    mic_stretch = Stretch(
        "mic.opus",
        2000.0,
        VAD_SAMPLE_RATE,
        len(mic_tone),
        lambda off, cnt: mic_tone[off : off + cnt],
    )
    pc_part = RecordedSession((pc_stretch,), VAD_SAMPLE_RATE, has_history_timing=True)
    mic_part = RecordedSession((mic_stretch,), VAD_SAMPLE_RATE, has_history_timing=True)
    combined = RecordedSession(
        (pc_stretch, mic_stretch), VAD_SAMPLE_RATE, has_history_timing=True
    )

    stream: Coverage = {WHOLE_SYSTEM: ((0.0, 2000.0),)}
    coverage: Coverage = {WHOLE_SYSTEM: ((0.0, 4000.0),), MIC: ((2000.0, 4000.0),)}
    continuation, merged = merge_stream_coverage(
        stream, coverage, combined, {WHOLE_SYSTEM: pc_part, MIC: mic_part}
    )

    assert continuation is not None
    assert MIC in merged
    assert merged[MIC] == ((2000.0, 4000.0),)
    assert len(continuation.stretches) == 2
    pcm = b"".join(
        b for b, _ in continuation.playback(2000, threading.Event(), lambda _: None)
    )
    assert _frequencies_present(np.frombuffer(pcm, dtype="<i2")) == {440, 740}

    # Earlier-only source (stop <= stream end) stays excluded from current stream.
    early_mic = Stretch(
        "early.opus",
        0.0,
        VAD_SAMPLE_RATE,
        VAD_SAMPLE_RATE,
        lambda off, cnt: mic_tone[off : off + cnt],
    )
    early_part = RecordedSession((early_mic,), VAD_SAMPLE_RATE, has_history_timing=True)
    early_combined = RecordedSession(
        (pc_stretch, early_mic), VAD_SAMPLE_RATE, has_history_timing=True
    )
    early_coverage: Coverage = {
        WHOLE_SYSTEM: ((0.0, 4000.0),),
        MIC: ((0.0, 1000.0),),
    }
    cont_early, merged_early = merge_stream_coverage(
        stream,
        early_coverage,
        early_combined,
        {WHOLE_SYSTEM: pc_part, MIC: early_part},
    )
    assert cont_early is not None
    assert MIC not in merged_early
    assert len(cont_early.stretches) == 1


class _FakeListeningSignals(QObject):
    listening_ended = Signal(object)


class _FakeHistorySources:
    def app_of(self, _source_id: str) -> None:
        return None

    def category_of_source(self, source_id: SourceId) -> SourceCategory:
        return SourceCategory.MIC if source_id == MIC else SourceCategory.SYSTEM

    def captured_now(self) -> tuple[SourceId, ...]:
        return (WHOLE_SYSTEM,)


def test_close_caption_window_with_show_mic_on_runs_closed_session_end_and_reopen_starts_at_zero(
    qapp: QApplication, tmp_path: Path
) -> None:
    """3357 H1 + H2: Closing a caption window with Show my speech (You) ON must
    not skip closed_session_end (open_session_after_close, mark_session_ended,
    JustEndedSession); closing one of two windows must mark its open SessionPage
    ended; and reopening after 75 minutes idle must start at 0:00."""
    from polyglotic_desktop.main.session_recording import (
        SessionRecordingCoordinator,
        listening_continues_on_close,
    )

    now_mono = 100.0
    now_wall = NOW
    history_path = tmp_path / "history.db"
    audio = SessionAudio(tmp_path / "session-recordings")
    clips = ClipRecorder(
        ClipStore(tmp_path / "clips.db"),
        session_audio=audio,
        clock=lambda: now_mono,
    )
    store = MemorySettingsStore(
        {
            "whole_system": True,
            "history_enabled": True,
            "history_keep_for": KeepFor.FOREVER.value,
            "kept_session_notice_shown": True,
            "open_transcript_on_close": True,
            "learning": "zh",
        }
    )
    tools = chinese_tools()
    desktop = DesktopApp(store, tools, FakeAppList())
    built = new_interface(
        desktop,
        store,
        tools,
        per_app=True,
        archive_path=history_path,
        history_start=KeepFor.FOREVER,
    )
    history = caption_archive(
        lambda: SqliteHistory(history_path, rules=Retention(), now=now_wall),
        rules=Retention(),
        now=lambda: now_wall,
        enabled=True,
        perf_clock=lambda: now_mono,
        recording=clips,
    )
    assert history is not None
    built.history = history
    bind_history_sources(history, _FakeHistorySources(), built.windows)
    assert built.history_page is not None
    built.history_page._is_live = history.has_open_session
    wire_caption_windows(built.windows, desktop, lambda: None)
    wire_transcripts(built.transcripts, desktop)

    speaker = _CollectingSpeaker()
    listener = _FakeListeningSignals()
    active_listening = [False]
    sample_on = [False]
    dictating_on = [False]
    closed_ends: list[tuple[str, int, int]] = []
    refresh_calls: list[int] = []
    archive = SqliteHistory(history_path, rules=Retention(), now=now_wall)
    assert built.history_page is not None

    sync_mic = mic_recording_sync(built, desktop, clips, audio, "You")
    coordinator = SessionRecordingCoordinator(
        windows=built.windows,
        transcripts=built.transcripts,
        clips=clips,
        history=history,
        session_audio=audio,
        sync_mic=sync_mic,
        is_capturing=lambda _src: active_listening[0],
        history_page=built.history_page,
        refresh_last_session=lambda: refresh_calls.append(1),
        on_show_history_session_end=lambda: show_history_session_end(
            history=built.history,
            windows=built.windows,
        ),
        on_reset_live_context=built.hub.reset_live_context,
        listening_continues=lambda: listening_continues_on_close(
            source_chosen=desktop.settings.value.source_chosen,
            show_mic_anywhere=built.windows.show_mic_anywhere,
            sample_on=sample_on[0],
            dictating=dictating_on[0],
        ),
        has_active_listening=lambda: active_listening[0],
        clock=lambda: now_mono,
    )
    coordinator.wire_windows()
    coordinator.wire_listener(listener)
    built.history_page.playback_for = lambda sid: coordinator.session_playback_for(
        sid,
        archive=archive,
        local_speaker=speaker,
        hush=lambda *_: None,
    )

    def closed_session_end(session_id: str, saved: int, new_words: int) -> None:
        closed_ends.append((session_id, saved, new_words))
        open_session_after_close(
            session_id,
            open_on_close=desktop.settings.value.open_transcript_on_close,
            quitting=False,
            hub=built.hub,
            history_page=built.history_page,
        )

    built.windows.on_closed_session_end = closed_session_end

    try:
        # --- Scenario A: Single caption window with Show my speech ON ---
        built.windows.set_labels(
            {
                WHOLE_SYSTEM: SourceLabel("PC", "#669ce0"),
                APP_B: SourceLabel("Other", "#77aa66"),
                MIC: SourceLabel("You", "#d08040"),
            },
            "You",
        )
        built.windows.set_captioned([("system", WHOLE_SYSTEM)])
        win = built.windows.windows["system"]
        win.set_show_mic(True)
        desktop.caption_mic.setChecked(True)
        qapp.processEvents()
        assert desktop.settings.value.caption_mic is True

        active_listening[0] = True
        desktop.set_connection(ConnectionState.LISTENING)
        coordinator.begin_listening_session()
        coordinator.follow_record_exclusions()

        sid1 = clips.session_of(WHOLE_SYSTEM)
        assert sid1 is not None
        assert clips.session_of(MIC) == sid1
        clips.frame(WHOLE_SYSTEM, now_mono, _tone(3.2, 440.0))
        clips.frame(MIC, now_mono, _tone(3.2, 740.0))
        history(
            _finished("s1-pc", WHOLE_SYSTEM, "System speech", now_mono, now_mono + 1.0)
        )
        history(
            _finished("s1-mic", MIC, "My own speech", now_mono + 0.1, now_mono + 1.1)
        )
        clips.drain()
        assert history.recorder.flush()

        # Simulate learner clicking close (X): stop_captioning clears whole_system
        # while desktop.settings.value.caption_mic is still True until mic_wanted(False).
        desktop.settings.update(**stop_captioning(desktop.settings.value, "system"))
        assert desktop.settings.value.caption_mic is True
        built.windows.set_captioned([])
        qapp.processEvents()

        # Window close MUST have queued source in closing_sources (NOT discarded
        # the History session prematurely), and mic_wanted(False) cleared caption_mic.
        assert desktop.settings.value.caption_mic is False
        assert WHOLE_SYSTEM in coordinator.closing_sources
        assert history.has_active_sessions() is True

        # Now listening stops and emits listening_ended through wire_listener().
        active_listening[0] = False
        listener.listening_ended.emit(None)
        for _ in range(50):
            QTest.qWait(10)
            if closed_ends:
                break

        assert len(closed_ends) == 1
        assert closed_ends[0][0] == sid1
        assert built.history_page.session is not None
        assert built.history_page.session.header.id == sid1
        assert built.history_page.session.playback is not None
        built.history_page.session.playback.play.click()
        qapp.processEvents()
        assert speaker.clips
        mixed_samples = np.frombuffer(
            b"".join(b for b, _ in speaker.clips[-1]), dtype="<i2"
        )
        assert _frequencies_present(mixed_samples) == {440, 740}

        # --- Idle 75 minutes and reopen: fresh session_id starting at 0:00 ---
        now_mono += 4_500.0
        now_wall += timedelta(seconds=4_500)
        desktop.settings.update(whole_system=True)
        built.windows.set_captioned([("system", WHOLE_SYSTEM)])
        active_listening[0] = True
        coordinator.begin_listening_session()
        coordinator.follow_record_exclusions()

        sid2 = clips.session_of(WHOLE_SYSTEM)
        assert sid2 is not None and sid2 != sid1
        assert history.clock_origin.monotonic_s == pytest.approx(4_600.0)
        clips.frame(WHOLE_SYSTEM, now_mono, _tone(0.5, 440.0))
        history(
            _finished("s2-pc", WHOLE_SYSTEM, "Fresh session", now_mono, now_mono + 0.5)
        )
        clips.drain()
        assert history.recorder.flush()
        sc2_files = sorted((audio.root / sid2).glob("*.json"))
        assert len(sc2_files) >= 1
        assert all(
            json.loads(p.read_text(encoding="utf-8"))["start_ms"] == 0
            for p in sc2_files
        )

        # --- Scenario B: Two open windows; closing one marks its open SessionPage ended ---
        built.windows.set_captioned([("system", WHOLE_SYSTEM), ("other", APP_B)])
        coordinator.follow_record_exclusions()
        history(_finished("s2-b", APP_B, "Other app", now_mono, now_mono + 0.5))
        assert history.recorder.flush()

        # Open sid2 in HistoryPage as a live SessionPage.
        assert built.history_page.open_session(sid2)
        assert built.history_page.session is not None
        assert built.history_page.session.status._state == "live"

        refresh_before = len(refresh_calls)
        built.windows.set_captioned([("other", APP_B)])
        qapp.processEvents()

        # Closing WHOLE_SYSTEM while APP_B stays open must finalize sid2 and mark it Ended.
        assert WHOLE_SYSTEM not in coordinator.closing_sources
        assert built.history_page.session.status._state == "ended"
        assert len(refresh_calls) > refresh_before

        # --- Scenario C: Closing last window while Dictation holds listening ---
        dictating_on[0] = True
        sid_b = clips.session_of(APP_B)
        assert sid_b is not None
        desktop.settings.update(whole_system=False, apps=())
        built.windows.set_captioned([])
        qapp.processEvents()
        assert APP_B not in coordinator.closing_sources
        assert not history.has_active_sessions()
    finally:
        desktop.close()
        built.close()
        history.close()
        clips.close()
        archive.close()
        QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)


def test_toggle_record_off_mid_session_keeps_you_audio_in_side_panel_and_stop_clears_all(
    qapp: QApplication, tmp_path: Path
) -> None:
    """3357 M1: Pausing Record mid-session must stop both system and MIC writers
    while retaining MIC in transcripts._recording_sessions so docked SidePanel
    keeps mixed You audio and You line playback; stop_recording_controls clears
    all sources (including paused ones) for deleted sessions."""
    from polyglotic_desktop.main.session_recording import SessionRecordingCoordinator

    now_mono = 50.0
    history_path = tmp_path / "history.db"
    audio = SessionAudio(tmp_path / "session-recordings")
    clips = ClipRecorder(
        ClipStore(tmp_path / "clips.db"),
        session_audio=audio,
        clock=lambda: now_mono,
    )
    history = caption_archive(
        lambda: SqliteHistory(history_path, rules=Retention(), now=NOW),
        rules=Retention(),
        now=lambda: NOW,
        enabled=True,
        perf_clock=lambda: now_mono,
        recording=clips,
    )
    assert history is not None
    windows = CaptionWindows(
        MemorySettingsStore(), areas=lambda: [AREA], mic=MIC, learner=chinese_tools()
    )
    bind_history_sources(history, _FakeHistorySources(), windows)
    transcripts = Transcripts(windows, MemorySettingsStore(), learner=chinese_tools())
    speaker = _CollectingSpeaker()
    archive = SqliteHistory(history_path, rules=Retention(), now=NOW)
    coordinator = SessionRecordingCoordinator(
        windows=windows,
        transcripts=transcripts,
        clips=clips,
        history=history,
        session_audio=audio,
        sync_mic=lambda: sync_mic_recording(
            windows, clips, history, audio, transcripts, lambda: "You"
        ),
        is_capturing=lambda _src: True,
        clock=lambda: now_mono,
    )
    coordinator.wire_windows()
    try:
        windows.set_labels(
            {
                WHOLE_SYSTEM: SourceLabel("PC", "#669ce0"),
                MIC: SourceLabel("You", "#d08040"),
            },
            "You",
        )
        windows.set_settle_after(0.0)
        windows.set_captioned([("system", WHOLE_SYSTEM)])
        win = windows.windows["system"]
        win.set_show_mic(True)
        transcripts.follow()

        coordinator.begin_listening_session()
        windows.record_wanted.emit(win, True)
        sid = clips.session_of(WHOLE_SYSTEM)
        assert sid is not None
        assert clips.mode(MIC) == ClipMode.SESSION
        assert clips.session_of(MIC) == sid
        assert transcripts._recording_sessions.get(MIC) == sid

        clips.frame(WHOLE_SYSTEM, now_mono, _tone(3.2, 440.0))
        clips.frame(MIC, now_mono, _tone(3.2, 740.0))
        pc_cap = _finished(
            "m1-pc", WHOLE_SYSTEM, "Other person", now_mono, now_mono + 1.0
        )
        mic_cap = _finished(
            "m1-mic", MIC, "My own speech", now_mono + 0.2, now_mono + 1.2
        )
        history(pc_cap)
        history(mic_cap)
        windows.line_for = history.line_for
        windows.apply(pc_cap)
        windows.apply(mic_cap)
        transcripts.apply(pc_cap)
        transcripts.apply(mic_cap)
        clips.drain()
        assert history.recorder.flush()

        transcripts.use_live_recordings(
            archive,
            lambda s, src: audio.recorded_session(s, live_source=src),
            speaker,
            lambda *_: None,
        )
        win.controls["transcript"].trigger()
        panel = transcripts.side_panels.shown[win]
        panel.tabs["transcript"].click()
        for _ in range(100):
            QTest.qWait(10)
            if panel._player is not None and panel._player.isVisible():
                break
        assert panel._player is not None

        # Toggle Record OFF mid-session through the real window signal.
        windows.record_wanted.emit(win, False)
        clips.drain()
        assert clips.mode(WHOLE_SYSTEM) is None
        assert clips.mode(MIC) is None
        assert transcripts._recording_sessions.get(WHOLE_SYSTEM) == sid
        assert transcripts._recording_sessions.get(MIC) == sid

        # Docked SidePanel still pairs BOTH system and MIC, plays mixed audio,
        # and keeps the You line playable.
        panel._poll_recording()
        for _ in range(100):
            QTest.qWait(10)
            if (
                panel._player is not None
                and MIC in dict(panel._recording_key())
                and panel._coverage.get(MIC)
            ):
                break
        assert (MIC, sid) in panel._recording_key()
        you_lines = [line for line in panel.model.lines if line.source == MIC]
        assert len(you_lines) == 1
        you_line = you_lines[0]
        assert panel.canvas.line_for(you_line.caption_id) is not None
        assert panel._recorded_row(you_line) is not None
        assert panel._has_recorded_line(you_line) is True
        assert panel._player is not None
        panel._player.play.click()
        qapp.processEvents()
        assert speaker.clips
        samples = np.frombuffer(b"".join(b for b, _ in speaker.clips[-1]), dtype="<i2")
        assert _frequencies_present(samples) == {440, 740}

        # stop_recording_controls clears BOTH paused sources when session is deleted.
        coordinator.stop_recording_controls((sid,))
        assert WHOLE_SYSTEM not in transcripts._recording_sessions
        assert MIC not in transcripts._recording_sessions
    finally:
        transcripts.close()
        windows.close()
        history.close()
        clips.close()
        archive.close()
        QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)


def test_queued_late_listening_ended_after_new_session_starts_is_ignored(
    qapp: QApplication, tmp_path: Path
) -> None:
    """3357 M2: A queued listening_ended from a previous session arriving on the
    Qt UI thread after a new listening session has started must NOT tear down
    the new session's clips, transcripts, or History."""
    from polyglotic_desktop.main.session_recording import SessionRecordingCoordinator

    now_mono = 200.0
    history_path = tmp_path / "history.db"
    audio = SessionAudio(tmp_path / "session-recordings")
    clips = ClipRecorder(
        ClipStore(tmp_path / "clips.db"),
        session_audio=audio,
        clock=lambda: now_mono,
    )
    history = caption_archive(
        lambda: SqliteHistory(history_path, rules=Retention(), now=NOW),
        rules=Retention(),
        now=lambda: NOW,
        enabled=True,
        perf_clock=lambda: now_mono,
        recording=clips,
    )
    assert history is not None
    windows = CaptionWindows(
        MemorySettingsStore(), areas=lambda: [AREA], mic=MIC, learner=chinese_tools()
    )
    transcripts = Transcripts(windows, MemorySettingsStore(), learner=chinese_tools())
    listener = _FakeListeningSignals()
    active_listening = [False]
    end_shown: list[int] = []

    def show_end() -> None:
        end_shown.append(1)
        show_history_session_end(history, windows)

    coordinator = SessionRecordingCoordinator(
        windows=windows,
        transcripts=transcripts,
        clips=clips,
        history=history,
        session_audio=audio,
        sync_mic=lambda: sync_mic_recording(
            windows, clips, history, audio, transcripts, lambda: "You"
        ),
        is_capturing=lambda _src: active_listening[0],
        on_show_history_session_end=show_end,
        has_active_listening=lambda: active_listening[0],
        clock=lambda: now_mono,
    )
    coordinator.wire_windows()
    coordinator.wire_listener(listener)
    try:
        windows.set_labels({WHOLE_SYSTEM: SourceLabel("PC", "#669ce0")}, "You")
        windows.set_captioned([("system", WHOLE_SYSTEM)])
        win = windows.windows["system"]

        # Start Session 1, then stop it so listening_ended is queued.
        active_listening[0] = True
        coordinator.begin_listening_session()
        coordinator.start_session_recording(win, automatic=True)
        sid1 = clips.session_of(WHOLE_SYSTEM)
        assert sid1 is not None
        history(_finished("m2-1", WHOLE_SYSTEM, "Session 1", now_mono, now_mono + 0.5))

        # stop-listening emits listening_ended right while active_listening is False,
        # queuing on_finish_history_session on Qt's event loop.
        active_listening[0] = False
        listener.listening_ended.emit(None)

        # Before Qt dispatches queued events, a rapid reopen starts Session 2!
        now_mono += 1.0
        coordinator.begin_listening_session()
        active_listening[0] = True
        coordinator.start_session_recording(win, automatic=True)
        sid2 = clips.session_of(WHOLE_SYSTEM)
        assert sid2 is not None and sid2 != sid1
        history(_finished("m2-2", WHOLE_SYSTEM, "Session 2", now_mono, now_mono + 0.5))

        # A stale direct/queued on_listening_ended + the queued on_finish_history_session
        # now execute while active_listening[0] is True.
        end_before_stale = len(end_shown)
        coordinator.on_listening_ended(None)
        qapp.processEvents()

        # Session 2 must remain intact and stale listening_ended must not end it.
        assert clips.mode(WHOLE_SYSTEM) == ClipMode.SESSION
        assert clips.session_of(WHOLE_SYSTEM) == sid2
        assert transcripts._recording_sessions.get(WHOLE_SYSTEM) == sid2
        assert history.has_active_sessions() is True
        assert history.session_id_for(WHOLE_SYSTEM) == sid2
        assert len(end_shown) == end_before_stale == 1
    finally:
        transcripts.close()
        windows.close()
        history.close()
        clips.close()
        QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)


def test_sentence_playback_empty_source_id_on_active_session_includes_open_stretches(
    tmp_path: Path,
) -> None:
    """3357 L1: Legacy/recovered lines with empty source_id on an active session
    must resolve open stretches via include_open=True in wire_sentence_playback."""
    now_mono = 50.0
    history_path = tmp_path / "history.db"
    audio = SessionAudio(tmp_path / "session-recordings")
    clips = ClipRecorder(
        ClipStore(tmp_path / "clips.db"),
        session_audio=audio,
        clock=lambda: now_mono,
    )
    archive = SqliteHistory(history_path, rules=Retention(), now=NOW)
    speaker = _CollectingSpeaker()
    try:
        sid = "legacy-live-session"
        clips.start(
            WHOLE_SYSTEM,
            "PC",
            ClipMode.SESSION,
            session_id=sid,
            session_origin=now_mono,
        )
        # Write >3s of audio so an Ogg Opus page flushes while writer remains open.
        clips.frame(WHOLE_SYSTEM, now_mono, _tone(3.2, 440.0))
        clips.drain()
        assert clips.has_active_session(sid) is True

        header = SessionHeader(
            sid,
            NOW.isoformat(),
            NOW.isoformat(),
            "system",
            str(WHOLE_SYSTEM),
            "en",
            "Legacy Live",
            "",
            True,
        )
        archive.add_lines(
            header,
            [
                SessionLine(
                    sid,
                    1,
                    NOW.isoformat(),
                    "Legacy line with empty source",
                    "",
                    spoken_language="en",
                    by_you=False,
                    source_id="",
                    start_ms=100,
                    end_ms=700,
                )
            ],
        )
        word_speech = WordSpeech(speaker)
        line_speaker = LineSpeaker(speaker, lambda _lang: speaker.voice)
        learner = chinese_tools()
        wire_sentence_playback(
            line_speaker=line_speaker,
            local_speaker=speaker,
            word_speech=word_speech,
            hush=lambda *_: None,
            clips=clips,
            session_audio=audio,
            archive=archive,
            every_learner=lambda: (learner,),
        )
        target = PlaybackTarget(
            text="Legacy line with empty source",
            language="en",
            line_ref=LineRef(sid, 1),
            source_id=None,
        )
        assert line_speaker.recording_resolver is not None
        resolved = line_speaker.recording_resolver(target)
        assert resolved is not None
        assert resolved.recorded is not None
        assert line_speaker.play_recording is not None
        played: list[bool] = []
        assert line_speaker.play_recording(
            resolved, target, target.play_key, played.append
        )
        assert played == [True]
        assert speaker.clips
        samples = np.frombuffer(b"".join(b for b, _ in speaker.clips[-1]), dtype="<i2")
        assert _frequencies_present(samples) == {440}
    finally:
        clips.close()
        archive.close()


def test_rapid_cross_source_close_reopen_while_draining_starts_at_zero_and_marks_session_page_ended(
    qapp: QApplication, tmp_path: Path
) -> None:
    """3357 R2 M1: Rapid cross-source (WHOLE_SYSTEM -> APP_B) close -> reopen
    while stop-listening is draining must not start a premature recording with a
    stale 75-minute clock_origin, must transition Session 1's open SessionPage
    from 'live' to 'ended', and must give Session 2 start_ms < 1000."""
    from polyglotic_desktop.main.session_recording import (
        SessionRecordingCoordinator,
        listening_continues_on_close,
    )

    now_mono = 100.0
    now_wall = NOW
    history_path = tmp_path / "history.db"
    audio = SessionAudio(tmp_path / "session-recordings")
    clips = ClipRecorder(
        ClipStore(tmp_path / "clips.db"),
        session_audio=audio,
        clock=lambda: now_mono,
    )
    store = MemorySettingsStore(
        {
            "whole_system": True,
            "history_enabled": True,
            "history_keep_for": KeepFor.FOREVER.value,
            "kept_session_notice_shown": True,
            "learning": "zh",
        }
    )
    tools = chinese_tools()
    desktop = DesktopApp(store, tools, FakeAppList())
    built = new_interface(
        desktop,
        store,
        tools,
        per_app=True,
        archive_path=history_path,
        history_start=KeepFor.FOREVER,
    )
    history = caption_archive(
        lambda: SqliteHistory(history_path, rules=Retention(), now=now_wall),
        rules=Retention(),
        now=lambda: now_wall,
        enabled=True,
        perf_clock=lambda: now_mono,
        recording=clips,
    )
    assert history is not None
    built.history = history
    bind_history_sources(history, _FakeHistorySources(), built.windows)
    assert built.history_page is not None
    built.history_page._is_live = history.has_open_session
    wire_caption_windows(built.windows, desktop, lambda: None)
    wire_transcripts(built.transcripts, desktop)

    running_sources: set[SourceId] = {WHOLE_SYSTEM}
    open_listening = [True]

    def is_capturing(source_id: str) -> bool:
        if desktop.connection is not ConnectionState.LISTENING:
            return False
        return SourceId(source_id) in running_sources

    sync_mic = mic_recording_sync(built, desktop, clips, audio, "You")
    coordinator = SessionRecordingCoordinator(
        windows=built.windows,
        transcripts=built.transcripts,
        clips=clips,
        history=history,
        session_audio=audio,
        sync_mic=sync_mic,
        is_capturing=is_capturing,
        history_page=built.history_page,
        on_show_history_session_end=lambda: show_history_session_end(
            history=built.history,
            windows=built.windows,
        ),
        on_reset_live_context=built.hub.reset_live_context,
        listening_continues=lambda: listening_continues_on_close(
            source_chosen=desktop.settings.value.source_chosen,
            show_mic_anywhere=built.windows.show_mic_anywhere,
        ),
        has_active_listening=lambda: open_listening[0],
        clock=lambda: now_mono,
    )
    coordinator.wire_windows()

    try:
        built.windows.set_labels(
            {
                WHOLE_SYSTEM: SourceLabel("PC", "#669ce0"),
                APP_B: SourceLabel("Other", "#77aa66"),
                MIC: SourceLabel("You", "#d08040"),
            },
            "You",
        )
        built.windows.set_captioned([("system", WHOLE_SYSTEM)])
        desktop.set_connection(ConnectionState.LISTENING)
        coordinator.begin_listening_session()
        coordinator.follow_record_exclusions()

        sid1 = clips.session_of(WHOLE_SYSTEM)
        assert sid1 is not None
        clips.frame(WHOLE_SYSTEM, now_mono, _tone(0.5, 440.0))
        history(
            _finished("m1-s1", WHOLE_SYSTEM, "First source", now_mono, now_mono + 0.5)
        )
        clips.drain()
        assert history.recorder.flush()

        # Open Session 1 in HistoryPage while live.
        assert built.history_page.open_session(sid1)
        assert built.history_page.session is not None
        assert built.history_page.session.status._state == "live"

        # 75 minutes pass. Learner closes WHOLE_SYSTEM; stop_listening() detaches
        # Connection._listening (open_listening=False) while desktop.connection
        # stays LISTENING during the stop-listening network drain.
        now_mono += 4_500.0
        now_wall += timedelta(seconds=4_500)
        desktop.settings.update(**stop_captioning(desktop.settings.value, "system"))
        built.windows.set_captioned([])
        qapp.processEvents()
        running_sources.clear()
        open_listening[0] = False
        assert WHOLE_SYSTEM in coordinator.closing_sources

        # Learner immediately opens a DIFFERENT source (APP_B) before listening_ended arrives.
        desktop.settings.update(apps=("Other",))
        built.windows.set_captioned([("other", APP_B)])
        # Exact main/__init__.py:9799 order: Sources.follow() runs BEFORE transition("follow").
        running_sources.add(APP_B)
        coordinator.follow_record_exclusions()

        # Must NOT have started a premature recording while ListeningSession is closed,
        # and closing_sources MUST have been flushed so Session 1's SessionPage is Ended.
        assert clips.session_of(APP_B) is None
        assert not coordinator.closing_sources
        assert built.history_page.session.status._state == "ended"

        # Now transition("follow") starts Session 2 and line 9805 calls follow_record_exclusions().
        coordinator.begin_listening_session()
        open_listening[0] = True
        coordinator.follow_record_exclusions()

        sid2 = clips.session_of(APP_B)
        assert sid2 is not None and sid2 != sid1
        clips.frame(APP_B, now_mono, _tone(0.5, 520.0))
        history(_finished("m1-s2", APP_B, "Second source", now_mono, now_mono + 0.5))
        clips.drain()
        assert history.recorder.flush()

        sidecars = sorted((audio.root / sid2).glob("*.json"))
        assert sidecars
        starts = [
            json.loads(p.read_text(encoding="utf-8"))["start_ms"] for p in sidecars
        ]
        assert all(ms < 1000 for ms in starts), f"stale offset in Session 2: {starts!r}"

        # Also verify manual Record on APP_B flushes a different source in closing_sources.
        assert built.history_page.open_session(sid2)
        assert built.history_page.session is not None
        assert built.history_page.session.status._state == "live"
        now_mono += 4_500.0
        now_wall += timedelta(seconds=4_500)
        desktop.settings.update(whole_system=False, apps=())
        built.windows.set_captioned([])
        qapp.processEvents()
        assert APP_B in coordinator.closing_sources

        built.windows.set_captioned([("system", WHOLE_SYSTEM)])
        win_sys = built.windows.windows["system"]
        built.windows.record_wanted.emit(win_sys, True)
        qapp.processEvents()

        sid3 = clips.session_of(WHOLE_SYSTEM)
        assert sid3 is not None and sid3 != sid2
        assert not coordinator.closing_sources
        assert built.history_page.session.status._state == "ended"
        clips.frame(WHOLE_SYSTEM, now_mono, _tone(0.5, 440.0))
        clips.drain()
        sidecars3 = sorted((audio.root / sid3).glob("*.json"))
        assert sidecars3
        starts3 = [
            json.loads(p.read_text(encoding="utf-8"))["start_ms"] for p in sidecars3
        ]
        assert all(ms < 1000 for ms in starts3), (
            f"stale offset in Session 3: {starts3!r}"
        )
    finally:
        desktop.close()
        built.close()
        history.close()
        clips.close()
        QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)


def test_open_window_restart_shows_end_card_without_blocking_pending_undo_and_parked_connection_is_not_open(
    qapp: QApplication, tmp_path: Path
) -> None:
    """3357 R2 H1: Open-window listening restart must pass Qt dispatch (no UI
    deadlock on pending Undo future), present EndSessionCard even after
    begin_history_listening sets session_origin for Session 2, and parked
    LISTENING_MOVED connections must report has_open_listening == False."""
    from concurrent.futures import Future

    from polyglotic_desktop.main.session_recording import SessionRecordingCoordinator
    from polyglotic_desktop.ui_next.end_session import EndSessionCard

    # Part A: Connection.has_open_listening is False when parked by LISTENING_MOVED.
    conn = Connection(
        server=Mock(),
        credentials=Mock(),
        app=AppInfo("0.2.0", "windows-11"),
        exchange=Mock(has_waiting=lambda: False),
        listener=Mock(),
    )
    fake_session = Mock()
    assert conn.has_open_listening is False
    conn._listening = fake_session
    assert conn.has_open_listening is True
    conn._listening_parked(fake_session)
    assert conn.listening is fake_session
    assert conn.has_open_listening is False

    # Part B: Open-window restart with an in-flight Undo future must not block
    # and must still present EndSessionCard after Session 2 sets session_origin.
    now_mono = 300.0
    history_path = tmp_path / "history.db"
    audio = SessionAudio(tmp_path / "session-recordings")
    clips = ClipRecorder(
        ClipStore(tmp_path / "clips.db"),
        session_audio=audio,
        clock=lambda: now_mono,
    )
    history = caption_archive(
        lambda: SqliteHistory(history_path, rules=Retention(), now=NOW),
        rules=Retention(),
        now=lambda: NOW,
        enabled=True,
        perf_clock=lambda: now_mono,
        recording=clips,
    )
    assert history is not None
    windows = CaptionWindows(
        MemorySettingsStore(), areas=lambda: [AREA], mic=MIC, learner=chinese_tools()
    )
    transcripts = Transcripts(windows, MemorySettingsStore(), learner=chinese_tools())
    coordinator = SessionRecordingCoordinator(
        windows=windows,
        transcripts=transcripts,
        clips=clips,
        history=history,
        session_audio=audio,
        sync_mic=lambda: sync_mic_recording(
            windows, clips, history, audio, transcripts, lambda: "You"
        ),
        is_capturing=lambda _src: True,
        on_show_history_session_end=lambda: show_history_session_end(history, windows),
        has_active_listening=lambda: True,
        clock=lambda: now_mono,
    )
    coordinator.wire_windows()

    try:
        windows.set_labels({WHOLE_SYSTEM: SourceLabel("PC", "#669ce0")}, "You")
        windows.set_captioned([("system", WHOLE_SYSTEM)])
        win = windows.windows["system"]

        coordinator.begin_listening_session()
        coordinator.start_session_recording(win, automatic=True)
        sid1 = clips.session_of(WHOLE_SYSTEM)
        assert sid1 is not None
        history(
            _finished("h1-s1", WHOLE_SYSTEM, "First caption", now_mono, now_mono + 0.5)
        )
        assert history.recorder.flush()

        # Attach an unresolved keep future (same non-done future path as in-flight Undo).
        pending_choice: Future[bool] = Future()
        history._keep_results[WHOLE_SYSTEM] = pending_choice

        # Open-window restart (e.g. clicking Home "Listen here"): must NOT block!
        now_mono += 10.0
        coordinator.begin_listening_session()

        # Session 2 now has a fresh session_origin while Session 1 waits on pending_choice.
        assert history.session_origin == pytest.approx(now_mono)
        history(
            _finished("h1-s2", WHOLE_SYSTEM, "Second caption", now_mono, now_mono + 0.5)
        )
        assert history.recorder.flush()
        ref2 = history.line_for("h1-s2")
        assert ref2 is not None and ref2.session_id != sid1

        # Now complete the pending choice on a background thread and pump Qt events.
        pending_choice.set_result(True)
        for _ in range(50):
            QTest.qWait(10)
            if win.findChild(EndSessionCard) is not None:
                break

        assert win.findChild(EndSessionCard) is not None, (
            "EndSessionCard was suppressed after open-window restart set session_origin"
        )
    finally:
        transcripts.close()
        windows.close()
        history.close()
        clips.close()
        QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
