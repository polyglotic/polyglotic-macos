"""The windows that float over everything - the caption windows, their
popovers, the lookup card, the dictation sign - as each OS
needs them.

- `ABOVE_ALL`: on Linux, Qt's `X11BypassWindowManagerHint` beside the
  always-on-top flag - an *override-redirect* window, which the window
  manager doesn't manage. On GNOME and KDE the always-on-top flag alone
  can leave the caption behind a focused full-screen window. The order
  among the caption windows is kept by `platform/linux/on_top.py`.

  Windows and macOS use their native `on_top` implementations instead.


- `POPOVERS_TAKE_THE_KEYBOARD`: on Linux a settings popover is an ordinary
  window that takes the keyboard while it's open, so Esc and a click
  elsewhere close it - nothing else can see them there: the app is an
  X11 program, which hears no key or click meant for a Wayland app, and a
  real `Qt.Popup`'s grabs don't reach past XWayland either.

- `set_click_through`: a window's clicks passing through it, or not,
  changed only while it isn't mapped - hidden, the flag changed, shown
  again - never as a live change to a mapped window's input shape, which
  GNOME's window manager ignores. Qt's own flag change hides the
  window first on
  every supported OS. Doing it here first keeps that true whatever Qt does.
"""

import sys
from collections.abc import Callable
from dataclasses import dataclass

from PySide6.QtCore import QMargins, QRect, QSize, Qt
from PySide6.QtGui import QGuiApplication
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
REGULAR_CAPTION_FLAGS = (
    Qt.WindowType.Window
    | Qt.WindowType.FramelessWindowHint
    | Qt.WindowType.WindowMinimizeButtonHint
)
THROUGH = Qt.WindowType.WindowTransparentForInput
POPOVERS_TAKE_THE_KEYBOARD = sys.platform.startswith("linux")
"""Whether a settings popover takes the keyboard while it's open (Linux)."""


class DockedPanel(QWidget):
    """The host owns the frame. The panel supplies its placement."""

    dock_rect: Callable[[Rect, Rect, int | None], Rect]
    place_dock: Callable[[QRect, QSize, QRect], None]


class CaptionTopLevel(QWidget):
    """A caption window shown without activation, but activated by a click."""

    _areas: Callable[[], list[Rect]]

    def __init__(self) -> None:
        super().__init__(None, CAPTION_WINDOW_FLAGS)
        self._side_panel: DockedPanel | None = None
        self._side_panel_open = False
        self._panel_margins = QMargins()
        self._panel_width: int | None = None
        self._floating: tuple[QRect, Qt.WindowType] | None = None
        self._always_on_top = True

    def set_always_on_top(self, on_top: bool) -> None:
        """Switch between always-on-top and regular-window flags without flicker."""
        self._always_on_top = on_top
        base = CAPTION_WINDOW_FLAGS if on_top else REGULAR_CAPTION_FLAGS
        if self._floating is not None:
            self._floating = (self._floating[0], base)
            return
        if not self.isWindow():
            return
        target = base | THROUGH if (self.windowFlags() & THROUGH) else base
        if self.windowFlags() == target:
            return
        was_visible = self.isVisible()
        minimized = self.isMinimized()
        rect = self.geometry()
        opacity = self.windowOpacity()
        panel = self._side_panel
        panel_visible = panel is not None and panel.isVisible()
        was_enabled = self.updatesEnabled()
        if was_enabled:
            self.setUpdatesEnabled(False)
        try:
            if was_visible:
                self.hide()
            if (move := self.__dict__.get("_native_system_move")) is not None:
                move.reset()
            self.setWindowFlags(target)
            self.setWindowOpacity(opacity)
            self.setGeometry(rect)
            if minimized:
                self.setWindowState(self.windowState() | Qt.WindowState.WindowMinimized)
            if was_visible:
                self.show()
                if panel is not None and panel_visible:
                    panel.show()
                    panel.raise_()
        finally:
            if was_enabled:
                self.setUpdatesEnabled(True)

    @property
    def in_study(self) -> bool:
        return self._floating is not None

    def enter_study(self, pane: QWidget) -> None:
        if self.in_study:
            return
        self.close_side_panel()
        self._floating = self.geometry(), self.windowFlags()
        self._reparent(pane)

    def _reparent(
        self, parent: QWidget | None, flags: Qt.WindowType = Qt.WindowType.Widget
    ) -> None:
        """Drop floating native state while unmapped, before Qt changes the host."""
        self.hide()
        if (move := self.__dict__.get("_native_system_move")) is not None:
            move.reset()
        floating = parent is None
        if not floating and self.windowOpacity() != 1.0:
            self.setWindowOpacity(1.0)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, floating)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, floating)
        if floating:
            flags = (
                flags | THROUGH if getattr(self, "locked", False) else flags & ~THROUGH
            )
        self.setParent(parent, flags)

    def leave_study(self) -> None:
        floating, self._floating = self._floating, None
        if floating is None:
            return
        rect, flags = floating
        self._reparent(None, flags)
        self.setGeometry(rect)
        self.setWindowOpacity(getattr(self, "alpha", getattr(self, "_alpha", 1.0)))

    def _primary(self) -> Rect:
        areas = self._areas()
        return areas[0] if areas else Rect(0, 0, 1920, 1040)

    def _area(self, rect: Rect | None = None) -> Rect:
        found = placement.area_for(rect or self._place(), self._areas())
        return found or self._primary()

    def _place(self) -> Rect:
        if self._floating is not None:
            return to_rect(self._floating[0])
        return to_rect(self.geometry().marginsRemoved(self._panel_margins))

    def caption_rect(self) -> QRect:
        """The caption surface in widget coordinates."""
        return self.rect().marginsRemoved(self._panel_margins)

    def area_at(self, rect: QRect) -> Rect:
        """The work area holding `rect` (global), or this window's."""
        return placement.area_for(to_rect(rect), self._areas()) or self._area()

    def _set_place(self, rect: Rect) -> None:
        if self.in_study:
            return
        if self._side_panel is not None:
            self._fit_side_panel(rect)
        elif rect != self._place():
            self.setGeometry(to_qrect(rect))

    def set_side_panel_open(self, shown: bool) -> None:
        """Record whether the side panel is currently visible for this host."""
        self._side_panel_open = bool(shown)

    def show_side_panel(self, panel: DockedPanel) -> None:
        was_enabled = self.updatesEnabled()
        if was_enabled:
            self.setUpdatesEnabled(False)
        try:
            if self._side_panel is not panel:
                self._side_panel = panel
                self._fit_side_panel(self._place())
            panel.show()
            panel.raise_()
            self.set_side_panel_open(True)
        finally:
            if was_enabled:
                self.setUpdatesEnabled(True)

    def close_side_panel(self) -> None:
        if (panel := self._side_panel) is not None:
            was_enabled = self.updatesEnabled()
            if was_enabled:
                self.setUpdatesEnabled(False)
            try:
                caption = self._place()
                self._side_panel = None
                self._panel_margins = QMargins()
                panel.hide()
                self.setGeometry(to_qrect(caption))
            finally:
                if was_enabled:
                    self.setUpdatesEnabled(True)
        self.set_side_panel_open(False)

    def set_panel_width(self, width: int) -> None:
        self._panel_width = width
        if self._side_panel is not None:
            self._fit_side_panel(self._place())

    def _fit_side_panel(self, place: Rect) -> None:
        panel = self._side_panel
        assert panel is not None
        caption = to_qrect(place)
        dock = to_qrect(panel.dock_rect(place, self._area(place), self._panel_width))
        frame = caption.united(dock)
        old_size, old_caption = self.size(), self.caption_rect()
        was_enabled = self.updatesEnabled()
        if was_enabled:
            self.setUpdatesEnabled(False)
        try:
            self._panel_margins = QMargins(
                caption.left() - frame.left(),
                caption.top() - frame.top(),
                frame.right() - caption.right(),
                frame.bottom() - caption.bottom(),
            )
            self.setGeometry(frame)
            panel.place_dock(dock.translated(-frame.topLeft()), old_size, old_caption)
        finally:
            if was_enabled:
                self.setUpdatesEnabled(True)


def to_qrect(rect: Rect) -> QRect:
    return QRect(rect.x, rect.y, rect.width, rect.height)


def to_rect(rect: QRect) -> Rect:
    return Rect(rect.x(), rect.y(), rect.width(), rect.height())


@dataclass(frozen=True, slots=True)
class ScreenWorkArea:
    """A screen's work area at the platform boundary.

    Qt normally supplies logical coordinates.  Platform adapters which only
    have native pixels say so explicitly, so callers never mistake a 150%
    screen's physical width for logical window coordinates.
    """

    geometry: Rect
    device_pixel_ratio: float = 1.0
    physical_coordinates: bool = False

    def logical_geometry(self) -> Rect:
        if not self.physical_coordinates:
            return self.geometry
        scale = self.device_pixel_ratio
        if scale <= 0:
            raise ValueError("a screen's device pixel ratio must be positive")
        area = self.geometry
        return Rect(
            round(area.x / scale),
            round(area.y / scale),
            round(area.width / scale),
            round(area.height / scale),
        )


def screen_work_areas() -> list[ScreenWorkArea]:
    """Each QScreen's logical work area and scale, primary first."""
    primary = QGuiApplication.primaryScreen()
    screens = QGuiApplication.screens()
    ordered = [primary, *(s for s in screens if s is not primary)] if primary else []
    return [
        ScreenWorkArea(to_rect(screen.availableGeometry()), screen.devicePixelRatio())
        for screen in ordered
    ]


def work_areas() -> list[Rect]:
    """Each screen's work area (the taskbar excluded), the primary first."""
    return [screen.logical_geometry() for screen in screen_work_areas()]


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
