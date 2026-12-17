"""Stream one recorded History line without loading its whole session."""

from __future__ import annotations

import threading
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Protocol

import numpy as np
from numpy.typing import NDArray

from polyglotic_desktop.app.transcript_player import (
    RENDER_BLOCK_SECONDS,
    Stretch,
    TimedLine,
    TranscriptPlayer,
)

FloatPcm = NDArray[np.float32]

# history_playback.start_tolerance_ms: milliseconds, 0..20. Opus priming and
# frame boundaries may move a decoded line boundary by no more than one frame,
# so a line that starts this much before its recording still plays it.
START_TOLERANCE_MS = 20


class PcmOutput(Protocol):
    """Audio-device boundary implemented and composed by U19."""

    def start(self, rate: int) -> None: ...
    def write(self, block: FloatPcm) -> None: ...
    def stop(self) -> None: ...


class PcmReader(Protocol):
    sample_rate: int
    frame_count: int

    def read(self, offset: int, frames: int) -> FloatPcm: ...
    def close(self) -> None: ...


ReaderFactory = Callable[[str], PcmReader]


@dataclass(frozen=True)
class Recording:
    name: str
    start_ms: int
    duration_ms: int

    @property
    def end_ms(self) -> int:
        return self.start_ms + self.duration_ms


class HistoryPlayback:
    """Stream a selected line from synthetic session recordings."""

    def __init__(
        self,
        recordings: Sequence[Recording],
        lines: Sequence[TimedLine],
        output: PcmOutput,
        reader_factory: ReaderFactory,
    ) -> None:
        self._lines = tuple(lines)
        self._output = output
        self._reader_factory = reader_factory
        self._recordings = tuple(sorted(recordings, key=lambda item: item.start_ms))
        self._lock = threading.Lock()
        self._generation = 0
        self._playing = False

    @property
    def has_audio(self) -> bool:
        return bool(self._recordings)

    def play(self, line: int | TimedLine) -> TranscriptPlayer | None:
        """Start streaming ``line`` and return its heard-clock player, if any."""

        if isinstance(line, int) and line < 0:
            # A row's index is its position; -1 is a caller's bug, not the last row.
            raise IndexError(f"line index must not be negative: {line}")
        selected_line = self._lines[line] if isinstance(line, int) else line
        self.stop()
        start_ms, end_ms = selected_line.start_ms, selected_line.end_ms
        if not any(
            r.start_ms - START_TOLERANCE_MS <= start_ms < r.end_ms
            for r in self._recordings
        ):
            return None
        # A line may run on into the next recording: stream every one it overlaps.
        selected = tuple(
            r for r in self._recordings if r.start_ms < end_ms and start_ms < r.end_ms
        )
        if not selected:
            # Started within the tolerance but ended by the recording's start.
            return None

        readers: list[PcmReader] = []
        try:
            for recording in selected:
                readers.append(self._reader_factory(recording.name))
            stretches = tuple(
                Stretch(
                    ("system", recording.name),
                    recording.start_ms,
                    reader.sample_rate,
                    reader.frame_count,
                    reader.read,
                )
                for recording, reader in zip(selected, readers, strict=True)
            )
            player = TranscriptPlayer(stretches, readers[0].sample_rate)
            player.seek(selected_line.start_ms)
        except BaseException:
            for reader in readers:
                reader.close()
            self._ensure_stopped()
            raise

        with self._lock:
            self._generation += 1
            generation = self._generation
            self._playing = True
        threading.Thread(
            target=self._stream,
            args=(generation, player, tuple(readers), selected_line.end_ms),
            name="history-line-playback",
            daemon=True,
        ).start()
        return player

    def stop(self) -> None:
        """Cancel the current stream without waiting for a blocked reader."""

        with self._lock:
            self._generation += 1
            if self._playing:
                self._output.stop()
                self._playing = False

    def _ensure_stopped(self) -> None:
        with self._lock:
            self._output.stop()
            self._playing = False

    def _stale(self, generation: int) -> bool:
        with self._lock:
            return generation != self._generation

    def _stream(
        self,
        generation: int,
        player: TranscriptPlayer,
        readers: Sequence[PcmReader],
        end_ms: int,
    ) -> None:
        try:
            with self._lock:
                if generation != self._generation:
                    return
                self._output.start(player.output_rate)
            block_frames = round(RENDER_BLOCK_SECONDS * player.output_rate)
            while player.position_ms < end_ms:
                remaining = max(
                    1,
                    round(
                        (end_ms - player.position_ms)
                        * player.output_rate
                        / (1_000 * player.speed)
                    ),
                )
                block = player.read(min(remaining, block_frames))
                if not len(block) or self._stale(generation):
                    break
                # The read may jump a long gap into the next recording and
                # so run past the line's end: trim what lies beyond it.
                past = player.position_ms - end_ms
                if past > 0:
                    extra = round(past * player.output_rate / (1_000 * player.speed))
                    block = block[: max(0, len(block) - extra)]
                    player.seek(end_ms)  # and the line ends where it ends
                # A device write may block: holding the lock here would make
                # stop() wait for it, so the stale checks bracket the write.
                self._output.write(block)
                if self._stale(generation):
                    break
        finally:
            with self._lock:
                if generation == self._generation:
                    self._output.stop()
                    self._playing = False
            for reader in readers:
                reader.close()
