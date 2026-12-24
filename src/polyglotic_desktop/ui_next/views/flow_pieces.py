"""Fit caption models into lines of positioned character spans (decision 0132).

The composer reuses measured clause sides across widths. First-fit wrapping
and room for continuation marks keep later clauses from pushing an earlier
word onto the next line. See docs/caption-model.md for the window options.

Plain Python. `Fonts` supplies the measurements, including room for link
underlines, and `Above` supplies extra space for readings.
"""

from bisect import bisect_left, bisect_right
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from difflib import SequenceMatcher
from enum import StrEnum
from typing import Protocol

from polyglotic_desktop.core.listening.caption_model import (
    ELLIPSIS,
    CaptionModel,
    ClauseModel,
    Unit,
    Words,
    wide,
)
from polyglotic_desktop.core.listening.captions import Language
from polyglotic_desktop.core.listening.display import RowKind
from polyglotic_desktop.ui_next.views.lab import Join

SIDES_KEPT = 1200
"""Clause sides whose measured widths are kept: a caption window's 150
captions of four clauses, both sides."""
WORTH_FILLING = 0.1
"""Minimum share of a line pair worth filling with a partial clause.

Below this threshold, start the clause on the next pair. Leaving
a little space avoids stranding one or two words at the end of
the previous pair.
"""
CLEAN_CUT = 0.6
"""A cut no word link crosses is taken over the fullest cut when it fills
at least this share of what the fullest would."""
LOOK_BACK = 8
"""How many units back from the fullest cut a clean one is looked for."""
IN_STEP = 0.1
"""How much more of a clause - as a share of its width - a line may hold of
what was said than the line under it holds of its translation."""
FIT = 0.5
"""Pixels a line may run over the width: the measuring's rounding."""
SENTENCE_NEW_LINE_AFTER = 0.5
"""Share of a line a completed sentence fills before the next starts anew."""
CONTINUATION = "..."
"""Display punctuation on the closed side of an overflow break."""
ELLIPSIS_ROOM = 1.0
"""Ellipsis widths reserved on every growing line (0..1)."""


class Cut(StrEnum):
    """What a line pair holds together."""

    PAIRED = "paired"
    """An original row followed by the translation of those words."""
    CLAUSE = "clause"
    """A clause, over its translation."""


@dataclass(frozen=True, slots=True)
class FlowOptions:
    """Wrapping and visibility options for the composer."""

    cut: Cut = Cut.CLAUSE
    share: bool = False
    split: bool = False
    join: Join = Join.ELLIPSIS
    show_original: bool = True


class Font(Protocol):
    """One font's measuring: how wide it draws text, its ascent, and
    what's below the baseline (the room for a word link's underline
    included)."""

    ascent: float
    below: float

    def width(self, text: str) -> float: ...


class Fonts(Protocol):
    """The measuring a composer needs: the font a side's text is drawn in
    (`text`: the clause's - a language not named is told by its script)."""

    def font(self, side: RowKind, language: Language | None, text: str) -> Font: ...


@dataclass(frozen=True, slots=True)
class Above:
    """A reading line over a side's text: the room each character takes with it -
    `before[n]` and
    `after[n]` pixels each side of character `n`, so a reading wider than
    its characters has room and stays centred on them - and `band`, the
    height the line gets above its text."""

    before: Sequence[float]
    after: Sequence[float]
    band: float
    below_band: float = 0.0
    """Height reserved under the text for a secondary reading."""

    def room(self, start: int, end: int) -> float:
        """The room added to characters `[start, end)`."""
        return sum(self.before[start:end]) + sum(self.after[start:end])


Readable = Callable[[RowKind, Language | None, str], Above | None]
"""The reading line over a side's text in a language, as the surface
draws it; None: none."""


@dataclass(frozen=True, slots=True)
class Gaps:
    """The room between lines, in pixels: between what was said and its
    translation, and between line pairs."""

    row: float = 2.0
    pair: float = 8.0


@dataclass(frozen=True, slots=True)
class Run:
    """Words of caption `caption` (its index among those composed) drawn
    from `x`, `width` wide - the spaces after them not counted."""

    caption: int
    words: Words
    x: float
    width: float


@dataclass(frozen=True, slots=True)
class FlowLine:
    """One line of text: its runs, left to right; where its ellipses are
    drawn (`joins`: each the x it starts at); where it ends; its top
    within the composition, its ascent and height; and its line pair."""

    side: RowKind
    runs: tuple[Run, ...]
    joins: tuple[float, ...]
    end: float
    top: float
    ascent: float
    height: float
    pair: int
    continues: bool = False


@dataclass(frozen=True, slots=True)
class Flowed:
    """Captions composed: their lines, top to bottom, and the height."""

    lines: tuple[FlowLine, ...]
    height: float
    width: float
    frozen: tuple[tuple[int, int], ...] = ()
    """For each closed pair, its original and translation unit end indices."""
    units: tuple[tuple[str, ...], tuple[str, ...]] | None = None

    @property
    def breaks(self) -> tuple[float, ...]:
        """Where each line ends, from the top."""
        return tuple(line.top + line.height for line in self.lines)


class _Side:
    """One side of a clause, measured: each unit's width without and with
    the spaces after it, and its font's line."""

    __slots__ = (
        "ascent",
        "below",
        "continuation_width",
        "cum",
        "dots",
        "language",
        "space",
        "starts",
        "text",
        "units",
        "whole",
        "word",
    )

    def __init__(
        self,
        text: str,
        units: tuple[Unit, ...],
        side: RowKind,
        language: Language | None,
        fonts: Fonts,
        above: Above | None = None,
    ) -> None:
        self.text, self.units, self.language = text, units, language
        font = fonts.font(side, language, text)
        width = font.width
        self.word = [width(text[a:b]) for a, b, _ in units]
        self.whole = [
            word if after == b else width(text[a:after])
            for word, (a, b, after) in zip(self.word, units, strict=True)
        ]
        if above is not None:  # a unit is as wide as its reading needs
            self.word = [
                word + above.room(a, b)
                for word, (a, b, _) in zip(self.word, units, strict=True)
            ]
            self.whole = [
                whole + above.room(a, after)
                for whole, (a, _, after) in zip(self.whole, units, strict=True)
            ]
        self.cum = [0.0]
        for whole in self.whole:
            self.cum.append(self.cum[-1] + whole)
        self.starts = [a for a, _, _ in units]
        self.space = width(" ")
        self.dots = width(ELLIPSIS)
        self.continuation_width = width(CONTINUATION)
        self.ascent, self.below = font.ascent, font.below
        if above is not None:
            self.ascent += above.band
            self.below += above.below_band

    def width(self, first: int, end: int) -> float:
        """Units `[first, end)` on one line, the last one's spaces left off."""
        if end <= first:
            return 0.0
        return self.cum[end - 1] - self.cum[first] + self.word[end - 1]

    def unit_at(self, char: int) -> int:
        """The unit that starts at character `char` (the count of units
        for the text's end)."""
        return bisect_left(self.starts, char)

    def span(self, first: int, start: int, end: int) -> tuple[float, float]:
        """Where characters `[start, end)` are drawn, from the start of
        unit `first`: their left and right edges - a place inside a unit
        by its share of the unit's characters."""
        return self._at(first, start, start), self._at(first, max(start, end - 1), end)

    def _at(self, first: int, within: int, char: int) -> float:
        """The x of `char`, in the unit holding character `within`."""
        unit = max(first, bisect_right(self.starts, within) - 1)
        a, b, _ = self.units[unit]
        share = min(max(char - a, 0), b - a) / (b - a) if b > a else 0.0
        return self.cum[unit] - self.cum[first] + self.word[unit] * share

    def fitting(self, first: int, end: int, room: float) -> int:
        """The most units from `first` that fit in `room`: where they end.
        Found by bisection: `width(first, n)` never shrinks as `n` grows
        (each unit adds its word and the spaces before it)."""
        fits, over = first, end
        while fits < over:
            mid = (fits + over + 1) // 2
            if self.width(first, mid) <= room + FIT:
                fits = mid
            else:
                over = mid - 1
        return fits


@dataclass(slots=True)
class _Piece:
    """Units `[first, end)` of one side of a clause."""

    caption: int
    clause: int
    side: RowKind
    measured: _Side
    first: int
    end: int

    @property
    def width(self) -> float:
        return self.measured.width(self.first, self.end)

    @property
    def chars(self) -> tuple[int, int]:
        """The characters of its side it holds."""
        units = self.measured.units
        return units[self.first][0], units[self.end - 1][2]


@dataclass(slots=True)
class _Segment:
    """What a line pair takes whole, or is cut to take: a clause's piece
    of what was said and of its translation (either may be missing).
    `ends`: its clause ends with it - a join follows."""

    top: _Piece | None
    bottom: _Piece | None
    ends: bool
    model: ClauseModel
    freezes: bool = False


class _Row:
    """A line being filled."""

    __slots__ = (
        "ascent",
        "below",
        "closing",
        "continues",
        "ended",
        "joins",
        "last",
        "runs",
        "side",
        "text_end",
    )

    def __init__(self, side: RowKind) -> None:
        self.side = side
        self.closing: int | None = None  # its closing ellipsis, in `joins`
        self.runs: list[Run] = []
        self.joins: list[float] = []
        self.continues = False
        self.text_end = 0.0
        self.ended = False  # the last piece on it ended its clause
        self.last: _Piece | None = None
        self.ascent = self.below = 0.0

    @property
    def empty(self) -> bool:
        return not self.runs

    def _before(self) -> tuple[float, float, bool] | None:
        """Of the text before on this line: a space's width, an
        ellipsis's, and whether it ends in a script without spaces."""
        last = self.last
        if last is not None:
            measured = last.measured
            return measured.space, measured.dots, _tight(measured.text)
        return None

    @property
    def end(self) -> float:
        return self.text_end

    def lead(self, piece: _Piece, join: Join) -> tuple[float, float | None]:
        """The room before `piece` here, after what's on the line - and
        where the join's ellipsis goes in it (None: none)."""
        last = self.last
        found = self._before()
        if found is None:
            return 0.0, None
        if last is not None and not self.ended:
            # the same clause runs on: its own spaces
            measured = last.measured
            return measured.whole[last.end - 1] - measured.word[last.end - 1], None
        space, dots, tight = found
        first = piece.measured.text[piece.measured.units[piece.first][0]]
        between = 0.0 if tight or wide(first) else space
        if join is Join.SPACE:
            return between, None
        before = 0.0 if tight else space * 0.5
        return before + dots + between, self.text_end + before

    def add(self, piece: _Piece, x: float, ends: bool, mark: float | None) -> None:
        measured = piece.measured
        if mark is not None:
            self.joins.append(mark)
        start = measured.units[piece.first][0]
        end = measured.units[piece.end - 1][2]
        width = piece.width
        words = Words(piece.side, piece.clause, start, end)
        last = self.runs[-1] if self.runs else None
        if (
            last is not None
            and mark is None
            and last.caption == piece.caption
            and last.words.clause == piece.clause
            and last.words.end == start
            and abs(self.text_end + self.lead_natural() - x) < FIT
        ):
            joined = Words(piece.side, piece.clause, last.words.start, end)
            self.runs[-1] = Run(piece.caption, joined, last.x, x + width - last.x)
        else:
            self.runs.append(Run(piece.caption, words, x, width))
        self.text_end = x + width
        self.ended = ends
        self.last = piece
        self.ascent = max(self.ascent, measured.ascent)
        self.below = max(self.below, measured.below)

    def lead_natural(self) -> float:
        last = self.last
        if last is None or self.ended:
            return 0.0
        return last.measured.whole[last.end - 1] - last.measured.word[last.end - 1]

    def closes(self, join: Join, width: float, more: bool) -> float | None:
        """The room its closing ellipsis takes after its text (`close`);
        None: it has none."""
        found = self._before()
        if found is None or not more or join is Join.SPACE:
            return None
        if not self.ended and join is not Join.LINE_ENDS:
            return None
        space, dots, tight = found
        before = 0.0 if tight else space * 0.5
        if self.text_end + before + dots <= width + FIT:
            return before + dots
        return None

    def close(
        self, join: Join, width: float, more: bool, overflow: bool = False
    ) -> None:
        """The line ends here; `more`: text follows it. An ellipsis at its
        end is mandatory at an overflow break and optional at a clause join."""
        if self.last is not None and (
            overflow or self.last.chars[1] < len(self.last.measured.text)
        ):
            self.continues = True
            self.text_end += self.last.measured.continuation_width
            return
        room = self.closes(join, width, more)
        if room is None:
            return
        found = self._before()
        assert found is not None
        self.closing = len(self.joins)
        self.joins.append(self.text_end + room - found[1])
        self.text_end += room


_Starts = tuple[float, float, float | None, float | None]
"""Where a segment's pieces start on a pair - its upper line, its lower -
and where each line's join's ellipsis goes (None: none)."""


def _tight(text: str) -> bool:
    """Whether `text` ends in a script written without spaces: its
    punctuation brings its own room."""
    end = text.rstrip()
    return bool(end) and wide(end[-1])


def _halves(
    segment: _Segment, top_cut: int | None, bottom_cut: int | None
) -> tuple[_Segment, _Segment]:
    def cut(piece: _Piece | None, at: int | None) -> tuple[_Piece | None, ...]:
        if piece is None or at is None:
            return None, None
        first = _Piece(
            piece.caption, piece.clause, piece.side, piece.measured, piece.first, at
        )
        rest = _Piece(
            piece.caption, piece.clause, piece.side, piece.measured, at, piece.end
        )
        return (first if at > piece.first else None), (rest if at < piece.end else None)

    top_first, top_rest = cut(segment.top, top_cut)
    bottom_first, bottom_rest = cut(segment.bottom, bottom_cut)
    return (
        _Segment(top_first, bottom_first, False, segment.model),
        _Segment(top_rest, bottom_rest, segment.ends, segment.model),
    )


def _meant_cut(
    piece: _Piece, most: int, wanted: float, within: tuple[int, int] | None
) -> int | None:
    """Where to cut a translation's piece: the unit boundary, no later
    than `most`, whose width from the piece's start is nearest
    `wanted` - among those starting in `within` (characters), if
    given; None if none does."""
    measured = piece.measured
    best: int | None = None
    nearest = 0.0
    for q in range(piece.first + 1, most + 1):
        at = measured.starts[q] if q < len(measured.starts) else len(measured.text)
        if within is not None and not within[0] <= at <= within[1]:
            continue
        off = abs(measured.width(piece.first, q) - wanted)
        if best is None or off < nearest:
            best, nearest = q, off
    if best is None and within is None:
        return piece.first + 1
    return best


def _unit_offsets(
    captions: Sequence[CaptionModel],
) -> dict[tuple[int, int, RowKind], int]:
    offsets: dict[tuple[int, int, RowKind], int] = {}
    totals = {RowKind.ORIGINAL: 0, RowKind.TRANSLATION: 0}
    for n, caption in enumerate(captions):
        for c, clause in enumerate(caption.clauses):
            for side in (RowKind.ORIGINAL, RowKind.TRANSLATION):
                offsets[n, c, side] = totals[side]
                totals[side] += len(clause.units(side))
    return offsets


def _remap_boundary(old: tuple[str, ...], new: tuple[str, ...], at: int) -> int:
    """Keep a closed break beside the same units after a live correction."""
    at = min(at, len(old))
    blocks = SequenceMatcher(None, old, new, autojunk=False).get_matching_blocks()
    before = 0
    for block in blocks:
        if block.a <= at <= block.a + block.size:
            return min(len(new), block.b + at - block.a)
        if block.a > at:
            break
        before = block.b + block.size
    return min(len(new), before)


def _place(segment: _Segment, starts: _Starts, upper: _Row, lower: _Row) -> None:
    top_at, bottom_at, top_mark, bottom_mark = starts
    for piece, row, at, mark in (
        (segment.top, upper, top_at, top_mark),
        (segment.bottom, lower, bottom_at, bottom_mark),
    ):
        if piece is not None:
            row.add(piece, at, segment.ends, mark)


def _unit_text(
    captions: Sequence[CaptionModel],
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """The revision's units in reading order, for correction remapping."""
    sides: list[list[str]] = [[], []]
    for caption in captions:
        for clause in caption.clauses:
            for number, side in enumerate((RowKind.ORIGINAL, RowKind.TRANSLATION)):
                text = clause.text(side)
                sides[number].extend(
                    text[a:after] for a, _, after in clause.units(side)
                )
    return tuple(sides[0]), tuple(sides[1])


def _fits(segment: _Segment, starts: _Starts, width: float) -> bool:
    top_at, bottom_at, _, _ = starts
    return all(
        at + piece.width <= width + FIT
        for piece, at in ((segment.top, top_at), (segment.bottom, bottom_at))
        if piece is not None
    )


def _paired_break(
    segment: _Segment, top: _Piece, bottom: _Piece, most: int, most_meant: int
) -> tuple[int, int]:
    """Choose two fitting word boundaries. Prefer a cut that keeps every
    linked word with its counterpart, including links hidden in the UI.
    Between links, split by the character share on the limiting side."""

    def boundary(piece: _Piece, i: int) -> int:
        return piece.measured.units[i - 1][2]

    def nearest(piece: _Piece, low: int, high: int, wanted: float) -> int:
        i = bisect_left(piece.measured.starts, wanted, low, high)
        return min((max(low, i - 1), i), key=lambda n: abs(boundary(piece, n) - wanted))

    # Keep a word on each side for the next pair whenever possible.
    p_max = min(most, max(top.first + 1, top.end - 1))
    q_max = min(most_meant, max(bottom.first + 1, bottom.end - 1))
    a, b = top.chars
    c, d = bottom.chars
    share = min(
        (boundary(top, p_max) - a) / (b - a),
        (boundary(bottom, q_max) - c) / (d - c),
    )
    p = nearest(top, top.first + 1, p_max, a + share * (b - a))

    def target(i: int) -> float:
        return c + (d - c) * (boundary(top, i) - a) / (b - a)

    for x, y in reversed(segment.model.cuts):
        if a < x <= boundary(top, p_max) and c < y <= boundary(bottom, q_max):
            return bisect_left(top.measured.starts, x), bisect_left(
                bottom.measured.starts, y
            )
    if segment.model.pairs:
        spans = [
            (start, end, *link.translation)
            for link in segment.model.pairs
            for start, end in link.original
        ]
        for i in range(p_max, top.first, -1):
            at = boundary(top, i)
            if any(start < at < end for start, end, _, _ in spans):
                continue
            lo = max((v for _, end, _, v in spans if end <= at), default=c)
            hi = min((u for start, _, u, _ in spans if start >= at), default=d)
            # Unit ends include the final boundary even for a one-word side.
            units = bottom.measured.units
            low = 1 + bisect_left(
                units, lo, bottom.first, q_max, key=lambda unit: unit[2]
            )
            high = bisect_right(
                units, hi, bottom.first, q_max, key=lambda unit: unit[2]
            )
            if low <= high:
                # If a range of unlinked words fits, keep the two sides in proportion.
                return i, nearest(bottom, low, high, target(i))
    # Crossed links can make a contiguous, order-preserving cut impossible.
    return p, nearest(bottom, bottom.first + 1, q_max, target(p))


def _room(segment: _Segment, width: float, right: bool) -> float:
    ellipsis = 0.0
    for piece in (segment.top, segment.bottom):
        if piece is not None:
            m = piece.measured
            pad = 0.0 if _tight(m.text) and not right else m.space
            ellipsis = max(ellipsis, m.continuation_width, m.dots + pad)
    return width - ellipsis * ELLIPSIS_ROOM


def _join_piece(a: _Piece | None, b: _Piece | None) -> _Piece | None:
    return a if b is None else b if a is None else replace(a, end=b.end)


def _translation_boundary(old: tuple[str, ...], new: tuple[str, ...], at: int) -> int:
    """A full rewrite may use shorter words. Keep the closed span if it fits."""
    kept = min(at, len(new))
    rewritten = 0 < at < len(old) and new[:kept] != old[:kept]
    interior = 0 < at < min(len(old), len(new))
    limit = len(new) - 1 if len(new) > 1 and (interior or rewritten) else len(new)
    left = sum(map(len, old[:at]))
    for i, unit in enumerate(new[:limit]):
        if left <= 0:
            return i
        left -= len(unit)
    return limit
