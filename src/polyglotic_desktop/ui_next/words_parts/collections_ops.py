"""Collections integration controller for WordsPage."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import TYPE_CHECKING

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from polyglotic_desktop.ui_next.words_parts.helpers import (
    OUTER_DETAIL,
    OUTER_OVERVIEW,
    TAB_SENTENCES,
    TAB_WORDS,
    all_saved_id,
)

if TYPE_CHECKING:
    from polyglotic_desktop.core.collections.models import CollectionItem
    from polyglotic_desktop.core.collections.store import CollectionStore
    from polyglotic_desktop.ui_next.collections.controller import CollectionsController
    from polyglotic_desktop.ui_next.collections.page import TranscriptEntry
    from polyglotic_desktop.ui_next.views.collections import CollectionSummary
    from polyglotic_desktop.ui_next.words_page import WordsPage


class WordsCollectionsController:
    """Owns collection store wiring, language scope, and overview/detail transitions."""

    def __init__(self, page: WordsPage, store: CollectionStore | None = None) -> None:
        self._page, self.store = page, store
        self.language: str | None = None
        self.transcripts_provider: Callable[[], Sequence[TranscriptEntry]] = lambda: ()
        self.on_changed: Callable[[], None] | None = None

    def word_label(self, item: CollectionItem) -> str:
        text = self._page._word_text(item.language, item.item_id)
        if text is None:
            return item.item_id
        return " · ".join(filter(None, (text.headword, text.reading, text.meaning)))

    def sentence_label(self, item: CollectionItem) -> str:
        learner = self._page._learner_for(item.language)
        if learner is None:
            return item.item_id
        sentence = self._page._sentence_by_id(learner, item.item_id)
        if sentence is None:
            return item.item_id
        return (
            f"{sentence.original} — {sentence.translation}"
            if sentence.translation
            else sentence.original
        )

    def on_mutated(self) -> None:
        if self.on_changed is not None:
            self.on_changed()

    def on_overview_shown(self) -> None:
        page = self._page
        self.language = None
        page._detail.word = None
        page._outer.setCurrentIndex(OUTER_OVERVIEW)
        page._styled(page.collections_overview)
        page.verticalScrollBar().setValue(0)

    def on_collection_opened(self, summary: CollectionSummary) -> None:
        page = self._page
        page._detail.word = None
        self.language = (
            summary.language
            if summary.kind == "language" and summary.language
            else None
        )
        page._outer.setCurrentIndex(OUTER_DETAIL)
        focused = QApplication.focusWidget()
        if focused is not None and page.collections_overview.isAncestorOf(focused):
            focused.clearFocus()
            page.setFocus(Qt.FocusReason.OtherFocusReason)
        page._styled(page.collections_detail.header)
        if summary.kind in ("all_saved", "language"):
            page._lifecycle.dirty_tabs.update((TAB_SENTENCES, TAB_WORDS))
            page._lifecycle.tabs_dirty = False
            page._lifecycle.apply_tab()
        else:
            page._table.sync_sentence_recall()
        page.verticalScrollBar().setValue(0)

    def use_store(
        self,
        store: CollectionStore | None,
        *,
        transcripts_provider: Callable[[], Sequence[TranscriptEntry]] | None = None,
        on_changed: Callable[[], None] | None = None,
    ) -> None:
        """Attach or clear the local Collections store and refresh Overview."""
        self.store = store
        if transcripts_provider is not None:
            self.transcripts_provider = transcripts_provider
        if on_changed is not None:
            self.on_changed = on_changed
        self._page.collections.use_store(
            store,
            all_saved_items_provider=self.all_saved_items,
            transcripts_provider=self.transcripts_provider,
        )

    def all_saved_items(self) -> tuple[CollectionItem, ...]:
        """Virtual All Saved memberships derived from saved words, sentences, and transcripts."""
        return self._page._all_saved_items(all_saved_id(), self.transcripts_provider)

    def show(self) -> CollectionsController:
        """Show the Collections Overview inside Library."""
        self._page.collections.show_overview()
        return self._page.collections

    def hide(self) -> None:
        """Open All Saved Detail view showing Sentences, Words, and Transcripts."""
        self._page.collections.open_collection(all_saved_id())
