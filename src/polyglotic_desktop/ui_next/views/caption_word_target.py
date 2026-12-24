"""Resolve a committed caption hit or held range for a delayed menu choice."""

from bisect import bisect_left
from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from polyglotic_desktop.core.listening.display import RowKind
from polyglotic_desktop.core.listening.selection import Selection, row_span
from polyglotic_desktop.core.shared import WordStatus
from polyglotic_desktop.ui_next.views.captions import CaptionLines, Line
from polyglotic_desktop.ui_next.views.learning_ink import _said
from polyglotic_desktop.ui_next.views.word_actions import (
    Selection as WordSelection,
)
from polyglotic_desktop.ui_next.views.word_actions import (
    WordActions,
    WordRange,
    _original,
)


def _current(view: CaptionLines, lines: tuple[Line, ...]) -> bool:
    # Unsplit captions can keep both key and revision through a correction.
    # Require the same immutable lines, including any between the endpoints.
    shown = view.lines
    start = bisect_left(shown, lines[0].key, key=lambda line: line.key)
    return start + len(lines) <= len(shown) and all(
        shown[start + i] is line for i, line in enumerate(lines)
    )


@dataclass(frozen=True)
class CaptionWordTarget:
    actions: WordActions
    words: WordSelection
    lines: tuple[Line, ...]
    held: Selection | None = None

    @property
    def count(self) -> int:
        return self.words.count

    def mark(
        self, view: CaptionLines, held: Selection | None, status: WordStatus
    ) -> bool:
        if held != self.held or not _current(view, self.lines):
            return False
        return self.actions.mark(self.words, self.words.ranges, status, view.fallbacks)


def resolve_word_selection(
    actions: WordActions,
    line: Line,
    row: int,
    index: int,
    fallbacks: Sequence[str],
) -> WordSelection | None:
    """Resolve one spoken-word click into a single-word selection, if valid."""
    original = _original(line, row)
    if (
        original is None
        or not 0 <= index < len(original.text)
        or original.text[index].isspace()
        or actions._owner(original.language) is None
    ):
        return None
    span = actions.learner.word_at(original.text, index, original.language)
    if span is None or not span[0] <= index < span[1]:
        return None
    part = WordRange(line, row, *span, tuple(_said(line, row)))
    words = actions.selection((part,), fallbacks)
    return words if words is not None and words.count == 1 else None


def caption_word(
    actions: WordActions, view: CaptionLines, line: Line, row: int, index: int
) -> CaptionWordTarget | None:
    if not _current(view, (line,)):
        return None
    words = resolve_word_selection(actions, line, row, index, view.fallbacks)
    return CaptionWordTarget(actions, words, (line,)) if words is not None else None


def caption_selection(
    actions: WordActions, view: CaptionLines, painted: Iterable[Line], held: Selection
) -> CaptionWordTarget | None:
    first, last = sorted((held.anchor.reading_order, held.focus.reading_order))
    lines = tuple(line for line in painted if first[0] <= line.key <= last[0])
    if not lines or not _current(view, lines):
        return None
    # Copy clips to revised text. A mark needs both exact row carets.
    for place, line in ((first, lines[0]), (last, lines[-1])):
        key, clause, side, offset = place
        wanted_kind = RowKind.TRANSLATION if side else RowKind.ORIGINAL
        if line.key != key or not any(
            row.clause == clause
            and row.kind is wanted_kind
            and 0 <= offset <= len(row.text)
            for row in line.rows
        ):
            return None
    start, end = (first[:3], first[-1]), (last[:3], last[-1])
    parts = []
    for line in lines:
        for index, row in enumerate(line.rows):
            position = line.key, row.clause, int(row.kind is RowKind.TRANSLATION)
            span = row_span(position, len(row.text), start, end)
            if span is not None:
                parts.append(WordRange(line, index, *span, tuple(_said(line, index))))
    words = actions.selection(tuple(parts), view.fallbacks)
    return CaptionWordTarget(actions, words, lines, held) if words else None
