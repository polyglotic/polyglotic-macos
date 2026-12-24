"""A local status action through the public vocabulary and its real stores."""

import sqlite3
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager
from datetime import UTC, datetime, timedelta
from functools import partial
from queue import SimpleQueue
from threading import Event, Lock, get_ident
from typing import Any
from unittest.mock import patch

import pytest
from tests.learning.fakes import Clock

from polyglotic_desktop.adapters.background_learning import BackgroundLearningStore
from polyglotic_desktop.adapters.sqlite_learning import SqliteLearningStore
from polyglotic_desktop.core.learning import status_owner
from polyglotic_desktop.core.learning.lookups import LookupCount
from polyglotic_desktop.core.learning.status_owner import NotAdmitted
from polyglotic_desktop.core.learning.statuses import StatusRecord, StatusSource
from polyglotic_desktop.core.learning.vocabulary import (
    Changed,
    Vocabulary,
    VocabularyChanged,
)
from polyglotic_desktop.core.learning.words_index import Watched
from polyglotic_desktop.core.shared import (
    EntryFacts,
    EntryId,
    WordLookedUp,
    WordStatus,
    WordStatusChanged,
)
from polyglotic_desktop.ports.learning import (
    StatusBatchResult,
    StoredLookups,
    StoredStatus,
    StoredStatusChange,
)

FIRST, SECOND, OTHER = map(EntryId, ("z", "a", "m"))
OLD, MARK, CLICK, REMOTE, LATER = (
    datetime(2026, 1, day, tzinfo=UTC) for day in range(1, 6)
)
KNOWN, NEW = WordStatus.KNOWN, WordStatus.NEW
REFRESH = VocabularyChanged(Changed.STATUSES)
COMMIT = StatusBatchResult.COMMITTED
FAIL = StatusBatchResult.FAILED
WAIT = 5  # Seconds, positive deadlock guard for test rendezvous only.
HISTORY = [
    StoredStatusChange(FIRST, "new", "known", "learner", MARK),
    StoredStatusChange(SECOND, "new", "known", "learner", MARK),
]
NOTICES = [
    WordStatusChanged(FIRST, KNOWN, MARK),
    WordStatusChanged(SECOND, KNOWN, MARK),
    REFRESH,
]


def facts(key: EntryId, scheme: str = "en-frequency") -> EntryFacts:
    return EntryFacts(key, None, None, False)


def database() -> SqliteLearningStore:
    db = SqliteLearningStore(":memory:")
    # A prior server edit can leave the check count from a previous Known.
    db.save_status(StoredStatus(FIRST, "new", "learner", OLD))
    db.save_lookups(StoredLookups(FIRST, 4, 3, OLD, 2))
    db.save_status(StoredStatus(SECOND, "new", "learner", OLD))
    db.save_status(StoredStatus(OTHER, "ignored", "learner", OLD))
    return db


class Session:
    def __init__(self, store: BackgroundLearningStore | SqliteLearningStore) -> None:
        self.clock = Clock(MARK)
        self.posts: SimpleQueue[Callable[[], None]] = SimpleQueue()
        self.words = Vocabulary(
            store, facts, "en-frequency", clock=self.clock, status_post=self.posts.put
        )
        self.trace: list[object] = []
        self.words.subscribe(self.trace.append)

    def receipt(self) -> Callable[[], None]:
        return self.posts.get(timeout=WAIT)


@contextmanager
def worker(
    prepare: Callable[[SqliteLearningStore], None] | None = None,
) -> Iterator[tuple[Session, BackgroundLearningStore]]:
    def opening() -> SqliteLearningStore:
        db = database()
        if prepare:
            prepare(db)
        return db

    with closing(BackgroundLearningStore(opening)) as store:
        yield Session(store), store


def visible(words: Vocabulary) -> tuple:
    return (
        words.status_of_entry(FIRST),
        words.status_of_entry(SECOND),
        words.lookups(FIRST),
        tuple(words.met_entries(KNOWN)),
        tuple(words.met_entries(NEW)),
        words.knowledge.status(facts(FIRST)),
    )


BEFORE = (
    StatusRecord(NEW, StatusSource.LEARNER, OLD),
    StatusRecord(NEW, StatusSource.LEARNER, OLD),
    LookupCount(4, 3, OLD, 2),
    (),
    (SECOND, FIRST),
    NEW,
)
MARKED = (
    StatusRecord(KNOWN, StatusSource.LEARNER, MARK),
    StatusRecord(KNOWN, StatusSource.LEARNER, MARK),
    LookupCount(4, 3, OLD, 0),
    (SECOND, FIRST),
    (),
    KNOWN,
)
AFTER = (
    StatusRecord(NEW, StatusSource.LEARNER, REMOTE),
    StatusRecord(KNOWN, StatusSource.LEARNER, MARK),
    LookupCount(5, 3, CLICK, 1),
    (SECOND,),
    (FIRST,),
    NEW,
)


def test_failed_batch_publishes_nothing() -> None:
    attempted: list[str] = []

    def fail_second(db: SqliteLearningStore) -> None:
        db._db.create_function("attempted", 1, attempted.append)
        db._db.execute("""
            CREATE TEMP TRIGGER stop BEFORE INSERT ON statuses
            WHEN NEW.entry_id='a' BEGIN
                SELECT attempted(NEW.entry_id);
                SELECT RAISE(ABORT, 'second status');
            END
        """)

    with worker(fail_second) as (s, store):
        v = s.words
        before = store.load()
        assert visible(v) == BEFORE
        assert v.mark_statuses([FIRST, SECOND], KNOWN, s.trace.append)
        s.receipt()()
        assert attempted == [SECOND]
        assert store.load() == before
        assert store.status_changes() == []
        assert s.trace == [FAIL]
        assert v.undo_token is None
        assert visible(v) == visible(Vocabulary(store, facts, "en-frequency")) == BEFORE


def test_pending_mark_orders_lookup_then_newer_edit() -> None:
    paused, release = Event(), Event()

    def pause() -> None:
        paused.set()
        if not release.wait(WAIT):
            raise TimeoutError

    def pause_after_reset(db: SqliteLearningStore) -> None:
        db._db.create_function("pause", 0, pause)
        db._db.execute("""
            CREATE TEMP TRIGGER first_reset AFTER INSERT ON lookups
            WHEN NEW.entry_id='z' AND NEW.pinned_since_known=0
            BEGIN SELECT pause(); END
        """)

    with worker(pause_after_reset) as (s, store):
        v = s.words
        seen, tokens = [], []
        v.subscribe(lambda event: seen.append((get_ident(), visible(v))))

        def marked(result: StatusBatchResult) -> None:
            tokens.append(v.undo_token)
            s.trace.append(result)

        assert visible(v) == BEFORE
        try:
            assert v.mark_statuses([FIRST, SECOND, FIRST], KNOWN, marked)
            assert paused.wait(WAIT)
            s.clock.now = CLICK
            v.looked_up(
                facts(FIRST), True, done=lambda ok: s.trace.append(("lookup", ok))
            )
            v.apply_from_server(
                [WordStatusChanged(FIRST, NEW, REMOTE)],
                lambda _: None,
                done=lambda n: s.trace.append(("server", n)),
            )
            assert visible(v) == BEFORE
            assert s.trace == []
            assert s.posts.empty()
        finally:
            release.set()
        deliver = s.receipt()
        assert store.status_changes() == HISTORY
        assert visible(v) == BEFORE
        assert s.trace == []
        s.clock.now = LATER
        deliver()
        assert v.lookups(FIRST) == LookupCount(5, 3, CLICK, 1)
        assert visible(v) == visible(Vocabulary(store, facts, "en-frequency")) == AFTER
        assert store.load().lookups == [StoredLookups(FIRST, 5, 3, CLICK, 1)]
        assert seen == [(get_ident(), MARKED)] * 4 + [(get_ident(), AFTER)]
        assert s.trace == [
            *NOTICES,
            COMMIT,
            WordLookedUp(FIRST, CLICK),
            ("lookup", True),
            REFRESH,
            ("server", 1),
        ]
        assert store.status_changes() == [
            *HISTORY,
            StoredStatusChange(FIRST, "known", "new", "server", REMOTE),
        ]
        assert tokens[0] is not None and v.undo_token is None
        assert not v.undo_statuses(tokens[0], s.trace.append)
        assert s.posts.empty()


@pytest.mark.parametrize("background", [False, True])
def test_undo_restores_prior_status_with_fresh_sync_event(background: bool) -> None:
    with closing(BackgroundLearningStore(database) if background else database()) as db:
        s = Session(db)
        v = s.words
        assert visible(v) == BEFORE
        assert v.mark_statuses([FIRST, SECOND, FIRST], KNOWN, s.trace.append)
        if background:
            s.receipt()()
        assert visible(v) == MARKED
        assert db.status_changes() == HISTORY
        assert s.trace == [*NOTICES, COMMIT]
        token = v.undo_token
        assert token is not None
        s.clock.now = LATER
        assert v.undo_statuses(token, s.trace.append)
        if background:
            deliver = s.receipt()
            assert visible(v) == MARKED
            deliver()
        undone = (
            StatusRecord(NEW, StatusSource.LEARNER, LATER),
            StatusRecord(NEW, StatusSource.LEARNER, LATER),
            LookupCount(4, 3, OLD, 2),
            (),
            (SECOND, FIRST),
            NEW,
        )
        assert visible(v) == visible(Vocabulary(db, facts, "en-frequency")) == undone
        assert db.status_changes() == [
            *HISTORY,
            StoredStatusChange(FIRST, "known", "new", "learner", LATER),
            StoredStatusChange(SECOND, "known", "new", "learner", LATER),
        ]
        assert v.undo_token is None
        assert not v.undo_statuses(token, s.trace.append)
        assert s.trace == [
            *NOTICES,
            COMMIT,
            WordStatusChanged(FIRST, NEW, LATER),
            WordStatusChanged(SECOND, NEW, LATER),
            REFRESH,
            COMMIT,
        ]
        assert s.posts.empty()


def test_default_stays_synchronous_and_keeps_repeat_decisions() -> None:
    with closing(database()) as db:
        v = Vocabulary(db, facts, "en-frequency", clock=Clock(MARK))
        trace: list[object] = []
        v.subscribe(trace.append)
        with pytest.raises(RuntimeError):
            v.mark_statuses([FIRST], KNOWN, trace.append)
        assert v.undo_token is None
        v.set_status(FIRST, WordStatus.LEARNING)
        v.set_statuses([FIRST, FIRST], NEW, StatusSource.IMPORTED)
        assert (
            v.apply_from_server(
                [WordStatusChanged(FIRST, KNOWN, REMOTE)], lambda _: None
            )
            == 1
        )
        assert trace == [
            WordStatusChanged(FIRST, NEW, MARK),
            REFRESH,
            WordStatusChanged(FIRST, NEW, MARK + timedelta(milliseconds=1)),
            REFRESH,
            REFRESH,
        ]
        assert v.lookups(FIRST) == LookupCount(4, 3, OLD, 0)
        assert db.status_changes() == [
            StoredStatusChange(FIRST, "new", "new", "learner", MARK),
            StoredStatusChange(
                FIRST, "new", "new", "imported", MARK + timedelta(milliseconds=1)
            ),
            StoredStatusChange(FIRST, "new", "known", "server", REMOTE),
        ]


def test_undo_history_failure_keeps_both_marks_and_token() -> None:
    with closing(database()) as db:
        s = Session(db)
        v = s.words
        assert v.mark_statuses([FIRST, SECOND], KNOWN, s.trace.append)
        token = v.undo_token
        assert token is not None
        assert not v.mark_statuses([SECOND, FIRST], KNOWN, s.trace.append)
        assert not v.mark_statuses([], NEW, s.trace.append)
        db._db.execute("""
            CREATE TEMP TRIGGER stop BEFORE INSERT ON status_history
            WHEN NEW.entry_id='a' BEGIN SELECT RAISE(ABORT, 'history'); END
        """)
        marked = db.load()
        assert v.mark_statuses([SECOND], NEW, s.trace.append)
        assert v.undo_statuses(token, s.trace.append)
        assert s.trace == [*NOTICES, COMMIT, FAIL, FAIL]
        assert v.undo_token is token
        assert db.load() == marked
        assert visible(v) == MARKED
        assert db.status_changes() == HISTORY
        db._db.execute("DROP TRIGGER stop")
        s.clock.now = LATER
        assert v.undo_statuses(token, s.trace.append)
        assert v.status_of_entry(FIRST) == StatusRecord(
            NEW, StatusSource.LEARNER, LATER
        )
        assert v.status_of_entry(SECOND) == StatusRecord(
            NEW, StatusSource.LEARNER, LATER
        )
        assert v.lookups(FIRST) == LookupCount(4, 3, OLD, 2)
        assert s.trace == [
            *NOTICES,
            COMMIT,
            FAIL,
            FAIL,
            WordStatusChanged(FIRST, NEW, LATER),
            WordStatusChanged(SECOND, NEW, LATER),
            REFRESH,
            COMMIT,
        ]


@pytest.mark.parametrize("source", ["imported", "learning"])
def test_unundoable_prior_refuses_the_whole_inverse(source: str) -> None:
    with closing(database()) as db:
        key = EntryId("protected")
        status = "learning" if source == "learning" else "known"
        stored_source = "learner" if source == "learning" else source
        db.save_status(StoredStatus(key, status, stored_source, OLD))
        s = Session(db)
        v = s.words
        assert v.mark_statuses([OTHER], NEW, s.trace.append)
        token = v.undo_token
        assert token is not None
        assert v.mark_statuses([FIRST, key], KNOWN, s.trace.append)
        assert v.undo_token is None
        assert not v.undo_statuses(token, s.trace.append)
        assert v.status_of_entry(key) == StatusRecord(KNOWN, StatusSource.LEARNER, MARK)
        assert db.status_changes()[-2] == HISTORY[0]
        assert len(db.status_changes()) == 3


def test_mark_replaces_estimate_and_legacy_learning_without_undo() -> None:
    with closing(database()) as db:
        db.save_status(StoredStatus(FIRST, "new", "estimated", OLD))
        db.save_lookups(StoredLookups(FIRST, 2, 0, OLD, 0))
        db.save_status(StoredStatus(SECOND, "learning", "learner", OLD))
        s = Session(db)
        v = s.words
        assert v.status_of_entry(FIRST) == StatusRecord(
            NEW, StatusSource.ESTIMATED, OLD
        )
        assert v.status_of_entry(SECOND) == StatusRecord(NEW, StatusSource.LEARNER, OLD)
        assert v.mark_statuses([FIRST, SECOND], KNOWN, s.trace.append)
        assert v.undo_token is None
        assert v.status_of_entry(FIRST) == StatusRecord(
            KNOWN, StatusSource.LEARNER, MARK
        )
        assert v.status_of_entry(SECOND) == StatusRecord(
            KNOWN, StatusSource.LEARNER, MARK
        )


def test_later_write_even_at_same_time_invalidates_the_whole_inverse() -> None:
    with closing(database()) as db:
        s = Session(db)
        v = s.words
        assert v.mark_statuses([FIRST, SECOND], KNOWN, s.trace.append)
        token = v.undo_token
        assert token is not None
        v.looked_up(facts(OTHER), False)
        assert (
            v.apply_from_server([WordStatusChanged(FIRST, NEW, OLD)], lambda _: None)
            == 0
        )
        assert v.undo_token is token
        v.set_status(SECOND, NEW)
        v.set_status(SECOND, KNOWN)
        assert v.status_of_entry(FIRST) == StatusRecord(
            KNOWN, StatusSource.LEARNER, MARK
        )
        assert v.status_of_entry(SECOND) == StatusRecord(
            KNOWN, StatusSource.LEARNER, MARK + timedelta(milliseconds=2)
        )
        assert v.undo_token is None
        assert not v.undo_statuses(token, s.trace.append)
        assert v.mark_statuses([FIRST], NEW, s.trace.append)
        other = v.undo_token
        assert other is not None
        v.looked_up(facts(FIRST), False)
        assert not v.undo_statuses(other, s.trace.append)
        assert v.lookups(FIRST) == LookupCount(4, 4, MARK, 0)
        assert v.mark_statuses([FIRST], KNOWN, s.trace.append)
        assert v.undo_token is not None
        v.delete_learning_data()
        assert v.undo_token is None
        assert db.load().statuses == []


def test_receipt_during_arrival_capture_cannot_strand_the_caller() -> None:
    with worker() as (s, store):
        v = s.words
        assert v.mark_statuses([FIRST, SECOND], KNOWN, s.trace.append)
        deliver = s.receipt()

        class Arrival(list):
            def __iter__(self):
                deliver()
                return super().__iter__()

        with pytest.raises(NotAdmitted):
            v.apply_from_server(
                Arrival([WordStatusChanged(FIRST, NEW, REMOTE)]),
                lambda _: None,
                done=s.trace.append,
            )
        assert s.trace == [*NOTICES, COMMIT]
        assert v.mark_statuses([OTHER], KNOWN, s.trace.append)
        s.receipt()()
        assert s.trace == [
            *NOTICES,
            COMMIT,
            WordStatusChanged(OTHER, KNOWN, MARK),
            REFRESH,
            COMMIT,
        ]
        assert v.status_of_entry(FIRST) == StatusRecord(
            KNOWN, StatusSource.LEARNER, MARK
        )
        assert store.status_changes() == [
            *HISTORY,
            StoredStatusChange(OTHER, "ignored", "known", "learner", MARK),
        ]


def test_reservation_covers_planning_publication_and_accepted_work() -> None:
    with worker() as (s, store):
        v = s.words
        denied = []

        def attempt(where: object) -> None:
            try:
                v.set_status(OTHER, KNOWN)
            except NotAdmitted:
                denied.append(where)

        def selected() -> Iterator[EntryId]:
            attempt("plan")
            yield FIRST
            yield SECOND

        def complete(result: StatusBatchResult) -> None:
            s.trace.append(result)
            attempt("result")
            raise LookupError

        def broken(event: object) -> None:
            raise ValueError

        with pytest.raises(ValueError):
            v.mark_statuses([], WordStatus.IGNORED, s.trace.append)
        v.subscribe(broken)
        v.subscribe(attempt)
        assert v.mark_statuses(selected(), KNOWN, complete)
        deliver = s.receipt()
        with pytest.raises(NotAdmitted):
            store._worker.submit(deliver).result(timeout=WAIT)
        with pytest.raises(NotAdmitted):
            store._worker.submit(v.set_status, FIRST, NEW).result(timeout=WAIT)
        for call in (
            lambda: v.mark_statuses([OTHER], NEW, s.trace.append),
            lambda: v.undo_statuses(object(), s.trace.append),
            lambda: v.set_statuses([FIRST], NEW, StatusSource.IMPORTED),
            lambda: v.set_known_words(20),
            lambda: v.looked_up(facts(FIRST), True),
            lambda: v.apply_from_server([], lambda _: None),
            lambda: v.follow_merged_entries([FIRST]),
            lambda: v.unsave(OTHER),
            lambda: v.caption_finished("c", (), False),
            v.delete_learning_data,
        ):
            with pytest.raises(NotAdmitted):
                call()
        v.looked_up(facts(FIRST), False, done=attempt)
        events = [WordStatusChanged(FIRST, NEW, OLD)]
        v.apply_from_server(events, lambda _: None, done=attempt)
        events.clear()
        events.append(WordStatusChanged(FIRST, NEW, REMOTE))
        with pytest.raises(NotAdmitted):
            v.looked_up(facts(FIRST), True, done=s.trace.append)
        assert s.trace == []
        deliver()
        assert denied == [
            "plan",
            *NOTICES,
            "result",
            WordLookedUp(FIRST, MARK),
            True,
            0,
        ]
        assert s.trace == [*NOTICES, COMMIT, WordLookedUp(FIRST, MARK)]
        assert v.status_error is ValueError
        assert store.status_changes() == HISTORY
        assert store.load().lookups == [StoredLookups(FIRST, 4, 4, MARK, 0)]
        v.set_status(OTHER, NEW)
        assert s.trace[-2:] == [WordStatusChanged(OTHER, NEW, MARK), REFRESH]


def test_drain_waits_for_old_callbacks_and_ignores_old_receipts() -> None:
    with worker() as (s, store):
        v = s.words

        def dispose() -> None:
            store.close()
            s.trace.append("closed")

        assert v.mark_statuses([FIRST, SECOND], KNOWN, s.trace.append)
        first = s.receipt()
        first()
        token = v.undo_token
        assert token is not None
        assert v.mark_statuses([SECOND], NEW, s.trace.append)
        second = s.receipt()
        first()
        assert s.trace == [*NOTICES, COMMIT]
        assert visible(v) == MARKED
        v.looked_up(facts(FIRST), True, done=s.trace.append)
        v.drain_statuses(dispose)
        with pytest.raises(NotAdmitted):
            v.apply_from_server([], lambda _: None, done=s.trace.append)
        assert s.trace == [*NOTICES, COMMIT]
        second()
        assert s.trace == [
            *NOTICES,
            COMMIT,
            WordStatusChanged(SECOND, NEW, MARK + timedelta(milliseconds=1)),
            REFRESH,
            COMMIT,
            WordLookedUp(FIRST, MARK),
            True,
            "closed",
        ]
        assert v.undo_token is None
        with pytest.raises(NotAdmitted):
            v.drain_statuses(dispose)
        with pytest.raises(NotAdmitted):
            v.set_status(OTHER, NEW)

    with worker() as (new, _):
        assert new.words.mark_statuses([FIRST], KNOWN, new.trace.append)
        second()
        assert new.trace == []
        assert visible(new.words) == BEFORE
        new.receipt()()
        first()
        assert not new.words.undo_statuses(token, new.trace.append)
        assert new.trace == [WordStatusChanged(FIRST, KNOWN, MARK), REFRESH, COMMIT]
        assert s.trace.count("closed") == 1


def test_rollback_processes_accepted_requests_on_prior_state() -> None:
    def reject(db: SqliteLearningStore) -> None:
        db._db.execute("""
            CREATE TEMP TRIGGER stop BEFORE INSERT ON statuses
            WHEN NEW.entry_id='a' BEGIN SELECT RAISE(ABORT, 'second'); END
        """)

    with worker(reject) as (s, store):
        v = s.words
        assert v.mark_statuses([FIRST, SECOND], KNOWN, s.trace.append)
        s.clock.now = CLICK
        v.looked_up(facts(FIRST), True, done=s.trace.append)
        v.apply_from_server(
            [WordStatusChanged(FIRST, KNOWN, REMOTE)],
            lambda _: None,
            done=s.trace.append,
        )
        s.receipt()()
        assert s.trace == [FAIL, WordLookedUp(FIRST, CLICK), True, REFRESH, 1]
        assert v.lookups(FIRST) == LookupCount(5, 3, CLICK, 2)
        assert store.load().lookups == [StoredLookups(FIRST, 5, 3, CLICK, 2)]
        assert store.status_changes() == [
            StoredStatusChange(FIRST, "new", "known", "server", REMOTE)
        ]


@pytest.mark.parametrize(
    "result",
    [
        StatusBatchResult.REJECTED,
        StatusBatchResult.UNCERTAIN,
        StatusBatchResult.DAMAGED,
    ],
)
def test_unusable_writer_seals_admission_and_finishes_waiters(
    result: StatusBatchResult,
) -> None:
    armed = Event()

    class Fault(sqlite3.Connection):
        def execute(self, sql: str, parameters: Any = (), /) -> sqlite3.Cursor:
            if (
                armed.is_set()
                and sql == "BEGIN IMMEDIATE"
                and result is StatusBatchResult.DAMAGED
            ):
                error = sqlite3.DatabaseError("synthetic")
                error.sqlite_errorname = "SQLITE_CORRUPT"
                raise error
            cursor = super().execute(sql, parameters)
            if (
                armed.is_set()
                and sql == "COMMIT"
                and result is StatusBatchResult.UNCERTAIN
            ):
                raise sqlite3.OperationalError("reply lost")
            return cursor

    with (
        patch.object(sqlite3, "connect", partial(sqlite3.connect, factory=Fault)),
        worker() as (s, store),
    ):
        armed.set()
        if result is StatusBatchResult.REJECTED:
            store.close()
        v = s.words
        assert v.mark_statuses([FIRST, SECOND], KNOWN, s.trace.append)
        v.looked_up(facts(FIRST), True, done=s.trace.append)
        v.apply_from_server([], lambda _: None, done=s.trace.append)
        deliver = s.receipt()
        deliver()
        deliver()
        assert s.trace == [result, False, None]
        assert visible(v) == BEFORE
        with pytest.raises(NotAdmitted):
            v.mark_statuses([FIRST], KNOWN, s.trace.append)
        with pytest.raises(NotAdmitted):
            v.set_status(FIRST, NEW)
        v.drain_statuses(lambda: s.trace.append("drained"))
        assert s.trace[-1] == "drained"


@pytest.mark.parametrize("replacement", [None, facts(OTHER)])
def test_unresolved_or_remapped_target_refuses_whole_selection(
    replacement: EntryFacts | None,
) -> None:
    with closing(database()) as db:

        def resolve(key: EntryId, scheme: str) -> EntryFacts | None:
            return replacement if key == SECOND else facts(key)

        v = Vocabulary(
            db,
            resolve,
            "en-frequency",
            clock=Clock(MARK),
            status_post=SimpleQueue[Callable[[], None]]().put,
        )
        before = db.load()
        trace: list[object] = []
        v.subscribe(trace.append)
        with pytest.raises(ValueError):
            v.mark_statuses([FIRST, SECOND], KNOWN, trace.append)
        assert db.load() == before
        assert db.status_changes() == []
        assert trace == []
        assert v.mark_statuses([FIRST], KNOWN, trace.append)
        assert trace == [WordStatusChanged(FIRST, KNOWN, MARK), REFRESH, COMMIT]


def test_explicit_new_replaces_estimate_and_legacy_learning() -> None:
    with closing(database()) as db:
        db.save_status(StoredStatus(FIRST, "new", "estimated", OLD))
        db.save_lookups(StoredLookups(FIRST, 2, 0, OLD, 0))
        db.save_status(StoredStatus(SECOND, "learning", "learner", OLD))
        s = Session(db)
        v = s.words
        assert v.mark_statuses([FIRST, SECOND], NEW, s.trace.append)
        assert s.trace == [
            WordStatusChanged(FIRST, NEW, MARK),
            WordStatusChanged(SECOND, NEW, MARK),
            REFRESH,
            COMMIT,
        ]
        assert (
            v.status_of_entry(FIRST)
            == v.status_of_entry(SECOND)
            == StatusRecord(NEW, StatusSource.LEARNER, MARK)
        )
        assert v.undo_token is None


def test_connection_cannot_read_a_prefix_of_the_mark() -> None:
    # Force a scheduling point between entries even with dict.update under the GIL.
    attempted = Event()
    gate = Lock()

    class ObservedLock:
        def __enter__(self) -> None:
            if not gate.acquire(blocking=False):
                attempted.set()
                assert gate.acquire(timeout=WAIT)

        def __exit__(self, *args: object) -> None:
            gate.release()

    with patch.object(status_owner, "Lock", ObservedLock), worker() as (s, store):
        v = s.words
        before = {
            WordStatusChanged(FIRST, NEW, OLD),
            WordStatusChanged(SECOND, NEW, OLD),
            WordStatusChanged(OTHER, WordStatus.IGNORED, OLD),
        }
        after = {
            WordStatusChanged(FIRST, KNOWN, MARK),
            WordStatusChanged(SECOND, KNOWN, MARK),
            WordStatusChanged(OTHER, WordStatus.IGNORED, OLD),
        }
        update = Watched.update
        reads = []
        callbacks = []

        def read() -> set:
            snapshot = set(v.learning_state())
            attempted.set()
            return snapshot

        def pause(rows: Watched, values: dict) -> None:
            update(rows, {FIRST: values[FIRST]})
            reads.append(store._worker.submit(read))
            assert attempted.wait(WAIT)
            update(rows, {SECOND: values[SECOND]})

        def observe(event: object) -> None:
            callbacks.append(
                set(store._worker.submit(v.learning_state).result(timeout=WAIT))
            )

        v.subscribe(observe)
        assert v.mark_statuses([FIRST, SECOND], KNOWN, s.trace.append)
        deliver = s.receipt()
        assert (
            set(store._worker.submit(v.learning_state).result(timeout=WAIT)) == before
        )
        with patch.object(Watched, "update", pause):
            deliver()
        assert [f.result(timeout=WAIT) for f in reads] == [after]
        assert callbacks == [after, after, after]
        assert s.trace == [*NOTICES, COMMIT]


def test_partial_arrival_failure_finishes_callbacks_and_blocks_writes() -> None:
    with worker() as (s, store):
        v = s.words
        assert v.mark_statuses([FIRST], KNOWN, s.trace.append)

        def unavailable(key: EntryId) -> None:
            raise LookupError

        v.apply_from_server(
            [WordStatusChanged(FIRST, WordStatus.LEARNING, REMOTE)],
            unavailable,
            done=s.trace.append,
        )
        v.looked_up(facts(FIRST), True, done=s.trace.append)
        s.receipt()()
        assert s.trace == [
            WordStatusChanged(FIRST, KNOWN, MARK),
            REFRESH,
            COMMIT,
            None,
            False,
        ]
        assert v.status_error is LookupError
        assert v.undo_token is None
        assert store.load().lookups == [StoredLookups(FIRST, 4, 3, OLD, 0)]
        with pytest.raises(NotAdmitted):
            v.set_status(FIRST, KNOWN)


def test_merge_invalidates_undo_and_the_old_cached_target() -> None:
    with closing(database()) as db:
        merged = False

        def resolve(key: EntryId, scheme: str) -> EntryFacts:
            return facts(OTHER if merged and key == FIRST else key)

        v = Vocabulary(
            db,
            resolve,
            "en-frequency",
            clock=Clock(MARK),
            status_post=SimpleQueue[Callable[[], None]]().put,
        )
        trace: list[object] = []
        assert v.status_of_entry(FIRST) == StatusRecord(NEW, StatusSource.LEARNER, OLD)
        assert v.mark_statuses([FIRST], KNOWN, trace.append)
        token = v.undo_token
        assert token is not None
        merged = True
        assert v.follow_merged_entries([FIRST]) == 1
        assert not v.undo_statuses(token, trace.append)
        with pytest.raises(ValueError):
            v.mark_statuses([FIRST], NEW, trace.append)
        assert trace == [COMMIT]
        assert v.lookups(OTHER) == LookupCount(4, 3, OLD, 0)
        assert db.load().lookups == [StoredLookups(OTHER, 4, 3, OLD, 0)]
        assert v.status_of_entry(OTHER) == StatusRecord(
            KNOWN, StatusSource.LEARNER, MARK
        )


def test_queued_lookups_demote_only_an_estimate_at_the_click_time() -> None:
    def estimate(db: SqliteLearningStore) -> None:
        db.save_status(StoredStatus(OTHER, "known", "estimated", OLD))
        db.save_lookups(StoredLookups(OTHER, 1, 0, OLD, 0))

    with worker(estimate) as (s, store):
        v = s.words
        assert v.mark_statuses([FIRST], KNOWN, s.trace.append)
        v.looked_up(facts(OTHER), False, done=s.trace.append)
        s.clock.now = CLICK
        v.looked_up(facts(OTHER), True, done=s.trace.append)
        s.clock.now = LATER
        s.receipt()()
        assert s.trace == [
            WordStatusChanged(FIRST, KNOWN, MARK),
            REFRESH,
            COMMIT,
            WordLookedUp(OTHER, MARK),
            True,
            WordLookedUp(OTHER, CLICK),
            REFRESH,
            True,
        ]
        assert v.status_of_entry(OTHER) == StatusRecord(
            NEW, StatusSource.ESTIMATED, CLICK
        )
        assert v.lookups(OTHER) == LookupCount(2, 1, CLICK, 0)
        assert store.status_changes() == [
            HISTORY[0],
            StoredStatusChange(OTHER, "known", "new", "estimated", CLICK),
        ]
        assert v.undo_token is not None


def test_newer_same_value_arrival_invalidates_replacement_token() -> None:
    with worker() as (s, store):
        v = s.words
        assert v.mark_statuses([FIRST, SECOND], KNOWN, s.trace.append)
        s.receipt()()
        old = v.undo_token
        assert old is not None
        assert v.mark_statuses([FIRST, SECOND], NEW, s.trace.append)
        s.receipt()()
        token = v.undo_token
        assert token is not None and token is not old
        assert not v.undo_statuses(old, s.trace.append)
        assert v.undo_token is token
        counts: list[int | None] = []
        v.apply_from_server(
            [WordStatusChanged(SECOND, NEW, REMOTE)], lambda _: None, done=counts.append
        )
        assert counts == [1]
        assert v.undo_token is None
        assert not v.undo_statuses(token, s.trace.append)
        assert s.posts.empty()
        assert v.status_of_entry(SECOND) == StatusRecord(
            NEW, StatusSource.LEARNER, REMOTE
        )
        assert store.status_changes()[-1] == StoredStatusChange(
            SECOND, "new", "new", "server", REMOTE
        )
        assert s.trace == [
            *NOTICES,
            COMMIT,
            WordStatusChanged(FIRST, NEW, MARK + timedelta(milliseconds=1)),
            WordStatusChanged(SECOND, NEW, MARK + timedelta(milliseconds=1)),
            REFRESH,
            COMMIT,
            REFRESH,
        ]


@pytest.mark.parametrize(
    "undo_clock", [LATER, MARK + timedelta(microseconds=500), MARK, OLD]
)
def test_undo_publishes_fresh_sync_event_and_blocks_late_mark_echo(
    undo_clock: datetime,
) -> None:
    """Undo must publish a strictly newer WordStatusChanged (at millisecond wire
    precision) so a late ack of the mark cannot flip the word back to Known."""
    from polyglotic_desktop.connection import protocol

    with closing(database()) as db:
        s = Session(db)
        v = s.words
        assert v.mark_statuses([FIRST], KNOWN, s.trace.append)
        token = v.undo_token
        assert token is not None
        s.clock.now = undo_clock
        s.trace.clear()
        assert v.undo_statuses(token, s.trace.append)
        restored = v.status_of_entry(FIRST)
        assert restored.status is NEW
        assert restored.source is StatusSource.LEARNER
        assert restored.at is not None and restored.at > MARK
        assert protocol.parse_at(protocol.at(restored.at)) > protocol.parse_at(
            protocol.at(MARK)
        )
        if undo_clock > MARK + timedelta(milliseconds=1):
            assert restored.at == undo_clock
        else:
            assert restored.at == MARK + timedelta(milliseconds=1)
        assert s.trace == [WordStatusChanged(FIRST, NEW, restored.at), REFRESH, COMMIT]
        # Late ack / server echo of the earlier mark must be ignored.
        assert (
            v.apply_from_server([WordStatusChanged(FIRST, KNOWN, MARK)], lambda _: None)
            == 0
        )
        assert v.status_of_entry(FIRST) == restored


@pytest.mark.parametrize(
    ("status", "source"),
    [
        ("known", "imported"),
        ("learning", "learner"),
    ],
)
def test_undo_refused_for_rows_unsafe_to_round_trip_on_sync(
    status: str, source: str
) -> None:
    """Imported and raw legacy learning rows cannot safely round-trip through
    WordStatusChanged without corrupting provenance or creating spurious saves;
    marking succeeds, and Undo is refused cleanly."""
    with closing(database()) as db:
        target = EntryId("protected")
        db.save_status(StoredStatus(target, status, source, OLD))
        s = Session(db)
        v = s.words
        assert v.mark_statuses([FIRST, target], KNOWN, s.trace.append)
        assert v.status_of_entry(FIRST) == StatusRecord(
            KNOWN, StatusSource.LEARNER, MARK
        )
        assert v.status_of_entry(target) == StatusRecord(
            KNOWN, StatusSource.LEARNER, MARK
        )
        assert v.undo_token is None
        assert not any(
            isinstance(e, WordStatusChanged) and e.status is WordStatus.LEARNING
            for e in s.trace
        )


@pytest.mark.parametrize("stored", [False, True])
def test_mark_and_undo_round_trip_for_absent_or_estimated_row(stored: bool) -> None:
    """Never-stored (absent) and estimated rows round-trip cleanly on Undo as
    learner-owned rows with a strictly newer monotonic sync timestamp."""
    with closing(database()) as db:
        target = EntryId("unmarked")
        if stored:
            db.save_status(StoredStatus(target, "new", "estimated", OLD))
            db.save_lookups(StoredLookups(target, 2, 0, OLD, 1))
        s = Session(db)
        v = s.words
        assert v.mark_statuses([target], KNOWN, s.trace.append)
        token = v.undo_token
        assert token is not None
        assert v.status_of_entry(target) == StatusRecord(
            KNOWN, StatusSource.LEARNER, MARK
        )
        s.trace.clear()
        # Same clock tick forces inverse() to bump by +1 ms for monotonic sync.
        assert v.undo_statuses(token, s.trace.append)
        restored = v.status_of_entry(target)
        assert restored.status is NEW
        assert restored.source is StatusSource.LEARNER
        assert restored.at is not None and restored.at > MARK
        assert s.trace == [WordStatusChanged(target, NEW, restored.at), REFRESH, COMMIT]
        assert (
            v.apply_from_server(
                [WordStatusChanged(target, KNOWN, MARK)], lambda _: None
            )
            == 0
        )
        reloaded = Vocabulary(db, facts, "en-frequency", clock=Clock(LATER))
        assert reloaded.status_of_entry(target) == restored
        if stored:
            assert reloaded.lookups(target).pinned_since_known == 1


@pytest.mark.parametrize("clock_step_ms", [0, -5_000])
def test_mark_after_undo_advances_timestamp_monotonically(
    clock_step_ms: int,
) -> None:
    """Re-marking within the same millisecond or after a backward clock step
    advances strictly past Undo's bumped timestamp so LWW sync keeps the re-mark."""
    with closing(database()) as db:
        s = Session(db)
        v = s.words

        assert v.mark_statuses([FIRST], KNOWN, s.trace.append)
        mark_at = v.status_of_entry(FIRST).at
        token = v.undo_token
        assert mark_at is not None and token is not None

        # Undo bumps +1 ms ahead of mark_at on the same clock tick.
        assert v.undo_statuses(token, s.trace.append)
        undo_at = v.status_of_entry(FIRST).at
        assert undo_at is not None and undo_at > mark_at

        # Same-ms tick or backward NTP clock step before re-marking.
        s.clock.now = MARK + timedelta(milliseconds=clock_step_ms)
        s.trace.clear()
        assert v.mark_statuses([FIRST], KNOWN, s.trace.append)
        remark_at = v.status_of_entry(FIRST).at
        assert remark_at is not None and remark_at > undo_at
        assert s.trace == [WordStatusChanged(FIRST, KNOWN, remark_at), REFRESH, COMMIT]
        # Late server echo of Undo must not overwrite the re-mark.
        assert (
            v.apply_from_server(
                [WordStatusChanged(FIRST, NEW, undo_at)], lambda _: None
            )
            == 0
        )
        assert v.status_of_entry(FIRST) == StatusRecord(
            KNOWN, StatusSource.LEARNER, remark_at
        )

        # Direct set_status() also clamps monotonically across backward clock steps.
        direct_clock = Clock(MARK + timedelta(milliseconds=clock_step_ms))
        direct = Vocabulary(db, facts, "en-frequency", clock=direct_clock)
        direct.set_status(FIRST, NEW)
        direct_at = direct.status_of_entry(FIRST).at
        assert direct_at is not None and direct_at > remark_at


def test_transient_busy_rejected_keeps_writer_usable() -> None:
    """A transient BEGIN IMMEDIATE failure (e.g. SQLITE_BUSY) on an open store
    reports REJECTED without permanently sealing Vocabulary."""
    busy = Event()

    class BusyOnce(sqlite3.Connection):
        def execute(self, sql: str, parameters: Any = (), /) -> sqlite3.Cursor:
            if busy.is_set() and sql == "BEGIN IMMEDIATE":
                busy.clear()
                raise sqlite3.OperationalError("database is locked")
            return super().execute(sql, parameters)

    with (
        patch.object(sqlite3, "connect", partial(sqlite3.connect, factory=BusyOnce)),
        worker() as (s, store),
    ):
        v = s.words
        assert v.has_status_owner
        busy.set()
        assert v.mark_statuses([FIRST], KNOWN, s.trace.append)
        s.receipt()()
        assert s.trace == [StatusBatchResult.REJECTED]
        assert store.status_writer_open
        # Subsequent mark must succeed instead of raising NotAdmitted.
        assert v.mark_statuses([FIRST], KNOWN, s.trace.append)
        s.receipt()()
        assert s.trace == [
            StatusBatchResult.REJECTED,
            WordStatusChanged(FIRST, KNOWN, MARK),
            REFRESH,
            COMMIT,
        ]
        assert v.status_of_entry(FIRST) == StatusRecord(
            KNOWN, StatusSource.LEARNER, MARK
        )


def test_listened_with_done_queues_behind_pending_mark() -> None:
    with worker() as (s, _store):
        v = s.words
        done: list[bool] = []
        assert v.mark_statuses([FIRST], KNOWN, s.trace.append)
        v.listened("video", done=done.append)
        s.clock.now = MARK + timedelta(seconds=10)
        v.listened("video", done=done.append)
        assert done == []
        s.receipt()()
        assert done == [False, True]
        assert v.listening() == 10.0
        assert not Vocabulary(database(), facts, "en-frequency").has_status_owner


def test_sealed_owner_reports_not_open() -> None:
    with worker() as (s, _store):
        v = s.words
        assert v.status_owner_open
        assert v.mark_statuses([FIRST], KNOWN, s.trace.append)
        # Busy with an in-flight batch is still open (worth retrying).
        assert v.status_owner_open
        v.drain_statuses(lambda: s.trace.append("drained"))
        # Once draining/closing, no further offer can ever admit.
        assert not v.status_owner_open
        s.receipt()()
        assert not v.status_owner_open
        assert not Vocabulary(database(), facts, "en-frequency").status_owner_open


def test_followups_overflow_drains_via_done_without_stranding() -> None:
    paused, release = Event(), Event()

    def pause() -> None:
        paused.set()
        if not release.wait(WAIT):
            raise TimeoutError

    def pause_after_reset(db: SqliteLearningStore) -> None:
        db._db.create_function("pause", 0, pause)
        db._db.execute("""
            CREATE TEMP TRIGGER first_reset AFTER INSERT ON lookups
            WHEN NEW.entry_id='z' AND NEW.pinned_since_known=0
            BEGIN SELECT pause(); END
        """)

    with worker(pause_after_reset) as (s, store):
        v = s.words
        pending: list[tuple[EntryId, datetime]] = []
        recorded: list[EntryId] = []

        def drain() -> None:
            while pending:
                entry, at = pending.pop(0)
                s.clock.now = at

                def finished(ok: bool, e: EntryId = entry) -> None:
                    assert ok
                    recorded.append(e)
                    drain()

                try:
                    v.looked_up(facts(entry), True, done=finished)
                except NotAdmitted:
                    pending.insert(0, (entry, at))
                    return

        try:
            assert v.mark_statuses([FIRST], KNOWN, s.trace.append)
            assert paused.wait(WAIT)
            for offset, entry in enumerate((FIRST, SECOND, OTHER, FIRST), start=1):
                pending.append((entry, MARK + timedelta(seconds=offset)))
                drain()
            # First two admitted to _waiting; 3rd and 4th wait in pending.
            assert len(pending) == 2
            assert recorded == []
        finally:
            release.set()
        s.receipt()()
        assert pending == []
        assert recorded == [FIRST, SECOND, OTHER, FIRST]
        assert store.load().lookups == [
            StoredLookups(SECOND, 1, 0, MARK + timedelta(seconds=2), 0),
            StoredLookups(OTHER, 1, 0, MARK + timedelta(seconds=3), 0),
            StoredLookups(FIRST, 6, 3, MARK + timedelta(seconds=4), 2),
        ]


def test_run_admitted_defers_direct_write_until_mark_finishes() -> None:
    with worker() as (s, _store):
        v = s.words
        assert v.mark_statuses([FIRST], KNOWN, s.trace.append)
        # Direct write while a batch is in flight defers cleanly via run_admitted.
        assert v.run_admitted(lambda: v.set_status(OTHER, KNOWN))
        assert v.status_of_entry(OTHER).status is WordStatus.IGNORED
        s.receipt()()
        assert v.status_of_entry(OTHER).status is KNOWN
        v.drain_statuses(lambda: s.trace.append("drained"))
        assert not v.run_admitted(lambda: v.set_status(OTHER, NEW))


def test_adopt_status_owner_thread_transfers_from_loader_thread() -> None:
    from concurrent.futures import ThreadPoolExecutor

    with closing(BackgroundLearningStore(database)) as store:
        with ThreadPoolExecutor(max_workers=1) as loader:
            v = loader.submit(
                lambda: Vocabulary(
                    store,
                    facts,
                    "en-frequency",
                    clock=Clock(MARK),
                    status_post=lambda cb: cb(),
                )
            ).result(timeout=WAIT)
        with pytest.raises(NotAdmitted):
            v.set_status(OTHER, KNOWN)
        v.adopt_status_owner_thread()
        v.set_status(OTHER, KNOWN)
        assert v.status_of_entry(OTHER).status is KNOWN


def test_passive_exception_still_runs_deferred_receipt_and_clears_busy() -> None:
    with worker() as (s, _store):
        v = s.words
        assert v.mark_statuses([FIRST], KNOWN, s.trace.append)
        deliver = s.receipt()
        with pytest.raises(RuntimeError, match="boom"), v.caption_delivery(object()):
            deliver()
            raise RuntimeError("boom")
        assert s.trace == [WordStatusChanged(FIRST, KNOWN, MARK), REFRESH, COMMIT]
        assert v.learning_failed
        assert v._owner is not None
        assert not v._owner._busy
        assert v._owner._ticket is None
        drained: list[str] = []
        v.drain_statuses(lambda: drained.append("drained"))
        assert drained == ["drained"]
