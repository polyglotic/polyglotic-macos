"""Overlay scroll bar, reading holds, and back-to-live controller."""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QWidget

from polyglotic_desktop.os_words import on_a_mac
from polyglotic_desktop.ui_next import canvas_host
from polyglotic_desktop.ui_next.caption import gestures
from polyglotic_desktop.ui_next.caption.panel_paint import (
    PanelInsets,
    band_bottom_y,
    panel_insets,
)
from polyglotic_desktop.ui_next.render.caption_surface import PAD
from polyglotic_desktop.ui_next.render.live_pill import live_tip
from polyglotic_desktop.ui_next.views.card_window_defaults import (
    CARD_BAR_PX,
    SCROLL_BAR_EDGE_PX,
)
from polyglotic_desktop.ui_next.views.scroll import Anchor

if TYPE_CHECKING:
    from PySide6.QtCore import QPointF
    from PySide6.QtGui import QKeyEvent

    from polyglotic_desktop.ui_next.caption_window import CaptionWindow as _Window


def make_hover_hold(window: _Window) -> canvas_host.HoverHoldController:
    assert isinstance(window, QWidget)
    return canvas_host.HoverHoldController(
        window,
        lambda: window.view.scroll,
        lambda: hold_anchor(window),
        lambda: not window.locked and window.save_strip is None,
        lambda animate: window.go_live() if animate else window._follow_live(),
        can_release=lambda: window.save_strip is None,
        card_holds=lambda: (
            window.card is not None
            and window.isVisible()
            and window.card.holds_source(window)
        ),
        on_acquire=lambda: window.canvas.hold_frame(),
        after_let_in=lambda _released: window._wake(),
        preserve_sticky=False,
        animate_on_timeout=True,
        timer=window._hold_timer,
    )


def hold_anchor(window: _Window) -> Anchor | None:
    """Invert the paint translation. The band clips ink without moving it."""
    canvas = window.canvas
    foot = canvas.height() - PAD
    current = {line.key: line for line in window.view.lines}
    for line, laid, rect in canvas.placed:
        top = rect.top()
        end = min(foot, rect.bottom())
        if current.get(line.key) != line or max(top, canvas.clear_top) >= end:
            continue
        if (block := canvas.painted_blocks.get(line.key)) and not block.opacity:
            continue
        for row in laid.rows:
            bounds = row.layout.boundingRect()
            y = top + row.top
            if (
                row.opacity
                and y + bounds.bottom() > canvas.clear_top
                and y + bounds.top() < end
            ):
                return Anchor(line.key, top - PAD)
    return None


class ScrollController:
    """Owns scroll-bar sync, Back to live pill labels, and hover-hold state."""

    def __init__(
        self, window: _Window, *, is_mac: Callable[[], bool] = on_a_mac
    ) -> None:
        self.window = window
        self._is_mac = is_mac
        self.bar_syncing = False
        self.live_text = ""
        self.live_short = ""
        self.hover_hold: canvas_host.HoverHoldController

    def bind_hover_hold(self) -> canvas_host.HoverHoldController:
        self.hover_hold = make_hover_hold(self.window)
        return self.hover_hold

    def bar_pinned(self) -> bool:
        """The pointer is over the bar or right edge, or dragging the thumb."""
        return self.window._watch.over_bar or self.window.scroll_bar.isSliderDown()

    def hide_scroll_bar(self) -> None:
        w = self.window
        w._gestures.end_scroll()
        w._bar_idle_timer.stop()
        w.frames.cancel_bar_fade()
        w.scroll_bar.set_opacity(0.0)
        if not w.scroll_bar.isHidden():
            w.scroll_bar.hide()

    def reveal_scroll_bar(self) -> None:
        """Show the overlay scroll bar and schedule its idle fade-out."""
        w = self.window
        if w.scroll_bar.isHidden() and not w.locked:
            self.sync_bar(revealing=True)
        if w.locked or w.scroll_bar.maximum() <= 0:
            self.hide_scroll_bar()
            return
        w.scroll_bar.set_opacity(1.0)
        if w.scroll_bar.isHidden():
            self.place_bar()
            w.scroll_bar.show()
            w.scroll_bar.raise_()
        if self.bar_pinned():
            w._bar_idle_timer.stop()
            w.frames.cancel_bar_fade()
        else:
            self.schedule_bar_idle()

    def schedule_bar_idle(self) -> None:
        w = self.window
        if not w.scroll_bar.isHidden() and not self.bar_pinned():
            w._bar_idle_timer.start(w.frames.bar_idle_ms(w.clock()))

    def on_bar_idle(self) -> None:
        w = self.window
        if w.scroll_bar.isHidden() or self.bar_pinned():
            w.frames.cancel_bar_fade()
        elif w.frames.start_bar_fade(w.clock()):
            w._wake()
        else:
            self.hide_scroll_bar()

    def step_bar_fade(self, now: float) -> bool:
        w = self.window
        if w.scroll_bar.isHidden():
            w.frames.bar_fade_start = None
        elif w.locked or w.scroll_bar.maximum() <= 0:
            self.hide_scroll_bar()
        elif self.bar_pinned():
            w._bar_idle_timer.stop()
            w.frames.cancel_bar_fade()
            w.scroll_bar.set_opacity(1.0)
        else:
            alpha = w.frames.step_bar_fade(now)
            if alpha is not None:
                w._bar_idle_timer.stop()
                if alpha > 0:
                    w.scroll_bar.set_opacity(alpha)
                    return True
                self.hide_scroll_bar()
        return False

    def on_bar_pressed(self) -> None:
        self.window._gestures.scroll()
        self.reveal_scroll_bar()

    def on_bar_released(self) -> None:
        self.window._gestures.end_scroll()
        if self.bar_pinned():
            self.reveal_scroll_bar()
        else:
            self.schedule_bar_idle()

    def update_bar_edge_hover(self, pos: QPointF) -> None:
        w = self.window
        in_edge = (
            not w.locked
            and w._gestures.state is gestures.Motion.IDLE
            and gestures.near_scroll_bar(
                pos, w.caption_rect(), SCROLL_BAR_EDGE_PX.value
            )
        )
        if w._watch.track_content(in_edge):
            if in_edge:
                self.reveal_scroll_bar()
            else:
                self.schedule_bar_idle()
        elif in_edge and w.scroll_bar.isHidden():
            self.reveal_scroll_bar()

    def sync_bar(self, *, revealing: bool = False) -> None:
        """Keep the overlay scroll bar's range, position and visibility in step."""
        w = self.window
        bar = w.scroll_bar
        # Measuring a hidden overlay would lay out captions on every arrival.
        # Its first wheel or edge event measures the current page before showing it.
        if bar.isHidden() and not revealing:
            return
        metrics = w.canvas._layout.scroll_bar_metrics()
        canvas_host.sync_scroll_bar(
            bar, metrics, lambda flag: setattr(self, "bar_syncing", flag)
        )
        idle = (
            not bar.isHidden()
            and not self.bar_pinned()
            and w.frames.bar_idle_until is None
            and w.frames.bar_fade_start is None
        )
        if metrics[0] <= 0 or w.locked or idle:
            self.hide_scroll_bar()

    def bar_moved(self, value: int) -> None:
        w = self.window
        if self.bar_syncing:
            return
        w.canvas.finish_glide()
        canvas_host.apply_bar_move(
            value,
            w.scroll_bar.maximum(),
            w.canvas.lines_in_view(),
            w.view.scroll,
            self.hover_hold,
            w.canvas.scroll_to,
            restore_sticky=False,
        )
        if w.view.scroll.following:
            w.canvas.resume_live()
        w._refresh()
        self.reveal_scroll_bar()

    def wheel_scroll(self, notches: float) -> None:
        w = self.window
        was_following = w.view.scroll.following
        self.hover_hold.anchor = None
        w.canvas.scroll_by(notches * 48)
        self.hover_hold.needs_reentry |= w.view.scroll.following
        if was_following and not w.view.scroll.following:
            w._trace_follow("scrolled_back")
        w._refresh()

    def window_insets(self) -> PanelInsets:
        w = self.window
        inner_left, inner_right = w.inner_sides()
        return panel_insets(
            w.look.background, inner_left=inner_left, inner_right=inner_right
        )

    def place_bar(self) -> None:
        w = self.window
        insets = self.window_insets()
        top = band_bottom_y(w.look.background) + 2 if w.band_shown else insets.top + 4
        bar_w = max(2, round(CARD_BAR_PX.value))
        caption = w.caption_rect()
        w.scroll_bar.setGeometry(
            caption.right() - insets.right - bar_w - 1,
            caption.y() + top,
            bar_w,
            max(0, caption.height() - top - insets.bottom - 4),
        )
        if w.scroll_bar.isVisible():
            w.scroll_bar.raise_()

    def hold_on_words(self, on_words: bool) -> None:
        """Pause arrivals only over words and while selecting. Crossing the
        panel, band or edges must leave live captions running."""
        w = self.window
        if w._drag is not None or (w.host is not None and w.host.dragging):
            on_words = False  # the window moves with the mouse: nothing to aim at
        else:
            on_words = w._selecting is not None or on_words
        if on_words:
            self.hover_hold.hold()
        else:
            self.hover_hold.hold_on_words(False)

    def go_live(self) -> None:
        w = self.window
        w.canvas.start_live_return()
        if w.save_strip is not None:
            w._interactions.close_save_strip()
            if w.view.scroll.following:
                return
        self.follow_live()

    def follow_live(self) -> None:
        w = self.window
        # Words may glide under a stationary pointer on the way back to live.
        self.hover_hold.release(restore_sticky=False, reentry=self.hover_hold.active)
        w.view.scroll.follow()
        w.canvas.resume_live()
        w._refresh()
        w._trace_follow("back_to_live")

    def go_to_oldest(self) -> None:
        """Jump to the oldest caption kept in this window."""
        w = self.window
        self.hover_hold.release(restore_sticky=False, reentry=False)
        lines = w.canvas.lines_in_view()
        if not lines:
            return
        w.canvas.glide.stop()
        w.canvas.scroll_to(lines[0].key)
        w._refresh()
        self.reveal_scroll_bar()

    def navigation_key(self, event: QKeyEvent) -> bool:
        """Window-level Home / Ctrl+Home (first caption) and End / Ctrl+End (live)."""
        if self.window.locked:
            return False
        ctrl = Qt.KeyboardModifier.ControlModifier
        allowed = (
            (Qt.KeyboardModifier.NoModifier, ctrl, Qt.KeyboardModifier.MetaModifier)
            if self._is_mac()
            else (Qt.KeyboardModifier.NoModifier, ctrl)
        )
        return canvas_host.handle_navigation_key(
            event, self.go_to_oldest, self.go_live, home_end_modifiers=allowed
        )

    def set_live_keys(self, keys: str) -> None:
        """Cache Back to live's OS-written key for its pill and tip."""
        self.window.pill.set_key(keys)
        self.window.pill.setToolTip(live_tip(keys))
        self.fit_live_pill()

    def fit_live_pill(self) -> None:
        self.window.pill.setText(self.live_text, self.live_short)
        self.window.pill.fit(self.window.caption_rect().width() - 12)
