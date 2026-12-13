"""2967: Every sentence plays its own recording when kept, else current voice."""

from __future__ import annotations

import json
import math
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import numpy as np
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication
from tests.ui.fakes import MemorySettingsStore, chinese_tools

from polyglotic_desktop.adapters.sqlite_history import SqliteHistory
from polyglotic_desktop.app.transcript_player import RecordedSession, Stretch
from polyglotic_desktop.core.history import KeepFor, Retention
from polyglotic_desktop.core.learning.sentences import SentencePart
from polyglotic_desktop.core.listening.captions import (
    CaptionKind,
    CaptionUpdate,
    Clause,
    Language,
)
from polyglotic_desktop.core.listening.sources import SourceId, SourceLabel
from polyglotic_desktop.core.listening.timing import VAD_SAMPLE_RATE, CaptionId
from polyglotic_desktop.main.sentence_playback import wire_sentence_playback
from polyglotic_desktop.platform.clip_recorder import ClipRecorder
from polyglotic_desktop.platform.clip_store import ClipStore
from polyglotic_desktop.platform.session_audio import SessionAudio
from polyglotic_desktop.platform.speaking import Clip, SpeakerThread
from polyglotic_desktop.ports.clips import ClipMode
from polyglotic_desktop.ports.history import LineRef, SessionHeader, SessionLine
from polyglotic_desktop.ports.speaker import Ended, LocalPlayback, Sounding, Voice
from polyglotic_desktop.ui_next.caption_windows import CaptionWindows
from polyglotic_desktop.ui_next.line_actions import LineSpeaker
from polyglotic_desktop.ui_next.saved_sentences import SavedSentences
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

SOURCE = SourceId("app:demo")
OTHER_SOURCE = SourceId("app:other")
KEY = "demo"
OTHER_KEY = "other"
AREA = Rect(0, 0, 1920, 1040)
EN = Language("en")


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
    qapp: QApplication, tmp_path: Path
) -> None:
    now = datetime(2026, 12, 12, 10, 0, tzinfo=UTC)
    archive = SqliteHistory(
        tmp_path / "history.db", rules=Retention(KeepFor.FOREVER), now=now
    )
    session_audio = SessionAudio(tmp_path / "audio", recover_on_open=False)
    clips = ClipRecorder(ClipStore(tmp_path / "clips"), session_audio=session_audio)
    header = SessionHeader(
        "sess-1",
        now.isoformat(),
        now.isoformat(),
        str(SOURCE),
        "Demo",
        "en",
        "Demo",
        "",
        True,
    )
    words_json = json.dumps(
        [
            {"original": [0, 5], "start_ms": 200, "end_ms": 600},
            {"original": [6, 11], "start_ms": 600, "end_ms": 1000},
        ]
    )
    archive.add_lines(
        header,
        [
            SessionLine(
                "sess-1",
                1,
                now.isoformat(),
                "Hello world",
                "",
                spoken_language="en",
                start_ms=200,
                end_ms=1000,
                words_json=words_json,
                source_id=str(SOURCE),
            ),
            SessionLine(
                "sess-1",
                2,
                now.isoformat(),
                "Outside range",
                "",
                spoken_language="en",
                start_ms=5000,
                end_ms=5800,
                source_id=str(SOURCE),
            ),
        ],
    )
    writer = session_audio.open("sess-1", str(SOURCE), "Demo", 0)
    writer.write(_tone(2.0))
    writer.close()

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

    windows = CaptionWindows(MemorySettingsStore(), areas=lambda: [AREA])
    windows.line_speaker = line_speaker
    refs: dict[object, LineRef] = {
        CaptionId("cap-recorded"): LineRef("sess-1", 1),
        CaptionId("cap-unrecorded"): LineRef("sess-1", 2),
    }
    windows.line_for = lambda cid: refs.get(cid)
    windows.set_labels({SOURCE: SourceLabel("Demo", "#669ce0")}, "You")
    windows.set_captioned([(KEY, SOURCE)])
    shown = windows.windows[KEY]
    try:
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
        windows.close()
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
    windows.set_captioned([(KEY, SOURCE), (OTHER_KEY, OTHER_SOURCE)])
    windows.join()
    joined = windows.joined_window
    assert joined is not None
    col = windows.windows[KEY]
    try:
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
        windows.close()


# -- 3. Side panel Saved card Play button + karaoke + live Transcript tab -----------


def test_side_panel_saved_card_has_play_and_plays_sentence_span_with_karaoke(
    qapp: QApplication, tmp_path: Path
) -> None:
    now = datetime(2026, 12, 12, 10, 0, tzinfo=UTC)
    archive = SqliteHistory(
        tmp_path / "history.db", rules=Retention(KeepFor.FOREVER), now=now
    )
    session_audio = SessionAudio(tmp_path / "audio", recover_on_open=False)
    clips = ClipRecorder(ClipStore(tmp_path / "clips"), session_audio=session_audio)
    header = SessionHeader(
        "sess-panel",
        now.isoformat(),
        now.isoformat(),
        str(SOURCE),
        "Demo",
        "en",
        "Demo",
        "",
        True,
    )
    words_json = json.dumps(
        [
            {"original": [0, 5], "start_ms": 300, "end_ms": 700},
            {"original": [6, 11], "start_ms": 700, "end_ms": 1100},
        ]
    )
    archive.add_lines(
        header,
        [
            SessionLine(
                "sess-panel",
                1,
                now.isoformat(),
                "Hello world",
                "",
                spoken_language="en",
                start_ms=300,
                end_ms=1100,
                words_json=words_json,
                source_id=str(SOURCE),
            ),
            SessionLine(
                "sess-panel",
                2,
                now.isoformat(),
                "No audio here",
                "",
                spoken_language="en",
                start_ms=None,
                end_ms=None,
                source_id=str(SOURCE),
            ),
        ],
    )
    writer = session_audio.open("sess-panel", str(SOURCE), "Demo", 0)
    writer.write(_tone(2.0))
    writer.close()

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
        session_audio=session_audio,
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
    windows.set_captioned([(KEY, SOURCE)])
    try:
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
        panel._saved_karaoke._karaoke._clock = lambda: speaker.clock.now

        assert len(panel.saved_cards) == 2
        by_text = {c.original_label.text(): c for c in panel.saved_cards}
        rec_card = by_text["Hello world"]
        tts_card = by_text["No audio here"]

        assert rec_card.play_button is not None
        assert rec_card.play_button.toolTip() == "Play the recording (L)"
        assert tts_card.play_button is not None
        assert tts_card.play_button.toolTip() == "Read aloud (L)"

        # Click Play on the recorded SavedCard -> plays sentence span + 2941 karaoke!
        speaker.clock.now = 10.0
        rec_card.play_button.click()
        qapp.processEvents()
        assert speaker.clips and _rms(speaker.clips[-1]) > 0.05
        assert speaker.said == []
        assert rec_card.play_button.accessibleName() == "Stop"

        # Advance clock into word 1 ("Hello": 300..700 ms in clip starting at 0 ms)
        speaker.clock.now = 10.45
        panel._saved_karaoke._karaoke.advance()
        assert rec_card.spoken_span == (0, 5)

        # Advance clock into word 2 ("world": 700..1100 ms)
        speaker.clock.now = 10.85
        panel._saved_karaoke._karaoke.advance()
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
        transcripts.side_panels.close()
        windows.close()
        clips.close()
        archive.close()


# -- 4. Live recording flush transition (unflushed -> voice, flushed -> recording) ---


def test_live_unflushed_line_uses_voice_then_switches_to_recording_once_flushed(
    tmp_path: Path,
) -> None:
    now = datetime(2026, 12, 12, 10, 0, tzinfo=UTC)
    archive = SqliteHistory(
        tmp_path / "history.db", rules=Retention(KeepFor.FOREVER), now=now
    )
    session_audio = SessionAudio(tmp_path / "audio", recover_on_open=False)
    clips = ClipRecorder(ClipStore(tmp_path / "clips"), session_audio=session_audio)
    header = SessionHeader(
        "sess-live",
        now.isoformat(),
        now.isoformat(),
        str(SOURCE),
        "Demo",
        "en",
        "Demo",
        "",
        True,
    )
    archive.add_lines(
        header,
        [
            SessionLine(
                "sess-live",
                1,
                now.isoformat(),
                "Live flushed check",
                "",
                spoken_language="en",
                start_ms=100,
                end_ms=1200,
                source_id=str(SOURCE),
            )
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
            ClipMode.SESSION,
            session_id="sess-live",
            session_origin=t0,
        )
        clips.drain()
        assert line_speaker.playback_source(target) is PlaybackSource.VOICE
        assert line_speaker.listen_target(target)
        assert speaker.said == [("Live flushed check", "en")]
        assert speaker.clips == []
        line_speaker.stop()

        # Write 2.5 s of real tone and drain so Opus pages flush to disk -> RECORDING.
        audio = _tone(2.5)
        step = VAD_SAMPLE_RATE // 4
        for offset in range(0, len(audio), step):
            clips.frame(
                str(SOURCE),
                t0 + offset / VAD_SAMPLE_RATE,
                audio[offset : offset + step],
            )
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
    qapp: QApplication, tmp_path: Path
) -> None:
    now = datetime(2026, 12, 12, 10, 0, tzinfo=UTC)
    archive = SqliteHistory(
        tmp_path / "hist.db", rules=Retention(KeepFor.FOREVER), now=now
    )
    header = SessionHeader(
        "s-hist",
        now.isoformat(),
        now.isoformat(),
        str(SOURCE),
        "Demo",
        "en",
        "Demo",
        "",
        True,
    )
    archive.add_lines(
        header,
        [
            SessionLine(
                "s-hist",
                1,
                now.isoformat(),
                "Recorded history line",
                "",
                spoken_language="en",
                start_ms=0,
                end_ms=600,
                source_id=str(SOURCE),
            ),
            SessionLine(
                "s-hist",
                2,
                now.isoformat(),
                "Gap history line",
                "",
                spoken_language="en",
                start_ms=2000,
                end_ms=2600,
                source_id=str(SOURCE),
            ),
        ],
    )
    speaker = _FakeSpeaker()
    line_speaker = LineSpeaker(speaker, lambda _lang: speaker.voice)
    rec = _tone_session(0.0, 1_000)
    playback = SessionPlayback(rec, speaker, lambda *_: None)
    page = SessionPage(
        archive,
        header,
        playback=playback,
        look=CaptionLook(),
        line_speaker=line_speaker,
    )

    vocab = chinese_tools().vocabulary
    s_rec = vocab.save_sentence(
        (SentencePart("Demo", "Saved recorded"),), "Saved recorded", ""
    )
    s_tts = vocab.save_sentence(
        (SentencePart("Demo", "Saved voice only"),), "Saved voice only", ""
    )
    sentences = SavedSentences(lambda: vocab, language="en")
    sentences.use_clips(lambda sid: sid == s_rec.id, line_speaker)
    sentences.refresh()
    try:
        # History: line 1 is covered by recording -> "Play the recording"; line 2 is in gap -> "Read aloud".
        line1 = page.transcript._line_at(0)
        line2 = page.transcript._line_at(1)
        m1 = page.transcript.line_menu(line1)
        m2 = page.transcript.line_menu(line2)
        assert any(a.text() == "Play the recording" for a in m1.actions())
        assert any(a.text() == "Read aloud" for a in m2.actions())

        # Words Saved sentences: tooltips distinguish recording vs voice.
        rows_by_id = {r.sentence_id: r for r in sentences._row_list}
        assert rows_by_id[s_rec.id].play.toolTip() == "Play the recording (L)"
        assert rows_by_id[s_tts.id].play.toolTip() == "Read aloud (L)"
    finally:
        page.close()
        sentences.close()
        archive.close()
