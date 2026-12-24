"""Caption highlights and bookmarks in the coordinate system of each surface."""

from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QPen

from polyglotic_desktop.ui_next.kit.glyphs import Glyph, paint
from polyglotic_desktop.ui_next.render.caption_layout import LaidLine
from polyglotic_desktop.ui_next.render.caption_selection import Marked
from polyglotic_desktop.ui_next.views.captions import Line
from polyglotic_desktop.ui_next.views.sentences import SavedLines, saved_key

if TYPE_CHECKING:
    from PySide6.QtCore import QPointF
    from PySide6.QtGui import QColor, QPainter

MARK_RADIUS = 6
"""Corner radius in pixels for word highlights and caption controls."""


def same_saved_sentence(saved: SavedLines, first: Line, second: Line) -> bool:
    """Whether two lines belong to the same saved sentence in the same vocabulary."""
    a, b = saved.get(saved_key(first)), saved.get(saved_key(second))
    return a is not None and b is not None and a[0] is b[0] and a[1] == b[1]


def saved_block_runs(
    blocks: Sequence[tuple[Line, QRectF]], saved: SavedLines
) -> list[QRectF]:
    """Merge consecutive saved blocks sharing a ``(vocabulary, SentenceId)``."""
    runs: list[QRectF] = []
    group_line: Line | None = None
    group_rect: QRectF | None = None
    for line, rect in blocks:
        if saved_key(line) not in saved:
            if group_rect is not None:
                runs.append(group_rect)
                group_line = group_rect = None
            continue
        if (
            group_line is not None
            and group_rect is not None
            and same_saved_sentence(saved, group_line, line)
        ):
            group_rect = group_rect.united(rect)
        else:
            if group_rect is not None:
                runs.append(group_rect)
            group_line, group_rect = line, QRectF(rect)
    if group_rect is not None:
        runs.append(group_rect)
    return runs


def paint_saved_mark(
    painter: QPainter, left: float, top: float, side: int, colour: QColor
) -> None:
    """Paint the resting bookmark in a surface's reserved gutter."""
    paint(painter, Glyph.SAVE_FILLED, QRectF(left, top, side, side), colour)


def paint_said_now(
    painter: QPainter, at: QPointF, boxes: Sequence[QRectF], fill: QColor
) -> None:
    """Highlight the words being read, with the surface's playback colour."""
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(fill)
    for box in boxes:
        painter.drawRoundedRect(box.translated(at), MARK_RADIUS, MARK_RADIUS)


def paint_marked_pill(
    painter: QPainter,
    laid: LaidLine,
    at: QPointF,
    marked: Marked,
    fill: QColor,
    border: QColor | None = None,
    *,
    border_width: float = 1.0,
    padding: tuple[float, float, float, float] = (-2, 0, 2, 0),
) -> None:
    """Paint a rounded highlight pill behind ``marked`` (including any reading band)."""
    painter.save()
    painter.setPen(
        QPen(border, border_width) if border is not None else Qt.PenStyle.NoPen
    )
    painter.setBrush(fill if fill.alpha() > 0 else Qt.BrushStyle.NoBrush)
    for row in laid.rows:
        if row.index != marked.row:
            continue
        for rect in row.rectangles(marked.start, marked.end):
            box = rect.translated(at.x(), at.y() + row.top).adjusted(*padding)
            if row.above:
                box.setTop(box.top() - row.band)
            painter.drawRoundedRect(box, MARK_RADIUS, MARK_RADIUS)
    painter.restore()
