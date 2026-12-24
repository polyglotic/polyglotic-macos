"""Word detail, row actions, notes, and removal controller for WordsPage."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import TYPE_CHECKING, cast

from PySide6.QtCore import QPoint, QRect, QTimer
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QApplication, QDialog, QMenu, QMessageBox

from polyglotic_desktop.ui_next.kit.list_keys import (
    remove_saved_words_with_undo,
    show_owner_tab,
)
from polyglotic_desktop.ui_next.views.words import UnifiedWord, WordsLearner
from polyglotic_desktop.ui_next.word_table import Column, Item
from polyglotic_desktop.ui_next.words_parts.helpers import (
    OUTER_DETAIL,
    OUTER_WORD,
    REMOVE,
    SAVE,
    TAB_WORDS,
    heard_line,
    word_note_editor,
)

if TYPE_CHECKING:
    from polyglotic_desktop.core.shared import EntryId
    from polyglotic_desktop.ui_next.words_page import WordsPage


def _tr(text: str) -> str:
    return QApplication.translate("Words", text)


def _trn(text: str, n: int) -> str:
    return QApplication.translate("Words", text, None, n)


class WordsDetailController:
    """Owns word-detail navigation state, history finder, and row mutation actions."""

    def __init__(self, page: WordsPage) -> None:
        self._page = page
        self.word: UnifiedWord | None = None
        self.return_tab = TAB_WORDS
        self.return_scroll = 0
        self.history_finder: Callable[[str], None] | None = None

    def edit_row_note(self, item: Item) -> None:
        if (learner := self._page._learner_for(item.language)) is not None:
            self.edit_note(learner, item.entry_id)

    def word_acted(self, column: str, entry: str, cell: QRect) -> None:
        page = self._page
        entry_id = cast("EntryId", entry)
        item = page.words.item(entry_id)
        lang = item.language if item is not None else page.learners[0].language
        learner = page._learner_for(lang)
        if learner is None:
            return
        vocab = learner.vocabulary
        if column in (Column.WORD, Column.MEANING):
            self.open_word(entry_id, lang)
        elif column == Column.SAVE:
            if vocab.saved_word(entry_id) is not None:
                self.remove_saved_words(learner, [entry_id], keep_focus=False)
            else:
                page._save_entry(learner, entry_id)
        elif column == Column.KNOWN:
            page._set_status(vocab, entry_id, "KNOWN", toggle=True)
        elif column == Column.MORE:
            self.open_word_menu(learner, entry_id, cell)

    def open_word_menu(
        self, learner: WordsLearner, entry_id: EntryId, cell: QRect
    ) -> None:
        page = self._page
        vocab = learner.vocabulary
        saved = vocab.saved_word(entry_id) is not None
        status = vocab.status_of_entry(entry_id).status
        text = page.rows.text_for(learner.language, entry_id)
        menu = QMenu(page)
        menu.setObjectName("words.word_actions")
        if saved:
            menu.addAction(
                _tr("Edit note"),
                lambda: self.edit_note(learner, entry_id, cell),
            )
        if page._speech is not None and text is not None:
            menu.addAction(
                QApplication.translate("LineActions", "Listen"),
                lambda: self.speak_word(text.headword, learner.language),
            )
        find_action = menu.addAction(
            _tr("Find in History"),
            lambda: self.find_in_history(text.headword if text else ""),
        )
        find_action.setObjectName("words.action.find_in_history")
        find_action.setEnabled(self.history_finder is not None and text is not None)
        label, target = (
            (_tr("Mark unknown"), "NEW")
            if status.name == "IGNORED"
            else (_tr("Ignore"), "IGNORED")
        )
        menu.addAction(
            label, lambda: page._set_status(vocab, entry_id, target, admit=False)
        )
        if saved:
            menu.addSeparator()
            menu.addAction(
                _tr("Remove"),
                lambda: self.remove_saved_words(learner, [entry_id], keep_focus=False),
            )
        page.menu = menu
        menu.popup(cell.bottomLeft())

    def speak_word(self, word: str, language: str) -> None:
        page = self._page
        if page._speech is None:
            return
        if page._sentences is not None and page._sentences.reading is not None:
            page._sentences.reading.stop()
        page._speech.toggle(word, language)

    def find_in_history(self, query: str) -> None:
        if self.history_finder is not None and query.strip():
            self.history_finder(query.strip())

    def open_word(self, entry_id: EntryId, language: str | None = None) -> None:
        """Open a word in its dedicated detail view under Words."""
        page = self._page
        lang = language or next(
            (
                l.language
                for l in page.learners
                if l.vocabulary.saved_word(entry_id) or l.describe(entry_id)
            ),
            page.learners[0].language,
        )
        if page._outer.currentIndex() == OUTER_DETAIL:
            self.return_tab, self.return_scroll = (
                page.tabs.currentIndex(),
                page.verticalScrollBar().value(),
            )
        self.word = UnifiedWord(lang, entry_id)
        self.refresh_detail()
        page._outer.setCurrentIndex(OUTER_WORD)
        page._styled(page.word_detail)
        page.verticalScrollBar().setValue(0)

    def close_word(self) -> None:
        """Return from the opened word to the list at the same scroll place."""
        page = self._page
        self.word = None
        page._outer.setCurrentIndex(OUTER_DETAIL)
        if page.tabs.currentIndex() != self.return_tab:
            page.tabs.setCurrentIndex(self.return_tab)
        else:
            page._tab_changed(page.tabs.currentIndex())
        scroll = self.return_scroll
        QTimer.singleShot(
            0,
            page,
            lambda: (
                page.verticalScrollBar().setValue(scroll) if page._is_valid() else None
            ),
        )

    def refresh_detail(self) -> None:
        target = self.word
        if target is None:
            return
        page = self._page
        learner = page._learner_for(target.language)
        if learner is None:
            self.close_word()
            return
        vocab = learner.vocabulary
        row = vocab.vocabulary_row(target.entry_id)
        text = page.rows.text_for(target.language, target.entry_id)
        sentences = (
            [m.sentence for m in vocab.find_sentences("", target.entry_id)]
            if row.saved is not None
            else []
        )
        page.word_detail.populate(
            entry_id=target.entry_id,
            text=text,
            language=target.language,
            show_language_tag=len(page.learners) >= 2,
            saved=row.saved,
            status=row.status.status,
            heard_text=heard_line(row.exposures),
            history=page._history_lines,
            saved_sentences=sentences,
            examples=learner.examples(target.entry_id),
            speech=page._speech,
            opener=page._transcript_opener,
            has_history_finder=self.history_finder is not None and text is not None,
            line_speaker=page._clips[1] if page._clips is not None else None,
        )

    def _detail_learner(self) -> tuple[UnifiedWord, WordsLearner] | None:
        if (target := self.word) is None or (
            learner := self._page._learner_for(target.language)
        ) is None:
            return None
        return target, learner

    def toggle_save(self) -> None:
        if (found := self._detail_learner()) is None:
            return
        target, learner = found
        vocab = learner.vocabulary
        if vocab.saved_word(target.entry_id) is not None:
            vocab.run_admitted(lambda: vocab.unsave(target.entry_id))
        else:
            self._page._save_entry(learner, target.entry_id)
        self.refresh_detail()

    def toggle_status(self, target_status: str) -> None:
        if (found := self._detail_learner()) is None:
            return
        self._page._set_status(
            found[1].vocabulary, found[0].entry_id, target_status, toggle=True
        )
        self.refresh_detail()

    def detail_edit_note(self) -> None:
        if (found := self._detail_learner()) is None:
            return
        self.edit_note(found[1], found[0].entry_id)
        self.refresh_detail()

    def detail_listen(self) -> None:
        if (t := self.word) and (
            text := self._page.rows.text_for(t.language, t.entry_id)
        ):
            self.speak_word(text.headword, t.language)

    def detail_find_in_history(self) -> None:
        if (t := self.word) and (
            text := self._page.rows.text_for(t.language, t.entry_id)
        ):
            self.find_in_history(text.headword)

    def edit_note(
        self, learner: WordsLearner, entry_id: EntryId, cell: QRect | None = None
    ) -> None:
        word = learner.vocabulary.saved_word(entry_id)
        if word is None:
            return
        dialog, editor = word_note_editor(self._page, word.note)
        if cell is not None and cell.isValid():
            dialog.adjustSize()
            at = QPoint(cell.right() + 1, cell.top())
            screen = QGuiApplication.screenAt(at) or dialog.screen()
            area = screen.availableGeometry()
            size = dialog.frameGeometry().size()
            dialog.move(
                max(area.left(), min(at.x(), area.right() + 1 - size.width())),
                max(area.top(), min(at.y(), area.bottom() + 1 - size.height())),
            )
        if dialog.exec() == QDialog.DialogCode.Accepted:
            learner.vocabulary.edit_saved_word_note(entry_id, editor.toPlainText())

    def for_picked(self, key: str) -> None:
        picked = self.picked_by_learner()
        if key == SAVE:
            for learner, entries in picked.items():
                for eid in entries:
                    if learner.vocabulary.saved_word(eid) is None:
                        self._page._save_entry(learner, eid)
        elif key == REMOVE:
            saved_by_learner = {
                learner: [
                    e for e in entries if learner.vocabulary.saved_word(e) is not None
                ]
                for learner, entries in picked.items()
            }
            total = sum(len(v) for v in saved_by_learner.values())
            if not total or not self._page.ask_remove(total):
                return
            for learner, entries in saved_by_learner.items():
                if entries:
                    self.remove_saved_words(learner, entries, keep_focus=False)
        else:
            for learner, entries in picked.items():
                self._page._set_picked_status(learner, entries, key)
        self._page.words.let_go()

    def picked_by_learner(self) -> dict[WordsLearner, list[EntryId]]:
        page = self._page
        rows = sorted(i.row() for i in page.words.selectionModel().selectedRows())
        by_learner: dict[WordsLearner, list[EntryId]] = {}
        for r in rows:
            if r >= len(page.words.words.items):
                continue
            item = page.words.words.items[r]
            learner = page._learner_for(item.language) or page.learners[0]
            by_learner.setdefault(learner, []).append(item.entry_id)
        return by_learner

    def remove_picked_saved(self, entries: Sequence[EntryId]) -> None:
        by_learner = self.picked_by_learner()
        if not by_learner and entries:
            by_learner = {self._page.learners[0]: list(entries)}
        for learner, ids in by_learner.items():
            saved = [e for e in ids if learner.vocabulary.saved_word(e) is not None]
            if saved:
                self.remove_saved_words(learner, saved, keep_focus=True)

    def remove_saved_words(
        self,
        learner: WordsLearner,
        entries: Sequence[EntryId],
        *,
        keep_focus: bool = True,
    ) -> None:
        page = self._page
        scroll_before = page.verticalScrollBar().value()

        def set_scroll() -> None:
            if page._is_valid():
                page.verticalScrollBar().setValue(scroll_before)

        def restore_scroll() -> None:
            set_scroll()
            if page._is_valid():
                QTimer.singleShot(0, page, set_scroll)

        remove_saved_words_with_undo(
            page,
            page.words,
            lambda: [item.entry_id for item in page.words.words.items],
            learner.vocabulary,
            entries,
            page.undo_stack,
            lambda n: _trn("%Ln word(s) removed — Undo", n),
            page._table.refresh_words,
            keep_focus=keep_focus,
            before_restore=lambda: show_owner_tab(page, TAB_WORDS),
            after_restore=restore_scroll,
        )

    def ask_remove(self, count: int) -> bool:
        box = QMessageBox(
            QMessageBox.Icon.Question,
            _tr("Remove saved words"),
            _trn(
                "Remove %Ln saved word(s)? The lines they were saved from go with them.",
                count,
            ),
            parent=self._page,
        )
        yes = box.addButton(_tr("Remove"), QMessageBox.ButtonRole.DestructiveRole)
        box.addButton(QMessageBox.StandardButton.Cancel)
        box.setDefaultButton(QMessageBox.StandardButton.Cancel)
        box.exec()
        answer = box.clickedButton() is yes
        box.deleteLater()
        return answer
