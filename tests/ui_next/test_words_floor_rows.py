"""Words' Progress tab, its empty tabs, and every tab at the main window's floor and
at the app's smallest and largest text size - proven as a learner reaches them, by
clicking the tab. Progress at 1,000 words met opens on its cards, and a warm reopen
reads nothing from the vocabulary; each tab with nothing in it says what to do; no tab
or row is cut. Made-up learners only; offscreen."""

import time
from collections.abc import Callable, Iterator

import pytest
from PySide6.QtGui import QAction
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QWidget
from tests.lexicon.sample import chinese_sample
from tests.ui.fakes import tools_for
from tests.ui_next.test_words import settle
from tests.ui_next.test_words_sentences import rows
from tools.ui_lab import heard
from tools.ui_lab.home import scaled
from tools.ui_lab.pages import NORMAL, full_tools

from polyglotic_desktop.core.learning.vocabulary import Vocabulary
from polyglotic_desktop.core.lexicon.chinese import ChineseDictionary
from polyglotic_desktop.ui.learning import LearningTools
from polyglotic_desktop.ui_next.kit import style
from polyglotic_desktop.ui_next.main_window import FLOOR, MainWindow
from polyglotic_desktop.ui_next.words_page import WordsPage

MET = 1_000
"""Words met: the smallest of the budgets file's learners."""
SENTENCES, WORDS = range(2)


def settled(until: Callable[[], bool], seconds: float = 2.0) -> None:
    """Run the event loop until `until` holds (or give up after `seconds`):
    a newly opened tab shows its below-fold cards a turn later."""
    deadline = time.monotonic() + seconds
    settle()
    while not until() and time.monotonic() < deadline:
        QTest.qWait(5)


def click_tab(page: WordsPage, tab: int) -> None:
    """The learner clicks the tab."""
    page.select_tab(tab)
    assert page.tabs.currentIndex() == tab
    settle()


def shown(tools: LearningTools) -> WordsPage:
    page = WordsPage(tools)
    tools.changed.connect(page.learning_changed)
    page.resize(900, 700)
    page.show()
    settle()
    return page


@pytest.fixture
def met_tools(qapp: QApplication) -> LearningTools:
    """A made-up learner of `MET` words, read ahead as at the start (the
    budgets file's `Learner`, without its timing)."""
    tools = heard.met_learner_tools(MET, heard.met_dictionary(MET))
    tools.prepare()
    deadline = time.monotonic() + 60
    while not tools.texts_read_ahead and time.monotonic() < deadline:
        QTest.qWait(5)
    assert tools.texts_read_ahead, "the read ahead never came back"
    return tools


@pytest.mark.row(38)
def test_row38_progress_opens_on_its_cards_and_a_warm_reopen_reads_nothing(
    met_tools: LearningTools, monkeypatch: pytest.MonkeyPatch
) -> None:
    from polyglotic_desktop.ui_next.progress import ProgressPage

    progress = ProgressPage(met_tools)
    progress.resize(900, 700)
    progress.show()
    settle()
    assert progress.level_card.isVisible()
    assert progress.exposure_body is not None and progress.exposure_body.isVisible()

    vocabulary = met_tools.vocabulary
    reads: list[str] = []
    real = Vocabulary.__getattribute__

    def counted(self: Vocabulary, name: str) -> object:
        if self is vocabulary and not name.startswith("_"):
            reads.append(name)
        return real(self, name)

    monkeypatch.setattr(Vocabulary, "__getattribute__", counted)
    progress.hide()
    reads.clear()
    progress.show()
    QTest.qWait(50)  # anything a reopen queues has run
    monkeypatch.undo()
    assert progress.level_card.isVisible()
    assert progress.exposure_body is not None and progress.exposure_body.isVisible()
    assert reads == []
    progress.close()


@pytest.mark.row(39)
def test_row39_each_tab_says_what_to_do_when_there_is_nothing(
    qapp: QApplication,
) -> None:
    page = shown(tools_for(ChineseDictionary(chinese_sample()), "hsk-2025"))
    for tab in (1, SENTENCES):
        click_tab(page, tab)
        empty = page.sentences.empty if tab == SENTENCES else page.words_note
        assert empty.isVisible()
        assert empty.text()
        assert rows(page) == []
        if tab == 1:
            assert page.words.words.rowCount() == 0
    page.close()


def on_words(size: tuple[int, int]) -> tuple[MainWindow, WordsPage]:
    """A learner some weeks in (the UI lab's), on Words in the main window
    at `size`."""
    tools = full_tools()
    page = WordsPage(tools)
    tools.changed.connect(page.learning_changed)
    window = MainWindow(QAction("Quit"))
    window.add_page("home", "Home", QWidget())
    window.add_page("words", "Words", page)
    window.resize(*size)
    window.show()
    window.go_to("words")
    page.select_tab(0)
    settle()
    return window, page


def every_tab_whole(window: MainWindow, page: WordsPage) -> None:
    """Click each tab: no horizontal scroll range, each tab's text within
    its tab and every tab within the bar's visible width."""
    bar = page.tabs
    for tab in (WORDS, SENTENCES):
        click_tab(page, tab)
        settled(lambda: False, 0.05)
        assert page.horizontalScrollBar().maximum() == 0, bar.tabText(tab)
        visible = bar.visibleRegion().boundingRect()
        for i in range(bar.count()):
            text = bar.tabText(i)
            rect = bar.tabRect(i)
            assert bar.fontMetrics().horizontalAdvance(text) <= rect.width(), text
            assert visible.contains(rect), (text, rect, visible)
    window.keep_in_tray = False
    window.close()


@pytest.mark.row(39)
def test_row39_at_the_floor_no_tab_or_row_is_cut(qapp: QApplication) -> None:
    window, page = on_words(FLOOR)
    assert (window.width(), window.height()) == FLOOR
    every_tab_whole(window, page)


@pytest.fixture
def text_size(request: pytest.FixtureRequest, qapp: QApplication) -> Iterator[str]:
    """The app's text size, set before the window is built; Normal after."""
    style.use_app_text_size(request.param)
    yield request.param
    style.use_app_text_size("normal")


SIZES = style.APP_TEXT_SIZES
SMALLEST = min(SIZES, key=SIZES.__getitem__)
LARGEST = max(SIZES, key=SIZES.__getitem__)


@pytest.mark.row(39)
@pytest.mark.parametrize("text_size", [LARGEST, SMALLEST], indirect=True)
def test_row39_largest_and_smaller_text_keep_every_tab_whole(text_size: str) -> None:
    """At the size the UI lab's `text_largest_w4_words_full` and
    `text_smaller_w4_words_full` show Words: its normal size at that text
    size."""
    assert style.app_text_size() == SIZES[text_size]
    window, page = on_words(scaled(NORMAL))
    every_tab_whole(window, page)
