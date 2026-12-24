"""Background worker queue and batched SQLite writer for History sessions."""

from __future__ import annotations

import queue
import threading
import time
from collections import deque
from collections.abc import Callable, Collection, Iterable
from concurrent.futures import Future
from contextlib import suppress
from datetime import UTC, datetime
from logging import getLogger
from typing import TYPE_CHECKING

from polyglotic_desktop.app.session_messages import (
    FINISHED_BATCH_WAIT_SECONDS,
    HISTORY_ENABLED_DEFAULT,
    SEARCH_INDEX_IDLE_SECONDS,
    WRITE_BATCH_LINES,
    WRITE_BATCH_WAIT_SECONDS,
    HistoryStore,
    SessionOp,
    _ChangeExisting,
    _ConfirmEnded,
    _Delete,
    _DeleteAll,
    _EditLine,
    _End,
    _Finished,
    _Flush,
    _ForgetHeard,
    _HeardWords,
    _LinkHeard,
    _LiveDiscardMark,
    _match_heard,
    _Pin,
    _RecentSessions,
    _ReplayLiveCaptions,
    _RetentionChange,
    _RetryDeletes,
    _stored,
    _Write,
)
from polyglotic_desktop.core.history import Retention
from polyglotic_desktop.core.listening.captions import CaptionUpdate, Clause
from polyglotic_desktop.ports.history import (
    HistoryDeleteError,
    LineRef,
    SessionHeader,
    SessionLine,
)

if TYPE_CHECKING:
    from polyglotic_desktop.app.session_marks import MarkOp, WorkerMarkTracker

log = getLogger(__name__)


class SessionRecorder:
    """The store, built and used on its own thread (`history-store`);
    every method here only enqueues, except the waits named as such."""

    def __init__(
        self,
        write: Callable[[SessionHeader, list[SessionLine]], None],
        *,
        enabled: bool = HISTORY_ENABLED_DEFAULT,
        store_factory: Callable[[], HistoryStore] | None = None,
        start_on_demand: bool = False,
        batch_clock: Callable[[], float] = time.monotonic,
        saved: Callable[[str], None] = lambda _session_id: None,
        failed: Callable[[], None] = lambda: None,
        discard_failed: Callable[[], None] = lambda: None,
        saved_words: Callable[[CaptionUpdate], Iterable[str]] = lambda _update: (),
    ) -> None:
        """`saved_words`: the learner's saved words in a finished caption,
        called on this worker only (so it must be thread-safe), for Words'
        "Heard in"; written with the line, never alone."""
        self.enabled = enabled
        self._saved_words = saved_words
        self.pinned_sessions: Callable[[], Collection[str]] | None = None
        self._write = write
        self._store_factory = store_factory
        self._batch_clock = batch_clock
        self._saved = saved
        self._failed = failed
        self._discard_failed = discard_failed
        self._has_pending_discards = threading.Event()
        self._discard_lock = threading.Lock()
        self._discard_requests: dict[str, _Delete] = {}
        self._urgent = threading.Event()
        self._queue_lock = threading.Lock()
        self._urgent_pending = 0
        self._commit_lock = threading.Lock()
        self._first_commits: dict[str, bool] = {}
        # This queue is unbounded by design: dropping a finished caption would
        # break History's durability promise.  SimpleQueue has the same FIFO
        # and blocking operations we use without Queue's unused task-counting
        # condition lock on every caption arriving on the interface thread.
        self._queue: queue.SimpleQueue[SessionOp] = queue.SimpleQueue()
        self._closed = False
        self._thread = None if start_on_demand else self._start_worker()

    def _start_worker(self) -> threading.Thread:
        worker = threading.Thread(target=self._run, name="history-store", daemon=True)
        worker.start()
        return worker

    def _enqueue(self, item: SessionOp) -> None:
        # No caller can start a second worker or queue behind the close sentinel.
        with self._queue_lock:
            if self._closed:
                # Finishing a pending Keep on close can still update Settings and Home.
                if isinstance(item, _RecentSessions):
                    item.result.cancel()
                elif isinstance(item, _RetentionChange):
                    item.done.set()
                elif item is not None:
                    raise RuntimeError("History recorder is closed")
                return
            if item is None:
                self._closed = True
                if self._thread is None:
                    return
            elif self._thread is None:
                self._thread = self._start_worker()

            self._track_pending(item)
            self._queue.put_nowait(item)
            if not isinstance(item, _Finished):
                self._urgent_pending += 1
            elif self._queue.qsize() < WRITE_BATCH_LINES:
                return
            self._urgent.set()

    def _track_pending(self, item: SessionOp) -> None:
        if isinstance(item, _Finished):
            if item.number == 1:
                self._set_first_commit(item.header.id, True)
        elif isinstance(item, _Write):
            if not item.lines or any(line.number == 1 for line in item.lines):
                self._set_first_commit(item.header.id, True)
        elif isinstance(item, _ReplayLiveCaptions):
            if any(line.number == 1 for line in item.captions):
                self._set_first_commit(item.captions[0].header.id, True)
        elif isinstance(item, _Delete):
            self._set_first_commit(item.session_id, None)
            with self._discard_lock:
                if previous := self._discard_requests.get(item.session_id):
                    previous.superseded.set()
                self._discard_requests[item.session_id] = item

    def _finish_urgent(self) -> None:
        with self._queue_lock:
            if self._urgent_pending > 0:
                self._urgent_pending -= 1
            if self._urgent_pending == 0:
                self._urgent.clear()

    def _set_first_commit(self, session_id: str, state: bool | None) -> None:
        with self._commit_lock:
            if state is True:
                self._first_commits.setdefault(session_id, True)
            elif state is False:
                self._first_commits[session_id] = False
            elif self._first_commits.get(session_id):
                del self._first_commits[session_id]

    def first_commit_pending(self, session_id: str) -> bool:
        """Whether `session_id`'s first queued write has not yet finished."""
        with self._commit_lock:
            return self._first_commits.get(session_id, False)

    def finished(self, header: SessionHeader, line: SessionLine) -> None:
        """One finished line of a session, written soon on the worker."""
        self.write(header, [line])

    def finished_caption(
        self,
        header: SessionHeader,
        number: int,
        at: datetime,
        update: CaptionUpdate,
        clock_origin: float,
        by_you: bool,
        *,
        heard_words: _HeardWords | None = None,
        held: list[_Finished] | None = None,
    ) -> None:
        """Queue an immutable caption snapshot; join it on the worker."""
        if not self.enabled:
            return
        # The records and tuples are immutable. Copy only each caller-owned map.
        clauses = tuple(
            Clause(c.original, dict(c.translations), dict(c.links), dict(c.written_in),
                   c.words, c.original_continues, c.translations_continued)
            for c in update.clauses
        )  # fmt: skip
        snapshot = CaptionUpdate(
            update.caption_id, update.source_id, update.kind, clauses,
            update.language, update.languages_heard, update.replaces,
            update.reason, update.processing_ms, update.times,
            update.established, update.respoken, update.continues,
            update.display_member,
        )  # fmt: skip
        item = _Finished(
            header, number, at, snapshot, clock_origin, by_you, heard_words
        )
        if held is None:
            self._enqueue(item)
        else:
            held.append(item)

    def resume_captions(self, held: list[_Finished]) -> None:
        for item in held:
            self._enqueue(item)
        if held:
            self._urgent.set()

    def replay_live_captions(self, held: list[_Finished]) -> Future[bool]:
        saved: Future[bool] = Future()
        if held:
            self._enqueue(_ReplayLiveCaptions(tuple(held), saved))
        else:
            saved.set_result(True)
        return saved

    def link_heard(
        self, session_id: str, number: int, heard_words: _HeardWords
    ) -> None:
        if self.enabled:
            self._enqueue(_LinkHeard(session_id, number, heard_words))

    def queue_mark(self, op: MarkOp) -> None:
        """Queue a mark write, removal, or word-mark match for the History worker."""
        if self.enabled:
            self._enqueue(op)

    def forget_heard(self, word_id: str) -> None:
        """Delete heard_in links for an unsaved word even if recording is off."""
        if self._store_factory is not None:
            self._enqueue(_ForgetHeard(word_id))

    def write(self, header: SessionHeader, lines: list[SessionLine]) -> None:
        """A session's lines, queued for the storage worker."""
        if self.enabled:
            self._enqueue(_Write(header, lines))

    def header(self, header: SessionHeader) -> None:
        """Persist a header without text."""
        self.write(header, [])

    def end(self, session_id: str, ended_at: str) -> None:
        """A session's end time."""
        if self.enabled:
            self._enqueue(_End(session_id, ended_at))

    def pin(self, session_id: str) -> Future[bool]:
        result: Future[bool] = Future()
        self._enqueue(_Pin(session_id, result))
        return result

    def mark_live_discard(self, session_id: str, pending: bool) -> Future[bool]:
        result: Future[bool] = Future()
        self._enqueue(_LiveDiscardMark(session_id, pending, result))
        return result

    def delete(
        self,
        session_id: str,
        *,
        discard_audio: Callable[[], None] | None = None,
        only_unkept: bool = True,
    ) -> None:
        """Delete on the storage thread before starting recorded-audio cleanup."""
        if self.enabled:
            self._enqueue(_Delete(session_id, discard_audio, only_unkept=only_unkept))

    def supersede_discard(self, session_id: str) -> None:
        """A newer reversible Delete takes over the same session."""
        with self._discard_lock:
            if previous := self._discard_requests.pop(session_id, None):
                previous.superseded.set()

    def _clear_discard(self, request: _Delete) -> None:
        with self._discard_lock:
            if self._discard_requests.get(request.session_id) is request:
                del self._discard_requests[request.session_id]

    def retry_discards(self) -> None:
        if self._has_pending_discards.is_set():
            self._has_pending_discards.clear()
            self._enqueue(_RetryDeletes())

    def retry_discards_before_quit(self) -> Future[bool] | None:
        """Recheck any in-flight discard before the interface closes."""
        with self._discard_lock:
            if not self._discard_requests:
                return None
        checked: Future[bool] = Future()
        self._enqueue(_RetryDeletes(checked))
        return checked

    def flush(self, timeout: float = 5.0) -> bool:
        """Wait for the worker to handle everything enqueued before this call."""
        try:
            self.flushed().result(timeout)
        except TimeoutError:
            return False
        return True

    def flushed(self) -> Future[None]:
        done: Future[None] = Future()
        self._enqueue(_Flush(done))
        return done

    def edit_line(self, ref: LineRef, text: tuple[str, str] | None) -> None:
        """Queue the correction behind the finished line's own write."""
        if self.enabled:
            self._enqueue(_EditLine(ref, text, datetime.now(UTC).isoformat()))

    def confirm_ended(
        self,
        sessions: dict[str, tuple[str, int]],
        complete: Future[dict[str, tuple[str, int]]],
    ) -> None:
        """Acknowledge each source whose writes and ending succeeded."""
        self._enqueue(_ConfirmEnded(sessions, complete))

    def set_retention(self, rules: Retention) -> None:
        """Apply a learner's changed retention choice on the storage thread."""
        self.queue_retention(rules).wait(5)

    def queue_retention(self, rules: Retention) -> threading.Event:
        """Queue changed rules without holding up the interface thread."""
        done = threading.Event()
        self._enqueue(_RetentionChange(rules, done))
        return done

    def keep_existing(self) -> Future[bool]:
        """Queue one archive-wide transaction behind all earlier writes."""
        return self._change_existing(_ChangeExisting(keep=True))

    def delete_existing(
        self,
        discard_audio: Callable[[tuple[str, ...]], None] | None = None,
        *,
        next_rules: Retention | None = None,
    ) -> Future[bool]:
        """Queue one archive-wide deletion behind all earlier writes."""
        return self._change_existing(_ChangeExisting(False, discard_audio, next_rules))

    def _change_existing(self, request: _ChangeExisting) -> Future[bool]:
        self._enqueue(request)
        return request.result

    def delete_all(
        self,
        recording_ids: tuple[str, ...],
        discard_audio: Callable[[tuple[str, ...]], None],
    ) -> Future[bool]:
        result: Future[bool] = Future()
        self._enqueue(_DeleteAll(recording_ids, discard_audio, result))
        return result

    def recent_sessions(self, limit: int) -> Future[tuple[SessionHeader, ...]]:
        """Read up to `limit` newest session headers on the history worker thread."""
        result: Future[tuple[SessionHeader, ...]] = Future()
        if not self.enabled or limit <= 0:
            result.set_result(())
            return result
        self._enqueue(_RecentSessions(limit, result))
        return result

    def close(self) -> None:
        self._enqueue(None)
        if self._thread is not None:
            self._thread.join()

    def _pack_finished(
        self,
        header: SessionHeader,
        captions: Iterable[_Finished],
        saved: Future[bool] | None = None,
    ) -> _Write:
        writes = [_stored(caption, self._saved_words) for caption in captions]
        return _Write(
            header,
            [line for write in writes for line in write.lines],
            [link for write in writes for link in write.heard],
            saved=saved,
        )

    def _collect_finished_batch(
        self, first: _Finished, taken: deque[SessionOp]
    ) -> _Write:
        """Batch queued finished captions off the live path without per-caption wakeups."""
        batch, limit = [first], WRITE_BATCH_LINES
        if (
            not taken
            and FINISHED_BATCH_WAIT_SECONDS > 0
            and self._queue.qsize() < limit - 1
        ):
            self._urgent.wait(FINISHED_BATCH_WAIT_SECONDS)
        while len(batch) < limit:
            try:
                following = taken.popleft() if taken else self._queue.get_nowait()
            except queue.Empty:
                break
            if isinstance(following, _Finished) and following.header == first.header:
                batch.append(following)
            else:
                taken.appendleft(following)
                break
        if self._urgent_pending == 0 and self._queue.qsize() < limit:
            with self._queue_lock:
                if self._urgent_pending == 0 and self._queue.qsize() < limit:
                    self._urgent.clear()
        return self._pack_finished(first.header, batch)

    def _coalesce_write(
        self, item: _Write, taken: deque[SessionOp]
    ) -> tuple[list[SessionLine], list[tuple[str, int]]]:
        lines, heard = list(item.lines), list(item.heard)
        deadline = self._batch_clock() + WRITE_BATCH_WAIT_SECONDS
        while item.saved is None and len(lines) < WRITE_BATCH_LINES:
            if (remaining := deadline - self._batch_clock()) <= 0:
                break
            try:
                following = self._queue.get(timeout=remaining)
            except queue.Empty:
                break
            if (
                isinstance(following, (_Finished, _Write))
                and following.header == item.header
            ):
                if isinstance(following, _Finished):
                    following = _stored(following, self._saved_words)
                else:
                    self._finish_urgent()
                lines.extend(following.lines)
                heard.extend(following.heard)
            else:
                taken.append(following)
                break
        return lines, heard

    def _discard_session(
        self,
        store: HistoryStore | None,
        item: _Delete,
        pending: dict[str, _Delete],
        *,
        retry: bool = False,
    ) -> None:
        session_id = item.session_id
        try:
            active = not item.superseded.is_set()
            if store is None and self._store_factory is not None and active:
                raise HistoryDeleteError("History archive is unavailable")
            committed = bool(
                store is not None
                and active
                and store.discard_session(
                    session_id,
                    discard_audio=item.discard_audio is not None,
                    still_requested=lambda: not item.superseded.is_set(),
                    require_session=retry and item.only_unkept,
                    only_unkept=item.only_unkept,
                )
            )
        except HistoryDeleteError:
            if pending.get(session_id) is not item:
                pending[session_id] = item
                self._discard_failed()
                log.warning("History could not complete session deletion")
            self._has_pending_discards.set()
        else:
            pending.pop(session_id, None)
            self._clear_discard(item)
            if committed:
                self._saved(session_id)
                if item.discard_audio is not None:
                    item.discard_audio()

    def _apply_bulk_change(
        self,
        store: HistoryStore | None,
        item: _ChangeExisting | _DeleteAll,
        retention: Retention | None,
        failed: set[str],
        unrecovered: set[str],
        marks: WorkerMarkTracker,
        pending: dict[str, _Delete],
    ) -> Retention | None:
        if not item.result.set_running_or_notify_cancel():
            return retention
        try:
            if isinstance(item, _ChangeExisting) and item.keep:
                succeeded = bool(store is not None and store.set_all_sessions_kept())
            else:
                if store is None:
                    raise RuntimeError("History archive is unavailable")
                if isinstance(item, _DeleteAll):
                    sessions = store.delete_all(recording_ids=item.recording_ids)
                    item.discard_audio(sessions)
                    store.complete_audio_deletions(sessions)
                else:
                    pinned = self.pinned_sessions() if self.pinned_sessions else ()
                    sessions = store.delete_unkept_sessions(
                        discard_audio=item.discard_audio is not None, pinned=pinned
                    )
                    if item.next_rules is not None:
                        retention = item.next_rules
                        store.set_retention(retention)
                    if sessions and item.discard_audio is not None:
                        try:
                            item.discard_audio(sessions)
                            store.complete_audio_deletions(sessions)
                        except Exception:  # noqa: BLE001 - the committed journal owns cleanup
                            log.warning(
                                "History recording deletion will retry at the next launch"
                            )
                succeeded = True
        except Exception as error:  # noqa: BLE001 - settle the request and leave durable deletion to retry
            item.result.set_exception(error)
        else:
            if succeeded and (isinstance(item, _DeleteAll) or item.keep):
                # A later explicit Keep includes these rows; Delete all owns its durable intent.
                for queued in pending.values():
                    self._clear_discard(queued)
                pending.clear()
                self._has_pending_discards.clear()
            item.result.set_result(succeeded)
        finally:
            if isinstance(item, _DeleteAll):
                failed.clear()
                marks.clear()
                unrecovered.clear()
        return retention

    def _run(self) -> None:
        from polyglotic_desktop.app.session_marks import (
            MARK_OPS,
            RemoveMarkOp,
            WorkerMarkTracker,
        )

        factory = self._store_factory
        store: HistoryStore | None = None
        retention: Retention | None = None
        backlog = False
        failed_sessions: set[str] = set()
        unrecovered_failures: set[str] = set()
        pending_discards: dict[str, _Delete] = {}
        marks = WorkerMarkTracker()

        def open_store() -> None:
            nonlocal store, backlog
            if factory is None or store is not None:
                return
            try:
                opened = factory()
            except OSError:
                return
            if retention is not None:
                opened.set_retention(retention)
            store, backlog = opened, True

        def report_failure(session_id: str, *, retryable: bool = False) -> None:
            if session_id not in failed_sessions:
                failed_sessions.add(session_id)
                self._failed()
            if not retryable:
                unrecovered_failures.add(session_id)
            log.warning("History could not finish saving a session")

        def retry_discards() -> None:
            for pending in tuple(pending_discards.values()):
                self._discard_session(store, pending, pending_discards, retry=True)

        taken: deque[SessionOp] = deque()  # taken while batching, not yet done
        open_store()
        while True:
            if taken:
                item = taken.popleft()
            else:
                try:
                    item = self._queue.get(
                        timeout=SEARCH_INDEX_IDLE_SECONDS if backlog else None
                    )
                except queue.Empty:
                    if store is not None:
                        try:
                            backlog = store.index_search_chunk()
                        except OSError:
                            log.warning(
                                "History search indexing will retry after another save"
                            )
                            backlog = False
                    continue
            if item is None:
                if pending_discards:
                    open_store()
                    retry_discards()
                break
            batched_finished = False
            if isinstance(item, _Finished):
                item, batched_finished = self._collect_finished_batch(item, taken), True
            else:
                self._finish_urgent()
            if isinstance(item, _ReplayLiveCaptions):
                item = self._pack_finished(
                    item.captions[-1].header, item.captions, item.saved
                )
            if not isinstance(item, (_Flush, _ConfirmEnded, _RetentionChange)):
                open_store()
            if isinstance(item, _LinkHeard):
                links = _match_heard(item.number, item.heard_words)
                if links and store is not None:
                    try:
                        store.add_heard(item.session_id, links)
                    except OSError:
                        log.warning(
                            "History could not link a line to saved words",
                            exc_info=True,
                        )
            elif isinstance(item, MARK_OPS):
                if store is not None:
                    marks.apply(
                        item,
                        store.add_mark,
                        store.remove_mark,
                        self._saved,
                        report_failure,
                    )
                elif isinstance(item, RemoveMarkOp):
                    marks.discard_pending(item.kind, item.saved_id)
            elif isinstance(item, _ForgetHeard):
                if store is not None:
                    try:
                        store.delete_heard(item.word_id)
                    except OSError:
                        log.warning(
                            "History could not delete heard-in links", exc_info=True
                        )
            elif isinstance(item, _Write):
                lines, heard = (
                    (list(item.lines), list(item.heard))
                    if batched_finished
                    else self._coalesce_write(item, taken)
                )
                saved = committed = False
                try:
                    if factory is None:
                        self._write(item.header, lines)
                        saved = committed = True
                    elif store is None:
                        report_failure(item.header.id, retryable=item.saved is not None)
                    elif not lines:
                        store.add_session(item.header)
                        committed = True
                    elif store.add_lines(item.header, lines, heard):
                        saved = committed = backlog = True
                        self._set_first_commit(item.header.id, False)
                        marks.record_lines(item.header.id, lines, store.add_mark)
                        self._saved(item.header.id)
                except OSError:
                    report_failure(item.header.id, retryable=item.saved is not None)
                finally:
                    self._set_first_commit(item.header.id, False if committed else None)
                if item.saved is not None:
                    if saved and item.header.id not in unrecovered_failures:
                        failed_sessions.discard(item.header.id)
                    item.saved.set_result(saved)
            elif isinstance(item, _End):
                if store is not None:
                    try:
                        marks.end_session(item.session_id, store.add_mark)
                        store.end_session(item.session_id, item.ended_at)
                    except OSError:
                        report_failure(item.session_id)
                else:
                    marks.end_session(item.session_id, None)
                    if factory is not None:
                        report_failure(item.session_id)
            elif isinstance(item, _Pin):
                kept = False
                if store is not None:
                    with suppress(OSError):
                        kept = store.set_session_kept(item.session_id)
                item.result.set_result(kept)
            elif isinstance(item, _LiveDiscardMark):
                marked = False
                if store is not None:
                    with suppress(OSError):
                        store.set_live_discard(item.session_id, item.pending)
                        marked = True
                item.result.set_result(marked)
            elif isinstance(item, _ConfirmEnded):
                item.complete.set_result(
                    {
                        source: value
                        for source, value in item.sessions.items()
                        if value[0] not in failed_sessions
                    }
                )
                # An earlier queued save may have shown only some of the ends.
                for session_id, _ in item.sessions.values():
                    self._saved(session_id)
                    failed_sessions.discard(session_id)
                    unrecovered_failures.discard(session_id)
            elif isinstance(item, _EditLine):
                if store is None:
                    report_failure(item.ref.session_id)
                    continue
                try:
                    session, line = item.ref.session_id, item.ref.line_number
                    if item.text is None:
                        store.restore_line(session, line)
                    else:
                        store.edit_line(session, line, *item.text, item.at)
                except OSError:
                    report_failure(item.ref.session_id)
            elif isinstance(item, _RecentSessions):
                headers: tuple[SessionHeader, ...] = ()
                if store is not None:
                    with suppress(OSError):
                        # Home can retry on the next save. Keep processing queued writes.
                        headers = tuple(store.list_sessions(limit=item.limit))
                if not item.result.done():
                    item.result.set_result(headers)
            elif isinstance(item, _Delete):
                self._discard_session(store, item, pending_discards)
            elif isinstance(item, _RetryDeletes):
                retry_discards()
                if item.checked is not None:
                    with self._discard_lock:
                        resolved = not self._discard_requests
                    item.checked.set_result(resolved)
            elif isinstance(item, _RetentionChange):
                retention = item.rules
                if store is not None:
                    store.set_retention(retention)
                item.done.set()
            elif isinstance(item, (_ChangeExisting, _DeleteAll)):
                retention = self._apply_bulk_change(
                    store,
                    item,
                    retention,
                    failed_sessions,
                    unrecovered_failures,
                    marks,
                    pending_discards,
                )
            else:
                item.done.set_result(None)
        if store is not None:
            store.close()


def sqlite_recorder(
    store_factory: Callable[[], HistoryStore],
    *,
    enabled: bool,
    start_on_demand: bool = False,
    saved: Callable[[str], None] = lambda _session_id: None,
    failed: Callable[[], None] = lambda: None,
    discard_failed: Callable[[], None] = lambda: None,
    saved_words: Callable[[CaptionUpdate], Iterable[str]] = lambda _update: (),
) -> SessionRecorder:
    """Build the injected history store on the worker; off builds nothing."""
    return SessionRecorder(
        lambda _header, _lines: None,
        enabled=enabled,
        store_factory=store_factory if enabled else None,
        start_on_demand=start_on_demand if enabled else True,
        saved=saved,
        failed=failed,
        discard_failed=discard_failed,
        saved_words=saved_words,
    )
