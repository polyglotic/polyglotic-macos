"""Settings, look, locking, and host-switching controller for `CaptionWindow`."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
from typing import TYPE_CHECKING

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from polyglotic_desktop.core.learning.vocabulary import Changed
from polyglotic_desktop.perf import spans, trace
from polyglotic_desktop.ui_next.caption import presentation
from polyglotic_desktop.ui_next.caption.widgets import band_style
from polyglotic_desktop.ui_next.caption.wording import first_locked_text, locked_text
from polyglotic_desktop.ui_next.kit.above_all import (
    CAPTION_WINDOW_FLAGS as WINDOW_FLAGS,
)
from polyglotic_desktop.ui_next.kit.above_all import (
    REGULAR_CAPTION_FLAGS,
    set_click_through,
    to_qrect,
)
from polyglotic_desktop.ui_next.views import placement
from polyglotic_desktop.ui_next.views.caption_window import CaptionLook
from polyglotic_desktop.ui_next.views.placement import Preset, Size

if TYPE_CHECKING:
    from polyglotic_desktop.core.listening.captions import CaptionUpdate, Language
    from polyglotic_desktop.core.listening.sources import SourceId, SourceLabel
    from polyglotic_desktop.ui_next.caption_window import CaptionWindow
    from polyglotic_desktop.ui_next.joined_window import JoinedWindow


def _tr(text: str) -> str:
    return QApplication.translate("CaptionWindow", text)


class SettingsController:
    """Owns batching, zoom ratio, idle activity timestamp, and fade alpha."""

    def __init__(self, window: CaptionWindow) -> None:
        self.window = window
        self.batching = False
        self.wheel_zoom_ratio: float | None = None
        self.last_activity = 0.0
        self.alpha = 1.0

    def receive(self, update: CaptionUpdate) -> bool:
        """Apply `update` immediately into `window.view` if it belongs here."""
        w = self.window
        if update.source_id not in w.view.sources:
            return False
        with w._atomic_caption_paint():
            if not self.into_view(update):
                return False
            self.apply_changed(new_caption=True)
            return True

    def into_view(self, update: CaptionUpdate) -> bool:
        """Apply `update` into `window.view` and mark its timeline entry."""
        w = self.window
        if update.times is not None and update.source_id in w.view.sources:
            trace.tracer().windowed(update.times.seq)
        return w.view.apply(update)

    def apply_changed(self, new_caption: bool, *, now: float | None = None) -> None:
        """Handle view updates after captions changed."""
        w = self.window
        with w._atomic_caption_paint():
            if new_caption:
                self.last_activity = w.clock() if now is None else now
                w._popovers.set_up_heard()
            presentation.sync_size_languages(w)
            w._refresh()
            w.frames.clear_retired(w.view.retired)
            w._note_arrivals()
            w.frames.note_corrections(w.clock())
            w._wake()

    def restyle(self) -> None:
        """Reapply chrome stylesheets, glyphs, and overlay sizing."""
        w = self.window
        band_sheet = band_style(w.bar)
        if w.band.styleSheet() != band_sheet:
            w.band.setStyleSheet(band_sheet)
        w.tag.ink = w.bar
        if w.notice.isVisible():
            w._notice_display.sync_style()
        if w.pill.isVisible():
            w._layout.sync_pill_style()
        w.scroll_bar.set_ink(w.bar, transparent_panel=w.look.opacity < 0.25)
        w._band.draw_glyphs()
        w._interactions.style_line_actions()
        w._interactions.draw_line_action_glyphs()
        w.local_view.restyle()
        w._mark_feedback.restyle(w.look.background)
        if w.tag.isVisible():
            w.tag.restyle()
        w._fit_band()
        w._layout.keep_wide_enough()
        w._layout.place_overlays()  # its notice and Back to live, measured again
        w.canvas.update()

    def set_look(self, look: CaptionLook) -> None:
        """Apply a new global look while preserving local view overrides."""
        w = self.window
        if look == w.look:
            return
        was_enabled = w.updatesEnabled()
        if was_enabled:
            w.setUpdatesEnabled(False)
        try:
            previous = w.local_view.look
            previous_display = w.local_view.display
            w.look = look
            w.local_view.follow(look)
            w._popovers.refresh()
            w._popovers.show_links()
            if previous_display != w.local_view.display:
                w._apply_view(previous)
            elif look.background != previous.background:
                self.restyle()
        finally:
            if was_enabled:
                w.setUpdatesEnabled(True)

    def set_labels(self, labels: Mapping[SourceId, SourceLabel], you: str) -> None:
        """Update source labels and refresh title, controls, and canvas."""
        w = self.window
        own = labels.get(w.source)
        if own is not None and own != w.label:
            w.label = own
            w.setWindowTitle(_tr("{app} captions").format(app=own.name))
        w.labels = presentation.source_labels(w, labels, you, w.labels)
        w._configure_view()
        w._band.sync_controls()  # the title, the tag, "Stop captioning ..."
        w._refresh()

    def learning_changed(self, what: str) -> None:
        """Invalidate saved-occurrence caches and refresh learning marks."""
        w = self.window
        if what == Changed.SENTENCES:
            w._unsaved_occurrences.clear()
            w._line_bookmarks.learning_changed()
        w._presentation.learning_changed(w.marks, what, w._refresh)

    def set_language_sizes(self, sizes: Mapping[Language, float]) -> None:
        """Update per-language font sizes and refresh layout and controls."""
        w = self.window
        if sizes == w.language_sizes:
            return
        w.language_sizes = dict(sizes)
        w.canvas.engine = w._presentation.engine(presentation.style(w))
        presentation.sync_size_languages(w)
        presentation.sync_size_controls(w, w.controls)
        w._popovers.refresh()
        w._refresh()

    def set_text_sizes(
        self,
        caption: float,
        translation: float,
        *,
        zoom_ratio: float | None = None,
    ) -> None:
        """Persist new caption and translation text sizes and repaint immediately."""
        w = self.window
        choices = presentation.text_sizes(w.view, w.choices, caption, translation)
        if choices is None:
            return
        self.wheel_zoom_ratio = zoom_ratio
        w.choices = choices
        w._presentation.update_layout()
        presentation.sync_size_controls(w, w.controls)
        w._refresh()
        w.canvas.repaint()
        w._band.tip_text_size()
        if w.popover is not None and w.popover.isVisible():
            w.popover.refresh()
        w.changed.emit()

    def step_text_sizes(self, step: int) -> None:
        """Step text sizes by wheel zoom increment."""
        w = self.window
        sizes = presentation.step_sizes(
            w,
            step,
            self.wheel_zoom_ratio,
            holding=w._scroll.hover_hold.active,
            hovered=w._pointer.hovered_line,
            request_size=w.language_size_wanted.emit,
        )
        if sizes is None:
            return
        caption, ratio = sizes
        with spans.span("caption_window.text_size"):
            self.set_text_sizes(caption, caption * ratio, zoom_ratio=ratio)

    def set_language(self, code: str) -> None:
        """Update this window's translation language."""
        w = self.window
        choices = presentation.translation_language(w.choices, code)
        if choices is None:
            return
        with spans.span("caption_window.language"):
            w.choices = choices
            w._configure_view()
            presentation.sync_size_languages(w)
            w._refresh()
            if not self.batching:
                w.canvas.repaint()
        w._band.sync_controls()
        w.changed.emit()
        w.language_changed.emit()

    def set_spoken_language(self, code: str | None) -> None:
        """Update the spoken language override for this window's app."""
        w = self.window
        choices = presentation.spoken_language(w.choices, code)
        if choices is None:
            return
        w.choices = choices
        presentation.sync_size_languages(w)
        w._band.sync_controls()
        w.changed.emit()
        w.language_changed.emit()

    def set_show_mic(self, on: bool) -> None:
        """Show or hide the microphone source inside this window."""
        w = self.window
        if on == w.choices.show_mic:
            return
        w.choices = replace(w.choices, show_mic=on)
        w.view.show_sources(w._sources())
        w._band.sync_controls()
        if w.host is not None:
            w.host.columns[0]._interactions.count_side_panel()
            w.host.strips_changed()
        else:
            w._interactions.count_side_panel()
        w.changed.emit()
        w.mic_changed.emit()
        w._trace_follow("source_filter_changed")

    def set_preset(self, preset: Preset) -> None:
        """Move to a named placement preset while keeping the current size."""
        w = self.window
        area = w._area()
        caption = w.caption_rect()
        size = Size(caption.width(), caption.height())
        rect = placement.slot(preset, area, size)
        w.choices = replace(w.choices, preset=preset, geometry=rect)
        w._set_place(rect)
        w.changed.emit()

    def reset_position(self) -> None:
        """Reset placement to the default Bottom centre slot and size."""
        w = self.window
        area = w._primary()
        rect = placement.slot(
            Preset.BOTTOM_CENTRE, area, placement.default_size(area), w.index
        )
        w.choices = replace(w.choices, preset=Preset.BOTTOM_CENTRE, geometry=None)
        w._set_place(rect)
        w.introduce()  # shown where it now is
        w.changed.emit()

    def set_locked(
        self,
        locked: bool,
        at_length: bool = False,
        *,
        first_locked_sec: float,
        locked_sec: float,
    ) -> None:
        """Toggle click-through locking and associated hover/notice state."""
        w = self.window
        if locked == w.locked:
            return
        w.locked = locked
        if w.isWindow():  # a column passes clicks through with its window
            set_click_through(w, locked)  # re-mapped, never live
        if locked:
            w._mark_feedback.stop()
            w._interactions.close_save_strip()
            w.unsetCursor()
            if w.resize_hint is not None:
                w.resize_hint.hide()
            w.hovered = False
            w._interactions.clicked_line = None
            w._watch.leave()
            w._scroll.hide_scroll_bar()
            w._scroll.hover_hold.let_in()
            w._watch.stop()
            w._interactions.let_go_of_word()
            w._show_band(False)
            w._scroll.go_live()
            if at_length:
                w.show_notice(first_locked_text(w.unlock_keys), first_locked_sec)
            else:
                w.show_notice(locked_text(w.unlock_keys), locked_sec)
        w.unlock_spot.watch(locked and w.isVisible())
        w._popovers.show_set_up()  # not over a locked window: clicks pass through it
        w.canvas.update()
        w._wake()

    def set_host(self, host: JoinedWindow | None, *, notify: bool = True) -> None:
        """Reparent between standalone top-level and joined-window column."""
        w = self.window
        if host is w.host:
            return
        w._interactions.close_save_strip()
        w.leave_study()
        w.close_settings()
        w._interactions.let_go_of_word()
        w._popovers.changing_host()
        w._show_band(False)
        w.hovered = False
        w._scroll.hover_hold.let_in()
        w.close_side_panel()
        flags = (
            (WINDOW_FLAGS if w.look.on_top else REGULAR_CAPTION_FLAGS)
            if host is None
            else Qt.WindowType.Widget
        )
        w._reparent(host, flags)
        w.host = host
        if host is None:
            w.setWindowOpacity(self.alpha)
            w.setGeometry(to_qrect(w._layout.start_place()))
        if notify:
            w.host_changed()
        w.introduce()  # joined, or back at its own place: shown there

    def after_side_panel_toggle(self) -> None:
        """Keep the strip visible if the pointer is still over this window."""
        w = self.window
        w._interactions.sync_side_panel_button(w._panel_button_label())
        if (
            not w.locked
            and w.isVisible()
            and w.caption_rect().contains(w.mapFromGlobal(w.pointer()))
        ):
            w.hovered = True
            w._band_out.stop()
            w._band.show(True)
            if not w._still_over.isActive():
                w._still_over.start()
