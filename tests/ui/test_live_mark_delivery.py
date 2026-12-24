"""Worker captions reach the current feed before a pending mark completes."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from unittest.mock import Mock

import pytest
from PySide6.QtWidgets import QApplication
from tests.learning.test_live_mark_order import APP, PC, finish
from tests.learning.test_status_owner import COMMIT, FIRST, KNOWN, MARK, WAIT, worker
from tests.lexicon.sample import english_sample
from tests.ui.fakes import FakeAppList, MemorySettingsStore

from polyglotic_desktop.core.learning.status_owner import NotAdmitted
from polyglotic_desktop.core.lexicon.english import EnglishDictionary
from polyglotic_desktop.core.listening.sources import MIC, SourceId
from polyglotic_desktop.main.capture_setup import wire_listening_time
from polyglotic_desktop.main.qt_listener import QtListener
from polyglotic_desktop.main.sources import Sources
from polyglotic_desktop.ports.capture import SourceCategory
from polyglotic_desktop.ports.learning import StoredListening
from polyglotic_desktop.ui.app import DesktopApp
from polyglotic_desktop.ui.learning import LearningTools


def test_listening_continues_during_mark(qapp: QApplication) -> None:
    with (
        worker() as (session, store),
        closing(
            DesktopApp(
                MemorySettingsStore(),
                LearningTools(session.words, EnglishDictionary(english_sample())),
                FakeAppList(),
            )
        ) as desktop,
        ThreadPoolExecutor(max_workers=1) as producer,
    ):
        listener = QtListener(desktop, None)
        sources = Mock(spec=Sources)
        categories = {
            PC: SourceCategory.VIDEO,
            APP: SourceCategory.MIC,
            MIC: SourceCategory.OTHER,
        }
        sources.category_of_source.side_effect = categories.__getitem__
        wire_listening_time(desktop, sources)
        feed = desktop.feed
        order: list[object] = []
        feed.received.connect(lambda u: order.append(("received", u.caption_id)))
        feed.applied.connect(lambda u: order.append(("applied", u.caption_id)))
        session.clock.now = MARK.replace(hour=23, minute=59, second=50)
        v = session.words
        assert v.mark_statuses([FIRST], KNOWN, order.append)
        receipt = session.receipt()

        def send(cid: str, source: SourceId = PC) -> None:
            producer.submit(listener.caption_updated, finish(cid, "he", source)).result(
                timeout=WAIT
            )

        # One Qt turn per answer, even with the disk receipt withheld indefinitely.
        for cid, source in zip("abcd", (PC, MIC, APP, PC), strict=True):
            send(cid, source)
            qapp.processEvents()
            assert order[-2:] == [("received", cid), ("applied", cid)]
            session.clock.advance(seconds=2)
        assert len(order) == 8 and desktop.history.version == 4
        before_midnight = v.listening()
        saved = store.load().listening
        categories[PC] = SourceCategory.GAME
        session.clock.advance(seconds=3)
        send("last")
        feed.drain_learning(lambda ok: order.append(("drained", ok)))
        receipt()
        assert order[-1] == COMMIT
        assert before_midnight == 6 and v.listening(days=1) == 0
        assert saved == [StoredListening(MARK.date(), "video", 6)]
        qapp.processEvents()
        assert order[8:] == [
            COMMIT,
            ("received", "last"),
            ("applied", "last"),
            ("drained", True),
        ]
        assert desktop.history.version == 5
        assert v.listening(days=1) == 5
        assert set(store.load().listening) == {
            StoredListening(MARK.date(), "video", 6),
            StoredListening(session.clock.now.date(), "game", 5),
        }
        with pytest.raises(NotAdmitted):
            send("late")
        qapp.processEvents()
        assert desktop.history.version == 5
