"""A live session keeps counting while its exclusive writer decides a mark."""

import sqlite3
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from functools import partial
from threading import Event
from typing import Any
from unittest.mock import patch

import pytest
from tests.learning.test_status_owner import (
    COMMIT,
    FAIL,
    FIRST,
    KNOWN,
    MARK,
    NEW,
    OLD,
    OTHER,
    REMOTE,
    SECOND,
    WAIT,
    facts,
)
from tests.learning.test_status_owner import worker as _base_worker

from polyglotic_desktop.adapters.sqlite_learning import SqliteLearningStore
from polyglotic_desktop.app.listening.caption_feed import CaptionSessionRecord
from polyglotic_desktop.app.listening.learning_delivery import LearningDelivery
from polyglotic_desktop.core.learning.coverage import Coverage
from polyglotic_desktop.core.learning.status_owner import NotAdmitted
from polyglotic_desktop.core.learning.vocabulary import (
    Changed,
    Vocabulary,
    VocabularyChanged,
)
from polyglotic_desktop.core.listening.captions import (
    CaptionKind,
    CaptionUpdate,
    Clause,
    Language,
)
from polyglotic_desktop.core.listening.history import CaptionHistory
from polyglotic_desktop.core.listening.sources import SourceId
from polyglotic_desktop.core.listening.timing import CaptionId
from polyglotic_desktop.core.shared import EntryId, WordInLine, WordStatusChanged
from polyglotic_desktop.ports.learning import (
    StatusBatchResult,
    StoredCoverage,
    StoredListening,
    StoredStatus,
)


@contextmanager
def worker(
    prepare: Callable[[SqliteLearningStore], None] | None = None,
) -> Iterator[tuple[Any, Any]]:
    def seed(db: SqliteLearningStore) -> None:
        db.save_status(StoredStatus(SECOND, "known", "learner", OLD))
        if prepare is not None:
            prepare(db)

    with _base_worker(seed) as opened:
        yield opened


PC, APP = SourceId("pc"), SourceId("app")
EN = Language("en")
COUNTED = VocabularyChanged(Changed.EXPOSURES)


class Tools:
    ready = True

    def __init__(self, vocabulary: Vocabulary) -> None:
        self.vocabulary = vocabulary
        self.every: tuple[Tools, ...] = (self,)

    def of(self, language: str | None) -> "Tools":
        return self

    def learns(self, caption_language: str | None) -> bool:
        return caption_language == EN

    def is_basic(self, language: str | None) -> bool:
        return False

    def words_in(
        self, line: str, *, said: Sequence[tuple[int, int, str]] = ()
    ) -> list[WordInLine]:
        return [
            WordInLine(i, i + 1, facts(EntryId(char))) for i, char in enumerate(line)
        ]


def finish(
    cid: str, text: str = "z", source: SourceId = PC, replaces: tuple[str, ...] = ()
) -> CaptionUpdate:
    return CaptionUpdate(
        CaptionId(cid),
        source,
        CaptionKind.FINISHED,
        (Clause(text),),
        EN,
        replaces=tuple(map(CaptionId, replaces)),
    )


def deliver(record: CaptionSessionRecord, update: CaptionUpdate) -> None:
    try:
        assert record.apply(update)
    finally:
        record.clear_last_split()


@pytest.mark.parametrize("pending", [False, True])
def test_full_owner_and_drain_preserve_accepted_work(pending: bool) -> None:
    with worker() as (session, store):
        v = session.words
        history = CaptionHistory(max_captions=1)
        record = CaptionSessionRecord(history, Tools(v))
        callbacks: list[object] = []
        assert v.mark_statuses([FIRST], KNOWN, callbacks.append)
        receipt = session.receipt()
        if not pending:
            receipt()
        v.looked_up(facts(OTHER), False, done=callbacks.append)
        v.apply_from_server([], lambda _: None, done=callbacks.append)
        if pending:
            with pytest.raises(NotAdmitted):
                v.looked_up(facts(OTHER), False, done=callbacks.append)
        refused = 0
        for cid in "abc":
            try:
                deliver(record, finish(cid))
            except NotAdmitted:
                refused += 1
        assert [c.caption_id for c in history.captions] == ["c"]
        assert (refused, v.exposures(FIRST).heard, record.take_new_word_count()) == (
            0,
            3,
            1,
        )
        v.drain_statuses(lambda: callbacks.append("drained"))
        if pending:
            assert callbacks == []
            receipt()
        assert callbacks == [COMMIT, True, 0, "drained"]
        expected = Coverage(new=3) if pending else Coverage(known=3)
        assert v.coverage() == expected
        assert store.daily_exposures(MARK.date()) == {FIRST: 3}
        assert store.load().coverage == [
            StoredCoverage(MARK.date(), expected.known, 0, expected.new)
        ]


def rollback(db: SqliteLearningStore) -> None:
    db._db.execute("""
        CREATE TEMP TRIGGER stop BEFORE INSERT ON statuses WHEN NEW.entry_id='z'
        BEGIN SELECT RAISE(ABORT, 'rollback'); END
    """)


@pytest.mark.parametrize("result", [COMMIT, FAIL])
def test_finished_join_and_withdraw_during_mark(result: StatusBatchResult) -> None:
    with worker(rollback if result is FAIL else None) as (session, store):
        v = session.words
        record = CaptionSessionRecord(CaptionHistory(), Tools(v))
        deliver(record, finish("a"))
        deliver(record, finish("b", "a"))
        deliver(record, finish("c"))
        assert record.unfamiliar_word_count(PC) == 1
        order: list[object] = []
        assert v.mark_statuses([FIRST], KNOWN, order.append)
        receipt = session.receipt()
        v.looked_up(
            facts(FIRST),
            True,
            done=lambda ok: order.append((ok, v.status_of_entry(FIRST).status)),
        )
        v.apply_from_server(
            [WordStatusChanged(SECOND, NEW, REMOTE)], lambda _: None, done=order.append
        )
        deliver(record, finish("a", "zza", APP, ("b", "c")))
        assert record.history.version == 4
        assert record.unfamiliar_word_count(PC) == 0
        assert record.unfamiliar_word_count(APP) == 1
        assert (v.exposures(FIRST).heard, v.exposures(SECOND).heard) == (1, 1)
        assert v.coverage() == Coverage(known=1, new=2)
        deliver(record, CaptionUpdate(CaptionId("a"), APP, CaptionKind.WITHDRAWN))
        assert record.unfamiliar_word_count(APP) == record.take_new_word_count() == 0
        assert v.coverage() == Coverage()
        deliver(record, finish("d", "za"))
        assert record.take_new_word_count() == 2
        assert order == []
        receipt()
        assert order == [result, (True, KNOWN if result is COMMIT else NEW), 1]
        assert v.coverage() == Coverage(known=1, new=1)
        assert record.take_new_word_count() == 0
        deliver(record, finish("e", "za"))
        deliver(record, CaptionUpdate(CaptionId("d"), PC, CaptionKind.WITHDRAWN))
        assert record.history.version == 8
        assert record.take_new_word_count() == 0
        assert v.coverage() == (
            Coverage(known=1, new=1) if result is COMMIT else Coverage(new=2)
        )
        assert store.daily_exposures(MARK.date()) == {FIRST: 1, SECOND: 1}


@pytest.mark.parametrize("uncertain", [False, True])
def test_close_accounts_for_every_accepted_effect(uncertain: bool) -> None:
    armed = Event()

    class LostReceipt(sqlite3.Connection):
        def execute(self, sql: str, parameters: Any = (), /) -> sqlite3.Cursor:
            cursor = super().execute(sql, parameters)
            if armed.is_set() and sql == "COMMIT":
                raise sqlite3.OperationalError("reply lost")
            return cursor

    with (
        patch.object(sqlite3, "connect", partial(sqlite3.connect, factory=LostReceipt)),
        worker() as (session, store),
    ):
        v = session.words
        record = CaptionSessionRecord(CaptionHistory(), Tools(v))
        deliver(record, finish("first"))
        if uncertain:
            armed.set()
        order: list[object] = []
        assert v.mark_statuses([FIRST], KNOWN, order.append)
        receipt = session.receipt()
        v.looked_up(facts(OTHER), False, done=order.append)
        v.apply_from_server([], lambda _: None, done=order.append)

        def close() -> None:
            order.append(
                ("closing", v.exposures(SECOND).heard, record.take_new_word_count())
            )
            store.close()

        def interrupt(event: object) -> None:
            if event == COUNTED and not order:
                order.append("withdrawn")
                v.drain_statuses(close)
                receipt()
                order.append("resumed")

        v.subscribe(interrupt)
        deliver(record, finish("second", "a", replaces=("first",)))
        assert order == [
            "withdrawn",
            "resumed",
            StatusBatchResult.UNCERTAIN if uncertain else COMMIT,
            not uncertain,
            None if uncertain else 0,
            ("closing", 1, 1),
        ]
        assert v.exposures(FIRST).heard == 0
        assert v.coverage() == Coverage(known=1)
        with pytest.raises(NotAdmitted):
            record.apply(finish("late"))
        assert record.history.version == 2
        assert record.take_new_word_count() == 0
    with worker() as (new, _):
        receipt()
        assert new.trace == []
        assert new.words.coverage() == Coverage()
        assert len(order) == 6


def test_delivery_excludes_commands_and_other_threads() -> None:
    with worker() as (session, store):
        v = session.words
        record = CaptionSessionRecord(CaptionHistory(), Tools(v))
        denied: list[object] = []

        def attempt(event: object) -> None:
            if event == COUNTED:
                try:
                    v.set_status(SECOND, NEW)
                except NotAdmitted:
                    denied.append(event)

        v.subscribe(attempt)
        assert v.mark_statuses([FIRST], KNOWN, session.trace.append)
        receipt = session.receipt()
        with pytest.raises(NotAdmitted):
            store._worker.submit(record.apply, finish("wrong")).result(timeout=WAIT)
        assert record.history.version == 0
        with pytest.raises(NotAdmitted):
            v.listened("video")
        with pytest.raises(NotAdmitted):
            v.caption_withdrawn("a")
        deliver(record, finish("a"))
        receipt()
        assert denied == [COUNTED]
        assert v.status_of_entry(SECOND).status is KNOWN


@pytest.mark.parametrize("rejected", [False, True])
def test_worker_close_covers_the_last_queued_answer(rejected: bool) -> None:
    with worker() as (session, store):
        v = session.words
        record = CaptionSessionRecord(CaptionHistory(), Tools(v))
        category = "video"
        record.listening_category = lambda _: category
        delivery = LearningDelivery(record)
        posted: list[CaptionUpdate] = []
        order: list[object] = []
        session.clock.now = MARK.replace(hour=23, minute=59, second=54)
        if rejected:
            store.close()
        assert v.mark_statuses([FIRST], KNOWN, order.append)
        receipt = session.receipt()
        for cid in "abc":
            delivery.post(posted.append, finish(cid))
        for update in posted[:2]:
            with delivery.receiving(), record.delivery(update) as apply:
                assert apply(update)
                record.clear_last_split()
            session.clock.advance(seconds=4)
        before_midnight = v.listening()
        category = "game"
        delivery.drain(order.append)
        assert order == []
        with pytest.raises(NotAdmitted):
            delivery.post(posted.append, finish("late"))
        with delivery.receiving(), record.delivery(posted[2]) as apply:
            assert apply(posted[2])
            record.clear_last_split()
            receipt()
            assert order == []
        assert order == [
            StatusBatchResult.REJECTED if rejected else COMMIT,
            not rejected,
        ]
        assert before_midnight == 4
        assert record.history.version == 3
        assert v.listening(days=1) == 4
        if not rejected:
            assert set(store.load().listening) == {
                StoredListening(MARK.date(), "video", 4),
                StoredListening(session.clock.now.date(), "game", 4),
            }


def test_terminal_receipt_before_queued_answer_still_displays_and_fails_drain() -> None:
    with worker() as (session, store):
        v = session.words
        record = CaptionSessionRecord(CaptionHistory(), Tools(v))
        delivery = LearningDelivery(record)
        posted: list[CaptionUpdate] = []
        order: list[object] = []
        store.close()
        assert v.mark_statuses([FIRST], KNOWN, order.append)
        delivery.post(posted.append, finish("queued"))
        delivery.drain(order.append)
        session.receipt()()
        assert order == [StatusBatchResult.REJECTED]
        with delivery.receiving(), record.delivery(posted[0]) as apply:
            assert apply(posted[0])
        assert record.history.version == 1
        assert order == [StatusBatchResult.REJECTED, False]
        assert v.exposures(FIRST).heard == 0


def test_close_waits_for_dictionary_and_keeps_the_session_boundary() -> None:
    with worker() as (session, store):
        v = session.words
        tools = Tools(v)
        tools.ready = False
        record = CaptionSessionRecord(CaptionHistory(), tools)
        delivery = LearningDelivery(record)
        order: list[object] = []
        assert v.mark_statuses([FIRST], KNOWN, order.append)
        with delivery.receiving(queued=False):
            deliver(record, finish("before"))
        assert record.take_new_word_count() == 0
        with delivery.receiving(queued=False):
            deliver(record, finish("after", "a"))
        delivery.drain(order.append)
        session.receipt()()
        assert order == [COMMIT]
        tools.ready = True
        delivery.dictionary_ready()
        assert order == [COMMIT, True]
        assert record.take_new_word_count() == 1
        assert store.daily_exposures(MARK.date()) == {FIRST: 1, SECOND: 1}
        assert record.history.version == 2


def test_live_counts_finish_before_sqlite_can_commit() -> None:
    entered, release, expired = Event(), Event(), Event()

    def hold(db: SqliteLearningStore) -> None:
        def before_commit(sql: str) -> None:
            if sql == "COMMIT" and not entered.is_set():
                entered.set()
                if not release.wait(WAIT):
                    expired.set()

        db._db.set_trace_callback(before_commit)

    with worker(hold) as (session, store):
        v = session.words
        record = CaptionSessionRecord(CaptionHistory(), Tools(v))
        record.listening_category = lambda _: "video"
        order: list[object] = []
        try:
            assert v.mark_statuses([FIRST], KNOWN, order.append)
            assert entered.wait(WAIT)
            for cid in "ab":
                update = finish(cid)
                with record.delivery(update) as apply:
                    assert apply(update)
                    record.clear_last_split()
                session.clock.advance(seconds=3)
            assert v.listening() == 3
            assert v.coverage() == Coverage(new=2)
            assert not expired.is_set()
        finally:
            release.set()
        session.receipt()()
        assert order == [COMMIT]
        assert store.daily_exposures(MARK.date()) == {FIRST: 2}


def test_no_delivery_during_plan_publication_or_accepted_commands() -> None:
    with _base_worker() as (session, _):
        v = session.words
        record = CaptionSessionRecord(CaptionHistory(), Tools(v))
        refused: list[str] = []

        def attempt(where: str) -> None:
            try:
                deliver(record, finish(where))
            except NotAdmitted:
                refused.append(where)

        def select() -> Iterator[EntryId]:
            attempt("plan")
            yield FIRST
            yield SECOND

        def notice(event: object) -> None:
            if isinstance(event, WordStatusChanged):
                attempt("published")

        v.subscribe(notice)
        assert v.mark_statuses(select(), KNOWN, lambda _: attempt("done"))
        v.looked_up(facts(OTHER), False, done=lambda _: attempt("accepted"))
        session.receipt()()
        assert refused == ["plan", "published", "published", "done", "accepted"]
        assert record.history.version == 0
        deliver(record, finish("ok"))
        assert v.coverage() == Coverage(known=1)


def test_second_owner_refusal_leaves_first_usable_and_history_untouched() -> None:
    with worker() as (first, _), worker() as (second, _other):
        tools = Tools(first.words)
        tools.every = (tools, Tools(second.words))
        record = CaptionSessionRecord(CaptionHistory(), tools)
        second.words.drain_statuses(lambda: None)
        with pytest.raises(NotAdmitted):
            record.apply(finish("both"))
        assert record.history.version == 0
        tools.every = (tools,)
        deliver(record, finish("first"))
        assert first.words.exposures(FIRST).heard == 1


def test_projection_preserves_the_delivery_and_counts_the_parent_once() -> None:
    with worker() as (session, _):
        v = session.words
        record = CaptionSessionRecord(CaptionHistory(), Tools(v), split_clauses=True)
        assert v.mark_statuses([FIRST], KNOWN, session.trace.append)
        update = finish("one")
        with record.delivery(update) as apply:
            assert apply(update)
            record.clear_last_split()
        session.receipt()()
        assert v.exposures(FIRST).heard == 1
        assert v.coverage() == Coverage(new=1)
        v.drain_statuses(lambda: None)
        with pytest.raises(NotAdmitted):
            apply(finish("stale"))
        assert record.history.version == 1
