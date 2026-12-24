"""Fit caption models into lines of positioned character spans (decision 0132).

The composer reuses measured clause sides across widths. First-fit wrapping
and room for continuation marks keep later clauses from pushing an earlier
word onto the next line. See docs/caption-model.md for the window options.

Plain Python. `Fonts` supplies the measurements, including room for link
underlines, and `Above` supplies extra space for readings.
"""

from collections import OrderedDict, deque
from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import replace

from polyglotic_desktop.core.listening.caption_model import (
    CaptionModel,
    ClauseModel,
)
from polyglotic_desktop.core.listening.captions import Language
from polyglotic_desktop.core.listening.display import RowKind
from polyglotic_desktop.ui_next.views.flow_pieces import (
    CLEAN_CUT,
    CONTINUATION,
    ELLIPSIS_ROOM,
    FIT,
    IN_STEP,
    LOOK_BACK,
    SENTENCE_NEW_LINE_AFTER,
    SIDES_KEPT,
    WORTH_FILLING,
    Above,
    Cut,
    Flowed,
    FlowLine,
    FlowOptions,
    Font,
    Fonts,
    Gaps,
    Readable,
    Run,
    _fits,
    _halves,
    _join_piece,
    _meant_cut,
    _paired_break,
    _Piece,
    _place,
    _remap_boundary,
    _room,
    _Row,
    _Segment,
    _Side,
    _Starts,
    _tight,
    _translation_boundary,
    _unit_offsets,
    _unit_text,
)
from polyglotic_desktop.ui_next.views.lab import Join

__all__ = [
    "CLEAN_CUT",
    "CONTINUATION",
    "ELLIPSIS_ROOM",
    "FIT",
    "IN_STEP",
    "LOOK_BACK",
    "SENTENCE_NEW_LINE_AFTER",
    "SIDES_KEPT",
    "WORTH_FILLING",
    "Above",
    "Cut",
    "Flow",
    "FlowLine",
    "FlowOptions",
    "Flowed",
    "Font",
    "Fonts",
    "Gaps",
    "Readable",
    "Run",
    "_Piece",
    "_Row",
    "_Segment",
    "_Side",
    "_tight",
]


class Flow:
    """Composes captions into lines; keeps each clause's measured widths
    while its model is the same object. One per surface and text size
    (`forget` on a change of fonts); not thread-safe."""

    def __init__(
        self,
        fonts: Fonts,
        gaps: Gaps | None = None,
        above: Readable | None = None,
        graphemes: Callable[[str], Iterable[str]] = iter,
    ) -> None:
        """`above`: the reading line over a side's text, if it has one: its units are
        measured with the room it
        needs, and its lines are taller by its band."""
        self.fonts = fonts
        self.gaps = gaps or Gaps()
        self.above = above
        self.graphemes = graphemes
        self.measured = 0  # clause sides measured since made: what tests count
        self._sides: OrderedDict[tuple[int, RowKind], tuple[ClauseModel, _Side]] = (
            OrderedDict()
        )
        self._frozen_units: tuple[tuple[str, ...], tuple[str, ...]] | None = None
        self._last_frozen: tuple[tuple[int, int], ...] = ()

    def forget(self) -> None:
        """The fonts changed: everything is measured again."""
        self._sides.clear()

    def _side(
        self, clause: ClauseModel, side: RowKind, original: Language | None
    ) -> _Side:
        key = (id(clause), side)
        found = self._sides.get(key)
        if found is not None and found[0] is clause:
            self._sides.move_to_end(key)
            return found[1]
        language = original if side is RowKind.ORIGINAL else clause.language
        text = clause.text(side)
        above = self.above(side, language, text) if self.above else None
        made = _Side(text, clause.units(side), side, language, self.fonts, above)
        self._sides[key] = (clause, made)
        self.measured += 1
        if len(self._sides) > SIDES_KEPT:
            self._sides.popitem(last=False)
        return made

    def compose(
        self,
        captions: Sequence[CaptionModel],
        width: float,
        options: FlowOptions,
        right: bool = False,
        top: float = 0.0,
        trail: bool = True,
        frozen: tuple[tuple[int, int], ...] | None = (),
        prior_units: tuple[tuple[str, ...], tuple[str, ...]] | None = None,
    ) -> Flowed:
        """Compose each caption at `width`, starting a fresh line for each.
        `frozen` tracks unit ends of closed pairs across revisions.
        Pass None when only geometry is needed.
        `right`: against the right edge (the learner's own speech).
        `trail`: a caption still being spoken ends with an ellipsis."""
        unit_text = _unit_text(captions) if frozen is not None else None
        explicit = prior_units is not None
        if prior_units is None and frozen == self._last_frozen:
            prior_units = self._frozen_units
        if frozen and prior_units is not None:
            assert unit_text is not None
            frozen = tuple(
                (
                    _remap_boundary(prior_units[0], unit_text[0], a),
                    _translation_boundary(prior_units[1], unit_text[1], b)
                    if explicit
                    else _remap_boundary(prior_units[1], unit_text[1], b),
                )
                for a, b in frozen
            )
        if not options.share and options.cut is Cut.CLAUSE:
            options = replace(options, join=Join.SPACE)  # a clause a row: no joins
        rows: list[tuple[_Row, int, bool]] = []  # the row, its pair, starts a pair
        pair = 0
        upper = _Row(RowKind.ORIGINAL)
        lower = _Row(RowKind.TRANSLATION)

        def close(more: bool, following: _Segment | None = None) -> None:
            """The pair ends here. `following`: the segment that didn't
            fit it."""
            nonlocal upper, lower, pair
            first = True
            for row in (upper, lower):
                if row.empty:
                    continue
                overflow = (
                    following is not None
                    and (following.top if row is upper else following.bottom)
                    is not None
                )
                row.close(options.join, width, more, overflow)
                rows.append((row, pair, first))
                first = False
            if not first:
                pair += 1
            upper = _Row(RowKind.ORIGINAL)
            lower = _Row(RowKind.TRANSLATION)

        offsets = _unit_offsets(captions) if frozen else {}
        for index, caption in enumerate(captions):
            last_caption = index == len(captions) - 1
            boundary, pending = 0, deque(self._segments(index, caption, options))
            while pending:
                segment = pending.popleft()
                room = _room(segment, width, right)
                starts = self._starts(segment, upper, lower, options)
                fits = _fits(segment, starts, room)
                speculative: tuple[_Segment, int, bool] | None = None
                if frozen and not segment.freezes and boundary < len(frozen):
                    prior_seg, prior_boundary = segment, boundary
                    nxt = pending[0] if options.share and pending else None
                    last = last_caption and not pending
                    segment, rest, boundary = self._frozen_cut(
                        segment, fits, frozen, boundary, offsets, last, nxt
                    )
                    if rest:
                        pending.appendleft(rest)
                    speculative = (prior_seg, prior_boundary, rest is not None)
                    if segment.freezes:
                        room = _room(segment, width, right)
                        starts = self._starts(segment, upper, lower, options)
                        fits = _fits(segment, starts, room)
                more = bool(pending) or not last_caption
                if fits:
                    _place(segment, starts, upper, lower)
                    if segment.freezes:
                        close(more)
                    elif (
                        segment.ends
                        and segment.model.settled
                        and max(upper.end, lower.end) >= width * SENTENCE_NEW_LINE_AFTER
                        and any(
                            p and p.measured.text.rstrip().endswith(tuple(".!?。！？"))
                            for p in (segment.top, segment.bottom)
                        )
                    ):
                        close(True)
                    elif not options.share and segment.ends:
                        close(more)  # a clause a row
                    continue
                if (
                    options.split
                    and (
                        cut := self._split(
                            segment,
                            starts,
                            upper.empty and lower.empty,
                            room,
                            options.cut,
                        )
                    )
                    is not None
                ):
                    first, rest = cut
                    _place(first, starts, upper, lower)
                    close(True, following=rest)
                    if pending and rest.model is pending[0].model:
                        nxt = pending[0]
                        pending[0] = _Segment(
                            _join_piece(rest.top, nxt.top),
                            _join_piece(rest.bottom, nxt.bottom),
                            nxt.ends,
                            rest.model,
                        )
                    else:
                        pending.appendleft(rest)
                    continue
                if not (upper.empty and lower.empty):
                    if speculative is not None:
                        segment, boundary, pushed_rest = speculative
                        if pushed_rest:
                            pending.popleft()
                    close(True, following=segment)
                    pending.appendleft(segment)
                    continue
                pair = self._append_block(rows, pair, segment, more, width, options)
            close(not last_caption)
        close(False)
        self._apply_tail(rows, captions, options, trail)
        placed = self._placed(rows, width, right, top)
        if frozen is not None:
            boundaries = self._boundaries(captions, placed)
            self._frozen_units, self._last_frozen = unit_text, boundaries
            placed = replace(placed, frozen=boundaries, units=unit_text)
        return placed

    def _append_block(
        self,
        rows: list[tuple[_Row, int, bool]],
        pair: int,
        segment: _Segment,
        more: bool,
        available: float,
        options: FlowOptions,
    ) -> int:
        """Append a standalone wrapped segment block and return the next pair id."""
        if options.cut is Cut.PAIRED:
            sides = [
                self._wrapped([(p, segment.ends)], available, options, more)
                if p
                else []
                for p in (segment.top, segment.bottom)
            ]
            for i in range(max(map(len, sides))):
                first = True
                for side in sides:
                    if i < len(side):
                        rows.append((side[i], pair, first))
                        first = False
                pair += 1
            return pair
        first = True
        for piece in (segment.top, segment.bottom):
            if piece is not None:
                for row in self._wrapped(
                    [(piece, segment.ends)], available, options, more
                ):
                    rows.append((row, pair, first))
                    first = False
        return pair + 1

    @staticmethod
    def _apply_tail(
        rows: list[tuple[_Row, int, bool]],
        captions: Sequence[CaptionModel],
        options: FlowOptions,
        trail: bool,
    ) -> None:
        if trail and captions and captions[-1].live and rows:
            row = rows[-1][0]
            if row.last is not None and not row.joins and not row.continues:
                m = row.last.measured
                before = 0.0 if _tight(m.text) else m.space
                row.joins.append(row.text_end + before)
                row.text_end += before + m.dots
        if options.cut is Cut.PAIRED:
            later: set[RowKind] = set()
            for row, _, _ in reversed(rows):
                if row.side in later and not row.continues and row.last is not None:
                    row.continues = True
                    row.text_end += row.last.measured.continuation_width
                later.add(row.side)

    def _boundaries(
        self,
        captions: Sequence[CaptionModel],
        flowed: Flowed,
    ) -> tuple[tuple[int, int], ...]:
        """Unit ends of closed pairs; the final pair is never frozen."""
        offsets = _unit_offsets(captions)
        pairs = sorted({line.pair for line in flowed.lines})
        if pairs:
            pairs.pop()
        found: list[tuple[int, int]] = []
        ends = {RowKind.ORIGINAL: 0, RowKind.TRANSLATION: 0}
        for pair in pairs:
            for line in (line for line in flowed.lines if line.pair == pair):
                for run in line.runs:
                    cap = captions[run.caption]
                    clause = cap.clauses[run.words.clause]
                    measured = self._side(clause, line.side, cap.language)
                    end = offsets[run.caption, run.words.clause, line.side]
                    end += measured.unit_at(run.words.end)
                    ends[line.side] = max(ends[line.side], end)
            found.append((ends[RowKind.ORIGINAL], ends[RowKind.TRANSLATION]))
        return tuple(found)

    def _segments(
        self, index: int, caption: CaptionModel, options: FlowOptions
    ) -> list[_Segment]:
        found: list[_Segment] = []
        for n, clause in enumerate(caption.clauses):
            translated = bool(clause.translation)
            top = bottom = None
            if (options.show_original or not translated) and clause.original_units:
                said = self._side(clause, RowKind.ORIGINAL, caption.language)
                first, end = said.unit_at(0), said.unit_at(len(clause.original))
                if end > first:
                    top = _Piece(index, n, RowKind.ORIGINAL, said, first, end)
            if translated and clause.translation_units:
                meant = self._side(clause, RowKind.TRANSLATION, caption.language)
                first, end = (
                    meant.unit_at(0),
                    meant.unit_at(len(clause.translation or "")),
                )
                if end > first:
                    bottom = _Piece(index, n, RowKind.TRANSLATION, meant, first, end)
            if top is not None or bottom is not None:
                found.append(_Segment(top, bottom, True, clause))
        return found

    def _frozen_cut(
        self,
        segment: _Segment,
        fits: bool,
        frozen: tuple[tuple[int, int], ...],
        boundary: int,
        offsets: dict[tuple[int, int, RowKind], int],
        last: bool,
        next_seg: _Segment | None,
    ) -> tuple[_Segment, _Segment | None, int]:
        """Cut `segment` at the next retained unit boundary before ordinary fitting.

        Boundaries count units across all caption runs. A stale boundary on a
        segment that already fits on the current pair (either a final segment
        that shortened to fit, or a cut that would strand a half-paired orphan
        without a following shared clause) is dropped so the segment stays paired
        without pushing words down off a closed row.
        """
        sides = (segment.top, segment.bottom)
        if last and fits and all(not p or not p.first for p in sides):
            return segment, None, len(frozen)
        bases = [offsets[p.caption, p.clause, p.side] if p else 0 for p in sides]
        spans = [
            (b + p.first, b + p.end) if p else None
            for p, b in zip(sides, bases, strict=True)
        ]
        while boundary < len(frozen):
            cuts = frozen[boundary]
            reaches = (
                cuts[0] <= spans[0][1]
                if spans[0]
                else spans[1] is not None and cuts[1] <= spans[1][1]
            )
            if not reaches or any(
                s and at <= s[0] for s, at in zip(spans, cuts, strict=True)
            ):
                break
            locals_ = [
                min(max(at - b, p.first), p.end) if p else None
                for p, b, at in zip(sides, bases, cuts, strict=True)
            ]
            head, tail = _halves(segment, locals_[0], locals_[1])
            has_rest = tail.top is not None or tail.bottom is not None
            if not has_rest and next_seg is None:
                return segment, None, len(frozen)
            check = tail if has_rest else head
            one_sided = (check.top is None) != (check.bottom is None)
            fills = next_seg and (
                next_seg.top if check.top is None else next_seg.bottom
            )
            if one_sided and (fills if not has_rest else fits and not fills):
                boundary += 1
                continue
            head.ends, head.freezes = segment.ends and not has_rest, True
            return head, (tail if has_rest else None), boundary + 1
        return segment, None, boundary

    def _starts(
        self, segment: _Segment, upper: _Row, lower: _Row, options: FlowOptions
    ) -> _Starts:
        """Where `segment`'s pieces would start on the pair being filled -
        its upper line, its lower - and where each line's join's ellipsis
        would go."""
        top_at = bottom_at = 0.0
        top_mark = bottom_mark = None
        if segment.top is not None:
            lead, top_mark = upper.lead(segment.top, options.join)
            top_at = upper.text_end + lead
        if segment.bottom is not None:
            lead, bottom_mark = lower.lead(segment.bottom, options.join)
            bottom_at = lower.text_end + lead
        return top_at, bottom_at, top_mark, bottom_mark

    def _split(
        self,
        segment: _Segment,
        starts: _Starts,
        empty: bool,
        width: float,
        policy: Cut,
    ) -> tuple[_Segment, _Segment] | None:
        """`segment` cut in two so its first part fills what's left of the
        line pair: on both sides, where the fewest word links cross - a
        cut none crosses if one fills at least `CLEAN_CUT` of what the
        fullest would, else the fullest, its translation cut in
        proportion. None: not worth it (little room left, and the pair
        has text), or not even one unit fits."""
        top_at, bottom_at, _, _ = starts
        top, bottom = segment.top, segment.bottom
        if not empty and width - max(top_at, bottom_at) < WORTH_FILLING * width:
            return None
        if top is None or bottom is None:
            piece = top if top is not None else bottom
            assert piece is not None
            at = top_at if top is not None else bottom_at
            cut = piece.measured.fitting(piece.first, piece.end, width - at)
            if cut <= piece.first or cut >= piece.end:
                return None
            return _halves(segment, cut if top else None, None if top else cut)
        said, meant = top.measured, bottom.measured
        most = said.fitting(top.first, top.end, width - top_at)
        most_meant = meant.fitting(bottom.first, bottom.end, width - bottom_at)
        if most <= top.first or most_meant <= bottom.first:
            return None
        if segment.freezes:
            return _halves(segment, most, most_meant)
        if not empty and (top.end - top.first < 2 or bottom.end - bottom.first < 2):
            return None
        if policy is Cut.PAIRED:
            p, q = _paired_break(segment, top, bottom, most, most_meant)
            return _halves(segment, p, q)
        whole_said, whole_meant = top.width, bottom.width
        # no more of what was said than of its translation: the wider
        # language fills the line, the other keeps in step with it
        share = meant.width(bottom.first, most_meant) / whole_meant
        while (
            most > top.first + 1
            and said.width(top.first, most) / whole_said > share + IN_STEP
        ):
            most -= 1
        spans = [
            (a, b, *pairs.translation)
            for pairs in segment.model.pairs
            for a, b in pairs.original
        ]
        fullest: tuple[int, int] | None = None
        for p in range(most, max(top.first, most - LOOK_BACK), -1):
            share = said.width(top.first, p) / whole_said if whole_said else 1.0
            wanted = share * whole_meant
            q_cut = _meant_cut(bottom, most_meant, wanted, None)
            if fullest is None:
                assert q_cut is not None
                fullest = (p, q_cut)
            if said.width(top.first, p) < CLEAN_CUT * said.width(top.first, most):
                break
            at = said.starts[p] if p < len(said.starts) else len(said.text)
            if any(a < at < b for a, b, _, _ in spans):
                continue  # inside a linked word
            low = max((d for _, b, _, d in spans if b <= at), default=0)
            high = min((c for a, _, c, _ in spans if a >= at), default=len(meant.text))
            if low > high:
                continue  # the links cross here
            clean = _meant_cut(bottom, most_meant, wanted, (low, high))
            if clean is not None and (p, clean) != (top.end, bottom.end):
                return _halves(segment, p, clean)
        if fullest is None or fullest == (top.end, bottom.end):
            return None
        return _halves(segment, *fullest)

    def _wrap_units(self, piece: _Piece, room: float) -> Iterator[_Piece]:
        """Split an oversized word only at a complete grapheme."""
        side = piece.measured
        first = piece.first
        for unit in range(first, piece.end):
            if side.word[unit] <= room + FIT:
                continue
            if unit > first:
                yield replace(piece, first=first, end=unit)
            first = unit + 1
            start, stop, after = side.units[unit]
            units = []
            for glyph in self.graphemes(side.text[start:stop]):
                end = start + len(glyph)
                units.append((start, end, after if end == stop else end))
                start = end
            above = (
                self.above(piece.side, side.language, side.text) if self.above else None
            )
            split = _Side(
                side.text, tuple(units), piece.side, side.language, self.fonts, above
            )
            if units:
                yield replace(piece, measured=split, first=0, end=len(units))
        if first < piece.end:
            yield piece if first == piece.first else replace(piece, first=first)

    def _wrapped(
        self,
        pieces: Sequence[tuple[_Piece, bool]],
        width: float,
        options: FlowOptions,
        more: bool,
    ) -> list[_Row]:
        """`pieces` (each with whether its clause ends with it), one
        stream, wrapped over the lines it needs."""
        found: list[_Row] = []
        if not pieces:
            return found
        row = _Row(pieces[0][0].side)
        for piece, ends in pieces:
            measured = piece.measured
            room = width - measured.continuation_width
            for group in self._wrap_units(piece, room):
                # The run already has cumulative unit widths. Add the whole
                # span that fits instead of building and joining a run per word.
                while True:
                    lead, mark = row.lead(group, options.join)
                    available = room - row.text_end - lead
                    stop = group.end
                    if group.width > available + FIT:
                        stop = group.measured.fitting(group.first, group.end, available)
                        if row.empty:  # even one oversized grapheme gets a line
                            stop = max(stop, group.first + 1)
                    if stop > group.first:
                        part = group if stop == group.end else replace(group, end=stop)
                        row.add(
                            part,
                            row.text_end + lead,
                            ends and part.chars[1] == piece.chars[1],
                            mark,
                        )
                        if stop == group.end:
                            break
                        group = replace(group, first=stop)
                    row.close(options.join, width, True, overflow=True)
                    found.append(row)
                    row = _Row(piece.side)
        row.close(options.join, width, more)
        found.append(row)
        return found

    def _placed(
        self,
        rows: Sequence[tuple[_Row, int, bool]],
        width: float,
        right: bool,
        top: float,
    ) -> Flowed:
        """The rows as lines, top to bottom: no room between the lines of
        one stream, the row gap under what was said, the pair gap between
        line pairs. `right`: each line against the right edge."""
        lines: list[FlowLine] = []
        y = top
        before: tuple[int, RowKind] | None = None
        for row, pair, _ in rows:
            if before is not None:
                if before[0] != pair:
                    y += self.gaps.pair
                elif before[1] is not row.side:
                    y += self.gaps.row
            shift = max(0.0, width - row.end) if right else 0.0
            runs = row.runs
            joins = row.joins
            if shift:
                runs = [Run(r.caption, r.words, r.x + shift, r.width) for r in runs]
                joins = [x + shift for x in joins]
            height = row.ascent + row.below
            lines.append(
                FlowLine(
                    row.side,
                    tuple(runs),
                    tuple(joins),
                    row.end + shift,
                    y,
                    row.ascent,
                    height,
                    pair,
                    row.continues,
                )
            )
            y += height
            before = (pair, row.side)
        return Flowed(tuple(lines), y, width)
