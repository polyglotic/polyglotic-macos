"""Playback controls for the audio attached to a kept transcript."""

from __future__ import annotations

from bisect import bisect_right
from collections.abc import Callable, Iterator, Sequence
from math import ceil
from threading import Event
from time import perf_counter

from PySide6.QtCore import (
    QEvent,
    QObject,
    QRect,
    QSignalBlocker,
    Qt,
    QThreadPool,
    QTimer,
    Signal,
)
from PySide6.QtGui import QColor, QMouseEvent, QPainter, QPaintEvent, QPen
from PySide6.QtWidgets import (
    QApplication,
    QBoxLayout,
    QHBoxLayout,
    QLabel,
    QLayout,
    QMessageBox,
    QPushButton,
    QSizePolicy,
    QSlider,
    QStyle,
    QStyleOptionSlider,
    QWidget,
)

from polyglotic_desktop.app.transcript_player import (
    PLAYBACK_SPEEDS,
    PlaybackSpan,
    RecordedSession,
    adjacent_caption_start,
    played_position,
    silence_skips,
)
from polyglotic_desktop.ports.history import SessionLine
from polyglotic_desktop.ports.speaker import ClipSpeaker, Sounding, Voice
from polyglotic_desktop.ui_next import style
from polyglotic_desktop.ui_next.controls import GlyphButton, SwitchButton
from polyglotic_desktop.ui_next.explain import DescribedCombo
from polyglotic_desktop.ui_next.glyphs import Glyph
from polyglotic_desktop.ui_next.line_actions import attach_icon_tooltip, key_tooltip
from polyglotic_desktop.ui_next.line_karaoke import KARAOKE_REFRESH_MS, LineSpeaker
from polyglotic_desktop.ui_next.toast import show_toast
from polyglotic_desktop.ui_next.views.sentence_playback import (
    SEEK_PAGE_MS,
    SEEK_STEP_MS,
)

_Fallback = tuple[str, Voice] | None

MINIMUM_SEEK_WIDTH = 104
"""Logical pixels reserved for the seek control before secondary controls wrap."""


def _tr(text: str) -> str:
    return QApplication.translate("SessionPlayback", text)


def _elapsed(ms: int) -> str:
    minutes, seconds = divmod(max(0, ms) // 1000, 60)
    return f"{minutes}:{seconds:02}"


def _speed_note(speed: float) -> str:
    notes = {
        0.5: _tr("Half speed, for fast or dense speech."),
        0.75: _tr("Slower, to catch every word."),
        1.0: _tr("Normal speed, as recorded."),
        1.25: _tr("Slightly faster than recorded."),
        1.5: _tr("Faster, for reviewing a session."),
        2.0: _tr("Double speed, for skimming."),
    }
    return notes.get(speed, "")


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
        self.set_ranges(duration_ms, ranges)

    def set_surface_colors(self, colors: tuple[str, str, str] | None) -> None:
        if self._custom_colors != colors:
            self._custom_colors = colors
            self.update()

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

    def paintEvent(self, event: QPaintEvent) -> None:
        left, right = self._track()
        span = max(1, right - left)
        total = max(1, self.maximum())
        center = self._handle_rect(self.sliderPosition()).center()
        option = QStyleOptionSlider()
        self.initStyleOption(option)
        theme = style.current()
        if self._custom_colors is not None:
            gap_color, track_color, played_color = (
                QColor(c) for c in self._custom_colors
            )
        else:
            gap_color = QColor(theme["TEXT_FAINT"])
            track_color = QColor(theme["SURFACE_3"])
            played_color = QColor(theme["ACCENT"])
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
            # Draw recorded stretches as solid bars, with the played part lit.
            for start, end in self._ranges:
                x1 = round(left + span * start / total)
                x2 = round(left + span * end / total)
                painter.setPen(
                    QPen(track_color, 4, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap)
                )
                painter.drawLine(x1, center.y(), x2, center.y())
                played = min(self.sliderPosition(), end)
                if played > start:
                    x = round(left + span * played / total)
                    painter.setPen(
                        QPen(
                            played_color,
                            4,
                            Qt.PenStyle.SolidLine,
                            Qt.PenCapStyle.RoundCap,
                        )
                    )
                    painter.drawLine(x1, center.y(), x, center.y())
            option.subControls = QStyle.SubControl.SC_SliderHandle
            self.style().drawComplexControl(
                QStyle.ComplexControl.CC_Slider, option, painter, self
            )


LIVE_RECORDING_POLL_MS = 400
"""Refresh the readable recording a few times a second while its view is open."""


class _RecordingRead(QObject):
    """Read one snapshot at a time, returning its identity with the result."""

    ready = Signal(object, object)

    def __init__(self) -> None:
        super().__init__()
        self.busy = False

    def start(self, key: object, read: Callable[[], object]) -> None:
        if self.busy:
            return
        self.busy = True

        def load() -> None:
            try:
                audio = read()
            except OSError:
                audio = None
            self.ready.emit(key, audio)

        QThreadPool.globalInstance().start(load)


class _PlaybackEvents(QObject):
    progress = Signal(int, int)
    sounded = Signal(int, float, object)
    ended = Signal(int, bool)
    audio_deleted = Signal(bool)


class SessionPlayback(QWidget):
    stream_started = Signal()
    playing_position = Signal(object)
    seeking = Signal(int)
    caption_steps_changed = Signal()
    audio_deleted = Signal(bool)

    def __init__(
        self,
        audio: RecordedSession,
        speaker: ClipSpeaker,
        sounding: Sounding,
        *,
        delete_audio: Callable[[Callable[[bool], None]], bool | None] | None = None,
        clock: Callable[[], float] = perf_counter,
    ) -> None:
        super().__init__()
        self.setObjectName("SessionPlayback")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self._audio, self._speaker, self._sounding = audio, speaker, sounding
        self._continuation = audio
        self._delete_audio = delete_audio
        self._audio_gone = False
        self._ranges = tuple(audio.recorded_ranges())
        self._caption_ranges: tuple[tuple[int, int], ...] = ()
        self._silence_skips: tuple[tuple[float, float], ...] = ()
        self._generation = 0
        self._stop: Event | None = None
        self._highlight_active = False
        self._events = _PlaybackEvents()
        self._events.progress.connect(self._progress)
        self._events.sounded.connect(self._sounded)
        self._clock = clock
        self._sounding_at = 0.0
        self._sounding_spans: tuple[PlaybackSpan, ...] = ()
        self._playhead = QTimer(self)
        self._playhead.setInterval(KARAOKE_REFRESH_MS)
        self._playhead.setTimerType(Qt.TimerType.PreciseTimer)
        self._playhead.timeout.connect(self._advance_playhead)
        self._events.ended.connect(self._ended)
        self._events.audio_deleted.connect(
            self._audio_deleted, Qt.ConnectionType.QueuedConnection
        )
        layout = QBoxLayout(QBoxLayout.Direction.LeftToRight, self)
        layout.setSizeConstraint(QLayout.SizeConstraint.SetNoConstraint)
        margin_x = style.px(16)
        margin_y = style.px(8)
        layout.setContentsMargins(margin_x, margin_y, margin_x, margin_y)
        layout.setSpacing(style.px(8))
        self._transport = QHBoxLayout()
        self._transport.setSpacing(style.px(6))
        self._controls = QHBoxLayout()
        self._controls.setSpacing(style.px(6))
        self._controls.setAlignment(Qt.AlignmentFlag.AlignTrailing)
        layout.addLayout(self._transport, 1)
        layout.addLayout(self._controls)

        duration = audio.duration_ms
        self.previous_caption = GlyphButton(Glyph.PREVIOUS, self)
        self.previous_caption.setObjectName("session_playback.previous")
        self.previous_caption.setAccessibleName(_tr("Previous caption"))
        self.previous_caption.setToolTip(key_tooltip(_tr("Previous caption"), "Ctrl+["))
        self.previous_caption.setCursor(Qt.CursorShape.PointingHandCursor)
        self.previous_caption.setEnabled(False)
        self.previous_caption.clicked.connect(self.jump_previous_caption)
        attach_icon_tooltip(self.previous_caption)

        self.play = QPushButton(_tr("Play"))
        self.play.setObjectName("SessionPlay")
        self.play.setCursor(Qt.CursorShape.PointingHandCursor)
        self.play.clicked.connect(self._toggle)

        self.next_caption = GlyphButton(Glyph.NEXT, self)
        self.next_caption.setObjectName("session_playback.next")
        self.next_caption.setAccessibleName(_tr("Next caption"))
        self.next_caption.setToolTip(key_tooltip(_tr("Next caption"), "Ctrl+]"))
        self.next_caption.setCursor(Qt.CursorShape.PointingHandCursor)
        self.next_caption.setEnabled(False)
        self.next_caption.clicked.connect(self.jump_next_caption)
        attach_icon_tooltip(self.next_caption)

        self.elapsed = QLabel(_elapsed(0))
        self.elapsed.setObjectName("session_playback.elapsed")
        self.elapsed.setProperty("foot", True)
        self.timeline = _Timeline(duration, self._ranges)
        self.timeline.valueChanged.connect(self._seek)
        self.timeline.sliderMoved.connect(lambda ms: self._seek(ms, preview=True))
        self.timeline.setTracking(False)
        self.duration_label = QLabel(_elapsed(duration))
        self.duration_label.setObjectName("session_playback.duration")
        self.duration_label.setProperty("foot", True)

        for widget in (
            self.previous_caption,
            self.play,
            self.next_caption,
            self.elapsed,
        ):
            self._transport.addWidget(widget)
        self._transport.addWidget(self.timeline, 1)
        self._transport.addWidget(self.duration_label)

        self.skip_silences = SwitchButton(self)
        self.skip_silences.setText(_tr("Skip silences"))
        self.skip_silences.setObjectName("session_playback.skip_silences")
        self.skip_silences.setAccessibleName(_tr("Skip silences"))
        self.skip_silences.setChecked(True)
        self.skip_silences.setSizePolicy(
            QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed
        )
        self.skip_silences.setToolTip(_tr("Skip stretches with no captions"))
        self.skip_silences.toggled.connect(self._skip_silences_toggled)
        self._controls.addWidget(self.skip_silences)

        self.speed = DescribedCombo()
        self.speed.setAccessibleName(_tr("Playback speed"))
        for speed in PLAYBACK_SPEEDS:
            self.speed.add_choice(f"{speed:g}×", speed, _speed_note(speed))
        self.speed.setCurrentIndex(self.speed.findData(1.0))
        self.speed.currentIndexChanged.connect(self._change_speed)
        self._controls.addWidget(self.speed)

        self.space_hint = QLabel(_tr("Space"), self)
        self.space_hint.setObjectName("session_playback.space_hint")
        self.space_hint.setProperty("keycap", True)
        self.space_hint.setToolTip(_tr("Press Space to play or pause"))
        self._controls.addWidget(self.space_hint)
        self._panel_mode = False

    def use_panel_transport(self) -> None:
        """Slim transport for the docked panel: prev/play/next over full-width timeline (DECISIONS #380)."""
        self._panel_mode = True
        self.previous_caption.show()
        self.next_caption.show()
        self.skip_silences.setChecked(False)
        self.skip_silences.hide()
        self.speed.hide()
        self.space_hint.hide()
        for widget in (self.elapsed, self.timeline, self.duration_label):
            self._transport.removeWidget(widget)
        self._transport.addStretch(1)
        self._transport.setSpacing(style.px(4))
        self._controls.setAlignment(Qt.AlignmentFlag.AlignVCenter)
        self._controls.setSpacing(style.px(6))
        self._controls.addWidget(self.elapsed)
        self._controls.addWidget(self.timeline, 1)
        self._controls.addWidget(self.duration_label)
        if isinstance(layout := self.layout(), QBoxLayout):
            layout.setDirection(QBoxLayout.Direction.TopToBottom)
            layout.setContentsMargins(8, 6, 8, 6)
            layout.setSpacing(5)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def set_surface_colors(
        self,
        *,
        gap: str | None = None,
        track: str | None = None,
        played: str | None = None,
        icon_ink: tuple[str, str, str] | None = None,
    ) -> None:
        """Apply Option A glass surface colors (or None to revert to app theme)."""
        self.timeline.set_surface_colors(
            (gap, track, played) if gap and track and played else None
        )
        for button in (self.previous_caption, self.next_caption):
            if button.ink != icon_ink:
                button.ink = icon_ink
                button.update()

    def update_audio(
        self, audio: RecordedSession, continuation: RecordedSession | None = None
    ) -> None:
        """Refresh navigation and publish a snapshot for the current stream."""
        self._audio, self._continuation = audio, continuation or audio
        ranges = tuple(audio.recorded_ranges())
        if ranges != self._ranges:
            self._ranges = ranges
            duration = audio.duration_ms
            self.timeline.set_ranges(duration, ranges)
            self.duration_label.setText(_elapsed(duration))

    @property
    def can_delete_audio(self) -> bool:
        return self._delete_audio is not None and not self._audio_gone

    @property
    def encoded_bytes(self) -> int | None:
        return self._audio.encoded_bytes

    def set_caption_ranges(self, ranges: Sequence[tuple[int, int]]) -> None:
        """Register sorted caption ``(start_ms, end_ms)`` spans for jumps and silence skip."""
        self._caption_ranges = tuple(
            sorted(
                (max(0, start), max(0, end)) for start, end in ranges if end >= start
            )
        )
        self._silence_skips = (
            () if self.skip_silences.isHidden() else silence_skips(self._caption_ranges)
        )
        self._sync_caption_buttons()

    def _sync_caption_buttons(self) -> None:
        pos = self.timeline.value()
        # Already sorted. Avoid sorting the transcript twice per playhead tick.
        has_prev = bool(self._caption_ranges and pos > self._caption_ranges[0][0])
        has_next = bool(self._caption_ranges and pos < self._caption_ranges[-1][0])
        if (has_prev, has_next) == (
            self.previous_caption.isEnabled(),
            self.next_caption.isEnabled(),
        ):
            return
        self.previous_caption.setEnabled(has_prev)
        self.next_caption.setEnabled(has_next)
        self.caption_steps_changed.emit()

    def jump_previous_caption(self) -> bool:
        """Jump to the start of the previous caption line, playing or paused."""
        return self._jump_caption(-1)

    def jump_next_caption(self) -> bool:
        """Jump to the start of the next caption line, playing or paused."""
        return self._jump_caption(1)

    def _jump_caption(self, direction: int) -> bool:
        target = adjacent_caption_start(
            self._caption_ranges, self.timeline.value(), direction
        )
        if target is None:
            return False
        clamped = max(0, min(self.timeline.maximum(), target))
        with QSignalBlocker(self.timeline):
            self.timeline.setValue(clamped)
        self._seek(clamped, play=False)
        self._sync_caption_buttons()
        return True

    def event(self, event: QEvent) -> bool:
        handled = super().event(event)
        if event.type() in (QEvent.Type.Resize, QEvent.Type.LayoutRequest):
            box = self.layout()
            if isinstance(box, QBoxLayout) and box.count() == 2:
                self._fit_bar(box)
        return handled

    def _fit_bar(self, box: QBoxLayout) -> None:
        if self._panel_mode:
            if box.direction() != QBoxLayout.Direction.TopToBottom:
                box.setDirection(QBoxLayout.Direction.TopToBottom)
            return
        timeline_hint = self.timeline.sizeHint().width()
        seek_width = max(timeline_hint, style.px(MINIMUM_SEEK_WIDTH))
        inline_width = (
            self._transport.sizeHint().width()
            - timeline_hint
            + seek_width
            + self._controls.sizeHint().width()
            + box.spacing()
        )
        direction = (
            QBoxLayout.Direction.LeftToRight
            if inline_width <= box.contentsRect().width()
            else QBoxLayout.Direction.TopToBottom
        )
        if box.direction() != direction:
            box.setDirection(direction)
        if not self._panel_mode:
            self.space_hint.setVisible(direction == QBoxLayout.Direction.LeftToRight)

    def confirm_delete_audio(self) -> None:
        """Prompt to confirm deleting this session's audio recording."""
        delete_audio = self._delete_audio
        if delete_audio is None or self._audio_gone:
            return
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
        # A durable decision takes effect now. Without one, wait for cleanup.
        accepted = delete_audio(self._events.audio_deleted.emit)
        if accepted is not None:
            self._audio_deleted(accepted)

    def _audio_deleted(self, success: bool) -> None:
        if not self._audio_gone:
            self._audio_gone = success
            self.setEnabled(not success)
            if success:
                self.hide()
            self.audio_deleted.emit(success)
        if not success and self.window().isVisible():
            show_toast(_tr("Could not delete the audio. Try again."), self.window())

    @property
    def has_history_timing(self) -> bool:
        return self._audio.has_history_timing

    def covers(self, start_ms: int | None, end_ms: int | None) -> bool:
        """Whether recorded audio overlaps ``[start_ms, end_ms)``."""
        if not self._audio.has_history_timing or start_ms is None or end_ms is None:
            return False
        return any(
            max(start_ms, ceil(start)) < min(end_ms, end) for start, end in self._ranges
        )

    def play_sentence(self, line: SessionLine, speaker: LineSpeaker | None) -> bool:
        """Only a sentence request may read aloud if the first block is missing."""
        if line.start_ms is None or line.end_ms is None:
            return False
        text = line.edited_original or line.original
        voice = speaker.voice_for(line.spoken_language) if speaker and text else None
        fallback = (text, voice) if voice is not None else None
        return self.seek_line(line.start_ms, line.end_ms, fallback=fallback)

    def seek_line(
        self, start_ms: int, end_ms: int, *, fallback: _Fallback = None
    ) -> bool:
        if not self._audio.has_history_timing:
            return False
        for start, end in self._ranges:
            at = max(start_ms, ceil(start))
            if at < min(end_ms, end):
                with QSignalBlocker(self.timeline):
                    self.timeline.setValue(at)
                self._seek(at, play=True, fallback=fallback)
                self._sync_caption_buttons()
                return True
        return False

    def toggle_playback(self) -> bool:
        """Toggle play/pause (used by Space shortcut outside text inputs)."""
        if not self.isEnabled():
            return False
        self._toggle()
        return True

    def _toggle(self) -> None:
        if self._stop is not None:
            self.pause()
        else:
            at = self.timeline.value()
            self._play(0 if at == self.timeline.maximum() else at)

    def _halt_audio(self) -> None:
        self._generation += 1
        self._sounding_spans = ()
        self._playhead.stop()
        if self._stop is not None:
            self._stop.set()
            self._stop = None
            stop = getattr(self._speaker, "stop", None)
            if LineSpeaker.release_owner(self._speaker, self) and callable(stop):
                stop()
        self.play.setText(_tr("Play"))

    def pause(self) -> None:
        """Pause playback while keeping the karaoke highlight at the current word."""
        if self._stop is None:
            return
        self._halt_audio()
        self._emit_position(self.timeline.value())

    def _play(self, at: int, fallback: _Fallback = None) -> None:
        if not self.isEnabled():
            return
        self._halt_audio()
        generation = self._generation
        stopped = self._stop = Event()
        self._continuation = audio = self._audio
        events = self._events
        self.stream_started.emit()
        speed = float(self.speed.currentData())
        skips = self._silence_skips if self.skip_silences.isChecked() else ()
        self.play.setText(_tr("Pause"))
        pending: tuple[PlaybackSpan, ...] = ()
        next_position: int | None = None
        started = False

        def prepared(spans: tuple[PlaybackSpan, ...]) -> None:
            nonlocal pending
            pending = spans

        def sounding(at: float, seconds: float) -> None:
            nonlocal started, next_position
            started = True
            self._sounding(at, seconds)
            if next_position is not None:
                events.progress.emit(generation, next_position)
                next_position = None
            if pending:
                events.sounded.emit(generation, at, pending)

        def progress(position: int) -> None:
            nonlocal next_position
            if started:
                # The speaker reads ahead. Move the playhead when the queued
                # block reaches the device, not when its samples are decoded.
                next_position = position
            else:
                events.progress.emit(generation, position)

        def blocks() -> Iterator[tuple[bytes, int]]:
            part, position = audio, float(at)
            while not stopped.is_set():
                # Opus pages can end between milliseconds. The underlying seek
                # accepts the exact position, unlike the integer slider.
                yield from part.playback(
                    position,  # type: ignore[arg-type]
                    stopped,
                    progress,
                    speed=speed,
                    prepared=prepared if part.has_history_timing else None,
                    skip_ranges=skips,
                )
                latest = self._continuation
                if latest is part or latest.duration_ms <= part.duration_ms:
                    return
                position = max(s.end_ms for s in part.stretches)
                part = latest

        LineSpeaker.claim(self._speaker, self)
        self._speaker.play_clip(
            blocks, sounding, lambda ok: events.ended.emit(generation, ok), fallback
        )

    def stop(self) -> None:
        was_active = self._stop is not None or self._highlight_active
        self._halt_audio()
        if was_active:
            self._highlight_active = False
            self.playing_position.emit(None)

    def _ended(self, generation: int, completed: bool) -> None:
        if generation == self._generation:
            LineSpeaker.release_owner(self._speaker, self)
            if completed:
                # The finished stream may have used a shorter extent.
                self._progress(generation, self._continuation.duration_ms)
            self.stop()

    def _seek(
        self,
        position: int,
        *,
        play: bool = False,
        fallback: _Fallback = None,
        preview: bool = False,
    ) -> None:
        self.seeking.emit(position)
        self._display_position(position)
        if not preview and (play or self._stop is not None):
            self._play(position, fallback)
        self._emit_position(position)

    def _change_speed(self) -> None:
        if self._stop is not None:
            self._play(self.timeline.value())

    def _skip_silences_toggled(self, _checked: bool) -> None:
        if self._stop is not None:
            self._play(self.timeline.value())

    def _sounded(
        self, generation: int, at: float, spans: tuple[PlaybackSpan, ...]
    ) -> None:
        if generation != self._generation:
            return
        self._sounding_at, self._sounding_spans = at, spans
        self._playhead.start()
        self._advance_playhead()

    def _advance_playhead(self) -> None:
        frames = round((self._clock() - self._sounding_at) * self._audio.output_rate)
        position = played_position(self._sounding_spans, frames)
        if position is None:
            self._playhead.stop()
        else:
            self._show_position(int(position))

    def _progress(self, generation: int, position: int) -> None:
        if generation != self._generation:
            return
        self._sounding_spans = ()
        self._playhead.stop()
        self._show_position(position)

    def _show_position(self, position: int) -> None:
        if self.timeline.isSliderDown():
            return
        with QSignalBlocker(self.timeline):
            self.timeline.setValue(position)
        self._display_position(position)
        self._emit_position(position)

    def _display_position(self, position: int) -> None:
        self.elapsed.setText(_elapsed(position))
        self._sync_caption_buttons()

    def _emit_position(self, position: int) -> None:
        if not self._audio.has_history_timing:
            return
        index = (
            bisect_right(self._ranges, float(position), key=lambda span: span[0]) - 1
        )
        at = position if index >= 0 and position < self._ranges[index][1] else None
        self._highlight_active = at is not None
        self.playing_position.emit(at)
