"""Painting, saved-tint runs, marked highlights, and error recovery for caption Canvas."""

from __future__ import annotations

import logging
import math
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QPainter, QPicture

from polyglotic_desktop.perf import spans, trace
from polyglotic_desktop.ui_next import canvas_host
from polyglotic_desktop.ui_next.caption import panel_paint
from polyglotic_desktop.ui_next.caption.panel_paint import (
    PANEL_RADIUS,
    band_bottom_y,
    shade,
)
from polyglotic_desktop.ui_next.render.caption_layout import LaidLine
from polyglotic_desktop.ui_next.render.caption_marks import link_colour
from polyglotic_desktop.ui_next.render.caption_paint import (
    paint_marked_pill,
    paint_said_now,
    saved_block_runs,
)
from polyglotic_desktop.ui_next.render.caption_selection import (
    PADDING,
    Marked,
    held_words,
    word_rects,
)
from polyglotic_desktop.ui_next.render.caption_surface import PAD
from polyglotic_desktop.ui_next.render.stream_canvas import TextPaint
from polyglotic_desktop.ui_next.selection_reading import SAID_NOW
from polyglotic_desktop.ui_next.views.arrivals import (
    OLDER_ALPHA,
    OLDER_TRANSLATION_ALPHA,
    older_alphas,
)
from polyglotic_desktop.ui_next.views.caption_window import (
    LIGHT_PANEL,
    LIGHT_PLAYING,
    LIGHT_SAVED,
)
from polyglotic_desktop.ui_next.views.captions import Line
from polyglotic_desktop.ui_next.views.card_window_defaults import (
    PAINT_ERROR_LOG_INTERVAL_SEC,
)
from polyglotic_desktop.ui_next.views.contrast import contrast_alpha
from polyglotic_desktop.ui_next.views.lab import (
    OLDER_STEPS,
    by_place,
    ink_between,
    newness,
)
from polyglotic_desktop.ui_next.views.scene_orchestrator import PlacedBlock
from polyglotic_desktop.ui_next.views.scroll import Scroll
from polyglotic_desktop.ui_next.views.stream_frame import Block, StreamFrame

if TYPE_CHECKING:
    from PySide6.QtCore import QRect

    from polyglotic_desktop.core.listening.caption_model import Words
    from polyglotic_desktop.ui_next.caption.canvas import Canvas

log = logging.getLogger("polyglotic_desktop.ui_next.caption.canvas")

_RECORD_DIAMETER = 10
HOVERED = QColor(255, 255, 255, 46)
SELECTED = QColor(124, 156, 255, 90)


class PaintController:
    """Owns staging buffers, panel cache, revision markers, and paint recovery."""

    def __init__(self, canvas: Canvas) -> None:
        self.canvas = canvas
        self.panel_kept: panel_paint.PanelCache | None = None
        self.last_paint_failure = -math.inf
        self.drawn_revision = -1
        self.drawn_clear_top = -1.0
        self.painted_offset = 0.0
        self.held: dict[int, list[Words]] = {}
        self.staged_placed: list[tuple[Line, LaidLine, QRectF]] = []
        self.staged_blocks: dict[int, PlacedBlock] = {}
        self.staged_offset = 0.0
        self.staged_shown = 0
        self.staged_mark: QRect | None = None
        self.staged_time: tuple[QRectF | None, str] = (None, "")
        self.partial = False
        self.dirty = QRectF()

    def forget_panel(self) -> None:
        self.panel_kept = None

    def paint_surface_panel(self, painter: QPainter, top: float, bottom: float) -> None:
        c = self.canvas
        owner = c.owner
        self.panel_kept = panel_paint.paint_panel(
            painter,
            c.rect(),
            top,
            bottom,
            owner.look,
            owner.bar,
            owner.inner_sides(),
            self.panel_kept,
            hovered=owner.band_shown or owner.hovered,
            hit_tested=not owner.locked,
            dragging=owner.host is not None and owner.host.dragging,
        )

    def paint_band(self, painter: QPainter) -> None:
        c = self.canvas
        panel_paint.paint_band(painter, c.owner.look, c.width(), c.owner.inner_sides())

    def paint_frame(
        self,
        painter: QPainter,
        *,
        is_high_contrast: bool = False,
        mark_time: float | None = None,
    ) -> None:
        c = self.canvas
        with spans.span("caption_window.paint"):
            trace.tracer().painted()  # what was put in a view shows now
            self.paint_panel(
                painter,
                is_high_contrast=is_high_contrast,
                mark_time=mark_time,
            )
            c.owner._interactions.paint_saved_marks(
                painter, self.staged_placed, c._saved
            )
            if (feedback := getattr(c.owner, "_mark_feedback", None)) is not None:
                feedback.paint(painter, self.staged_placed)
            self.staged_time = c.owner._interactions.paint_hover_time(
                painter, self.staged_placed, c.ink
            )
            if c.owner.band_shown:
                self.paint_band(painter)
            elif c.owner.record_button.isChecked():
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(QColor("#ff5050"))
                painter.drawEllipse(
                    PANEL_RADIUS, PANEL_RADIUS, _RECORD_DIAMETER, _RECORD_DIAMETER
                )

    def paint_saved_tints(self, painter: QPainter) -> None:
        """Paint one continuous highlight per contiguous saved sentence run."""
        c = self.canvas
        saved = c.owner._saved_occurrences
        if not saved:
            return
        page = c._stream.staged
        runs = saved_block_runs(
            [
                (
                    b.line,
                    QRectF(b.x, b.y - b.prefix, page.width, b.prefix + b.height),
                )
                for b in page.blocks
            ],
            saved,
        )
        if not runs:
            return
        painter.save()
        painter.setClipRect(
            QRectF(0, page.top, c.width(), max(0.0, page.foot - page.top)),
            Qt.ClipOperation.IntersectClip,
        )
        for rect in runs:
            if self.partial and not self.dirty.intersects(c._line_area(rect)):
                continue
            panel_paint.paint_line_tint(
                painter,
                rect,
                c.width(),
                c.owner.look,
                c.owner.bar,
                saved=True,
            )
        painter.restore()

    def log_paint_failure(self, error: Exception) -> None:
        c = self.canvas
        root = c.owner.canvas._paint  # one limit for the window
        now = c.owner.clock()
        if now - root.last_paint_failure < PAINT_ERROR_LOG_INTERVAL_SEC.value:
            return
        root.last_paint_failure = now
        site = error.__traceback__
        assert site is not None
        while site.tb_next is not None:
            site = site.tb_next
        code = site.tb_frame.f_code
        # The exception message and traceback source can include caption text.
        log.error(
            "Caption paint failed with %s at %s:%d in %s",
            type(error).__name__,
            Path(code.co_filename).name,
            site.tb_lineno,
            code.co_name,
        )

    def recover_paint(self) -> None:
        """Replace the failed frame with a clean panel and the drawable captions."""
        c = self.canvas
        recovered: list[tuple[Line, LaidLine, QRectF]] = []
        owner = c.owner
        with QPainter(c) as painter:
            painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_Source)
            painter.fillRect(c.rect(), Qt.GlobalColor.transparent)
            painter.setCompositionMode(
                QPainter.CompositionMode.CompositionMode_SourceOver
            )
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            try:
                self.paint_surface_panel(painter, 0, c.height())
            except Exception as error:  # noqa: BLE001 - keep drawing captions
                self.log_paint_failure(error)
            top = float(PAD)
            bottom = PAD + c._view_height()
            scroll = Scroll()
            # Leave room for the toolbar without retrying its paint.
            if owner.band_shown:
                top = max(top, band_bottom_y(owner.look.background) + 1.0)
            top = max(top, owner.notice_foot())
            scroll.anchor, scroll.sticky = (
                c.view.scroll.anchor,
                c.view.scroll.sticky,
            )
            height = max(0.0, bottom - top)
            painter.setClipRect(
                QRectF(0, top, c.width(), height), Qt.ClipOperation.IntersectClip
            )
            width = c._width()
            layouts: dict[int, LaidLine] = {}

            def measure(line: Line) -> float:
                if line.key in layouts:
                    return layouts[line.key].height
                try:
                    laid = c.engine.laid(line, width, c.view.text_size)
                except Exception as error:  # noqa: BLE001 - skip an undrawable caption
                    self.log_paint_failure(error)
                    return 0.0
                layouts[line.key] = laid
                return laid.height

            for item in scroll.placed(c.lines_in_view(), measure, height, c._gap()):
                line = item.line
                laid = layouts.get(line.key)
                if laid is None:
                    continue
                at = QPointF(c._line_left(line, width), top + item.top)
                # Only copy a caption once all of its drawing has succeeded.
                picture = QPicture()
                try:
                    with QPainter(picture) as record:
                        record.setRenderHint(QPainter.RenderHint.TextAntialiasing)
                        c.engine.paint(record, line, laid, at, c.ink)
                except Exception as error:  # noqa: BLE001 - skip an undrawable caption
                    self.log_paint_failure(error)
                    continue
                painter.drawPicture(QPointF(), picture)
                recovered.append(
                    (line, laid, QRectF(at.x(), at.y(), width, laid.height))
                )
        if not self.partial:
            c._stream.stage(
                StreamFrame.submit(
                    tuple(
                        Block(line, rect.x(), rect.y(), laid.height, laid)
                        for line, laid, rect in recovered
                    ),
                    top=top,
                    foot=bottom,
                    width=width,
                ),
                partial=False,
            )
            c._stream.commit()
            c.placed = recovered
            c.painted_blocks = {}
            self.painted_offset = 0.0
            c.mark_rect = None
            c.hover_time_rect, c.hover_time_text = None, ""
            c.shown = len(recovered)
            c.clear_top = top

    def paint_panel(
        self,
        painter: QPainter,
        *,
        is_high_contrast: bool,
        mark_time: float | None,
    ) -> None:
        c = self.canvas
        owner = c.owner
        view = c.view
        width = c._width()
        listening = owner.mark_showing
        self.paint_surface_panel(painter, 0, c.height())
        asked = owner.notice_foot()
        foot = PAD + c._view_height()
        now = owner.clock()
        scene = c._scene.snapshot(now)
        # Clip at the same edge both at rest and during a glide.
        top_edge = owner.band_bottom() + 1.0 if owner.band_shown else float(PAD)
        if not owner.band_shown and owner.record_button.isChecked():
            top_edge = max(top_edge, PANEL_RADIUS + _RECORD_DIAMETER + 1.0)
        c._layout.layout_time = now
        try:
            c._layout.place_frame(scene, width, top_edge, asked)
        finally:
            c._layout.layout_time = None
        top = c._stream.staged.top
        if owner.sliding:
            c._tripwire.check(
                scene,
                now=now,
                top=top,
                foot=foot,
                following=view.scroll.following,
                bursts=c._scene.bursts,
            )
        assert c.ink.panel is not None
        older, older_translation = older_alphas(
            is_high_contrast,
            view.scroll.following,
            (
                contrast_alpha(c.ink.original.name(), c.ink.panel, OLDER_ALPHA),
                contrast_alpha(
                    c.ink.translation.name(),
                    c.ink.panel,
                    OLDER_TRANSLATION_ALPHA,
                ),
            ),
        )
        # Rank confirmed lines in display order. Keys identify lines across joins.
        places: dict[int, int] = {}
        for line in reversed(c.lines_in_view()):
            if not line.provisional:
                places[line.key] = len(places)
                if len(places) >= OLDER_STEPS:
                    break
        chosen = owner.held.selection
        self.held = (
            held_words((b.line for b in c._stream.staged.blocks), chosen)
            if chosen
            else {}
        )

        def decorate(item: Block[LaidLine], at: QPointF, rect: QRectF) -> TextPaint:
            line, laid = item.line, item.resource
            alpha = translation = 1.0
            place = places.get(line.key, OLDER_STEPS)
            if not line.provisional and place > 0:
                new = newness(owner.frames.age_of(line.key, now))
                new = max(new, by_place(place))
                alpha = ink_between(older, new)
                translation = ink_between(older_translation, new) / alpha
            ink = c.ink
            if alpha < 1.0 or translation != 1.0:
                ink = replace(c.ink, alpha=alpha, translation_alpha=translation)
            correction = owner.frames.correction_colour(
                line.key, now, ink.original, owner.look.background
            )
            if correction is not None:  # a quiet correction
                ink = replace(ink, correction=correction)
            saved = c._saved(line)
            if not saved and c.hovered_line == line.key and not owner.locked:
                panel_paint.paint_line_tint(
                    painter, rect, c.width(), owner.look, owner.bar, saved=False
                )
            if (
                line.key in self.held
                or line.key in c.said_now
                or (c.hovered is not None and c.hovered.matches(line))
                or (c.selection is not None and c.selection.matches(line))
            ):
                self.paint_marked(painter, line, laid, at)
            return TextPaint(ink, c.marks, owner.link_fades(line))

        self.paint_saved_tints(painter)
        self.staged_placed = c._stream.paint(
            painter,
            c.engine,
            c.width(),
            decorate,
            damaged=(lambda rect: self.dirty.intersects(c._line_area(rect)))
            if self.partial
            else None,
        )
        if not view.lines and not c._stream.repair_pending:
            panel_paint.paint_empty(
                painter,
                c.size(),
                c.font(),
                owner.look,
                owner.source,
                owner.label.name,
                owner.capture_message,
                listening,
            )
        self.staged_mark = (
            panel_paint.paint_mark(
                painter,
                c.height(),
                view.text_size,
                owner.look,
                mark_time,
            )
            if listening
            else None
        )
        if parts := c._locked_parts():
            panel_paint.paint_locked(
                painter, parts, owner.bar, owner.look.background, owner.unlock_keys
            )

    def paint_marked(
        self, painter: QPainter, line: Line, laid: LaidLine, at: QPointF
    ) -> None:
        """Paint selection, said-now, hover word, and linked partner highlights."""
        c = self.canvas
        light = c.owner.look.background == LIGHT_PANEL
        selected = QColor(LIGHT_SAVED) if light else SELECTED
        if held := self.held.get(line.key):
            paint_said_now(painter, at, word_rects(laid, held), selected)
        if said := c.said_now.get(line.key):
            paint_said_now(
                painter,
                at,
                word_rects(laid, said),
                QColor(LIGHT_PLAYING) if light else SAID_NOW,
            )
        hovered_tint = (
            QColor(LIGHT_PLAYING) if light else shade(c.owner.bar, HOVERED.alpha())
        )
        for marked, color in ((c.hovered, hovered_tint), (c.selection, selected)):
            if marked is not None and marked.matches(line):
                self.fill(painter, laid, at, marked, color)
        for partner, link in canvas_host.hovered_link_partners(
            c.owner.marks,
            line,
            c.hovered,
        ):
            tint = QColor(link_colour(c.owner.marks.panel, link, line.key))
            tint.setAlphaF(0.4)
            self.fill(painter, laid, at, partner, hovered_tint if light else tint)

    @staticmethod
    def fill(
        painter: QPainter, laid: LaidLine, at: QPointF, marked: Marked, color: QColor
    ) -> None:
        paint_marked_pill(painter, laid, at, marked, color, padding=PADDING)
