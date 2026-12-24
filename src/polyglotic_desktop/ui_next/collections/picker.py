"""Reusable collection picker menu and compact Save Strip row."""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING

from PySide6.QtCore import QCoreApplication, Qt, Signal
from PySide6.QtGui import QAction
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QMenu,
    QPushButton,
    QWidget,
)

from polyglotic_desktop.core.collections import CollectionKind

if TYPE_CHECKING:
    from polyglotic_desktop.core.collections import Collection, CollectionStore

PromptCollectionName = Callable[[QWidget | None], str | None]
_NEW_COLLECTION_SENTINEL = "__new_collection__"


def _tr(text: str) -> str:
    return QCoreApplication.translate("CollectionPicker", text)


def default_prompt_name(parent: QWidget | None) -> str | None:
    """Prompt inline for a new collection name using a native dialog."""
    text, ok = QInputDialog.getText(
        parent,
        _tr("New collection"),
        _tr("Collection name:"),
    )
    if not ok:
        return None
    cleaned = text.strip()
    return cleaned or None


def create_collection_and_optionally_add(
    store: CollectionStore,
    parent: QWidget | None,
    *,
    kind: CollectionKind | None = None,
    language: str = "",
    item_id: str | None = None,
    prompt_name: PromptCollectionName | None = None,
) -> Collection | None:
    """Create a custom collection and optionally attach an item immediately."""
    prompter = prompt_name or default_prompt_name
    name = prompter(parent)
    if not name or not name.strip():
        return None
    created = store.create_collection(name)
    if kind is not None and item_id is not None:
        store.add_item(created.id, kind, language, item_id)
    return created


def build_collection_menu(
    store: CollectionStore,
    *,
    kind: CollectionKind,
    language: str,
    item_id: str,
    parent: QWidget | None = None,
    show_default_controls: bool = True,
    on_changed: Callable[[], object] | None = None,
    prompt_name: PromptCollectionName | None = None,
) -> QMenu:
    """Build a reusable multi-membership checklist menu for one saved item."""
    menu = QMenu(parent)
    menu.setObjectName("collection_picker.menu")
    member_ids = set(store.collections_for_item(kind, language, item_id))
    quick_default = store.quick_save_default()

    all_saved = QAction(_tr("All Saved"), menu)
    all_saved.setCheckable(True)
    all_saved.setChecked(True)
    all_saved.setEnabled(False)
    all_saved.setObjectName("collection_picker.all_saved")
    menu.addAction(all_saved)

    collections = store.list_collections()
    if collections:
        menu.addSeparator()
    for collection in collections:
        action = QAction(collection.name, menu)
        action.setCheckable(True)
        action.setChecked(collection.id in member_ids)
        action.setData(collection.id)

        def _toggle(checked: bool, cid: str = collection.id) -> None:
            if checked:
                store.add_item(cid, kind, language, item_id)
            else:
                store.remove_item_from_collection(cid, kind, language, item_id)
            if on_changed is not None:
                on_changed()

        action.toggled.connect(_toggle)
        menu.addAction(action)

    menu.addSeparator()
    new_action = QAction(_tr("+ New collection…"), menu)
    new_action.setObjectName("collection_picker.new")

    def _create() -> None:
        created = create_collection_and_optionally_add(
            store,
            parent,
            kind=kind,
            language=language,
            item_id=item_id,
            prompt_name=prompt_name,
        )
        if created is not None and on_changed is not None:
            on_changed()

    new_action.triggered.connect(_create)
    menu.addAction(new_action)

    if show_default_controls:
        menu.addSeparator()
        reset_action = QAction(_tr("Reset default to All Saved"), menu)
        reset_action.setObjectName("collection_picker.reset_default")
        reset_action.setEnabled(quick_default is not None)

        def _reset() -> None:
            store.set_quick_save_default(None)
            if on_changed is not None:
                on_changed()

        reset_action.triggered.connect(_reset)
        menu.addAction(reset_action)

    return menu


class CollectionPickerRow(QWidget):
    """Compact ``Collection: [...]`` row for Save Strip / Adjust."""

    changed = Signal()

    def __init__(
        self,
        store: CollectionStore,
        *,
        language: str = "",
        parent: QWidget | None = None,
        prompt_name: PromptCollectionName | None = None,
    ) -> None:
        super().__init__(parent)
        self._store = store
        self._language = language
        self._prompt_name = prompt_name
        self._refreshing = False

        self.setObjectName("collection_picker.row")
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)

        self.label = QLabel(_tr("Collection:"), self)
        self.label.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(self.label)

        self.combo = QComboBox(self)
        self.combo.setObjectName("collection_picker.combo")
        self.combo.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
        )
        self.combo.currentIndexChanged.connect(self._on_combo_changed)
        layout.addWidget(self.combo, 1)

        self.keep_default_checkbox = QCheckBox(_tr("Keep as quick-save default"), self)
        self.keep_default_checkbox.setObjectName("collection_picker.keep_default")
        layout.addWidget(self.keep_default_checkbox)

        self.reset_default_button = QPushButton("×", self)
        self.reset_default_button.setObjectName("collection_picker.reset_button")
        self.reset_default_button.setToolTip(_tr("Reset default to All Saved"))
        self.reset_default_button.setAccessibleName(_tr("Reset default to All Saved"))
        self.reset_default_button.setProperty("kind", "quiet")
        self.reset_default_button.clicked.connect(self.reset_default)
        layout.addWidget(self.reset_default_button)

        self.refresh()

    def refresh(self, *, select_id: str | None = None) -> None:
        """Reload custom collections and reflect the active quick-save default."""
        default_id = self._store.quick_save_default()
        target = default_id if select_id is None else select_id
        self._refreshing = True
        try:
            self.combo.clear()
            self.combo.addItem(_tr("All Saved"), None)
            chosen_index = 0
            for collection in self._store.list_collections():
                idx = self.combo.count()
                self.combo.addItem(collection.name, collection.id)
                if collection.id == target:
                    chosen_index = idx
            self.combo.addItem(_tr("+ New collection…"), _NEW_COLLECTION_SENTINEL)
            self.combo.setCurrentIndex(chosen_index)
            self.keep_default_checkbox.setEnabled(
                self.selected_collection_id() is not None
            )
            self.keep_default_checkbox.setChecked(
                default_id is not None and self.selected_collection_id() == default_id
            )
            self.reset_default_button.setVisible(default_id is not None)
        finally:
            self._refreshing = False

    def selected_collection_id(self) -> str | None:
        """Return the selected custom collection ID, or None for All Saved."""
        data = self.combo.currentData()
        if data is None or data == _NEW_COLLECTION_SENTINEL:
            return None
        return str(data)

    def keep_as_default(self) -> bool:
        """True when the learner asked to keep the selected collection as default."""
        return (
            self.selected_collection_id() is not None
            and self.keep_default_checkbox.isChecked()
        )

    def select_collection(self, collection_id: str | None) -> None:
        """Select a collection ID (or None for All Saved) in the combo box."""
        self.refresh(select_id=collection_id)

    def reset_default(self) -> None:
        """Reset the quick-save default back to All Saved in one click."""
        self._store.set_quick_save_default(None)
        self.refresh(select_id=None)
        self.changed.emit()

    def _on_combo_changed(self, _index: int) -> None:
        if self._refreshing:
            return
        data = self.combo.currentData()
        if data == _NEW_COLLECTION_SENTINEL:
            created = create_collection_and_optionally_add(
                self._store,
                self,
                prompt_name=self._prompt_name,
            )
            self.refresh(select_id=created.id if created is not None else None)
            self.changed.emit()
            return
        has_custom = self.selected_collection_id() is not None
        self.keep_default_checkbox.setEnabled(has_custom)
        if not has_custom:
            self.keep_default_checkbox.setChecked(False)
        self.changed.emit()
