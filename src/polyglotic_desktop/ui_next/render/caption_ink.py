"""Colour, contrast, edge, saved-word pill, and format-run helpers for captions.

Internal companion to `caption_layout`. Holds the paint-time format-run cache
(`_RUNS`), re-exported directly from `caption_layout` so callers and tests
share the exact same cache object.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING

from PySide6.QtCore import Qt
from PySide6.QtGui import (
    QBrush,
    QColor,
    QGlyphRun,
    QPainter,
    QPen,
    QTextCharFormat,
    QTextFormat,
    QTextLayout,
)

from polyglotic_desktop.ui_next.render import reading_lines
from polyglotic_desktop.ui_next.render.caption_types import (
    LINK_MARK,
    SAVED_MARK,
    SAVED_PILL_BORDER_ALPHA,
    SAVED_PILL_BORDER_PX,
    SAVED_PILL_FILL_ALPHA,
    SAVED_PILL_INSET_Y_PX,
    SAVED_PILL_PAD_X_PX,
    SAVED_PILL_RADIUS_PX,
    Coloured,
    Ink,
    LaidRow,
    Linked,
    Mark,
    _LaidLinks,
    _local_span_rects,
    _paint_glyph_edge,
    _shade,
    _units,
)
from polyglotic_desktop.ui_next.render.large_glyphs import draw_glyph_runs
from polyglotic_desktop.ui_next.views.caption_window import (
    LIGHT_PANEL,
    LIGHT_SAVED,
    TextEdge,
)
from polyglotic_desktop.ui_next.views.captions import Line
from polyglotic_desktop.ui_next.views.contrast import AA_TEXT, readable_on
from polyglotic_desktop.ui_next.views.contrast import luminance as _luminance
from polyglotic_desktop.ui_next.views.tone import (
    SAVED_WORD_INK,
    floor_alpha,
    ratio,
    reading_grey,
    vibrant,
)

if TYPE_CHECKING:
    from PySide6.QtCore import QPointF, QRectF

_DASHED = QTextCharFormat.UnderlineStyle.DashUnderline

Dotted = tuple[int, int, QColor, bool]
"""Characters `[start, end)` marked below the underline's place, in a
colour; dashes rather than dots if the last is True."""


def split_marks(
    marks: Sequence[Mark],
) -> tuple[list[QTextLayout.FormatRange], list[Dotted], list[Linked]]:
    """A row's marks as the format ranges Qt draws with its text, and apart:
    the dotted and dashed ones - drawn as dots or dashes below where an
    underline goes, so an underline on the same word doesn't replace them -
    and Colours' word links, underlined below the descenders (`_underlines`)."""
    selections = []
    dotted = []
    links = []
    for start, end, format_ in marks:
        if format_.hasProperty(LINK_MARK):
            link = int(format_.property(LINK_MARK))
            links.append((start, end, format_.underlineColor(), link))
            continue
        style = format_.underlineStyle()
        if style is _DASHED:
            dotted.append((start, end, format_.underlineColor(), True))
            continue
        selection = QTextLayout.FormatRange()
        selection.start, selection.length = start, end - start
        selection.format = format_
        selections.append(selection)
    return selections, dotted, links


_SEEN_THROUGH = QBrush(Qt.GlobalColor.transparent)
_FOREGROUND = QTextFormat.Property.ForegroundBrush
_BACKGROUND = QTextFormat.Property.BackgroundBrush


def drawn_whole(selections: list[QTextLayout.FormatRange]) -> None:
    """Each range that colours its text given a background - transparent,
    where it has none - so Qt draws it whatever its neighbour.

    Qt's `QTextLayout.draw` skips a text-colouring range with no background
    whose region overlaps one drawn already. It rounds each region out to
    whole pixels, and a word split over two poured lines has a region
    reaching the next word. So a coloured word right after another was
    drawn plain: on Windows after a split word, at some widths; on GitHub's
    Mac, whose font has fractional advances (22.42 px a character), after
    any coloured word."""
    for selection in selections:
        format_ = selection.format
        if format_.hasProperty(_FOREGROUND) and not format_.hasProperty(_BACKGROUND):
            seen_through = QTextCharFormat(format_)
            seen_through.setBackground(_SEEN_THROUGH)
            selection.format = seen_through


LIGHT_LINK_CONTRAST = 5.1
"""Target against the solid panel. Leaves 4.5:1 even on the saved fill
without pushing neighbouring link shades together."""
LINK_CONTRAST = 5.0
"""A word or a reading drawn in its link's colour reaches this against the
panel drawn solid, as faint as it's drawn: 4.5:1 (`AA_TEXT`) with room to
spare - and, seen through a panel that isn't solid, large text's 3:1 over
a light or a black video (`readable_through`)."""


def _link_panel_opacity(ink: Ink) -> float:
    """Dark-outlined glyphs sit on their dark outline, so use solid-panel link ink."""
    dark = ink.panel is not None and _luminance(ink.panel) <= 0.5
    return 1.0 if ink.edge is TextEdge.OUTLINE and dark else ink.panel_opacity


_LINK_INK_CACHE: dict[
    tuple[int, str | None, float, TextEdge, float, float, float], QColor
] = {}
_LINK_INK_CACHE_LIMIT = 256


def link_ink(colour: QColor, ink: Ink, row: QColor, faint: float = 1.0) -> QColor:
    """A link's `colour` as a word or a reading is drawn in it: as faint as
    its `row`'s text (and `faint` again: a reading's), and readable so on
    the panel (`Ink.panel`), solid and seen through at its opacity
    (`Ink.panel_opacity`) - moved towards white on a dark panel, black on
    a light one, only as far as it needs. With the contrast
    slider soft it reads at less (`views.tone.ratio`), and as faint
    as its row only while its own colour still reaches the floor there:
    washed towards white, ten link colours ran together (red and pink 4.8
    apart on Classic)."""
    alpha = row.alphaF()
    key = (
        colour.rgb(),
        ink.panel,
        ink.panel_opacity,
        ink.edge,
        ink.contrast,
        alpha,
        faint,
    )
    cached = _LINK_INK_CACHE.get(key)
    if cached is not None:
        return QColor(cached)
    if ink.panel == LIGHT_PANEL:
        # Keep the separation of the same hues on older rows.
        found = QColor(
            _shade(
                colour.name(), ink.panel, ink.panel_opacity, 1.0, LIGHT_LINK_CONTRAST
            )
        )
    else:
        found = QColor(colour)
        if ink.panel is not None:
            panel_opacity = _link_panel_opacity(ink)
            if ink.contrast < 0:  # the floor reached by its ink, not by washing it out
                least = floor_alpha(colour.name(), ink.panel, panel_opacity) / faint
                alpha = min(1.0, max(alpha, least))
            found = QColor(
                _shade(
                    colour.name(),
                    ink.panel,
                    panel_opacity,
                    alpha * faint,
                    ratio(LINK_CONTRAST, ink.contrast),
                )
            )
        found.setAlphaF(alpha)
    if len(_LINK_INK_CACHE) >= _LINK_INK_CACHE_LIMIT:
        _LINK_INK_CACHE.clear()
    _LINK_INK_CACHE[key] = QColor(found)
    return found


def _edge(
    painter: QPainter, row: LaidRow, at: QPointF, colour: QColor, edge: TextEdge
) -> None:
    """Draw `row` and its reading line again beneath it as a snapped halo/outline."""
    readings = (
        reading_lines.glyphs(row.above, row.above_font)
        if row.above and row.above_font is not None
        else ()
    )
    _paint_glyph_edge(
        painter,
        at,
        row.layout.glyphRuns(),
        colour,
        edge,
        max(1.0, row.layout.font().pixelSize() / 21.0),
        readings=readings,
        faint_colour=reading_lines.faint,
    )


def _label_colour(line: Line, ink: Ink) -> QColor:
    """A line's label's colour: its own (your own speech's) at the
    vibrance chosen, or the ink's."""
    if not line.label_color:
        return QColor(ink.label)
    colour = vibrant(line.label_color, ink.vibrance)
    if ink.panel is not None:
        colour = readable_on(colour, ink.panel, 5.6)
    return QColor(colour)


def _split_saved(
    selections: list[QTextLayout.FormatRange],
) -> tuple[list[QTextLayout.FormatRange], list[Coloured]]:
    """Separate saved-word marks from other text format ranges."""
    other: list[QTextLayout.FormatRange] = []
    saved: list[Coloured] = []
    for part in selections:
        if part.format.hasProperty(SAVED_MARK):
            saved.append(
                (part.start, part.start + part.length, part.format.foreground().color())
            )
        else:
            other.append(part)
    if len(saved) > 1:
        saved.sort(key=lambda item: item[:2])
    return other, saved


def _saved_text_colour(colour: QColor, ink: Ink, row: QColor) -> QColor:
    """Saved-word text ink matched to its row's alpha and panel contrast."""
    alpha = row.alphaF()
    if ink.panel == LIGHT_PANEL or (alpha >= 0.999 and ink.contrast == 0):
        return colour
    found = QColor(colour)
    if ink.panel is not None:
        found = QColor(
            _shade(
                SAVED_WORD_INK,
                ink.panel,
                _link_panel_opacity(ink),
                alpha,
                ratio(AA_TEXT, ink.contrast),
            )
        )
    found.setAlphaF(alpha)
    return found


def _saved_pills(
    painter: QPainter,
    row: LaidRow,
    at: QPointF,
    saved: list[Coloured],
    alpha: float,
    cache: _LaidLinks | None,
    panel: str | None,
) -> None:
    """Draw a rounded `SAVED_WORD_INK` pill behind each saved word."""
    kept = cache.saved_pills.get(row.visual_key) if cache is not None else None
    if kept is None or kept[0] != saved:
        scale = max(0.5, row.layout.font().pixelSize() / 21.0)
        pad_x = SAVED_PILL_PAD_X_PX * scale
        inset_y = SAVED_PILL_INSET_Y_PX * scale
        radius = SAVED_PILL_RADIUS_PX
        border_w = SAVED_PILL_BORDER_PX * scale
        pills: list[tuple[QColor, QRectF, float, float]] = []
        text = row.row.text
        for start, end, border in saved:
            for rect in _local_span_rects(
                row.layout, _units(text, 0, start), _units(text, 0, end)
            ):
                pills.append(
                    (
                        border,
                        rect.adjusted(-pad_x, inset_y, pad_x, -inset_y),
                        radius,
                        border_w,
                    )
                )
        kept = saved, pills
        if cache is not None:
            cache.saved_pills[row.visual_key] = kept
    _, pills = kept
    if not pills:
        return
    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    fill = QColor(LIGHT_SAVED if panel == LIGHT_PANEL else SAVED_WORD_INK)
    if panel != LIGHT_PANEL:
        fill.setAlphaF(SAVED_PILL_FILL_ALPHA * alpha)
    painter.setBrush(fill)
    pen = QPen()
    for border, rect, radius, border_w in pills:
        stroke = QColor(border)
        stroke.setAlphaF(stroke.alphaF() * SAVED_PILL_BORDER_ALPHA * alpha)
        pen.setColor(stroke)
        pen.setWidthF(border_w)
        painter.setPen(pen)
        painter.drawRoundedRect(rect.translated(at), radius, radius)
    painter.restore()


def _overlay_spans(
    base: Sequence[Coloured], over: Sequence[Coloured]
) -> list[Coloured]:
    """Merge two sorted non-overlapping colour span lists; `over` wins."""
    if not base:
        return list(over)
    if not over:
        return list(base)
    merged: list[Coloured] = []
    pos = 0
    for o_start, o_end, o_col in over:
        o_start = max(o_start, pos)
        if o_start >= o_end:
            continue
        for b_start, b_end, b_col in base:
            if b_end <= pos:
                continue
            if b_start >= o_start:
                break
            merged.append((max(b_start, pos), min(b_end, o_start), b_col))
        merged.append((o_start, o_end, o_col))
        pos = o_end
    for b_start, b_end, b_col in base:
        if b_end > pos:
            merged.append((max(b_start, pos), b_end, b_col))
            pos = b_end
    return merged


def _coloured_range(start: int, end: int, colour: QColor) -> QTextLayout.FormatRange:
    """Characters `[start, end)` of a row drawn in `colour`."""
    part = QTextLayout.FormatRange()
    part.start, part.length = start, max(0, end - start)
    part.format = QTextCharFormat()
    part.format.setForeground(colour)
    return part


def _format_range(word: Coloured) -> QTextLayout.FormatRange:
    """`word` as the format range `QTextLayout.draw` colours it with, beside
    other marks' ranges."""
    start, end, colour = word
    part = QTextLayout.FormatRange()
    part.start, part.length = start, end - start
    part.format = QTextCharFormat()
    part.format.setForeground(colour)
    return part


def in_colours(
    painter: QPainter,
    layout: QTextLayout,
    at: QPointF,
    colour: QColor,
    words: Sequence[Coloured],
) -> None:
    """`layout` drawn with its top left at `at`, in `colour`, and `words`
    (in order, apart) each in its own: every glyph drawn once, in one
    colour. `QTextLayout.draw` with a format range a word draws
    each word's line again under a clip of its own, and unites the
    clips: with both sides' linked words coloured, a run-on live update
    went over a new caption's budget on CI."""
    for which, runs in _runs(layout, tuple((start, end) for start, end, _ in words)):
        draw_glyph_runs(painter, at, runs, colour if which < 0 else words[which][2])


Runs = list[tuple[int, list[QGlyphRun]]]
"""A layout's glyphs in the order drawn, in parts: each part's word (its
index among the coloured words; -1 for none, the row's colour) and its
glyph runs."""

_RUNS: dict[int, tuple[QTextLayout, tuple[tuple[int, int], ...], Runs]] = {}
"""Each laid-out row's `Runs`, by the layout's identity, while its words
are the same: a row is drawn at every paint, and laid out once."""
RUNS_KEPT = 600


def _runs(layout: QTextLayout, spans: tuple[tuple[int, int], ...]) -> Runs:
    kept = _RUNS.get(id(layout))
    if kept is not None and kept[0] is layout and kept[1] == spans:
        return kept[2]
    if len(_RUNS) >= RUNS_KEPT:
        _RUNS.clear()
    found: Runs = []
    for i in range(layout.lineCount()):
        line = layout.lineAt(i)
        first = line.textStart()
        last = first + line.textLength()
        done = first
        for which, (start, end) in enumerate(spans):
            start, end = max(start, done), min(end, last)
            if start >= end:
                continue
            if start > done:
                found.append((-1, line.glyphRuns(done, start - done)))
            found.append((which, line.glyphRuns(start, end - start)))
            done = end
        if done < last:
            found.append((-1, line.glyphRuns(done, last - done)))
    _RUNS[id(layout)] = (layout, spans, found)
    return found


READING_GREY = "#a3a6ab"
"""Readings' grey without a panel to work it from (`grey`)."""


def grey(ink: Ink) -> QColor:
    """Base grey for readings before adjusting for local contrast.

    When the panel colour is known, `views.tone.reading_grey` picks
    a lightness between the panel and the original text."""
    if ink.panel is None:
        return QColor(READING_GREY)
    return QColor(reading_grey(ink.panel, ink.original.name()))
