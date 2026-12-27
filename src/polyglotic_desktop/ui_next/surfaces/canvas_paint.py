"""Layout, headings, marks, painting, and empty state owner for CaptionLineCanvas."""

from __future__ import annotations

from collections import OrderedDict
from collections.abc import Callable, Sequence
from dataclasses import replace
from datetime import datetime
from typing import TYPE_CHECKING

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import (
    QColor,
    QFont,
    QKeySequence,
    QPainter,
    QTextCharFormat,
    QTextLayout,
    QTextOption,
)
from PySide6.QtWidgets import QApplication

from polyglotic_desktop.ui_next import canvas_host
from polyglotic_desktop.ui_next.kit import style
from polyglotic_desktop.ui_next.kit.languages import spoken_names
from polyglotic_desktop.ui_next.kit.line_actions import (
    LINE_ACTION_ICON_PX,
    LineAction,
    LineActionKey,
    by_key,
)
from polyglotic_desktop.ui_next.kit.line_actions import actions as declared_line_actions
from polyglotic_desktop.ui_next.render import reading_lines
from polyglotic_desktop.ui_next.render.caption_layout import (
    LINK_MARK,
    CaptionLayout,
    CaptionStyle,
    LaidLine,
    Mark,
    Marks,
)
from polyglotic_desktop.ui_next.render.caption_paint import (
    paint_said_now as _paint_said_now_words,
)
from polyglotic_desktop.ui_next.render.caption_paint import (
    paint_saved_mark,
    same_saved_sentence,
)
from polyglotic_desktop.ui_next.render.caption_selection import Marked, word_rects
from polyglotic_desktop.ui_next.render.stream_canvas import (
    StreamCanvas,
    TextPaint,
    placed_keeping_hold,
    row_baseline,
)
from polyglotic_desktop.ui_next.render.word_links_control import (
    paint_hovered_link_arcs,
    paint_hovered_links,
    paint_hovered_word,
)
from polyglotic_desktop.ui_next.surfaces.canvas_types import (
    HEADING_GAP,
    HEADING_PX,
    LINES_LAID_OUT,
    PAD,
    SELECTED,
    _Heading,
    _style_for,
    reduced_motion,
)
from polyglotic_desktop.ui_next.surfaces.transcript_controls import (
    heading_dot_x,
    paint_heading_dot,
)
from polyglotic_desktop.ui_next.views.caption_window import CaptionLook
from polyglotic_desktop.ui_next.views.captions import Line
from polyglotic_desktop.ui_next.views.contrast import _mix, readable_on
from polyglotic_desktop.ui_next.views.scroll import Placed, extend_run_on
from polyglotic_desktop.ui_next.views.stream_frame import Block, StreamFrame
from polyglotic_desktop.ui_next.views.tone import vibrant
from polyglotic_desktop.ui_next.views.transcript import (
    FOCUSED_LINE_ALPHA,
    match_spans,
    selected_spans,
    selection_side,
)
from polyglotic_desktop.ui_next.views.transcript_glide import TranscriptGlide

if TYPE_CHECKING:
    from polyglotic_desktop.core.listening.caption_model import Words
    from polyglotic_desktop.ui_next.render.caption_marks import Learner
    from polyglotic_desktop.ui_next.surfaces.canvas_types import CaptionSurface
    from polyglotic_desktop.ui_next.transcript_canvas import (
        CaptionLineCanvas as _Canvas,
    )


def _tr(text: str) -> str:
    return QApplication.translate("TranscriptWindow", text)


class CanvasPaint[S: CaptionSurface]:
    """Owns layout engine, heading/format caches, stream staging, and glide state."""

    def __init__(
        self, canvas: _Canvas[S], look: CaptionLook, learner: Learner | None
    ) -> None:
        self._canvas = canvas
        self.readings = reading_lines.sources(learner) if learner else None
        self.stream = StreamCanvas()
        self.drawn_revision = -1
        self.headings: OrderedDict[int, _Heading] = OrderedDict()
        self.floor_scope: tuple[object, ...] = ()
        self.floor_tops: dict[int, float] = {}
        self.glides = True
        self.glide = TranscriptGlide()
        self.formats: dict[tuple[str, str], QTextCharFormat] = {}
        canvas.engine = self.make_engine(_style_for(look))

    def heading(self, line: Line) -> _Heading:
        c = self._canvas
        px = max(8, round(HEADING_PX * min(c._scale(), 1.6)))
        origin_key = (
            c.session_started_at or (c.lines[0].started_at if c.lines else None)
            if c.timestamp_mode != "local"
            else None
        )
        said = (
            line.started_at,
            c.timestamp_mode,
            origin_key,
            line.by_you,
            line.label,
            line.label_color,
            line.heard,
            line.respoken,
            px,
            c.you,
            c.line_marker(line) if c.line_marker is not None else "",
        )
        found = self.headings.get(line.key)
        if found is not None and found.said == said:
            self.headings.move_to_end(line.key)
            return found
        found = self.headings[line.key] = self.lay_heading(line, said, px)
        if len(self.headings) > LINES_LAID_OUT:
            self.headings.popitem(last=False)
        return found

    def heading_time(self, at: datetime) -> datetime:
        return at.astimezone(self._canvas.zone)

    def show_you(self, line: Line) -> bool:
        return line.by_you

    def lay_heading(self, line: Line, said: tuple[object, ...], px: int) -> _Heading:
        c = self._canvas
        parts = [c._heading_stamp(line.started_at)]
        you = None
        dot_at: int | None = None
        at = len(parts[0])
        if line.label:
            dot_at = at + 3 if line.label_color else None
            label_part = f"    {line.label}" if line.label_color else line.label
            parts.append(label_part)
            label_start = at + 3 + (4 if line.label_color else 0)
            at += 3 + len(label_part)
            if c._show_you(line):
                you = (label_start, at)
        elif c._show_you(line):
            at += 3
            you = (at, at + len(c.you.name))
            parts.append(c.you.name)
            at = you[1]
        if line.respoken:
            words = _tr("re-spoken")
            parts.append(words)
            at += 3 + len(words)
        if heard := spoken_names(str(lang) for lang in line.heard if lang):
            parts.append(heard)
            at += 3 + len(heard)
        mark = said[-1]
        if isinstance(mark, str) and mark:
            parts.append(mark)
        font = QFont()
        font.setFamilies(style.UI_FAMILIES)
        font.setPixelSize(px)
        layout = QTextLayout(" · ".join(parts), font)
        option = layout.textOption()
        option.setWrapMode(QTextOption.WrapMode.NoWrap)
        layout.setTextOption(option)
        layout.setCacheEnabled(True)
        layout.beginLayout()
        text_line = layout.createLine()
        text_line.setLineWidth(100_000)
        text_line.setPosition(QPointF(0, 0))
        layout.endLayout()
        dot = (
            (heading_dot_x(text_line, dot_at), line.label_color)
            if dot_at is not None and line.label_color
            else None
        )
        return _Heading(said, layout, text_line.height(), you, dot)

    def marks(self, line: Line, row: int) -> Sequence[Mark]:
        """Underline deck words in the inspected line, word links, and search matches."""
        c = self._canvas
        st = c._state
        found: list[Mark] = []
        if (
            c.inspecting_saved_line
            and c.focused_line == line.key
            or st.display is not None
            and st.display.mode is not None
        ):
            found.extend(st.saved_word_marks(line, row))
        elif (
            st.saved_word_marks.word_links in ("colours", "arrows")
            and row < len(line.rows)
            and line.rows[row].links
        ):
            found.extend(
                mark
                for mark in st.saved_word_marks(line, row)
                if mark[2].hasProperty(LINK_MARK)
            )
        search = c.transcript.search_pattern
        if search is not None and row < len(line.rows):
            marker = self.format("match", c.colors.marker)
            found += [
                (a, b, marker) for a, b in match_spans(line.rows[row].text, search)
            ]
        return found

    def format(self, kind: str, color: str) -> QTextCharFormat:
        found = self.formats.get((kind, color))
        if found is None:
            c = self._canvas
            found = QTextCharFormat()
            if kind == "match":
                found.setBackground(QColor(color))
                found.setForeground(QColor(readable_on(c.colors.text, color)))
            else:
                found.setForeground(c.colors.readable(color))
            self.formats[(kind, color)] = found
        return found

    def vivid(self, color: str) -> str:
        """`color` at the caption windows' vibrance."""
        return vibrant(color, self._canvas.tone[1])

    def make_engine(self, caption_style: CaptionStyle) -> CaptionLayout:
        readings = (
            self.readings(
                caption_style.reading_past,
                caption_style.respelling_past,
                caption_style.japanese_reading,
            )
            if self.readings
            else None
        )
        return CaptionLayout(
            caption_style, lines_kept=LINES_LAID_OUT, readings=readings
        )

    def lay_out_again(self, caption_style: CaptionStyle) -> None:
        c = self._canvas
        c.engine = self.make_engine(caption_style)
        c.update()

    def align_top(self) -> bool:
        c = self._canvas
        return c.saved_only or c.transcript.search_pattern is not None

    def placed(self) -> list[Placed[Line]]:
        c = self._canvas
        scroll = c.transcript.scroll
        items = placed_keeping_hold(
            scroll,
            c._state.hover_hold,
            c.lines,
            c._height,
            c._view_height(),
            c._gap(),
            align_top=c._align_top(),
        )
        if not scroll.following or c._align_top() or not items:
            self.floor_scope = ()
            self.floor_tops.clear()
            return items
        scope = (
            id(c.transcript),
            c._width(),
            c._scale(),
            c._view_height(),
            c.transcript.search_pattern,
        )
        if scope != self.floor_scope:
            self.floor_scope = scope
            self.floor_tops = {item.line.key: item.top for item in items}
            return items
        gap, limit = c._gap(), float("inf")
        adjusted: list[Placed[Line]] = []
        for item in reversed(items):
            top = min(item.top, self.floor_tops.get(item.line.key, item.top))
            if limit < float("inf"):
                top = min(top, limit - c._height(item.line) - gap)
            adjusted.append(Placed(item.line, top) if top != item.top else item)
            limit = top
        adjusted.reverse()
        self.floor_tops = {item.line.key: item.top for item in adjusted}
        return adjusted

    def own_right(self, line: Line) -> bool:
        return line.by_you and self._canvas.engine.style.own_right

    def heading_x(self, line: Line, heading: _Heading) -> float:
        if self.own_right(line):
            return (
                PAD
                + self._canvas._width()
                - heading.layout.lineAt(0).naturalTextWidth()
            )
        return float(PAD)

    def paint(self, partial: bool) -> None:
        c = self._canvas
        st = c._state
        lines, items = c.lines, c._placed()
        width, gap, now = c._width(), HEADING_GAP * c._scale(), c.clock()
        sliding = not (c.motion_reduced or reduced_motion)()
        travel = st.live_return_glide.offset
        if travel > 0.0 and c.transcript.scroll.following and not c._align_top():
            items = extend_run_on(
                items, lines, c._height, c._view_height(), c._gap(), travel
            )
            items = [Placed(item.line, item.top + travel) for item in items]
        scope = (
            id(c.transcript),
            width,
            c._scale(),
            c._view_height(),
            c.transcript.search_pattern,
        )
        blocks, wake_ms = self.glide.build_blocks(
            active=self.glides
            and travel == 0.0
            and not c._align_top()
            and c.transcript.scroll.following,
            scope=scope,
            lines=lines,
            placed=items,
            pad=PAD,
            width=width,
            heading_gap=gap,
            line_gap=c._gap(),
            viewport=c._view_height(),
            now=now,
            sliding=sliding,
            laid_of=c._laid,
            prefix_of=lambda ln: self.heading(ln).height,
            height_of=c._height,
            own_right=self.own_right,
            baseline=row_baseline,
            caption_of=c.transcript.captions.caption,
        )
        if wake_ms is not None:
            st.glide_timer.start(wake_ms, Qt.TimerType.PreciseTimer, c)
        else:
            st.glide_timer.stop()
        pending = self.stream.repair_pending
        self.stream.stage(
            StreamFrame.submit(
                tuple(blocks), top=PAD, foot=PAD + c._view_height(), width=width
            ),
            partial=partial,
        )
        with QPainter(c) as painter:
            if not st.translucent_background:
                painter.fillRect(c.rect(), QColor(c.colors.background))
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.setRenderHint(QPainter.RenderHint.TextAntialiasing)
            drawn = self.paint_page(painter)
            if c.mark_feedback is not None and c.mark_feedback.animating:
                from polyglotic_desktop.ui_next.surfaces.transcript_surface import (
                    paint_mark_feedback,
                )

                paint_mark_feedback(painter, self.stream.drawn, c.mark_feedback)
            if not lines and not self.stream.repair_pending:
                self.paint_empty(painter)
        if not self.stream.finish_paint(pending, c.update):
            return
        c.placed = [(line, rect) for line, _, rect in drawn]
        c.drawn = self.stream.drawn
        c.shown = len(items)
        fresh = self.drawn_revision != c.transcript.revision
        self.drawn_revision = c.transcript.revision
        st.sync_bar(lines, items)
        if c.hovered_line is not None:
            c._actions.place_line_actions()
        if fresh:
            Marked.follow_card(st.card, c, c.word_at)

    def paint_page(self, painter: QPainter) -> list[tuple[Line, LaidLine, QRectF]]:
        c = self._canvas
        st, inp = c._state, c._input
        colors = c.colors
        ink, link_colours = canvas_host.build_link_ink(
            st.look,
            QColor(colors.text),
            QColor(colors.translation),
            QColor(colors.faint),
            colors.background,
            st.panel_opacity,
            c.tone[0],
        )
        prev_saved: Line | None = None

        def decorate(block: Block[LaidLine], at: QPointF, rect: QRectF) -> TextPaint:
            nonlocal prev_saved
            line, laid = block.line, block.resource
            top = rect.top()
            heading = self.heading(line)
            row_ink = ink
            if (
                c.focused_line == line.key
                or c.hovered_line == line.key
                or st.flash_key == line.key
            ):
                tint = QColor(colors.focus)
                if st.flash_key == line.key:
                    tint.setAlphaF(min(0.32, FOCUSED_LINE_ALPHA.value * 1.8))
                elif c.focused_line == line.key:
                    tint.setAlphaF(FOCUSED_LINE_ALPHA.value)
                else:
                    bg = _mix(
                        colors.background, colors.text, FOCUSED_LINE_ALPHA.value / 2
                    )
                    tint = QColor(bg)
                    row_ink = replace(ink, panel=bg, panel_opacity=1.0)
                painter.fillRect(rect.adjusted(-PAD / 2, -2, PAD / 2, 2), tint)
            hx = self.heading_x(line, heading)
            painter.setPen(QColor(colors.faint))
            heading.layout.draw(painter, QPointF(hx, top), self.heading_marks(heading))
            if heading.dot is not None:
                paint_heading_dot(
                    painter,
                    hx + heading.dot[0],
                    top,
                    heading.height,
                    colors.readable(heading.dot[1]),
                )
            target = c.hovered or inp.hovered_link
            partners = []
            if target is not None and target.key == line.key:
                partners = canvas_host.hovered_link_partners(
                    st.saved_word_marks, line, target
                )
                if not partners and target.row < len(line.rows):
                    paint_hovered_word(
                        painter,
                        laid,
                        at,
                        target,
                        st.saved_word_marks.panel.own(line.rows[target.row].kind),
                        colors.surface_3,
                        colors.background,
                    )
            self.paint_selected(painter, line, laid, at)
            self.paint_said_now(painter, line, laid, at)
            marks: Marks = self.marks
            if partners:
                marks = paint_hovered_links(
                    painter,
                    line,
                    laid,
                    at,
                    partners,
                    panel=st.saved_word_marks.panel,
                    ink=row_ink,
                    link_colours=link_colours,
                    marks=marks,
                    overlays=self.hover_overlays(line),
                )
            saved = c.is_bookmarked(line)
            is_continuation = (
                saved
                and prev_saved is not None
                and same_saved_sentence(c._saved_occurrences, prev_saved, line)
            )
            prev_saved = line if saved else None
            bookmarked = (
                saved
                and not is_continuation
                and (c.hovered_line != line.key or inp.gestures.selecting)
            )
            if not partners and not bookmarked:
                return TextPaint(row_ink, marks)

            def finish() -> None:
                if partners:
                    paint_hovered_link_arcs(
                        painter,
                        line,
                        laid,
                        at,
                        partners,
                        panel=st.saved_word_marks.panel,
                        caption_style=c.engine.style,
                        background=colors.background,
                        light=colors.light,
                    )
                if bookmarked:
                    side = style.px(LINE_ACTION_ICON_PX.value)
                    bx = float(PAD) if self.own_right(line) else rect.right() - side
                    paint_saved_mark(painter, bx, top, side, QColor(colors.text))

            return TextPaint(row_ink, marks, after=finish)

        return self.stream.paint(painter, c.engine, c.width(), decorate, left=PAD)

    def heading_marks(self, heading: _Heading) -> list[QTextLayout.FormatRange]:
        c = self._canvas
        if heading.you is None:
            return []
        fmt = QTextCharFormat()
        fmt.setForeground(c.colors.readable(self.vivid(c.you.color)))
        fmt.setFontWeight(QFont.Weight.DemiBold)
        selection = QTextLayout.FormatRange()
        selection.start, selection.length = (
            heading.you[0],
            heading.you[1] - heading.you[0],
        )
        selection.format = fmt
        return [selection]

    def hover_overlays(self, line: Line) -> list[tuple[int, int, int, str]]:
        c = self._canvas
        spans = (
            selected_spans(
                line,
                c.anchor,
                c.head,
                side=selection_side(c.lines, c.anchor, c.head),
            )
            if c.anchor is not None and c.head is not None
            else ()
        )
        return canvas_host.hover_link_overlays(
            line,
            spans,
            c._words_said_now(line),
            c.colors.focus,
            lambda: self.karaoke_color(line).name(),
        )

    def paint_selected(
        self, painter: QPainter, line: Line, laid: LaidLine, at: QPointF
    ) -> None:
        c = self._canvas
        if c.anchor is None or c.head is None:
            return
        spans = selected_spans(
            line,
            c.anchor,
            c.head,
            side=selection_side(c.lines, c.anchor, c.head),
        )
        if not spans:
            return
        painter.setPen(Qt.PenStyle.NoPen)
        selected = QColor(c.colors.focus)
        selected.setAlphaF(SELECTED)
        painter.setBrush(selected)
        for index, begin, end in spans:
            for row in laid.rows:
                if row.index == index:
                    for rect in row.rectangles(begin, end):
                        painter.drawRect(rect.translated(at.x(), at.y() + row.top))

    def karaoke_color(self, line: Line) -> QColor:
        c = self._canvas
        return canvas_host.karaoke_fill_color(
            line,
            c.you.color,
            c.source_color,
            c.colors.background,
            c.colors.text,
            c.colors.accent,
            dark=not c.colors.light,
        )

    def words_said_now(self, line: Line) -> list[Words] | None:
        return self._canvas.said_now.get(line.key)

    def paint_said_now(
        self,
        painter: QPainter,
        line: Line,
        laid: LaidLine,
        at: QPointF,
        *,
        word_rects_fn: Callable[[LaidLine, Sequence[Words]], list[QRectF]]
        | None = None,
    ) -> None:
        words = self._canvas._words_said_now(line)
        if words:
            fn = word_rects if word_rects_fn is None else word_rects_fn
            _paint_said_now_words(
                painter, at, fn(laid, words), self.karaoke_color(line)
            )

    def paint_empty(self, painter: QPainter) -> None:
        c = self._canvas
        painter.setPen(QColor(c.colors.dim))
        font = QFont()
        font.setFamilies(style.UI_FAMILIES)
        font.setPixelSize(style.px(14))
        painter.setFont(font)
        painter.drawText(
            QRectF(PAD, PAD, c._width(), c._view_height()),
            Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap,
            self.empty_text(),
        )

    def empty_text(
        self,
        *,
        declared_actions: Callable[..., tuple[LineAction, ...]] | None = None,
    ) -> str:
        c = self._canvas
        if c.transcript.search_pattern is not None:
            return "" if c.search_count_in_footer else _tr("No matches.")
        if c.saved_only:
            actions_fn = (
                declared_line_actions if declared_actions is None else declared_actions
            )
            key = (
                c._line_key_label("save")
                if c._local_keys is not None
                else by_key(actions_fn(), LineActionKey.SAVE).shortcut.toString(
                    QKeySequence.SequenceFormat.NativeText
                )
            )
            return (
                _tr("Nothing saved yet - press {key} on a caption to save it.").format(
                    key=key
                )
                if key
                else _tr("Nothing saved yet - click Save on a caption to save it.")
            )
        return _tr("Nothing yet - finished captions collect here.")
