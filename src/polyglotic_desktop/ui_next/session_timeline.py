"""Timeline scrubber for session playback with speech/silence map and saved markers."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from itertools import accumulate
from math import ceil, floor

from PySide6.QtCore import QRect, QSignalBlocker, Qt
from PySide6.QtGui import (
    QColor,
    QKeyEvent,
    QMouseEvent,
    QPainter,
    QPaintEvent,
    QPen,
)
from PySide6.QtWidgets import (
    QApplication,
    QSlider,
    QStyle,
    QStyleOptionSlider,
)

from polyglotic_desktop.ui_next.kit import style
from polyglotic_desktop.ui_next.views.sentence_playback import (
    SEEK_PAGE_MS,
    SEEK_STEP_MS,
)

_BAR_WIDTH_PX = 2
_BAR_PITCH_PX = _BAR_WIDTH_PX + 1
_MAX_LEVEL = 5  # Keep the tallest bar within the slider handle height.


def caption_density(
    segments: Sequence[tuple[float, float]], duration_ms: int, buckets: int
) -> tuple[int, ...]:
    """Count captions touching each half-open bucket in one pass over the spans."""
    if buckets <= 0:
        return ()
    if duration_ms <= 0:
        return (0,) * buckets
    changes = [0] * (buckets + 1)
    for start, end in segments:
        if end <= start:
            continue
        first = max(0, floor(start * buckets / duration_ms))
        stop = min(buckets, ceil(end * buckets / duration_ms))
        if first < stop:
            changes[first] += 1
            changes[stop] -= 1
    return tuple(accumulate(changes[:-1]))


def _tr(text: str) -> str:
    return QApplication.translate("SessionPlayback", text)


def _unrecorded_gaps(
    duration_ms: int, ranges: tuple[tuple[float, float], ...]
) -> tuple[tuple[float, float], ...]:
    """Return unrecorded intervals longer than 1 ms within ``[0, duration_ms]``."""
    if duration_ms <= 0:
        return ()
    gaps: list[tuple[float, float]] = []
    cursor = 0.0
    for start, end in ranges:
        if start - cursor > 1.0:
            gaps.append((cursor, min(float(duration_ms), start)))
        cursor = max(cursor, end)
    if duration_ms - cursor > 1.0:
        gaps.append((cursor, float(duration_ms)))
    return tuple(gaps)


class _Timeline(QSlider):
    def __init__(
        self, duration_ms: int, ranges: tuple[tuple[float, float], ...]
    ) -> None:
        super().__init__(Qt.Orientation.Horizontal)
        self.setRange(0, duration_ms)
        self.setSingleStep(SEEK_STEP_MS.value)
        self.setPageStep(SEEK_PAGE_MS.value)
        self.setAccessibleName(_tr("Audio position"))
        self._custom_colors: tuple[str, str, str] | None = None
        self._caption_activity: tuple[tuple[float, float], ...] = ()
        self._density: tuple[int, ...] = ()
        self._has_captions = False
        self._saved_markers: tuple[int, ...] = ()
        self._step_caption: Callable[[int], bool] | None = None
        self.set_ranges(duration_ms, ranges)

    def set_surface_colors(self, colors: tuple[str, str, str] | None) -> None:
        if self._custom_colors != colors:
            self._custom_colors = colors
            self.update()

    def set_caption_step(self, step: Callable[[int], bool] | None) -> None:
        self._step_caption = step

    def set_caption_activity(
        self, segments: tuple[tuple[float, float], ...], *, has_captions: bool
    ) -> None:
        if self._caption_activity != segments or self._has_captions != has_captions:
            self._caption_activity = segments
            self._density = ()
            self._has_captions = has_captions
            self.update()

    def set_saved_markers(self, positions_ms: Sequence[int]) -> None:
        limit = max(0, self.maximum())
        markers = tuple(sorted({max(0, min(limit, int(pos))) for pos in positions_ms}))
        if self._saved_markers != markers:
            self._saved_markers = markers
            self.update()

    def keyPressEvent(self, event: QKeyEvent) -> None:
        mods = event.modifiers() & ~Qt.KeyboardModifier.KeypadModifier
        if (
            self._step_caption is not None
            and self._has_captions
            and mods == Qt.KeyboardModifier.NoModifier
        ):
            if event.key() == Qt.Key.Key_Left:
                self._step_caption(-1)
                event.accept()
                return
            if event.key() == Qt.Key.Key_Right:
                self._step_caption(1)
                event.accept()
                return
        super().keyPressEvent(event)

    def set_ranges(
        self, duration_ms: int, ranges: tuple[tuple[float, float], ...]
    ) -> None:
        """Update recorded stretches and recompute unrecorded gap marks."""
        self._ranges = ranges
        self._density = ()
        self.gap_ranges = _unrecorded_gaps(duration_ms, ranges)
        self.has_gaps = bool(self.gap_ranges)
        self.setToolTip(
            _tr("Dashed marks show stretches that weren't recorded")
            if self.has_gaps
            else ""
        )
        with QSignalBlocker(self):
            self.setMaximum(duration_ms)
        self.update()

    def _handle_rect(self, position: int) -> QRect:
        option = QStyleOptionSlider()
        self.initStyleOption(option)
        option.sliderPosition = position
        return self.style().subControlRect(
            QStyle.ComplexControl.CC_Slider,
            option,
            QStyle.SubControl.SC_SliderHandle,
            self,
        )

    def _track(self) -> tuple[int, int]:
        return self._handle_rect(0).center().x(), self._handle_rect(
            self.maximum()
        ).center().x()

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton and not self._handle_rect(
            self.value()
        ).contains(event.position().toPoint()):
            left, right = self._track()
            if left != right:
                # Position the handle for a drag. With tracking off, Qt commits
                # once on release, before playback can jump past a gap.
                self.setSliderPosition(
                    round(
                        (event.position().x() - left) * self.maximum() / (right - left)
                    )
                )
        super().mousePressEvent(event)

    def _colors(self) -> tuple[QColor, QColor, QColor, bool]:
        theme = style.current()
        if self._custom_colors is not None:
            gap, track, played = map(QColor, self._custom_colors)
            return gap, track, played, played.lightnessF() < 0.35
        return (
            QColor(theme["TEXT_FAINT"]),
            QColor(theme["SURFACE_3"]),
            QColor(theme["ACCENT"]),
            QColor(theme["BG"]).lightnessF() > 0.5,
        )

    def paintEvent(self, event: QPaintEvent) -> None:
        left, right = self._track()
        span = max(1, right - left)
        total = max(1, self.maximum())
        center = self._handle_rect(self.sliderPosition()).center()
        option = QStyleOptionSlider()
        self.initStyleOption(option)
        gap_color, track_color, played_color, light_surface = self._colors()
        marker_color = QColor("#d97706") if light_surface else QColor("#fbbf24")
        pos = self.sliderPosition()
        with QPainter(self) as painter:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            # Mark unrecorded stretches with dashed strokes and boundary ticks.
            gap_pen = QPen(gap_color, 1.5, Qt.PenStyle.DashLine)
            tick_pen = QPen(gap_color, 1.5)
            for start, end in self.gap_ranges:
                x1 = round(left + span * start / total)
                x2 = round(left + span * end / total)
                painter.setPen(gap_pen)
                painter.drawLine(x1, center.y(), x2, center.y())
                painter.setPen(tick_pen)
                if start > 1.0:
                    painter.drawLine(x1, center.y() - 4, x1, center.y() + 4)
                if end < total - 1.0:
                    painter.drawLine(x2, center.y() - 4, x2, center.y() + 4)
            # Draw recorded stretches (recessed silence baseline when mapped).
            progress = QColor(played_color)
            if self._has_captions:
                track_color.setAlpha(140)
                progress.setAlpha(120)
            rail = QPen(track_color, 2.5 if self._has_captions else 4.0)
            rail.setCapStyle(Qt.PenCapStyle.RoundCap)
            played = QPen(rail)
            played.setColor(progress)
            for start, end in self._ranges:
                x1 = round(left + span * start / total)
                x2 = round(left + span * end / total)
                painter.setPen(rail)
                painter.drawLine(x1, center.y(), x2, center.y())
                if pos > start:
                    x = round(left + span * min(pos, end) / total)
                    painter.setPen(played)
                    painter.drawLine(x1, center.y(), x, center.y())
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, False)
            if self._caption_activity:
                buckets = (span + 1) // _BAR_PITCH_PX
                if len(self._density) != buckets:
                    self._density = caption_density(
                        self._caption_activity, total, buckets
                    )
                for index, count in enumerate(self._density):
                    if not count:
                        continue
                    x = left + index * _BAR_PITCH_PX
                    level = min(count, _MAX_LEVEL)
                    half = min(center.y(), level + 1)
                    ink = QColor(played_color if x < center.x() else gap_color)
                    ink.setAlpha(105 + 150 * level // _MAX_LEVEL)
                    painter.fillRect(
                        x, center.y() - half, _BAR_WIDTH_PX, 2 * half + 1, ink
                    )
            option.subControls = QStyle.SubControl.SC_SliderHandle
            self.style().drawComplexControl(
                QStyle.ComplexControl.CC_Slider, option, painter, self
            )
            for pos_ms in self._saved_markers:
                x = round(left + span * pos_ms / total)
                painter.fillRect(x, max(1, center.y() - 7), 2, 6, marker_color)
