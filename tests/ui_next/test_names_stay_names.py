"""Names stay names through word lookup and caption feed delivery."""

from collections.abc import Sequence

import pytest
from PySide6.QtWidgets import QApplication
from tests.lexicon.sample import chinese_sample
from tests.lexicon.test_chinese_names import NAMES, RANKS
from tests.ui.fakes import tools_for
from tools.recorded_captions import APP, MIC, Pair, clause, finished

from polyglotic_desktop.core.lexicon.chinese import ChineseDictionary
from polyglotic_desktop.core.listening.captions import Language
from polyglotic_desktop.core.listening.display import DisplayOptions, WordLinks
from polyglotic_desktop.core.listening.history import CaptionHistory
from polyglotic_desktop.core.shared import EntryId, WordInLine
from polyglotic_desktop.ui.captions import CaptionFeed
from polyglotic_desktop.ui.learning import LearningTools
from polyglotic_desktop.ui_next.render.caption_marks import CaptionMarks, Panel
from polyglotic_desktop.ui_next.views.captions import CaptionLines, Line

EN = Language("en")


def learner() -> LearningTools:
    tools = tools_for(ChineseDictionary(chinese_sample(NAMES, RANKS)), "hsk-2025")
    tools.vocabulary.set_known_words(100)
    return tools


def shown(text: str, meant: str, pairs: tuple[Pair, ...] = ()) -> Line:
    """Keep links for name detection even while no link is highlighted."""
    view = CaptionLines(
        (APP,), EN, keep=10, options=DisplayOptions(word_links=WordLinks.HOVER)
    )
    view.apply(finished("a", clause(text, meant, pairs)))
    return view.lines[0]


def marked(tools: LearningTools, line: Line, panel: Panel) -> list[str]:
    marks = CaptionMarks(tools)
    marks.set_look(WordLinks.OFF, panel)
    return [line.rows[0].text[s:e] for s, e, _ in marks(line, 0)]


ORDINARY = Panel()


def test_a_foreign_names_pieces_are_neither_blue_nor_coloured(
    qapp: QApplication,
) -> None:
    tools = learner()
    line = shown("杜瓦尔已婚", "Duval is married")
    assert marked(tools, line, ORDINARY) == []


def test_a_word_its_translation_writes_by_its_sound_is_neither(
    qapp: QApplication,
) -> None:
    tools = learner()
    linked = shown("黄万里是", "Huang Wanli is", (("黄", "Huang"), ("万里", "Wanli")))
    assert marked(tools, linked, ORDINARY) == []
    # Without links, ordinary text still receives no automatic ink.
    unlinked = shown("黄万里是", "Huang Wanli is")
    assert marked(tools, unlinked, ORDINARY) == []


def test_caption_feed_marks_sound_names_before_delivering_to_vocabulary(
    qapp: QApplication,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tools = learner()
    delivered: list[tuple[str, bool]] = []
    original_finished = tools.vocabulary.caption_finished
    line = "黄万里是"

    def record(
        caption_id: str,
        words: Sequence[WordInLine],
        by_you: bool,
        source: str = "",
        forms: Sequence[str] = (),
        *,
        session_words: set[EntryId] | None = None,
    ) -> None:
        delivered.extend((line[w.start : w.end], w.entry.is_name) for w in words)
        original_finished(
            caption_id, words, by_you, source, forms, session_words=session_words
        )

    monkeypatch.setattr(tools.vocabulary, "caption_finished", record)
    feed = CaptionFeed(CaptionHistory(your_sources=[MIC]), tools)
    feed.apply(
        finished(
            "a",
            clause(line, "Huang Wanli is", (("黄", "Huang"), ("万里", "Wanli"))),
        )
    )
    by_form = dict(delivered)
    assert by_form["万里"] and by_form["黄"]
    assert not by_form["是"]
