"""The caption layout engine: caption lines laid out for a width and text
size, and painted - shared by the caption windows and the transcripts
(decision 0031).

Text already shown never moves down while the window size, text size and
scroll position stay fixed. A shorter revision or retraction leaves a gap
at that place. New content fills it or pushes earlier rows up.
Scrolling, returning to live and resizing establish fresh positions.
Caption windows apply this in views.scene_orchestrator before animating a layout.

Holds caption text in its layouts: never log them.
"""

from __future__ import annotations

from collections import OrderedDict
from collections.abc import Sequence
from dataclasses import replace
from typing import TYPE_CHECKING

from PySide6.QtGui import QFont, QFontDatabase, QFontMetricsF, QTextLayout

from polyglotic_desktop.core.lexicon.romaji import romaji
from polyglotic_desktop.core.lexicon.zhuyin import zhuyin
from polyglotic_desktop.core.listening.display import (
    CaptionRow,
    JapaneseReading,
    ReadingSystem,
    RowKind,
)
from polyglotic_desktop.core.shared.language_rules import ReadingLine, rules
from polyglotic_desktop.ui_next.kit import caption_faces, fonts, style
from polyglotic_desktop.ui_next.render import (
    caption_compose,
    caption_links,
    reading_lines,
)
from polyglotic_desktop.ui_next.render.caption_compose import (
    char_under,
    painted_char_under,
    painted_row,
    span_rects,
)
from polyglotic_desktop.ui_next.render.caption_compose import (
    single_line_rows as _single_line_rows,
)
from polyglotic_desktop.ui_next.render.caption_flow import (
    OWN_BAR_GAP_PX,
    _italic,
    _row_model,
    _script,
    caption_language,
    graphemes,
    moving_layout,
    visible_row,
)
from polyglotic_desktop.ui_next.render.caption_ink import (
    _RUNS,
    LIGHT_LINK_CONTRAST,
    LINK_CONTRAST,
    READING_GREY,
    drawn_whole,
    grey,
    in_colours,
    link_ink,
    split_marks,
)
from polyglotic_desktop.ui_next.render.caption_types import (
    ARROW_CLAUSE_GAP,
    ARROW_ROW_GAP,
    CJK_FAMILIES,
    LANGUAGE_SIZE_FAMILIES,
    LATIN_FAMILIES,
    LATIN_LANGUAGE,
    LINK_GAP_PX,
    LINK_MARK,
    LINK_PX,
    RUBIES_KEPT,
    SAVED_MARK,
    SAVED_PILL_FILL_ALPHA,
    CaptionStyle,
    Coloured,
    Ink,
    LaidLine,
    LaidRow,
    Linked,
    Mark,
    Marks,
    _LaidLinks,
    cursor_x,
    draw_text_edge,
    drawn_ink,
    laid_text,
    language_text_size,
    reserve_translation_space,
)
from polyglotic_desktop.ui_next.render.reading_lines import Ruby
from polyglotic_desktop.ui_next.views import link_geometry
from polyglotic_desktop.ui_next.views.captions import (
    CAPTION_TEXT_SIZES,
    CAPTION_WINDOW_LINES,
    Line,
)
from polyglotic_desktop.ui_next.views.contrast import readable_through
from polyglotic_desktop.ui_next.views.flow import Above, Flow, Flowed, FlowOptions, Gaps

if TYPE_CHECKING:
    from PySide6.QtCore import QPointF, QRectF
    from PySide6.QtGui import QColor, QPainter, QPainterPath

    from polyglotic_desktop.core.lexicon.readings import Readings
    from polyglotic_desktop.core.listening.captions import Language

LINK_EDGE = caption_links.LINK_EDGE
PaintedLine = caption_compose.PaintedLine
_Kept = caption_compose.KeptLine
_FlowFont = caption_compose.FlowFont
_FlowFonts = caption_compose.FlowFonts

__all__ = [
    "CJK_FAMILIES",
    "LANGUAGE_SIZE_FAMILIES",
    "LATIN_FAMILIES",
    "LIGHT_LINK_CONTRAST",
    "LINK_CONTRAST",
    "LINK_GAP_PX",
    "LINK_MARK",
    "LINK_PX",
    "OWN_BAR_GAP_PX",
    "READING_GREY",
    "SAVED_MARK",
    "SAVED_PILL_FILL_ALPHA",
    "_RUNS",
    "CaptionStyle",
    "Ink",
    "LaidLine",
    "LaidRow",
    "Mark",
    "Marks",
    "caption_language",
    "char_under",
    "cursor_x",
    "draw_text_edge",
    "drawn_ink",
    "drawn_whole",
    "graphemes",
    "grey",
    "in_colours",
    "language_text_size",
    "link_ink",
    "moving_layout",
    "painted_char_under",
    "painted_row",
    "readable_through",
    "reserve_translation_space",
    "span_rects",
    "split_marks",
    "visible_row",
]


class CaptionLayout:
    """Lines laid out and painted. One per surface; not thread-safe."""

    SIZES_KEPT = 4
    """Widths x text sizes kept per line: a resize step, and the ones it may
    go back to."""

    def __init__(
        self,
        style: CaptionStyle | None = None,
        *,
        lines_kept: int = CAPTION_WINDOW_LINES,
        readings: Readings | None = None,
    ) -> None:
        caption_faces.load()
        self._generation = caption_faces.generation
        self.style = style or CaptionStyle()
        self._language_sizes = dict(self.style.language_sizes or ())
        self._chosen = dict(self.style.faces)
        self._font_families: dict[str | None, tuple[str, ...]] = {}
        self._brush_faces: dict[str, bool] = {}
        self.lines_kept = lines_kept
        self.laid_out = 0  # rows laid out since made: what tests count
        self._kept: OrderedDict[int, _Kept] = OrderedDict()
        self._fonts: dict[tuple[tuple[str, ...], int, bool, QFont.Weight], QFont] = {}
        self._flows: OrderedDict[tuple[float, bool, float], Flow] = OrderedDict()
        self.readings = readings
        self._rubies: OrderedDict[tuple[str, str | None, int], Ruby | None] = (
            OrderedDict()
        )

    def _ruby(self, row: CaptionRow, font: QFont) -> Ruby | None:
        """`row`'s reading line in `font`, if its language's is on."""
        wanted = self.style.reading_lines
        if not wanted:
            return None
        language = row.language if row.language is not None else _script(row.text)
        if language is None or language.split("-")[0] not in wanted:
            return None
        key = (row.text, language, font.pixelSize())
        if key in self._rubies:
            self._rubies.move_to_end(key)
            return self._rubies[key]
        source = self.readings
        read = source(row.text, language) if source is not None else None
        if read is None:
            # Do not retain the composer's measurement while its asynchronous
            # reading source is still loading; the next layout must ask again.
            self._flows.clear()
            return None
        chinese = rules(language).reading is ReadingLine.PINYIN  # not Jyutping
        if chinese and self.style.reading_system is ReadingSystem.ZHUYIN:
            read = [replace(r, text=zhuyin(r.text)) for r in read]
        if (
            rules(language).reading is ReadingLine.FURIGANA
            and self.style.japanese_reading is JapaneseReading.ROMAJI
        ):
            read = [replace(r, text=romaji(r.text)) for r in read]
        found = reading_lines.ruby(
            row.text,
            read,
            font,
            self.style.reading_share,
            self.style.reading_weight,
            band=not reading_lines.marked(language),
        )
        self._rubies[key] = found
        if len(self._rubies) > RUBIES_KEPT:
            self._rubies.popitem(last=False)
        return found

    def _above(
        self,
        side: RowKind,
        language: Language | None,
        text: str,
        text_size: float,
        italic: bool,
        fit: float = 1.0,
    ) -> Above | None:
        """The room a side's reading line needs, for the one layout."""
        row = CaptionRow(text, side, language, 0, True)
        found = self._ruby(row, self._font(row, text_size, italic, fit=fit))
        return (
            Above(found.before, found.after, found.band, found.below_band)
            if found
            else None
        )

    def _fresh(self) -> None:
        """Discard cached layouts and fonts after a new face loads."""
        self._generation = caption_faces.generation
        self._kept.clear()
        self._fonts.clear()
        self._flows.clear()
        self._rubies.clear()

    @property
    def held(self) -> int:
        """Lines whose layouts are kept now (at most `lines_kept`)."""
        return len(self._kept)

    def laid(
        self,
        line: Line,
        width: int,
        text_size: float,
        *,
        fit: float = 1.0,
    ) -> LaidLine:
        """`line` laid out `width` pixels wide at `text_size` (cached)."""
        kept = self._keeping(line)
        size = (width, text_size, fit)
        found = kept.sized.get(size)
        if found is not None:
            kept.sized.move_to_end(size)
            return found
        found = self._lay_out(line, width, text_size, fit)
        if found.poured:
            found = replace(found, link_paint=_LaidLinks())
        kept.sized[size] = found
        if len(kept.sized) > self.SIZES_KEPT:
            kept.sized.popitem(last=False)
        return found

    def _keeping(self, line: Line) -> _Kept:
        if self._generation != caption_faces.generation:
            self._brush_faces.clear()
            self._fresh()
        kept = self._kept.get(line.key)
        if kept is None or not kept.holds(line):
            kept = self._kept[line.key] = _Kept(line, kept)
            if len(self._kept) > self.lines_kept:
                self._kept.popitem(last=False)
        self._kept.move_to_end(line.key)
        return kept

    def _composed(
        self,
        kept: _Kept,
        line: Line,
        width: int,
        text_size: float,
        fit: float = 1.0,
    ) -> Flowed:
        """`line`'s caption composed by the one layout, from its own top."""
        size = (width, text_size, fit)
        found = kept.composed.get(size)
        if found is not None:
            kept.composed.move_to_end(size)
            return found
        style = self.style
        model = line.model or _row_model(line)
        options = style.flow or FlowOptions()
        right = line.by_you and style.own_right
        gap_size = text_size
        if style.language_sizes is not None:
            heard = model.language or next(
                (
                    r.language
                    for r in line.rows
                    if r.kind is RowKind.ORIGINAL and r.language
                ),
                None,
            )
            gap_size = (
                language_text_size(self._language_sizes, str(heard)) if heard else 1.0
            )
        previous = kept.previous.get(size)
        found = kept.composed[size] = self._flow(
            gap_size, _italic(line, style), fit
        ).compose(
            [model],
            float(max(10, width)),
            options,
            right,
            trail=False,
            frozen=previous.frozen if previous else (() if line.live else None),
            prior_units=previous.units if previous else None,
        )
        if len(kept.composed) > self.SIZES_KEPT:
            kept.composed.popitem(last=False)
        return found

    def paint(
        self,
        painter: QPainter,
        line: Line,
        laid: LaidLine,
        at: QPointF,
        ink: Ink,
        marks: Marks | None = None,
        *,
        pair_opacity: dict[int, float] | None = None,
        link_fades: dict[tuple[int, int], float] | None = None,
    ) -> None:
        """Draw `laid` (the layout of `line`) with its top left at `at`."""
        caption_links.paint_line(
            self.style,
            painter,
            line,
            laid,
            at,
            ink,
            marks,
            pair_opacity=pair_opacity,
            link_fades=link_fades,
            coloured_words_fn=_coloured_words,
            reading_colours_fn=_reading_colours,
            underlines_fn=_underlines,
            flow_arrows_fn=_flow_arrows,
        )

    def _lay_out(
        self,
        line: Line,
        width: int,
        text_size: float,
        fit: float = 1.0,
    ) -> LaidLine:
        style = self.style
        y = 0.0
        label = None
        right = line.by_you and style.own_right
        if line.label:
            font = self._label_font(text_size * fit)
            label, height = laid_text(
                line.label, font, width, right, text_layout_cls=QTextLayout
            )
            y = height + style.label_gap * text_size * fit
        composed = self._composed(self._keeping(line), line, width, text_size, fit)
        flowed, y, breaks = self._flowed(line, composed, width, text_size, y, fit)
        return LaidLine(flowed, y, label, float(width), True, breaks)

    def _flow(self, text_size: float, italic: bool, fit: float = 1.0) -> Flow:
        """The composer for a text size: keeps each clause's measured widths."""
        key = (text_size, italic, fit)
        found = self._flows.get(key)
        if found is None:
            style = self.style
            row_gap = style.row_gap + (ARROW_ROW_GAP if style.arrows else 0.0)
            pair_gap = style.clause_gap + (ARROW_CLAUSE_GAP if style.arrows else 0.0)
            gap_scale = text_size * fit
            found = self._flows[key] = Flow(
                _FlowFonts(
                    self,
                    text_size,
                    italic,
                    fit,
                    font_metrics_cls=QFontMetricsF,
                    text_layout_cls=QTextLayout,
                ),
                Gaps(row_gap * gap_scale, pair_gap * gap_scale),
                lambda side, language, text: self._above(
                    side, language, text, text_size, italic, fit
                ),
                graphemes,
            )
            if len(self._flows) > self.SIZES_KEPT:
                self._flows.popitem(last=False)
        self._flows.move_to_end(key)
        return found

    def _flowed(
        self,
        line: Line,
        flowed: Flowed,
        width: int,
        text_size: float,
        top: float,
        fit: float = 1.0,
    ) -> tuple[tuple[LaidRow, ...], float, tuple[float, ...]]:
        return caption_compose.flowed_rows(
            self,
            line,
            flowed,
            width,
            text_size,
            top,
            fit,
            single_line_rows_fn=_single_line_rows,
        )

    def _link_room(self, font: QFont) -> float:
        """How far a word link's underline reaches below a row's descent."""
        return link_geometry.link_room(
            font.pixelSize(), self.style.link_gap, self.style.link_px
        )

    def _label_font(self, text_size: float) -> QFont:
        px = max(8, round(self.style.label_px * min(text_size, 1.6)))
        families = tuple(style.UI_FAMILIES)
        key = (families, -px, False, QFont.Weight.DemiBold)
        font = self._fonts.get(key)
        if font is None:
            font = self._fonts[key] = QFont()
            font.setFamilies(list(families))
            font.setPixelSize(px)
            font.setWeight(QFont.Weight.DemiBold)
        return font

    def _font(
        self,
        row: CaptionRow,
        text_size: float,
        italic: bool,
        own_size: bool = True,
        fit: float = 1.0,
    ) -> QFont:
        """`row`'s font at `text_size` with script scale and face preferences."""
        language = caption_language(row)
        if own_size and self.style.language_sizes is not None:
            code = row.language or language
            saved = language_text_size(self._language_sizes, code) if code else 1.0
            sized = saved * fit
        elif (
            own_size
            and row.kind is RowKind.TRANSLATION
            and self.style.translation_size is not None
        ):
            low, high = CAPTION_TEXT_SIZES
            sized = min(high, max(low, self.style.translation_size * fit))
        else:
            sized = text_size * fit
        families = self._families(language)
        italic = italic and not fonts.upright(language, families[0])
        script_scale = self._script_scale(language, families[0])
        px = max(8, round(self.style.text_px * sized * script_scale))
        return self._made(families, px, italic)

    def _families(self, language: str | None) -> tuple[str, ...]:
        """The families `language`'s captions are drawn in."""
        if language in self._font_families:
            return self._font_families[language]
        chosen = self._chosen.get(language or "", self.style.family or "")
        families = fonts.caption_families(language, chosen or None)
        faces = fonts.WEIGHT_FACES.get(self.style.weight.value, ())
        if faces and LATIN_FAMILIES and LATIN_FAMILIES[0] in families:
            at = families.index(LATIN_FAMILIES[0])
            families = (*families[:at], *faces, *families[at:])
        self._font_families[language] = families
        return families

    def _script_scale(self, language: str | None, family: str) -> float:
        if not fonts.brushed(family):
            return fonts.size(language)
        if family not in self._brush_faces:
            self._brush_faces[family] = QFontDatabase.hasFamily(family)
        return fonts.size(language, family if self._brush_faces[family] else None)

    def _latin(self, row: CaptionRow, font: QFont) -> QFont | None:
        """The font the Latin runs of a brushed-face `row` are drawn in."""
        families = font.families()
        if not families or not fonts.brushed(families[0]):
            return None
        scale = self._script_scale(caption_language(row), families[0])
        px = max(8, round(font.pixelSize() / scale))
        return self._made(self._families(LATIN_LANGUAGE), px, font.italic())

    def _made(self, families: tuple[str, ...], px: int, italic: bool) -> QFont:
        weight = self.style.weight
        key = (families, px, italic, weight)
        font = self._fonts.get(key)
        if font is None:
            font = self._fonts[key] = QFont()
            font.setFamilies(list(families))
            font.setPixelSize(px)
            font.setWeight(weight)
            font.setItalic(italic)
            face = fonts.FACES.get(families[0])
            if face is not None and face.text_style and self.style.weight > 500:
                font.setStyleName(face.text_style)  # never the readings' cut
        return font


def _underlines(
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
) -> None:
    caption_links.paint_underlines(
        painter,
        row,
        at,
        links,
        alpha,
        style,
        cache,
        ink,
        clause,
        fades,
        bar_strokes_fn=_bar_strokes,
    )


def _bar_strokes(
    bars: list[tuple[QColor, QRectF, int]],
    alpha: float,
    ink: Ink,
    clause: int,
    fades: dict[tuple[int, int], float] | None,
) -> list[tuple[QColor, QRectF, float]]:
    return caption_links.bar_strokes(bars, alpha, ink, clause, fades)


def _flow_arrows(
    painter: QPainter,
    at: QPointF,
    rows: list[tuple[LaidRow, QPointF, list[Linked]]],
    alpha: float,
    style: CaptionStyle,
    cache: _LaidLinks | None,
    fades: dict[tuple[int, int], float] | None,
) -> None:
    caption_links.paint_flow_arrows(
        painter,
        at,
        rows,
        alpha,
        style,
        cache,
        fades,
        arrow_curves_fn=_arrow_curves,
    )


def _arrow_curves(
    rows: list[tuple[LaidRow, QPointF, list[Linked]]],
    style: CaptionStyle,
    fades: dict[tuple[int, int], float] | None = None,
) -> list[tuple[QColor, float, QPainterPath]]:
    return caption_links.arrow_curves(rows, style, fades)


def _coloured_words(
    links: list[Linked],
    ink: Ink,
    row: QColor,
    cache: _LaidLinks | None = None,
    index: tuple[int, int] = (0, 0),
    clause: int = 0,
    fades: dict[tuple[int, int], float] | None = None,
) -> list[Coloured]:
    return caption_links.coloured_words(links, ink, row, cache, index, clause, fades)


def _reading_colours(
    readings: Sequence[reading_lines.Placed],
    links: list[Linked],
    ink: Ink,
    row: QColor,
    cache: _LaidLinks | None = None,
    index: tuple[int, int] = (0, 0),
) -> list[QColor | None]:
    return caption_links.reading_colours(readings, links, ink, row, cache, index)
