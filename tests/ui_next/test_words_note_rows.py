"""Closed rows mark notes with a pill. The detail view shows the whole note and the
row's More menu opens the note editor."""

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

import pytest
from PySide6.QtCore import QModelIndex, QRect, Qt, QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialog, QPlainTextEdit
from tests.learning.fakes import Clock
from tests.lexicon.sample import chinese_sample
from tests.sqlite_files import MemoryDatabase
from tests.ui_next.test_words import open_tab, settle

from polyglotic_desktop.adapters.sqlite_learning import SqliteLearningStore
from polyglotic_desktop.core.learning.lookups import LookupContext
from polyglotic_desktop.core.learning.vocabulary import Vocabulary
from polyglotic_desktop.core.lexicon.chinese import ChineseDictionary
from polyglotic_desktop.core.shared import EntryFacts, EntryId
from polyglotic_desktop.ui.learning import LearningTools
from polyglotic_desktop.ui_next.kit.line_actions import edited_mark
from polyglotic_desktop.ui_next.word_table import Column, WordTable
from polyglotic_desktop.ui_next.words_page import WordsPage

NOTE = "Use this for things that hold water."
SAVED_TAB = 1


@dataclass
class Words:
    """A real Words page over a real SQLite store, with one saved word."""

    page: WordsPage
    learner: LearningTools
    vocabulary: Vocabulary
    dictionary: ChineseDictionary
    entry_id: EntryId
    path: Path | str

    def table(self) -> WordTable:
        open_tab(self.page, SAVED_TAB)
        self.page.select_tab(SAVED_TAB)
        return self.page.words

    def meaning_cell(self, table: WordTable) -> QModelIndex:
        row = [item.entry_id for item in table.words.items].index(self.entry_id)
        return table.words.index(row, table.words.columns.index(Column.MEANING))

    def said(self, table: WordTable) -> str:
        text = self.meaning_cell(table).data(Qt.ItemDataRole.AccessibleTextRole)
        assert isinstance(text, str)
        return text

    def meaning(self) -> str:
        """The dictionary's own meaning for the word."""
        text = self.learner.describe(self.entry_id)
        assert text is not None
        return text.meaning

    def kept_note(self) -> str:
        """The note as a store reopened from disk holds it."""
        reopened = SqliteLearningStore(self.path)
        try:
            again = Vocabulary(reopened, self.facts, "hsk-2025", Clock())
            word = again.saved_word(self.entry_id)
            assert word is not None
            return word.note
        finally:
            reopened.close()

    def facts(self, entry_id: EntryId, scheme: str) -> EntryFacts | None:
        found = self.dictionary.entry(entry_id)
        return found.facts(scheme) if found else None


@contextmanager
def words_with_a_saved_word(
    path: Path | str = ":memory:", note: str = ""
) -> Iterator[Words]:
    dictionary = ChineseDictionary(chinese_sample())
    dictionary.prepare()
    store = SqliteLearningStore(path)
    shown = Words(None, None, None, dictionary, EntryId(""), path)  # type: ignore[arg-type]
    vocabulary = Vocabulary(store, shown.facts, "hsk-2025", Clock())
    learner = LearningTools(vocabulary, dictionary)
    word = learner.lookup("电脑")[0]
    vocabulary.save(
        word.entry_id,
        word.headword,
        word.traditional,
        word.reading,
        "computer",
        LookupContext("我的电脑", "My computer"),
    )
    if note:
        vocabulary.edit_saved_word_note(word.entry_id, note)
    page = WordsPage(learner)
    learner.changed.connect(page.learning_changed)
    page.resize(900, 700)
    page.show()
    page.select_tab(0)
    settle()
    shown.page, shown.learner, shown.vocabulary = page, learner, vocabulary
    shown.entry_id = word.entry_id
    try:
        yield shown
    finally:
        page.close()
        page.deleteLater()
        settle()
        store.close()


def edit_at_the_row(
    words: Words, change: Callable[[QDialog, QPlainTextEdit], None]
) -> tuple[QRect, QRect]:
    """Open the note editor at the saved word's row and drive the modal
    editor once it shows: (the cell on screen, the editor's frame)."""
    table = words.table()
    index = words.meaning_cell(table).siblingAtColumn(
        table.words.columns.index(Column.MORE)
    )
    cell = table.visualRect(index)
    on_screen = QRect(table.viewport().mapToGlobal(cell.topLeft()), cell.size())
    errors: list[BaseException] = []
    frames: list[QRect] = []

    def when_shown() -> None:
        dialog = QApplication.activeModalWidget()
        if not isinstance(dialog, QDialog):
            errors.append(AssertionError("the note editor did not become modal"))
            return
        try:
            frames.append(dialog.frameGeometry())
            field = dialog.findChild(QPlainTextEdit, "words.note_editor.text")
            assert field is not None
            # As a learner meets it: the editor active, the note focused.
            dialog.activateWindow()
            field.setFocus()
            QApplication.processEvents()
            change(dialog, field)
        except BaseException as error:  # noqa: BLE001 - Qt swallows callback errors
            errors.append(error)
        finally:
            if dialog.isVisible():
                errors.append(AssertionError("the note editor stayed open"))
                dialog.reject()

    table.act(index)
    menu = words.page.menu
    assert menu is not None and menu.isVisible()
    edit = next(action for action in menu.actions() if action.text() == "Edit note")
    menu.close()
    QTimer.singleShot(0, when_shown)
    edit.trigger()
    settle()
    if errors:
        raise errors[0]
    assert frames, "the note editor never opened"
    return on_screen, frames[0]


@pytest.mark.row(103)
def test_row103_a_saved_word_without_a_note_invites_one_above_its_meaning(
    qapp: QApplication,
) -> None:
    with words_with_a_saved_word() as words:
        assert words.said(words.table()) == words.meaning()
        words.page.open_word(words.entry_id)
        settle()
        assert words.page.word_detail.note_label.text() == "Add your note"
        assert words.page.word_detail.meaning.text() == words.meaning()


@pytest.mark.row(105)
def test_row105_a_saved_note_shows_edited_above_the_unchanged_meaning(
    qapp: QApplication,
) -> None:
    from PySide6.QtGui import QFontMetrics

    from polyglotic_desktop.ui_next.kit import style
    from polyglotic_desktop.ui_next.language_tags import details_row_height, pill_font
    from polyglotic_desktop.ui_next.word_table import (
        ROW,
        _font,
        note_mark,
    )

    multiline_note = (
        f"{NOTE}\nSecond line of the note.\nThird line of the note.\nFourth line."
    )
    with words_with_a_saved_word() as words:
        words.vocabulary.edit_saved_word_note(words.entry_id, multiline_note)
        settle()
        table = words.table()
        # Closed row: keeps unchanged meaning + quiet "note" mark without 3-line clipping.
        said = words.said(table).split("\n")
        assert said == [words.meaning(), note_mark()]
        assert words.meaning() != multiline_note
        item = table.words.items[0]
        base = table.font()
        meaning_h = QFontMetrics(_font(base, 13)).height()
        details_h = details_row_height(
            item.details,
            item.language_tag,
            _font(base, 12),
            pill_font(base),
            note_pill=note_mark(),
        )
        assert meaning_h + details_h <= style.px(ROW)

        # Opened word detail: shows user note + Edited above unchanged dictionary meaning
        # and expands past 46 px without clipping.
        words.page.open_word(words.entry_id)
        settle()
        detail = words.page.word_detail
        assert detail.isVisible()
        assert detail.note_row.isVisible()
        assert detail.note_label.text() == f"{multiline_note}  {edited_mark()}"
        assert detail.meaning.text() == words.meaning()
        assert detail.note_row.y() < detail.meaning.y()
        needed_h = detail.note_label.heightForWidth(detail.note_label.width())
        assert detail.note_label.height() >= needed_h
        assert detail.note_label.height() > style.px(ROW)


@pytest.mark.row(105)
def test_row105_closed_row_note_pill_reserves_width_with_language_tag(
    qapp: QApplication,
) -> None:
    from PySide6.QtGui import QFontMetrics
    from tests.lexicon.sample import english_sample
    from tests.ui.fakes import tools_for

    from polyglotic_desktop.core.lexicon.english import EnglishDictionary
    from polyglotic_desktop.core.shared import Level
    from polyglotic_desktop.ui_next.kit import style
    from polyglotic_desktop.ui_next.language_tags import (
        TAG_GAP,
        TAG_PAD_X,
        details_with_pills_layout,
        pill_font,
    )
    from polyglotic_desktop.ui_next.word_table import PAD, _font, note_mark

    zh = tools_for(ChineseDictionary(chinese_sample()), "hsk-2025")
    zh.vocabulary.set_level(Level("hsk-2025", 0))
    en = tools_for(EnglishDictionary(english_sample()), "en-frequency")
    en.vocabulary.set_level(Level("en-frequency", 0))
    computer = zh.lookup("电脑")[0]
    run = en.lookup("run")[0]
    zh.vocabulary.save(
        computer.entry_id, "电脑", "電腦", "diàn nǎo", "computer", LookupContext("")
    )
    zh.vocabulary.edit_saved_word_note(computer.entry_id, NOTE)
    en.vocabulary.save(run.entry_id, "run", "", "", "to run", LookupContext(""))
    for i in range(6):
        zh.vocabulary.caption_finished(f"c{i}", zh.words_in("电脑"), False)

    page = WordsPage([zh, en])
    page.resize(820, 640)
    page.show()
    try:
        open_tab(page, SAVED_TAB)
        table = page.words
        item = next(i for i in table.words.items if i.entry_id == computer.entry_id)
        assert item.language_tag == "Mandarin"
        assert item.note == NOTE
        meaning_col = table.words.columns.index(Column.MEANING)
        room = max(0, table.columnWidth(meaning_col) - 2 * PAD)
        details_metrics = QFontMetrics(_font(table.font(), 12))
        tag_metrics = QFontMetrics(pill_font(table.font()))
        elided, details_room, placed = details_with_pills_layout(
            item.details,
            (item.language_tag, note_mark()),
            room,
            details_metrics,
            tag_metrics,
            pad_x=style.px(TAG_PAD_X),
            gap=style.px(TAG_GAP),
        )
        assert len(placed) == 2
        (lang_x, lang_w), (note_x, note_w) = placed
        assert lang_w == tag_metrics.horizontalAdvance("Mandarin") + 2 * style.px(
            TAG_PAD_X
        )
        assert note_w == tag_metrics.horizontalAdvance(note_mark()) + 2 * style.px(
            TAG_PAD_X
        )
        assert note_x >= lang_x + lang_w + style.px(TAG_GAP)
        assert note_x + note_w <= room
        if elided:
            assert details_metrics.horizontalAdvance(elided) <= details_room
        assert not table.grab().isNull()
    finally:
        page.close()
        page.deleteLater()
        settle()


@pytest.mark.row(105)
def test_row105_pinned_lookup_card_shows_saved_note_above_senses(
    qapp: QApplication,
) -> None:
    from polyglotic_desktop.ui_next.lookup_card import LookupCard
    from polyglotic_desktop.ui_next.views.lookup import WordAt
    from polyglotic_desktop.ui_next.views.placement import Rect

    with words_with_a_saved_word(note=NOTE) as words:
        card = LookupCard(words.learner)
        try:
            target = WordAt(
                "电脑",
                LookupContext("我的电脑", "My computer"),
                (2, 4),
                Rect(200, 200, 40, 20),
                Rect(100, 200, 400, 24),
                Rect(0, 0, 1280, 720),
                (1, 0, 2, 4),
                language="zh",
            )
            card.pin(target)
            settle()
            texts = [
                (block.layout.text(), block.at.y())
                for block in card.card_layout.painted.blocks
            ]
            expected_note = f"{NOTE}  {edited_mark()}"
            note_block = next((y for text, y in texts if text == expected_note), None)
            sense_block = next((y for text, y in texts if "computer" in text), None)
            assert note_block is not None, texts
            assert sense_block is not None, texts
            assert note_block < sense_block
        finally:
            card.close()
            card.deleteLater()
            settle()


def test_your_words_rows_carry_no_note_line(qapp: QApplication) -> None:
    """Unsaved words carry no note line in the unified Words table."""
    with words_with_a_saved_word() as words:
        other = words.learner.lookup("足球")[0].entry_id
        words.vocabulary.set_status(
            other, words.vocabulary.status_of_entry(other).status
        )
        words.page.select_tab(SAVED_TAB)
        words.page.show_filter.buttons[-1].click()
        settle()
        table = words.page.words
        row = [item.entry_id for item in table.words.items].index(other)
        meaning_idx = table.words.index(row, table.words.columns.index(Column.MEANING))
        text = meaning_idx.data(Qt.ItemDataRole.AccessibleTextRole)
        other_meaning = words.learner.describe(other)
        assert other_meaning is not None and text == other_meaning.meaning


@pytest.mark.row(104)
def test_row104_the_note_editor_opens_at_the_row_and_ctrl_enter_saves(
    qapp: QApplication, memory_database: MemoryDatabase
) -> None:
    def write_and_save(_dialog: QDialog, field: QPlainTextEdit) -> None:
        QTest.keyClicks(field, NOTE)
        QTest.keyClick(field, Qt.Key.Key_Return, Qt.KeyboardModifier.ControlModifier)

    with words_with_a_saved_word(memory_database.uri) as words:
        cell, frame = edit_at_the_row(words, write_and_save)
        # The editor opens to the right of More or moves left to fit the screen.
        assert abs(cell.top() - frame.top()) <= 8, (cell, frame)
        assert frame.left() <= cell.right() + 8 and frame.right() >= cell.left() - 8
        assert words.kept_note() == NOTE


@pytest.mark.row(104)
def test_row104_escape_leaves_the_note_as_it_was(
    qapp: QApplication, memory_database: MemoryDatabase
) -> None:
    def write_and_escape(_dialog: QDialog, field: QPlainTextEdit) -> None:
        QTest.keyClicks(field, " and nothing else")
        QTest.keyClick(field, Qt.Key.Key_Escape)

    with words_with_a_saved_word(memory_database.uri, NOTE) as words:
        edit_at_the_row(words, write_and_escape)
        assert words.kept_note() == NOTE
