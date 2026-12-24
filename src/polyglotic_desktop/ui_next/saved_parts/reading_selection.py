"""Custom-layout drag-select, copy, and context-menu mixin for ruby labels."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from PySide6.QtCore import Qt
from PySide6.QtGui import QGuiApplication, QKeySequence
from PySide6.QtWidgets import QLabel

from polyglotic_desktop.ui_next.kit import copying

if TYPE_CHECKING:
    from PySide6.QtCore import QPointF
    from PySide6.QtGui import (
        QContextMenuEvent,
        QFocusEvent,
        QKeyEvent,
        QMouseEvent,
    )


def _word_bounds(text: str, pos: int) -> tuple[int, int]:
    """Return a double-click selection span around character index ``pos``."""
    if not text:
        return (0, 0)
    idx = min(max(0, pos), len(text) - 1)
    kind = lambda c: 0 if c.isspace() else (1 if c.isalnum() or c == "_" else 2)
    target = kind(text[idx])
    if target == 2:
        return (idx, idx + 1)
    start, end = idx, idx + 1
    while start > 0 and kind(text[start - 1]) == target:
        start -= 1
    while end < len(text) and kind(text[end]) == target:
        end += 1
    return (start, end)


class SelectableRubyMixin(QLabel):
    """Drag-select, double-click word select, Ctrl+C, and menu over QTextLayout."""

    _sel_anchor: int | None
    _sel_head: int | None
    _selecting: bool

    def _use_custom_paint(self) -> bool:
        raise NotImplementedError

    def _text_layout_for(self, width: int) -> Any:
        raise NotImplementedError

    def _can_select_text(self) -> bool:
        return bool(
            self._use_custom_paint()
            and (
                self.textInteractionFlags()
                & Qt.TextInteractionFlag.TextSelectableByMouse
            )
        )

    def _selection_range(self) -> tuple[int, int] | None:
        if self._sel_anchor is None or self._sel_head is None:
            return None
        n = len(self.text())
        a, b = sorted(
            (max(0, min(self._sel_anchor, n)), max(0, min(self._sel_head, n)))
        )
        return (a, b) if b > a else None

    def _clear_custom_selection(self) -> None:
        had = self._sel_anchor is not None or self._sel_head is not None
        self._sel_anchor = self._sel_head = None
        self._selecting = False
        if had:
            self.update()

    def _char_at(self, pos: QPointF) -> int:
        text = self.text()
        if not text:
            return 0
        layout, ruby, _, _ = self._text_layout_for(self.width())
        count = layout.lineCount()
        if count <= 0:
            return 0
        band = ruby.band if ruby is not None else 0.0
        below = ruby.below.band if ruby is not None and ruby.below is not None else 0.0
        chosen = layout.lineAt(count - 1)
        for i in range(count):
            line = layout.lineAt(i)
            if pos.y() <= line.y() + line.height() + below or i == count - 1:
                chosen = (
                    layout.lineAt(i - 1)
                    if i > 0 and pos.y() < line.y() - band
                    else line
                )
                break
        return max(0, min(int(chosen.xToCursor(pos.x())), len(text)))

    def hasSelectedText(self) -> bool:
        return (
            self._selection_range() is not None
            if self._use_custom_paint()
            else super().hasSelectedText()
        )

    def selectedText(self) -> str:
        if not self._use_custom_paint():
            return super().selectedText()
        sel = self._selection_range()
        return self.text()[sel[0] : sel[1]] if sel is not None else ""

    def setSelection(self, start: int, length: int) -> None:
        if not self._use_custom_paint():
            super().setSelection(start, length)
            return
        n = len(self.text())
        a = max(0, min(start, n))
        self._sel_anchor, self._sel_head, self._selecting = (
            a,
            max(0, min(a + length, n)),
            False,
        )
        self.update()

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if not (
            self._can_select_text() and event.button() == Qt.MouseButton.LeftButton
        ):
            super().mousePressEvent(event)
            return
        pos = self._char_at(event.position())
        shift = bool(event.modifiers() & Qt.KeyboardModifier.ShiftModifier)
        self._sel_anchor = (
            self._sel_anchor if shift and self._sel_anchor is not None else pos
        )
        self._sel_head, self._selecting = pos, True
        self.setFocus(Qt.FocusReason.MouseFocusReason)
        self.update()
        event.accept()

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if not (
            self._can_select_text()
            and self._selecting
            and event.buttons() & Qt.MouseButton.LeftButton
        ):
            super().mouseMoveEvent(event)
            return
        head = self._char_at(event.position())
        if head != self._sel_head:
            self._sel_head = head
            self.update()
        event.accept()

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if not (
            self._can_select_text()
            and self._selecting
            and event.button() == Qt.MouseButton.LeftButton
        ):
            super().mouseReleaseEvent(event)
            return
        self._sel_head, self._selecting = self._char_at(event.position()), False
        if self._selection_range() is None:
            self._sel_anchor = self._sel_head = None
        self.update()
        event.accept()

    def mouseDoubleClickEvent(self, event: QMouseEvent) -> None:
        if not (
            self._can_select_text() and event.button() == Qt.MouseButton.LeftButton
        ):
            super().mouseDoubleClickEvent(event)
            return
        self._sel_anchor, self._sel_head = _word_bounds(
            self.text(), self._char_at(event.position())
        )
        self._selecting = False
        self.setFocus(Qt.FocusReason.MouseFocusReason)
        self.update()
        event.accept()

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if (
            self._can_select_text()
            and event.matches(QKeySequence.StandardKey.Copy)
            and (sel := self._selection_range())
        ):
            QGuiApplication.clipboard().setText(self.text()[sel[0] : sel[1]])
            event.accept()
            return
        if self._can_select_text() and event.matches(
            QKeySequence.StandardKey.SelectAll
        ):
            self.setSelection(0, len(self.text()))
            event.accept()
            return
        super().keyPressEvent(event)

    def contextMenuEvent(self, event: QContextMenuEvent) -> None:
        if not self._can_select_text():
            super().contextMenuEvent(event)
            return
        menu = copying.menu_for(self)
        menu.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        menu.popup(event.globalPos())
        event.accept()

    def focusOutEvent(self, event: QFocusEvent) -> None:
        if (
            self._use_custom_paint()
            and event.reason() != Qt.FocusReason.PopupFocusReason
        ):
            self._clear_custom_selection()
        super().focusOutEvent(event)
