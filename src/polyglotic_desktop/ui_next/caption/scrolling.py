"""Overlay scroll bar, reading holds and navigation back to live."""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Protocol

from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QKeyEvent

from polyglotic_desktop.ui_next.caption import gestures
from polyglotic_desktop.ui_next.caption.panel_paint import (
    PanelInsets,
    band_bottom_y,
    panel_insets,
)
from polyglotic_desktop.ui_next.live_pill import live_tip
from polyglotic_desktop.ui_next.views.card_window_defaults import (
    CARD_BAR_PX,
    SCROLL_BAR_EDGE_PX,
    VIEW_GRACE_SEC,
)
from polyglotic_desktop.ui_next.views.scroll import Anchor

if TYPE_CHECKING:
    from PySide6.QtCore import QRect, QTimer

    from polyglotic_desktop.ui_next.caption.canvas import Canvas
    from polyglotic_desktop.ui_next.caption.frames import FrameSchedule
    from polyglotic_desktop.ui_next.caption.pointer_state import _Drag, _Selecting
    from polyglotic_desktop.ui_next.caption.widgets import _OverlayScrollBar
    from polyglotic_desktop.ui_next.joined_window import JoinedWindow
    from polyglotic_desktop.ui_next.live_pill import LivePill
    from polyglotic_desktop.ui_next.save_strip import SaveStripWidget
    from polyglotic_desktop.ui_next.views.caption_window import CaptionLook
    from polyglotic_desktop.ui_next.views.captions import CaptionLines


class _Window(Protocol):
    clock: Callable[[], float]
    frames: FrameSchedule
    _watch: gestures.PointerWatch
    _bar_idle_timer: QTimer
    _bar_syncing: bool
    _hold_timer: QTimer
    _holding: bool
    _live_short: str
    _live_text: str
    _mouse_anchor: Anchor | None
    _mouse_hold_needs_reentry: bool
    canvas: Canvas
    locked: bool
    look: CaptionLook
    host: JoinedWindow | None
    pill: LivePill
    save_strip: SaveStripWidget | None
    scroll_bar: _OverlayScrollBar
    band_shown: bool
    _gestures: gestures.Gestures[_Selecting]

    @property
    def _drag(self) -> _Drag | None: ...
    @property
    def _selecting(self) -> _Selecting | None: ...
    @property
    def view(self) -> CaptionLines: ...
    def caption_rect(self) -> QRect: ...
    def _panel_insets(self) -> PanelInsets: ...
    def _follow_live(self) -> None: ...
    def _hold(self) -> None: ...
    def _refresh(self) -> None: ...
    def _reveal_scroll_bar(self) -> None: ...
    def _stop_glide(self) -> None: ...
    def _trace_follow(self, action: str) -> None: ...
    def _view_holding(self) -> bool: ...
    def _wake(self) -> None: ...
    def close_save_strip(self) -> None: ...
    def go_live(self) -> None: ...
    def go_to_oldest(self) -> None: ...
    def inner_sides(self) -> tuple[bool, bool]: ...
    def let_go(self) -> None: ...


def bar_pinned(window: _Window) -> bool:
    """The pointer is over the bar or right edge, or dragging the thumb."""
    return window._watch.over_bar or window.scroll_bar.isSliderDown()


def hide_scroll_bar(window: _Window) -> None:
    window._gestures.end_scroll()
    window._bar_idle_timer.stop()
    window.frames.cancel_bar_fade()
    window.scroll_bar.set_opacity(0.0)
    if not window.scroll_bar.isHidden():
        window.scroll_bar.hide()


def reveal_scroll_bar(window: _Window) -> None:
    """Show the overlay scroll bar and schedule its idle fade-out."""
    if window.scroll_bar.isHidden() and not window.locked:
        sync_bar(window, revealing=True)
    if window.locked or window.scroll_bar.maximum() <= 0:
        hide_scroll_bar(window)
        return
    window.scroll_bar.set_opacity(1.0)
    if window.scroll_bar.isHidden():
        place_bar(window)
        window.scroll_bar.show()
        window.scroll_bar.raise_()
    if bar_pinned(window):
        window._bar_idle_timer.stop()
        window.frames.cancel_bar_fade()
    else:
        schedule_bar_idle(window)


def schedule_bar_idle(window: _Window) -> None:
    if not window.scroll_bar.isHidden() and not bar_pinned(window):
        window._bar_idle_timer.start(window.frames.bar_idle_ms(window.clock()))


def on_bar_idle(window: _Window) -> None:
    if window.scroll_bar.isHidden() or bar_pinned(window):
        window.frames.cancel_bar_fade()
    elif window.frames.start_bar_fade(window.clock()):
        window._wake()
    else:
        hide_scroll_bar(window)


def step_bar_fade(window: _Window, now: float) -> bool:
    if window.scroll_bar.isHidden():
        window.frames.bar_fade_start = None
    elif window.locked or window.scroll_bar.maximum() <= 0:
        hide_scroll_bar(window)
    elif bar_pinned(window):
        window._bar_idle_timer.stop()
        window.frames.cancel_bar_fade()
        window.scroll_bar.set_opacity(1.0)
    else:
        alpha = window.frames.step_bar_fade(now)
        if alpha is not None:
            window._bar_idle_timer.stop()
            if alpha > 0:
                window.scroll_bar.set_opacity(alpha)
                return True
            hide_scroll_bar(window)
    return False


def on_bar_pressed(window: _Window) -> None:
    window._gestures.scroll()
    window._reveal_scroll_bar()


def on_bar_released(window: _Window) -> None:
    window._gestures.end_scroll()
    if bar_pinned(window):
        window._reveal_scroll_bar()
    else:
        schedule_bar_idle(window)


def update_bar_edge_hover(window: _Window, pos: QPointF) -> None:
    in_edge = (
        not window.locked
        and window._gestures.state is gestures.Motion.IDLE
        and gestures.near_scroll_bar(
            pos, window.caption_rect(), SCROLL_BAR_EDGE_PX.value
        )
    )
    if window._watch.track_content(in_edge):
        if in_edge:
            window._reveal_scroll_bar()
        else:
            schedule_bar_idle(window)
    elif in_edge and window.scroll_bar.isHidden():
        window._reveal_scroll_bar()


def sync_bar(window: _Window, *, revealing: bool = False) -> None:
    """Keep the overlay scroll bar's range, position and visibility in step."""
    bar = window.scroll_bar
    # Measuring a hidden overlay would lay out captions on every arrival.
    # Its first wheel or edge event measures the current page before showing it.
    if bar.isHidden() and not revealing:
        return
    maximum, value, page = window.canvas.scroll_bar_metrics()
    if (bar.maximum(), bar.value(), bar.pageStep()) != (maximum, value, page):
        window._bar_syncing = True
        bar.setRange(0, maximum)
        bar.setPageStep(page)
        bar.setValue(value)
        window._bar_syncing = False
    idle = (
        not bar.isHidden()
        and not bar_pinned(window)
        and window.frames.bar_idle_until is None
        and window.frames.bar_fade_start is None
    )
    if maximum <= 0 or window.locked or idle:
        hide_scroll_bar(window)


def bar_moved(window: _Window, value: int) -> None:
    if window._bar_syncing:
        return
    lines = window.canvas.lines_in_view()
    scroll = window.view.scroll
    window._hold_timer.stop()
    window._mouse_anchor = None
    window.canvas.finish_glide()
    if value >= window.scroll_bar.maximum() or not lines:
        scroll.follow()
    else:
        index = max(0, min(len(lines) - 1, value))
        window.canvas.scroll_to(lines[index].key)
    window._mouse_hold_needs_reentry |= scroll.following
    window._refresh()
    window._reveal_scroll_bar()


def window_insets(window: _Window) -> PanelInsets:
    inner_left, inner_right = window.inner_sides()
    return panel_insets(
        window.look.background, inner_left=inner_left, inner_right=inner_right
    )


def place_bar(window: _Window) -> None:
    insets = window._panel_insets()
    top = (
        band_bottom_y(window.look.background) + 2
        if window.band_shown
        else insets.top + 4
    )
    bar_w = max(2, round(CARD_BAR_PX.value))
    caption = window.caption_rect()
    window.scroll_bar.setGeometry(
        caption.right() - insets.right - bar_w - 1,
        caption.y() + top,
        bar_w,
        max(0, caption.height() - top - insets.bottom - 4),
    )
    if window.scroll_bar.isVisible():
        window.scroll_bar.raise_()


def hold_on_words(window: _Window, on_words: bool) -> None:
    """Pause arrivals only over words and while selecting. Crossing the
    panel, band or edges must leave live captions running."""
    if window._drag is not None or (window.host is not None and window.host.dragging):
        on_words = False  # the window moves with the mouse: nothing to aim at
    else:
        on_words = window._selecting is not None or on_words
    if not on_words:
        window._mouse_hold_needs_reentry = False
        if window._holding:
            window.let_go()
        return
    window._hold()


def hold(window: _Window) -> None:
    """Finish the slide so held words stay fully visible."""
    # Jitter after Back to live must not re-hold until the pointer leaves.
    if (
        window.locked
        or window._mouse_hold_needs_reentry
        or window.save_strip is not None
    ):
        return
    window._holding = True
    window._hold_timer.stop()  # on the words again: not letting go
    if window.view.scroll.following and not window._view_holding():
        hold_view(window)
    window._stop_glide()


def stop_glide(window: _Window) -> None:
    window.canvas.finish_glide()


def view_holding(window: _Window) -> bool:
    return window._mouse_anchor is not None


def hold_view(window: _Window) -> None:
    """Hold the current scroll anchor while the mouse is over the words."""
    canvas, scroll = window.canvas, window.view.scroll
    lines = canvas.lines_in_view()
    if not lines:
        return
    placed = canvas.place_lines(lines)
    if placed:
        window._mouse_anchor = Anchor(placed[0].line.key, placed[0].top)
        scroll.anchor = window._mouse_anchor
        scroll.sticky = True


def let_go(window: _Window) -> None:
    """The mouse came off the words or left: the view goes live after
    `VIEW_GRACE_SEC`, unless it comes back to them first."""
    window._holding = False
    window._mouse_hold_needs_reentry = False
    if window._view_holding():
        window._hold_timer.start(round(VIEW_GRACE_SEC.value * 1000))


def let_in(window: _Window, *, animate: bool = False) -> None:
    """Release a mouse hold, unless the learner scrolled back.

    The reading grace ends with the same scroll as Back to live.
    Hiding, locking and changing hosts release the hold immediately.
    """
    window._holding = False
    window._hold_timer.stop()
    anchor, window._mouse_anchor = window._mouse_anchor, None
    if anchor is not None and window.save_strip is None:
        window._mouse_hold_needs_reentry = True
        scroll = window.view.scroll
        if scroll.anchor == anchor:  # still where the mouse held it
            if animate:
                window.go_live()
            else:
                window._follow_live()
            scroll.sticky = False
    window._wake()


def go_live(window: _Window) -> None:
    window.canvas.start_live_return()
    if window.save_strip is not None:
        window.close_save_strip()
        if window.view.scroll.following:
            return
    window._follow_live()


def follow_live(window: _Window) -> None:
    # Words may glide under a stationary pointer on the way back to live.
    window._mouse_hold_needs_reentry |= window._view_holding()
    window._hold_timer.stop()
    window._mouse_anchor = None
    window.view.scroll.follow()
    window._refresh()
    window._trace_follow("back_to_live")


def go_to_oldest(window: _Window) -> None:
    """Jump to the oldest caption kept in this window."""
    window._hold_timer.stop()
    window._mouse_anchor = None
    lines = window.canvas.lines_in_view()
    if not lines:
        return
    window.canvas.glide.stop()
    window.canvas.scroll_to(lines[0].key)
    window._refresh()
    window._reveal_scroll_bar()


def navigation_key(
    window: _Window, event: QKeyEvent, *, on_a_mac: Callable[[], bool]
) -> bool:
    """Window-level Home / Ctrl+Home (first caption) and End / Ctrl+End (live)."""
    if window.locked:
        return False
    mods = event.modifiers() & ~Qt.KeyboardModifier.KeypadModifier
    ctrl = Qt.KeyboardModifier.ControlModifier
    allowed = (
        (Qt.KeyboardModifier.NoModifier, ctrl, Qt.KeyboardModifier.MetaModifier)
        if on_a_mac()
        else (Qt.KeyboardModifier.NoModifier, ctrl)
    )
    if mods not in allowed:
        return False
    key = event.key()
    if key == Qt.Key.Key_Home:
        window.go_to_oldest()
        event.accept()
        return True
    if key == Qt.Key.Key_End:
        window.go_live()
        event.accept()
        return True
    return False


def set_live_keys(window: _Window, keys: str) -> None:
    """Cache Back to live's OS-written key for its pill and tip."""
    window.pill.set_key(keys)
    window.pill.setToolTip(live_tip(keys))
    fit_live_pill(window)


def fit_live_pill(window: _Window) -> None:
    window.pill.setText(window._live_text, window._live_short)
    window.pill.fit(window.caption_rect().width() - 12)
