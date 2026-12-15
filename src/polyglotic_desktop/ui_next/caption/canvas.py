"""Rendering canvas for the live caption window."""

import bisect
import logging
import math
import time
from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass, field, replace
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING, Any

from PySide6.QtCore import (
    QAbstractAnimation,
    QEasingCurve,
    QPoint,
    QPointF,
    QRect,
    QRectF,
    QSize,
    Qt,
    QTimer,
    QVariantAnimation,
)
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontMetrics,
    QFontMetricsF,
    QGuiApplication,
    QPaintEngine,
    QPainter,
    QPaintEvent,
    QPen,
    QPicture,
    QPixmap,
    QRegion,
    QResizeEvent,
    QTextLayout,
    QTextLine,
    QTextOption,
    QTransform,
)
from PySide6.QtWidgets import QApplication, QWidget

from polyglotic_desktop.core.learning.levels import LinkChoice
from polyglotic_desktop.core.learning.lookups import LookupContext, lookup_context
from polyglotic_desktop.core.listening.caption_model import Words
from polyglotic_desktop.core.listening.captions import (
    CaptionKind,
    CaptionUpdate,
    Clause,
    Language,
)
from polyglotic_desktop.core.listening.display import (
    CaptionRow,
    RowKind,
    WordLinks,
    clause_versions,
)
from polyglotic_desktop.core.listening.history import Caption
from polyglotic_desktop.core.listening.sources import (
    WHOLE_SYSTEM,
    SourceId,
)
from polyglotic_desktop.core.listening.timing import CaptionId
from polyglotic_desktop.perf import spans, trace
from polyglotic_desktop.ui_next import style
from polyglotic_desktop.ui_next.caption_layout import (
    LINK_MARK,
    OWN_BAR_GAP_PX,
    CaptionLayout,
    Ink,
    LaidLine,
    LaidRow,
    Marks,
    draw_text_edge,
    move_wrapped_lines,
    moving_layout,
    painted_char_under,
    painted_row,
    reserve_translation_space,
    row_text_width,
)
from polyglotic_desktop.ui_next.caption_marks import link_colour
from polyglotic_desktop.ui_next.caption_selection import (
    held_words,
    word_rects,
)
from polyglotic_desktop.ui_next.caption_surface import PAD
from polyglotic_desktop.ui_next.glyphs import Glyph, paint
from polyglotic_desktop.ui_next.lookup_card import LookupCard
from polyglotic_desktop.ui_next.os_words import (
    pc_or_mac,
)
from polyglotic_desktop.ui_next.selection_reading import SAID_NOW
from polyglotic_desktop.ui_next.views import scroll as _scroll
from polyglotic_desktop.ui_next.views.arrivals import (
    ENTRY_GAP_PX,
    FRAME_MS,
    GLIDE_SETTLE_SEC,
    LIVE_ROW_CLEAR_SEC,
    OLDER_ALPHA,
    OLDER_TRANSLATION_ALPHA,
    WRAP_WAIT_MOST_SEC,
    ease_out,
    older_alphas,
    visible_ink,
)
from polyglotic_desktop.ui_next.views.caption_window import (
    LIGHT_ICON,
    LIGHT_PANEL,
    LIGHT_PLAYING,
    LIGHT_SAVED,
    CaptionLook,
    TextEdge,
)
from polyglotic_desktop.ui_next.views.captions import (
    CAPTION_TEXT_SIZES,
    CAPTION_WINDOW_LINES,
    CaptionLines,
    Line,
)
from polyglotic_desktop.ui_next.views.card_window_defaults import (
    CAPTION_HOVER_ALPHA,
    OWN_BAR_INSET_PX,
    PAINT_ERROR_LOG_INTERVAL_SEC,
    TOP_BUFFER_CAPTIONS,
    TRANSLATION_WAIT_SEC,
    TRANSLATION_WIDTH_RATIO,
)
from polyglotic_desktop.ui_next.views.cards import GLIDE_FASTEST, TO_SPARE, Glide
from polyglotic_desktop.ui_next.views.contrast import (
    AA_TEXT,
    contrast,
    contrast_alpha,
    minimum_panel_opacity,
    readable_on,
)
from polyglotic_desktop.ui_next.views.lab import (
    OLDER_STEPS,
    by_place,
    ink_between,
    newness,
)
from polyglotic_desktop.ui_next.views.lookup import Learner, WordAt, with_counterpart
from polyglotic_desktop.ui_next.views.placement import Rect, Size
from polyglotic_desktop.ui_next.views.reading_queue import ReadingQueue, ReadKey
from polyglotic_desktop.ui_next.views.row_positions import (
    moved_characters,
    row_tops,
    run_on_stack,
)
from polyglotic_desktop.ui_next.views.scroll import Anchor, Placed, Scroll
from polyglotic_desktop.ui_next.views.sentences import saved_key

if TYPE_CHECKING:
    CaptionWindow = Any

log = logging.getLogger(__name__)

GLYPH_PX = 12
LINE_ACTION_BORDER, LINE_ACTION_MARGIN = 1, 2

MARK_RADIUS = 6


BAND_HEIGHT = 28


def band_height() -> int:
    """The hover band's height at the text size now."""
    return style.px(BAND_HEIGHT)


BAND_ALPHA = 0.6


MIN_PANEL = Size(320, 120)


MARK_THICK = 4.0


MARK_TRACK_ALPHA = 0.22


MARK_LIT_ALPHA = 0.8


LOCKED_ALPHA = 0.55


LOCK_SPOT_AROUND = 10


TEXT = "#e9ecf2"


TEXT_DIM = "#a0a8b6"


ACCENT = "#7c9cff"


AROUND = (-PAD, -6.0, PAD, 8.0)


HOVERED = QColor(255, 255, 255, 46)


HOVER_BLOCK_PAD_X = 6.0


HOVER_BLOCK_PAD_Y = 3.0


LINE_ACTION_SIDE = 22


def bookmark_reserve() -> int:
    """Trailing width reserved for the resting bookmark (1017 §5)."""
    return style.px(LINE_ACTION_SIDE) + 2 * (LINE_ACTION_MARGIN + LINE_ACTION_BORDER)


SELECTED = QColor(124, 156, 255, 90)


HIT_TESTED = QColor(0, 0, 0, 1)


def _tr(text: str) -> str:
    return QApplication.translate("CaptionWindow", text)


def high_contrast() -> bool:
    """Whether the learner asked Windows for high contrast (Qt's contrast
    preference): then no caption steps back (F21)."""
    hints = QGuiApplication.styleHints()  # held: its accessibility() is its child
    preference = hints.accessibility().contrastPreference()
    return preference is Qt.ContrastPreference.HighContrast


def reduced_motion() -> bool:
    """Whether the learner turned Windows' animation effects off (Qt's
    motion preference, from `SPI_GETCLIENTAREAANIMATION` on Windows): then
    the listening mark stands still (polyglotic-hq 260)."""
    hints = QGuiApplication.styleHints()  # held: its accessibility() is its child
    preference = hints.accessibility().motionPreference()
    return preference is Qt.MotionPreference.ReducedMotion


LOADING_PERIOD = 1.2


DOT_PX = 3.0


def _back_cue(painter: QPainter, box: QRectF) -> None:
    """The cues straddle Light's edge and shadow even at full panel opacity."""
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor(LIGHT_PANEL))
    painter.drawRoundedRect(box, MARK_RADIUS, MARK_RADIUS)


def paint_loading(
    painter: QPainter,
    at: QPointF,
    scale: float,
    color: QColor,
    now: float | None,
    *,
    light: bool = False,
) -> QRect:
    """Draw the three-dot listening mark for a caption on its way."""
    phase = 0.0 if now is None else now / LOADING_PERIOD
    middle = at.y() + MARK_THICK * scale / 2
    return paint_dots(painter, at.x(), middle, scale, color, phase, light=light)


def dot_inks(
    phase: float, track: float = MARK_TRACK_ALPHA
) -> tuple[float, float, float]:
    """The three dots' ink at `phase`: each lights up in turn."""
    inks = []
    for i in range(3):
        t = (phase - i / 3.0) % 1.0
        lit = max(0.0, 1.0 - 2.0 * t)
        inks.append(track + (MARK_LIT_ALPHA - track) * lit)
    return inks[0], inks[1], inks[2]


def paint_dots(
    painter: QPainter, left: float, middle: float, scale: float, color: QColor,
    phase: float, *, light: bool = False,
) -> QRect:  # fmt: skip
    """The Lab's three dots, from `left`, centred on `middle`; still at
    phase 0 (Windows' animations off: the first lit)."""
    radius = DOT_PX * scale
    step = radius * 3.2
    bounds = QRectF(left, middle - radius, 2 * (radius + step), 2 * radius)
    bounds.adjust(-2, -2, 2, 2)
    if light:
        _back_cue(painter, bounds)
        track = contrast_alpha(color.name(), LIGHT_PANEL, 0.0)
    else:
        painter.setPen(Qt.PenStyle.NoPen)
        track = MARK_TRACK_ALPHA
    for i, ink in enumerate(dot_inks(phase, track)):
        dot = QColor(color)
        dot.setAlphaF(ink)
        painter.setBrush(dot)
        centre = QPointF(left + radius + i * step, middle)
        painter.drawEllipse(centre, radius, radius)
    return bounds.toAlignedRect()


LABEL_CONTRAST = 7.0


def shown_links(look: CaptionLook) -> WordLinks:
    """How `look`'s captions carry their ordinary paired word links."""
    return (
        WordLinks.OFF if look.word_link_coverage is LinkChoice.OFF else look.word_links
    )


def whose_captions(source: SourceId, name: str) -> str:
    """An empty window's second line: whose captions will appear in it -
    for everything the PC plays, a new learner's first window (polyglotic-hq
    484), that anything it plays is captioned there ("Everything the PC
    plays's captions" doesn't read)."""
    if source == WHOLE_SYSTEM:
        return pc_or_mac(
            _tr("Everything the PC plays is captioned here"),
            _tr("Everything the Mac plays is captioned here"),
        )
    return _tr("{app}'s captions appear here").format(app=name)


@dataclass(frozen=True)
class Marked:
    """Characters `[start, end)` of row `row` of the line `key`."""

    key: int
    row: int
    start: int
    end: int

    @classmethod
    def from_hit(
        cls, learner: Learner, line: Line, row: LaidRow, text: str, index: int
    ) -> "Marked | None":
        """Use the renderer's character hit to find a drawable word span."""
        if not 0 <= index < len(text):
            return None
        span = learner.word_at(text, index, row.row.language)
        if span is None or span[0] >= span[1]:
            return None
        return cls(line.key, row.index, *span)

    def hover_card(
        self,
        card: LookupCard | None,
        owner: QWidget,
        word_at: Callable[["Marked"], WordAt | None],
    ) -> None:
        if card is None:
            return
        if card.showing((self.key, self.row, self.start, self.end)):
            card.hover_kept()  # the same word: nothing new to look up
        elif not card.pinned and (found := word_at(self)) is not None:
            card.hover(found, owner)

    def lookup_word(
        self,
        text: str,
        line: Line,
        row: CaptionRow,
        caption: Caption | None,
        geometry: tuple[Rect, Rect, Rect],
        fallbacks: tuple[str, ...],
        lines: tuple[Rect, ...] = (),
    ) -> WordAt:
        """The word at this span and its context, using the renderer's bounds."""
        span = self.start, self.end
        context = (
            lookup_context(text, clause_versions(caption, row.clause))
            if caption is not None and row.clause < len(caption.clauses)
            else LookupContext(text)
        )
        return WordAt(
            text[self.start : self.end],
            with_counterpart(context, caption, line.rows, self.row, span),
            span,
            *geometry,
            (self.key, self.row, self.start, self.end),
            row.language,
            fallbacks,
            lines,
        )

    @staticmethod
    def follow_card(
        card: LookupCard | None,
        owner: QWidget,
        word_at: Callable[["Marked"], WordAt | None],
    ) -> None:
        """Read a followed word again after its drawn caption changes.

        The card's Here line can appear once speech or translation arrives.
        If the line is no longer drawn, keep the card as it was (1111).
        """
        if card is None or (key := card.following(owner)) is None:
            return
        if (found := word_at(Marked(*key))) is not None:
            card.follow(found, owner)


type RowKey = tuple[int, tuple[int, int]]


type Page = list[tuple[Line, LaidLine, float]]
type CharacterHit = tuple[Line, LaidRow, QPointF, int]


UNLESS_COVERED = -math.inf
"""A waiting row's fade start (`Canvas._wrap_fades`) for a new row
that appears where it stays: drawn at once at its first paint if its place
is free; otherwise it waits there and fades in once the text has moved
away, like a carried-on line (polyglotic-hq 984)."""


def _row_key(line: Line, row: LaidRow, wrap: int = 0) -> RowKey:
    side = 2 * row.row.clause + int(row.row.kind is RowKind.TRANSLATION)
    return line.key, (side, row.visual_line + wrap)


def _row_letters(
    line: Line, laid: LaidLine, translation: bool
) -> tuple[str, list[RowKey]]:
    """Visible source characters and their visual rows, across clause boundaries."""
    pieces = []
    keys = []
    for row in laid.rows:
        if (row.row.kind is RowKind.TRANSLATION) != translation:
            continue
        for n in range(row.layout.lineCount()):
            visual = row.layout.lineAt(n)
            start = visual.textStart()
            a = row.source_index(start) - row.start
            b = row.source_index(start + visual.textLength()) - row.start
            text = "".join(row.row.text[a:b].split())
            pieces.append(text)
            keys.extend([_row_key(line, row, n)] * len(text))
    return "".join(pieces), keys


@dataclass
class _TranslationSlot:
    rows: tuple[str, ...]
    until: float | None
    live: bool = False
    spaces: dict[int, float] = field(default_factory=dict)
    bare: float = 0.0
    room: float = 0.0
    filled_at: int | None = None


class Canvas(QWidget):
    """The window's captions and what's painted with them. Takes no mouse
    of its own: the window has it (resizing, moving, hovering)."""

    def __init__(
        self,
        window: "CaptionWindow",
        view: CaptionLines,
        *,
        motion_reduced: Callable[[], bool],
    ) -> None:
        super().__init__(window)
        self.view = view
        self.ink = Ink()
        self.engine = CaptionLayout(lines_kept=view.keep)
        self.marks: Marks | None = None
        self.shown = 0
        self._drawn_revision = -1
        self._drawn_clear_top = -1.0
        self.owner = window
        self._motion_reduced = motion_reduced
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.placed: list[tuple[Line, LaidLine, QRectF]] = []
        """The lines the last paint drew, laid out, and where."""
        self.hovered: Marked | None = None
        """The word under the mouse: drawn behind, with its word links."""
        self.hovered_line: int | None = None
        """The caption block under the mouse: drawn with a soft tint behind it."""
        self.selection: Marked | None = None
        """A phrase being dragged across."""
        self._held: dict[int, list[Words]] = {}
        """The words the window's selection holds in the lines being drawn
        (`CaptionWindow.held`), by line key - drawn behind them."""
        self.said_now: dict[int, list[Words]] = {}
        """The word being read aloud (Say it, polyglotic-hq 495), by line key."""
        self.clear_top = float(PAD)
        """Top clip edge of the last paint (PAD, below the hover band, or a notice)."""
        self.mark_rect: QRect | None = None
        self.hover_time_rect: QRectF | None = None
        self.hover_time_text: str = ""
        self._dirty = QRectF()
        """What the paint under way was asked to draw: lines outside it are
        placed, not painted (a hovered word repaints its line alone)."""
        self._last_paint_failure = -math.inf
        self._panel_kept: tuple[tuple[object, ...], QPixmap] | None = None
        """The panel's picture and what it was drawn for (`_panel`)."""
        self.glide = Glide()
        self._live_return = QVariantAnimation(self)
        self._live_return.setDuration(360)
        self._live_return.setEasingCurve(QEasingCurve.Type.InOutCubic)
        self._live_return.valueChanged.connect(lambda _value: self.update())
        """The window's single spring: every rest-height change is pushed
        into it, including live growth and un-wrapping shrink."""
        self._row_travel: dict[RowKey, float] = {}
        """Row displacement as a share of the one spring; absent rows ride the stack."""
        self._stack_travel = 1.0
        self._wrap_fades: dict[RowKey, float | None] = {}
        self._row_born: dict[RowKey, float] = {}
        """When each row in view first came (`note_arrivals`): rows join
        top-down among those that came together or later (1950)."""
        self._row_parents: dict[tuple[SourceId, CaptionId], tuple[int, ...]] = {}
        self.bursts = 0
        """Caption batches too tall to follow; they settle together at the next paint."""
        self._burst_pending = False
        self._known: set[int] | None = None
        """The captions' keys it has shown (None: none yet - the first
        captions a window opens with don't arrive, they're there)."""
        self._slid = False
        """Something slid at the last frame: the next paints it at rest."""
        self._glide_page_key: tuple[object, ...] | None = None
        self._glide_page: list[tuple[Line, LaidLine, float]] = []
        self._wrap_copies: dict[QTextLayout, QTextLayout] = {}
        self._held_since: dict[RowKey, float] = {}
        """When each row now held back was first held (`_reveal_wraps`)."""
        self._painted_at = -math.inf
        """The clock at the last paint's `_reveal_wraps`: rows that came
        after it haven't been drawn yet."""
        self._drew: Page = []
        """The rows the last paint drew: none is hidden again (1950)."""
        self._viewport: tuple[object, ...] = ()
        self._pinned: dict[RowKey, float] = {}
        self._prior_layouts: dict[int, tuple[Line, LaidLine]] = {}
        self._crossed: dict[RowKey, set[RowKey]] = {}
        self._reading_page: Page | None = None
        self._rest_page: Page = []
        self._vacated_top: float | None = None
        self._translation_slots: dict[int, _TranslationSlot] = {}
        self._translation_expiry = QTimer(self, singleShot=True)
        self._translation_expiry.setTimerType(Qt.TimerType.PreciseTimer)
        self._translation_expiry.timeout.connect(self._close_translation_gaps)
        self._reading = ReadingQueue()
        self._reading_hold_key: int | None = None
        self._translation_row_height: float | None = None
        """A translation row's room at `_slot_for` (`_probe_room`); None
        until it's needed there."""
        self._slot_for: tuple[object, ...] = ()
        self.at_rest: dict[RowKey, float] = {}
        """Where the last paint's rows sit at rest, before any slide - each
        row's top on the screen, by its line's key and row index: what the
        next arrival measures against (`rest_rows`). Noted only while the
        window slides."""

    def _width(self) -> int:
        return max(1, self.width() - 2 * PAD - bookmark_reserve())

    def _line_left(self, line: Line, width: int) -> float:
        # On right-aligned lines the bookmark lives on the left instead.
        if line.by_you and self.engine.style.own_right:
            return self.width() - width - OWN_BAR_GAP_PX - OWN_BAR_INSET_PX.value
        return PAD

    def _gap(self) -> float:
        return self.engine.style.caption_gap * self.view.text_size

    def _view_height(self) -> float:
        return max(1.0, self.height() - 2.0 * PAD)

    def place_lines(
        self, lines: Sequence[Line], height: Callable[[Line], float] | None = None
    ) -> list[Placed[Line]]:
        """Place the view's lines using this canvas's height and caption spacing."""
        return self.view.scroll.placed(
            lines,
            self._height if height is None else height,
            self._view_height(),
            self._gap(),
        )

    def scroll_to(self, key: int) -> None:
        self._live_return.stop()
        self.view.scroll.anchor = Anchor(key, 0.0)
        self.place_lines(self.lines_in_view())

    def scroll_bar_metrics(self) -> tuple[int, int, int]:
        """Return (maximum, value, page) for the vertical scroll bar in all modes."""
        lines = self.lines_in_view()
        if not lines:
            return 0, 0, 1
        anchor = self.view.scroll.anchor
        placed = self.place_lines(lines)
        if not placed:
            return 0, 0, 1
        view_height = self._view_height()
        overflows = (
            anchor is not None
            or len(placed) < len(lines)
            or placed[0].top < -0.5
            or placed[-1].top + self._height(placed[-1].line) > view_height + 0.5
        )
        if not overflows:
            return 0, 0, max(1, len(placed))
        whole = sum(
            1
            for item in placed
            if item.top >= -0.5
            and item.top + self._height(item.line) <= view_height + 0.5
        )
        page = max(1, min(whole or len(placed), max(1, len(lines) - 1)))
        maximum = max(1, len(lines) - page)
        if anchor is None:
            value = maximum
        else:
            first = bisect.bisect_left(lines, anchor.key, key=lambda ln: ln.key)
            value = min(first, max(0, maximum - 1))
        return maximum, value, page

    def _scroll_view_by(self, dy: float) -> None:
        """Scroll towards older lines for positive ``dy``."""
        scroll = self.view.scroll
        origin = None
        if scroll.following:
            if (
                self._live_return.state() == QAbstractAnimation.State.Running
                and self.placed
            ):
                line, _, rect = self.placed[0]
                # The animation is interruptible from the row the learner sees.
                origin = Placed(line, rect.top() - PAD)
            else:
                placed, _ = self._measure_positions()
                if placed:
                    origin = placed[0]
        self._live_return.stop()
        scroll.scroll_by(
            dy,
            self.lines_in_view(),
            self._height,
            self._view_height(),
            self._gap(),
            origin=origin,
        )
        self.update()

    def start_live_return(self) -> None:
        """Sweep from the held viewport to the live bottom in one short move."""
        if self._motion_reduced() or not self.isVisible():
            return
        if self.view.scroll.following:
            return
        shown = self.place_lines(self.lines_in_view())
        if not shown:
            return
        first = shown[0]
        lines = self.lines_in_view()
        start = bisect.bisect_left(lines, first.line.key, key=lambda line: line.key)
        remaining = lines[start:]
        height = sum(self._height(line) for line in remaining)
        gap = max(0, len(remaining) - 1) * self._gap()
        distance = first.top + height + gap - self._view_height()
        if distance > 1:
            self.finish_glide()
            self._live_return.setStartValue(distance)
            self._live_return.setEndValue(0.0)
            self._live_return.start()

    def lines_in_view(self) -> Sequence[Line]:
        """The caption lines this canvas can scroll through."""
        return self.view.lines

    def _all_placed(self) -> list[tuple[Line, LaidLine, QRectF]]:
        """Every caption drawn in the window and where (what a hover or a
        click finds)."""
        return self.owner.placed()

    def _height(self, line: Line, laid: LaidLine | None = None) -> float:
        """How much further down `line` takes the text: its height."""
        """`line`'s height from its own top."""
        if laid is None:
            laid = self._laid(line)
        return laid.height

    def _laid(self, line: Line) -> LaidLine:
        width = self._width()
        laid = self.laid_at(line, width)
        if self.height() <= MIN_PANEL.height:
            # A language's preferred face can make one glyph taller than
            # the entire panel at maximum zoom. Fit the newest source row.
            for row in reversed(laid.rows):
                count = row.layout.lineCount()
                if row.row.kind is RowKind.ORIGINAL and count:
                    glyph = row.layout.lineAt(count - 1).naturalTextRect().height()
                    if glyph > self.height():
                        laid = self.engine.laid(
                            line,
                            width,
                            self.view.text_size,
                            fit=(self.height() - 1) / glyph,
                        )
                    break
        return self._reserve_translation(line, laid)

    def _reserve_translation(self, line: Line, laid: LaidLine) -> LaidLine:
        """Reserve height until the translation fills the slot or the wait ends."""
        target = self.view.target
        style = self.engine.style
        if (
            target is None
            or not self.owner.look.show_original
            or self._untranslated(line)
        ):
            return laid
        # Display new lines can put fragments of several clauses on one
        # visual line.
        shared_rows = laid.poured and (
            (style.flow is not None and style.flow.share)
            or len({row.clause for row in line.rows}) == 1
        )
        self._translation_size()  # another size or look: slots forgotten
        slots = self._translation_slots
        slot = slots.get(line.key)
        newest = self.view.lines[-1].key if self.view.lines else line.key
        if slot is not None and slot.filled_at is not None and slot.filled_at != newest:
            # A short translation may leave part of its estimate unused. The
            # next caption takes it back in the same scroll as its arrival.
            del slots[line.key]
            slot = None
        now = self.owner.clock()
        translated = {
            row.clause for row in line.rows if row.kind is RowKind.TRANSLATION
        }
        originals = [
            row
            for row in laid.rows
            if row.row.kind is RowKind.ORIGINAL and row.row.text.strip()
        ]
        missing = [row for row in originals if row.row.clause not in translated]
        if missing:
            original = tuple(row.row.text for row in originals)
            waiting_live = line.live
            new_slot = slot is None
            was_filled = slot is not None and slot.filled_at is not None
            grow_slot = new_slot or (
                slot is not None and slot.rows != original and self.arriving
            )
            if slot is None:
                slot = slots[line.key] = _TranslationSlot(
                    original, None, live=waiting_live
                )
                if len(slots) > 4 * CAPTION_WINDOW_LINES:
                    del slots[next(iter(slots))]
            else:
                slot.rows = original
                slot.filled_at = None
            if grow_slot or was_filled or (slot.live and not waiting_live):
                slot.live = waiting_live
                slot.until = None if waiting_live else now + TRANSLATION_WAIT_SEC.value
                if slot.until is not None:
                    self._schedule_translation_expiry(now)
            if grow_slot:
                room = self._translation_room()
                # Keep one row ready without displacing several visible
                # rows for translation that has yet to arrive.
                available = min(room, max(0.0, self._view_height() - laid.height))
                slot.spaces.clear()
                size = self.view.text_size
                scale = (style.translation_size or size) / size
                ratio = TRANSLATION_WIDTH_RATIO.value * scale
                if shared_rows:
                    rows = self._unfilled_translation_rows(laid, missing, ratio)
                    slot.bare, slot.room = laid.height, min(room * rows, available)
                else:
                    for row in missing:
                        wide = self._original_width(row.row.text) * ratio
                        space = min(
                            available, room * max(1, math.ceil(wide / laid.width))
                        )
                        slot.spaces[row.row.clause] = space
                        available -= space
        if slot is not None:
            share = self._translation_space_left(slot.until, now)
            if not missing:
                if slot.filled_at is None:
                    slot.spaces = {
                        clause: gap * share for clause, gap in slot.spaces.items()
                    }
                    slot.room *= share
                    slot.until = None
                    slot.filled_at = newest
                share = 1.0
            if shared_rows:
                height = max(laid.height, slot.bare + slot.room * share)
                if height > laid.height:
                    laid = replace(
                        laid, height=height, breaks=(*laid.breaks[:-1], height)
                    )
            elif slot.spaces and share > 0.0:
                laid = reserve_translation_space(
                    laid, {clause: gap * share for clause, gap in slot.spaces.items()}
                )
        return laid

    def _original_width(self, text: str) -> float:
        return row_text_width(self.engine, text, RowKind.ORIGINAL, self.view.text_size)

    def _unfilled_translation_rows(
        self, laid: LaidLine, missing: Sequence[LaidRow], ratio: float
    ) -> int:
        """A paired card can already have a translation when new words join it."""
        existing = [row for row in laid.rows if row.row.kind is RowKind.TRANSLATION]
        width = sum(row.layout.maximumWidth() for row in existing)
        # `maximumWidth()` is only the widest already-wrapped display row. For
        # the first slide that loses most of a long original, so the card enters
        # one translation row tall and jumps when the translation arrives.
        # Measure the original unwrapped: its estimated translated width gives
        # the complete room before the card is first positioned.
        width += (
            TO_SPARE
            * ratio
            * sum(self._original_width(row.row.text) for row in missing)
        )
        occupied = {
            round(row.top + row.layout.lineAt(n).y())
            for row in existing
            for n in range(row.layout.lineCount())
        }
        return max(0, math.ceil(width / laid.width) - len(occupied))

    def _translation_space_left(self, until: float | None, now: float) -> float:
        if until is None or now <= until:
            return 1.0
        if self._motion_reduced():
            return 0.0
        return 1.0 - ease_out((now - until) / GLIDE_SETTLE_SEC)

    def _close_translation_gaps(self) -> None:
        self._glide_page_key = None
        self._wrap_copies.clear()
        released = self._check_reading_release()
        self.update()
        if released:
            self.owner._wake()
        self._schedule_translation_expiry(self.owner.clock())

    def _schedule_translation_expiry(self, now: float) -> None:
        """Wake at the next deadline, then repaint each frame of the collapse."""
        if self.view.target is None or not self.owner.look.show_original:
            return
        deadlines = [
            slot.until - now
            for slot in self._translation_slots.values()
            if slot.until is not None
        ]
        if not self._motion_reduced() and any(
            -GLIDE_SETTLE_SEC < when <= 0.0 for when in deadlines
        ):
            ms = FRAME_MS
        else:
            soon = min((when for when in deadlines if when > 0), default=None)
            if soon is None:
                return
            ms = max(1, math.ceil(soon * 1000))
        if (
            not self._translation_expiry.isActive()
            or ms < self._translation_expiry.remainingTime()
        ):
            self._translation_expiry.start(ms)

    def _untranslated(self, line: Line) -> bool:
        """`line` will get no translation: all on it was said in the
        language this window translates into, and the server translates
        only the others (553's fourth recording: room kept 17.9 s for a
        translation that never came). No room is kept for one - but where
        this window's target has a second language, the server translates
        those into it: a second line comes, and its room is kept (577:
        #965 made English every target's second, and the stack stepped up
        65 px as each came)."""
        if self.owner._second() is not None:
            return False
        return set(line.heard) == {self.view.target}

    def _translation_room(self) -> float:
        """The room a translation's row takes under a card's words here:
        measured - a card laid out with one and without - so the room kept
        is never short of what the translation needs, its descenders too
        (553's recording: 12-17 px short, and the page nudged). Measured
        when first needed at a size: a resize step laid two made-up cards
        out at each new width, translations awaited or not (polyglotic-hq
        1108: a tenth of the run-on resize frame)."""
        if self._translation_row_height is None:
            self._translation_row_height = self._probe_room()
        return self._translation_row_height

    def _translation_size(self) -> None:
        """At another size or look, what was kept for the last one goes:
        the source heights and slots kept for translations awaited, and the
        room measured."""
        view = self.view
        size = (
            view.text_size,
            self.engine.style,
            view.target,
            self.owner._second(),
            self._width(),
        )
        if size != self._slot_for:  # another size or look: measured again
            self._translation_slots.clear()
            self._slot_for, self._translation_row_height = size, None

    def _probe_room(self) -> float:
        view = self.view
        target = view.target
        if target is None or not view.sources:
            return 0.0
        source = next(iter(view.sources))
        probe = CaptionLines(
            (source,),
            target,
            keep=2,
            second=self.owner._second(),
            options=self.owner._options(),
            text_size=view.text_size,
            sizes=CAPTION_TEXT_SIZES,
        )
        probe.set_models(True)  # measure the same paired layout the card uses
        said = Language("fr" if target == "en" else "en")
        tall: list[float] = []
        for name, lines in (("bare", {}), ("full", {target: "汉字 Ágyj"})):
            probe.apply(
                CaptionUpdate(
                    CaptionId(f"probe.{name}"),
                    source,
                    CaptionKind.FINISHED,
                    (Clause("Ágyj", lines),),
                    said,
                    (said,),
                )
            )
            # Negative synthetic keys avoid colliding with real lines in engine._kept
            line = replace(probe.lines[-1], key=-1 - len(tall))
            tall.append(self.laid_at(line, self._width()).height)
        return max(0.0, tall[1] - tall[0])

    # -- measuring at a width --------------------------------------------------------

    def laid_at(self, line: Line, width: int) -> LaidLine:
        return self.engine.laid(line, width, self.view.text_size)

    def rows_that_fit(self) -> float:
        """About how many rows of text the window shows at its text sizes -
        a row the mean of what was said's and its translation's."""
        text = self.view.text_size
        trans = (
            self.engine.style.translation_size
            if self.engine.style.translation_size is not None
            else text
        )
        mean = (text + trans) / 2 if self.view.target is not None else text
        row = self.engine.style.text_px * mean * 1.35
        return self._view_height() / row

    # -- painting ---------------------------------------------------------------------

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        if event.oldSize().isValid() and event.oldSize() != event.size():
            self.finish_glide()

    def paintEvent(self, event: QPaintEvent) -> None:
        self._dirty = QRectF(event.rect())
        try:
            with QPainter(self) as painter:
                painter.setRenderHint(QPainter.RenderHint.Antialiasing)
                painter.setRenderHint(QPainter.RenderHint.TextAntialiasing)
                self._paint_frame(painter)
        except Exception as error:  # noqa: BLE001 - Qt paint boundary
            self._log_paint_failure(error)
            try:
                self._recover_paint()
            except Exception as recovery_error:  # noqa: BLE001 - Qt paint boundary
                self._log_paint_failure(recovery_error)
            if not QRegion(self.rect()).subtracted(event.region()).isEmpty():
                self.update()  # Qt clipped this event to only part of the canvas.
        else:
            fresh = (
                self._drawn_revision != self.view.revision
                or self._drawn_clear_top != self.clear_top
            )
            self._drawn_revision = self.view.revision
            self._drawn_clear_top = self.clear_top
            if fresh:  # what's drawn changed: an open card's word, as it is now
                self.owner.follow_card()

    def _paint_frame(self, painter: QPainter) -> None:
        with spans.span("caption_window.paint"):
            trace.tracer().painted()  # what was put in a view shows now
            self._paint_panel(painter)
            self._paint_saved_marks(painter)
            self.hover_time_rect, self.hover_time_text = self.owner.paint_hover_time(
                painter, self.placed, self.ink
            )
            if self.owner.band_shown:
                self._paint_band(painter)
            elif self.owner.record_button.isChecked():
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(QColor("#ff5050"))
                painter.drawEllipse(4, 4, 10, 10)

    def _paint_saved_marks(self, painter: QPainter) -> None:
        """A saved caption's filled bookmark in the reserved trailing gutter,
        drawn at rest too (0.2.0 rows 3 and 88, 1017 §5); the hovered one's
        is the bar's own. Unsaved captions draw none."""
        self.owner.paint_saved_marks(painter, self.placed, self._saved)

    def _saved(self, line: Line) -> bool:
        return saved_key(line) in self.owner._saved_occurrences

    def _log_paint_failure(self, error: Exception) -> None:
        canvas = self.owner.canvas  # one limit for the window
        now = self.owner.clock()
        if now - canvas._last_paint_failure < PAINT_ERROR_LOG_INTERVAL_SEC.value:
            return
        canvas._last_paint_failure = now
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

    def _recover_paint(self) -> None:
        """Replace the failed frame with a clean panel and the drawable captions."""
        self.placed = []
        self.mark_rect = None
        self.shown = 0
        owner = self.owner
        with QPainter(self) as painter:
            painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_Source)
            painter.fillRect(self.rect(), Qt.GlobalColor.transparent)
            painter.setCompositionMode(
                QPainter.CompositionMode.CompositionMode_SourceOver
            )
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            try:
                self._panel(painter, 0, self.height())
            except Exception as error:  # noqa: BLE001 - keep drawing captions
                self._log_paint_failure(error)
            top = float(PAD)
            bottom = PAD + self._view_height()
            scroll = Scroll()
            # Leave room for the toolbar without retrying its paint.
            if owner.band_shown:
                top = max(top, band_bottom_y(owner.look.background) + 1.0)
            top = max(top, owner.notice_foot())
            scroll.anchor, scroll.sticky = (
                self.view.scroll.anchor,
                self.view.scroll.sticky,
            )
            height = max(0.0, bottom - top)
            painter.setClipRect(
                QRectF(0, top, self.width(), height), Qt.ClipOperation.IntersectClip
            )
            self.clear_top = top
            width = self._width()
            layouts: dict[int, LaidLine] = {}

            def measure(line: Line) -> float:
                if line.key in layouts:
                    return layouts[line.key].height
                try:
                    laid = self.engine.laid(line, width, self.view.text_size)
                except Exception as error:  # noqa: BLE001 - skip an undrawable caption
                    self._log_paint_failure(error)
                    return 0.0
                layouts[line.key] = laid
                return laid.height

            for item in scroll.placed(
                self.lines_in_view(), measure, height, self._gap()
            ):
                line = item.line
                laid = layouts.get(line.key)
                if laid is None:
                    continue
                at = QPointF(self._line_left(line, width), top + item.top)
                # Only copy a caption once all of its drawing has succeeded.
                picture = QPicture()
                try:
                    with QPainter(picture) as record:
                        record.setRenderHint(QPainter.RenderHint.TextAntialiasing)
                        self.engine.paint(record, line, laid, at, self.ink)
                except Exception as error:  # noqa: BLE001 - skip an undrawable caption
                    self._log_paint_failure(error)
                    continue
                painter.drawPicture(QPointF(), picture)
                self.placed.append(
                    (line, laid, QRectF(at.x(), at.y(), width, laid.height))
                )
            self.shown = len(self.placed)

    def _panel(self, painter: QPainter, top: float, bottom: float) -> None:
        """The panel behind the captions, drawn from its picture: the
        rounded, translucent rectangle is drawn once for its size, colour,
        edge and the screen's scale, and each paint copies it (polyglotic-hq
        406: Qt took 1.0 ms to draw a 900 x 460 one on CI's Linux runner and
        0.26 ms on Windows, every live update; copying it 0.05-0.07 ms)."""
        look = self.owner.look
        whole = self.owner.band_shown or self.owner.hovered
        color = QColor(look.background)
        color.setAlphaF(look.opacity)
        edge = shade(self.owner.bar, 46) if whole else None
        inner_left, inner_right = self.owner.inner_sides()
        left, right = self._sides()
        hit_tested = not self.owner.locked
        divider = shade(self.owner.bar, 38) if left else None
        width = self.width()
        area = QRectF(-left, top, width + left + right, bottom - top)
        insets = panel_insets(
            look.background, inner_left=inner_left, inner_right=inner_right
        )
        if insets.top:
            area.adjust(insets.left, insets.top, -insets.right, -insets.bottom)
        if look.background == LIGHT_PANEL:
            edge = QColor(LIGHT_EDGE)
            edge.setAlphaF(LIGHT_EDGE_ALPHA)
        if not copies_exactly(painter):
            # painted scaled (the UI lab's screen of windows) or recorded
            # (its design check reads the shapes): drawn there, as it was
            if hit_tested:  # every corner takes the mouse (398)
                painter.fillRect(self.rect(), HIT_TESTED)
            draw_panel(painter, area, color, edge, divider)
            return
        ratio = painter.device().devicePixelRatioF()
        height = max(self.height(), math.ceil(bottom))
        drawn = (
            width, height, top, bottom, ratio, color.rgba(),
            edge.rgba() if edge else None, left, right,
            divider.rgba() if divider else None, hit_tested,
        )  # fmt: skip
        kept = self._panel_kept
        if kept is None or kept[0] != drawn:
            if self.owner.host is not None and self.owner.host.dragging:
                # The next drag step has another size. Draw the three panels
                # straight onto the window instead of allocating three pixmaps.
                if hit_tested:
                    painter.fillRect(self.rect(), HIT_TESTED)
                draw_panel(painter, area, color, edge, divider)
                return
            picture = panel_picture(
                QSize(width, height),
                ratio,
                area,
                color,
                edge,
                divider,
                hit_tested,
            )
            kept = self._panel_kept = (drawn, picture)
        painter.drawPixmap(QPointF(0.0, 0.0), kept[1])

    def forget_panel(self) -> None:
        """The panel's picture let go (the window hidden): drawn again when
        it shows."""
        self._panel_kept = None

    def _sides(self) -> tuple[float, float]:
        """How far the panel runs on past the left and right edges: a joined
        window's column runs on under its neighbours, so only the window's
        outer corners are round."""
        inner_left, inner_right = self.owner.inner_sides()
        return (16.0 if inner_left else 0.0), (16.0 if inner_right else 0.0)

    def _measure_positions(
        self, *, buffer_above: int = 0
    ) -> tuple[list[Placed[Line]], dict[int, LaidLine]]:
        """Keep each layout used to measure the scroll so it can be drawn."""
        measured: dict[int, LaidLine] = {}
        lines = self.lines_in_view()

        def height(line: Line) -> float:
            if line.key not in measured:
                measured[line.key] = self._laid(line)
            return self._height(line, measured[line.key])

        placed = self.place_lines(lines, height)
        placed = self._hold_reading(placed, lines, height)
        if self.view.scroll.following and len(placed) == 1 and placed[-1].top < 0:
            view_height = self._view_height()
            newest = measured[placed[-1].line.key]
            at = placed[-1].top
            whole = {
                row.row.kind
                for row in newest.rows
                for n in range(row.layout.lineCount())
                if at + row.top + row.layout.lineAt(n).naturalTextRect().top() >= 0
                and at + row.top + row.layout.lineAt(n).naturalTextRect().bottom()
                <= view_height
            }
            sources = [
                row
                for row in newest.rows
                if row.row.kind is RowKind.ORIGINAL and row.layout.lineCount()
            ]
            if (
                sources
                and RowKind.ORIGINAL not in whole
                and RowKind.TRANSLATION in whole
            ):
                source = sources[-1]
                glyph = source.layout.lineAt(source.layout.lineCount() - 1)
                # Keep a full original at the top with room for its translation.
                top = -source.top - glyph.y()
                placed[-1] = Placed(placed[-1].line, top)
        if buffer_above > 0:
            placed = _scroll.with_buffer_above(
                placed, lines, height, self._gap(), buffer_above
            )
        return placed, measured

    def _arm_reading(self, now: float, until: float | None) -> None:
        if until is None:
            return
        ms = max(1, math.ceil((until - now) * 1000))
        if (
            not self._translation_expiry.isActive()
            or ms < self._translation_expiry.remainingTime()
        ):
            self._translation_expiry.start(ms)

    def _hold_reading(
        self,
        placed: list[Placed[Line]],
        lines: Sequence[Line],
        height: Callable[[Line], float],
    ) -> list[Placed[Line]]:
        """Hold an unread top line in view until 585 readers finish late/revised text."""
        returning = self._live_return.state() == QAbstractAnimation.State.Running
        if (
            not placed
            or not self.view.scroll.following
            or not self.owner.sliding
            or self.owner.band_shown
            or returning
        ):
            self._reading_hold_key = None
            return placed
        now = self.owner.clock()
        hold_key, until = self._reading.hold_target(
            lines, now, show_original=self.owner.look.show_original
        )
        edge = max(0.0, self.owner.notice_foot() - PAD)
        if hold_key is None or any(
            p.line.key == hold_key and p.top >= edge - 0.01 for p in placed
        ):
            self._reading_hold_key = None
            return placed
        start = bisect.bisect_left(lines, hold_key, key=lambda ln: ln.key)
        if start >= len(lines) or lines[start].key != hold_key:
            self._reading_hold_key = None
            return placed
        view_h, gap, y, held = self._view_height(), self._gap(), edge, []
        for line in lines[start:]:
            held.append(Placed(line, y))
            y += height(line) + gap
            if y >= view_h:
                break
        self._reading_hold_key = hold_key
        self._arm_reading(now, until)
        return held

    def _check_reading_release(self) -> bool:
        if (
            self._reading_hold_key is None
            or not self.view.scroll.following
            or not self.owner.sliding
        ):
            return False
        now = self.owner.clock()
        hold_key, until = self._reading.hold_target(
            self.lines_in_view(), now, show_original=self.owner.look.show_original
        )
        if hold_key != self._reading_hold_key:
            self._reading_hold_key = hold_key
            self.note_arrivals()
            return True
        self._arm_reading(now, until)
        return False

    def _forget_glide_page(self) -> None:
        self._glide_page_key = None
        self._glide_page = []
        self._wrap_copies.clear()

    def _list_positions(self) -> tuple[list[tuple[Line, LaidLine, float]], float]:
        self._check_reading_release()
        owner = self.owner
        returning = (
            self.view.scroll.following
            and self._live_return.state() == QAbstractAnimation.State.Running
        )
        travel = float(self._live_return.currentValue()) if returning else 0.0
        offset = self.glide.to(owner.clock()) if owner.sliding else 0.0
        stack = offset * self._stack_travel + travel
        signature = (
            self.view.revision,
            self.engine,
            self.width(),
            self.height(),
            self.view.text_size,
        )
        if travel or not offset or self._glide_page_key != signature:
            page = self._layout_page(stack)
            if owner.sliding:
                self.at_rest = self._rows_of(page)
            if offset:
                self._glide_page_key, self._glide_page = signature, page
            else:
                self._forget_glide_page()
        else:
            page = self._glide_page
        self._burst_pending = False
        self._rest_page = page
        self.shown = len(page)
        drawn = self._moved(page, offset)
        if travel:
            # Fresh arrivals still glide relative to the moving viewport.
            drawn = self._shift_rows(drawn, {}, travel, 1.0)
            page = self._shift_rows(page, {}, travel, 1.0)
        motion = offset or travel
        return self._reveal_wraps(drawn, page, moving=bool(motion)), motion

    def _paint_panel(self, painter: QPainter) -> None:
        view = self.view
        width = self._width()
        listening = self.owner.mark_showing
        # the whole panel, the size the learner set: one that hugged the text
        # grew as live text came, and in a joined window a quiet column had
        # none - one column bobbing beside the others (the user's "window
        # resizes / flickers", polyglotic-hq 272). A window with nothing to
        # show is faded out, panel and all (`views.caption_window.shows`).
        self._panel(painter, 0, self.height())
        asked = self.owner.notice_foot()
        foot = PAD + self._view_height()
        shown, offset = self._list_positions()
        # DECISIONS #379: clip naturally at top_edge/asked at rest and mid-glide.
        top_edge = float(band_height() + 1.0) if self.owner.band_shown else float(PAD)
        top = max(top_edge, asked)
        self.clear_top = top
        painter.save()
        painter.setClipRect(
            QRectF(0, top, self.width(), max(0.0, foot - top)),
            Qt.ClipOperation.IntersectClip,
        )
        self.placed = []
        whole = self._dirty.contains(QRectF(self.rect()))  # a part: its lines
        # B (F21, 253): the newest caption full, those before it a step back -
        # the preview line, newer still, full too; scrolled back, all full;
        # captions new for a while full too (284)
        assert self.ink.panel is not None
        older, older_translation = older_alphas(
            high_contrast(),
            view.scroll.following,
            (
                contrast_alpha(self.ink.original.name(), self.ink.panel, OLDER_ALPHA),
                contrast_alpha(
                    self.ink.translation.name(),
                    self.ink.panel,
                    OLDER_TRANSLATION_ALPHA,
                ),
            ),
        )
        lines = self.lines_in_view()
        # step by step (305): each caption's place back from the newest - by
        # place, so it changes only when a caption comes. Only the newest
        # OLDER_STEPS lines step back; everything older shares OLDER_STEPS.
        newest: int | None = None
        places: dict[int, int] = {}
        for line in reversed(lines):
            if line.provisional:
                continue
            back = len(places)
            if back == 0:
                newest = line.key
            places[line.key] = back
            if back + 1 >= OLDER_STEPS:
                break
        now = self.owner.clock()
        chosen = self.owner.held.selection
        self._held = held_words((ln for ln, _, _ in shown), chosen) if chosen else {}
        for line, laid, y in shown:
            if asked > top_edge and y < asked - 0.01:
                by_clause = {row.row.clause: y + row.top for row in reversed(laid.rows)}
                if not any(t >= asked - 0.01 for t in by_clause.values()):
                    continue  # keep captions clear below an active top notice banner
            if not any(
                y + row.top + row.layout.boundingRect().bottom() > top + 0.01
                for row in laid.rows
            ):
                continue  # DECISIONS #379: skip only once wholly above top clip edge
            at = QPointF(self._line_left(line, width), y)
            alpha = translation = 1.0
            if newest is not None and line.key < newest:
                new = newness(self.owner.age_of(line.key, now))
                new = max(new, by_place(places.get(line.key, OLDER_STEPS)))
                alpha = ink_between(older, new)
                translation = ink_between(older_translation, new) / alpha
            ink = self.ink
            if alpha < 1.0 or translation != 1.0:
                ink = replace(self.ink, alpha=alpha, translation_alpha=translation)
            correction = self.owner.correction_colour(line.key, now, ink.original)
            if correction is not None:  # a quiet correction (494)
                ink = replace(ink, correction=correction)
            height = self._height(line, laid)
            rect = QRectF(at.x(), at.y(), width, height)
            asked = whole or self._dirty.intersects(self._line_area(rect))
            if asked:  # else outside what this paint redraws: placed, not painted
                link_fades = self.owner.link_fades(line)
                highlighted = (
                    line.key in self._held
                    or line.key in self.said_now
                    or (self.hovered is not None and self.hovered.key == line.key)
                    or (self.selection is not None and self.selection.key == line.key)
                )
                part = height < laid.height - 0.01
                if part:
                    painter.save()
                    painter.setClipRect(
                        QRectF(0.0, y, float(self.width()), height),
                        Qt.ClipOperation.IntersectClip,
                    )
                self._paint_line_tint(painter, line, rect)
                if highlighted:
                    self._paint_marked(painter, line, laid, at)
                fades = None
                if offset and y < top + laid.height:
                    pairs: dict[int, tuple[float, float]] = {}
                    for row in laid.rows:
                        start = y + row.top
                        end = start + row.layout.boundingRect().height()
                        clause = row.row.clause
                        first, last = pairs.get(clause, (start, end))
                        pairs[clause] = min(first, start), max(last, end)
                    fades = {
                        clause: visible_ink(first, last, top)
                        for clause, (first, last) in pairs.items()
                    }
                if fades:
                    self.engine.paint(
                        painter,
                        line,
                        laid,
                        at,
                        ink,
                        self.marks,
                        pair_opacity=fades,
                        link_fades=link_fades,
                    )
                else:
                    self.engine.paint(
                        painter,
                        line,
                        laid,
                        at,
                        ink,
                        self.marks,
                        link_fades=link_fades,
                    )
                if part:
                    painter.restore()
            self.placed.append((line, laid, rect))
        painter.restore()
        self._pin_drawn()
        if not view.lines:
            self._paint_empty(painter)
        self.mark_rect = self._paint_mark(painter) if listening else None
        self._paint_locked(painter)
        if self.hovered_line is not None:
            self.owner._sync_line_actions()

    def _run_on(
        self, placed: list[Placed[Line]], offset: float, *, buffer_above: int = 0
    ) -> list[Placed[Line]]:
        """`placed` and the lines beyond it that show while the view is
        drawn `offset` px from its place: no empty band where it came from."""
        return _scroll.extend_run_on(
            placed, self.lines_in_view(), self._height,
            self._view_height(), self._gap(), offset, buffer_above=buffer_above,
        )  # fmt: skip

    def _moved(
        self, shown: list[tuple[Line, LaidLine, float]], offset: float
    ) -> list[tuple[Line, LaidLine, float]]:
        if not offset:
            return shown
        return self._shift_rows(shown, self._row_travel, self._stack_travel, offset)

    def _shift_rows(
        self, shown: Page, shifts: dict[RowKey, float], default: float, scale: float
    ) -> Page:
        if not shifts:
            return [(ln, laid, y + scale * default) for ln, laid, y in shown]
        moved = []
        for ln, laid, y in shown:
            first = default
            rows = []
            changed = False
            for i, row in enumerate(laid.rows):
                shares = [
                    shifts.get(_row_key(ln, row, n), default)
                    for n in range(row.layout.lineCount())
                ]
                share = shares[0] if shares else default
                if not i:
                    first = share
                if any(s != share for s in shares):
                    copy = self._wrap_copies.get(row.layout)
                    if copy is None:
                        copy = self._wrap_copies[row.layout] = moving_layout(row.layout)
                    row = move_wrapped_lines(
                        row, copy, [scale * (s - share) for s in shares]
                    )
                    changed = True
                if share != first:
                    row = replace(row, top=row.top + scale * (share - first))
                    changed = True
                rows.append(row)
            if changed:
                bottom = max(r.top + r.layout.boundingRect().bottom() for r in rows)
                laid = replace(
                    laid,
                    rows=tuple(rows),
                    height=max(laid.height, bottom),
                    link_paint=None,
                )
            moved.append((ln, laid, y + scale * first))
        return moved

    def _rows_of(self, shown: Page) -> dict[RowKey, float]:
        """Screen positions by caption, clause, side and visual line."""
        top = float(self.mapToGlobal(QPoint()).y())
        return {
            _row_key(line, row, n): top + y + row.top + row.layout.lineAt(n).y()
            for line, laid, y in shown
            for row in laid.rows
            for n in range(row.layout.lineCount())
        }

    def _follow_words(self, page: Page) -> None:
        """Carry bounds across visual rows when a revision moves surviving words."""
        prior = self._prior_layouts
        self._prior_layouts = {line.key: (line, laid) for line, laid, _ in page}
        for line, laid, _ in page:
            old = prior.get(line.key)
            if old is not None and old[0] is line:
                continue
            parents = self._row_parents.get((line.source, line.caption_id), ())
            old_rows = [old] if old else []
            if parents:
                old_rows = [
                    item
                    for key, item in prior.items()
                    if key == line.key or key in parents
                ]
            if not old_rows:
                continue
            for translation in (False, True):
                text, keys = _row_letters(line, laid, translation)
                earlier = [
                    _row_letters(ln, shape, translation) for ln, shape in old_rows
                ]
                before = "".join(part for part, _ in earlier)
                sources = [key for _, part in earlier for key in part]
                if not text or not before or (text == before and sources == keys):
                    continue
                for source, dest in moved_characters(before, sources, text, keys):
                    if source in self._pinned:
                        self._crossed.setdefault(dest, set()).add(source)

    def _place_rows(self, page: Page) -> Page:
        owner = self.owner
        anchor = self.view.scroll.anchor
        viewport = (
            owner.size(),
            owner.pos(),
            self.view.text_size,
            owner.choices.translation_size,
            self.engine.style.language_sizes,
            anchor,
            self.engine.style.flow,
        )
        if viewport != self._viewport:
            self._viewport = viewport
            self._prior_layouts.clear()
            self._pinned = {}
            self._reading_page = None
            self._vacated_top = None
        self._crossed = {}
        if anchor is not None:
            if self._reading_page is None:
                self._reading_page = page
            return self._reading_page.copy()
        raw = self._rows_of(page)
        self._follow_words(page)
        if not raw:
            if self._pinned:
                self._vacated_top = min(self._pinned.values())
            self._pinned = {}
            return page
        if self._vacated_top is not None:
            self._pinned[min(raw, key=raw.__getitem__)] = self._vacated_top
            self._vacated_top = None
        ceilings = self._pinned.copy() if self._crossed else self._pinned
        for dest, sources in self._crossed.items():
            ceiling = min(
                ceilings.get(dest, math.inf), *(self._pinned[k] for k in sources)
            )
            ceilings[dest] = self._pinned[dest] = ceiling
        # Keep the ceilings of rows already drawn after a shrink. Next rows use
        # vacated space before lifting surviving rows, while an unreached glide
        # target never pins rows above the foot.
        placed = row_tops(raw, ceilings)
        if placed is raw:
            return page
        shifts = {k: placed[k] - y for k, y in raw.items()}
        return self._shift_rows(page, shifts, 0.0, 1.0)

    def _pin_drawn(self) -> None:
        """Pin each painted row at the highest screen y it has actually reached."""
        if (
            self.view.scroll.anchor is not None
            or self._live_return.state() == QAbstractAnimation.State.Running
        ):
            return
        live_keys = {
            _row_key(line, row, n)
            for line, laid, _ in self._rest_page
            for row in laid.rows
            for n in range(row.layout.lineCount())
        }
        pinned = {k: y for k, y in self._pinned.items() if k in live_keys}
        top = float(self.mapToGlobal(QPoint()).y())
        clear = self.clear_top
        bottom = float(self.height())
        for line, laid, rect in self.placed:
            y = rect.y()
            for row in laid.rows:
                if getattr(row, "opacity", 1.0) <= 0.0:
                    continue
                for n in range(row.layout.lineCount()):
                    text_line = row.layout.lineAt(n)
                    local_y = y + row.top + text_line.y()
                    if local_y + text_line.height() > clear and local_y < bottom:
                        key = _row_key(line, row, n)
                        screen_y = top + local_y
                        pinned[key] = min(pinned.get(key, screen_y), screen_y)
        self._pinned = pinned
        foot = PAD + self._view_height()
        readable: dict[ReadKey, list[str]] = {}
        for line, laid, rect in self.placed:
            for row in laid.rows:
                if getattr(row, "opacity", 1.0) <= 0.5 or not row.layout.lineCount():
                    continue
                box = row.layout.boundingRect()
                mid = rect.y() + row.top + (box.top() + box.bottom()) / 2.0
                if clear - 2.0 <= mid <= foot + 2.0:
                    readable.setdefault(
                        (line.key, row.row.clause, row.row.kind), []
                    ).append(row.row.text)
        self._reading.step(
            self.owner.clock(),
            show_original=self.owner.look.show_original,
            visible={k: "".join(v) for k, v in readable.items()},
        )

    def _reveal_wraps(self, page: Page, rest: Page, *, moving: bool) -> Page:
        """A new row waits at its destination until the rows in its place,
        or still to pass through it on their way to `rest`, have cleared.
        Rows join top-down (1950): a row waits only while no row that came
        with it or after it shows below it, every new row after it waits
        with it. When an ongoing glide falls behind, it accelerates to
        clear the older ink so new rows can show in order. A row the last
        paint drew is never hidden."""
        waiting = self._wrap_fades
        painted, self._painted_at = self._painted_at, self.owner.clock()
        if not waiting:
            self._held_since.clear()
            self._drew = page
            self.glide.hurry(self._painted_at, on=False)
            return page

        def bounds(row: LaidRow, y: float) -> QRectF:
            box = QRectF()
            for n in range(row.layout.lineCount()):
                box = box.united(row.layout.lineAt(n).naturalTextRect())
            for readings, font in (
                (row.above, row.above_font),
                (row.below, row.below_font),
            ):
                if font is not None:
                    for mark in readings:
                        ink = QFontMetricsF(mark.font or font).tightBoundingRect(
                            mark.text
                        )
                        box = box.united(ink.translated(mark.x, mark.y))
            return box.translated(0, y + row.top)

        occupied = [
            bounds(row, y).united(bounds(still, at))
            for (line, laid, y), (_, kept, at) in zip(page, rest, strict=True)
            for row, still in zip(laid.rows, kept.rows, strict=True)
            if _row_key(line, row) not in waiting
        ]
        now = self.owner.clock()
        most = WRAP_WAIT_MOST_SEC.value
        born = self._row_born
        held = self._held_since

        drew = {
            _row_key(line, row) for line, laid, _ in self._drew for row in laid.rows
        }

        def can_wait(key: RowKey) -> bool:  # not drawn yet
            if key in drew:  # a drawn row is never hidden again
                return False
            if key in waiting:
                since = waiting[key]
                new = since is None or since == UNLESS_COVERED
            else:  # one rising into place: held with the row above it
                new = key in held or born.get(key, -math.inf) > painted
            return new

        foot = PAD + self._view_height()
        order = sorted(  # reading order: where they rest, across the captions
            (
                (at + still.top, n, i, _row_key(line, row), y + row.top)
                for n, ((line, laid, y), (_, kept, at)) in enumerate(
                    zip(page, rest, strict=True)
                )
                for i, (row, still) in enumerate(zip(laid.rows, kept.rows, strict=True))
            ),
            key=lambda entry: entry[0],
        )
        # The newest arrival drawn in view below each row: no row waits once
        # one that came with it or after it shows beneath it. Those not drawn
        # yet wait with it instead; one that was there before it came can't
        # be taken away (a blink), and the new row isn't drawn over what
        # still passes its place (984).
        newest_below = []
        newest = -math.inf
        for _, _, _, key, top in reversed(order):
            newest_below.append(newest)
            if top < foot and not can_wait(key):
                newest = max(newest, born.get(key, -math.inf))
        newest_below.reverse()
        still: dict[RowKey, float] = {}
        changed: dict[tuple[int, int], LaidRow | None] = {}
        holding = False  # a row above waits: every new row after it waits too
        for (_, n, i, key, _), newer in zip(order, newest_below, strict=True):
            if key not in waiting:
                if holding and can_wait(key) and newer < born.get(key, -math.inf):
                    still[key] = held.get(key, now)
                    changed[n, i] = None
                continue
            since = waiting[key]
            row = page[n][1].rows[i]
            box = bounds(row, page[n][2])
            covered = moving and any(box.intersects(o) for o in occupied)
            if (
                (holding or covered)
                and can_wait(key)
                and newer < born.get(key, -math.inf)
            ):
                waiting[key] = None
                still[key] = held.get(key, now)
                changed[n, i] = None
                holding = True
                continue
            if since is None or (covered and since == UNLESS_COVERED):
                since = waiting[key] = now  # fades in where it stays
            share = (now - since) / COVER_FADE_SEC
            if share < 1:
                changed[n, i] = replace(row, opacity=ease_out(share))
            else:
                del waiting[key]
            occupied.append(box)
        self._held_since = still
        oldest = min(still.values(), default=now)
        pressed = now - oldest >= most
        finish_by = None
        if (
            pressed
            and self.view.scroll.following
            and self._live_return.state() != QAbstractAnimation.State.Running
        ):
            deadline = oldest + LIVE_ROW_CLEAR_SEC.value - FRAME_MS / 1000
            remaining = abs(self.glide.px) / GLIDE_FASTEST.value
            if self.glide.catching_up or now + remaining > deadline:
                finish_by = deadline
        self.glide.hurry(now, on=pressed, finish_by=finish_by)
        result = []
        for n, (line, laid, y) in enumerate(page):
            rows = [changed.get((n, i), row) for i, row in enumerate(laid.rows)]
            kept = tuple(row for row in rows if row is not None)
            if len(kept) != len(laid.rows) or any(r.opacity < 1 for r in kept):
                laid = replace(laid, rows=kept, link_paint=None)
            result.append((line, laid, y))
        for key in [k for k, since in waiting.items() if since == UNLESS_COVERED]:
            del waiting[key]  # a later line of a wrapped row: drawn with its row
        self._drew = result
        return result

    def scroll_by(self, dy: float) -> None:
        if dy:
            self._scroll_view_by(dy)
            self.view.scroll.sticky = not self.view.scroll.following

    def note_replacements(self, update: CaptionUpdate) -> None:
        """Relate a replacing caption to the visible rows it carries forwards."""
        # CaptionGroups projects server continuations into these same replacements.
        visible = {(ln.source, ln.caption_id): ln.key for ln in self.view.lines}
        self._row_parents = {k: v for k, v in self._row_parents.items() if k in visible}
        self._row_parents[update.source_id, update.caption_id] = tuple(
            visible[k]
            for cid in update.replaces
            if (k := (update.source_id, cid)) in visible
        )

    def note_arrivals(self) -> None:
        """Measure rest positions once per content change. Paints reuse those layouts."""
        self._forget_glide_page()
        keys = {line.key for line in self.lines_in_view()}
        known, self._known = self._known, keys
        now = self.owner.clock()
        self._reading.note_lines(self.lines_in_view(), now, initial=known is None)
        if known is None:
            return  # the captions it opens with are there
        new = keys - known
        if not self.owner.sliding:
            self._wrap_fades.clear()
            self.glide.stop()
            self.at_rest = {}  # what shows next isn't measured from this
            return
        left = self.glide.to(now)
        rest = self.rest_rows(left)
        before, self.at_rest = self.at_rest, rest
        # How far the oldest common row rose to make room for the new text.
        kept = rest.keys() & before.keys()
        risen = before[min(kept)] - rest[min(kept)] if kept else 0.0
        if math.isclose(risen, 0.0, abs_tol=1e-9):
            risen = 0.0  # rounding a shared screen coordinate cannot start a spring
        self._wrap_fades = {k: t for k, t in self._wrap_fades.items() if k in rest}
        born = self._row_born
        self._row_born = {
            k: born.get(k, -math.inf if k in before else now) for k in rest
        }
        if not rest:
            self.glide.stop()
            return
        if not before and not known and new:
            foot = self.mapToGlobal(QPoint(0, PAD)).y() + self._view_height()
            risen = max(0.0, foot - min(rest.values()))
        if before and not kept and new:
            # The incoming captions displaced the entire resting page.
            self._settle_burst()
            return
        anchor_share = (
            self._row_travel.get(min(kept), self._stack_travel)
            if kept
            else self._stack_travel
        )
        stack = max(0.0, left * anchor_share + risen)
        if stack > self.height() or self._burst_pending:
            self._settle_burst()
            return
        gap = ENTRY_GAP_PX.value * self.view.text_size
        travel = {}
        entry_stack = stack
        for row, top in rest.items():
            if row in before:
                travel[row] = max(
                    0.0,
                    before[row]
                    - top
                    + left * self._row_travel.get(row, self._stack_travel),
                )
                # A shrink can leave different travel on the pinned rows.
                # The incoming caption follows the last retained row's travel.
                entry_stack = max(stack, travel[row])
            elif row[1][1] and row[0] not in new and not self.engine.style.paired_lines:
                # A grouped overflow enters at its final position after the lift.
                self._wrap_fades[row] = None
                travel[row] = 0.0
            else:
                # A row first seen in an existing caption gets the same gap as
                # a new caption. A translation filling reserved room stays put.
                start = entry_stack if row[0] in new else stack
                travel[row] = start + (
                    gap if risen > 0 or row[0] in new or row[1][1] > 0 else 0.0
                )
        on_its_source = set()
        for row, sources in self._crossed.items():
            for source in sources & before.keys():
                ceiling = before[source] + left * self._row_travel.get(
                    source, self._stack_travel
                )
                lowest = max(0.0, ceiling - rest[row])
                if lowest < travel[row]:
                    travel[row] = lowest
                    if source in rest:  # it would start where that row still is
                        on_its_source.add(row)
        for row in rest.keys() - before.keys() - self._wrap_fades.keys():
            if row in on_its_source or math.isclose(travel[row], 0.0, abs_tol=1e-9):
                # A new row that doesn't rise into place (a caption's new part,
                # words carried to a new line) waits where it stays (984).
                self._wrap_fades[row] = UNLESS_COVERED
                travel[row] = 0.0
        if (
            not risen
            and all(before[row] == rest[row] for row in kept)
            and not rest.keys() - before.keys()
        ):
            return
        distance = max((stack, *travel.values()))
        if not distance:
            self.glide.stop()
            self._row_travel.clear()
            self._stack_travel = 1.0
            return
        self._stack_travel = stack / distance
        self._row_travel = {
            # Subtracting separate screen coordinates can leave round-off
            # on rows that move together. Reuse their shaped layout and links.
            row: px / distance
            for row, px in travel.items()
            if not math.isclose(px, stack, abs_tol=1e-9)
        }
        # QTextLine stores independently moved wraps in 1/64 px steps. Their
        # painted displacement can gain one such step between animation frames.
        rounding_speed = (1 / 64) / (FRAME_MS / 1000) if self._row_travel else 0.0
        self.glide.push(now, distance - left, rounding_speed=rounding_speed)

    def _settle_burst(self) -> None:
        if not self._burst_pending:
            self.bursts += 1
        self._burst_pending = True
        self._wrap_fades.clear()
        self.glide.stop()
        self._row_travel.clear()
        self._stack_travel = 1.0

    @property
    def arriving(self) -> bool:
        """A caption still sliding into place: the frame timer keeps going."""
        if not self.owner.sliding:
            self.glide.stop()
            self._wrap_fades.clear()
        return self.glide.moving(self.owner.clock()) or bool(self._wrap_fades)

    def finish_glide(self) -> None:
        """Land a sliding caption without holding later caption arrivals."""
        self._live_return.stop()
        if self.glide.moving(self.owner.clock()):
            self.glide.stop()
            self._row_travel.clear()
            self.update()

    def update_arrival_frame(self) -> bool:
        """Schedule the active frame, including one last frame after the glide."""
        self._check_reading_release()
        arriving = self.arriving
        if arriving or self._slid:  # a new caption sliding in: a frame each tick -
            # and one more once it's at rest: the last frame painted may be a
            # slow paint's before the end, with the newest rows still below
            # the clip (the user's "translation cut off at the bottom", 272)
            if self.placed:
                y = max(
                    0,
                    math.floor(
                        min(r.top() for _, _, r in self.placed)
                        - abs(self.glide.px)
                        - PAD
                    ),
                )
                self.update(0, y, self.width(), self.height() - y)
            else:
                self.update()
        self._slid = arriving
        return arriving

    def rest_rows(self, left: float | None = None) -> dict[RowKey, float]:
        """Where each row in view sits at rest now - every row's top on the
        screen - for an arrival to measure how far the text rose since the
        last paint (`at_rest`)."""
        return self._rows_of(self._layout_page(0.0, arrival_left=left))

    def _layout_page(self, offset: float, *, arrival_left: float | None = None) -> Page:
        buffer_above = TOP_BUFFER_CAPTIONS.value
        placed, measured = self._measure_positions(buffer_above=buffer_above)
        if arrival_left is not None and placed and self.at_rest:
            page = self._page_of(placed, measured)
            offset = run_on_stack(
                self._rows_of(page),
                self.at_rest,
                arrival_left,
                self._row_travel,
                self._stack_travel,
            )
            if not 0.0 < offset <= self.height():
                return self._place_rows(page)
        if offset and placed:
            placed = self._run_on(placed, offset, buffer_above=buffer_above)
        return self._place_rows(self._page_of(placed, measured))

    def _page_of(
        self, placed: list[Placed[Line]], measured: dict[int, LaidLine]
    ) -> Page:
        """Draw positions and the layouts already measured, including run-on rows."""
        return [
            (
                item.line,
                measured.get(item.line.key) or self._laid(item.line),
                PAD + item.top,
            )
            for item in placed
        ]

    def _line_area(self, rect: QRectF) -> QRectF:
        return rect.adjusted(
            -rect.left(), AROUND[1], self.width() - rect.right(), AROUND[3]
        )

    def _block_rect(self, rect: QRectF) -> QRectF:
        """The soft hover highlight rectangle around a caption block."""
        left = max(2.0, PAD - HOVER_BLOCK_PAD_X)
        return QRectF(
            left,
            rect.top() - HOVER_BLOCK_PAD_Y,
            max(0.0, self.width() - 2 * left),
            rect.height() + 2.0 * HOVER_BLOCK_PAD_Y,
        )

    def _paint_line_tint(self, painter: QPainter, line: Line, rect: QRectF) -> None:
        """Keep saved captions tinted after the pointer moves away."""
        hovered = self.hovered_line == line.key and not self.owner.locked
        look = self.owner.look
        if look.text_opacity > look.opacity:
            # The panel has already been composited once. Top up only the
            # caption block, leaving the video visible through empty space.
            backing = QColor(look.background)
            backing.setAlphaF((look.text_opacity - look.opacity) / (1 - look.opacity))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(backing)
            painter.drawRoundedRect(self._block_rect(rect), MARK_RADIUS, MARK_RADIUS)
        if not hovered and not self._saved(line):
            return
        alpha = round(
            255 * CAPTION_HOVER_ALPHA.value * self.owner.look.opacity
        )  # constant: 8-bit alpha scale
        if alpha <= 0:
            return
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(
            QColor(LIGHT_SAVED)
            if look.background == LIGHT_PANEL
            else shade(self.owner.bar, alpha)
        )
        painter.drawRoundedRect(self._block_rect(rect), MARK_RADIUS, MARK_RADIUS)

    def _paint_marked(
        self, painter: QPainter, line: Line, laid: LaidLine, at: QPointF
    ) -> None:
        """Behind the words selected (`CaptionWindow.held`), the hovered
        word and a phrase being dragged out: a soft highlight - under the
        text, so its word links and marks still show; and the hovered
        word's word links - it and its counterpart in the link's colour
        (links "On hover", and on hover with Colours or Arrows)."""
        painter.setPen(Qt.PenStyle.NoPen)
        light = self.owner.look.background == LIGHT_PANEL
        selected = QColor(LIGHT_SAVED) if light else SELECTED
        painter.setBrush(selected)
        for box in word_rects(laid, self._held.get(line.key, ())):
            painter.drawRoundedRect(box.translated(at), 6, 6)
        painter.setBrush(QColor(LIGHT_PLAYING) if light else SAID_NOW)
        for box in word_rects(laid, self.said_now.get(line.key, ())):
            painter.drawRoundedRect(box.translated(at), 6, 6)
        hovered_tint = (
            QColor(LIGHT_PLAYING) if light else shade(self.owner.bar, HOVERED.alpha())
        )
        for marked, color in ((self.hovered, hovered_tint), (self.selection, selected)):
            if marked is not None and marked.key == line.key:
                self._fill(painter, laid, at, marked, color)
        hovered = self.hovered
        look = self.owner.look
        if (
            hovered is None
            or hovered.key != line.key
            or shown_links(look) is WordLinks.OFF
        ):
            return
        hidden = self.owner.marks.hidden_links(line)
        for partner, link in linked_with(line, hovered):
            if (line.rows[partner.row].clause, link) in hidden:
                continue
            tint = QColor(link_colour(self.owner.marks.panel, link, line.key))
            tint.setAlphaF(0.4)
            self._fill(painter, laid, at, partner, hovered_tint if light else tint)

    @staticmethod
    def _fill(
        painter: QPainter, laid: LaidLine, at: QPointF, marked: Marked, color: QColor
    ) -> None:
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(color)
        for row in laid.rows:
            if row.index != marked.row:
                continue
            for rect in row.rectangles(marked.start, marked.end):
                box = rect.translated(at.x(), at.y() + row.top).adjusted(-3, 0, 3, 0)
                if row.above:  # its pinyin with it (369)
                    box.setTop(box.top() - row.band)
                painter.drawRoundedRect(box, MARK_RADIUS, MARK_RADIUS)

    # -- words under the mouse -----------------------------------------------------------

    def line_area(self, key: int) -> QRect | None:
        """Where line `key` was last drawn, with what's drawn just around its
        rows (a hovered word's highlight, dots under a row): what a change
        to that line alone repaints. None if it wasn't drawn."""
        for line, _, rect in self._all_placed():
            if line.key == key:
                area = self._line_area(rect)
                bar = self.owner._line_actions_rect(line, rect).translated(-self.pos())
                return area.united(QRectF(bar)).toAlignedRect()
        return None

    def link_area(
        self, key: int, links: Collection[tuple[int, int]] | None = None
    ) -> QRect | None:
        """The smallest practical repaint containing a line's linked words.

        It also spans the gap between linked rows, which contains an arrow.
        Unlinked words on either side are deliberately excluded.
        """
        for line, laid, placed in self._all_placed():
            if line.key != key:
                continue
            area = QRectF()
            first = True
            if self.marks is None:
                return None
            for row in laid.rows:
                linked = (
                    (start, end)
                    for start, end, mark in self.marks(line, row.index)
                    if mark.hasProperty(LINK_MARK)
                    and (
                        links is None
                        or (row.row.clause, int(mark.property(LINK_MARK))) in links
                    )
                )
                for start, end in linked:
                    for word in row.rectangles(start, end):
                        word.translate(placed.left(), placed.top() + row.top)
                        area = word if first else area.united(word)
                        first = False
            if first:
                return None
            # Curves and underlines can extend outside the glyph boxes.
            return area.adjusted(-4.0, -6.0, 4.0, 6.0).toAlignedRect()
        return None

    def hit(self, pos: QPointF) -> CharacterHit | None:
        """The character under `pos`: its line, row, the row's top left
        (in the canvas) and its index in the row's text - or None."""
        if pos.y() < self.clear_top:
            return None  # under the band: not drawn
        # Run-on captions can share a line pair. Keep looking in the next
        # eligible caption if the first one did not paint a character here.
        return painted_char_under(
            (
                (line, laid, rect.topLeft())
                for line, laid, rect in self._all_placed()
                if rect.top() <= pos.y() < rect.bottom()
            ),
            pos,
        )

    def shown_row(
        self, key: int, index: int, span: tuple[int, int] | None = None
    ) -> tuple[Line, LaidRow, QPointF] | None:
        """The drawn fragment of the row and span, with its top left."""
        return painted_row(
            (
                (line, laid, rect.topLeft())
                for line, laid, rect in self._all_placed()
                if line.key == key
            ),
            index,
            span,
        )

    def row_of(self, key: int, clause: int, side: RowKind) -> LaidRow | None:
        """The drawn row of line `key` showing `clause` on `side`."""
        for line, laid, _ in self._all_placed():
            if line.key == key:
                for row in laid.rows:
                    if (row.row.clause, row.row.kind) == (clause, side):
                        return row
        return None

    def char_at(self, row: LaidRow, origin: QPointF, pos: QPointF) -> int:
        """The character of `row` nearest `pos` - a drag needn't stay on it."""
        layout = row.layout
        lines = [layout.lineAt(i) for i in range(layout.lineCount())]
        if not lines:
            return 0
        text_line = next(
            (li for li in lines if pos.y() < origin.y() + li.y() + li.height()),
            lines[-1],
        )
        index = text_line.xToCursor(
            pos.x() - origin.x(), QTextLine.CursorPosition.CursorOnCharacter
        )
        return min(row.source_index(index), row.start + max(0, len(row.row.text) - 1))

    def _paint_band(self, painter: QPainter) -> None:
        """The hover band's panel, over the top of the captions - captions clip
        below `band_height() + 1.0` (DECISIONS #379); the panel shows through."""
        color = QColor(self.owner.look.background)
        color.setAlphaF(band_alpha(self.owner.look.background, self.owner.look.opacity))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(color)
        inner_left, inner_right = self.owner.inner_sides()
        left, right = self._sides()
        insets = panel_insets(
            self.owner.look.background,
            inner_left=inner_left,
            inner_right=inner_right,
        )
        painter.drawRoundedRect(
            QRectF(
                insets.left + 1 - left,
                insets.top + 1,
                max(0.0, self.width() - 2 - insets.left - insets.right + left + right),
                band_height(),
            ),
            PANEL_RADIUS - 1,
            PANEL_RADIUS - 1,
        )

    def _paint_empty(self, painter: QPainter) -> None:
        """With nothing to read yet: "Waiting for audio…" ("Listening…" once
        speech is heard) and whose captions will appear - from the moment its
        app is chosen until its first captions (polyglotic-hq 272), in the
        window's own colour (`whose_captions`)."""
        look = self.owner.look
        waiting = QColor(readable_on(look.original, look.background, LABEL_CONTRAST))
        whose = QColor(waiting)
        whose.setAlphaF(0.75)
        font = QFont(self.font())
        font.setPixelSize(style.px(15))
        font.setWeight(QFont.Weight.DemiBold)
        small = QFont(self.font())
        small.setPixelSize(style.px(13))
        width = self.width() - 2 * PAD
        text = self.owner.capture_message
        if text and not self.owner.mark_showing:
            layout = QTextLayout(text, small)
            option = QTextOption(Qt.AlignmentFlag.AlignHCenter)
            option.setWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
            layout.setTextOption(option)
            layout.beginLayout()
            height = 0.0
            while (line := layout.createLine()).isValid():
                line.setLineWidth(max(1, width))
                line.setPosition(QPointF(0, height))
                height += line.height()
            layout.endLayout()
            at = QPointF(PAD, max(0.0, (self.height() - height) / 2))
            painter.save()
            if look.opacity < minimum_panel_opacity(
                look.background, waiting.name(), waiting.name(), AA_TEXT
            ):
                draw_text_edge(painter, layout, at, waiting, TextEdge.OUTLINE)
            painter.setPen(waiting)
            layout.draw(painter, at)
            painter.restore()
            return
        middle = self.height() / 2
        tall = QFontMetrics(font).height()
        heading = (
            _tr("Listening…") if self.owner.mark_showing else _tr("Waiting for audio…")
        )
        subtitle = whose_captions(self.owner.source, self.owner.label.name)
        painter.save()
        if look.opacity < minimum_panel_opacity(
            look.background, waiting.name(), whose.name(), AA_TEXT
        ):
            whose.setAlphaF(1.0)
            option = QTextOption(Qt.AlignmentFlag.AlignHCenter)
            for text, face, colour, top in (
                (heading, font, waiting, middle - tall),
                (subtitle, small, whose, middle + 2),
            ):
                layout = QTextLayout(text, face)
                layout.setTextOption(option)
                layout.beginLayout()
                line = layout.createLine()
                if line.isValid():
                    line.setLineWidth(width)
                    line.setPosition(QPointF(0.0, 0.0))
                layout.endLayout()
                at = QPointF(PAD, top)
                draw_text_edge(painter, layout, at, colour, TextEdge.OUTLINE)
                painter.setPen(colour)
                layout.draw(painter, at)
        else:
            painter.setPen(waiting)
            painter.setFont(font)
            painter.drawText(
                QRectF(PAD, middle - tall, width, tall),
                Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignBottom,
                heading,
            )
            painter.setPen(whose)
            painter.setFont(small)
            painter.drawText(
                QRectF(PAD, middle + 2, width, tall),
                Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop,
                subtitle,
            )
        painter.restore()

    def _paint_mark(self, painter: QPainter) -> QRect:
        """The listening mark under the newest caption, as the Lab says
        (`paint_loading`, 284). In the window's original colour."""
        scale = min(self.view.text_size, 1.6)
        thick = MARK_THICK * scale
        still = self._motion_reduced()
        return paint_loading(
            painter,
            QPointF(PAD + 3, self.height() - PAD / 2 - thick / 2 - 1),
            scale,
            QColor(self.owner.look.original),
            None if still else time.monotonic(),
            light=self.owner.look.background == LIGHT_PANEL,
        )

    def _locked_parts(self) -> tuple[QRectF, QRectF, QFont] | None:
        """Locked: where its corner's lock and hotkey go (the hotkey's
        empty without one) and the hotkey's font - the joined window's last
        column only; None otherwise."""
        owner = self.owner
        host = owner.host
        if not owner.locked or (host is not None and host.columns[-1:] != [owner]):
            return None
        font = QFont(self.font())
        font.setPixelSize(style.px(12))
        keys = owner.unlock_keys
        width = QFontMetrics(font).horizontalAdvance(keys) if keys else 0
        side = style.px(GLYPH_PX)
        gap = 4 if keys else 0
        right = self.width() - PAD
        middle = self.height() - PAD / 2
        lock = QRectF(right - width - gap - side, middle - side / 2, side, side)
        return lock, QRectF(right - width, middle - side, width, 2 * side), font

    def lock_spot(self) -> QRect | None:
        """Where resting the mouse offers Unlock: the corner's lock and
        hotkey, with room around them, out to the window's corner (398)."""
        parts = self._locked_parts()
        if parts is None:
            return None
        lock, keys, _ = parts
        spot = lock.united(keys) if keys.width() else QRectF(lock)
        spot.adjust(-LOCK_SPOT_AROUND, -LOCK_SPOT_AROUND, 0, 0)
        spot.setRight(self.width())
        spot.setBottom(self.height())
        return spot.toAlignedRect() & self.rect()

    def _paint_locked(self, painter: QPainter) -> None:
        """Locked: a lock and the hotkey that unlocks, in the bottom
        right corner, in the padding under the captions (F10, 249) - the
        joined window's last column only."""
        parts = self._locked_parts()
        if parts is None:
            return
        lock, at, font = parts
        owner = self.owner
        color = QColor(owner.bar.text)
        if owner.look.background == LIGHT_PANEL:
            hint = QRectF(lock)
            hint.setRight(at.right())
            _back_cue(painter, hint.adjusted(-MARK_RADIUS, -1, MARK_RADIUS, 1))
        else:
            color.setAlphaF(LOCKED_ALPHA)
        paint(painter, Glyph.LOCK, lock, color)
        keys = owner.unlock_keys
        if keys:
            painter.setPen(color)
            painter.setFont(font)
            painter.drawText(
                at, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight, keys
            )


def linked_with(line: Line, marked: Marked) -> list[tuple[Marked, int]]:
    """The word links touching `marked`: each linked word, on its row and
    the other row of its clause, with its link's number."""
    if marked.row >= len(line.rows):
        return []
    row = line.rows[marked.row]
    numbers = {
        w.link for w in row.links if w.start < marked.end and marked.start < w.end
    }
    if not numbers:
        return []
    return [
        (Marked(marked.key, index, w.start, w.end), w.link)
        for index, other in enumerate(line.rows)
        if other.clause == row.clause
        for w in other.links
        if w.link in numbers
    ]


BAR_CONTRAST = 4.5
"""Use text contrast for the bar so icons stay legible over translucent panels (272)."""

LIGHT_DANGER = "#b42318"
"""High-contrast crimson for Stop on light panels (MARGIN.light.DANGER)."""
DARK_DANGER = "#ff5050"
"""Recording Stop red on dark panels."""


@dataclass(frozen=True, slots=True)
class BarInk:
    """The colours of a window's own chrome on its panel - the top bar's
    words and icons, the hover behind its buttons and the locked corner -
    following the panel's colour (`bar_ink`)."""

    text: str
    dim: str
    disabled: str
    accent: str
    shade: str
    """"r,g,b" of what lightens or darkens a button under the mouse:
    white on a dark panel, black on a light one."""
    danger: str = DARK_DANGER
    light: bool = False


@lru_cache(maxsize=64)
def bar_ink(background: str) -> BarInk:
    """The chrome's colours on a panel of `background` ("#rrggbb"): the
    usual light ones on a dark panel, darkened until readable on a light
    one."""
    light = contrast("#000000", background) > contrast("#ffffff", background)
    return BarInk(
        text=LIGHT_ICON
        if background == LIGHT_PANEL
        else readable_on(TEXT, background, BAR_CONTRAST),
        dim=readable_on(TEXT_DIM, background, BAR_CONTRAST),
        disabled=readable_on(TEXT_DIM, background, 3.0),
        accent=readable_on(ACCENT, background, BAR_CONTRAST if light else 3.0),
        shade="0,0,0" if light else "255,255,255",
        danger=readable_on(
            LIGHT_DANGER if light else DARK_DANGER, background, BAR_CONTRAST
        ),
        light=light,
    )


@lru_cache(maxsize=256)
def band_alpha(background: str, panel_opacity: float) -> float:
    """Opacity for the controls alone over the learner's chosen panel."""
    ink = bar_ink(background)
    required = max(
        minimum_panel_opacity(background, ink.text, ink.dim, BAR_CONTRAST),
        minimum_panel_opacity(background, ink.accent, ink.disabled, 3.0),
        minimum_panel_opacity(background, ink.danger, ink.text, BAR_CONTRAST),
    )
    if panel_opacity >= required:
        return BAND_ALPHA
    # Combined alpha = panel + band * (1 - panel).
    return max(BAND_ALPHA, (required - panel_opacity) / (1 - panel_opacity))


def shade(ink: BarInk, alpha: int) -> QColor:
    """What lightens or darkens on the panel at `alpha` (0-255): white on a
    dark panel, black on a light one (`BarInk.shade`) - a hovered word, the
    hovered window's edge, a joined window's dividers."""
    red, green, blue = (int(c) for c in ink.shade.split(","))
    return QColor(red, green, blue, alpha)


PANEL_RADIUS = 12  # logical px, shared with its shadow
LIGHT_EDGE = "#141820"
LIGHT_EDGE_ALPHA = 0.14
LIGHT_SHADOW_ALPHA = 0.18
LIGHT_SHADOW_WIDTH = 5  # logical px inside the window, outside the panel


@dataclass(frozen=True, slots=True)
class PanelInsets:
    """Insets (logical px) from the widget rect to the painted panel border."""

    left: int = 0
    top: int = 0
    right: int = 0
    bottom: int = 0


def panel_insets(
    background: str,
    *,
    inner_left: bool = False,
    inner_right: bool = False,
) -> PanelInsets:
    """Painted panel insets inside the window edges (logical px): zero on
    dark panels and joined inner seams, `LIGHT_SHADOW_WIDTH` on light outer
    sides so the drop shadow fits inside the window."""
    if background != LIGHT_PANEL:
        return PanelInsets()
    margin = LIGHT_SHADOW_WIDTH
    return PanelInsets(
        left=0 if inner_left else margin,
        top=margin,
        right=0 if inner_right else margin,
        bottom=margin,
    )


def band_bottom_y(background: str) -> int:
    """Bottom y-coordinate (logical px in canvas coords) of the painted band."""
    return panel_insets(background).top + band_height()


def draw_panel(
    painter: QPainter,
    area: QRectF,
    color: QColor,
    edge: QColor | None,
    divider: QColor | None,
) -> None:
    """A caption window's panel over `area` (a joined window's column's
    runs on past its inner sides): a rounded rectangle in `color`, with a 1
    px `edge` if one, and a 1 px `divider` down the window's own left side
    from the column before, if one."""
    if color.name() == LIGHT_PANEL:
        painter.setBrush(Qt.BrushStyle.NoBrush)
        shadow = QColor(LIGHT_EDGE)
        for offset in range(1, LIGHT_SHADOW_WIDTH + 1):
            shadow.setAlphaF(
                LIGHT_SHADOW_ALPHA * (1 - offset / (LIGHT_SHADOW_WIDTH + 1)) ** 2
            )
            painter.setPen(QPen(shadow, 1))
            painter.drawRoundedRect(
                area.adjusted(-offset, -offset, offset, offset),
                PANEL_RADIUS,
                PANEL_RADIUS,
            )
    painter.setBrush(color)
    painter.setPen(QPen(edge, 1) if edge is not None else Qt.PenStyle.NoPen)
    painter.drawRoundedRect(
        area.adjusted(0.5, 0.5, -0.5, -0.5), PANEL_RADIUS, PANEL_RADIUS
    )
    if divider is not None:
        painter.setPen(QPen(divider, 1))
        painter.drawLine(QPointF(0.5, area.top() + 1), QPointF(0.5, area.bottom() - 1))


def copies_exactly(painter: QPainter) -> bool:
    """Whether a picture copied with `painter` lands pixel for pixel: Qt's
    own raster drawing, at the screen's scale alone and moved by whole
    pixels - a window's own paint. A window drawn smaller (the UI lab's
    screen of windows: the scale is in the device's transform, not the
    painter's own) or a painter recording what's drawn rather than
    drawing it gets the drawing itself."""
    engine = painter.paintEngine()
    if engine is None or engine.type() is not QPaintEngine.Type.Raster:
        return False
    ratio = painter.device().devicePixelRatioF()
    to_device = painter.deviceTransform()
    return (
        to_device.type() in UNTURNED
        and to_device.m11() == ratio
        and to_device.m22() == ratio
        and to_device.dx() == round(to_device.dx())
        and to_device.dy() == round(to_device.dy())
    )


UNTURNED = (
    QTransform.TransformationType.TxNone,
    QTransform.TransformationType.TxTranslate,
    QTransform.TransformationType.TxScale,
)


def panel_picture(
    size: QSize,
    ratio: float,
    area: QRectF,
    color: QColor,
    edge: QColor | None,
    divider: QColor | None,
    hit_tested: bool = False,
) -> QPixmap:
    """The panel (`draw_panel`) drawn once into a transparent picture
    `size` wide and high at the screen's scale `ratio`: copied onto a
    window painted at that scale, the same pixels as drawn there."""
    picture = QPixmap(math.ceil(size.width() * ratio), math.ceil(size.height() * ratio))
    picture.setDevicePixelRatio(ratio)
    picture.fill(HIT_TESTED if hit_tested else Qt.GlobalColor.transparent)
    painter = QPainter(picture)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    draw_panel(painter, area, color, edge, divider)
    painter.end()
    return picture


COVER_FADE_SEC = 0.3
