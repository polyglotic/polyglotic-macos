"""Recorded playback, karaoke highlighting, and line painting for SessionPage."""

from __future__ import annotations

from bisect import bisect_right
from collections.abc import Callable
from math import ceil
from typing import TYPE_CHECKING

from polyglotic_desktop.ui_next.archive_presentation import (
    EDITED_COPY_ROLE,
    PLAYING_LINE_ROLE,
    PLAYING_WORD_ROLE,
    _timed_line,
    archive_line_text,
)

if TYPE_CHECKING:
    from PySide6.QtGui import QStandardItem

    from polyglotic_desktop.app.transcript_player import TimedLine
    from polyglotic_desktop.ports.history import SessionLine
    from polyglotic_desktop.ui_next.session_page import SessionPage
    from polyglotic_desktop.ui_next.session_playback import SessionPlayback
    from polyglotic_desktop.ui_next.views.captions import Line


class SessionPlaybackController:
    """Owns recorded playback state, timing index, and karaoke highlighting."""

    def __init__(
        self,
        page: SessionPage,
        *,
        session_id: str,
        playback_for: Callable[[str], SessionPlayback | None] | None = None,
        has_timed_playback: bool = False,
        fallback_span: Callable[[TimedLine, int], tuple[int, int] | None] | None = None,
        tr: Callable[[str], str] = lambda text: text,
    ) -> None:
        self._page = page
        self._fallback_span = fallback_span
        self._tr = tr
        self.session_id = session_id
        self.playback_for = playback_for
        self.has_timed_playback = has_timed_playback
        self.timed_lines: list[tuple[int, int, int]] = []
        self.timed_end = 0
        self.playing_line: int | None = None
        self.playing_at: int | None = None
        self.connected = False
        self.recorded_coverage: dict[str, tuple[tuple[float, float], ...]] = {}

    def connect_recorded(self) -> None:
        """Wire line-level playback hooks onto the archive transcript widget."""
        transcript = self._page.transcript
        transcript.recorded_listen = self.listen_recorded_line
        transcript.has_recorded_line = self.has_recorded_line
        if not self.connected:
            transcript.line_clicked.connect(self.on_transcript_line_clicked)
            self.connected = True

    def disconnect_recorded(self) -> None:
        """Remove line-level playback hooks from the archive transcript widget."""
        transcript = self._page.transcript
        transcript.recorded_listen = None
        transcript.has_recorded_line = None
        if self.connected:
            transcript.line_clicked.disconnect()
            self.connected = False

    def _row_for_key(self, key: int) -> SessionLine | None:
        nav = self._page._nav
        index = nav.indexes_by_number.get(key)
        return nav.lines[index] if index is not None else None

    def listen_recorded_line(self, line: Line) -> bool:
        """Route a line listen button to mic-clip playback or session audio."""
        page = self._page
        row = self._row_for_key(line.key)
        by_you = row is not None and row.by_you
        speaker = page.transcript.line_speaker
        if (
            by_you
            and speaker is not None
            and speaker.recording_resolver is not None
            and speaker.play_recording is not None
        ):
            if page.playback is not None and page.playback._stop is not None:
                page.playback.stop()
            return False
        return self.toggle_recorded_line(line.key)

    def on_transcript_line_clicked(self, number: int) -> None:
        """Play a clicked transcript line unless the click targeted a word lookup."""
        if self._page.transcript._input.last_click_was_word:
            return
        self.play_recorded_line(number)

    def attach(self, playback: SessionPlayback) -> None:
        """Mount a session playback bar above the transcript and sync markers."""
        page = self._page
        page.playback = playback
        page._player_layout.addWidget(playback)
        page._player_host.show()
        playback.show()
        page.status.set_audio_kept(True)
        playback.set_caption_ranges([(s, e) for s, _, e in self.timed_lines])
        self.sync_saved_markers()
        playback.playing_position.connect(self.follow)
        playback.audio_deleted.connect(self.on_audio_deleted)
        self.connect_recorded()
        page._layout.arrange_review()

    def on_audio_deleted(self, success: bool) -> None:
        """Detach the playback bar after the learner deletes the session audio."""
        if not success:
            return
        page = self._page
        if page.playback is not None:
            page._player_layout.removeWidget(page.playback)
            page.playback = None
        page._player_host.hide()
        page.status.set_audio_kept(False)
        self.recorded_coverage.clear()
        if self.playback_for is None:
            self.disconnect_recorded()
        page._layout.arrange_review()

    def update_timings(self) -> None:
        """Index caption start/end ranges for the active playback session."""
        page = self._page
        self.timed_lines = sorted(
            (row.start_ms, row.number, row.end_ms)
            for row in page._nav.lines
            if row.session_id == self.session_id
            and row.start_ms is not None
            and row.end_ms is not None
        )
        self.timed_end = max((end for _, _, end in self.timed_lines), default=0)
        if page.playback is not None:
            page.playback.set_caption_ranges([(s, e) for s, _, e in self.timed_lines])
            self.sync_saved_markers()

    def sync_saved_markers(self) -> None:
        """Sync bookmarked caption start positions to the playback timeline."""
        if (pb := self._page.playback) is not None:
            marked = set(self._page._nav.marked_lines)
            pb.set_saved_positions([s for s, n, _ in self.timed_lines if n in marked])

    def has_recorded_line(self, line: Line) -> bool:
        """True when recorded audio covers ``line``."""
        return self.has_recorded_row(self._row_for_key(line.key))

    def has_recorded_row(self, row: SessionLine | None) -> bool:
        """True when recorded audio covers ``row``."""
        if row is None or row.start_ms is None or row.end_ms is None:
            return False
        page = self._page
        if page.playback is not None and row.session_id == self.session_id:
            return page.playback.covers(row.start_ms, row.end_ms)
        if self.playback_for is None:
            return False
        if row.session_id not in self.recorded_coverage:
            probe = self.playback_for(row.session_id)
            if probe is None:
                ranges: tuple[tuple[float, float], ...] = ()
            else:
                ranges = tuple(probe._ranges) if probe._audio.has_history_timing else ()
                probe.close()
                probe.deleteLater()
            self.recorded_coverage[row.session_id] = ranges
        return any(
            max(row.start_ms, ceil(start)) < min(row.end_ms, end)
            for start, end in self.recorded_coverage[row.session_id]
        )

    def toggle_recorded_line(self, number: int) -> bool:
        """Stop playback if ``number`` is playing, else start playing it."""
        page = self._page
        if (
            self.playing_line == number
            and page.playback is not None
            and page.playback._stop is not None
        ):
            page.playback.stop()
            return True
        return self.play_recorded_line(number)

    def play_recorded_line(self, number: int) -> bool:
        """Play line ``number`` from its session audio, swapping players if needed."""
        page = self._page
        line = page._nav.line(number)
        if line.start_ms is None or line.end_ms is None:
            return False
        if page.playback is None or line.session_id != self.session_id:
            replacement = (
                self.playback_for(line.session_id) if self.playback_for else None
            )
            if replacement is None:
                return False
            if page.playback is not None:
                page.playback.stop()
                page.playback.playing_position.disconnect(self.follow)
                page.playback.audio_deleted.disconnect()
                page._player_layout.removeWidget(page.playback)
                page.playback.hide()
                page.playback.deleteLater()
            self.session_id = line.session_id
            self.update_timings()
            self.attach(replacement)
        assert page.playback is not None
        return page.playback.play_sentence(
            line, page.transcript.line_speaker, stop_at_end=True
        )

    def set_playing_word(self, item: QStandardItem, number: int) -> None:
        """Update the active karaoke word highlight span for ``item``."""
        page = self._page
        presentation, at = page._presentation, self.playing_at
        if at is None:
            span = None
        elif presentation is not None:
            span = presentation.playing_span(page._nav.line(number), at)
        elif self._fallback_span is not None:
            timed = _timed_line(page._nav.line(number))
            span = self._fallback_span(timed, at) if timed is not None else None
        else:
            span = None
        if span != item.data(PLAYING_WORD_ROLE):
            item.setData(span, PLAYING_WORD_ROLE)
        page.transcript.update()

    def follow(self, position: int | None) -> None:
        """Track playback position across lines, loading off-page lines if visible."""
        page = self._page
        nav = page._nav
        self.playing_at = position
        number = None
        if position is not None:
            index = bisect_right(self.timed_lines, position, key=lambda line: line[0])
            if index and position < self.timed_end:
                number = next(
                    (
                        number
                        for _, number, end in (
                            self.timed_lines[i] for i in range(index - 1, -1, -1)
                        )
                        if position < end
                    ),
                    None,
                )
            if (
                number is None
                and not nav.window_complete
                and (not index or position >= self.timed_end)
            ):
                number = page.archive.timed_line_at(self.session_id, position)
                if page._group is not None and number is not None:
                    number = page._group.number(self.session_id, number)
                    if number is not None and not page._group.visible(number):
                        number = None
        if number == self.playing_line:
            if number is not None:
                current = page.transcript.item(nav.indexes_by_number.get(number, -1))
                if current is not None:
                    self.set_playing_word(current, number)
            return
        old = (
            nav.indexes_by_number.get(self.playing_line)
            if self.playing_line is not None
            else None
        )
        if old is not None:
            previous = page.transcript.item(old)
            assert previous is not None
            previous.setData(False, PLAYING_LINE_ROLE)
            previous.setData(None, PLAYING_WORD_ROLE)
        self.playing_line = number
        page.transcript.update()
        if number is None:
            return
        follow = (
            not page._transcript_pane.isHidden()
            and not nav.find_query
            and page.editor.isHidden()
        )
        with page._layout.line_navigation():
            item = (
                nav.item_for_line(number)
                if follow
                else page.transcript.item(nav.indexes_by_number.get(number, -1))
            )
            if item is None:
                return
            item.setData(True, PLAYING_LINE_ROLE)
            self.set_playing_word(item, number)
            if follow:
                page.transcript.scrollToItem(item)

    def paint_line(self, item: QStandardItem, number: int) -> None:
        """Re-render a single line item's displayed text and edited tooltip."""
        page = self._page
        index = page._nav.indexes_by_number[number]
        row = page._nav.lines[index]
        prefix = page._layout.line_prefixes[index]
        copy_edited = self._tr(" · edited copy") if item.data(EDITED_COPY_ROLE) else ""
        item.setText(
            archive_line_text(
                row, prefix, as_heard=number in page._editing.showing_heard
            )
            + copy_edited
        )
        if row.has_edit:
            item.setToolTip(self._tr("Line as heard: {line}").format(line=row.original))
        page.transcript.invalidate_lines()
