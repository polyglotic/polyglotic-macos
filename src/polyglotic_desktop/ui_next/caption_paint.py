"""Caption highlights and bookmarks in the coordinate system of each surface."""

from collections.abc import Sequence

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QPainter, QPen

from polyglotic_desktop.ui_next.caption_layout import LaidLine
from polyglotic_desktop.ui_next.caption_selection import Marked
from polyglotic_desktop.ui_next.glyphs import Glyph, paint

MARK_RADIUS = 6
"""Corner radius in pixels for word highlights and caption controls."""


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
    if border is not None:
        pen = QPen(border)
        pen.setWidthF(border_width)
        painter.setPen(pen)
    else:
        painter.setPen(Qt.PenStyle.NoPen)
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
