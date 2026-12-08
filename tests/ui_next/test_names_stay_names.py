"""Names stay names in the curriculum and gain no retired paint."""

import pytest
from PySide6.QtWidgets import QApplication
from tests.lexicon.sample import chinese_sample
from tests.lexicon.test_chinese_names import NAMES, RANKS
from tests.ui.fakes import tools_for

from polyglotic_desktop.core.learning import levels
from polyglotic_desktop.core.learning.curriculum import ChosenWords
from polyglotic_desktop.core.lexicon.chinese import ChineseDictionary
from polyglotic_desktop.core.listening.captions import Language
from polyglotic_desktop.core.listening.display import DisplayOptions, WordLinks
from polyglotic_desktop.core.listening.history import CaptionHistory
from polyglotic_desktop.ui.captions import CaptionFeed
from polyglotic_desktop.ui.learning import LearningTools
from polyglotic_desktop.ui.recorded_captions import APP, MIC, Pair, clause, finished
from polyglotic_desktop.ui_next.caption_marks import CaptionMarks, Panel
from polyglotic_desktop.ui_next.views.captions import CaptionLines, Line

EN = Language("en")
EDGE = frozenset({ChosenWords.EDGE})


@pytest.fixture(autouse=True)
def window_with_no_end(monkeypatch: pytest.MonkeyPatch) -> None:
    """The made-up names' pieces are rare (up to the 22,001st word): the
    window stretched past them all, as a window of no end once did (the
    size is no longer the learner's, 1663 U5)."""
    monkeypatch.setattr(levels, "DEFAULT_WINDOW", 1_000_000)


def learner(chosen: frozenset[ChosenWords] = EDGE) -> LearningTools:
    """A learner of 100 words whose window has no end: every word past 100
    is at their edge."""
    tools = tools_for(ChineseDictionary(chinese_sample(NAMES, RANKS)), "hsk-2025")
    tools.vocabulary.set_known_words(100)
    tools.vocabulary.set_chosen(chosen, 50)
    return tools


def shown(text: str, meant: str, pairs: tuple[Pair, ...] = ()) -> Line:
    """The line as a window with its links kept shows it: the quiet view
    keeps them for the hover (`shown_links`)."""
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


def test_our_curriculum_is_told_it_is_a_name(qapp: QApplication) -> None:
    tools = learner(frozenset({ChosenWords.CURRICULUM}))
    feed = CaptionFeed(CaptionHistory(your_sources=[MIC]), tools)
    feed.apply(
        finished(
            "a",
            clause("黄万里是", "Huang Wanli is", (("黄", "Huang"), ("万里", "Wanli"))),
        )
    )
    window = tools.vocabulary.curriculum.themes.window(APP)
    assert window is not None
    said = {s.form: s.entry.is_name for s in window.said()}
    assert said["万里"] and said["黄"]
