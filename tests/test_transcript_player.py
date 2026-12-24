import math
import time
import tracemalloc
from contextlib import closing
from pathlib import Path
from threading import Event

import numpy as np
import pytest
import soundfile as sf
from tools.pytest_budgets_not_judged import budgets_not_judged

from polyglotic_desktop.app import transcript_player
from polyglotic_desktop.app.transcript_player import (
    CurrentWord,
    PlaybackSpan,
    RecordedSession,
    Stretch,
    TimedLine,
    TranscriptPlayer,
    WordSpan,
    current_word,
    played_position,
)
from polyglotic_desktop.core.listening.timing import VAD_SAMPLE_RATE
from polyglotic_desktop.platform.session_audio import SessionAudio

RATE = 8_000


def stretch(source: str, start_ms: int, pcm: np.ndarray, rate: int = RATE) -> Stretch:
    samples = pcm.astype(np.float32)
    return Stretch(
        source, start_ms, rate, len(samples), lambda at, n: samples[at : at + n]
    )


def all_pcm(player: TranscriptPlayer, block: int = 997) -> np.ndarray:
    chunks = []
    while len(chunk := player.read(block)):
        chunks.append(chunk)
    return np.concatenate(chunks) if chunks else np.empty(0, np.float32)


@pytest.mark.row(116)
def test_gaps_longer_than_the_setting_are_skipped_and_shorter_ones_kept() -> None:
    sound = np.ones(RATE, np.float32) * 0.25
    player = TranscriptPlayer(
        [
            stretch("pc", 0, sound),
            stretch("pc", 2_000, sound),
            stretch("pc", 6_000, sound),
        ],
        RATE,
    )

    pcm = all_pcm(player)
    assert len(pcm) == 4 * RATE
    assert np.all(pcm[RATE : 2 * RATE] == 0)
    assert np.all(pcm[3 * RATE :] != 0)


@pytest.mark.row(116)
@pytest.mark.parametrize("speed", [0.5, 0.75, 1.0, 1.25, 1.5, 2.0])
def test_each_speed_keeps_pitch(speed: float) -> None:
    seconds = 2
    at = np.arange(seconds * RATE) / RATE
    tone = (0.5 * np.sin(2 * math.pi * 440 * at)).astype(np.float32)
    player = TranscriptPlayer([stretch("pc", 0, tone)], RATE, speed=speed)

    pcm = all_pcm(player)
    crossings = np.count_nonzero((pcm[:-1] <= 0) & (pcm[1:] > 0))
    measured_hz = crossings / (len(pcm) / RATE)
    assert measured_hz == pytest.approx(440, rel=0.02)
    assert len(pcm) / RATE == pytest.approx(seconds / speed, rel=0.02)


def test_two_sources_overlapping_are_mixed_on_one_clock() -> None:
    half = np.ones(RATE, np.float32) * 0.6
    player = TranscriptPlayer([stretch("mic", 0, half), stretch("pc", 500, half)], RATE)

    pcm = all_pcm(player)
    assert np.allclose(pcm[: RATE // 2], 0.6)
    assert np.allclose(pcm[RATE // 2 : RATE], 1.0)
    assert np.allclose(pcm[RATE:], 0.6)
    assert len(pcm) == RATE + RATE // 2


@pytest.mark.row(116)
def test_the_clock_after_a_seek_into_a_gap_is_the_next_audio() -> None:
    sound = np.ones(RATE, np.float32) * 0.25
    player = TranscriptPlayer(
        [stretch("pc", 0, sound), stretch("pc", 5_000, sound)], RATE, speed=2.0
    )

    assert player.seek(2_000) == 5_000
    player.read(RATE // 4)
    assert player.position_ms == pytest.approx(5_500)


def test_one_output_block_maps_fast_words_across_a_skipped_gap() -> None:
    first = stretch("pc", 0, np.full(960, 0.25, np.float32))
    second = stretch("pc", 3500, np.full(3200, -0.25, np.float32))
    session = RecordedSession((first, second), RATE, has_history_timing=True)
    prepared: list[tuple[PlaybackSpan, ...]] = []
    with closing(
        session.playback(
            0, Event(), lambda _: None, speed=2.0, prepared=prepared.append
        )
    ) as player:
        chunk, rate = next(player)
        (spans,) = prepared
    assert rate == RATE
    assert sum(span.frames for span in spans) == len(chunk) // 2
    assert played_position(spans, 479) == pytest.approx(119.75)
    assert played_position(spans, 480) == 3500
    assert played_position(spans, 1600) is None

    line = TimedLine(
        (0, 12), 0, 120, (WordSpan((0, 3), 0, 35), WordSpan((4, 7), 40, 76))
    )
    first_word = played_position(spans, 80)
    next_word = played_position(spans, 216)
    assert first_word is not None and next_word is not None
    assert current_word((line,), int(first_word)) == CurrentWord(0, 0, (0, 3))
    assert current_word((line,), int(next_word)) == CurrentWord(0, 1, (4, 7))


def test_volume_scales_playback_pcm_live_without_restart() -> None:
    # The two sources saturate together before the gain is applied.
    source = np.repeat([0.75, 0.75, -0.25, -0.125], 1600)
    source[2399] = 1.375 / 32768  # Mixed 2.75 rounds differently if quantized first.
    source[2400:3200] = -0.75
    source[6300:] = 0
    session = RecordedSession(
        (stretch("pc", 0, source), stretch("mic", 0, source)), RATE
    )
    gain = transcript_player.PlaybackGain()
    progress: list[int] = []
    prepared: list[tuple[PlaybackSpan, ...]] = []
    stream = session.playback(
        0, Event(), progress.append, prepared=prepared.append, gain=gain
    )

    def block() -> np.ndarray:
        data, rate = next(stream)
        assert rate == RATE
        assert len(data) == 1600 * 2
        return np.frombuffer(data, dtype="<i2")

    assert np.all(block() == 32767)
    gain.set(0.5)
    half = block()
    assert half[0] == 32767
    assert np.all(np.diff(half[:40]) < 0)
    assert np.all(half[39:799] == 16384)
    assert half[799] == 1
    assert np.all(half[800:] == -16384)
    gain.set(0.0)
    assert np.all(block() == 0)
    gain.set(1.0)
    restored = block()
    assert restored[0] == 0
    assert np.all(np.diff(restored[:40]) < 0)
    assert np.all(restored[39:1500] == -8192)
    assert np.all(restored[1500:] == 0)
    assert list(stream) == []
    assert progress == [0, 200, 400, 600, 800]
    assert prepared == [(PlaybackSpan(1600, t, t + 200),) for t in range(0, 800, 200)]


def test_playback_volume_keeps_unscaled_recording() -> None:
    source = np.full(RATE, -0.25, np.float32)
    track = Stretch("pc", 0, RATE, RATE, lambda at, n: source[at : at + n])
    session = RecordedSession((track,), RATE)
    original = b"\x00\xe0" * 1600  # -8192 in signed little-endian PCM
    gain = transcript_player.PlaybackGain()
    gain.set(0.5)
    prepared: list[tuple[PlaybackSpan, ...]] = []
    progress: list[int] = []
    stream = session.playback(
        0,
        Event(),
        progress.append,
        speed=2.0,
        skip_ranges=((200, 400),),
        prepared=prepared.append,
        gain=gain,
    )
    assert next(stream) == (b"\x00\xf0" * 1600, RATE)
    gain.set(-0.5)
    assert list(stream) == [(bytes(3200), RATE)]
    assert progress == [0, 600, 1000]
    assert prepared == [
        (PlaybackSpan(800, 0, 200), PlaybackSpan(800, 400, 600)),
        (PlaybackSpan(800, 600, 800), PlaybackSpan(800, 800, 1000)),
    ]
    assert played_position(prepared[0], 800) == 400
    assert played_position(prepared[1], 1200) == 900
    assert np.all(source == -0.25)
    gain.set(1.5)
    for control in (None, gain):
        replay = session.playback(0, Event(), lambda _: None, gain=control)
        assert list(replay) == [(original, RATE)] * 5


def test_current_word_at_word_boundaries_gaps_and_untimed_lines() -> None:
    lines = (
        TimedLine(
            (0, 11), 100, 400, (WordSpan((0, 5), 100, 200), WordSpan((6, 11), 250, 400))
        ),
        TimedLine((12, 17), 500, 700),
    )

    assert current_word(lines, 99) is None
    assert current_word(lines, 100) == CurrentWord(0, 0, (0, 5))
    assert current_word(lines, 200) is None
    assert current_word(lines, 250) == CurrentWord(0, 1, (6, 11))
    assert current_word(lines, 400) is None
    assert current_word(lines, 550) == CurrentWord(1, None, (12, 17))
    assert current_word(lines, 700) is None


@pytest.mark.row(114)
def test_reading_an_opus_file_from_an_offset(tmp_path: Path) -> None:
    store = SessionAudio(tmp_path)
    samples = np.linspace(-0.8, 0.8, VAD_SAMPLE_RATE, dtype=np.float32)
    with closing(store.open("recorded", "system", "Fixture", 2_000)) as writer:
        writer.write(samples)
    decoded, rate = sf.read(writer.path, dtype="float32")

    audio = SessionAudio(tmp_path).recorded_session("recorded")
    assert audio is not None
    (recording,) = audio.stretches
    assert recording.start_ms == 2_000
    assert recording.sample_rate == rate
    assert recording.frame_count == len(decoded)
    block = recording.read(rate // 2, 80)
    assert block == pytest.approx(decoded[rate // 2 : rate // 2 + 80], abs=1e-6)


def _read_three_hour_session() -> float:
    reads: list[tuple[int, int]] = []

    def lazy(at: int, count: int) -> np.ndarray:
        reads.append((at, count))
        return np.sin(2 * math.pi * 440 * np.arange(at, at + count) / RATE).astype(
            np.float32
        )

    player = TranscriptPlayer(
        [Stretch("pc", 0, RATE, 3 * 60 * 60 * RATE, lazy)], RATE, speed=1.5
    )
    player.seek(2.5 * 60 * 60 * 1000)
    tracemalloc.start()
    started = time.perf_counter()
    pcm = player.read(RATE)
    elapsed = time.perf_counter() - started
    _, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()

    assert len(pcm) == RATE
    assert peak < 50 * 1024 * 1024
    assert reads and sum(count for _, count in reads) < 2 * RATE
    return elapsed


@pytest.mark.row(116)
def test_a_three_hour_session_stays_small() -> None:
    _read_three_hour_session()


@pytest.mark.row(116)
@pytest.mark.timing
def test_a_three_hour_session_starts_at_once_and_stays_small() -> None:
    elapsed = _read_three_hour_session()
    if not budgets_not_judged():
        assert elapsed < 0.2


def test_block_edges_are_seamless() -> None:
    at = np.arange(4 * RATE) / RATE
    tone = (0.5 * np.sin(2 * math.pi * 440 * at)).astype(np.float32)
    whole = TranscriptPlayer([stretch("pc", 0, tone)], RATE, speed=1.25)
    divided = TranscriptPlayer([stretch("pc", 0, tone)], RATE, speed=1.25)
    expected = whole.read(20_000)
    sizes = [173 + index * 11 for index in range(37)]
    actual = np.concatenate([divided.read(size) for size in sizes])
    assert actual == pytest.approx(expected[: len(actual)], abs=1e-7)
    assert np.max(np.abs(np.diff(actual))) <= 0.19


def test_changing_speed_mid_play_keeps_the_clock() -> None:
    sound = np.ones(4 * RATE, np.float32) * 0.25
    player = TranscriptPlayer([stretch("pc", 0, sound)], RATE)
    player.read(RATE // 2)
    assert player.position_ms == pytest.approx(500)
    player.speed = 2.0
    player.read(RATE // 2)
    assert player.position_ms == pytest.approx(1_500)
