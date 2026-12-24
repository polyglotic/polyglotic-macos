"""Compact 7-day Language Exposure pulse card for Home."""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPaintEvent
from PySide6.QtWidgets import (
    QApplication,
    QHBoxLayout,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from polyglotic_desktop.ui_next.kit import controls, form, style
from polyglotic_desktop.ui_next.views.exposure import HomeExposurePulse, format_duration


def _tr(text: str) -> str:
    return QApplication.translate("Exposure", text)


def _hbox(*items: tuple[QWidget, int], spacing: int) -> QHBoxLayout:
    row = QHBoxLayout()
    row.setContentsMargins(0, 0, 0, 0)
    row.setSpacing(spacing)
    for item, stretch in items:
        row.addWidget(item, stretch)
    return row


class ExposureBar(QWidget):
    """Theme-aware rounded progress bar reading ``style.current()`` at paint time."""

    def __init__(
        self,
        *,
        fill_token: str = "SUCCESS",
        height: int = 8,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._fraction = 0.0
        self._fill_token = fill_token
        self.setFixedHeight(height)
        self.setMinimumWidth(48)

    @property
    def fraction(self) -> float:
        return self._fraction

    def set_fraction(self, fraction: float) -> None:
        clamped = max(0.0, min(1.0, fraction))
        if clamped != self._fraction:
            self._fraction = clamped
            self.update()

    def paintEvent(self, event: QPaintEvent) -> None:
        theme = style.current()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = self.rect().toRectF()
        radius = rect.height() / 2.0
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(theme["SURFACE_2"]))
        painter.drawRoundedRect(rect, radius, radius)
        if self._fraction > 0.0:
            fill = rect.adjusted(0, 0, -rect.width() * (1.0 - self._fraction), 0)
            fill.setWidth(max(fill.width(), min(rect.width(), rect.height())))
            painter.setBrush(QColor(theme[self._fill_token]))
            painter.drawRoundedRect(fill, radius, radius)
        painter.end()


class HomeExposureCard(controls.Card):
    """Compact 7-day Language Exposure highlight card rendered on Home."""

    open_progress = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent=parent)
        form.named(self, "home.exposure_card", homePanel=True)

        self._heading = form.note(
            _tr("Language Exposure"), "home.exposure_card.heading", "CardTitle"
        )
        self._heading.setMinimumWidth(0)
        self.open_button = form.named(
            QPushButton(_tr("See full exposure")),
            "home.exposure_card.open",
            kind="quiet",
        )
        self.open_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.open_button.clicked.connect(self.open_progress.emit)
        self.add(_hbox((self._heading, 1), (self.open_button, 0), spacing=8))

        metrics = QHBoxLayout()
        metrics.setContentsMargins(0, 0, 0, 0)
        metrics.setSpacing(10)
        self._time_value, time_col = self._metric(_tr("this week"), "time")
        self._words_value, words_col = self._metric(_tr("words heard"), "words")
        self._new_value, new_col = self._metric(_tr("new words met"), "new_words")
        for col in (time_col, words_col, new_col):
            metrics.addLayout(col, 1)
        self.add(metrics)

        self._streak_label = form.note("", "home.exposure_card.streak", "Dim")
        self._streak_label.setMinimumWidth(0)
        self._milestone_label = form.note("", "home.exposure_card.milestone", "Dim")
        self._milestone_label.setMinimumWidth(0)
        self.milestone_bar = ExposureBar(fill_token="SUCCESS", height=6, parent=self)
        self.milestone_bar.setMinimumWidth(36)
        self.add(
            _hbox(
                (self._streak_label, 0),
                (self._milestone_label, 0),
                (self.milestone_bar, 1),
                spacing=8,
            )
        )

    def _metric(self, caption: str, key: str) -> tuple[controls.Measured, QVBoxLayout]:
        value = form.note("0", f"home.exposure_card.{key}", "RowTitle", wrap=False)
        value.setMinimumWidth(0)
        font = value.font()
        font.setPointSize(max(12, round(style.DEFAULT_POINTS * 1.45)))
        font.setBold(True)
        value.setFont(font)
        note = controls.label(caption, "Dim", wrap=True)
        note.setMinimumWidth(0)
        return value, form.fill(form.column(spacing=2), value, note)

    def set_pulse(self, pulse: HomeExposurePulse, *, language_name: str = "") -> None:
        title = _tr("Language Exposure")
        self._heading.setText(f"{title} · {language_name}" if language_name else title)
        self._time_value.setText(format_duration(pulse.week_seconds))
        self._words_value.setText(f"{pulse.words_heard_week:,}")
        self._new_value.setText(f"+{pulse.new_words_week:,}")
        self._streak_label.setText(
            _tr("Streak: {count}").format(count=pulse.current_streak)
        )
        hours = int(pulse.milestone.elapsed_seconds / 3600.0)
        milestone_text = (
            _tr("Milestone: {hours}h").format(hours=hours)
            if pulse.milestone.target_hours is None
            else _tr("Next: {elapsed}h / {target}h").format(
                elapsed=hours, target=pulse.milestone.target_hours
            )
        )
        self._milestone_label.setText(milestone_text)
        self.milestone_bar.set_fraction(pulse.milestone.fraction)
