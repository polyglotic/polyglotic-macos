"""A History tile's own actions - inline title rename plus trailing open, keep
and delete icon buttons on the hovered or focused session tile (polyglotic-hq
2882, DECISIONS #386). The inline rename pencil sits directly beside the title
text on the tile's viewport; open, keep and delete sit in the trailing cluster."""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import QRectF, Qt, Signal
from PySide6.QtGui import QColor, QKeyEvent, QKeySequence, QPainter, QPaintEvent
from PySide6.QtWidgets import QApplication, QHBoxLayout, QWidget

from polyglotic_desktop.ui_next import glyphs, style
from polyglotic_desktop.ui_next.controls import GlyphButton
from polyglotic_desktop.ui_next.dictation_key import key_words
from polyglotic_desktop.ui_next.glyphs import Glyph
from polyglotic_desktop.ui_next.line_actions import attach_icon_tooltip, key_tooltip
from polyglotic_desktop.ui_next.views.history_tiles import TILE_ACTION_GAP_PX


def _tr(text: str) -> str:
    return QApplication.translate("HistoryPage", text)


class _TileActionButton(GlyphButton):
    """An icon button reachable by Tab, pressed by Enter or Space; Left and
    Right step along the row, Escape goes back to the list."""

    escape_pressed = Signal()
    step_pressed = Signal(int)

    def __init__(
        self,
        glyph: Glyph,
        name: str,
        parent: QWidget,
        *,
        key: str = "",
        inline_edit: bool = False,
    ) -> None:
        super().__init__(glyph, parent)
        self._inline_edit = inline_edit
        if inline_edit:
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
        if not self.isEnabled():
            color = QColor(theme["TEXT_FAINT"])
            color.setAlphaF(0.45)
        elif active:
            color = QColor(theme["TEXT"])
        else:
            color = QColor(theme["TEXT_DIM"])
            color.setAlphaF(0.78)
        side = style.px(self.GLYPH)
        box = QRectF(0, 0, side, side)
        box.moveCenter(QRectF(self.rect()).center())
        painter = QPainter(self)
        glyphs.paint(painter, self.glyph, box, color)
        painter.end()

    def keyPressEvent(self, event: QKeyEvent) -> None:
        key = event.key()
        if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.click()
            event.accept()
            return
        if key == Qt.Key.Key_Escape:
            self.escape_pressed.emit()
            event.accept()
            return
        if key in (Qt.Key.Key_Left, Qt.Key.Key_Right):
            self.step_pressed.emit(-1 if key == Qt.Key.Key_Left else 1)
            event.accept()
            return
        super().keyPressEvent(event)


class HistoryTileActions(QWidget):
    """Trailing action strip (open, keep, delete) plus inline title rename pencil."""

    escape_pressed = Signal()

    def __init__(
        self,
        parent: QWidget,
        *,
        on_open: Callable[[str], None],
        on_rename: Callable[[str], None],
        on_keep: Callable[[str], None],
        on_delete: Callable[[str], None],
    ) -> None:
        super().__init__(parent)
        self.setObjectName("history.tile_actions")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.session_id: str | None = None
        self._tile_bg: str | None = None

        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(TILE_ACTION_GAP_PX.value)

        delete_key = QKeySequence(Qt.Key.Key_Delete).toString(
            QKeySequence.SequenceFormat.NativeText
        )
        # Placed directly beside the rendered title text on the viewport (not detached
        # in the trailing cluster) so inline rename sits right next to the title.
        self.rename_button = _TileActionButton(
            Glyph.EDIT,
            _tr("Rename"),
            parent,
            key=key_words("f2"),
            inline_edit=True,
        )
        self.rename_button.setObjectName("history.tile.rename")
        self.rename_button.clicked.connect(lambda: self._invoke(on_rename))
        self.rename_button.hide()

        self.open_button = _TileActionButton(
            Glyph.SHOW_IN_TRANSCRIPT, _tr("Open"), self, key=key_words("enter")
        )
        self.open_button.setObjectName("history.tile.open")
        self.open_button.clicked.connect(lambda: self._invoke(on_open))

        self.keep_button = _TileActionButton(Glyph.PIN, _tr("Keep"), self)
        self.keep_button.setObjectName("history.tile.keep")
        self.keep_button.setCheckable(True)
        self.keep_button.clicked.connect(lambda: self._invoke(on_keep))

        self.delete_button = _TileActionButton(
            Glyph.DELETE, _tr("Delete"), self, key=delete_key
        )
        self.delete_button.setObjectName("history.tile.delete")
        self.delete_button.clicked.connect(lambda: self._invoke(on_delete))

        self.trailing_buttons: tuple[_TileActionButton, ...] = (
            self.open_button,
            self.keep_button,
            self.delete_button,
        )
        self.buttons: tuple[_TileActionButton, ...] = (
            self.rename_button,
            *self.trailing_buttons,
        )
        for button in self.buttons:
            button.escape_pressed.connect(self.escape_pressed.emit)
            button.step_pressed.connect(self._step_focus)
        for button in self.trailing_buttons:
            row.addWidget(button)
        for first, second in zip(self.buttons, self.buttons[1:], strict=False):
            QWidget.setTabOrder(first, second)
        self.hide()

    def _invoke(self, action: Callable[[str], None]) -> None:
        if self.session_id is not None:
            action(self.session_id)

    def _step_focus(self, delta: int) -> None:
        visible = [button for button in self.buttons if button.isVisible()]
        if not visible:
            return
        focused = next((b for b in visible if b.hasFocus()), None)
        reason = (
            Qt.FocusReason.TabFocusReason
            if delta > 0
            else Qt.FocusReason.BacktabFocusReason
        )
        if focused is None:
            visible[0].setFocus(reason)
            return
        target = visible[(visible.index(focused) + delta) % len(visible)]
        target.setFocus(reason)

    def has_child_focus(self) -> bool:
        return any(button.hasFocus() for button in self.buttons)

    def dress(self, tile_bg: str) -> None:
        """Match the row to the tile and inherit button faces from the window."""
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
        self.keep_button.setChecked(kept)
        if kept:
            self.keep_button.setToolTip(_tr("Kept — click to unpin"))
            self.keep_button.setAccessibleName(_tr("Unpin"))
        else:
            self.keep_button.setToolTip(_tr("Keep"))
            self.keep_button.setAccessibleName(_tr("Keep"))
        self.rename_button.adjustSize()
        self.adjustSize()
