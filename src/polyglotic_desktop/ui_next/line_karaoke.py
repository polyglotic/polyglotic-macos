"""Unified sentence playback (`LineSpeaker`) and karaoke playhead (`LineKaraoke`)."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from time import perf_counter
from typing import TYPE_CHECKING, ClassVar, Protocol
from weakref import WeakValueDictionary, ref

from PySide6.QtCore import QObject, Qt, QTimer, Signal
from PySide6.QtWidgets import QApplication, QWidget

from polyglotic_desktop.core.listening.caption_model import Words
from polyglotic_desktop.core.listening.clip_limits import MARGIN
from polyglotic_desktop.core.listening.display import RowKind
from polyglotic_desktop.core.listening.timing import CaptionId
from polyglotic_desktop.ports.history import LineRef
from polyglotic_desktop.ports.speaker import Speaker, Voice
from polyglotic_desktop.ui_next.kit.line_actions import (
    listen_action,
    pc_voice_notice,
    tool_button,
)
from polyglotic_desktop.ui_next.kit.toast import show_toast
from polyglotic_desktop.ui_next.views.captions import Line
from polyglotic_desktop.ui_next.views.sentence_playback import (
    PC_VOICE_NOTICE_SEC,
    PlaybackSource,
    PlaybackTarget,
    PlayKey,
    RecordingSlice,
    decide_line_playback,
    target_for_line,
)
from polyglotic_desktop.ui_next.views.sentences import SavedLines

if TYPE_CHECKING:
    from polyglotic_desktop.app.transcript_player import TimedLine
    from polyglotic_desktop.ui_next.panel_cards import SavedCard

KARAOKE_REFRESH_MS = 16
"""Playhead refresh in ms (8-33). Follow word boundaries at about 60 Hz."""


def karaoke_words_for_line(
    line: Line,
    span: tuple[int, int] | None,
    *,
    links_active: bool = False,
) -> dict[int, list[Words]]:
    """Build a ``said_now`` map for ``line`` from an original-row character span."""
    if span is None or not line.rows:
        return {}
    start, end = span
    if end <= start:
        return {}
    lit = [Words(RowKind.ORIGINAL, 0, start, end)]
    if (
        links_active
        and len(line.rows) >= 2
        and line.rows[0].links
        and line.rows[1].links
    ):
        from polyglotic_desktop.ui_next.views.sentence_links import (
            linked_translation_spans,
        )

        for t_start, t_end in linked_translation_spans(
            line.rows[0].links, line.rows[1].links, (start, end)
        ):
            lit.append(Words(RowKind.TRANSLATION, 0, t_start, t_end))
    return {line.key: lit}


class LineKaraoke(QObject):
    """Drives word-level karaoke spans for one active recorded line playback."""

    span_changed = Signal(object, object)

    def __init__(
        self,
        parent: QObject | None = None,
        *,
        clock: Callable[[], float] = perf_counter,
    ) -> None:
        super().__init__(parent)
        self._clock = clock
        self._active: tuple[object, TimedLine, float, float] | None = None
        self._last_span: tuple[int, int] | None = None
        self._timer = QTimer(self)
        self._timer.setInterval(KARAOKE_REFRESH_MS)
        self._timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._timer.timeout.connect(self.advance)

    @property
    def active_key(self) -> object | None:
        return self._active[0] if self._active is not None else None

    def start(
        self,
        key: object,
        text: str,
        started_at: float,
        duration_ms: int,
        slice_info: RecordingSlice,
        *,
        edited: bool = False,
        rate: float = 1.0,
    ) -> None:
        from polyglotic_desktop.ui_next.views.karaoke import saved_sentence_timings

        self.stop()
        timed = saved_sentence_timings(
            text,
            heard_original=slice_info.heard_original or text,
            words_json=slice_info.words_json,
            start_ms=slice_info.line_start_ms,
            end_ms=slice_info.line_end_ms,
            clip_duration_ms=duration_ms,
            margin_ms=round(MARGIN.value * 1000),
            edited=edited,
            clip_start_ms=(
                slice_info.start_ms if slice_info.clip_key is None else None
            ),
        )
        speed = max(0.25, min(4.0, float(rate)))
        self._active = (key, timed, started_at, speed)
        self._timer.start()
        self.advance()

    def advance(self) -> None:
        if self._active is None:
            self._timer.stop()
            return
        key, timed, started_at, rate = self._active
        elapsed_ms = max(0, round((self._clock() - started_at) * 1000 * rate))
        if elapsed_ms >= timed.end_ms:
            self.stop()
            return
        from polyglotic_desktop.app.transcript_player import current_word

        match = current_word((timed,), elapsed_ms)
        span = match.span if match is not None else None
        if span != self._last_span:
            self._last_span = span
            self.span_changed.emit(key, span)

    def stop(self) -> None:
        self._timer.stop()
        if self._active is not None:
            key = self._active[0]
            self._active = None
            self._last_span = None
            self.span_changed.emit(key, None)


@dataclass(frozen=True, slots=True)
class _RecordingPlay:
    """Round-trip the original generation through the worker and the Qt queue."""

    generation: int
    key: object

    def current(self, speaker: LineSpeaker | None) -> bool:
        return (
            speaker is not None
            and self.generation == speaker._generation
            and self.key == speaker._playing
        )


@dataclass(frozen=True, slots=True)
class _PlayingLine:
    play: _RecordingPlay
    line: Line


class _BoundKaraoke(QObject):
    """Bind one recorded play to the matching line until its clock stops."""

    def __init__(
        self,
        parent: QObject,
        items: Callable[[], Iterable[Line | SavedCard]],
        saved: SavedLines,
        line_for: Callable[[], Callable[[CaptionId], LineRef | None]],
        paint: Callable[[Line, tuple[int, int] | None], None],
        clock: Callable[[], float],
    ) -> None:
        super().__init__(parent)
        self._items, self._saved = items, saved
        self._line_for, self._paint = line_for, paint
        self._speaker: LineSpeaker | None = None
        self._on_changed: Callable[[], None] | None = None
        self._karaoke = LineKaraoke(self, clock=clock)
        self._karaoke.span_changed.connect(self._on_span)

    def bind(self, speaker: LineSpeaker | None, on_changed: Callable[[], None]) -> None:
        self._on_changed = None if speaker is None else on_changed
        if self._speaker is speaker:
            return
        if self._speaker is not None:
            try:
                self._speaker.changed.disconnect(self._on_speaker_changed)
                self._speaker.recording_started.disconnect(self._on_recording_started)
            except (RuntimeError, TypeError):
                pass
        self._karaoke.stop()
        self._speaker = speaker
        if speaker is not None:
            speaker.changed.connect(self._on_speaker_changed)
            speaker.recording_started.connect(
                self._on_recording_started, Qt.ConnectionType.QueuedConnection
            )

    def stop(self) -> None:
        self._karaoke.stop()

    def _on_speaker_changed(self) -> None:
        if self.sender() is self._speaker and self._on_changed is not None:
            self._on_changed()
        bound = self._karaoke.active_key
        if isinstance(bound, _PlayingLine) and not bound.play.current(self._speaker):
            self.stop()

    def _on_recording_started(
        self,
        play: object,
        started_at: float,
        duration_ms: int,
        slice_info: object,
    ) -> None:
        if (
            not isinstance(slice_info, RecordingSlice)
            or not isinstance(play, _RecordingPlay)
            or not play.current(self._speaker)
        ):
            return
        line_for = self._line_for()
        for item in self._items():
            if isinstance(item, Line):
                line, original, edited = item, "", False
            else:
                if item.saved_word is not None:
                    continue
                line, original, edited = item.line, item._original_text, item._edited
            target = target_for_line(line, self._saved, line_for)
            if target is not None and target.play_key == play.key:
                self._karaoke.start(
                    _PlayingLine(play, line),
                    original or target.text,
                    started_at,
                    duration_ms,
                    slice_info,
                    edited=edited,
                    rate=self._speaker.active_rate
                    if self._speaker is not None
                    else 1.0,
                )
                return

    def _on_span(self, bound: _PlayingLine, span: tuple[int, int] | None) -> None:
        # A gap clears the paint. The clock still owns the line for the next word.
        self._paint(bound.line, span)


class CanvasLineKaraoke(_BoundKaraoke):
    """Binds a `LineSpeaker` to a painted line canvas's `said_now` highlight."""

    def __init__(
        self,
        parent: QObject,
        *,
        lines: Callable[[], Iterable[Line]],
        saved: SavedLines,
        line_for: Callable[[], Callable[[CaptionId], LineRef | None]],
        links_active: Callable[[], bool],
        apply_words: Callable[[dict[int, list[Words]]], None],
        clock: Callable[[], float] = perf_counter,
    ) -> None:
        def paint(line: Line, span: tuple[int, int] | None) -> None:
            apply_words(karaoke_words_for_line(line, span, links_active=links_active()))

        super().__init__(parent, lines, saved, line_for, paint, clock)


class SavedCardsKaraoke(_BoundKaraoke):
    """Drives karaoke spans for `SidePanel`'s Saved sentence cards."""

    def __init__(
        self,
        parent: QObject,
        *,
        cards: Callable[[], Iterable[SavedCard]],
        saved: SavedLines,
        line_for: Callable[[], Callable[[CaptionId], LineRef | None]],
        apply_span: Callable[[int | None, tuple[int, int] | None], None],
        clock: Callable[[], float] = perf_counter,
    ) -> None:
        def paint(line: Line, span: tuple[int, int] | None) -> None:
            apply_span(line.key if span is not None else None, span)

        super().__init__(parent, cards, saved, line_for, paint, clock)


def sentence_playback_target(
    sentence: object,
    language: str,
) -> PlaybackTarget:
    """Build a `PlaybackTarget` from a `SavedSentence`."""
    sid = getattr(sentence, "session_id", None)
    num = getattr(sentence, "line_number", None)
    return PlaybackTarget(
        text=str(getattr(sentence, "original", "")),
        language=language,
        sentence_id=str(getattr(sentence, "id", "")),
        line_ref=LineRef(sid, num) if sid is not None and num is not None else None,
    )


def canvas_has_recording(
    line: Line,
    speaker: LineSpeaker | None,
    saved: SavedLines,
    line_for: Callable[[CaptionId], LineRef | None],
    fallback: Callable[[Line], bool] | None,
) -> bool:
    """Resolve whether a canvas line will play its recording or voice."""
    if (
        speaker is not None
        and speaker._effective_resolver() is not None
        and speaker.has_recording_for_line(line, saved, line_for)
    ):
        return True
    return fallback is not None and fallback(line)


def canvas_listen_line(
    line: Line,
    speaker: LineSpeaker | None,
    saved: SavedLines,
    line_for: Callable[[CaptionId], LineRef | None],
    recorded_listen: Callable[[Line], bool] | None,
    over: QWidget,
) -> bool:
    """Play a canvas line via `LineSpeaker`'s single recording-else-voice decision."""
    if (
        speaker is not None
        and speaker._effective_resolver() is not None
        and speaker.has_recording_for_line(line, saved, line_for)
    ):
        recorder = (
            (lambda _slice: bool(recorded_listen(line)))
            if recorded_listen is not None
            else None
        )
        return speaker.listen_line(
            line, saved, over=over, line_for=line_for, recording_player=recorder
        )
    if recorded_listen is not None and recorded_listen(line):
        if speaker is not None:
            speaker.stop(takeover=True)
        return True
    if speaker is None:
        return False
    return speaker.listen_line(line, saved, over=over, line_for=line_for)


def heard_listen_button(
    row: QWidget,
    said: str,
    spoken: str,
    session_id: str,
    line_number: int,
    line_speaker: LineSpeaker | None,
    speech: object,
) -> QWidget:
    """Build a HeardLines row's Play button routed through `LineSpeaker`."""
    target = PlaybackTarget(
        text=said,
        language=spoken,
        line_ref=LineRef(session_id, line_number) if session_id else None,
    )
    has_rec = line_speaker is not None and line_speaker.has_recording(target)
    listen = tool_button(
        listen_action(False, recording=has_rec), row, object_prefix=row.objectName()
    )
    if line_speaker is not None:
        listen.clicked.connect(
            lambda _=False, t=target, r=row: line_speaker.listen_target(t, over=r)
        )
    elif speech is not None and hasattr(speech, "toggle"):
        say = speech.toggle
        listen.clicked.connect(lambda _=False: say(said, spoken))
    else:
        listen.setEnabled(False)
    return listen


class ClipBytesFn(Protocol):
    """Export callback returning `(audio_bytes, ext)` for a `PlaybackTarget`."""

    def __call__(
        self,
        target: PlaybackTarget,
        *,
        fmt: str = "wav",
        context_pad_ms: int = 0,
    ) -> tuple[bytes, str] | None: ...


class LineSpeaker(QObject):
    """Immediate line listening through the product's Speaker port."""

    # A new Listen takes over the shared output, even from a word with no
    # registered owner. A late stop or completion can only release its own play.
    _owners: ClassVar[WeakValueDictionary[int, QObject]] = WeakValueDictionary()

    changed = Signal()
    pc_voice_first_used = Signal()
    clip_started = Signal(str, float, int)
    recording_started = Signal(object, float, int, object)

    def __init__(
        self,
        speaker: Speaker,
        voice_for: Callable[[str], Voice | None],
        *,
        pc_voice_noticed: bool = False,
        on_pc_voice_noticed: Callable[[], None] | None = None,
    ) -> None:
        super().__init__()
        self.speaker = speaker
        self.voice_for = voice_for
        self._pc_voice_noticed = pc_voice_noticed
        self._on_pc_voice_noticed = on_pc_voice_noticed
        self.recording_resolver: (
            Callable[[PlaybackTarget], RecordingSlice | None] | None
        ) = None
        """Resolves a line or saved sentence to its kept audio slice (`main`)."""
        self.play_recording: (
            Callable[
                [RecordingSlice, PlaybackTarget, object, Callable[[bool], None]], bool
            ]
            | None
        ) = None
        """Plays a resolved `RecordingSlice` through the clip path (`main`)."""
        self.has_clip: Callable[[str], bool] | None = None
        self.clip_bytes: (
            ClipBytesFn | Callable[[PlaybackTarget], tuple[bytes, str] | None] | None
        ) = None
        self.clip_first: (
            Callable[[str, str, str, Callable[[bool], None]], bool] | None
        ) = None
        """Plays a saved line's own recorded clip (its sentence id, the text,
        the language), True if it has one (`main`)."""

        self._playing: PlayKey | None = None
        self._active_rate = 1.0
        self._view: ref[QWidget] | None = None
        self._generation = 0

    @property
    def active_rate(self) -> float:
        """Playback speed requested for the current or most recent Listen."""
        return self._active_rate

    def _effective_resolver(
        self,
    ) -> Callable[[PlaybackTarget], RecordingSlice | None] | None:
        if self.recording_resolver is not None:
            return self.recording_resolver
        if self.has_clip is not None:
            has_clip = self.has_clip
            return lambda target: (
                RecordingSlice(clip_key=target.sentence_id)
                if target.sentence_id is not None and has_clip(target.sentence_id)
                else None
            )
        return None

    def playback_source(self, target: PlaybackTarget) -> PlaybackSource:
        """Single decision for whether `target` will play its recording or voice."""
        source, _ = decide_line_playback(target, self._effective_resolver())
        return source

    def has_recording(self, target: PlaybackTarget) -> bool:
        return self.playback_source(target) is PlaybackSource.RECORDING

    def has_recording_for_line(
        self,
        line: Line,
        saved: SavedLines,
        line_for: Callable[[CaptionId], LineRef | None] | None = None,
    ) -> bool:
        target = target_for_line(line, saved, line_for)
        return target is not None and self.has_recording(target)

    def playing_target(self, target: PlaybackTarget) -> bool:
        return self._playing == target.play_key

    def playing(
        self,
        text: str,
        language: str,
        sentence_id: str | None = None,
        line_ref: LineRef | None = None,
    ) -> bool:
        if self._playing is None:
            return False
        if line_ref is not None:
            return self._playing == (text, language, sentence_id, line_ref)
        return self._playing[:3] == (text, language, sentence_id)

    def recording_current(self, play: object) -> bool:
        """A queued caption request must still own this speaker when loaded."""
        return isinstance(play, _RecordingPlay) and play.current(self)

    def report_clip_started(
        self, sentence_id: str, started_at: float, duration_ms: int
    ) -> None:
        """Notify listeners when a recorded sentence clip begins sounding."""
        self.clip_started.emit(sentence_id, started_at, duration_ms)

    def report_recording_started(
        self,
        play_key: object,
        started_at: float,
        duration_ms: int,
        slice_info: RecordingSlice,
    ) -> None:
        """Notify surfaces when a recorded line slice begins sounding for karaoke."""
        self.recording_started.emit(play_key, started_at, duration_ms, slice_info)

    @classmethod
    def claim(cls, speaker: object, owner: QObject) -> None:
        cls._owners[id(speaker)] = owner

    @classmethod
    def release_owner(cls, speaker: object, owner: QObject | None = None) -> bool:
        if owner is not None and cls._owners.get(id(speaker)) is not owner:
            return False
        cls._owners.pop(id(speaker), None)
        return True

    def stop_for(self, owner: QWidget) -> None:
        """Cancel a Listen only while this view still owns the request."""
        if self._playing and self._view and self._view() is owner:
            self.stop()

    def stop(self, *, takeover: bool = False) -> None:
        self._generation += 1
        was_playing = self._playing is not None
        self._playing = None
        if self.release_owner(self.speaker, None if takeover else self):
            self.speaker.stop()
        if was_playing:
            self.changed.emit()

    def _ended(self, generation: int, _heard: bool) -> None:
        if generation != self._generation:
            return
        self.release_owner(self.speaker, self)
        self._playing = None
        self.changed.emit()

    def listen_line(
        self,
        line: Line,
        saved: SavedLines,
        *,
        over: QWidget | None = None,
        line_for: Callable[[CaptionId], LineRef | None] | None = None,
        recording_player: Callable[[RecordingSlice], bool] | None = None,
    ) -> bool:
        """Play `line` using its recording when available, else the current voice."""
        target = target_for_line(line, saved, line_for)
        if target is None:
            return False
        return self.listen_target(target, over=over, recording_player=recording_player)

    def listen_target(
        self,
        target: PlaybackTarget,
        *,
        over: QWidget | None = None,
        recording_player: Callable[[RecordingSlice], bool] | None = None,
        voice_player: Callable[[], bool] | None = None,
        rate: float = 1.0,
    ) -> bool:
        """Play `target` via the single recording-else-voice decision."""
        wanted = target.play_key
        if self._playing == wanted:
            self.stop()
            return False
        self.stop(takeover=True)
        speed = max(0.5, min(2.0, float(rate)))
        self._active_rate = speed
        self._view = ref(over) if over is not None else None
        self.claim(self.speaker, self)
        self._generation += 1
        generation = self._generation
        ended = lambda heard: self._ended(generation, heard)
        source, slice_info = decide_line_playback(target, self._effective_resolver())
        if source is PlaybackSource.RECORDING and slice_info is not None:
            if recording_player is not None and recording_player(slice_info):
                return True
            if self.play_recording is not None:
                play = _RecordingPlay(generation, wanted)
                self._playing = wanted
                if self.play_recording(slice_info, target, play, ended):
                    self.changed.emit()
                    return True
                self._playing = None
            if (
                target.sentence_id is not None
                and self.clip_first is not None
                and self.clip_first(
                    target.sentence_id, target.text, target.language, ended
                )
            ):
                self._playing = wanted
                self.changed.emit()
                return True
        elif (
            self.recording_resolver is None
            and not target.live
            and target.sentence_id is not None
            and self.clip_first is not None
            and self.clip_first(target.sentence_id, target.text, target.language, ended)
        ):
            self._playing = wanted
            self.changed.emit()
            return True
        if voice_player is not None:
            return voice_player()
        voice = self.voice_for(target.language)
        if voice is None or not target.text:
            return False
        self._playing = wanted
        self.changed.emit()
        self.speaker.say(target.text, voice, speed, lambda _at, _for: None, ended)
        if not self._pc_voice_noticed:
            self._pc_voice_noticed = True
            if self._on_pc_voice_noticed is not None:
                self._on_pc_voice_noticed()
            anchor = over or QApplication.activeWindow()
            if anchor is not None:
                show_toast(
                    pc_voice_notice(), anchor, duration=PC_VOICE_NOTICE_SEC.value
                )
            self.pc_voice_first_used.emit()
        return True

    def listen(
        self,
        text: str,
        language: str,
        sentence_id: str | None = None,
        *,
        over: QWidget | None = None,
        line_ref: LineRef | None = None,
        source_id: str | None = None,
        live: bool = False,
        rate: float = 1.0,
    ) -> bool:
        """Listen: the line's recording if kept and ready, else the PC's voice."""
        return self.listen_target(
            PlaybackTarget(
                text=text,
                language=language,
                sentence_id=sentence_id,
                line_ref=line_ref,
                source_id=source_id,
                live=live,
            ),
            over=over,
            rate=rate,
        )
