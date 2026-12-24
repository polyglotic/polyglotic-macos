"""Close an opted-in feed after its queued and in-progress deliveries."""

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from threading import Lock, get_ident

from polyglotic_desktop.app.listening.caption_feed import CaptionSessionRecord
from polyglotic_desktop.core.learning.status_owner import NotAdmitted


class LearningDelivery:
    """The worker posts to the existing queued connection. Only its receiver
    retires the unit, after the whole answer including joins and callbacks.
    Keep the receiver and its event loop alive until drain completes.
    """

    def __init__(self, record: CaptionSessionRecord) -> None:
        self._record = record
        if not record.owners:
            raise ValueError("Learning delivery requires a status owner")
        self._thread = get_ident()
        self._lock = Lock()
        self._outstanding = 0
        self._closing = False
        self._done: Callable[[bool], None] | None = None
        self._draining = False

    def post[T](self, emit: Callable[[T], object], value: T) -> None:
        # Only queue the message under the lock. Never run learning here.
        with self._lock:
            if self._closing:
                raise NotAdmitted
            emit(value)
            self._outstanding += 1

    @contextmanager
    def receiving(self, *, queued: bool = True) -> Iterator[None]:
        if get_ident() != self._thread:
            raise NotAdmitted
        if not queued:
            with self._lock:
                if self._closing:
                    raise NotAdmitted
                self._outstanding += 1
        try:
            yield
        except Exception:
            self._record.learning_lost = True
            raise
        finally:
            with self._lock:
                self._outstanding -= 1
            self._finish()

    def drain(self, done: Callable[[bool], None]) -> None:
        """Seal ingress. True means all counts handed off to the open stores.
        The caller can then close those stores off the interface thread."""
        with self._lock:
            if get_ident() != self._thread or self._closing:
                raise NotAdmitted
            self._closing = True
            self._done = done
        self._finish()

    def dictionary_ready(self) -> None:
        if self._draining:
            return
        if not any(v.learning_failed for v in self._record.owners):
            self._record.count_waiting()
        self._finish()

    def _finish(self) -> None:
        done = self._done
        if done is None or self._outstanding or self._draining:
            return
        record = self._record
        owners = record.owners
        if record.pending and not any(v.learning_failed for v in owners):
            if not record.tools or not record.tools.ready:
                return  # The existing dictionary-ready notification resumes drain.
            record.count_waiting()
        self._draining = True
        self._done = None
        remaining = len(owners)

        def drained() -> None:
            nonlocal remaining
            remaining -= 1
            if not remaining:
                done(
                    not record.pending
                    and not record.learning_lost
                    and not any(v.learning_failed for v in owners)
                )

        for owner in owners:
            owner.drain_statuses(drained)
