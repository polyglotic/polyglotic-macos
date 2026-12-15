"""Several words picked at once in Words' lists (polyglotic-hq 342; the
user, 2026-11-15: "Should be a faster way to multiselect known words ...
yes shift clicking range"): Shift-click picks every row between, Ctrl-click
adds or takes one away, the keyboard does both, and the bar above the list
does an action to them all. Made-up learning, offscreen."""

from collections.abc import Iterator
from dataclasses import replace

import pytest
from PySide6.QtCore import QEvent, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication
from tests.lexicon.sample import chinese_sample
from tests.ui.fakes import tools_for

from polyglotic_desktop.core.learning.lookups import LookupContext
from polyglotic_desktop.core.learning.vocabulary import Changed, VocabularyChanged
from polyglotic_desktop.core.lexicon.chinese import ChineseDictionary
from polyglotic_desktop.core.shared import EntryId, Level, WordStatus
from polyglotic_desktop.ports.word_classes import WordClass
from polyglotic_desktop.ui.interface_language import install
from polyglotic_desktop.ui.learning import LearningTools
from polyglotic_desktop.ui_next.lookup_card import HOVER_WIDTHS, LookupCard
from polyglotic_desktop.ui_next.style import px
from polyglotic_desktop.ui_next.views.words import WordSort
from polyglotic_desktop.ui_next.word_table import Column, WordTable
from polyglotic_desktop.ui_next.words_page import WordsPage

WORDS = ("电脑", "足球", "研究", "生命", "起源", "游戏")


@pytest.fixture(autouse=True)
def windows_deleted(qapp: QApplication) -> Iterator[None]:
    before = set(QApplication.topLevelWidgets())
    yield
    for widget in QApplication.topLevelWidgets():
        if widget not in before:
            widget.deleteLater()
    QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)


def settle() -> None:
    QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    QApplication.processEvents()


@pytest.fixture
def tools() -> LearningTools:
    tools = tools_for(ChineseDictionary(chinese_sample()), "hsk-2025")
    tools.vocabulary.set_level(Level("hsk-2025", 0))  # every word new
    for n in range(3):
        tools.vocabulary.caption_finished(
            f"c{n}", tools.words_in("".join(WORDS)), False
        )
    return tools


@pytest.fixture
def words(qapp: QApplication, tools: LearningTools) -> WordsPage:
    page = WordsPage(tools)
    tools.changed.connect(page.learning_changed)
    page.resize(900, 900)
    page.show()
    settle()
    page.select_tab(1)
    page.show_filter.buttons[3].click()  # All words
    settle()
    return page


def entry(tools: LearningTools, word: str) -> EntryId:
    return tools.lookup(word)[0].entry_id


def click(table: WordTable, row: int, held: Qt.KeyboardModifier) -> None:
    column = table.words.columns.index(Column.MEANING)
    cell = table.visualRect(table.words.index(row, column))
    QTest.mouseClick(table.viewport(), Qt.MouseButton.LeftButton, held, cell.center())
    settle()


def shown(table: WordTable) -> list[EntryId]:
    return [item.entry_id for item in table.words.items]


def test_shift_click_picks_the_rows_between_without_doing_their_action(
    words: WordsPage,
) -> None:
    table = words.words
    looked_up: list[str] = []
    table.acted.connect(lambda column, entry, _cell: looked_up.append(entry))
    assert len(shown(table)) >= 5
    click(table, 1, Qt.KeyboardModifier.NoModifier)  # one row: opens detail
    assert len(looked_up) == 1 and words.words_bar.isHidden()
    words.close_word()
    settle()
    click(table, 4, Qt.KeyboardModifier.ShiftModifier)
    assert len(looked_up) == 1  # Shift picks, never opens detail
    assert table.picked_entries() == shown(table)[1:5]
    assert not words.words_bar.isHidden()
    assert words.words_bar.count.text() == "4 words selected"
    click(table, 2, Qt.KeyboardModifier.ControlModifier)  # Ctrl takes one away
    assert table.picked_entries() == [shown(table)[i] for i in (1, 3, 4)]
    assert table.row_shaded(1) and not table.row_shaded(2)


def test_i_know_these_marks_every_word_picked_known(
    words: WordsPage, tools: LearningTools
) -> None:
    table = words.words
    rows = shown(table)
    click(table, 0, Qt.KeyboardModifier.NoModifier)
    words.close_word()
    settle()
    click(table, 2, Qt.KeyboardModifier.ShiftModifier)
    changes: list[object] = []
    tools.vocabulary.subscribe(changes.append)
    words.words_bar.buttons["known"].click()
    settle()
    status = tools.vocabulary.status_of_entry
    assert [status(e).status for e in rows[:3]] == [WordStatus.KNOWN] * 3
    assert status(rows[3]).status is WordStatus.NEW
    assert table.picked_entries() == [] and words.words_bar.isHidden()
    # each sent as the learner's own, the views told once
    from polyglotic_desktop.core.shared import WordStatusChanged

    assert sum(isinstance(c, WordStatusChanged) for c in changes) == 3
    assert changes.count(VocabularyChanged(Changed.STATUSES)) == 1


def test_the_keyboard_picks_too(words: WordsPage) -> None:
    words.show_filter.buttons[1].click()  # Unknown
    settle()
    table = words.words
    rows = shown(table)
    assert len(rows) >= 3
    table.setFocus()
    table.setCurrentIndex(table.words.index(0, 0))
    QTest.keyClick(table, Qt.Key.Key_Down, Qt.KeyboardModifier.ShiftModifier)
    QTest.keyClick(table, Qt.Key.Key_Down, Qt.KeyboardModifier.ShiftModifier)
    assert table.picked_entries() == rows[:3]
    QTest.keyClick(table, Qt.Key.Key_Space, Qt.KeyboardModifier.ControlModifier)
    assert table.picked_entries() == rows[:2]  # Ctrl+Space let the third go
    QTest.keyClick(table, Qt.Key.Key_A, Qt.KeyboardModifier.ControlModifier)
    assert table.picked_entries() == rows
    QTest.keyClick(table, Qt.Key.Key_Escape)
    assert table.picked_entries() == []


def test_keyboard_lookup_shows_and_reads_the_sense_classes(qapp: QApplication) -> None:
    file = chinese_sample()
    for record in file.records("研究"):
        file.by_id[record.entry_id] = replace(
            record,
            meanings=("(noun) (academia) a detailed investigation", "to investigate"),
            sense_classes=((WordClass.NOUN, WordClass.VERB), (WordClass.VERB,)),
            sense_prefixes=(7, 0),
        )
    tools = tools_for(ChineseDictionary(file), "hsk-2025")
    tools.vocabulary.set_level(Level("hsk-2025", 0))
    for n in range(3):
        tools.vocabulary.caption_finished(
            f"c{n}", tools.words_in("。".join(WORDS)), False
        )
    card = LookupCard(tools)
    page = WordsPage(tools)
    page.resize(900, 900)
    page.show()
    settle()

    page.select_tab(1)
    page.show_filter.buttons[3].click()  # All
    settle()
    table = page.words
    target = shown(table).index(entry(tools, "研究"))
    assert len(shown(table)) > 1
    before = target - 1 if target else 1
    table.setCurrentIndex(
        table.words.index(before, table.words.columns.index(Column.WORD))
    )
    table.setFocus()
    QTest.keyClick(table, Qt.Key.Key_Down if target else Qt.Key.Key_Up)
    QTest.keyClick(table, Qt.Key.Key_Return)
    from polyglotic_desktop.ui_next.views.lookup import WordAt
    from polyglotic_desktop.ui_next.views.placement import Rect

    assert page.word_detail.isVisible() and page.word_detail.headword.text() == "研究"
    card.pin(
        WordAt(
            "研究",
            LookupContext("研究"),
            (0, 2),
            Rect(20, 20, 40, 20),
            Rect(10, 20, 200, 20),
            Rect(0, 0, 900, 900),
            (1, 0, 0, 2),
            "zh",
        )
    )
    assert card.isVisible()
    assert card.accessibleName() == "研究"
    sense = "Noun / Verb · (academia) a detailed investigation"
    assert sense in card.accessibleDescription()
    assert "Verb · to investigate" in card.accessibleDescription()
    narrow = card._lay_out(card.model.card(), px(HOVER_WIDTHS[0]))
    block = next(block for block in narrow.blocks if sense in block.layout.text())
    assert block.layout.lineCount() > 1

    translators = install(qapp, "ja")
    try:
        card._render()
        assert (
            "名詞 / 動詞 · (academia) a detailed investigation"
            in card.accessibleDescription()
        )
        assert "名詞 / 動詞" in " ".join(item.text for item in card._painted.texts)
    finally:
        for translator in translators:
            qapp.removeTranslator(translator)
        install(qapp, "en")


@pytest.mark.row(37)
def test_words_you_keep_hearing_go_into_the_deck_together(
    words: WordsPage, tools: LearningTools
) -> None:
    """2909: Unknown sorted by Most heard replaces Repeated; bulk Save replaces Add to deck."""
    words.select_tab(1)
    words.show_filter.buttons[1].click()  # Unknown
    words.sort_filter.setCurrentIndex(words.sort_filter.findData(WordSort.MOST_HEARD))
    settle()
    table = words.words
    assert words.tabs.currentIndex() == 1 and table.isVisible()
    rows = shown(table)
    assert len(rows) >= 2
    click(table, 0, Qt.KeyboardModifier.NoModifier)
    words.close_word()
    settle()
    click(table, 1, Qt.KeyboardModifier.ControlModifier)
    assert table.picked_entries() == rows[:2]
    words.words_bar.buttons["save"].click()
    assert all(tools.vocabulary.saved_word(e) is not None for e in rows[:2])
    assert all(tools.vocabulary.deck_word(e) is None for e in rows[:2])
    assert words.tabs.currentIndex() == 1
    settle()


def test_saved_words_move_and_go_together_after_asking(
    words: WordsPage, tools: LearningTools
) -> None:
    vocabulary = tools.vocabulary
    saved = [entry(tools, w) for w in WORDS[:3]]
    for word, entry_id in zip(WORDS, saved, strict=False):
        vocabulary.save(
            entry_id, word, word, "", "", LookupContext(word),
        )  # fmt: skip
    vocabulary.edit_saved_word_note(saved[0], "my note")
    words.select_tab(1)
    words.show_filter.buttons[0].click()  # Saved
    words.window().activateWindow()
    settle()
    table = words.words
    assert table.isVisible()
    assert sorted(shown(table)) == sorted(saved)
    before = vocabulary.saved_words
    changes: list[object] = []
    vocabulary.subscribe(changes.append)
    table.selectAll()
    assert "remove" in words.words_bar.buttons
    assert vocabulary.saved_words == before
    asked: list[int] = []

    def cancel(n: int) -> bool:
        asked.append(n)
        return False

    words.ask_remove = cancel
    table.selectAll()
    words.words_bar.buttons["remove"].click()
    assert asked == [3] and len(vocabulary.saved_words) == 3
    words.ask_remove = lambda n: True
    words.words_bar.buttons["remove"].click()
    settle()
    assert vocabulary.saved_words == []
    table.setFocus()
    QTest.keyClick(table, Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier)
    settle()
    assert vocabulary.saved_words == before
    assert set(shown(table)) == {word.entry_id for word in before}


def test_one_row_clicked_is_not_shaded(words: WordsPage) -> None:
    table = words.words
    click(table, 0, Qt.KeyboardModifier.NoModifier)
    words.close_word()
    assert not table.row_shaded(0)


def test_words_picked_stay_picked_as_the_list_is_shown_again(
    words: WordsPage, tools: LearningTools
) -> None:
    """Captions coming in show the list again every few seconds: what the
    learner picked mustn't go with it."""
    table = words.words
    rows = shown(table)
    click(table, 1, Qt.KeyboardModifier.NoModifier)
    words.close_word()
    settle()
    click(table, 3, Qt.KeyboardModifier.ShiftModifier)
    tools.vocabulary.caption_finished("again", tools.words_in("电脑北京"), False)
    words.refresh()
    settle()
    assert sorted(table.picked_entries()) == sorted(rows[1:4])  # wherever they are
    assert not words.words_bar.isHidden()
