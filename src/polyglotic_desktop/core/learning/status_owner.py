"""One owner thread and one exclusive Learning store per Vocabulary lifetime."""

from collections import deque
from collections.abc import Callable, Iterator
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from threading import Lock, get_ident

from polyglotic_desktop.core.learning.lookups import LookupCount
from polyglotic_desktop.core.learning.statuses import StatusRecord, StatusSource
from polyglotic_desktop.core.shared import EntryId, WordStatus
from polyglotic_desktop.ports.learning import (
    LearningStore,
    StatusBatch,
    StatusBatchResult,
    StoredLookups,
    StoredStatus,
    StoredStatusChange,
    StoredStatusEdit,
)

# Requests per pending transaction (0..2 occupied). Room for a click and
# an incoming batch. The producer retains any work refused at capacity.
_FOLLOWUPS = 2


class NotAdmitted(RuntimeError):
    """The caller still owns the request. No callback is owed."""


@dataclass
class _Undo:
    rows: dict[EntryId, tuple[StoredStatus, StoredLookups | None]]
    mark_at: datetime
    token: object = field(default_factory=object)


class StatusOwner:
    def __init__(
        self,
        store: LearningStore,
        post: Callable[[Callable[[], None]], None],
        statuses: dict[EntryId, StatusRecord],
        lookups: dict[EntryId, LookupCount],
        legacy: set[EntryId],
    ) -> None:
        self._store = store
        self._post_raw = post
        self._in_passive = False
        self._deferred_receipt: Callable[[], None] | None = None
        self._thread = get_ident()
        self._statuses = statuses
        self._lookups = lookups
        self._legacy = legacy
        self._undo: _Undo | None = None
        self.snapshot = Lock()
        self._busy = False
        self._ticket: object | None = None
        self._waiting: list[Callable[[], None]] = []
        self._idle_callbacks: deque[Callable[[], None]] = deque()
        self._blocked = False
        self._failed = False
        self._closing = False
        self._running_waiting = False
        self._turn = object()
        self._drained: Callable[[], None] | None = None
        self.last_error: type[Exception] | None = None

    def _post(self, receipt: Callable[[], None]) -> None:
        delivered = False

        def deliver() -> None:
            nonlocal delivered
            self._check_thread()
            if delivered:
                return
            delivered = True
            if self._in_passive:
                self._deferred_receipt = receipt
            else:
                receipt()

        self._post_raw(deliver)

    @property
    def failed(self) -> bool:
        """True once a terminal fault sealed this owner (distinct from normal drain)."""
        return self._failed

    @property
    def sealed(self) -> bool:
        """True once blocked or draining; further offers will never admit."""
        return self._blocked or self._closing

    def assert_owner_thread(self) -> None:
        """Raise NotAdmitted unless called on this owner's thread."""
        self._check_thread()

    def adopt_thread(self) -> None:
        """Transfer ownership from a loader thread before any batch begins."""
        if (
            self._busy
            or self._ticket is not None
            or self._waiting
            or self._in_passive
            or self._blocked
            or self._closing
        ):
            raise NotAdmitted
        self._thread = get_ident()

    def when_idle(self, action: Callable[[], None]) -> None:
        """Run `action` right after the active batch completes, or refuse if sealed."""
        self._check_thread()
        if self._blocked or self._closing:
            raise NotAdmitted
        if not self._busy:
            action()
        else:
            self._idle_callbacks.append(action)

    @contextmanager
    def passive(self) -> Iterator[None]:
        """Allow passive counting while idle or awaiting a disk ticket.

        Planning, installation, publication, accepted follow-ups, and other
        threads remain excluded. A receipt arriving mid-delivery waits until exit.
        """
        self._check_thread()
        if self._closing or self._blocked or self._in_passive:
            raise NotAdmitted
        deferred: Callable[[], None] | None = None
        guard = self.writing() if self._ticket is None else nullcontext()
        try:
            with guard:
                self._in_passive = True
                try:
                    yield
                except Exception:
                    self._blocked = self._failed = True
                    raise
                finally:
                    self._in_passive = False
                    deferred = self._deferred_receipt
                    self._deferred_receipt = None
        finally:
            if deferred is not None:
                deferred()

    def _check_thread(self) -> None:
        if get_ident() != self._thread:
            raise NotAdmitted

    def _begin(self) -> None:
        self._check_thread()
        if self._blocked or self._busy:
            raise NotAdmitted
        self._busy = True

    def _end(self) -> None:
        self._busy = False
        if self._drained is not None:
            drained, self._drained = self._drained, None
            self._blocked = True
            self._undo = None
            self._idle_callbacks.clear()
            drained()
        elif not self._blocked and not self._closing and self._idle_callbacks:
            callbacks = deque(self._idle_callbacks)
            self._idle_callbacks.clear()
            while callbacks and not (self._busy or self._blocked or self._closing):
                cb = callbacks.popleft()
                try:
                    cb()
                except Exception as error:  # noqa: BLE001 - finish remaining callbacks
                    self.last_error = type(error)
            if callbacks and not (self._blocked or self._closing):
                self._idle_callbacks = deque([*callbacks, *self._idle_callbacks])

    def drain(self, drained: Callable[[], None]) -> None:
        self._check_thread()
        if self._closing:
            raise NotAdmitted
        self._closing = True
        self._drained = drained
        if not self._busy:
            self._end()

    @contextmanager
    def writing(self) -> Iterator[None]:
        """Exclude competing commands throughout a synchronous mutation."""
        self._begin()
        try:
            yield
        except Exception:
            # A legacy write can have had partial effects.
            self._blocked = self._failed = True
            raise
        finally:
            self._end()

    def notify[T](self, listener: Callable[[T], None], value: T) -> None:
        try:
            listener(value)
        except Exception as error:  # noqa: BLE001 - finish all accepted callbacks
            self.last_error = type(error)

    def offer[T](
        self, prepare: Callable[[], Callable[[], T]], done: Callable[[T | None], None]
    ) -> None:
        """Capture immutable inputs now and evaluate them in arrival order."""

        def run() -> None:
            result = None
            if not self._blocked:
                try:
                    result = work()
                except Exception as error:  # noqa: BLE001 - seal partial writes and drain
                    self.last_error = type(error)
                    self._blocked = self._failed = True
            self.notify(done, result)

        self._check_thread()
        if self._ticket is None and not self._running_waiting:
            with self.writing():
                work = prepare()
                run()
        elif self._closing or self._blocked or len(self._waiting) >= _FOLLOWUPS:
            raise NotAdmitted
        else:
            ticket, turn, position = self._ticket, self._turn, len(self._waiting)
            work = prepare()
            # Reading a caller's sequence or clock can reenter the owner.
            if (
                self._closing
                or self._blocked
                or ticket is not self._ticket
                or turn is not self._turn
                or position != len(self._waiting)
            ):
                raise NotAdmitted
            self._waiting.append(run)

    def submit(
        self,
        plan: Callable[[], StatusBatch],
        publish: Callable[[StatusBatch], None],
        done: Callable[[StatusBatchResult], None],
        *,
        undo: bool = False,
    ) -> bool:
        self._begin()
        try:
            edits = plan()
            previous = None if undo else self._before(edits)
        except BaseException:
            self._end()
            raise
        if not edits:
            self._end()
            return False
        ticket = self._ticket = object()

        def finish(result: StatusBatchResult) -> None:
            self._check_thread()
            if self._ticket is not ticket:
                return
            self._ticket = None
            if result is StatusBatchResult.COMMITTED:
                self._install(edits)
                self._undo = previous
                publish(edits)
            elif result is StatusBatchResult.REJECTED and getattr(
                self._store, "status_writer_open", False
            ):
                # Transient BEGIN IMMEDIATE failure (e.g. SQLITE_BUSY); no edit ran.
                pass
            elif result is not StatusBatchResult.FAILED:
                self._blocked = self._failed = True
                self._undo = None
            self.notify(done, result)
            self._running_waiting = True
            try:
                while self._waiting:
                    request = self._waiting.pop(0)
                    self._turn = object()
                    request()
            finally:
                self._running_waiting = False
                self._end()

        try:
            self._store.submit_status_batch(edits, self._post, finish)
        except Exception:
            if self._ticket is not ticket:
                raise
            finish(StatusBatchResult.UNCERTAIN)
        return True

    @property
    def token(self) -> object | None:
        return self._undo.token if self._undo and not self._blocked else None

    def changed(self, key: EntryId, *, status: bool = False) -> None:
        # Invalidate on the write itself, including same-value writes.
        if self._undo and key in self._undo.rows:
            self._undo = None
        if status:
            self._legacy.discard(key)

    def cleared(self) -> None:
        self._undo = None
        self._legacy.clear()

    def already_marked(self, key: EntryId, status: WordStatus) -> bool:
        row = self._statuses.get(key)
        return (
            row is not None
            and row.source is StatusSource.LEARNER
            and row.status is status
            and key not in self._legacy
        )

    def _before(self, edits: StatusBatch) -> _Undo | None:
        if not edits:
            return None
        before = _Undo({}, max(edit.status.at for edit in edits))
        for edit in edits:
            key = EntryId(edit.status.entry_id)
            row = self._statuses.get(key)
            # Imported rows lose provenance on Undo; legacy learning saves spuriously.
            # Absent/estimated rows undo cleanly as learner rows with a fresh timestamp.
            if row is not None and (
                row.source is StatusSource.IMPORTED or key in self._legacy
            ):
                return None
            if row is None or row.at is None or row.source is StatusSource.ESTIMATED:
                prior = StoredStatus(
                    key, edit.history.before, StatusSource.LEARNER.value, edit.status.at
                )
            else:
                prior = StoredStatus(key, row.status.value, row.source.value, row.at)
            reset = edit.reset
            if (
                reset is not None
                and (prior_lookup := self._lookups.get(key)) is not None
            ):
                reset = replace(
                    reset, pinned_since_known=prior_lookup.pinned_since_known
                )
            before.rows[key] = prior, reset
        return before

    def inverse(self, token: object, at: datetime) -> StatusBatch:
        if self._undo is None or token is not self._undo.token:
            return ()
        mark_ms = self._undo.mark_at.replace(
            microsecond=(self._undo.mark_at.microsecond // 1000) * 1000
        )
        at_ms = at.replace(microsecond=(at.microsecond // 1000) * 1000)
        fresh_at = at if at_ms > mark_ms else mark_ms + timedelta(milliseconds=1)
        edits = []
        for key, (prior, count) in self._undo.rows.items():
            restored = StoredStatus(key, prior.status, prior.source, fresh_at)
            history = StoredStatusChange(
                key,
                self._statuses[key].status.value,
                prior.status,
                StatusSource.LEARNER.value,
                fresh_at,
            )
            edits.append(StoredStatusEdit(restored, count, history))
        return tuple(edits)

    def _install(self, edits: StatusBatch) -> None:
        statuses = {}
        lookups = {}
        for edit in edits:
            row = edit.status
            key = EntryId(row.entry_id)
            status = WordStatus(row.status)
            if status is WordStatus.LEARNING:
                self._legacy.add(key)
                status = WordStatus.NEW
            else:
                self._legacy.discard(key)
            statuses[key] = StatusRecord(status, StatusSource(row.source), row.at)
            if (count := edit.reset) is not None:
                lookups[key] = LookupCount(
                    count.pinned, count.hovered, count.last_at, count.pinned_since_known
                )
        with self.snapshot:
            self._lookups.update(lookups)
            self._statuses.update(statuses)
