"""Playback coverage for the current session reader and the old line player.

The marked row 114 cases use the current recording path. The other cases
preserve the historical bounded line player's behavior.
"""

import json
import math
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path

import numpy as np
import pytest
from tests.history_playback_fixture import (
    START_TOLERANCE_MS,
    HistoryPlayback,
    PcmReader,
)
from tools.pytest_budgets_not_judged import budgets_not_judged

from polyglotic_desktop.app.transcript_player import RecordedSession, Stretch, TimedLine
from polyglotic_desktop.platform.session_audio import SessionAudio

RATE = 16_000
# history_playback.gap_target_threshold_ms: milliseconds, 2_000..unbounded.
# Two seconds distinguishes an intentional recording gap from a normal pause.
GAP_TARGET_THRESHOLD_MS = 2_000


class Output:
    def __init__(self) -> None:
        self.rate: int | None = None
        self.blocks: list[np.ndarray] = []
        self.written = threading.Event()
        self.stopped = threading.Event()
        self.stop_count = 0

    def start(self, rate: int) -> None:
        self.rate = rate

    def write(self, block: np.ndarray) -> None:
        self.blocks.append(block.copy())
        self.written.set()

    def stop(self) -> None:
        self.stop_count += 1
        self.stopped.set()


class PacedOutput(Output):
    """Takes about one render block of wall time per write, like a device."""

    def write(self, block: np.ndarray) -> None:
        time.sleep(0.02)
        super().write(block)


def add_sidecar(folder: Path, name: str, start_ms: int, duration_ms: int) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{name}.opus"
    path.touch()
    (folder / f"{name}.json").write_text(
        json.dumps(
            {
                "source": "system",
                "label": name,
                "start_ms": start_ms,
                "end_ms": start_ms + duration_ms,
            }
        ),
        encoding="utf-8",
    )
    return path


def add_tone(store: SessionAudio, session: str, hz: int) -> Path:
    with closing(store.open(session, "system", "Fixture", 0)) as writer:
        writer.write(tone_reader(hz).pcm)
    return writer.path


class ArrayReader:
    sample_rate = RATE

    def __init__(self, pcm: np.ndarray) -> None:
        self.pcm = pcm
        self.frame_count = len(pcm)
        self.reads: list[tuple[int, int]] = []
        self.closed = False

    def read(self, offset: int, frames: int) -> np.ndarray:
        self.reads.append((offset, frames))
        return self.pcm[offset : offset + frames]

    def close(self) -> None:
        self.closed = True


def tone_reader(hz: int, seconds: int = 1) -> ArrayReader:
    at = np.arange(seconds * RATE) / RATE
    return ArrayReader((0.5 * np.sin(2 * math.pi * hz * at)).astype(np.float32))


def mapped_factory(readers: dict[str, PcmReader]) -> Callable[[Path], PcmReader]:
    return lambda path: readers[path.stem]


def heard(output: Output) -> np.ndarray:
    assert output.written.wait(2)
    assert output.stopped.wait(2)
    return np.concatenate(output.blocks)


def dominant_hz(pcm: np.ndarray) -> float:
    sample = pcm[: RATE // 5]
    spectrum = np.abs(np.fft.rfft(sample))
    return float(np.fft.rfftfreq(len(sample), 1 / RATE)[spectrum.argmax()])


@pytest.mark.row(114)
def test_playing_a_line_emits_its_own_stretch_and_never_the_neighbours(
    tmp_path: Path,
) -> None:
    recordings = tmp_path / "session-recordings"
    store = SessionAudio(recordings)
    neighbour = add_tone(store, "one", 440)
    add_tone(store, "two", 660)
    # A corrupt sidecar must not redirect playback to an otherwise valid file.
    (recordings / "two" / "redirect.json").write_text(
        json.dumps(
            {
                "file": f"../one/{neighbour.name}",
                "start_ms": 0,
                "end_ms": 1_000,
            }
        ),
        encoding="utf-8",
    )
    audio = SessionAudio(recordings).recorded_session("two")
    assert audio is not None
    assert audio.has_history_timing and len(audio.stretches) == 1
    line = TimedLine((0, 4), 0, 500)
    pcm = b"".join(
        block
        for block, _ in audio.playback(line.start_ms, threading.Event(), lambda _: None)
    )
    assert dominant_hz(np.frombuffer(pcm, dtype="<i2")) == pytest.approx(660, abs=5)


def test_a_line_in_the_second_stretch_starts_at_its_offset(tmp_path: Path) -> None:
    add_sidecar(tmp_path, "first", 0, 1_000)
    add_sidecar(tmp_path, "second", 2_000, 1_000)
    second = np.arange(RATE, dtype=np.float32) / RATE
    output = Output()
    playback = HistoryPlayback(
        tmp_path,
        [TimedLine((0, 4), 2_500, 2_800)],
        output,
        mapped_factory({"first": tone_reader(440), "second": ArrayReader(second)}),
    )
    assert playback.play(0)
    pcm = heard(output)
    assert float(pcm[0]) == pytest.approx(0.5, abs=START_TOLERANCE_MS / 1_000)
    assert len(pcm) == pytest.approx(0.3 * RATE, abs=START_TOLERANCE_MS * RATE / 1_000)


def test_play_reads_only_the_first_blocks_of_a_three_hour_session(
    tmp_path: Path,
) -> None:
    add_sidecar(tmp_path, "long", 0, 3 * 60 * 60 * 1_000)
    reader = ArrayReader(np.ones(RATE, np.float32))
    reader.frame_count = 3 * 60 * 60 * RATE
    reads: list[int] = []

    class MeasuredOutput(Output):
        def write(self, block: np.ndarray) -> None:
            if not reads:
                reads.append(len(reader.reads))
            super().write(block)

    output = MeasuredOutput()
    playback = HistoryPlayback(
        tmp_path, [TimedLine((0, 4), 0, 500)], output, lambda _: reader
    )
    assert playback.play(0)
    assert output.written.wait(2)
    assert reads[0] <= 2


@pytest.mark.timing
def test_first_output_within_200_ms_and_play_returns_within_30_ms(
    tmp_path: Path,
) -> None:
    add_sidecar(tmp_path, "tone", 0, 1_000)
    output = Output()
    playback = HistoryPlayback(
        tmp_path, [TimedLine((0, 4), 0, 500)], output, lambda _: tone_reader(440)
    )
    functional_only = budgets_not_judged()
    started = time.perf_counter()
    played = playback.play(0)
    returned = time.perf_counter()
    assert played
    assert output.written.wait(2 if functional_only else 0.2)
    if not functional_only:
        assert returned - started < 0.03


def test_a_gap_line_has_no_play_target(tmp_path: Path) -> None:
    add_sidecar(tmp_path, "first", 0, 1_000)
    add_sidecar(tmp_path, "second", 1_000 + GAP_TARGET_THRESHOLD_MS + 1, 1_000)
    output = Output()
    playback = HistoryPlayback(
        tmp_path,
        [TimedLine((0, 3), 2_000, 2_500)],
        output,
        mapped_factory({"first": tone_reader(440), "second": tone_reader(660)}),
    )
    assert playback.play(0) is None
    assert not output.written.wait(0.05)


def test_a_text_only_session_reports_no_audio_and_raises_nothing(
    tmp_path: Path,
) -> None:
    output = Output()
    playback = HistoryPlayback(
        tmp_path / "missing",
        [TimedLine((0, 3), 0, 500)],
        output,
        lambda _: tone_reader(440),
    )
    assert playback.has_audio is False
    assert playback.play(0) is None


def test_playback_closes_open_readers_when_a_later_reader_fails(tmp_path: Path) -> None:
    add_sidecar(tmp_path, "first", 0, 1_000)
    add_sidecar(tmp_path, "second", 0, 1_000)
    opened = tone_reader(440)
    output = Output()

    def factory(path: Path) -> PcmReader:
        if path.stem == "second":
            raise OSError("synthetic reader failure")
        return opened

    playback = HistoryPlayback(tmp_path, [TimedLine((0, 4), 0, 500)], output, factory)
    with pytest.raises(OSError, match="synthetic reader failure"):
        playback.play(0)
    assert opened.closed
    assert output.stopped.is_set()


def test_stop_then_play_cannot_let_the_old_worker_stop_new_output(
    tmp_path: Path,
) -> None:
    add_sidecar(tmp_path, "old", 0, 1_000)
    add_sidecar(tmp_path, "new", 2_000, 1_000)

    class BlockingReader(ArrayReader):
        def __init__(self, pcm: np.ndarray) -> None:
            super().__init__(pcm)
            self.started = threading.Event()
            self.release = threading.Event()
            self.closed_event = threading.Event()

        def read(self, offset: int, frames: int) -> np.ndarray:
            self.started.set()
            assert self.release.wait(2)
            return super().read(offset, frames)

        def close(self) -> None:
            super().close()
            self.closed_event.set()

    old = BlockingReader(np.full(RATE, -0.75, np.float32))
    new = BlockingReader(np.full(RATE, 0.75, np.float32))
    output = Output()
    playback = HistoryPlayback(
        tmp_path,
        [TimedLine((0, 3), 0, 500), TimedLine((4, 7), 2_000, 2_500)],
        output,
        mapped_factory({"old": old, "new": new}),
    )
    try:
        assert playback.play(0)
        assert old.started.wait(2)
        playback.stop()
        output.blocks.clear()
        assert playback.play(1)
        assert new.started.wait(2)

        count = output.stop_count
        old.release.set()
        assert old.closed_event.wait(2)
        assert output.stop_count == count

        new.release.set()
        assert new.closed_event.wait(2)
        assert output.stop_count == count + 1
        assert output.blocks and all(np.all(block > 0) for block in output.blocks)
    finally:
        old.release.set()
        new.release.set()


def test_a_line_without_audio_stops_the_line_that_was_playing(
    tmp_path: Path,
) -> None:
    add_sidecar(tmp_path, "long", 0, 5_000)
    output = PacedOutput()
    playback = HistoryPlayback(
        tmp_path,
        [TimedLine((0, 4), 0, 5_000), TimedLine((5, 9), 7_000, 8_000)],
        output,
        lambda _: tone_reader(440, seconds=5),
    )
    assert playback.play(0)
    assert output.written.wait(2)

    assert playback.play(1) is None
    assert output.stop_count == 1
    written = len(output.blocks)
    time.sleep(0.1)
    # stop() does not wait for a device write (1803-5): the block in flight
    # may land, and nothing after it.
    assert len(output.blocks) <= written + 1


def test_a_line_crossing_two_recordings_plays_both_stretches(tmp_path: Path) -> None:
    add_sidecar(tmp_path, "first", 0, 1_000)
    add_sidecar(tmp_path, "second", 1_000, 1_000)
    output = Output()
    playback = HistoryPlayback(
        tmp_path,
        [TimedLine((0, 4), 800, 1_500)],
        output,
        mapped_factory({"first": tone_reader(440), "second": tone_reader(880)}),
    )
    assert playback.play(0)
    pcm = heard(output)
    tolerance = START_TOLERANCE_MS * RATE // 1_000
    assert len(pcm) == pytest.approx(0.7 * RATE, abs=tolerance)
    # The 200 ms before the boundary are the first recording, the rest the second.
    boundary = round(0.2 * RATE)
    assert dominant_hz(pcm[: boundary - tolerance]) == pytest.approx(440, abs=10)
    assert dominant_hz(pcm[boundary + tolerance :]) == pytest.approx(880, abs=10)


def test_a_line_inside_one_recording_reads_only_that_recording(tmp_path: Path) -> None:
    add_sidecar(tmp_path, "first", 0, 1_000)
    add_sidecar(tmp_path, "second", 1_000, 1_000)
    opened: list[str] = []
    readers: dict[str, PcmReader] = {
        "first": tone_reader(440),
        "second": tone_reader(880),
    }

    def factory(path: Path) -> PcmReader:
        opened.append(path.stem)
        return readers[path.stem]

    output = Output()
    playback = HistoryPlayback(tmp_path, [TimedLine((0, 4), 200, 600)], output, factory)
    assert playback.play(0)
    heard(output)
    assert opened == ["first"]


def test_a_line_starting_within_the_tolerance_before_its_recording_plays(
    tmp_path: Path,
) -> None:
    add_sidecar(tmp_path, "rec", 100, 1_000)
    output = Output()
    playback = HistoryPlayback(
        tmp_path,
        [TimedLine((0, 4), 100 - START_TOLERANCE_MS, 900)],
        output,
        lambda _: tone_reader(440),
    )
    assert playback.play(0)
    # The line is heard from its recording's start, 100 ms, to its end.
    assert len(heard(output)) == pytest.approx(
        0.8 * RATE, abs=START_TOLERANCE_MS * RATE / 1_000
    )


def test_a_line_starting_beyond_the_tolerance_gets_no_audio(tmp_path: Path) -> None:
    add_sidecar(tmp_path, "rec", 100, 1_000)
    output = Output()
    playback = HistoryPlayback(
        tmp_path,
        [TimedLine((0, 4), 100 - START_TOLERANCE_MS - 1, 900)],
        output,
        lambda _: tone_reader(440),
    )
    assert playback.play(0) is None
    assert not output.written.wait(0.05)


def test_a_negative_line_index_is_refused(tmp_path: Path) -> None:
    add_sidecar(tmp_path, "rec", 0, 1_000)
    output = Output()
    playback = HistoryPlayback(
        tmp_path,
        [TimedLine((0, 3), 0, 400), TimedLine((4, 7), 500, 900)],
        output,
        lambda _: tone_reader(440),
    )
    with pytest.raises(IndexError):
        playback.play(-1)
    assert not output.written.wait(0.05)


class BlockingOutput(Output):
    """A device whose ``write`` blocks until the test releases it."""

    def __init__(self) -> None:
        super().__init__()
        self.calls = 0
        self.entered = threading.Event()
        self.release = threading.Event()

    def write(self, block: np.ndarray) -> None:
        self.calls += 1
        self.entered.set()
        self.release.wait(1)
        super().write(block)


@pytest.mark.timing
def test_stop_returns_within_30_ms_while_a_write_blocks(tmp_path: Path) -> None:
    add_sidecar(tmp_path, "tone", 0, 1_000)
    output = BlockingOutput()
    playback = HistoryPlayback(
        tmp_path, [TimedLine((0, 4), 0, 1_000)], output, lambda _: tone_reader(440)
    )
    try:
        assert playback.play(0)
        assert output.entered.wait(2)
        started = time.perf_counter()
        playback.stop()
        if not budgets_not_judged():
            assert time.perf_counter() - started < 0.03
    finally:
        output.release.set()


@pytest.mark.row(114)
@pytest.mark.parametrize("blocked", ["read", "write"])
def test_no_block_is_written_after_stop_returns(blocked: str) -> None:
    entered, release, stopped = threading.Event(), threading.Event(), threading.Event()
    reader = tone_reader(440)
    writes: list[tuple[bytes, int]] = []
    positions: list[int] = []

    def wait_for_stop() -> None:
        entered.set()
        assert release.wait(2)

    def read(offset: int, frames: int) -> np.ndarray:
        if blocked == "read":
            wait_for_stop()
        return reader.read(offset, frames)

    recording = RecordedSession((Stretch("tone", 0, RATE, RATE, read),), RATE, True)

    def play() -> None:
        for block in recording.playback(0, stopped, positions.append):
            writes.append(block)
            if blocked == "write":
                wait_for_stop()

    with ThreadPoolExecutor(max_workers=1) as worker:
        playing = worker.submit(play)
        try:
            assert entered.wait(2)
            stopped.set()
        finally:
            release.set()
        playing.result(2)

    # The write in flight can finish. A read in flight must not start a write.
    assert len(writes) == (1 if blocked == "write" else 0)
    assert len(reader.reads) == 1
    if blocked == "read":
        assert positions == [0]


def test_a_line_ending_where_its_recording_starts_gets_no_audio(tmp_path: Path) -> None:
    add_sidecar(tmp_path, "rec", 100, 1_000)
    output = Output()
    playback = HistoryPlayback(
        tmp_path,
        [TimedLine((0, 4), 100 - START_TOLERANCE_MS, 100)],
        output,
        lambda _: tone_reader(440),
    )
    assert playback.play(0) is None
    assert not output.written.wait(0.05)


def test_a_line_crossing_a_long_gap_stops_at_its_end(tmp_path: Path) -> None:
    """A line that runs on across a gap longer than the player skips
    (`transcript_player.SKIP_GAP_SECONDS`) plays its two stretches and
    stops at its own end - none of the next speech (desk 1803-3's FIX)."""
    # Recordings 3 s apart: longer than transcript_player.SKIP_GAP_SECONDS.
    add_sidecar(tmp_path, "first", 0, 1_000)
    add_sidecar(tmp_path, "second", 4_000, 1_000)
    output = Output()
    playback = HistoryPlayback(
        tmp_path,
        [TimedLine((0, 4), 800, 4_050)],
        output,
        mapped_factory({"first": tone_reader(440), "second": tone_reader(880)}),
    )
    player = playback.play(0)
    assert player
    pcm = heard(output)
    tolerance = START_TOLERANCE_MS * RATE // 1_000
    # 800-1000 of the first, 4000-4050 of the second: 250 ms, nothing after 4050.
    assert len(pcm) == pytest.approx(0.25 * RATE, abs=tolerance)
    assert player.position_ms <= 4_050 + START_TOLERANCE_MS
