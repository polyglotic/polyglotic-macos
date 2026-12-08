"""Moving and resizing caption surfaces, including the Windows-owned move loop.

Qt's frameless window flag omits both ``WS_THICKFRAME`` and
``WS_MAXIMIZEBOX``.  Those styles are what make an ordinary Windows window
eligible for edge maximise/tile, so a system move here keeps the caption's
size while still letting Windows track the pointer outside Python's event loop.

Qt hands `nativeEvent` its MSG as a shiboken ``VoidPtr``, which `ctypes.cast`
refuses: the message is read at ``int(message)``, as the session-end filter
reads it (`adapters.windows_session`; 0.1.15-preview.7 raised on every message
of a move and never saw its end, polyglotic-hq 1426). A window's move state
holds the window weakly, so dropping a caption window frees it at once and
never leaves it to the cycle collector, which may run on any thread (1426).
"""

import ctypes
import logging
import sys
import weakref
from collections.abc import Callable
from dataclasses import KW_ONLY, dataclass, field
from typing import TYPE_CHECKING, Any

import shiboken6
from PySide6.QtCore import QByteArray, QPointF
from PySide6.QtGui import QGuiApplication

from polyglotic_desktop.perf import spans
from polyglotic_desktop.ui_next.views import placement
from polyglotic_desktop.ui_next.views.placement import Preset, Rect

if TYPE_CHECKING:
    from polyglotic_desktop.ui_next.caption_window import _Drag

log = logging.getLogger(__name__)

WINDOWS_SYSTEM_MOVE = sys.platform == "win32"
"""Use the OS move loop only on Windows; other platforms retain proven Qt drags."""

NativeAddress = int | shiboken6.VoidPtr
"""A MSG's address: Qt's `nativeEvent` hands a VoidPtr, tests an int."""

WM_MOVING = 0x0216
WM_EXITSIZEMOVE = 0x0232


class NativeRect(ctypes.Structure):
    """Win32 RECT, whose LONG members are 32-bit on every Python host."""

    _fields_ = [(name, ctypes.c_int32) for name in ("left", "top", "right", "bottom")]


class NativeMessage(ctypes.Structure):
    """The prefix of Win32 MSG through lParam (the only fields used here)."""

    _fields_ = [
        ("hwnd", ctypes.c_void_p),
        ("message", ctypes.c_uint32),
        ("wParam", ctypes.c_size_t),
        ("lParam", ctypes.c_ssize_t),
    ]


@dataclass(frozen=True)
class NativeScreen:
    """A screen's Qt geometry and scale for translating Win32 coordinates."""

    geometry: Rect
    available: Rect
    dpr: float


def native_screens() -> list[NativeScreen]:
    """Qt screen geometry and scale used to translate Win32 move rectangles."""
    primary = QGuiApplication.primaryScreen()
    screens = QGuiApplication.screens()
    ordered = [primary, *(s for s in screens if s is not primary)] if primary else []

    def rect(qrect: Any) -> Rect:
        return Rect(qrect.x(), qrect.y(), qrect.width(), qrect.height())

    return [
        NativeScreen(
            rect(screen.geometry()),
            rect(screen.availableGeometry()),
            screen.devicePixelRatio(),
        )
        for screen in ordered
    ]


def _logical_coordinate(value: int, origin: int, dpr: float) -> int:
    return round(origin + (value - origin) / dpr)


def _native_coordinate(value: int, origin: int, dpr: float) -> int:
    return round(origin + (value - origin) * dpr)


def native_adjusted_move(
    proposed: Rect, screens: list[NativeScreen]
) -> tuple[Rect, Preset]:
    """Clamp and snap a physical Win32 rect using Qt's logical work areas."""
    if not screens:
        return proposed, Preset.CUSTOM
    centre_x = proposed.x + proposed.width / 2
    centre_y = proposed.y + proposed.height / 2

    def contains_centre(screen: NativeScreen) -> bool:
        geometry = screen.geometry
        native_right = _native_coordinate(geometry.right, geometry.x, screen.dpr)
        native_bottom = _native_coordinate(geometry.bottom, geometry.y, screen.dpr)
        return (
            geometry.x <= centre_x < native_right
            and geometry.y <= centre_y < native_bottom
        )

    screen = next((item for item in screens if contains_centre(item)), screens[0])
    origin_x, origin_y, dpr = screen.geometry.x, screen.geometry.y, screen.dpr
    logical = Rect(
        _logical_coordinate(proposed.x, origin_x, dpr),
        _logical_coordinate(proposed.y, origin_y, dpr),
        round(proposed.width / dpr),
        round(proposed.height / dpr),
    )
    adjusted, preset = placement.adjusted_move(
        logical, [item.available for item in screens]
    )
    native = Rect(
        _native_coordinate(adjusted.x, origin_x, dpr),
        _native_coordinate(adjusted.y, origin_y, dpr),
        round(adjusted.width * dpr),
        round(adjusted.height * dpr),
    )
    return native, preset


def handle_native_move(
    message: NativeAddress,
    screens: Any,
    snapped: Any,
    finished: Any,
) -> bool:
    """Adjust a ``WM_MOVING`` RECT or finish its system move.

    `message` is the MSG's address: an int, or Qt's shiboken ``VoidPtr``."""
    native = NativeMessage.from_address(int(message))  # type: ignore[arg-type]  # VoidPtr has __int__; its stub omits it
    if native.message == WM_EXITSIZEMOVE:
        finished()
        return False
    if native.message != WM_MOVING or not native.lParam:
        return False
    proposed = NativeRect.from_address(native.lParam)
    rect = Rect(
        proposed.left,
        proposed.top,
        proposed.right - proposed.left,
        proposed.bottom - proposed.top,
    )
    adjusted, preset = native_adjusted_move(rect, screens())
    proposed.left, proposed.top = adjusted.x, adjusted.y
    proposed.right, proposed.bottom = adjusted.right, adjusted.bottom
    snapped(preset)
    return True


@dataclass(eq=False)
class SystemMove:
    """Shared state and native dispatch for a caption surface's Windows move.

    A dataclass, so this mixin module defines no `__init__` (tests/test_mro.py).
    It holds its window weakly (`window_ref`): the window holds it, and a
    cycle through a Qt window would leave that window's deletion to the
    cycle collector, on whatever thread it next runs.
    """

    window_ref: Callable[[], Any]
    _: KW_ONLY
    joined: bool = False
    moving: bool = field(default=False, init=False)
    tried: bool = field(default=False, init=False)

    @property
    def window(self) -> Any:
        return self.window_ref()

    def reset(self) -> None:
        self.tried = False

    def begin(self) -> bool:
        if not WINDOWS_SYSTEM_MOVE or self.moving or self.tried:
            return self.moving
        self.tried = True
        handle = self.window.windowHandle()
        if handle is None or not handle.startSystemMove():
            return False
        self.moving = True
        if self.joined:
            for column in self.window.columns:
                column._stop_glide()
        else:
            self.window._stop_glide()
        return True

    def drag_to(self, at: QPointF) -> None:
        """Take a Qt drag step once the pointer travels far enough."""
        window = self.window
        drag = window._drag
        if drag is None:
            return
        delta = at - drag.origin
        dx, dy = round(delta.x()), round(delta.y())
        if not drag.moved and abs(dx) + abs(dy) < 3:
            return
        drag.moved = True
        if not self.joined:
            window._clicked_line = None
        if (not drag.edges and self.begin()) or self.moving:
            return
        label = "joined_window.drag_step" if self.joined else "caption_window.drag_step"
        with spans.span(label):
            if drag.edges:
                window.resize_by(drag, dx, dy)
            else:
                window.move_by(drag, dx, dy)

    def resize_by(self, drag: "_Drag", dx: int, dy: int) -> None:
        """Move the dragged edges and re-lay out in the same frame.

        The joined resize shares its width across columns and paints its
        window once. Painting one column also painted a moved neighbour,
        which made five paints for three columns (polyglotic-hq 355).
        """
        window = self.window
        area = window._area(drag.start)
        window._set_place(
            placement.resized(
                drag.start,
                drag.edges,
                dx,
                dy,
                window.choices.preset,
                window._minimum(),
                area,
            )
        )
        (window if self.joined else window.canvas).repaint()

    def move_by(self, drag: "_Drag", dx: int, dy: int) -> None:
        """Keep the moved window on screen and snap it near a preset."""
        raw = Rect(
            drag.start.x + dx, drag.start.y + dy, drag.start.width, drag.start.height
        )
        rect, preset = placement.adjusted_move(raw, self.window._areas())
        self._snap(drag, preset)
        self.window._set_place(rect)

    def native(self, message: NativeAddress) -> bool:
        if not self.moving:
            return False
        try:
            handled = handle_native_move(
                message, native_screens, self._snapped, self._finished
            )
        except Exception:
            # Never raise on every message of a move: end it where it is.
            log.exception("A native move message failed; the move ends there")
            self._finished()
            return False
        return handled or not self.moving

    def _snapped(self, preset: Preset) -> None:
        drag = self.window._drag
        if drag is not None:
            self._snap(drag, preset)

    def _snap(self, drag: "_Drag", preset: Preset) -> None:
        if preset is not Preset.CUSTOM and preset is not drag.snapped:
            from polyglotic_desktop.ui_next.caption_window import preset_name

            window = self.window
            target = next(iter(window.columns), None) if self.joined else window
            if target is not None:
                target.show_notice(preset_name(preset), seconds=1.0)
        drag.snapped = preset

    def _finished(self) -> None:
        if self.moving:
            self.moving = False
            if self.joined:
                self.window.release()
                return
            drag, self.window._drag = self.window._drag, None
            if drag is not None:
                self.window._save_drag(drag)


class SystemMoveMixin:
    """Supply lazy system-move state and native-event dispatch to a Qt window."""

    system_move_joined = False

    @property
    def _system_move(self) -> SystemMove:
        move = self.__dict__.get("_native_system_move")
        if move is None:
            move = SystemMove(weakref.ref(self), joined=hasattr(self, "columns"))
            self.__dict__["_native_system_move"] = move
        return move

    def resize_by(self, drag: "_Drag", dx: int, dy: int) -> None:
        self._system_move.resize_by(drag, dx, dy)

    def move_by(self, drag: "_Drag", dx: int, dy: int) -> None:
        self._system_move.move_by(drag, dx, dy)

    def nativeEvent(
        self,
        event_type: QByteArray | bytes | bytearray | memoryview,
        message: NativeAddress,
    ) -> tuple[bool, int]:
        # Only a move under way has state: an early message never makes it,
        # so `joined` is read once the window is whole.
        move = self.__dict__.get("_native_system_move")
        if move is not None and move.native(message):
            return True, 1
        return super().nativeEvent(event_type, message)  # type: ignore[misc]
