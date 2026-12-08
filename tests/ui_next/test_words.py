"""Words in the new main window - today's Vocabulary, renamed, everything
kept (project 109's structure, section 7; build step 6): the rows' text
from the dictionary or what was saved, looked up only when shown; the
level; words you keep hearing into the deck; a status corrected; saved
words moved and removed; categories; the Anki export; the lookup pinned
from a word. Made-up learning, kept in memory; offscreen."""

import gc
import threading
import time
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest
from PySide6.QtCore import QEvent, QObject, QPoint
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialog, QMenu, QPlainTextEdit, QWidget
from tests.budget_judge import Sampled, timed, within
from tests.learning.fakes import Clock
from tests.lexicon.sample import chinese_sample
from tests.ui.fakes import tools_for
from tests.ui_next.made_up import export_written
from tools.linux_packed_tour import ANKI_EXPORT_BUTTON, ANKI_EXPORT_TITLE

from polyglotic_desktop.adapters.anki_package import GenankiDeckWriter
from polyglotic_desktop.core.learning.exposures import ExposureCount
from polyglotic_desktop.core.learning.levels import KnownLine
from polyglotic_desktop.core.learning.lookups import LookupContext
from polyglotic_desktop.core.learning.saved_words import SavedWord
from polyglotic_desktop.core.learning.sentences import SentencePart
from polyglotic_desktop.core.learning.vocabulary import AnkiFormat, AnkiWords
from polyglotic_desktop.core.lexicon.chinese import ChineseDictionary
from polyglotic_desktop.core.shared import EntryId, Level, WordStatus
from polyglotic_desktop.perf import budgets
from polyglotic_desktop.ui.learning import LearningTools
from polyglotic_desktop.ui_next import style, words_page
from polyglotic_desktop.ui_next.lookup_card import LookupCard, heard_in, more_readings
from polyglotic_desktop.ui_next.views.words import (
    KEEP_HEARING_FIRST,
    KEEP_HEARING_STEP,
    MAX_ROWS,
    SAVED_WORDS_ROWS,
    YOUR_WORDS_ROWS,
    WordRows,
    WordText,
    level_line,
    word_text,
)
from polyglotic_desktop.ui_next.word_table import ROW, Column
from polyglotic_desktop.ui_next.words_page import (
    BELOW_FOLD_DELAY_MS,
    HEARD_EVERY_MS,
    WordsPage,
    export_csv,
    export_said,
    heard_line,
    heard_times,
    word_note_editor,
    words_count,
)


@pytest.fixture(autouse=True)
def windows_deleted(qapp: QApplication) -> Iterator[None]:
    """Every window a test makes is deleted after it. A page kept alive to
    the end of the run (its signals' lambdas hold it) is destroyed after the
    application, and the process can end with an error once every test has
    passed (CI, 2026-11-07)."""
    before = set(QApplication.topLevelWidgets())
    yield
    for widget in QApplication.topLevelWidgets():
        if widget not in before:
            widget.deleteLater()
    QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)


# -- the views: plain Python ------------------------------------------------------------


def test_a_rows_text_is_the_dictionarys_or_what_was_saved() -> None:
    tools = tools_for(ChineseDictionary(chinese_sample()), "hsk-2025")
    computer = tools.describe(entry(tools, "电脑"))
    assert word_text(computer, None) == WordText("电脑", "電腦", "diàn nǎo", "computer")
    kept = SavedWord(
        EntryId("gone"), "旧", "舊", "jiù", "old", "saved", "", "", datetime.now(UTC)
    )
    assert word_text(None, kept) == WordText("旧", "舊", "jiù", "old")
    assert word_text(None, None) is None


def test_a_search_finds_the_word_its_reading_or_its_meaning() -> None:
    text = WordText("电脑", "電腦", "diàn nǎo", "computer")
    for query in ("电", "電腦", "diàn", "comp", ""):
        assert text.matches(query)
    assert not text.matches("brain")


@pytest.mark.parametrize(
    "query",
    ["电", "電腦", "diàn", "diàn nǎo", "comp", "computer", "brain", "ǎo", "o\nc",
     "腦\ndiàn", "αΣ", "ας", "ασ", "φια", "i̇s", "dom; öl"],
)  # fmt: skip
def test_a_search_finds_what_matches_finds(query: str) -> None:
    """A search looks once in each word's `search_text` (polyglotic-hq 220)
    and finds just what `matches` finds - a query that would span two of a
    word's texts too."""
    words = [
        WordText("电脑", "電腦", "diàn nǎo", "computer"),
        WordText("ΣΟΦΙΑ", "", "ΣΟΦΊΑΣ", "WISDOM; ÖL"),
        WordText("İstanbul", "", "", "a city"),
    ] + [WordText(f"字{n}", "", f"zì {n}", f"word {n}; 电") for n in range(50)]
    texts = {EntryId(f"e{n}"): w for n, w in enumerate(words)}
    ids = list(texts)
    want = [e for e in ids if texts[e].matches(query.strip().lower())]
    rows = WordRows(texts.get)
    assert rows.found(ids, query) == want
    assert rows.found(ids, query) == want  # again, from what the first kept


def test_a_rows_text_is_looked_up_only_when_asked_for_and_once() -> None:
    asked: list[str] = []

    def text(entry_id: EntryId) -> WordText | None:
        asked.append(entry_id)
        return WordText(entry_id, "", "", f"meaning of {entry_id}")

    rows = WordRows(text)
    ids = [EntryId(f"e{n}") for n in range(1000)]
    assert rows.found(ids, "  ") == ids
    assert asked == []  # no search: nothing looked up until a row shows
    rows.text(ids[0])
    rows.text(ids[0])
    assert asked == ["e0"]
    assert rows.found(ids, "OF E999") == [EntryId("e999")]


def test_the_level_in_words() -> None:
    assert not level_line(None).picked
    starting = level_line(KnownLine("hsk-2025", 0))
    assert starting.picked and starting.level == "" and "HSK" in starting.scheme
    assert level_line(KnownLine("hsk-2025", 3)).level
    unknown = level_line(KnownLine("from-a-newer-version", 2))
    assert (unknown.scheme, unknown.level) == ("from-a-newer-version", "2")


# -- the page ------------------------------------------------------------------------


def settle() -> None:
    QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    QApplication.processEvents()
    # Newly opened Words tabs paint their below-fold cards one frame later.
    QTest.qWait(50)


def open_tab(page: WordsPage, tab: int) -> None:
    """Open the Words surface a test exercises."""
    page.tabs.setCurrentIndex(tab)
    settle()


def progress_parts(page: WordsPage) -> tuple[QWidget, ...]:
    return (
        page.first.summary,
        page.first.level_card,
        page.first.heard,
        page.first.words_card,
    )


class ShowCounter(QObject):
    """Count real Qt show events, not just final visibility."""

    def __init__(self, widget: QWidget) -> None:
        super().__init__(widget)
        self.count = 0
        widget.installEventFilter(self)

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if event.type() == QEvent.Type.Show:
            self.count += 1
        return super().eventFilter(watched, event)


def test_settled_progress_stays_settled_when_reopened(
    page: WordsPage,
) -> None:
    """1258: changing tabs must not restore Progress's loading line."""
    open_tab(page, 3)
    loading_shows = ShowCounter(page.first.reading)
    open_tab(page, 2)
    open_tab(page, 3)

    assert loading_shows.count == 0
    assert not page.first.reading.isVisible()
    assert all(part.isVisible() for part in progress_parts(page))


def test_read_ahead_stays_on_progress_and_completion_restores_all_parts(
    page: WordsPage, tools: LearningTools
) -> None:
    """1258: a reopened Progress swaps loading for every part immediately."""
    tools.reading_ahead = True
    open_tab(page, 3)
    open_tab(page, 1)

    assert not page.first.reading.isVisible()
    assert not any(part.isVisible() for part in progress_parts(page))

    open_tab(page, 3)

    assert page.first.reading.isVisible()
    assert not any(part.isVisible() for part in progress_parts(page))

    tools.reading_ahead = False
    page.learning_changed()
    settle()

    assert not page.first.reading.isVisible()
    assert all(part.isVisible() for part in progress_parts(page))


def test_cold_progress_keeps_its_detail_hidden_while_reading_ahead(
    page: WordsPage, tools: LearningTools
) -> None:
    """The train's UI lab (w4_words_reading, 2026-12-01): Progress opened cold
    while the read ahead ran showed its heard card and word table, blank,
    under the loading line once the one-frame reveal ran."""
    tools.reading_ahead = True
    open_tab(page, 3)  # settle() waits past the one-frame reveal

    assert page.first.reading.isVisible()
    assert not page.first.heard.isVisible()
    assert not page.first.words_card.isVisible()

    tools.reading_ahead = False
    page.learning_changed()
    settle()

    assert not page.first.reading.isVisible()
    assert all(part.isVisible() for part in progress_parts(page))


def test_read_ahead_completion_waits_for_cold_progress_delay(
    page: WordsPage, tools: LearningTools, monkeypatch: pytest.MonkeyPatch
) -> None:
    """1258: completion before 16 ms cannot build or reveal detail early."""
    tools.reading_ahead = True
    refreshes = 0
    refresh = page.select_tab(3).heard.refresh

    def counted_refresh(learner: LearningTools) -> None:
        nonlocal refreshes
        refreshes += 1
        refresh(learner)

    monkeypatch.setattr(page.first.heard, "refresh", counted_refresh)
    open_tab(page, 3)
    page.first._progress_detail_pending = True
    QApplication.processEvents()

    tools.reading_ahead = False
    page.learning_changed()
    QApplication.processEvents()

    assert refreshes == 0
    assert not page.first.heard.isVisible()
    assert not page.first.words_card.isVisible()

    page.first._progress_delay_finished()

    assert refreshes == 1
    assert page.first.heard.isVisible()
    assert page.first.words_card.isVisible()


def test_cold_progress_delay_can_finish_before_read_ahead(
    page: WordsPage, tools: LearningTools, monkeypatch: pytest.MonkeyPatch
) -> None:
    """1258: an elapsed delay reveals detail once read-ahead later completes."""
    tools.reading_ahead = True
    refreshes = 0
    refresh = page.select_tab(3).heard.refresh

    def counted_refresh(learner: LearningTools) -> None:
        nonlocal refreshes
        refreshes += 1
        refresh(learner)

    monkeypatch.setattr(page.first.heard, "refresh", counted_refresh)
    open_tab(page, 3)
    page.first._progress_detail_pending = True
    page.first._sync_progress_visibility()
    QApplication.processEvents()
    page.first._progress_delay_finished()
    assert refreshes == 0

    tools.reading_ahead = False
    page.learning_changed()
    QApplication.processEvents()

    assert refreshes == 1
    assert page.first.heard.isVisible()
    assert page.first.words_card.isVisible()


def test_cold_progress_delay_survives_a_sentences_round_trip(
    page: WordsPage, monkeypatch: pytest.MonkeyPatch
) -> None:
    """1258: navigation cannot cancel the cold Progress detail deferral."""
    refreshes = 0
    refresh = page.select_tab(3).heard.refresh
    settle()

    def counted_refresh(learner: LearningTools) -> None:
        nonlocal refreshes
        refreshes += 1
        refresh(learner)

    monkeypatch.setattr(page.first.heard, "refresh", counted_refresh)
    open_tab(page, 3)
    page.first._progress_detail_pending = True
    page.first._sync_progress_visibility()
    QApplication.processEvents()
    page.tabs.setCurrentIndex(0)
    page.tabs.setCurrentIndex(3)
    QApplication.processEvents()

    assert refreshes == 0
    assert not page.first.heard.isVisible()
    page.first._progress_delay_finished()
    assert refreshes == 1
    assert page.first.heard.isVisible()


def test_read_ahead_completion_on_saved_keeps_progress_hidden(
    page: WordsPage, tools: LearningTools
) -> None:
    """1258: completion refreshes data, but cannot leak Progress onto Saved."""
    tools.reading_ahead = True
    open_tab(page, 3)
    open_tab(page, 1)
    progress_shows = [ShowCounter(part) for part in progress_parts(page)]

    tools.reading_ahead = False
    page.learning_changed()
    settle()

    assert not page.first.reading.isVisible()
    assert not any(part.isVisible() for part in progress_parts(page))
    assert page.first.saved_card.isVisible()
    assert page.first.export_card.isVisible()
    assert all(counter.count == 0 for counter in progress_shows)


def test_cold_progress_and_saved_below_fold_cards_wait_one_frame(
    page: WordsPage,
) -> None:
    """The 16 ms first-paint deferrals remain independent of refreshed data."""
    page.tabs.setCurrentIndex(3)
    QApplication.processEvents()

    assert page.first.level_card.isVisible()
    assert not page.first.heard.isVisible()
    assert not page.first.words_card.isVisible()

    QTest.qWait(BELOW_FOLD_DELAY_MS + 20)
    assert page.first.heard.isVisible()
    assert page.first.words_card.isVisible()

    page.tabs.setCurrentIndex(1)
    QApplication.processEvents()
    assert not page.first.export_card.isVisible()

    QTest.qWait(BELOW_FOLD_DELAY_MS + 20)
    assert page.first.export_card.isVisible()


@pytest.fixture
def tools() -> LearningTools:
    zh = ChineseDictionary(chinese_sample())
    tools = tools_for(zh, "hsk-2025")
    tools.vocabulary.set_level(Level("hsk-2025", 6))
    for n in range(3):
        tools.vocabulary.caption_finished(f"c{n}", tools.words_in("我的电脑"), False)
    return tools


@pytest.fixture
def page(qapp: QApplication, tools: LearningTools) -> WordsPage:
    page = WordsPage(tools, None)
    tools.changed.connect(page.learning_changed)
    page.resize(900, 700)
    page.show()
    settle()
    return page


def test_the_words_tabs_do_not_ask_the_native_style_to_draw_a_base(
    page: WordsPage,
) -> None:
    assert not page.tabs.drawBase()


def entry(tools: LearningTools, word: str) -> EntryId:
    return tools.lookup(word)[0].entry_id


def act(page: WordsPage, table_name: str, column: Column, entry_id: EntryId) -> None:
    tab = {"hearing": 2, "words": 3, "saved": 1}[table_name]
    open_tab(page, tab)
    table = getattr(page.first, table_name)
    row = [i.entry_id for i in table.words.items].index(entry_id)
    table.act(table.words.index(row, table.words.columns.index(column)))
    settle()


@pytest.mark.parametrize("text_scale", [1.0, 2.0])
def test_note_editor_wraps_a_120_character_note_without_clipping(
    qapp: QApplication, text_scale: float
) -> None:
    previous = style.windows_text_scale()
    style.use_text_scale(text_scale)
    try:
        note = "A learner note can contain more than one thought. " * 3
        parent = QWidget()
        dialog, editor = word_note_editor(parent, note[:120])
        dialog.show()
        settle()
        assert editor.toPlainText() == note[:120]
        assert editor.horizontalScrollBar().maximum() == 0
        assert editor.verticalScrollBar().maximum() == 0
        dialog.close()
    finally:
        style.use_text_scale(previous)


def test_the_lab_editing_state_returns_the_note_editor(
    qapp: QApplication, tmp_path: Path
) -> None:
    from tools.ui_lab.lab import Lab
    from tools.ui_lab.pages import word_note

    lab = Lab(qapp, tmp_path)
    shown = word_note(lab, note=True, editing=True)
    try:
        assert isinstance(shown, QDialog)
        editor = shown.findChild(QPlainTextEdit, "words.note_editor.text")
        assert editor is not None and "\n" in editor.toPlainText()
    finally:
        for close in reversed(lab.closing):
            close()


def test_the_level_and_change(page: WordsPage) -> None:
    open_tab(page, 3)
    assert "HSK" in page.first.level.text()
    asked: list[bool] = []
    page.change_level_wanted.connect(lambda: asked.append(True))
    page.first.change_level.click()
    assert asked == [True]


@pytest.mark.row(37)
def test_words_you_keep_hearing_go_into_the_deck_in_one_click(
    page: WordsPage, tools: LearningTools
) -> None:
    open_tab(page, 2)
    computer = entry(tools, "电脑")
    assert page.first.hearing.accessibleName() == "Repeated words"
    assert [i.entry_id for i in page.first.hearing.words.items] == [computer]
    act(page, "hearing", Column.ADD, computer)
    assert tools.vocabulary.status_of_entry(computer).status is WordStatus.LEARNING
    assert page.first.hearing.words.items == []  # in the deck: no longer new
    assert page.first.hearing_empty.isVisible()
    assert page.first.hearing_empty.text() == (
        "No repeated words yet. New words appear here after you hear them a few times."
    )


@pytest.mark.row(37)
def test_words_you_keep_hearing_lists_a_few_then_more_in_steps(
    qapp: QApplication,
) -> None:
    """A few, then Show more adds a step at a time, and Show fewer goes
    back (polyglotic-hq 250, the user's F26); a word added to the deck
    makes room for the next."""
    from tools.ui_lab.pages import full_tools

    tools = full_tools()
    page = WordsPage(tools, None)
    tools.changed.connect(page.learning_changed)
    page.resize(900, 700)
    page.show()
    settle()
    open_tab(page, 2)
    every = tools.vocabulary.keep_hearing(MAX_ROWS)
    assert len(every) > KEEP_HEARING_FIRST + KEEP_HEARING_STEP  # room for 2 steps
    shown = lambda: [i.entry_id for i in page.first.hearing.words.items]
    assert shown() == [e for e, _ in every[:KEEP_HEARING_FIRST]]
    assert (
        page.first.hearing_more.isVisible() and not page.first.hearing_fewer.isVisible()
    )
    page.first.hearing_more.click()
    settle()
    assert len(shown()) == KEEP_HEARING_FIRST + KEEP_HEARING_STEP
    assert page.first.hearing_fewer.isVisible()
    act(page, "hearing", Column.ADD, shown()[0])  # into the deck: the next moves up
    assert len(shown()) == KEEP_HEARING_FIRST + KEEP_HEARING_STEP
    while page.first.hearing_more.isVisible():
        page.first.hearing_more.click()
        settle()
    assert len(shown()) == len(every) - 1  # all of them, the one in the deck gone
    height = inner(page).height()
    page.first.hearing_fewer.click()
    laid_out(page, height)
    assert len(shown()) == KEEP_HEARING_FIRST
    assert (
        page.first.hearing_more.isVisible() and not page.first.hearing_fewer.isVisible()
    )
    page.close()


def test_a_status_is_corrected_from_its_menu(
    page: WordsPage, tools: LearningTools
) -> None:
    computer = entry(tools, "电脑")
    act(page, "words", Column.STATUS, computer)
    menu = page.findChild(QMenu, "words.status_menu")
    assert menu is not None
    known = next(a for a in menu.actions() if a.objectName() == "words.status.known")
    known.trigger()
    settle()
    assert tools.vocabulary.status_of_entry(computer).status is WordStatus.KNOWN
    item = page.first.words.item(computer)
    assert item is not None and item.status is WordStatus.KNOWN and item.own
    menu.close()


def test_the_list_filters_by_status_and_search(
    page: WordsPage, tools: LearningTools
) -> None:
    open_tab(page, 3)
    shown = {i.entry_id for i in page.first.words.words.items}
    assert entry(tools, "电脑") in shown
    page.first.search.setText("computer")
    page.first._searching.timeout.emit()
    assert [i.entry_id for i in page.first.words.words.items] == [entry(tools, "电脑")]
    page.first.search.setText("no such word")
    page.first._searching.timeout.emit()
    assert (
        page.first.words.words.items == []
        and page.first.words_note.text() == "No words match."
    )
    assert not page.first.words.isVisible()


def test_your_words_lists_a_few_then_show_all_then_show_fewer(
    qapp: QApplication,
) -> None:
    """Every word met, listed, ran the page's length: a few rows, then Show
    all (how many) - or the search (polyglotic-hq 250, the user's F24)."""
    from tools.ui_lab.pages import full_tools

    tools = full_tools()  # 360 words met
    page = WordsPage(tools, None)
    page.show()
    settle()
    open_tab(page, 3)
    assert len(page.first.words.words.items) == YOUR_WORDS_ROWS
    assert page.first.words.height() == YOUR_WORDS_ROWS * ROW
    assert (
        page.first.words_all.isVisible()
        and page.first.words_all.text() == "Show all (360)"
    )
    assert not page.first.words_note.isVisible()  # no "N more" under a short list
    page.first.words_all.click()
    settle()
    assert len(page.first.words.words.items) == MAX_ROWS
    assert page.first.words_note.text().startswith("60 more")
    assert (
        page.first.words.height() == MAX_ROWS * ROW
    )  # the page scrolls, not the table
    assert page.first.words_all.text() == "Show fewer"
    page.learning_changed()  # a refresh keeps what was asked
    settle()
    assert len(page.first.words.words.items) == MAX_ROWS
    page.first.words_all.click()
    settle()
    assert len(page.first.words.words.items) == YOUR_WORDS_ROWS
    assert not page.first.words_note.isVisible()
    page.close()


def test_show_fewer_from_far_down_keeps_the_button_where_it_was(
    qapp: QApplication,
) -> None:
    """Show fewer at the end of 300 rows: the button stays where it was on
    the screen - not the page's end, a few thousand pixels further on."""
    from tools.ui_lab.pages import full_tools

    page = WordsPage(full_tools(), None)
    page.resize(900, 700)
    page.show()
    settle()
    open_tab(page, 3)
    height = inner(page).height()
    page.first.words_all.click()
    laid_out(page, height)
    page.ensureWidgetVisible(page.first.words_all)
    settle()
    at = page.first.words_all.mapTo(page, QPoint()).y()
    assert 0 <= at < page.height()
    height = inner(page).height()
    page.first.words_all.click()
    laid_out(page, height)
    assert page.first.words_all.text().startswith("Show all")
    assert page.first.words_all.mapTo(page, QPoint()).y() == at
    page.close()


def inner(page: WordsPage) -> QWidget:
    """The page's scrolled column."""
    widget = page.widget()
    assert widget is not None
    return widget


def laid_out(page: WordsPage, height: int) -> None:
    """Until the page is no longer `height` tall: it takes its new height a
    few passes after its lists do."""
    import time

    deadline = time.monotonic() + 2
    while inner(page).height() == height and time.monotonic() < deadline:
        settle()
        time.sleep(0.01)
    settle()


def test_a_search_lists_its_first_few_and_says_how_many_it_found(
    qapp: QApplication,
) -> None:
    from tools.ui_lab.pages import full_tools

    page = WordsPage(full_tools(), None)
    page.show()
    settle()
    open_tab(page, 3)
    page.first.search.setText("sky")
    page.first._searching.timeout.emit()
    found = page.first.rows.found(
        page.first.learner.vocabulary.met_entries(None), "sky"
    )
    assert len(found) > YOUR_WORDS_ROWS
    assert len(page.first.words.words.items) == YOUR_WORDS_ROWS
    assert page.first.words_all.text() == f"Show all ({len(found)})"
    page.first.search.setText("天山")
    page.first._searching.timeout.emit()
    assert len(page.first.words.words.items) == 1
    assert not page.first.words_all.isVisible()  # all of it is listed
    page.close()


def test_saved_words_move_between_categories_and_are_removed(
    page: WordsPage, tools: LearningTools
) -> None:
    open_tab(page, 1)
    computer = tools.lookup("电脑")[0]
    vocabulary = tools.vocabulary
    vocabulary.save(
        computer.entry_id, computer.headword, computer.traditional, computer.reading,
        "computer", "saved", LookupContext("我的电脑"),
    )  # fmt: skip
    settle()
    item = page.first.saved.item(computer.entry_id)
    assert item is not None and item.category is not None
    assert item.category.id == "saved" and item.sentence == "我的电脑"
    act(page, "saved", Column.CATEGORY, computer.entry_id)
    menu = page.findChild(QMenu, "words.category_menu")
    assert menu is not None
    tricky = next(
        a for a in menu.actions() if a.objectName() == "words.category.tricky"
    )
    tricky.trigger()
    settle()
    moved = vocabulary.saved_word(computer.entry_id)
    assert moved is not None and moved.category_id == "tricky"
    assert moved.source_sentence == "我的电脑"  # kept
    menu.close()
    act(page, "saved", Column.REMOVE, computer.entry_id)
    assert vocabulary.saved_word(computer.entry_id) is None
    assert page.first.saved_empty.isVisible()


def test_saved_words_lists_a_few_then_show_all_then_show_fewer(
    qapp: QApplication,
) -> None:
    """Every saved word, listed, ran the page's length, as Your words had: a
    few rows, then Show all (how many) (polyglotic-hq 258; the user's F24,
    250)."""
    from tools.ui_lab.pages import full_tools

    page = WordsPage(full_tools(), None)
    page.show()
    settle()
    open_tab(page, 1)
    first = page.first
    saved = len(first.learner.vocabulary.saved_words)
    assert saved > SAVED_WORDS_ROWS
    assert len(first.saved.words.items) == SAVED_WORDS_ROWS
    assert first.saved.height() == SAVED_WORDS_ROWS * ROW
    assert first.saved_all.isVisible()
    assert first.saved_all.text() == f"Show all ({saved})"
    first.saved_all.click()
    settle()
    assert len(first.saved.words.items) == saved
    assert first.saved.height() == saved * ROW  # the page scrolls, not the table
    assert first.saved_all.text() == "Show fewer"
    page.learning_changed()  # a refresh keeps what was asked
    settle()
    assert len(first.saved.words.items) == saved
    page.ensureWidgetVisible(first.saved_all)
    settle()
    at = first.saved_all.mapTo(page, QPoint()).y()
    assert 0 <= at < page.height()
    height = inner(page).height()
    first.saved_all.click()
    laid_out(page, height)
    assert len(first.saved.words.items) == SAVED_WORDS_ROWS
    assert first.saved_all.text() == f"Show all ({saved})"
    assert first.saved_all.mapTo(page, QPoint()).y() == at
    page.close()


def test_a_few_saved_words_need_no_show_all(
    page: WordsPage, tools: LearningTools
) -> None:
    open_tab(page, 1)
    computer = tools.lookup("电脑")[0]
    tools.vocabulary.save(
        computer.entry_id, computer.headword, computer.traditional, computer.reading,
        "computer", "saved", LookupContext("我的电脑"),
    )  # fmt: skip
    settle()
    assert len(page.first.saved.words.items) == 1
    assert not page.first.saved_all.isVisible()


def test_unchanged_saved_rows_refresh_without_resetting_the_model(
    page: WordsPage, tools: LearningTools
) -> None:
    """Account/focus refreshes keep the same Saved model and selection."""
    computer = tools.lookup("电脑")[0]
    tools.vocabulary.save(
        computer.entry_id, computer.headword, computer.traditional, computer.reading,
        "computer", "saved", LookupContext("我的电脑"),
    )  # fmt: skip
    settle()
    table = page.select_tab(1).saved
    table.selectRow(0)
    resets = 0

    def reset() -> None:
        nonlocal resets
        resets += 1

    table.words.modelReset.connect(reset)
    changes: list[tuple[int, int]] = []
    table.words.dataChanged.connect(
        lambda first, last: changes.append((first.row(), last.row()))
    )
    page.learning_changed()
    settle()

    assert resets == 0
    assert changes == [(0, 0)]
    assert table.picked_entries() == [computer.entry_id]


def test_categories_are_added_renamed_and_deleted(
    page: WordsPage, tools: LearningTools
) -> None:
    vocabulary = tools.vocabulary
    page.select_tab(1).new_category.setText("  Food ")
    page.first.add_category.click()
    settle()
    food = next(c for c in vocabulary.categories if c.name == "Food")
    row = next(
        r
        for r in page.first.categories.children()
        if getattr(r, "category", None) == food
    )
    row.name.setText("Cooking")  # type: ignore[attr-defined]
    row.name.editingFinished.emit()  # type: ignore[attr-defined]
    settle()
    assert vocabulary.category(food.id).name == "Cooking"  # type: ignore[union-attr]
    row = next(
        r
        for r in page.first.categories.children()
        if getattr(getattr(r, "category", None), "id", None) == food.id
    )
    row.delete.click()  # type: ignore[attr-defined]
    settle()
    assert vocabulary.category(food.id) is None


def test_category_rows_are_reached_between_the_tab_bar_and_new_category(
    page: WordsPage,
) -> None:
    """The rows are rebuilt after the page; Tab still reaches them inside
    Saved words, not after that tab's remaining controls (131)."""
    from tests.ui_next.made_up import tab_stops

    open_tab(page, 1)

    stops = tab_stops(page)
    rows = [s for s in stops if s.objectName().startswith("category.")]
    assert len(rows) >= 3
    assert stops.index(page.tabs) < stops.index(rows[0])
    assert stops.index(rows[-1]) < stops.index(page.first.new_category)


def test_learning_changed_while_hidden_shows_when_the_page_next_shows(
    page: WordsPage, tools: LearningTools
) -> None:
    open_tab(page, 2)
    page.hide()
    computer = entry(tools, "电脑")
    tools.vocabulary.set_status(computer, WordStatus.KNOWN)
    settle()
    assert page.first.hearing.words.items  # not refreshed while hidden
    page.show()
    settle()
    assert page.first.hearing.words.items == []


def test_the_csv_export_writes_the_words_and_remembers(
    page: WordsPage, tools: LearningTools, tmp_path: Path
) -> None:
    computer = entry(tools, "电脑")
    tools.vocabulary.set_status(computer, WordStatus.LEARNING)
    path = tmp_path / "words.csv"
    assert export_csv(tools, path) == 1
    assert "电脑" in path.read_text(encoding="utf-8")
    assert export_csv(tools, tmp_path / "again.csv", only_new=True) == 0
    assert not page.select_tab(1).export_deck.isEnabled()  # no deck writer handed over


def test_linux_packed_tour_can_find_the_anki_export_button_and_dialog(
    tools: LearningTools, monkeypatch: pytest.MonkeyPatch
) -> None:
    titles: list[str] = []

    def cancel_save(_parent: QWidget, title: str, *_args: object) -> tuple[str, str]:
        titles.append(title)
        return "", ""

    monkeypatch.setattr(words_page.QFileDialog, "getSaveFileName", cancel_save)
    tools.deck_writer = GenankiDeckWriter()
    page = WordsPage(tools, None)
    button = page.select_tab(1).export_deck
    button.click()

    assert (button.accessibleName() or button.text(), titles) == (
        ANKI_EXPORT_BUTTON,
        [ANKI_EXPORT_TITLE],
    )


def chosen_file(monkeypatch: pytest.MonkeyPatch, path: Path) -> None:
    """The save dialog answers `path`, as if the learner picked it."""
    monkeypatch.setattr(
        words_page.QFileDialog, "getSaveFileName", lambda *_a, **_k: (str(path), "")
    )


written = export_written  # its file written on its own thread, and said (273)


def test_an_export_says_how_many_words_went_and_where(
    page: WordsPage,
    tools: LearningTools,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    open_tab(page, 1)
    tools.vocabulary.set_status(entry(tools, "电脑"), WordStatus.LEARNING)
    assert not page.first.export_result.isVisible()
    chosen_file(monkeypatch, tmp_path / "words.csv")
    page.first.export_csv.click()
    written(page)
    assert page.first.export_result.isVisible()
    where = str(tmp_path / "words.csv")  # the full path: where it went (273)
    assert page.first.export_result.text() == f"1 word written to {where}."
    page.first.only_new.setChecked(True)
    chosen_file(monkeypatch, tmp_path / "again.csv")
    page.first.export_csv.click()
    written(page)
    assert page.first.export_result.text() == (
        "Every word available to export was already exported in this format. "
        f"{tmp_path / 'again.csv'} is empty."
    )


def test_an_export_writes_off_the_interface_thread_with_the_buttons_busy(
    page: WordsPage,
    tools: LearningTools,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The deck file took 5.4 s and the CSV 1.6-1.8 s on the interface
    thread in the user's log (polyglotic-hq 273): the click now returns at
    once, the buttons busy and the page saying it's writing, and the file is
    written on a thread of its own."""
    tools.vocabulary.set_status(entry(tools, "电脑"), WordStatus.LEARNING)
    release, threads = threading.Event(), []
    write_csv = words_page.write_csv

    def slow_write(*args: object) -> tuple[EntryId, ...]:
        threads.append(threading.current_thread())
        assert release.wait(10)  # held until the test has looked
        return write_csv(*args)  # type: ignore[arg-type]

    monkeypatch.setattr(words_page, "write_csv", slow_write)
    chosen_file(monkeypatch, tmp_path / "words.csv")
    page.select_tab(1).export_csv.click()  # returns while the file is written
    assert threads and threads[0] is not threading.main_thread()
    busy = (page.first.export_csv, page.first.export_deck, page.first.only_new)
    assert not any(b.isEnabled() for b in busy)
    assert page.first.export_result.text() == "Saving words.csv…"
    page.first.export_csv.click()  # a second click meanwhile: nothing more
    release.set()
    written(page)
    assert len(threads) == 1
    assert page.first.export_csv.isEnabled() and page.first.only_new.isEnabled()
    assert not page.select_tab(1).export_deck.isEnabled()  # no deck writer, as before
    assert page.first.export_result.text().startswith("1 word written to")
    assert tools.vocabulary.is_exported(entry(tools, "电脑"))  # marked once written


def test_a_csv_of_only_new_words_after_a_deck_file_has_them(
    page: WordsPage,
    tools: LearningTools,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """368 (QA 361's B5): after an .apkg, Export CSV with words not yet
    exported in this format still includes them; each format has its own record."""
    computer = entry(tools, "电脑")
    tools.vocabulary.set_status(computer, WordStatus.LEARNING)
    tools.vocabulary.mark_exported([computer], AnkiFormat.DECK)  # an .apkg had it
    assert (
        page.select_tab(1).only_new.text()
        == "Only words not yet exported in this format"
    )
    page.first.only_new.setChecked(True)
    chosen_file(monkeypatch, tmp_path / "words.csv")
    page.first.export_csv.click()
    written(page)
    assert (
        page.first.export_result.text()
        == f"1 word written to {tmp_path / 'words.csv'}."
    )
    assert "电脑" in (tmp_path / "words.csv").read_text(encoding="utf-8-sig")
    chosen_file(monkeypatch, tmp_path / "again.csv")
    page.first.export_csv.click()  # the CSV's own record now has it
    written(page)
    assert page.first.export_result.text() == (
        "Every word available to export was already exported in this format. "
        f"{tmp_path / 'again.csv'} is empty."
    )


def test_incremental_export_includes_edits_made_during_the_previous_write(
    page: WordsPage,
    tools: LearningTools,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    vocabulary = tools.vocabulary
    clock = Clock()
    monkeypatch.setattr(vocabulary, "_clock", clock)
    computer = entry(tools, "电脑")
    other = entry(tools, "足球")
    vocabulary.save(
        computer, "电脑", "電腦", "diàn nǎo", "computer", "saved", LookupContext("")
    )
    vocabulary.set_status(other, WordStatus.LEARNING)
    vocabulary.edit_saved_word_note(computer, "Before the edit")
    vocabulary.mark_exported([computer], AnkiFormat.CSV)
    sentence = vocabulary.save_sentence(
        (SentencePart("我在家", "I am home."),), "我在家", "I am home.", "saved"
    )
    started, release = threading.Event(), threading.Event()
    write_csv = words_page.write_csv

    def waiting_write(
        words: AnkiWords, learner: words_page.WordsLearner, path: Path
    ) -> tuple[EntryId, ...]:
        started.set()
        assert release.wait(10)
        return write_csv(words, learner, path)

    monkeypatch.setattr(words_page, "write_csv", waiting_write)
    first = tmp_path / "first.csv"
    chosen_file(monkeypatch, first)
    page.select_tab(1).export_csv.click()
    try:
        assert started.wait(5)
        clock.advance(minutes=1)
        vocabulary.edit_saved_word_note(computer, "Remember the revised note")
        vocabulary.edit_sentence(sentence.id, "我回家了", "I went home.")
    finally:
        release.set()
    written(page)
    before = first.read_text(encoding="utf-8")
    assert "Before the edit" in before and "I am home." in before and "足球" in before

    second = tmp_path / "incremental.csv"
    chosen_file(monkeypatch, second)
    page.first.only_new.setChecked(True)
    page.first.export_csv.click()
    written(page)
    after = second.read_text(encoding="utf-8")
    assert "Remember the revised note" in after and "I went home." in after
    assert "足球" not in after


@pytest.mark.timing
def test_an_export_click_within_the_click_budget(
    page: WordsPage,
    tools: LearningTools,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    qapp: QApplication,
) -> None:
    """However long the file takes to write - here 200 ms a file - the
    click shows its change within the click budget (`budgets.CLICK`)."""
    tools.vocabulary.set_status(entry(tools, "电脑"), WordStatus.LEARNING)

    def slow_write(*args: object) -> tuple[EntryId, ...]:
        time.sleep(0.2)
        return (entry(tools, "电脑"),)

    open_tab(page, 1)
    monkeypatch.setattr(words_page, "write_csv", slow_write)
    chosen_file(monkeypatch, tmp_path / "words.csv")

    def take() -> Sampled:
        """Five clicks, each after the last one's file is written (that
        wait not timed); the garbage collector held off, as `sampled`."""
        runs = []
        gc.disable()
        try:
            for _ in range(5):
                written(page)
                runs.append(timed(qapp, page.first.export_csv.click))
        finally:
            gc.enable()
        return Sampled(tuple(runs))

    within(budgets.CLICK, take)
    written(page)


def test_an_export_that_cant_be_written_says_so_not_an_error(
    page: WordsPage,
    tools: LearningTools,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A CSV open in Excel is locked, and a folder can be read-only: the
    page says so (145 found the error went uncaught - the crash report's
    offer at the next start)."""
    tools.vocabulary.set_status(entry(tools, "电脑"), WordStatus.LEARNING)
    path = tmp_path / "words.csv"
    path.write_text("open elsewhere", encoding="utf-8")
    path.chmod(0o444)  # read-only, as a file another program holds
    open_tab(page, 1)
    chosen_file(monkeypatch, path)
    try:
        page.first.export_csv.click()
        written(page)
    finally:
        path.chmod(0o666)
    assert page.first.export_result.isVisible()
    assert page.first.export_result.text().startswith(f"Could not save {path}.")
    assert (
        export_csv(tools, tmp_path / "later.csv", only_new=True) == 1
    )  # not marked exported


def test_export_for_anki_links_to_how_to_import_it(
    page: WordsPage, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Anki import help opens the site's help on it, in the browser
    (polyglotic-hq 250, the user's F25)."""
    from PySide6.QtCore import QUrl
    from PySide6.QtGui import QDesktopServices

    from polyglotic_desktop.core.shared.papers import HELP_ANKI

    open_tab(page, 1)

    opened: list[str] = []

    def open_url(url: QUrl) -> bool:
        opened.append(url.toString())
        return True

    monkeypatch.setattr(QDesktopServices, "openUrl", open_url)
    export_help = (
        "Save your saved words, deck words and their sentences as a CSV to import "
        "into Anki, or as an Anki deck to open in Anki."
    )
    assert any(
        callable(text := getattr(widget, "text", None)) and text() == export_help
        for widget in page.first.findChildren(QWidget)
    )
    assert page.first.anki_help.isVisible()
    assert page.first.anki_help.text() == "Anki import help"
    page.first.anki_help.click()
    assert opened == [HELP_ANKI]
    assert HELP_ANKI.endswith("/help/your-words-and-anki/")


def test_what_an_export_says(qapp: QApplication) -> None:
    assert export_said(12, "polyglotic-words.apkg", False) == (
        "12 words written to polyglotic-words.apkg."
    )
    assert export_said(1, "w.csv", False) == "1 word written to w.csv."
    assert export_said(0, "w.csv", False).startswith("No words to export")
    assert export_said(0, "w.csv", True) == (
        "Every word available to export was already exported in this format. w.csv is empty."
    )
    assert "open" in export_said(None, "w.csv", False)
    # saved sentences go with the words (polyglotic-hq 459)
    assert export_said(12, "w.apkg", False, 3) == (
        "12 words written to w.apkg. And 3 saved sentences."
    )
    assert export_said(0, "w.apkg", True, 1) == "1 saved sentence written to w.apkg."


def test_a_word_pins_the_caption_windows_lookup(
    qapp: QApplication, tools: LearningTools
) -> None:
    card = LookupCard(tools)
    page = WordsPage(tools, card)
    page.show()
    settle()
    computer = entry(tools, "电脑")
    act(page, "words", Column.MEANING, computer)  # the meaning is the word's too
    assert card.pinned and card.model.word == "电脑"
    card.close_card()
    card.close()
    page.close()


class WindowsShown(QObject):
    """Every widget shown as a window of its own while it watches."""

    def __init__(self) -> None:
        super().__init__()
        self.shown: list[str] = []

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if (
            event.type() == QEvent.Type.Show
            and isinstance(watched, QWidget)
            and watched.isWindow()
        ):
            self.shown.append(type(watched).__name__)
        return False


def test_no_part_of_the_page_shows_as_a_window_of_its_own(
    qapp: QApplication, tools: LearningTools
) -> None:
    """A widget made visible before it has a parent flashes up as a window
    of its own on a real screen (and costs a native window): a category's
    Delete did, at every refresh of the categories."""
    watching = WindowsShown()
    qapp.installEventFilter(watching)
    try:
        page = WordsPage(tools, None)
        page.show()
        settle()
        tools.vocabulary.add_category("Food")  # the categories built again
        settle()
    finally:
        qapp.removeEventFilter(watching)
    assert watching.shown == ["WordsPage"]
    page.close()


def test_words_heard_while_listening_refresh_at_most_once_a_second(
    page: WordsPage, tools: LearningTools
) -> None:
    for n in range(5):  # captions finishing while the page shows
        tools.vocabulary.caption_finished(f"d{n}", tools.words_in("电脑"), False)
    assert (
        page.first._later.isActive() and page.first._later.interval() == HEARD_EVERY_MS
    )
    page.learning_changed("statuses")  # the learner's own change: at once
    assert page.first._later.interval() == 0


def test_counts_read_as_words(qapp: QApplication) -> None:
    """No "time(s)" or "word(s)" (the user, 2026-11-07)."""
    assert heard_times(1) == "heard once"
    assert heard_times(12) == "heard 12 times"
    assert words_count(1) == "1 word" and words_count(0) == "0 words"


def test_a_saved_words_row_says_its_counts_in_words(qapp: QApplication) -> None:
    """polyglotic-hq 133: a row said "heard 0 · by you 0 · in deck 0", and
    the card "Heard in 1 caption(s)". Each count is said only when it
    happened, in words (137)."""
    assert heard_line(ExposureCount()) == "not heard yet"
    assert heard_line(ExposureCount(1)) == "heard once"
    assert heard_line(ExposureCount(12, 1, 3)) == (
        "heard 12 times · 3 since added to your deck · you said it once"
    )
    assert heard_line(ExposureCount(0, 2)) == "not heard yet · you said it 2 times"
    assert heard_in(1) == "Heard in 1 caption" and heard_in(4) == "Heard in 4 captions"
    assert more_readings(1) == "+1 more reading"
    assert more_readings(2) == "+2 more readings"
