"""Nonblocking word choices for a caption window with a shared session."""

from __future__ import annotations

from typing import TYPE_CHECKING

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QMenu, QWidget
from shiboken6 import isValid

from polyglotic_desktop.core.shared import WordStatus
from polyglotic_desktop.ui_next.caption import word_actions as wa
from polyglotic_desktop.ui_next.caption.gestures import Motion
from polyglotic_desktop.ui_next.caption.view_menu import menu_style
from polyglotic_desktop.ui_next.kit.list_keys import is_undo_key
from polyglotic_desktop.ui_next.kit.toast import hide_toast
from polyglotic_desktop.ui_next.render.caption_selection import held_rects
from polyglotic_desktop.ui_next.views.caption_word_target import (
    CaptionWordTarget,
    caption_selection,
    caption_word,
)
from polyglotic_desktop.ui_next.views.word_actions import WordActions

if TYPE_CHECKING:
    from PySide6.QtCore import QPoint
    from PySide6.QtGui import QKeyEvent, QMouseEvent

    from polyglotic_desktop.ui_next.caption_window import CaptionWindow as _Window


def _tr(text: str) -> str:
    return QApplication.translate("CaptionWindow", text)


def _available(window: _Window, actions: WordActions) -> bool:
    assert isinstance(window, QWidget)
    return (
        window.word_actions is actions
        and window.learner is actions.learner
        and not window.locked
        and not window._closing
        and window.isVisible()
        and window.isEnabled()
        and window._gestures.state is Motion.IDLE
        and not window._pressed()
    )


def _popup(window: _Window, target: CaptionWordTarget, menu: QMenu, at: QPoint) -> None:
    def choose(status: WordStatus) -> None:
        if not isValid(window):
            return
        if not _available(window, target.actions) or not target.mark(
            window.view, window.held.selection, status
        ):
            assert isinstance(window, QWidget)
            wa.declined(window, at)

    known, unknown = wa.add_marks(menu, target.count)
    known.triggered.connect(lambda: choose(WordStatus.KNOWN))
    unknown.triggered.connect(lambda: choose(WordStatus.NEW))
    menu.setStyleSheet(menu_style(window.look.background))
    menu.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
    menu.popup(at)


def _held_menu(window: _Window, actions: WordActions, at: QPoint) -> bool:
    held = window.held
    if held.selection is None:
        return False
    painted = (line for line, _, _ in window.canvas.placed)
    target = caption_selection(actions, window.view, painted, held.selection)
    if target is None:
        return False
    assert isinstance(window, QWidget)
    menu = QMenu(window)
    copy = menu.addAction(_tr("Copy"))
    copy.triggered.connect(lambda: held.copy(at))
    menu.setDefaultAction(copy)

    # Esc and clicks inside this popup belong to the menu. Resume watching
    # only if the window still holds a selection when it closes.
    app = QApplication.instance()
    if app is not None and held.watching:
        app.removeEventFilter(held)

        def resume() -> None:
            if isValid(held) and held.watching:
                app.installEventFilter(held)

        menu.aboutToHide.connect(resume)
    _popup(window, target, menu, at)
    return True


def press(window: _Window, actions: WordActions, event: QMouseEvent) -> bool:
    """Decline to the usual held copy or line menu for every other hit."""
    if not _available(window, actions) or QApplication.activePopupWidget() is not None:
        return False
    assert isinstance(window, QWidget)
    pos = event.position()
    if window.childAt(pos.toPoint()) is not None:
        return False
    at = event.globalPosition().toPoint()
    hit = window._pointer.pointer_hit(pos)
    if window.held.selection is not None:
        return (
            not hit.edges
            and hit.divider is None
            and window._interactions.on_held(pos)
            and _held_menu(window, actions, at)
        )
    if hit.character is None:
        return False
    line, row, origin, index = hit.character
    if not wa.row_contains_hit(row, origin, index, hit.canvas_pos):
        return False
    target = caption_word(actions, window.view, line, row.index, index)
    if target is None:
        return False
    return wa.toggle_word_feedback(
        actions,
        target.words,
        (line, row.index, index),
        window.view.fallbacks,
        window._mark_feedback,
    )


def _focused(window: _Window, actions: WordActions) -> bool:
    return (
        QApplication.focusWidget() is window
        and QApplication.activePopupWidget() is None
        and _available(window, actions)
        and not window.keyboard_bar_open
        and window._interactions.visible_save_strip() is None
    )


def keyboard_menu(window: _Window, actions: WordActions) -> bool:
    """Only a held range has a keyboard location. Never guess from the mouse."""
    held = window.held.selection
    if held is None or not _focused(window, actions):
        return False
    canvas = window.canvas
    for rect in held_rects(canvas.placed, held):
        center = rect.center().toPoint()
        if center.y() >= canvas.clear_top and canvas.rect().contains(center):
            return _held_menu(window, actions, canvas.mapToGlobal(center))
    return False


def key_press(window: _Window, actions: WordActions, event: QKeyEvent) -> bool:
    if is_undo_key(event) and _focused(window, actions):
        if window._line_bookmarks.undo():
            hide_toast()
            return True
        if actions.undo():
            window._mark_feedback.dismiss_undo()
            return True
        return False
    if not event.isAutoRepeat() and (event.key(), event.modifiers()) in (
        (Qt.Key.Key_Menu, Qt.KeyboardModifier.NoModifier),
        (Qt.Key.Key_F10, Qt.KeyboardModifier.ShiftModifier),
    ):
        return keyboard_menu(window, actions)
    return False
