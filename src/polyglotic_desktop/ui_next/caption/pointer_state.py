"""Pointer hits, text selection and drags in a caption window."""

from dataclasses import dataclass, field

from PySide6.QtCore import QPointF

from polyglotic_desktop.ui_next.caption_selection import CharacterHit, Marked
from polyglotic_desktop.ui_next.views.placement import Edge, Preset, Rect


@dataclass(frozen=True, slots=True)
class _PointerHit:
    canvas_pos: QPointF
    divider: int | None
    edges: Edge
    over_band: bool
    character: CharacterHit | None


@dataclass
class _Selecting:
    """A press on text: a word click looks it up; a drag within its clause
    and side selects a phrase from it, a drag beyond (`across`) selects
    across lines, clauses and captions (358) - character by character,
    never snapped to words (polyglotic-hq 395). `anchor`: the character
    pressed on; `press`: where; `moved`: whether the mouse has gone
    `QApplication.startDragDistance()` from there (till then, a click)."""

    word: Marked
    anchor: int
    press: QPointF = field(default_factory=QPointF)
    across: bool = False
    moved: bool = False
    lookup: bool = True


@dataclass
class _Drag:
    """A press being dragged: resizing `edges` (none: moving) from `start`
    (the window's place then) at the mouse's `origin`."""

    edges: Edge
    origin: QPointF
    start: Rect
    snapped: Preset = Preset.CUSTOM
    moved: bool = False
