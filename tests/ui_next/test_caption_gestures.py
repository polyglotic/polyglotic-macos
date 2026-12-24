"""The same press owns the pointer until release on both reading surfaces."""

from types import SimpleNamespace
from unittest.mock import MagicMock

from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
from PySide6.QtWidgets import QApplication
from tests.ui_next.test_lookup_card import (
    card,
    find,
    keys,
    mouse,
    problem,
    window,
    windows,
)
from tests.ui_next.test_transcript_lookup import both, listed
from tests.ui_next.test_transcript_lookup import find as transcript_word

from polyglotic_desktop.ui_next.caption import window_pointer
from polyglotic_desktop.ui_next.caption.gestures import (
    Gestures,
    Hover,
    Motion,
    PinPending,
    RangeSelect,
)
from polyglotic_desktop.ui_next.caption.pointer_state import _Drag
from polyglotic_desktop.ui_next.caption_windows import CaptionWindows
from polyglotic_desktop.ui_next.transcripts import Transcripts
from polyglotic_desktop.ui_next.views.placement import Edge

__all__ = ["both", "keys", "problem", "windows"]


def test_threshold_counts_both_axes_and_a_range_cannot_revert_to_a_click() -> None:
    gesture = Gestures[int]()
    assert gesture.state is Motion.IDLE
    gesture.press(QPointF(20, 20), 7)
    assert gesture.extend(QPointF(17, 26), 10) is None
    assert isinstance(gesture.state, PinPending)
    selection = gesture.extend(QPointF(17, 27), 10)
    assert isinstance(selection, RangeSelect) and selection.anchor == 7
    assert gesture.extend(QPointF(20, 20), 10) is selection
    assert gesture.end_selection() is selection
    assert gesture.state is Motion.IDLE


def test_window_move_resize_and_word_press_have_one_owner(
    windows: CaptionWindows,
) -> None:
    shown = window(windows)
    _, at = find(shown, "电脑")
    gesture = shown._gestures
    for pos, edges in (
        (QPointF(shown.width() - 40, at.y()), Edge.NONE),
        (QPointF(shown.width() - 1, at.y()), Edge.RIGHT),
    ):
        mouse(shown, "press", pos)
        drag = gesture.state
        assert isinstance(drag, _Drag) and drag.edges == edges
        assert shown._selecting is None
        mouse(shown, "release", pos)
        assert gesture.state is Motion.IDLE
    mouse(shown, "press", at)
    assert isinstance(gesture.state, PinPending) and shown._drag is None
    mouse(shown, "release", at)
    assert gesture.state is Motion.IDLE and card(windows).pinned


def test_drag_back_to_the_press_never_pins_the_caption(windows: CaptionWindows) -> None:
    shown = window(windows)
    _, at = find(shown, "电脑")
    mouse(shown, "press", at)
    mouse(shown, "move", at + QPointF(QApplication.startDragDistance(), 0))
    assert isinstance(shown._gestures.state, RangeSelect)
    mouse(shown, "move", at)
    mouse(shown, "release", at)
    assert shown._gestures.state is Motion.IDLE
    assert shown.held.text() == "电"
    assert not card(windows).pinned


def test_leave_lock_and_move_recover_word_hover_without_enter(
    windows: CaptionWindows,
) -> None:
    shown = window(windows)
    word, at = find(shown, "电脑")
    mouse(shown, "move", at, held=False)
    assert shown.canvas.hovered == word
    QApplication.sendEvent(shown, QEvent(QEvent.Type.Leave))
    assert shown.canvas.hovered is None and not shown._still_over.isActive()
    assert shown._watch.target is Hover.LEFT
    shown.set_locked(True)
    mouse(shown, "move", at, held=False)
    assert not shown.hovered and shown.canvas.hovered is None
    shown.set_locked(False)
    shown.canvas.repaint()
    word, at = find(shown, "电脑")
    mouse(shown, "move", at, held=False)
    assert shown.hovered and shown._still_over.isActive()
    assert shown._watch.target is Hover.CONTENT
    assert shown.canvas.hovered == word


def test_transcript_thumb_and_range_releases_do_not_pin(
    both: tuple[CaptionWindows, Transcripts],
) -> None:
    windows, transcripts = both
    shown = listed(transcripts)
    shown.bar.setSliderDown(True)
    assert shown._input.gestures.state is Motion.SCROLLING
    mouse(shown, "move", transcript_word(shown, "电脑")[1], held=False)
    assert shown.hovered is None
    shown.bar.setSliderDown(False)
    assert shown._input.gestures.state is Motion.IDLE
    _, at = transcript_word(shown, "电脑")
    mouse(shown, "press", at)
    assert isinstance(shown._input.gestures.state, PinPending)
    end = at + QPointF(35, 0)
    mouse(shown, "move", end)
    assert isinstance(shown._input.gestures.state, RangeSelect)
    mouse(shown, "release", end)
    assert shown._input.gestures.state is Motion.IDLE
    assert shown.selectedText().startswith("电脑")
    assert not card(windows).pinned


def test_lock_and_hide_clear_active_drag(windows: CaptionWindows) -> None:
    shown = window(windows)
    edge = QPointF(shown.width() - 1, shown.height() / 2)
    mouse(shown, "press", edge)
    assert shown._drag is not None and shown._pressed()
    shown.set_locked(True)
    assert shown._drag is None and not shown._pressed()
    assert shown._gestures.state is Motion.IDLE
    shown.set_locked(False)
    assert shown._drag is None and not shown._pressed()
    mouse(shown, "press", edge)
    assert shown._drag is not None and shown._pressed()
    shown.hide()
    assert shown._drag is None and not shown._pressed()
    assert shown._gestures.state is Motion.IDLE


def test_right_click_over_child_widget_skips_line_menu() -> None:
    held = SimpleNamespace(clear=MagicMock(), copy=MagicMock())
    interactions = SimpleNamespace(
        on_held=MagicMock(return_value=False),
        line_at=MagicMock(return_value=object()),
    )
    window = SimpleNamespace(
        locked=False,
        word_actions=None,
        held=held,
        childAt=MagicMock(return_value=object()),
        line_menu=MagicMock(),
        _interactions=interactions,
    )
    event = SimpleNamespace(
        button=lambda: Qt.MouseButton.RightButton,
        position=lambda: QPointF(10, 10),
        globalPosition=lambda: QPointF(100, 100),
        accept=MagicMock(),
    )
    controller = window_pointer.PointerController(window)  # type: ignore[arg-type]
    controller.mouse_press(event)  # type: ignore[arg-type]
    window.line_menu.assert_not_called()
    event.accept.assert_not_called()

    menu = MagicMock()
    window.line_menu.return_value = menu
    window.childAt.return_value = None
    controller.mouse_press(event)  # type: ignore[arg-type]
    window.line_menu.assert_called_once()
    event.accept.assert_called_once()
    menu.popup.assert_called_once_with(QPoint(100, 100))
