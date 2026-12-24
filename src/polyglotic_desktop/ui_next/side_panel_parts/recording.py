"""Recording polling, playback, seeking, and saved-marker owner for SidePanel."""

from __future__ import annotations

from typing import TYPE_CHECKING

from PySide6.QtCore import QSignalBlocker, QTimer

from polyglotic_desktop.ui_next.line_karaoke import karaoke_words_for_line
from polyglotic_desktop.ui_next.panel_glass import merge_stream_coverage
from polyglotic_desktop.ui_next.session_playback import (
    LIVE_RECORDING_POLL_MS,
    SessionPlayback,
    _RecordingRead,
)
from polyglotic_desktop.ui_next.views.sentence_links import word_links_active
from polyglotic_desktop.ui_next.views.side_panel import (
    Coverage,
    RecordingCaptions,
    recording_snapshot,
)
from polyglotic_desktop.ui_next.views.transcript import SAVED_LINE_ANCHOR

if TYPE_CHECKING:
    from polyglotic_desktop.app.transcript_player import RecordedSession
    from polyglotic_desktop.core.listening.sources import SourceId
    from polyglotic_desktop.ports.history import SessionLine
    from polyglotic_desktop.ui_next.side_panel import SidePanel
    from polyglotic_desktop.ui_next.views.captions import Line

    type _Tracks = dict[SourceId, RecordedSession]
    type _Snapshot = tuple[tuple[RecordedSession, Coverage] | None, _Tracks]


class SidePanelRecording:
    """Owns live recording polling, playback widget, coverage, and audio tracking."""

    def __init__(self, panel: SidePanel) -> None:
        self._panel = panel
        self.sources: tuple[tuple[SourceId, str], ...] = ()
        self.reader: _RecordingRead | None = None
        self.poll_timer = QTimer(panel, interval=LIVE_RECORDING_POLL_MS)
        self.poll_timer.timeout.connect(self.poll)
        self.player: SessionPlayback | None = None
        self.captions = RecordingCaptions()
        self.coverage: Coverage = {}
        self.stream_coverage: Coverage | None = None
        self.stream_captions: RecordingCaptions | None = None
        self.audio_line: int | None = None
        self.follow_audio = True

    def key(self) -> tuple[tuple[SourceId, str], ...]:
        p = self._panel
        if p.controls.tab != "transcript" or not p.isVisible():
            return ()
        return tuple(
            (source, p.recording_sessions[source])
            for source in p.model.sources
            if source in p.recording_sessions
            and (p.model.source is None or p.model.source == source)
        )

    def poll(self) -> None:
        p = self._panel
        key = self.key()
        if key != self.sources:
            self.clear()
            self.sources = key
        read = p.read_recording
        if read is None or not p.isVisible() or p.controls.tab != "transcript":
            self.poll_timer.stop()
            return
        # The user can switch recording on after opening the panel.
        self.poll_timer.start()
        if not key or p.window().isMinimized():
            return
        if self.reader is None:
            self.reader = _RecordingRead()
            self.reader.ready.connect(self.show)

        def snapshot() -> _Snapshot:
            parts = {src: part for src, sid in key if (part := read(sid, src))}
            return recording_snapshot(key, lambda _, src: parts.get(src)), parts

        self.reader.start(key, snapshot)

    def pair_stream(self) -> None:
        self.stream_coverage = self.coverage
        self.stream_captions = None
        self.follow_audio = True

    def show(self, key: object, result: _Snapshot | None) -> None:
        p = self._panel
        if self.reader is not None:
            self.reader.busy = False
        if key != self.key() or key != self.sources:
            if self.key():
                self.poll()
            return
        if result is None or result[0] is None:
            self.clear()
            return
        if p.make_playback is None or p.recordings is None:
            return
        audio, coverage = result[0]
        self.coverage = coverage
        if self.player is not None:
            continuation: RecordedSession | None = audio
            if self.stream_coverage and self.stream_coverage != coverage:
                continuation, self.stream_coverage = merge_stream_coverage(
                    self.stream_coverage, coverage, audio, result[1]
                )
            self.player.update_audio(audio, continuation)
        else:
            self.player = player = p.make_playback(audio)[0]
            player.use_panel_transport()
            p.lifecycle.apply_surface()
            player.stream_started.connect(self.pair_stream)
            player.seeking.connect(self.seek)
            player.playing_position.connect(self.playing)
            player.caption_steps_changed.connect(p.controls.sync_controls)
            p.player_slot.addWidget(player)
            assert player._panel_mode
            p.footer.removeWidget(p.live)
            player.attach_live_pill(p.live, on_resize=p.controls.fit_live_pill)
            p.player_box.show()
            player.show()
            p.controls.sync_controls()
        if self.player is not None:
            inputs = (
                p.model.lines,
                p.canvas.line_for,
                p.recordings,
                dict(self.sources),
            )
            # Jumps seek into the newest recording. Only split the index when
            # it contains audio the current stream didn't capture.
            if self.stream_coverage is not None and self.stream_coverage != coverage:
                if self.stream_captions is None:
                    self.stream_captions = self.captions
                    self.captions = RecordingCaptions()
                self.stream_captions.refresh(*inputs, self.stream_coverage)
            else:
                self.stream_captions = None
            ranges = self.captions.refresh(*inputs, coverage)
            if ranges is not None:
                self.player.set_caption_ranges(ranges)
            self.sync_saved_markers()

    def sync_saved_markers(self) -> None:
        if self.player is not None:
            self.player.set_saved_positions(
                self.captions.saved_positions(self._panel.canvas.is_bookmarked)
            )

    def recorded_row(self, line: Line) -> SessionLine | None:
        p = self._panel
        if (
            p.controls.tab != "transcript"
            or line.live
            or self.player is None
            or p.recordings is None
        ):
            return None
        ref = p.canvas.line_for(line.caption_id)
        if ref is None or p.recording_sessions.get(line.source) != ref.session_id:
            return None
        if (cached := self.captions._rows.get(ref)) is not None:
            return cached
        rows = p.recordings.open_at(ref.session_id, ref.line_number, limit=1)
        return rows[0] if rows and rows[0].number == ref.line_number else None

    def has_recorded_line(self, line: Line) -> bool:
        row = self.recorded_row(line)
        return (
            row is not None
            and self.player is not None
            and self.player.covers(row.start_ms, row.end_ms)
        )

    def is_playing(self, line: Line) -> bool:
        return (
            self._panel.controls.tab == "transcript"
            and self.player is not None
            and self.player._stop is not None
            and self.audio_line == line.key
        )

    def listen(self, line: Line) -> bool:
        row = self.recorded_row(line)
        if (
            row is None
            or self.player is None
            or not self.player.covers(row.start_ms, row.end_ms)
        ):
            return False
        if self.is_playing(line):
            self.player.stop()
            return True
        self.follow_audio = True
        return self.player.play_sentence(row, self._panel.canvas.line_speaker)

    def clear(self) -> None:
        p = self._panel
        had_player = self.player is not None
        if self.player is not None:
            self.player.stop()
            self.player.detach_live_pill(p.live, p)
            if p.footer.indexOf(p.live) < 0:
                p.footer.addWidget(p.live)
            self.player.hide()
            p.player_slot.removeWidget(self.player)
            self.player.deleteLater()
            self.player = None
            p.lifecycle.surface_player = None
        p.player_box.hide()
        self.captions = RecordingCaptions()
        self.coverage = {}
        self.stream_coverage = self.stream_captions = None
        self.follow_audio = True
        self.audio_line = None
        if had_player:
            p.controls.sync_controls()

    def seek(self, position: int) -> None:
        self.stream_coverage = self.stream_captions = None
        self.follow_audio = True
        # A gap has no current caption. Anchor near it without lighting a row.
        line = self.captions.nearest(position)
        if line is not None and line.key != self.audio_line:
            self.scroll_to_audio(line)

    def scroll_to_audio(self, line: Line) -> None:
        p = self._panel
        with QSignalBlocker(p.canvas):
            p.canvas.show_line(line.key, anchor=SAVED_LINE_ANCHOR.value)
        self.audio_line = line.key
        p.controls.sync_controls()

    def playing(self, position: int | None) -> None:
        p = self._panel
        captions = self.stream_captions or self.captions
        match = captions.at(position) if position is not None else None
        if match is None:
            p.canvas.focused_line = None
            p.canvas._set_karaoke_words({})
            p.canvas.update()
            self.audio_line = None
            return
        line, span = match
        previous_focus = p.canvas.focused_line
        if self.follow_audio and self.audio_line != line.key:
            self.scroll_to_audio(line)
        p.canvas.focused_line = line.key
        p.canvas._set_karaoke_words(
            karaoke_words_for_line(
                line, span, links_active=word_links_active(p.local_view.look)
            )
        )
        if previous_focus != line.key:
            p.canvas.update()
