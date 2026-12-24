"""A History tile's own actions - inline title rename plus trailing open, keep
and delete icon buttons on the hovered or focused session tile."""

from __future__ import annotations

from collections.abc import Callable
from itertools import pairwise

from PySide6.QtCore import QRectF, Qt, Signal
from PySide6.QtGui import QColor, QKeyEvent, QKeySequence, QPainter, QPaintEvent
from PySide6.QtWidgets import QApplication, QHBoxLayout, QWidget

from polyglotic_desktop.ui_next.kit import glyphs, style
from polyglotic_desktop.ui_next.kit.controls import GlyphButton
from polyglotic_desktop.ui_next.kit.dictation_key import key_words
from polyglotic_desktop.ui_next.kit.form import fill, named
from polyglotic_desktop.ui_next.kit.glyphs import Glyph
from polyglotic_desktop.ui_next.kit.line_actions import attach_icon_tooltip, key_tooltip
from polyglotic_desktop.ui_next.views.history_tiles import TILE_ACTION_GAP_PX


def _tr(text: str) -> str:
    return QApplication.translate("HistoryPage", text)


class _TileActionButton(GlyphButton):
    """Icon button supporting Tab, Enter/Space, Left/Right stepping, and Escape."""

    escape_pressed = Signal()
    step_pressed = Signal(int)

    def __init__(self, glyph: Glyph, name: str, parent: QWidget, key: str = "") -> None:
        super().__init__(glyph, parent)
        self._inline_edit = glyph is Glyph.EDIT
        if self._inline_edit:
            self.setProperty("inlineEdit", True)
        self.setToolTip(key_tooltip(name, key))
        self.setAccessibleName(name)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        attach_icon_tooltip(self)

    def paintEvent(self, event: QPaintEvent) -> None:
        if not self._inline_edit:
            super().paintEvent(event)
            return
        super(GlyphButton, self).paintEvent(event)
        theme = style.current()
        active = self.underMouse() or self.hasFocus() or self.isDown()
        role = (
            "TEXT_FAINT" if not self.isEnabled() else "TEXT" if active else "TEXT_DIM"
        )
        color = QColor(theme[role])
        if role != "TEXT":
            color.setAlphaF(0.45 if role == "TEXT_FAINT" else 0.78)
        side = style.px(self.GLYPH)
        box = QRectF(0, 0, side, side)
        box.moveCenter(QRectF(self.rect()).center())
        painter = QPainter(self)
        glyphs.paint(painter, self.glyph, box, color)
        painter.end()

    def keyPressEvent(self, event: QKeyEvent) -> None:
        k = event.key()
        if k in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.click()
        elif k == Qt.Key.Key_Escape:
            self.escape_pressed.emit()
        elif k in (Qt.Key.Key_Left, Qt.Key.Key_Right):
            self.step_pressed.emit(-1 if k == Qt.Key.Key_Left else 1)
        else:
            super().keyPressEvent(event)
            return
        event.accept()


class HistoryTileActions(QWidget):
    """Trailing action strip (open, keep, collection, delete) plus inline rename."""

    escape_pressed = Signal()

    def __init__(
        self,
        parent: QWidget,
        *,
        on_open: Callable[[str], None],
        on_rename: Callable[[str], None],
        on_keep: Callable[[str], None],
        on_delete: Callable[[str], None],
        on_collection: Callable[[str], None] | None = None,
    ) -> None:
        super().__init__(parent)
        named(self, "history.tile_actions")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.session_id: str | None = None
        self._tile_bg: str | None = None
        self._on_collection = on_collection
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(TILE_ACTION_GAP_PX.value)
        del_key = QKeySequence(Qt.Key.Key_Delete).toString(
            QKeySequence.SequenceFormat.NativeText
        )
        # Rename sits beside the rendered title text on the viewport.
        self.rename_button = _TileActionButton(
            Glyph.EDIT, _tr("Rename"), parent, key_words("f2")
        )
        self.open_button = _TileActionButton(
            Glyph.SHOW_IN_TRANSCRIPT, _tr("Open"), self, key_words("enter")
        )
        self.keep_button = _TileActionButton(Glyph.PIN, _tr("Keep"), self)
        self.collection_button = _TileActionButton(
            Glyph.PLUS, _tr("Add to collection"), self
        )
        self.delete_button = _TileActionButton(
            Glyph.DELETE, _tr("Delete"), self, del_key
        )
        self.trailing_buttons = (
            self.open_button,
            self.keep_button,
            self.collection_button,
            self.delete_button,
        )
        self.buttons = (self.rename_button, *self.trailing_buttons)
        names = ("rename", "open", "keep", "collection", "delete")
        slots: tuple[Callable[[], None], ...] = (
            lambda: self._invoke(on_rename),
            lambda: self._invoke(on_open),
            lambda: self._invoke(on_keep),
            self._invoke_collection,
            lambda: self._invoke(on_delete),
        )
        for btn, name, slot in zip(self.buttons, names, slots, strict=True):
            btn.setObjectName(f"history.tile.{name}")
            btn.clicked.connect(slot)
            btn.escape_pressed.connect(self.escape_pressed.emit)
            btn.step_pressed.connect(self._step_focus)
        self.rename_button.hide()
        self.keep_button.setCheckable(True)
        self.collection_button.setVisible(on_collection is not None)
        fill(row, *self.trailing_buttons)
        for a, b in pairwise(self.buttons):
            QWidget.setTabOrder(a, b)
        self.hide()

    def _invoke(self, action: Callable[[str], None]) -> None:
        if self.session_id is not None:
            action(self.session_id)

    def _invoke_collection(self) -> None:
        if self.session_id is not None and self._on_collection is not None:
            self._on_collection(self.session_id)

    def set_on_collection(self, handler: Callable[[str], None] | None) -> None:
        self._on_collection = handler
        self.collection_button.setVisible(handler is not None)
        self.adjustSize()

    def _step_focus(self, delta: int) -> None:
        visible = [b for b in self.buttons if b.isVisible()]
        if not visible:
            return
        reason = (
            Qt.FocusReason.TabFocusReason
            if delta > 0
            else Qt.FocusReason.BacktabFocusReason
        )
        focused = next((b for b in visible if b.hasFocus()), None)
        visible[
            0 if focused is None else (visible.index(focused) + delta) % len(visible)
        ].setFocus(reason)

    def has_child_focus(self) -> bool:
        return any(b.hasFocus() for b in self.buttons)

    def dress(self, tile_bg: str) -> None:
        if self._tile_bg == tile_bg:
            return
        self._tile_bg = tile_bg
        self.setStyleSheet(
            f"QWidget#history\\.tile_actions {{ background: {tile_bg}; }}"
        )
        self.rename_button.adjustSize()
        self.adjustSize()

    def set_rename_key(self, key: str) -> None:
        self.rename_button.setToolTip(key_tooltip(_tr("Rename"), key))

    def sync(self, session_id: str, *, can_keep: bool, kept: bool = False) -> None:
        self.session_id = session_id
        self.keep_button.setVisible(can_keep)
        self.collection_button.setVisible(self._on_collection is not None)
        self.keep_button.setChecked(kept)
        tip, spoken = (
            (_tr("Kept — click to unpin"), _tr("Unpin"))
            if kept
            else (_tr("Keep"), _tr("Keep"))
        )
        self.keep_button.setToolTip(tip)
        self.keep_button.setAccessibleName(spoken)
        self.rename_button.adjustSize()
        self.adjustSize()
