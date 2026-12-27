"""Selecting and copying in a caption window (decision 0150 and decision 0177).

Keep endpoints in caption text so rewrapping preserves the selection.
Use displayed rows for both highlighting and copying to exclude hidden
translations and the trailing live ellipsis.

An event filter handles copy and dismissal in the app. While a selection
is held, a supplied key-state reader can also detect the copy shortcut,
Escape and outside clicks without taking focus from another app.

Never log selected text. Copy sends it only to the clipboard.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Iterable, Iterator, Sequence
from contextlib import suppress
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Protocol

from PySide6.QtCore import QEvent, QObject, QPoint, QPointF, QRectF, Qt, QTimer
from PySide6.QtGui import QCursor, QKeyEvent
from PySide6.QtWidgets import QApplication, QWidget

from polyglotic_desktop.core.learning.lookups import LookupContext, lookup_context
from polyglotic_desktop.core.listening.display import LIVE_TRAIL, clause_versions
from polyglotic_desktop.core.listening.selection import (
    Place,
    caption_copy,
    caption_ranges,
)
from polyglotic_desktop.ui_next.kit.copying import copy_key_is_ours, copy_quietly
from polyglotic_desktop.ui_next.render.caption_layout import (
    LaidLine,
    LaidRow,
    span_rects,
)
from polyglotic_desktop.ui_next.views.captions import Line
from polyglotic_desktop.ui_next.views.lookup import Learner, WordAt, with_counterpart
from polyglotic_desktop.ui_next.views.placement import Rect

if TYPE_CHECKING:
    from polyglotic_desktop.core.listening.caption_model import Words
    from polyglotic_desktop.core.listening.display import CaptionRow, RowKind
    from polyglotic_desktop.core.listening.history import Caption
    from polyglotic_desktop.core.listening.selection import Selection
    from polyglotic_desktop.ports.system import KeyState

POLL_MS = 40
"""How often Windows' key state is read while a selection is held (the
lookup card's)."""
PADDING = (-3.0, 0.0, 3.0, 0.0)
"""Around each run of held words, as around a hovered word."""

Placed = Sequence[tuple[Line, LaidLine, QRectF]]
"""What a canvas last drew: each line, laid out, and where."""


class _WordCard(Protocol):
    """Only the lookup interactions driven by a marked span."""

    @property
    def pinned(self) -> bool: ...
    def showing(self, key: tuple[int, int, int, int]) -> bool: ...
    def hover_kept(self) -> None: ...
    def hover(self, word: WordAt, source: QWidget) -> None: ...
    def following(self, source: QWidget) -> tuple[int, int, int, int] | None: ...
    def follow(self, word: WordAt, source: QWidget) -> None: ...


class CaptionDetails(Protocol):
    def caption(self, key: int) -> Caption | None: ...

    @property
    def fallbacks(self) -> tuple[str, ...]: ...


@dataclass(frozen=True)
class Marked:
    """Characters `[start, end)` of row `row` of the line `key`."""

    key: int
    row: int
    start: int
    end: int
    revision: int | None = field(default=None, compare=False)

    def matches(self, line: Line) -> bool:
        """True when this mark targets `line` and was not captured before reuse."""
        return self.key == line.key and (
            self.revision is None or self.revision == line.revision
        )

    @classmethod
    def from_hit(
        cls, learner: Learner, line: Line, row: LaidRow, text: str, index: int
    ) -> Marked | None:
        """Use the renderer's character hit to find a drawable word span."""
        if not 0 <= index < len(text):
            return None
        span = learner.word_at(text, index, row.row.language)
        if span is None or span[0] >= span[1]:
            return None
        return cls(line.key, row.index, *span, revision=line.revision)

    def hover_card(
        self,
        card: _WordCard | None,
        owner: QWidget,
        word_at: Callable[[Marked], WordAt | None],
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
        card: _WordCard | None,
        owner: QWidget,
        word_at: Callable[[Marked], WordAt | None],
    ) -> None:
        """Read a followed word again after its drawn caption changes.

        The card's Here line can appear once speech or translation arrives.
        If the line is no longer drawn, keep the card as it was.
        """
        if card is None or (key := card.following(owner)) is None:
            return
        if (found := word_at(Marked(*key))) is not None:
            card.follow(found, owner)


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


type CharacterHit = tuple[Line, LaidRow, QPointF, int]


def marked_from_hit(
    learner: Learner | None, hit: CharacterHit | None, *, composed: bool = False
) -> Marked | None:
    """Resolve a painted character against the text its index refers to."""
    if learner is None or hit is None:
        return None
    line, row, _, index = hit
    text = line.rows[row.index].text if composed else row.row.text
    return Marked.from_hit(learner, line, row, text, index)


def word_at_for_surface(
    widget: QWidget,
    marked: Marked,
    shown: tuple[Line, LaidRow, QPointF] | None,
    captions: CaptionDetails,
    placed: Sequence[tuple[Line, LaidLine, QPointF | QRectF]],
    viewport: QRectF,
    area_at: Callable[[Rect], Rect],
    *,
    composed: bool = False,
) -> WordAt | None:
    """Combine a drawn word's screen bounds, nearby lines and lookup context.

    Live captions can split a source row across fragments. Transcripts
    anchor to the translated rectangles of the whole laid-out row.
    """
    if shown is None:
        return None
    line, row, origin = shown
    if composed:
        text = line.rows[row.index].text
        anchors = lookup_span(widget, row.rectangles(marked.start, marked.end), origin)
    else:
        text = row.row.text
        pieces = span_rects(row.layout, marked.start, marked.end)
        anchors = lookup_span(widget, [piece.translated(origin) for piece in pieces])
    if anchors is None:
        return None
    word, reading = anchors
    area = area_at(word)
    lines = visible_line_rects(placed, viewport, widget.mapToGlobal(QPoint(0, 0)))
    return marked.lookup_word(
        text,
        line,
        row.row,
        captions.caption(line.key),
        (word, reading, area),
        captions.fallbacks,
        lines,
    )


def _display_rows(line: Line) -> Iterator[tuple[int, RowKind, str]]:
    """Use the visible sides, including a fallback translation if one is shown.
    Hidden sides are absent. Leave off a live caption's trailing ellipsis.
    """
    by_side = {(row.clause, row.kind): row.text for row in line.rows}
    for clause, side in sorted(by_side):
        text = by_side[clause, side]
        yield clause, side, text.removesuffix(LIVE_TRAIL) if line.live else text


def place_at(
    placed: Placed,
    pos: QPointF,
    top: float,
    *,
    side: RowKind | None = None,
) -> Place | None:
    """The place in the drawn text nearest `pos`: on the nearest line of
    text (above or below it, the nearest by height; beside it, by width),
    between the characters the mouse is between. Lines above `top` (under
    the band) aren't drawn, so aren't there. None with no text drawn."""
    best: tuple[tuple[float, float, float], Place] | None = None
    for line, laid, rect in placed:
        for row in laid.rows:
            if side is not None and row.row.kind is not side:
                continue
            layout = row.layout
            origin = QPointF(rect.x(), rect.y() + row.top)
            length = len(row.row.text.removesuffix(LIVE_TRAIL))
            for n in range(layout.lineCount()):
                text_line = layout.lineAt(n)
                box = QRectF(
                    origin.x() + text_line.x(),
                    origin.y() + text_line.y(),
                    text_line.naturalTextWidth(),
                    text_line.height(),
                )
                if box.bottom() <= top:
                    continue
                down = max(box.top() - pos.y(), 0.0, pos.y() - box.bottom())
                across = max(box.left() - pos.x(), 0.0, pos.x() - box.right())
                # Wrapped fragments can have vertically overlapping natural
                # boxes (especially when a reading band tightens the rows).
                # Their centres disambiguate the visual row before horizontal
                # distance chooses the nearest caret.
                centre = abs(box.center().y() - pos.y())
                distance = (down, centre, across)
                if best is not None and distance >= best[0]:
                    continue
                char = text_line.xToCursor(pos.x() - origin.x())
                place = Place(
                    line.key,
                    row.row.clause,
                    min(row.source_index(char), row.start + length),
                    row.row.kind,
                )
                best = (distance, place)
    return best[1] if best is not None else None


def lookup_span(
    widget: QWidget, pieces: Sequence[QRectF], origin: QPointF | None = None
) -> tuple[Rect, Rect] | None:
    """The word's box and the full-width band of text lines it is on."""
    if not pieces:
        return None
    word = pieces[0]
    for piece in pieces[1:]:
        word = word.united(piece)
    top, height = word.top(), word.height()
    if origin is not None:
        # Live Caption's fragments are local to the composed row. Reserve the
        # whole reading band, including its zero-width text fragments.
        first = min(piece.top() for piece in pieces)
        top = origin.y() + first
        height = max(piece.bottom() for piece in pieces) - first
        word = word.translated(origin)
    return _screen_rect(widget, word), _screen_rect(
        widget, QRectF(0, top, widget.width(), height)
    )


def _screen_rect(widget: QWidget, rect: QRectF) -> Rect:
    at = widget.mapToGlobal(rect.topLeft().toPoint())
    return Rect(at.x(), at.y(), round(rect.width()), round(rect.height()))


def held_words(lines: Iterable[Line], selection: Selection) -> dict[int, list[Words]]:
    """The words `selection` holds in `lines`, by line key."""
    found: dict[int, list[Words]] = {}
    for key, words, _ in caption_ranges(lines, selection, _display_rows):
        found.setdefault(key, []).append(words)
    return found


def word_rects(laid: LaidLine, words: Sequence[Words]) -> list[QRectF]:
    """Where `words` of a line laid out as `laid` are drawn, from its top
    left: a rectangle per line of text each run of them is on."""
    found = []
    for each in words:
        for row in laid.rows:
            if (row.row.clause, row.row.kind) == (each.clause, each.side):
                for rect in row.rectangles(each.start, each.end):
                    found.append(rect.translated(0.0, row.top).adjusted(*PADDING))
    return found


def held_rects(placed: Placed, selection: Selection) -> list[QRectF]:
    """Where the held words are drawn now, in the canvas."""
    held = held_words((line for line, _, _ in placed), selection)
    return [
        rect.translated(where.x(), where.y())
        for line, laid, where in placed
        for rect in word_rects(laid, held.get(line.key, ()))
    ]


class HeldSelection(QObject):
    """A caption window's selection, from the drag's release until a click
    elsewhere or Esc: copied by a right-click on it or by Ctrl+C. `window`
    is the caption window (or column) it's in; `captions` gives the
    window's captions as shown, oldest first; `copy_is_cards` says the
    lookup card has Ctrl+C now (pinned, by a phrase from this selection);
    `changed` repaints it."""

    def __init__(
        self,
        window: QWidget,
        captions: Callable[[], Sequence[Line]],
        keys: KeyState | None,
        copy_is_cards: Callable[[], bool],
        changed: Callable[[], None],
    ) -> None:
        super().__init__(window)
        self.window = window
        self.captions = captions
        self.keys = keys
        self.copy_is_cards = copy_is_cards
        self.changed = changed
        self.selection: Selection | None = None
        """What's selected: drawn while it's dragged, then held."""
        self.keeps: list[QWidget] = []
        """Windows of its own whose clicks don't let go of it: the card
        that saves it as a sentence."""
        self.watching = False
        self._poll = QTimer(self, interval=POLL_MS)
        self._poll.timeout.connect(self._look_at_keys)

    def draw(self, selection: Selection) -> None:
        """`selection` being dragged out: drawn, not yet held."""
        if selection != self.selection:
            self.selection = selection
            self.changed()

    def hold(self, selection: Selection | None = None) -> None:
        """The drag let go of: `selection` (or the one drawn) held until a
        click elsewhere or Esc."""
        if selection is not None:
            self.draw(selection)
        if self.selection is None or self.watching:
            return
        self.watching = True
        app = QApplication.instance()
        if app is not None:
            app.installEventFilter(self)
        if self.keys is not None:
            for name in ("escape", "mouse", "copy"):
                with suppress(KeyError):
                    self.keys(name)  # forget the presses of the drag itself
            self._poll.start()

    def clear(self) -> None:
        if self.watching:
            self.watching = False
            app = QApplication.instance()
            if app is not None:
                app.removeEventFilter(self)
            self._poll.stop()
        if self.selection is not None:
            self.selection = None
            self.changed()

    def original_bounds(self) -> tuple[int, int, int, int] | None:
        from polyglotic_desktop.ui_next.views.save_strip_lines import original_bounds

        if self.selection is None:
            return None
        lines = self.captions()
        held = held_words(lines, self.selection)
        return original_bounds(
            (line, index, span.start, span.end)
            for line in lines
            for span in held.get(line.key, ())
            for index, row in enumerate(line.rows)
            if (row.clause, row.kind) == (span.clause, span.side)
        )

    def text(self) -> str:
        if self.selection is None:
            return ""
        return caption_copy(
            caption_ranges(self.captions(), self.selection, _display_rows)
        )

    def copy(self, at: QPoint | None = None) -> bool:
        """The held words to the clipboard, with the themed toast near `at`
        (or near the bottom of the window when `at` is None); False with none held."""
        text = self.text()
        if not text:
            return False
        copy_quietly(text, at, self.window)
        return True

    def _over_window(self, at: QPoint) -> bool:
        return self.window.rect().contains(self.window.mapFromGlobal(at))

    def _copy_pressed(self) -> bool:
        keys = self.keys
        if keys is None:
            return False
        try:
            return keys("copy")
        except KeyError:
            return False

    def _look_at_keys(self) -> None:
        """Over another app (a game or browser has the keyboard): Esc, or a
        click that isn't on this app's windows, lets go of it; Ctrl+C (Cmd+C
        on macOS) copies the held selection."""
        keys = self.keys
        if keys is None or self.selection is None:
            return
        if keys("escape"):
            self.clear()
            return
        if (
            QApplication.activeWindow() is None
            and not self.copy_is_cards()
            and self._copy_pressed()
        ):
            self.copy(None)
        if keys("mouse"):
            at = QCursor.pos()
            if not self._over_window(at) and QApplication.widgetAt(at) is None:
                self.clear()

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        """While held, in this app: Esc and a click on another of its
        windows let go of it; Ctrl+C copies it."""
        kind = event.type()
        if kind == QEvent.Type.KeyPress and isinstance(event, QKeyEvent):
            if event.key() == Qt.Key.Key_Escape:
                self.clear()
            elif copy_key_is_ours(event, self.window) and not self.copy_is_cards():
                return self.copy(None)
        elif (
            kind == QEvent.Type.MouseButtonPress
            and isinstance(watched, QWidget)
            and watched is not self.window
            and not self.window.isAncestorOf(watched)
            and watched.window() not in self.keeps
        ):
            self.clear()
        return False


def visible_line_rects(
    placed: Sequence[tuple[Line, LaidLine, QPointF | QRectF]],
    viewport: QRectF,
    origin: QPoint,
) -> tuple[Rect, ...]:
    """Screen-space bounds of each visible text line and label in `placed`."""
    v_top, v_bottom, ox, oy = viewport.top(), viewport.bottom(), origin.x(), origin.y()
    found: list[Rect] = []
    for _, laid, at in placed:
        boxes: list[tuple[float, float, float, float]] = []
        if laid.label is not None:
            b = laid.label.boundingRect()
            boxes.append((b.x(), b.top(), b.width(), b.bottom()))
        for row in laid.rows:
            for i in range(row.layout.lineCount()):
                tl = row.layout.lineAt(i)
                nat = tl.naturalTextRect()
                boxes.append(
                    (
                        nat.x(),
                        row.top + tl.y() - row.band,
                        nat.width(),
                        row.top + tl.y() + tl.height() + row.below_band,
                    )
                )
        for x, top, width, bottom in boxes:
            lo, hi = max(at.y() + top, v_top), min(at.y() + bottom, v_bottom)
            if hi > lo and width > 0:
                y0, y1 = math.floor(lo), math.ceil(hi)
                found.append(
                    Rect(
                        ox + math.floor(at.x() + x), oy + y0, math.ceil(width), y1 - y0
                    )
                )
    return tuple(found)
