"""Every sentence plays its own recording when kept, else current voice."""

from __future__ import annotations

import gc
import json
import logging
import math
import os
import subprocess
import sys
from collections.abc import Iterator
from contextlib import ExitStack, closing, contextmanager
from datetime import UTC, datetime
from io import BytesIO
from itertools import pairwise
from pathlib import Path
from threading import Event, Thread
from time import perf_counter
from types import SimpleNamespace
from unittest.mock import Mock

import numpy as np
import pytest
import soundfile as sf
from PySide6.QtCore import QEvent, QPoint, Qt
from PySide6.QtGui import QCursor
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QWidget
from shiboken6 import isValid
from tests.shell import conftest as shell_fixtures
from tests.ui.fakes import MemorySettingsStore, chinese_tools
from tests.ui_next.capture import assert_png_capture
from tests.ui_next.history_memory_clips import memory_clips  # noqa: F401 - clip_store fixture
from tests.ui_next.history_seed import DEMO_SOURCE as SOURCE
from tests.ui_next.history_seed import demo_line, demo_session, history_archive
from tests.ui_next.recorded_audio import recorded_audio

from polyglotic_desktop.app.transcript_player import RecordedSession, Stretch
from polyglotic_desktop.core.learning.sentences import SentencePart
from polyglotic_desktop.core.listening.captions import (
    CaptionKind,
    CaptionUpdate,
    Clause,
    Language,
)
from polyglotic_desktop.core.listening.clip_limits import OPUS_BITRATE_KBPS
from polyglotic_desktop.core.listening.sources import (
    MIC,
    WHOLE_SYSTEM,
    SourceId,
    SourceLabel,
)
from polyglotic_desktop.core.listening.timing import VAD_SAMPLE_RATE, CaptionId
from polyglotic_desktop.main.sentence_playback import wire_sentence_playback
from polyglotic_desktop.platform.clip_recorder import ClipRecorder
from polyglotic_desktop.platform.clip_store import ClipStore
from polyglotic_desktop.platform.opus import opus_compression_level
from polyglotic_desktop.platform.session_audio import SessionAudio
from polyglotic_desktop.platform.speaking import Clip, SpeakerThread
from polyglotic_desktop.ports.clips import ClipMode
from polyglotic_desktop.ports.history import LineRef, SessionHeader, SessionLine
from polyglotic_desktop.ports.speaker import Ended, LocalPlayback, Sounding, Voice
from polyglotic_desktop.ui_next.caption_windows import CaptionWindows
from polyglotic_desktop.ui_next.kit.line_actions import UNDO_TOAST_SEC
from polyglotic_desktop.ui_next.kit.toast import current_toast
from polyglotic_desktop.ui_next.line_karaoke import LineSpeaker
from polyglotic_desktop.ui_next.saved_sentences import SavedSentences
from polyglotic_desktop.ui_next.selection_reading import SelectionReading
from polyglotic_desktop.ui_next.session_page import SessionPage
from polyglotic_desktop.ui_next.session_playback import SessionPlayback
from polyglotic_desktop.ui_next.transcripts import Transcripts
from polyglotic_desktop.ui_next.views.caption_window import CaptionLook
from polyglotic_desktop.ui_next.views.placement import Rect
from polyglotic_desktop.ui_next.views.sentence_playback import (
    PlaybackSource,
    PlaybackTarget,
    RecordingSlice,
    decide_line_playback,
    session_line_slice,
)
from polyglotic_desktop.ui_next.word_speech import WordSpeech

OTHER_SOURCE = SourceId("app:other")
KEY = "demo"
OTHER_KEY = "other"
AREA = Rect(0, 0, 1920, 1040)
EN = Language("en")


@pytest.fixture(autouse=True)
def _no_playback_windows_left(
    qapp: QApplication, close_the_tests_windows: None
) -> Iterator[None]:
    """Check each owner before the shared window sweep can hide a missed close."""
    before = set(qapp.topLevelWidgets())
    yield
    remaining = set(qapp.topLevelWidgets()) - before
    assert not remaining, sorted(type(widget).__name__ for widget in remaining)
    qapp.processEvents()
    gc.collect()


def _close_windows(
    windows: CaptionWindows, transcripts: Transcripts | None = None
) -> None:
    """Finish Qt deletion while the recording and archive are still available."""
    if transcripts is not None:
        transcripts.close()
        # The tray normally owns this menu's lifetime. These tests have no tray.
        transcripts.menu.close()
        transcripts.menu.deleteLater()
    windows.close()
    if windows.card is not None:
        # CaptionWindows hides the reusable lookup card when listening stops.
        windows.card.deleteLater()
    QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)


@contextmanager
def _closing_widget[W: QWidget](widget: W) -> Iterator[W]:
    """A standalone widget stays alive after close() unless we also delete it."""
    try:
        yield widget
    finally:
        widget.close()
        widget.deleteLater()
        QApplication.sendPostedEvents(widget, QEvent.Type.DeferredDelete)


class _FakeSpeaker:
    """Fake audio output: records voice reads and clip PCM blocks, no real sound."""

    def __init__(self) -> None:
        self.voice = Voice("v-en", "Demo Voice", "en")
        self.spoken_voices: list[Voice] = []
        self.said: list[tuple[str, str]] = []
        self.clips: list[list[tuple[bytes, int]]] = []
        self.fallbacks: list[tuple[str, Voice] | None] = []
        self.stops = 0
        self.last_ended: Ended | None = None
        self.clock = SimpleNamespace(now=10.0)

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
        self.spoken_voices.append(voice)
        self.last_ended = ended

    def play_clip(
        self,
        load: LocalPlayback,
        sounding: Sounding,
        ended: Ended,
        fallback: tuple[str, Voice] | None = None,
    ) -> None:
        blocks = list(load())
        self.clips.append(blocks)
        self.fallbacks.append(fallback)
        self.last_ended = ended
        if blocks:
            dur = sum(len(pcm) / (2 * rate) for pcm, rate in blocks)
            sounding(self.clock.now, dur)
        elif fallback is not None:
            text, voice = fallback
            self.said.append((text, voice.language))

    def stop(self) -> None:
        self.stops += 1


def _tone(seconds: float, rate: int = VAD_SAMPLE_RATE) -> np.ndarray:
    n = round(seconds * rate)
    t = np.arange(n, dtype=np.float32) / rate
    return (0.25 * np.sin(2.0 * math.pi * 440.0 * t)).astype(np.float32)


def _tone_session(
    start_ms: float, duration_ms: int, rate: int = 8_000
) -> RecordedSession:
    frames = round(duration_ms * rate / 1000)
    tone = _tone(duration_ms / 1000.0, rate=rate)

    def read(offset: int, count: int) -> np.ndarray:
        return tone[offset : offset + count]

    stretch = Stretch("demo", start_ms, rate, frames, read)
    return RecordedSession((stretch,), rate, has_history_timing=True)


def _playback_store(sessions: dict[str, RecordedSession] | None = None) -> Mock:
    """Supply whole recordings through the recorder's existing read-only fallback."""
    store = Mock(spec_set=ClipStore)
    store.session_audio.side_effect = (sessions or {}).get
    store.has.return_value = False  # No separately saved sentence clips.
    return store


def _recorded_tone(session_id: str) -> ClipRecorder:
    encoded = BytesIO()
    sf.write(
        encoded,
        _tone(2.0),
        VAD_SAMPLE_RATE,
        format="OGG",
        subtype="OPUS",
        compression_level=opus_compression_level(OPUS_BITRATE_KBPS.value * 1000),
    )
    audio = recorded_audio(SOURCE, encoded.getvalue())
    return ClipRecorder(_playback_store({session_id: audio}))


def _caption_update(
    cid: str,
    text: str,
    *,
    kind: CaptionKind = CaptionKind.FINISHED,
    source: SourceId = SOURCE,
) -> CaptionUpdate:
    return CaptionUpdate(
        CaptionId(cid),
        source,
        kind,
        clauses=(Clause(text, {}),),
        language=EN,
    )


def _rms(blocks: list[tuple[bytes, int]]) -> float:
    pcm = np.concatenate(
        [np.frombuffer(data, dtype="<i2") for data, _ in blocks if data]
    )
    if not pcm.size:
        return 0.0
    return float(np.sqrt(np.mean((pcm.astype(np.float64) / 32768.0) ** 2)))


# -- 1. Pure single decision & never-silence checks ---------------------------------


def test_decide_line_playback_prefers_recording_falls_back_for_live_or_unflushed() -> (
    None
):
    rec = _tone_session(0.0, 2_000)

    def resolver(target: PlaybackTarget) -> RecordingSlice | None:
        if target.line_ref == LineRef("s1", 1):
            return RecordingSlice(recorded=rec, start_ms=0, end_ms=1000)
        if target.line_ref == LineRef("s1", 2):
            return RecordingSlice(recorded=rec, start_ms=5000, end_ms=6000)
        return None

    # Finished line with recorded audio -> RECORDING
    mode, found = decide_line_playback(
        PlaybackTarget("Hello", "en", line_ref=LineRef("s1", 1), live=False),
        resolver,
    )
    assert mode is PlaybackSource.RECORDING and found is not None

    # Line still being heard -> VOICE even when resolver would return audio
    mode, found = decide_line_playback(
        PlaybackTarget("Hello", "en", line_ref=LineRef("s1", 1), live=True),
        resolver,
    )
    assert mode is PlaybackSource.VOICE and found is None

    # Slice outside recorded ranges (no audio) -> VOICE (never silence)
    mode, found = decide_line_playback(
        PlaybackTarget("Gap", "en", line_ref=LineRef("s1", 2), live=False),
        resolver,
    )
    assert mode is PlaybackSource.VOICE and found is None

    # Unflushed open live recording -> None until flushed past the line's span
    partial_live = _tone_session(0.0, 900)
    assert (
        session_line_slice(partial_live, 800, 1800, margin_ms=300, open_live=True)
        is None
    )
    flushed_live = _tone_session(0.0, 1900)
    assert session_line_slice(
        flushed_live, 800, 1800, margin_ms=300, open_live=True
    ) == (500, 1900)


def test_local_speaker_skips_empty_recording_and_falls_back_to_voice() -> None:
    class _FakeOut:
        def __init__(self) -> None:
            self.started: list[int] = []

        def start(self, clip) -> bool:
            self.started.append(clip.frames)
            return True

        def playing(self) -> bool:
            return False

        def stop(self) -> None:
            pass

    class _FakeVoices:
        def __init__(self) -> None:
            self.synthesized: list[str] = []

        def found(self) -> tuple[Voice, ...]:
            return (Voice("v", "Voice", "en"),)

        def synthesize(self, text: str, voice: Voice, rate: float):
            self.synthesized.append(text)
            pcm = np.full(1600, 2000, dtype="<i2").tobytes()
            return Clip(pcm, 16_000)

    out = _FakeOut()
    voices = _FakeVoices()
    speaker = SpeakerThread(voices, output=lambda: out)
    try:
        done: list[bool] = []
        voice = Voice("v", "Voice", "en")

        def broken_recording():
            raise OSError("not flushed")
            yield  # pragma: no cover

        speaker.play_clip(
            broken_recording,
            lambda *_: None,
            done.append,
            ("Fallback line", voice),
        )
        # Wait briefly on speaker thread to finish synthetic fallback
        import time

        deadline = time.monotonic() + 3.0
        while not done and time.monotonic() < deadline:
            time.sleep(0.01)
        assert done == [True]
        assert voices.synthesized == ["Fallback line"]
        assert out.started and out.started[0] > 0
    finally:
        speaker.close()


# -- 2. Caption window & Joined window (Play button, L key, tooltip, karaoke) --------


def test_caption_window_line_play_picks_recording_when_kept_and_voice_when_none(
    qapp: QApplication,
) -> None:
    archive = history_archive()
    header = demo_session("sess-1")
    clips = _recorded_tone(header.id)
    words_json = json.dumps(
        [
            {"original": [0, 5], "start_ms": 200, "end_ms": 600},
            {"original": [6, 11], "start_ms": 600, "end_ms": 1000},
        ]
    )
    archive.add_lines(
        header,
        [
            demo_line(header, 1, "Hello world", 200, 1000, words_json=words_json),
            demo_line(header, 2, "Outside range", 5000, 5800),
        ],
    )

    speaker = _FakeSpeaker()
    word_speech = WordSpeech(speaker)
    line_speaker = LineSpeaker(speaker, lambda _lang: speaker.voice)
    wire_sentence_playback(
        line_speaker=line_speaker,
        local_speaker=speaker,
        word_speech=word_speech,
        hush=lambda *_: None,
        clips=clips,
        session_audio=None,
        archive=archive,
        every_learner=lambda: (),
    )

    windows = CaptionWindows(MemorySettingsStore(), areas=lambda: [AREA])
    windows.line_speaker = line_speaker
    refs: dict[object, LineRef] = {
        CaptionId("cap-recorded"): LineRef("sess-1", 1),
        CaptionId("cap-unrecorded"): LineRef("sess-1", 2),
    }
    windows.line_for = lambda cid: refs.get(cid)
    windows.set_labels({SOURCE: SourceLabel("Demo", "#669ce0")}, "You")
    try:
        windows.set_captioned([(KEY, SOURCE)])
        shown = windows.windows[KEY]
        windows.apply(_caption_update("cap-recorded", "Hello world"))
        windows.apply(_caption_update("cap-unrecorded", "Outside range"))
        windows.apply(
            _caption_update("cap-live", "Still speaking", kind=CaptionKind.LIVE)
        )
        qapp.processEvents()

        by_cid = {ln.caption_id: ln for ln in shown.view.lines}
        recorded_line = by_cid[CaptionId("cap-recorded")]
        unrecorded_line = by_cid[CaptionId("cap-unrecorded")]
        live_line = by_cid[CaptionId("cap-live")]

        # Recorded line: tooltip says "Play the recording (L)" and click plays audio (not TTS).
        shown._set_hovered_line(recorded_line.key)
        assert shown.line_listen_button.toolTip() == "Play the recording (L)"
        assert shown.line_listen_button.accessibleName() == "Play the recording"
        shown.line_listen_button.click()
        qapp.processEvents()
        assert speaker.clips and _rms(speaker.clips[-1]) > 0.05
        assert speaker.said == []
        assert shown.line_listen_button.accessibleName() == "Stop"
        # Toggle off with L key.
        shown.setFocus()
        QTest.keyClick(shown, Qt.Key.Key_L)
        qapp.processEvents()
        assert shown.line_listen_button.accessibleName() == "Play the recording"

        # L key on recorded line plays recording too.
        speaker.clips.clear()
        QTest.keyClick(shown, Qt.Key.Key_L)
        qapp.processEvents()
        assert speaker.clips and _rms(speaker.clips[-1]) > 0.05
        assert speaker.said == []
        line_speaker.stop()

        # Unrecorded line: tooltip says "Read aloud (L)" and click falls back to voice.
        speaker.clips.clear()
        shown._set_hovered_line(unrecorded_line.key)
        assert shown.line_listen_button.toolTip() == "Read aloud (L)"
        assert shown.line_listen_button.accessibleName() == "Read aloud"
        shown.line_listen_button.click()
        qapp.processEvents()
        assert speaker.clips == []
        assert speaker.said == [("Outside range", "en")]
        line_speaker.stop()

        # Live line (still being heard): tooltip says "Read aloud (L)" and plays voice.
        speaker.said.clear()
        shown._set_hovered_line(live_line.key)
        assert shown.line_listen_button.toolTip() == "Read aloud (L)"
        shown.line_listen_button.click()
        qapp.processEvents()
        assert speaker.clips == []
        assert speaker.said == [("Still speaking", "en")]
    finally:
        line_speaker.stop()
        _close_windows(windows)
        clips.close()
        archive.close()


def test_joined_window_l_key_plays_column_recording(
    qapp: QApplication,
) -> None:
    speaker = _FakeSpeaker()
    line_speaker = LineSpeaker(speaker, lambda _lang: speaker.voice)
    rec = _tone_session(0.0, 2_000)
    played_slices: list[RecordingSlice] = []

    line_speaker.recording_resolver = lambda target: (
        RecordingSlice(recorded=rec, start_ms=100, end_ms=900)
        if target.line_ref == LineRef("s1", 1)
        else None
    )

    def fake_play_recording(
        slice_info: RecordingSlice, _target: PlaybackTarget, _key: object, _ended: Ended
    ) -> bool:
        played_slices.append(slice_info)
        return True

    line_speaker.play_recording = fake_play_recording

    windows = CaptionWindows(MemorySettingsStore(), areas=lambda: [AREA])
    windows.line_speaker = line_speaker
    windows.line_for = lambda cid: (
        LineRef("s1", 1) if cid == CaptionId("joined-cap-1") else None
    )
    windows.set_labels(
        {
            SOURCE: SourceLabel("App A", "#669ce0"),
            OTHER_SOURCE: SourceLabel("App B", "#d28557"),
        },
        "You",
    )
    try:
        windows.set_captioned([(KEY, SOURCE), (OTHER_KEY, OTHER_SOURCE)])
        windows.join()
        joined = windows.joined_window
        assert joined is not None
        col = windows.windows[KEY]
        windows.apply(_caption_update("joined-cap-1", "Joined line"))
        qapp.processEvents()
        line = col.view.lines[-1]
        col._set_hovered_line(line.key)
        joined.setFocus()
        QTest.keyClick(joined, Qt.Key.Key_L)
        qapp.processEvents()
        assert len(played_slices) == 1
        assert speaker.said == []
    finally:
        line_speaker.stop()
        _close_windows(windows)


# -- 3. Side panel Saved card Play button + karaoke + live Transcript tab -----------


def test_side_panel_saved_card_has_play_and_plays_sentence_span_with_karaoke(
    qapp: QApplication,
) -> None:
    archive = history_archive()
    header = demo_session("sess-panel")
    clips = _recorded_tone(header.id)
    words_json = json.dumps(
        [
            {"original": [0, 5], "start_ms": 300, "end_ms": 700},
            {"original": [6, 11], "start_ms": 700, "end_ms": 1100},
        ]
    )
    archive.add_lines(
        header,
        [
            demo_line(header, 1, "Hello world", 300, 1100, words_json=words_json),
            demo_line(header, 2, "No audio here", None, None),
        ],
    )

    speaker = _FakeSpeaker()
    word_speech = WordSpeech(speaker)
    line_speaker = LineSpeaker(speaker, lambda _lang: speaker.voice)
    learner = chinese_tools()
    wire_sentence_playback(
        line_speaker=line_speaker,
        local_speaker=speaker,
        word_speech=word_speech,
        hush=lambda *_: None,
        clips=clips,
        session_audio=None,
        archive=archive,
        every_learner=lambda: (learner,),
    )

    windows = CaptionWindows(
        MemorySettingsStore(), areas=lambda: [AREA], learner=learner
    )
    windows.line_speaker = line_speaker
    refs: dict[object, LineRef] = {
        CaptionId("panel-cap-1"): LineRef("sess-panel", 1),
        CaptionId("panel-cap-2"): LineRef("sess-panel", 2),
    }
    windows.line_for = lambda cid: refs.get(cid)
    windows.set_labels({SOURCE: SourceLabel("Demo", "#669ce0")}, "You")
    transcripts = Transcripts(windows, MemorySettingsStore(), learner=learner)
    transcripts.line_speaker = line_speaker
    try:
        windows.set_captioned([(KEY, SOURCE)])
        u1 = _caption_update("panel-cap-1", "Hello world")
        u2 = _caption_update("panel-cap-2", "No audio here")
        shown = windows.windows[KEY]
        windows.apply(u1)
        windows.apply(u2)
        transcripts.apply(u1)
        transcripts.apply(u2)
        qapp.processEvents()

        # Save both lines so two SavedCards appear in the side panel's Saved tab.
        for ln in shown.view.lines:
            assert shown.save_line(ln.key)
        qapp.processEvents()

        transcripts.side_panels.toggle(KEY)
        qapp.processEvents()
        panel = transcripts.side_panels.shown[shown]
        panel.select_tab("saved")
        qapp.processEvents()

        # Deterministic clock on karaoke playhead.
        panel.saved.karaoke._karaoke._clock = lambda: speaker.clock.now

        assert len(panel.saved_cards) == 2
        by_text = {c.original_label.text(): c for c in panel.saved_cards}
        rec_card = by_text["Hello world"]
        tts_card = by_text["No audio here"]

        assert rec_card.play_button is not None
        assert rec_card.play_button.toolTip() == "Play the recording (L)"
        assert tts_card.play_button is not None
        assert tts_card.play_button.toolTip() == "Read aloud (L)"

        # Play the saved sentence and highlight its words in sync.
        speaker.clock.now = 10.0
        rec_card.play_button.click()
        qapp.processEvents()
        assert speaker.clips and _rms(speaker.clips[-1]) > 0.05
        assert speaker.said == []
        assert rec_card.play_button.accessibleName() == "Stop"

        # Advance clock into word 1 ("Hello": 300..700 ms in clip starting at 0 ms)
        speaker.clock.now = 10.45
        panel.saved.karaoke._karaoke.advance()
        assert rec_card.spoken_span == (0, 5)

        # Advance clock into word 2 ("world": 700..1100 ms)
        speaker.clock.now = 10.85
        panel.saved.karaoke._karaoke.advance()
        assert rec_card.spoken_span == (6, 11)

        # Stopping clears the karaoke span and resets tooltip.
        rec_card.play_button.click()
        qapp.processEvents()
        assert rec_card.spoken_span is None
        assert rec_card.play_button.toolTip() == "Play the recording (L)"

        # Clicking Play on the unrecorded SavedCard falls back to voice.
        speaker.clips.clear()
        tts_card.play_button.click()
        qapp.processEvents()
        assert speaker.clips == []
        assert speaker.said == [("No audio here", "en")]
        line_speaker.stop()

        # Side panel Transcript tab & TranscriptWindow use the same recording-first path.
        panel.select_tab("transcript")
        qapp.processEvents()
        speaker.clips.clear()
        speaker.said.clear()
        by_cid = {ln.caption_id: ln for ln in panel.model.all_lines}
        assert panel.canvas.listen_line(by_cid[CaptionId("panel-cap-1")])
        assert speaker.clips and _rms(speaker.clips[-1]) > 0.05
        assert speaker.said == []
        line_speaker.stop()

        speaker.clips.clear()
        transcripts.show(KEY)
        qapp.processEvents()
        tw = transcripts.shown[KEY]
        tw_lines = {ln.caption_id: ln for ln in tw.list.lines}
        assert tw.list.listen_line(tw_lines[CaptionId("panel-cap-1")])
        assert speaker.clips and _rms(speaker.clips[-1]) > 0.05
        assert speaker.said == []
        line_speaker.stop()
        assert tw.list.listen_line(tw_lines[CaptionId("panel-cap-2")])
        assert speaker.said == [("No audio here", "en")]
    finally:
        line_speaker.stop()
        _close_windows(windows, transcripts)
        clips.close()
        archive.close()


# -- 4. Live recording flush transition (unflushed -> voice, flushed -> recording) ---


def test_live_unflushed_line_uses_voice_then_switches_to_recording_once_flushed(
    tmp_path: Path,
) -> None:
    archive = history_archive()
    session_audio = SessionAudio(tmp_path / "audio", recover_on_open=False)
    clips = ClipRecorder(_playback_store(), session_audio=session_audio)
    header = demo_session("sess-live")
    archive.add_lines(header, [demo_line(header, 1, "Live flushed check", 100, 1200)])
    speaker = _FakeSpeaker()
    word_speech = WordSpeech(speaker)
    line_speaker = LineSpeaker(speaker, lambda _lang: speaker.voice)
    wire_sentence_playback(
        line_speaker=line_speaker,
        local_speaker=speaker,
        word_speech=word_speech,
        hush=lambda *_: None,
        clips=clips,
        session_audio=session_audio,
        archive=archive,
        every_learner=lambda: (),
    )
    target = PlaybackTarget(
        text="Live flushed check",
        language="en",
        line_ref=LineRef("sess-live", 1),
        source_id=str(SOURCE),
    )
    try:
        # Start live session recording with no audio written yet -> VOICE.
        t0 = clips.clock()
        clips.start(
            str(SOURCE),
            "Demo",
            session_id="sess-live",
            session_origin=t0,
        )
        clips.drain()
        assert line_speaker.playback_source(target) is PlaybackSource.VOICE
        assert line_speaker.listen_target(target)
        assert speaker.said == [("Live flushed check", "en")]
        assert speaker.clips == []
        line_speaker.stop()

        # One capture block is enough to expose a complete Opus page to the live reader.
        clips.frame(str(SOURCE), t0, _tone(2.5))
        clips.drain()

        assert line_speaker.playback_source(target) is PlaybackSource.RECORDING
        speaker.said.clear()
        assert line_speaker.listen_target(target)
        assert speaker.clips and _rms(speaker.clips[-1]) > 0.05
        assert speaker.said == []
    finally:
        line_speaker.stop()
        clips.close()
        archive.close()


# -- 5. History SessionPage & Words SavedSentences tooltips -------------------------


def test_history_and_saved_sentences_tooltips_reflect_recording_vs_voice(
    qapp: QApplication,
) -> None:
    archive = history_archive()
    header = demo_session("s-hist")
    archive.add_lines(
        header,
        [
            demo_line(header, 1, "Recorded history line", 0, 600),
            demo_line(header, 2, "Gap history line", 2000, 2600),
        ],
    )
    speaker = _FakeSpeaker()
    line_speaker = LineSpeaker(speaker, lambda _lang: speaker.voice)
    rec = _tone_session(0.0, 1_000)
    vocab = chinese_tools().vocabulary
    s_rec = vocab.save_sentence(
        (SentencePart("Demo", "Saved recorded"),), "Saved recorded", ""
    )
    s_tts = vocab.save_sentence(
        (SentencePart("Demo", "Saved voice only"),), "Saved voice only", ""
    )
    with (
        closing(archive),
        _closing_widget(
            SessionPage(
                archive,
                header,
                playback=SessionPlayback(rec, speaker, lambda *_: None),
                look=CaptionLook(),
                line_speaker=line_speaker,
            )
        ) as page,
        _closing_widget(SavedSentences(lambda: vocab, language="en")) as sentences,
    ):
        sentences.use_clips(lambda sid: sid == s_rec.id, line_speaker)
        sentences.refresh()
        # History: line 1 is covered by recording -> "Play the recording"; line 2 is in gap -> "Read aloud".
        line1 = page.transcript._line_at(0)
        line2 = page.transcript._line_at(1)
        with (
            _closing_widget(page.transcript.line_menu(line1)) as m1,
            _closing_widget(page.transcript.line_menu(line2)) as m2,
        ):
            assert any(a.text() == "Play the recording" for a in m1.actions())
            assert any(a.text() == "Read aloud" for a in m2.actions())
        # Check before deleting their parent, which would mask a missed menu.
        assert not isValid(m1) and not isValid(m2)

        # Words Saved sentences: tooltips distinguish recording vs voice.
        rows_by_id = {r.sentence_id: r for r in sentences._row_list}
        assert rows_by_id[s_rec.id].play.toolTip() == "Play the recording (L)"
        assert rows_by_id[s_tts.id].play.toolTip() == "Read aloud (L)"


@pytest.fixture
def line_store(request: pytest.FixtureRequest, mode: str) -> Iterator[ClipStore]:
    if mode == "closed":
        # Only this recording competes with a persisted clip after the window is gone.
        yield request.getfixturevalue("clip_store")
    else:
        store = _playback_store()
        yield store
        # Unsaved audio must never be persisted, even on worker shutdown.
        store.append.assert_not_called()
        store.replace_recording.assert_not_called()


@pytest.mark.parametrize("mode", ["closed", "open", "clipping", "none"])
def test_unsaved_line_plays_own_span(
    qapp: QApplication, request: pytest.FixtureRequest, mode: str, line_store: ClipStore
) -> None:
    now = datetime(2026, 12, 13, tzinfo=UTC)
    archive = history_archive()
    audio = None
    if mode in ("closed", "open"):
        # Both modes filter simultaneous Opus stretches by source.
        audio = SessionAudio(
            request.getfixturevalue("tmp_path") / "audio", recover_on_open=False
        )
    clips = ClipRecorder(line_store, session_audio=audio, clock=lambda: 10.0)
    speaker = _FakeSpeaker()
    learner = chinese_tools()
    learner.of("en").vocabulary.sentence_clips = clips
    lines = LineSpeaker(speaker, lambda _language: speaker.voice)
    wire_sentence_playback(
        line_speaker=lines,
        local_speaker=speaker,
        word_speech=WordSpeech(speaker),
        hush=lambda *_: None,
        clips=clips,
        session_audio=audio,
        archive=archive,
        every_learner=lambda: (learner,),
    )
    windows = CaptionWindows(
        MemorySettingsStore(), areas=lambda: [AREA], learner=learner
    )
    windows.line_speaker = lines
    windows.set_labels({SOURCE: SourceLabel("Demo", "#669ce0")}, "You")
    transcripts = Transcripts(windows, None, learner=learner)
    transcripts.line_speaker = lines
    try:
        windows.set_captioned([(KEY, SOURCE)])
        shown = windows.windows[KEY]
        if audio is not None:
            header = demo_session("s", stamp=now.isoformat())
            archive.add_lines(header, [demo_line(header, 1, "One line", 600, 1200)])
            windows.line_for = lambda cid: LineRef("s", 1) if cid == "a" else None
        clips.set_clipping(mode == "clipping")
        for source, hz in ((SOURCE, 440), (OTHER_SOURCE, 880)):
            if audio is not None:
                clips.start(
                    source,
                    "Demo",
                    session_id="s",
                    session_origin=10.0,
                )
            # The requested 600 ms plus 200 ms on either side, surrounded by a
            # third pitch. A whole recording or a mix of sources must fail.
            t = np.arange(3 * VAD_SAMPLE_RATE) / VAD_SAMPLE_RATE
            samples = 0.25 * np.sin(
                2 * np.pi * t * np.where((t >= 0.4) & (t < 1.4), hz, 220)
            )
            clips.frame(source, 10.0, samples.astype(np.float32))
            clips.mark(source, "a", 10.6, 11.2)
            if mode == "closed":
                clips.stop(source)
        clips.drain()
        update = _caption_update("a", "One line")
        windows.apply(update)
        transcripts.apply(update)
        transcripts.side_panels.toggle(KEY)
        panel = transcripts.side_panels.shown[shown]
        panel.tabs["transcript"].click()
        qapp.processEvents()

        def listen_both(expected: int | None) -> None:
            for view in ("window", "panel"):
                speaker.said.clear()
                speaker.clips.clear()
                if view == "window":
                    shown._set_hovered_line(shown.view.lines[-1].key)
                    shown.line_listen_button.click()
                else:
                    panel.canvas.show_caption(CaptionId("a"))
                    QTest.keyClick(panel.canvas, Qt.Key.Key_L)
                qapp.processEvents()
                if expected is None:
                    assert speaker.said == [("One line", "en")] and not speaker.clips
                else:
                    assert not speaker.said and len(speaker.clips) == 1, view
                    blocks = speaker.clips[0]
                    pcm = np.frombuffer(
                        b"".join(data for data, _ in blocks), dtype="<i2"
                    )
                    assert len(pcm) == blocks[0][1] == VAD_SAMPLE_RATE
                    spectrum = abs(np.fft.rfft(pcm))
                    assert spectrum.argmax() == expected
                    for other in {220, 440, 880} - {expected}:
                        assert spectrum[other] < spectrum[expected] / 30
                lines.stop()

        listen_both(None if mode == "none" else 440)
        if mode == "clipping":
            clips.set_clipping(False)
            listen_both(None)
        if mode == "closed":
            # A saved clip can differ from the recording. Remove the memory
            # window before replay to prove precedence of the persisted clip.
            clips.set_clipping(True)
            clips.frame(SOURCE, 10.0, _tone(3, VAD_SAMPLE_RATE // 2))
            clips.mark(SOURCE, "a", 10.6, 11.2)
            assert shown.save_line(shown.view.lines[-1].key)
            clips.drain()
            clips.set_clipping(False)
            listen_both(880)
    finally:
        lines.stop()
        _close_windows(windows, transcripts)
        clips.close()
        archive.close()


class _Output(_FakeSpeaker):
    """Pull a block only when the previous block reaches the synthetic device."""

    def play_clip(self, load, sounding, ended, fallback=None) -> None:
        self.blocks = load()
        self.sounding = sounding
        self.last_ended = ended
        self.clips.append([])
        self.pull()

    def pull(self) -> None:
        pcm, rate = next(self.blocks)
        self.clips[-1].append((pcm, rate))
        self.sounding(self.clock.now, len(pcm) / (2 * rate))


def test_resume_after_late_recording_growth(qapp: QApplication) -> None:
    speaker = _Output()
    samples = np.repeat(np.array([0.25, 0.25, -0.25, 0.5], np.float32), 1600)

    def recording(frames: int) -> RecordedSession:
        track = Stretch("pc", 0, 8000, frames, lambda i, n: samples[i : i + n])
        return RecordedSession((track,), 8000, has_history_timing=True)

    player = SessionPlayback(
        recording(3200), speaker, lambda *_: None, clock=lambda: speaker.clock.now
    )
    with _closing_widget(player):
        try:
            player.volume.setValue(50)
            player.mute.click()
            player.play.click()
            assert speaker.clips[-1] == [(bytes(3200), 8000)]
            stale = speaker.last_ended

            speaker.clock.now += 0.1
            player._advance_playhead()
            player.play.click()
            speaker.clock.now += 1
            assert player.timeline.value() == 100
            player.mute.click()
            player.play.click()
            player.timeline.setValue(200)
            assert stale is not None
            stale(False)
            assert speaker.clips[-1] == [(b"\x00\x10" * 1600, 8000)]
            player.update_audio(recording(4800))
            speaker.pull()
            assert speaker.clips[-1][-1] == (b"\x00\xf0" * 1600, 8000)
            assert next(speaker.blocks, None) is None

            # Publish another block after exhaustion but before completion.
            player.update_audio(recording(6400))
            assert speaker.last_ended is not None
            speaker.last_ended(True)
            assert (player.timeline.value(), player.timeline.maximum()) == (600, 800)
            player.play.click()
            assert speaker.clips[-1] == [(b"\x00\x20" * 1600, 8000)]
        finally:
            player.stop()


@pytest.fixture
def recorded_panel(qapp: QApplication):
    stamp = datetime(2026, 12, 13, tzinfo=UTC).isoformat()
    archive = history_archive()
    speaker = _Output()
    # Only these three lines have audio. Space them apart in the viewport.
    refs: dict[object, LineRef] = {}
    rows = []
    for n, start, end in ((1, 0, 1000), (12, 1000, 2400), (23, 4000, 6000)):
        refs[CaptionId(str(n))] = LineRef("s", n)
        words = [
            {"original": [0, 4], "start_ms": start, "end_ms": start + 400},
            {"original": [5, 6], "start_ms": start + 400, "end_ms": end},
        ]
        rows.append(
            SessionLine(
                "s",
                n,
                stamp,
                f"Line {n}",
                "",
                source_id=str(SOURCE),
                spoken_language="en",
                start_ms=start,
                end_ms=end,
                words_json=json.dumps(words),
            )
        )
    archive.add_lines(
        SessionHeader("s", stamp, None, str(SOURCE), "Demo", "en", "Demo", "", True),
        rows,
    )
    audio = RecordedSession(
        (
            Stretch(
                "first", 0, 8000, 19200, lambda offset, n: np.full(n, 0.25, np.float32)
            ),
            Stretch(
                "last",
                4000,
                8000,
                16000,
                lambda offset, n: np.full(n, -0.25, np.float32),
            ),
        ),
        8000,
        has_history_timing=True,
    )
    windows = CaptionWindows(None, areas=lambda: [AREA])
    windows.set_labels({SOURCE: SourceLabel("Demo", "#669ce0")}, "You")
    transcripts = Transcripts(windows, None)
    try:
        windows.set_captioned([(KEY, SOURCE)])
        shown = windows.windows[KEY]
        shown.resize(720, 460)
        windows.line_for = refs.get
        transcripts.use_live_recordings(
            archive,
            lambda sid, src: audio if (sid, src) == ("s", SOURCE) else None,
            speaker,
            lambda *_: None,
        )
        transcripts.recording_started(SOURCE, "s")
        for i in range(1, 36):
            update = _caption_update(str(i), f"Line {i}")
            windows.apply(update)
            transcripts.apply(update)
        shown.controls["transcript"].trigger()
        panel = transcripts.side_panels.shown[shown]
        panel.tabs["transcript"].click()
        for _ in range(100):
            QTest.qWait(10)
            player = panel.findChild(SessionPlayback)
            if player is not None and player.isVisible():
                break
        assert player is not None and player.isVisible(), "Transcript has no recording"
        player._clock = lambda: speaker.clock.now
        yield panel, player, speaker
    finally:
        _close_windows(windows, transcripts)
        archive.close()


def _visible_caption(panel, number: int) -> None:
    panel.canvas.repaint()
    assert any(
        line.caption_id == str(number) and panel.canvas.focused_line == line.key
        for line, _ in panel.canvas.placed
    )


def test_transcript_seeks_and_steps(recorded_panel) -> None:
    panel, player, speaker = recorded_panel
    slider = player.timeline
    assert slider.maximum() == 6000 and slider.gap_ranges == ((2400, 4000),)
    assert slider.width() >= panel.width() // 3
    image = slider.grab().toImage()
    # The gap alternates ink and background. A solid track has no dashes.
    mid = image.height() // 2
    inside = range(image.width() * 45 // 100, image.width() * 61 // 100)
    assert any(
        sum(
            image.pixel(x, y) != image.pixel(next_x, y)
            for x, next_x in pairwise(inside)
        )
        >= 2
        for y in range(image.height())
    )
    left = Qt.MouseButton.LeftButton

    def point(fraction: float) -> QPoint:
        return QPoint(round(fraction * slider.width()), mid)

    QTest.mouseClick(slider, left, pos=point(0.10))
    assert 0 < slider.value() < 1000
    _visible_caption(panel, 1)
    assert_png_capture(panel.window())
    QTest.mouseClick(slider, left, pos=point(0.60))
    assert 2400 < slider.value() < 4000
    assert panel.canvas.focused_line is None and not panel.canvas.said_now
    panel.canvas.repaint()
    assert any(line.caption_id == "23" for line, _ in panel.canvas.placed)
    QTest.mousePress(slider, left, pos=point(0.60))
    QTest.mouseMove(slider, point(0.78))
    _visible_caption(panel, 23)
    QTest.mouseRelease(slider, left, pos=point(0.78))
    assert 4000 < slider.value() < 6000
    player.play.click()
    assert np.frombuffer(speaker.clips[-1][0][0], "<i2")[0] == -8192
    # Smart 750 ms back rule: past 750 ms rewinds to current caption start (4000),
    # then a second Previous jumps to caption 12 (1000).
    if slider.value() > 4750:
        panel.previous.click()
        assert slider.value() == 4000
    panel.previous.click()
    assert slider.value() == 1000
    _visible_caption(panel, 12)
    assert np.frombuffer(speaker.clips[-1][0][0], "<i2")[0] == 8192
    panel.next.click()
    assert slider.value() == 4000
    _visible_caption(panel, 23)
    assert np.frombuffer(speaker.clips[-1][0][0], "<i2")[0] == -8192


def test_follow_respects_manual_scroll(recorded_panel) -> None:
    panel, player, speaker = recorded_panel
    player.play.click()
    _visible_caption(panel, 1)
    first = panel.canvas.focused_line
    assert panel.canvas.said_now[first][0].start == 0
    for _ in range(3):
        speaker.pull()
    assert panel.canvas.said_now[first][0].start == 5
    for _ in range(3):
        speaker.pull()
    _visible_caption(panel, 12)
    QTest.keyClick(panel.canvas, Qt.Key.Key_PageUp)
    anchor = panel.model.scroll.anchor
    assert anchor is not None and panel.live.isVisible()
    for _ in range(7):
        speaker.pull()
    # History plays short gaps as silence, with no row or word lit.
    assert 2400 <= player.timeline.value() < 4000
    assert panel.canvas.focused_line is None and not panel.canvas.said_now
    assert panel.model.scroll.anchor == anchor
    for _ in range(8):
        speaker.pull()
    assert player.timeline.value() >= 4000
    assert panel.model.scroll.anchor == anchor
    assert panel.canvas.focused_line == panel.model.lines[22].key
    panel.live.click()
    assert panel.model.scroll.following and panel.canvas.focused_line is None
    assert not panel.canvas.said_now and speaker.stops


A, B = SOURCE, OTHER_SOURCE
_NOW = datetime(2026, 12, 13, tzinfo=UTC)
_STAMP = _NOW.isoformat()
_LABELS = {A: SourceLabel("Demo", "#669ce0"), B: SourceLabel("Other", "#45ab98")}
_BOTH = [(KEY, A), (OTHER_KEY, B)]


def wait(condition, limit=4000):
    for _ in range(limit // 10):
        QTest.qWait(10)
        if condition():
            return
    assert condition(), "timed out"


def add(db, refs, src, sid, rows):
    items = []
    for n, (cid, start, end, text) in enumerate(rows, 1):
        refs[CaptionId(cid)] = LineRef(sid, n)
        items.append(
            SessionLine(
                sid,
                n,
                _STAMP,
                text,
                "",
                source_id=str(src),
                spoken_language="en",
                start_ms=start,
                end_ms=end,
                words_json=json.dumps(
                    [{"original": [0, len(text)], "start_ms": start, "end_ms": end}]
                ),
            )
        )
    header = SessionHeader(sid, _STAMP, None, str(src), "Demo", "en", "Demo", "", True)
    db.add_lines(header, items)
    return header


def tone(hz, seconds, rate=VAD_SAMPLE_RATE):
    return (
        0.25 * np.sin(2 * np.pi * hz * np.arange(round(seconds * rate)) / rate)
    ).astype(np.float32)


def frequency(blocks, want):
    pcm = np.frombuffer(b"".join(b for b, _ in blocks), "<i2")
    rate = blocks[0][1]
    a = abs(np.fft.rfft(pcm))
    peaks = {
        k: round(float(a[round(k * len(pcm) / rate)]) / len(pcm))
        for k in {440, 880} | want
    }
    assert all(v > 800 if k in want else v < 100 for k, v in peaks.items()), (
        peaks,
        want,
    )
    return peaks


def publish(w, tx, src, cid, text):
    update = _caption_update(cid, text, source=src)
    w.apply(update)
    tx.apply(update)


def open_panel(w, tx):
    win = w.windows[KEY]
    win.controls["transcript"].trigger()
    panel = tx.side_panels.shown[win.host or win]
    panel.tabs["transcript"].click()
    return panel


@contextmanager
def _clipping(qapp, worker=None, *, store=None, audio=None, late=False):
    db = history_archive()
    clips = ClipRecorder(
        store if store is not None else _playback_store(),
        session_audio=audio,
        clock=lambda: 10.0,
    )

    class Queued(_FakeSpeaker):
        holding = False

        def play_clip(self, load, sounding, ended, fallback=None):
            if self.holding:
                pending.append(load)
            else:
                super().play_clip(load, sounding, ended, fallback)

    pending: list[LocalPlayback] = []
    speaker = worker or Queued()
    learner = chinese_tools()
    learner.of("en").vocabulary.sentence_clips = clips
    lines = LineSpeaker(speaker, lambda lang: speaker.voice)
    wire_sentence_playback(
        line_speaker=lines,
        local_speaker=speaker,
        word_speech=WordSpeech(speaker),
        hush=lambda *_: None,
        clips=clips,
        session_audio=audio,
        archive=db,
        every_learner=lambda: (learner,),
    )
    w = CaptionWindows(MemorySettingsStore(), areas=lambda: [AREA], learner=learner)
    w.line_speaker = lines
    w.set_labels(_LABELS, "You")
    tx = Transcripts(w, None, learner=learner)
    tx.line_speaker = lines
    refs: dict[object, LineRef] = {}
    w.line_for = refs.get
    try:
        w.set_captioned(_BOTH)
        win = w.windows[KEY]
        clips.set_clipping(True)
        for src, hz, cid in [(A, 440, "a"), (B, 880, "b")]:
            clips.frame(src, 10.0, tone(hz, 3))
            clips.mark(src, cid, 10.6, 11.2)
        clips.drain()
        publish(w, tx, A, "a", "Hello")
        publish(w, tx, B, "b", "Hello")
        if worker is not None:
            if not late:
                tx.say_it = SelectionReading(worker)
            tx.use_live_recordings(
                db,
                lambda sid, _src: clips.store.session_audio(sid),
                worker,
                lambda *_: None,
            )
            w.join()
            qapp.processEvents()
        panel = open_panel(w, tx)
        qapp.processEvents()

        def button(shown, name):
            shown._set_hovered_line(shown.view.lines[-1].key)
            getattr(shown, name).click()
            qapp.processEvents()

        def click(view, *, reset=True):
            if reset:
                lines.stop()
                speaker.said.clear()
                speaker.clips.clear()
            if view == "panel":
                panel.canvas.show_caption(CaptionId("a"))
                QTest.keyClick(panel.canvas, Qt.Key.Key_L)
                qapp.processEvents()
            else:
                button(
                    win if view == "window" else w.windows[OTHER_KEY],
                    "line_listen_button",
                )

        def play(view):
            click(view)
            if speaker.said == [("Hello", "en")] and not speaker.clips:
                return "voice"
            assert not speaker.said and len(speaker.clips) == 1
            frequency(speaker.clips[-1], {880 if view == "other" else 440})
            return "880" if view == "other" else "440"

        def replay():
            return tuple(play(v) for v in ("window", "panel"))

        yield SimpleNamespace(
            clips=clips,
            tx=tx,
            w=w,
            db=db,
            refs=refs,
            win=win,
            lines=lines,
            button=button,
            click=click,
            replay=replay,
            play=play,
            panel=panel,
            speaker=speaker,
            pending=pending,
        )
    finally:
        lines.stop()
        _close_windows(w, tx)
        clips.close()
        db.close()


@pytest.mark.parametrize("gap", [2000, 2001])
@pytest.mark.parametrize("extra", [0, 1])
def test_partial_line_highlights_only_audible_words(qapp, gap, extra):
    reply = 500 + gap
    duration = reply + extra
    audio = _tone_session(0, duration, VAD_SAMPLE_RATE)
    with _clipping(qapp, store=_playback_store({"s": audio})) as d:
        d.clips.set_clipping(False)
        header = demo_session("s")
        words = json.dumps(
            [
                {"original": [0, 3], "start_ms": 0, "end_ms": 500},
                {"original": [4, 7], "start_ms": reply, "end_ms": reply + 500},
            ]
        )
        row = demo_line(header, 1, "red fox", 0, reply + 500, words_json=words)
        d.db.add_lines(header, [row])
        d.refs[CaptionId("cut")] = LineRef("s", 1)
        publish(d.w, d.tx, A, "cut", "red fox")
        qapp.processEvents()

        clock = d.speaker.clock
        head = d.win._line_karaoke._karaoke
        head._clock = lambda: clock.now
        d.click("window")
        (blocks,) = d.speaker.clips
        assert not d.speaker.said
        assert all(rate == VAD_SAMPLE_RATE for _, rate in blocks)
        assert (
            sum(len(pcm) for pcm, _ in blocks) == duration * VAD_SAMPLE_RATE // 1000 * 2
        )

        def highlighted():
            return [
                (word.start, word.end)
                for words in d.win.canvas.said_now.values()
                for word in words
            ]

        assert highlighted() == [(0, 3)]
        clock.now += (duration - 1) / 1000
        head.advance()
        assert highlighted() == ([(4, 7)] if extra else [])
        clock.now += 0.001
        head.advance()
        assert not highlighted()


def _toggle_save(d):
    d.button(d.win, "line_save_button")
    if d.win.save_strip is not None and d.win.save_strip.isVisible():
        d.win.save_strip.save_button.click()
    d.clips.drain()


@contextmanager
def _deleted(d):
    _toggle_save(d)
    vocab, sid = next(iter(d.win._saved_occurrences.values()))
    assert d.clips.has(sid) and vocab.sentence(sid) is not None
    assert d.replay() == ("440", "440")
    d.lines.stop()
    _toggle_save(d)
    assert vocab.sentence(sid) is None and not d.clips.has(sid)
    toast = current_toast()
    assert toast is not None and "Undo" in toast.text()
    QTest.mouseClick(toast, Qt.MouseButton.LeftButton)
    d.clips.drain()
    assert vocab.sentence(sid) and d.clips.has(sid)
    assert d.replay() == ("440", "440")
    d.lines.stop()
    _toggle_save(d)
    with _erased(d):
        assert vocab.sentence(sid) is None
        yield


@contextmanager
def _erased(d):
    """An independent connection must see physical erasure before and after replay."""
    with closing(d.clips.store._read()) as con:

        def count():
            return con.execute("select count(*) from blocks").fetchone()[0]

        wait(lambda: count() == 0, round((UNDO_TOAST_SEC.value + 3) * 1000))
        d.clips.drain()
        assert count() == 0 and not d.clips.store.recordings()
        assert not d.win._saved_occurrences
        yield
        d.clips.drain()
        assert count() == 0 and not d.clips.store.recordings()


def test_deletion(qapp, clip_store):
    with _clipping(qapp, store=clip_store) as d, _deleted(d):
        assert d.play("other") == "880"
        assert d.replay() == ("voice", "voice")


@pytest.mark.parametrize("record", [False, True])
def test_indexed_deletion(qapp, request, clip_store, record):
    audio = None
    if record:
        # The remaining Opus recording must still play after clip erasure.
        audio = SessionAudio(
            request.getfixturevalue("tmp_path") / "audio", recover_on_open=False
        )
    with _clipping(qapp, store=clip_store, audio=audio) as d:
        add(d.db, d.refs, A, "s", [("a", 600, 1200, "Hello")])
        if record:
            d.clips.start(A, "Demo", session_id="s", session_origin=10.0)
            d.clips.frame(A, 10.0, tone(440, 3))
            d.clips.stop(A)
            d.clips.drain()
        with _deleted(d):
            assert d.win.line_for(CaptionId("a")) == LineRef("s", 1)
            expected = ("440", "440") if record else ("voice", "voice")
            assert d.replay() == expected
            d.clips.set_clipping(False)
            assert d.replay() == expected


def _deliver(pending):
    """Deliver one queued loader through the real speaker to a silent device."""
    output = []
    done = Event()

    class Device:
        def start(self, clip):
            output.append((clip.pcm, clip.rate))
            return True

        def playing(self):
            return False

        def stop(self):
            pass

    worker = SpeakerThread(SimpleNamespace(found=lambda: ()), output=Device)
    try:
        worker.play_clip(pending.pop(0), lambda *_: None, lambda _: done.set())
        assert done.wait(5), "speaker did not complete the queued request"
        return output
    finally:
        worker.close()


@pytest.mark.parametrize("invalidate", ["off", "switch", "delete", "session"])
def test_late_audio(qapp, request, invalidate):
    store = request.getfixturevalue("clip_store") if invalidate == "delete" else None
    with _clipping(qapp, store=store) as d:
        d.speaker.holding = True
        d.click("window")
        frequency(_deliver(d.pending), {440})
        d.click("window")
        # The observer holds one independent reference to measure what the queue
        # owns before delivery and after the completion barrier.
        payload = d.clips._clipping[A].captions["a"].audio
        assert payload and len(d.pending) == 1
        if invalidate == "switch":
            d.click("other", reset=False)
        elif invalidate == "delete":
            # No intervening Listen or Stop to cancel this request for us.
            _toggle_save(d)
            assert d.clips.store.recordings()
            _toggle_save(d)
            with _erased(d):
                pass
        elif invalidate == "session":
            d.clips.end_session()
        else:
            d.clips.set_clipping(False)
        d.clips.drain()
        before = sys.getrefcount(payload)
        output = _deliver(d.pending)
        retained = before - sys.getrefcount(payload)
        assert (retained, len(output)) == (0, 0), (
            "expired FLAC references and output blocks"
        )
        if invalidate == "switch":
            frequency(_deliver(d.pending), {880})


def test_play_identity(qapp):
    with _clipping(qapp) as d:
        d.click("window")
        d.click("other", reset=False)
        assert len(d.speaker.clips) == 2 and not d.speaker.said
        frequency(d.speaker.clips[0], {440})
        frequency(d.speaker.clips[1], {880})
        stops = d.speaker.stops
        d.click("other", reset=False)
        assert (
            d.speaker.stops == stops + 1
            and len(d.speaker.clips) == 2
            and not d.speaker.said
        )


def _read_selection(panel):
    from polyglotic_desktop.core.listening.caption_model import Words
    from polyglotic_desktop.core.listening.display import RowKind
    from polyglotic_desktop.core.listening.read_aloud import Stretch as Text
    from polyglotic_desktop.ui_next.views.sentences import SideAloud

    kind = RowKind.ORIGINAL
    side = SideAloud(kind, "en", (Text("Read", 0),), ((1, Words(kind, 0, 0, 4)),))
    reading = panel.canvas.say_it
    reading.toggle(panel.window(), side)
    assert reading.reading is not None
    return reading


@contextmanager
def _output_probe(*, paced=False, clock=perf_counter, shell=False):
    """Keep the app worker. Gate delivery at the voice, device and callback ports."""
    device, completions, delayed = [], [], []
    port = []
    synthesized = []
    events = []

    def snapshot(event, *ending):
        if worker.selection is not None:
            reader, owner = worker.selection
            current = reader.reading
            active = current is not None and current[0] is owner
            heard = (*completions, *ending)
            events.append((event, active, heard, tuple(len(pcm) for pcm, _ in device)))

    finish = Event()
    finish.set()
    entered, release = Event(), Event()
    release.set()

    class Voices:
        def found(self):
            entered.set()
            assert release.wait(15)
            return (Worker.voice,)

        def synthesize(self, text, *args):
            synthesized.append(text)
            return Clip(bytes(3200), 16000)

    until = clock()

    class Device:
        def start(self, clip):
            nonlocal until
            device.append((clip.pcm, clip.rate))
            until = clock() + clip.seconds
            snapshot("output")
            return True

        def playing(self):
            return clock() < until if paced else not finish.is_set()

        def stop(self):
            # A cancelled block's old deadline must not advance the restart.
            nonlocal until
            until = clock()

    class Worker(SpeakerThread):
        voice = Voice("v", "Demo", "en")
        delay = False
        selection = None

        def say(self, text, voice, rate, sounding, ended):
            port.append(("say", text, voice.language))
            super().say(text, voice, rate, sounding, ended)

        def stop(self):
            port.append(("stop",))
            super().stop()

        def observe(self, ended):
            def completed(heard):
                # Qt can handle ended before this thread returns from emitting it.
                snapshot("ended", heard)
                if self.delay:
                    delayed.append(lambda: ended(heard))
                else:
                    ended(heard)
                completions.append(heard)

            return completed

        def play_clip(self, load, sounding, ended, fallback=None):
            super().play_clip(load, sounding, self.observe(ended), fallback)

        def read(self, chunks, voice, rate, sounding, ended, spoken):
            snapshot("read")
            super().read(chunks, voice, rate, sounding, self.observe(ended), spoken)

    worker = Worker(Voices(), output=Device, clock=clock)
    try:

        def block():
            entered.clear()
            release.clear()
            worker.look_for_voices()
            wait(entered.is_set)

        worker.look_for_voices()
        wait(lambda: worker.listed)
        yield SimpleNamespace(
            worker=worker,
            device=device,
            until=lambda: until,
            port=port,
            synthesized=synthesized,
            ends=completions,
            block=block,
            release=release,
            finish=finish,
            delayed=delayed,
            snapshot=snapshot,
            events=events,
        )
    finally:
        release.set()
        finish.set()
        worker.close()
        worker.selection = None
        # The shell has already quit. Pumping Qt then delivers queued connection
        # changes to destroyed widgets and writes a spurious crash report.
        if not shell:
            QTest.qWait(30)


def test_new_listen_displaces_unclaimed_output(qapp):
    """A word is sounding on the same port before the first caption Listen."""
    with _output_probe() as out:
        words = WordSpeech(out.worker)
        windows = CaptionWindows(MemorySettingsStore(), areas=lambda: [AREA])
        windows.line_speaker = LineSpeaker(
            out.worker, lambda _: out.worker.voice, pc_voice_noticed=True
        )
        pointer = QCursor.pos()
        try:
            windows.set_labels({SOURCE: SourceLabel("Demo", "#669ce0")}, "You")
            windows.set_captioned([(KEY, SOURCE)])
            shown = windows.windows[KEY]
            windows.apply(_caption_update("a", "One line"))
            wait(lambda: shown.canvas.placed)
            _, _, rect = shown.canvas.placed[-1]
            centre = rect.center().toPoint() + shown.canvas.pos()
            QTest.mouseMove(shown, centre - QPoint(1, 0))
            QTest.mouseMove(shown, centre)
            button = shown.line_listen_button
            wait(button.isVisible)
            assert button.isEnabled() and button.accessibleName() == "Read aloud"

            out.finish.clear()
            words.toggle("Word", "en")
            wait(lambda: len(out.device) == 1)
            assert words.speaking is not None
            QTest.mouseClick(button, Qt.MouseButton.LeftButton)
            # The worker also interrupts on say. Audio alone cannot prove that
            # the Listen action stopped the previous output before queuing.
            assert out.port == [
                ("say", "Word", "en"),
                ("stop",),
                ("say", "One line", "en"),
            ]
            wait(lambda: words.speaking is None and len(out.device) == 2)
            assert out.synthesized == ["Word", "One line"]
            assert out.device == [(bytes(3200), 16000)] * 2
            assert button.isVisible() and button.accessibleName() == "Stop"
            QTest.mouseClick(button, Qt.MouseButton.LeftButton)
            assert out.port[3:] == [("stop",)]
            assert button.accessibleName() == "Read aloud"
        finally:
            _close_windows(windows)
            QCursor.setPos(pointer)


def _queued_selection(panel, probe, qapp, outgoing=None):
    """Replace the queued request, then hold its successor at the output."""
    reader = panel.canvas.say_it
    probe.worker.selection = reader, panel.window()
    assert _read_selection(panel) is reader
    assert not probe.device and tuple(probe.ends) == (True,)
    panel.source_chips[B].click()
    qapp.processEvents()
    probe.snapshot("filter")
    assert panel.model.source == B and not probe.device
    probe.finish.clear()
    probe.release.set()
    wait(lambda: any(e[0] == "output" for e in probe.events) or len(probe.ends) >= 3)
    qapp.processEvents()
    if outgoing is not None:
        player, idle = outgoing
        assert player.play.text() == idle
    probe.snapshot("held")
    assert tuple(probe.device) == ((bytes(3200), 16000),), tuple(probe.events)
    probe.finish.set()
    wait(lambda: reader.reading is None and len(probe.ends) >= 3)
    probe.snapshot("finished")
    events = tuple(probe.events)
    ends, delivered = tuple(probe.ends), tuple(probe.device)
    assert ends == (True, False, True), events
    assert delivered == ((bytes(3200), 16000),)
    assert events == (
        ("read", True, (True,), ()),
        ("filter", True, (True,), ()),
        ("ended", True, (True, False), ()),
        ("output", True, (True, False), (3200,)),
        ("held", True, (True, False), (3200,)),
        ("ended", True, (True, False, True), (3200,)),
        ("finished", False, (True, False, True), (3200,)),
    )


@contextmanager
def _history_playback(worker: SpeakerThread) -> Iterator[SessionPlayback]:
    """A standalone History player has no SessionPage to stop it on close."""
    with _closing_widget(
        SessionPlayback(_tone_session(0, 800), worker, lambda *_: None)
    ) as history:
        try:
            yield history
        finally:
            history.stop()


@pytest.mark.parametrize(
    "action",
    [
        "filter",
        "replace",
        "history",
        "read_aloud",
        "handoff",
        "selection",
        "session_selection",
    ],
)
def test_queued_listen(qapp, action):
    with _output_probe() as probe:
        worker, device, completions = probe.worker, probe.device, probe.ends
        with (
            _clipping(qapp, worker) as d,
            ExitStack() as widgets,
        ):
            panel = d.panel
            panel.source_chips[A].click()

            def listen(cid):
                panel.canvas.show_caption(CaptionId(cid))
                QTest.keyClick(panel.canvas, Qt.Key.Key_L)
                qapp.processEvents()

            listen("a")
            wait(lambda: len(completions) == 1)
            frequency(device, {440})
            device.clear()
            probe.block()
            if action not in ("history", "read_aloud", "session_selection"):
                listen("a")
            if action in ("history", "handoff", "session_selection"):
                history = widgets.enter_context(_history_playback(worker))
                idle = history.play.text()
                history.play.click()
                if action == "session_selection":
                    assert history.play.text() != idle
                    _queued_selection(panel, probe, qapp, (history, idle))
                    return
            elif action == "read_aloud":
                assert d.lines.listen("Read aloud", "en")
            elif action == "selection":
                _queued_selection(panel, probe, qapp)
                return
            assert not device and len(completions) == 1
            panel.source_chips[B].click()
            qapp.processEvents()
            assert panel.model.source == B
            if action == "replace":
                listen("b")
            probe.release.set()
            if action == "read_aloud":
                wait(lambda: not d.lines.playing("Read aloud", "en"))
                assert device == [(bytes(3200), 16000)]
                return
            wait(lambda: len(completions) >= 2)
            if action in ("history", "handoff"):
                if action == "handoff":
                    wait(lambda: len(completions) == 3)
                    assert completions == [True, False, True]
                frequency(device, {440})
                return
            if action == "filter":
                assert len(device) == 0, "excluded A reached the device"
                listen("b")
            wait(lambda: len(completions) == 3)
            assert completions == [True, False, True]
            frequency(device, {880})


def _reopen(d, qapp):
    d.panel.close_button.click()
    qapp.processEvents()
    assert open_panel(d.w, d.tx) is d.panel
    qapp.processEvents()


@pytest.mark.parametrize(
    "old,new,action",
    [
        ("panel", "line", "held"),
        ("panel", "line", "natural"),
        ("history", "line", "held"),
        ("panel", "history", "held"),
        ("panel", "history", "filter"),
        ("panel", "selection", "close"),
        ("history", "panel", "held"),
        ("selection", "panel", "held"),
        ("selection", "history", "held"),
        ("history", "selection", "held"),
        ("line", "panel", "held"),
        ("line", "history", "filter"),
        ("line", "selection", "filter"),
        ("line", "other", "discard"),
        ("line", None, "close"),
        ("line", None, "discard"),
        ("line", None, "replace"),
    ],
)
def test_transfer(qapp, old, new, action):
    """Let the superseded completion reach Qt while its successor is sounding."""
    with (
        _output_probe() as out,
        _clipping(qapp, out.worker) as d,
    ):
        worker, panel = out.worker, d.panel
        d.tx.use_live_recordings(
            d.db, lambda *_: _tone_session(0, 1200), worker, lambda *_: None
        )
        d.tx.recording_started(A, "s")
        _reopen(d, qapp)
        panel.source_chips[A].click()

        def visible():
            return [p for p in panel.findChildren(SessionPlayback) if p.isVisible()]

        wait(lambda: len(visible()) == 1)
        player = visible()[0]
        with _history_playback(worker) as history:
            actions = {
                "panel": player.play.click,
                "history": history.play.click,
                "selection": lambda: _read_selection(panel),
                "line": lambda: d.click("panel", reset=False),
                "other": lambda: d.click("other", reset=False),
            }
            # Capture the complete replacement on its own, including every block.
            actions[new or "line"]()
            wait(lambda: out.ends == [True])
            qapp.processEvents()
            expected = out.device.copy()
            if new == "panel":
                QTest.keyClick(player.timeline, Qt.Key.Key_Home)
                assert player.timeline.value() == 0
            if new == "selection":
                assert expected == [(bytes(3200), 16000)]
            else:
                frequency(expected, {880} if new == "other" else {440})
                ms = {"panel": 1200, "history": 800}.get(new, 1000)
                assert sum(len(pcm) * 500 / rate for pcm, rate in expected) == ms
            out.ends.clear()
            out.device.clear()
            worker.delay = new is not None
            if new is None:
                out.block()
            elif action != "natural":
                out.finish.clear()
            actions[old]()
            if new is not None:
                if action == "natural":
                    wait(lambda: out.ends == [True])
                    out.finish.clear()
                else:
                    wait(lambda: bool(out.device))
                    assert len(out.device) == 1 and not out.ends
                out.device.clear()
                actions[new]()
                wait(lambda: bool(out.delayed and out.device))
                assert out.ends == [action == "natural"]
                worker.delay = False
            if action == "filter":
                panel.source_chips[B].click()
                assert panel.model.source == B
            elif action == "close":
                panel.close_button.click()
                assert not panel.isVisible()
            elif action == "discard":
                d.tx.side_panels.close()
                assert not d.tx.side_panels.shown
            elif action == "replace":
                d.tx.line_speaker = LineSpeaker(worker, lambda _: worker.voice)
                _reopen(d, qapp)
            qapp.processEvents()
            if new is None:
                assert not out.device
                out.release.set()
                wait(lambda: bool(out.ends))
                assert not out.device, "dismissed panel sounded"
                assert out.ends == [False]
                return
            callback = Thread(target=out.delayed.pop())
            callback.start()
            callback.join()
            qapp.processEvents()
            out.finish.set()
            wait(lambda: len(out.ends) == 2)
            assert out.ends[-1], "old completion stopped the replacement"
            assert out.device == expected


@pytest.mark.parametrize("late", [False, True])
def test_reader_rebind_keeps_current_speech(qapp, late):
    with (
        _output_probe() as out,
        _clipping(qapp, out.worker, late=late) as d,
    ):
        panel = d.panel
        reader = d.tx.say_it
        if late:
            assert panel.canvas.say_it is None
            reader = d.tx.say_it = SelectionReading(out.worker)
            _reopen(d, qapp)
        assert reader.receivers("2changed()") == 1
        stale = []
        for change in ("same", "speaker", "reader", "speaker", "reader"):
            previous = reader
            if change == "speaker":
                d.tx.line_speaker = LineSpeaker(out.worker, lambda _: out.worker.voice)
            if change == "reader":
                stale.append(reader)
                reader = d.tx.say_it = SelectionReading(out.worker)
            _reopen(d, qapp)
            assert panel.canvas.say_it is reader
            assert previous.receivers("2changed()") == int(previous is reader)
            assert reader.receivers("2changed()") == 1
        d.tx.line_speaker = d.lines
        _reopen(d, qapp)
        # Bind late or replace directly, with no speaker change to mask a miss.
        if late:
            d.tx.say_it = None
            _reopen(d, qapp)
            assert panel.canvas.say_it is None
            assert reader.receivers("2changed()") == 0
        stale.append(reader)
        reader = d.tx.say_it = SelectionReading(out.worker)
        _reopen(d, qapp)
        assert panel.canvas.line_speaker is d.lines
        assert panel.canvas.say_it is reader
        assert reader.receivers("2changed()") == 1
        assert all(old.receivers("2changed()") == 0 for old in stale)
        panel.source_chips[A].click()
        d.click("panel", reset=False)
        wait(lambda: out.ends == [True])
        frequency(out.device, {440})
        out.device.clear()
        out.block()
        d.click("panel", reset=False)
        _queued_selection(panel, out, qapp)
        assert reader.receivers("2changed()") == 1
        d.tx.side_panels.close()
        assert reader.receivers("2changed()") == 0


def snapshot(src, offsets):
    hz = 440 if src == A else 880
    pieces = []
    for start, end in (
        [(0, 3000), (4000, 6000)] if src == A else [(0, 1600), (4000, 6000)]
    ):
        samples = tone(hz, (end - start) / 1000, 8000)

        def read(offset, n, samples=samples, start=start):
            offsets.append((src, start + offset / 8))
            return samples[offset : offset + n]

        pieces.append(Stretch(f"{src}-{start}", start, 8000, len(samples), read))
    return RecordedSession(tuple(pieces), 8000, has_history_timing=True)


@contextmanager
def timeline(*, partial=False, equal=False, live=None, worker=None):
    db = history_archive()
    speaker = worker or _Output()
    refs, offsets = {}, []
    if live is None:
        first, second = snapshot(A, offsets), snapshot(B, offsets)

    def read(sid, src):
        if live is not None:
            return live.recorded_session(sid, live_source=src)
        return {("s", A): first, ("b", B): second}[(sid, src)]

    a = [("a", 0, 3000, "Alpha"), ("c", 4000, 5000, "Charlie")]
    b = [
        ("b", 800, 2700 if partial is True else 1600, "Bravo"),
        ("d", 4000 if equal else 5100, 5900, "Delta"),
    ]
    if partial == "missing":
        b.insert(1, ("x", 2100, 2700, "Extra"))
    if live is not None:
        # Next becomes available only after B's second chunk is indexed.
        b[-1] = ("d", 2700, 2900, "Delta")
    if worker is not None:
        a = [("a", 0, 4700, "Alpha")]
    add(db, refs, A, "s", a)
    add(db, refs, B, "b", b)
    w = CaptionWindows(None, areas=lambda: [AREA])
    w.set_labels(_LABELS, "You")
    tx = Transcripts(w, None)
    try:
        w.line_for = refs.get
        tx.use_live_recordings(db, read, speaker, lambda *_: None)
        tx.recording_started(A, "s")
        tx.recording_started(B, "b")
        w.set_captioned(_BOTH)
        w.join()
        for src, rows in ((A, a), (B, b)):
            for cid, _, _, text in rows:
                publish(w, tx, src, cid, text)
        panel = open_panel(w, tx)
        assert set(panel.source_chips) == {None, A, B}
        assert panel.model.source is None

        def visible():
            return [p for p in panel.findChildren(SessionPlayback) if p.isVisible()]

        def ready():
            wait(lambda: len(visible()) == 1)
            p = visible()[0]
            if live is None:
                assert p.timeline.maximum() == 6000
            if worker is None:
                p._clock = lambda: speaker.clock.now
            return p

        def active():
            panel.canvas.repaint()
            return [
                str(line.caption_id)
                for line, _ in panel.canvas.placed
                if panel.canvas.focused_line == line.key
            ]

        def move(p, ms, *, drag=None):
            s = p.timeline

            def point(x):
                return QPoint(round(s.width() * x / s.maximum()), s.height() // 2)

            if drag is None:
                QTest.mouseClick(s, Qt.MouseButton.LeftButton, pos=point(ms))
            else:
                QTest.mousePress(s, Qt.MouseButton.LeftButton, pos=point(drag))
                QTest.mouseMove(s, point(ms))
                QTest.mouseRelease(s, Qt.MouseButton.LeftButton, pos=point(ms))
            assert abs(ms - s.value()) <= 250, (ms, s.value(), s.width())

        yield SimpleNamespace(
            panel=panel,
            ready=ready,
            move=move,
            active=active,
            visible=visible,
            speaker=speaker,
            offsets=offsets,
            db=db,
        )
    finally:
        QTest.qWait(30)
        _close_windows(w, tx)
        db.close()


@pytest.mark.parametrize("grow", [False, True])
@pytest.mark.parametrize("restart", ["seek", "resume"])
def test_follow_audio_actually_delivered(qapp, tmp_path, grow, restart):
    """Seek and resume must refresh the mix as the open Opus files gain pages."""
    audio = SessionAudio(tmp_path / "audio", recover_on_open=False)
    clips = ClipRecorder(_playback_store(), session_audio=audio, clock=lambda: 10.0)
    with closing(clips):
        for src, sid, hz, seconds in ((A, "s", 440, 3.1), (B, "b", 880, 2.9)):
            clips.start(src, "Demo", session_id=sid, session_origin=10.0)
            clips.frame(src, 10.0, tone(hz, seconds))
        clips.drain()
        with timeline(partial=True, live=audio) as d:
            p = d.ready()
            initial = p.timeline.maximum()
            assert 2700 < initial < 3200

            def heard(cid, tones):
                frequency(d.speaker.clips[-1][-1:], tones)
                assert d.active() == [cid]
                canvas = d.panel.canvas
                assert list(canvas.said_now) == [canvas.focused_line]
                (word,) = canvas.said_now[canvas.focused_line]
                assert (word.start, word.end) == (0, 5)

            d.move(p, 1000)
            p.play.click()
            heard("b", {440, 880})
            assert not d.panel.next.isEnabled()
            if grow:
                clips.frame(A, 13.1, tone(440, 1.7))
            clips.frame(B, 12.9, tone(880, 0.4))
            clips.drain()
            wait(d.panel.next.isEnabled)
            if grow:
                assert p.timeline.maximum() > initial
            else:
                assert p.timeline.maximum() == initial
            for _ in range(12):
                if p.timeline.value() >= 2150:
                    break
                d.speaker.pull()
            assert 2150 <= p.timeline.value() < 2500
            assert len(d.speaker.clips) == 1
            heard("a", {440})
            if restart == "seek":
                d.move(p, 1850)
            else:
                p.play.click()
                heard("a", {440})
                p.play.click()
            assert len(d.speaker.clips) == 2
            heard("b", {440, 880})


@pytest.mark.parametrize("view", [None, A], ids=["All", "A"])
@pytest.mark.parametrize("action", ["through", "static", "pause", "seek"])
def test_available_at_end(qapp, tmp_path, view, action):
    """Follow an open Opus recording past its first readable page boundary."""
    audio = SessionAudio(tmp_path / "audio", recover_on_open=False)
    clips = ClipRecorder(_playback_store(), session_audio=audio, clock=lambda: 10.0)
    # Both source views play through in real time. For the other actions
    # acknowledge each device block on the shared speaker/playhead clock.
    now = 10.0
    clock = perf_counter if action == "through" else lambda: now
    with closing(clips), _output_probe(paced=True, clock=clock) as out:
        clips.start(A, "Demo", session_id="s", session_origin=10.0)
        clips.frame(A, 10.0, tone(440, 3.1))
        clips.drain()
        with timeline(partial=True, live=audio, worker=out.worker) as d:
            if view:
                d.panel.source_chips[view].click()
            player = d.ready()
            if action != "through":
                player._clock = clock

            def play_until(condition, limit=4000, *, cap=float("inf")):
                def advance():
                    nonlocal now
                    if condition():
                        return True
                    if action != "through":
                        now = max(now, min(out.until(), cap))
                    return False

                wait(advance, limit)

            slider = player.timeline
            assert slider.maximum() == 2974
            play_text = player.play.text()

            def heard():
                frequency(out.device[-1:], {440})
                assert d.active() == ["a"]
                canvas = d.panel.canvas
                assert list(canvas.said_now) == [canvas.focused_line]
                (word,) = canvas.said_now[canvas.focused_line]
                assert (word.start, word.end) == (0, 5)

            player.play.click()
            play_until(lambda: slider.value() >= 360)
            heard()
            if action != "static":
                clips.frame(A, 13.1, tone(440, 2.3))
                if view is None:
                    clips.start(
                        B,
                        "Other",
                        session_id="b",
                        session_origin=10.0,
                    )
                    clips.frame(B, 10.0, tone(880, 3.2))
                clips.drain()
                wait(lambda: slider.maximum() == 4974)
            # Pause inside the 1.4–1.6s block. At its end a leaked playhead
            # timer would have no more positions to report, even if still live.
            interrupt = action in ("pause", "seek")
            play_until(
                lambda: slider.value() >= 1450, cap=11.45 if interrupt else float("inf")
            )
            heard()
            start = 0
            if interrupt:
                assert 1450 <= slider.value() < 1500
                player.play.click()
                wait(lambda: out.ends == [False])
                paused = slider.value()
                now += 0.060
                QTest.qWait(60)
                assert slider.value() == paused
                heard()
                if action == "seek":
                    d.move(player, 3450)
                start = slider.value()
                out.device.clear()
                out.ends.clear()
                player.play.click()
            if action != "static":
                play_until(lambda: slider.value() >= 3650 or bool(out.ends), 8000)
                assert not out.ends, "stopped at the old boundary"
                heard()
                delivered = sum(len(b) * 500 / r for b, r in out.device)
                assert 0 <= start + delivered - slider.value() <= 230
            play_until(lambda: out.ends and player.play.text() == play_text, 6000)
            QTest.qWait(450)
            assert out.ends == [True]
            assert slider.value() == slider.maximum()
            assert not d.active() and not d.panel.canvas.said_now
            # Independent frame count, including the fractional last millisecond.
            session = audio.recorded_session("s", live_source=A)
            (part,) = session.stretches
            samples = round(part.frame_count * VAD_SAMPLE_RATE / part.sample_rate)
            assert all(r == VAD_SAMPLE_RATE for _, r in out.device)
            pcm = b"".join(b for b, _ in out.device)
            assert len(pcm) == 2 * (samples - start * VAD_SAMPLE_RATE // 1000)
            if action in ("through", "static"):
                frequency(out.device, {440})
                offset = 0
                for block, rate in out.device:
                    count = len(block) // 2
                    stride = part.sample_rate // rate
                    decoded = part.read(offset * stride, count * stride)[::stride]
                    assert block == np.rint(decoded * 32768).astype("<i2").tobytes()
                    offset += count


@pytest.mark.parametrize("partial,ms", [(False, 2000), (True, 2370)])
def test_overlap(qapp, partial, ms):
    with timeline(partial=partial) as d:
        p = d.ready()
        d.move(p, ms)
        p.play.click()
        frequency(d.speaker.clips[-1], {440})

        assert d.active() == ["a"]
        canvas = d.panel.canvas
        assert list(canvas.said_now) == [canvas.focused_line]
        assert canvas.said_now[canvas.focused_line][0].start == 0


def test_sources(qapp):
    with timeline() as d:
        p = d.ready()
        assert p.timeline.gap_ranges == ((3000, 4000),)
        d.move(p, 1150)
        pos = p.timeline.value()
        p.play.click()
        frequency(d.speaker.clips[-1], {440, 880})
        assert {src for src, _ in d.offsets} == {A, B}
        assert all(abs(at - pos) <= 1 for src, at in d.offsets)
        d.move(p, 3500)
        assert not d.active() and not d.panel.canvas.said_now
        assert not any(d.speaker.clips[-1][0][0])
        d.move(p, 5500, drag=3500)
        assert d.active() == ["d"]
        frequency(d.speaker.clips[-1], {440, 880})
        d.panel.previous.click()
        assert p.timeline.value() == 4000 and d.active() == ["c"]
        d.panel.next.click()
        assert p.timeline.value() == 5100 and d.active() == ["d"]

        for src, hz, first, next_, before, after, gap in [
            (A, 440, "a", "c", 0, 4000, 3000),
            (B, 880, "b", "d", 800, 5100, 1600),
        ]:
            stops = d.speaker.stops
            d.panel.source_chips[src].click()
            assert (
                d.speaker.stops > stops
                and not d.visible()
                and not d.panel.canvas.said_now
            )
            p = d.ready()
            assert p.timeline.gap_ranges == ((gap, 4000),)
            d.offsets.clear()
            d.move(p, 1120)
            assert d.active() == [first] and d.panel.canvas.said_now
            p.play.click()
            frequency(d.speaker.clips[-1], {hz})
            # While playing, History skips B's >2 s hole. Also check paused position.
            if src == B:
                p.play.click()
            d.move(p, 3500)
            assert not d.active() and not d.panel.canvas.said_now
            d.move(p, after + 400, drag=3500)
            assert d.active() == [next_]
            if src == B:
                p.play.click()
            frequency(d.speaker.clips[-1], {hz})
            d.panel.previous.click()
            assert p.timeline.value() == before and d.active() == [first]
            frequency(d.speaker.clips[-1], {hz})
            d.panel.next.click()
            assert p.timeline.value() == after and d.active() == [next_]
            frequency(d.speaker.clips[-1], {hz})
            assert all(s == src for s, _ in d.offsets) and d.offsets[-1][1] == after


def test_missing_source(qapp):
    with timeline(partial="missing") as d:
        p = d.ready()
        d.move(p, 2400)
        p.play.click()
        frequency(d.speaker.clips[-1], {440})

        assert d.active() == ["a"]
        canvas = d.panel.canvas
        assert list(canvas.said_now) == [canvas.focused_line]
        assert canvas.said_now[canvas.focused_line][0].start == 0


def test_step_unrecorded(qapp):
    with timeline(partial="missing") as d:
        p = d.ready()
        d.move(p, 1150)
        p.play.click()
        d.panel.next.click()
        assert p.timeline.value() == 4000 and d.active() == ["c"]
        frequency(d.speaker.clips[-1], {440, 880})
        d.panel.previous.click()
        assert p.timeline.value() == 800 and d.active() == ["b"]
        frequency(d.speaker.clips[-1], {440, 880})


def _steps(p, back, forward):
    for button, expected in (
        (forward, 4000),
        (back, 800),
        (back, 0),
        (forward, 800),
        (forward, 4000),
    ):
        assert button.isEnabled()
        button.click()
        assert p.timeline.value() == expected


@pytest.mark.parametrize("history", [False, True])
def test_same_start(qapp, history):
    with timeline(equal=True) as d:
        if not history:
            p = d.ready()
            d.move(p, 1150)
            assert {line.caption_id for line in d.panel.model.lines} == {
                "a",
                "b",
                "c",
                "d",
            }
            _steps(p, d.panel.previous, d.panel.next)
            return
        rows = [
            ("a", 0, 3000, "Alpha"),
            ("b", 800, 1600, "Bravo"),
            ("c", 4000, 5000, "Charlie"),
            ("d", 4000, 5900, "Delta"),
        ]
        header = add(d.db, {}, A, "history", rows)
        p = SessionPlayback(_tone_session(0, 6000), d.speaker, lambda *_: None)
        with _closing_widget(SessionPage(d.db, header, playback=p)) as page:
            page.resize(1100, 700)
            page.show()
            qapp.processEvents()
            d.move(p, 1150)
            _steps(p, p.previous_caption, p.next_caption)


def test_start_override(tmp_path):
    (tmp_path / "tunables.toml").write_text(
        "[session_playback]\nseek_step=700\nseek_page=3200\n", encoding="utf8"
    )
    script = """import sys, json
from pathlib import Path
import polyglotic_desktop.main
from polyglotic_desktop.tunable_config import load
load(Path(sys.argv[1]), None, {})
from PySide6.QtCore import QEvent, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication
from polyglotic_desktop.ui_next.session_playback import SessionPlayback
from polyglotic_desktop.app.transcript_player import RecordedSession, Stretch
app = QApplication([])
audio = RecordedSession((Stretch("demo",0,8000,48000,lambda *_:None),), 8000)
p = SessionPlayback(audio, None, lambda *_:None)
positions=[]
try:
    for key in [Qt.Key.Key_Right,Qt.Key.Key_PageUp]:
        QTest.keyClick(p.timeline,key)
        positions.append(p.timeline.value())
    print(json.dumps(positions))
finally:
    p.close()
    p.deleteLater()
    app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
assert not app.topLevelWidgets()
"""
    assert json.loads(
        subprocess.check_output(
            [sys.executable, "-c", script, str(tmp_path)], text=True
        )
    ) == [700, 3900]


# Keep a private History file for the app's identity check and the restart.
recording_seed = shell_fixtures.recording_seed
recording_work = shell_fixtures.recording_work
shell_templates = shell_fixtures.shell_templates
shell_environment = shell_fixtures.shell_environment
consent_template = shell_fixtures.consent_template
empty_clip_store = shell_fixtures.empty_clip_store
empty_learning_store = shell_fixtures.empty_learning_store


def test_caption_play_reads_earlier_line_while_recording(
    recording_work, shell_environment
):
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "tests.ui_next.test_recording_playback_everywhere",
            str(recording_work),
        ],
        env=dict(os.environ, **shell_environment, QT_QPA_PLATFORM="offscreen"),
        check=False,
        capture_output=True,
        text=True,
        timeout=90,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def _play_before_stop(state, server, out):
    source = str(WHOLE_SYSTEM)
    interface = state["interface"]
    history = interface.history
    capture = history.recording
    wait(lambda: any(h.get("purpose", "listen") == "listen" for h in server.hellos))
    wait(lambda: capture.mode(source) is ClipMode.SESSION)
    window = interface.windows.windows[source]
    assert window.record_button.isChecked() and not capture.clipping
    window.resize(720, 600)
    session = capture.session_of(source)
    frames_per_ms = VAD_SAMPLE_RATE // 1000
    start = capture.clock()
    # Each 600 ms utterance has 200 ms margins. A separate 660 Hz burst
    # identifies the audio supplied while Earlier is playing.
    samples = np.concatenate(
        [
            tone(220, 0.4),
            tone(440, 1),
            tone(220, 0.2),
            tone(880, 1),
            tone(660, 0.2),
            tone(220, 1.4),
        ]
    )

    def feed(begin, end):
        chunk = samples[frames_per_ms * begin : frames_per_ms * end]
        capture.frame(source, start + begin / 1000, chunk)
        capture.drain()
        assert capture.session_of(source) == session
        assert window.record_button.isChecked()

    feed(0, 2500)
    (path,) = (capture.session_audio.root / session).glob("*.opus")
    sidecar = path.with_suffix(".json")
    origin = history.clock_origin.monotonic_s
    first = origin + json.loads(sidecar.read_bytes())["start_ms"] / 1000
    info = sf.info(path)
    assert 1.8 < info.frames / info.samplerate < 2.4

    listening = state["connection"].listening
    for key, offset in (("Earlier", 0.6), ("Latest", 1.8)):
        # As in the shell recording journey, supply the send times bypassed by
        # synthetic capture. The reply goes through the real client and History.
        at, end = first + offset, first + offset + 0.6
        listening._remember_sent(key, "finished", at, end, end, None)
        server.send_to_all(
            {
                "type": "caption_update",
                "caption_id": key,
                "source_id": source,
                "kind": "finished",
                "language": "en",
                "languages_heard": ["en"],
                "clauses": [{"original": key}],
                "processing_ms": 5,
            }
        )
        wait(lambda key=key: history.line_for(key) is not None)
        assert history.line_for(key).session_id == session
    assert history.recorder.flush()  # SQLite only. The Opus writer stays open.
    wait(lambda: any(ln.caption_id == "Latest" for ln, _, _ in window.placed()))

    def play(text):
        def visible():
            return [(ln, r) for ln, _, r in window.placed() if ln.caption_id == text]

        def hover():
            found = visible()
            if not found:
                return False
            line, rect = found[0]
            QTest.mouseMove(window, rect.center().toPoint() + window.canvas.pos())
            return window.hovered_line == line.key

        wait(hover)
        line, _ = visible()[0]
        assert window.hovered_line == line.key
        button = window.line_listen_button
        assert button.isVisible() and button.isEnabled()
        out.device.clear()
        out.synthesized.clear()
        out.ends.clear()
        QTest.mouseClick(button, Qt.MouseButton.LeftButton)
        wait(lambda: bool(out.device))
        assert json.loads(sidecar.read_bytes())["end_ms"] is None

    def recorded(offset_ms, pitch):
        wait(lambda: bool(out.ends) or bool(out.synthesized))
        assert not out.synthesized, "caption used voice despite a flushed recording"
        assert out.ends == [True]
        frequency(out.device, {pitch})
        # Decode the requested second independently of the player's range,
        # seek and resampling code. Opus is lossy, so compare to disk PCM.
        rate = info.samplerate
        stride = rate // VAD_SAMPLE_RATE
        chunks = [
            sf.read(path, start=ms * rate // 1000, frames=rate // 5, dtype="float32")[0]
            for ms in range(offset_ms, offset_ms + 1000, 200)
        ]
        expected = np.rint(np.concatenate(chunks)[::stride] * 32768).astype("<i2")
        assert len(expected) == VAD_SAMPLE_RATE
        assert all(r == VAD_SAMPLE_RATE for _, r in out.device)
        assert b"".join(block for block, _ in out.device) == expected.tobytes()

    out.finish.clear()
    play("Earlier")
    feed(2500, 2800)  # Writer advances while the device holds the first block.
    assert not out.ends
    out.finish.set()
    recorded(400, 440)
    assert 1.8 < sf.info(path).frames / info.samplerate < 2.4
    play("Latest")
    wait(lambda: not window.line_speaker.playing("Latest", "en"))
    assert out.synthesized == ["Latest"] and out.device == [(bytes(3200), 16000)]
    feed(2800, 3200)
    rate = info.samplerate
    assert sf.info(path).frames > 2.8 * rate
    burst, _ = sf.read(path, start=rate * 26 // 10, frames=rate // 5, dtype="float32")
    spectrum = abs(np.fft.rfft(burst)) / len(burst)
    assert np.argmax(spectrum) == 660 // 5 and spectrum.max() > 0.08
    play("Latest")
    recorded(1600, 880)
    feed(3200, 4200)
    assert sf.info(path).frames > 3.6 * info.samplerate
    assert json.loads(sidecar.read_bytes())["end_ms"] is None


def test_own_speech_listens_from_open_recording(recording_work, shell_environment):
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "tests.ui_next.test_recording_playback_everywhere",
            str(recording_work),
            "own_speech_live",
        ],
        env=dict(os.environ, **shell_environment, QT_QPA_PLATFORM="offscreen"),
        check=False,
        capture_output=True,
        text=True,
        timeout=90,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_saved_own_speech_keeps_only_its_clip(
    recording_work,
    shell_environment,
    consent_template,
    empty_clip_store,
    empty_learning_store,
):
    from tests.shell.recorder import CONSENT_TEMPLATE_ENV

    # The second process needs the saved sentence and its owned FLAC clip.
    data = recording_work / "data"
    (data / "learning.sqlite").write_bytes(empty_learning_store)
    (data / "audio-clips.sqlite").write_bytes(empty_clip_store)
    for mode in ("own_speech_save_record", "own_speech_save_reopen"):
        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "tests.ui_next.test_recording_playback_everywhere",
                str(recording_work),
                mode,
            ],
            env={
                **os.environ,
                **shell_environment,
                CONSENT_TEMPLATE_ENV: str(consent_template),
                "QT_QPA_PLATFORM": "offscreen",
            },
            check=False,
            capture_output=True,
            text=True,
            timeout=90,
        )
        assert result.returncode == 0, f"{mode}: {result.stdout}{result.stderr}"


def _recording_starts(folder: Path, origin: float) -> dict[str, tuple[Path, float]]:
    starts = {}
    for sidecar in sorted(folder.glob("*.json")):
        timing = json.loads(sidecar.read_bytes())
        starts[timing["source"]] = sidecar, origin + timing["start_ms"] / 1000
    return starts


def _play_own_speech_while_recording(state, server, out):
    pc_source = str(WHOLE_SYSTEM)
    mic_source = str(MIC)
    interface = state["interface"]
    history = interface.history
    capture = history.recording
    wait(lambda: any(h.get("purpose", "listen") == "listen" for h in server.hellos))
    wait(lambda: capture.mode(pc_source) is ClipMode.SESSION)
    window = interface.windows.windows[pc_source]
    assert window.record_button.isChecked() and not capture.clipping
    window.resize(720, 600)

    # Drive the real Show my speech here button on the caption window.
    if not window.mic_button.isChecked():
        QTest.mouseClick(window.mic_button, Qt.MouseButton.LeftButton)
    wait(lambda: window.choices.show_mic)
    wait(lambda: capture.mode(mic_source) is ClipMode.SESSION)
    session = capture.session_of(pc_source)
    assert session is not None
    assert capture.session_of(mic_source) == session

    frames_per_ms = VAD_SAMPLE_RATE // 1000
    start = capture.clock()
    # Overlapping PC (440 Hz) and MIC (740 Hz early, 980 Hz late) audio on the same timeline.
    pc_samples = np.concatenate([tone(220, 0.4), tone(440, 1.0), tone(220, 2.2)])
    mic_samples = np.concatenate(
        [
            tone(310, 0.4),
            tone(740, 1.0),
            tone(310, 0.2),
            tone(980, 1.0),
            tone(310, 1.0),
        ]
    )

    def feed(begin, end):
        capture.frame(
            pc_source,
            start + begin / 1000,
            pc_samples[frames_per_ms * begin : frames_per_ms * end],
        )
        capture.frame(
            mic_source,
            start + begin / 1000,
            mic_samples[frames_per_ms * begin : frames_per_ms * end],
        )
        capture.drain()
        assert capture.session_of(pc_source) == session
        assert capture.session_of(mic_source) == session
        assert window.record_button.isChecked()

    feed(0, 2500)
    by_source = _recording_starts(
        capture.session_audio.root / session, history.clock_origin.monotonic_s
    )
    assert pc_source in by_source and mic_source in by_source
    pc_sidecar, pc_first = by_source[pc_source]
    mic_sidecar, mic_first = by_source[mic_source]
    pc_path = pc_sidecar.with_suffix(".opus")
    mic_path = mic_sidecar.with_suffix(".opus")

    listening = state["connection"].listening
    # Overlapping PC and MicEarly captions at the exact same window [0.6s, 1.2s],
    # plus MicLate at [1.8s, 2.4s] whose trailing audio is not flushed yet.
    for key, src, base, offset in (
        ("MicEarly", mic_source, mic_first, 0.6),
        ("PcOverlap", pc_source, pc_first, 0.6),
        ("MicLate", mic_source, mic_first, 1.8),
    ):
        at, end = base + offset, base + offset + 0.6
        listening._remember_sent(key, "finished", at, end, end, None)
        server.send_to_all(
            {
                "type": "caption_update",
                "caption_id": key,
                "source_id": src,
                "kind": "finished",
                "language": "en",
                "languages_heard": ["en"],
                "clauses": [{"original": key}],
                "processing_ms": 5,
            }
        )
        wait(lambda key=key: history.line_for(key) is not None)
        assert history.line_for(key).session_id == session
    assert history.recorder.flush()
    wait(lambda: any(ln.caption_id == "MicLate" for ln, _, _ in window.placed()))

    def play_caption(text):
        def visible():
            return [(ln, r) for ln, _, r in window.placed() if ln.caption_id == text]

        def hover():
            found = visible()
            if not found:
                return False
            line, rect = found[0]
            QTest.mouseMove(window, rect.center().toPoint() + window.canvas.pos())
            return window.hovered_line == line.key

        wait(hover)
        line, _ = visible()[0]
        assert window.hovered_line == line.key
        button = window.line_listen_button
        assert button.isVisible() and button.isEnabled()
        out.device.clear()
        out.synthesized.clear()
        out.ends.clear()
        QTest.mouseClick(button, Qt.MouseButton.LeftButton)
        wait(lambda: bool(out.device))
        assert json.loads(mic_sidecar.read_bytes())["end_ms"] is None
        assert json.loads(pc_sidecar.read_bytes())["end_ms"] is None

    def expect_pitch(path, offset_ms, pitch):
        wait(lambda: bool(out.ends) or bool(out.synthesized))
        assert not out.synthesized, (
            f"used voice despite flushed recording for {pitch} Hz"
        )
        assert out.ends == [True]
        frequency(out.device, {pitch})
        info = sf.info(path)
        rate = info.samplerate
        stride = rate // VAD_SAMPLE_RATE
        chunks = [
            sf.read(path, start=ms * rate // 1000, frames=rate // 5, dtype="float32")[0]
            for ms in range(offset_ms, offset_ms + 1000, 200)
        ]
        expected = np.rint(np.concatenate(chunks)[::stride] * 32768).astype("<i2")
        assert len(expected) == VAD_SAMPLE_RATE
        assert b"".join(block for block, _ in out.device) == expected.tobytes()

    # MicEarly plays ONLY the 740 Hz mic span (never overlapping 440 Hz PC audio).
    play_caption("MicEarly")
    expect_pitch(mic_path, 400, 740)

    # PcOverlap at the exact same timestamp plays ONLY the 440 Hz PC span.
    play_caption("PcOverlap")
    expect_pitch(pc_path, 400, 440)

    # Unflushed MicLate falls back to voice, then plays actual 980 Hz mic audio after flush.
    play_caption("MicLate")
    wait(lambda: not window.line_speaker.playing("MicLate", "en"))
    assert out.synthesized == ["MicLate"]
    feed(2500, 3400)
    play_caption("MicLate")
    expect_pitch(mic_path, 1600, 980)

    # Docked side panel also exposes both PC and MIC recording tracks.
    interface.transcripts.side_panels.toggle(pc_source)
    host = interface.transcripts.side_panels._host(window)
    panel = interface.transcripts.side_panels.shown[host]
    panel.select_tab("transcript")
    wait(lambda: panel.recording.player is not None)
    assert MIC in panel.recording.coverage and WHOLE_SYSTEM in panel.recording.coverage


def _save_own_speech_record(state, server, out):
    pc_source = str(WHOLE_SYSTEM)
    mic_source = str(MIC)
    interface = state["interface"]
    history = interface.history
    capture = history.recording
    wait(lambda: any(h.get("purpose", "listen") == "listen" for h in server.hellos))
    wait(lambda: capture.mode(pc_source) is ClipMode.SESSION)
    window = interface.windows.windows[pc_source]
    window.resize(720, 600)
    if not window.mic_button.isChecked():
        QTest.mouseClick(window.mic_button, Qt.MouseButton.LeftButton)
    wait(lambda: capture.mode(mic_source) is ClipMode.SESSION)
    session = capture.session_of(pc_source)
    assert capture.session_of(mic_source) == session

    start = capture.clock()
    # Overlapping PC (440 Hz) and MIC (740 Hz) over the same 2.8 s span.
    capture.frame(pc_source, start, tone(440, 2.8))
    capture.frame(mic_source, start, tone(740, 2.8))
    capture.drain()
    by_source = _recording_starts(
        capture.session_audio.root / session, history.clock_origin.monotonic_s
    )
    listening = state["connection"].listening
    for key, src, text in (
        ("SaveMic", mic_source, "My spoken sentence"),
        ("SavePc", pc_source, "Computer spoken sentence"),
    ):
        _, base = by_source[src]
        at, end = base + 0.6, base + 1.4
        listening._remember_sent(key, "finished", at, end, end, None)
        server.send_to_all(
            {
                "type": "caption_update",
                "caption_id": key,
                "source_id": src,
                "kind": "finished",
                "language": "en",
                "languages_heard": ["en"],
                "clauses": [{"original": text}],
                "processing_ms": 5,
            }
        )
        wait(lambda key=key: history.line_for(key) is not None)
        assert history.line_for(key).session_id == session
    assert history.recorder.flush()

    def visible():
        return [(ln, r) for ln, _, r in window.placed() if ln.caption_id == "SaveMic"]

    wait(visible)
    line, rect = visible()[0]
    QTest.mouseMove(window, rect.center().toPoint() + window.canvas.pos())
    assert window.hovered_line == line.key
    QTest.mouseClick(window.line_save_button, Qt.MouseButton.LeftButton)
    wait(lambda: window.save_strip is not None)
    assert window.save_strip is not None
    QTest.mouseClick(window.save_strip.save_button, Qt.MouseButton.LeftButton)
    wait(lambda: window._saved_line(line.key))
    capture.drain()


def _save_own_speech_reopen(state, server, out):
    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import QMenu, QMessageBox

    interface = state["interface"]
    archive = interface.history_archive
    page = interface.history_page
    hub = interface.hub
    clips = interface.history.recording
    state["desktop"].show_window()
    hub.window.go_to("history")
    page.refresh()

    sessions = archive.list_sessions()
    assert len(sessions) == 1, f"Expected 1 unified session, got {sessions}"
    header = sessions[0]
    assert not header.title.startswith("You "), f"Unexpected You title: {header.title}"
    assert page.open_session(header.id)
    session_page = page.session
    assert session_page is not None and session_page.playback is not None

    # SessionPlaybackBar plays both PC (440 Hz) and You (740 Hz) audio seamlessly.
    out.device.clear()
    out.ends.clear()
    session_page.playback.play.click()
    wait(lambda: bool(out.device))
    session_page.playback.stop()
    wait(lambda: bool(out.ends))
    frequency(out.device, {440, 740})

    # Playing the You line in SessionPage plays ONLY the bounded 740 Hz MIC span.
    mic_index = next(i for i, row in enumerate(session_page._nav.lines) if row.by_you)
    mic_line = session_page.transcript._line_at(mic_index)
    out.device.clear()
    out.synthesized.clear()
    out.ends.clear()
    assert session_page.transcript.listen_line(mic_line)
    wait(lambda: bool(out.ends) or bool(out.synthesized))
    assert not out.synthesized
    assert out.ends == [True]
    frequency(out.device, {740})

    # Delete session audio via the visible overflow menu.
    def confirm():
        box = QApplication.activeModalWidget()
        assert isinstance(box, QMessageBox)
        next(
            b
            for b in box.buttons()
            if box.buttonRole(b) == QMessageBox.ButtonRole.DestructiveRole
        ).click()

    def choose():
        menu = QApplication.activePopupWidget()
        assert isinstance(menu, QMenu)
        menu.close()
        action = next(a for a in menu.actions() if "Delete audio" in a.text())
        QTimer.singleShot(0, confirm)
        action.trigger()

    QTimer.singleShot(0, choose)
    session_page.more_button.click()
    wait(lambda: session_page.playback is None)
    clips.drain()
    assert not (clips.session_audio.root / header.id).exists()

    # Replay from Saved (Words -> Saved sentences): bounded 740 Hz MIC clip plays, no PC leak.
    hub.window.go_to("words")
    words = hub.words
    assert words is not None
    words.refresh()
    QApplication.processEvents()
    rows = words.sentences._row_list
    assert len(rows) == 1
    row = rows[0]
    assert row.has_clip
    out.device.clear()
    out.synthesized.clear()
    out.ends.clear()
    row.play.click()
    wait(lambda: bool(out.ends) or bool(out.synthesized))
    assert not out.synthesized, (
        "Saved mic sentence fell back to TTS after session audio delete"
    )
    assert out.ends == [True]
    frequency(out.device, {740})

    # Deleting a saved sentence removes its owned clip.
    sentence_id = str(row.sentence.id)
    vocab = next(
        each.vocabulary
        for each in interface.transcripts.learner.every
        if each.vocabulary.sentence(row.sentence.id) is not None
    )
    vocab.unsave_sentence(row.sentence.id)
    clips.drain()
    assert not clips.has(sentence_id)


def _recording_journey(work, mode="play_before_stop"):
    from tests.shell import recorder

    seed, install = recorder.seed_data_folder, recorder._install_main_wrappers
    failures = []
    server = recorder.FakeServer()
    reopen = mode == "own_speech_save_reopen"

    def profile(path, *, settings, **kwargs):
        if reopen:
            return
        settings.update(
            source_chosen=True,
            whole_system=True,
            history_enabled=True,
            audio_clipping=False,
            kept_session_notice_shown=True,
            audio_clip_notice_seen=True,
        )
        seed(path, settings=settings, **kwargs)

    def speaker(log):
        nonlocal output
        output = stack.enter_context(_output_probe(shell=True))
        return output.worker

    handlers = {
        "play_before_stop": _play_before_stop,
        "own_speech_live": _play_own_speech_while_recording,
        "own_speech_save_record": _save_own_speech_record,
        "own_speech_save_reopen": _save_own_speech_reopen,
    }

    def wrap(main, log, state, *, on_exec, **kwargs):
        def exercise(app):
            try:
                handlers[mode](state, server, output)
            except Exception as error:
                logging.getLogger(__name__).exception(
                    "Caption playback failed in the Qt callback"
                )
                failures.append(error)
            finally:
                on_exec(app)

        install(main, log, state, on_exec=exercise, **kwargs)

    output = None
    with ExitStack() as stack, pytest.MonkeyPatch.context() as patch:
        recorder.recording_outputs(patch, persist_settings=False)
        if reopen:
            recorder.memory_capture(patch)
        patch.setattr(recorder, "seed_data_folder", profile)
        patch.setattr(recorder, "FakeServer", lambda: server)
        patch.setattr(recorder, "_FakeSpeaker", speaker)
        patch.setattr(recorder, "_install_main_wrappers", wrap)
        # Both launches need the same Learning row to replay the saved mic clip.
        receipt = recorder.run_scenario(
            "normal_tray_quit",
            work,
            record_quit=False,
            persistent_stores=reopen or mode == "own_speech_save_record",
        )
        if failures:
            raise failures[0]
        assert output and receipt["exit_code"] == 0 and not receipt["running_note_left"]
    assert not (work / "data" / "crashed.json").exists()


if __name__ == "__main__":
    _recording_journey(
        Path(sys.argv[1]), sys.argv[2] if len(sys.argv) > 2 else "play_before_stop"
    )
