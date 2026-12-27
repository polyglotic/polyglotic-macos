"""What the learner dragged across in a caption window, as places in its
captions.

- **A place** (`Place`): a point in a window's captions - before a
  character of one clause's text on one side, in the caption with the
  history's key. Never a line or a pixel on the screen.
- **A selection** (`Selection`): from the place the drag began to the
  place it is, through every rendered row in visual reading order.
- **What it holds** (`selected`) is asked of the captions as they are now,
  so it is the same words after a resize, in another layout, and when its
  captions grow; a caption withdrawn or gone from the window has none.
- **Its text** (`selected_text`): a caption a line - two, what was said
  and then its translation, when both sides are held - its clauses joined
  as the transcript joins them (decision 0126).

Works on any captions that give a key and each clause's text by side
(`CaptionText`): the caption model does (`caption_model.CaptionModel`),
and so do the rows a window shows. Plain values, no Qt. Holds caption
text: never log it.
"""

from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import dataclass
from typing import Protocol

from polyglotic_desktop.core.listening.caption_model import Words
from polyglotic_desktop.core.listening.display import RowKind
from polyglotic_desktop.core.listening.history import join_text


class ClauseText(Protocol):
    """A clause's text on each side ("" for none)."""

    def text(self, side: RowKind) -> str: ...


class KeyedCaption(Protocol):
    """A caption identified by its stable history key."""

    @property
    def key(self) -> int: ...


class CaptionText(KeyedCaption, Protocol):
    """A caption's key (the caption history's) and its clauses."""

    @property
    def clauses(self) -> Sequence[ClauseText]: ...


@dataclass(frozen=True, slots=True)
class Place:
    """Before character `char` of clause `clause`'s text on `side`, in the
    caption with the history's key `caption`. Ordered as they are read:
    by caption, clause, character."""

    caption: int
    clause: int
    char: int
    side: RowKind = RowKind.ORIGINAL

    @property
    def reading_order(self) -> tuple[int, int, int, int]:
        """Its visual order: original then translation within a clause."""
        side = 0 if self.side is RowKind.ORIGINAL else 1
        return self.caption, self.clause, side, self.char


@dataclass(frozen=True, slots=True)
class Selection:
    """From `anchor` (where the drag began) to `focus` (where it is)."""

    anchor: Place
    focus: Place


RowPlace = tuple[tuple[int, ...], int]


def row_span(
    row: tuple[int, ...],
    length: int,
    first: RowPlace,
    last: RowPlace,
    *,
    clip: bool = False,
) -> tuple[int, int] | None:
    """The selected offsets in a row. Carets end in a character offset.

    Caption selections clip to revised text. Transcript keeps its offsets
    for the caller that reads or draws the selection.
    """
    first_row, first_char = first
    last_row, last_char = last
    if not first_row <= row <= last_row:
        return None
    start = first_char if row == first_row else 0
    end = last_char if row == last_row else length
    if clip:
        start, end = min(start, length), min(end, length)
    return (start, end) if start < end else None


def caption_ranges[C: KeyedCaption](
    captions: Iterable[C],
    selection: Selection,
    rows: Callable[[C], Iterable[tuple[int, RowKind, str]]],
) -> Iterator[tuple[int, Words, str]]:
    """Selected spans over the original and translated text of each caption.

    When anchor and focus are on the same side (e.g. dragging across original
    lines), intervening rows on the opposite side are skipped so copying
    across caption lines does not pull in translations (or vice versa).
    """
    only_side = (
        selection.anchor.side if selection.anchor.side is selection.focus.side else None
    )
    first, last = sorted(
        (selection.anchor.reading_order, selection.focus.reading_order)
    )
    start, end = (first[:3], first[-1]), (last[:3], last[-1])
    for caption in captions:
        key = caption.key
        if first[0] <= key <= last[0]:
            for clause, side, text in rows(caption):
                if only_side is not None and side is not only_side:
                    continue
                row = key, clause, int(side is RowKind.TRANSLATION)
                if (
                    span := row_span(row, len(text), start, end, clip=True)
                ) is not None:
                    yield key, Words(side, clause, *span), text


def _clause_texts(caption: CaptionText) -> Iterator[tuple[int, RowKind, str]]:
    for n, clause in enumerate(caption.clauses):
        for side in (RowKind.ORIGINAL, RowKind.TRANSLATION):
            yield n, side, clause.text(side)


def selected(
    captions: Sequence[CaptionText], selection: Selection
) -> list[tuple[int, Words]]:
    """The words `selection` holds now, in reading order: each the key of
    its caption and a place in it. Clipped to what the captions hold - a
    caption withdrawn or gone has none, a clause rewritten shorter ends
    where its text does. `captions` oldest first."""
    return [
        (key, words)
        for key, words, _ in caption_ranges(captions, selection, _clause_texts)
    ]


def selected_text(captions: Sequence[CaptionText], selection: Selection) -> str:
    """`selection` as text to copy: each caption on a line of its own - or
    two, what was said and then its translation, when it holds both
    sides - its clauses joined as the transcript joins them."""
    return caption_copy(caption_ranges(captions, selection, _clause_texts))


def caption_copy(ranges: Iterable[tuple[int, Words, str]]) -> str:
    """Join the selected clauses on each side of a caption for Copy."""
    lines: dict[tuple[int, RowKind], list[str]] = {}
    for key, words, text in ranges:
        lines.setdefault((key, words.side), []).append(text[words.start : words.end])
    return "\n".join(
        joined for pieces in lines.values() if (joined := join_text(pieces))
    )
