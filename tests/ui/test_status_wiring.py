"""QtExchange shutdown flush ordering and sealed-owner retry handling."""

from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from threading import Event
from typing import Any

from PySide6.QtWidgets import QApplication
from tests.learning.fakes import Clock

from polyglotic_desktop.adapters.background_learning import BackgroundLearningStore
from polyglotic_desktop.adapters.sqlite_learning import SqliteLearningStore
from polyglotic_desktop.core.learning.vocabulary import Vocabulary
from polyglotic_desktop.core.shared import (
    EntryFacts,
    EntryId,
    WordStatus,
    WordStatusChanged,
)
from polyglotic_desktop.main.qt_exchange import QtExchange
from polyglotic_desktop.main.status_wiring import StatusPoster
from polyglotic_desktop.ports.learning import StoredLookups, StoredStatus

FIRST = EntryId("z")
OLD = datetime(2026, 1, 1, tzinfo=UTC)
MARK = datetime(2026, 1, 2, tzinfo=UTC)
CLICK = datetime(2026, 1, 3, tzinfo=UTC)
WAIT = 5.0


def _facts(key: EntryId, scheme: str = "en-frequency") -> EntryFacts:
    return EntryFacts(key, None, None, False)


class _Tools:
    def __init__(self, vocabulary: Vocabulary) -> None:
        self.language = "en"
        self.vocabulary = vocabulary

    @property
    def every(self) -> tuple["_Tools", ...]:
        return (self,)

    def entry(self, entry_id: EntryId) -> Any:
        return None


def test_close_learning_flushes_accepted_followups_before_closing_store(
    qapp: QApplication, tmp_path: Path
) -> None:
    db_path = tmp_path / "learning.sqlite"
    paused, release = Event(), Event()

    def pause() -> None:
        paused.set()
        if not release.wait(WAIT):
            raise TimeoutError

    def open_db() -> SqliteLearningStore:
        db = SqliteLearningStore(db_path)
        db.save_status(StoredStatus(FIRST, "new", "learner", OLD))
        db.save_lookups(StoredLookups(FIRST, 4, 3, OLD, 2))
        db._db.create_function("pause", 0, pause)
        db._db.execute("""
            CREATE TEMP TRIGGER first_reset AFTER INSERT ON lookups
            WHEN NEW.entry_id='z' AND NEW.pinned_since_known=0
            BEGIN SELECT pause(); END
        """)
        return db

    store = BackgroundLearningStore(open_db)
    poster = StatusPoster()
    clock = Clock(MARK)
    vocab = Vocabulary(
        store, _facts, "en-frequency", clock=clock, status_post=poster.post
    )
    tools = _Tools(vocab)
    exchange = QtExchange(tools)  # type: ignore[arg-type]
    exchange.status_poster = poster
    exchange.start_pack_opening(
        lambda *_: None,
        lambda *_a, **_k: (tools, store),  # type: ignore[arg-type]
    )

    try:
        assert vocab.mark_statuses([FIRST], WordStatus.KNOWN, lambda _r: None)
        assert paused.wait(WAIT)
        clock.now = CLICK
        vocab.looked_up(_facts(FIRST), True, done=lambda _ok: None)
    finally:
        release.set()
    exchange.close_learning(store, [])

    with closing(SqliteLearningStore(db_path)) as reopened:
        assert reopened.load().lookups == [StoredLookups(FIRST, 5, 3, CLICK, 1)]


def test_sealed_owner_stops_server_retry_timer(qapp: QApplication) -> None:
    store = BackgroundLearningStore(lambda: SqliteLearningStore(":memory:"))
    poster = StatusPoster()
    vocab = Vocabulary(
        store, _facts, "en-frequency", clock=Clock(MARK), status_post=poster.post
    )
    tools = _Tools(vocab)
    exchange = QtExchange(tools)  # type: ignore[arg-type]
    exchange.status_poster = poster
    try:
        vocab.drain_statuses(lambda: None)
        assert not vocab.status_owner_open
        exchange._apply([WordStatusChanged(FIRST, WordStatus.KNOWN, MARK)])
        assert not exchange._pending_server
        assert not exchange._server_retry.isActive()
    finally:
        store.close()
