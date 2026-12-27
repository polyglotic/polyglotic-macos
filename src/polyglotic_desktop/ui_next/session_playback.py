"""Playback controls for the audio attached to a kept transcript."""

from __future__ import annotations

from bisect import bisect_right
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from math import ceil
from threading import Event
from time import perf_counter

from PySide6.QtCore import (
    QEvent,
    QObject,
    QSignalBlocker,
    QSize,
    Qt,
    QThreadPool,
    QTimer,
    Signal,
    Slot,
)
from PySide6.QtGui import QKeyEvent, QMouseEvent
from PySide6.QtWidgets import (
    QApplication,
    QBoxLayout,
    QComboBox,
    QLabel,
    QLayout,
    QMessageBox,
    QPushButton,
    QSizePolicy,
    QSlider,
    QSpacerItem,
    QStyle,
    QStyleOptionSlider,
    QWidget,
)

from polyglotic_desktop.app.transcript_player import (
    PLAYBACK_SPEEDS,
    PlaybackGain,
    PlaybackSpan,
    RecordedSession,
    adjacent_caption_start,
    caption_activity_segments,
    played_position,
    silence_skips,
)
from polyglotic_desktop.ports.history import SessionLine
from polyglotic_desktop.ports.speaker import ClipSpeaker, Sounding, Voice
from polyglotic_desktop.ui_next.explain import DescribedCombo
from polyglotic_desktop.ui_next.kit import style
from polyglotic_desktop.ui_next.kit.controls import GlyphButton, SwitchButton
from polyglotic_desktop.ui_next.kit.copying import TYPING
from polyglotic_desktop.ui_next.kit.form import named, row
from polyglotic_desktop.ui_next.kit.glyphs import Glyph
from polyglotic_desktop.ui_next.kit.line_actions import attach_icon_tooltip, key_tooltip
from polyglotic_desktop.ui_next.kit.toast import show_toast
from polyglotic_desktop.ui_next.line_karaoke import KARAOKE_REFRESH_MS, LineSpeaker
from polyglotic_desktop.ui_next.session_timeline import _Timeline

_Fallback = tuple[str, Voice] | None

MINIMUM_SEEK_WIDTH = 104
"""Logical pixels reserved for the seek control before secondary controls wrap."""


def _tr(text: str) -> str:
    return QApplication.translate("SessionPlayback", text)


def _elapsed(ms: int) -> str:
    minutes, seconds = divmod(max(0, ms) // 1000, 60)
    return f"{minutes}:{seconds:02}"


def _speed_note(speed: float) -> str:
    return {
        0.5: _tr("Half speed, for fast or dense speech."),
        0.75: _tr("Slower, to catch every word."),
        1.0: _tr("Normal speed, as recorded."),
        1.25: _tr("Slightly faster than recorded."),
        1.5: _tr("Faster, for reviewing a session."),
        2.0: _tr("Double speed, for skimming."),
    }.get(speed, "")


def player_arrow_direction(event: QKeyEvent) -> int:
    """Return ``-1``/``1`` for unmodified Left/Right outside typing widgets."""
    mods = event.modifiers() & ~Qt.KeyboardModifier.KeypadModifier
    if mods != Qt.KeyboardModifier.NoModifier or isinstance(
        QApplication.focusWidget(), (TYPING, QComboBox, _Volume)
    ):
        return 0
    if event.key() == Qt.Key.Key_Left:
        return -1
    return 1 if event.key() == Qt.Key.Key_Right else 0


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
    ended = Signal(int, bool, int)
    audio_deleted = Signal(bool)


@dataclass
class _PlaybackSource:
    latest: RecordedSession
    gain: PlaybackGain


class _Volume(QSlider):
    @Slot(float)
    def set_level(self, level: float) -> None:
        self.setValue(round(level * 100))

    def mousePressEvent(self, event: QMouseEvent) -> None:
        # Jump directly on a groove click, then let Qt take over dragging.
        option = QStyleOptionSlider()
        self.initStyleOption(option)
        handle = self.style().subControlRect(
            QStyle.ComplexControl.CC_Slider,
            option,
            QStyle.SubControl.SC_SliderHandle,
            self,
        )
        point = event.position().toPoint()
        if event.button() == Qt.MouseButton.LeftButton and not handle.contains(point):
            x = point.x() - handle.width() // 2
            span = self.width() - handle.width()
            level = QStyle.sliderValueFromPosition(0, 100, x, span, option.upsideDown)
            self.setSliderPosition(level)
        super().mousePressEvent(event)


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
        self._source = _PlaybackSource(audio, PlaybackGain())
        self._delete_audio, self._audio_gone = delete_audio, False
        self._ranges = tuple(audio.recorded_ranges())
        self._caption_ranges: tuple[tuple[int, int], ...] = ()
        self._silence_skips: tuple[tuple[float, float], ...] = ()
        self._generation, self._highlight_active = 0, False
        self._stop: Event | None = None
        self._stop_at_ms: int | None = None
        self._events = _PlaybackEvents()
        self._events.progress.connect(self._progress)
        self._events.sounded.connect(self._sounded)
        self._clock, self._sounding_at = clock, 0.0
        self._sounding_spans: tuple[PlaybackSpan, ...] = ()
        self._playhead = QTimer(
            self, interval=KARAOKE_REFRESH_MS, timerType=Qt.TimerType.PreciseTimer
        )
        self._playhead.timeout.connect(self._advance_playhead)
        self._events.ended.connect(self._ended)
        self._events.audio_deleted.connect(
            self._audio_deleted, Qt.ConnectionType.QueuedConnection
        )
        self._bar = QBoxLayout(QBoxLayout.Direction.TopToBottom)
        self._bar.setSizeConstraint(QLayout.SizeConstraint.SetNoConstraint)
        mx, my, gap = style.px(12), style.px(8), style.px(4)
        self._bar.setContentsMargins(mx, my, mx, my)
        self._bar.setSpacing(style.px(6))

        def icon(glyph: Glyph, name: str) -> GlyphButton:
            button = named(GlyphButton(glyph, self), f"session_playback.{name}")
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            attach_icon_tooltip(button)
            return button

        def step(
            glyph: Glyph, name: str, label: str, keys: str, click: Callable[[], object]
        ) -> GlyphButton:
            button = named(icon(glyph, name), spoken=label)
            button.setToolTip(key_tooltip(label, keys))
            button.setEnabled(False)
            button.clicked.connect(click)
            return button

        self.previous_caption = step(
            Glyph.PREVIOUS,
            "previous",
            _tr("Previous caption"),
            "Left / Ctrl+[",
            self.jump_previous_caption,
        )
        self.play = named(QPushButton(_tr("Play")), "SessionPlay")
        self.play.setCursor(Qt.CursorShape.PointingHandCursor)
        self.play.clicked.connect(self.toggle_playback)
        self.next_caption = step(
            Glyph.NEXT,
            "next",
            _tr("Next caption"),
            "Right / Ctrl+]",
            self.jump_next_caption,
        )

        self.elapsed = named(QLabel(_elapsed(0)), "session_playback.elapsed", foot=True)
        self.timeline = _Timeline(audio.duration_ms, self._ranges)
        self.timeline.setMinimumWidth(style.px(MINIMUM_SEEK_WIDTH))
        self.timeline.set_caption_step(self._jump_caption)
        self.timeline.valueChanged.connect(self._seek)
        self.timeline.sliderMoved.connect(lambda ms: self._seek(ms, preview=True))
        self.timeline.setTracking(False)
        self.duration_label = named(
            QLabel(_elapsed(self.timeline.maximum())),
            "session_playback.duration",
            foot=True,
        )
        self._buttons = (self.previous_caption, self.play, self.next_caption)
        self._transport = row(*self._buttons, self.elapsed, spacing=gap)
        self._transport.addWidget(self.timeline, 1)
        self._transport.addWidget(self.duration_label)

        skip_label = _tr("Skip silences")
        skip = named(SwitchButton(self), "session_playback.skip_silences", skip_label)
        skip.setText(skip_label)
        skip.setChecked(True)
        skip.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        skip.setToolTip(_tr("Skip stretches with no captions"))
        skip.toggled.connect(self._restart_if_playing)
        self.skip_silences = skip

        self.speed = DescribedCombo()
        self.speed.setAccessibleName(_tr("Playback speed"))
        for speed in PLAYBACK_SPEEDS:
            self.speed.add_choice(f"{speed:g}×", speed, _speed_note(speed))
        self.speed.setCurrentIndex(self.speed.findData(1.0))
        self.speed.currentIndexChanged.connect(self._restart_if_playing)

        self.mute = icon(Glyph.SPEAKER, "mute")
        self.mute.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.mute.clicked.connect(self._toggle_mute)
        vol = _Volume(Qt.Orientation.Horizontal, self)
        self.volume = named(vol, "session_playback.volume", _tr("Recording volume"))
        vol.setMinimumHeight(GlyphButton.TARGET)
        vol.setRange(0, 100)
        vol.setTracking(False)
        vol.sliderMoved.connect(self._volume_changed)
        vol.valueChanged.connect(self._volume_changed)
        vol.setValue(100)
        hint = QLabel(_tr("Space"), self)
        hint.setToolTip(_tr("Press Space to play or pause"))
        self.space_hint = named(hint, "session_playback.space_hint", keycap=True)
        self._controls = row(skip, self.speed, self.mute, spacing=gap)
        self._controls.setAlignment(Qt.AlignmentFlag.AlignTrailing)
        self._controls.addWidget(vol, 1)
        self._controls.addWidget(hint)
        self._panel_mode = False
        self._transport_stretch: QSpacerItem | None = None
        self._live_pill: QWidget | None = None
        self._on_live_pill_resize: Callable[[], None] | None = None
        self._bar.addLayout(self._transport, 1)
        self._bar.addLayout(self._controls)
        self.setLayout(self._bar)

    def _toggle_mute(self) -> None:
        self.volume.setValue(0 if self.volume.value() else self._previous_volume)

    def _volume_changed(self, percent: int) -> None:
        self._source.gain.set(percent / 100)
        if percent and not self.volume.isSliderDown():
            self._previous_volume = percent
        self.volume.setToolTip(
            _tr("Recording volume {percent}%").format(percent=percent)
        )
        label = _tr("Mute recording") if percent else _tr("Unmute recording")
        self.mute.setAccessibleName(label)
        self.mute.setToolTip(label)
        self.mute.glyph = Glyph.SPEAKER if percent else Glyph.NO_VOICE
        self.mute.update()

    def use_panel_transport(self) -> None:
        """Keep transport, seek and volume on separate rows in the docked panel."""
        self._panel_mode = True
        self.timeline.setMinimumWidth(MINIMUM_SEEK_WIDTH)
        self.skip_silences.setChecked(False)
        self.skip_silences.hide()
        self.space_hint.hide()
        self._transport_stretch = QSpacerItem(0, 0)
        self._transport.addSpacerItem(self._transport_stretch)
        self._transport.setStretch(self._transport.count() - 1, 1)
        self._controls.setAlignment(Qt.AlignmentFlag.AlignVCenter)
        seek = row(spacing=self._controls.spacing())
        self._bar.insertLayout(1, seek)
        for widget in (self.elapsed, self.timeline, self.duration_label):
            self._transport.removeWidget(widget)
            seek.addWidget(widget, int(widget is self.timeline))
        self._bar.setDirection(QBoxLayout.Direction.TopToBottom)
        self._bar.setContentsMargins(8, 6, 8, 6)
        self._bar.setSpacing(5)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def attach_live_pill(
        self, pill: QWidget, *, on_resize: Callable[[], None] | None = None
    ) -> None:
        """Mount the side panel's Back to live pill at the trailing end of the transport row."""
        assert self._panel_mode, "attach_live_pill requires panel transport mode"
        self._live_pill = pill
        self._on_live_pill_resize = on_resize
        self._transport.addWidget(pill, 0, Qt.AlignmentFlag.AlignVCenter)
        self.sync_live_pill_height()

    def sync_live_pill_height(self) -> None:
        """Reserve the pill's height in the transport row so toggling it never shifts the bar."""
        if self._transport_stretch is None:
            return
        height = max(button.sizeHint().height() for button in self._buttons)
        if (pill := self._live_pill) is not None:
            pill.ensurePolished()
            for child in pill.findChildren(QWidget):
                child.ensurePolished()
            height = max(height, pill.sizeHint().height(), pill.minimumHeight())
        self._transport_stretch.changeSize(0, height, QSizePolicy.Policy.Expanding)
        # A restyle also changes the speed and mute row. Measure both before
        # the parent takes its first height with the pill hidden.
        self._transport.invalidate()
        self._controls.invalidate()
        self._bar.activate()
        self.updateGeometry()

    def detach_live_pill(self, pill: QWidget, owner: QWidget) -> None:
        """Remove `pill` from the transport row and return ownership to `owner`."""
        self._transport.removeWidget(pill)
        if pill.parentWidget() is self:
            pill.setParent(owner)
        if self._live_pill is pill:
            self._live_pill = None
            self._on_live_pill_resize = None
        self.sync_live_pill_height()

    def live_pill_room(self, available_width: int) -> int:
        """Horizontal room left for the attached live pill inside the transport row."""
        margins = self._bar.contentsMargins() + self._transport.contentsMargins()
        visible = self.isVisible() and self.width() > 0
        width = min(available_width, self.width()) if visible else available_width
        right = width - margins.right()
        spacing = max(0, self._transport.spacing())
        room = right - margins.left() - (spacing if self._live_pill is not None else 0)
        free = right
        for button in self._buttons:
            if button.isHidden():
                continue
            button.ensurePolished()
            laid_out = button.width() if visible and button.isVisible() else 0
            room -= spacing + max(
                button.sizeHint().width(), button.minimumSizeHint().width(), laid_out
            )
            if laid_out:
                rect = QStyle.visualRect(
                    self.layoutDirection(), self.rect(), button.geometry()
                )
                free = min(free, right - rect.right() - 1 - 2 * spacing)
        return max(0, min(room, free))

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
        for button in (self.previous_caption, self.next_caption, self.mute):
            if button.ink != icon_ink:
                button.ink = icon_ink
                button.update()

    def update_audio(
        self, audio: RecordedSession, continuation: RecordedSession | None = None
    ) -> None:
        """Refresh navigation and publish a snapshot for the current stream."""
        self._audio, self._source.latest = audio, continuation or audio
        ranges = tuple(audio.recorded_ranges())
        if ranges != self._ranges:
            self._ranges = ranges
            self.timeline.set_ranges(audio.duration_ms, ranges)
            self.duration_label.setText(_elapsed(audio.duration_ms))
            self._refresh_timeline_activity()

    @property
    def can_delete_audio(self) -> bool:
        return self._delete_audio is not None and not self._audio_gone

    @property
    def encoded_bytes(self) -> int | None:
        return self._audio.encoded_bytes

    def set_caption_ranges(self, ranges: Sequence[tuple[int, int]]) -> None:
        """Register sorted caption ``(start_ms, end_ms)`` spans for jumps and silence skip."""
        self._caption_ranges = tuple(
            sorted((max(0, s), max(0, e)) for s, e in ranges if e >= s)
        )
        self._silence_skips = (
            () if self.skip_silences.isHidden() else silence_skips(self._caption_ranges)
        )
        self._refresh_timeline_activity()
        self._sync_caption_buttons()

    def set_saved_positions(self, positions_ms: Sequence[int]) -> None:
        """Mark saved caption positions (in ms) along the scrubber rail."""
        self.timeline.set_saved_markers(positions_ms)

    def _refresh_timeline_activity(self) -> None:
        self.timeline.set_caption_activity(
            caption_activity_segments(self._caption_ranges, self._ranges, merge=False),
            has_captions=bool(self._caption_ranges),
        )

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

    def handle_arrow_key(self, event: QKeyEvent) -> bool:
        """Jump captions on unmodified Left/Right outside typing widgets."""
        if not self.isVisible() or not (direction := player_arrow_direction(event)):
            return False
        self._jump_caption(direction)
        event.accept()
        return True

    def _jump_caption(self, direction: int) -> bool:
        target = adjacent_caption_start(
            self._caption_ranges, self.timeline.value(), direction
        )
        if target is None:
            return False
        clamped = max(0, min(self.timeline.maximum(), target))
        with QSignalBlocker(self.timeline):
            self.timeline.setValue(clamped)
        self._seek(clamped)
        return True

    def minimumSizeHint(self) -> QSize:
        # An inline minimum would prevent the host shrinking enough to wrap.
        size = super().minimumSizeHint()
        if self._bar.direction() == QBoxLayout.Direction.LeftToRight:
            margins = self._bar.contentsMargins()
            row = self._transport.minimumSize().expandedTo(self._controls.minimumSize())
            size.setWidth(row.width() + margins.left() + margins.right())
        return size

    def event(self, event: QEvent) -> bool:
        kind, handled = event.type(), super().event(event)
        if kind in (QEvent.Type.Resize, QEvent.Type.LayoutRequest) and self.layout():
            if not self._panel_mode:
                self._fit_bar(self._bar)
            elif event.type() == QEvent.Type.Resize and self._on_live_pill_resize:
                self._on_live_pill_resize()
                self._bar.activate()
        return handled

    def _fit_bar(self, box: QBoxLayout) -> None:
        room = self.contentsRect().marginsRemoved(box.contentsMargins()).width()
        room -= self._transport.sizeHint().width() + box.spacing()
        hint = self.space_hint.sizeHint().width() + self._controls.spacing()
        shown_hint = 0 if self.space_hint.isHidden() else hint
        needed = self._controls.sizeHint().width() - shown_hint
        self.space_hint.setVisible(room >= needed + hint)
        vol = self.volume
        needed -= max(0, vol.sizeHint().width() - 2 * vol.minimumSizeHint().width())
        direction = QBoxLayout.Direction
        box.setDirection(
            direction.LeftToRight if room >= needed else direction.TopToBottom
        )
        box.activate()

    def confirm_delete_audio(self) -> None:
        """Prompt to confirm deleting this session's audio recording."""
        delete_audio = self._delete_audio
        if delete_audio is None or self._audio_gone:
            return
        box = named(
            QMessageBox(
                QMessageBox.Icon.Warning,
                _tr("Delete audio"),
                _tr("Delete this session's audio?"),
                QMessageBox.StandardButton.Cancel,
                self,
            ),
            "history.confirm_delete_audio",
        )
        delete = box.addButton(
            _tr("Delete audio"), QMessageBox.ButtonRole.DestructiveRole
        )
        box.setDefaultButton(QMessageBox.StandardButton.Cancel)
        box.exec()
        if box.clickedButton() is not delete:
            return
        self.stop()
        self.setEnabled(False)
        if (accepted := delete_audio(self._events.audio_deleted.emit)) is not None:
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
        return (
            self._audio.has_history_timing
            and start_ms is not None
            and end_ms is not None
            and any(max(start_ms, ceil(s)) < min(end_ms, e) for s, e in self._ranges)
        )

    def play_sentence(
        self,
        line: SessionLine,
        speaker: LineSpeaker | None,
        *,
        stop_at_end: bool = False,
    ) -> bool:
        """Only a sentence request may read aloud if the first block is missing."""
        if line.start_ms is None or line.end_ms is None:
            return False
        text = line.edited_original or line.original
        voice = speaker.voice_for(line.spoken_language) if speaker and text else None
        fb = (text, voice) if voice is not None else None
        return self.seek_line(
            line.start_ms, line.end_ms, fallback=fb, stop_at_end=stop_at_end
        )

    def seek_line(
        self,
        start_ms: int,
        end_ms: int,
        *,
        fallback: _Fallback = None,
        stop_at_end: bool = False,
    ) -> bool:
        stop_at = end_ms if stop_at_end else None
        self._paused_stop_at_ms = stop_at
        if self._audio.has_history_timing:
            for s, e in self._ranges:
                if (at := max(start_ms, ceil(s))) < min(end_ms, e):
                    with QSignalBlocker(self.timeline):
                        self.timeline.setValue(at)
                    self._seek(at, play=True, fallback=fallback, end_ms=stop_at)
                    return True
        return False

    def toggle_playback(self) -> bool:
        """Toggle play/pause (used by Space shortcut outside text inputs)."""
        if not self.isEnabled():
            return False
        if self._stop is not None:
            self.pause()
        else:
            at = self.timeline.value()
            paused_stop = getattr(self, "_paused_stop_at_ms", None)
            if paused_stop is not None and at >= paused_stop:
                paused_stop = None
                self._paused_stop_at_ms = None
            start_at = 0 if at == self.timeline.maximum() else at
            self._play(start_at, end_ms=paused_stop)
        return True

    def _halt_audio(self) -> None:
        self._generation += 1
        self._sounding_spans, self._stop_at_ms = (), None
        self._playhead.stop()
        if self._stop is not None:
            self._stop.set()
            self._stop = None
            stop = getattr(self._speaker, "stop", None)
            if LineSpeaker.release_owner(self._speaker, self) and callable(stop):
                stop()
        self.play.setText(_tr("Play"))

    def pause(self) -> None:
        """Pause playback while keeping the karaoke highlight and active line boundary."""
        if self._stop is not None:
            self._paused_stop_at_ms = self._stop_at_ms
            self._halt_audio()
            self._emit_position(self.timeline.value())

    def _play(
        self, at: int, fallback: _Fallback = None, end_ms: int | None = None
    ) -> None:
        if not self.isEnabled():
            return
        self._halt_audio()
        generation, stopped = self._generation, Event()
        self._stop = stopped
        events, source, hush = self._events, self._source, self._sounding
        source.latest = part = self._audio
        stop_at = None if end_ms is None else min(end_ms, part.duration_ms)
        self._stop_at_ms = stop_at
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
            hush(at, seconds)
            if next_position is not None:
                events.progress.emit(generation, next_position)
                next_position = None
            if pending:
                events.sounded.emit(generation, at, pending)

        def progress(position: int) -> None:
            nonlocal next_position
            if started:
                next_position = position
            else:
                events.progress.emit(generation, position)

        def blocks() -> Iterator[tuple[bytes, int]]:
            nonlocal part
            position = float(at)
            while not stopped.is_set():
                yield from part.playback(
                    position,  # type: ignore[arg-type]
                    stopped,
                    progress,
                    speed=speed,
                    gain=source.gain,
                    prepared=prepared if part.has_history_timing else None,
                    end_ms=stop_at,
                    skip_ranges=() if stop_at is not None else skips,
                )
                latest = source.latest
                if (
                    stop_at is not None
                    or latest is part
                    or latest.duration_ms <= part.duration_ms
                ):
                    return
                position = max(s.end_ms for s in part.stretches)
                part = latest

        def ended(ok: bool) -> None:
            events.ended.emit(
                generation, ok, part.duration_ms if stop_at is None else stop_at
            )

        LineSpeaker.claim(self._speaker, self)
        self._speaker.play_clip(blocks, sounding, ended, fallback)

    def stop(self) -> None:
        was_active = self._stop is not None or self._highlight_active
        self._halt_audio()
        if was_active:
            self._highlight_active = False
            self.playing_position.emit(None)

    def _ended(self, generation: int, completed: bool, end_ms: int) -> None:
        if generation == self._generation:
            LineSpeaker.release_owner(self._speaker, self)
            if completed:
                self._progress(generation, end_ms)
            self.stop()

    def _seek(
        self,
        pos: int,
        *,
        play: bool = False,
        fallback: _Fallback = None,
        preview: bool = False,
        end_ms: int | None = None,
    ) -> None:
        self.seeking.emit(pos)
        self.elapsed.setText(_elapsed(pos))
        self._sync_caption_buttons()
        if not preview and (play or self._stop is not None):
            self._play(pos, fallback, end_ms=end_ms)
        self._emit_position(pos)

    def _restart_if_playing(self) -> None:
        if self._stop is not None:
            self._play(self.timeline.value(), end_ms=self._stop_at_ms)

    def _sounded(self, gen: int, at: float, spans: tuple[PlaybackSpan, ...]) -> None:
        if gen == self._generation:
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
        if generation == self._generation:
            self._sounding_spans = ()
            self._playhead.stop()
            self._show_position(position)

    def _show_position(self, position: int) -> None:
        if not self.timeline.isSliderDown():
            with QSignalBlocker(self.timeline):
                self.timeline.setValue(position)
            self.elapsed.setText(_elapsed(position))
            self._sync_caption_buttons()
            self._emit_position(position)

    def _emit_position(self, pos: int) -> None:
        if self._audio.has_history_timing:
            i = bisect_right(self._ranges, float(pos), key=lambda s: s[0]) - 1
            at = pos if i >= 0 and pos < self._ranges[i][1] else None
            self._highlight_active = at is not None
            self.playing_position.emit(at)
