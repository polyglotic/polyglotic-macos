"""Shared search, button, empty-state, and layout primitives for Library lists."""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING

from PySide6.QtCore import QEvent, QSize, Qt
from PySide6.QtGui import QColor, QPalette
from PySide6.QtWidgets import (
    QLineEdit,
    QPushButton,
    QSizePolicy,
    QStackedLayout,
    QStackedWidget,
    QToolButton,
)

from polyglotic_desktop.ui_next.kit import style
from polyglotic_desktop.ui_next.kit.controls import Flow, WrapButton, label

if TYPE_CHECKING:
    from PySide6.QtCore import SignalInstance
    from PySide6.QtGui import QShowEvent
    from PySide6.QtWidgets import QHBoxLayout, QLayout, QVBoxLayout, QWidget


class SearchField(QLineEdit):
    """Text/search input whose placeholder tracks the active theme's dim ink."""

    def __init__(
        self,
        name: str,
        hint: str,
        *,
        clear_label: str | None = None,
    ) -> None:
        super().__init__()
        self.setObjectName(name)
        self.setPlaceholderText(hint)
        self.setAccessibleName(hint)
        if clear_label is not None:
            enable_clear_button(self, clear_label)

    def _hint_colour(self) -> None:
        palette = self.palette()
        palette.setColor(
            QPalette.ColorRole.PlaceholderText, QColor(style.current()["TEXT_DIM"])
        )
        self.setPalette(palette)

    def showEvent(self, event: QShowEvent) -> None:
        self._hint_colour()
        super().showEvent(event)

    def changeEvent(self, event: QEvent) -> None:
        super().changeEvent(event)
        if event.type() == QEvent.Type.StyleChange:
            self._hint_colour()


def enable_clear_button(field: QLineEdit, label_text: str) -> None:
    """Enable a QLineEdit clear button with keyboard focus and accessibility."""
    field.setClearButtonEnabled(True)
    clear = field.findChild(QToolButton)
    if clear is not None:
        clear.setAccessibleName(label_text)
        clear.setToolTip(label_text)
        clear.setFocusPolicy(Qt.FocusPolicy.TabFocus)


def action_button(
    text: str,
    name: str,
    *,
    kind: str | None = None,
    wrap: bool = False,
    tip: str = "",
    clicked: Callable[[], object] | SignalInstance | None = None,
    hidden: bool = False,
) -> QPushButton:
    """Create a pointing-hand button with optional kind, tooltip, click, and wrap."""
    button: QPushButton = WrapButton(text) if wrap else QPushButton(text)
    button.setObjectName(name)
    button.setCursor(Qt.CursorShape.PointingHandCursor)
    if kind is not None:
        button.setProperty("kind", kind)
    if tip:
        button.setToolTip(tip)
    if clicked is not None:
        button.clicked.connect(clicked)
    if hidden:
        button.setHidden(True)
    return button


def clear_layout(layout: QVBoxLayout | QHBoxLayout | QLayout | Flow) -> None:
    """Remove and schedule deletion for every widget and nested layout item."""
    while layout.count():
        item = layout.takeAt(0)
        if item is None:
            continue
        widget = item.widget()
        if widget is not None:
            widget.hide()
            widget.deleteLater()
        elif (child_layout := item.layout()) is not None:
            clear_layout(child_layout)


def empty_note(text: str, name: str) -> QWidget:
    """Create a dimmed, wrapped empty-state label with the given object name."""
    note = label(text, "Dim", wrap=True)
    note.setObjectName(name)
    return note


class TabStack(QStackedLayout):
    """Size the scroll column from the active surface, including wrapped text."""

    def sizeHint(self) -> QSize:
        item = self.itemAt(self.currentIndex())
        return item.sizeHint() if item is not None else QSize(0, 0)

    def minimumSize(self) -> QSize:
        item = self.itemAt(self.currentIndex())
        return item.minimumSize() if item is not None else QSize(0, 0)

    def heightForWidth(self, width: int) -> int:
        item = self.itemAt(self.currentIndex())
        return item.heightForWidth(width) if item is not None else -1


class ActiveTabStack(QStackedWidget):
    """Stacked widget sized strictly from its active page, never hidden tabs."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._saved_policies: dict[QWidget, QSizePolicy] = {}
        self.currentChanged.connect(lambda _idx: self._sync_active_policies())

    def addWidget(self, w: QWidget) -> int:
        self._saved_policies[w] = w.sizePolicy()
        index = super().addWidget(w)
        self._sync_active_policies()
        return index

    def insertWidget(self, index: int, w: QWidget) -> int:
        self._saved_policies[w] = w.sizePolicy()
        placed = super().insertWidget(index, w)
        self._sync_active_policies()
        return placed

    def removeWidget(self, w: QWidget) -> None:
        saved = self._saved_policies.pop(w, None)
        if saved is not None:
            w.setSizePolicy(saved)
        super().removeWidget(w)
        self._sync_active_policies()

    def _sync_active_policies(self) -> None:
        current = self.currentWidget()
        for index in range(self.count()):
            widget = self.widget(index)
            if widget is None:
                continue
            saved = self._saved_policies.setdefault(widget, widget.sizePolicy())
            if widget is current:
                widget.setSizePolicy(saved)
                widget.updateGeometry()
            else:
                widget.setSizePolicy(
                    QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored
                )
        self.updateGeometry()
        parent = self.parentWidget()
        if parent is None or parent.layout() is None:
            self.adjustSize()

    def sizeHint(self) -> QSize:
        current = self.currentWidget()
        return current.sizeHint() if current is not None else QSize(0, 0)

    def minimumSizeHint(self) -> QSize:
        current = self.currentWidget()
        return current.minimumSizeHint() if current is not None else QSize(0, 0)

    def hasHeightForWidth(self) -> bool:
        current = self.currentWidget()
        return current.hasHeightForWidth() if current is not None else False

    def heightForWidth(self, width: int) -> int:
        current = self.currentWidget()
        return current.heightForWidth(width) if current is not None else -1
