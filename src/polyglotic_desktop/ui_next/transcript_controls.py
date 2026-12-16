"""Controls over the painted Transcript window list."""

from collections.abc import Callable

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QPainter, QPaintEvent, QTextLine
from PySide6.QtWidgets import QHBoxLayout, QScrollBar, QWidget

from polyglotic_desktop.ui_next import style
from polyglotic_desktop.ui_next.controls import GlyphButton
from polyglotic_desktop.ui_next.line_actions import (
    LineActionKey,
    actions,
    listen_action,
    order_line_actions,
    tool_button,
)

BOOKMARK_TARGET = GlyphButton.TARGET


class TranscriptLineActions(QWidget):
    def __init__(
        self,
        parent: QWidget,
        invoke: Callable[[LineActionKey], None],
        *,
        edit: bool = False,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("transcript_window.line_actions")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        row = QHBoxLayout(self)
        row.setContentsMargins(2, 2, 2, 2)
        row.setSpacing(2)
        self.buttons: dict[LineActionKey, GlyphButton] = {}
        self._state: tuple[bool, bool, bool, bool, bool, str, str] | None = None
        keys = {LineActionKey.SAVE, LineActionKey.LISTEN, LineActionKey.COPY}
        if edit:
            keys.add(LineActionKey.EDIT)
        for key, action in order_line_actions(
            (action.key, action) for action in actions() if action.key in keys
        ):
            button = tool_button(action, self, object_prefix=self.objectName())
            button.setFocusPolicy(Qt.FocusPolicy.TabFocus)
            button.clicked.connect(lambda checked=False, key=key: invoke(key))
            row.addWidget(button)
            self.buttons[key] = button
        self.adjustSize()
        self.hide()

    def dress(self, background: str, surface: str, border: str, text: str) -> None:
        sheet = f"""
QWidget#transcript_window\\.line_actions {{ background: {background};
  border: 1px solid {border}; border-radius: 9px; }}
QToolButton {{ background: transparent; color: {text}; border: 1px solid transparent;
  border-radius: 6px; padding: 0; }}
QToolButton:hover:enabled {{ background: {surface}; }}
QToolButton:pressed:enabled {{ background: {border}; }}
QToolButton:focus {{ border-color: {text}; }}
"""
        if self.styleSheet() != sheet:
            self.setStyleSheet(sheet)
            for button in self.buttons.values():
                button.ink = (text, text, border)
        side = style.px(BOOKMARK_TARGET)
        if self.buttons[LineActionKey.SAVE].width() != side:
            for button in self.buttons.values():
                button.setFixedSize(side, side)
            self.adjustSize()

    def sync(
        self,
        *,
        saved: bool,
        can_save: bool,
        can_listen: bool,
        playing: bool,
        has_recording: bool = False,
        listen_key: str = "",
        edit_key: str = "",
    ) -> None:
        state = (
            saved,
            can_save,
            can_listen,
            playing,
            has_recording,
            listen_key,
            edit_key,
        )
        if state == self._state:
            return
        self._state = state
        for declared in actions(saved=saved, recording=has_recording):
            key = declared.key
            if (button := self.buttons.get(key)) is None:
                continue
            action = (
                listen_action(playing, recording=has_recording)
                if key is LineActionKey.LISTEN
                else declared
            )
            button.glyph = action.icon
            tip = (
                action.tooltip_for(listen_key)
                if key is LineActionKey.LISTEN and listen_key
                else action.tooltip_for(edit_key)
                if key is LineActionKey.EDIT and edit_key
                else action.tooltip
            )
            button.setToolTip(tip)
            button.setAccessibleName(action.name)
            button.setEnabled(
                {LineActionKey.SAVE: can_save, LineActionKey.LISTEN: can_listen}.get(
                    key, True
                )
            )
            button.update()


class TranscriptScrollbar(QScrollBar):
    def __init__(self, parent: QWidget, bookmark_ink: str, search_ink: str) -> None:
        super().__init__(Qt.Orientation.Vertical, parent)
        self._saved: tuple[int, ...] = ()
        self._hits: tuple[int, ...] = ()
        self._count = 0
        self._saved_ink = QColor(bookmark_ink)
        self._search_ink = QColor(search_ink)

    def set_marks(
        self, saved: tuple[int, ...], hits: tuple[int, ...], count: int
    ) -> None:
        if (saved, hits, count) != (self._saved, self._hits, self._count):
            self._saved, self._hits, self._count = saved, hits, count
            self.setProperty("savedMarks", saved)
            self.update()

    def paintEvent(self, event: QPaintEvent) -> None:
        super().paintEvent(event)
        if not (self._saved or self._hits):
            return
        painter = QPainter(self)
        scale = max(0, self.height() - 3) / max(1, self._count - 1)
        for positions, ink in (
            (self._hits, self._search_ink),
            (self._saved, self._saved_ink),
        ):
            for y in {round(position * scale) for position in positions}:
                painter.fillRect(self.width() - 3, y, 3, 3, ink)
        painter.end()


def heading_dot_x(text_line: QTextLine, index: int) -> float:
    """Horizontal offset of a heading's source colour dot in `text_line`."""
    found: object = text_line.cursorToX(index)
    return float(found[0] if isinstance(found, tuple) else found)  # type: ignore[arg-type]


def paint_heading_dot(
    painter: QPainter, x: float, top: float, height: float, color: QColor
) -> None:
    """Paint the small circular source colour dot beside a heading's source name."""
    side = max(5.0, height * 0.45)
    painter.save()
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(color)
    painter.drawEllipse(QRectF(x, top + (height - side) / 2.0, side, side))
    painter.restore()
