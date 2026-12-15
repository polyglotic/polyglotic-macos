"""The caption layout engine: caption lines laid out for a width and text
size, and painted - shared by the caption windows and the transcripts
(decision 0031).

Text already shown never moves down while the window size, text size and
scroll position stay fixed. A shorter revision or retraction leaves a gap
at that place. New content fills it or pushes earlier rows up (decision
230). Scrolling, returning to live and resizing establish fresh positions.
Caption windows apply this in views.row_positions before animating a layout.

What keeps it fast (polyglotic-hq project 108's audit of today's overlay):
- **Only what shows:** a surface asks for the lines it draws, as
  `views.scroll` walks them; nothing is laid out ahead.
- **Cached per caption x width x text size:** a line's layout is kept while
  its rows stay the same, for its last few widths and text sizes - so a
  resize lays out the lines in view once per width, and a new caption
  lays out only itself - for as many lines as the surface can show again
  (`lines_kept`), never every line it ever showed.
- **Painted directly:** each row's `QTextLayout` is drawn by the painter,
  never turned into painter paths (`strokePath` was 75-85 % of today's
  slow actions).
- **Marks at paint time:** highlights and word links are format ranges
  drawn over a layout (`paint`'s `marks`), so a Learning change repaints
  and lays nothing out.

Sizes and fonts come from `CaptionStyle`; colours from `Ink`, at paint
time. Holds caption text in its layouts: never log them.
"""

import math
from collections import OrderedDict
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from functools import lru_cache

from PySide6.QtCore import QPointF, QRectF, Qt, QTextBoundaryFinder
from PySide6.QtGui import (
    QBrush,
    QColor,
    QFont,
    QFontDatabase,
    QFontMetricsF,
    QGlyphRun,
    QPainter,
    QPainterPath,
    QPen,
    QTextCharFormat,
    QTextFormat,
    QTextLayout,
    QTextLine,
    QTextOption,
)

from polyglotic_desktop.core.lexicon.readings import Readings
from polyglotic_desktop.core.lexicon.romaji import romaji
from polyglotic_desktop.core.lexicon.zhuyin import zhuyin
from polyglotic_desktop.core.listening.caption_model import (
    ELLIPSIS,
    CaptionModel,
    ClauseModel,
    units,
)
from polyglotic_desktop.core.listening.captions import Clause, Language
from polyglotic_desktop.core.listening.display import (
    LIVE_TRAIL,
    CaptionRow,
    JapaneseReading,
    LinkGap,
    LinkLine,
    ReadingColour,
    ReadingSystem,
    RowKind,
)
from polyglotic_desktop.core.shared.language_rules import ReadingLine, rules
from polyglotic_desktop.ui_next import (
    caption_faces,
    fonts,
    languages,
    reading_lines,
    style,
)
from polyglotic_desktop.ui_next.caption.large_glyphs import (
    draw_glyph_runs,
    is_large_layout,
)
from polyglotic_desktop.ui_next.reading_lines import SHARE as READING_SHARE
from polyglotic_desktop.ui_next.reading_lines import Placed, Ruby
from polyglotic_desktop.ui_next.views.caption_window import (
    LIGHT_PANEL,
    LIGHT_SAVED,
    TextEdge,
)
from polyglotic_desktop.ui_next.views.captions import (
    CAPTION_TEXT_SIZES,
    CAPTION_WINDOW_LINES,
    Line,
)
from polyglotic_desktop.ui_next.views.contrast import (
    AA_TEXT,
    contrast_alpha,
    minimum_panel_opacity,
    readable_through,
)
from polyglotic_desktop.ui_next.views.flow import (
    CONTINUATION,
    Above,
    Cut,
    Flow,
    Flowed,
    FlowOptions,
    Gaps,
)
from polyglotic_desktop.ui_next.views.tone import (
    EDGE_PASSES,
    OUTLINE_SOLID,
    SAVED_WORD_INK,
    edge_colour,
    floor_alpha,
    floored,
    ratio,
    reading_grey,
    strength,
    vibrant,
)
from polyglotic_desktop.ui_next.word_classes import class_backing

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
"""A word link's underline at 21 px text: its thickness, and its gap below
the font's descent - below the descenders of g, y and 的's peers, never
through them (the user's rehearsal feedback F14, 249)."""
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
its translation, for the curves to cross, and between clauses (today's
overlay had 18 and 28 in all, before 151 retired Arrows; polyglotic-hq
249 brought them back, F7)."""
ARROW_PX = 1.7
"""A curve's width at 21 px text."""
QUIET_SCALE = 1.1
"""The quiet view's text, a size step (`TEXT_STEP`, 10 % of 100 %) bigger
than the same window's without it (polyglotic-hq 477; the user, 2026-11-18:
"the quick preview font should be longer giving the opportunity to look at
the printography")."""
QUIET_TRANSLATION = 1.1
"""And its translation a step bigger again than what was said, the larger
of the two, as in the user's picture of the look (477)."""
QUIET_ALPHA = 0.6
"""The quiet view's grey and gold: every line drawn as Quick preview's dim
line is (`Ink.provisional_alpha`'s default) - what was said grey, its
translation a warm gold (477)."""


@dataclass(frozen=True, slots=True)
class CaptionStyle:
    """Sizes, in pixels at text size 1.0: the text, the gap between a
    clause's original and its translation, and between clauses."""

    text_px: float = 21.0
    row_gap: float = 2.0
    clause_gap: float = 8.0
    weight: QFont.Weight = QFont.Weight.Medium
    reading_weight: QFont.Weight = QFont.Weight.DemiBold
    """A reading's: one step above the text's (`views.tone.reading_weight`;
    polyglotic-hq 481) - today's 600 over 500, a transcript's too."""
    label_px: float = 13.0
    label_gap: float = 3.0
    family: str | None = None
    """The learner's font for every language's captions (before 482's
    rows); None: each language's own. Qt falls back from it per character."""
    faces: tuple[tuple[str, str], ...] = ()
    """Each language's face as Look's rows chose it ("" its default):
    before `family` (`views.caption_window.face_chosen`)."""
    link_px: float = LINK_PX[LinkLine.MEDIUM]
    link_gap: float = LINK_GAP_PX[LinkGap.MEDIUM]
    """A word link's underline: how thick, and how far below the font's
    descent (F14) - pixels at 21 px text, scaled with it."""
    link_room: bool = False
    """Room under every row for a word link's underline (word links shown
    underlined): the underline is below the descenders, so without it the
    next row's tops would touch it."""
    arrows: bool = False
    """Word links joined by curves too (Arrows, F7): room between a clause
    and its translation for them to cross, and between clauses."""
    caption_gap: float = 10.0
    """Between one caption and the next (the surface's; the Lab's, 284)."""
    italic_provisional: bool = True
    italic_live: bool = False
    """Text still being spoken in italic: a provisional line (today's), a
    live caption (the Lab's Text still being spoken, 284)."""
    italic_all: bool = False
    """Every line in italic, finished or not: the quiet view's (477)."""
    translation_size: float | None = None
    """A translation row's independent text size (`CAPTION_TEXT_SIZES`: 60 to
    400 %; polyglotic-hq 655). None: follow the caption's `text_size` (a
    transcript, or callers without separate sizes)."""
    language_sizes: tuple[tuple[Language, float], ...] | None = None
    """Each language's shared original and translation scale in caption windows."""
    translation_factor: float = 1.0
    """Multiplier applied on top of the translation's size by modes that
    emphasize the translation (Quiet view's `QUIET_TRANSLATION`, Follow
    path's `FOLLOW_TRANSLATION_SCALE`)."""
    own_right: bool = False
    own_bar: bool = False
    """The user's own speech (a line `by_you`) can sit on the right in a
    mixed Caption window, with a bar in the "You" label's colour (2583)."""
    flow: FlowOptions | None = None
    """The one layout (polyglotic-hq 340, decision 0132): a line that
    carries its caption's model is composed by `views.flow` with these
    options, in place of the clause rows. None: as before."""
    reading_lines: frozenset[str] = frozenset()
    """The languages whose rows carry their reading line (polyglotic-hq
    364, 369, decision 0155: "zh", pinyin above Chinese) - what was said
    and translations alike; a language's variants go by its first part
    ("zh-hant"). Needs the layout's `readings`."""
    reading_share: float = READING_SHARE
    reading_system: ReadingSystem = ReadingSystem.PINYIN
    """Chinese's readings in pinyin or zhuyin (395): converted as they're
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
    knows - its own choice (polyglotic-hq 511)."""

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
    always a translation (as today's overlay); a live line, and Quick
    preview's provisional one, drawn fainter."""

    original: QColor = field(default_factory=lambda: QColor("#ffffff"))
    translation: QColor = field(default_factory=lambda: QColor("#ffd76e"))
    label: QColor = field(default_factory=lambda: QColor("#aab2c0"))
    """A label without a colour of its own (the language spoken alone)."""
    live_alpha: float = 0.85
    provisional_alpha: float = 0.6
    unfinished: QColor | None = None
    """Text still being spoken - a live or provisional line, both rows - in
    this colour instead (the Lab's, 284); None: the rows' own."""
    alpha: float = 1.0
    """Everything drawn this much fainter (Strip's previous caption)."""
    translation_alpha: float = 1.0
    """The translation rows, and the label, this much fainter again than
    `alpha` - or less faint, above 1: an older caption's yellow steps back
    less than what was said (`views.arrivals`, F21)."""
    reading_colour: ReadingColour = ReadingColour.SAME
    """What colour a reading line is drawn in (395): its row's, its word
    link's, or `reading`."""
    reading: QColor | None = None
    """The colour picked for readings (`ReadingColour.CUSTOM`)."""
    said_in_link_colours: bool = False
    """Linked words in what was said drawn in their link's colour (395;
    on its own since 431)."""
    correction: QColor | None = None
    """A quiet correction's words (`CaptionRow.corrected`) drawn in this
    colour now - None: as the rest (polyglotic-hq 494, decision 0228)."""
    translation_in_link_colours: bool = False
    """Linked words in the translation drawn in their link's colour (395;
    on its own since 431: the user, 2026-11-17, "toggleable
    separately")."""
    readings_in_link_colours: bool = True
    """Readings in their word link's colour, as `reading_colour` says; off,
    as with no links shown (2866)."""
    panel: str | None = None
    """The panel's colour ("#rrggbb"): a link's colour as a word or a
    reading is drawn in it is made readable on it (`readable_on`) - they're
    picked for dark panels. None: as they are."""
    panel_opacity: float = 1.0
    """How solid the panel is: below 1, a link's colour is made readable
    on it seen over a light or a black video too (431)."""
    contrast: int = 0
    """The contrast slider (`views.tone`, polyglotic-hq 481): every line's
    ink soft or crisp (`drawn_ink`), and the ratios its colours are moved
    to reach with it; 0, today's."""
    vibrance: int = 0
    """The vibrance slider (481): the colours this ink was given are the
    look's at it already (`caption_window.look_ink`); a line's own label
    colour (your own speech's) is moved to it here."""
    edge: TextEdge = TextEdge.NONE
    """What's drawn around the letters - and their readings - (Visibility,
    `views.tone.TextEdge`; 481): nothing, a soft shadow or an outline."""

    def paint_time(
        self, painter: QPainter, text: str, font: QFont, box: QRectF
    ) -> None:
        layout, height = _laid_text(text, font, math.ceil(box.width()))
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
    ) -> "Ink":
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
    what was said: Arrows' curves are drawn as thick as that (305)."""
    trails: tuple[QPointF, ...] = ()
    """Where an ellipsis is drawn after its text - a join with the next
    clause, a line that runs on - each the start of its baseline, from the
    row's top left. In the row's font and colour."""
    above: tuple[Placed, ...] = ()
    """Its reading line (369, decision 0155): each reading where it is
    drawn, from the row's top left, in `above_font`."""
    above_font: QFont | None = None
    band: float = 0.0
    """The height of its reading line's band above each of its lines: a
    point over a reading is over its characters (`char_under`), a hovered
    word's highlight and an arrow's tip reach over it (369)."""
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
    tone: tuple[float, str | None, float, object] | None = None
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
    """Composed by the one layout (340): `rows` are in the order they start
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
    rows = []
    breaks: list[float] = []
    start, added = 0, 0.0
    original_end = 0.0
    for index, row in enumerate(laid.rows):
        stop = start + max(1, row.layout.lineCount())
        if stop > len(laid.breaks):
            return laid
        rows.append(replace(row, top=row.top + added) if added else row)
        breaks.extend(end + added for end in laid.breaks[start:stop])
        start = stop
        end = laid.breaks[stop - 1]
        clause = row.row.clause
        if row.row.kind is RowKind.ORIGINAL:
            original_end = end
        another = (
            index + 1 < len(laid.rows) and laid.rows[index + 1].row.clause == clause
        )
        if not another:
            extra = max(0.0, spaces.get(clause, 0.0) - (end - original_end))
            breaks[-1] += extra
            added += extra
    if not added:
        return laid
    return replace(
        laid, rows=tuple(rows), breaks=tuple(breaks), height=laid.height + added
    )


Mark = tuple[int, int, QTextCharFormat]
"""Characters `[start, end)` of a row, drawn with a format (a highlight,
a word link) - at paint time, over the layout. A dotted or dashed underline
is drawn as dots or dashes below where an underline goes, so a word both
linked and in the deck shows both."""

Marks = Callable[[Line, int], Sequence[Mark]]
"""The marks for a line's row, by the row's index."""


class _Kept:
    """A line's layouts while its rows stay the same, by (width, text size)."""

    __slots__ = (
        "composed",
        "label",
        "live",
        "provisional",
        "rows",
        "sized",
    )

    def __init__(self, line: Line) -> None:
        self.rows = line.rows
        self.provisional = line.provisional
        self.live = line.live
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
        """`lines_kept`: lines whose layouts are kept, least recently used
        dropped first - no more than the surface can show again: a caption
        window's lines, a few screens of a transcript (polyglotic-hq 239:
        each kept line holds its rows' `QTextLayout`s, about 15 KB of Qt's
        memory, and 2,500 kept per surface grew the app 0.5 MB a minute
        over an evening)."""
        caption_faces.load()  # the faces the app carries, before any row is laid out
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
        """Where a row's readings come from (369): what `style.reading_lines`
        needs; None: no reading lines."""
        self._rubies: OrderedDict[tuple[str, str | None, int], Ruby | None] = (
            OrderedDict()
        )

    def _ruby(self, row: CaptionRow, font: QFont) -> Ruby | None:
        """`row`'s reading line in `font`, if its language's is on: kept
        by text, a caption's rows are laid out again and again."""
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
            return None  # not yet: the dictionary is still being read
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
        """A face came since the rows were laid out (`caption_faces`): every
        row is laid out again, in it."""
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
        """`line` laid out `width` pixels wide at `text_size`: from the
        cache unless its rows changed or it wasn't laid out so before.
        `fit`: proportional shrink/recede factor (1.0 normally)."""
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
            kept = self._kept[line.key] = _Kept(line)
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
        found = kept.composed[size] = self._flow(
            gap_size, _italic(line, style), fit
        ).compose(
            [model],
            float(max(10, width)),
            options,
            right,
            trail=False,
            frozen=None,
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
        """Draws `laid` (the layout of `line`) with its top left at `at`."""
        today = _line_alpha(line, ink)
        alpha = (
            1.0 if ink.panel == LIGHT_PANEL else strength(today, ink.contrast)
        )  # dots, lines, arrows: as faint
        if line.by_you and self.style.own_bar:
            _own_bar(painter, line, laid, at, ink, right=self.style.own_right)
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
                pair = pair_opacity[row.row.clause] if pair_opacity else 1.0
                painter.setOpacity(base_opacity * pair * row.opacity)
            original = row.row.kind is RowKind.ORIGINAL
            base = ink.original if original else ink.translation
            unfinished = line.live or line.provisional
            colour = (
                ink.unfinished if unfinished and ink.unfinished is not None else base
            )
            row_today = today if original else min(1.0, today * ink.translation_alpha)
            color = drawn_ink(colour, row_today, ink)
            established = row.row.established if unfinished else None
            if established:
                # Settled characters in a live row keep their final ink (0228).
                done = ink.alpha
                done = done if original else min(1.0, done * ink.translation_alpha)
                final = drawn_ink(base, done, ink)
                if established >= len(row.row.text.removesuffix(LIVE_TRAIL)):
                    color, established = final, None
            selections, dotted, links = split_marks(_row_marks(line, row, marks))
            selections, saved = (
                _split_saved(selections) if selections else (selections, [])
            )
            if saved:
                _saved_pills(
                    painter, row, top_left, saved, alpha, laid.link_paint, ink.panel
                )
            if ink.edge is not TextEdge.NONE:
                _edge(painter, row, top_left, color, ink.edge)
            painter.setPen(color)
            coloured = (
                ink.said_in_link_colours
                if original
                else ink.translation_in_link_colours
            )
            words = (
                _coloured_words(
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
            saved_words = (
                [
                    (start, end, _saved_text_colour(colour, ink, color))
                    for start, end, colour in saved
                ]
                if saved
                else []
            )
            correcting = ink.correction is not None and original and row.row.corrected
            shown_words = (
                [
                    word
                    for word in words
                    if not any(
                        s == word[0]
                        and e == word[1]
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
                if saved_words:
                    spans = _overlay_spans(spans, saved_words)
                if shown_words:
                    spans = _overlay_spans(spans, shown_words)
                in_colours(painter, row.layout, top_left, color, spans)
                painter.setPen(color)
            else:  # beside other marks (search matches, corrections): Qt's ranges
                ranges: list[QTextLayout.FormatRange] = []
                if established:
                    ranges.append(_coloured_range(0, established, final))
                if saved_words:
                    ranges += [_format_range(word) for word in saved_words]
                ranges += [_format_range(word) for word in shown_words]
                ranges += selections
                if ink.correction is not None and original:  # over the rest
                    ranges += [
                        _coloured_range(start, end, ink.correction)
                        for start, end in row.row.corrected
                    ]
                drawn_whole(ranges)
                row.layout.draw(painter, top_left, ranges)
            if row.above and row.above_font is not None:
                reading_lines.draw(
                    painter,
                    row.above,
                    row.above_font,
                    top_left,
                    color,
                    _reading_colours(
                        row.above, links, ink, color, laid.link_paint, row.visual_key
                    ),
                    ink.panel == LIGHT_PANEL,
                )
            if row.below and row.below_font is not None:
                reading_lines.draw(
                    painter,
                    row.below,
                    row.below_font,
                    top_left,
                    drawn_ink(grey(ink), min(1.0, today * 0.72), ink),
                    [],
                    ink.panel == LIGHT_PANEL,
                )
            if row.trails:
                _trails(painter, row, top_left, color)
            if dotted:
                _dots(painter, row.layout, top_left, dotted, alpha)
            if links and not self.style.arrows:
                _underlines(
                    painter,
                    row,
                    top_left,
                    links,
                    alpha,
                    self.style,
                    laid.link_paint,
                    ink,
                    row.row.clause,
                    link_fades,
                )
            if self.style.arrows:
                flowed.append((row, QPointF(0, row.top), links))

        if fading:
            painter.setOpacity(base_opacity)
        if flowed:
            _flow_arrows(
                painter, at, flowed, alpha, self.style, laid.link_paint, link_fades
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
            label, height = _laid_text(line.label, font, width, right)
            y = height + style.label_gap * text_size * fit
        composed = self._composed(self._keeping(line), line, width, text_size, fit)
        flowed, y, breaks = self._flowed(line, composed, width, text_size, y, fit)
        return LaidLine(flowed, y, label, float(width), True, breaks)

    def _flow(self, text_size: float, italic: bool, fit: float = 1.0) -> Flow:
        """The composer for a text size: it keeps each clause's measured
        widths, so a resize step measures nothing."""
        key = (text_size, italic, fit)
        found = self._flows.get(key)
        if found is None:
            style = self.style
            row_gap = style.row_gap + (ARROW_ROW_GAP if style.arrows else 0.0)
            pair_gap = style.clause_gap + (ARROW_CLAUSE_GAP if style.arrows else 0.0)
            gap_scale = text_size * fit
            found = self._flows[key] = Flow(
                _FlowFonts(self, text_size, italic, fit),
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
        """`line`'s caption as the one layout composed it (`flowed`,
        `views.flow`), from `top` down. Shape each clause's text in
        context, then give each visual line its own single-line layout.
        Source offsets connect the painted lines to selection and lookup."""
        style = self.style
        model = line.model or _row_model(line)
        italic = _italic(line, style)
        right = line.by_you and style.own_right
        index = {(row.clause, row.kind): n for n, row in enumerate(line.rows)}
        fonts_ = [self._font(row, text_size, italic, fit=fit) for row in line.rows]
        rubies = [
            self._ruby(row, font) for row, font in zip(line.rows, fonts_, strict=True)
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
                        self._latin(row, fonts_[n]),
                        no_wrap=run.words.start == 0 and end == len(row.text),
                    )
                text_line = layout.createLine()
                if not text_line.isValid():
                    continue
                ruby = rubies[n]
                # a reading wider than the run's first character: its room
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
                # a line of the caption before's (run-on) that none of this
                # one's text fitted on: its closing ellipsis is drawn here
                alone.extend(
                    (flow_line.side, x, flow_line.top + flow_line.ascent)
                    for x in flow_line.joins
                )
        for side, x, baseline in alone:
            n = next((n for n in sorted(tops) if line.rows[n].kind is side), None)
            if n is not None:  # in that side's font and colour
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
                    self._latin(row, fonts_[n]),
                )
            y = _rest(layout, y, tops.setdefault(n, y), width, right, ruby)
            layout.endLayout()
            full = fonts_[n]
            if row.kind is RowKind.TRANSLATION and (
                style.translation_size is not None or style.translation_factor != 1.0
            ):
                full = self._font(row, text_size, italic, own_size=False, fit=fit)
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
            self.laid_out += 1
        rows = [
            single
            for row in rows
            for single in _single_line_rows(
                row,
                continuations,
                style.paired_lines,
                right=right,
                width=float(width),
            )
        ]
        rows.sort(key=lambda laid: (laid.top, laid.index))
        ends = [top + end for end in flowed.breaks]
        if y > placed or not ends:
            ends.append(y)
        return tuple(rows), y, tuple(ends)

    def _link_room(self, font: QFont) -> float:
        """How far a word link's underline reaches below a row's descent."""
        scale = max(0.5, font.pixelSize() / 21.0)
        return (self.style.link_gap + self.style.link_px) * scale

    def _label_font(self, text_size: float) -> QFont:
        px = max(8, round(self.style.label_px * min(text_size, 1.6)))
        families = tuple(style.UI_FAMILIES)  # the interface's words: an app, a language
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
        """`row`'s font at `text_size` - a translation's at its own independent
        `style.translation_size` when set (`own_size`), scaled by
        `style.translation_factor` and `fit`, kept within CAPTION_TEXT_SIZES -
        in its language's faces (`fonts.caption_families`; 482), at its
        script's measured visual-height scale (`fonts.size`), and upright
        whatever is asked if its script or face is never slanted."""
        language = caption_language(row)
        if own_size and self.style.language_sizes is not None:
            code = row.language or language
            saved = language_text_size(self._language_sizes, code) if code else 1.0
            sized = saved * fit
        elif own_size and row.kind is RowKind.TRANSLATION:
            base = (
                self.style.translation_size
                if self.style.translation_size is not None
                else text_size
            )
            sized = base * self.style.translation_factor * fit
            if (
                self.style.translation_size is not None
                or self.style.translation_factor != 1.0
            ):
                low, high = CAPTION_TEXT_SIZES
                sized = min(high, max(low, sized))
        else:
            sized = text_size * fit
        families = self._families(language)
        italic = italic and not fonts.upright(language, families[0])
        script_scale = self._script_scale(language, families[0])
        px = max(8, round(self.style.text_px * sized * script_scale))
        return self._made(families, px, italic)

    def _families(self, language: str | None) -> tuple[str, ...]:
        """The families `language`'s captions are drawn in: the learner's
        face for it, else its default, and the rest (`fonts.caption_families`)."""
        if language in self._font_families:
            return self._font_families[language]
        chosen = self._chosen.get(language or "", self.style.family or "")
        families = fonts.caption_families(language, chosen or None)
        # a weight's own faces before the OS's Latin ones they're cut from (481)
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
        """The font the Latin runs of `row`, in `font`, are drawn in, if its
        face is brushed (`fonts.brushed`; 551: "focus" came out in Ma Shan
        Zheng's cursive): the Latin captions' faces - English's, as Look
        sets them (`LATIN_LANGUAGE`) - at the size Latin text is drawn
        beside it, in its weight, upright as it is. None for any other
        face: its own Latin letters serve."""
        families = font.families()
        if not families or not fonts.brushed(families[0]):
            return None
        scale = self._script_scale(caption_language(row), families[0])
        px = max(8, round(font.pixelSize() / scale))
        return self._made(self._families(LATIN_LANGUAGE), px, font.italic())

    def _made(
        self,
        families: tuple[str, ...],
        px: int,
        italic: bool,
        weight: QFont.Weight | None = None,
    ) -> QFont:
        weight = weight or self.style.weight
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
                font.setStyleName(face.text_style)  # never the readings' cut (532)
        return font


_DASHED = QTextCharFormat.UnderlineStyle.DashUnderline
DASH_HEIGHT_PX, DASH_PX, DASH_STEP_PX, DASH_DROP_PX = 1.7, 5.0, 7.5, 2.0
"""A dashed mark's dashes (a word in the deck): their length and spacing,
as high as a dot; a different shape from the dots, not only a different
colour."""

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
    whole pixels, and a word split over two poured lines (309) has a region
    reaching the next word. So a coloured word right after another was
    drawn plain: on Windows after a split word, at some widths; on GitHub's
    Mac, whose font has fractional advances (22.42 px a character), after
    any coloured word (polyglotic-hq 420)."""
    for selection in selections:
        format_ = selection.format
        if format_.hasProperty(_FOREGROUND) and not format_.hasProperty(_BACKGROUND):
            seen_through = QTextCharFormat(format_)
            seen_through.setBackground(_SEEN_THROUGH)
            selection.format = seen_through


LIGHT_LINK_CONTRAST = 5.1
"""Target against the solid panel. Leaves 4.5:1 even on the saved fill
without pushing neighbouring link shades together (3042, 3212)."""
LINK_CONTRAST = 5.0
"""A word or a reading drawn in its link's colour reaches this against the
panel drawn solid, as faint as it's drawn: 4.5:1 (`AA_TEXT`) with room to
spare - and, seen through a panel that isn't solid, large text's 3:1 over
a light or a black video (`readable_through`, 431)."""


def link_ink(colour: QColor, ink: Ink, row: QColor, faint: float = 1.0) -> QColor:
    """A link's `colour` as a word or a reading is drawn in it: as faint as
    its `row`'s text (and `faint` again: a reading's), and readable so on
    the panel (`Ink.panel`), solid and seen through at its opacity
    (`Ink.panel_opacity`) - moved towards white on a dark panel, black on
    a light one, only as far as it needs (395, 431). With the contrast
    slider soft (481) it reads at less (`views.tone.ratio`), and as faint
    as its row only while its own colour still reaches the floor there:
    washed towards white, ten link colours ran together (red and pink 4.8
    apart on Classic)."""
    if ink.panel == LIGHT_PANEL:
        # Keep the separation of the same hues on older rows.
        return QColor(
            _shade(
                colour.name(), ink.panel, ink.panel_opacity, 1.0, LIGHT_LINK_CONTRAST
            )
        )
    alpha = row.alphaF()
    found = QColor(colour)
    if ink.panel is not None:
        if ink.contrast < 0:  # the floor reached by its ink, not by washing it out
            least = floor_alpha(colour.name(), ink.panel, ink.panel_opacity) / faint
            alpha = min(1.0, max(alpha, least))
        found = QColor(
            _shade(
                colour.name(),
                ink.panel,
                ink.panel_opacity,
                alpha * faint,
                ratio(LINK_CONTRAST, ink.contrast),
            )
        )
    found.setAlphaF(alpha)
    return found


SHADE_ALPHA_STEP = 0.01
"""A shade (`_shade`) is worked out for its ink's alpha (0-1) in steps of
this, rounded down, so it never asks less than the ink drawn needs. The
card stack draws its cards fainter as they glide and recede (552), so a
row's alpha was seldom the same twice: the kept shades missed for about
half a glide's linked words, 44 % of the canvas's paint time on a 5600X
(polyglotic-hq 590). A hundredth of ink moves no shade a step anyone sees."""


def _shade(colour: str, panel: str, opacity: float, alpha: float, ratio_: float) -> str:
    """`readable_through` at `alpha` rounded down to a `SHADE_ALPHA_STEP`,
    kept (`_shade_kept`): each linked word of each row is drawn in one at
    every paint - and the quiet view's grey and gold (`drawn_ink`)."""
    steps = math.floor(alpha / SHADE_ALPHA_STEP + 1e-6)
    return _shade_kept(
        colour, panel, opacity, round(steps * SHADE_ALPHA_STEP, 4), ratio_
    )


@lru_cache(maxsize=4096)
def _shade_kept(
    colour: str, panel: str, opacity: float, alpha: float, ratio_: float
) -> str:
    """`readable_through`, kept: a colour's shade at an alpha is the same each time."""
    return readable_through(colour, panel, opacity, alpha, ratio_)


def drawn_ink(colour: QColor, today: float, ink: Ink) -> QColor:
    """Draw this row or label at today's ink as the contrast slider moves
    it (Ink.contrast, views.tone.strength; 481). Raise it where that falls
    under the floor on the panel (views.tone.floored). Vibrance can reduce
    contrast (a vivid brown on Paper's cream), so it also uses the floor.
    """
    alpha = strength(today, ink.contrast)
    if ink.panel == LIGHT_PANEL:
        # Source labels and custom readings can start too pale even at
        # full ink. Check against the darkest of the light panel's fills.
        colour = QColor(_shade(colour.name(), LIGHT_SAVED, 1.0, 1.0, AA_TEXT))
        alpha = max(alpha, contrast_alpha(colour.name(), LIGHT_SAVED, 0.0))
    found = QColor(colour)
    if ink.panel is not None and (ink.contrast < 0 or ink.vibrance):
        # today's look already under the floor stays so - unless the
        # colour itself moved (vibrance): then its ink rises as it needs
        cap = today if not ink.vibrance else 1.0
        alpha = floored(alpha, cap, colour.name(), *_backdrop(ink))
    if alpha < 1.0:
        found.setAlphaF(found.alphaF() * alpha)
    return found


def _backdrop(ink: Ink) -> tuple[str, float]:
    assert ink.panel is not None
    return ink.panel, ink.panel_opacity


def draw_text_edge(
    painter: QPainter,
    layout: QTextLayout,
    at: QPointF,
    colour: QColor,
    edge: TextEdge,
) -> None:
    """Draw `layout`'s glyphs as an edge/halo under the text, matching `_edge`."""
    if edge is TextEdge.NONE:
        return
    halo = QColor(edge_colour(colour.name()))
    px = layout.font().pixelSize()
    if px <= 0:
        px = round(layout.font().pointSizeF() * 96 / 72)
    scale = max(1.0, px / 21.0)
    glyphs = layout.glyphRuns()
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
        return
    for dx, dy, share in EDGE_PASSES[edge]:
        where = QPointF(
            at.x() + _snapped(dx * scale, across), at.y() + _snapped(dy * scale, down)
        )
        halo.setAlphaF(share * ink)
        draw_glyph_runs(painter, where, glyphs, halo)


def _edge(
    painter: QPainter, row: LaidRow, at: QPointF, colour: QColor, edge: TextEdge
) -> None:
    """`row`'s text and its readings drawn again under it, in black around
    light text and white around dark (`views.tone.edge_colour`), as
    `edge` says - offset by its passes, grown with the text, as faint as
    the text is (481). By their glyphs, as a linked word's colour is
    (`in_colours`): an edge isn't text to read. Each copy is moved by
    whole pixels of the screen (`_whole_pixels`), so it lands on the
    pixels the text does; an outline is solid under faint text
    (`OUTLINE_SOLID`; 584)."""
    halo = QColor(edge_colour(colour.name()))
    scale = max(1.0, row.layout.font().pixelSize() / 21.0)
    glyphs = row.layout.glyphRuns()
    readings = (
        reading_lines.glyphs(row.above, row.above_font)
        if row.above and row.above_font is not None
        else []
    )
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
        if readings:
            faint_halo = reading_lines.faint(halo)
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
        if readings:
            draw_glyph_runs(painter, where, readings, reading_lines.faint(halo))


def _whole_pixels(painter: QPainter) -> tuple[float, float]:
    """How many of the screen's pixels one of the painter's is, across and
    down (the screen's scale)."""
    to_device = painter.deviceTransform()
    return abs(to_device.m11()) or 1.0, abs(to_device.m22()) or 1.0


def _snapped(offset: float, pixels: float) -> float:
    """`offset` (in the painter's pixels) as the nearest whole number of the
    screen's (`pixels` to one of the painter's), at least one either way
    if it isn't none: an edge's copy moved by a fraction of a pixel is
    drawn a fraction off the text's own pixels - spread over two, soft."""
    if offset == 0.0:
        return 0.0
    whole = max(1.0, round(abs(offset) * pixels))
    return math.copysign(whole, offset) / pixels


def _label_colour(line: Line, ink: Ink) -> QColor:
    """A line's label's colour: its own (your own speech's) at the
    vibrance chosen (481), or the ink's."""
    if not line.label_color:
        return QColor(ink.label)
    return QColor(vibrant(line.label_color, ink.vibrance))


def _coloured_words(
    links: list[Linked],
    ink: Ink,
    row: QColor,
    cache: _LaidLinks | None = None,
    index: tuple[int, int] = (0, 0),
    clause: int = 0,
    fades: dict[tuple[int, int], float] | None = None,
) -> list[Coloured]:
    """A row's linked words in their links' colours
    (`Ink.said_in_link_colours`, `Ink.translation_in_link_colours`), in
    the row's order."""
    if cache is not None and fades is None:
        tone = (ink.panel, ink.panel_opacity, ink.contrast, row.alphaF())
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
                ink.panel_opacity,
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
    colour (437). `QTextLayout.draw` with a format range a word draws
    each word's line again under a clip of its own, and unites the
    clips: with both sides' linked words coloured, a run-on live update
    went over a new caption's budget on CI (Windows, 2026-11-17)."""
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


def _reading_colours(
    readings: Sequence[reading_lines.Placed],
    links: list[Linked],
    ink: Ink,
    row: QColor,
    cache: _LaidLinks | None = None,
    index: tuple[int, int] = (0, 0),
) -> list[QColor | None]:
    """Each reading's own colour, as `Ink.reading_colour` says - None for
    its row's: its word link's where a link joins its character, or the
    colour picked (395) - whether or not the words are (431: the user,
    2026-11-17, "toggleable separately"); with Grey (532), a muted grey
    where no link joins it. With `Ink.readings_in_link_colours` off, as
    if no link joined any (2866)."""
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
    # In Link mode a row's readings share the text's palette and alpha.
    tone = (ink.panel, ink.panel_opacity, ink.contrast, row.alphaF())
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


READING_GREY = "#a3a6ab"
"""Readings' grey without a panel to work it from (`grey`)."""


def grey(ink: Ink) -> QColor:
    """Readings' muted grey on `ink`'s panel (`views.tone.reading_grey`;
    polyglotic-hq 532): between the panel and what was said, no colour of
    its own - before it's made readable where it's drawn."""
    if ink.panel is None:
        return QColor(READING_GREY)
    return QColor(reading_grey(ink.panel, ink.original.name()))


def cursor_x(line: QTextLine, index: int) -> float:
    """Where character `index` starts on a laid-out line."""
    found: object = line.cursorToX(index)  # (x, index) in PySide6
    return float(found[0] if isinstance(found, tuple) else found)  # type: ignore[arg-type]


def char_under(
    rows: Iterable[tuple[LaidRow, QPointF]], pos: QPointF
) -> tuple[LaidRow, QPointF, int] | None:
    """The character under `pos` among `rows` - each a laid-out row and its
    top left, where it's drawn: that row, its top left and the character's
    index in its text; None if `pos` is on no text. Caption windows and
    transcripts find the word under the mouse with it."""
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
    """Find the character in the first eligible painted caption under pos."""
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


class _ComposedLineLayout(QTextLayout):
    """One painted line. The first also locates the rest of its source row."""

    source_units: int  # visible UTF-16 units, excluding a display-only ellipsis
    following: tuple[tuple[int, float, QTextLayout], ...] = ()


def span_rects(layout: QTextLayout, start: int, end: int) -> list[QRectF]:
    """Rectangles for a UTF-16 span, relative to the supplied layout.

    The first composed line accepts spans of the whole source row, just
    as a multiline layout does. Use the actual shaped fragments so ruby,
    bidi text and a word split between lines keep their painted positions.
    """
    rects = _local_span_rects(layout, start, end)
    if isinstance(layout, _ComposedLineLayout):
        for offset, dy, fragment in layout.following:
            if offset >= end:
                break
            for rect in _local_span_rects(fragment, start - offset, end - offset):
                rects.append(rect.translated(0, dy))
    return rects


def _local_span_rects(layout: QTextLayout, start: int, end: int) -> list[QRectF]:
    if isinstance(layout, _ComposedLineLayout):
        end = min(end, layout.source_units)
    rects = []
    for i in range(layout.lineCount()):
        text_line = layout.lineAt(i)
        a = max(start, text_line.textStart())
        b = min(end, text_line.textStart() + text_line.textLength())
        if a < b:
            x1, x2 = cursor_x(text_line, a), cursor_x(text_line, b)
            rects.append(QRectF(x1, text_line.y(), x2 - x1, text_line.height()))
    return rects


def dash_place(font: QFont) -> tuple[float, float]:
    """Where a deck mark's dashes go below the line baseline."""
    scale = max(0.5, font.pixelSize() / 21.0)
    metrics = QFontMetricsF(font)
    drop = metrics.underlinePos() + metrics.lineWidth() + DASH_DROP_PX * scale
    return drop, DASH_HEIGHT_PX * scale


def dots_below(layout: QTextLayout) -> float:
    """How far the dots under a line of `layout` reach below the line's own
    box - a new word's dots hang under its descenders (polyglotic-hq 402)."""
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


def _dots(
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
    painter.save()
    painter.setPen(Qt.PenStyle.NoPen)
    for start, end, color, _dashed in spans:
        length = DASH_PX * scale
        step = DASH_STEP_PX * scale
        dot = QColor(color)
        dot.setAlphaF(dot.alphaF() * alpha)
        painter.setBrush(dot)
        for i in range(layout.lineCount()):
            text_line = layout.lineAt(i)
            a = max(start, text_line.textStart())
            b = min(end, text_line.textStart() + text_line.textLength())
            if a >= b:
                continue
            x = at.x() + cursor_x(text_line, a) + 1
            right = at.x() + cursor_x(text_line, b)
            y = at.y() + text_line.y() + text_line.ascent() + drop
            while x + length <= right:
                painter.drawRoundedRect(QRectF(x, y, length, size), size / 2, size / 2)
                x += step
    painter.restore()


LINK_EDGE = 0.25
"""Edge thickness as a fraction of underline height (0–1). A quarter
keeps a visible backing over video without overpowering the class colour."""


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
    """Word links' underlines under characters `[start, end)` of `layout`
    (drawn at `at`): below the font's descent - under the descenders, never
    through them - `style.link_gap` further, `style.link_px` thick, both
    scaled with the text (F14)."""
    kept = cache.bars.get(row.visual_key) if cache is not None else None
    if kept is None or kept[0] != links:
        kept = links, _link_bars(row.layout, links, style), _BarPaint()
        if cache is not None:
            cache.bars[row.visual_key] = kept
    _, bars, paint = kept
    fade_tone = tuple(sorted(fades.items())) if fades is not None else ()
    tone = (alpha, ink.panel, ink.panel_opacity, fade_tone)
    if paint.tone != tone:
        paint.tone = tone
        paint.strokes = _bar_strokes(bars, alpha, ink, clause, fades)
    painter.save()
    painter.setPen(Qt.PenStyle.NoPen)
    for brush, rect, radius in paint.strokes:
        painter.setBrush(brush)
        painter.drawRoundedRect(rect.translated(at), radius, radius)
    painter.restore()


def _bar_strokes(
    bars: list[tuple[QColor, QRectF, int]],
    alpha: float,
    ink: Ink,
    clause: int,
    fades: dict[tuple[int, int], float] | None,
) -> list[tuple[QColor, QRectF, float]]:
    strokes = []
    for color, rect, link in bars:
        share = fades.get((clause, link), 1.0) if fades else 1.0
        bar = QColor(color)
        bar_alpha = alpha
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
        bar.setAlphaF(bar.alphaF() * bar_alpha * share)
        strokes.append((bar, rect, rect.height() / 2))
    return strokes


def _link_bars(
    layout: QTextLayout, links: list[Linked], style: CaptionStyle
) -> list[tuple[QColor, QRectF, int]]:
    bars = []
    scale = max(0.5, layout.font().pixelSize() / 21.0)
    thick = style.link_px * scale
    for start, end, color, link in links:
        for i in range(layout.lineCount()):
            text_line = layout.lineAt(i)
            a = max(start, text_line.textStart())
            b = min(end, text_line.textStart() + text_line.textLength())
            if a >= b:
                continue
            x1 = cursor_x(text_line, a)
            x2 = cursor_x(text_line, b)
            bottom = text_line.y() + text_line.ascent() + text_line.descent()
            y = bottom + style.link_gap * scale
            bars.append((color, QRectF(x1, y, x2 - x1, thick), link))
    return bars


def _line_alpha(line: Line, ink: Ink) -> float:
    return ink.alpha * (
        ink.provisional_alpha
        if line.provisional
        else ink.live_alpha
        if line.live
        else 1.0
    )


def _row_marks(line: Line, row: LaidRow, marks: Marks | None) -> Sequence[Mark]:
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


def _flow_arrows(
    painter: QPainter,
    at: QPointF,
    rows: list[tuple[LaidRow, QPointF, list[Linked]]],
    alpha: float,
    style: CaptionStyle,
    cache: _LaidLinks | None,
    fades: dict[tuple[int, int], float] | None,
) -> None:
    """Arrows in the one layout (340): a curve from each linked word of
    what was said down to its counterpart, wherever both are - drawn when
    the counterpart's line is the next one under the word's (the two
    lines of a line pair), in any way of filling the window. A link whose
    ends are further apart keeps its colour alone: a curve across other
    lines would cut through their text."""
    # Flowed curve cache has no link identity, so derive curves afresh while a
    # fade is active; this keeps overlapping links' alpha independent.
    if fades is not None:
        curves = _arrow_curves(rows, style, fades)
    else:
        visible = [(row.visual_key, links) for row, _, links in rows]
        if cache is not None and cache.visible == visible:
            curves = cache.arrows
        else:
            curves = _arrow_curves(rows, style)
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


def _arrow_curves(
    rows: list[tuple[LaidRow, QPointF, list[Linked]]],
    style: CaptionStyle,
    fades: dict[tuple[int, int], float] | None = None,
) -> list[tuple[QColor, float, QPainterPath]]:
    curves = []
    bands = [
        (
            at.y() + row.layout.lineAt(i).y() - row.band,
            at.y()
            + row.layout.lineAt(i).y()
            + row.layout.lineAt(i).height()
            + row.below_band,
        )
        for row, at, _ in rows
        for i in range(row.layout.lineCount())
    ]
    said: dict[tuple[int, int], list[tuple[QRectF, QColor, float]]] = {}
    for row, at, links in rows:
        if row.row.kind is not RowKind.ORIGINAL:
            continue
        scale = max(0.5, row.layout.font().pixelSize() / 21.0)
        drop = row.below_band + (style.link_gap + style.link_px) * scale
        for start, end, color, link in links:
            for rect in _local_span_rects(row.layout, start, end):
                tint = QColor(color)
                if fades is not None:
                    tint.setAlphaF(
                        tint.alphaF() * fades.get((row.row.clause, link), 1.0)
                    )
                said.setdefault((row.row.clause, link), []).append(
                    (rect.translated(at), tint, drop)
                )
    for row, at, links in rows:
        if row.row.kind is RowKind.TRANSLATION:
            scale = max(0.5, (row.full_px or row.layout.font().pixelSize()) / 21.0)
            for start, end, _, link in links:
                for rect in _local_span_rects(row.layout, start, end):
                    under = rect.translated(at)
                    under.setTop(under.top() - row.band)  # above its reading line
                    for over, color, drop in said.get((row.row.clause, link), ()):
                        over_bottom = over.bottom()
                        if under.top() < over_bottom - 1.0:
                            continue  # translation is above the original
                        if any(
                            band_top >= over_bottom - 1.0
                            and band_bottom <= under.top() + 1.0
                            for band_top, band_bottom in bands
                        ):
                            continue  # another line sits between them
                        a = QPointF(over.center().x(), over_bottom + drop)
                        b = QPointF(under.center().x(), under.top() + 1.0 * scale)
                        bend = (b.y() - a.y()) * 0.6
                        curve = QPainterPath(a)
                        curve.cubicTo(
                            QPointF(a.x(), a.y() + bend),
                            QPointF(b.x(), b.y() - bend),
                            b,
                        )
                        curves.append((color, ARROW_PX * scale, curve))
    return curves


def row_text_width(
    engine: "CaptionLayout", text: str, side: RowKind, text_size: float
) -> float:
    """`text`'s width in px as `engine` draws a row of `side` at
    `text_size`: Chinese in the Chinese face, the rest in the other
    (`views.cards` sizes its cards with it)."""
    fonts = _FlowFonts(engine, text_size, False)
    wide, run = 0.0, ""
    for char in [*text, None]:
        if char is not None and (not run or _han(run[0]) == _han(char)):
            run += char
            continue
        if run:
            language = Language("zh") if _han(run[0]) else None
            wide += fonts.font(side, language, run).width(run)
        run = char or ""
    return wide


def _han(char: str) -> bool:
    return "\u3400" <= char <= "\u9fff"


class _FlowFont:
    """One font's measuring for the composer (`views.flow.Font`); it keeps
    the widths it measured - a caption's words come again and again."""

    WIDTHS_KEPT = 512
    """Measured text-unit widths kept per composer font (LRU).

    Keeps frequent words and characters warm across caption windows and
    transcripts without holding thousands of one-off tokens or stalling on
    a whole-cache clear."""

    def __init__(
        self, font: QFont, link_room: float, latin: QFont | None = None
    ) -> None:
        metrics = QFontMetricsF(font)
        self._metrics = metrics
        self._latin = None if latin is None else QFontMetricsF(latin)
        self._widths: OrderedDict[str, float] = OrderedDict()
        self.ascent = metrics.ascent()
        self.below = metrics.height() - metrics.ascent() + link_room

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


class _FlowFonts:
    """The composer's measuring (`views.flow.Fonts`), in the layout's
    fonts at one text size."""

    def __init__(
        self,
        engine: CaptionLayout,
        text_size: float,
        italic: bool,
        fit: float = 1.0,
    ) -> None:
        self._engine, self._text_size, self._italic = engine, text_size, italic
        self._fit = fit
        self._fonts: dict[int, _FlowFont] = {}

    def font(self, side: RowKind, language: Language | None, text: str) -> _FlowFont:
        engine = self._engine
        row = CaptionRow(text, side, language, 0, True)
        font = engine._font(row, self._text_size, self._italic, fit=self._fit)
        found = self._fonts.get(id(font))
        if found is None:
            room = engine._link_room(font) if engine.style.link_room else 0.0
            latin = engine._latin(row, font)
            found = self._fonts[id(font)] = _FlowFont(font, room, latin)
        return found


OWN_BAR_PX, OWN_BAR_GAP_PX = 3.0, 8.0
"""The bar at its side: how wide, and how far from the text (in the
window's padding, so nothing is laid out again)."""


def _own_bar(
    painter: QPainter,
    line: Line,
    laid: LaidLine,
    at: QPointF,
    ink: Ink,
    *,
    right: bool,
) -> None:
    """The side bar uses the label's colour and follows the line's alignment."""
    colour = _label_colour(line, ink)
    colour.setAlphaF(0.9 * ink.alpha)
    x = (
        at.x() + laid.width + OWN_BAR_GAP_PX - OWN_BAR_PX
        if right
        else at.x() - OWN_BAR_GAP_PX
    )
    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(colour)
    painter.drawRoundedRect(
        QRectF(x, at.y(), OWN_BAR_PX, laid.height), OWN_BAR_PX / 2, OWN_BAR_PX / 2
    )
    painter.restore()


def _above(
    layout: QTextLayout, row: CaptionRow, ruby: Ruby | None
) -> tuple[
    tuple[Placed, ...], QFont | None, float, tuple[Placed, ...], QFont | None, float
]:
    """Reading positions, font and reserved band on each side of the text."""
    if ruby is None:
        return (), None, 0.0, (), None, 0.0
    secondary = ruby.below
    return (
        reading_lines.placed(layout, row.text, ruby) if ruby.readings else (),
        ruby.font if ruby.readings else None,
        ruby.band,
        reading_lines.placed(layout, row.text, secondary) if secondary else (),
        secondary.font if secondary else None,
        ruby.below_band,
    )


def _row_model(line: Line) -> CaptionModel:
    """Adapt supported text-only rows to the retained caption composer."""
    grouped: dict[int, dict[RowKind, CaptionRow]] = {}
    for row in line.rows:
        grouped.setdefault(row.clause, {})[row.kind] = row
    clauses = []
    for rows in grouped.values():
        original = rows.get(RowKind.ORIGINAL)
        translated = rows.get(RowKind.TRANSLATION)
        original_text = original.text if original is not None else ""
        translated_text = translated.text if translated is not None else None
        language = translated.language if translated is not None else None
        clauses.append(
            ClauseModel(
                original_text,
                translated_text,
                language,
                not line.live,
                units(original_text),
                units(translated_text) if translated_text is not None else (),
                (),
                (),
                Clause(original_text),
            )
        )
    return CaptionModel(
        line.key,
        line.caption_id,
        line.source,
        line.by_you,
        line.live,
        line.heard[0] if line.heard else None,
        tuple(clauses),
        (),
    )


def _laid_text(
    text: str,
    font: QFont,
    width: int,
    right: bool = False,
) -> tuple[QTextLayout, float]:
    """Lay out a small fixed label with Qt's native wrapping primitive."""
    layout = QTextLayout(text, font)
    option = QTextOption()
    option.setWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
    if right:
        option.setAlignment(Qt.AlignmentFlag.AlignRight)
    layout.setTextOption(option)
    layout.setCacheEnabled(True)
    layout.beginLayout()
    height = 0.0
    while True:
        text_line = layout.createLine()
        if not text_line.isValid():
            break
        text_line.setLineWidth(max(10, width))
        text_line.setPosition(QPointF(0, height))
        height += text_line.height()
    layout.endLayout()
    return layout, height


def _formatted(
    layout: QTextLayout, text: str, ruby: Ruby | None, latin: QFont | None
) -> None:
    """`layout` (not yet begun) given its formats: the Latin runs of a
    brushed line in `latin` (`fonts.latin_runs`; 551), and the room its
    readings need (`reading_lines.rooms`)."""
    ranges = [] if latin is None else _latin_ranges(text, latin)
    if ruby is not None:
        ranges += reading_lines.rooms(ruby)
    if ranges:
        layout.setFormats(ranges)


def _latin_ranges(text: str, latin: QFont) -> list[QTextLayout.FormatRange]:
    """`text`'s Latin runs, in `latin`: only what `latin` sets - its
    families, size, weight and slant - so a run's room for a reading
    beside it stays (`reading_lines.rooms`)."""
    runs = fonts.latin_runs(text)
    if not runs:
        return []
    face = QTextCharFormat()
    face.setFont(
        latin,
        QTextCharFormat.FontPropertiesInheritanceBehavior.FontPropertiesSpecifiedOnly,
    )
    found = []
    for start, end in runs:
        part = QTextLayout.FormatRange()
        part.start = _units(text, 0, start)
        part.length = _units(text, start, end)
        part.format = face
        found.append(part)
    return found


def _advance(metrics: QFontMetricsF, latin: QFontMetricsF | None, text: str) -> float:
    """`text`'s width in a row's font (`metrics`), its Latin runs in their
    own (`latin`; 551) - as the row's layout draws it."""
    runs = fonts.latin_runs(text) if latin is not None else ()
    if latin is None or not runs:
        return metrics.horizontalAdvance(text)
    width, at = 0.0, 0
    for start, end in runs:
        width += metrics.horizontalAdvance(text[at:start])
        width += latin.horizontalAdvance(text[start:end])
        at = end
    return width + metrics.horizontalAdvance(text[at:])


def _cjk_share(text: str) -> float:
    """How much of `text` is Chinese or Japanese characters."""
    if not text:
        return 0.0
    cjk = sum(1 for c in text if "⺀" <= c <= "鿿" or "豈" <= c <= "﫿")
    return cjk / len(text)


def caption_language(row: CaptionRow) -> str | None:
    """The language whose faces `row` is drawn in: its own, else its
    script's (`_script`) - Traditional Chinese's for Mandarin shown in
    Traditional characters, which Simplified's face, cut to Simplified's
    characters, would draw only some of (482)."""
    language = row.language if row.language is not None else _script(row.text)
    traditional = rules(language).traditional
    if traditional is not None and languages.mandarin_in_traditional():
        return traditional
    return language


_SCRIPT_RANGES = (("ar", "؀", "ۿ"), ("th", "฀", "๿"), ("hi", "ऀ", "ॿ"))
"""Scripts told by their letters when a row's language isn't known, and a
language written in each (its faces are the script's: `LanguageRules.face`)."""


def _script(text: str) -> str | None:
    """The fonts for text in a language not known, by its script: "ja" with
    kana, "zh" for other Chinese characters; Arabic's, Thai's or
    Devanagari's for a line mostly in one (482); None for none of them.
    Han characters are one script in Chinese and Japanese; only the kana
    say it's Japanese (polyglotic-hq 215: such a line was in YaHei, a
    Chinese face, with China's glyph shapes)."""
    if _cjk_share(text) > 0.3:
        return "ja" if any(_is_kana(c) for c in text) else "zh"
    letters = [c for c in text if c.isalpha()]
    for language, low, high in _SCRIPT_RANGES:
        if letters and sum(low <= c <= high for c in letters) > len(letters) / 2:
            return language
    return None


def _is_kana(c: str) -> bool:
    """Hiragana, katakana (and its extensions), half-width katakana."""
    return "぀" <= c <= "ヿ" or "ㇰ" <= c <= "ㇿ" or "ｦ" <= c <= "ﾟ"


def _italic(line: Line, style: CaptionStyle) -> bool:
    """Whether `line`'s text is drawn italic: still being spoken, and the
    style says so for it - or every line (the quiet view's)."""
    if style.italic_all:
        return True
    return (style.italic_provisional if line.provisional else style.italic_live) and (
        line.provisional or line.live
    )


def _begun(
    text: str,
    font: QFont,
    ruby: Ruby | None = None,
    latin: QFont | None = None,
    *,
    no_wrap: bool = False,
) -> QTextLayout:
    """A layout of `text` in `font`, begun: its lines are made and placed
    one by one (a poured row's, `CaptionLayout._poured`). `ruby`: its
    characters take the room their readings need (364); `latin`: its Latin
    runs' font (551)."""
    layout = QTextLayout(text, font)
    _formatted(layout, text, ruby, latin)
    option = QTextOption()
    option.setWrapMode(
        QTextOption.WrapMode.NoWrap
        if no_wrap
        else QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere
    )
    layout.setTextOption(option)
    layout.setCacheEnabled(True)
    layout.beginLayout()
    return layout


def _rest(
    layout: QTextLayout,
    y: float,
    top: float,
    width: int,
    right: bool,
    ruby: Ruby | None,
) -> float:
    """Any text of a begun `layout` not yet in a line (none, unless the
    pour and Qt counted its characters differently) in lines of its own
    from `y` down, so nothing said is ever left out; where they end."""
    while True:
        text_line = layout.createLine()
        if not text_line.isValid():
            return y
        text_line.setLineWidth(max(10, width))
        x = max(0.0, width - text_line.naturalTextWidth()) if right else 0.0
        if ruby:
            y += ruby.band
        text_line.setPosition(QPointF(x, y - top))
        y += text_line.height() + (ruby.below_band if ruby else 0.0)


def _break_at(line: QTextLine, text: str, end: int) -> None:
    """End a shaped line at the word boundary chosen by the composer.
    Qt counts shaped columns for setNumColumns, but returns textLength in
    UTF-16 units. A ligature can otherwise pull the next word's first
    letter onto this line."""
    length = _units(text, 0, end) - line.textStart()
    if length <= 0:
        line.setLineWidth(1)
        return
    line.setNumColumns(length)
    if end == len(text) or line.textLength() <= length:
        return
    low, high = 1, length - 1
    while low < high:
        middle = (low + high + 1) // 2
        line.setNumColumns(middle)
        if line.textLength() > length:
            high = middle - 1
        else:
            low = middle
    line.setNumColumns(low)


def _codepoints(text: str, units: int) -> int:
    """Qt UTF-16 offset as a Python character offset."""
    if text.isascii():
        return min(len(text), units)
    return len(
        text.encode("utf-16-le")[: 2 * units].decode("utf-16-le", errors="ignore")
    )


def moving_layout(full: QTextLayout) -> QTextLayout:
    """A private copy of the shaped lines whose positions a glide can change."""
    text = full.text()
    copy = QTextLayout(text, full.font())
    copy.setTextOption(full.textOption())
    copy.setFormats(full.formats())
    copy.setPosition(full.position())
    copy.setCacheEnabled(True)
    copy.beginLayout()
    for n in range(full.lineCount()):
        source = full.lineAt(n)
        line = copy.createLine()
        line.setLineWidth(source.width())
        end = source.textStart() + source.textLength()
        if line.textStart() + line.textLength() != end:
            _break_at(line, text, _codepoints(text, end))
        line.setPosition(source.position())
    copy.endLayout()
    return copy


def move_wrapped_lines(
    row: LaidRow, layout: QTextLayout, offsets: list[float]
) -> LaidRow:
    """Put glyphs, readings, trailing ellipses and word hits at the drawn positions."""
    full = row.layout
    for n, dy in enumerate(offsets):
        layout.lineAt(n).setPosition(full.lineAt(n).position() + QPointF(0, dy))

    def moved(marks: tuple[Placed, ...]) -> tuple[Placed, ...]:
        result = []
        for mark in marks:
            cursor = _units(row.row.text, 0, mark.start)
            dy = offsets[full.lineForTextPosition(cursor).lineNumber()]
            result.append(replace(mark, y=mark.y + dy))
        return tuple(result)

    trails = []
    if row.trails:
        baselines = [
            full.lineAt(n).y() + full.lineAt(n).ascent() for n in range(len(offsets))
        ]
        for point in row.trails:
            nearest = min(
                range(len(baselines)), key=lambda n: abs(baselines[n] - point.y())
            )
            trails.append(point + QPointF(0, offsets[nearest]))
    return replace(
        row,
        layout=layout,
        above=moved(row.above),
        below=moved(row.below),
        trails=tuple(trails),
    )


def graphemes(text: str) -> Iterable[str]:
    """Qt grapheme boundaries are UTF-16 offsets; yield Python strings."""
    boundary = QTextBoundaryFinder(QTextBoundaryFinder.BoundaryType.Grapheme, text)
    encoded = text.encode("utf-16-le")
    previous = 0
    while (end := boundary.toNextBoundary()) >= 0:
        yield encoded[2 * previous : 2 * end].decode("utf-16-le")
        previous = end


def visible_row(
    row: LaidRow,
    first: int,
    end: int,
    offset: QPointF,
    *,
    no_wrap: bool = False,
    continues: bool = False,
    later_readings: tuple[bool, bool] | None = None,
) -> LaidRow:
    """Shape the visible characters at their full row's line breaks.

    A page can start at a later visual line. Keep its source offset for
    selection, word links and lookup. A word opening a new visual line
    can move on its own without changing the engine's cached layout.
    """
    original = row.row.text
    if (
        first == 0
        and end >= len(original)
        and offset.isNull()
        and not no_wrap
        and not continues
    ):
        return row
    text = original[first:end]
    full = row.layout
    display = text.rstrip() + CONTINUATION if continues else text
    layout = (
        _ComposedLineLayout(display, full.font())
        if no_wrap
        else QTextLayout(display, full.font())
    )
    option = QTextOption(full.textOption())
    if no_wrap or continues:
        option.setWrapMode(QTextOption.WrapMode.NoWrap)
    layout.setTextOption(option)
    first_unit = _units(original, 0, first)
    end_unit = _units(original, 0, end)
    format_end = (
        first_unit + _units(text.rstrip(), 0, len(text)) if continues else end_unit
    )
    if isinstance(layout, _ComposedLineLayout):
        layout.source_units = format_end - first_unit
    formats = []
    for fmt in full.formats():
        start = max(fmt.start, first_unit)
        stop = min(fmt.start + fmt.length, format_end)
        if stop > start:
            fmt.start, fmt.length = start - first_unit, stop - start
            formats.append(fmt)
    layout.setFormats(formats)
    layout.setPosition(full.position())
    layout.setCacheEnabled(True)
    layout.beginLayout()
    first_line = full.lineForTextPosition(first_unit)
    y = first_line.y() if first and first_line.isValid() else 0.0
    last_start = first
    # Start at the visible line. A long source row is sliced once per line.
    first_number = first_line.lineNumber() if first_line.isValid() else 0
    for i in range(first_number, full.lineCount()):
        source = full.lineAt(i)
        start_unit = source.textStart()
        stop_unit = start_unit + source.textLength()
        if stop_unit <= first_unit:
            continue
        if start_unit >= end_unit:
            break
        qt_line = layout.createLine()
        if not qt_line.isValid():
            break
        if continues:
            qt_line.setNumColumns(format_end - first_unit + len(CONTINUATION))
        elif stop_unit >= end_unit:
            # All remaining text fits. Qt already gave us its UTF-16 limits.
            qt_line.setNumColumns(end_unit - first_unit - qt_line.textStart())
        else:
            last = _codepoints(original, stop_unit)
            _break_at(qt_line, text, last - first)
        pos = source.position() - QPointF(0, y)
        if stop_unit >= end_unit:
            pos += offset
        qt_line.setPosition(pos)
        last_start = (
            first if start_unit == first_unit else _codepoints(original, start_unit)
        )
        if stop_unit >= end_unit:
            break
    layout.endLayout()

    def visible_marks(
        marks: tuple[Placed, ...], font: QFont | None, later: bool
    ) -> tuple[Placed, ...]:
        placed = tuple(
            replace(
                mark,
                start=mark.start - first,
                end=mark.end - first if mark.end >= 0 else -1,
                x=mark.x + (offset.x() if mark.start >= last_start else 0.0),
                y=mark.y - y + (offset.y() if mark.start >= last_start else 0.0),
            )
            for mark in marks
            if first <= mark.start < end
        )
        if (
            continues
            and placed
            and font is not None
            and placed[-1].font is None
            and later
        ):
            # Readings use their own baseline and font. The suffix belongs
            # to no word, so it has no source span or link colour.
            x = cursor_x(layout.lineAt(0), format_end - first_unit)
            x = max(
                x, placed[-1].x + QFontMetricsF(font).horizontalAdvance(placed[-1].text)
            )
            placed += (Placed(x, placed[-1].y, CONTINUATION, len(text)),)
        return placed

    linked_end = first + len(text.rstrip()) if continues else end
    shown = replace(
        row.row,
        text=text,
        links=tuple(
            replace(
                link,
                start=max(first, link.start) - first,
                end=min(linked_end, link.end) - first,
            )
            for link in row.row.links
            if link.start < linked_end and link.end > first
        ),
        established=None
        if row.row.established is None
        else max(0, min(end, row.row.established) - first),
        corrected=tuple(
            (max(first, a) - first, min(end, b) - first)
            for a, b in row.row.corrected
            if a < end and b > first
        ),
    )
    return replace(
        row,
        row=shown,
        layout=layout,
        start=row.start + first,
        continues=continues,
        top=row.top + y,
        above=visible_marks(
            row.above,
            row.above_font,
            later_readings[0]
            if later_readings
            else row.row.continues or any(m.start >= end for m in row.above),
        ),
        below=visible_marks(
            row.below,
            row.below_font,
            later_readings[1]
            if later_readings
            else row.row.continues or any(m.start >= end for m in row.below),
        ),
        trails=(),
    )


def _single_line_rows(
    row: LaidRow,
    continuations: set[tuple[int, int]],
    mark_overflow: bool,
    *,
    right: bool = False,
    width: float = 0.0,
) -> tuple[LaidRow, ...]:
    """Expose a composer's visual lines as separate painted rows.

    The composer, rather than Qt, decides every break.  Keeping several of
    those decisions in one ``QTextLayout`` nevertheless makes the caption
    window expose a wrapping text item (and allowed the old translation
    path to look wrapped).  Slicing retains source offsets for selection and
    lookup while every item has an explicit, single no-wrap line.
    """
    if mark_overflow and row.row.continues:
        continuations.add((row.index, row.layout.lineCount() - 1))
    if row.layout.lineCount() <= 1 and (
        not mark_overflow or (row.index, 0) not in continuations
    ):
        if row.layout.textOption().wrapMode() == QTextOption.WrapMode.NoWrap:
            return (row,)
        single = visible_row(row, 0, len(row.row.text), QPointF(), no_wrap=True)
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
            no_wrap=True,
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
                    metrics = QFontMetricsF(font)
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
                        no_wrap=True,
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


def _units(text: str, start: int, end: int) -> int:
    """How many of Qt's characters (UTF-16 units) `text[start:end]` is: a
    character outside the basic plane - an emoji, a rare Han character -
    is two."""
    piece = text[start:end]
    if piece.isascii():
        return len(piece)
    return len(piece.encode("utf-16-le", errors="surrogatepass")) // 2


TRAIL_ALPHA = 0.6
"""A poured caption's ellipses, this much fainter than the text they join:
they part the clauses, they aren't words."""


def _trails(painter: QPainter, row: LaidRow, at: QPointF, color: QColor) -> None:
    """The ellipses after `row`'s text (drawn at `at`): its joins with the
    next clause, and the ends of lines that run on (the Lab's, 309)."""
    faint = QColor(color)
    faint.setAlphaF(color.alphaF() * TRAIL_ALPHA)
    painter.save()
    painter.setPen(faint)
    painter.setFont(row.layout.font())
    for point in row.trails:
        painter.drawText(QPointF(at.x() + point.x(), at.y() + point.y()), ELLIPSIS)
    painter.restore()
