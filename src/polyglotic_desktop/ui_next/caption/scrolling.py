"""Overlay scroll bar, reading holds and navigation back to live."""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Protocol

from PySide6.QtCore import QObject, QPointF, Qt
from PySide6.QtGui import QKeyEvent

from polyglotic_desktop.ui_next import canvas_host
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
    _hover_hold: canvas_host.HoverHoldController
    _live_short: str
    _live_text: str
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
    def _follow_live(self) -> None: ...
    def _refresh(self) -> None: ...
    def _stop_glide(self) -> None: ...
    def _trace_follow(self, action: str) -> None: ...
    def _wake(self) -> None: ...
    def close_save_strip(self) -> None: ...
    def go_live(self) -> None: ...
    def go_to_oldest(self) -> None: ...
    def inner_sides(self) -> tuple[bool, bool]: ...


def make_hover_hold(window: _Window) -> canvas_host.HoverHoldController:
    assert isinstance(window, QObject)
    return canvas_host.HoverHoldController(
        window,
        lambda: window.view.scroll,
        lambda: hold_anchor(window),
        lambda: not window.locked and window.save_strip is None,
        lambda animate: window.go_live() if animate else window._follow_live(),
        can_release=lambda: window.save_strip is None,
        on_hold=window._stop_glide,
        after_let_in=lambda _released: window._wake(),
        preserve_sticky=False,
        animate_on_timeout=True,
        timer=window._hold_timer,
    )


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
    reveal_scroll_bar(window)


def on_bar_released(window: _Window) -> None:
    window._gestures.end_scroll()
    if bar_pinned(window):
        reveal_scroll_bar(window)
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
            reveal_scroll_bar(window)
        else:
            schedule_bar_idle(window)
    elif in_edge and window.scroll_bar.isHidden():
        reveal_scroll_bar(window)


def sync_bar(window: _Window, *, revealing: bool = False) -> None:
    """Keep the overlay scroll bar's range, position and visibility in step."""
    bar = window.scroll_bar
    # Measuring a hidden overlay would lay out captions on every arrival.
    # Its first wheel or edge event measures the current page before showing it.
    if bar.isHidden() and not revealing:
        return
    metrics = window.canvas.scroll_bar_metrics()
    canvas_host.sync_scroll_bar(
        bar, metrics, lambda flag: setattr(window, "_bar_syncing", flag)
    )
    idle = (
        not bar.isHidden()
        and not bar_pinned(window)
        and window.frames.bar_idle_until is None
        and window.frames.bar_fade_start is None
    )
    if metrics[0] <= 0 or window.locked or idle:
        hide_scroll_bar(window)


def bar_moved(window: _Window, value: int) -> None:
    if window._bar_syncing:
        return
    window.canvas.finish_glide()
    canvas_host.apply_bar_move(
        value,
        window.scroll_bar.maximum(),
        window.canvas.lines_in_view(),
        window.view.scroll,
        window._hover_hold,
        window.canvas.scroll_to,
        restore_sticky=False,
    )
    window._refresh()
    reveal_scroll_bar(window)


def wheel_scroll(window: _Window, notches: float) -> None:
    was_following = window.view.scroll.following
    window._hover_hold.anchor = None
    window.canvas.scroll_by(notches * 48)
    window._hover_hold.needs_reentry |= window.view.scroll.following
    if was_following and not window.view.scroll.following:
        window._trace_follow("scrolled_back")
    window._refresh()


def window_insets(window: _Window) -> PanelInsets:
    inner_left, inner_right = window.inner_sides()
    return panel_insets(
        window.look.background, inner_left=inner_left, inner_right=inner_right
    )


def place_bar(window: _Window) -> None:
    insets = window_insets(window)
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
    if on_words:
        window._hover_hold.hold()
    else:
        window._hover_hold.hold_on_words(False)


def hold_anchor(window: _Window) -> Anchor | None:
    """The current top visible caption anchor for a hover hold."""
    lines = window.canvas.lines_in_view()
    if not lines:
        return None
    placed = window.canvas.place_lines(lines)
    return Anchor(placed[0].line.key, placed[0].top) if placed else None


def go_live(window: _Window) -> None:
    window.canvas.start_live_return()
    if window.save_strip is not None:
        window.close_save_strip()
        if window.view.scroll.following:
            return
    window._follow_live()


def follow_live(window: _Window) -> None:
    # Words may glide under a stationary pointer on the way back to live.
    window._hover_hold.release(restore_sticky=False, reentry=window._hover_hold.active)
    window.view.scroll.follow()
    window._refresh()
    window._trace_follow("back_to_live")


def go_to_oldest(window: _Window) -> None:
    """Jump to the oldest caption kept in this window."""
    window._hover_hold.release(restore_sticky=False, reentry=False)
    lines = window.canvas.lines_in_view()
    if not lines:
        return
    window.canvas.glide.stop()
    window.canvas.scroll_to(lines[0].key)
    window._refresh()
    reveal_scroll_bar(window)


def navigation_key(
    window: _Window, event: QKeyEvent, *, on_a_mac: Callable[[], bool]
) -> bool:
    """Window-level Home / Ctrl+Home (first caption) and End / Ctrl+End (live)."""
    if window.locked:
        return False
    ctrl = Qt.KeyboardModifier.ControlModifier
    allowed = (
        (Qt.KeyboardModifier.NoModifier, ctrl, Qt.KeyboardModifier.MetaModifier)
        if on_a_mac()
        else (Qt.KeyboardModifier.NoModifier, ctrl)
    )
    return canvas_host.handle_navigation_key(
        event, window.go_to_oldest, window.go_live, home_end_modifiers=allowed
    )


def set_live_keys(window: _Window, keys: str) -> None:
    """Cache Back to live's OS-written key for its pill and tip."""
    window.pill.set_key(keys)
    window.pill.setToolTip(live_tip(keys))
    fit_live_pill(window)


def fit_live_pill(window: _Window) -> None:
    window.pill.setText(window._live_text, window._live_short)
    window.pill.fit(window.caption_rect().width() - 12)
