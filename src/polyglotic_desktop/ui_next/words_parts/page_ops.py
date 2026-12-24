"""Lifecycle, tab navigation, refresh, and keyboard controller for WordsPage."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from typing import TYPE_CHECKING

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QApplication

from polyglotic_desktop.perf import spans
from polyglotic_desktop.ui_next.kit.list_keys import handle_words_page_key
from polyglotic_desktop.ui_next.saved_sentence_readings import ReadingAppearance
from polyglotic_desktop.ui_next.views.words import WordsLearner
from polyglotic_desktop.ui_next.words_parts.helpers import (
    HEARD_EVERY_MS,
    LANGUAGE_NAMES,
    OUTER_DETAIL,
    OUTER_OVERVIEW,
    OUTER_WORD,
    TAB_SENTENCES,
    TAB_WORDS,
    all_saved_id,
    language_said,
)

if TYPE_CHECKING:
    from PySide6.QtGui import QKeyEvent
    from PySide6.QtWidgets import QLineEdit

    from polyglotic_desktop.core.listening.display import JapaneseReading
    from polyglotic_desktop.ui_next.words_page import WordsPage

    type ReadingOptions = tuple[
        tuple[str, ...] | None,
        JapaneseReading | None,
        bool | None,
        bool | None,
        ReadingAppearance | None,
    ]


def _tr(text: str) -> str:
    return QApplication.translate("Words", text)


class WordsLifecycle:
    """Owns dirty flags, refresh scheduling, tab switching, and reading options."""

    def __init__(self, page: WordsPage) -> None:
        self._page = page
        self.initializing = True
        self.tabs_dirty = True
        self.dirty_tabs = {TAB_SENTENCES, TAB_WORDS}
        self.syncing_language = False
        self.sentences_refresh_pending = False
        self.reading_options: ReadingOptions | None = None
        self.later = QTimer(page, singleShot=True)
        self.later.timeout.connect(self.run_refresh)

    def rebuild_language_filter(self) -> None:
        lf = self._page.language_filter
        chosen = lf.currentData()
        lf.blockSignals(True)
        lf.clear()
        lf.addItem(_tr("All languages"), None)
        for learner in self._page.learners:
            lf.addItem(language_said(learner.language), learner.language)
        lf.setCurrentIndex(max(0, lf.findData(chosen) if chosen is not None else 0))
        lf.blockSignals(False)
        lf.hide()

    def mark_dirty(self) -> None:
        self.tabs_dirty = True
        self._page._table.recall_dirty = True
        self.dirty_tabs.update((TAB_SENTENCES, TAB_WORDS))

    def _sync_language(self, update: Callable[[], None]) -> None:
        self.syncing_language = True
        try:
            update()
        finally:
            self.syncing_language = False

    def language_changed(self, _index: int) -> None:
        page = self._page
        self.mark_dirty()
        if (
            not self.syncing_language
            and page.collections.active_id == all_saved_id()
            and page._outer.currentIndex() == OUTER_DETAIL
        ):
            data = page.language_filter.currentData()
            self._sync_language(
                lambda: page.collections_detail.select_language(
                    str(data) if isinstance(data, str) else None
                )
            )
        self.run_refresh()

    def on_detail_language_changed(self, language: object) -> None:
        page = self._page
        if self.syncing_language or page.collections.active_id != all_saved_id():
            return
        lang = str(language) if isinstance(language, str) else None
        idx = 0 if lang is None else max(0, page.language_filter.findData(lang))
        self._sync_language(lambda: page.language_filter.setCurrentIndex(idx))
        self.mark_dirty()
        self.run_refresh()

    def ensure_tab_built(self, tab: int) -> bool:
        if self._page.tab_built(tab):
            return False
        if tab == TAB_SENTENCES:
            self._page._table.build_sentences()
        elif tab == TAB_WORDS:
            self._page._table.build_words()
        else:
            return False
        return True

    def select_tab(self, tab: int) -> WordsPage:
        """Open tab 0 (Sentences), 1 (Words), or 2 (Transcripts) inside All Saved."""
        page = self._page
        if (
            page._outer.currentIndex() != OUTER_DETAIL
            or page.collections.active_id is None
        ):
            # Select the target tab before opening so on_collection_opened builds only it.
            if page.tabs.currentIndex() != tab:
                was = page.tabs.blockSignals(True)
                page.tabs.setCurrentIndex(tab)
                page.tabs.blockSignals(was)
            page.collections.open_collection(all_saved_id())
            return page
        if page._outer.currentIndex() == OUTER_WORD:
            page._outer.setCurrentIndex(OUTER_DETAIL)
            page._detail.word = None
        if page.tabs.currentIndex() == tab:
            self.apply_tab()
        else:
            page.tabs.setCurrentIndex(tab)
        return page

    def apply_tab(self) -> None:
        page = self._page
        tab = page.tabs.currentIndex()
        if not page.collections_detail.using_embedded_panes:
            page._table.sync_sentence_recall()
            return
        if tab in (TAB_SENTENCES, TAB_WORDS):
            self.ensure_tab_built(tab)
            pane = page._sentences_pane if tab == TAB_SENTENCES else page._words_pane
            page._styled(pane)
            if tab in self.dirty_tabs:
                self.run_refresh()
        page._table.sync_sentence_recall()

    def learning_changed(self, what: str = "") -> None:
        self.tabs_dirty = True
        if what == "sentences":
            self.dirty_tabs.add(TAB_SENTENCES)
            self._page._table.recall_dirty = True
        else:
            self.dirty_tabs.add(TAB_WORDS)
            if what in ("", "saved_words"):
                self.dirty_tabs.add(TAB_SENTENCES)
                self._page._table.recall_dirty = True
        if not self._page.isVisible():
            return
        if what == "exposures":
            if not self.later.isActive():
                self.later.start(HEARD_EVERY_MS)
        else:
            self.later.start(0)

    def before_show(self) -> None:
        page = self._page
        if any(l.reading_ahead for l in page.learners):
            return
        if page._outer.currentIndex() == OUTER_OVERVIEW:
            page.collections.refresh()
        elif (
            page.collections_detail.using_embedded_panes
            and page.tabs.currentIndex() in self.dirty_tabs
        ):
            self.run_refresh()
        page._table.refresh_tabs()

    def refresh(self) -> None:
        page = self._page
        self.tabs_dirty = True
        self.dirty_tabs.update((TAB_SENTENCES, TAB_WORDS))
        page.collections.refresh()
        self.run_refresh()
        if not page.collections_detail.using_embedded_panes and not any(
            l.reading_ahead for l in page.learners
        ):
            if page._sentences is not None:
                self.sentences_refresh_pending = False
                page._sentences.refresh()
                self.dirty_tabs.discard(TAB_SENTENCES)
            else:
                self.sentences_refresh_pending = True

    def run_refresh(self) -> None:
        page = self._page
        with spans.span("words.refresh"):
            if any(l.reading_ahead for l in page.learners):
                if (
                    page.collections_detail.using_embedded_panes
                    and page.tabs.currentIndex() == TAB_WORDS
                    and page.tab_built(TAB_WORDS)
                ):
                    page._table.refresh_words()
                return
            if page.tab_built(TAB_WORDS):
                page._table.sync_words_reading(False)
            tab = page.tabs.currentIndex()
            if (
                page._outer.currentIndex() == OUTER_WORD
                and page._detail.word is not None
            ):
                page._detail.refresh_detail()
            elif (
                page.collections_detail.using_embedded_panes
                and tab in (TAB_SENTENCES, TAB_WORDS)
                and tab in self.dirty_tabs
                and page.tab_built(tab)
            ):
                if tab == TAB_SENTENCES:
                    page.sentences.refresh()
                else:
                    page._table.refresh_words()
                self.dirty_tabs.discard(tab)
            if self.tabs_dirty:
                page.collections.refresh()
            page._table.refresh_tabs()

    def use_reading_options(
        self,
        *,
        enabled_languages: Iterable[str] | None = None,
        japanese: JapaneseReading | None = None,
        reading_past: bool | None = None,
        respelling_past: bool | None = None,
        appearance: ReadingAppearance | None = None,
    ) -> None:
        stored = tuple(enabled_languages) if enabled_languages is not None else None
        self.reading_options = (
            stored,
            japanese,
            reading_past,
            respelling_past,
            appearance,
        )
        if self._page._sentences is not None:
            self._page._sentences.use_reading_options(
                enabled_languages=stored,
                japanese=japanese,
                reading_past=reading_past,
                respelling_past=respelling_past,
                appearance=appearance,
            )

    def focus_find(self) -> bool:
        page = self._page
        if page._outer.currentIndex() == OUTER_OVERVIEW:
            field: QLineEdit | None = page.collections_overview.search
        elif (
            page._outer.currentIndex() == OUTER_DETAIL
            and page.collections_detail.using_embedded_panes
        ):
            tab = page.tabs.currentIndex()
            field = (
                page._sentences.search
                if tab == TAB_SENTENCES and page._sentences is not None
                else page.search
                if tab == TAB_WORDS and page.tab_built(TAB_WORDS)
                else None
            )
        else:
            return False
        if field is None or not field.isVisible():
            return False
        field.setFocus(Qt.FocusReason.ShortcutFocusReason)
        field.selectAll()
        return True

    def handle_key(self, event: QKeyEvent) -> bool:
        page = self._page
        if (page._is_find_action(event) and self.focus_find()) or handle_words_page_key(
            event, page.tabs, page.undo_stack, page._stop_speech
        ):
            event.accept()
            return True
        return False

    def add_learner(self, learner: WordsLearner) -> None:
        page = self._page
        code = learner.language
        if any(l.language == code for l in page.learners):
            return
        page.learners.append(learner)
        page._table.rows_by_language[code] = page._make_rows(learner)
        page.collections.set_language_labels(
            {l.language: language_said(l.language) for l in page.learners}
        )
        self.rebuild_language_filter()
        self.tabs_dirty = True
        self.dirty_tabs.update((TAB_SENTENCES, TAB_WORDS))
        if page.isVisible():
            self.run_refresh()

    def show_in_use(self, running: Sequence[str], chosen: str | None) -> None:
        names = {code: _tr(str(name)) for code, name in LANGUAGE_NAMES.items()}
        shown = next((code for code in running if code in names), None)
        switching = chosen in names and shown is not None and chosen not in running
        if switching:
            self._page._parts.reveal(self._page.in_use)
        self._page.in_use.setVisible(switching)
        if switching and shown is not None:
            self._page.in_use.setText(
                _tr(
                    "These are your {running} words. {chosen} is used from the "
                    "next time Polyglotic starts, and keeps its own words."
                ).format(running=names[shown], chosen=names[str(chosen)])
            )

    def open_sentence(self, language: str, sentence_id: str) -> int | None:
        if not any(
            self._page._sentence_by_id(l, sentence_id) is not None
            for l in self._page.learners
        ):
            return None
        if self._page._selected_language() not in (None, language):
            self._page.language_filter.setCurrentIndex(0)
        self.select_tab(TAB_SENTENCES)
        return 0
