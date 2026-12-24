"""Coordinate session recording with the lifetime of its sources."""

from __future__ import annotations

import time
from collections.abc import Callable
from functools import partial
from typing import TYPE_CHECKING, Protocol

from PySide6.QtCore import Qt, QTimer, SignalInstance

from polyglotic_desktop.app.sessions import begin_history_listening
from polyglotic_desktop.core.history import KeepFor
from polyglotic_desktop.ports.clips import ClipMode
from polyglotic_desktop.ui_next.audio_clips import (
    first_notice,
    recording_stopped_notice,
)

if TYPE_CHECKING:
    from polyglotic_desktop.app.sessions import CaptionArchiveSubscription
    from polyglotic_desktop.platform.clip_recorder import ClipRecorder
    from polyglotic_desktop.platform.session_audio import SessionAudio
    from polyglotic_desktop.ports.speaker import ClipSpeaker, Sounding
    from polyglotic_desktop.ui_next.caption_window import CaptionWindow
    from polyglotic_desktop.ui_next.caption_windows import CaptionWindows
    from polyglotic_desktop.ui_next.history_page import HistoryPage
    from polyglotic_desktop.ui_next.session_playback import SessionPlayback
    from polyglotic_desktop.ui_next.transcripts import Transcripts


class _AudioDeletionCheck(Protocol):
    def audio_deletion_pending(self, session_id: str) -> bool: ...


class _ListeningSignals(Protocol):
    @property
    def listening_ended(self) -> SignalInstance: ...


def _noop() -> None:
    pass


def _always_false() -> bool:
    return False


def _always_true() -> bool:
    return True


def listening_continues_on_close(
    *,
    source_chosen: bool,
    show_mic_anywhere: bool,
    sample_on: bool = False,
    dictating: bool = False,
) -> bool:
    """Whether listening stays open after a caption window closes.

    Use live mic visibility because ``CaptionWindows.set_captioned`` emits
    ``window_closed`` before ``mic_wanted`` clears ``settings.caption_mic``.
    """
    return source_chosen or show_mic_anywhere or sample_on or dictating


class SessionRecordingCoordinator:
    """Own session-recording state, window-close detachment, and listening handoff."""

    def __init__(
        self,
        *,
        windows: CaptionWindows,
        transcripts: Transcripts,
        clips: ClipRecorder,
        history: CaptionArchiveSubscription | None,
        session_audio: SessionAudio | None,
        sync_mic: Callable[[], None],
        is_capturing: Callable[[str], bool],
        history_page: HistoryPage | None = None,
        refresh_recent_sessions: Callable[[], None] = _noop,
        on_show_history_session_end: Callable[[], None] = _noop,
        on_reset_live_context: Callable[[], None] = _noop,
        first_notice_seen: Callable[[], bool] = _always_true,
        mark_first_notice_seen: Callable[[], None] = _noop,
        listening_continues: Callable[[], bool] = _always_false,
        has_active_listening: Callable[[], bool] = _always_false,
        clock: Callable[[], float] = time.perf_counter,
    ) -> None:
        self.windows = windows
        self.transcripts = transcripts
        self.clips = clips
        self.history = history
        self.session_audio = session_audio
        self.sync_mic = sync_mic
        self.is_capturing = is_capturing
        self.history_page = history_page
        self.refresh_recent_sessions = refresh_recent_sessions
        self.on_show_history_session_end = on_show_history_session_end
        self.on_reset_live_context = on_reset_live_context
        self.first_notice_seen = first_notice_seen
        self.mark_first_notice_seen = mark_first_notice_seen
        self.listening_continues = listening_continues
        self.has_active_listening = has_active_listening
        self.clock = clock
        self.auto_record_paused: set[str] = set()
        self.auto_recorded: set[str] = set()
        self.closing_sources: set[str] = set()

    def wire_windows(self) -> None:
        """Connect caption-window recording and close signals to this coordinator."""
        self.windows.languages_changed.connect(self.follow_record_exclusions)
        self.windows.record_wanted.connect(self.toggle_record)
        self.windows.window_closed.connect(self.on_window_closed)
        self.windows.clip_failed.connect(
            self.recording_failed, Qt.ConnectionType.QueuedConnection
        )

    def wire_listener(self, listener: _ListeningSignals) -> None:
        """Connect listening-session end signals (direct clip cleanup + queued History)."""
        listener.listening_ended.connect(self.on_listening_ended)
        listener.listening_ended.connect(
            self.on_finish_history_session,
            Qt.ConnectionType.QueuedConnection,
        )

    def clip_failed(self, source: str, *, low_space: bool = False) -> None:
        """Marshal clip-writer failures onto the UI thread."""
        self.auto_record_paused.add(source)
        if low_space:
            QTimer.singleShot(
                0,
                self.windows,
                partial(self.recording_failed, source, low_space=True),
            )
        else:
            self.windows.clip_failed.emit(source)

    def stop_recording_controls(self, session_ids: tuple[str, ...]) -> None:
        """Stop writers and clear transcript recordings (including paused sources)."""
        stopped = {
            source
            for session_id in session_ids
            for source in self.clips.stop_history_session(session_id)
        }
        self.auto_recorded.difference_update(stopped)
        for source, sid in tuple(self.transcripts._recording_sessions.items()):
            if sid in session_ids:
                self.transcripts.recording_started(source, None)
        for window in self.windows.windows.values():
            if window.source in stopped:
                window.record_button.show_mode(None)
                window.update()

    def _dispatch_ui(self, callback: Callable[[], None]) -> None:
        QTimer.singleShot(0, self.windows, callback)

    def _finish_source(self, source: str) -> None:
        if self.history is None:
            return
        finished = self.history.finish_source(source, self._dispatch_ui)
        if finished is None or not finished.session_ids:
            return
        if self.history_page is not None:
            for sid in finished.session_ids:
                self.history_page.mark_session_ended(sid)
        self.refresh_recent_sessions()

    def _flush_closing_sources(self) -> None:
        for src in tuple(self.closing_sources):
            self.closing_sources.discard(src)
            self._finish_source(src)

    def _clear_recording_state(self) -> None:
        self.clips.end_session()
        self.transcripts.clear_recordings()
        self.auto_record_paused.clear()
        self.auto_recorded.clear()
        for window in self.windows.windows.values():
            window.record_button.show_mode(self.clips.mode(window.source))
            window.update()

    def _finish_open_history_sessions(self) -> None:
        ended_ids = (
            self.history.active_session_ids() if self.history is not None else ()
        )
        self.on_show_history_session_end()
        if self.history_page is not None:
            for sid in ended_ids:
                self.history_page.mark_session_ended(sid)
        self.on_reset_live_context()

    def start_session_recording(
        self, window: CaptionWindow, *, automatic: bool
    ) -> None:
        if (
            self.history is None
            or self.session_audio is None
            or not self.history.can_record_live(window.source)
        ):
            return
        self._flush_closing_sources()
        begin_history_listening(self.history, clock=self.clock)
        session_id = self.history.session_id_for(window.source)
        self.clips.start(
            window.source,
            window.label.name,
            session_id=session_id,
            session_origin=self.history.clock_origin.monotonic_s,
        )
        if self.clips.mode(window.source) == ClipMode.SESSION:
            if automatic:
                self.auto_recorded.add(window.source)
            else:
                self.auto_recorded.discard(window.source)
            self.transcripts.recording_started(window.source, session_id)
        self.sync_mic()

    def on_window_closed(self, window: CaptionWindow) -> None:
        source = window.source
        self.auto_record_paused.discard(source)
        self.auto_recorded.discard(source)
        self.clips.stop(source)
        self.transcripts.recording_started(source, None)
        self.sync_mic()
        if self.history is not None:
            if (
                self.windows.windows
                or self.windows._layout.order
                or self.listening_continues()
            ):
                self.closing_sources.discard(source)
                self._finish_source(source)
            else:
                self.closing_sources.add(source)
        if self.history_page is not None:
            self.history_page.refresh_audio()

    def toggle_record(self, window: CaptionWindow, checked: bool) -> None:
        """Keep the recorded source's audio with its History session."""
        if checked:
            self.auto_record_paused.discard(window.source)
            self.start_session_recording(window, automatic=False)
            if (
                self.clips.mode(window.source) is ClipMode.SESSION
                and not self.first_notice_seen()
                and window.show_notice_in_window(first_notice(), 4.0)
            ):
                self.mark_first_notice_seen()
        else:
            self.auto_record_paused.add(window.source)
            self.auto_recorded.discard(window.source)
            self.clips.stop(window.source)
            self.sync_mic()
        window.record_button.show_mode(self.clips.mode(window.source))
        window.update()
        if self.history_page is not None:
            self.history_page.refresh_audio()

    def toggle_record_hotkey(self) -> None:
        """Toggle recording from the global/local Record hotkey.

        Stops every active recording on visible caption windows; otherwise
        starts recording on the hovered/active visible window, or on every
        visible window when none is hovered or active.
        """
        if not self.windows.recording_available:
            return
        visible = [w for w in self.windows.windows.values() if w.isVisible()]
        if not visible:
            return
        recording = [
            w for w in visible if self.clips.mode(w.source) is ClipMode.SESSION
        ]
        if recording:
            for window in recording:
                self.toggle_record(window, False)
            return
        hovered = [w for w in visible if w.hovered]
        active = hovered or [w for w in visible if w.isActiveWindow()]
        targets = active or visible
        for window in targets:
            self.toggle_record(window, True)

    def recording_failed(self, source: str, *, low_space: bool = False) -> None:
        if self.history_page is not None:
            self.history_page.refresh_audio()
        if self.clips.mode(source) is not None and source not in self.auto_recorded:
            return
        if self.clips.mode(source) is not None:
            self.clips.stop(source)
        self.auto_record_paused.add(source)
        self.auto_recorded.discard(source)
        for window in self.windows.windows.values():
            if window.source == source:
                window.record_button.show_mode(None)
                window.show_notice_in_window(
                    recording_stopped_notice(low_space=low_space),
                    6.0 if low_space else 4.0,
                )

    def follow_record_exclusions(self, *, allow_auto_start: bool = True) -> None:
        if self.history is None:
            return
        if not self.windows.windows:
            self.sync_mic()
            return
        from polyglotic_desktop.ui_next.end_session import EndSessionCard

        self._flush_closing_sources()
        for window in self.windows.windows.values():
            excluded = self.history.live_is_excluded(window.source)
            if excluded and self.clips.mode(window.source) == ClipMode.SESSION:
                active_session = self.clips.session_of(window.source)
                if active_session is not None:
                    self.clips.cancel_pending_spans(active_session)
                self.history.discard_live(window.source, app_excluded=True)
                if (
                    active_session is not None
                    and self.clips.mode(window.source) == ClipMode.SESSION
                ):
                    if self.session_audio is not None:
                        self.session_audio.prevent_playback(active_session)
                    self.clips.discard_session(active_session, keep_pending_spans=False)
                self.auto_recorded.discard(window.source)
                window.record_button.show_mode(self.clips.mode(window.source))
                window.update()
            elif (
                not excluded
                and self.history.live_keep_choice(window.source) is KeepFor.NEVER
                and window.source in self.auto_recorded
                and self.clips.mode(window.source) == ClipMode.SESSION
            ):
                self.clips.stop(window.source)
                self.auto_recorded.discard(window.source)
                window.record_button.show_mode(self.clips.mode(window.source))
                window.update()
            elif (
                allow_auto_start
                and not excluded
                and self.has_active_listening()
                and self.is_capturing(window.source)
                and self.clips.mode(window.source) is None
                and window.source not in self.auto_record_paused
                and self.history.live_keep_choice(window.source)
                in (KeepFor.FOREVER, KeepFor.ASK)
                and self.history.can_record_live(window.source)
            ):
                self.start_session_recording(window, automatic=True)
            window.record_button.show_mode(self.clips.mode(window.source))
            window.record_button.explain_unavailable(
                EndSessionCard.never_keep_reason()
                if excluded
                else ""
                if self.history.can_record_live(window.source)
                else EndSessionCard.not_kept_reason()
            )
        self.sync_mic()
        if self.history_page is not None:
            self.history_page.refresh_audio()

    def on_listening_ended(self, _summary: object = None) -> None:
        if self.has_active_listening():
            return
        self._clear_recording_state()

    def on_finish_history_session(self, _summary: object = None) -> None:
        if self.has_active_listening():
            return
        self.closing_sources.clear()
        self._finish_open_history_sessions()
        self.follow_record_exclusions(allow_auto_start=False)
        self.refresh_recent_sessions()

    def begin_listening_session(self) -> None:
        self.transcripts.reset_session()
        if self.history is None:
            return
        self._flush_closing_sources()
        if self.history.has_active_sessions():
            self._clear_recording_state()
            self._finish_open_history_sessions()
            if self.history.has_active_sessions():
                self.history.finish_session(self._dispatch_ui)
            self.refresh_recent_sessions()
        begin_history_listening(self.history, clock=self.clock)

    def session_playback_for(
        self,
        session_id: str,
        *,
        archive: _AudioDeletionCheck | None,
        local_speaker: ClipSpeaker,
        hush: Sounding,
        bind_volume: Callable[[SessionPlayback], None] | None = None,
        delete_audio: Callable[[Callable[[bool], None]], bool | None] | None = None,
    ) -> SessionPlayback | None:
        if archive is not None and archive.audio_deletion_pending(session_id):
            return None
        self.clips.wait_closed(session_id)
        audio = self.session_audio and self.session_audio.recorded_session(
            session_id,
            include_open=self.clips.has_active_session(session_id),
        )
        audio = audio or self.clips.store.session_audio(session_id)
        if audio is None:
            return None
        from polyglotic_desktop.ui_next.session_playback import SessionPlayback

        player = SessionPlayback(audio, local_speaker, hush, delete_audio=delete_audio)
        if bind_volume is not None:
            bind_volume(player)
        return player
