"""The windows that float over everything - the caption windows, their
popovers, the lookup and sentence cards, the dictation sign - as each OS
needs them (polyglotic-hq 546, 547, 550).

- `ABOVE_ALL`: on Linux, Qt's `X11BypassWindowManagerHint` beside the
  always-on-top flag - an *override-redirect* window, which the window
  manager doesn't manage and stacks above every window it does. 547's
  runs on GNOME 46 and 51 and KDE 6.8 found nothing else that stayed above
  a focused full-screen window (KWin hid the always-on-top flag alone
  under it every time); their order among themselves is then kept by
  `platform/linux/on_top.py`. Nothing on Windows and macOS, whose own
  `on_top` keeps them above.
- `POPOVERS_TAKE_THE_KEYBOARD`: on Linux a settings popover is an ordinary
  window that takes the keyboard while it's open, so Esc and a click
  elsewhere close it (570) - nothing else can see them there: the app is an
  X11 program, which hears no key or click meant for a Wayland app, and a
  real `Qt.Popup`'s grabs don't reach past XWayland either (570's runs on
  GNOME 46 and 51 and KDE 6.8: Esc and the click went to the app beneath,
  the popup stayed open; a window that took the keyboard closed on both).
- `set_click_through`: a window's clicks passing through it, or not,
  changed only while it isn't mapped - hidden, the flag changed, shown
  again - never as a live change to a mapped window's input shape, which
  GNOME's window manager ignores (547: the click then went to nobody over
  a Wayland window). Qt's own flag change hides the window first on
  every OS today; doing it here first keeps that true whatever Qt does.
"""

import sys
from collections.abc import Callable

from PySide6.QtCore import QRect, Qt
from PySide6.QtWidgets import QWidget

from polyglotic_desktop.ui_next.views import placement
from polyglotic_desktop.ui_next.views.placement import Rect

ABOVE_ALL = (
    Qt.WindowType.X11BypassWindowManagerHint
    if sys.platform.startswith("linux")
    else Qt.WindowType.Widget  # no flag
)
CAPTION_TASKBAR = sys.platform == "win32"
PASSIVE_TOOL_FLAGS = (
    Qt.WindowType.Tool
    | Qt.WindowType.FramelessWindowHint
    | Qt.WindowType.WindowStaysOnTopHint
    | ABOVE_ALL
)
CAPTION_WINDOW_FLAGS = (
    Qt.WindowType.Window
    | Qt.WindowType.FramelessWindowHint
    | Qt.WindowType.WindowStaysOnTopHint
    | Qt.WindowType.WindowMinimizeButtonHint
    if CAPTION_TASKBAR
    else PASSIVE_TOOL_FLAGS
)
THROUGH = Qt.WindowType.WindowTransparentForInput
POPOVERS_TAKE_THE_KEYBOARD = sys.platform.startswith("linux")
"""Whether a settings popover takes the keyboard while it's open (Linux)."""


class CaptionTopLevel(QWidget):
    """A caption window shown without activation, but activated by a click."""

    _areas: Callable[[], list[Rect]]

    def __init__(self) -> None:
        super().__init__(None, CAPTION_WINDOW_FLAGS)

    def _primary(self) -> Rect:
        areas = self._areas()
        return areas[0] if areas else Rect(0, 0, 1920, 1040)

    def _area(self, rect: Rect | None = None) -> Rect:
        found = placement.area_for(rect or self._place(), self._areas())
        return found or self._primary()

    def _place(self) -> Rect:
        return to_rect(self.geometry())

    def area_at(self, rect: QRect) -> Rect:
        """The work area holding `rect` (global), or this window's."""
        return placement.area_for(to_rect(rect), self._areas()) or self._area()

    def _set_place(self, rect: Rect) -> None:
        if rect != self._place():
            self.setGeometry(to_qrect(rect))


def to_qrect(rect: Rect) -> QRect:
    return QRect(rect.x, rect.y, rect.width, rect.height)


def to_rect(rect: QRect) -> Rect:
    return Rect(rect.x(), rect.y(), rect.width(), rect.height())


def set_click_through(widget: QWidget, through: bool, show: bool = True) -> None:
    """Clicks pass through `widget`'s window (`through`), or reach it:
    changed while it's hidden, and shown again if it showed - unless the
    caller shows it itself once it's ready (`show` False)."""
    if bool(widget.windowFlags() & THROUGH) == through:
        return
    showing = widget.isVisible()
    minimized = widget.isMinimized()
    if showing:
        widget.hide()
    widget.setWindowFlag(THROUGH, through)
    if minimized:
        widget.setWindowState(widget.windowState() | Qt.WindowState.WindowMinimized)
    if showing and show:
        widget.show()
