"""The caption window's inline session review."""

from __future__ import annotations

import bisect
from collections.abc import Callable, Collection
from dataclasses import replace
from typing import TYPE_CHECKING

from PySide6.QtCore import QSignalBlocker, Qt, QTimer, Signal
from PySide6.QtGui import (
    QCursor,
    QGuiApplication,
    QHideEvent,
    QKeyEvent,
    QMouseEvent,
    QResizeEvent,
    QShowEvent,
    QWheelEvent,
)
from PySide6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QStackedWidget,
    QStyle,
    QVBoxLayout,
    QWidget,
)

from polyglotic_desktop.core.learning.saved_words import SavedWord
from polyglotic_desktop.core.learning.vocabulary import Changed
from polyglotic_desktop.core.listening.display import RowKind
from polyglotic_desktop.core.listening.history import join_text
from polyglotic_desktop.core.listening.line_keys import LineKey
from polyglotic_desktop.core.listening.sources import SourceId, SourceLabel
from polyglotic_desktop.core.listening.timing import CaptionId
from polyglotic_desktop.core.listening.window_actions import WindowAction
from polyglotic_desktop.core.shared import EntryId
from polyglotic_desktop.ui_next import style
from polyglotic_desktop.ui_next.above_all import CaptionTopLevel
from polyglotic_desktop.ui_next.caption_marks import Learner
from polyglotic_desktop.ui_next.caption_window import LivePill, live_tip
from polyglotic_desktop.ui_next.controls import GlyphButton
from polyglotic_desktop.ui_next.copying import say_copied
from polyglotic_desktop.ui_next.glyphs import Glyph
from polyglotic_desktop.ui_next.line_actions import (
    LineSpeaker,
    LocalKeys,
    SavedOccurrences,
    attach_icon_tooltip,
    bind_window_keys,
    key_tooltip,
)
from polyglotic_desktop.ui_next.line_karaoke import (
    SavedCardsKaraoke,
    karaoke_words_for_line,
)
from polyglotic_desktop.ui_next.panel_cards import (
    SavedCard,
    SavedCardKeys,
    panel_stylesheet,
)
from polyglotic_desktop.ui_next.panel_saved import (
    PanelSavedView,
    PanelWordsList,
    SourceChipBar,
)
from polyglotic_desktop.ui_next.panel_words import PanelWords, WordOccurrences
from polyglotic_desktop.ui_next.session_playback import (
    LIVE_RECORDING_POLL_MS,
    SessionPlayback,
    _RecordingRead,
)
from polyglotic_desktop.ui_next.transcript_editing import (
    TranscriptEditing,
    match_label,
)
from polyglotic_desktop.ui_next.transcript_window import CaptionLineCanvas
from polyglotic_desktop.ui_next.views.caption_window import CaptionLook
from polyglotic_desktop.ui_next.views.captions import Line
from polyglotic_desktop.ui_next.views.sentences import saved_key
from polyglotic_desktop.ui_next.views.side_panel import (
    Coverage,
    PanelSources,
    PanelTranscript,
    RecordingCaptions,
    recording_snapshot,
)
from polyglotic_desktop.ui_next.views.transcript import SAVED_LINE_ANCHOR
from polyglotic_desktop.ui_next.word_links_control import (
    WordLinksToggle,
    word_links_button,
)


def _tr(text: str) -> str:
    return QApplication.translate("SidePanel", text)


def _trn(text: str, n: int) -> str:
    return QApplication.translate("SidePanel", text, None, n)


def _button(text: str, action: Callable[[], None]) -> QPushButton:
    button = QPushButton(text)
    button.clicked.connect(action)
    return button


if TYPE_CHECKING:
    from polyglotic_desktop.app.transcript_player import RecordedSession
    from polyglotic_desktop.ports.history import SessionIndex
    from polyglotic_desktop.ui_next.selection_reading import SelectionReading

    type _Tracks = dict[SourceId, RecordedSession]
    type _Snapshot = tuple[tuple[RecordedSession, Coverage] | None, _Tracks]


class PanelResizeGrip(QWidget):
    resized = Signal(int)

    def __init__(self, panel: QWidget, host: CaptionTopLevel) -> None:
        super().__init__(panel)
        self.panel = panel
        self.host = host
        self.setCursor(Qt.CursorShape.SizeHorCursor)
        self._drag: tuple[int, int, int] | None = None
        self._moved = False

    def place(self) -> None:
        side = self.style().pixelMetric(QStyle.PixelMetric.PM_SplitterWidth)
        x = 0 if self._left() else self.panel.width() - side
        self.setGeometry(x, 0, side, self.panel.height())
        self.raise_()

    def _left(self) -> bool:
        return self.panel.geometry().right() < self.host.caption_rect().left()

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag = (
                event.globalPosition().toPoint().x(),
                self.panel.width(),
                -1 if self._left() else 1,
            )
            self._moved = False

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._drag is not None:
            x, width, direction = self._drag
            self.host.set_panel_width(
                width + direction * (event.globalPosition().toPoint().x() - x)
            )
            self._moved = True

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if self._drag is not None and self._moved:
            self.resized.emit(self.panel.width())
        self._drag = None
        self._moved = False


class SidePanel(QWidget):
    close_requested = Signal()
    popout_requested = Signal()
    width_changed = Signal(int)
    saved_word_count_changed = Signal(int)
    links_wanted = Signal(bool)

    def __init__(
        self,
        host: CaptionTopLevel,
        look: CaptionLook,
        learner: Learner | None,
        you: SourceLabel,
        saved: SavedOccurrences,
        *,
        local_keys: LocalKeys | None = None,
        looked_up: Collection[EntryId] | None = None,
    ) -> None:
        super().__init__(host)
        self._local_keys = local_keys or LocalKeys()
        self._learner = learner
        self._you = you
        self.setObjectName("caption.side_panel")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self.setAccessibleName(_tr("Side panel"))
        self.model = PanelTranscript()
        self._words = PanelWords(learner, looked_up=looked_up)
        self._word_rows: list[WordOccurrences] = []
        self._word_walk: WordOccurrences | None = None
        self._word_index = 0
        self._saved_word_items: list[tuple[SavedWord, Line]] = []
        self._saved_words_dirty = False
        self._words_revision = -1
        self._selected: int | None = None
        self._selected_word_entry: EntryId | None = None
        self._tab = "saved"
        self._return_to: tuple[str, int | None, int] | None = None
        self._theme: style.Theme | None = None
        self._links = WordLinksToggle(look)
        self._live_keys = ""
        self._live_text = _tr("Back to live")
        self._live_short = _tr("Back to live")
        self._reviewing: int | None = None
        """While the panel is an ended session's review: the key of the newest
        line then (-1 none). The review ends when a later line arrives."""

        layout = QVBoxLayout(self)
        header = QHBoxLayout()
        header.setSpacing(6)
        layout.addLayout(header)
        tab_frame = QFrame()
        tab_frame.setProperty("segmented", True)
        tab_layout = QHBoxLayout(tab_frame)
        tab_layout.setContentsMargins(2, 2, 2, 2)
        tab_layout.setSpacing(2)
        header.addWidget(tab_frame)
        tabs = QButtonGroup(self)
        self.tabs: dict[str, QPushButton] = {}
        for key, title in (
            ("saved", _tr("Saved")),
            ("words", _tr("Words")),
            ("transcript", _tr("Transcript")),
        ):
            button = _button(title, self._tab_clicked)
            button.setProperty("tabKey", key)
            button.setCheckable(True)
            tabs.addButton(button)
            tab_layout.addWidget(button)
            self.tabs[key] = button
        header.addStretch()
        self.links_button = word_links_button(self, "caption.side_panel.links")
        self.links_button.setChecked(self._links.is_on)
        self.links_button.clicked.connect(self._toggle_links)
        header.addWidget(self.links_button)
        self.popout_button = GlyphButton(Glyph.SHOW_IN_TRANSCRIPT, self)
        self.popout_button.setObjectName("caption.side_panel.popout")
        self.popout_button.setAccessibleName(_tr("Open in Polyglotic"))
        self.popout_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.popout_button.clicked.connect(self.popout_requested.emit)
        attach_icon_tooltip(self.popout_button)
        header.addWidget(self.popout_button)

        self.close_button = _button("×", self.close_requested.emit)
        self.close_button.setObjectName("caption.side_panel.close")
        self.close_button.setAccessibleName(_tr("Close side panel"))
        attach_icon_tooltip(self.close_button)
        header.addWidget(self.close_button)

        self.source_bar = SourceChipBar(self)
        self.source_bar.source_chosen.connect(self.select_source)
        layout.addWidget(self.source_bar)

        self.search = QLineEdit()
        self.search.setPlaceholderText(_tr("Find in transcript"))
        self.search.setAccessibleName(self.search.placeholderText())
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self._search)
        layout.addWidget(self.search)

        self.search_status = QLabel(self)
        self.search_status.setObjectName("caption.side_panel.search_status")
        self.search_status.setProperty("role", "Faint")
        self.search_status.setWordWrap(True)
        self.search_status.hide()
        layout.addWidget(self.search_status)

        self.body = QStackedWidget()
        layout.addWidget(self.body, 1)

        self.saved_view = PanelSavedView(self)
        self.saved_view.card_selected.connect(self._saved_card_selected)
        self.saved_view.play_wanted.connect(self._play_saved_line)
        self.saved_view.reveal_wanted.connect(self._reveal_saved_line)
        self.saved_view.copy_wanted.connect(self._copy_saved_line)
        self.saved_view.unsave_wanted.connect(self._unsave_line)
        self.saved_view.edit_committed.connect(self._edit_saved_line)
        self.saved_view.edit_restored.connect(self._restore_saved_line)
        self.body.addWidget(self.saved_view)

        self.canvas = CaptionLineCanvas(
            self.model, learner, you, self, look, saved, local_keys=self._local_keys
        )
        if learner is not None:
            self.canvas.editing = TranscriptEditing(self)
            self.canvas.line_marker = self.canvas.editing.marker
        self.canvas.line_clicked.connect(self._select_line)
        self.canvas.copy_wanted.connect(self._copy_line)
        self.canvas.saved_changed.connect(self.refresh)
        self.canvas.scrolled.connect(self._on_canvas_scrolled)
        self.body.addWidget(self.canvas)
        self._saved_karaoke = SavedCardsKaraoke(
            self,
            cards=lambda: self.saved_cards,
            saved=self.canvas._saved_occurrences,
            line_for=lambda: self.canvas.line_for,
            apply_span=self.saved_view.set_karaoke_span,
        )

        self._editor_slot = QVBoxLayout()
        self._editor_slot.setContentsMargins(0, 0, 0, 0)
        self._editor_slot.setSpacing(0)
        layout.addLayout(self._editor_slot)

        self.words = PanelWordsList(self)
        self.words.currentRowChanged.connect(self._sync_controls)
        self.words.save_changed.connect(self._word_save_changed)
        self.words.reveal_wanted.connect(self._reveal_word_row)
        self.words.expanded_changed.connect(self._sync_controls)
        self.body.addWidget(self.words)

        self.empty_words = QLabel(_tr("No new words this session yet"))
        self.empty_words.setProperty("role", "Dim")
        self.empty_words.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty_words.setWordWrap(True)
        self.body.addWidget(self.empty_words)

        self.recordings: SessionIndex | None = None
        self.recording_sessions: dict[SourceId, str] = {}
        self.read_recording: (
            Callable[[str, SourceId], RecordedSession | None] | None
        ) = None
        self.make_playback: (
            Callable[
                [RecordedSession],
                tuple[SessionPlayback, Callable[[RecordedSession], None]],
            ]
            | None
        ) = None
        self._recording_sources: tuple[tuple[SourceId, str], ...] = ()
        self._reader: _RecordingRead | None = None
        self._recording_poll = QTimer(self, interval=LIVE_RECORDING_POLL_MS)
        self._recording_poll.timeout.connect(self._poll_recording)
        self._player: SessionPlayback | None = None
        self._captions = RecordingCaptions()
        self._coverage: Coverage = {}
        self._stream_coverage: Coverage | None = None
        self._stream_captions: RecordingCaptions | None = None
        self._audio_line: int | None = None
        self._follow_audio = True
        self._player_slot = QVBoxLayout()
        layout.addLayout(self._player_slot)

        footer = QHBoxLayout()
        footer.setSpacing(6)
        layout.addLayout(footer)
        self.previous = _button("‹", self._step_previous)
        self.next = _button("›", self._step_next)
        attach_icon_tooltip(self.previous)
        attach_icon_tooltip(self.next)
        self.step_count = QLabel()
        self.step_count.setObjectName("caption.side_panel.step_count")
        self.step_count.setProperty("role", "Faint")
        self.step_count.hide()
        self.reveal_button = _button(_tr("Show in transcript"), self._reveal_selection)
        self.back = _button(_tr("Back"), self._return)
        self.live = LivePill(self)
        self.live.setObjectName("side_panel.back_to_live")
        self.live.setText(self._live_text, self._live_short)
        self.live.clicked.connect(self.go_live)
        footer.addWidget(self.previous)
        footer.addWidget(self.next)
        footer.addWidget(self.step_count)
        footer.addWidget(self.reveal_button)
        footer.addWidget(self.back)
        footer.addStretch()
        footer.addWidget(self.live)

        self.review_box = QWidget()
        """An ended session's own actions (its Anki export), shown only while
        the panel is that session's review."""
        self.review_box.setObjectName("caption.side_panel.review")
        review_layout = QVBoxLayout(self.review_box)
        review_layout.setContentsMargins(0, 0, 0, 0)
        self.review_box.hide()
        layout.addWidget(self.review_box)

        self._refresh = QTimer(self, singleShot=True)
        self._refresh.timeout.connect(self.refresh)
        self.resize_grip = PanelResizeGrip(self, host)
        self.resize_grip.resized.connect(self.width_changed.emit)
        self.select_tab("saved")
        self._local_keys.watch(self, self._sync_controls)
        bind_window_keys(
            self,
            self._local_keys,
            {
                WindowAction.FIND: self._focus_search,
                WindowAction.BACK: self._back_by_key,
            },
        )

    @property
    def saved_cards(self) -> list[SavedCard]:
        return self.saved_view.cards

    @property
    def source_chips(self) -> dict[SourceId | None, QPushButton]:
        return self.source_bar.chips

    def mount_editor(self, editor: QWidget) -> None:
        self._editor_slot.addWidget(editor)

    def reveal_saved_copy(self, line: Line) -> None:
        self.select_tab("saved")
        self._selected = line.key
        self._selected_word_entry = None
        self.canvas.focused_line = line.key
        self.saved_view.reveal_card(line.key)
        self._sync_controls()

    def set_in_study(self, shown: bool) -> None:
        self.close_button.setVisible(not shown)
        self.popout_button.setVisible(not shown)
        self.resize_grip.setVisible(not shown)

    def wheelEvent(self, event: QWheelEvent) -> None:
        # Lists get first use. Keep any wheel or momentum they ignore at
        # their limits from reaching the caption window and leaving live.
        event.accept()

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        self.resize_grip.place()
        self._fit_live_pill()

    def showEvent(self, event: QShowEvent) -> None:
        super().showEvent(event)
        self.resize_grip.place()
        self._fit_live_pill()
        self._poll_recording()

    def hideEvent(self, event: QHideEvent) -> None:
        self._stop_listen()
        self._recording_poll.stop()
        self._clear_recording()
        super().hideEvent(event)

    def _recording_key(self) -> tuple[tuple[SourceId, str], ...]:
        if self._tab != "transcript" or not self.isVisible():
            return ()
        return tuple(
            (source, self.recording_sessions[source])
            for source in self.model.sources
            if source in self.recording_sessions
            and (self.model.source is None or self.model.source == source)
        )

    def _poll_recording(self) -> None:
        key = self._recording_key()
        if key != self._recording_sources:
            self._clear_recording()
            self._recording_sources = key
        read = self.read_recording
        if read is None or not self.isVisible() or self._tab != "transcript":
            self._recording_poll.stop()
            return
        # The user can switch recording on after opening the panel.
        self._recording_poll.start()
        if not key or self.window().isMinimized():
            return
        if self._reader is None:
            self._reader = _RecordingRead()
            self._reader.ready.connect(self._show_recording)

        def snapshot() -> _Snapshot:
            parts = {src: part for src, sid in key if (part := read(sid, src))}
            return recording_snapshot(key, lambda _, src: parts.get(src)), parts

        self._reader.start(key, snapshot)

    def _show_recording(self, key: object, result: _Snapshot | None) -> None:
        if self._reader is not None:
            self._reader.busy = False
        if key != self._recording_key() or key != self._recording_sources:
            return
        if result is None or result[0] is None:
            self._clear_recording()
            return
        if self.make_playback is None or self.recordings is None:
            return
        audio, coverage = result[0]
        self._coverage = coverage
        if self._player is not None:
            stream = self._stream_coverage
            continuation: RecordedSession | None = audio
            if stream and stream != coverage:
                # Only append beyond the captured end. A speaker filling an
                # earlier gap joins the mix on the next seek, never mid-block.
                end = max(spans[-1][1] for spans in stream.values() if spans)
                if coverage.keys() - stream.keys():
                    kept = result[1]
                    paired = tuple(
                        s for src in stream if src in kept for s in kept[src].stretches
                    )
                    continuation = replace(audio, stretches=paired) if paired else None
                self._stream_coverage = {
                    src: spans
                    + tuple(
                        (max(start, end), stop)
                        for start, stop in coverage.get(src, ())
                        if stop > end
                    )
                    for src, spans in stream.items()
                }
            self._player.update_audio(audio, continuation)
        else:
            player, _ = self.make_playback(audio)
            self._player = player
            player.use_panel_transport()
            player.stream_started.connect(self._pair_stream)
            player.seeking.connect(self._seek_recording)
            player.playing_position.connect(self._playing_recording)
            player.caption_steps_changed.connect(self._sync_controls)
            self._player_slot.addWidget(player)
            player.show()
            self._sync_controls()
        if self._player is not None:
            inputs = (
                self.model.lines,
                self.canvas.line_for,
                self.recordings,
                dict(self._recording_sources),
            )
            # Jumps seek into the newest recording. Only split the index when
            # it contains audio the current stream didn't capture.
            if self._stream_coverage is not None and self._stream_coverage != coverage:
                if self._stream_captions is None:
                    self._stream_captions = self._captions
                    self._captions = RecordingCaptions()
                self._stream_captions.refresh(*inputs, self._stream_coverage)
            else:
                self._stream_captions = None
            ranges = self._captions.refresh(*inputs, coverage)
            if ranges is not None:
                self._player.set_caption_ranges(ranges)

    def _pair_stream(self) -> None:
        self._stream_coverage = self._coverage
        self._stream_captions = None

    def _clear_recording(self) -> None:
        if self._player is not None:
            self._player.stop()
            self._player.hide()
            self._player_slot.removeWidget(self._player)
            self._player.deleteLater()
            self._player = None
            self._captions = RecordingCaptions()
            self._stream_coverage = self._stream_captions = None
            self._follow_audio = True
            self._audio_line = None
            self._sync_controls()

    def _seek_recording(self, position: int) -> None:
        self._stream_coverage = self._stream_captions = None
        self._follow_audio = True
        # A gap has no current caption. Anchor near it without lighting a row.
        line = self._captions.nearest(position)
        if line is not None and line.key != self._audio_line:
            self._scroll_to_audio(line)

    def _scroll_to_audio(self, line: Line) -> None:
        with QSignalBlocker(self.canvas):
            self.canvas.show_line(line.key, anchor=SAVED_LINE_ANCHOR.value)
        self._audio_line = line.key
        self._sync_controls()

    def _playing_recording(self, position: int | None) -> None:
        captions = self._stream_captions or self._captions
        match = captions.at(position) if position is not None else None
        if match is None:
            self.canvas.focused_line = None
            self.canvas._set_karaoke_words({})
            self.canvas.update()
            self._audio_line = None
            return
        line, span = match
        if self._follow_audio and self._audio_line != line.key:
            self._scroll_to_audio(line)
        self.canvas.focused_line = line.key
        self.canvas._set_karaoke_words(
            karaoke_words_for_line(line, span, links_active=self._links.active)
        )

    def follow(self, sources: PanelSources) -> None:
        old_sources = list(self.model.sources)
        new_sources = list(sources)
        if old_sources != new_sources or any(
            self.model.sources[key][0] != sources[key][0]
            for key in new_sources
            if key in self.model.sources
        ):
            selected = self.model.source
            if selected is not None and selected not in sources:
                self._filter_lines(None)
                selected = None
            self.source_bar.rebuild(sources, selected)
        self.model.sources = sources
        self.refresh()

    def _toggle_links(self, on: bool) -> None:
        updated = self._links.toggle(bool(on))
        self.canvas.set_look(updated)
        self.refresh()
        self.links_wanted.emit(bool(on))

    def _stop_listen(self) -> None:
        if speaker := self.canvas.line_speaker:
            speaker.stop_for(self.canvas)

    def _filter_lines(self, source: SourceId | None) -> None:
        self._stop_listen()
        self.model.select(source)

    def select_source(self, source: SourceId | None) -> None:
        if source not in self.source_chips:
            source = None
        self.source_bar.set_checked(source)
        if self.model.source == source:
            return
        if self.canvas.editing is not None:
            self.canvas.editing.close_editor()
        self._filter_lines(source)
        self._selected = self.canvas.focused_line = None
        self._selected_word_entry = None
        self._return_to = None
        self._word_walk = None
        self._words_revision = -1
        self.refresh()

    def follow_look(self, look: CaptionLook) -> None:
        self._links.sync(look)
        with QSignalBlocker(self.links_button):
            self.links_button.setChecked(self._links.is_on)
        self.canvas.set_look(look)
        self.refresh()

    def set_live_keys(self, keys: str) -> None:
        self._live_keys = keys
        self.live.set_key(keys)
        self.live.setToolTip(live_tip(keys))
        self._fit_live_pill()

    def set_theme(self, theme: style.Theme) -> None:
        if theme == self._theme:
            return
        self._theme = theme
        self.setStyleSheet(panel_stylesheet(theme))
        self._fit_live_pill()

    def dictionary_ready(self) -> None:
        self.canvas.dictionary_ready()
        self._words.dictionary_ready()
        self._words_revision = -1
        self.refresh_soon()

    def learning_changed(self, what: str) -> None:
        self.canvas.learning_changed(what)
        self._words_revision = -1
        if what == Changed.SAVED_WORDS.value:
            self._saved_words_dirty = True
            if not self._refresh.isActive():
                self._refresh.start()
        else:
            self.refresh_soon()

    def word_looked_up(self) -> None:
        """Invalidate Words ranking when the learner opens a lookup card."""
        self._words_revision = -1
        self.refresh_soon()

    def refresh_soon(self) -> None:
        if self.isVisible() and not self._refresh.isActive():
            self._refresh.start()

    def refresh(self) -> None:
        self.model.refresh()
        if self._recording_key() != self._recording_sources:
            self._poll_recording()
        if self._reviewing is not None and self._newest() != self._reviewing:
            self.end_review()
        self._sync_words_data()
        if self._tab == "words":
            self._render_words()
        if self._tab == "saved" or self._saved_words_dirty:
            self._refresh_saved_words()
        if self._tab == "saved":
            self._render_saved_cards()
        self._sync_tab_counts()
        self._sync_scrollbar_marks()
        self.canvas.update()
        self._sync_controls()

    def _newest(self) -> int:
        lines = self.model.session_lines
        return lines[-1].key if lines else -1

    def review(self, caption_id: CaptionId | None) -> bool:
        """Become the ended session's review: Saved, at `caption_id`'s line
        (its first saved line) when the panel holds it. The review's actions
        stay until a later session's first line arrives."""
        self.end_review()
        self.model.refresh()
        self._reviewing = self._newest()
        self.select_tab("saved")
        line = self.model.line_for(caption_id) if caption_id is not None else None
        if line is None:
            return False
        if self.model.source not in (None, line.source):
            self.select_source(line.source)
        self._selected = line.key
        self._selected_word_entry = None
        self.saved_view.highlight(self._selected, self._selected_word_entry)
        return self.canvas.show_line(line.key)

    def end_review(self) -> None:
        """Drop the ended session's actions: the panel is live again."""
        self._reviewing = None
        layout = self.review_box.layout()
        assert layout is not None
        while (item := layout.takeAt(0)) is not None:
            if (widget := item.widget()) is not None:
                widget.hide()
                widget.deleteLater()
        self.review_box.hide()

    def _tab_clicked(self) -> None:
        sender = self.sender()
        if isinstance(sender, QPushButton) and isinstance(
            key := sender.property("tabKey"), str
        ):
            self.select_tab(key)

    def _step_previous(self) -> None:
        self._step(-1)

    def _step_next(self) -> None:
        self._step(1)

    def select_tab(self, tab: str) -> None:
        self._return_to = None
        self._word_walk = None
        self._display_tab(tab)

    def _display_tab(self, tab: str) -> None:
        self._tab = tab
        if tab != "saved":
            self._saved_karaoke.stop()
        if self.canvas.editing is not None and tab != "transcript":
            self.canvas.editing.close_editor()
        self.tabs[tab].setChecked(True)
        self.search.setVisible(tab == "transcript")
        self.model.search(self.search.text() if tab == "transcript" else "")
        self.canvas.show_saved(tab == "saved")
        if tab != "transcript":
            self.canvas.inspecting_saved_line = False
        self._selected = self.canvas.focused_line = None
        self._selected_word_entry = None
        if tab == "transcript":
            self.body.setCurrentWidget(self.canvas)
        self.refresh()
        self._poll_recording()

    def _search(self, text: str) -> None:
        self.model.search(text)
        self._selected = None
        self.refresh()
        if self.canvas.focused_line is not None:
            self.canvas.show_line(self.canvas.focused_line)

    def _on_canvas_scrolled(self) -> None:
        if self._player is not None:
            self._follow_audio = False
            self._audio_line = None
        if self.model.scroll.following:
            self.model.sync_seen()
        self._sync_controls()

    def _select_line(self, key: int) -> None:
        if self._tab == "saved":
            self._selected = key
            self._selected_word_entry = None
            self.canvas.focused_line = key
            self.saved_view.highlight(self._selected, self._selected_word_entry)
            self.canvas.update()
            self._sync_controls()

    def _saved_lines(self) -> list[Line]:
        return [
            line for line in self.model.all_lines if self.canvas.is_bookmarked(line)
        ]

    def _sync_tab_counts(self) -> None:
        saved_count = len(self._saved_lines()) + len(self._saved_word_items)
        words_count = len(self._word_rows)
        self.tabs["saved"].setText(
            _tr("Saved ({count})").format(count=saved_count)
            if saved_count
            else _tr("Saved")
        )
        self.tabs["words"].setText(
            _tr("Words ({count})").format(count=words_count)
            if words_count
            else _tr("Words")
        )

    def _sync_scrollbar_marks(self) -> None:
        if self._tab != "transcript":
            self.canvas.bar.set_marks((), (), 0)
            self.canvas.bar.setAccessibleDescription("")
            return
        all_lines = self.model.all_lines
        key_to_idx = {line.key: i for i, line in enumerate(all_lines)}
        if self._word_walk is not None:
            positions = tuple(
                key_to_idx[line.key]
                for line in self._word_walk.lines
                if line.key in key_to_idx
            )
        else:
            positions = tuple(
                i for i, line in enumerate(all_lines) if self.canvas.is_bookmarked(line)
            )
        hits = (
            tuple(
                key_to_idx[line.key]
                for line in self.model.lines
                if line.key in key_to_idx
            )
            if self.model.search_pattern is not None
            else ()
        )
        self.canvas.bar.set_marks(positions, hits, len(all_lines))
        self.canvas.bar.setAccessibleDescription(
            _tr("Saved line marks: {count}").format(count=len(positions))
        )

    def _saved_step_label(self) -> str:
        if self._tab != "transcript":
            return ""
        if self._word_walk is not None and self._word_walk.lines:
            return _tr("{position} of {total}").format(
                position=self._word_index + 1, total=len(self._word_walk.lines)
            )
        saved_keys = [line.key for line in self._saved_lines()]
        focused = self.canvas.focused_line
        if focused is not None and focused in saved_keys:
            return _tr("{position} of {total} saved").format(
                position=saved_keys.index(focused) + 1, total=len(saved_keys)
            )
        return ""

    def _fit_live_pill(self) -> None:
        if not self.live.isVisible():
            return
        layout = self.layout()
        margins = layout.contentsMargins() if layout is not None else None
        inset = (margins.left() + margins.right()) if margins is not None else 18
        siblings = sum(
            widget.sizeHint().width() + 6
            for widget in (
                self.previous,
                self.next,
                self.step_count,
                self.reveal_button,
                self.back,
            )
            if widget.isVisible()
        )
        room = max(48, self.width() - inset - siblings - 8)
        self.live.setText(self._live_text, self._live_short)
        self.live.fit(room)

    def _sync_controls(self) -> None:
        transcript = self._tab == "transcript"
        word = self._tab == "words" or self._word_walk is not None
        player = self._player if transcript and not word else None
        self.close_button.setToolTip(
            key_tooltip(
                self.close_button.accessibleName(),
                self._local_keys.window_key_label(WindowAction.SIDE_PANEL),
            )
        )
        self.popout_button.setToolTip(
            key_tooltip(
                self.popout_button.accessibleName(),
                self._local_keys.window_key_label(WindowAction.OPEN),
            )
        )
        self.previous.setVisible(transcript or word)
        self.next.setVisible(transcript or word)
        prev_key = self._local_keys.line_key_label(LineKey.PREVIOUS_SAVED) or "["
        next_key = self._local_keys.line_key_label(LineKey.NEXT_SAVED) or "]"
        for button, name, key in (
            (
                self.previous,
                player.previous_caption.accessibleName()
                if player
                else _tr("Previous occurrence")
                if word
                else _tr("Previous saved line"),
                prev_key,
            ),
            (
                self.next,
                player.next_caption.accessibleName()
                if player
                else _tr("Next occurrence")
                if word
                else _tr("Next saved line"),
                next_key,
            ),
        ):
            button.setAccessibleName(name)
            button.setToolTip(key_tooltip(name, key))
        show_key = self._local_keys.line_key_label(LineKey.SHOW_IN_TRANSCRIPT)
        self.reveal_button.setToolTip(key_tooltip(_tr("Show in transcript"), show_key))
        back_key = self._local_keys.window_key_label(WindowAction.BACK)
        self.back.setToolTip(key_tooltip(_tr("Back"), back_key))
        can_step = (
            self.words.currentRow() >= 0
            if word
            else transcript and player is None and bool(self._saved_lines())
        )
        self.previous.setEnabled(
            player.previous_caption.isEnabled() if player else can_step
        )
        self.next.setEnabled(player.next_caption.isEnabled() if player else can_step)
        step_text = "" if player else self._saved_step_label()
        self.step_count.setText(step_text)
        self.step_count.setVisible(bool(step_text))
        self.reveal_button.setVisible(not transcript)
        self.reveal_button.setEnabled(
            self.words.currentRow() >= 0
            if word
            else self._saved_selection() is not None
        )
        self.back.setVisible(transcript and self._return_to is not None)
        self.links_button.setVisible(self._tab != "words")
        searching = transcript and self.model.search_pattern is not None
        if searching:
            count = len(self.model.lines)
            label = _trn("%Ln match(es)", count)
            if qualifier := match_label(
                heard=self.model.heard_match, edited=self.model.edited_match
            ):
                label += " · " + qualifier
            self.search_status.setText(label)
        self.search_status.setVisible(searching)
        show_live = transcript and not self.model.scroll.following
        if show_live:
            new = self.model.new_count()
            self._live_text = (
                _tr("Back to live · {n} new").format(n=new)
                if new
                else _tr("Back to live")
            )
            self._live_short = _tr("Back to live")
        self.live.setVisible(show_live)
        if show_live:
            self._fit_live_pill()

    def _saved_selection(self) -> Line | None:
        if self._selected_word_entry is not None:
            match = next(
                (
                    line
                    for word, line in self._saved_word_items
                    if word.entry_id == self._selected_word_entry
                ),
                None,
            )
            if match is not None:
                return match
        lines = self._saved_lines()
        selected = next((line for line in lines if line.key == self._selected), None)
        if selected is not None:
            return selected
        if lines:
            return lines[-1]
        if self._saved_word_items:
            return self._saved_word_items[0][1]
        return None

    def _step(self, step: int) -> None:
        if self._tab == "words" or self._word_walk is not None:
            self._reveal_word(step)
            return
        if self._player is not None:
            if step < 0:
                self._player.jump_previous_caption()
            else:
                self._player.jump_next_caption()
            return
        lines = self._saved_lines()
        if not lines:
            return
        keys = [line.key for line in lines]
        anchor = self.model.scroll.anchor
        current = self.canvas.focused_line
        if current is None and anchor is not None:
            current = anchor.key
        if current is None:
            index = -1 if step < 0 else 0
        elif step < 0:
            index = bisect.bisect_left(keys, current) - 1
        else:
            index = bisect.bisect_right(keys, current)
        self._show_line(lines[index % len(lines)])

    def _reveal_selection(self) -> None:
        if self._tab == "words":
            self._reveal_word(0)
        elif (line := self._saved_selection()) is not None:
            self._return_to = ("saved", line.key, -1)
            self._show_line(line)

    def _reveal_saved_line(self, line: Line) -> None:
        self._return_to = ("saved", line.key, -1)
        self._word_walk = None
        self._show_line(line)

    def reveal(self, caption_id: CaptionId) -> bool:
        self.model.refresh()
        line = self.model.line_for(caption_id)
        if line is None:
            if self._tab != "transcript":
                self.select_tab("transcript")
            return False
        self._return_to = None
        self._word_walk = None
        return self._show_line(line)

    def edit_line(self, caption_id: CaptionId) -> bool:
        """Reveal `caption_id` in Transcript and open its inline editor."""
        if self.canvas.editing is None or not self.reveal(caption_id):
            return False
        line = self.model.line_for(caption_id)
        if line is None:
            return False
        self.canvas.editing.begin(line)
        return self.canvas.editing.editor is not None

    def _show_line(self, line: Line) -> bool:
        if self.model.source is not None and line.source != self.model.source:
            self.select_source(line.source)
        self.search.clear()
        if self._tab != "transcript":
            self._display_tab("transcript")
        self.canvas.inspecting_saved_line = True
        shown = self.canvas.show_line(line.key, anchor=SAVED_LINE_ANCHOR.value)
        self._sync_scrollbar_marks()
        self._sync_controls()
        return shown

    def _return(self) -> None:
        if self._return_to is None:
            return
        tab, key, word_row = self._return_to
        self._return_to = None
        self.select_tab(tab)
        if key is not None:
            self._selected = key
            self.canvas.show_line(key)
            self.saved_view.highlight(self._selected, self._selected_word_entry)
        if word_row >= 0 and tab == "words":
            self.words.setCurrentRow(word_row)

    def go_live(self) -> None:
        if self._player is not None:
            self._player.stop()
        self._follow_audio = True
        self.search.clear()
        self.model.go_live()
        self.canvas.focused_line = None
        self.canvas.inspecting_saved_line = False
        self.canvas.update()
        self._sync_scrollbar_marks()
        self._sync_controls()

    def _focus_search(self) -> None:
        if self._tab != "transcript":
            self.select_tab("transcript")
        self.search.setFocus()
        self.search.selectAll()

    def _back_by_key(self) -> bool:
        if self._tab != "transcript" or self._return_to is None:
            return False
        self._return()
        return True

    def keyPressEvent(self, event: QKeyEvent) -> None:
        window_action = self._local_keys.window_action(self, event)
        if window_action is WindowAction.FIND:
            self._focus_search()
            event.accept()
            return
        if window_action is WindowAction.BACK and self._back_by_key():
            event.accept()
            return
        line_action = self._local_keys.line_action(self, event)
        if line_action is LineKey.EDIT:
            if self._tab == "transcript" and self.canvas.editing is not None:
                self.canvas.editing.edit_focused()
                event.accept()
                return
            if (
                self._tab == "saved"
                and (selected := self._saved_selection()) is not None
            ):
                for card in self.saved_cards:
                    if card.saved_word is None and card.line.key == selected.key:
                        card.open_editor()
                        event.accept()
                        return
        if line_action is LineKey.LISTEN and self._listen_by_key():
            event.accept()
            return
        if line_action is LineKey.SHOW_IN_TRANSCRIPT and self._tab in (
            "saved",
            "words",
        ):
            self._reveal_selection()
            event.accept()
            return
        if self._tab in ("transcript", "words"):
            if line_action is LineKey.PREVIOUS_SAVED or (
                not event.modifiers() and event.key() == Qt.Key.Key_BracketLeft
            ):
                self._step(-1)
                event.accept()
                return
            if line_action is LineKey.NEXT_SAVED or (
                not event.modifiers() and event.key() == Qt.Key.Key_BracketRight
            ):
                self._step(1)
                event.accept()
                return
        super().keyPressEvent(event)

    def _copy_line(self, key: int, part: str) -> None:
        line = next((line for line in self.model.all_lines if line.key == key), None)
        if line is None:
            return
        rows = []
        if part != "translation":
            original = join_text(
                [r.text for r in line.rows if r.kind is RowKind.ORIGINAL]
            )
            if not original and (caption := self.model.caption(key)) is not None:
                original = caption.original
            rows.append(original)
        if part != "said":
            rows.append(
                join_text([r.text for r in line.rows if r.kind is RowKind.TRANSLATION])
            )
        text = "\n".join(filter(None, rows))
        if text:
            QGuiApplication.clipboard().setText(text)
            say_copied(QCursor.pos(), self)

    def _sync_words_data(self) -> None:
        if self._words_revision == self.model.revision:
            return
        self._word_rows = self._words.unfamiliar(self.model)
        self._words_revision = self.model.revision

    def _render_words(self) -> None:
        if not self._word_rows:
            self.words.clear_rows()
            self.body.setCurrentWidget(self.empty_words)
            return
        self.words.show_words(
            self._word_rows,
            self._learner,
            source=self.model.source,
            revision=self._words_revision,
            show_key=self._local_keys.line_key_label(LineKey.SHOW_IN_TRANSCRIPT),
        )
        self.body.setCurrentWidget(self.words)

    def _word_save_changed(self) -> None:
        self._words_revision = -1
        self._saved_words_dirty = True
        self.refresh()

    def _reveal_word_row(self, _widget: object) -> None:
        self._word_walk = None
        self._reveal_word(0)

    def _reveal_word(self, step: int) -> None:
        if self._word_walk is None:
            row = self.words.currentRow()
            if row < 0 or row >= len(self._word_rows):
                return
            self._word_walk = self._word_rows[row]
            self._word_index = -1 if step < 0 else 0
            self._return_to = ("words", None, row)
        else:
            self._word_index += step
        lines = self._word_walk.lines
        if not lines:
            return
        self._word_index %= len(lines)
        self._show_line(lines[self._word_index])

    def _refresh_saved_words(self) -> None:
        self._saved_words_dirty = False
        saved = self._words.saved(self.model)
        self.saved_word_count_changed.emit(len(saved))
        if self.model.source is not None:
            saved = [
                (word, line) for word, line in saved if line.source == self.model.source
            ]
        self._saved_word_items = saved

    def _empty_saved_text(self) -> str:
        key = self._local_keys.line_key_label(LineKey.SAVE)
        if key:
            return _tr(
                "Nothing saved yet - press {key} on a caption to save it."
            ).format(key=key)
        return _tr("Nothing saved yet - click Save on a caption to save it.")

    def shutdown(self) -> None:
        """Stop timers and break widget callbacks before deletion."""
        self._recording_poll.stop()
        self._recording_sources = ()
        self._clear_recording()
        self._refresh.stop()
        self._saved_karaoke.stop()
        self.use_line_speaker(None)
        if self.canvas.editing is not None:
            self.canvas.editing.close_editor()
            self.canvas.editing.persist = None
        self.canvas.line_for = lambda _key: None
        self.canvas.sentence_vocabulary = None
        self.saved_view.clear_cards()
        self.words.shutdown()

    def _copy_saved_line(self, line: Line) -> None:
        self._copy_line(line.key, "both")

    def _edit_saved_line(
        self, line: Line, original: str, translation: str, fix_transcript: bool
    ) -> None:
        if self.canvas.editing is not None:
            self.canvas.editing.commit_saved(
                line, original, translation, fix_transcript=fix_transcript
            )
            return
        occ = self.canvas._saved_occurrences.get(saved_key(line))
        if occ is not None:
            vocab, sentence_id = occ
            vocab.edit_sentence(sentence_id, original, translation)
            self.refresh()

    def _restore_saved_line(self, line: Line) -> None:
        if self.canvas.editing is not None:
            self.canvas.editing.commit_saved(line, "", "", restore=True)

    def use_line_speaker(
        self, speaker: LineSpeaker | None, reading: SelectionReading | None = None
    ) -> None:
        if self.canvas.line_speaker is not speaker:
            self._stop_listen()
        if self.canvas.say_it is not reading:
            if self.canvas.say_it is not None:
                self.canvas.say_it.changed.disconnect(self._reading_changed)
            self.canvas.use_say_it(reading)
            if reading is not None:
                reading.changed.connect(self._reading_changed)
        self.canvas.use_line_speaker(speaker)
        self._saved_karaoke.bind(speaker, self._sync_saved_play_states)
        self._sync_saved_play_states()

    def _reading_changed(self) -> None:
        reading = self.canvas.say_it
        if reading is not None and reading.reading is not None:
            LineSpeaker.release_owner(reading.reader)

    def _saved_play_state(self, line: Line) -> tuple[bool, bool]:
        return self.canvas._listening(line), self.canvas._has_recording(line)

    def _sync_saved_play_states(self) -> None:
        self.saved_view.sync_play_states(
            self._saved_play_state, self._local_keys.line_key_label(LineKey.LISTEN)
        )

    def _listen_by_key(self) -> bool:
        if self._tab == "saved" and (selected := self._saved_selection()) is not None:
            return self._play_saved_line(selected)
        if self._tab != "transcript":
            return False
        key = (
            self.canvas.hovered_line
            if self.canvas.hovered_line is not None
            else self.canvas.focused_line
        )
        target = next((ln for ln in self.model.all_lines if ln.key == key), None)
        return target is not None and self.canvas.listen_line(target)

    def _play_saved_line(self, line: Line) -> bool:
        played = self.canvas.listen_line(line)
        self._sync_saved_play_states()
        return played

    def _render_saved_cards(self) -> None:
        keys = SavedCardKeys(
            show=self._local_keys.line_key_label(LineKey.SHOW_IN_TRANSCRIPT),
            edit=self._local_keys.line_key_label(LineKey.EDIT),
            copy=self._local_keys.line_key_label(LineKey.COPY),
            save=self._local_keys.line_key_label(LineKey.SAVE),
            play=self._local_keys.line_key_label(LineKey.LISTEN),
        )
        self.saved_view.show_items(
            model=self.model,
            saved_lines=self._saved_lines(),
            saved_words=self._saved_word_items,
            occurrences=self.canvas._saved_occurrences,
            you=self._you,
            keys=keys,
            empty_text=self._empty_saved_text(),
            selected_line=self._selected,
            selected_word=self._selected_word_entry,
            play_state=self._saved_play_state,
            can_play=self.canvas.line_speaker is not None
            or self.canvas.recorded_listen is not None,
        )
        self.body.setCurrentWidget(self.saved_view)

    def _saved_card_selected(self, card: SavedCard) -> None:
        if card.saved_word is not None:
            self._selected_word_entry = card.saved_word.entry_id
            self._selected = None
            self.canvas.focused_line = card.line.key
        else:
            self._selected_word_entry = None
            self._selected = card.line.key
            self.canvas.focused_line = card.line.key
        self.saved_view.highlight(self._selected, self._selected_word_entry)
        self._sync_controls()

    def _unsave_line(self, line: Line) -> None:
        self.canvas.save_line(line)
        self.refresh()
