"""Playback controls for the audio attached to a kept transcript."""

from __future__ import annotations

from collections.abc import Callable
from math import ceil
from threading import Event

from PySide6.QtCore import QObject, QRect, QSignalBlocker, Qt, Signal
from PySide6.QtGui import QMouseEvent, QPainter, QPaintEvent, QPen
from PySide6.QtWidgets import (
    QApplication,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QSlider,
    QStyle,
    QStyleOptionSlider,
    QVBoxLayout,
    QWidget,
)

from polyglotic_desktop.app.transcript_player import PLAYBACK_SPEEDS, RecordedSession
from polyglotic_desktop.ports.speaker import ClipSpeaker, Sounding
from polyglotic_desktop.ui_next import style
from polyglotic_desktop.ui_next.controls import Combo
from polyglotic_desktop.ui_next.toast import show_toast


def _tr(text: str) -> str:
    return QApplication.translate("SessionPlayback", text)


def _elapsed(ms: int) -> str:
    minutes, seconds = divmod(ms // 1000, 60)
    return f"{minutes}:{seconds:02}"


class _Timeline(QSlider):
    def __init__(
        self, duration_ms: int, ranges: tuple[tuple[float, float], ...]
    ) -> None:
        super().__init__(Qt.Orientation.Horizontal)
        self.setRange(0, duration_ms)
        self.setSingleStep(1000)
        self.setPageStep(5000)
        self.setAccessibleName(_tr("Audio position"))
        self._ranges = ranges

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
                self.setValue(
                    round(
                        (event.position().x() - left) * self.maximum() / (right - left)
                    )
                )
                event.accept()
                return
        super().mousePressEvent(event)

    def paintEvent(self, event: QPaintEvent) -> None:
        left, right = self._track()
        center = self._handle_rect(self.sliderPosition()).center()
        option = QStyleOptionSlider()
        self.initStyleOption(option)
        with QPainter(self) as painter:
            palette = self.palette()
            painter.setPen(QPen(palette.mid().color(), 1, Qt.PenStyle.DashLine))
            painter.drawLine(left, center.y(), right, center.y())
            for start, end in self._ranges:
                x1 = round(left + (right - left) * start / self.maximum())
                x2 = round(left + (right - left) * end / self.maximum())
                painter.setPen(QPen(palette.mid().color(), 4))
                painter.drawLine(x1, center.y(), x2, center.y())
                played = min(self.sliderPosition(), end)
                if played > start:
                    x = round(left + (right - left) * played / self.maximum())
                    painter.setPen(QPen(palette.highlight().color(), 4))
                    painter.drawLine(x1, center.y(), x, center.y())
            option.subControls = QStyle.SubControl.SC_SliderHandle
            self.style().drawComplexControl(
                QStyle.ComplexControl.CC_Slider, option, painter, self
            )


class _PlaybackEvents(QObject):
    progress = Signal(int, int)
    ended = Signal(int, bool)
    audio_deleted = Signal(bool)


class SessionPlayback(QWidget):
    playing_position = Signal(object)

    def __init__(
        self,
        audio: RecordedSession,
        speaker: ClipSpeaker,
        sounding: Sounding,
        *,
        delete_audio: Callable[[Callable[[bool], None]], None] | None = None,
    ) -> None:
        super().__init__()
        self.setObjectName("SessionPlayback")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self._audio, self._speaker, self._sounding = audio, speaker, sounding
        self._ranges = tuple(audio.recorded_ranges())
        self._generation = 0
        self._stop: Event | None = None
        self._events = _PlaybackEvents()
        self._events.progress.connect(self._progress)
        self._events.ended.connect(self._ended)
        self._events.audio_deleted.connect(
            self._audio_deleted, Qt.ConnectionType.QueuedConnection
        )
        layout = QHBoxLayout(self)
        margin = style.px(10)
        layout.setContentsMargins(margin, margin, margin, margin)
        self.play = QPushButton(_tr("Play"))
        self.play.setObjectName("SessionPlay")
        self.play.clicked.connect(self._toggle)
        self.timeline = _Timeline(audio.duration_ms, self._ranges)
        self.timeline.valueChanged.connect(self._seek)
        self.timeline.setTracking(False)
        self.elapsed = QLabel(_elapsed(0))
        for widget in (self.play, self.elapsed):
            layout.addWidget(widget)
        scrub = QVBoxLayout()
        scrub.setSpacing(0)
        scrub.addWidget(self.timeline)
        layout.addLayout(scrub, 1)
        layout.addWidget(QLabel(_elapsed(audio.duration_ms)))
        self.speed = Combo()
        self.speed.setAccessibleName(_tr("Playback speed"))
        for speed in PLAYBACK_SPEEDS:
            self.speed.addItem(f"{speed:g}×", speed)
        self.speed.setCurrentIndex(self.speed.findData(1.0))
        self.speed.currentIndexChanged.connect(self._change_speed)
        layout.addWidget(self.speed)
        if sum(end - start for start, end in self._ranges) < audio.duration_ms - 1:
            gaps = QLabel(_tr("Gaps not recorded"))
            gaps.setAlignment(Qt.AlignmentFlag.AlignHCenter)
            gaps.setProperty("foot", True)
            gaps.setWordWrap(True)
            scrub.addWidget(gaps)
        if delete_audio is not None:
            button = QPushButton(_tr("Delete audio"))
            button.setObjectName("history.delete_audio")
            button.clicked.connect(lambda: self._confirm_delete_audio(delete_audio))
            layout.addWidget(button)

    def _confirm_delete_audio(
        self, delete_audio: Callable[[Callable[[bool], None]], None]
    ) -> None:
        box = QMessageBox(
            QMessageBox.Icon.Warning,
            _tr("Delete audio"),
            _tr("Delete this session's audio?"),
            QMessageBox.StandardButton.Cancel,
            self,
        )
        box.setObjectName("history.confirm_delete_audio")
        delete = box.addButton(
            _tr("Delete audio"), QMessageBox.ButtonRole.DestructiveRole
        )
        box.setDefaultButton(QMessageBox.StandardButton.Cancel)
        box.exec()
        if box.clickedButton() is not delete:
            return
        self.stop()
        self.setEnabled(False)
        delete_audio(self._events.audio_deleted.emit)

    def _audio_deleted(self, success: bool) -> None:
        if success:
            self.hide()
            return
        self.setEnabled(True)
        if self.isVisible():
            show_toast(_tr("Could not delete the audio. Try again."), self)

    def seek_line(self, start_ms: int, end_ms: int) -> None:
        if not self._audio.has_history_timing:
            return
        for start, end in self._ranges:
            at = max(start_ms, ceil(start))
            if at < min(end_ms, end):
                with QSignalBlocker(self.timeline):
                    self.timeline.setValue(at)
                self._seek(at, play=True)
                return

    def _toggle(self) -> None:
        if self._stop is not None:
            self.stop()
        else:
            at = self.timeline.value()
            self._play(0 if at == self.timeline.maximum() else at)

    def _play(self, at: int) -> None:
        self.stop()
        generation = self._generation
        stopped = self._stop = Event()
        audio, events = self._audio, self._events
        speed = float(self.speed.currentData())
        self.play.setText(_tr("Pause"))
        self._speaker.play_clip(
            lambda: audio.playback(
                at,
                stopped,
                lambda position: events.progress.emit(generation, position),
                speed=speed,
            ),
            self._sounding,
            lambda completed: events.ended.emit(generation, completed),
        )

    def stop(self) -> None:
        self._generation += 1
        if self._stop is not None:
            self._stop.set()
            self._stop = None
            self.playing_position.emit(None)
        self.play.setText(_tr("Play"))

    def _ended(self, generation: int, completed: bool) -> None:
        if generation == self._generation:
            if completed:
                self._progress(generation, self.timeline.maximum())
            self.stop()

    def _seek(self, position: int, *, play: bool = False) -> None:
        self.elapsed.setText(_elapsed(position))
        if play or self._stop is not None:
            self._play(position)

    def _change_speed(self) -> None:
        if self._stop is not None:
            self._play(self.timeline.value())

    def _progress(self, generation: int, position: int) -> None:
        if generation != self._generation or self.timeline.isSliderDown():
            return
        with QSignalBlocker(self.timeline):
            self.timeline.setValue(position)
        self.elapsed.setText(_elapsed(position))
        if self._audio.has_history_timing:
            self.playing_position.emit(
                position
                if any(start <= position < end for start, end in self._ranges)
                else None
            )
