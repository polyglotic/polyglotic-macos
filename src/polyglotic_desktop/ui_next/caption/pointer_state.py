"""Pointer hits, text selection and drags in a caption window."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from polyglotic_desktop.ui_next.render.caption_selection import CharacterHit, Marked
from polyglotic_desktop.ui_next.views.placement import Edge, Preset, Rect

if TYPE_CHECKING:
    from PySide6.QtCore import QPointF


@dataclass(frozen=True, slots=True)
class _PointerHit:
    canvas_pos: QPointF
    divider: int | None
    edges: Edge
    over_band: bool
    character: CharacterHit | None


@dataclass(frozen=True, slots=True)
class _Selecting:
    """The pressed character and its word, or punctuation without a lookup."""

    word: Marked
    anchor: int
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
