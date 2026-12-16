"""A capture that fails tries again by itself, and the log says so (polyglotic-hq 557, decision 0266).

polyglotic-hq 529 (B1): a capture thread that hit an error nobody foresaw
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

import math
import threading

from polyglotic_desktop.ports.capture import AudioCallback, TrialOutcome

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

    def __init__(self) -> None:
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._capturing: str | None = None
        self._error: str | None = None
        self._restarts = 0  # failures it tried again after (566)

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
