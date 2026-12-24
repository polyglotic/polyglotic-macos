"""Deterministic playback of the recordings belonging to a transcript.

The module has no device or file I/O.  A caller supplies mono floating-point
PCM through :class:`Stretch`; the returned samples can be handed to any audio
output adapter.
"""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections.abc import Callable, Generator, Iterator, Sequence
from dataclasses import dataclass
from itertools import pairwise
from math import ceil
from operator import attrgetter
from threading import Event, Lock

import numpy as np
from numpy.typing import NDArray

from polyglotic_desktop.core.listening.clip_limits import (
    SKIP_SILENCE_AFTER_SECONDS,
    SKIP_SILENCE_LEAD_IN_SECONDS,
)

FloatPcm = NDArray[np.float32]
type _Piece = tuple[float, float, tuple[Stretch, ...]]

# playback.skip_gap_seconds: seconds, 0..60.  Two seconds removes dead air
# without making ordinary conversational pauses sound unnatural.
SKIP_GAP_SECONDS = 2.0
# playback.speeds: multipliers, 0.25..4.  This finite set gives useful study
# steps while keeping the WSOLA search reliable.
PLAYBACK_SPEEDS = (0.5, 0.75, 1.0, 1.25, 1.5, 2.0)
# playback.render_block_seconds: seconds, 0.1..0.25.  Two tenths keeps device
# buffers fed promptly while bounding each mix and WSOLA operation.
RENDER_BLOCK_SECONDS = 0.2
# Seconds, 0..RENDER_BLOCK_SECONDS. Soften level changes without delaying mute.
GAIN_RAMP_SECONDS = 0.005


def merge_caption_ranges(
    caption_ranges: Sequence[tuple[int, int]],
) -> tuple[tuple[int, int], ...]:
    """Return sorted, merged ``(start_ms, end_ms)`` intervals with positive length."""
    ordered = sorted(
        (max(0, start), end) for start, end in caption_ranges if end > max(0, start)
    )
    if not ordered:
        return ()
    merged: list[tuple[int, int]] = [ordered[0]]
    for start, end in ordered[1:]:
        prev_start, prev_end = merged[-1]
        if start <= prev_end:
            merged[-1] = (prev_start, max(prev_end, end))
        else:
            merged.append((start, end))
    return tuple(merged)


def silence_skips(
    caption_ranges: Sequence[tuple[int, int]],
    *,
    after_ms: float | None = None,
    lead_in_ms: float | None = None,
) -> tuple[tuple[float, float], ...]:
    """Compute caption-free silence stretches to jump across during playback.

    Any stretch before the next caption line strictly longer than ``after_ms``
    jumps to ``next_start - lead_in_ms``.  Trailing silence after the last
    caption is left intact because there is no next line to jump to.
    """
    merged = merge_caption_ranges(caption_ranges)
    if not merged:
        return ()
    threshold = (
        SKIP_SILENCE_AFTER_SECONDS.value * 1000.0 if after_ms is None else after_ms
    )
    lead_in = (
        SKIP_SILENCE_LEAD_IN_SECONDS.value * 1000.0
        if lead_in_ms is None
        else lead_in_ms
    )
    skips: list[tuple[float, float]] = []
    first_start = merged[0][0]
    if first_start > threshold:
        target = max(0.0, first_start - lead_in)
        if target > 0.0:
            skips.append((0.0, target))
    for (_, prev_end), (next_start, _) in pairwise(merged):
        if next_start - prev_end > threshold:
            target = max(float(prev_end), next_start - lead_in)
            if target > prev_end:
                skips.append((float(prev_end), target))
    return tuple(skips)


SMART_BACK_THRESHOLD_MS = 750


def caption_activity_segments(
    caption_ranges: Sequence[tuple[int, int]],
    recorded_ranges: Sequence[tuple[float, float]],
    *,
    merge: bool = True,
) -> tuple[tuple[float, float], ...]:
    """Clip to recorded stretches, preserving individual captions for density maps."""
    captions = merge_caption_ranges(caption_ranges) if merge else sorted(caption_ranges)
    if not captions or not recorded_ranges:
        return ()
    recorded = sorted((max(0.0, s), e) for s, e in recorded_ranges if e > max(0.0, s))
    if not recorded:
        return ()
    clipped: list[tuple[float, float]] = []
    rec_idx = 0
    for c_start, c_end in captions:
        cs, ce = float(c_start), float(c_end)
        while rec_idx < len(recorded) and recorded[rec_idx][1] <= cs:
            rec_idx += 1
        j = rec_idx
        while j < len(recorded) and recorded[j][0] < ce:
            s = max(cs, recorded[j][0])
            e = min(ce, recorded[j][1])
            if e > s:
                clipped.append((s, e))
            j += 1
    return tuple(clipped)


def adjacent_caption_start(
    caption_ranges: Sequence[tuple[int, int]],
    position_ms: int,
    direction: int,
    *,
    smart_back_ms: int = SMART_BACK_THRESHOLD_MS,
) -> int | None:
    """Return the start time of the previous (``< 0``) or next (``> 0``) caption.

    When stepping backward from inside a caption strictly more than
    ``smart_back_ms`` past its start (or from silence after a caption),
    return that caption's start; within ``smart_back_ms`` of its start,
    step to the preceding caption (or the first caption's start if none
    precedes it).
    """
    ordered = sorted((max(0, s), max(0, e)) for s, e in caption_ranges if e >= s)
    if not ordered or direction == 0:
        return None
    starts = [start for start, _ in ordered]
    idx = bisect_right(starts, position_ms) - 1
    if direction > 0:
        return ordered[idx + 1][0] if idx + 1 < len(ordered) else None
    if idx < 0:
        return None
    current_start = starts[idx]
    if position_ms > current_start and (
        position_ms >= ordered[idx][1] or position_ms - current_start > smart_back_ms
    ):
        return current_start
    # Simultaneous rows share a stop. Keep all rows for word highlighting.
    first = bisect_left(starts, current_start)
    if first > 0:
        return starts[first - 1]
    return ordered[0][0] if position_ms > ordered[0][0] else None


@dataclass(frozen=True)
class Stretch:
    """One recorded stretch on the session clock.

    ``read`` takes a source-frame offset and count and returns mono float PCM.
    ``source`` is deliberately opaque: simultaneous stretches are mixed even
    when one came from the learner's microphone and another from the PC.
    """

    source: object
    start_ms: float
    sample_rate: int
    frame_count: int
    read: Callable[[int, int], FloatPcm]

    @property
    def end_ms(self) -> float:
        return self.start_ms + self.frame_count * 1000 / self.sample_rate


@dataclass(frozen=True, slots=True)
class PlaybackSpan:
    """One uninterrupted part of the session clock in an output block."""

    frames: int
    start_ms: float
    end_ms: float


def played_position(spans: Sequence[PlaybackSpan], frames: float) -> float | None:
    """Project an output frame onto recorded time, including skipped gaps."""
    for span in spans:
        if frames < span.frames:
            fraction = max(0.0, frames) / span.frames
            return span.start_ms + fraction * (span.end_ms - span.start_ms)
        frames -= span.frames
    return None


class PlaybackGain:
    """Linear amplitude shared between the controls and the playback thread."""

    def __init__(self) -> None:
        self._lock = Lock()
        self._value = 1.0

    def set(self, value: float) -> None:
        with self._lock:
            self._value = min(1.0, max(0.0, value))

    def get(self) -> float:
        with self._lock:
            return self._value


@dataclass(frozen=True)
class RecordedSession:
    stretches: tuple[Stretch, ...]
    output_rate: int
    # Legacy FLAC can replay without a durable reference to the transcript.
    has_history_timing: bool = False
    encoded_bytes: int | None = None

    @property
    def duration_ms(self) -> int:
        return ceil(max(stretch.end_ms for stretch in self.stretches))

    def recorded_ranges(self) -> Iterator[tuple[float, float]]:
        start = end = 0.0
        for stretch in sorted(self.stretches, key=lambda item: item.start_ms):
            if stretch.start_ms > end:
                if end > start:
                    yield start, end
                start = stretch.start_ms
            end = max(end, stretch.end_ms)
        if end > start:
            yield start, end

    def playback(
        self,
        at_ms: int,
        stopped: Event,
        progress: Callable[[int], None],
        *,
        speed: float = 1.0,
        prepared: Callable[[tuple[PlaybackSpan, ...]], None] | None = None,
        end_ms: int | None = None,
        skip_ranges: Sequence[tuple[float, float]] = (),
        gain: PlaybackGain | None = None,
    ) -> Generator[tuple[bytes, int], None, None]:
        player = TranscriptPlayer(
            self.stretches, self.output_rate, speed=speed, skip_ranges=skip_ranges
        )
        previous: float | None = None
        rate = self.output_rate
        progress(round(player.seek(at_ms)))
        while not stopped.is_set() and (end_ms is None or player.position_ms < end_ms):
            spans: list[PlaybackSpan] | None = [] if prepared is not None else None
            frames = round(rate * RENDER_BLOCK_SECONDS)
            if end_ms is not None:
                remaining = (end_ms - player.position_ms) * rate
                frames = min(frames, max(1, round(remaining / (1000 * speed))))
            pcm = player.read(frames, spans=spans)
            if stopped.is_set() or not pcm.size:
                break
            level = gain.get() if gain is not None else 1.0
            ramp = 0
            if level and previous is not None and previous != level and pcm.size > 1:
                ramp = min(len(pcm), max(2, round(rate * GAIN_RAMP_SECONDS)))
                pcm[:ramp] *= np.linspace(previous, level, ramp, dtype=pcm.dtype)
            if level != 1.0:
                pcm[ramp:] *= level
            previous = level
            samples = np.rint(np.clip(pcm, -1, 32767 / 32768) * 32768)
            if prepared is not None and spans is not None:
                prepared(tuple(spans))
            yield samples.astype("<i2").tobytes(), rate
            progress(round(player.position_ms))


@dataclass(frozen=True)
class WordSpan:
    span: tuple[int, int]
    start_ms: int
    end_ms: int


@dataclass(frozen=True)
class TimedLine:
    span: tuple[int, int]
    start_ms: int
    end_ms: int
    words: tuple[WordSpan, ...] = ()


@dataclass(frozen=True)
class CurrentWord:
    line: int
    word: int | None
    span: tuple[int, int]


def current_word(lines: Sequence[TimedLine], position_ms: int) -> CurrentWord | None:
    """Find the half-open line/word containing ``position_ms`` in O(log n)."""

    line_index = bisect_right(lines, position_ms, key=attrgetter("start_ms")) - 1
    if line_index < 0:
        return None
    line = lines[line_index]
    if not line.start_ms <= position_ms < line.end_ms:
        return None
    if not line.words:
        return CurrentWord(line_index, None, line.span)
    word_index = bisect_right(line.words, position_ms, key=attrgetter("start_ms")) - 1
    if word_index < 0:
        return None
    word = line.words[word_index]
    if position_ms >= word.end_ms:
        return None
    return CurrentWord(line_index, word_index, word.span)


def _resample(pcm: FloatPcm, source_rate: int, output_rate: int) -> FloatPcm:
    if source_rate == output_rate or len(pcm) == 0:
        return pcm.astype(np.float32, copy=False)
    count = round(len(pcm) * output_rate / source_rate)
    at = np.arange(count, dtype=np.float64) * source_rate / output_rate
    return np.interp(at, np.arange(len(pcm)), pcm).astype(np.float32)


def _wsola(pcm: FloatPcm, speed: float, rate: int) -> FloatPcm:
    """Time-scale mono PCM with waveform-similarity overlap-add."""

    if speed == 1 or len(pcm) < 32:
        return pcm.copy()
    window = min(round(rate * 0.04), len(pcm))
    window -= window % 2
    synthesis_hop = window // 2
    analysis_hop = synthesis_hop * speed
    target = max(1, round(len(pcm) / speed))
    out = np.zeros(target + window, dtype=np.float64)
    weight = np.zeros_like(out)
    # Excluding Hann's zero endpoints avoids manufacturing a zero-valued sample
    # at every independently rendered streaming window.
    taper = np.hanning(window + 2)[1:-1]
    source_at = 0.0
    output_at = 0
    previous = pcm[:window]
    while output_at < target:
        expected = round(source_at)
        if output_at == 0:
            best = 0
        else:
            radius = min(round(rate * 0.01), window // 2)
            low = max(0, expected - radius)
            high = min(len(pcm) - window, expected + radius)
            overlap = synthesis_hop
            reference = previous[-overlap:]
            candidates = range(low, high + 1)
            best = max(
                candidates,
                key=lambda at: float(np.dot(reference, pcm[at : at + overlap])),
                default=max(0, min(expected, len(pcm) - window)),
            )
        grain = pcm[best : best + window]
        if len(grain) < window:
            grain = np.pad(grain, (0, window - len(grain)))
        stop = output_at + window
        out[output_at:stop] += grain * taper
        weight[output_at:stop] += taper
        previous = grain
        output_at += synthesis_hop
        source_at = best + analysis_hop
    out = np.divide(out, weight, out=np.zeros_like(out), where=weight > 1e-8)
    return out[:target].astype(np.float32)


class TranscriptPlayer:
    """Pull-based playback of stretches on one session clock.

    The timeline contains only stretch references.  PCM is requested from the
    readers when the next small output block is needed, so session duration has
    no effect on startup time or memory use.
    """

    def __init__(
        self,
        stretches: Sequence[Stretch],
        output_rate: int,
        *,
        speed: float = 1.0,
        skip_gap_seconds: float = SKIP_GAP_SECONDS,
        render_block_seconds: float = RENDER_BLOCK_SECONDS,
        skip_ranges: Sequence[tuple[float, float]] = (),
    ) -> None:
        if speed not in PLAYBACK_SPEEDS:
            raise ValueError(f"unsupported playback speed: {speed}")
        if (
            output_rate <= 0
            or not 0 <= skip_gap_seconds <= 60
            or not 0.1 <= render_block_seconds <= 0.25
        ):
            raise ValueError("invalid playback setting")
        self.output_rate = output_rate
        self._speed = speed
        self._stretches = tuple(sorted(stretches, key=lambda stretch: stretch.start_ms))
        self._pieces = self._apply_skips(
            self._timeline(skip_gap_seconds * 1000), skip_ranges
        )
        self._piece_starts = [piece[0] for piece in self._pieces]
        self._piece = 0
        self._position_ms = self._pieces[0][0] if self._pieces else 0.0
        self._block_frames = round(render_block_seconds * output_rate)
        self._pending = np.empty(0, np.float32)
        self._pending_end_ms = self._position_ms
        self._last_sample: float | None = None

    def _timeline(self, skip_ms: float) -> list[_Piece]:
        entering: dict[float, list[int]] = {}
        leaving: dict[float, list[int]] = {}
        for index, stretch in enumerate(self._stretches):
            if stretch.end_ms > stretch.start_ms:
                entering.setdefault(stretch.start_ms, []).append(index)
                leaving.setdefault(stretch.end_ms, []).append(index)
        pieces: list[_Piece] = []
        active: dict[int, Stretch] = {}
        cursor = None
        for boundary in sorted(entering.keys() | leaving.keys()):
            if cursor is not None and (active or boundary - cursor <= skip_ms):
                pieces.append((cursor, boundary, tuple(active.values())))
            for index in leaving.get(boundary, ()):
                del active[index]
            for index in entering.get(boundary, ()):
                active[index] = self._stretches[index]
            cursor = boundary
        return pieces

    @staticmethod
    def _apply_skips(
        pieces: list[_Piece], skip_ranges: Sequence[tuple[float, float]]
    ) -> list[_Piece]:
        """Subtract silence ``skip_ranges`` from timeline pieces."""
        for skip_start, skip_end in sorted((s, e) for s, e in skip_ranges if e > s):
            next_pieces: list[_Piece] = []
            for start, end, active in pieces:
                if skip_end <= start or skip_start >= end:
                    next_pieces.append((start, end, active))
                else:
                    if start < skip_start:
                        next_pieces.append((start, skip_start, active))
                    if skip_end < end:
                        next_pieces.append((skip_end, end, active))
            pieces = next_pieces
        return pieces

    @property
    def speed(self) -> float:
        return self._speed

    @speed.setter
    def speed(self, speed: float) -> None:
        """Apply a supported speed to the next internally rendered block."""

        if speed not in PLAYBACK_SPEEDS:
            raise ValueError(f"unsupported playback speed: {speed}")
        if speed != self._speed:
            # A device may have consumed only part of a block.  Discarding its
            # unconsumed tail makes the new speed effective on the next read.
            self._pending = np.empty(0, np.float32)
            self._speed = speed

    def _mix_window(
        self, start_ms: float, end_ms: float, active: tuple[Stretch, ...]
    ) -> FloatPcm:
        count = max(1, round((end_ms - start_ms) * self.output_rate / 1000))
        mixed = np.zeros(count, np.float32)
        for stretch in active:
            rate = stretch.sample_rate
            offset = round((start_ms - stretch.start_ms) * rate / 1000)
            frames = max(1, round((end_ms - start_ms) * rate / 1000))
            changed = _resample(stretch.read(offset, frames), rate, self.output_rate)
            mixed[: len(changed)] += changed[:count]
        return np.clip(mixed, -1, 1) if active else mixed

    def _render_block(self) -> None:
        while self._piece < len(self._pieces):
            start, end, active = self._pieces[self._piece]
            at = max(start, self._position_ms)
            if at >= end - 1e-9:
                self._piece += 1
                if self._piece < len(self._pieces):
                    self._position_ms = self._pieces[self._piece][0]
                continue
            rate = self.output_rate
            remaining = round((end - at) * rate / (1000 * self._speed))
            output_frames = min(self._block_frames, max(1, remaining))
            source_end = min(end, at + output_frames * 1000 * self._speed / rate)
            source = self._mix_window(at, source_end, active)
            block = _wsola(source, self._speed, rate)
            if len(block) > output_frames:
                block = block[:output_frames]
            elif len(block) < output_frames:
                block = np.pad(block, (0, output_frames - len(block)))
            transition_frames = min(round(rate * 0.005), len(block))
            if self._speed != 1 and self._last_sample is not None and transition_frames:
                # Rejoin the incoming waveform as soon as its slope can
                # bridge the seam. A fixed ramp can erase several cycles.
                transition = block[:transition_frames]
                sample_step = np.abs(np.diff(transition)).max(initial=0)
                reachable = np.flatnonzero(
                    np.abs(transition - self._last_sample)
                    <= sample_step * np.arange(len(transition))
                )
                blend = int(reachable[0]) + 1 if reachable.size else len(transition)
                transition[:blend] = np.linspace(
                    self._last_sample, transition[blend - 1], blend, dtype=np.float32
                )
            self._pending = block
            self._pending_end_ms = source_end
            return

    @property
    def position_ms(self) -> float:
        return self._position_ms

    def seek(self, position_ms: float) -> float:
        """Seek, moving a position in a removed gap to the following sound."""

        index = max(0, bisect_right(self._piece_starts, position_ms) - 1)
        while index < len(self._pieces) and position_ms >= self._pieces[index][1]:
            index += 1
        self._piece = index
        self._pending = np.empty(0, np.float32)
        self._last_sample = None
        if index < len(self._pieces):
            start, end, _ = self._pieces[index]
            self._position_ms = position_ms if start <= position_ms < end else start
        elif self._pieces:
            self._position_ms = self._pieces[-1][1]
        else:
            self._position_ms = 0.0
        return self._position_ms

    def read(self, frames: int, *, spans: list[PlaybackSpan] | None = None) -> FloatPcm:
        if frames < 0:
            raise ValueError("frames must not be negative")
        returned: list[FloatPcm] = []
        while frames:
            if not len(self._pending):
                self._render_block()
                if not len(self._pending):
                    break
            taken = min(frames, len(self._pending))
            returned.append(self._pending[:taken])
            start = self._position_ms
            fraction = taken / len(self._pending)
            self._position_ms = start + fraction * (self._pending_end_ms - start)
            self._pending = self._pending[taken:]
            if spans is not None:
                spans.append(PlaybackSpan(taken, start, self._position_ms))
            frames -= taken
            self._last_sample = float(returned[-1][-1])
        return np.concatenate(returned) if returned else np.empty(0, np.float32)
