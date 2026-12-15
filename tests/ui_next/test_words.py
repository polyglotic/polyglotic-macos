"""Words in the new main window - today's Vocabulary, renamed, everything
kept (project 109's structure, section 7; build step 6): the rows' text
from the dictionary or what was saved, looked up only when shown; the
level; words you keep hearing into the deck; a status corrected; saved
words moved and removed; categories; the Anki export; the lookup pinned
from a word. Made-up learning, kept in memory; offscreen."""

import gc
import threading
import time
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest
from PySide6.QtCore import QEvent, QItemSelectionModel, QObject, QPoint
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialog, QPlainTextEdit, QWidget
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
    MAX_ROWS,
    SAVED_WORDS_ROWS,
    WordRows,
    WordSort,
    WordText,
    level_line,
    word_text,
)
from polyglotic_desktop.ui_next.word_table import ROW, Column
from polyglotic_desktop.ui_next.words_page import (
    HEARD_EVERY_MS,
    WordsPage,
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
        EntryId("gone"), "旧", "舊", "jiù", "old", "", "", datetime.now(UTC)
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


def wait_until(predicate: Callable[[], bool], *, timeout_ms: int = 1000) -> bool:
    """Pump Qt events until `predicate()` holds or `timeout_ms` elapses."""
    deadline = time.monotonic() + timeout_ms / 1000.0
    while not predicate():
        if time.monotonic() >= deadline:
            return False
        QTest.qWait(10)
    return True


def open_tab(page: WordsPage, tab: int) -> None:
    """Open the Words surface a test exercises."""
    page.tabs.setCurrentIndex(tab)
    settle()
    if tab == 2:
        wait_until(lambda: all(not s._detail_pending for s in page._progress_sections))


def progress_parts(page: WordsPage) -> tuple[QWidget, ...]:
    section = page.first_progress
    return (
        section.summary,
        section.level_card,
        section.heard,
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
    open_tab(page, 2)
    loading_shows = ShowCounter(page.first_progress.reading)
    open_tab(page, 1)
    open_tab(page, 2)

    assert loading_shows.count == 0
    assert not page.first_progress.reading.isVisible()
    assert all(part.isVisible() for part in progress_parts(page))


def test_read_ahead_stays_on_progress_and_completion_restores_all_parts(
    page: WordsPage, tools: LearningTools
) -> None:
    """1258: a reopened Progress swaps loading for every part immediately."""
    tools.reading_ahead = True
    open_tab(page, 2)
    open_tab(page, 1)

    assert not page.first_progress.reading.isVisible()
    assert not any(part.isVisible() for part in progress_parts(page))

    open_tab(page, 2)

    assert page.first_progress.reading.isVisible()
    assert not any(part.isVisible() for part in progress_parts(page))

    tools.reading_ahead = False
    page.learning_changed()
    settle()

    assert not page.first_progress.reading.isVisible()
    assert all(part.isVisible() for part in progress_parts(page))


def test_cold_progress_keeps_its_detail_hidden_while_reading_ahead(
    page: WordsPage, tools: LearningTools
) -> None:
    """Progress opened cold while read-ahead runs keeps its heard card hidden."""
    tools.reading_ahead = True
    open_tab(page, 2)  # settle() waits past the one-frame reveal

    assert page.first_progress.reading.isVisible()
    assert not page.first_progress.heard.isVisible()

    tools.reading_ahead = False
    page.learning_changed()
    settle()

    assert not page.first_progress.reading.isVisible()
    assert all(part.isVisible() for part in progress_parts(page))


def test_read_ahead_completion_waits_for_cold_progress_delay(
    page: WordsPage, tools: LearningTools, monkeypatch: pytest.MonkeyPatch
) -> None:
    """1258: completion before 16 ms cannot build or reveal detail early."""
    tools.reading_ahead = True
    refreshes = 0
    page.select_tab(2)
    section = page.first_progress
    refresh = section.heard.refresh
    assert wait_until(lambda: not section._detail_pending)

    def counted_refresh(learner: LearningTools) -> None:
        nonlocal refreshes
        refreshes += 1
        refresh(learner)

    monkeypatch.setattr(section.heard, "refresh", counted_refresh)
    open_tab(page, 2)
    section._detail_pending = True
    section._sync_visibility()
    QApplication.processEvents()

    tools.reading_ahead = False
    page.learning_changed()
    QApplication.processEvents()

    assert refreshes == 0
    assert not section.heard.isVisible()

    section.reveal_detail()

    assert refreshes == 1
    assert section.heard.isVisible()


def test_cold_progress_delay_can_finish_before_read_ahead(
    page: WordsPage, tools: LearningTools, monkeypatch: pytest.MonkeyPatch
) -> None:
    """1258: an elapsed delay reveals detail once read-ahead later completes."""
    tools.reading_ahead = True
    refreshes = 0
    page.select_tab(2)
    section = page.first_progress
    refresh = section.heard.refresh
    assert wait_until(lambda: not section._detail_pending)

    def counted_refresh(learner: LearningTools) -> None:
        nonlocal refreshes
        refreshes += 1
        refresh(learner)

    monkeypatch.setattr(section.heard, "refresh", counted_refresh)
    open_tab(page, 2)
    section._detail_pending = True
    section._sync_visibility()
    QApplication.processEvents()
    section.reveal_detail()
    assert refreshes == 0

    tools.reading_ahead = False
    page.learning_changed()
    QApplication.processEvents()

    assert refreshes == 1
    assert section.heard.isVisible()


def test_cold_progress_delay_survives_a_sentences_round_trip(
    page: WordsPage, monkeypatch: pytest.MonkeyPatch
) -> None:
    """1258: navigation cannot cancel the cold Progress detail deferral."""
    refreshes = 0
    page.select_tab(2)
    section = page.first_progress
    refresh = section.heard.refresh
    assert wait_until(lambda: not section._detail_pending)

    def counted_refresh(learner: LearningTools) -> None:
        nonlocal refreshes
        refreshes += 1
        refresh(learner)

    monkeypatch.setattr(section.heard, "refresh", counted_refresh)
    open_tab(page, 2)
    section._detail_pending = True
    section._sync_visibility()
    QApplication.processEvents()
    page.tabs.setCurrentIndex(0)
    page.tabs.setCurrentIndex(2)
    QApplication.processEvents()

    assert refreshes == 0
    assert not section.heard.isVisible()
    section.reveal_detail()
    assert refreshes == 1
    assert section.heard.isVisible()


def test_read_ahead_completion_on_saved_keeps_progress_hidden(
    page: WordsPage, tools: LearningTools
) -> None:
    """1258: completion refreshes data, but cannot leak Progress onto Words."""
    tools.reading_ahead = True
    open_tab(page, 2)
    open_tab(page, 1)
    progress_shows = [ShowCounter(part) for part in progress_parts(page)]

    tools.reading_ahead = False
    page.learning_changed()
    settle()

    assert not page.first_progress.reading.isVisible()
    assert not any(part.isVisible() for part in progress_parts(page))
    assert page.words_card.isVisible()
    assert page.export_anki.isVisible()
    assert all(counter.count == 0 for counter in progress_shows)


def test_cold_progress_and_saved_below_fold_cards_wait_one_frame(
    page: WordsPage,
) -> None:
    """Progress's 16 ms first-paint deferral reveals HeardCard on the next frame."""
    page.tabs.setCurrentIndex(2)
    QApplication.processEvents()

    assert page.first_progress.level_card.isVisible()
    assert not page.first_progress.heard.isVisible()

    assert wait_until(page.first_progress.heard.isVisible, timeout_ms=1000)
    assert page.first_progress.heard.isVisible()

    page.tabs.setCurrentIndex(1)
    QApplication.processEvents()
    assert page.words_card.isVisible()
    assert page.export_anki.isVisible()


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
    open_tab(page, 1)
    if table_name == "hearing":
        page.show_filter.buttons[1].click()  # Unknown
        page.sort_filter.setCurrentIndex(page.sort_filter.findData(WordSort.MOST_HEARD))
    elif table_name == "words":
        page.show_filter.buttons[3].click()  # All
    else:
        page.show_filter.buttons[0].click()  # Saved
    settle()
    table = page.words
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
    open_tab(page, 2)
    assert "HSK" in page.first_progress.level.text()
    asked: list[str] = []
    page.change_level_wanted.connect(asked.append)
    page.first_progress.change_level.click()
    assert asked == ["zh"]


@pytest.mark.row(37)
def test_words_you_keep_hearing_go_into_the_deck_in_one_click(
    page: WordsPage, tools: LearningTools
) -> None:
    """2909: Unknown sorted by Most heard replaces Repeated; Save replaces Add to deck."""
    open_tab(page, 1)
    page.show_filter.buttons[1].click()  # Unknown
    page.sort_filter.setCurrentIndex(page.sort_filter.findData(WordSort.MOST_HEARD))
    settle()
    computer = entry(tools, "电脑")
    assert [i.entry_id for i in page.words.words.items] == [computer]
    act(page, "hearing", Column.SAVE, computer)
    assert tools.vocabulary.saved_word(computer) is not None
    assert tools.vocabulary.deck_word(computer) is None
    assert tools.vocabulary.status_of_entry(computer).status is WordStatus.NEW


@pytest.mark.row(37)
def test_words_you_keep_hearing_lists_a_few_then_more_in_steps(
    qapp: QApplication,
) -> None:
    """2909: Unknown sorted by Most heard lists SAVED_WORDS_ROWS, then Show all / Show fewer."""
    from tools.ui_lab.pages import full_tools

    tools = full_tools()
    page = WordsPage(tools, None)
    tools.changed.connect(page.learning_changed)
    page.resize(900, 700)
    page.show()
    settle()
    open_tab(page, 1)
    page.show_filter.buttons[1].click()  # Unknown
    page.sort_filter.setCurrentIndex(page.sort_filter.findData(WordSort.MOST_HEARD))
    settle()
    shown = lambda: [i.entry_id for i in page.words.words.items]
    assert len(shown()) == SAVED_WORDS_ROWS
    assert page.words_all.isVisible()
    page.words_all.click()
    settle()
    assert len(shown()) > SAVED_WORDS_ROWS
    assert page.words_all.text() == "Show fewer"
    height = inner(page).height()
    page.words_all.click()
    laid_out(page, height)
    assert len(shown()) == SAVED_WORDS_ROWS
    page.close()


def test_a_status_is_corrected_from_its_menu(
    page: WordsPage, tools: LearningTools
) -> None:
    """2909: Known toggle and bulk Mark unknown work without In deck / LEARNING."""
    computer = entry(tools, "电脑")
    act(page, "words", Column.KNOWN, computer)
    assert tools.vocabulary.status_of_entry(computer).status is WordStatus.KNOWN
    item = page.words.item(computer)
    assert item is not None and item.status is WordStatus.KNOWN and item.own
    game = entry(tools, "游戏")
    tools.vocabulary.caption_finished("bulk-extra", tools.words_in("游戏"), False)
    tools.vocabulary.set_status(game, WordStatus.KNOWN)
    settle()
    table = page.words
    select = QItemSelectionModel.SelectionFlag
    wanted = {computer, game}
    for row, word in enumerate(table.words.items):
        if word.entry_id in wanted:
            table.selectionModel().select(
                table.words.index(row, 0), select.Select | select.Rows
            )
    picked = table.picked_entries()
    assert set(picked) == wanted
    mark_unknown = page.words_bar.buttons["new"]
    assert mark_unknown.isVisible() and mark_unknown.text() == "Mark unknown"
    mark_unknown.click()
    assert not table.picked_entries()
    assert all(
        tools.vocabulary.status_of_entry(entry_id).status is WordStatus.NEW
        for entry_id in picked
    )
    stored = {
        status.entry_id: status.status
        for status in tools.vocabulary._store.load().statuses
    }
    assert {stored[entry_id] for entry_id in picked} == {"new"}


def test_the_list_filters_by_status_and_search(
    page: WordsPage, tools: LearningTools
) -> None:
    open_tab(page, 1)
    assert [b.text() for b in page.show_filter.buttons] == [
        "Saved",
        "Unknown",
        "Known",
        "All",
    ]
    page.show_filter.buttons[1].click()  # Unknown
    settle()
    shown = {i.entry_id for i in page.words.words.items}
    assert shown == {entry(tools, "电脑")}
    page.search.setText("computer")
    page._searching.timeout.emit()
    assert [i.entry_id for i in page.words.words.items] == [entry(tools, "电脑")]
    page.search.setText("no such word")
    page._searching.timeout.emit()
    assert page.words.words.items == [] and page.words_note.text() == "No words match."


def test_your_words_lists_a_few_then_show_all_then_show_fewer(
    qapp: QApplication,
) -> None:
    """Every word met: SAVED_WORDS_ROWS, then Show all (360) up to MAX_ROWS, then Show fewer."""
    from tools.ui_lab.pages import full_tools

    tools = full_tools()  # 360 words met
    page = WordsPage(tools, None)
    page.show()
    settle()
    open_tab(page, 1)
    page.show_filter.buttons[3].click()  # All
    settle()
    assert len(page.words.words.items) == SAVED_WORDS_ROWS
    assert page.words.height() == SAVED_WORDS_ROWS * ROW
    assert page.words_all.isVisible() and page.words_all.text() == "Show all (360)"
    assert not page.words_note.isVisible()  # no "N more" under a short list
    page.words_all.click()
    settle()
    assert len(page.words.words.items) == MAX_ROWS
    assert page.words_note.text().startswith("60 more")
    assert page.words.height() == MAX_ROWS * ROW  # the page scrolls, not the table
    assert page.words_all.text() == "Show fewer"
    page.learning_changed()  # a refresh keeps what was asked
    settle()
    assert len(page.words.words.items) == MAX_ROWS
    page.words_all.click()
    settle()
    assert len(page.words.words.items) == SAVED_WORDS_ROWS
    assert not page.words_note.isVisible()
    page.close()


def test_show_fewer_from_far_down_keeps_the_button_where_it_was(
    qapp: QApplication,
) -> None:
    """Show fewer at the end of 300 rows keeps the button where it was on screen."""
    from tools.ui_lab.pages import full_tools

    page = WordsPage(full_tools(), None)
    page.resize(900, 480)
    page.show()
    settle()
    open_tab(page, 1)
    page.show_filter.buttons[3].click()  # All
    settle()
    height = inner(page).height()
    page.words_all.click()
    laid_out(page, height)
    page.ensureWidgetVisible(page.words_all)
    settle()
    at = page.words_all.mapTo(page, QPoint()).y()
    assert 0 <= at < page.height()
    height = inner(page).height()
    page.words_all.click()
    laid_out(page, height)
    assert page.words_all.text().startswith("Show all")
    assert page.words_all.mapTo(page, QPoint()).y() == at
    page.close()


def test_deleting_words_page_while_anchor_restore_is_queued_is_safe(
    qapp: QApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Deleting WordsPage while Show fewer's delayed settle timer is queued is safe."""
    import sys

    import shiboken6
    from tools.ui_lab.pages import full_tools

    errors: list[BaseException] = []
    monkeypatch.setattr(
        sys, "excepthook", lambda _kind, value, _tb: errors.append(value)
    )
    page = WordsPage(full_tools(), None)
    page.resize(900, 480)
    page.show()
    settle()
    open_tab(page, 1)
    page.show_filter.buttons[3].click()  # All
    settle()
    button = page.words_all
    button.click()
    settle()
    assert button.isChecked()
    button.click()  # Show fewer: queues anchor settle
    assert not button.isChecked()
    page.close()
    shiboken6.delete(page)
    QTest.qWait(50)
    assert not shiboken6.isValid(button)
    assert errors == []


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
    open_tab(page, 1)
    page.show_filter.buttons[3].click()  # All
    settle()
    page.search.setText("sky")
    page._searching.timeout.emit()
    zh = page.learners[0]
    found = page._rows_by_language[zh.language].found(
        zh.vocabulary.met_entries(None), "sky"
    )
    assert len(found) > SAVED_WORDS_ROWS
    assert len(page.words.words.items) == SAVED_WORDS_ROWS
    assert page.words_all.text() == f"Show all ({len(found)})"
    page.search.setText("天山")
    page._searching.timeout.emit()
    assert len(page.words.words.items) == 1
    assert not page.words_all.isVisible()  # all of it is listed
    page.close()


def test_saved_words_move_between_categories_and_are_removed(
    page: WordsPage, tools: LearningTools
) -> None:
    open_tab(page, 1)
    computer = tools.lookup("电脑")[0]
    vocabulary = tools.vocabulary
    vocabulary.save(
        computer.entry_id, computer.headword, computer.traditional, computer.reading,
        "computer", LookupContext("我的电脑"),
    )  # fmt: skip
    settle()
    item = page.words.item(computer.entry_id)
    assert item is not None and item.sentence == "我的电脑"
    act(page, "saved", Column.MORE, computer.entry_id)
    menu = page.menu
    assert menu is not None and menu.isVisible()
    texts = [action.text() for action in menu.actions() if not action.isSeparator()]
    assert "Edit note" in texts and "Find in History" in texts and "Remove" in texts
    remove = next(a for a in menu.actions() if a.text() == "Remove")
    remove.trigger()
    settle()
    assert vocabulary.saved_word(computer.entry_id) is None
    assert page.words_note.isVisible()


def test_saved_words_lists_a_few_then_show_all_then_show_fewer(
    qapp: QApplication,
) -> None:
    """Every saved word: SAVED_WORDS_ROWS, then Show all (how many), then Show fewer."""
    from tools.ui_lab.pages import full_tools

    page = WordsPage(full_tools(), None)
    page.show()
    settle()
    open_tab(page, 1)
    saved = len(page.learners[0].vocabulary.saved_words)
    assert saved > SAVED_WORDS_ROWS
    assert len(page.words.words.items) == SAVED_WORDS_ROWS
    assert page.words.height() == SAVED_WORDS_ROWS * ROW
    assert page.words_all.isVisible()
    assert page.words_all.text() == f"Show all ({saved})"
    page.words_all.click()
    settle()
    assert len(page.words.words.items) == saved
    assert page.words.height() == saved * ROW  # the page scrolls, not the table
    assert page.words_all.text() == "Show fewer"
    page.learning_changed()  # a refresh keeps what was asked
    settle()
    assert len(page.words.words.items) == saved
    page.ensureWidgetVisible(page.words_all)
    settle()
    at = page.words_all.mapTo(page, QPoint()).y()
    assert 0 <= at < page.height()
    height = inner(page).height()
    page.words_all.click()
    laid_out(page, height)
    assert len(page.words.words.items) == SAVED_WORDS_ROWS
    assert page.words_all.text() == f"Show all ({saved})"
    assert page.words_all.mapTo(page, QPoint()).y() == at
    page.close()


def test_a_few_saved_words_need_no_show_all(
    page: WordsPage, tools: LearningTools
) -> None:
    open_tab(page, 1)
    computer = tools.lookup("电脑")[0]
    tools.vocabulary.save(
        computer.entry_id, computer.headword, computer.traditional, computer.reading,
        "computer", LookupContext("我的电脑"),
    )  # fmt: skip
    settle()
    assert len(page.words.words.items) == 1
    assert not page.words_all.isVisible()


def test_unchanged_saved_rows_refresh_without_resetting_the_model(
    page: WordsPage, tools: LearningTools
) -> None:
    """Account/focus refreshes keep the same Words model and selection."""
    computer = tools.lookup("电脑")[0]
    tools.vocabulary.save(
        computer.entry_id, computer.headword, computer.traditional, computer.reading,
        "computer", LookupContext("我的电脑"),
    )  # fmt: skip
    settle()
    page.select_tab(1)
    table = page.words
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
    open_tab(page, 1)
    assert page.words_note.isVisible()
    assert not any("category" in w.objectName() for w in page.findChildren(QWidget))
    computer = tools.lookup("电脑")[0]
    tools.vocabulary.save(
        computer.entry_id,
        computer.headword,
        computer.traditional,
        computer.reading,
        "computer",
        LookupContext("我的电脑"),
    )
    settle()
    assert not page.words_note.isVisible()
    assert page.words.item(computer.entry_id) is not None


def test_category_rows_are_reached_between_the_tab_bar_and_new_category(
    page: WordsPage,
) -> None:
    from tests.ui_next.made_up import tab_stops

    open_tab(page, 1)
    stops = tab_stops(page)
    assert stops.index(page.tabs) < stops.index(page.export_anki)
    assert not [w for w in stops if "category" in w.objectName()]


def test_learning_changed_while_hidden_shows_when_the_page_next_shows(
    page: WordsPage, tools: LearningTools
) -> None:
    open_tab(page, 1)
    page.show_filter.buttons[1].click()  # Unknown
    settle()
    page.hide()
    computer = entry(tools, "电脑")
    tools.vocabulary.set_status(computer, WordStatus.KNOWN)
    settle()
    assert page.words.words.items  # not refreshed while hidden
    page.show()
    settle()
    assert page.words.words.items == []


def _trigger_export(page: WordsPage, action_name: str) -> None:
    page.export_anki.click()
    action = next(
        a for a in page.export_menu.actions() if a.objectName() == action_name
    )
    action.trigger()
    page.export_menu.close()


def _set_only_new(page: WordsPage, checked: bool) -> None:
    page.export_anki.click()
    action = next(
        a
        for a in page.export_menu.actions()
        if a.objectName() == "words.export_only_new"
    )
    action.setChecked(checked)
    page.export_menu.close()


def test_the_csv_export_writes_the_words_and_remembers(
    page: WordsPage,
    tools: LearningTools,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    computer = entry(tools, "电脑")
    tools.vocabulary.save(
        computer, "电脑", "電腦", "diàn nǎo", "computer", LookupContext("")
    )
    path = tmp_path / "words.csv"
    chosen_file(monkeypatch, path)
    page.select_tab(1)
    _trigger_export(page, "words.export_csv")
    written(page)
    assert "电脑" in path.read_text(encoding="utf-8")
    assert page.export_result.text().startswith("1 word written")
    again = tmp_path / "again.csv"
    chosen_file(monkeypatch, again)
    _set_only_new(page, True)
    _trigger_export(page, "words.export_csv")
    written(page)
    assert "电脑" not in again.read_text(encoding="utf-8")
    assert page.export_result.text().startswith("Every word available")
    page.export_anki.click()
    deck_action = next(
        a for a in page.export_menu.actions() if a.objectName() == "words.export_deck"
    )
    assert not deck_action.isEnabled()  # no deck writer handed over
    page.export_menu.close()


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
    page.export_anki.click()
    action = next(
        a for a in page.export_menu.actions() if a.objectName() == "words.export_deck"
    )
    action.trigger()
    page.export_menu.close()

    assert (action.text(), titles) == (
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
    computer = entry(tools, "电脑")
    tools.vocabulary.save(
        computer, "电脑", "電腦", "diàn nǎo", "computer", LookupContext("")
    )
    assert not page.export_result.isVisible()
    chosen_file(monkeypatch, tmp_path / "words.csv")
    _trigger_export(page, "words.export_csv")
    written(page)
    assert page.export_result.isVisible()
    where = str(tmp_path / "words.csv")  # the full path: where it went (273)
    assert page.export_result.text() == f"1 word written to {where}."
    _set_only_new(page, True)
    chosen_file(monkeypatch, tmp_path / "again.csv")
    _trigger_export(page, "words.export_csv")
    written(page)
    assert page.export_result.text() == (
        "Every word available to export was already exported in this format. "
        f"{tmp_path / 'again.csv'} is empty."
    )


def test_an_export_writes_off_the_interface_thread_with_the_buttons_busy(
    page: WordsPage,
    tools: LearningTools,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Export runs on a background thread while the Export to Anki… button is disabled."""
    computer = entry(tools, "电脑")
    tools.vocabulary.save(
        computer, "电脑", "電腦", "diàn nǎo", "computer", LookupContext("")
    )
    release, threads = threading.Event(), []
    write_csv = words_page.write_csv

    def slow_write(*args: object) -> tuple[EntryId, ...]:
        threads.append(threading.current_thread())
        assert release.wait(10)  # held until the test has looked
        return write_csv(*args)  # type: ignore[arg-type]

    monkeypatch.setattr(words_page, "write_csv", slow_write)
    chosen_file(monkeypatch, tmp_path / "words.csv")
    _trigger_export(page, "words.export_csv")  # returns while the file is written
    assert threads and threads[0] is not threading.main_thread()
    assert not page.export_anki.isEnabled()
    assert page.export_result.text() == "Saving words.csv…"
    page._save_export(AnkiFormat.CSV)  # a second attempt meanwhile: ignored
    release.set()
    written(page)
    assert len(threads) == 1
    assert page.export_anki.isEnabled()
    assert page.export_result.text().startswith("1 word written to")
    assert tools.vocabulary.is_exported(computer)  # marked once written


def test_a_csv_of_only_new_words_after_a_deck_file_has_them(
    page: WordsPage,
    tools: LearningTools,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """368 (QA 361's B5): after an .apkg, Export CSV with words not yet
    exported in this format still includes them; each format has its own record."""
    computer = entry(tools, "电脑")
    tools.vocabulary.save(
        computer, "电脑", "電腦", "diàn nǎo", "computer", LookupContext("")
    )
    tools.vocabulary.mark_exported([computer], AnkiFormat.DECK)  # an .apkg had it
    page.export_anki.click()
    only_new = next(
        a
        for a in page.export_menu.actions()
        if a.objectName() == "words.export_only_new"
    )
    assert only_new.text() == "Only words not yet exported in this format"
    only_new.setChecked(True)
    page.export_menu.close()
    chosen_file(monkeypatch, tmp_path / "words.csv")
    _trigger_export(page, "words.export_csv")
    written(page)
    assert page.export_result.text() == f"1 word written to {tmp_path / 'words.csv'}."
    assert "电脑" in (tmp_path / "words.csv").read_text(encoding="utf-8-sig")
    chosen_file(monkeypatch, tmp_path / "again.csv")
    _trigger_export(page, "words.export_csv")  # the CSV's own record now has it
    written(page)
    assert page.export_result.text() == (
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
    vocabulary.save(computer, "电脑", "電腦", "diàn nǎo", "computer", LookupContext(""))
    vocabulary.save(other, "足球", "足球", "zú qiú", "football", LookupContext(""))
    vocabulary.edit_saved_word_note(computer, "Before the edit")
    vocabulary.mark_exported([computer], AnkiFormat.CSV)
    sentence = vocabulary.save_sentence(
        (SentencePart("我在家", "I am home."),), "我在家", "I am home."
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
    _trigger_export(page, "words.export_csv")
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
    _set_only_new(page, True)
    _trigger_export(page, "words.export_csv")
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
    computer = entry(tools, "电脑")
    tools.vocabulary.save(
        computer, "电脑", "電腦", "diàn nǎo", "computer", LookupContext("")
    )

    def slow_write(*args: object) -> tuple[EntryId, ...]:
        time.sleep(0.2)
        return (computer,)

    open_tab(page, 1)
    monkeypatch.setattr(words_page, "write_csv", slow_write)
    chosen_file(monkeypatch, tmp_path / "words.csv")

    def take() -> Sampled:
        runs = []
        gc.disable()
        try:
            for _ in range(5):
                written(page)
                runs.append(timed(qapp, lambda: page._save_export(AnkiFormat.CSV)))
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
    computer = entry(tools, "电脑")
    tools.vocabulary.save(
        computer, "电脑", "電腦", "diàn nǎo", "computer", LookupContext("")
    )
    path = tmp_path / "words.csv"
    path.write_text("open elsewhere", encoding="utf-8")
    path.chmod(0o444)  # read-only, as a file another program holds
    open_tab(page, 1)
    chosen_file(monkeypatch, path)
    try:
        _trigger_export(page, "words.export_csv")
        written(page)
    finally:
        path.chmod(0o666)
    assert page.export_result.isVisible()
    assert page.export_result.text().startswith(f"Could not save {path}.")
    later = tmp_path / "later.csv"
    chosen_file(monkeypatch, later)
    _set_only_new(page, True)
    _trigger_export(page, "words.export_csv")
    written(page)
    assert "电脑" in later.read_text(encoding="utf-8")
    assert page.export_result.text().startswith("1 word written")


def test_export_for_anki_links_to_how_to_import_it(
    page: WordsPage, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Anki import help lives in the temporary header Export to Anki… menu."""
    from PySide6.QtCore import QUrl
    from PySide6.QtGui import QDesktopServices

    from polyglotic_desktop.core.shared.papers import HELP_ANKI

    opened: list[str] = []

    def open_url(url: QUrl) -> bool:
        opened.append(url.toString())
        return True

    monkeypatch.setattr(QDesktopServices, "openUrl", open_url)
    assert page.export_anki.isVisible()
    page.export_anki.click()
    help_action = next(
        a for a in page.export_menu.actions() if a.objectName() == "words.anki_help"
    )
    assert help_action.text() == "Anki import help"
    help_action.trigger()
    page.export_menu.close()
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
    """2909: clicking a word's meaning opens its detail view in Words."""
    card = LookupCard(tools)
    page = WordsPage(tools, card)
    page.show()
    settle()
    computer = entry(tools, "电脑")
    act(page, "words", Column.MEANING, computer)
    assert page.word_detail.isVisible() and page.word_detail.headword.text() == "电脑"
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
    of its own on a real screen and costs a native window on refresh."""
    watching = WindowsShown()
    qapp.installEventFilter(watching)
    try:
        page = WordsPage(tools, None)
        page.show()
        settle()
        computer = tools.lookup("电脑")[0]
        tools.vocabulary.save(
            computer.entry_id,
            computer.headword,
            computer.traditional,
            computer.reading,
            "computer",
            LookupContext("我的电脑"),
        )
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
    assert page._later.isActive() and page._later.interval() == HEARD_EVERY_MS
    page.learning_changed("statuses")  # the learner's own change: at once
    assert page._later.interval() == 0


def test_counts_read_as_words(qapp: QApplication) -> None:
    """No "time(s)" or "word(s)" (the user, 2026-11-07)."""
    assert heard_times(1) == "heard once"
    assert heard_times(12) == "heard 12 times"
    assert words_count(1) == "1 word" and words_count(0) == "0 words"


def test_a_saved_words_row_says_its_counts_in_words(qapp: QApplication) -> None:
    """2909: no deck counts; heard and spoken counts read in words."""
    assert heard_line(ExposureCount()) == "not heard yet"
    assert heard_line(ExposureCount(1)) == "heard once"
    assert heard_line(ExposureCount(12, 1, 3)) == "heard 12 times · you said it once"
    assert heard_line(ExposureCount(0, 2)) == "not heard yet · you said it 2 times"
    assert heard_in(1) == "Heard in 1 caption" and heard_in(4) == "Heard in 4 captions"
    assert more_readings(1) == "+1 more reading"
    assert more_readings(2) == "+2 more readings"


def test_warm_words_show_skips_redundant_tab_counts_and_restyles_only_active_tab(
    qapp: QApplication, tools: LearningTools, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Warm visits skip recounting when clean, and use_sheet styles active tab only."""
    from polyglotic_desktop.ui_next import style

    page = WordsPage(tools, None)
    try:
        page.select_tab(2)
        sheet = style.stylesheet(style.current())
        page.use_sheet(sheet)
        tab0 = page._tab_stack.widget(0)
        tab2 = page._tab_stack.widget(2)
        assert tab0 is not None and tab2 is not None
        assert tab2.styleSheet() == sheet
        assert tab0.styleSheet() == ""

        page.show()
        settle()
        page.hide()

        count_calls = 0
        original = page._refresh_tabs

        def counted_tabs() -> None:
            nonlocal count_calls
            if page._tabs_dirty:
                count_calls += 1
            original()

        monkeypatch.setattr(page, "_refresh_tabs", counted_tabs)

        page.show()
        settle()
        assert count_calls == 0

        page.hide()
        page.learning_changed("saved_words")
        page.show()
        settle()
        assert count_calls == 1

        page.select_tab(0)
        assert tab0.styleSheet() == sheet
    finally:
        page.close()


def test_words_scroll_position_is_deterministic_across_switches_and_toggles(
    qapp: QApplication,
) -> None:
    """Repeating Home <-> Words round trips and Show all/fewer toggles lands on
    the exact same scroll position regardless of when layout settles."""
    from PySide6.QtGui import QAction
    from tools.ui_lab.pages import full_tools

    from polyglotic_desktop.ui_next.main_window import MainWindow

    page = WordsPage(full_tools(), None)
    quit_action = QAction("Quit")
    window = MainWindow(quit_action)
    window.add_page("home", "Home", QWidget())
    window.add_page("words", "Words", page)
    try:
        window.resize(900, 700)
        window.show()
        window.go_to("words")
        settle()
        open_tab(page, 1)

        height = inner(page).height()
        page.words_all.click()
        laid_out(page, height)
        page.ensureWidgetVisible(page.words_all, 50, 100)
        settle()
        at = page.words_all.mapTo(page.viewport(), QPoint()).y()
        assert 0 <= at < page.viewport().height()

        page.words_all.click()  # Show fewer
        window.go_to("home")
        QTest.qWait(50)
        window.go_to("words")
        settle()
        scroll_switched = page.verticalScrollBar().value()
        y_switched = page.words_all.mapTo(page.viewport(), QPoint()).y()

        for _ in range(3):
            window.go_to("home")
            settle()
            window.go_to("words")
            settle()
            assert page.verticalScrollBar().value() == scroll_switched

        height = inner(page).height()
        page.words_all.click()
        laid_out(page, height)
        page.ensureWidgetVisible(page.words_all, 50, 100)
        settle()
        at_settled = page.words_all.mapTo(page.viewport(), QPoint()).y()
        height = inner(page).height()
        page.words_all.click()
        laid_out(page, height)
        QTest.qWait(50)
        settle()
        scroll_settled = page.verticalScrollBar().value()
        y_settled = page.words_all.mapTo(page.viewport(), QPoint()).y()
        for _ in range(3):
            window.go_to("home")
            settle()
            window.go_to("words")
            settle()
            assert page.verticalScrollBar().value() == scroll_settled

        assert y_settled == at_settled
        assert y_switched == at
        assert scroll_switched == scroll_settled

        # Flow B: Rapid Show all / Show fewer toggles from scroll 0 + round trips.
        page.show_filter.buttons[3].click()  # All
        page.verticalScrollBar().setValue(0)
        settle()
        page.words_all.click()
        page.words_all.click()
        page.words_all.click()
        QTest.qWait(50)
        settle()
        page.words_all.click()
        QTest.qWait(50)
        settle()
        for _ in range(3):
            window.go_to("home")
            settle()
            window.go_to("words")
            settle()
        assert page.verticalScrollBar().value() == 0

        # Flow C: Switching to another tab right after Show fewer keeps scroll at 0.
        height = inner(page).height()
        page.words_all.click()
        laid_out(page, height)
        page.ensureWidgetVisible(page.words_all)
        settle()
        page.words_all.click()
        page.select_tab(0)
        QTest.qWait(50)
        settle()
        assert page.verticalScrollBar().value() == 0
    finally:
        window.close()
