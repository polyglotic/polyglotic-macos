"""Wire saved clips, session recordings and History audio after the first window."""

from __future__ import annotations

import contextlib
import logging
import sqlite3
from collections.abc import Callable
from concurrent.futures import Future
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Protocol

from PySide6.QtCore import Qt, QTimer

from polyglotic_desktop.app.sessions import recover_interrupted_recording
from polyglotic_desktop.core.listening.sources import SAMPLE, SourceId
from polyglotic_desktop.main.panels_and_offers import shortcut_text
from polyglotic_desktop.main.window_wiring import show_history_session_end
from polyglotic_desktop.platform.clip_recorder import ClipRecorder
from polyglotic_desktop.platform.clip_store import ClipStore
from polyglotic_desktop.ui.app import ConnectionState

if TYPE_CHECKING:
    from polyglotic_desktop.adapters.sqlite_history import SqliteHistory
    from polyglotic_desktop.main.panels_and_offers import Interface
    from polyglotic_desktop.main.qt_exchange import QtExchange
    from polyglotic_desktop.main.sentence_audio import OwnedSentenceClips
    from polyglotic_desktop.main.session_recording import SessionRecordingCoordinator
    from polyglotic_desktop.platform.session_audio import SessionAudio
    from polyglotic_desktop.ui.app import DesktopApp
    from polyglotic_desktop.ui.learning import LearningTools

log = logging.getLogger("polyglotic_desktop.main")


class _RecordingEvents(Protocol):
    def clip_failed(self, source: str, *, low_space: bool = False) -> None: ...
    def has_active_listening(self) -> bool: ...


@dataclass
class CaptureBindings:
    """The recorder starts before its coordinator, connection and sources exist."""

    is_listening: Callable[[], bool]
    coordinator: _RecordingEvents | None = None
    is_running: Callable[[SourceId], bool] | None = None

    def clip_failed(self, source: str, *, low_space: bool = False) -> None:
        if self.coordinator is not None:
            self.coordinator.clip_failed(source, low_space=low_space)

    def is_capturing(self, source_id: str) -> bool:
        return (
            self.is_running is not None
            and source_id != SAMPLE
            and self.is_listening()
            and self.coordinator is not None
            and self.coordinator.has_active_listening()
            and self.is_running(SourceId(source_id))
        )


@dataclass(frozen=True)
class RecordingSetup:
    coordinator: SessionRecordingCoordinator
    bindings: CaptureBindings
    sentence_clips: OwnedSentenceClips


def _open_session_audio(
    data: Path, interface: Interface, archive: SqliteHistory, clip_store: ClipStore
) -> SessionAudio:
    from polyglotic_desktop.platform.session_audio import SessionAudio
    from polyglotic_desktop.ports.clips import InterruptedRecording, RecoveryChoice

    def choose_recovery(recording: InterruptedRecording) -> RecoveryChoice:
        if interface.history_recovery_failed:
            return RecoveryChoice.RETRY
        try:
            return recover_interrupted_recording(
                archive,
                recording,
                recovered_sessions=interface.recovered_orphans,
            )
        except (OSError, sqlite3.Error, ValueError):
            log.warning("History recording recovery will retry at the next launch")
            return RecoveryChoice.RETRY

    pending_deletions = archive.pending_audio_deletions()
    session_audio = SessionAudio(
        data / "session-recordings",
        choose_recovery=choose_recovery,
        pending_deletions=pending_deletions,
        recover_on_open=(
            archive.opened_existing and not interface.history_recovery_failed
        ),
    )
    for session_id in archive.pending_audio_deletions():
        session_audio.prevent_playback(session_id)
        try:
            clip_store.discard_session(session_id)
            session_audio.delete(session_id)
            archive.complete_audio_deletion(session_id)
        except (OSError, sqlite3.Error):
            log.warning("History recording deletion will retry at the next launch")
    if interface.history_page is not None:
        with contextlib.suppress(OSError):
            if session_audio.root.is_dir():
                interface.history_page.refresh()
    return session_audio


def _wire_history_deletion(
    interface: Interface, recording: SessionRecordingCoordinator
) -> None:
    history = recording.history
    session_audio = recording.session_audio
    if history is None or session_audio is None:
        return
    clips = recording.clips
    windows = interface.windows
    archive = interface.history_archive

    def discard_recording(session_id: str, only_unkept: bool) -> None:
        recording.stop_recording_controls((session_id,))

        def remove_audio() -> None:
            session_audio.prevent_playback(session_id)
            clips.discard_session(session_id)

        history.recorder.delete(
            session_id, discard_audio=remove_audio, only_unkept=only_unkept
        )

    def discard_excluded_recording(session_id: str) -> None:
        clips.cancel_pending_spans(session_id)
        recording.stop_recording_controls((session_id,))
        session_audio.prevent_playback(session_id)
        clips.discard_session(session_id, keep_pending_spans=False)

    history.discard_recording = discard_recording
    history.discard_excluded_recording = discard_excluded_recording
    if archive is not None and (page := interface.history_page) is not None:
        # Check pending deletions on the archive's thread before either store.
        page.read_audio = lambda ids: clips.history_audio(
            tuple(sid for sid in ids if not archive.audio_deletion_pending(sid))
        )

        def detach_deleted_session(session_id: str) -> None:
            history.detach_session(session_id)
            recording.stop_recording_controls((session_id,))

        def finish_deleted_recording(session_id: str) -> None:
            session_audio.prevent_playback(session_id)
            clips.discard_session(session_id)

        def finish_deleted_recording_on_close(session_id: str) -> None:
            session_audio.prevent_playback(session_id)
            clips.stop_history_session(session_id)
            try:
                clips.discard_history_recordings((session_id,)).result()
                archive.complete_audio_deletion(session_id)
            except (OSError, sqlite3.Error):
                log.warning("History recording deletion will retry at the next launch")

        def discard_unkept_recordings(session_ids: tuple[str, ...]) -> None:
            stopped = {
                source
                for session_id in session_ids
                for source in clips.stop_history_session(session_id)
            }

            def detach_deleted() -> None:
                for session_id in session_ids:
                    history.detach_session(session_id)
                for window in windows.windows.values():
                    if window.source in stopped:
                        window.record_button.show_mode(None)
                        window.update()

            QTimer.singleShot(0, windows, detach_deleted)
            for session_id in session_ids:
                session_audio.prevent_playback(session_id)
            clips.discard_history_recordings(session_ids).result()

        page.detach_deleted_session = detach_deleted_session
        page.finish_deleted_recording = finish_deleted_recording
        page.finish_deleted_recording_on_close = finish_deleted_recording_on_close
        page.prepare_delete_existing = lambda: history.delete_for_never(
            discard_unkept_recordings
        )
        settings = interface.hub.settings

        def history_usage() -> tuple[int, int, bool]:
            return (
                archive.session_count(),
                archive.space_used(),
                bool(archive.pending_audio_deletions()),
            )

        def discard_all_recordings(session_ids: tuple[str, ...]) -> None:
            for session_id in session_ids:
                session_audio.prevent_playback(session_id)
            clips.discard_history_recordings(session_ids).result()

        def delete_all_finished(result: Future[bool]) -> None:
            try:
                succeeded = result.result()
            except Exception:  # noqa: BLE001 - worker reports storage failure
                log.warning("History could not finish delete all")
                succeeded = False
            settings.history_delete_finished.emit(succeeded)

        def delete_all_history() -> None:
            ids = tuple(
                set(page.prepare_delete_all())
                | set(history.detach_recordings_for_delete_all())
            )
            for window in windows.windows.values():
                window.dismiss_kept_notice()
            recording.stop_recording_controls(ids)
            history.recorder.delete_all(ids, discard_all_recordings).add_done_callback(
                delete_all_finished
            )

        settings.use_history_storage(history_usage)
        settings.delete_history_confirmed.connect(delete_all_history)
        settings.history_delete_finished.connect(
            page.refresh, Qt.ConnectionType.QueuedConnection
        )


def setup_recording(
    data: Path,
    interface: Interface,
    desktop: DesktopApp,
    tools: LearningTools,
    exchanged: QtExchange,
    *,
    audio_clipping: bool,
    you_label: str,
) -> RecordingSetup:
    windows, hub = interface.windows, interface.hub
    history = interface.history
    clip_store = ClipStore(data / "audio-clips.sqlite")
    archive = interface.history_archive
    session_audio = (
        _open_session_audio(data, interface, archive, clip_store)
        if history is not None and archive is not None
        else None
    )
    from polyglotic_desktop.main.sentence_audio import (
        OwnedSentenceClips,
        attach_owned_clips,
        mic_recording_sync,
    )
    from polyglotic_desktop.main.session_recording import SessionRecordingCoordinator

    bindings = CaptureBindings(lambda: desktop.connection is ConnectionState.LISTENING)
    clips = ClipRecorder(
        clip_store,
        bindings.clip_failed,
        session_audio=session_audio,
        space_failed=partial(bindings.clip_failed, low_space=True),
        # Clip label reads the window name on the capture thread under the GIL.
        label_of=lambda source: (
            window.label.name
            if (window := windows.windows.get(source)) is not None
            else source
        ),
    )
    if history is not None:
        history.recording = clips
        history.hold_recording = clips.hold_session
        history.resume_recording = clips.resume_session
        history.release_recording = clips.release_session
    sync_mic = mic_recording_sync(interface, desktop, clips, session_audio, you_label)
    recording = SessionRecordingCoordinator(
        windows=windows,
        transcripts=interface.transcripts,
        clips=clips,
        history=history,
        session_audio=session_audio,
        sync_mic=sync_mic,
        is_capturing=bindings.is_capturing,
        history_page=interface.history_page,
        refresh_recent_sessions=interface.refresh_recent_sessions,
        on_show_history_session_end=lambda: show_history_session_end(
            history=interface.history,
            windows=windows,
        ),
        on_reset_live_context=hub.reset_live_context,
        first_notice_seen=lambda: desktop.settings.value.audio_clip_notice_seen,
        mark_first_notice_seen=lambda: desktop.settings.update(
            audio_clip_notice_seen=True
        ),
    )
    bindings.coordinator = recording
    _wire_history_deletion(interface, recording)
    exchanged.delete_local_clips = clips.delete
    clip_settings = hub.settings.audio_clips
    clip_settings.install_recordings(clips.store.recordings, clips.delete)
    clip_settings.clipping.switch.set_quietly(audio_clipping)
    # Only buffer speech when History offers recording.
    clips.set_clipping(audio_clipping and windows.recording_available)

    def choose_clipping(on: bool) -> None:
        desktop.settings.update(audio_clipping=on)
        clips.set_clipping(on and windows.recording_available)

    clip_settings.clipping_chosen.connect(choose_clipping)
    desktop.settings.changed.connect(recording.follow_record_exclusions)
    desktop.connection_changed.connect(lambda *_: recording.follow_record_exclusions())
    record_action = desktop.toggle_record
    record_action.triggered.connect(recording.toggle_record_hotkey)
    windows.set_record_keys(shortcut_text(record_action))
    record_action.changed.connect(
        lambda: windows.set_record_keys(shortcut_text(record_action))
    )
    recording.wire_windows()
    sentence_clips = OwnedSentenceClips(
        clips,
        lambda: archive,
        lambda: tuple(tools.every),
        live_span=history.live_line_span if history is not None else None,
    )
    for each in tools.every:
        each.vocabulary.sentence_clips = sentence_clips
    if hub.words is not None:
        hub.words.use_sentence_clips(partial(attach_owned_clips, clips))
    return RecordingSetup(recording, bindings, sentence_clips)
