"""Shared caption layout constants, style, ink, and laid-out line dataclasses."""

from __future__ import annotations

import math
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from functools import lru_cache
from typing import TYPE_CHECKING

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontMetricsF,
    QTextCharFormat,
    QTextFormat,
    QTextLayout,
    QTextLine,
    QTextOption,
)

from polyglotic_desktop.core.listening.display import (
    JapaneseReading,
    LinkGap,
    LinkLine,
    ReadingColour,
    ReadingSystem,
)
from polyglotic_desktop.core.shared.language_rules import ReadingLine, rules
from polyglotic_desktop.ui_next.kit import fonts
from polyglotic_desktop.ui_next.render.large_glyphs import draw_glyph_runs
from polyglotic_desktop.ui_next.render.reading_lines import SHARE as READING_SHARE
from polyglotic_desktop.ui_next.render.reading_lines import Placed
from polyglotic_desktop.ui_next.views import row_geometry
from polyglotic_desktop.ui_next.views.caption_window import (
    LIGHT_PANEL,
    LIGHT_SAVED,
    TextEdge,
)
from polyglotic_desktop.ui_next.views.captions import Line
from polyglotic_desktop.ui_next.views.contrast import (
    AA_TEXT,
    contrast_alpha,
    minimum_panel_opacity,
    readable_through,
)
from polyglotic_desktop.ui_next.views.flow import Cut, FlowOptions
from polyglotic_desktop.ui_next.views.tone import (
    EDGE_PASSES,
    OUTLINE_SOLID,
    edge_colour,
    floored,
    strength,
)

if TYPE_CHECKING:
    from PySide6.QtGui import QGlyphRun, QPainter, QPainterPath

    from polyglotic_desktop.core.listening.captions import Language
    from polyglotic_desktop.core.listening.display import CaptionRow


def cursor_x(
    line: QTextLine, index: int, edge: QTextLine.Edge = QTextLine.Edge.Leading
) -> float:
    """Where character `index` starts (or ends) on a laid-out line."""
    found: object = line.cursorToX(index, edge)  # (x, index) in PySide6
    return float(found[0] if isinstance(found, tuple) else found)  # type: ignore[arg-type]


_RTL_RE = re.compile(
    r"[\u0590-\u08ff\u200f\u202a-\u202e\u2066-\u2069\ufb1d-\ufdff\ufe70-\ufeff]"
)


class _ComposedLineLayout(QTextLayout):
    """One painted line. The first also locates the rest of its source row."""

    source_units: int  # visible UTF-16 units, excluding a display-only ellipsis
    following: tuple[tuple[int, float, QTextLayout], ...] = ()


DASH_HEIGHT_PX, DASH_PX, DASH_STEP_PX, DASH_DROP_PX = 1.7, 5.0, 7.5, 2.0
"""A dashed mark's dashes (a word in the deck): their length and spacing,
as high as a dot; a different shape from the dots, not only a different
colour."""


def _units(text: str, start: int, end: int) -> int:
    """How many of Qt's characters (UTF-16 units) `text[start:end]` is: a
    character outside the basic plane - an emoji, a rare Han character -
    is two."""
    piece = text[start:end]
    if piece.isascii():
        return len(piece)
    return len(piece.encode("utf-16-le", errors="surrogatepass")) // 2


def _codepoints(text: str, units: int) -> int:
    """Qt UTF-16 offset as a Python character offset."""
    if text.isascii():
        return min(len(text), units)
    return len(
        text.encode("utf-16-le")[: 2 * units].decode("utf-16-le", errors="ignore")
    )


def _glyph_x_ranges(
    text_line: QTextLine, start: int, end: int
) -> list[tuple[float, float]]:
    """Visual `(left, right)` glyph advances for `[start, end)` when cursorToX collapses."""
    found: list[tuple[float, float]] = []
    for run in text_line.glyphRuns(start, end - start):
        raw = run.rawFont()
        indexes = run.glyphIndexes()
        positions = run.positions()
        advances = raw.advancesForGlyphIndexes(indexes)
        for pt, adv in zip(positions, advances, strict=False):
            x1, x2 = pt.x(), pt.x() + adv.x()
            lo, hi = (x1, x2) if x1 <= x2 else (x2, x1)
            if hi > lo:
                found.append((lo, hi))
    return found


def _span_x_ranges(
    layout: QTextLayout, text_line: QTextLine, start: int, end: int
) -> list[tuple[float, float]]:
    """Positive-width visual `(left, right)` spans for UTF-16 `[start, end)`."""
    if start >= end:
        return []
    text = layout.text()
    if text.isascii() or _RTL_RE.search(text) is None:
        x1, x2 = cursor_x(text_line, start), cursor_x(text_line, end)
        lo, hi = (x1, x2) if x1 <= x2 else (x2, x1)
        return [(lo, hi)] if hi > lo else []
    spans: list[tuple[float, float]] = []
    pos = start
    while pos < end:
        nxt = layout.nextCursorPosition(pos)
        if nxt <= pos:
            break
        x1 = cursor_x(text_line, pos, QTextLine.Edge.Leading)
        x2 = cursor_x(text_line, pos, QTextLine.Edge.Trailing)
        lo, hi = (x1, x2) if x1 <= x2 else (x2, x1)
        if hi > lo:
            spans.append((lo, hi))
        else:
            spans.extend(_glyph_x_ranges(text_line, pos, min(nxt, end)))
        pos = nxt
    if not spans:
        return []
    spans.sort()
    merged = [spans[0]]
    for lo, hi in spans[1:]:
        prev_lo, prev_hi = merged[-1]
        if lo <= prev_hi + 0.5:
            merged[-1] = (prev_lo, max(prev_hi, hi))
        else:
            merged.append((lo, hi))
    return merged


def _local_span_rects(layout: QTextLayout, start: int, end: int) -> list[QRectF]:
    if isinstance(layout, _ComposedLineLayout):
        end = min(end, layout.source_units)
    rects: list[QRectF] = []
    for i in range(layout.lineCount()):
        text_line = layout.lineAt(i)
        a = max(start, text_line.textStart())
        b = min(end, text_line.textStart() + text_line.textLength())
        if a < b:
            y, h = text_line.y(), text_line.height()
            rects.extend(
                QRectF(left, y, right - left, h)
                for left, right in _span_x_ranges(layout, text_line, a, b)
            )
    return rects


def dash_place(font: QFont) -> tuple[float, float]:
    """Where a deck mark's dashes go below the line baseline."""
    scale = max(0.5, font.pixelSize() / 21.0)
    metrics = QFontMetricsF(font)
    drop = metrics.underlinePos() + metrics.lineWidth() + DASH_DROP_PX * scale
    return drop, DASH_HEIGHT_PX * scale


def dots_below(layout: QTextLayout) -> float:
    """How far the dots under a line of `layout` reach below the line's own
    box - a new word's dots hang under its descenders."""
    if layout.lineCount() == 0:
        return 0.0
    drop, size = dash_place(layout.font())
    return max(
        0.0,
        max(
            line.ascent() + drop + size - line.height()
            for line in (layout.lineAt(n) for n in range(layout.lineCount()))
        ),
    )


LANGUAGE_SIZE_FAMILIES = (
    ("zh", "zh-hans", "zh-hant", "yue", "wuu", "hak", "nan"),
    ("id", "ms"),
    ("ja",),
    ("ko",),
)
"""Scripts whose varieties share a caption size until one has its own."""

_LANGUAGE_SIZE_FAMILY = {
    language: family for family in LANGUAGE_SIZE_FAMILIES for language in family
}


def language_text_size(sizes: Mapping[Language, float], language: str) -> float:
    """The language's own size, then its family's most recently chosen size."""
    code = language.lower()
    ordered = sizes if isinstance(sizes, dict) else dict(sizes)
    own = next(
        (
            size
            for saved, size in reversed(ordered.items())
            if str(saved).lower() == code
        ),
        None,
    )
    if own is not None:
        return own
    family = _LANGUAGE_SIZE_FAMILY.get(code)
    if family is not None:
        for saved, size in reversed(ordered.items()):
            if str(saved).lower() in family:
                return size
    return 1.0


LATIN_FAMILIES = fonts.LATIN_FAMILIES
CJK_FAMILIES = fonts.CJK_FAMILIES
"""The OS's own faces - Windows' first, then another OS's (`fonts`) - for
what isn't a caption: a lookup card's words, Learning's. Captions are in
their language's faces (`fonts.caption_families`)."""


LATIN_LANGUAGE = "en"
"""Whose face a brushed line's Latin runs take (`CaptionLayout._latin`):
English's - the Latin word in a line of Chinese is almost always English,
and English is every window's first translation."""

RUBIES_KEPT = 600
"""Rows whose reading lines are kept measured, per engine."""
LINK_PX = {LinkLine.THIN: 1.4, LinkLine.MEDIUM: 2.2, LinkLine.THICK: 3.4}
LINK_GAP_PX = {LinkGap.CLOSE: 0.5, LinkGap.MEDIUM: 2.0, LinkGap.FAR: 4.0}
DEFAULT_LINK_LINE_PX = LINK_PX[LinkLine.MEDIUM]
DEFAULT_LINK_GAP_PX = LINK_GAP_PX[LinkGap.MEDIUM]
"""A word link's underline at 21 px text: its thickness, and its gap below
the font's descent - below the descenders of g, y and 的's peers, never
through them."""
LINK_MARK = QTextFormat.Property.UserProperty + 1
"""A format range that is a word link: the property is its link's number
in the clause, its colour the format's underline colour; the layout draws
its Colours underline (`_underlines`) or its Arrows curve (`_arrows`)."""
SAVED_MARK = QTextFormat.Property.UserProperty + 2
"""A format range that is a saved word: the layout paints a rounded
`SAVED_WORD_INK` pill behind it so the saved cue survives coloured word
links, and tints unlinked saved words on the glyph-run paint path."""
SAVED_PILL_FILL_ALPHA = 0.20
"""Saved-word pill fill opacity (0-1, range 0.12-0.24; matches the lookup
card's Saved chip wash while preserving contrast in both themes)."""
SAVED_PILL_BORDER_ALPHA = 0.80
"""Saved-word pill border opacity (0-1, range 0.50-0.90; matches the lookup
card's Saved chip outline so the cue reads at 0.5x scale)."""
SAVED_PILL_BORDER_PX = 1.4
"""Saved-word pill border width in px at 21 px text (range 1.0-2.0)."""
SAVED_PILL_PAD_X_PX = 1.0
"""Saved-word pill horizontal padding in px at 21 px text (range 0.5-3.0),
leaving breathing room beside adjacent CJK characters."""
SAVED_PILL_INSET_Y_PX = 0.5
"""Saved-word pill vertical inset in px at 21 px text (range 0.0-2.0), clear
of reading bands above and word-link underlines below."""
SAVED_PILL_RADIUS_PX = 6.0
"""Saved-word pill corner radius in px (design scale `rounded.small`: 6 px)."""
ARROW_ROW_GAP, ARROW_CLAUSE_GAP = 14.0, 8.0
"""With Arrows, more room - pixels at text size 1.0 - between a clause and
its translation, for the curves to cross, and between clauses."""
ARROW_PX = 1.7
"""A curve's width at 21 px text."""


@dataclass(frozen=True, slots=True)
class CaptionStyle:
    """Sizes, in pixels at text size 1.0: the text, the gap between a
    clause's original and its translation, and between clauses."""

    text_px: float = 21.0
    row_gap: float = 2.0
    clause_gap: float = 8.0
    weight: QFont.Weight = QFont.Weight.Medium
    reading_weight: QFont.Weight = QFont.Weight.DemiBold
    """Readings use one weight step above the text
    (`views.tone.reading_weight`)."""
    label_px: float = 13.0
    label_gap: float = 3.0
    family: str | None = None
    """The learner's font for every language's captions; None: each
    language's own. Qt
    falls back from it per character."""
    faces: tuple[tuple[str, str], ...] = ()
    """Each language's face as Look's rows chose it ("" its default):
    before `family` (`views.caption_window.face_chosen`)."""
    link_px: float = LINK_PX[LinkLine.MEDIUM]
    link_gap: float = LINK_GAP_PX[LinkGap.MEDIUM]
    """A word link's underline: how thick, and how far below the font's
    descent - pixels at 21 px text, scaled with it."""
    link_room: bool = False
    """Room under every row for a word link's underline (word links shown
    underlined): the underline is below the descenders, so without it the
    next row's tops would touch it."""
    arrows: bool = False
    """Word links joined by curves too (Arrows): room between a clause
    and its translation for them to cross, and between clauses."""
    caption_gap: float = 10.0
    """Between one caption and the next."""
    italic_provisional: bool = True
    italic_live: bool = False
    """Italicise live captions while the speaker is talking."""
    translation_size: float | None = None
    """A translation row's independent text size (`CAPTION_TEXT_SIZES`: 60
    to 400 %).
    None: follow the caption's `text_size` (a
    transcript, or callers without separate sizes)."""
    language_sizes: tuple[tuple[Language, float], ...] | None = None
    """Each language's shared original and translation scale in caption windows."""
    own_right: bool = False
    own_bar: bool = False
    """The user's own speech (a line `by_you`) can sit on the right in a
    mixed Caption window, with a bar in the "You" label's colour.
    """
    flow: FlowOptions | None = None
    """None uses the composer's default clause grouping."""
    reading_lines: frozenset[str] = frozenset()
    """The languages whose rows carry their reading line (decision
    0155, "zh" for
    pinyin above Chinese) - what was said
    and translations alike; a language's variants go by its first part
    ("zh-hant"). Needs the layout's `readings`."""
    reading_share: float = READING_SHARE
    reading_system: ReadingSystem = ReadingSystem.PINYIN
    """Chinese's readings in pinyin or zhuyin: converted as they're
    read, so a change lays the rows out again."""
    japanese_reading: JapaneseReading = JapaneseReading.KANA
    reading_past: bool = False
    """Readings only over the words past what the learner knows: the
    source's to say which (`reading_lines.source_of`); here, so a change
    lays the rows out again."""
    """A reading's text size as a share of its row's (the size chosen,
    `reading_lines.SHARES`)."""
    respelling_past: bool = True
    """English's respelling only over the words past what the learner
    knows - its own choice."""

    @property
    def follows_known(self) -> bool:
        """Whether a word known now, or new again, changes its reading
        lines: some of them only over the words past what's known."""
        return any(
            self.respelling_past
            if rules(language).reading is ReadingLine.RESPELLING
            else self.reading_past
            for language in self.reading_lines
        )

    @property
    def paired_lines(self) -> bool:
        return self.flow is not None and self.flow.cut is Cut.PAIRED


@dataclass(frozen=True)
class Ink:
    """Colours, applied at paint time: white is what was said, yellow is
    always a translation; a live line, and Quick
    preview's provisional one, drawn fainter."""

    original: QColor = field(default_factory=lambda: QColor("#ffffff"))
    translation: QColor = field(default_factory=lambda: QColor("#ffd76e"))
    label: QColor = field(default_factory=lambda: QColor("#aab2c0"))
    """A label without a colour of its own (the language spoken alone)."""
    live_alpha: float = 0.85
    provisional_alpha: float = 0.6
    unfinished: QColor | None = None
    """Text still being spoken - a live or provisional line, both rows - in
    this colour instead; None: the rows' own."""
    alpha: float = 1.0
    """Everything drawn this much fainter (Strip's previous caption)."""
    translation_alpha: float = 1.0
    """The translation rows, and the label, this much fainter again than
    `alpha` - or less faint, above 1: an older caption's yellow steps back
    less than what was said (`views.arrivals`)."""
    reading_colour: ReadingColour = ReadingColour.SAME
    """What colour a reading line is drawn in: its row's, its word
    link's, or `reading`."""
    reading: QColor | None = None
    """The colour picked for readings (`ReadingColour.CUSTOM`)."""
    said_in_link_colours: bool = False
    """Linked words in what was said drawn in their link's colour."""
    correction: QColor | None = None
    """A quiet correction's words (`CaptionRow.corrected`) drawn in this
    colour now - None: as the rest (decision 0228)."""
    translation_in_link_colours: bool = False
    """Linked words in the translation drawn in their link's colour."""
    readings_in_link_colours: bool = True
    """Readings in their word link's colour, as `reading_colour` says; off,
    as with no links shown."""
    panel: str | None = None
    """The panel's colour ("#rrggbb"): a link's colour as a word or a
    reading is drawn in it is made readable on it (`readable_on`) - they're
    picked for dark panels. None: as they are."""
    panel_opacity: float = 1.0
    """How solid the panel is: below 1, a link's colour is made readable
    on it seen over a light or a black video too."""
    contrast: int = 0
    """The contrast slider (`views.tone`): every line's
    ink soft or crisp (`drawn_ink`), and the ratios its colours are moved
    to reach with it. Zero preserves the original colours."""
    vibrance: int = 0
    """The vibrance slider: the colours this ink was given are the
    look's at it already (`caption_window.look_ink`); a line's own label
    colour (your own speech's) is moved to it here."""
    edge: TextEdge = TextEdge.NONE
    """What's drawn around the letters - and their readings - (Visibility,
    `views.tone.TextEdge`): nothing, a soft shadow or an outline.
    """

    def paint_time(
        self, painter: QPainter, text: str, font: QFont, box: QRectF
    ) -> None:
        layout, height = laid_text(text, font, math.ceil(box.width()))
        at = box.center() - QPointF(layout.lineAt(0).naturalTextWidth() / 2, height / 2)
        self.paint_label(painter, layout, at, self.label)

    def paint_label(
        self, painter: QPainter, layout: QTextLayout, at: QPointF, colour: QColor
    ) -> None:
        label = drawn_ink(
            colour, min(1.0, self.alpha * self.translation_alpha * 0.9), self
        )
        if self.panel is not None and self.panel_opacity < minimum_panel_opacity(
            self.panel, label.name(), label.name(), AA_TEXT
        ):
            label.setAlphaF(min(1.0, self.alpha))
            draw_text_edge(painter, layout, at, label, TextEdge.OUTLINE)
        painter.setPen(label)
        layout.draw(painter, at)

    def with_link_text_colours(
        self, *, colour_original: bool, colour_translation: bool
    ) -> Ink:
        return replace(
            self,
            said_in_link_colours=colour_original,
            translation_in_link_colours=colour_translation,
        )


@dataclass(frozen=True, slots=True)
class LaidRow:
    """A row laid out: its layout, its top within the line, and its index
    in the line's rows (what its marks are asked for by - a Strip shows
    some of a line's rows, not from the first)."""

    row: CaptionRow
    layout: QTextLayout
    top: float
    index: int
    full_px: int = 0
    """Its text's pixel size at the translation's full size - its own for
    what was said: Arrows' curves are drawn as thick as that."""
    trails: tuple[QPointF, ...] = ()
    """Where an ellipsis is drawn after its text - a join with the next
    clause, a line that runs on - each the start of its baseline, from the
    row's top left. In the row's font and colour."""
    above: tuple[Placed, ...] = ()
    """Its reading line (decision 0155): each reading where it is
    drawn, from the row's top left, in `above_font`."""
    above_font: QFont | None = None
    band: float = 0.0
    """The height of its reading line's band above each of its lines: a
    point over a reading is over its characters (`char_under`), a hovered
    word's highlight and an arrow's tip reach over it."""
    below: tuple[Placed, ...] = ()
    """A secondary, quieter reading below each word (Japanese romaji)."""
    below_font: QFont | None = None
    below_band: float = 0.0

    start: int = 0
    """First character in the full source row for a whole-line page fragment."""

    visual_line: int = 0
    """Position of this painted line within its source row."""
    continues: bool = False
    """The layout ends with display-only punctuation after the last source word."""

    opacity: float = 1.0
    """Entry fade after a new wrapped row has room to appear."""

    @property
    def visual_key(self) -> tuple[int, int]:
        return self.index, self.visual_line

    def source_index(self, cursor: int) -> int:
        """A Qt UTF-16 cursor in the visible text as a source character."""
        return self.start + _codepoints(self.row.text, cursor)

    def rectangles(self, start: int, end: int) -> list[QRectF]:
        """The visible part of a source word, in this row's coordinates."""
        first = max(0, start - self.start)
        last = max(0, end - self.start)
        if self.continues:
            last = min(last, len(self.row.text.rstrip()))
        return _local_span_rects(
            self.layout, _units(self.row.text, 0, first), _units(self.row.text, 0, last)
        )


Linked = tuple[int, int, QColor, int]
"""Characters `[start, end)` of a row a word link underlines, in its
colour, and the link's number in the clause."""


_LinkTone = tuple[str | None, float, float, float]


Coloured = tuple[int, int, QColor]
"""Characters `[start, end)` of a row drawn in a colour of their own."""


@dataclass(slots=True)
class _BarPaint:
    tone: tuple[float, str | None, float, float, float, object] | None = None
    strokes: list[tuple[QColor, QRectF, float]] = field(default_factory=list)


@dataclass(slots=True)
class _LaidLinks:
    """Decoration geometry and paint data owned by a stable layout."""

    dot_overhang: float | None = None

    bars: dict[
        tuple[int, int],
        tuple[list[Linked], list[tuple[QColor, QRectF, int]], _BarPaint],
    ] = field(default_factory=dict)
    saved_pills: dict[
        tuple[int, int],
        tuple[list[Coloured], list[tuple[QColor, QRectF, float, float]]],
    ] = field(default_factory=dict)
    words: dict[tuple[int, int], tuple[_LinkTone, list[Linked], list[Coloured]]] = (
        field(default_factory=dict)
    )
    readings: dict[
        tuple[int, int], tuple[_LinkTone, list[Linked], list[QColor | None]]
    ] = field(default_factory=dict)
    visible: list[tuple[tuple[int, int], list[Linked]]] = field(default_factory=list)
    arrows: list[tuple[QColor, float, QPainterPath]] = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class LaidLine:
    """A line laid out: its rows, its height, and the label above them
    (`label`, None for none; the rows' tops already leave room for it)."""

    rows: tuple[LaidRow, ...]
    height: float
    label: QTextLayout | None = None
    width: float = 0.0
    """The width it was laid out at: a tint behind it spans it."""
    poured: bool = False
    """Composed by the one layout: `rows` are in the order they start
    down the caption, and a row can begin part way along a line."""
    breaks: tuple[float, ...] = ()
    """Where each line of text across the caption ends, from its top. The
    last is `height`."""
    link_paint: _LaidLinks | None = field(default=None, compare=False, repr=False)

    def dots_below(self) -> float:
        """Furthest a dot extends below any text row, fixed once shaped."""
        cache = self.link_paint
        if cache is not None and cache.dot_overhang is not None:
            return cache.dot_overhang
        overhang = max((dots_below(row.layout) for row in self.rows), default=0.0)
        if cache is not None:
            cache.dot_overhang = overhang
        return overhang


def reserve_translation_space(laid: LaidLine, spaces: Mapping[int, float]) -> LaidLine:
    """Keep space below each clause in the layout of separate rows.

    The original and any translation keep their shaped text and row indices.
    A translation subtracts the height it already occupies from its slot.
    """
    if not laid.breaks:
        return laid
    block = row_geometry.BlockGeometry(
        tuple(
            row_geometry.MeasuredRow(
                row.row.clause, row.row.kind, row.top, row.layout.lineCount()
            )
            for row in laid.rows
        ),
        laid.breaks,
        laid.height,
    )
    reserved = row_geometry.reserve_translation_space(
        block, row_geometry.Reservation(tuple(spaces.items()))
    )
    if reserved is block:
        return laid
    rows = tuple(
        replace(row, top=measured.top) if measured.top != row.top else row
        for row, measured in zip(laid.rows, reserved.rows, strict=True)
    )
    return replace(laid, rows=rows, breaks=reserved.breaks, height=reserved.height)


Mark = tuple[int, int, QTextCharFormat]
"""Characters `[start, end)` of a row, drawn with a format (a highlight,
a word link) - at paint time, over the layout. A dotted or dashed underline
is drawn as dots or dashes below where an underline goes, so a word both
linked and in the deck shows both."""

Marks = Callable[[Line, int], Sequence[Mark]]
"""The marks for a line's row, by the row's index."""

SHADE_ALPHA_STEP = 0.01
"""Quantization step for cached panel-blended link shades."""


def _shade(colour: str, panel: str, opacity: float, alpha: float, ratio_: float) -> str:
    """`readable_through` quantized to `SHADE_ALPHA_STEP` and cached."""
    steps = math.floor(alpha / SHADE_ALPHA_STEP + 1e-6)
    return _shade_kept(
        colour, panel, opacity, round(steps * SHADE_ALPHA_STEP, 4), ratio_
    )


@lru_cache(maxsize=4096)
def _shade_kept(
    colour: str, panel: str, opacity: float, alpha: float, ratio_: float
) -> str:
    return readable_through(colour, panel, opacity, alpha, ratio_)


def _backdrop(ink: Ink) -> tuple[str, float]:
    assert ink.panel is not None
    return ink.panel, ink.panel_opacity


def drawn_ink(colour: QColor, today: float, ink: Ink) -> QColor:
    """Apply the contrast slider and enforce the panel's contrast floor."""
    alpha = strength(today, ink.contrast)
    if ink.panel == LIGHT_PANEL:
        colour = QColor(_shade(colour.name(), LIGHT_SAVED, 1.0, 1.0, AA_TEXT))
        alpha = max(alpha, contrast_alpha(colour.name(), LIGHT_SAVED, 0.0))
    found = QColor(colour)
    if ink.panel is not None and (ink.contrast < 0 or ink.vibrance):
        cap = today if not ink.vibrance else 1.0
        alpha = floored(alpha, cap, colour.name(), *_backdrop(ink))
    if alpha < 1.0:
        found.setAlphaF(found.alphaF() * alpha)
    return found


def _whole_pixels(painter: QPainter) -> tuple[float, float]:
    """Screen pixels per painter unit across and down."""
    to_device = painter.deviceTransform()
    return abs(to_device.m11()) or 1.0, abs(to_device.m22()) or 1.0


def _snapped(offset: float, pixels: float) -> float:
    """Snap non-zero `offset` to at least one whole screen pixel."""
    if offset == 0.0:
        return 0.0
    whole = max(1.0, round(abs(offset) * pixels))
    return math.copysign(whole, offset) / pixels


def _paint_glyph_edge(
    painter: QPainter,
    at: QPointF,
    glyphs: Sequence[QGlyphRun],
    colour: QColor,
    edge: TextEdge,
    scale: float,
    *,
    readings: Sequence[QGlyphRun] = (),
    faint_colour: Callable[[QColor], QColor] | None = None,
) -> None:
    """Paint glyph-run shadow/outline passes snapped to whole screen pixels."""
    halo = QColor(edge_colour(colour.name()))
    ink = colour.alphaF()
    if edge is TextEdge.OUTLINE:
        ink = min(1.0, ink / OUTLINE_SOLID)
    across, down = _whole_pixels(painter)
    if edge is TextEdge.OUTLINE and ink >= 1.0:
        offsets = tuple(
            (_snapped(dx * scale, across), _snapped(dy * scale, down))
            for dx, dy, _ in EDGE_PASSES[edge]
        )
        halo.setAlphaF(1.0)
        draw_glyph_runs(painter, at, glyphs, halo, offsets=offsets)
        if readings and faint_colour is not None:
            faint_halo = faint_colour(halo)
            for ox, oy in offsets:
                draw_glyph_runs(
                    painter, QPointF(at.x() + ox, at.y() + oy), readings, faint_halo
                )
        return
    for dx, dy, share in EDGE_PASSES[edge]:
        where = QPointF(
            at.x() + _snapped(dx * scale, across), at.y() + _snapped(dy * scale, down)
        )
        halo.setAlphaF(share * ink)
        draw_glyph_runs(painter, where, glyphs, halo)
        if readings and faint_colour is not None:
            draw_glyph_runs(painter, where, readings, faint_colour(halo))


def draw_text_edge(
    painter: QPainter,
    layout: QTextLayout,
    at: QPointF,
    colour: QColor,
    edge: TextEdge,
) -> None:
    """Draw `layout`'s glyphs as an edge/halo under the text."""
    if edge is TextEdge.NONE:
        return
    px = layout.font().pixelSize()
    if px <= 0:
        px = round(layout.font().pointSizeF() * 96 / 72)
    _paint_glyph_edge(
        painter, at, layout.glyphRuns(), colour, edge, max(1.0, px / 21.0)
    )


def laid_text(
    text: str,
    font: QFont,
    width: int,
    right: bool = False,
    *,
    text_layout_cls: type[QTextLayout] = QTextLayout,
) -> tuple[QTextLayout, float]:
    """Lay out a small fixed label with Qt's native wrapping primitive."""
    layout = text_layout_cls(text, font)
    option = QTextOption()
    option.setWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
    if right:
        option.setAlignment(Qt.AlignmentFlag.AlignRight)
    layout.setTextOption(option)
    layout.setCacheEnabled(True)
    layout.beginLayout()
    height = 0.0
    while (text_line := layout.createLine()).isValid():
        text_line.setLineWidth(max(10, width))
        text_line.setPosition(QPointF(0, height))
        height += text_line.height()
    layout.endLayout()
    return layout, height
