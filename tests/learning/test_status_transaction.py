"""A mark either reaches all three tables or leaves all of them alone."""

from __future__ import annotations

import sqlite3
from collections.abc import Callable, Iterator
from contextlib import closing
from datetime import UTC, datetime
from functools import partial
from queue import SimpleQueue
from threading import Event, get_ident
from typing import Any
from unittest.mock import patch

import pytest
from tests.learning.fakes import MemoryLearningStore

from polyglotic_desktop.adapters.background_learning import BackgroundLearningStore
from polyglotic_desktop.adapters.sqlite_learning import SqliteLearningStore
from polyglotic_desktop.ports.learning import (
    SetAsideLearningData,
    StatusBatch,
    StatusBatchResult,
    StoredLookups,
    StoredStatus,
    StoredStatusChange,
    StoredStatusEdit,
)

_THEN = datetime(2026, 1, 1, tzinfo=UTC)
_NOW = datetime(2026, 1, 2, tzinfo=UTC)
_OLD = ("z", "known", "imported", _THEN.isoformat())
_OTHER = ("m", "ignored", "learner", _THEN.isoformat())
_LOOKUP = ("z", 4, 3, _THEN.isoformat(), 2)
_EARLIER = (1, "z", "new", "known", "imported", _THEN.isoformat())
_BEFORE = ([_OTHER, _OLD], [_LOOKUP], [_EARLIER])
_AFTER = (
    [
        ("a", "new", "learner", _NOW.isoformat()),
        _OTHER,
        ("z", "new", "learner", _NOW.isoformat()),
    ],
    [("z", 4, 3, _THEN.isoformat(), 0)],
    [
        _EARLIER,
        (2, "z", "known", "new", "learner", _NOW.isoformat()),
        (3, "a", "new", "new", "learner", _NOW.isoformat()),
    ],
)


_EDITS = (
    StoredStatusEdit(
        StoredStatus("z", "new", "learner", _NOW),
        StoredLookups("z", 4, 3, _THEN, 0),
        StoredStatusChange("z", "known", "new", "learner", _NOW),
    ),
    StoredStatusEdit(
        StoredStatus("a", "new", "learner", _NOW),
        None,
        StoredStatusChange("a", "new", "new", "learner", _NOW),
    ),
)


class Writer:
    """Set traps and inspect raw rows on the connection's own thread."""

    def __init__(self, background: bool) -> None:
        self.owner = get_ident()
        self.posts: SimpleQueue[Callable[[], None]] = SimpleQueue()
        self.results: list[tuple[int, StatusBatchResult]] = []
        self.attempts: list[str] = []

        def open_store() -> SqliteLearningStore:
            self.sql = SqliteLearningStore(":memory:")
            self.db = self.sql._db
            self.db.create_function("attempt", 1, self.attempts.append)
            self.sql.save_status(StoredStatus("z", "known", "imported", _THEN))
            self.sql.save_status(StoredStatus("m", "ignored", "learner", _THEN))
            self.sql.save_lookups(StoredLookups("z", 4, 3, _THEN, 2))
            self.sql.add_status_changes(
                [StoredStatusChange("z", "new", "known", "imported", _THEN)]
            )
            return self.sql

        self.store = BackgroundLearningStore(open_store) if background else open_store()

    def inspect[T](self, read: Callable[[sqlite3.Connection], T]) -> T:
        if isinstance(self.store, BackgroundLearningStore):
            return self.store._worker.submit(read, self.db).result()
        return read(self.db)

    def abort(self, table: str, entry: str, action: str = "ABORT") -> None:
        self.inspect(
            lambda db: db.execute(
                f"""CREATE TEMP TRIGGER fail BEFORE INSERT ON {table}
            WHEN NEW.entry_id = '{entry}' BEGIN
                SELECT attempt(NEW.entry_id);
                SELECT RAISE({action}, 'synthetic failure');
            END"""
            )
        )

    def check_rows(self, expected: tuple[list[tuple], ...]) -> None:
        def read(db: sqlite3.Connection) -> tuple[list[tuple], ...]:
            assert not db.in_transaction
            return tuple(
                db.execute(f"SELECT * FROM {table} ORDER BY 1").fetchall()
                for table in ("statuses", "lookups", "status_history")
            )

        assert self.inspect(read) == expected

    def done(self, result: StatusBatchResult) -> None:
        self.results.append((get_ident(), result))

    def submit(self, edits: StatusBatch = _EDITS) -> None:
        self.store.submit_status_batch(edits, self.posts.put, self.done)

    def drain(self) -> None:
        if isinstance(self.store, BackgroundLearningStore):
            self.store.flush()

    def expect(self, result: StatusBatchResult) -> None:
        if isinstance(self.store, BackgroundLearningStore):
            assert not self.results
            self.posts.get_nowait()()
        assert self.posts.empty()
        assert self.results == [(self.owner, result)]
        self.results.clear()


@pytest.fixture(params=[False, True], ids=["direct", "background"])
def writer(request: pytest.FixtureRequest) -> Iterator[Writer]:
    writer = Writer(request.param)
    try:
        yield writer
    finally:
        writer.store.close()


def test_second_status_failure_leaves_all_rows_unchanged(writer: Writer) -> None:
    writer.abort("statuses", "a")
    writer.submit()
    writer.check_rows(_BEFORE)
    assert writer.attempts == ["a"]
    writer.expect(StatusBatchResult.FAILED)


def test_history_failure_leaves_writer_reusable(writer: Writer) -> None:
    writer.abort("status_history", "a")
    writer.submit()
    writer.check_rows(_BEFORE)
    assert writer.attempts == ["a"]
    writer.expect(StatusBatchResult.FAILED)

    writer.inspect(lambda db: db.execute("DROP TRIGGER fail"))
    writer.submit()
    writer.check_rows(_AFTER)
    writer.expect(StatusBatchResult.COMMITTED)


@pytest.mark.parametrize(
    ("table", "action", "count"),
    [
        ("lookups", "ABORT", 2),
        ("statuses", "ROLLBACK", 2),
        ("status_history", "ABORT", 1),
    ],
)
def test_rollback_preserves_evidence(
    writer: Writer, table: str, action: str, count: int
) -> None:
    writer.abort(table, "z", action)
    writer.submit(_EDITS[:count])
    writer.check_rows(_BEFORE)
    assert writer.attempts == ["z"]
    writer.expect(StatusBatchResult.FAILED)


@pytest.mark.parametrize("denied", ["BEGIN", "COMMIT"])
@pytest.mark.parametrize(
    "decision", [sqlite3.SQLITE_DENY, sqlite3.SQLITE_IGNORE], ids=["deny", "ignore"]
)
def test_next_write_after_rejected_commit_starts_clean(
    writer: Writer, denied: str, decision: int
) -> None:
    def deny(code: int, verb: str | None, *_: object) -> int:
        if code == sqlite3.SQLITE_TRANSACTION and verb == denied:
            return decision
        return sqlite3.SQLITE_OK

    writer.inspect(lambda db: db.set_authorizer(deny))
    writer.submit()
    writer.check_rows(_BEFORE)
    writer.expect(
        StatusBatchResult.REJECTED if denied == "BEGIN" else StatusBatchResult.FAILED
    )
    # Reprepare even a cached statement compiled as a no-op.
    writer.inspect(lambda db: db.set_authorizer(lambda *_: sqlite3.SQLITE_OK))
    writer.submit()
    writer.check_rows(_AFTER)
    writer.expect(StatusBatchResult.COMMITTED)


@pytest.mark.parametrize("table", ["statuses", "lookups", "status_history"])
def test_skipped_row_does_not_commit_a_partial_batch(
    writer: Writer, table: str
) -> None:
    writer.inspect(
        lambda db: db.execute(
            f"""CREATE TEMP TRIGGER skip BEFORE INSERT ON {table}
            WHEN NEW.entry_id = 'z' BEGIN SELECT RAISE(IGNORE); END"""
        )
    )
    writer.submit()
    writer.check_rows(_BEFORE)
    writer.expect(StatusBatchResult.FAILED)


def test_rejection_leaves_an_existing_transaction_alone(writer: Writer) -> None:
    writer.inspect(lambda db: db.execute("BEGIN"))
    writer.submit()
    assert writer.inspect(lambda db: db.in_transaction)
    writer.expect(StatusBatchResult.REJECTED)
    writer.inspect(lambda db: db.execute("COMMIT"))
    writer.check_rows(_BEFORE)


@pytest.mark.parametrize("damaged", [False, True], ids=["closed", "damaged"])
def test_closed_or_damaged_writer_completes_once(writer: Writer, damaged: bool) -> None:
    told: list[SetAsideLearningData | None] = []
    if damaged:
        if isinstance(writer.store, BackgroundLearningStore):
            writer.store.on_damaged = told.append
        writer.inspect(lambda db: db.deserialize(b"x" * 4096))
        writer.submit()
        writer.drain()
        writer.expect(StatusBatchResult.DAMAGED)
    else:
        writer.store.close()
    writer.submit()
    if damaged:
        writer.drain()
        if isinstance(writer.store, BackgroundLearningStore):
            assert writer.store.out and told == [None]
    writer.expect(StatusBatchResult.REJECTED)


@pytest.mark.parametrize(
    "decision", [sqlite3.SQLITE_DENY, sqlite3.SQLITE_IGNORE], ids=["deny", "ignore"]
)
def test_scrub_failure_cannot_reclassify_commit(writer: Writer, decision: int) -> None:
    checkpoints: list[bool] = []

    def deny_once(code: int, name: str | None, *_: object) -> int:
        if code == sqlite3.SQLITE_PRAGMA and name == "wal_checkpoint":
            checkpoints.append(writer.db.in_transaction)
            if len(checkpoints) == 1:
                return decision
        return sqlite3.SQLITE_OK

    def owe_checkpoint(db: sqlite3.Connection) -> None:
        writer.sql._scrub_owed = True
        db.set_authorizer(deny_once)

    writer.inspect(owe_checkpoint)
    writer.submit()
    writer.check_rows(_AFTER)
    writer.expect(StatusBatchResult.COMMITTED)
    assert checkpoints == [False]
    assert writer.inspect(lambda _: writer.sql._scrub_owed)
    writer.inspect(lambda db: db.set_authorizer(deny_once))
    writer.store.save_status(StoredStatus("m", "ignored", "learner", _THEN))
    writer.check_rows(_AFTER)
    assert checkpoints == [False, False]
    assert not writer.inspect(lambda _: writer.sql._scrub_owed)


def test_failed_rollback_quarantines_writer(writer: Writer) -> None:
    writer.abort("status_history", "a")

    def deny(code: int, verb: str | None, *_: object) -> int:
        if code == sqlite3.SQLITE_TRANSACTION and verb == "ROLLBACK":
            return sqlite3.SQLITE_DENY
        return sqlite3.SQLITE_OK

    writer.inspect(lambda db: db.set_authorizer(deny))
    writer.submit()
    writer.drain()
    writer.expect(StatusBatchResult.UNCERTAIN)
    assert writer.attempts == ["a"]
    with pytest.raises(sqlite3.ProgrammingError, match="closed"):
        writer.inspect(lambda db: db.execute("SELECT 1"))
    writer.submit()
    writer.drain()
    writer.expect(StatusBatchResult.REJECTED)
    assert writer.attempts == ["a"]


def test_success_is_complete_at_first_notification(writer: Writer) -> None:
    events: list[tuple[str, bool]] = []

    def trace(statement: str) -> None:
        if statement.startswith(("BEGIN", "COMMIT", "ROLLBACK")):
            events.append((statement, writer.db.in_transaction))

    def post(callback: Callable[[], None]) -> None:
        events.append(("posted", writer.db.in_transaction))
        writer.posts.put(callback)

    def done(result: StatusBatchResult) -> None:
        assert get_ident() == writer.owner
        writer.check_rows(_AFTER)
        writer.done(result)

    writer.inspect(lambda db: db.set_trace_callback(trace))
    writer.store.submit_status_batch(_EDITS, post, done)
    writer.drain()
    writer.expect(StatusBatchResult.COMMITTED)
    expected = [("BEGIN IMMEDIATE", False), ("COMMIT", True)]
    if isinstance(writer.store, BackgroundLearningStore):
        expected.append(("posted", False))
    assert events == expected


def test_close_drains_accepted_batch_and_rejects_new_work() -> None:
    started, release = Event(), Event()
    writer = Writer(background=True)
    store = writer.store
    assert isinstance(store, BackgroundLearningStore)
    held: list[bool] = []

    def hold() -> None:
        started.set()
        held.append(release.wait(5))

    def pause_history(db: sqlite3.Connection) -> None:
        db.create_function("hold", 0, hold)
        db.execute("""CREATE TEMP TRIGGER pause BEFORE INSERT ON status_history
                      WHEN NEW.entry_id = 'a' BEGIN SELECT hold(); END""")

    shutdown = store._worker.shutdown

    def closing_queue(wait: bool) -> None:
        # The close job is queued but the executor still accepts submissions.
        try:
            writer.submit()
            writer.expect(StatusBatchResult.REJECTED)
        finally:
            release.set()
            shutdown(wait=wait)

    with closing(store):
        writer.inspect(pause_history)
        writer.submit()
        assert started.wait(5)
        assert not writer.results and writer.posts.empty()
        with patch.object(store._worker, "shutdown", closing_queue):
            store.close()
        assert held == [True]
        writer.expect(StatusBatchResult.COMMITTED)


@pytest.mark.parametrize("background", [False, True], ids=["direct", "background"])
def test_lost_commit_reply_never_promises_rollback(background: bool) -> None:
    lose_reply = Event()
    observed: list[list[tuple]] = []

    class LostReply(sqlite3.Connection):
        def execute(self, sql: str, parameters: Any = (), /) -> sqlite3.Cursor:
            cursor = super().execute(sql, parameters)
            if sql == "COMMIT" and lose_reply.is_set():
                assert not self.in_transaction
                observed.append(
                    self.execute("SELECT * FROM status_history ORDER BY id").fetchall()
                )
                raise sqlite3.OperationalError("reply lost")
            return cursor

    with patch.object(sqlite3, "connect", partial(sqlite3.connect, factory=LostReply)):
        writer = Writer(background)
    with closing(writer.store):
        lose_reply.set()
        writer.submit()
        writer.drain()
        writer.expect(StatusBatchResult.UNCERTAIN)
        writer.submit()
        writer.drain()
        writer.expect(StatusBatchResult.REJECTED)
        assert observed == [_AFTER[2]]


def test_executor_rejection_posts_once_without_writing() -> None:
    writer = Writer(background=True)
    with closing(writer.store) as store:
        assert isinstance(store, BackgroundLearningStore)
        with patch.object(store._worker, "submit", side_effect=RuntimeError):
            writer.submit()
        writer.expect(StatusBatchResult.REJECTED)
        writer.check_rows(_BEFORE)


def test_failing_listener_cannot_reclassify_commit(writer: Writer) -> None:
    def listener(result: StatusBatchResult) -> None:
        writer.done(result)
        raise ValueError("listener")

    with pytest.raises(ValueError, match="listener"):
        writer.store.submit_status_batch(_EDITS, writer.posts.put, listener)
        writer.drain()
        writer.posts.get_nowait()()
    assert writer.posts.empty()
    assert writer.results == [(writer.owner, StatusBatchResult.COMMITTED)]
    writer.check_rows(_AFTER)


def test_memory_store_completes_inline_after_history() -> None:
    store = MemoryLearningStore()
    store.save_lookups(StoredLookups("z", 4, 3, _THEN, 2))
    results = []

    def done(result: StatusBatchResult) -> None:
        assert store.load().statuses == [edit.status for edit in _EDITS]
        assert store.load().lookups == [StoredLookups("z", 4, 3, _THEN, 0)]
        assert store.status_changes() == [edit.history for edit in _EDITS]
        results.append(result)

    store.submit_status_batch(_EDITS, lambda _: pytest.fail("posted"), done)
    assert results == [StatusBatchResult.COMMITTED]
