"""Compare speech detected on the PC with successful WebSocket sends."""

import asyncio
import logging
from typing import Protocol, runtime_checkable

log = logging.getLogger(__name__)


@runtime_checkable
class CaptureMonitor(Protocol):
    def capture_totals(self) -> tuple[int, float, float]:
        """Callbacks, detected seconds and unpaused detected seconds so far."""
        ...

    def restart_capture(self) -> None: ...


class SpeechWatch:
    """One listening session. Report active minutes across socket changes."""

    def __init__(self, capture: CaptureMonitor | None, report_every: float) -> None:
        self._capture = capture
        self._report_every = self._remaining = report_every
        self._callbacks = self._sent = self.errors = 0
        self._speech = 0.0
        self._restarted = False
        self._since = 0.0

    def opened(self, now: float) -> None:
        # Exclude capture before the welcome and during reconnect backoff.
        self._deadline = now + self._remaining
        self._restarted = False
        if self._capture is not None:
            callbacks, speech, self._since = self._capture.capture_totals()
            self._callbacks -= callbacks
            self._speech -= speech

    def closed(self, now: float) -> None:
        self._remaining = max(0.0, self._deadline - now)
        if self._capture is not None:
            callbacks, speech, _ = self._capture.capture_totals()
            self._callbacks += callbacks
            self._speech += speech

    def sent(self) -> None:
        self._sent += 1
        self._restarted = False
        if self._capture is not None:
            self._since = self._capture.capture_totals()[2]

    async def needs_reconnect(self, now: float, limit: float) -> bool:
        if self._capture is None:
            return False
        callbacks, speech, active = self._capture.capture_totals()
        if now >= self._deadline:
            log.info(
                "listening totals callbacks=%d speech_seconds=%.3f frames_sent=%d errors=%d",
                self._callbacks + callbacks,
                self._speech + speech,
                self._sent,
                self.errors,
            )
            self._callbacks, self._speech = -callbacks, -speech
            self._sent = self.errors = 0
            self._deadline += self._report_every
        if active - self._since < limit:
            return False
        if self._restarted:
            log.info("reconnecting after detected speech still did not go out")
            return True
        self._restarted = True
        self._since = active
        log.info("restarting capture after %.1fs of unsent detected speech", limit)
        # A native capture can take seconds to close. Keep pings and sends moving.
        await asyncio.to_thread(self._capture.restart_capture)
        return False
