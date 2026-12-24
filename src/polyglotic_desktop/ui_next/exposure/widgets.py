"""Reusable theme-aware widgets for the Language Exposure Progress page."""

from __future__ import annotations

from PySide6.QtCore import QEvent, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QMouseEvent, QPainter, QPaintEvent, QResizeEvent
from PySide6.QtWidgets import QApplication, QLabel, QSizePolicy, QToolTip, QWidget

from polyglotic_desktop.ui_next.kit import style
from polyglotic_desktop.ui_next.views.exposure import format_duration
from polyglotic_desktop.ui_next.views.exposure_heatmap import (
    HEATMAP_DAYS,
    ActivityHeatmap,
    HeatmapDay,
)

HEATMAP_ROWS = 7
HEATMAP_COLS = HEATMAP_DAYS // HEATMAP_ROWS
_CELL_SIZE = 12
_CELL_GAP = 3
_CELL_GAP_WIDE = 4
_MAX_CELL_HEIGHT = 22
_INTENSITY_ALPHAS = (0.0, 0.28, 0.52, 0.76, 1.0)


def _tr(text: str) -> str:
    return QApplication.translate("Exposure", text)


def _blend(base: QColor, tint: QColor, ratio: float) -> QColor:
    inv = 1.0 - ratio
    return QColor(
        round(base.red() * inv + tint.red() * ratio),
        round(base.green() * inv + tint.green() * ratio),
        round(base.blue() * inv + tint.blue() * ratio),
    )


def _flat_painter(widget: QWidget) -> QPainter:
    painter = QPainter(widget)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(Qt.PenStyle.NoPen)
    return painter


class _ElidedLabel(QLabel):
    """Single-line label that elides with an ellipsis instead of colliding."""

    def __init__(
        self, text: str, role: str = "RowTitle", parent: QWidget | None = None
    ) -> None:
        super().__init__(text, parent)
        self._full_text = text
        self.setObjectName(role)
        self.setProperty("role", role)
        self.setToolTip(text)
        self.setMinimumWidth(0)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)

    def full_text(self) -> str:
        return self._full_text

    def paintEvent(self, event: QPaintEvent) -> None:
        painter = QPainter(self)
        elided = self.fontMetrics().elidedText(
            self._full_text, Qt.TextElideMode.ElideRight, max(0, self.width())
        )
        painter.setPen(self.palette().color(self.foregroundRole()))
        painter.drawText(
            self.rect(),
            int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
            elided,
        )
        painter.end()


class _StackedBar(QWidget):
    """Three-segment stacked horizontal bar: Known / Seen 3+x / New."""

    def __init__(self, height: int = 10, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._known = 0.0
        self._seen = 0.0
        self.setFixedHeight(height)
        self.setMinimumWidth(48)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def set_shares(self, known: float, seen: float) -> None:
        self._known = max(0.0, min(1.0, known))
        self._seen = max(0.0, min(1.0 - self._known, seen))
        self.update()

    def paintEvent(self, event: QPaintEvent) -> None:
        theme, rect = style.current(), self.rect().toRectF()
        radius, width = rect.height() / 2.0, rect.width()
        known_w, seen_w = width * self._known, width * self._seen
        painter = _flat_painter(self)
        for token, span in (
            ("SURFACE_3", width),
            ("NAV_HOME", min(width, known_w + seen_w) if seen_w > 0 else 0.0),
            ("SUCCESS", min(width, known_w) if known_w > 0 else 0.0),
        ):
            if span > 0:
                painter.setBrush(QColor(theme[token]))
                painter.drawRoundedRect(
                    QRectF(0, 0, span, rect.height()), radius, radius
                )
        painter.end()


class _LegendSwatches(QWidget):
    """Five tiny theme-aware heatmap intensity legend squares."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedSize(5 * _CELL_SIZE + 4 * _CELL_GAP, _CELL_SIZE)

    def paintEvent(self, event: QPaintEvent) -> None:
        theme = style.current()
        base, fill = QColor(theme["SURFACE_2"]), QColor(theme["SUCCESS"])
        painter = _flat_painter(self)
        for level, alpha in enumerate(_INTENSITY_ALPHAS):
            painter.setBrush(_blend(base, fill, alpha))
            x = level * (_CELL_SIZE + _CELL_GAP)
            painter.drawRoundedRect(QRectF(x, 0, _CELL_SIZE, _CELL_SIZE), 3, 3)
        painter.end()


class _SwatchDot(QWidget):
    """Tiny colored legend dot reading a theme token at paint time."""

    def __init__(self, token: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._token = token
        self.setFixedSize(9, 9)

    def paintEvent(self, event: QPaintEvent) -> None:
        painter = _flat_painter(self)
        painter.setBrush(QColor(style.current()[self._token]))
        painter.drawRoundedRect(self.rect().toRectF(), 2, 2)
        painter.end()


class ActivityHeatmapWidget(QWidget):
    """Custom-painted 12-week daily listening activity heatmap."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("exposure.heatmap")
        self.setMouseTracking(True)
        self._days: tuple[HeatmapDay, ...] = ()
        width = HEATMAP_COLS * _CELL_SIZE + (HEATMAP_COLS - 1) * _CELL_GAP
        height = HEATMAP_ROWS * _CELL_SIZE + (HEATMAP_ROWS - 1) * _CELL_GAP
        self._grid_size = QSize(width, height)
        self.setMinimumSize(self._grid_size)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setFixedHeight(height)
        self.setAccessibleName(
            _tr("Activity (last {weeks} weeks)").format(weeks=HEATMAP_COLS)
        )

    def set_heatmap(self, heatmap: ActivityHeatmap) -> None:
        self._days = heatmap.days
        self.update()

    def _geometry(self, width: float) -> tuple[float, float, float]:
        gap = _CELL_GAP_WIDE if width >= 360 else _CELL_GAP
        usable = max(float(self._grid_size.width()), width)
        cell_w = max(
            float(_CELL_SIZE), (usable - gap * (HEATMAP_COLS - 1)) / HEATMAP_COLS
        )
        cell_h = max(
            float(_CELL_SIZE), min(float(_MAX_CELL_HEIGHT), round(cell_w * 0.5))
        )
        return cell_w, cell_h, float(gap)

    def _cell_rect(self, index: int) -> QRectF:
        col, row = divmod(index, HEATMAP_ROWS)
        cell_w, cell_h, gap = self._geometry(float(self.width()))
        return QRectF(col * (cell_w + gap), row * (cell_h + gap), cell_w, cell_h)

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        _, cell_h, gap = self._geometry(float(self.width()))
        height = round(HEATMAP_ROWS * cell_h + (HEATMAP_ROWS - 1) * gap)
        if self.height() != height:
            self.setFixedHeight(height)

    def _index_at(self, x: float, y: float) -> int | None:
        cell_w, cell_h, gap = self._geometry(float(self.width()))
        col, row = int(x // (cell_w + gap)), int(y // (cell_h + gap))
        index = col * HEATMAP_ROWS + row
        if (
            0 <= col < HEATMAP_COLS
            and 0 <= row < HEATMAP_ROWS
            and index < len(self._days)
            and self._cell_rect(index).contains(x, y)
        ):
            return index
        return None

    def paintEvent(self, event: QPaintEvent) -> None:
        theme = style.current()
        base, fill = QColor(theme["SURFACE_2"]), QColor(theme["SUCCESS"])
        painter = _flat_painter(self)
        total = min(len(self._days), HEATMAP_DAYS)
        for index in range(HEATMAP_DAYS):
            intensity = self._days[index].intensity if index < total else 0
            painter.setBrush(
                _blend(base, fill, _INTENSITY_ALPHAS[max(0, min(4, intensity))])
            )
            painter.drawRoundedRect(self._cell_rect(index), 3, 3)
        painter.end()

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        pos = event.position()
        if (index := self._index_at(pos.x(), pos.y())) is None:
            QToolTip.hideText()
            return
        cell = self._days[index]
        tip = _tr("{day}: {duration}, {words} words").format(
            day=cell.day.isoformat(),
            duration=format_duration(cell.seconds),
            words=f"{cell.words:,}",
        )
        QToolTip.showText(event.globalPosition().toPoint(), tip, self)

    def leaveEvent(self, event: QEvent) -> None:
        QToolTip.hideText()
        super().leaveEvent(event)
