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
from collections.abc import Callable, Iterable, Sequence
from concurrent.futures import Future
from copy import deepcopy
from dataclasses import dataclass, field
from datetime import datetime
from logging import getLogger
from typing import Protocol

from polyglotic_desktop.core.history import (
    AppCategory,
    AppFacts,
    KeepFor,
    Retention,
    SourceFacts,
)
from polyglotic_desktop.core.listening.captions import CaptionUpdate
from polyglotic_desktop.core.listening.sources import DICTATION, MIC, SourceId
from polyglotic_desktop.ports.capture import PlayingApp, SourceCategory
from polyglotic_desktop.ports.clips import InterruptedRecording, RecoveryChoice
from polyglotic_desktop.ports.history import (
    HistoryDeleteError,
    LineRef,
    SessionHeader,
    SessionLine,
    SessionRecording,
)

log = getLogger(__name__)

HISTORY_ENABLED_DEFAULT = False
WRITE_BATCH_LINES = 50
"""Most lines in one write: 50 (range 1-500), so lines that queue up while
the disk is slow share a commit instead of one each."""
WRITE_BATCH_WAIT_SECONDS = 0.005
"""Worker batching wait: 5 ms (range 0-20 ms), keeping its Python and SQLite
work out of a caption's live path while adding imperceptible persistence delay."""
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


@dataclass(slots=True)
class _Finished:
    """An immutable caption snapshot whose joining is deferred to the worker."""

    header: SessionHeader
    number: int
    at: datetime
    update: CaptionUpdate
    clock_origin: float
    by_you: bool


@dataclass(slots=True)
class _End:
    session_id: str
    ended_at: str


@dataclass(slots=True)
class _Delete:
    session_id: str
    discard_audio: Callable[[], None] | None
    superseded: threading.Event = field(default_factory=threading.Event)


class _RetryDeletes:
    pass


@dataclass(slots=True)
class _RetentionChange:
    rules: Retention
    done: threading.Event


@dataclass(slots=True)
class _KeepExisting:
    result: Future[bool]


@dataclass(slots=True)
class _DeleteExisting:
    result: Future[bool]


@dataclass(slots=True)
class _DeleteAll:
    recording_ids: tuple[str, ...]
    discard_audio: Callable[[tuple[str, ...]], None]
    result: Future[bool]


@dataclass(slots=True)
class _Flush:
    done: threading.Event


@dataclass(slots=True)
class _ConfirmEnded:
    session_ids: tuple[str, ...]
    complete: Future[bool]


type _Op = (
    _Write
    | _Finished
    | _End
    | _Delete
    | _RetryDeletes
    | _RetentionChange
    | _KeepExisting
    | _DeleteExisting
    | _DeleteAll
    | _Flush
    | _ConfirmEnded
    | None
)


def _stored(finished: _Finished) -> _Write:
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
                words_json=json.dumps(words, separators=(",", ":")),
                links_json=json.dumps(links, separators=(",", ":")),
            )
        ],
    )


@dataclass(frozen=True, slots=True)
class FinishedHistorySession:
    """The local facts the end card needs after a listening session."""

    session_ids: tuple[str, ...]
    captions: int
    never_kept: bool
    games: tuple[tuple[str, str], ...]
    complete: Future[bool] | None = None


class _Store(Protocol):
    def add_session(self, header: SessionHeader) -> None: ...
    def add_lines(
        self,
        header: SessionHeader,
        lines: Iterable[SessionLine],
    ) -> bool: ...
    def end_session(self, session_id: str, ended_at: str) -> None: ...
    def discard_session(
        self,
        session_id: str,
        *,
        discard_audio: bool,
        still_requested: Callable[[], bool],
        require_session: bool,
    ) -> bool: ...
    def set_retention(self, rules: Retention, now: datetime) -> None: ...
    def set_all_sessions_kept(self) -> bool: ...
    def delete_unkept_sessions(self) -> None: ...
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
    def delete_session(self, session_id: str) -> None: ...


def recover_interrupted_recording(
    history: RecoveryHistory, recording: InterruptedRecording
) -> RecoveryChoice:
    """Reconcile a playable interrupted recording before sealing its sidecar."""
    existing = history.get_session(recording.session)
    if existing is not None and (existing.ended_at is not None or existing.keep):
        return RecoveryChoice.KEEP
    if history.rules.keep_for is KeepFor.NEVER or history.rules.never_from(
        (recording.source, recording.label)
    ):
        history.delete_session(recording.session)
        return RecoveryChoice.DISCARD
    if not history.rules.writes_new_sessions():
        return RecoveryChoice.RETRY
    ended_at = recording.ended_at.isoformat()
    if existing is not None:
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
    ) -> None:
        self.enabled = enabled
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
        # This queue is unbounded by design: dropping a finished caption would
        # break History's durability promise.  SimpleQueue has the same FIFO
        # and blocking operations we use without Queue's unused task-counting
        # condition lock on every caption arriving on the interface thread.
        self._queue: queue.SimpleQueue[_Op] = queue.SimpleQueue()
        self._thread = threading.Thread(
            target=self._run, name="history-store", daemon=True
        )
        self._thread.start()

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
    ) -> None:
        """Queue an immutable caption snapshot; join it on the worker."""
        if self.enabled:
            self._queue.put_nowait(
                _Finished(header, number, at, deepcopy(update), clock_origin, by_you)
            )

    def write(
        self,
        header: SessionHeader,
        lines: list[SessionLine],
    ) -> None:
        """A session's lines, queued for the storage worker."""
        if self.enabled:
            self._queue.put_nowait(_Write(header, lines))

    def header(self, header: SessionHeader) -> None:
        """Persist a header without text."""
        if self.enabled:
            self._queue.put_nowait(_Write(header, []))

    def end(self, session_id: str, ended_at: str) -> None:
        """A session's end time."""
        if self.enabled:
            self._queue.put_nowait(_End(session_id, ended_at))

    def delete(
        self, session_id: str, *, discard_audio: Callable[[], None] | None = None
    ) -> None:
        """Delete on the storage thread before starting recorded-audio cleanup."""
        if self.enabled:
            item = _Delete(session_id, discard_audio)
            with self._discard_lock:
                if previous := self._discard_requests.get(session_id):
                    previous.superseded.set()
                self._discard_requests[session_id] = item
            self._queue.put_nowait(item)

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
            self._queue.put_nowait(_RetryDeletes())

    def flush(self, timeout: float = 5.0) -> bool:
        """Wait for the worker to handle everything enqueued before this call."""
        done = threading.Event()
        self._queue.put(_Flush(done))
        return done.wait(timeout)

    def confirm_ended(self, session_ids: tuple[str, ...]) -> Future[bool]:
        """Acknowledge the saved session only once its writes and ending finish."""
        complete: Future[bool] = Future()
        self._queue.put(_ConfirmEnded(session_ids, complete))
        return complete

    def set_retention(self, rules: Retention) -> None:
        """Apply a learner's changed retention choice on the storage thread."""
        self.queue_retention(rules).wait(5)

    def queue_retention(self, rules: Retention) -> threading.Event:
        """Queue changed rules without holding up the interface thread."""
        done = threading.Event()
        self._queue.put(_RetentionChange(rules, done))
        return done

    def keep_existing(self) -> Future[bool]:
        """Queue one archive-wide transaction behind all earlier writes."""
        result: Future[bool] = Future()
        self._queue.put(_KeepExisting(result))
        return result

    def delete_existing(self) -> Future[bool]:
        """Queue one archive-wide deletion behind all earlier writes."""
        result: Future[bool] = Future()
        self._queue.put(_DeleteExisting(result))
        return result

    def delete_all(
        self,
        recording_ids: tuple[str, ...],
        discard_audio: Callable[[tuple[str, ...]], None],
    ) -> Future[bool]:
        result: Future[bool] = Future()
        self._queue.put(_DeleteAll(recording_ids, discard_audio, result))
        return result

    def close(self) -> None:
        self._queue.put(None)
        self._thread.join()

    def _run(self) -> None:
        factory = self._store_factory
        store: _Store | None = None
        retention: Retention | None = None
        backlog = False
        failed_sessions: set[str] = set()
        pending_discards: dict[str, _Delete] = {}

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

        def report_failure(session_id: str) -> None:
            if session_id not in failed_sessions:
                failed_sessions.add(session_id)
                self._failed()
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
                        require_session=retry,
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
            if isinstance(item, _Finished):
                item = _stored(item)
            if isinstance(
                item,
                (
                    _Write,
                    _End,
                    _Delete,
                    _RetryDeletes,
                    _KeepExisting,
                    _DeleteExisting,
                    _DeleteAll,
                ),
            ):
                open_store()
            if isinstance(item, _Write):
                lines = list(item.lines)
                batch_deadline = self._batch_clock() + WRITE_BATCH_WAIT_SECONDS
                while len(lines) < WRITE_BATCH_LINES:
                    remaining = batch_deadline - self._batch_clock()
                    if remaining <= 0:
                        break
                    try:
                        following = self._queue.get(timeout=remaining)
                    except queue.Empty:
                        break
                    if isinstance(following, _Finished):
                        following = _stored(following)
                    if (
                        isinstance(following, _Write)
                        and following.header == item.header
                    ):
                        lines.extend(following.lines)
                    else:
                        taken.append(following)
                        break
                try:
                    if factory is None:
                        self._write(item.header, lines)
                    elif store is None:
                        report_failure(item.header.id)
                    elif not lines:
                        store.add_session(item.header)
                    elif store.add_lines(item.header, lines):
                        backlog = True
                        self._saved(item.header.id)
                except OSError:
                    report_failure(item.header.id)
            elif isinstance(item, _End):
                if store is not None:
                    try:
                        store.end_session(item.session_id, item.ended_at)
                    except OSError:
                        report_failure(item.session_id)
                elif factory is not None:
                    report_failure(item.session_id)
            elif isinstance(item, _ConfirmEnded):
                item.complete.set_result(failed_sessions.isdisjoint(item.session_ids))
                failed_sessions.difference_update(item.session_ids)
            elif isinstance(item, _Delete):
                discard(item)
            elif isinstance(item, _RetryDeletes):
                retry_discards()
            elif isinstance(item, _RetentionChange):
                retention = item.rules
                if store is not None and self._clock is not None:
                    store.set_retention(retention, self._clock())
                item.done.set()
            elif isinstance(item, _KeepExisting):
                if item.result.set_running_or_notify_cancel():
                    try:
                        kept = bool(store is not None and store.set_all_sessions_kept())
                    except Exception as error:  # noqa: BLE001 - worker reports adapter failure
                        item.result.set_exception(error)
                    else:
                        if kept:
                            # A later explicit Keep them includes these still-stored rows.
                            clear_pending_discards()
                        item.result.set_result(kept)
            elif isinstance(item, _DeleteExisting):
                if item.result.set_running_or_notify_cancel():
                    try:
                        if store is None:
                            raise RuntimeError("History archive is unavailable")
                        store.delete_unkept_sessions()
                    except Exception as error:  # noqa: BLE001 - worker reports adapter failure
                        item.result.set_exception(error)
                    else:
                        item.result.set_result(True)
            elif isinstance(item, _DeleteAll):
                if item.result.set_running_or_notify_cancel():
                    try:
                        if store is None:
                            raise RuntimeError("History archive is unavailable")
                        sessions = store.delete_all(recording_ids=item.recording_ids)
                        item.discard_audio(sessions)
                        store.complete_audio_deletions(sessions)
                    except Exception as error:  # noqa: BLE001 - durable intent retries
                        item.result.set_exception(error)
                    else:
                        clear_pending_discards()
                        item.result.set_result(True)
                    finally:
                        failed_sessions.clear()
            else:
                item.done.set()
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
    )


@dataclass(frozen=True, slots=True)
class _Line:
    """A finished line held in memory, not yet any session's."""

    at_s: float
    at: str
    original: str
    translation: str
    category: AppCategory
    source: str
    languages: str


@dataclass(frozen=True, slots=True)
class SessionClockOrigin:
    """The shared start of History and recording session-relative times."""

    monotonic_s: float
    wall_at: str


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
        self.discard_recording: Callable[[str], None] | None = None
        self.clock_origin = self._new_clock_origin()
        self.describe: Callable[[str], SourceFacts] = lambda _source_id: SourceFacts(
            AppFacts(AppCategory.OTHER)
        )
        self._sessions: dict[str, SessionHeader] = {}
        self._written: dict[str, int] = {}
        self._never_kept = False
        self._lines: dict[str, LineRef] = {}
        self._reserved_ids: dict[str, str] = {}
        self._awaiting_quit: set[str] = set()
        self._discard_on_quit = False
        self.session_origin: float | None = None

    def begin_listening(self, origin: float) -> None:
        """Set the monotonic epoch shared by History and session audio.

        History's line and word times count from ``clock_origin``, so it moves
        to the same instant. A session already open keeps the epoch its lines
        were written against, and recording adopts that one instead.
        """
        if self.session_origin is not None:
            return
        if not self._sessions:
            self.clock_origin = SessionClockOrigin(origin, self._now().isoformat())
        self.session_origin = self.clock_origin.monotonic_s

    def session_id_for(self, source_id: str) -> str:
        """History identity to use before this source's first finished caption."""
        header = self._sessions.get(source_id)
        if header is not None:
            return header.id
        return self._reserved_ids.setdefault(source_id, str(uuid.uuid4()))

    def _new_clock_origin(self) -> SessionClockOrigin:
        return SessionClockOrigin(self._perf_clock(), self._now().isoformat())

    def has_open_session(self, session_id: str) -> bool:
        return any(header.id == session_id for header in self._sessions.values())

    def line_for(self, caption_key: object) -> LineRef | None:
        """The archive identity assigned when this caption finished."""
        return self._lines.get(str(caption_key))

    def __call__(self, update: CaptionUpdate) -> LineRef | None:
        if not self._rules.writes_new_sessions():
            return None
        source_id = str(update.source_id)
        facts = self.describe(source_id)
        if self._rules.never_from(facts.app.names):
            self._never_kept = True
            return None
        now = self._now()
        source = facts.app.names[0] if facts.app.names else source_id
        header = self._sessions.get(source_id)
        if header is None:
            category = AppCategory.MICROPHONE if facts.mine else facts.app.category
            header = SessionHeader(
                self._reserved_ids.pop(source_id, str(uuid.uuid4())),
                now.isoformat(),
                None,
                category.value,
                source,
                ",".join(str(language) for language in update.languages_heard),
                "",
                "",
                False,
                clock_origin_at=self.clock_origin.wall_at,
            )
            self._sessions[source_id] = header
            self._written[source_id] = 0
        self._written[source_id] += 1
        number = self._written[source_id]
        reference = LineRef(header.id, number)
        for caption_id in (
            update.caption_id,
            update.continues,
            update.display_member,
            *update.replaces,
        ):
            if caption_id is not None:
                self._lines[str(caption_id)] = reference
        self.recorder.finished_caption(
            header, number, now, update, self.clock_origin.monotonic_s, facts.mine
        )
        return reference

    def tick(self) -> None:
        self.recorder.retry_discards()

    def _follow_retention(self, rules: Retention) -> None:
        self._rules = rules
        if rules.keep_for is not KeepFor.ASK:
            self._awaiting_quit.clear()

    def set_retention(self, rules: Retention) -> None:
        self._follow_retention(rules)
        self.recorder.set_retention(rules)

    def queue_retention(self, rules: Retention) -> None:
        self._follow_retention(rules)
        self.recorder.queue_retention(rules)

    @property
    def asks_before_quit(self) -> bool:
        return self._rules.keep_for is KeepFor.ASK

    def has_sessions_to_ask_about(self) -> bool:
        return self.asks_before_quit and bool(self._sessions or self._awaiting_quit)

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

    def finish_session(self) -> FinishedHistorySession:
        """Finish History's open sessions for the listening end's card.

        Every source's session ends here (the next caption starts a new
        one). The returned ids are deliberately local: they are the only
        identifiers the card may later ask the worker to discard.
        """
        ended_at = self._now().isoformat()
        ids = tuple(header.id for header in self._sessions.values())
        if self.asks_before_quit:
            self._awaiting_quit.update(ids)
        for session_id in ids:
            self.recorder.end(session_id, ended_at)
        games = tuple(
            (header.id, header.source_id)
            for header in self._sessions.values()
            if header.app_category == AppCategory.GAME.value
        )
        result = FinishedHistorySession(
            ids,
            sum(self._written.values()),
            self._never_kept,
            games,
            self.recorder.confirm_ended(ids) if ids else None,
        )
        if self.recording is not None:
            for session_id in self._reserved_ids.values():
                self.recording.discard_session(session_id)
        self._sessions.clear()
        self._reserved_ids.clear()
        self._written.clear()
        self._never_kept = False
        self.clock_origin = self._new_clock_origin()
        self.session_origin = None
        return result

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
        self._lines.clear()
        self._awaiting_quit.clear()
        self._never_kept = False
        self.clock_origin = self._new_clock_origin()
        if self.session_origin is not None:
            self.session_origin = self.clock_origin.monotonic_s
        return tuple(sorted(ids))

    def discard_from_notice(self, session_id: str) -> None:
        """Remove only the session that first showed the notice."""
        for source_id, header in tuple(self._sessions.items()):
            if header.id == session_id:
                del self._sessions[source_id]
                del self._written[source_id]
                break
        self._lines = {
            key: ref for key, ref in self._lines.items() if ref.session_id != session_id
        }
        self._awaiting_quit.discard(session_id)
        self.delete_session(session_id)

    def delete_session(self, session_id: str) -> None:
        """Queue a final Don't keep choice."""
        if self.discard_recording is not None:
            self.discard_recording(session_id)
            return
        if self.recording is not None:
            self.recording.discard_session(session_id)
        self.recorder.delete(session_id)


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


def _app_facts(
    app: PlayingApp, titles: Callable[[int], tuple[str, ...] | None]
) -> AppFacts:
    category = _app_category(app.category)
    names = tuple(n for n in (app.name, app.known_name, app.own_name) if n)
    shown = titles(app.process_id) if category is AppCategory.BROWSER else ()
    return AppFacts(category, names, shown)


def source_facts(
    source_id: str,
    *,
    app_of: Callable[[str], tuple[int, str] | None],
    category_of: Callable[[SourceId], SourceCategory],
    playing: Callable[[], Sequence[PlayingApp]],
    titles: Callable[[int], tuple[str, ...] | None],
) -> SourceFacts:
    """What a captioned source is, from what `main` knows: `app_of`, the
    process id and name of the app captured as a source id; `category_of`,
    a source's category; `playing`, the apps with sound found last;
    `titles`, an app's window titles by process id (None where they can't
    be read). Names and titles stay in memory and are not written as metadata."""
    if source_id in (MIC, DICTATION):
        return SourceFacts(AppFacts(AppCategory.MICROPHONE, (source_id,)), mine=True)
    category = _app_category(category_of(SourceId(source_id)))
    found = app_of(source_id)
    if found is not None:
        process_id, name = found
        app = next((a for a in playing() if a.process_id == process_id), None)
        if app is not None:
            return SourceFacts(_app_facts(app, titles))
        shown = titles(process_id) if category is AppCategory.BROWSER else ()
        return SourceFacts(AppFacts(category, (name,), shown))
    if category is AppCategory.SYSTEM:
        heard_now = tuple(_app_facts(a, titles) for a in playing() if a.playing)
        return SourceFacts(AppFacts(category, (source_id,)), playing=heard_now)
    unknown = None if category is AppCategory.BROWSER else ()
    return SourceFacts(AppFacts(category, (source_id,), unknown))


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
    )
    return CaptionArchiveSubscription(
        recorder, now, rules, perf_clock, recording=recording
    )
