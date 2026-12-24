"""Pure-Python regression test verifying live caption ticks do not emit learning churn."""

from __future__ import annotations

from tests.lexicon.sample import chinese_sample
from tests.ui.fakes import tools_for
from tools.recorded_captions import MIC, clause, finished, live

from polyglotic_desktop.app.listening.caption_feed import CaptionSessionRecord
from polyglotic_desktop.core.learning.vocabulary import Changed, VocabularyChanged
from polyglotic_desktop.core.lexicon.chinese import ChineseDictionary
from polyglotic_desktop.core.listening.history import CaptionHistory
from polyglotic_desktop.core.shared import Level


def test_live_caption_ticks_emit_zero_exposure_or_status_events() -> None:
    tools = tools_for(ChineseDictionary(chinese_sample()), "hsk-2025")
    tools.vocabulary.set_level(Level("hsk-2025", 0))
    events: list[str] = []

    def record_event(event: object) -> None:
        if isinstance(event, VocabularyChanged):
            events.append(event.what.value)

    tools.vocabulary.subscribe(record_event)
    history = CaptionHistory(your_sources=[MIC])
    record = CaptionSessionRecord(history, tools)
    record.listening_category = lambda _source: "video"

    for i in range(10):
        update = live("c1", clause(f"我的电脑又卡了{i}", f"My computer froze {i}"))
        with record.delivery(update) as apply:
            apply(update)

    assert Changed.EXPOSURES.value not in events
    assert Changed.STATUSES.value not in events

    events.clear()
    done = finished("c1", clause("我的电脑又卡了", "My computer froze"))
    with record.delivery(done) as apply:
        apply(done)

    assert Changed.STATUSES.value not in events
