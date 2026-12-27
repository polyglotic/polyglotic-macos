"""Shared line controls. Each surface places the pill and supplies its actions."""

from collections.abc import Callable, Iterator

from PySide6.QtCore import QEvent, QPointF, QSize, Qt
from PySide6.QtGui import QCursor, QHideEvent, QHoverEvent, QMoveEvent, QShowEvent
from PySide6.QtWidgets import QApplication, QHBoxLayout, QToolButton, QWidget
from shiboken6 import isValid

from polyglotic_desktop.core.listening.line_keys import LineKey
from polyglotic_desktop.ui_next.kit import style
from polyglotic_desktop.ui_next.kit.controls import GlyphButton
from polyglotic_desktop.ui_next.kit.glyphs import Glyph, icon
from polyglotic_desktop.ui_next.kit.line_actions import (
    CANONICAL_LINE_ACTION_ORDER,
    LineAction,
    LineActionKey,
    LocalKeys,
    actions,
    by_key,
    listen_action,
    tool_button,
)

BOOKMARK_TARGET = GlyphButton.TARGET


class _OverlayButton(QToolButton):
    """The caption panel supplies its own ink, including disabled icons."""

    glyph: Glyph

    def set_glyph(self, glyph: Glyph, text: str, disabled: str, side: int) -> None:
        self.glyph = glyph
        self.setIcon(icon(glyph, text, side, disabled=disabled))
        self.setIconSize(QSize(side, side))


class LineActionPill(QWidget):
    def __init__(
        self,
        parent: QWidget,
        invoke: Callable[[LineActionKey], object],
        *,
        edit: bool = False,
        overlay: bool = False,
        margin: int = 2,
    ) -> None:
        super().__init__(parent)
        self.setObjectName(
            "caption_window.line_actions"
            if overlay
            else "transcript_window.line_actions"
        )
        self.setMouseTracking(overlay)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        row = QHBoxLayout(self)
        row.setContentsMargins(*(margin,) * 4)
        row.setSpacing(2)
        self.buttons: dict[LineActionKey, GlyphButton | _OverlayButton] = {}
        self._state: tuple[bool, bool, bool, bool, bool, str, str] | None = None
        declared = actions()
        for key in CANONICAL_LINE_ACTION_ORDER:
            if key is LineActionKey.EDIT and not edit:
                continue
            button: GlyphButton | _OverlayButton
            if overlay:
                button = _OverlayButton(self)
                button.setObjectName(f"{self.objectName()}.{key.value}")
                button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
                button.setMouseTracking(True)
                button.setCursor(Qt.CursorShape.PointingHandCursor)
            else:
                button = tool_button(
                    by_key(declared, key), self, object_prefix=self.objectName()
                )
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
                assert isinstance(button, GlyphButton)
                button.ink = (text, text, border)
        side = style.px(BOOKMARK_TARGET)
        if self.buttons[LineActionKey.SAVE].width() != side:
            for button in self.buttons.values():
                button.setFixedSize(side, side)
            self.adjustSize()

    def _label(
        self,
        saved: bool,
        listen: LineAction,
        shortcuts: dict[LineActionKey, str],
    ) -> Iterator[tuple[GlyphButton | _OverlayButton, LineAction]]:
        declared = actions(saved=saved)
        for key, button in self.buttons.items():
            action = listen if key is LineActionKey.LISTEN else by_key(declared, key)
            tip = (
                action.tooltip_for(shortcuts[key])
                if key in shortcuts
                else action.tooltip
            )
            button.setToolTip(tip)
            button.setAccessibleName(action.name)
            yield button, action

    def sync_overlay(
        self,
        saved: bool,
        listen: LineAction,
        keys: LocalKeys,
        *,
        text: str,
        disabled: str,
        side: int,
        button_side: int,
    ) -> None:
        shortcuts = {
            key: keys.line_key_label(LineKey(key.value)) for key in self.buttons
        }
        for button, action in self._label(saved, listen, shortcuts):
            assert isinstance(button, _OverlayButton)
            button.set_glyph(action.icon, text, disabled, side)
            button.setFixedSize(button_side, button_side)
        self.adjustSize()
        if layout := self.layout():
            layout.activate()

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
        shortcuts = {}
        if listen_key:
            shortcuts[LineActionKey.LISTEN] = listen_key
        if edit_key:
            shortcuts[LineActionKey.EDIT] = edit_key
        listen = listen_action(playing, recording=has_recording)
        for button, action in self._label(saved, listen, shortcuts):
            assert isinstance(button, GlyphButton)
            button.glyph = action.icon
            button.setEnabled(
                {LineActionKey.SAVE: can_save, LineActionKey.LISTEN: can_listen}.get(
                    action.key, True
                )
            )
            button.update()

    def reset_button_hover(self, *, only_stale: bool = False) -> None:
        """Clear stuck hover/pressed state on reused action buttons."""
        if not isValid(self) or QApplication.instance() is None:
            return
        cursor_pos = QCursor.pos() if only_stale else None
        buttons_held = bool(QApplication.mouseButtons())
        for button in self.buttons.values():
            if not isValid(button):
                continue
            if only_stale and self.isVisible() and button.isVisible():
                assert cursor_pos is not None
                if button.rect().contains(button.mapFromGlobal(cursor_pos)):
                    continue
            under = button.testAttribute(Qt.WidgetAttribute.WA_UnderMouse)
            down = button.isDown()
            if not under and not down:
                continue
            button.setAttribute(Qt.WidgetAttribute.WA_UnderMouse, False)
            if down and not buttons_held:
                button.setDown(False)
            QApplication.sendEvent(
                button,
                QHoverEvent(
                    QEvent.Type.HoverLeave,
                    QPointF(-1.0, -1.0),
                    QPointF(-1.0, -1.0),
                    QPointF(-1.0, -1.0),
                ),
            )
            QApplication.sendEvent(button, QEvent(QEvent.Type.Leave))
            button.update()

    def hideEvent(self, event: QHideEvent) -> None:
        self.reset_button_hover()
        super().hideEvent(event)

    def leaveEvent(self, event: QEvent) -> None:
        self.reset_button_hover()
        super().leaveEvent(event)

    def showEvent(self, event: QShowEvent) -> None:
        super().showEvent(event)
        self.reset_button_hover(only_stale=True)

    def moveEvent(self, event: QMoveEvent) -> None:
        super().moveEvent(event)
        self.reset_button_hover(only_stale=True)
