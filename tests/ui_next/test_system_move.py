"""The platform seam around Windows' native caption-window move loop."""

import ctypes
import gc
import weakref
from typing import Any

import pytest
import shiboken6
from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QMouseEvent
from PySide6.QtWidgets import QApplication
from tests.ui_next.test_caption_window import window_of

from polyglotic_desktop.ui_next import system_move
from polyglotic_desktop.ui_next.above_all import CAPTION_WINDOW_FLAGS
from polyglotic_desktop.ui_next.system_move import (
    WM_EXITSIZEMOVE,
    WM_MOVING,
    NativeMessage,
    NativeMoveAnchor,
    NativeRect,
    NativeScreen,
    SystemMove,
    SystemMoveMixin,
    handle_native_move,
    native_adjusted_move,
)
from polyglotic_desktop.ui_next.views.placement import Edge, Preset, Rect


def test_caption_window_styles_disable_windows_edge_maximise_and_tile() -> None:
    assert CAPTION_WINDOW_FLAGS & Qt.WindowType.FramelessWindowHint
    assert not CAPTION_WINDOW_FLAGS & Qt.WindowType.WindowMaximizeButtonHint


def test_wm_moving_adjusts_the_proposed_rect_and_reports_its_snap() -> None:
    area = Rect(0, 0, 1920, 1040)
    proposed = NativeRect(483, 653, 1443, 953)  # near bottom centre
    message = NativeMessage(None, WM_MOVING, 0, ctypes.addressof(proposed))
    presets: list[Preset] = []
    assert handle_native_move(
        ctypes.addressof(message),
        lambda: [NativeScreen(Rect(0, 0, 1920, 1080), area, 1.0)],
        presets.append,
        lambda: None,
    )
    assert (proposed.left, proposed.top, proposed.right, proposed.bottom) == (
        480,
        650,
        1440,
        950,
    )
    assert presets == [Preset.BOTTOM_CENTRE]


def test_wm_exitsizemove_finishes_once_without_consuming_the_message() -> None:
    message = NativeMessage(None, WM_EXITSIZEMOVE, 0, 0)
    finished: list[None] = []
    assert not handle_native_move(
        ctypes.addressof(message),
        list,
        lambda _preset: None,
        lambda: finished.append(None),
    )
    assert finished == [None]


def test_a_move_reads_the_message_pointer_qt_hands_it() -> None:
    """Qt's `nativeEvent` gets a shiboken VoidPtr, which `ctypes.cast` refused
    on every message of a move in 0.1.15-preview.7 (1426)."""
    area = Rect(0, 0, 1920, 1040)
    proposed = NativeRect(483, 653, 1443, 953)
    moving = NativeMessage(None, WM_MOVING, 0, ctypes.addressof(proposed))
    presets: list[Preset] = []
    assert handle_native_move(
        shiboken6.VoidPtr(ctypes.addressof(moving)),
        lambda: [NativeScreen(Rect(0, 0, 1920, 1080), area, 1.0)],
        presets.append,
        lambda: None,
    )
    assert presets == [Preset.BOTTOM_CENTRE]
    ended = NativeMessage(None, WM_EXITSIZEMOVE, 0, 0)
    finished: list[None] = []
    assert not handle_native_move(
        shiboken6.VoidPtr(ctypes.addressof(ended)),
        list,
        lambda _preset: None,
        lambda: finished.append(None),
    )
    assert finished == [None]


class _Base:
    def nativeEvent(self, _event_type: Any, _message: Any) -> tuple[bool, int]:
        return False, 0


class _Window(SystemMoveMixin, _Base):
    """A window with the mixin's state and dispatch, and a joined release."""

    columns: tuple[()] = ()

    def __init__(self) -> None:
        self.released = 0

    def release(self) -> None:
        self.released += 1


def test_a_windows_move_state_never_keeps_the_window_alive() -> None:
    """A dropped caption window is freed at once, never left to the cycle
    collector, which may run on any thread (1426)."""
    window = _Window()
    move = window._system_move
    assert move.window is window
    assert window not in gc.get_referents(move)
    gone = weakref.ref(window)
    collecting = gc.isenabled()
    gc.disable()
    try:
        del window
        assert gone() is None
    finally:
        if collecting:
            gc.enable()


def test_a_native_message_before_a_move_makes_no_state() -> None:
    """An early message (before `columns` exists) never fixes `joined` (1426)."""
    window = _Window()
    assert window.nativeEvent(b"windows_generic_MSG", 0) == (False, 0)
    assert "_native_system_move" not in window.__dict__


def test_a_failing_native_message_ends_the_move_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A message the move can't read ends the move, rather than raising on
    every message after it (1426)."""

    def refuse(*_args: Any) -> bool:
        raise ctypes.ArgumentError("unreadable message")

    monkeypatch.setattr(system_move, "handle_native_move", refuse)
    window = _Window()
    move: SystemMove = window._system_move
    move.moving = True
    assert window.nativeEvent(b"windows_generic_MSG", 1) == (False, 0)
    assert not move.moving
    assert window.released == 1
    assert window.nativeEvent(b"windows_generic_MSG", 1) == (False, 0)
    assert window.released == 1


@pytest.mark.parametrize("dpr", [1.0, 1.25, 1.5, 2.0])
def test_native_move_uses_the_primary_screens_scale(dpr: float) -> None:
    screen = NativeScreen(Rect(0, 0, 1920, 1080), Rect(0, 0, 1920, 1040), dpr)
    width, height = round(960 * dpr), round(300 * dpr)

    kept, kept_preset = native_adjusted_move(
        Rect(round(1500 * dpr), 200, width, height), [screen]
    )
    snapped, snapped_preset = native_adjusted_move(
        Rect(round(483 * dpr), round(653 * dpr), width, height), [screen]
    )

    assert kept.right == round(1920 * dpr)
    assert kept_preset is Preset.CUSTOM
    assert snapped == Rect(round(480 * dpr), round(650 * dpr), width, height)
    assert snapped_preset is Preset.BOTTOM_CENTRE


def test_native_move_uses_the_scale_at_a_second_screens_native_origin() -> None:
    screens = [
        NativeScreen(Rect(0, 0, 2560, 1440), Rect(0, 0, 2560, 1400), 1.0),
        NativeScreen(Rect(2560, 0, 1920, 1080), Rect(2560, 0, 1920, 1040), 1.5),
    ]
    width, height = 1440, 450

    kept, _preset = native_adjusted_move(Rect(4100, 300, width, height), screens)
    snapped, preset = native_adjusted_move(Rect(3284, 980, width, height), screens)

    assert kept.right == 5440
    assert snapped == Rect(3280, 975, width, height)
    assert preset is Preset.BOTTOM_CENTRE


@pytest.mark.parametrize("dpr", [1.0, 1.25, 1.5, 2.0])
def test_native_move_coordinate_round_trip_is_within_one_pixel(dpr: float) -> None:
    screen = NativeScreen(
        Rect(2560, -900, 1920, 1080), Rect(2560, -900, 1920, 1040), dpr
    )
    proposed = Rect(3001, -713, 1001, 317)

    converted, _preset = native_adjusted_move(proposed, [screen])

    assert abs(converted.x - proposed.x) <= 1
    assert abs(converted.y - proposed.y) <= 1
    assert abs(converted.width - proposed.width) <= 1
    assert abs(converted.height - proposed.height) <= 1


def test_wm_moving_escapes_preset_snap_when_anchored_to_drag_origin() -> None:
    """Windows computes each WM_MOVING rect incrementally from the last
    snapped rect. Anchoring to the drag's initial window origin and cumulative
    cursor travel lets a smooth drag escape a preset cleanly (polyglotic-hq 2863)."""
    area = Rect(0, 0, 1920, 1040)

    def screens() -> list[NativeScreen]:
        return [NativeScreen(Rect(0, 0, 1920, 1080), area, 1.0)]

    anchor = NativeMoveAnchor(window_x=480, window_y=650, cursor_x=960, cursor_y=668)
    presets: list[Preset] = []

    # Step 1: 10 px move stays snapped to BOTTOM_CENTRE.
    proposed = NativeRect(490, 640, 1450, 940)
    message = NativeMessage(None, WM_MOVING, 0, ctypes.addressof(proposed))
    assert handle_native_move(
        ctypes.addressof(message),
        screens,
        presets.append,
        lambda: None,
        anchor=anchor,
        cursor=lambda: (970, 658),
    )
    assert (proposed.left, proposed.top) == (480, 650)
    assert presets[-1] is Preset.BOTTOM_CENTRE

    # Step 2: Windows sends another small +10/-10 delta from the snapped rect,
    # while the pointer has actually travelled +30/-30 px from cursor_origin.
    proposed2 = NativeRect(490, 640, 1450, 940)
    message2 = NativeMessage(None, WM_MOVING, 0, ctypes.addressof(proposed2))
    assert handle_native_move(
        ctypes.addressof(message2),
        screens,
        presets.append,
        lambda: None,
        anchor=anchor,
        cursor=lambda: (990, 638),
    )
    assert (proposed2.left, proposed2.top, proposed2.right, proposed2.bottom) == (
        510,
        620,
        1470,
        920,
    )
    assert presets[-1] is Preset.CUSTOM


def test_native_event_finishes_without_consuming_wm_exitsizemove() -> None:
    """WM_EXITSIZEMOVE ends our move state and still reaches Qt's nativeEvent."""
    ended = NativeMessage(None, WM_EXITSIZEMOVE, 0, 0)
    window = _Window()
    move = window._system_move
    move.moving = True
    assert window.nativeEvent(b"windows_generic_MSG", ctypes.addressof(ended)) == (
        False,
        0,
    )
    assert not move.moving
    assert window.released == 1


def test_reset_and_finish_if_released_clear_stale_native_move_state() -> None:
    window = _Window()
    move = window._system_move
    move.tried = True
    move.moving = True
    assert move.finish_if_released()
    assert not move.moving
    assert window.released == 1
    assert not move.finish_if_released()

    move.tried = True
    move.moving = True
    move.reset()
    assert not move.tried
    assert not move.moving


def test_caption_window_press_resets_system_move_for_next_drag(
    qapp: QApplication,
) -> None:
    """Every new drag press resets `tried` so subsequent drags can still use
    Windows' native move loop instead of silently falling back (2863)."""
    window = window_of(qapp)
    try:
        window._system_move.tried = True
        pos = QPointF(window.width() / 2, 18.0)
        gpos = QPointF(window.mapToGlobal(pos.toPoint()))
        press = QMouseEvent(
            QMouseEvent.Type.MouseButtonPress,
            pos,
            gpos,
            Qt.MouseButton.LeftButton,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
        )
        window.mousePressEvent(press)
        assert not window._system_move.tried
        assert window._drag is not None and window._drag.edges is Edge.NONE
    finally:
        window.close()
        shiboken6.delete(window)
