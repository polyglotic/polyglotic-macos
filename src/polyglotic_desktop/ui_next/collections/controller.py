"""Shared state and mutation controller for Library Collections views."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from typing import TYPE_CHECKING

from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import QApplication, QInputDialog, QMessageBox, QWidget

from polyglotic_desktop.core.collections.models import CollectionKind
from polyglotic_desktop.ui_next.collections.tiles import resolve_language_label
from polyglotic_desktop.ui_next.views.collections import (
    ALL_SAVED_ID,
    CollectionSummary,
    build_collection_summaries,
    index_collection_items,
)

if TYPE_CHECKING:
    from polyglotic_desktop.core.collections.models import CollectionItem
    from polyglotic_desktop.core.collections.store import CollectionStore
    from polyglotic_desktop.ui_next.collections.page import (
        CollectionDetailView,
        CollectionsOverview,
        TranscriptEntry,
    )


def _tr(text: str) -> str:
    return QApplication.translate("Collections", text)


class CollectionsController(QObject):
    """Shared state and mutation controller backing Overview and Detail views."""

    all_saved_opened = Signal()
    collection_opened = Signal(object)
    overview_shown = Signal()
    open_transcript_wanted = Signal(str)
    export_anki_wanted = Signal()
    changed = Signal()

    def __init__(
        self,
        overview: CollectionsOverview,
        detail: CollectionDetailView,
        collection_store: CollectionStore | None = None,
        *,
        all_saved_items_provider: Callable[[], Sequence[CollectionItem]] | None = None,
        transcripts_provider: Callable[[], Sequence[TranscriptEntry]] | None = None,
        word_label_provider: Callable[[CollectionItem], str] | None = None,
        sentence_label_provider: Callable[[CollectionItem], str] | None = None,
        language_labels: Mapping[str, str] | None = None,
        dialog_parent: QWidget | None = None,
    ) -> None:
        super().__init__(dialog_parent or overview)
        self.overview = overview
        self.detail = detail
        self._dialog_parent = dialog_parent or overview
        self._store = collection_store
        self._all_saved_provider = all_saved_items_provider or (lambda: ())
        self._transcripts_provider = transcripts_provider or (lambda: ())
        self._word_label = word_label_provider or (lambda item: item.item_id)
        self._sentence_label = sentence_label_provider or (lambda item: item.item_id)
        self._language_labels = dict(language_labels or {})
        self._last_labels: dict[str, str] = dict(self._language_labels)
        self._active_id: str | None = None
        self._summaries: dict[str, CollectionSummary] = {}
        self._items_by_id: dict[str, tuple[CollectionItem, ...]] = {}
        self._transcript_map: dict[str, TranscriptEntry] = {}
        self._in_refresh = False

        overview.collection_opened.connect(self.open_collection)
        overview.new_collection_wanted.connect(self._prompt_create)
        overview.export_anki_wanted.connect(self.export_anki_wanted)
        overview.rename_wanted.connect(self._prompt_rename)
        overview.delete_wanted.connect(self._prompt_delete)
        overview.quick_save_default_wanted.connect(self.set_quick_save_default)

        detail.back_wanted.connect(self.show_overview)
        detail.rename_wanted.connect(self._prompt_rename)
        detail.delete_wanted.connect(self._prompt_delete)
        detail.quick_save_default_wanted.connect(self.set_quick_save_default)
        detail.remove_item_wanted.connect(self._remove_item)
        detail.open_transcript_wanted.connect(self.open_transcript_wanted)

    @property
    def store(self) -> CollectionStore | None:
        return self._store

    @property
    def active_id(self) -> str | None:
        return self._active_id

    @property
    def transcripts(self) -> Mapping[str, TranscriptEntry]:
        return self._transcript_map

    def active_summary(self) -> CollectionSummary | None:
        if self._active_id is None:
            return None
        return self._summaries.get(self._active_id)

    def set_language_labels(self, labels: Mapping[str, str]) -> None:
        self._language_labels = dict(labels)

    def use_store(
        self,
        store: CollectionStore | None,
        *,
        all_saved_items_provider: Callable[[], Sequence[CollectionItem]] | None = None,
        transcripts_provider: Callable[[], Sequence[TranscriptEntry]] | None = None,
    ) -> None:
        self._store = store
        if all_saved_items_provider is not None:
            self._all_saved_provider = all_saved_items_provider
        if transcripts_provider is not None:
            self._transcripts_provider = transcripts_provider
        self.refresh()

    def _notify_changed(self) -> bool:
        self.refresh()
        self.changed.emit()
        return True

    def create_collection(self, name: str) -> str | None:
        if self._store is None or not (cleaned := name.strip()):
            return None
        created = self._store.create_collection(cleaned)
        self._notify_changed()
        return created.id

    def rename_collection(self, collection_id: str, name: str) -> bool:
        if self._store is None or not (cleaned := name.strip()):
            return False
        if self._store.rename_collection(collection_id, cleaned) is None:
            return False
        return self._notify_changed()

    def delete_collection(self, collection_id: str) -> bool:
        if self._store is None or not self._store.delete_collection(collection_id):
            return False
        if self._active_id == collection_id:
            self._active_id = None
            self.overview_shown.emit()
        return self._notify_changed()

    def set_quick_save_default(self, collection_id: str, enabled: bool) -> bool:
        if self._store is None:
            return False
        self._store.set_quick_save_default(collection_id if enabled else None)
        return self._notify_changed()

    def show_overview(self) -> None:
        self._active_id = None
        self.refresh()
        self.overview_shown.emit()

    def _resolved_labels(
        self,
        all_saved: Sequence[CollectionItem],
        items_by_collection: Mapping[str, Sequence[CollectionItem]],
    ) -> dict[str, str]:
        resolved = dict(self._language_labels)
        for group in (all_saved, *items_by_collection.values()):
            for item in group:
                if (code := item.language.strip()) and code not in resolved:
                    resolved[code] = resolve_language_label(code, self._language_labels)
        return resolved

    def _show_detail(self, summary: CollectionSummary) -> None:
        self.detail.show_collection(
            summary,
            self._items_by_id.get(summary.id, ()),
            word_label=self._word_label,
            sentence_label=self._sentence_label,
            transcripts=self._transcript_map,
            language_labels=self._last_labels,
        )

    def open_collection(self, collection_id: str) -> None:
        self.refresh()
        summary = self._summaries.get(collection_id)
        if summary is None:
            return
        self._active_id = collection_id
        self._show_detail(summary)
        self.collection_opened.emit(summary)
        if collection_id == ALL_SAVED_ID:
            self.all_saved_opened.emit()

    def refresh(self) -> None:
        # Fetch transcripts once per refresh so all_saved_provider and detail share it.
        entries = tuple(self._transcripts_provider())
        self._transcript_map = {e.session_id: e for e in entries}
        self._in_refresh = True
        try:
            all_saved = tuple(self._all_saved_provider())
        finally:
            self._in_refresh = False
        collections = self._store.list_collections() if self._store is not None else ()
        items_by_collection: dict[str, tuple[CollectionItem, ...]] = {}
        if self._store is not None:
            for col in collections:
                items_by_collection[col.id] = self._store.items_in_collection(col.id)
        quick_default = (
            self._store.quick_save_default() if self._store is not None else None
        )
        resolved_labels = self._resolved_labels(all_saved, items_by_collection)
        self._last_labels = resolved_labels
        summaries = build_collection_summaries(
            collections,
            items_by_collection,
            all_saved_items=all_saved,
            all_saved_label=_tr("All Saved"),
            language_labels=resolved_labels,
            quick_save_default=quick_default,
        )
        self._summaries = {summary.id: summary for summary in summaries}
        self._items_by_id = index_collection_items(
            summaries, items_by_collection, all_saved
        )

        self.overview.show_summaries(summaries, language_labels=resolved_labels)
        if self._active_id is not None:
            if (active := self._summaries.get(self._active_id)) is None:
                self._active_id = None
                self.overview_shown.emit()
            else:
                self._show_detail(active)

    def _remove_item(
        self, collection_id: str, kind: str, language: str, item_id: str
    ) -> None:
        if self._store is None:
            return
        self._store.remove_item_from_collection(
            collection_id, CollectionKind(kind), language, item_id
        )
        self._notify_changed()

    def _prompt_name(self, title: str, text: str = "") -> str | None:
        name, ok = QInputDialog.getText(
            self._dialog_parent, title, _tr("Collection name"), text=text
        )
        return name if ok and name.strip() else None

    def _prompt_create(self) -> None:
        if self._store is not None and (
            name := self._prompt_name(_tr("New collection"))
        ):
            self.create_collection(name)

    def _custom_summary(self, collection_id: str) -> CollectionSummary | None:
        if self._store is None:
            return None
        summary = self._summaries.get(collection_id)
        return summary if summary is not None and summary.kind == "custom" else None

    def _prompt_rename(self, collection_id: str) -> None:
        if (summary := self._custom_summary(collection_id)) is None:
            return
        if (name := self._prompt_name(_tr("Rename"), summary.name)) is not None:
            self.rename_collection(collection_id, name)

    def _prompt_delete(self, collection_id: str) -> None:
        if (summary := self._custom_summary(collection_id)) is None:
            return
        reply = QMessageBox.question(
            self._dialog_parent,
            _tr("Delete collection"),
            _tr(
                "Delete “{name}”? Your saved words, sentences and transcripts will be kept."
            ).format(name=summary.name),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel,
        )
        if reply == QMessageBox.StandardButton.Yes:
            self.delete_collection(collection_id)
