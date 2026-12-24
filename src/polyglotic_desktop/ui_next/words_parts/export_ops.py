"""Anki export controller for WordsPage."""

from __future__ import annotations

import contextlib
import threading
from collections.abc import Callable, Sequence
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING

from PySide6.QtCore import QDir
from PySide6.QtGui import QAction
from PySide6.QtWidgets import QApplication, QFileDialog, QMenu

from polyglotic_desktop.ui_next.save_folder import SaveFolder
from polyglotic_desktop.ui_next.views.words import WordsLearner
from polyglotic_desktop.ui_next.words_parts import helpers
from polyglotic_desktop.ui_next.words_parts.helpers import (
    Write,
    _Exported,
    export_said,
    export_scope_text,
    language_said,
    log,
)

if TYPE_CHECKING:
    from polyglotic_desktop.core.learning.vocabulary import AnkiFormat
    from polyglotic_desktop.core.shared import EntryId
    from polyglotic_desktop.ports.anki_deck import DeckSentence
    from polyglotic_desktop.ui_next.words_page import WordsPage


def _tr(text: str) -> str:
    return QApplication.translate("Words", text)


class WordsExportController:
    """Owns export folder, format flags, clip attachment, and background write state."""

    def __init__(self, page: WordsPage, save_folder: SaveFolder | None = None) -> None:
        self._page = page
        self.folder = save_folder or SaveFolder()
        self.only_new = False
        self.sentence_clips: (
            Callable[[Sequence[DeckSentence]], tuple[DeckSentence, ...]] | None
        ) = None

    def export_learner(self) -> WordsLearner:
        active = self._page._active_learners()
        return active[0] if active else self._page.learners[0]

    def learner_export_scope(self, learner: WordsLearner) -> str:
        c = self._page._export_scope_counts
        return export_scope_text(
            language_said(learner.language),
            c(learner, self.only_new, "DECK"),
            c(learner, self.only_new, "CSV"),
        )

    def combined_export_scope(self, learners: Sequence[WordsLearner]) -> str:
        c = self._page._export_scope_counts
        deck = [c(l, self.only_new, "DECK") for l in learners]
        csv = [c(l, self.only_new, "CSV") for l in learners]
        return export_scope_text(
            _tr("All languages"),
            (sum(w for w, _ in deck), sum(s for _, s in deck)),
            (sum(w for w, _ in csv), sum(s for _, s in csv)),
        )

    def add_export_actions(
        self, menu: QMenu, learner: WordsLearner, *, suffix: str = ""
    ) -> QAction:
        scope = menu.addAction(self.learner_export_scope(learner))
        scope.setObjectName(f"words.export_scope{suffix}")
        scope.setEnabled(False)
        menu.addSeparator()
        deck = menu.addAction(
            _tr("Anki deck (.apkg)"),
            partial(self.save_export, "DECK", learner),
        )
        deck.setObjectName(f"words.export_deck{suffix}")
        deck.setEnabled(
            learner.deck_writer is not None and self._page.exporting is None
        )
        csv = menu.addAction(
            _tr("CSV"),
            partial(self.save_export, "CSV", learner),
        )
        csv.setObjectName(f"words.export_csv{suffix}")
        csv.setEnabled(self._page.exporting is None)
        return scope

    def _set_scope_text(self, action: QAction, learner: WordsLearner) -> None:
        action.setText(self.learner_export_scope(learner))

    def open_menu(self) -> None:
        page = self._page
        active = page._active_learners() or [page.learners[0]]
        menu = QMenu(page.export_anki)
        menu.setObjectName("words.export_menu")
        refreshers: list[Callable[[], None]] = []
        if len(active) == 1:
            scope = self.add_export_actions(menu, active[0])
            refreshers.append(
                lambda: scope.setText(self.learner_export_scope(active[0]))
            )
        else:
            top_scope = menu.addAction(self.combined_export_scope(active))
            top_scope.setObjectName("words.export_scope")
            top_scope.setEnabled(False)
            menu.addSeparator()
            refreshers.append(
                lambda: top_scope.setText(self.combined_export_scope(tuple(active)))
            )
            for learner in active:
                sub = menu.addMenu(language_said(learner.language))
                sub.setObjectName(f"words.export_menu.{learner.language}")
                sub_scope = self.add_export_actions(
                    sub, learner, suffix=f".{learner.language}"
                )
                refreshers.append(partial(self._set_scope_text, sub_scope, learner))
        menu.addSeparator()
        only_new = QAction(_tr("Only words not yet exported in this format"), menu)
        only_new.setObjectName("words.export_only_new")
        only_new.setCheckable(True)
        only_new.setChecked(self.only_new)

        def on_only_new(checked: bool) -> None:
            self.only_new = checked
            for refresh_scope in refreshers:
                refresh_scope()

        only_new.toggled.connect(on_only_new)
        menu.addAction(only_new)
        help_act = menu.addAction(_tr("Anki import help"), page._open_anki_help)
        help_act.setObjectName("words.anki_help")
        page.export_menu = menu
        menu.popup(page.export_anki.mapToGlobal(page.export_anki.rect().bottomLeft()))

    def save_export(
        self,
        file: AnkiFormat | str,
        learner: WordsLearner | None = None,
        *,
        file_dialog: type[QFileDialog] = QFileDialog,
    ) -> None:
        target = learner or self.export_learner()
        stem = (
            f"polyglotic-words-{target.language}"
            if len(self._page.learners) >= 2
            else "polyglotic-words"
        )
        write: Write
        is_csv = str(file).upper() == "CSV"
        if is_csv:
            title, file_filter, filename, write = (
                _tr("Export words to Anki"),
                _tr("CSVs (*.csv)"),
                f"{stem}.csv",
                helpers.write_csv,
            )
        else:
            title, file_filter, filename, write = (
                _tr("Export an Anki deck"),
                _tr("Anki deck files (*.apkg)"),
                f"{stem}.apkg",
                partial(helpers.write_deck, attach_clips=self.sentence_clips),
            )
        path, _ = file_dialog.getSaveFileName(
            self._page, title, self.folder.start(filename), file_filter
        )
        if path:
            self.export(write, Path(path), file, target)

    def export(
        self,
        write: Write,
        path: Path,
        file: AnkiFormat | str,
        learner: WordsLearner | None = None,
    ) -> None:
        page = self._page
        if page.exporting is not None:
            return
        target = learner or self.export_learner()
        fmt = page._anki_format(file)
        only_new = self.only_new
        words = target.vocabulary.anki_words(only_new, fmt)
        written = page._written

        def run() -> None:
            ids: tuple[EntryId, ...] | None
            try:
                ids = write(words, target, path)
            except OSError as problem:
                log.warning("Anki export not written: %s", type(problem).__name__)
                ids = None
            with contextlib.suppress(RuntimeError):
                written.emit(_Exported(path, only_new, ids, fmt, words, target))

        page.export_anki.setEnabled(False)
        page.export_result.setText(_tr("Saving {name}…").format(name=path.name))
        page.export_result.show()
        page.exporting = threading.Thread(target=run, name="anki export")
        page.exporting.start()

    def on_written(self, done: _Exported) -> None:
        page = self._page
        page.exporting = None
        if done.entry_ids is not None:
            done.learner.vocabulary.mark_exported(
                done.entry_ids, done.file, snapshot=done.snapshot
            )
            self.folder.saved(done.path)
        words, sentences = page._words_and_sentences(done.entry_ids or ())
        count = None if done.entry_ids is None else words
        where = QDir.toNativeSeparators(str(done.path))
        page.export_result.setText(export_said(count, where, done.only_new, sentences))
        page.export_result.show()
        page.export_anki.setEnabled(True)
        page.export_done.emit()
