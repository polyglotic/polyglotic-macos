"""Scroll, navigation, hover hold, palette, look, reading, and tone owner for CaptionLineCanvas."""

from __future__ import annotations

import bisect
import contextlib
from collections.abc import Callable, Sequence
from typing import TYPE_CHECKING

from PySide6.QtCore import QBasicTimer, Qt, QTimerEvent
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QWidget

from polyglotic_desktop.perf import spans
from polyglotic_desktop.ui_next import canvas_host
from polyglotic_desktop.ui_next.lookup_card import LookupCard
from polyglotic_desktop.ui_next.render.caption_marks import CaptionMarks, Learner, Panel
from polyglotic_desktop.ui_next.render.stream_canvas import StreamCanvas
from polyglotic_desktop.ui_next.surfaces.canvas_types import (
    PAD,
    SEARCH_JUMP_FLASH_MS,
    TranscriptColors,
    _style_for,
    reduced_motion,
)
from polyglotic_desktop.ui_next.views.caption_window import CaptionLook
from polyglotic_desktop.ui_next.views.captions import Line
from polyglotic_desktop.ui_next.views.scroll import Anchor, Placed, scroll_bar_metrics
from polyglotic_desktop.ui_next.views.sentence_links import effective_word_links
from polyglotic_desktop.ui_next.views.surface_display import SurfaceDisplay

if TYPE_CHECKING:
    from polyglotic_desktop.core.listening.timing import CaptionId
    from polyglotic_desktop.ui_next.surfaces.canvas_types import CaptionSurface
    from polyglotic_desktop.ui_next.transcript_canvas import (
        CaptionLineCanvas as _Canvas,
    )


class CanvasState[S: CaptionSurface]:
    """Owns hover hold, look/display/theme state, flash/glide timers, card, and scrollbar sync."""

    def __init__(
        self,
        canvas: _Canvas[S],
        look: CaptionLook,
        learner: Learner | None,
        *,
        is_valid: Callable[[object], bool],
    ) -> None:
        self._canvas = canvas
        self._is_valid = is_valid
        self.translucent_background = False
        self.panel_opacity = 1.0
        self.theme_colors: TranscriptColors | None = None
        self.look = look
        self.display: SurfaceDisplay | None = None
        self.saved_word_marks = CaptionMarks(learner)
        self.card: LookupCard | None = None
        self.hover_pause_enabled = True
        self.hover_suppressed = False
        self.hold_timer = QBasicTimer()
        self.hover_hold = canvas_host.HoverHoldController(
            canvas,
            lambda: canvas.transcript.scroll,
            self.hover_anchor,
            self.can_hover_hold,
            self.follow_from_hold,
            can_release=lambda: not self.hover_suppressed,
            card_holds=self.card_keeps_hold,
            timer=self.hold_timer,
        )
        self.glide_timer = QBasicTimer()
        self.live_return_glide = canvas_host.LiveReturnGlide(
            canvas,
            on_step=canvas.update,
            before_start=self.stop_transcript_glide,
        )
        self.syncing = False
        self.flash_key: int | None = None
        self.flash_timer = QBasicTimer()
        self.sync_link_marks(look)

    def stop_transcript_glide(self) -> None:
        self.glide_timer.stop()
        self._canvas._paint.glide.reset()

    def set_card(self, value: LookupCard | None) -> None:
        if (old := self.card) is value:
            return
        if old is not None and self._is_valid(old):
            for sig in (old.opened, old.closed):
                with contextlib.suppress(RuntimeError, TypeError):
                    sig.disconnect(self.on_card_changed)
        self.card = value
        if value is not None and self._is_valid(value):
            value.opened.connect(self.on_card_changed)
            value.closed.connect(self.on_card_changed)

    def on_card_changed(self) -> None:
        if self._is_valid(self._canvas):
            self.hover_hold.on_card_changed()

    def can_hover_hold(self) -> bool:
        return self.hover_pause_enabled and not (
            self._canvas.saved_only or self.hover_suppressed
        )

    def card_keeps_hold(self) -> bool:
        c = self.card
        return c is not None and self._is_valid(c) and c.holds_source(self._canvas)

    def hover_anchor(self) -> Anchor | None:
        c = self._canvas
        foot = PAD + c._view_height()
        for line, rect in c.placed:
            if rect.bottom() > PAD and rect.top() < foot:
                return Anchor(line.key, rect.top() - PAD)
        placed = c._placed()
        return Anchor(placed[0].line.key, placed[0].top) if placed else None

    def follow_from_hold(self, _animate: bool) -> None:
        c = self._canvas
        c.transcript.scroll.follow()
        c.update()
        c.scrolled.emit()

    def flush_hover_hold(self) -> None:
        if self.hold_timer.isActive():
            self.timerEvent(QTimerEvent(self.hold_timer.timerId()))

    def timerEvent(self, event: QTimerEvent) -> None:
        c = self._canvas
        if event.timerId() == self.glide_timer.timerId():
            self.glide_timer.stop()
            c.update()
        elif event.timerId() == self.flash_timer.timerId():
            self.flash_timer.stop()
            self.flash_key = None
            c.update()
        elif event.timerId() == self.hold_timer.timerId():
            self.hover_hold.let_in()
        else:
            QWidget.timerEvent(c, event)

    def release_hover_hold(
        self, *, restore_sticky: bool = True, reentry: bool = True
    ) -> None:
        self.hover_hold.release(restore_sticky=restore_sticky, reentry=reentry)

    def clear_hover(self) -> None:
        c = self._canvas
        changed = any((c.hovered, c._input.hovered_link, c.hovered_line is not None))
        c.hovered = c._input.hovered_link = c.hovered_line = None
        if c._actions.pill is not None and c._actions.pill.isVisible():
            c._actions.pill.hide()
        if self.card is not None and self._is_valid(self.card):
            self.card.dismiss_for(c)
        if changed:
            c.setToolTip("")
            c.update()

    def set_hover_suppressed(self, suppressed: bool) -> None:
        c = self._canvas
        self.hover_suppressed = suppressed
        if suppressed:
            self.clear_hover()
            if c.cursor().shape() == Qt.CursorShape.PointingHandCursor:
                c.setCursor(Qt.CursorShape.ArrowCursor)

    def bookmarks_changed(self) -> None:
        c = self._canvas
        c.saved_changed.emit()
        c._actions.place_line_actions()
        c.update()

    def learning_changed(self, what: str) -> None:
        """Refresh supported reading, word-link, and saved-sentence presentation."""
        c = self._canvas
        if self.saved_word_marks.learning_changed(what) and (
            c.inspecting_saved_line
            or self.saved_word_marks.word_links != "off"
            or (self.display is not None and self.display.mode is not None)
        ):
            c.update()
        # a sentence unsaved elsewhere (the Words page, its caption window):
        # its line's bookmark empty again
        if what == "sentences":
            c._line_bookmarks.learning_changed()
        style = c.engine.style
        if what in ("statuses", "level") and style.follows_known:
            c._paint.lay_out_again(style)

    def sync_link_marks(self, look: CaptionLook) -> None:
        c = self._canvas
        panel = Panel(
            c.colors.background,
            c.colors.text,
            c.colors.translation,
            self.panel_opacity,
            look.vibrance,
        )
        if self.display is not None:
            self.saved_word_marks.set_look(self.display, panel)
        else:
            self.saved_word_marks.set_look(
                effective_word_links(look),
                panel,
                coverage=look.word_link_coverage,
            )

    def refresh_palette(self) -> None:
        c = self._canvas
        self.sync_link_marks(self.look)
        c._paint.formats.clear()
        c._actions.place_line_actions()
        c.update()

    def set_glass_surface(
        self,
        look: CaptionLook | None,
        colors: TranscriptColors | None = None,
        opacity: float = 1.0,
        *,
        display: SurfaceDisplay | None = None,
    ) -> None:
        c = self._canvas
        if display is not None:
            self.display = display
        self.translucent_background = look is not None and colors is not None
        self.panel_opacity = opacity if self.translucent_background else 1.0
        c.setAttribute(
            Qt.WidgetAttribute.WA_OpaquePaintEvent, not self.translucent_background
        )
        if self.translucent_background and look is not None and colors is not None:
            self.theme_colors, c.colors, self.look = None, colors, look
            c.tone = (look.contrast, look.vibrance)
        elif colors is not None:
            self.theme_colors = c.colors = colors
        c.bar._saved_ink = QColor(c.colors.focus)
        c.bar._search_ink = QColor(c.colors.translation)
        c.bar.update()
        self.refresh_palette()

    def set_display(self, display: SurfaceDisplay) -> None:
        """Apply a viewer's SurfaceDisplay snapshot so ink modes run project_ink()."""
        changed = display != self.display
        self.display = display
        self.set_look(display.look)
        if changed:
            self._canvas.update()

    def set_look(self, look: CaptionLook) -> None:
        """Apply reading lines, tone, and word-link settings from ``look``."""
        changed = look != self.look
        self.look = look
        self.set_tone(look)
        self.sync_link_marks(look)
        self.set_reading(look)
        if changed:
            self._canvas.update()

    def set_reading(self, look: CaptionLook) -> None:
        """The caption windows' reading lines, here too: pinyin above
        Chinese, its size, and every word or only the words past what the
        learner knows (decision 0155)."""
        c = self._canvas
        style = _style_for(look)
        if style != c.engine.style:
            c._paint.lay_out_again(style)

    def set_tone(self, look: CaptionLook) -> None:
        """Use the caption surface and ink inside the themed window."""
        c = self._canvas
        tone = (look.contrast, look.vibrance)
        if self.translucent_background:
            return
        colors = self.theme_colors or TranscriptColors.caption(look)
        if (tone, colors) != (c.tone, c.colors):
            c.tone, c.colors = tone, colors
            self.refresh_palette()

    def dictionary_ready(self) -> None:
        """The dictionary's word split is read: lines laid out before it
        without their pinyin are laid out again with it."""
        c = self._canvas
        if c.engine.style.reading_lines:
            c._paint.lay_out_again(c.engine.style)

    def start_live_return(self) -> bool:
        """Sweep smoothly from the scrolled-back position to the live bottom."""
        c = self._canvas
        if c._align_top():
            return False
        return self.live_return_glide.start(
            c.transcript.scroll,
            c.lines,
            c._height,
            c._view_height(),
            c._gap(),
            reduced_motion=(c.motion_reduced or reduced_motion)(),
        )

    def reset_view(self) -> None:
        """Clear transient hover, selection, focus, and layout caches for a new session."""
        c = self._canvas
        self.live_return_glide.stop()
        self.glide_timer.stop()
        self.flash_timer.stop()
        self.flash_key = None
        if c.mark_feedback is not None:
            c.mark_feedback.stop()
        c._paint.glide.reset()
        self.release_hover_hold(reentry=False)
        self.hover_hold.needs_reentry = False
        self.hover_suppressed = False
        c._input.gestures.end_selection()
        c._input.gestures.end_scroll()
        c.anchor = c.head = None
        c.focused_line = None
        c.hovered = None
        c._input.hovered_link = None
        c.hovered_line = None
        c.said_now = {}
        c.placed = []
        c.drawn = []
        c._paint.stream = StreamCanvas()
        c._paint.headings.clear()
        c._paint.drawn_revision = -1
        c._actions.place_line_actions()
        c.update()

    def sync_bar(self, lines: Sequence[Line], placed: list[Placed[Line]]) -> None:
        """The scroll bar, in lines: where the top line shown is, of all."""
        c = self._canvas
        first_key = (
            placed[0].line.key if placed and not c.transcript.scroll.following else None
        )
        metrics = scroll_bar_metrics(lines, len(placed), first_key)
        if metrics[0] <= 0:
            c._input.gestures.end_scroll()
        canvas_host.sync_scroll_bar(
            c.bar,
            metrics,
            self._set_syncing,
            toggle_visibility=True,
        )

    def _set_syncing(self, flag: bool) -> None:
        self.syncing = flag

    def bar_moved(self, value: int) -> None:
        if self.syncing:
            return
        c = self._canvas
        self.live_return_glide.stop()
        canvas_host.apply_bar_move(
            value,
            c.bar.maximum(),
            c.lines,
            c.transcript.scroll,
            self.hover_hold,
        )
        c.update()
        c.scrolled.emit()

    def scroll_by(self, dy: float) -> None:
        """Back to older lines if `dy` is positive, towards the newest if not."""
        c = self._canvas
        with spans.span("transcript.scroll_step"):
            self.live_return_glide.stop()
            self.release_hover_hold(reentry=False)
            c.transcript.scroll.scroll_by(
                dy,
                c.lines,
                c._height,
                c._view_height(),
                c._gap(),
                align_top=c._align_top(),
            )
            self.hover_hold.needs_reentry |= c.transcript.scroll.following
            c.update()
        c.scrolled.emit()

    def go_to_oldest(self) -> None:
        c = self._canvas
        lines = c.lines
        if lines:
            self.live_return_glide.stop()
            self.release_hover_hold(reentry=False)
            c.transcript.scroll.anchor = Anchor(lines[0].key, 0.0)
            c.update()
            c.scrolled.emit()

    def show_caption(self, caption_id: CaptionId) -> bool:
        """Anchor at the line with `caption_id`, without changing the search."""
        line = next(
            (line for line in self._canvas.lines if line.caption_id == caption_id),
            None,
        )
        if line is None:
            return False
        self.focus_line(line.key)
        return True

    def show_line(self, key: int, *, anchor: float = 0.0) -> bool:
        """Anchor the viewport at `key`, without changing the search."""
        c = self._canvas
        lines = c.lines
        at = bisect.bisect_left(lines, key, key=lambda line: line.key)
        if at == len(lines) or lines[at].key != key:
            return False
        self.focus_line(key)
        if anchor:
            c.transcript.scroll.scroll_by(
                c._view_height() * anchor,
                lines,
                c._height,
                c._view_height(),
                c._gap(),
                origin=Placed(lines[at], 0.0),
            )
        return True

    def flash_line(self, key: int) -> None:
        """Briefly emphasize `key` after jumping from search results."""
        self.flash_key = key
        self.flash_timer.start(SEARCH_JUMP_FLASH_MS, self._canvas)
        self._canvas.update()

    def focus_line(self, key: int) -> None:
        c = self._canvas
        self.live_return_glide.stop()
        self.release_hover_hold(reentry=False)
        c.transcript.scroll.anchor = Anchor(key, 0.0)
        c.focused_line = key
        c.update()
        c.scrolled.emit()
