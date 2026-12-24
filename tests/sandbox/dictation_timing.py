"""First observations for the journey's single dictation hold."""

import time
from collections.abc import Callable


class HoldTiming:
    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._down: float | None = None
        self._mic_ms: int | None = None
        self._listening_ms: int | None = None
        self._up_ms: int | None = None

    def key_down(self, *, listening: bool) -> None:
        if self._down is None:
            self._down = self._clock()
            if listening:
                self._listening_ms = 0

    def mic_started(self) -> None:
        if self._mic_ms is None and self._up_ms is None:
            self._mic_ms = self._elapsed_ms()

    def connection_changed(self, *, listening: bool) -> None:
        if listening and self._listening_ms is None:
            self._listening_ms = self._elapsed_ms()

    def key_up(self) -> None:
        if self._up_ms is None:
            self._up_ms = self._elapsed_ms()

    def _elapsed_ms(self) -> int | None:
        if self._down is None:
            return None
        return round((self._clock() - self._down) * 1000)

    def snapshot(self) -> dict[str, int | None]:
        return {
            "key_down_ms": 0 if self._down is not None else None,
            "mic_start_ms": self._mic_ms,
            "listening_ms": self._listening_ms,
            "key_up_ms": self._up_ms,
        }
