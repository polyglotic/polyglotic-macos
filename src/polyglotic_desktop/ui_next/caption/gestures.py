"""Pointer ownership and hover decisions shared by caption surfaces."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum, auto
from typing import TYPE_CHECKING

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QApplication

from polyglotic_desktop.core.listening.display import WordLinks
from polyglotic_desktop.ui_next.caption.pointer_state import _Drag, _PointerHit
from polyglotic_desktop.ui_next.render.caption_selection import (
    CharacterHit,
    Marked,
    marked_from_hit,
)
from polyglotic_desktop.ui_next.views.placement import Edge

if TYPE_CHECKING:
    from PySide6.QtCore import QPoint, QPointF, QRect
    from PySide6.QtGui import QWheelEvent
    from PySide6.QtWidgets import QWidget

    from polyglotic_desktop.ui_next.lookup_card import LookupCard
    from polyglotic_desktop.ui_next.render.caption_marks import CaptionMarks
    from polyglotic_desktop.ui_next.views.lookup import Learner, WordAt


class Motion(Enum):
    IDLE = auto()
    SCROLLING = auto()


@dataclass(frozen=True, slots=True)
class PinPending[T]:
    press: QPointF
    anchor: T


@dataclass(slots=True)
class RangeSelect[T]:
    anchor: T
    across: bool = False


class Gestures[T]:
    """One owner for a primary press. Native and joined moves finish on their host."""

    def __init__(self) -> None:
        self.state: Motion | _Drag | PinPending[T] | RangeSelect[T] = Motion.IDLE

    @property
    def drag(self) -> _Drag | None:
        return self.state if isinstance(self.state, _Drag) else None

    @property
    def selecting(self) -> bool:
        return isinstance(self.state, (PinPending, RangeSelect))

    @property
    def anchor(self) -> T | None:
        state = self.state
        return state.anchor if isinstance(state, (PinPending, RangeSelect)) else None

    def pressed(self, host_dragging: bool) -> bool:
        return host_dragging or self.drag is not None or self.selecting

    def drag_window(self, drag: _Drag | None) -> None:
        if drag is not None:
            self.state = drag
        elif self.drag is not None:
            self.state = Motion.IDLE

    def press(self, pos: QPointF, anchor: T) -> None:
        self.state = PinPending(pos, anchor)

    def extend(self, pos: QPointF, distance: int) -> RangeSelect[T] | None:
        state = self.state
        if isinstance(state, PinPending):
            if (pos - state.press).manhattanLength() < distance:
                return None
            self.state = state = RangeSelect(state.anchor)
        return state if isinstance(state, RangeSelect) else None

    def end_selection(self) -> PinPending[T] | RangeSelect[T] | None:
        state = self.state
        if not isinstance(state, (PinPending, RangeSelect)):
            return None
        self.state = Motion.IDLE
        return state

    def scroll(self) -> None:
        if self.state is Motion.IDLE:
            self.state = Motion.SCROLLING

    def end_scroll(self) -> None:
        if self.state is Motion.SCROLLING:
            self.state = Motion.IDLE


def drag_distance() -> int:
    return QApplication.startDragDistance()


def pointer_hit(
    pos: QPointF,
    divider: int | None,
    edges: Edge,
    band: bool,
    hit: Callable[[QPointF], CharacterHit | None],
) -> _PointerHit:
    """Only unobstructed content needs a glyph hit, at full subpixel precision."""
    character = hit(pos) if divider is None and not edges and not band else None
    return _PointerHit(pos, divider, edges, band, character)


def near_scroll_bar(pos: QPointF, rect: QRect, width: float) -> bool:
    return (
        pos.x() >= rect.right() + 1 - width and rect.top() <= pos.y() <= rect.bottom()
    )


class Hover(Enum):
    EDGE = auto()
    LEFT = auto()
    BAR = auto()
    ACTIONS = auto()
    CONTENT = auto()


class PointerWatch:
    """Recover missed moves and leaves, including on a faded click-through window."""

    def __init__(self, owner: QWidget, check_ms: int, poll_ms: int, rest: int) -> None:
        self.still_over = QTimer(owner, interval=check_ms)
        self.poll = QTimer(owner, interval=poll_ms)
        self.target = Hover.LEFT
        self.last: QPoint | None = None
        self._rest = rest
        self._looks = 0

    @property
    def pointed(self) -> bool:
        return self._looks >= self._rest

    def watch_faded(self) -> None:
        if not self.poll.isActive():
            self._looks = 0
            self.poll.start()

    def observe(self, inside: bool) -> bool:
        was = self.pointed
        self._looks = self._looks + 1 if inside else 0
        return was != self.pointed

    def stop(self) -> None:
        self.poll.stop()
        self._looks = 0

    def leave(self) -> None:
        self.target = Hover.LEFT
        self.last = None
        self.still_over.stop()

    @property
    def over_bar(self) -> bool:
        return self.target in (Hover.EDGE, Hover.BAR)

    def track_content(self, near_bar: bool) -> bool:
        """Return whether the pointer started or stopped keeping the bar visible."""
        was = self.over_bar
        self.target = Hover.EDGE if near_bar else Hover.CONTENT
        return was != near_bar

    def probe(
        self, at: QPoint, inside: bool, owner: QWidget, bar: QWidget, actions: QWidget
    ) -> Hover | None:
        if not inside:
            return Hover.LEFT
        if at == self.last:
            return None
        target = QApplication.widgetAt(at)
        if target is None or target.window() is not owner:
            return Hover.LEFT
        self.last = at
        if target is bar:
            self.target = Hover.BAR
        elif target is actions or actions.isAncestorOf(target):
            self.target = Hover.ACTIONS
        else:
            return (
                Hover.CONTENT
            )  # The window checks the scroll edge in local coordinates.
        return self.target


def hover_targets(
    learner: Learner | None,
    hit: CharacterHit | None,
    *,
    composed: bool = False,
    marks: CaptionMarks | None = None,
) -> tuple[Marked | None, Marked | None]:
    """A lookup takes priority over a paint-only word link."""
    word = marked_from_hit(learner, hit, composed=composed)
    if (
        word is not None
        or hit is None
        or marks is None
        or marks.word_links is WordLinks.OFF
    ):
        return word, None
    line, row, _, index = hit
    if row.row.links:
        hidden = marks.hidden_links(line)
        for linked in row.row.links:
            if (
                linked.start <= index < linked.end
                and (row.row.clause, linked.link) not in hidden
            ):
                return None, Marked(line.key, row.index, linked.start, linked.end)
    return None, None


def hover_card(
    owner: QWidget,
    card: LookupCard | None,
    word: Marked | None,
    word_at: Callable[[Marked], WordAt | None],
) -> None:
    if word is not None:
        word.hover_card(card, owner, word_at)
    elif card is not None:
        card.unhover()


def pin(owner: QWidget, card: LookupCard | None, found: WordAt | None) -> None:
    if found is not None and card is not None:
        card.pin(found, owner)


def wheel_zoom(
    event: QWheelEvent, step: Callable[[int], None], *, meta: bool = False
) -> bool:
    keys = Qt.KeyboardModifier.ControlModifier
    if meta:
        keys |= Qt.KeyboardModifier.MetaModifier
    if not event.modifiers() & keys:
        return False
    delta = event.angleDelta().y()
    if delta:
        step(1 if delta > 0 else -1)
    event.accept()
    return True
