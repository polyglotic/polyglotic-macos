"""Unit tests for karaoke colour/timing math, clip lead-in clamping, and slice
playback."""

from __future__ import annotations

import json
from threading import Event

import numpy as np
import pytest

from polyglotic_desktop.app.transcript_player import (
    RecordedSession,
    Stretch,
    current_word,
)
from polyglotic_desktop.core.listening.timing import VAD_SAMPLE_RATE
from polyglotic_desktop.platform.clip_recorder import ClipRecorder
from polyglotic_desktop.platform.clip_store import ClipStore
from polyglotic_desktop.ui_next.views.contrast import AA_TEXT, contrast
from polyglotic_desktop.ui_next.views.karaoke import (
    _blend_hex,
    _parse_hex,
    karaoke_fill,
    saved_sentence_timings,
)


def _tone(hz: float, seconds: float, amp: float = 0.25) -> np.ndarray:
    n = round(seconds * VAD_SAMPLE_RATE)
    t = np.arange(n, dtype=np.float32) / VAD_SAMPLE_RATE
    return (amp * np.sin(2 * np.pi * hz * t)).astype(np.float32)


def test_karaoke_fill_respects_speaker_colour_and_theme_contrast() -> None:
    dark_bg, dark_text, dark_accent = "#11151d", "#e9ecf1", "#e9ecf1"
    light_bg, light_text, light_accent = "#ffffff", "#11151d", "#2b59c3"

    speaker_a = karaoke_fill("#669ce0", dark_bg, dark_text, dark_accent, dark=True)
    speaker_b = karaoke_fill("#d28557", dark_bg, dark_text, dark_accent, dark=True)
    assert speaker_a[:3] != speaker_b[:3]
    assert speaker_a[:3] == (0x66, 0x9C, 0xE0)
    assert speaker_b[:3] == (0xD2, 0x85, 0x57)

    for speaker in ("#669ce0", "#d28557", "#69a68a", "#ad85cc", "#7c9cff", None):
        for bg, text, accent, dark in (
            (dark_bg, dark_text, dark_accent, True),
            (light_bg, light_text, light_accent, False),
        ):
            r, g, b, alpha = karaoke_fill(speaker, bg, text, accent, dark=dark)
            assert 48 <= alpha <= 128
            blended = _blend_hex(_parse_hex(bg), (r, g, b), alpha / 255.0)  # type: ignore[arg-type]
            assert contrast(text, blended) >= AA_TEXT


def test_saved_sentence_timings_projects_words_clamped_partial_and_untimed() -> None:
    words_json = json.dumps(
        [
            {"original": [0, 5], "start_ms": 1000, "end_ms": 1400},
            {"original": [6, 11], "start_ms": 1500, "end_ms": 2000},
        ]
    )
    # Full 300ms margins on both sides -> 1000ms speech + 600ms = 1600ms clip.
    full = saved_sentence_timings(
        "hello world",
        words_json=words_json,
        start_ms=1000,
        end_ms=2000,
        clip_duration_ms=1600,
        margin_ms=300,
    )
    assert len(full.words) == 2
    assert current_word((full,), 350) is not None
    assert current_word((full,), 350).span == (0, 5)  # type: ignore[union-attr]
    assert current_word((full,), 900).span == (6, 11)  # type: ignore[union-attr]

    # Lead-in clamped at ring.first (100ms lead + 1000ms speech + 300ms tail = 1400ms).
    clamped = saved_sentence_timings(
        "hello world",
        words_json=words_json,
        start_ms=1000,
        end_ms=2000,
        clip_duration_ms=1400,
        margin_ms=300,
    )
    assert clamped.words[0].start_ms == 100
    assert clamped.words[1].start_ms == 600

    # Partial selection ("world" from "hello world").
    partial = saved_sentence_timings(
        "world",
        heard_original="hello world",
        words_json=words_json,
        start_ms=1000,
        end_ms=2000,
        clip_duration_ms=1600,
        margin_ms=300,
    )
    assert len(partial.words) == 1
    assert partial.words[0].span == (0, 5)

    # Untimed or edited -> empty words so current_word highlights whole sentence.
    untimed = saved_sentence_timings(
        "hello world",
        words_json="[]",
        start_ms=1000,
        end_ms=2000,
        clip_duration_ms=1200,
    )
    assert untimed.words == ()
    whole_hit = current_word((untimed,), 400)
    assert whole_hit is not None and whole_hit.span == (0, 11)

    edited = saved_sentence_timings(
        "hello brave world",
        heard_original="hello world",
        words_json=words_json,
        start_ms=1000,
        end_ms=2000,
        clip_duration_ms=1600,
        edited=True,
    )
    assert edited.words == ()


def test_clip_recorder_keeps_caption_whose_lead_in_starts_before_ring_first(
    tmp_path,
) -> None:
    store = ClipStore(tmp_path / "clips.sqlite")
    recorder = ClipRecorder(store, clock=lambda: 10.0)
    try:
        recorder.set_clipping(True)
        # Capture opens at t=10.0s with 1.5s of audible speech.
        recorder.frame("system", 10.0, _tone(440.0, 1.5))
        # CaptionTiming lead-in puts start at 9.8s (< ring.first 10.0s), end at 11.0s.
        recorder.mark("system", "cap-1", 9.8, 11.0)
        recorder.save_sentence("saved-1", [("system", "cap-1")])
        recorder.drain()

        assert recorder.has("saved-1")
        blocks = list(recorder.playback("saved-1"))
        assert blocks
        pcm = np.frombuffer(b"".join(b for b, _ in blocks), dtype="<i2")
        assert len(pcm) >= VAD_SAMPLE_RATE // 2
        rms = float(np.sqrt(np.mean((pcm.astype(np.float64) / 32768.0) ** 2)))
        assert rms > 0.05
    finally:
        recorder.close()


def test_recorded_session_playback_respects_end_ms_slice() -> None:
    """Saved sentence fallback slices session audio cleanly without trailing audio."""
    first = _tone(440.0, 2.0)
    second = _tone(880.0, 2.0)
    pcm = np.concatenate((first, second))
    stretch = Stretch(
        "system",
        0.0,
        VAD_SAMPLE_RATE,
        len(pcm),
        lambda offset, n: pcm[offset : offset + n],
    )
    recorded = RecordedSession((stretch,), VAD_SAMPLE_RATE, has_history_timing=True)
    blocks = list(recorded.playback(0, Event(), lambda _pos: None, end_ms=1200))
    heard = np.frombuffer(b"".join(b for b, _ in blocks), dtype="<i2")
    # 1.2s at 16 kHz = 19,200 samples (allow render-block rounding).
    assert 15_000 <= len(heard) <= 22_000
    freqs = np.fft.rfftfreq(len(heard), 1.0 / VAD_SAMPLE_RATE)
    peak_hz = float(freqs[np.argmax(np.abs(np.fft.rfft(heard)))])
    assert abs(peak_hz - 440.0) < 15.0


@pytest.mark.parametrize("end_ms", [999, 1000, 1001])
def test_saved_sentence_timings_clips_leading_edge_words(end_ms: int) -> None:
    words_json = json.dumps(
        [
            {"original": [0, 3], "start_ms": 500, "end_ms": end_ms},
            {"original": [4, 7], "start_ms": 1100, "end_ms": 1600},
        ]
    )
    timed = saved_sentence_timings(
        "red fox",
        words_json=words_json,
        start_ms=500,
        end_ms=1600,
        clip_duration_ms=600,
        clip_start_ms=1000,
    )
    expected = [(0, 3), (4, 7)] if end_ms > 1000 else [(4, 7)]
    assert [word.span for word in timed.words] == expected
    hit = current_word((timed,), 0)
    if end_ms > 1000:
        assert hit is not None and hit.span == (0, 3)
        assert (timed.words[0].start_ms, timed.words[0].end_ms) == (0, 1)
    else:
        assert hit is None
