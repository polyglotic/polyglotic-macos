"""A saved word's note on its row in Words (1903; crosswalk rows 103-105):
the meaning cell invites a note or shows it with the Edited mark above the
dictionary's meaning, and the note is written at the row, Ctrl+Enter
saving and Esc cancelling. Made-up notes only."""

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
from tests.ui_next.test_words import open_tab, settle

from polyglotic_desktop.adapters.sqlite_learning import SqliteLearningStore
from polyglotic_desktop.core.learning.lookups import LookupContext
from polyglotic_desktop.core.learning.vocabulary import Vocabulary
from polyglotic_desktop.core.lexicon.chinese import ChineseDictionary
from polyglotic_desktop.core.shared import EntryFacts, EntryId
from polyglotic_desktop.ui.learning import LearningTools
from polyglotic_desktop.ui_next.line_actions import edited_mark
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
    path: Path

    def table(self, tab: int = SAVED_TAB) -> WordTable:
        actual_tab = SAVED_TAB if tab == SAVED_TAB else 3
        open_tab(self.page, actual_tab)
        words = self.page.select_tab(actual_tab)
        return words.saved if tab == SAVED_TAB else words.words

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
def words_with_a_saved_word(tmp_path: Path, note: str = "") -> Iterator[Words]:
    dictionary = ChineseDictionary(chinese_sample())
    dictionary.prepare()
    path = tmp_path / "learning.sqlite"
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
        "saved",
        LookupContext("我的电脑", "My computer"),
    )
    if note:
        vocabulary.edit_saved_word_note(word.entry_id, note)
    page = WordsPage(learner, None)
    learner.changed.connect(page.learning_changed)
    page.resize(900, 700)
    page.show()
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
    """Double-click the saved word's meaning cell as a learner does (in
    Saved words a single click picks the row, 1424) and drive the modal
    editor once it shows: (the cell on screen, the editor's frame)."""
    table = words.table()
    index = words.meaning_cell(table)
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

    QTimer.singleShot(0, when_shown)
    QTest.mouseDClick(table.viewport(), Qt.MouseButton.LeftButton, pos=cell.center())
    settle()
    if errors:
        raise errors[0]
    assert frames, "the note editor never opened"
    return on_screen, frames[0]


@pytest.mark.row(103)
def test_row103_a_saved_word_without_a_note_invites_one_above_its_meaning(
    qapp: QApplication, tmp_path: Path
) -> None:
    with words_with_a_saved_word(tmp_path) as words:
        said = words.said(words.table())
        assert said.startswith("Add your note")
        assert said.endswith(words.meaning())


@pytest.mark.row(105)
def test_row105_a_saved_note_shows_edited_above_the_unchanged_meaning(
    qapp: QApplication, tmp_path: Path
) -> None:
    with words_with_a_saved_word(tmp_path) as words:
        words.vocabulary.edit_saved_word_note(words.entry_id, NOTE)
        settle()
        said = words.said(words.table()).split("\n")
        assert said == [f"{NOTE} {edited_mark()}", words.meaning()]
        assert words.meaning() != NOTE


def test_your_words_rows_carry_no_note_line(qapp: QApplication, tmp_path: Path) -> None:
    with words_with_a_saved_word(tmp_path, NOTE) as words:
        your_words = words.table(0)
        assert words.said(your_words) == words.meaning()


@pytest.mark.row(104)
def test_row104_the_note_editor_opens_at_the_row_and_ctrl_enter_saves(
    qapp: QApplication, tmp_path: Path
) -> None:
    def write_and_save(_dialog: QDialog, field: QPlainTextEdit) -> None:
        QTest.keyClicks(field, NOTE)
        QTest.keyClick(field, Qt.Key.Key_Return, Qt.KeyboardModifier.ControlModifier)

    with words_with_a_saved_word(tmp_path) as words:
        cell, frame = edit_at_the_row(words, write_and_save)
        assert cell.adjusted(-8, -8, 8, 8).contains(frame.topLeft()), (cell, frame)
        assert words.kept_note() == NOTE


@pytest.mark.row(104)
def test_row104_escape_leaves_the_note_as_it_was(
    qapp: QApplication, tmp_path: Path
) -> None:
    def write_and_escape(_dialog: QDialog, field: QPlainTextEdit) -> None:
        QTest.keyClicks(field, " and nothing else")
        QTest.keyClick(field, Qt.Key.Key_Escape)

    with words_with_a_saved_word(tmp_path, NOTE) as words:
        edit_at_the_row(words, write_and_escape)
        assert words.kept_note() == NOTE
