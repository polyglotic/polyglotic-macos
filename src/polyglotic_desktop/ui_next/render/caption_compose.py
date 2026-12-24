"""Flow composition, line slicing, font measurement, and hit testing."""

from __future__ import annotations

from collections import OrderedDict
from collections.abc import Callable, Iterable
from dataclasses import replace
from typing import TYPE_CHECKING, Protocol

from PySide6.QtCore import QPointF
from PySide6.QtGui import QFontMetricsF, QTextLayout, QTextLine, QTextOption

from polyglotic_desktop.core.listening.display import LIVE_TRAIL, CaptionRow, RowKind
from polyglotic_desktop.ui_next.render.caption_flow import (
    _above,
    _advance,
    _begun,
    _break_at,
    _italic,
    _rest,
    _row_model,
    visible_row,
)
from polyglotic_desktop.ui_next.render.caption_types import (
    CaptionStyle,
    LaidLine,
    LaidRow,
    _codepoints,
    _ComposedLineLayout,
    _local_span_rects,
    _units,
    cursor_x,
)
from polyglotic_desktop.ui_next.views.captions import Line
from polyglotic_desktop.ui_next.views.flow import Flowed

if TYPE_CHECKING:
    from PySide6.QtCore import QRectF
    from PySide6.QtGui import QFont

    from polyglotic_desktop.core.listening.captions import Language
    from polyglotic_desktop.ui_next.render.reading_lines import Ruby


class _ComposeEngine(Protocol):
    style: CaptionStyle
    laid_out: int

    def _font(
        self,
        row: CaptionRow,
        text_size: float,
        italic: bool,
        own_size: bool = True,
        fit: float = 1.0,
    ) -> QFont: ...
    def _ruby(self, row: CaptionRow, font: QFont) -> Ruby | None: ...
    def _latin(self, row: CaptionRow, font: QFont) -> QFont | None: ...
    def _link_room(self, font: QFont) -> float: ...


class KeptLine:
    """A line's layouts while its rows stay the same, by (width, text size)."""

    __slots__ = (
        "composed",
        "label",
        "live",
        "previous",
        "provisional",
        "rows",
        "sized",
    )

    def __init__(self, line: Line, prior: KeptLine | None) -> None:
        self.rows = line.rows
        self.provisional = line.provisional
        self.live = line.live
        self.previous = (
            prior.composed if prior and prior.live and not line.replaces else {}
        )
        self.label = line.label
        self.sized: OrderedDict[tuple[int, float, float], LaidLine] = OrderedDict()
        self.composed: OrderedDict[tuple[int, float, float], Flowed] = OrderedDict()

    def holds(self, line: Line) -> bool:
        return (
            (self.rows is line.rows or self.rows == line.rows)
            and self.provisional == line.provisional
            and self.live == line.live
            and self.label == line.label
        )


def char_under(
    rows: Iterable[tuple[LaidRow, QPointF]], pos: QPointF
) -> tuple[LaidRow, QPointF, int] | None:
    """Find the character under `pos` across laid-out rows and their origins."""
    found: tuple[float, LaidRow, QPointF, int] | None = None
    for row, origin in rows:
        layout = row.layout
        for i in range(layout.lineCount()):
            text_line = layout.lineAt(i)
            box = text_line.naturalTextRect()
            if row.band:  # a reading over a character is over the character
                box.setTop(box.top() - row.band)
            if box.translated(origin).contains(pos):
                index = text_line.xToCursor(
                    pos.x() - origin.x(), QTextLine.CursorPosition.CursorOnCharacter
                )
                if row.continues and index >= _units(
                    row.row.text.rstrip(), 0, len(row.row.text)
                ):
                    continue
                candidate = (
                    abs(box.translated(origin).center().y() - pos.y()),
                    row,
                    origin,
                    row.source_index(index),
                )
                if found is None or candidate[0] < found[0]:
                    found = candidate
    return None if found is None else found[1:]


type PaintedLine = tuple[Line, LaidLine, QPointF]


def painted_char_under(
    lines: Iterable[PaintedLine], pos: QPointF
) -> tuple[Line, LaidRow, QPointF, int] | None:
    """Find the character in the first eligible painted caption under `pos`."""
    for line, laid, at in lines:
        rows = ((row, at + QPointF(0, row.top)) for row in laid.rows)
        found = char_under(rows, pos)
        if found is not None:
            return line, *found
    return None


def painted_row(
    lines: Iterable[PaintedLine], index: int, span: tuple[int, int] | None = None
) -> tuple[Line, LaidRow, QPointF] | None:
    """Find a painted source row, optionally constrained to an overlapping span."""
    for line, laid, at in lines:
        for row in laid.rows:
            if row.index == index and (
                span is None
                or (row.start < span[1] and span[0] < row.start + len(row.row.text))
            ):
                return line, row, at + QPointF(0, row.top)
    return None


def span_rects(layout: QTextLayout, start: int, end: int) -> list[QRectF]:
    """Rectangles for a UTF-16 span, relative to the supplied layout."""
    rects = _local_span_rects(layout, start, end)
    if isinstance(layout, _ComposedLineLayout):
        for offset, dy, fragment in layout.following:
            if offset >= end:
                break
            for rect in _local_span_rects(fragment, start - offset, end - offset):
                rects.append(rect.translated(0, dy))
    return rects


def single_line_rows(
    row: LaidRow,
    continuations: set[tuple[int, int]],
    mark_overflow: bool,
    *,
    right: bool = False,
    width: float = 0.0,
    font_metrics_cls: type[QFontMetricsF] = QFontMetricsF,
) -> tuple[LaidRow, ...]:
    """Expose a composer's visual lines as separate single-line painted rows."""
    if mark_overflow and row.row.continues:
        continuations.add((row.index, row.layout.lineCount() - 1))
    if row.layout.lineCount() <= 1 and (
        not mark_overflow or (row.index, 0) not in continuations
    ):
        if row.layout.textOption().wrapMode() == QTextOption.WrapMode.NoWrap:
            return (row,)
        single = visible_row(row, 0, len(row.row.text), QPointF())
        return (replace(single, trails=row.trails),)
    text = row.row.text
    result: list[LaidRow] = []
    following = []
    for number in range(row.layout.lineCount()):
        source = row.layout.lineAt(number)
        first = _codepoints(text, source.textStart())
        end = _codepoints(text, source.textStart() + source.textLength())
        single = visible_row(
            row,
            first,
            end,
            QPointF(),
            continues=mark_overflow and (row.index, number) in continuations,
        )
        if right and single.continues and single.layout.lineCount() > 0:
            qt_line = single.layout.lineAt(0)
            edge = qt_line.naturalTextRect().right()
            for marks, font in (
                (single.above, single.above_font),
                (single.below, single.below_font),
            ):
                if marks and font is not None:
                    metrics = font_metrics_cls(font)
                    edge = max(
                        edge,
                        max(m.x + metrics.horizontalAdvance(m.text) for m in marks),
                    )
            if edge > width:
                shift = min(source.position().x(), edge - width)
                if shift > 0.0:
                    single = visible_row(
                        row,
                        first,
                        end,
                        QPointF(-shift, 0.0),
                        continues=True,
                    )
        line_y = source.y()
        next_y = (
            row.layout.lineAt(number + 1).y()
            if number + 1 < row.layout.lineCount()
            else float("inf")
        )
        single = replace(
            single,
            visual_line=number,
            trails=tuple(
                QPointF(mark.x(), mark.y() - (single.top - row.top))
                for mark in row.trails
                if (number == 0 or line_y <= mark.y()) and mark.y() < next_y
            ),
        )
        if result:
            following.append(
                (source.textStart(), single.top - result[0].top, single.layout)
            )
        result.append(single)
    if following:
        first_layout = result[0].layout
        assert isinstance(first_layout, _ComposedLineLayout)
        first_layout.following = tuple(following)
    return tuple(result)


def flowed_rows(
    engine: _ComposeEngine,
    line: Line,
    flowed: Flowed,
    width: int,
    text_size: float,
    top: float,
    fit: float = 1.0,
    *,
    single_line_rows_fn: Callable[..., tuple[LaidRow, ...]] = single_line_rows,
) -> tuple[tuple[LaidRow, ...], float, tuple[float, ...]]:
    """Shape each clause's text in context, then slice into visual rows."""
    style: CaptionStyle = engine.style
    model = line.model or _row_model(line)
    italic = _italic(line, style)
    right = line.by_you and style.own_right
    index = {(row.clause, row.kind): n for n, row in enumerate(line.rows)}
    fonts_ = [engine._font(row, text_size, italic, fit=fit) for row in line.rows]
    rubies = [
        engine._ruby(row, font) for row, font in zip(line.rows, fonts_, strict=True)
    ]
    layouts: dict[int, QTextLayout] = {}
    tops: dict[int, float] = {}
    trails: dict[int, list[QPointF]] = {}
    continuations: set[tuple[int, int]] = set()
    alone: list[tuple[RowKind, float, float]] = []
    for placed_line in flowed.lines:
        flow_line = (
            replace(placed_line, top=placed_line.top + top) if top else placed_line
        )
        on_line = None
        placed_runs: list[tuple[QTextLine, float, float]] = []
        has_live_trail = False
        right_edge = 0.0
        for run in flow_line.runs:
            n = index.get((run.words.clause, run.words.side))
            if n is None:
                continue
            on_line = n
            row = line.rows[n]
            clause = model.clauses[run.words.clause]
            end = run.words.end
            clause_len = len(clause.text(run.words.side))
            if end >= clause_len:
                end = len(row.text)  # with a live caption's trail
                if right and end > clause_len and row.text.endswith(LIVE_TRAIL):
                    has_live_trail = True
            layout = layouts.get(n)
            if layout is None:
                layout = layouts[n] = _begun(
                    row.text,
                    fonts_[n],
                    rubies[n],
                    engine._latin(row, fonts_[n]),
                    no_wrap=run.words.start == 0 and end == len(row.text),
                )
            text_line = layout.createLine()
            if not text_line.isValid():
                continue
            ruby = rubies[n]
            lead = ruby.before[run.words.start] if ruby is not None else 0.0
            _break_at(text_line, row.text, end)
            row_top = tops.setdefault(n, flow_line.top)
            x = run.x + lead
            y_pos = flow_line.top - row_top + flow_line.ascent - text_line.ascent()
            text_line.setPosition(QPointF(x, y_pos))
            if right:
                placed_runs.append((text_line, x, y_pos))
                right_edge = max(right_edge, x + text_line.naturalTextWidth())
                if ruby is not None and clause_len > run.words.start:
                    last_idx = clause_len - 1
                    if last_idx < len(ruby.after) and ruby.after[last_idx]:
                        right_edge = max(
                            right_edge,
                            cursor_x(text_line, _units(row.text, 0, clause_len))
                            + ruby.after[last_idx],
                        )
        shift = 0.0
        if right and has_live_trail and placed_runs and right_edge > width:
            min_x = min(x for _, x, _ in placed_runs)
            shift = min(min_x, right_edge - width)
            if shift > 0.0:
                for text_line, x, y_pos in placed_runs:
                    text_line.setPosition(QPointF(x - shift, y_pos))
        if on_line is not None:
            if flow_line.continues:
                continuations.add((on_line, layouts[on_line].lineCount() - 1))
            row_top = tops[on_line]
            trails.setdefault(on_line, []).extend(
                QPointF(x - shift, flow_line.top - row_top + flow_line.ascent)
                for x in flow_line.joins
            )
        else:
            alone.extend(
                (flow_line.side, x, flow_line.top + flow_line.ascent)
                for x in flow_line.joins
            )
    for side, x, baseline in alone:
        n = next((n for n in sorted(tops) if line.rows[n].kind is side), None)
        if n is not None:
            trails.setdefault(n, []).append(QPointF(x, baseline - tops[n]))
    y = placed = top + flowed.height
    rows = []
    for n, row in enumerate(line.rows):
        layout = layouts.get(n)
        ruby = rubies[n]
        if layout is None:
            layout = _begun(
                row.text,
                fonts_[n],
                ruby,
                engine._latin(row, fonts_[n]),
            )
        y = _rest(layout, y, tops.setdefault(n, y), width, right, ruby)
        layout.endLayout()
        full = fonts_[n]
        if row.kind is RowKind.TRANSLATION and style.translation_size is not None:
            full = engine._font(row, text_size, italic, own_size=False, fit=fit)
        marks = tuple(trails.get(n, ()))
        rows.append(
            LaidRow(
                row,
                layout,
                tops[n],
                n,
                full.pixelSize(),
                marks,
                *_above(layout, row, ruby),
            )
        )
        engine.laid_out += 1
    rows = [
        single
        for row in rows
        for single in single_line_rows_fn(
            row,
            continuations,
            style.paired_lines,
            right=right,
            width=float(width),
        )
    ]
    rows.sort(key=lambda laid: (laid.top, laid.index))
    y_after_rest = y
    ends = [top + end for end in flowed.breaks]
    if y_after_rest > placed or not ends:
        ends.append(y_after_rest)
    shaped_bottom = max(
        (
            r.top + r.layout.lineAt(k).y() + r.layout.lineAt(k).height()
            for r in rows
            for k in range(r.layout.lineCount())
        ),
        default=0.0,
    )
    if shaped_bottom > y:
        y = shaped_bottom
        ends[-1] = max(ends[-1], y)
    return tuple(rows), y, tuple(ends)


class FlowFont:
    """One font's measuring for the composer (`views.flow.Font`), caching widths."""

    WIDTHS_KEPT = 512

    def __init__(
        self,
        font: QFont,
        link_room: float,
        latin: QFont | None = None,
        *,
        font_metrics_cls: type[QFontMetricsF] = QFontMetricsF,
        text_layout_cls: type[QTextLayout] = QTextLayout,
    ) -> None:
        metrics = font_metrics_cls(font)
        self._metrics = metrics
        self._latin = None if latin is None else font_metrics_cls(latin)
        self._widths: OrderedDict[str, float] = OrderedDict()
        ascent = metrics.ascent()
        below = metrics.height() - ascent
        sample = text_layout_cls("Ágyj", font)
        sample.beginLayout()
        line = sample.createLine()
        if line.isValid():
            line.setLineWidth(10_000)
            ascent = max(ascent, line.ascent())
            below = max(below, line.height() - line.ascent())
        sample.endLayout()
        self.ascent = ascent
        self.below = below + link_room

    def width(self, text: str) -> float:
        found = self._widths.get(text)
        if found is not None:
            self._widths.move_to_end(text)
            return found
        found = _advance(self._metrics, self._latin, text)
        self._widths[text] = found
        if len(self._widths) > self.WIDTHS_KEPT:
            self._widths.popitem(last=False)
        return found


class FlowFonts:
    """The composer's measuring (`views.flow.Fonts`) at one text size."""

    def __init__(
        self,
        engine: _ComposeEngine,
        text_size: float,
        italic: bool,
        fit: float = 1.0,
        *,
        font_metrics_cls: type[QFontMetricsF] = QFontMetricsF,
        text_layout_cls: type[QTextLayout] = QTextLayout,
    ) -> None:
        self._engine, self._text_size, self._italic = engine, text_size, italic
        self._fit = fit
        self._font_metrics_cls = font_metrics_cls
        self._text_layout_cls = text_layout_cls
        self._fonts: dict[int, FlowFont] = {}

    def font(self, side: RowKind, language: Language | None, text: str) -> FlowFont:
        engine = self._engine
        row = CaptionRow(text, side, language, 0, True)
        font = engine._font(row, self._text_size, self._italic, fit=self._fit)
        found = self._fonts.get(id(font))
        if found is None:
            room = engine._link_room(font) if engine.style.link_room else 0.0
            latin = engine._latin(row, font)
            found = self._fonts[id(font)] = FlowFont(
                font,
                room,
                latin,
                font_metrics_cls=self._font_metrics_cls,
                text_layout_cls=self._text_layout_cls,
            )
        return found
