"""A source's recent audio by capture time, for cutting speech out of it.

Every live update and finished caption is cut again from the last
`BUFFER_WINDOW_SEC` of its source's audio, padded `SLICE_PAD_SEC` each side
(the proof of concept's `_slice_timestamped_buffer`); the mic-bleed check
reads what the PC played from one too. Audio stays in memory only.
"""

import threading
from collections import deque

import numpy as np

from polyglotic_desktop.core.listening.timing import SLICE_PAD_SEC, VAD_SAMPLE_RATE
from polyglotic_desktop.platform.speech_detection import Audio

BUFFER_WINDOW_SEC = 30.0
_MS = VAD_SAMPLE_RATE // 1000
# Saved dialogue, in ms. Keep natural pauses (500–30000), leave a breath
# (350–400) and blend only its padding (15–20) to avoid a click.
PAUSE_SAMPLES = 2000 * _MS
_BREATH = 375 * _MS
_BLEND = 16 * _MS


def blend_pause(
    left: np.ndarray, right: np.ndarray, gap: int, *, continuous: bool = False
) -> np.ndarray:
    """Join two speech stretches across `gap` samples without a click."""
    if gap <= 0:
        return left[:0]
    short = gap <= PAUSE_SAMPLES
    if short and continuous and len(left) + len(right) >= gap:
        n = max(0, gap - len(right))
        return np.concatenate((left[:n], right[n - gap :]))
    # Overlap the margins of a shortened pause. Fade to silence across missing audio.
    length = gap if short else _BREATH
    pause = np.zeros(length)
    limit = min(length, (length + _BLEND) // 2)
    for dest, pad in ((pause, left), (pause[::-1], right[::-1])):
        n = min(limit, len(pad))
        blend = min(n, _BLEND)
        dest[:n] += pad[:n]
        dest[n - blend : n] -= pad[n - blend : n] * np.linspace(0, 1, blend)
    return np.rint(pause).astype(np.int16)


class PcmRing:
    """Absolute capture sample indices; a missing packet reads back as silence."""

    def __init__(self, seconds: int) -> None:
        self.pcm = np.zeros(seconds * VAD_SAMPLE_RATE, dtype=np.int16)
        self.origin = self.first = self.end = 0

    def write(self, at: int, pcm: np.ndarray) -> None:
        size, end = len(self.pcm), at + len(pcm)
        if self.end and end <= self.end:
            return
        if not self.end:
            self.origin = self.first = at
        elif at - self.end >= size:
            self.pcm.fill(0)
        elif at > self.end:
            self._put(self.end, np.zeros(at - self.end, dtype=np.int16))
        if self.end > at:
            pcm, at = pcm[self.end - at :], self.end
        self._put(max(at, end - size), pcm[-size:])
        self.end, self.first = end, max(self.first, end - size)

    def _put(self, at: int, pcm: np.ndarray) -> None:
        start = at % len(self.pcm)
        n = min(len(pcm), len(self.pcm) - start)
        self.pcm[start : start + n] = pcm[:n]
        self.pcm[: len(pcm) - n] = pcm[n:]

    def read(self, start: int, end: int) -> np.ndarray:
        start, end = max(self.first, start), min(self.end, end)
        n = max(0, end - start)
        at = start % len(self.pcm)
        first = self.pcm[at : at + n]
        return np.concatenate((first, self.pcm[: n - len(first)]))


class AudioBuffer:
    """The last BUFFER_WINDOW_SEC of one source's 16kHz mono audio, as
    chunks stamped with their start on the app's clock. One thread appends;
    any thread may cut from it."""

    def __init__(self, window: float = BUFFER_WINDOW_SEC) -> None:
        self._window = window
        self._chunks: deque[tuple[float, Audio]] = deque()
        self._lock = threading.Lock()

    def append(self, start: float, audio: Audio) -> None:
        with self._lock:
            self._chunks.append((start, audio))
            while self._chunks and self._chunks[0][0] < start - self._window:
                self._chunks.popleft()

    def clear(self) -> None:
        with self._lock:
            self._chunks.clear()

    def peak(self, seconds: float = 0.1) -> float | None:
        """The loudest sample over the newest `seconds` of audio, 0.0 to
        1.0 of full scale: a level meter's reading.
        None while the buffer has nothing."""
        with self._lock:
            newest = list(self._chunks)[-8:]  # a capture's chunks are short
        if not newest:
            return None
        want = round(seconds * VAD_SAMPLE_RATE)
        tail = np.concatenate([audio for _, audio in newest])[-want:]
        return float(np.max(np.abs(tail))) if len(tail) else 0.0

    def slice(
        self,
        start: float,
        end: float,
        pad: float = SLICE_PAD_SEC,
        pad_after: float | None = None,
    ) -> Audio | None:
        """The audio from `start - pad` to `end + pad_after` (`pad` again if
        not given), as far as the buffer has it; None if it has none of it."""
        lo, hi = start - pad, end + (pad if pad_after is None else pad_after)
        with self._lock:
            chunks = list(self._chunks)
        parts = []
        for chunk_start, audio in chunks:
            first = max(0, round((lo - chunk_start) * VAD_SAMPLE_RATE))
            last = min(len(audio), round((hi - chunk_start) * VAD_SAMPLE_RATE))
            if last > first:
                parts.append(audio[first:last])
        return np.concatenate(parts) if parts else None
