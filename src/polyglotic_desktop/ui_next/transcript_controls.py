"""Controls over the painted Transcript window list."""

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QPainter, QPaintEvent, QTextLine
from PySide6.QtWidgets import QScrollBar, QWidget

from polyglotic_desktop.ui_next.line_action_pill import (
    BOOKMARK_TARGET,  # noqa: F401 - retained for existing imports
    LineActionPill,
)

TranscriptLineActions = LineActionPill  # Preserve existing findChild calls.


class TranscriptScrollbar(QScrollBar):
    def __init__(self, parent: QWidget, bookmark_ink: str, search_ink: str) -> None:
        super().__init__(Qt.Orientation.Vertical, parent)
        self._saved: tuple[int, ...] = ()
        self._hits: tuple[int, ...] = ()
        self._count = 0
        self._saved_ink = QColor(bookmark_ink)
        self._search_ink = QColor(search_ink)

    def set_marks(
        self, saved: tuple[int, ...], hits: tuple[int, ...], count: int
    ) -> None:
        if (saved, hits, count) != (self._saved, self._hits, self._count):
            self._saved, self._hits, self._count = saved, hits, count
            self.setProperty("savedMarks", saved)
            self.update()

    def paintEvent(self, event: QPaintEvent) -> None:
        super().paintEvent(event)
        if not (self._saved or self._hits):
            return
        painter = QPainter(self)
        scale = max(0, self.height() - 3) / max(1, self._count - 1)
        for positions, ink in (
            (self._hits, self._search_ink),
            (self._saved, self._saved_ink),
        ):
            for y in {round(position * scale) for position in positions}:
                painter.fillRect(self.width() - 3, y, 3, 3, ink)
        painter.end()


def heading_dot_x(text_line: QTextLine, index: int) -> float:
    """Horizontal offset of a heading's source colour dot in `text_line`."""
    found: object = text_line.cursorToX(index)
    return float(found[0] if isinstance(found, tuple) else found)  # type: ignore[arg-type]


def paint_heading_dot(
    painter: QPainter, x: float, top: float, height: float, color: QColor
) -> None:
    """Paint the small circular source colour dot beside a heading's source name."""
    side = max(5.0, height * 0.45)
    painter.save()
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(color)
    painter.drawEllipse(QRectF(x, top + (height - side) / 2.0, side, side))
    painter.restore()
