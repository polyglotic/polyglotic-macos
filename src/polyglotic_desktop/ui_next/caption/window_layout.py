"""Lifecycle, placement, overlay layout, and frame stepping for `CaptionWindow`."""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import replace
from typing import TYPE_CHECKING

from PySide6.QtCore import QEvent, QRect, Qt, QTimer
from PySide6.QtWidgets import QApplication

from polyglotic_desktop.ui_next.caption.appearance import least_size, restore_minimised
from polyglotic_desktop.ui_next.caption.frames import Deadline
from polyglotic_desktop.ui_next.caption.widgets import fit_notice, pill_style
from polyglotic_desktop.ui_next.kit.above_all import CAPTION_TASKBAR
from polyglotic_desktop.ui_next.views import placement
from polyglotic_desktop.ui_next.views.arrivals import FRAME_MS
from polyglotic_desktop.ui_next.views.caption_window import intro_seconds
from polyglotic_desktop.ui_next.views.placement import Preset, Rect, Size

if TYPE_CHECKING:
    from polyglotic_desktop.ui_next.caption_window import CaptionWindow

log = logging.getLogger(__name__)


def _tr(text: str) -> str:
    return QApplication.translate("CaptionWindow", text)


class LayoutController:
    """Owns lifecycle timers, intro/seen state, placement, and frame stepping."""

    def __init__(
        self,
        window: CaptionWindow,
        *,
        reduced_motion: Callable[[], bool],
        shows_fn: Callable[..., bool],
        monotonic: Callable[[], float],
    ) -> None:
        self.window = window
        self._reduced_motion = reduced_motion
        self._shows_fn = shows_fn
        self._monotonic = monotonic
        self.seen = -1
        self.intro_until: float | None = None
        self.point_timer: QTimer | None = None

    def bind_timers(self, point_timer: QTimer) -> None:
        w = self.window
        self.tick_timer = QTimer(w, interval=FRAME_MS)
        self.tick_timer.setTimerType(Qt.TimerType.PreciseTimer)
        self.tick_timer.timeout.connect(w._tick)
        self.wake_timer = QTimer(w, singleShot=True)
        self.wake_timer.timeout.connect(w._wake)
        self.point_timer = point_timer
        point_timer.timeout.connect(self.look_for_pointer)

    def introduce(self, *, now: float | None = None) -> None:
        """Show the window briefly at its new place before idle fading resumes."""
        w = self.window
        at = self._monotonic() if now is None else now
        self.intro_until = at + intro_seconds(w.look.fade_after)
        w._settings.last_activity = at
        w.canvas.update()
        w._wake()

    def lock_spot(self) -> QRect | None:
        """Return the global screen rect of the lock glyph while locked and visible."""
        w = self.window
        if not w.locked or not w.isVisible():
            return None
        spot = w.canvas.lock_spot()
        if spot is None:
            return None
        return QRect(w.canvas.mapToGlobal(spot.topLeft()), spot.size())

    def show_window(self) -> None:
        """Resume fading timers, unlock hotspot tracking, and setup popover."""
        w = self.window
        w._closing = False
        w._wake()  # faded when it was hidden: it looks for the mouse again
        w.unlock_spot.watch(w.locked)
        if w.set_up is not None:  # over it once it's on the screen
            QTimer.singleShot(0, w, w._popovers.show_set_up)

    def handle_change_event(self, event: QEvent) -> None:
        """Restore the window immediately if Windows minimises a taskbar-less panel."""
        w = self.window
        if (
            not CAPTION_TASKBAR
            and event.type() is QEvent.Type.WindowStateChange
            and w.isMinimized()
        ):
            # Windows minimised it ("show desktop", another app): it has no
            # taskbar button to come back from, so it's back at once
            log.info("caption window %d minimised by Windows: restored", w.index)
            QTimer.singleShot(0, w, restore_minimised(w))

    def stop_timers(self) -> None:
        """Stop every recurring and single-shot timer owned by the window."""
        w = self.window
        for timer in (
            self.tick_timer,
            self.wake_timer,
            w._hold_timer,
            w._bar_idle_timer,
            w._band_in,
            w._band_out,
            w.canvas._translation_expiry,
        ):
            timer.stop()
        w._watch.stop()
        w._watch.leave()
        w.unlock_spot.watch(False)
        w.tips.hide()

    def prepare_close(self) -> None:
        """Tear down transient UI, timers, and held state before closing."""
        w = self.window
        w._closing = True
        w._mark_feedback.stop()
        self.stop_timers()
        w.held.clear()
        w._interactions.watch_line_keys(False)
        w.close_save_strip()
        w._playback.stop()
        w.close_settings()
        if w.set_up is not None:
            w.set_up.close()
        w.canvas.finish_glide()

    def hide_window(self) -> None:
        """Clean up active gestures, popovers, and cached panel images when hidden."""
        w = self.window
        w._mark_feedback.stop()
        w.close_save_strip()
        w.hidden.emit()
        w.canvas.finish_glide()
        w.let_in()
        w._watch.stop()
        w._watch.leave()
        w.unlock_spot.watch(False)
        w.close_settings()  # hidden (Ctrl+Alt+H) or closed: so is its popover
        if w.set_up is not None:  # asked again when it shows
            w.set_up.hide()
        w._interactions.let_go_of_word()
        w.canvas._paint.forget_panel()  # its memory: a window's size, four times over
        if w.card is not None:
            w.card.closed_with(w)  # and a card pinned from it

    def start_place(self) -> Rect:
        """Compute the initial window geometry from saved choices or preset slot."""
        w = self.window
        area = w._primary()
        choices = w.choices
        preset = (
            choices.preset
            if choices.preset is not Preset.CUSTOM
            else Preset.BOTTOM_CENTRE
        )
        default = placement.slot(preset, area, placement.default_size(area), w.index)
        if choices.geometry is None:
            wide = min(area.width, max(default.width, w._band.full_strip_least()))
            if wide > default.width:
                default = placement.clamped(replace(default, width=wide), area)
        return placement.at_start(choices.geometry, choices.preset, w._areas(), default)

    def wide_enough(self, rect: Rect) -> Rect:
        """Ensure `rect` is at least the minimum width for the current text size."""
        w = self.window
        least = w._minimum().width
        if rect.width >= least:
            return rect
        return placement.clamped(replace(rect, width=least), w._area(rect))

    def keep_wide_enough(self) -> None:
        """Widen a standalone window if a text-size change made it narrower than minimum."""
        w = self.window
        if w.host is None and w.caption_rect().width() < w._minimum().width:
            w._set_place(w._place())

    def minimum_size(self, min_panel: Size) -> Size:
        """Room for the captions and the strip's icons."""
        least = least_size(min_panel)
        return Size(max(least.width, self.window.strip_least()), least.height)

    def sync_pill_style(self) -> None:
        sheet = pill_style()
        if self.window.pill.styleSheet() != sheet:
            self.window.pill.setStyleSheet(sheet)

    def refresh(self, *, place: bool = True) -> None:
        """Sync the Back to live pill, scroll bar, overlays, and canvas repaint."""
        w = self.window
        if w._settings.batching:
            return
        pill_was_visible = w.pill.isVisible()
        lines = w.view.lines
        w.frames.retain_links(lines)
        if w.view.scroll.following or not lines:
            self.seen = lines[-1].key if lines else -1
            w.pill.hide()
        else:
            new = sum(1 for line in lines if line.key > self.seen)
            w._scroll.live_text = (
                _tr("Back to live · {n} new").format(n=new)
                if new
                else _tr("Back to live")
            )
            self.sync_pill_style()
            w.pill.show()
        if not w._scroll.live_short:
            w._scroll.live_short = _tr(
                "Back to live"
            )  # after the count's: the .ts order
        if place:
            self.place_overlays()
        w._scroll.sync_bar()
        w.canvas.update()
        if pill_was_visible != w.pill.isVisible():
            w._trace_follow("pill_shown" if w.pill.isVisible() else "pill_hidden")

    def place_overlays(self) -> None:
        """Position the scroll bar, Back to live pill, notices, and floating actions."""
        w = self.window
        w._scroll.place_bar()
        caption = w.caption_rect()
        if w.pill.isVisible():
            w._scroll.fit_live_pill()
            w.pill.adjustSize()
            w.pill.move(
                caption.x() + (caption.width() - w.pill.width()) // 2,
                caption.bottom() - w.pill.height() - 5,
            )
            w.pill.raise_()
        if w.host is not None:
            w.host.place_notice()
        else:
            if w.notice.isVisible():
                fit_notice(w.notice, caption.width())
                at = w._notice_display.place()
                if at != w.notice.pos():
                    w.notice.move(at)
                w.notice.raise_()
            w._notice_display.sync_notice_foot()
        if w._pointer.hovered_line is not None or w.line_actions.isVisible():
            w._interactions.place_line_actions()
        if w.kept_notice.isVisible():
            w._notice_display.place_kept_notice()
        if (strip := w._interactions.visible_save_strip()) is not None:
            strip.raise_()
        w._mark_feedback.place_undo()

    def place_line_actions(self) -> None:
        self.window._interactions.place_line_actions()

    def tick(self, *, now: float | None = None, reduced: bool | None = None) -> None:
        """Advance fades, listening sweep, scroll-bar opacity, and notices."""
        w = self.window
        at = self._monotonic() if now is None else now
        is_reduced = self._reduced_motion() if reduced is None else reduced
        deadline = Deadline(at)
        moving = w.frames.tick(w.clock(), deadline)
        if w.mark_showing:
            w._settings.last_activity = at  # speech heard: not quiet
            if not is_reduced:
                moving = True  # the bar sweeps; still, it needs no frames
                if w.canvas.mark_rect is not None:
                    w.canvas.update(w.canvas.mark_rect)
        moving = moving or w._scroll.step_bar_fade(w.clock())
        w._notice_display.show(at)
        fade_after = w.look.fade_after
        line = w._notice_display.line()
        awake = (
            w.always_shown
            or w.record_button.isChecked()
            or (line is not None and line.isVisible())
            or w.band_shown
            or w.hovered
            or w.pointed
            or not w.view.scroll.following
            or w.mark_showing
            or w.notices.paused
            or w.set_up is not None
        )
        quiet = at - w._settings.last_activity
        intro = self.intro_until
        introducing = intro is not None and at < intro
        target = (
            1.0
            if self._shows_fn(
                awake=awake,
                introducing=introducing,
                empty=not w.view.lines,
                quiet=quiet,
                fade_after=fade_after,
            )
            else 0.0
        )
        alpha = w.frames.opacity(at, w._settings.alpha, target)
        if alpha != w._settings.alpha:
            w._settings.alpha = alpha
            if w.host is not None:
                w.host.follow_alpha()  # it fades when every column would
            elif not w.in_study:
                w.setWindowOpacity(w._settings.alpha)
            if w._settings.alpha == 0.0 and fade_after is None:  # gone, fading off
                log.info(
                    "caption window %d faded out with fading off: %s",
                    w.index,
                    "nothing to read" if not w.view.lines else "unexpected",
                )
        moving = moving or w._settings.alpha != target
        if intro is not None and not introducing and w._settings.alpha == 0.0:
            self.intro_until = None  # its first seconds are over
            w.canvas.update()
        if moving:
            return
        self.tick_timer.stop()  # still: woken when the next thing is due
        faded = w._settings.alpha < 1.0 and not w.locked and w.isVisible()
        if faded:
            w._watch.watch_faded()
        deadline.include(w._notice_display.next_change(at))
        if not awake:
            if fade_after and w._settings.alpha > 0.0:
                deadline.include(w._settings.last_activity + fade_after)
            deadline.include(intro)
        delay = deadline.delay_ms()
        if delay is not None:
            self.wake_timer.start(delay)

    def look_for_pointer(self) -> None:
        """Poll pointer position while faded because click-through suppresses enters."""
        w = self.window
        if w.locked or not w.isVisible():
            w._watch.stop()
            return
        on = w.window().geometry().contains(w.pointer())
        if w._watch.observe(on):
            w._wake()
        if not w.pointed and w._settings.alpha >= 1.0 and self.point_timer is not None:
            self.point_timer.stop()
