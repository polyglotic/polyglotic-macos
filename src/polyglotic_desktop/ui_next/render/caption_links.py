"""Word-link underlines, flow arrows, dots, reading colours, and row painting."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import TYPE_CHECKING

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen

from polyglotic_desktop.core.listening.display import LIVE_TRAIL, ReadingColour, RowKind
from polyglotic_desktop.ui_next.kit.word_classes import class_backing
from polyglotic_desktop.ui_next.render import reading_lines
from polyglotic_desktop.ui_next.render.caption_flow import _own_bar, _trails
from polyglotic_desktop.ui_next.render.caption_ink import (
    Dotted,
    _coloured_range,
    _edge,
    _format_range,
    _label_colour,
    _link_panel_opacity,
    _overlay_spans,
    _saved_pills,
    _saved_text_colour,
    _split_saved,
    drawn_whole,
    grey,
    in_colours,
    link_ink,
    split_marks,
)
from polyglotic_desktop.ui_next.render.caption_types import (
    ARROW_PX,
    DASH_PX,
    DASH_STEP_PX,
    CaptionStyle,
    Coloured,
    Ink,
    LaidLine,
    LaidRow,
    Linked,
    Mark,
    Marks,
    _BarPaint,
    _LaidLinks,
    _local_span_rects,
    _span_x_ranges,
    dash_place,
    drawn_ink,
)
from polyglotic_desktop.ui_next.render.large_glyphs import is_large_layout
from polyglotic_desktop.ui_next.views import link_geometry
from polyglotic_desktop.ui_next.views.caption_window import LIGHT_PANEL, TextEdge
from polyglotic_desktop.ui_next.views.captions import Line
from polyglotic_desktop.ui_next.views.tone import floor_alpha, strength

if TYPE_CHECKING:
    from PySide6.QtGui import QTextLayout

LINK_EDGE = 0.25
"""Edge thickness as a fraction of underline height (0–1). A quarter
keeps a visible backing over video without overpowering the class colour."""


def _tone_key(ink: Ink, row: QColor) -> tuple[str | None, float, float, float]:
    return (ink.panel, _link_panel_opacity(ink), ink.contrast, row.alphaF())


def _layout_spans(layout: QTextLayout, start: int, end: int):
    for i in range(layout.lineCount()):
        text_line = layout.lineAt(i)
        a = max(start, text_line.textStart())
        b = min(end, text_line.textStart() + text_line.textLength())
        if a < b:
            for left, right in _span_x_ranges(layout, text_line, a, b):
                yield text_line, left, right


def paint_dots(
    painter: QPainter,
    layout: QTextLayout,
    at: QPointF,
    spans: list[Dotted],
    alpha: float,
) -> None:
    """Dots - or dashes - under characters `[start, end)` of `layout`
    (drawn at `at`), below where an underline goes."""
    font = layout.font()
    scale = max(0.5, font.pixelSize() / 21.0)
    drop, size = dash_place(font)
    length, step = DASH_PX * scale, DASH_STEP_PX * scale
    painter.save()
    painter.setPen(Qt.PenStyle.NoPen)
    for start, end, color, _dashed in spans:
        dot = QColor(color)
        dot.setAlphaF(dot.alphaF() * alpha)
        painter.setBrush(dot)
        for text_line, left, right in _layout_spans(layout, start, end):
            y = at.y() + text_line.y() + text_line.ascent() + drop
            x, end_x = at.x() + left + 1, at.x() + right
            while x + length <= end_x:
                painter.drawRoundedRect(QRectF(x, y, length, size), size / 2, size / 2)
                x += step
    painter.restore()


def paint_underlines(
    painter: QPainter,
    row: LaidRow,
    at: QPointF,
    links: list[Linked],
    alpha: float,
    style: CaptionStyle,
    cache: _LaidLinks | None,
    ink: Ink,
    clause: int,
    fades: dict[tuple[int, int], float] | None,
    *,
    bar_strokes_fn: Callable[
        [
            list[tuple[QColor, QRectF, int]],
            float,
            Ink,
            int,
            dict[tuple[int, int], float] | None,
        ],
        list[tuple[QColor, QRectF, float]],
    ],
) -> None:
    """Word links' underlines under characters `[start, end)` of `layout`
    (drawn at `at`): below the font's descent - under the descenders, never
    through them - `style.link_gap` further, `style.link_px` thick, both
    scaled with the text."""
    kept = cache.bars.get(row.visual_key) if cache is not None else None
    if kept is None or kept[0] != links:
        kept = links, link_bars(row.layout, links, style), _BarPaint()
        if cache is not None:
            cache.bars[row.visual_key] = kept
    _, bars, paint = kept
    fade_tone = tuple(sorted(fades.items())) if fades is not None else ()
    link_op = _link_panel_opacity(ink)
    tone = (alpha, ink.panel, ink.panel_opacity, link_op, ink.contrast, fade_tone)
    if paint.tone != tone:
        paint.tone = tone
        paint.strokes = bar_strokes_fn(bars, alpha, ink, clause, fades)
    painter.save()
    painter.setPen(Qt.PenStyle.NoPen)
    for brush, rect, radius in paint.strokes:
        painter.setBrush(brush)
        painter.drawRoundedRect(rect.translated(at), radius, radius)
    painter.restore()


def bar_strokes(
    bars: list[tuple[QColor, QRectF, int]],
    alpha: float,
    ink: Ink,
    clause: int,
    fades: dict[tuple[int, int], float] | None,
) -> list[tuple[QColor, QRectF, float]]:
    strokes = []
    for color, rect, link in bars:
        share = fades.get((clause, link), 1.0) if fades else 1.0
        # A retained link can stay in view as the caption ages. Give the
        # bar the same contrast adjustment as its word before fading it.
        row = QColor(ink.original)
        row.setAlphaF(alpha)
        bar = link_ink(color, ink, row)
        bar_alpha = bar.alphaF()
        if ink.panel is not None:
            name = color.name()
            backing = class_backing(name, ink.panel, ink.panel_opacity)
            if backing is not None:
                edge = QColor(backing)
                edge.setAlphaF(alpha * share)
                margin = rect.height() * LINK_EDGE
                border = rect.adjusted(-margin, -margin, margin, margin)
                strokes.append((edge, border, border.height() / 2))
            elif alpha < 1.0 and ink.panel_opacity > 0:
                bar_alpha = max(alpha, floor_alpha(name, ink.panel, ink.panel_opacity))
        bar.setAlphaF(bar_alpha * share)
        strokes.append((bar, rect, rect.height() / 2))
    return strokes


def link_bars(
    layout: QTextLayout, links: list[Linked], style: CaptionStyle
) -> list[tuple[QColor, QRectF, int]]:
    bars = []
    pixel_size = layout.font().pixelSize()
    for start, end, color, link in links:
        for text_line, left, right in _layout_spans(layout, start, end):
            bar = link_geometry.link_bar(
                left,
                right,
                text_line.y(),
                text_line.ascent(),
                text_line.descent(),
                pixel_size,
                style.link_gap,
                style.link_px,
            )
            bars.append((color, QRectF(bar.x, bar.y, bar.width, bar.height), link))
    return bars


def line_alpha(line: Line, ink: Ink) -> float:
    return ink.alpha * (
        ink.provisional_alpha
        if line.provisional
        else ink.live_alpha
        if line.live
        else 1.0
    )


def row_marks(line: Line, row: LaidRow, marks: Marks | None) -> Sequence[Mark]:
    ranges = marks(line, row.index) if marks else ()
    if ranges and (
        row.continues or row.start or row.row.text != line.rows[row.index].text
    ):
        end = row.start + len(row.row.text.rstrip() if row.continues else row.row.text)
        return [
            (max(a, row.start) - row.start, min(b, end) - row.start, fmt)
            for a, b, fmt in ranges
            if a < end and b > row.start
        ]
    return ranges


def paint_flow_arrows(
    painter: QPainter,
    at: QPointF,
    rows: list[tuple[LaidRow, QPointF, list[Linked]]],
    alpha: float,
    style: CaptionStyle,
    cache: _LaidLinks | None,
    fades: dict[tuple[int, int], float] | None,
    *,
    arrow_curves_fn: Callable[..., list[tuple[QColor, float, QPainterPath]]],
) -> None:
    """Arrows in the one layout: a curve from each linked word of
    what was said down to its counterpart, wherever both are - drawn when
    the counterpart's line is the next one under the word's (the two
    lines of a line pair), in any way of filling the window."""
    # Flowed curve cache has no link identity, so derive curves afresh while a
    # fade is active; this keeps overlapping links' alpha independent.
    if fades is not None:
        curves = arrow_curves_fn(rows, style, fades)
    else:
        visible = [(row.visual_key, links) for row, _, links in rows]
        if cache is not None and cache.visible == visible:
            curves = cache.arrows
        else:
            curves = arrow_curves_fn(rows, style)
            if cache is not None:
                cache.visible, cache.arrows = visible, curves
    pen = QPen()
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.translate(at)
    for color, width, curve in curves:
        tint = QColor(color)
        tint.setAlphaF(tint.alphaF() * 0.9 * alpha)
        pen.setColor(tint)
        pen.setWidthF(width)
        painter.setPen(pen)
        painter.drawPath(curve)
    painter.restore()


def arrow_curves(
    rows: list[tuple[LaidRow, QPointF, list[Linked]]],
    style: CaptionStyle,
    fades: dict[tuple[int, int], float] | None = None,
) -> list[tuple[QColor, float, QPainterPath]]:
    measured = []
    for row, at, links in rows:
        x, y = at.x(), at.y()
        lines = (row.layout.lineAt(i) for i in range(row.layout.lineCount()))
        pieces = tuple(
            link_geometry.VisualPiece(
                index, link, rect.x() + x, rect.y() + y, rect.width(), rect.height()
            )
            for index, (start, end, _, link) in enumerate(links)
            for rect in _local_span_rects(row.layout, start, end)
        )
        measured.append(
            link_geometry.LinkRow(
                row.row.clause,
                row.row.kind,
                row.layout.font().pixelSize(),
                tuple((y + line.y(), line.height()) for line in lines),
                pieces,
                band=row.band,
                below_band=row.below_band,
                full_px=row.full_px,
            )
        )
    curves = []
    for shape in link_geometry.arrow_curves(
        measured, style.link_gap, style.link_px, ARROW_PX
    ):
        row_index, link_index = shape.source
        row, _, links = rows[row_index]
        _, _, color, link = links[link_index]
        tint = QColor(color)
        if fades is not None:
            tint.setAlphaF(tint.alphaF() * fades.get((row.row.clause, link), 1.0))
        curve = QPainterPath(QPointF(*shape.start))
        curve.cubicTo(*shape.control1, *shape.control2, *shape.end)
        curves.append((tint, shape.width, curve))
    return curves


def coloured_words(
    links: list[Linked],
    ink: Ink,
    row: QColor,
    cache: _LaidLinks | None = None,
    index: tuple[int, int] = (0, 0),
    clause: int = 0,
    fades: dict[tuple[int, int], float] | None = None,
) -> list[Coloured]:
    """A row's linked words in their links' colours, in the row's order."""
    if cache is not None and fades is None:
        tone = _tone_key(ink, row)
        kept = cache.words.get(index)
        if kept is not None and kept[0] == tone and kept[1] == links:
            return kept[2]
    found = []
    for start, end, colour, link in links:
        final = link_ink(colour, ink, row)
        share = fades.get((clause, link), 1.0) if fades is not None else 1.0
        mixed = QColor.fromRgbF(
            row.redF() + (final.redF() - row.redF()) * share,
            row.greenF() + (final.greenF() - row.greenF()) * share,
            row.blueF() + (final.blueF() - row.blueF()) * share,
            row.alphaF() + (final.alphaF() - row.alphaF()) * share,
        )
        found.append((start, end, mixed))
    found.sort(key=lambda word: word[:2])
    if cache is not None and fades is None:
        cache.words[index] = tone, links, found
    return found


def reading_colours(
    readings: Sequence[reading_lines.Placed],
    links: list[Linked],
    ink: Ink,
    row: QColor,
    cache: _LaidLinks | None = None,
    index: tuple[int, int] = (0, 0),
) -> list[QColor | None]:
    """Each reading's own colour, as `Ink.reading_colour` says."""
    if ink.reading_colour is ReadingColour.CUSTOM and ink.reading is not None:
        picked = QColor(ink.reading)
        if ink.panel == LIGHT_PANEL:
            picked = drawn_ink(picked, row.alphaF(), ink)
        else:
            picked.setAlphaF(row.alphaF() * picked.alphaF())
        return [picked] * len(readings)
    if not ink.readings_in_link_colours:
        links = []
    greyed = ink.reading_colour is ReadingColour.GREY
    if not greyed and (ink.reading_colour is not ReadingColour.LINK or not links):
        return []
    tone = _tone_key(ink, row)
    if cache is not None and not greyed:
        kept = cache.readings.get(index)
        if kept is not None and kept[0] == tone and kept[1] == links:
            return kept[2]
    muted = link_ink(grey(ink), ink, row, reading_lines.ALPHA) if greyed else None
    found: list[QColor | None] = []
    for reading in readings:
        colour = next(
            (c for start, end, c, _ in links if start <= reading.start < end), None
        )
        found.append(
            muted if colour is None else link_ink(colour, ink, row, reading_lines.ALPHA)
        )
    if cache is not None and not greyed:
        cache.readings[index] = tone, links, found
    return found


def paint_line(
    style: CaptionStyle,
    painter: QPainter,
    line: Line,
    laid: LaidLine,
    at: QPointF,
    ink: Ink,
    marks: Marks | None = None,
    *,
    pair_opacity: dict[int, float] | None = None,
    link_fades: dict[tuple[int, int], float] | None = None,
    coloured_words_fn: Callable[..., list[Coloured]],
    reading_colours_fn: Callable[..., list[QColor | None]],
    underlines_fn: Callable[..., None],
    flow_arrows_fn: Callable[..., None],
) -> None:
    """Draw `laid` (the layout of `line`) with its top left at `at`."""
    today = line_alpha(line, ink)
    alpha = (
        1.0 if ink.panel == LIGHT_PANEL else strength(today, ink.contrast)
    )  # dots, lines, arrows: as faint
    if line.by_you and style.own_bar:
        _own_bar(painter, line, laid, at, ink, right=style.own_right)
    if laid.label is not None:
        ink.paint_label(painter, laid.label, at, _label_colour(line, ink))
    clip = painter.clipBoundingRect() if painter.hasClipping() else None
    flowed: list[tuple[LaidRow, QPointF, list[Linked]]] = []
    fading = pair_opacity is not None or any(r.opacity < 1.0 for r in laid.rows)
    base_opacity = painter.opacity() if fading else 1.0
    for row in laid.rows:
        top_left = QPointF(at.x(), at.y() + row.top)
        if clip is not None:
            bounds = row.layout.boundingRect()
            y = top_left.y()
            if (
                y + bounds.bottom() + row.below_band <= clip.top()
                or y + bounds.top() - row.band >= clip.bottom()
            ):
                continue  # out of view, reading bands included
        if fading:
            pair = pair_opacity.get(row.row.clause, 1.0) if pair_opacity else 1.0
            painter.setOpacity(base_opacity * pair * row.opacity)
        original = row.row.kind is RowKind.ORIGINAL
        base = ink.original if original else ink.translation
        unfinished = line.live or line.provisional
        colour = ink.unfinished if unfinished and ink.unfinished is not None else base
        scale = 1.0 if original else ink.translation_alpha
        color = drawn_ink(colour, min(1.0, today * scale), ink)
        established = row.row.established if unfinished else None
        if established:
            # Settled characters in a live row keep their final ink (0228).
            final = drawn_ink(base, min(1.0, ink.alpha * scale), ink)
            if established >= len(row.row.text.removesuffix(LIVE_TRAIL)):
                color, established = final, None
        selections, dotted, links = split_marks(row_marks(line, row, marks))
        selections, saved = _split_saved(selections) if selections else (selections, [])
        if saved:
            _saved_pills(
                painter, row, top_left, saved, alpha, laid.link_paint, ink.panel
            )
        if ink.edge is not TextEdge.NONE:
            _edge(painter, row, top_left, color, ink.edge)
        painter.setPen(color)
        coloured = (
            ink.said_in_link_colours if original else ink.translation_in_link_colours
        )
        words = (
            coloured_words_fn(
                links,
                ink,
                color,
                laid.link_paint,
                row.visual_key,
                row.row.clause,
                link_fades,
            )
            if coloured and links
            else []
        )
        saved_words = [(s, e, _saved_text_colour(c, ink, color)) for s, e, c in saved]
        correcting = ink.correction is not None and original and row.row.corrected
        shown_words = (
            [
                w
                for w in words
                if not any(
                    s == w[0]
                    and e == w[1]
                    and link_fades.get((row.row.clause, lk), 1.0) <= 0.0
                    for s, e, _, lk in links
                )
            ]
            if saved_words and link_fades
            else words
        )
        if (
            not selections
            and not correcting
            and (shown_words or saved_words or is_large_layout(painter, row.layout))
        ):
            spans: list[Coloured] = [(0, established, final)] if established else []
            for group in (saved_words, shown_words):
                if group:
                    spans = _overlay_spans(spans, group)
            in_colours(painter, row.layout, top_left, color, spans)
            painter.setPen(color)
        else:  # beside other marks (search matches, corrections): Qt's ranges
            ranges: list[QTextLayout.FormatRange] = (
                [_coloured_range(0, established, final)] if established else []
            )
            ranges += [_format_range(w) for w in (*saved_words, *shown_words)]
            ranges += selections
            if ink.correction is not None and original:  # over the rest
                ranges += [
                    _coloured_range(s, e, ink.correction) for s, e in row.row.corrected
                ]
            drawn_whole(ranges)
            row.layout.draw(painter, top_left, ranges)
        on_light = ink.panel == LIGHT_PANEL
        for placed, font, fg, colours in (
            (
                row.above,
                row.above_font,
                color,
                reading_colours_fn(
                    row.above, links, ink, color, laid.link_paint, row.visual_key
                )
                if row.above and row.above_font is not None
                else [],
            ),
            (
                row.below,
                row.below_font,
                drawn_ink(grey(ink), min(1.0, today * 0.72), ink),
                [],
            ),
        ):
            if placed and font is not None:
                reading_lines.draw(
                    painter, placed, font, top_left, fg, colours, on_light
                )
        if row.trails:
            _trails(painter, row, top_left, color)
        if dotted:
            paint_dots(painter, row.layout, top_left, dotted, alpha)
        if links and not style.arrows:
            underlines_fn(
                painter,
                row,
                top_left,
                links,
                alpha,
                style,
                laid.link_paint,
                ink,
                row.row.clause,
                link_fades,
            )
        if style.arrows:
            flowed.append((row, QPointF(0, row.top), links))

    if fading:
        painter.setOpacity(base_opacity)
    if flowed:
        flow_arrows_fn(painter, at, flowed, alpha, style, laid.link_paint, link_fades)
