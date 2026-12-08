"""Words' Progress tab, its empty tabs, and every tab at the main window's
floor and at the app's smallest and largest text size - proven as a
learner reaches them, by clicking the tab (polyglotic-hq 1886; parity rows
38 and 39). Progress at 1,000 words met opens on its cards, and a warm
reopen reads nothing from the vocabulary; each tab with nothing in it says
what to do; no tab or row is cut. Made-up learners only; offscreen."""

import time
from collections.abc import Callable, Iterator

import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import QAction
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QMenu, QWidget
from tests.lexicon.sample import chinese_sample
from tests.ui.fakes import tools_for
from tests.ui_next.test_words import settle, windows_deleted
from tests.ui_next.test_words_sentences import rows
from tools.ui_lab import heard
from tools.ui_lab.home import scaled
from tools.ui_lab.pages import NORMAL, full_tools

from polyglotic_desktop.core.learning.vocabulary import Vocabulary
from polyglotic_desktop.core.lexicon.chinese import ChineseDictionary
from polyglotic_desktop.core.shared import WordStatus
from polyglotic_desktop.ui.learning import LearningTools
from polyglotic_desktop.ui_next import style
from polyglotic_desktop.ui_next.main_window import FLOOR, MainWindow
from polyglotic_desktop.ui_next.word_bands import BY_FREQUENCY, BY_LEVEL, WordBands
from polyglotic_desktop.ui_next.word_table import Column
from polyglotic_desktop.ui_next.words_page import WordsPage

__all__ = ["windows_deleted"]

MET = 1_000
"""Words met: the smallest of the budgets file's learners (row 38)."""
SENTENCES, SAVED, REPEATED, PROGRESS = range(4)


def settled(until: Callable[[], bool], seconds: float = 2.0) -> None:
    """Run the event loop until `until` holds (or give up after `seconds`):
    a newly opened tab shows its below-fold cards a turn later."""
    deadline = time.monotonic() + seconds
    settle()
    while not until() and time.monotonic() < deadline:
        QTest.qWait(5)


def click_tab(page: WordsPage, tab: int) -> None:
    """The learner clicks the tab."""
    QTest.mouseClick(
        page.tabs, Qt.MouseButton.LeftButton, pos=page.tabs.tabRect(tab).center()
    )
    assert page.tabs.currentIndex() == tab
    settle()


def shown(tools: LearningTools) -> WordsPage:
    page = WordsPage(tools, None)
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


def _first_band(bands: WordBands) -> tuple[str, str]:
    shown_rows = [row for row in bands.rows if not row.isHidden()]
    assert shown_rows
    return shown_rows[0].name.text(), shown_rows[0].counts.text()


@pytest.mark.row(38)
def test_row38_progress_opens_on_its_cards_and_a_warm_reopen_reads_nothing(
    met_tools: LearningTools, monkeypatch: pytest.MonkeyPatch
) -> None:
    page = shown(met_tools)
    click_tab(page, PROGRESS)
    settled(lambda: all(w.heard.isVisible() for w in page.languages))
    for words in page.languages:
        assert words.level_card.isVisible()
        assert words.heard.isVisible()
        assert not words.sentences.isVisible()

    bands = page.first.heard.bands
    assert _first_band(bands) == (
        "Top 1,000",
        "805 known · 0 in deck · 0 new · 195 not heard",
    )
    bands.view.choose(BY_LEVEL)
    assert _first_band(bands) == (
        "HSK 1",
        "300 known · 0 in deck · 0 new · 0 not heard",
    )

    table = page.first.words
    assert table.words.items
    first_entry = table.words.items[0].entry_id
    assert first_entry == "lab:1"
    page.ensureWidgetVisible(table)
    settle()
    status_column = table.words.columns.index(Column.STATUS)
    cell = table.visualRect(table.words.index(0, status_column))
    assert not cell.isEmpty()
    QTest.mouseClick(table.viewport(), Qt.MouseButton.LeftButton, pos=cell.center())
    settle()
    menu = page.findChild(QMenu, "words.status_menu")
    assert menu is not None
    in_deck = next(
        action
        for action in menu.actions()
        if action.objectName() == "words.status.learning"
    )
    in_deck.trigger()
    menu.close()
    settled(
        lambda: (
            (item := table.item(first_entry)) is not None
            and item.status is WordStatus.LEARNING
        )
    )
    assert _first_band(bands) == (
        "HSK 1",
        "299 known · 1 in deck · 0 new · 0 not heard",
    )
    bands.view.choose(BY_FREQUENCY)
    assert _first_band(bands) == (
        "Top 1,000",
        "804 known · 1 in deck · 0 new · 195 not heard",
    )
    settle()

    vocabulary = met_tools.vocabulary
    reads: list[str] = []
    real = Vocabulary.__getattribute__

    def counted(self: Vocabulary, name: str) -> object:
        if self is vocabulary and not name.startswith("_"):
            reads.append(name)
        return real(self, name)

    monkeypatch.setattr(Vocabulary, "__getattribute__", counted)
    click_tab(page, SENTENCES)
    settled(lambda: page.first.sentences.isVisible())
    assert page.first.sentences.isVisible()
    reads.clear()  # Sentences' own reads, if any, aren't Progress's
    click_tab(page, PROGRESS)
    settled(lambda: all(w.heard.isVisible() for w in page.languages))
    QTest.qWait(50)  # anything a reopen queues has run
    monkeypatch.undo()
    for words in page.languages:
        assert words.level_card.isVisible() and words.heard.isVisible()
        assert not words.sentences.isVisible()
    assert _first_band(bands) == (
        "Top 1,000",
        "804 known · 1 in deck · 0 new · 195 not heard",
    )
    assert reads == []
    page.close()


@pytest.mark.row(39)
def test_row39_each_tab_says_what_to_do_when_there_is_nothing(
    qapp: QApplication,
) -> None:
    page = shown(tools_for(ChineseDictionary(chinese_sample()), "hsk-2025"))
    words = page.first
    for tab in (SAVED, REPEATED, SENTENCES):
        click_tab(page, tab)
        if tab == SENTENCES:
            empty = words.sentences.empty
        elif tab == SAVED:
            empty = words.saved_empty
        else:
            empty = words.hearing_empty
        assert empty.isVisible()
        assert empty.text()
        assert rows(page) == []
        if tab == SAVED:
            assert words.saved.words.rowCount() == 0
        elif tab == REPEATED:
            assert words.hearing.words.rowCount() == 0
    page.close()


def on_words(size: tuple[int, int]) -> tuple[MainWindow, WordsPage]:
    """A learner some weeks in (the UI lab's), on Words in the main window
    at `size`."""
    tools = full_tools()
    page = WordsPage(tools, None)
    tools.changed.connect(page.learning_changed)
    window = MainWindow(QAction("Quit"))
    window.add_page("home", "Home", QWidget())
    window.add_page("words", "Words", page)
    window.resize(*size)
    window.show()
    window.go_to("words")
    settle()
    return window, page


def every_tab_whole(window: MainWindow, page: WordsPage) -> None:
    """Click each tab: no horizontal scroll range, each tab's text within
    its tab and every tab within the bar's visible width."""
    bar = page.tabs
    for tab in (SAVED, REPEATED, PROGRESS, SENTENCES):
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
