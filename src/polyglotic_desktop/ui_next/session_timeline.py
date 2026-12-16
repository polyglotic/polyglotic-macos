"""Timeline scrubber for session playback with speech/silence map and saved markers."""

from __future__ import annotations

from collections.abc import Callable, Sequence

from PySide6.QtCore import QPointF, QRect, QSignalBlocker, Qt
from PySide6.QtGui import (
    QBrush,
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

from polyglotic_desktop.ui_next import style
from polyglotic_desktop.ui_next.views.sentence_playback import (
    SEEK_PAGE_MS,
    SEEK_STEP_MS,
)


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
            gap_color, track_color, played_color = (
                QColor(c) for c in self._custom_colors
            )
            return (
                gap_color,
                track_color,
                played_color,
                played_color.lightnessF() < 0.35,
            )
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
        silence_track = QColor(track_color)
        silence_track.setAlpha(140)
        silence_played = QColor(played_color)
        silence_played.setAlpha(120)
        speech_tint = QColor(played_color)
        speech_tint.setAlpha(88)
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
            base_w = 2.5 if self._has_captions else 4.0
            base_unplayed = silence_track if self._has_captions else track_color
            base_played = silence_played if self._has_captions else played_color
            for start, end in self._ranges:
                x1 = round(left + span * start / total)
                x2 = round(left + span * end / total)
                painter.setPen(
                    QPen(
                        base_unplayed,
                        base_w,
                        Qt.PenStyle.SolidLine,
                        Qt.PenCapStyle.RoundCap,
                    )
                )
                painter.drawLine(x1, center.y(), x2, center.y())
                played = min(pos, end)
                if played > start:
                    x = round(left + span * played / total)
                    painter.setPen(
                        QPen(
                            base_played,
                            base_w,
                            Qt.PenStyle.SolidLine,
                            Qt.PenCapStyle.RoundCap,
                        )
                    )
                    painter.drawLine(x1, center.y(), x, center.y())
            # Overlay elevated speech-activity segments along recorded stretches.
            for s_start, s_end in self._caption_activity:
                sx1 = round(left + span * s_start / total)
                sx2 = min(right, max(sx1 + 2, round(left + span * s_end / total)))
                painter.setPen(
                    QPen(
                        track_color, 5.5, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap
                    )
                )
                painter.drawLine(sx1, center.y(), sx2, center.y())
                painter.setPen(
                    QPen(
                        speech_tint, 5.5, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap
                    )
                )
                painter.drawLine(sx1, center.y(), sx2, center.y())
                if pos > s_start:
                    spx = min(sx2, round(left + span * min(pos, s_end) / total))
                    if spx > sx1:
                        painter.setPen(
                            QPen(
                                played_color,
                                5.5,
                                Qt.PenStyle.SolidLine,
                                Qt.PenCapStyle.RoundCap,
                            )
                        )
                        painter.drawLine(sx1, center.y(), spx, center.y())
            # Draw subtle markers for saved lines along the top edge of the rail.
            if self._saved_markers:
                marker_y = max(3.0, center.y() - 5.0)
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(QBrush(marker_color))
                for pos_ms in self._saved_markers:
                    mx = float(round(left + span * pos_ms / total))
                    painter.drawEllipse(QPointF(mx, marker_y), 2.0, 2.0)
            option.subControls = QStyle.SubControl.SC_SliderHandle
            self.style().drawComplexControl(
                QStyle.ComplexControl.CC_Slider, option, painter, self
            )
