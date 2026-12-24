"""Keyboard, wheel, event-filter, and copy-notice controller for `CaptionWindow`."""

from __future__ import annotations

from typing import TYPE_CHECKING

from PySide6.QtCore import QEvent, Qt
from PySide6.QtGui import QContextMenuEvent, QKeyEvent, QWheelEvent
from PySide6.QtWidgets import QApplication

from polyglotic_desktop.core.listening.line_keys import LineKey
from polyglotic_desktop.core.listening.window_actions import WindowAction
from polyglotic_desktop.os_words import on_a_mac
from polyglotic_desktop.ui_next import canvas_host
from polyglotic_desktop.ui_next.caption import gestures
from polyglotic_desktop.ui_next.caption_copy import handle_caption_copy_key
from polyglotic_desktop.ui_next.kit.copying import copy_focus_is_ours

if TYPE_CHECKING:
    from PySide6.QtCore import QObject

    from polyglotic_desktop.ui_next.caption_window import CaptionWindow


def _tr(text: str) -> str:
    return QApplication.translate("CaptionWindow", text)


def _trn(text: str, n: int) -> str:
    """A count's text in the language's form for `n`."""
    return QApplication.translate("CaptionWindow", text, None, n)


class KeysController:
    """Owns copy-notice duration and keyboard/wheel dispatch for one window."""

    def __init__(self, window: CaptionWindow, *, copied_sec: float = 1.5) -> None:
        self.window = window
        self._copied_sec = copied_sec

    def copy_notice(self, count: int) -> None:
        """Show a short toast reporting how many captions were copied."""
        text = (
            _tr("Nothing to copy yet")
            if not count
            else _trn("Copied %Ln caption(s)", count)
        )
        self.window.show_notice_in_window(text, self._copied_sec)

    def context_menu(self, event: QContextMenuEvent) -> bool:
        """Handle context menu requests; return True if handled or suppressed."""
        w = self.window
        if (
            event.reason() == QContextMenuEvent.Reason.Mouse
            and w._pointer.consume_right_press()
        ):
            event.accept()
            return True
        if (
            w.word_actions is not None
            and event.reason() == QContextMenuEvent.Reason.Keyboard
        ):
            from polyglotic_desktop.ui_next.caption.mark_menu import keyboard_menu

            if keyboard_menu(w, w.word_actions):
                event.accept()
                return True
        return False

    def key_press(self, event: QKeyEvent) -> bool:
        """Handle window shortcuts, line actions, Save Strip keys, and navigation."""
        w = self.window
        line_action = w.local_keys.line_action(w, event)
        if not w.locked:
            window_action = w.local_keys.window_action(w, event)
            if window_action is WindowAction.SIDE_PANEL:
                w.transcript_wanted.emit()
                event.accept()
                return True
            if window_action is WindowAction.OPEN:
                w.saved_sentences_wanted.emit()
                event.accept()
                return True
            if self.perform_line_key(line_action):
                event.accept()
                return True
            active_key = (
                w._pointer.hovered_line
                if w._pointer.hovered_line is not None
                else w._interactions.clicked_line
            )
            if (
                active_key is not None
                and line_action is None
                and not event.isAutoRepeat()
                and bool(w.local_keys.line_key_label(LineKey.SAVE))
            ):
                from polyglotic_desktop.ui_next.save_strip_hosts import (
                    handle_save_hotkey,
                )

                if handle_save_hotkey(
                    event.key(),
                    event.modifiers(),
                    on_quick_save=lambda: False,
                    on_open_strip=lambda: w.open_save_strip(active_key) is not None,
                ):
                    event.accept()
                    return True
        if handle_caption_copy_key(
            w,
            event,
            has_selection=w.held.selection is not None,
            copy_selection=lambda: w.held.copy(None),
            copy_line=line_action is LineKey.COPY and not w.locked,
            view=w.view,
            hovered_line=w._pointer.hovered_line,
            clicked_line=w._interactions.clicked_line,
        ):
            event.accept()
            return True
        if (strip := w._interactions.visible_save_strip()) is not None and (
            event.key() in (Qt.Key.Key_Escape, Qt.Key.Key_Return, Qt.Key.Key_Enter)
            or (
                bool(event.modifiers() & Qt.KeyboardModifier.ShiftModifier)
                and event.key() in (Qt.Key.Key_Left, Qt.Key.Key_Right)
            )
        ):
            strip.keyPressEvent(event)
            if event.isAccepted():
                return True
        if w.word_actions is not None and not w.locked:
            from polyglotic_desktop.ui_next.caption.mark_menu import (
                key_press as mark_key,
            )

            if mark_key(w, w.word_actions, event):
                event.accept()
                return True
        if event.key() == Qt.Key.Key_Escape:
            w._interactions.clicked_line = None
        return w._scroll.navigation_key(event)

    def perform_line_key(self, action: LineKey | None) -> bool:
        """Execute one line-scoped keyboard shortcut on the hovered or clicked line."""
        w = self.window
        if action is LineKey.SHOW_IN_TRANSCRIPT and w._pointer.hovered_line is not None:
            w._interactions.show_hovered_line_in_transcript()
            return True
        key = (
            w._pointer.hovered_line
            if w._pointer.hovered_line is not None
            else w._interactions.clicked_line
        )
        if key is None:
            return False
        if action is LineKey.SAVE:
            w.save_line(key)
            w._interactions.repaint_line_keys(key)
        elif action is LineKey.EDIT:
            return w._interactions.edit_line(key)
        elif action is LineKey.LISTEN:
            line = w._interactions.line_by_key(key)
            if line is None or w.line_speaker is None:
                return False
            w.line_speaker.listen_line(
                line, w._saved_occurrences, over=w, line_for=w.line_for
            )
        else:
            return False
        return True

    def event_filter(self, watched: QObject, event: QEvent) -> bool | None:
        """Filter scroll-bar, hover-pill, and copy events; return None to delegate."""
        w = self.window
        if watched is getattr(w, "scroll_bar", None):
            kind = event.type()
            if isinstance(event, QWheelEvent):
                return gestures.wheel_zoom(
                    event, w._settings.step_text_sizes, meta=on_a_mac()
                )
            if isinstance(event, QKeyEvent) and kind == QEvent.Type.KeyPress:
                return w._scroll.navigation_key(event)
            if kind == QEvent.Type.Enter:
                w._watch.target = gestures.Hover.BAR
                w._interactions.unhover()
                w._scroll.reveal_scroll_bar()
            elif kind == QEvent.Type.Leave:
                if w._watch.target is gestures.Hover.BAR:
                    w._watch.target = gestures.Hover.CONTENT
                w._scroll.schedule_bar_idle()
            return None
        if (
            watched is getattr(w, "line_actions", None)
            and event.type() == QEvent.Type.Enter
        ):
            w._watch.target = gestures.Hover.ACTIONS
            w._interactions.unhover_word()
            w._scroll.hover_hold.hold()
            w._interactions.draw_line_action_glyphs()
            return False
        if (
            event.type() == QEvent.Type.KeyPress
            and isinstance(event, QKeyEvent)
            and w.held.selection is None
            and w._pointer.hovered_line is not None
            and not w.locked
            and w.local_keys.line_action(w, event) is LineKey.COPY
            and copy_focus_is_ours()
            and not (w.card is not None and w.card.pinned)
        ):
            return w.copy_hovered_line()
        return None

    def wheel_event(self, event: QWheelEvent, *, meta: bool) -> None:
        """Handle Ctrl/Cmd+wheel zoom or caption scrollback wheel events."""
        w = self.window
        if canvas_host.handle_wheel_event(
            event,
            w._settings.step_text_sizes,
            w._scroll.wheel_scroll,
            meta_zoom=meta,
            allow_scroll=not w.locked,
            scroll_span="caption_window.scroll_step",
        ):
            w._scroll.reveal_scroll_bar()
