"""A capture that fails tries again by itself, and the log says so (decision 0266).

A capture thread that hit an error nobody foresaw
- in the speech detection or the timing its callback runs, say - ended for
good with nothing in the log, and the "no captions?" check then said
nothing was playing; an app whose capture failed to open was never tried
again. Now each capture, Windows' and the Mac's:

- **opens, fails and stops in the log:** by its kind (`app`, `everything
  else`, `system`, `mic`) and the error's type and code (`why`) - never an
  app's or a device's name, nor the error's text, which could hold either;
- **starts again** after an error nobody foresaw, and **tries a failed
  open again**, each after `Backoff`'s wait: FIRST_SEC, doubling, at most
  MAX_SEC;
- meanwhile its `error` says why it isn't capturing, and the "no
  captions?" check names it (`core.listening.check`, `CAPTURE_STOPPED`).

Plain Python, no clock of its own: the capture says how long it ran.
"""

import logging
import math
import threading
import time
from collections.abc import Callable, Hashable
from typing import Any

from polyglotic_desktop.ports.capture import APP_CLOSED, AudioCallback, TrialOutcome

FIRST_SEC = 1.0
"""The first wait after a failure."""
MAX_SEC = 30.0
"""The longest wait: a capture that failed is back within this long of
whatever stopped it going away."""
RESET_AFTER_SEC = 60.0
"""A capture that ran this long before failing starts again from FIRST_SEC."""


class Backoff:
    """The waits between one capture's tries after failures in a row."""

    def __init__(self) -> None:
        self.failures = 0
        """Failures in a row."""

    def failed(self, ran: float = 0.0) -> float:
        """It failed after running `ran` seconds: how long to wait before
        trying again - FIRST_SEC, doubling, at most MAX_SEC; from FIRST_SEC
        again after a run of RESET_AFTER_SEC or more."""
        n = 0 if ran >= RESET_AFTER_SEC else self.failures
        self.failures = n + 1
        return MAX_SEC if n >= math.log2(MAX_SEC / FIRST_SEC) else FIRST_SEC * 2.0**n


def why(error: BaseException) -> str:
    """An error as the log may give it: its type, and Windows' code when it
    carries one (`winerror`, an HRESULT) - never its text."""
    code = getattr(error, "winerror", None)
    name = type(error).__name__
    return f"{name} {code & 0xFFFFFFFF:#010x}" if isinstance(code, int) else name


class CaptureThread:
    """Starts and stops the worker behind a native AudioCapture."""

    KIND = "a"
    LOG_EXC_INFO = False
    LOG_OPENING = False
    LOG_CLOSED = False
    BACKOFF_ON_LOSS = False

    def _poll_sec(self) -> float:
        return 1.0

    def __init__(self) -> None:
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._capturing: str | None = None
        self._error: str | None = None
        self._restarts = 0  # failures it tried again after

    @property
    def capturing(self) -> str | None:
        return self._capturing

    @property
    def error(self) -> str | None:
        return self._error

    @property
    def restarts(self) -> int:
        return self._restarts

    def start(self, on_audio: AudioCallback) -> None:
        if self._thread is not None:
            return
        self._stop.clear()
        self._before_start()
        self._thread = threading.Thread(
            target=self._run, args=(on_audio,), name=type(self).__name__, daemon=True
        )
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._join()

    def _join(self) -> None:
        if self._thread is not None:
            self._thread.join(timeout=3)
            self._thread = None

    def _before_start(self) -> None:
        """Reset native state before the worker can use it."""

    def _run(self, on_audio: AudioCallback) -> None:
        raise NotImplementedError

    def _run_loop(
        self,
        on_audio: AudioCallback,
        logger: logging.Logger,
        deliver: Callable[[AudioCallback], None],
    ) -> None:
        """Run ``deliver`` and restart after unexpected errors with backoff (0266)."""
        stops = Backoff()
        try:
            while not self._stop.is_set():
                began = time.monotonic()
                try:
                    deliver(on_audio)
                    return  # stopped, or the app closed
                except Exception as e:
                    # Log only error type/code (never text, which could hold names).
                    self._capturing = None
                    self._error = f"Capture stopped: {type(e).__name__}"
                    wait = stops.failed(time.monotonic() - began)
                    self._restarts += 1
                    logger.warning(
                        "%s capture stopped (%s); starting again in %.0fs",
                        self.KIND,
                        why(e),
                        wait,
                        exc_info=self.LOG_EXC_INFO,
                    )
                    self._stop.wait(wait)
        finally:
            self._capturing = None

    def _deliver_loop(
        self,
        on_audio: AudioCallback,
        logger: logging.Logger,
        timeline: Any,
        *,
        get_target: Callable[[], Any | None],
        key_of: Callable[[Any], Hashable],
        open_stream: Callable[[Any], tuple[Any, str] | None],
        pump: Callable[[Any, Any], None],
        gone: Callable[[], bool],
        open_error: Callable[[], str | None] = lambda: None,
    ) -> None:
        """Open, pump, reopen on stream loss, and finish cleanly when the app closes."""
        opens, losses = Backoff(), Backoff()
        failed: Hashable | None = None
        again_at = 0.0  # when `failed` is tried again
        while not self._stop.is_set():
            target = get_target()
            key = key_of(target) if target is not None else None
            if target is None or (key == failed and time.monotonic() < again_at):
                self._capturing = None
                self._stop.wait(self._poll_sec())
                continue
            if self.LOG_OPENING:
                logger.info("%s capture opening", self.KIND)
            try:
                opened = open_stream(target)
            except OSError as e:
                wait = opens.failed()
                self._restarts += 1
                failed, again_at = key, time.monotonic() + wait
                self._capturing, self._error = None, str(e)
                logger.warning(
                    "%s capture couldn't open (%s); trying again in %.0fs",
                    self.KIND,
                    why(e),
                    wait,
                )
                continue
            if opened is None:  # stopped while open was still pending
                return
            logger.info(
                "%s capture open%s",
                self.KIND,
                f" after {opens.failures} failed tries" if opens.failures else "",
            )
            opens = Backoff()
            stream, name = opened
            failed, self._capturing, self._error = None, name, open_error()
            began = time.monotonic()
            try:
                pump(stream, target)
            except OSError as e:  # the device/tap went away mid-stream: reopen
                self._error = str(e)
                self._restarts += 1
                if self.BACKOFF_ON_LOSS:
                    # Avoid spinning and flooding the log if a stream keeps failing.
                    wait = losses.failed(time.monotonic() - began)
                    logger.info(
                        "%s capture lost its stream (%s); reopening in %.0fs",
                        self.KIND,
                        why(e),
                        wait,
                    )
                else:
                    wait = self._poll_sec()
                    logger.info("%s capture lost its stream (%s)", self.KIND, why(e))
                self._stop.wait(wait)
            finally:
                stream.close()
                if self.LOG_CLOSED:
                    logger.info("%s capture closed", self.KIND)
            if gone():
                for piece in timeline.ending():
                    on_audio(*piece)
                self._error = APP_CLOSED
                logger.info("%s capture over: its app closed", self.KIND)
                return


class Trial:
    """The AppCaptureTrial port. The first outcome stands across threads."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._outcome: TrialOutcome | None = None

    @property
    def outcome(self) -> TrialOutcome | None:
        return self._outcome

    def tell(self, outcome: TrialOutcome) -> None:
        with self._lock:
            if self._outcome is None:
                self._outcome = outcome
