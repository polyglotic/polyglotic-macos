"""Collections Overview and Collection Detail inside Library.

Groups saved words, saved sentences, and pinned transcripts by topic or
language without duplicating underlying records. Deleting a custom collection
removes only its memberships; saved words, sentences, and recordings stay.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from typing import TYPE_CHECKING

from PySide6.QtCore import Signal
from PySide6.QtWidgets import QApplication, QPushButton, QWidget

from polyglotic_desktop.ui_next.collections.controller import CollectionsController
from polyglotic_desktop.ui_next.collections.detail import (
    TAB_SENTENCES,
    TAB_TRANSCRIPTS,
    TAB_WORDS,
    CollectionDetailView,
    TranscriptEntry,
)
from polyglotic_desktop.ui_next.collections.tiles import (
    CollectionTile,
    NewCollectionGhostTile,
    ResponsiveTileGrid,
)
from polyglotic_desktop.ui_next.home import Page
from polyglotic_desktop.ui_next.kit.controls import Flow, label
from polyglotic_desktop.ui_next.kit.form import column, fill, named, note
from polyglotic_desktop.ui_next.kit.list_chrome import (
    ActiveTabStack,
    SearchField,
    action_button,
)
from polyglotic_desktop.ui_next.main_window import WORDS_COLUMN
from polyglotic_desktop.ui_next.views.collections import (
    CollectionSummary,
    filter_collection_summaries,
)

if TYPE_CHECKING:
    from polyglotic_desktop.core.collections.models import CollectionItem
    from polyglotic_desktop.core.collections.store import CollectionStore

__all__ = [
    "TAB_SENTENCES",
    "TAB_TRANSCRIPTS",
    "TAB_WORDS",
    "CollectionDetailView",
    "CollectionsOverview",
    "CollectionsPage",
    "TranscriptEntry",
]


def _tr(text: str) -> str:
    return QApplication.translate("Collections", text)


class CollectionsOverview(QWidget):
    """Library Collections Overview: search, top-level Anki export, and tile grids."""

    collection_opened = Signal(str)
    new_collection_wanted = Signal()
    export_anki_wanted = Signal()
    rename_wanted = Signal(str)
    delete_wanted = Signal(str)
    quick_save_default_wanted = Signal(str, bool)

    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        export_button: QPushButton | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("collections.overview")
        self.setAutoFillBackground(False)
        self.cards: dict[str, CollectionTile] = {}
        self.ghost_tile: NewCollectionGhostTile | None = None
        self._all_summaries: tuple[CollectionSummary, ...] = ()
        self._language_labels: dict[str, str] = {}
        self._rendered_key: (
            tuple[tuple[CollectionSummary, ...], bool, int, tuple[tuple[str, str], ...]]
            | None
        ) = None

        root = column(self, spacing=18)

        header = Flow(spacing=10, line_spacing=8)
        self.search = SearchField(
            "collections.search",
            _tr("Search collections"),
            clear_label=_tr("Clear search"),
        )
        self.search.textChanged.connect(lambda _text: self._render_filtered())
        header.add_widget(self.search, 1)

        self.export_button = (
            export_button
            if export_button is not None
            else action_button(
                _tr("Export to Anki…"),
                "words.export_anki",
                kind="quiet",
                clicked=self.export_anki_wanted,
            )
        )
        header.addWidget(self.export_button)

        self.new_button = action_button(
            _tr("+ New collection"),
            "collections.new",
            kind="primary",
            clicked=self.new_collection_wanted,
        )
        header.addWidget(self.new_button)
        self.header_extras = column(spacing=6)
        self.empty_search = note(
            _tr("No collections match."), "collections.search_empty", "Dim", hidden=True
        )
        self.custom_heading = named(
            label(_tr("Your collections"), "CardTitle"), "collections.custom_heading"
        )
        self.empty_hint = note(
            _tr("Group words, sentences and transcripts together"),
            "collections.empty_hint",
            "Dim",
        )
        self._grid = named(ResponsiveTileGrid(self), "collections.grid")

        self.history_container = named(QWidget(self), "collections.history_container")
        self.history_container.setAutoFillBackground(False)
        self.history_slot = column(self.history_container, spacing=0)
        self.history_container.setVisible(False)
        fill(
            root,
            header,
            self.header_extras,
            self.empty_search,
            self.custom_heading,
            self.empty_hint,
            self._grid,
            self.history_container,
            1,
        )

    def mount_history_widget(self, widget: QWidget) -> None:
        """Mount a History widget below the unified Collections grid."""
        if self.history_slot.indexOf(widget) == -1:
            self.history_slot.addWidget(widget)
        self.history_container.setVisible(True)

    def show_summaries(
        self,
        summaries: Sequence[CollectionSummary],
        *,
        language_labels: Mapping[str, str] | None = None,
    ) -> None:
        self._all_summaries = tuple(summaries)
        if language_labels is not None:
            self._language_labels = dict(language_labels)
        self._render_filtered()

    def _render_filtered(self) -> None:
        query = self.search.text()
        visible = filter_collection_summaries(
            self._all_summaries,
            query,
            language_labels=self._language_labels,
        )
        searching = bool(query.strip())
        total_custom = sum(1 for s in self._all_summaries if s.kind == "custom")
        rendered_key = (
            tuple(visible),
            searching,
            total_custom,
            tuple(sorted(self._language_labels.items())),
        )
        if rendered_key == self._rendered_key:
            return
        self._rendered_key = rendered_key

        self.cards.clear()
        tiles: list[QWidget] = []

        for summary in visible:
            tile = CollectionTile(
                summary, parent=self._grid, language_labels=self._language_labels
            )
            tile.opened.connect(self.collection_opened)
            tile.rename_wanted.connect(self.rename_wanted)
            tile.delete_wanted.connect(self.delete_wanted)
            tile.quick_save_default_wanted.connect(self.quick_save_default_wanted)
            self.cards[summary.id] = tile
            tiles.append(tile)

        self.ghost_tile = None
        if not searching:
            ghost = NewCollectionGhostTile(parent=self._grid)
            ghost.clicked.connect(self.new_collection_wanted)
            self.ghost_tile = ghost
            tiles.append(ghost)

        self._grid.set_tiles(tiles)

        show_grid = bool(tiles)
        self.custom_heading.setVisible(show_grid)
        self._grid.setVisible(show_grid)

        self.empty_hint.setVisible(not searching and total_custom == 0)
        self.empty_search.setVisible(searching and not visible)


class CollectionsPage(Page):
    """Standalone Library Collections workspace: Overview and Collection Detail."""

    all_saved_opened = Signal()
    open_transcript_wanted = Signal(str)
    export_anki_wanted = Signal()
    changed = Signal()

    def __init__(
        self,
        collection_store: CollectionStore | None = None,
        *,
        all_saved_items_provider: Callable[[], Sequence[CollectionItem]] | None = None,
        transcripts_provider: Callable[[], Sequence[TranscriptEntry]] | None = None,
        word_label_provider: Callable[[CollectionItem], str] | None = None,
        sentence_label_provider: Callable[[CollectionItem], str] | None = None,
        language_labels: Mapping[str, str] | None = None,
    ) -> None:
        super().__init__(_tr("Library"), WORDS_COLUMN)
        self.setObjectName("collections_page")
        self.viewport().setAutoFillBackground(False)
        if (body := self.widget()) is not None:
            body.setAutoFillBackground(False)

        self._stack = ActiveTabStack(self)
        self._stack.setAutoFillBackground(False)
        self.overview = CollectionsOverview(self._stack)
        self.detail = CollectionDetailView(self._stack)
        self._stack.addWidget(self.overview)
        self._stack.addWidget(self.detail)
        self.content.addWidget(self._stack, 1)

        ctrl = self._controller = CollectionsController(
            self.overview,
            self.detail,
            collection_store,
            all_saved_items_provider=all_saved_items_provider,
            transcripts_provider=transcripts_provider,
            word_label_provider=word_label_provider,
            sentence_label_provider=sentence_label_provider,
            language_labels=language_labels,
            dialog_parent=self,
        )
        ctrl.overview_shown.connect(lambda: self._stack.setCurrentWidget(self.overview))
        ctrl.collection_opened.connect(
            lambda _: self._stack.setCurrentWidget(self.detail)
        )
        ctrl.all_saved_opened.connect(self.all_saved_opened)
        ctrl.open_transcript_wanted.connect(self.open_transcript_wanted)
        ctrl.export_anki_wanted.connect(self.export_anki_wanted)
        ctrl.changed.connect(self.changed)
        self.refresh()

    @property
    def store(self) -> CollectionStore | None:
        return self._controller.store

    def use_store(
        self,
        store: CollectionStore | None,
        *,
        all_saved_items_provider: Callable[[], Sequence[CollectionItem]] | None = None,
        transcripts_provider: Callable[[], Sequence[TranscriptEntry]] | None = None,
    ) -> None:
        self._controller.use_store(
            store,
            all_saved_items_provider=all_saved_items_provider,
            transcripts_provider=transcripts_provider,
        )

    def create_collection(self, name: str) -> str | None:
        return self._controller.create_collection(name)

    def rename_collection(self, collection_id: str, name: str) -> bool:
        return self._controller.rename_collection(collection_id, name)

    def delete_collection(self, collection_id: str) -> bool:
        return self._controller.delete_collection(collection_id)

    def set_quick_save_default(self, collection_id: str, enabled: bool) -> bool:
        return self._controller.set_quick_save_default(collection_id, enabled)

    def show_overview(self) -> None:
        self._controller.show_overview()

    def open_collection(self, collection_id: str) -> None:
        self._controller.open_collection(collection_id)

    def refresh(self) -> None:
        self._controller.refresh()
