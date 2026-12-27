"""Lightweight QPainter chart for daily listening minutes and familiarity %."""

from __future__ import annotations

import math
from collections.abc import Sequence

from PySide6.QtCore import QEvent, QPointF, QRectF, Qt
from PySide6.QtGui import (
    QColor,
    QFontMetricsF,
    QMouseEvent,
    QPainter,
    QPaintEvent,
    QPen,
)
from PySide6.QtWidgets import QApplication, QSizePolicy, QToolTip, QWidget

from polyglotic_desktop.ui_next.kit import style
from polyglotic_desktop.ui_next.views.exposure import TrendPoint, format_duration

_CHART_HEIGHT = 160
_PLOT_MIN_HEIGHT = 110
_PAD_LEFT = 36.0
_PAD_RIGHT = 10.0
_PAD_TOP = 12.0
_PAD_BOTTOM = 18.0
_LABEL_GAP = 6.0


def _tr(text: str) -> str:
    return QApplication.translate("Exposure", text)


def format_trend_tooltip(pt: TrendPoint) -> str:
    """Format one day's hover tooltip (e.g. 'Dec 23 · 2h 14m · 93% familiar')."""
    day_label = f"{pt.day.strftime('%b')} {pt.day.day}"
    dur = format_duration(pt.seconds)
    if pt.familiar_share is None:
        return _tr("{day} · {duration}").format(day=day_label, duration=dur)
    return _tr("{day} · {duration} · {percent}% familiar").format(
        day=day_label,
        duration=dur,
        percent=round(pt.familiar_share * 100),
    )


class ComprehensionTrendChart(QWidget):
    """Dual-layer trend chart: listening-minute bars + familiarity % line."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("exposure.trend_chart")
        self.setMouseTracking(True)
        self._points: tuple[TrendPoint, ...] = ()
        self.setMinimumWidth(0)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self._sync_height()

    def set_points(self, points: Sequence[TrendPoint]) -> None:
        self._points = tuple(points)
        self.update()

    def _axis_metrics(self) -> tuple[QFontMetricsF, float, float, float, float]:
        metrics = QFontMetricsF(self.font())
        line_h = float(math.ceil(metrics.height()) + 2)
        y_w = float(math.ceil(metrics.horizontalAdvance("100%")) + 6)
        pad_left = max(_PAD_LEFT, y_w + _LABEL_GAP)
        pad_top = max(_PAD_TOP, line_h / 2.0 + 2.0)
        pad_bottom = max(_PAD_BOTTOM, line_h + 4.0)
        return metrics, line_h, pad_left, pad_top, pad_bottom

    def _sync_height(self) -> None:
        _, _, _, pad_top, pad_bottom = self._axis_metrics()
        height = max(_CHART_HEIGHT, math.ceil(pad_top + pad_bottom + _PLOT_MIN_HEIGHT))
        if self.minimumHeight() != height or self.maximumHeight() != height:
            self.setFixedHeight(height)

    def changeEvent(self, event: QEvent) -> None:
        super().changeEvent(event)
        if event.type() in (
            QEvent.Type.FontChange,
            QEvent.Type.StyleChange,
            QEvent.Type.Polish,
        ):
            self._sync_height()

    def _plot_rect(self) -> QRectF:
        _, _, pad_left, pad_top, pad_bottom = self._axis_metrics()
        w = max(10.0, self.width() - pad_left - _PAD_RIGHT)
        h = max(10.0, self.height() - pad_top - pad_bottom)
        return QRectF(pad_left, pad_top, w, h)

    def _index_at(self, x: float) -> int | None:
        if not self._points:
            return None
        plot = self._plot_rect()
        if not (plot.left() <= x <= plot.right()):
            return None
        slot = plot.width() / len(self._points)
        index = int((x - plot.left()) // slot)
        return max(0, min(len(self._points) - 1, index))

    def paintEvent(self, event: QPaintEvent) -> None:
        theme = style.current()
        metrics, line_h, pad_left, _, _ = self._axis_metrics()
        plot = self._plot_rect()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        grid_color = QColor(theme["BORDER"])
        grid_color.setAlpha(110)
        label_color = QColor(theme["TEXT_FAINT"])
        bar_color = QColor(theme["NAV_HOME"])
        bar_color.setAlpha(85)
        line_color = QColor(theme["SUCCESS"])

        # Horizontal gridlines (0%, 50%, 100%).
        painter.setFont(self.font())
        y_label_w = max(0.0, pad_left - _LABEL_GAP)
        y_flags = int(
            Qt.AlignmentFlag.AlignRight
            | Qt.AlignmentFlag.AlignVCenter
            | Qt.TextFlag.TextSingleLine
        )
        for pct in (0, 50, 100):
            y = plot.bottom() - (pct / 100.0) * plot.height()
            painter.setPen(QPen(grid_color, 1.0))
            painter.drawLine(QPointF(plot.left(), y), QPointF(plot.right(), y))
            painter.setPen(label_color)
            painter.drawText(
                QRectF(0.0, y - line_h / 2.0, y_label_w, line_h),
                y_flags,
                f"{pct}%",
            )

        count = len(self._points)
        if count == 0:
            painter.end()
            return

        slot = plot.width() / count
        bar_w = max(2.0, min(14.0, slot * 0.62))
        max_secs = max((p.seconds for p in self._points), default=0.0)
        scale_secs = max(max_secs, 1800.0)

        # Daily listening-minute bars.
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(bar_color)
        for index, pt in enumerate(self._points):
            if pt.seconds <= 0:
                continue
            bar_h = max(2.0, (pt.seconds / scale_secs) * (plot.height() * 0.65))
            cx = plot.left() + (index + 0.5) * slot
            painter.drawRoundedRect(
                QRectF(cx - bar_w / 2.0, plot.bottom() - bar_h, bar_w, bar_h), 2, 2
            )

        # Familiarity % line segments (skipping gaps with None).
        line_pen = QPen(line_color, 2.0)
        line_pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        line_pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        painter.setPen(line_pen)
        dots: list[QPointF] = []
        prev: QPointF | None = None
        for index, pt in enumerate(self._points):
            if pt.familiar_share is None:
                prev = None
                continue
            cx = plot.left() + (index + 0.5) * slot
            cy = plot.bottom() - max(0.0, min(1.0, pt.familiar_share)) * plot.height()
            curr = QPointF(cx, cy)
            if prev is not None:
                painter.drawLine(prev, curr)
            dots.append(curr)
            prev = curr

        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(line_color)
        for dot in dots:
            painter.drawEllipse(dot, 3.0, 3.0)

        # Start / end date captions, measured and clamped inside the plot width.
        painter.setPen(label_color)
        start_text = self._points[0].day.strftime("%b %d")
        end_text = self._points[-1].day.strftime("%b %d")
        start_w = float(math.ceil(metrics.horizontalAdvance(start_text)) + 6)
        end_w = float(math.ceil(metrics.horizontalAdvance(end_text)) + 6)
        x_y = plot.bottom() + 2.0
        left_flags = int(
            Qt.AlignmentFlag.AlignLeft
            | Qt.AlignmentFlag.AlignVCenter
            | Qt.TextFlag.TextSingleLine
        )
        right_flags = int(
            Qt.AlignmentFlag.AlignRight
            | Qt.AlignmentFlag.AlignVCenter
            | Qt.TextFlag.TextSingleLine
        )
        if count == 1:
            clamped = min(start_w, plot.width())
            painter.drawText(
                QRectF(plot.left(), x_y, clamped, line_h),
                left_flags,
                metrics.elidedText(start_text, Qt.TextElideMode.ElideRight, clamped),
            )
        else:
            gap = 8.0
            if start_w + gap + end_w > plot.width():
                half = max(0.0, (plot.width() - gap) / 2.0)
                start_w = min(start_w, half)
                end_w = min(end_w, half)
                start_text = metrics.elidedText(
                    start_text, Qt.TextElideMode.ElideRight, start_w
                )
                end_text = metrics.elidedText(
                    end_text, Qt.TextElideMode.ElideLeft, end_w
                )
            painter.drawText(
                QRectF(plot.left(), x_y, start_w, line_h), left_flags, start_text
            )
            painter.drawText(
                QRectF(plot.right() - end_w, x_y, end_w, line_h), right_flags, end_text
            )
        painter.end()

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        index = self._index_at(event.position().x())
        if index is None:
            QToolTip.hideText()
            return
        pt = self._points[index]
        QToolTip.showText(
            event.globalPosition().toPoint(), format_trend_tooltip(pt), self
        )

    def leaveEvent(self, event: QEvent) -> None:
        QToolTip.hideText()
        super().leaveEvent(event)
