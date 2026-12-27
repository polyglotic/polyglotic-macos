"""Convert surface-specific drag endpoints into held text and save-strip bounds."""

from __future__ import annotations

import bisect
from collections.abc import Sequence
from dataclasses import replace
from typing import TYPE_CHECKING

from polyglotic_desktop.core.listening.display import RowKind
from polyglotic_desktop.core.listening.selection import Place, Selection
from polyglotic_desktop.ui_next.caption.gestures import RangeSelect
from polyglotic_desktop.ui_next.caption.pointer_state import _Selecting
from polyglotic_desktop.ui_next.render.caption_selection import (
    CharacterHit,
    HeldSelection,
    Marked,
    held_rects,
    place_at,
)
from polyglotic_desktop.ui_next.views.captions import Line
from polyglotic_desktop.ui_next.views.transcript import (
    Spot,
    selected_spans,
    selected_text,
    selection_side,
)

if TYPE_CHECKING:
    from PySide6.QtCore import QPointF

    from polyglotic_desktop.ui_next.caption.canvas import Canvas

type Bounds = tuple[int, int, int, int]


def anchor_at(hit: CharacterHit, word: Marked | None) -> _Selecting | None:
    line, row, _, index = hit
    if word is not None:
        return _Selecting(word, index)
    # Punctuation can anchor a reversed selection without opening the dictionary.
    if 0 <= index < len(line.rows[row.index].text):
        return _Selecting(
            Marked(line.key, row.index, index, index + 1), index, lookup=False
        )
    return None


def inclusive_range(start: Place, to: Place) -> Selection:
    """Include the characters at both ends, preserving drag direction."""
    if to.reading_order >= start.reading_order:
        return Selection(start, replace(to, char=to.char + 1))
    return Selection(replace(start, char=start.char + 1), to)


def is_phrase(text: str) -> bool:
    return " " in text.strip()


def transcript_bounds(
    lines: Sequence[Line], one: Spot | None, other: Spot | None
) -> Bounds | None:
    if one is None or other is None or one == other:
        return None
    if one[0] == other[0] and not is_phrase(selected_text(lines, one, other)):
        return None

    from polyglotic_desktop.ui_next.views.save_strip_lines import original_bounds

    anchor, head = sorted((one, other))
    side = selection_side(lines, anchor, head)
    first = bisect.bisect_left(lines, anchor[0], key=lambda line: line.key)
    stop = bisect.bisect_right(lines, head[0], key=lambda line: line.key)
    return original_bounds(
        (line, index, start, end)
        for line in lines[first:stop]
        for index, start, end in selected_spans(line, anchor, head, side=side)
    )


class CaptionSelection:
    def __init__(self, canvas: Canvas, held: HeldSelection) -> None:
        self.canvas = canvas
        self.held = held

    def contains(self, pos: QPointF) -> bool:
        chosen = self.held.selection
        return chosen is not None and any(
            rect.contains(pos) for rect in held_rects(self.canvas.placed, chosen)
        )

    def hold_word(self, word: Marked) -> RowKind | None:
        shown = self.canvas._layout.shown_row(
            word.key, word.row, (word.start, word.end)
        )
        if shown is None:
            return None
        row = shown[1].row
        self.held.hold(
            Selection(
                Place(word.key, row.clause, word.start, row.kind),
                Place(word.key, row.clause, word.end, row.kind),
            )
        )
        return row.kind

    def extend(self, selecting: RangeSelect[_Selecting], pos: QPointF) -> bool:
        """Return whether the pointer should change to the text cursor."""
        anchor = selecting.anchor
        word = anchor.word
        canvas = self.canvas
        shown = canvas._layout.shown_row(word.key, word.row, (word.start, word.end))
        if shown is None:
            return False
        line, row, origin = shown
        to = place_at(canvas.placed, pos, canvas.clear_top, side=row.row.kind)
        if to is None:  # A fragment scrolled away. Keep the last precise range.
            return False
        if (to.caption, to.clause, to.side) != (word.key, row.row.clause, row.row.kind):
            selecting.across = True
            canvas.selection = None
            start = Place(word.key, row.row.clause, anchor.anchor, row.row.kind)
            self.held.draw(inclusive_range(start, to))
            return True
        if selecting.across:
            selecting.across = False
            self.held.clear()
        # Wrapped rows can put the caret in a different visual fragment.
        fragment = canvas._layout.shown_row(word.key, word.row, (to.char, to.char + 1))
        if fragment is not None:
            _, row, origin = fragment
        current = canvas._layout.char_at(row, origin, pos)
        low, high = sorted((anchor.anchor, current))
        selection = Marked(
            word.key, word.row, low, min(high + 1, len(line.rows[row.index].text))
        )
        if selection == canvas.selection:
            return False
        canvas.selection = selection
        canvas.update()
        return True

    def finish(
        self, selecting: RangeSelect[_Selecting], *, can_save: bool
    ) -> Bounds | None:
        """Hold the highlight for copy and return original text eligible for saving."""
        if selecting.across:
            self.held.hold()
            return self.held.original_bounds() if can_save else None
        selection, self.canvas.selection = self.canvas.selection, None
        if selection is not None:
            kind = self.hold_word(selection)
            self.canvas.update()
            if kind is RowKind.ORIGINAL and can_save and is_phrase(self.held.text()):
                return self.held.original_bounds()
        return None
