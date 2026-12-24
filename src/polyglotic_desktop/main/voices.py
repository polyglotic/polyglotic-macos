"""Bind local speech and recorded playback to the surfaces that use them."""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from functools import partial
from typing import TYPE_CHECKING, Any, Protocol, cast

from PySide6.QtCore import Qt, QTimer

from polyglotic_desktop.core.listening.display import RowKind
from polyglotic_desktop.ports.history import SessionIndex
from polyglotic_desktop.ui_next.selection_reading import SelectionReading
from polyglotic_desktop.ui_next.views.speech import BetterVoice
from polyglotic_desktop.ui_next.word_speech import WordSpeech

if TYPE_CHECKING:
    from polyglotic_desktop.adapters.sqlite_history import SqliteHistory
    from polyglotic_desktop.app.sessions import CaptionArchiveSubscription
    from polyglotic_desktop.main.host import OsAdapters
    from polyglotic_desktop.main.hub import Hub
    from polyglotic_desktop.main.session_recording import SessionRecordingCoordinator
    from polyglotic_desktop.platform.clip_recorder import ClipRecorder
    from polyglotic_desktop.platform.recorded_voices import Recordings
    from polyglotic_desktop.platform.session_audio import SessionAudio
    from polyglotic_desktop.platform.speaking import SpeakerThread
    from polyglotic_desktop.platform.speech_pipeline import SpeechPipeline
    from polyglotic_desktop.ports.history import SessionLine
    from polyglotic_desktop.ports.speaker import ClipSpeaker
    from polyglotic_desktop.ui.app import DesktopApp
    from polyglotic_desktop.ui.learning import LearningTools
    from polyglotic_desktop.ui_next.audio_clips import ClipSettings
    from polyglotic_desktop.ui_next.caption_windows import CaptionWindows
    from polyglotic_desktop.ui_next.history_page import HistoryPage
    from polyglotic_desktop.ui_next.transcripts import Transcripts

VOICES_AFTER_START_MS = 2000  # Let the window open before listing voices.


class _Interface(Protocol):
    windows: CaptionWindows
    transcripts: Transcripts
    hub: Hub
    history: CaptionArchiveSubscription | None
    history_archive: SqliteHistory | None
    history_page: HistoryPage | None


@dataclass(frozen=True)
class Voices:
    recordings: Recordings
    speaker: SpeakerThread | None
    dictation_has_mic: Callable[[bool, float], None]


class _PlaybackArchive:
    """Defer live playback reads only while a session's first commit is pending."""

    def __init__(
        self,
        archive: SqliteHistory,
        first_commit_pending: Callable[[str], bool],
    ) -> None:
        self._archive = archive
        self._first_commit_pending = first_commit_pending
        self._deferred: set[str] = set()

    def open_at(
        self, session_id: str, line: int, *, limit: int = 100
    ) -> list[SessionLine]:
        if self._first_commit_pending(session_id):
            self._deferred.add(session_id)
            return []
        return self._archive.open_at(session_id, line, limit=limit)

    def take_deferred(self, session_id: str) -> bool:
        if session_id in self._deferred:
            self._deferred.discard(session_id)
            return True
        return False

    def __getattr__(self, name: str) -> Any:
        return getattr(self._archive, name)


def _wire_sentence_playback_archive(
    archive: SqliteHistory | None,
    history: CaptionArchiveSubscription | None,
    windows: CaptionWindows,
) -> SessionIndex | None:
    if archive is None or history is None:
        return archive
    guarded = _PlaybackArchive(archive, history.recorder.first_commit_pending)

    def refresh_deferred_listen(session_id: str) -> None:
        if guarded.take_deferred(session_id):
            for window in windows.windows.values():
                window.sync_line_listen()

    windows.history_saved.connect(
        refresh_deferred_listen, Qt.ConnectionType.QueuedConnection
    )
    return cast(SessionIndex, guarded)


def start_voices(
    system: OsAdapters,
    desktop: DesktopApp,
    interface: _Interface,
    tools: LearningTools,
    pipeline: SpeechPipeline,
    clips: ClipRecorder,
    clip_settings: ClipSettings,
    recording: SessionRecordingCoordinator,
    session_audio: SessionAudio | None,
) -> Voices:
    windows, transcripts, hub = interface.windows, interface.transcripts, interface.hub
    archive, history = interface.history_archive, interface.history
    from polyglotic_desktop.platform.recorded_voices import Recordings

    recordings = Recordings()
    speaker = system.speaker(recordings) if system.speaker is not None else None
    if speaker is not None:
        from polyglotic_desktop.ui_next.line_karaoke import LineSpeaker
        from polyglotic_desktop.ui_next.views.speech import voice_for

        line_speaker = LineSpeaker(
            speaker,
            lambda language: voice_for(speaker.voices(), language),
            pc_voice_noticed=windows.stored.pc_voice_noticed,
            on_pc_voice_noticed=windows.mark_pc_voice_noticed,
        )
        windows.line_speaker = line_speaker
        transcripts.line_speaker = line_speaker
    better = BetterVoice(
        lambda: desktop.settings.value.better_voice_quiet,
        lambda language: desktop.settings.update(
            better_voice_quiet=(*desktop.settings.value.better_voice_quiet, language)
        ),
    )
    if speaker is not None:
        local_speaker: ClipSpeaker = speaker
        playback_archive = _wire_sentence_playback_archive(archive, history, windows)
        if (history_page := interface.history_page) is not None:
            from polyglotic_desktop.ui_next.session_playback import SessionPlayback

            def bind_volume(player: SessionPlayback) -> None:
                settings, slider = desktop.settings, player.volume
                slider.set_level(settings.recording_volume)
                settings.recording_volume_changed.connect(slider.set_level)

                def remember(percent: int) -> None:
                    # A profile update can be more precise than the slider.
                    if round(settings.recording_volume * 100) != percent:
                        settings.set_recording_volume(percent / 100)

                slider.valueChanged.connect(remember)

            def delete_session_audio(
                session_id: str, finished: Callable[[bool], None]
            ) -> bool | None:
                accepted = None
                if archive is not None and session_audio is not None:
                    try:
                        accepted = archive.request_audio_deletion(session_id)
                    except (OSError, sqlite3.Error):
                        return False
                    if not accepted:
                        return False
                    session_audio.prevent_playback(session_id)
                    history_page.forget_audio(session_id)
                clips.discard_session(session_id, finished=finished)
                return accepted

            history_page.playback_for = lambda sid: recording.session_playback_for(
                sid,
                archive=archive,
                local_speaker=local_speaker,
                hush=pipeline.hush,
                delete_audio=partial(delete_session_audio, sid),
                bind_volume=bind_volume,
            )
            history_page.line_speaker = line_speaker
            if (
                playback_archive is not None
                and (live_audio := session_audio) is not None
            ):
                interface.transcripts.use_live_recordings(
                    playback_archive,
                    lambda session, source: live_audio.recorded_session(
                        session, live_source=source
                    ),
                    local_speaker,
                    pipeline.hush,
                    bind_volume=bind_volume,
                )
        word_speech = WordSpeech(
            speaker,
            hush=pipeline.hush,
            parent=desktop,
            recorded=recordings.has,
            generated=recordings.generated,
            recorded_voices=recordings.voices,
            better=better,
        )
        if windows.card is not None:
            windows.card.use_speech(word_speech)

        from polyglotic_desktop.main.sentence_playback import wire_sentence_playback

        has_sentence_clip = wire_sentence_playback(
            line_speaker=line_speaker,
            local_speaker=local_speaker,
            word_speech=word_speech,
            hush=pipeline.hush,
            clips=clips,
            session_audio=session_audio,
            archive=playback_archive,
            every_learner=lambda: tuple(tools.every),
        )
        if hub.words is not None:
            hub.words.use_clips(has_sentence_clip, line_speaker)
        clip_settings.play_wanted.connect(
            lambda key: local_speaker.play_clip(
                lambda: clips.playback(key), pipeline.hush, lambda _: None
            )
        )
    dictation_held = [False]
    say_it: SelectionReading | None = None
    if speaker is not None:
        say_it = SelectionReading(
            speaker,
            hush=pipeline.hush,
            blocked=lambda: dictation_held[0],
            remember=lambda kind: desktop.settings.update(
                say_it_translation_first=kind is RowKind.TRANSLATION
            ),
            parent=desktop,
        )
        windows.use_say_it(say_it)
        transcripts.use_say_it(say_it)
        if interface.history_page is not None:
            interface.history_page.use_say_it(say_it)
        if hub.words is not None:
            hub.words.use_say_it(say_it)
        if hub.words is not None and windows.card is not None:
            speech = windows.card.speech
            if speech is not None:
                hub.words.use_speech(speech)
    if speaker is not None and system.list_voices_at_start:
        # On Linux, listing starts speech-dispatcher. Wait for the first request.
        QTimer.singleShot(VOICES_AFTER_START_MS, speaker.look_for_voices)

    def dictation_has_mic(held: bool, _tail: float) -> None:
        """Keep app-generated reading out of a learner's mic hold."""
        dictation_held[0] = held
        if held and say_it is not None:
            say_it.stop()

    return Voices(recordings, speaker, dictation_has_mic)
