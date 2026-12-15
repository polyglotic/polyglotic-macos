"""History's live side: each source's finished captions become a session.

`SessionRecorder` owns the store on its worker thread and writes in batches;
the interface thread only enqueues. The microphone is an ordinary source.
"""

from __future__ import annotations

import json
import queue
import threading
import time
import uuid
from collections import deque
from collections.abc import Callable, Collection, Iterable
from concurrent.futures import Future
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from functools import partial
from logging import getLogger
from typing import TYPE_CHECKING, Protocol
from weakref import WeakValueDictionary

from polyglotic_desktop.core.history import (
    AppCategory,
    AppFacts,
    KeepFor,
    Retention,
    SourceFacts,
)
from polyglotic_desktop.core.listening.captions import CaptionUpdate, Clause
from polyglotic_desktop.core.listening.sources import DICTATION, MIC, SourceId
from polyglotic_desktop.ports.capture import PlayingApp, SourceCategory
from polyglotic_desktop.ports.clips import InterruptedRecording, RecoveryChoice
from polyglotic_desktop.ports.history import (
    HistoryDeleteError,
    LineRef,
    SessionHeader,
    SessionLine,
    SessionMark,
    SessionRecording,
)

if TYPE_CHECKING:
    from polyglotic_desktop.app.session_marks import MarkOp

log = getLogger(__name__)

HISTORY_ENABLED_DEFAULT = False
WRITE_BATCH_LINES = 50
"""Most lines in one write: 50 (range 1-500), so lines that queue up while
the disk is slow share a commit instead of one each."""
WRITE_BATCH_WAIT_SECONDS = 0.005
"""Worker batching wait: 5 ms (range 0-20 ms), keeping its Python and SQLite
work out of a caption's live path while adding imperceptible persistence delay."""
FINISHED_BATCH_WAIT_SECONDS = 0.020
"""Live-caption batching wait: 20 ms (range 0-20 ms), keeping finished-caption
serialization and SQLite commits off the live caption paint path while urgent
ops (flush, end, close, edit, delete) wake the worker immediately."""
SEARCH_INDEX_IDLE_SECONDS = 0.1
"""Index idle wait: 0.1 seconds (range 0.05-5 s), keeping indexing off a held
write while making newly searchable history fast to index."""
TICK_SECONDS = 5.0
"""How often `main` asks the archive to run due work: 5 seconds."""


def history_enabled(settings: object) -> bool:
    """Read the hidden switch defensively; absent and non-bools are off."""
    if not isinstance(settings, dict):
        return HISTORY_ENABLED_DEFAULT
    value = settings.get("history_enabled", HISTORY_ENABLED_DEFAULT)
    return value if isinstance(value, bool) else HISTORY_ENABLED_DEFAULT


@dataclass(slots=True)
class _Write:
    header: SessionHeader
    lines: list[SessionLine]
    heard: list[tuple[str, int]] = field(default_factory=list)
    """(saved word, line number): Words' "Heard in" links for these lines."""
    saved: Future[bool] | None = None


class _HeardWords(Protocol):
    """Already-split words and immutable matcher carried to History's worker."""

    def saved_word_ids(self) -> Iterable[str]: ...


@dataclass(slots=True)
class _Finished:
    """An immutable caption snapshot whose joining is deferred to the worker."""

    header: SessionHeader
    number: int
    at: datetime
    update: CaptionUpdate
    clock_origin: float
    by_you: bool
    heard_words: _HeardWords | None = None


@dataclass(slots=True)
class _LinkHeard:
    session_id: str
    number: int
    heard_words: _HeardWords


@dataclass(slots=True)
class _ForgetHeard:
    word_id: str


@dataclass(slots=True)
class _End:
    session_id: str
    ended_at: str


@dataclass(slots=True)
class _Pin:
    session_id: str
    result: Future[bool]


@dataclass(slots=True)
class _LiveDiscardMark:
    session_id: str
    pending: bool
    result: Future[bool]


@dataclass(slots=True)
class LiveDiscard:
    session_id: str
    captions: list[_Finished] = field(default_factory=list)
    undo: Future[bool] | None = None


@dataclass(slots=True)
class _ReplayLiveCaptions:
    captions: tuple[_Finished, ...]
    saved: Future[bool]


@dataclass(slots=True)
class _Delete:
    session_id: str
    discard_audio: Callable[[], None] | None
    only_unkept: bool = True
    superseded: threading.Event = field(default_factory=threading.Event)


@dataclass(slots=True)
class _RetryDeletes:
    checked: Future[bool] | None = None


@dataclass(slots=True)
class _RetentionChange:
    rules: Retention
    done: threading.Event


@dataclass(slots=True)
class _ChangeExisting:
    keep: bool
    discard_audio: Callable[[tuple[str, ...]], None] | None = None
    next_rules: Retention | None = None
    result: Future[bool] = field(default_factory=Future)


@dataclass(slots=True)
class _DeleteAll:
    recording_ids: tuple[str, ...]
    discard_audio: Callable[[tuple[str, ...]], None]
    result: Future[bool]


@dataclass(slots=True)
class _Flush:
    done: Future[None]


@dataclass(slots=True)
class _ConfirmEnded:
    sessions: dict[str, tuple[str, int]]
    complete: Future[dict[str, tuple[str, int]]]


@dataclass(slots=True)
class _LatestSession:
    result: Future[SessionHeader | None]


@dataclass(slots=True)
class _RecentSessions:
    limit: int
    result: Future[tuple[SessionHeader, ...]]


@dataclass(frozen=True, slots=True)
class _EditLine:
    ref: LineRef
    text: tuple[str, str] | None
    at: str


type _Op = (
    _Write
    | _Finished
    | _LinkHeard
    | "MarkOp"
    | _ForgetHeard
    | _ReplayLiveCaptions
    | _End
    | _Pin
    | _LiveDiscardMark
    | _Delete
    | _RetryDeletes
    | _RetentionChange
    | _ChangeExisting
    | _DeleteAll
    | _Flush
    | _ConfirmEnded
    | _LatestSession
    | _RecentSessions
    | _EditLine
    | None
)


def _match_heard(
    number: int,
    heard_words: _HeardWords | None,
    fallback: Callable[[], Iterable[str]] | None = None,
) -> list[tuple[str, int]]:
    """Saved words in one caption, found on History's worker; a failing lookup
    loses the links, never the line."""
    try:
        if heard_words is not None:
            ids = heard_words.saved_word_ids()
        elif fallback is not None:
            ids = fallback()
        else:
            return []
        found = dict.fromkeys(ids)
    except Exception:
        log.warning("History could not link a line to saved words", exc_info=True)
        return []
    return [(word_id, number) for word_id in found]


def _heard(
    finished: _Finished, saved_words: Callable[[CaptionUpdate], Iterable[str]]
) -> list[tuple[str, int]]:
    return _match_heard(
        finished.number,
        finished.heard_words,
        lambda: saved_words(finished.update),
    )


def _stored(
    finished: _Finished,
    saved_words: Callable[[CaptionUpdate], Iterable[str]] = lambda _update: (),
) -> _Write:
    """Do the representation work that SQLite needs, off the live path."""
    update = finished.update
    originals: list[str] = []
    translations: list[str] = []
    words: list[dict[str, object]] = []
    links: list[dict[str, object]] = []
    original_offset = translation_offset = 0
    for clause in update.clauses:
        translation = next(iter(clause.translations.values()), "")
        target = next(iter(clause.translations), None)
        originals.append(clause.original)
        translations.append(translation)
        words.extend(
            {
                "original": [
                    word.original[0] + original_offset,
                    word.original[1] + original_offset,
                ],
                "start_ms": round((word.start - finished.clock_origin) * 1000),
                "end_ms": round((word.end - finished.clock_origin) * 1000),
            }
            for word in clause.words
        )
        if target is not None:
            links.extend(
                {
                    "original": [
                        link.original[0] + original_offset,
                        link.original[1] + original_offset,
                    ],
                    "translation": [
                        link.translation[0] + translation_offset,
                        link.translation[1] + translation_offset,
                    ],
                    "key": link.key,
                    "confidence": link.confidence,
                }
                for link in clause.links.get(target, ())
            )
        original_offset += len(clause.original)
        translation_offset += len(translation)
    times = update.times
    return _Write(
        finished.header,
        [
            SessionLine(
                finished.header.id,
                finished.number,
                finished.at.isoformat(),
                "".join(originals),
                "".join(translations),
                spoken_language=str(update.language or ""),
                by_you=finished.by_you,
                source_id=str(update.source_id),
                start_ms=(
                    round((times.speech_start - finished.clock_origin) * 1000)
                    if times
                    else None
                ),
                end_ms=(
                    round((times.speech_end - finished.clock_origin) * 1000)
                    if times
                    else None
                ),
                words_json=json.dumps(words, separators=(",", ":")) if words else "[]",
                links_json=json.dumps(links, separators=(",", ":")) if links else "[]",
            )
        ],
        _heard(finished, saved_words),
    )


@dataclass(frozen=True, slots=True)
class FinishedHistorySession:
    """The local facts the end card needs after a listening session."""

    excluded_sources: frozenset[str]
    complete: Future[dict[str, tuple[str, int]]]
    session_ids: tuple[str, ...]
    source_sessions: dict[str, str]
    started_at: datetime | None
    ended_at: datetime


class _Store(Protocol):
    def add_session(self, header: SessionHeader) -> None: ...
    def add_lines(
        self,
        header: SessionHeader,
        lines: Iterable[SessionLine],
        heard: Iterable[tuple[str, int]] = (),
    ) -> bool: ...
    def add_heard(self, session_id: str, heard: Iterable[tuple[str, int]]) -> None: ...
    def add_mark(self, mark: SessionMark) -> None: ...
    def remove_mark(self, kind: str, saved_id: str) -> bool: ...
    def delete_heard(self, word_id: str) -> None: ...
    def end_session(self, session_id: str, ended_at: str) -> None: ...
    def edit_line(
        self,
        session_id: str,
        line: int,
        original: str,
        translation: str,
        edited_at: str,
    ) -> None: ...
    def restore_line(self, session_id: str, line: int) -> None: ...
    def set_session_kept(self, session_id: str) -> bool: ...
    def set_live_discard(self, session_id: str, pending: bool) -> None: ...
    def discard_session(
        self,
        session_id: str,
        *,
        discard_audio: bool,
        still_requested: Callable[[], bool],
        require_session: bool,
        only_unkept: bool = False,
    ) -> bool: ...
    def set_retention(self, rules: Retention, now: datetime) -> None: ...
    def set_all_sessions_kept(self) -> bool: ...
    def delete_unkept_sessions(
        self, *, discard_audio: bool = True
    ) -> tuple[str, ...]: ...
    def delete_all(
        self, *, recording_ids: tuple[str, ...] | None = None
    ) -> tuple[str, ...]: ...
    def complete_audio_deletions(self, session_ids: tuple[str, ...]) -> None: ...
    def close(self) -> None: ...
    def index_search_chunk(self) -> bool: ...


class RecoveryHistory(Protocol):
    rules: Retention

    def get_session(self, session_id: str) -> SessionHeader | None: ...
    def add_session(self, header: SessionHeader) -> None: ...
    def end_session(self, session_id: str, ended_at: str) -> None: ...
    def delete_session(
        self, session_id: str, *, discard_audio: bool = False
    ) -> None: ...


def recover_interrupted_recording(
    history: RecoveryHistory,
    recording: InterruptedRecording,
    *,
    recovered_sessions: Collection[str] = (),
) -> RecoveryChoice:
    """Reconcile a playable interrupted recording before sealing its sidecar."""
    existing = history.get_session(recording.session)
    already_ended = (
        existing is not None
        and existing.ended_at is not None
        and recording.session not in recovered_sessions
    )
    if existing is not None and (already_ended or existing.keep):
        return RecoveryChoice.KEEP
    if history.rules.keep_for is KeepFor.NEVER or history.rules.never_from(
        (recording.source, recording.label)
    ):
        try:
            history.delete_session(recording.session, discard_audio=True)
        except HistoryDeleteError:
            log.warning("History recording discard will retry at the next launch")
            return RecoveryChoice.RETRY
        return RecoveryChoice.DISCARD
    if not history.rules.writes_new_sessions():
        return RecoveryChoice.RETRY
    ended_at = recording.ended_at.isoformat()
    if existing is not None:
        if existing.ended_at is None:
            history.end_session(recording.session, ended_at)
    else:
        origin = recording.clock_origin.isoformat()
        history.add_session(
            SessionHeader(
                recording.session,
                origin,
                ended_at,
                AppCategory.OTHER.value,
                recording.source,
                "",
                "",
                "",
                False,
                clock_origin_at=origin,
            )
        )
        if history.get_session(recording.session) is None:
            return RecoveryChoice.RETRY
    return RecoveryChoice.KEEP


class SessionRecorder:
    """The store, built and used on its own thread (`history-store`);
    every method here only enqueues, except the waits named as such."""

    def __init__(
        self,
        write: Callable[[SessionHeader, list[SessionLine]], None],
        *,
        enabled: bool = HISTORY_ENABLED_DEFAULT,
        store_factory: Callable[[], _Store] | None = None,
        clock: Callable[[], datetime] | None = None,
        batch_clock: Callable[[], float] = time.monotonic,
        saved: Callable[[str], None] = lambda _session_id: None,
        failed: Callable[[], None] = lambda: None,
        discard_failed: Callable[[], None] = lambda: None,
        saved_words: Callable[[CaptionUpdate], Iterable[str]] = lambda _update: (),
    ) -> None:
        """`saved_words`: the learner's saved words in a finished caption,
        called on this worker only (so it must be thread-safe), for Words'
        "Heard in" (DECISIONS #348); written with the line, never alone."""
        self.enabled = enabled
        self._saved_words = saved_words
        self._write = write
        self._store_factory = store_factory
        self._clock = clock
        self._batch_clock = batch_clock
        self._saved = saved
        self._failed = failed
        self._discard_failed = discard_failed
        self._has_pending_discards = threading.Event()
        self._discard_lock = threading.Lock()
        self._discard_requests: dict[str, _Delete] = {}
        self._urgent = threading.Event()
        self._urgent_lock = threading.Lock()
        self._urgent_pending = 0
        self._commit_lock = threading.Lock()
        self._first_commits: dict[str, bool] = {}
        # This queue is unbounded by design: dropping a finished caption would
        # break History's durability promise.  SimpleQueue has the same FIFO
        # and blocking operations we use without Queue's unused task-counting
        # condition lock on every caption arriving on the interface thread.
        self._queue: queue.SimpleQueue[_Op] = queue.SimpleQueue()
        self._thread = threading.Thread(
            target=self._run, name="history-store", daemon=True
        )
        self._thread.start()

    def _put_urgent(self, item: _Op) -> None:
        with self._urgent_lock:
            self._urgent_pending += 1
            self._queue.put_nowait(item)
            self._urgent.set()

    def _finish_urgent(self) -> None:
        with self._urgent_lock:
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
            Clause(
                c.original,
                dict(c.translations) if c.translations else {},
                dict(c.links) if c.links else {},
                dict(c.written_in) if c.written_in else {},
                c.words,
                c.original_continues,
                c.translations_continued,
            )
            for c in update.clauses
        )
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
            if number == 1:
                self._set_first_commit(header.id, True)
            self._queue.put_nowait(item)
            if self._queue.qsize() >= WRITE_BATCH_LINES:
                self._urgent.set()
        else:
            held.append(item)

    def resume_captions(self, held: list[_Finished]) -> None:
        for item in held:
            if item.number == 1:
                self._set_first_commit(item.header.id, True)
            self._queue.put_nowait(item)
        if held:
            self._urgent.set()

    def replay_live_captions(self, held: list[_Finished]) -> Future[bool]:
        saved: Future[bool] = Future()
        if held:
            if any(item.number == 1 for item in held):
                self._set_first_commit(held[0].header.id, True)
            self._put_urgent(_ReplayLiveCaptions(tuple(held), saved))
        else:
            saved.set_result(True)
        return saved

    def link_heard(
        self, session_id: str, number: int, heard_words: _HeardWords
    ) -> None:
        if self.enabled:
            self._put_urgent(_LinkHeard(session_id, number, heard_words))

    def queue_mark(self, op: MarkOp) -> None:
        """Queue a mark write, removal, or word-mark match for the History worker."""
        if self.enabled:
            self._put_urgent(op)

    def forget_heard(self, word_id: str) -> None:
        """Delete heard_in links for an unsaved word even if recording is off."""
        if self._store_factory is not None:
            self._put_urgent(_ForgetHeard(word_id))

    def write(self, header: SessionHeader, lines: list[SessionLine]) -> None:
        """A session's lines, queued for the storage worker."""
        if self.enabled:
            if not lines or any(line.number == 1 for line in lines):
                self._set_first_commit(header.id, True)
            self._put_urgent(_Write(header, lines))

    def header(self, header: SessionHeader) -> None:
        """Persist a header without text."""
        self.write(header, [])

    def end(self, session_id: str, ended_at: str) -> None:
        """A session's end time."""
        if self.enabled:
            self._put_urgent(_End(session_id, ended_at))

    def pin(self, session_id: str) -> Future[bool]:
        result: Future[bool] = Future()
        self._put_urgent(_Pin(session_id, result))
        return result

    def mark_live_discard(self, session_id: str, pending: bool) -> Future[bool]:
        result: Future[bool] = Future()
        self._put_urgent(_LiveDiscardMark(session_id, pending, result))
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
            self._set_first_commit(session_id, None)
            item = _Delete(session_id, discard_audio, only_unkept=only_unkept)
            with self._discard_lock:
                if previous := self._discard_requests.get(session_id):
                    previous.superseded.set()
                self._discard_requests[session_id] = item
            self._put_urgent(item)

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
            self._put_urgent(_RetryDeletes())

    def retry_discards_before_quit(self) -> Future[bool] | None:
        """Recheck any in-flight discard before the interface closes."""
        with self._discard_lock:
            if not self._discard_requests:
                return None
        checked: Future[bool] = Future()
        self._put_urgent(_RetryDeletes(checked))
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
        self._put_urgent(_Flush(done))
        return done

    def edit_line(self, ref: LineRef, text: tuple[str, str] | None) -> None:
        """Queue the correction behind the finished line's own write."""
        if self.enabled:
            self._put_urgent(_EditLine(ref, text, datetime.now(UTC).isoformat()))

    def confirm_ended(
        self,
        sessions: dict[str, tuple[str, int]],
        complete: Future[dict[str, tuple[str, int]]],
    ) -> None:
        """Acknowledge each source whose writes and ending succeeded."""
        self._put_urgent(_ConfirmEnded(sessions, complete))

    def set_retention(self, rules: Retention) -> None:
        """Apply a learner's changed retention choice on the storage thread."""
        self.queue_retention(rules).wait(5)

    def queue_retention(self, rules: Retention) -> threading.Event:
        """Queue changed rules without holding up the interface thread."""
        done = threading.Event()
        self._put_urgent(_RetentionChange(rules, done))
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
        self._put_urgent(request)
        return request.result

    def delete_all(
        self,
        recording_ids: tuple[str, ...],
        discard_audio: Callable[[tuple[str, ...]], None],
    ) -> Future[bool]:
        result: Future[bool] = Future()
        self._put_urgent(_DeleteAll(recording_ids, discard_audio, result))
        return result

    def latest_session(self) -> Future[SessionHeader | None]:
        """Read the newest session header on the history worker thread."""
        result: Future[SessionHeader | None] = Future()
        if not self.enabled:
            result.set_result(None)
            return result
        self._put_urgent(_LatestSession(result))
        return result

    def recent_sessions(self, limit: int = 3) -> Future[tuple[SessionHeader, ...]]:
        """Read up to `limit` newest session headers on the history worker thread."""
        result: Future[tuple[SessionHeader, ...]] = Future()
        if not self.enabled or limit <= 0:
            result.set_result(())
            return result
        self._put_urgent(_RecentSessions(limit, result))
        return result

    def close(self) -> None:
        self._put_urgent(None)
        self._thread.join()

    def _collect_finished_batch(self, first: _Finished, taken: deque[_Op]) -> _Write:
        """Batch queued finished captions off the live path without per-caption wakeups."""
        batch = [first]
        limit = WRITE_BATCH_LINES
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
            with self._urgent_lock:
                if self._urgent_pending == 0 and self._queue.qsize() < limit:
                    self._urgent.clear()
        writes = [_stored(caption, self._saved_words) for caption in batch]
        return _Write(
            first.header,
            [line for write in writes for line in write.lines],
            [link for write in writes for link in write.heard],
        )

    def _run(self) -> None:
        from polyglotic_desktop.app.session_marks import (
            MARK_OPS,
            RemoveMarkOp,
            WorkerMarkTracker,
        )

        factory = self._store_factory
        store: _Store | None = None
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
            if retention is not None and self._clock is not None:
                opened.set_retention(retention, self._clock())
            store = opened
            backlog = True

        def report_failure(session_id: str, *, retryable: bool = False) -> None:
            if session_id not in failed_sessions:
                failed_sessions.add(session_id)
                self._failed()
            if not retryable:
                unrecovered_failures.add(session_id)
            log.warning("History could not finish saving a session")

        def discard(item: _Delete, *, retry: bool = False) -> None:
            session_id = item.session_id
            try:
                if (
                    store is None
                    and factory is not None
                    and not item.superseded.is_set()
                ):
                    raise HistoryDeleteError("History archive is unavailable")
                committed = bool(
                    store is not None
                    and not item.superseded.is_set()
                    and store.discard_session(
                        session_id,
                        discard_audio=item.discard_audio is not None,
                        still_requested=lambda: not item.superseded.is_set(),
                        require_session=retry and item.only_unkept,
                        only_unkept=item.only_unkept,
                    )
                )
            except HistoryDeleteError:
                if pending_discards.get(session_id) is not item:
                    pending_discards[session_id] = item
                    self._discard_failed()
                    log.warning("History could not complete session deletion")
                self._has_pending_discards.set()
            else:
                pending_discards.pop(session_id, None)
                self._clear_discard(item)
                if committed:
                    self._saved(session_id)
                if committed and item.discard_audio is not None:
                    item.discard_audio()

        def retry_discards() -> None:
            for item in tuple(pending_discards.values()):
                discard(item, retry=True)

        def clear_pending_discards() -> None:
            for item in pending_discards.values():
                self._clear_discard(item)
            pending_discards.clear()
            self._has_pending_discards.clear()

        taken: deque[_Op] = deque()  # taken while batching, not yet done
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
                writes = [
                    _stored(caption, self._saved_words) for caption in item.captions
                ]
                item = _Write(
                    item.captions[-1].header,
                    [line for write in writes for line in write.lines],
                    [link for write in writes for link in write.heard],
                    saved=item.saved,
                )
            if isinstance(
                item,
                (
                    _Write,
                    _LinkHeard,
                    *MARK_OPS,
                    _End,
                    _Pin,
                    _LiveDiscardMark,
                    _Delete,
                    _RetryDeletes,
                    _ChangeExisting,
                    _DeleteAll,
                    _LatestSession,
                    _RecentSessions,
                    _EditLine,
                    _ForgetHeard,
                ),
            ):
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
                lines = list(item.lines)
                heard = list(item.heard)
                if not batched_finished:
                    batch_deadline = self._batch_clock() + WRITE_BATCH_WAIT_SECONDS
                    while item.saved is None and len(lines) < WRITE_BATCH_LINES:
                        remaining = batch_deadline - self._batch_clock()
                        if remaining <= 0:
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
                        saved = committed = True
                        backlog = True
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
                try:
                    kept = store is not None and store.set_session_kept(item.session_id)
                except OSError:
                    kept = False
                item.result.set_result(kept)
            elif isinstance(item, _LiveDiscardMark):
                try:
                    if store is not None:
                        store.set_live_discard(item.session_id, item.pending)
                except OSError:
                    item.result.set_result(False)
                else:
                    item.result.set_result(store is not None)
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
            elif isinstance(item, _LatestSession):
                header: SessionHeader | None = None
                if store is not None:
                    reader = getattr(store, "list_sessions", None)
                    if reader is not None:
                        try:
                            found = reader(limit=1)
                        except OSError:
                            found = []
                        header = found[0] if found else None
                if not item.result.done():
                    item.result.set_result(header)
            elif isinstance(item, _RecentSessions):
                headers: tuple[SessionHeader, ...] = ()
                if store is not None:
                    reader = getattr(store, "list_sessions", None)
                    if reader is not None:
                        try:
                            headers = tuple(reader(limit=item.limit))
                        except OSError:
                            headers = ()
                if not item.result.done():
                    item.result.set_result(headers)
            elif isinstance(item, _Delete):
                discard(item)
            elif isinstance(item, _RetryDeletes):
                retry_discards()
                if item.checked is not None:
                    with self._discard_lock:
                        resolved = not self._discard_requests
                    item.checked.set_result(resolved)
            elif isinstance(item, _RetentionChange):
                retention = item.rules
                if store is not None and self._clock is not None:
                    store.set_retention(retention, self._clock())
                item.done.set()
            elif isinstance(item, (_ChangeExisting, _DeleteAll)):
                if not item.result.set_running_or_notify_cancel():
                    continue
                try:
                    if isinstance(item, _ChangeExisting) and item.keep:
                        succeeded = bool(
                            store is not None and store.set_all_sessions_kept()
                        )
                    else:
                        if store is None:
                            raise RuntimeError("History archive is unavailable")
                        if isinstance(item, _DeleteAll):
                            sessions = store.delete_all(
                                recording_ids=item.recording_ids
                            )
                            item.discard_audio(sessions)
                            store.complete_audio_deletions(sessions)
                        else:
                            sessions = store.delete_unkept_sessions(
                                discard_audio=item.discard_audio is not None
                            )
                            if item.next_rules is not None and self._clock is not None:
                                retention = item.next_rules
                                store.set_retention(retention, self._clock())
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
                        # A later explicit Keep includes these rows. Delete all has
                        # already removed them with its own durable intent.
                        clear_pending_discards()
                    item.result.set_result(succeeded)
                finally:
                    if isinstance(item, _DeleteAll):
                        failed_sessions.clear()
                        marks.clear()
                        unrecovered_failures.clear()
            else:
                item.done.set_result(None)
        if store is not None:
            store.close()


def sqlite_recorder(
    store_factory: Callable[[], _Store],
    *,
    now: Callable[[], datetime],
    enabled: bool,
    saved: Callable[[str], None] = lambda _session_id: None,
    failed: Callable[[], None] = lambda: None,
    discard_failed: Callable[[], None] = lambda: None,
    saved_words: Callable[[CaptionUpdate], Iterable[str]] = lambda _update: (),
) -> SessionRecorder:
    """Build the injected history store on the worker; off builds nothing."""
    if not enabled:
        return SessionRecorder(lambda _header, _lines: None, enabled=False)
    return SessionRecorder(
        lambda _header, _lines: None,
        enabled=True,
        store_factory=store_factory,
        clock=now,
        saved=saved,
        failed=failed,
        discard_failed=discard_failed,
        saved_words=saved_words,
    )


@dataclass(frozen=True, slots=True)
class SessionClockOrigin:
    """The shared start of History and recording session-relative times."""

    monotonic_s: float
    wall_at: str


@dataclass(frozen=True, slots=True)
class NewSession(SessionHeader):
    """Opening instructions for the writer. Only the resulting title is displayed."""

    title_source: str = ""
    title_from: str = ""

    def numbered_title(self, highest: int) -> tuple[int, str]:
        number = highest + 1
        return number, f"{self.title_source} {number}"


class CaptionArchiveSubscription:
    """Finished captions into ordinary per-source sessions."""

    def __init__(
        self,
        recorder: SessionRecorder,
        now: Callable[[], datetime],
        rules: Retention,
        perf_clock: Callable[[], float] = time.perf_counter,
        recording: SessionRecording | None = None,
    ) -> None:
        self.recorder = recorder
        self._now = now
        self._rules = rules
        self._perf_clock = perf_clock
        self.recording = recording
        self.discard_recording: Callable[[str, bool], None] | None = None
        self.discard_excluded_recording: Callable[[str], None] | None = None
        self.hold_recording: Callable[[str], Future[None]] | None = None
        self.resume_recording: Callable[[str], Future[bool]] | None = None
        self.release_recording: Callable[[str], None] | None = None
        self.clock_origin = self._new_clock_origin()
        self.describe: Callable[[str], SourceFacts] = lambda _source_id: SourceFacts(
            AppFacts(AppCategory.OTHER)
        )
        self.mic_target: Callable[[], str | None] = lambda: None
        self.title_source: Callable[[str, str], str] | None = None
        self._sessions: dict[str, SessionHeader] = {}
        self._written: dict[str, int] = {}
        self._started_at: datetime | None = None
        self._excluded_sources: set[str] = set()
        self._lines: dict[str, LineRef] = {}
        self._live_spans: dict[tuple[str, int], tuple[str, str, int, int, str]] = {}
        self._reserved_ids: dict[str, str] = {}
        self._discarded_sources: set[str] = set()
        self._live_discards: dict[str, LiveDiscard] = {}
        self._keep_results: dict[str, Future[bool]] = {}
        self._ending_choices: set[Future[bool]] = set()
        self._awaiting_quit: set[str] = set()
        self._end_card_sessions: WeakValueDictionary[str, set[str]] = (
            WeakValueDictionary()
        )
        self._discard_on_quit = False
        self.delete_generation = 0
        self.session_origin: float | None = None
        from polyglotic_desktop.app.session_marks import SessionMarkSubscription

        self.session_marks = SessionMarkSubscription(
            recorder.queue_mark,
            lambda: bool(self._sessions or self.session_origin is not None),
        )

    def begin_listening(self, origin: float) -> None:
        """Set the monotonic epoch shared by History and session audio.

        History's line and word times count from ``clock_origin``, so it moves
        to the same instant. A session already open or reserved keeps the epoch
        its lines were written against, and recording adopts that one instead.
        """
        if self._sessions or self._reserved_ids:
            if self.session_origin is None:
                self.session_origin = self.clock_origin.monotonic_s
            return
        self.clock_origin = SessionClockOrigin(origin, self._now().isoformat())
        self.session_origin = self.clock_origin.monotonic_s

    def has_active_sessions(self) -> bool:
        """Whether any History session or end-card state is currently live."""
        return bool(
            self._sessions
            or self._reserved_ids
            or self._live_discards
            or self._keep_results
            or self._excluded_sources
        )

    def active_session_ids(self) -> tuple[str, ...]:
        """IDs of History sessions currently open for live captions."""
        return tuple(header.id for header in self._sessions.values())

    def _session_owner(self, source_id: str, facts: SourceFacts | None = None) -> str:
        """Attach own-speech (MIC) lines to the active primary non-mic session (#380)."""
        source_facts = facts if facts is not None else self.describe(source_id)
        if source_facts.mine:
            target = self.mic_target()
            if (
                target
                and target != source_id
                and not self.describe(target).mine
                and self.can_record_live(target)
            ):
                return target
            existing = next(
                (
                    src
                    for src, hdr in self._sessions.items()
                    if hdr.app_category != AppCategory.MICROPHONE.value
                    and src not in self._discarded_sources
                    and src not in self._excluded_sources
                ),
                None,
            )
            if existing is not None:
                return existing
        return source_id

    def session_id_for(self, source_id: str, facts: SourceFacts | None = None) -> str:
        """History identity to use before this source's first finished caption."""
        owner = self._session_owner(source_id, facts)
        header = self._sessions.get(owner)
        if header is not None:
            return header.id
        if (
            not self._sessions
            and not self._reserved_ids
            and self.session_origin is None
        ):
            self.clock_origin = self._new_clock_origin()
        return self._reserved_ids.setdefault(owner, str(uuid.uuid4()))

    def _new_clock_origin(self) -> SessionClockOrigin:
        return SessionClockOrigin(self._perf_clock(), self._now().isoformat())

    def has_open_session(self, session_id: str) -> bool:
        return any(header.id == session_id for header in self._sessions.values())

    def line_for(self, caption_key: object) -> LineRef | None:
        """The archive identity assigned when this caption finished."""
        return self._lines.get(str(caption_key))

    def live_line_span(
        self, session_id: str, line_number: int
    ) -> tuple[str, str, int, int, str] | None:
        """Timing span for a live line before the async History worker flushes."""
        return self._live_spans.get((session_id, line_number))

    def _open_header(
        self, source: str, facts: SourceFacts, now: datetime, languages: str
    ) -> SessionHeader:
        category = AppCategory.MICROPHONE if facts.mine else facts.app.category
        source_id = facts.app.names[0] if facts.app.names else source
        first = next(
            (
                header
                for header in self._sessions.values()
                if header.app_category != AppCategory.MICROPHONE.value
            ),
            None,
        )
        header = NewSession(
            self.session_id_for(source, facts),
            now.isoformat(),
            None,
            category.value,
            source_id,
            languages,
            "",
            "",
            False,
            clock_origin_at=self.clock_origin.wall_at,
            title_source=self.title_source(source, source_id)
            if self.title_source
            else "",
            title_from=first.id if first else "",
        )
        self._reserved_ids.pop(source, None)
        self._sessions[source] = header
        self._written[source] = 0
        return header

    def __call__(
        self,
        update: CaptionUpdate,
        *,
        heard_words: _HeardWords | None = None,
    ) -> LineRef | None:
        if not self._rules.writes_new_sessions():
            return None
        source_id = str(update.source_id)
        facts = self.describe(source_id)
        owner = self._session_owner(source_id, facts)
        now = self._now()
        if self._started_at is None:
            self._started_at = now
        if self._rules.never_from(facts.app.names):
            self._excluded_sources.add(source_id)
            return None
        if source_id in self._discarded_sources or owner in self._discarded_sources:
            return None
        header = self._sessions.get(owner)
        if header is None:
            owner_facts = facts if owner == source_id else self.describe(owner)
            if owner != source_id and self._rules.never_from(owner_facts.app.names):
                self._excluded_sources.add(owner)
                return None
            header = self._open_header(
                owner,
                owner_facts,
                now,
                ",".join(str(language) for language in update.languages_heard),
            )
        elif not header.languages:
            header = replace(
                header, languages=",".join(map(str, update.languages_heard))
            )
            self._sessions[owner] = header
        self._written[owner] += 1
        number = self._written[owner]
        reference = LineRef(header.id, number)
        for caption_id in (
            update.caption_id,
            update.continues,
            update.display_member,
            *update.replaces,
        ):
            if caption_id is not None:
                self._lines[str(caption_id)] = reference
        if update.times is not None:
            start_ms = round(
                (update.times.speech_start - self.clock_origin.monotonic_s) * 1000
            )
            end_ms = round(
                (update.times.speech_end - self.clock_origin.monotonic_s) * 1000
            )
            if start_ms >= 0 and end_ms > start_ms and source_id.strip():
                self._live_spans[(header.id, number)] = (
                    header.id,
                    source_id,
                    start_ms,
                    end_ms,
                    header.title or source_id,
                )
        discard = self._live_discards.get(owner) or self._live_discards.get(source_id)
        held = None
        if discard is not None:
            undo = discard.undo
            if undo is None or (undo.done() and not undo.result()):
                held = discard.captions
        self.recorder.finished_caption(
            header,
            number,
            now,
            update,
            self.clock_origin.monotonic_s,
            facts.mine,
            heard_words=heard_words,
            held=held,
        )
        return reference

    def link_heard(self, update: CaptionUpdate, heard_words: _HeardWords) -> None:
        if not self._rules.writes_new_sessions():
            return
        ref = self.line_for(update.caption_id)
        if ref is not None:
            self.recorder.link_heard(ref.session_id, ref.line_number, heard_words)

    def forget_heard(self, word_id: str) -> None:
        self.recorder.forget_heard(word_id)

    def live_keep_choice(self, source_id: str) -> KeepFor:
        if (
            source_id in self._discarded_sources
            or source_id in self._live_discards
            or self.live_is_excluded(source_id)
            or not self._rules.writes_new_sessions()
        ):
            return KeepFor.NEVER
        if self._is_pinned(source_id):
            return KeepFor.FOREVER
        return self._rules.keep_for

    def _is_pinned(self, source_id: str) -> bool:
        result = self._keep_results.get(source_id)
        return result is not None and result.done() and result.result()

    def keep_live(self, source_id: str) -> Future[bool] | None:
        """Exempt one Ask session from the quit decision."""
        if self.live_keep_choice(source_id) is not KeepFor.ASK:
            return None
        if (
            result := self._keep_results.get(source_id)
        ) is not None and not result.done():
            return None
        if (header := self._sessions.get(source_id)) is None:
            header = self._open_header(
                source_id, self.describe(source_id), self._now(), ""
            )
        if not self._written[source_id]:
            self.recorder.header(header)
        result = self.recorder.pin(header.id)
        self._keep_results[source_id] = result
        return result

    def hold_live_discard(self, source_id: str) -> tuple[LiveDiscard, Future[bool]]:
        """Start holding captions and audio before acknowledging the discard."""
        request = LiveDiscard(self.session_id_for(source_id))
        self._live_discards[source_id] = request
        audio = self.hold_recording(request.session_id) if self.hold_recording else None
        marked = self.recorder.mark_live_discard(request.session_id, True)
        if audio is None:
            return request, marked
        ready: Future[bool] = Future()
        marked.add_done_callback(
            lambda result: audio.add_done_callback(
                lambda _: ready.set_result(result.result())
            )
        )
        return request, ready

    def holds_live_discard(self, source_id: str, request: LiveDiscard) -> bool:
        return self._live_discards.get(source_id) is request

    def undo_live_discard(self, request: LiveDiscard) -> Future[bool]:
        """Commit buffered content before clearing the crash-recovery decision."""
        audio = (
            self.resume_recording(request.session_id)
            if self.resume_recording is not None
            else None
        )
        undone: Future[bool] = Future()
        request.undo = undone

        def clear_mark(captions_saved: bool) -> None:
            if not captions_saved or (audio is not None and not audio.result()):
                undone.set_result(False)
                return
            self.recorder.mark_live_discard(
                request.session_id, False
            ).add_done_callback(lambda cleared: undone.set_result(cleared.result()))

        def captions_done(saved: Future[bool]) -> None:
            if audio is None:
                clear_mark(saved.result())
            else:
                audio.add_done_callback(lambda _: clear_mark(saved.result()))

        self.recorder.replay_live_captions(request.captions).add_done_callback(
            captions_done
        )
        return undone

    def wait_for_live_choices(self) -> Future[bool] | None:
        """Finish an in-flight Keep or Undo before ending the session."""
        if self._ending_choices:
            return next(iter(self._ending_choices))
        for source, request in tuple(self._live_discards.items()):
            if (undo := request.undo) is not None:
                if not undo.done():
                    return undo
                if undo.result():
                    self.resume_live(source, request)
        return next(
            (keep for keep in self._keep_results.values() if not keep.done()), None
        )

    def resume_live(self, source_id: str, request: LiveDiscard) -> None:
        """Remove the hold after the storage workers release it."""
        if not self.holds_live_discard(source_id, request):
            return
        del self._live_discards[source_id]
        if request.undo is None:
            self.recorder.resume_captions(request.captions)
            if self.release_recording is not None:
                self.release_recording(request.session_id)

    def discard_live(self, source_id: str, *, app_excluded: bool = False) -> None:
        """Discard this source's archive and leave its live captions running."""
        self._live_discards.pop(source_id, None)
        self._discarded_sources.add(source_id)
        self._keep_results.pop(source_id, None)
        header = self._sessions.pop(source_id, None)
        reserved = self._reserved_ids.pop(source_id, None)
        self._written.pop(source_id, None)
        if app_excluded and header is not None:
            self._excluded_sources.add(source_id)
        if (session_id := header.id if header is not None else reserved) is not None:
            if app_excluded:
                if self.discard_excluded_recording is not None:
                    self.discard_excluded_recording(session_id)
                elif self.recording is not None:
                    self.recording.discard_session(session_id)
            self._discard_live_id(session_id)

    def _discard_live_id(self, session_id: str) -> None:
        self._lines = {
            key: ref for key, ref in self._lines.items() if ref.session_id != session_id
        }
        self._live_spans = {
            key: span for key, span in self._live_spans.items() if key[0] != session_id
        }
        self._delete_session(session_id, only_unkept=False)

    def tick(self) -> None:
        self.recorder.retry_discards()

    def live_is_excluded(self, source_id: str) -> bool:
        return self._rules.never_from(self.describe(source_id).app.names)

    def can_record_live(self, source_id: str) -> bool:
        return source_id not in self._discarded_sources and not self.live_is_excluded(
            source_id
        )

    def _follow_retention(self, rules: Retention) -> None:
        self._rules = rules
        if rules.keep_for is not KeepFor.ASK:
            self._awaiting_quit.clear()

    def set_retention(self, rules: Retention) -> None:
        self._follow_retention(rules)
        self.recorder.set_retention(rules)

    def delete_for_never(
        self, discard_audio: Callable[[tuple[str, ...]], None] | None = None
    ) -> Future[bool]:
        """Apply Never on the worker before any later queued caption can write."""
        return self.recorder.delete_existing(
            discard_audio, next_rules=replace(self._rules, keep_for=KeepFor.NEVER)
        )

    def queue_retention(self, rules: Retention) -> None:
        added = rules.never_keep_from - self._rules.never_keep_from
        self._follow_retention(rules)
        self.recorder.queue_retention(rules)
        if added:
            active = self._sessions.keys() | self._reserved_ids.keys()
            active.update(self._live_discards, self._keep_results)
            for source in active:
                if not added.isdisjoint(self.describe(source).app.names):
                    self.discard_live(source, app_excluded=True)

    @property
    def asks_before_quit(self) -> bool:
        return self._rules.keep_for is KeepFor.ASK

    def has_sessions_to_ask_about(self) -> bool:
        return self.asks_before_quit and (
            bool(self._awaiting_quit)
            or any(
                source not in self._live_discards and not self._is_pinned(source)
                for source in self._sessions
            )
        )

    def discard_on_quit(self) -> None:
        """Apply the answer after late captions and audio have been sealed."""
        self._discard_on_quit = True

    def close(self) -> None:
        self.finish_session()
        if self._discard_on_quit:
            for session_id in sorted(self._awaiting_quit):
                self.delete_session(session_id)
        self._awaiting_quit.clear()
        self.recorder.close()

    def _finalize_detached(
        self,
        sessions: dict[str, tuple[str, int]],
        reserved: dict[str, str],
        discards: dict[str, LiveDiscard],
        keeps: dict[str, Future[bool]],
        excluded: frozenset[str],
        started_at: datetime | None,
        dispatch: Callable[[Callable[[], None]], None] | None,
    ) -> FinishedHistorySession:
        ended_at_dt = self._now()
        ended_at = ended_at_dt.isoformat()
        asks = self.asks_before_quit
        complete: Future[dict[str, tuple[str, int]]] = Future()
        finished = FinishedHistorySession(
            excluded,
            complete,
            tuple(session_id for session_id, _ in sessions.values()),
            {source: session_id for source, (session_id, _) in sessions.items()},
            started_at,
            ended_at_dt,
        )
        choices = (*keeps.values(), *(r.undo for r in discards.values() if r.undo))
        settled: Future[bool] = Future()

        def finalize() -> None:
            for choice in choices:
                if not choice.done() and dispatch is not None:
                    self._ending_choices.add(settled)
                    choice.add_done_callback(lambda _: dispatch(finalize))
                    return
                choice.result()
            for source, request in discards.items():
                if request.undo is None or not request.undo.result():
                    self._discard_live_id(request.session_id)
                    sessions.pop(source, None)
                    reserved.pop(source, None)
            if self.recording is not None:
                for session_id in reserved.values():
                    self.recording.discard_session(session_id)
            if asks:
                self._awaiting_quit.update(
                    session_id
                    for source, (session_id, _) in sessions.items()
                    if source not in keeps or not keeps[source].result()
                )
            for session_id, _ in sessions.values():
                self.recorder.end(session_id, ended_at)
            if sessions:
                self.recorder.confirm_ended(sessions, complete)
            else:
                complete.set_result({})
            self._ending_choices.discard(settled)
            settled.set_result(True)

        finalize()
        return finished

    def finish_session(
        self, dispatch: Callable[[Callable[[], None]], None] | None = None
    ) -> FinishedHistorySession:
        """Detach the ending sessions before waiting for their storage choices."""
        sessions = {
            source: (header.id, self._written[source])
            for source, header in self._sessions.items()
        }
        reserved, self._reserved_ids = self._reserved_ids, {}
        discards, self._live_discards = self._live_discards, {}
        keeps, self._keep_results = self._keep_results, {}
        excluded = frozenset(self._excluded_sources)
        started_at = self._started_at
        self._sessions.clear()
        self._written.clear()
        self._started_at = None
        self._discarded_sources.clear()
        self._excluded_sources.clear()
        self.clock_origin = self._new_clock_origin()
        self.session_origin = None
        return self._finalize_detached(
            sessions, reserved, discards, keeps, excluded, started_at, dispatch
        )

    def detach_recordings_for_delete_all(self) -> tuple[str, ...]:
        """Move incoming captions to a new session while the archive is cleared."""
        ids = {
            *(header.id for header in self._sessions.values()),
            *self._reserved_ids.values(),
            *self._awaiting_quit,
        }
        self._sessions.clear()
        self._reserved_ids.clear()
        self._written.clear()
        self._live_discards.clear()
        self._keep_results.clear()
        self._lines.clear()
        self._live_spans.clear()
        self._awaiting_quit.clear()
        self._started_at = None
        self._excluded_sources.clear()
        self.delete_generation += 1
        self.clock_origin = self._new_clock_origin()
        if self.session_origin is not None:
            self.session_origin = self.clock_origin.monotonic_s
        return tuple(sorted(ids))

    def finish_source(
        self,
        source_id: str,
        dispatch: Callable[[Callable[[], None]], None] | None = None,
    ) -> FinishedHistorySession | None:
        """Finalize and detach one closed source's History session."""
        header = self._sessions.pop(source_id, None)
        written = self._written.pop(source_id, 0)
        reserved = self._reserved_ids.pop(source_id, None)
        discard = self._live_discards.pop(source_id, None)
        keep = self._keep_results.pop(source_id, None)
        was_discarded = source_id in self._discarded_sources
        self._discarded_sources.discard(source_id)
        was_excluded = source_id in self._excluded_sources
        self._excluded_sources.discard(source_id)
        if header is not None:
            self._live_spans = {
                key: span
                for key, span in self._live_spans.items()
                if key[0] != header.id
            }
        started_at = self._started_at
        if not self._sessions and not self._reserved_ids:
            self._started_at = None
            self.clock_origin = self._new_clock_origin()
            self.session_origin = None
        if not (header or reserved or discard or keep or was_discarded or was_excluded):
            return None
        return self._finalize_detached(
            {source_id: (header.id, written)} if header is not None else {},
            {source_id: reserved} if reserved is not None else {},
            {source_id: discard} if discard is not None else {},
            {source_id: keep} if keep is not None else {},
            frozenset({source_id} if was_excluded else ()),
            started_at,
            dispatch,
        )

    def detach_session(self, session_id: str) -> None:
        """Continue the matching source in a fresh session after deletion."""
        if (card := self._end_card_sessions.pop(session_id, None)) is not None:
            card.discard(session_id)
        for source_id, header in tuple(self._sessions.items()):
            if header.id == session_id:
                del self._sessions[source_id]
                del self._written[source_id]
                self._live_discards.pop(source_id, None)
                self._keep_results.pop(source_id, None)
                break
        for source_id, reserved in tuple(self._reserved_ids.items()):
            if reserved == session_id:
                del self._reserved_ids[source_id]
                break
        self._awaiting_quit.discard(session_id)
        if not self._sessions and not self._reserved_ids:
            self.clock_origin = self._new_clock_origin()
            if self.session_origin is not None:
                self.session_origin = self.clock_origin.monotonic_s

    def end_card_discard(self, session_id: str) -> Callable[[], None]:
        """A later row Delete takes ownership of that row and its Undo."""
        candidate = {session_id}
        self._end_card_sessions[session_id] = candidate

        def discard() -> None:
            if candidate:
                self.delete_session(session_id)

        return discard

    def delete_session(self, session_id: str) -> None:
        """Queue a final Don't keep choice."""
        self._delete_session(session_id, only_unkept=True)

    def _delete_session(self, session_id: str, *, only_unkept: bool) -> None:
        if self.discard_recording is not None:
            self.discard_recording(session_id, only_unkept)
            return
        discard_audio = (
            partial(self.recording.discard_session, session_id)
            if self.recording is not None
            else None
        )
        self.recorder.delete(
            session_id, discard_audio=discard_audio, only_unkept=only_unkept
        )


def begin_history_listening(
    history: CaptionArchiveSubscription | None,
    clock: Callable[[], float] = time.perf_counter,
) -> None:
    """Give History and session recording the listening session's one epoch."""
    if history is not None:
        history.begin_listening(clock())


def _app_category(category: SourceCategory) -> AppCategory:
    if category is SourceCategory.MIC:
        return AppCategory.MICROPHONE
    if category is SourceCategory.CALL:
        # The capture layer's legacy category is not a History distinction.
        return AppCategory.OTHER
    return AppCategory(category.value)


def source_facts(
    source_id: str,
    *,
    app_of: Callable[[str], PlayingApp | None],
    category_of: Callable[[SourceId], SourceCategory],
) -> SourceFacts:
    """A source's local category and names for History and per-source exclusion."""
    if source_id in (MIC, DICTATION):
        return SourceFacts(AppFacts(AppCategory.MICROPHONE, (source_id,)), mine=True)
    if (app := app_of(source_id)) is not None:
        names = tuple(n for n in (app.name, app.known_name, app.own_name) if n)
        return SourceFacts(AppFacts(_app_category(app.category), names))
    category = _app_category(category_of(SourceId(source_id)))
    names = () if source_id.startswith("app-") else (source_id,)
    return SourceFacts(AppFacts(category, names))


def caption_archive(
    store_factory: Callable[[], _Store],
    *,
    rules: Retention,
    now: Callable[[], datetime],
    enabled: bool,
    perf_clock: Callable[[], float] = time.perf_counter,
    recording: SessionRecording | None = None,
    saved: Callable[[str], None] = lambda _session_id: None,
    failed: Callable[[], None] = lambda: None,
    discard_failed: Callable[[], None] = lambda: None,
    saved_words: Callable[[CaptionUpdate], Iterable[str]] = lambda _update: (),
) -> CaptionArchiveSubscription | None:
    """Compose the hidden feature; off means no worker, file, or subscription."""

    if not enabled:
        return None
    recorder = sqlite_recorder(
        store_factory,
        now=now,
        enabled=True,
        saved=saved,
        failed=failed,
        discard_failed=discard_failed,
        saved_words=saved_words,
    )
    return CaptionArchiveSubscription(
        recorder, now, rules, perf_clock, recording=recording
    )
