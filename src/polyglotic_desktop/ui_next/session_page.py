"""A kept session's transcript and its learner-written details."""

from __future__ import annotations

from bisect import bisect_right
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, datetime
from math import ceil
from pathlib import Path

import shiboken6
from PySide6.QtCore import (
    QEvent,
    QObject,
    QSignalBlocker,
    Qt,
    QTimer,
    QTimeZone,
    Signal,
)
from PySide6.QtGui import (
    QCloseEvent,
    QColor,
    QHideEvent,
    QKeyEvent,
    QKeySequence,
    QResizeEvent,
    QShortcut,
    QShowEvent,
    QStandardItem,
    QWheelEvent,
)
from PySide6.QtWidgets import (
    QAbstractButton,
    QApplication,
    QBoxLayout,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from polyglotic_desktop.app.session_recall import session_recall
from polyglotic_desktop.app.transcript_player import current_word
from polyglotic_desktop.core.learning.saved_words import SavedWord
from polyglotic_desktop.core.learning.sentences import SavedSentence, SentencePart
from polyglotic_desktop.core.learning.vocabulary import (
    Changed,
    Vocabulary,
    VocabularyChanged,
)
from polyglotic_desktop.core.listening.window_actions import WindowAction
from polyglotic_desktop.core.shared import LearningEvent
from polyglotic_desktop.ports.history import (
    LineRef,
    SessionHeader,
    SessionIndex,
    SessionLine,
)
from polyglotic_desktop.ui_next import style
from polyglotic_desktop.ui_next.archive_canvas import ArchiveList
from polyglotic_desktop.ui_next.archive_presentation import (
    EDITED_COPY_ROLE,
    PLAYING_LINE_ROLE,
    PLAYING_WORD_ROLE,
    ArchivePresentation,
    _timed_line,
    archive_line_text,
    display_source_name,
    session_header_parts,
    session_header_summary,
)
from polyglotic_desktop.ui_next.copying import TYPING
from polyglotic_desktop.ui_next.glyphs import Glyph
from polyglotic_desktop.ui_next.history_groups import GroupTranscript
from polyglotic_desktop.ui_next.line_actions import (
    LocalKeys,
    bind_window_keys,
    edited_mark,
    key_tooltip,
)
from polyglotic_desktop.ui_next.line_karaoke import LineSpeaker
from polyglotic_desktop.ui_next.lookup_card import LookupCard
from polyglotic_desktop.ui_next.save_folder import SaveFolder
from polyglotic_desktop.ui_next.save_strip import SaveStripWidget
from polyglotic_desktop.ui_next.selection_reading import SelectionReading
from polyglotic_desktop.ui_next.session_chrome import (
    SessionClock,
    SessionHeaderBar,
    SessionLineEditor,
    SessionToolbar,
    build_more_menu,
    confirm_delete_session,
    saved_mark_entries,
    write_session_transcript,
)
from polyglotic_desktop.ui_next.session_playback import SessionPlayback
from polyglotic_desktop.ui_next.session_review_panel import (
    REVIEW_COLUMN_MIN_WIDTH,
    SessionReviewDrawer,
    SessionReviewPanel,
)
from polyglotic_desktop.ui_next.session_words import (
    SessionWordRow,
    fill_session_words,
)
from polyglotic_desktop.ui_next.transcript_window import (
    TranscriptColors,
    TranscriptShell,
)
from polyglotic_desktop.ui_next.views.caption_window import CaptionLook
from polyglotic_desktop.ui_next.views.captions import Line
from polyglotic_desktop.ui_next.views.history_tiles import SESSION_OPEN_WIDTH
from polyglotic_desktop.ui_next.views.lookup import Learner
from polyglotic_desktop.ui_next.word_links_control import (
    WordLinksToggle,
    word_links_button,
)


def _tr(text: str) -> str:
    return QApplication.translate("SessionPage", text)


def _trn(text: str, n: int) -> str:
    return QApplication.translate("SessionPage", text, None, n)


def _detach_vocabs(
    vocabs: list[Vocabulary],
    listener: Callable[[LearningEvent | VocabularyChanged], None],
) -> None:
    for vocab in tuple(vocabs):
        vocab.unsubscribe(listener)
    vocabs.clear()


def _as_heard_only_match(row: SessionLine, query: str) -> bool:
    """True when ``query`` matches an edited row only in its as-heard text."""
    if not row.has_edit or not query:
        return False
    needle = query.casefold()
    in_heard = needle in row.original.casefold() or needle in row.translation.casefold()
    fixed_original = row.edited_original or row.edited or row.original
    in_fixed = (
        needle in fixed_original.casefold()
        or needle in row.corrected_translation.casefold()
    )
    return in_heard and not in_fixed


class SessionPage(TranscriptShell):
    """A kept transcript.

    The archive remains the authority for the heard text.  Corrections are
    rendered from the archive side table. The saved sentence has its own
    stable identity in Learning and retains the original caption parts.
    """

    back_wanted = Signal()
    closed = Signal()
    links_wanted = Signal(bool)
    pop_out_wanted = Signal()
    line_edited = Signal(object, object)
    WINDOW_LINES = 4000
    LAYOUT_BATCH = 32

    def __init__(
        self,
        archive: SessionIndex,
        header: SessionHeader,
        *,
        at_line: int | None = None,
        group: GroupTranscript | None = None,
        playback_session_id: str | None = None,
        saved_lines: Callable[[str], Sequence[int]] | None = None,
        saved_sentences: Sequence[SavedSentence] = (),
        saved_sentences_for: Callable[[str], Sequence[SavedSentence]] | None = None,
        new_words: Sequence[SavedWord] = (),
        open_saved: bool = False,
        review_seen: bool = False,
        now: datetime | Callable[[], datetime] | None = None,
        zone: QTimeZone | None = None,
        owner: QWidget | None = None,
        as_window: bool = True,
        session_state: str | None = None,
        playback: SessionPlayback | None = None,
        playback_for: Callable[[str], SessionPlayback | None] | None = None,
        delete_session: Callable[[], None] | None = None,
        save_folder: SaveFolder | None = None,
        look: CaptionLook | None = None,
        learner: Learner | None = None,
        card: LookupCard | None = None,
        say_it: SelectionReading | None = None,
        line_speaker: LineSpeaker | None = None,
        local_keys: LocalKeys | None = None,
    ) -> None:
        title = QApplication.translate("TranscriptWindow", "{app} - Transcript")
        app_title = header.title or display_source_name(
            header.source_id, app_category=header.app_category
        )
        super().__init__(title.format(app=app_title), owner=owner, as_window=as_window)
        self._local_keys = local_keys or LocalKeys()
        self.setAttribute(
            Qt.WidgetAttribute.WA_DeleteOnClose, as_window and owner is not None
        )
        self.back_wanted.connect(self.close)
        if as_window:
            self._apply_window_size(owner)
        self.archive, self.header = archive, header
        self._group = group
        self._reader = group or archive
        self._playback_session_id = playback_session_id or header.id
        self._playback_for = playback_for
        self._delete_session_cb = delete_session
        self._learner = learner
        self._subscribed_vocabs: list[Vocabulary] = []
        self._fallback_new_words = tuple(new_words)
        self._new_words_loaded = False
        self._new_words_sort = "count"
        self._new_word_rows: list[SessionWordRow] = []
        self._editing_line: SessionLine | None = None
        self._editing_sentence: tuple[Vocabulary, SavedSentence] | None = None
        self._editor_widgets: tuple[QObject, ...] = ()
        self._clock = now or (lambda: datetime.now(UTC))
        self._zone = zone or QTimeZone.systemTimeZone()
        self._time = SessionClock(self._zone)
        self._line_prefixes: list[str] = []
        self._playing_line: int | None = None
        self._playing_at: int | None = None
        self._navigating_line = False
        self._center_line_on_show = False
        self._links = WordLinksToggle(look)
        self._has_timed_playback = playback_for is not None or (
            playback is not None and playback.has_history_timing
        )
        self._presentation = self._make_presentation(look) if look is not None else None
        anchored = self._window_at(at_line) if at_line is not None else None
        lines, previous_at = anchored or (
            self._reader.lines_after(header.id, None, limit=self.WINDOW_LINES),
            None,
        )
        self._saved_lines = saved_lines
        self._saved_sentences_for = saved_sentences_for
        self._sentences = {sentence.id: sentence for sentence in saved_sentences}
        self._save_folder = save_folder or SaveFolder()
        self._playback_connected = False
        self._recorded_coverage: dict[str, tuple[tuple[float, float], ...]] = {}

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        self.playback: SessionPlayback | None = None

        # --- 1. Header -------------------------------------------------------
        status_text, detail_chips = self._session_details(header, has_lines=bool(lines))
        header_bar = SessionHeaderBar(
            header.title,
            status_text,
            chips=detail_chips,
            audio_kept=playback is not None,
            session_state=session_state,
            can_export=bool(lines),
            on_back=self.back_wanted.emit,
            on_export=self.save_as,
            on_more=self._open_more_menu,
            on_rename=self._rename,
            on_pop_out=self.pop_out_wanted.emit if not as_window else None,
            parent=self,
        )
        layout.addWidget(header_bar)
        self._header_bar = header_bar
        self.navigation = header_bar.navigation
        self.back = header_bar.back
        self.pop_out_button = header_bar.pop_out_button
        self.save_button = header_bar.save_button
        self.more_button = header_bar.more_button
        self.title = header_bar.title
        self.edit_title_button = header_bar.edit_title_button
        self.status = header_bar.status

        # --- 2. Pinned player slot (hidden when there is no recording) -------
        self._player_host = QWidget(self)
        self._player_host.setObjectName("session_page.player_slot")
        self._player_layout = QVBoxLayout(self._player_host)
        self._player_layout.setContentsMargins(0, 0, 0, 0)
        self._player_layout.setSpacing(0)
        self._player_host.hide()
        layout.addWidget(self._player_host)

        # --- 2b. Narrow-mode tabs below player (shown < REVIEW_COLUMN_MIN_WIDTH)
        self._narrow_tabs = QWidget(self)
        self._narrow_tabs.setObjectName("session_page.narrow_tabs")
        narrow_row = QHBoxLayout(self._narrow_tabs)
        narrow_row.setContentsMargins(16, 4, 16, 4)
        narrow_row.setSpacing(8)
        narrow_seg, self.narrow_transcript_tab, self.narrow_review_tab = (
            self._transcript_tabs(self._show_tab)
        )
        self.narrow_transcript_tab.setObjectName("session_page.tab_transcript")
        self.narrow_review_tab.setObjectName("session_page.tab_review")
        narrow_row.addWidget(narrow_seg)
        narrow_row.addStretch(1)
        self._narrow_tabs.hide()
        layout.addWidget(self._narrow_tabs)

        # --- 3. Body: Transcript + Responsive Review -------------------------
        self._review = QWidget(self)
        self._review_layout = QBoxLayout(QBoxLayout.Direction.TopToBottom, self._review)
        self._review_layout.setContentsMargins(0, 0, 0, 0)
        self._review_layout.setSpacing(0)
        layout.addWidget(self._review, 1)

        self._transcript_pane = QWidget(self._review)
        transcript_layout = QVBoxLayout(self._transcript_pane)
        transcript_layout.setContentsMargins(0, 0, 0, 0)
        transcript_layout.setSpacing(0)

        tabs, self.transcript_tab, self.saved_tab = self._transcript_tabs(
            self._show_tab
        )
        self._toolbar_tabs = tabs
        self.links_button = word_links_button(self, "session_page.links")
        self.links_button.setChecked(self._links.is_on)
        self.links_button.clicked.connect(self._toggle_links)
        toolbar = SessionToolbar(
            tabs,
            self.links_button,
            group=group,
            on_select_source=self._select_source,
            parent=self._transcript_pane,
        )
        self._source_colors = toolbar.source_colors
        if toolbar.all_sources is not None:
            self.all_sources = toolbar.all_sources
        self.source_buttons = getattr(toolbar, "source_buttons", {})
        self.find_box = toolbar.find_box
        transcript_layout.addWidget(toolbar)

        self.count = QLabel(self._transcript_pane)
        self.count.setObjectName("session_page.find_count")
        self.count.setProperty("foot", True)
        self.count.setContentsMargins(16, 4, 16, 0)
        self.count.hide()
        transcript_layout.addWidget(self.count)

        self.save_strip: SaveStripWidget | None = None
        self.transcript = ArchiveList(
            self._presentation_row,
            self._source_label,
            self._presentation,
            learner,
            look,
            self._local_datetime,
            grouped=group is not None,
            source_color=self._source_color,
        )
        self.transcript.colors = TranscriptColors.of(self.theme)
        self.transcript.card = card
        self.transcript.use_say_it(say_it)
        if learner is not None:
            from polyglotic_desktop.ui_next.save_strip_hosts import (
                open_session_page_strip,
            )

            self.transcript.on_save_strip = lambda line: open_session_page_strip(
                self, line_key=line.key
            )
            self.transcript.on_drag_select = lambda a, b, c, d: open_session_page_strip(
                self, char_selection=(a, b, c, d)
            )
            self.transcript.sentence_vocabulary = lambda language, save: save(
                learner.of(language).vocabulary
            )
            learners: Sequence[Learner] = tuple(getattr(learner, "every", (learner,)))
            seen_v: set[int] = set()
            for each in learners:
                vocab = each.vocabulary
                if id(vocab) not in seen_v:
                    seen_v.add(id(vocab))
                    vocab.subscribe(self._on_vocabulary_changed)
                    self._subscribed_vocabs.append(vocab)
            if self._subscribed_vocabs:
                vocabs = self._subscribed_vocabs
                listener = self._on_vocabulary_changed
                self.destroyed.connect(
                    lambda *_args, _v=vocabs, _fn=listener: _detach_vocabs(_v, _fn)
                )
        self.transcript.use_line_speaker(line_speaker)
        self.transcript.copy_wanted.connect(self._copy_line)
        self.transcript.saved_changed.connect(self.refresh_saved_marks)
        self.transcript.line_for = lambda key: self._ref_for_number(int(str(key)))
        self.transcript.line_marker = self._line_marker
        self.transcript.marker_action = self._marker_action
        self.transcript.line_editor = self._edit_line_by_number
        self.transcript.setAccessibleName(_tr("Transcript"))
        transcript_layout.addWidget(self.transcript, 1)

        self._marks = self._reader.marks(header.id)
        self._saved_sentence_lines = tuple(
            number
            for sentence in saved_sentences
            if (number := self._sentence_number(sentence)) is not None
        )
        numbers = self._saved_numbers()
        self._marked_lines = tuple(dict.fromkeys(numbers))
        self._showing_heard: set[int] = set()
        self._replace_window(
            lines, previous_at=previous_at, anchored=anchored is not None
        )

        # Inline line editor (hidden until Edit is clicked).
        self.editor = SessionLineEditor(
            on_save=self._save_edit,
            on_cancel=self._cancel_edit,
            on_restore=self._restore_edit,
            parent=self._transcript_pane,
        )
        self.editor_original = self.editor.original
        self.editor_translation = self.editor.translation
        self.as_heard = self.editor.as_heard
        self.fix_transcript = self.editor.fix_transcript
        self.save_edit = self.editor.save_button
        self.cancel_edit = self.editor.cancel_button
        self.restore_edit = self.editor.restore_button
        self._editor_widgets = (
            self.editor,
            self.editor_original,
            self.editor_translation,
            self.fix_transcript,
        )
        for target in self._editor_widgets:
            target.installEventFilter(self)
        transcript_layout.addWidget(self.editor)
        self._save_strip_host = QWidget(self._transcript_pane)
        self._save_strip_slot = QVBoxLayout(self._save_strip_host)
        self._save_strip_slot.setContentsMargins(16, 4, 16, 4)
        self._save_strip_slot.setSpacing(0)
        self._save_strip_host.hide()
        transcript_layout.addWidget(self._save_strip_host)

        self._line_actions_bar = QWidget(self._transcript_pane)
        self._line_actions_bar.setObjectName("session_page.line_actions_bar")
        line_actions = QHBoxLayout(self._line_actions_bar)
        line_actions.setContentsMargins(16, 8, 16, 8)
        line_actions.setSpacing(8)
        self.show_as_heard = QPushButton(_tr("View original"), self._line_actions_bar)
        self.show_as_heard.setObjectName("session_page.view_original")
        self.adjust_line = QPushButton(_tr("Adjust"), self._line_actions_bar)
        self.adjust_line.setObjectName("session_page.adjust_saved")
        for btn in (self.show_as_heard, self.adjust_line):
            btn.setProperty("kind", "quiet")
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setEnabled(False)
            btn.hide()
            line_actions.addWidget(btn)
        line_actions.addStretch(1)
        self._line_actions_bar.hide()
        transcript_layout.addWidget(self._line_actions_bar)

        self.transcript.selection.currentChanged.connect(
            lambda index: self._selected(index.row())
        )
        self.transcript.edge_reached.connect(self._load_adjacent_at_edge)
        self.transcript.installEventFilter(self)
        self.show_as_heard.clicked.connect(self._toggle_heard)
        self.adjust_line.clicked.connect(self._adjust_current_line)

        # --- 4. Responsive Review drawer / right-hand column -----------------
        self._saved_rail = SessionReviewPanel(
            recall_loader=lambda: session_recall(self._reader, header.id),
            initial_notes=header.notes,
            initial_key_words=header.key_words,
            on_notes_changed=lambda text: archive.update_session(header.id, notes=text),
            on_key_words_changed=lambda words: archive.update_session(
                header.id, key_words=words
            ),
            on_sort_new_words=self._resort_new_words,
        )
        self._review_drawer = SessionReviewDrawer(self._saved_rail, parent=self._review)

        self.quick_recall = self._saved_rail.quick_recall
        self.quick_recall.line_wanted.connect(self.open_at_line)
        self.saved = self._saved_rail.saved
        self.new_words = self._saved_rail.new_words
        self.saved.installEventFilter(self)
        self.new_words.installEventFilter(self)
        self.notes = self._saved_rail.notes
        self.key_words = self._saved_rail.key_words

        self._saved_cards: dict[str, QListWidgetItem] = {}
        self._saved_from_marks = not saved_sentences
        if saved_sentences:
            for sentence in saved_sentences:
                self._add_saved(
                    self._two_line(sentence.original, sentence.translation),
                    self._sentence_number(sentence),
                    sentence.id,
                )
        else:
            for text, line_number, sentence_id in saved_mark_entries(
                self._marks,
                self._reader,
                header.id,
                self._lines,
                self._indexes_by_number,
                fallback_words=self._fallback_new_words,
                learner=self._learner,
                edited_mark_text=edited_mark(),
            ):
                self._add_saved(text, line_number, sentence_id)
        self.saved.itemActivated.connect(self._open_saved)
        self._saved_rail.sync_saved_visibility()
        self.saved_tab.setText(self._saved_tab_text(self.saved.count()))

        self._saved_open = bool(
            open_saved or (not review_seen and self.saved.count() > 0)
        )
        self._words_timer = QTimer(self)
        self._words_timer.setSingleShot(True)
        self._words_timer.timeout.connect(self._ensure_new_words)

        # Populate new words immediately when Review is visible (wide or open)
        # or only cheap fallback words exist; otherwise stay lazy for 4,000-line open.
        if (
            self._saved_open
            or self._split_review()
            or (self._learner is None and self._fallback_new_words)
        ):
            self._ensure_new_words()

        self._review_layout.addWidget(self._review_drawer)
        self._review_layout.addWidget(self._transcript_pane, 1)
        self._arrange_review()

        self.find_box.textChanged.connect(self._find)
        self.find_box.returnPressed.connect(self._find_next)
        QShortcut(QKeySequence("["), self, lambda: self.step_saved(-1))
        QShortcut(QKeySequence("]"), self, lambda: self.step_saved(1))
        QShortcut(QKeySequence("Ctrl+["), self, self.jump_previous_caption)
        QShortcut(QKeySequence("Ctrl+]"), self, self.jump_next_caption)
        self._sync_window_tooltips()
        self._local_keys.watch(self, self._sync_window_tooltips)
        handlers = {
            WindowAction.FIND: self._show_find,
            WindowAction.BACK: self.back_wanted.emit,
            WindowAction.RENAME: self._focus_title,
        }
        bind_window_keys(self, self._local_keys, handlers)
        self._find_query = ""
        self._find_count = 0
        self._found_key: int | None = None
        target_line = (
            at_line
            if at_line is not None
            else min(self._marked_lines)
            if open_saved and self._marked_lines
            else None
        )
        if target_line is not None:
            self.open_at_line(target_line)
        if playback is not None:
            self._attach_playback(playback)
        elif playback_for is not None:
            self._connect_recorded_playback()

    def _apply_window_size(self, owner: QWidget | None = None) -> None:
        screen = (
            owner.screen() if owner is not None else None
        ) or QApplication.primaryScreen()
        avail = screen.availableGeometry() if screen is not None else None
        wanted_w = SESSION_OPEN_WIDTH.value
        wanted_h = max(620, min(900, round(620 * style.text_scale() / 1.3)))
        if avail is not None:
            wanted_w = min(wanted_w, avail.width())
            wanted_h = min(wanted_h, avail.height())
        self.resize(wanted_w, wanted_h)

    def pop_out(self) -> None:
        """Detach an embedded session view into its own standalone window."""
        if not self.isWindow():
            owner = self.window()
            self.setParent(None, Qt.WindowType.Window)
            self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
            self._apply_window_size(owner)
            self.pop_out_button.hide()
            self.show()
            self.raise_()
            self.activateWindow()

    def set_session_state(self, state: str | None) -> None:
        """Update the Live / Ended badge in the session header."""
        self.status.set_session_state(state)

    def mark_ended(self) -> None:
        """Mark an open live session view as Ended without closing it."""
        self.set_session_state("ended")

    def toggle_playback(self) -> bool:
        """Toggle play/pause when a player is visible (Space shortcut)."""
        if self.playback is None or not self.playback.isVisible():
            return False
        return self.playback.toggle_playback()

    def _detach_vocabulary(self) -> None:
        _detach_vocabs(self._subscribed_vocabs, self._on_vocabulary_changed)

    def _on_vocabulary_changed(self, event: LearningEvent | VocabularyChanged) -> None:
        if (
            not shiboken6.isValid(self)
            or not shiboken6.isValid(self.transcript)
            or not shiboken6.isValid(self.saved)
            or not shiboken6.isValid(self.new_words)
        ):
            self._detach_vocabulary()
            return
        if isinstance(event, VocabularyChanged):
            self.transcript.learning_changed(event.what.value)
            if event.what is Changed.SENTENCES:
                self.refresh_saved_marks()
            for row in self._new_word_rows:
                row.sync()
            self._sync_review_counts()

    def _sync_window_tooltips(self) -> None:
        key = self._local_keys.window_key_label(WindowAction.BACK)
        self.back.setToolTip(key_tooltip(self.back.text(), key))
        self._header_bar.set_rename_key(
            self._local_keys.window_key_label(WindowAction.RENAME)
        )

    def set_theme(self, theme: style.Theme) -> None:
        """Apply a Light or Dark window theme to the session header, chrome, and canvas."""
        self.apply_theme(theme)
        self.transcript.colors = TranscriptColors.of(theme)
        self._header_bar.refresh_theme()
        self.transcript.update()

    def _focus_title(self) -> None:
        self.title.setFocus(Qt.FocusReason.ShortcutFocusReason)
        self.title.selectAll()

    def more_menu(self) -> QMenu:
        """Build the header overflow menu with Delete audio (size) and Delete session."""
        playback = self.playback
        return build_more_menu(
            self,
            can_delete_audio=playback is not None and playback.can_delete_audio,
            encoded_bytes=playback.encoded_bytes if playback is not None else None,
            on_delete_audio=playback.confirm_delete_audio
            if playback is not None
            else None,
            on_delete_session=self._delete_session,
        )

    def _open_more_menu(self) -> None:
        menu = self.more_menu()
        try:
            menu.exec(
                self.more_button.mapToGlobal(self.more_button.rect().bottomLeft())
            )
        finally:
            menu.deleteLater()

    def _delete_session(self) -> None:
        if self._delete_session_cb is not None:
            self._delete_session_cb()
            return
        if not confirm_delete_session(self):
            return
        ids = self._group.members if self._group is not None else (self.header.id,)
        for session_id in ids:
            self.archive.delete_session_for_undo(session_id)
        self.close()

    def _connect_recorded_playback(self) -> None:
        self.transcript.recorded_listen = self._listen_recorded_line
        self.transcript.has_recorded_line = self._has_recorded_line
        if not self._playback_connected:
            self.transcript.line_clicked.connect(self._on_transcript_line_clicked)
            self._playback_connected = True

    def _listen_recorded_line(self, line: Line) -> bool:
        index = self._indexes_by_number.get(line.key)
        by_you = index is not None and self._lines[index].by_you
        speaker = self.transcript.line_speaker
        if (
            by_you
            and speaker is not None
            and speaker.recording_resolver is not None
            and speaker.play_recording is not None
        ):
            if self.playback is not None and self.playback._stop is not None:
                self.playback.stop()
            return False
        return self._toggle_recorded_line(line.key)

    def _on_transcript_line_clicked(self, number: int) -> None:
        if getattr(self.transcript, "_last_click_was_word", False):
            return
        self.play_recorded_line(number)

    def _disconnect_recorded_playback(self) -> None:
        self.transcript.recorded_listen = None
        self.transcript.has_recorded_line = None
        if self._playback_connected:
            self.transcript.line_clicked.disconnect(self._on_transcript_line_clicked)
            self._playback_connected = False

    def _attach_playback(self, playback: SessionPlayback) -> None:
        self.playback = playback
        self._player_layout.addWidget(playback)
        self._player_host.show()
        playback.show()
        self.status.set_audio_kept(True)
        playback.set_caption_ranges([(s, e) for s, _, e in self._timed_lines])
        self._sync_playback_saved_markers()
        playback.playing_position.connect(self._follow_playback)
        playback.audio_deleted.connect(self._on_audio_deleted)
        self._connect_recorded_playback()
        self._arrange_review()

    def _on_audio_deleted(self, success: bool) -> None:
        if not success:
            return
        if self.playback is not None:
            self._player_layout.removeWidget(self.playback)
            self.playback = None
        self._player_host.hide()
        self.status.set_audio_kept(False)
        self._recorded_coverage.clear()
        if self._playback_for is None:
            self._disconnect_recorded_playback()
        self._arrange_review()

    def jump_previous_caption(self) -> bool:
        """Jump playback to the start of the previous caption line."""
        if self.playback is None or not self.playback.isVisible():
            return False
        return self.playback.jump_previous_caption()

    def jump_next_caption(self) -> bool:
        """Jump playback to the start of the next caption line."""
        if self.playback is None or not self.playback.isVisible():
            return False
        return self.playback.jump_next_caption()

    def _make_presentation(self, look: CaptionLook) -> ArchivePresentation | None:
        presentation = ArchivePresentation(
            look,
            self._learner,
            TranscriptColors.of(self.theme),
            timed_playback=self._has_timed_playback,
        )
        if not (
            presentation.has_links
            or presentation.read_languages
            or presentation.timed_playback
        ):
            return None
        return presentation

    def _toggle_links(self, on: bool) -> None:
        updated = self._links.toggle(bool(on))
        self.follow_look(updated)
        self.links_wanted.emit(bool(on))

    def follow_look(self, look: CaptionLook) -> None:
        """Follow the caption setting for word links, readings, and tone."""
        self._links.sync(look)
        with QSignalBlocker(self.links_button):
            self.links_button.setChecked(self._links.is_on)
        self._presentation = self._make_presentation(look)
        self.transcript.set_presentation(self._presentation, look)
        self.transcript.colors = TranscriptColors.of(self.theme)

    def hideEvent(self, event: QHideEvent) -> None:
        self.close_save_strip()
        super().hideEvent(event)

    def closeEvent(self, event: QCloseEvent) -> None:
        self.close_save_strip()
        # Finish keyboard edits before the archive owner can close the store.
        if self.title.isModified():
            self.title.setModified(False)
            self.title.editingFinished.emit()
        if self.key_words.isModified():
            self.key_words._commit_input()
        self._detach_vocabulary()
        if shiboken6.isValid(self.transcript):
            self.transcript.use_say_it(None)
        super().closeEvent(event)
        if event.isAccepted():
            if self.playback is not None:
                self.playback.stop()
            self.closed.emit()

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        self._arrange_review()

    def showEvent(self, event: QShowEvent) -> None:
        super().showEvent(event)
        self._arrange_review()
        if self._split_review() or self._saved_open:
            QTimer.singleShot(0, self, self._ensure_new_words)
        if self._center_line_on_show:
            self._center_line_on_show = False
            if (item := self.transcript.currentItem()) is not None:
                with self._line_navigation():
                    self.transcript.scrollToItem(
                        item, QListWidget.ScrollHint.PositionAtCenter
                    )

    def _split_review(self) -> bool:
        return self.width() >= REVIEW_COLUMN_MIN_WIDTH.value

    def _ensure_new_words(self) -> None:
        """Populate New words lazily so 4,000-line first paint stays within budget."""
        if self._new_words_loaded:
            return
        self._new_words_loaded = True
        self._new_word_rows = fill_session_words(
            self.new_words,
            self._reader,
            self.header,
            self._lines,
            complete=self._window_complete,
            window_limit=self.WINDOW_LINES,
            learner=self._learner,
            fallback=self._fallback_new_words,
            line_ref=lambda n: (
                (ref := self._ref_for_number(n)).session_id,
                ref.line_number,
            ),
            on_open=self.open_at_line,
            sort_by=self._new_words_sort,
            on_changed=self._sync_review_counts,
        )
        self._saved_rail.sync_new_words_visibility()
        self._sync_review_counts()

    def _resort_new_words(self, mode: str) -> None:
        self._new_words_sort = mode
        self._new_words_loaded = False
        self._ensure_new_words()

    def _show_tab(self, saved: bool) -> None:
        self._saved_open = saved
        if saved:
            self._ensure_new_words()
        self._arrange_review()

    def _sync_review_counts(self) -> None:
        saved_count = self.saved.count()
        words_count = self.new_words.count() if self._new_words_loaded else 0
        self._saved_rail.set_stats(
            saved=saved_count,
            new_words=words_count,
            lines=len(self._lines),
        )
        total = saved_count + words_count
        self.narrow_review_tab.setText(
            _tr("Review ({count})").format(count=total) if total else _tr("Review")
        )

    def _arrange_review(self) -> None:
        column = self._split_review()
        self._narrow_tabs.setVisible(not column)
        self._toolbar_tabs.setVisible(column)
        self.narrow_transcript_tab.setChecked(not self._saved_open)
        self.narrow_review_tab.setChecked(self._saved_open)
        self.transcript_tab.setChecked(column or not self._saved_open)
        self.saved_tab.setChecked(self._saved_open)
        self._sync_review_counts()
        if (
            (column or self._saved_open)
            and not self._new_words_loaded
            and self._learner is not None
            and not self._words_timer.isActive()
        ):
            self._words_timer.start(0)
        with (
            self._line_navigation(),
            QSignalBlocker(self.transcript.verticalScrollBar()),
        ):
            self._review_drawer.apply_layout(
                self._review_layout,
                self._transcript_pane,
                column=column,
                expanded=self._saved_open,
                host_width=self.width(),
                new_words_loaded=self._new_words_loaded,
            )
            current = self.transcript.currentItem()
            if current is not None and not self._transcript_pane.isHidden():
                self.transcript.scrollToItem(
                    current, QListWidget.ScrollHint.EnsureVisible
                )

    def _rename(self, title: str) -> None:
        ids = self._group.members if self._group is not None else (self.header.id,)
        for session_id in ids:
            self.archive.update_session(session_id, title=title)

    def _select_source(self, source: str | None) -> None:
        if self._group is None:
            return
        self._group.select_source(source)
        with self._line_navigation():
            self._replace_window(
                self._reader.lines_after(self.header.id, None, limit=self.WINDOW_LINES)
            )
            self.transcript.scrollToTop()
        self._find(self.find_box.text())

    def _sentence_number(self, sentence: SavedSentence) -> int | None:
        if (
            self._group is None
            or sentence.line_number is None
            or sentence.session_id is None
        ):
            return sentence.line_number
        return self._group.number(sentence.session_id, sentence.line_number)

    def _ref_for_number(self, number: int) -> LineRef:
        if self._group is not None:
            return self._group.ref(number)
        return LineRef(self.header.id, number)

    def save_as(self) -> bool:
        return self._save_document(self._save_folder, self._write_transcript, "*.txt")

    def _write_transcript(self, path: Path) -> None:
        """Export the entire archive, including lines outside the loaded page."""
        read = (
            self._group.all_lines_after
            if self._group is not None
            else self.archive.lines_after
        )
        write_session_transcript(
            path,
            self.header.id,
            lambda sid, after, limit: read(sid, after, limit=limit),
            self._local_datetime,
            window_lines=self.WINDOW_LINES,
        )

    def _add_saved(
        self, text: str, number: int | None, sentence_id: str | None = None
    ) -> None:
        item = self._saved_cards.get(sentence_id) if sentence_id is not None else None
        if item is None:
            item = QListWidgetItem(self.saved)
            if sentence_id is not None:
                self._saved_cards[sentence_id] = item
        item.setText(text)
        item.setData(Qt.ItemDataRole.UserRole, number)

    def _open_saved(self, item: QListWidgetItem) -> None:
        number = item.data(Qt.ItemDataRole.UserRole)
        if isinstance(number, int):
            self.open_at_line(number)

    def open_at_line(self, number: int) -> bool:
        """Select and tint an archive line without changing its durable identity."""
        if self._group is not None and not self._group.visible(number):
            self.all_sources.setChecked(True)
            self._select_source(None)
        with self._line_navigation():
            item = self._item_for_line(number)
            if item is None:
                return False
            item.setBackground(QColor("#fff1a8"))
            self.transcript.setCurrentItem(item)
            self.transcript.scrollToItem(item, QListWidget.ScrollHint.PositionAtCenter)
            if not self.transcript.isVisible():
                self._center_line_on_show = True
        return True

    def _item_for_line(self, number: int) -> QStandardItem | None:
        if number not in self._indexes_by_number:
            self._load_window(number)
        return self.transcript.item(self._indexes_by_number.get(number, -1))

    @contextmanager
    def _line_navigation(self) -> Iterator[None]:
        """Keep a programmatic scroll from paging past its destination."""
        self._navigating_line = True
        try:
            yield
        finally:
            self._navigating_line = False

    def _load_window(self, number: int) -> None:
        """Replace the visible bounded slice with one containing ``number``."""
        window = self._window_at(number)
        if window is not None:
            lines, previous_at = window
            self._replace_window(lines, previous_at=previous_at, anchored=True)
            self.transcript.doItemsLayout()

    def _window_at(self, number: int) -> tuple[list[SessionLine], str | None] | None:
        limit = min(self.WINDOW_LINES, self.LAYOUT_BATCH)
        before = limit // 2
        earlier = (
            self._reader.lines_before(self.header.id, number, limit=before)
            if before
            else []
        )
        later = self._reader.open_at(self.header.id, number, limit=limit - len(earlier))
        if not later or later[0].number != number:
            return None
        lines = earlier + later
        predecessor = self._reader.lines_before(
            self.header.id, lines[0].number, limit=1
        )
        return lines, predecessor[0].at if predecessor else None

    def _replace_window(
        self,
        lines: list[SessionLine],
        *,
        previous_at: str | None = None,
        anchored: bool = False,
    ) -> None:
        """Paint a bounded durable slice while preserving its line identities."""
        if self.save_strip is not None:
            self.close_save_strip()
        self._lines = lines
        capacity = (
            min(self.WINDOW_LINES, self.LAYOUT_BATCH) if anchored else self.WINDOW_LINES
        )
        self._window_complete = previous_at is None and len(lines) < capacity
        self._indexes_by_number = {row.number: i for i, row in enumerate(lines)}
        self._update_timings()
        marked = set(self._marked_lines)
        self.transcript.rows.clear()
        items = []
        for text, row in zip(self._line_texts(previous_at), lines, strict=True):
            item = QStandardItem(text)
            items.append(item)
            item.setData(row.number, Qt.ItemDataRole.UserRole)
            if row.number in marked:
                item.setData(True, Qt.ItemDataRole.UserRole + 1)
            if row.number == self._playing_line:
                item.setData(True, PLAYING_LINE_ROLE)
                self._set_playing_word(item, row.number)
            if row.has_edit:
                item.setToolTip(_tr("Line as heard: {line}").format(line=row.original))
        self.transcript.rows.invisibleRootItem().appendRows(items)
        self.transcript.replace_page(self._indexes_by_number)
        self._register_bookmarks()

    def _register_bookmarks(self) -> None:
        if self._learner is None:
            return
        from polyglotic_desktop.ui_next.save_strip_hosts import archive_bookmarks

        self._bookmarked_rows = archive_bookmarks(self)
        for index, row in enumerate(self._lines):
            sentence = self._bookmarked_rows.get(self._ref_for_number(row.number))
            if sentence is not None:
                self.transcript.bookmark(row, sentence, self._learner)
            copy_edited = sentence is not None and sentence.edited and not row.has_edit
            item = self.transcript.item(index)
            if item is not None and bool(item.data(EDITED_COPY_ROLE)) != copy_edited:
                item.setData(copy_edited, EDITED_COPY_ROLE)
                self._paint_line(item, row.number)

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        """Handle editor keys, guarded E shortcut, and transcript edge paging."""
        if (
            watched in self._editor_widgets
            and isinstance(event, QKeyEvent)
            and event.type() == QEvent.Type.KeyPress
        ):
            if event.key() == Qt.Key.Key_Escape:
                self._cancel_edit()
                event.accept()
                return True
            if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                mods = event.modifiers() & ~Qt.KeyboardModifier.KeypadModifier
                if mods == Qt.KeyboardModifier.ControlModifier:
                    self._save_edit()
                    event.accept()
                    return True
            return super().eventFilter(watched, event)
        if watched is self.saved or watched is self.new_words:
            if isinstance(event, QKeyEvent) and event.type() == QEvent.Type.KeyPress:
                if self.playback is not None and self.playback.handle_arrow_key(event):
                    return True
                focused = QApplication.focusWidget()
                if (
                    event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter)
                    and (event.modifiers() & ~Qt.KeyboardModifier.KeypadModifier)
                    == Qt.KeyboardModifier.NoModifier
                    and not (
                        isinstance(focused, (TYPING, QAbstractButton))
                        and watched.isAncestorOf(focused)
                    )
                    and (item := watched.currentItem()) is not None
                    and bool(item.flags() & Qt.ItemFlag.ItemIsEnabled)
                ):
                    # Cocoa uses Return to edit a list item rather than
                    # activating it; emit itemActivated once on every OS.
                    watched.itemActivated.emit(item)
                    event.accept()
                    return True
                if (
                    event.key() == Qt.Key.Key_Space
                    and event.modifiers() == Qt.KeyboardModifier.NoModifier
                    and not event.isAutoRepeat()
                    and not isinstance(focused, (TYPING, QAbstractButton))
                    and self.toggle_playback()
                ):
                    event.accept()
                    return True
            return super().eventFilter(watched, event)
        if watched is not self.transcript or self._navigating_line:
            return super().eventFilter(watched, event)
        direction = 0
        if isinstance(event, QKeyEvent) and event.type() == QEvent.Type.KeyPress:
            if self.playback is not None and self.playback.handle_arrow_key(event):
                return True
            if (
                event.key() == Qt.Key.Key_Space
                and event.modifiers() == Qt.KeyboardModifier.NoModifier
                and not event.isAutoRepeat()
                and not isinstance(QApplication.focusWidget(), TYPING)
                and self.toggle_playback()
            ):
                event.accept()
                return True
            if (
                event.key() == Qt.Key.Key_E
                and event.modifiers() == Qt.KeyboardModifier.NoModifier
                and not isinstance(QApplication.focusWidget(), TYPING)
            ):
                self._open_editor()
                event.accept()
                return True
            if event.key() == Qt.Key.Key_End and self._lines:
                return self.open_at_line(self._lines[-1].number)
            if event.key() in (Qt.Key.Key_Up, Qt.Key.Key_PageUp):
                direction = -1
            elif event.key() in (Qt.Key.Key_Down, Qt.Key.Key_PageDown):
                direction = 1
        elif isinstance(event, QWheelEvent) and not (
            event.modifiers() & Qt.KeyboardModifier.ControlModifier
        ):
            delta = event.pixelDelta().y() or event.angleDelta().y()
            direction = (delta < 0) - (delta > 0)
        bar = self.transcript.verticalScrollBar()
        if direction < 0 and bar.value() == bar.minimum() and self._page_back():
            return True
        if direction > 0 and bar.value() == bar.maximum() and self._page_forward():
            return True
        return super().eventFilter(watched, event)

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if self.playback is not None and self.playback.handle_arrow_key(event):
            return
        focused = QApplication.focusWidget()
        if (
            event.key() == Qt.Key.Key_Space
            and event.modifiers() == Qt.KeyboardModifier.NoModifier
            and not event.isAutoRepeat()
            and not isinstance(focused, (TYPING, QAbstractButton))
            and self.toggle_playback()
        ):
            event.accept()
            return
        if (
            event.key() == Qt.Key.Key_E
            and event.modifiers() == Qt.KeyboardModifier.NoModifier
            and not isinstance(focused, TYPING)
        ):
            self._open_editor()
            event.accept()
            return
        super().keyPressEvent(event)

    def _load_adjacent_at_edge(self, value: int) -> None:
        if self._navigating_line:
            return
        bar = self.transcript.verticalScrollBar()
        if value == bar.minimum():
            self._page_back()
        elif value == bar.maximum():
            self._page_forward()

    def _page_forward(self) -> bool:
        if not self._lines:
            return False
        lines = self._reader.lines_after(
            self.header.id, self._lines[-1].number, limit=self.WINDOW_LINES
        )
        if not lines:
            return False
        bar = self.transcript.verticalScrollBar()
        blocker = QSignalBlocker(bar)
        self._replace_window(lines, previous_at=self._lines[-1].at)
        self.transcript.doItemsLayout()
        bar.setValue(0)
        del blocker
        return True

    def _page_back(self) -> bool:
        if not self._lines:
            return False
        lines = self._reader.lines_before(
            self.header.id,
            self._lines[0].number,
            limit=min(self.WINDOW_LINES, self.LAYOUT_BATCH),
        )
        if not lines:
            return False
        predecessor = self._reader.lines_before(
            self.header.id, lines[0].number, limit=1
        )
        bar = self.transcript.verticalScrollBar()
        blocker = QSignalBlocker(bar)
        self._replace_window(
            lines, previous_at=predecessor[0].at if predecessor else None
        )
        self.transcript.doItemsLayout()
        self._window_complete = False
        last = self.transcript.item(len(lines) - 1)
        assert last is not None
        self.transcript.setCurrentItem(last)
        self.transcript.scrollToItem(last)
        bar.setValue(bar.maximum())
        del blocker
        return True

    def _saved_numbers(self) -> Sequence[int]:
        if self._saved_lines is not None:
            if self._group is not None:
                return [
                    number
                    for member in self._group.members
                    for line in self._saved_lines(member)
                    if (number := self._group.number(member, line)) is not None
                ]
            return self._saved_lines(self.header.id)
        return (*self._saved_sentence_lines, *(mark.line for mark in self._marks))

    def refresh_saved_marks(self) -> None:
        """Re-read saved lines after a save/unsave and repaint their edge marks."""
        if self._saved_sentences_for is not None:
            members = (
                self._group.members if self._group is not None else (self.header.id,)
            )
            sentences = {
                sentence.id: sentence
                for member in members
                for sentence in self._saved_sentences_for(member)
            }
            removed = self._sentences.keys() - sentences.keys()
            for sentence_id in removed:
                card = self._saved_cards.pop(sentence_id, None)
                if card is not None:
                    self.saved.takeItem(self.saved.row(card))
            self._marks = [
                mark
                for mark in self._marks
                if mark.kind != "sentence" or mark.saved_id not in removed
            ]
            self._sentences = sentences
        self._saved_sentence_lines = tuple(
            n
            for sentence in self._sentences.values()
            if (n := self._sentence_number(sentence)) is not None
        )
        for sentence in self._sentences.values():
            self._add_saved(
                self._two_line(sentence.original, sentence.translation),
                self._sentence_number(sentence),
                sentence.id,
            )
        self._saved_rail.sync_saved_visibility()
        self.saved_tab.setText(self._saved_tab_text(self.saved.count()))
        self._sync_review_counts()
        marked = tuple(dict.fromkeys(self._saved_numbers()))
        marked_set = set(marked)
        for number, index in self._indexes_by_number.items():
            item = self.transcript.item(index)
            assert item is not None
            was_marked = bool(item.data(Qt.ItemDataRole.UserRole + 1))
            is_marked = number in marked_set
            if was_marked == is_marked:
                continue
            item.setData(is_marked, Qt.ItemDataRole.UserRole + 1)
        self._marked_lines = marked
        self._sync_playback_saved_markers()
        self.transcript.refresh_bookmarks()
        self._register_bookmarks()
        self.transcript.update()

    def step_saved(self, direction: int) -> None:
        """Step to the previous/next saved line, wrapping at either end."""
        if not self._marked_lines:
            return
        current = self.transcript.currentItem()
        number = current.data(Qt.ItemDataRole.UserRole) if current is not None else None
        try:
            at = self._marked_lines.index(number)
        except ValueError:
            at = -1 if direction > 0 else 0
        self.open_at_line(
            self._marked_lines[(at + direction) % len(self._marked_lines)]
        )

    def _source_color(self, index: int) -> str:
        if self._group is None or not 0 <= index < len(self._lines):
            return ""
        row = self._lines[index]
        source = self._group.members[row.session_id].source_id
        return self._source_colors.get(source, "")

    def _source_label(self, index: int) -> str:
        if self._group is None:
            return ""
        row = self._lines[index]
        source = self._group.members[row.session_id].source_id
        if index:
            previous = self._group.members[self._lines[index - 1].session_id].source_id
            if source == previous:
                return ""
        member = self._group.members[row.session_id]
        return display_source_name(
            self._group.names[row.session_id], app_category=member.app_category
        )

    def _copy_line(self, number: int, part: str) -> None:
        row = self._line(number)
        heard = number in self._showing_heard
        original = (
            row.original if heard else row.edited_original or row.edited or row.original
        )
        translation = row.translation if heard else row.corrected_translation
        text = (
            original
            if part == "said"
            else translation
            if part == "translation"
            else self._two_line(original, translation)
        )
        QApplication.clipboard().setText(text)

    def _presentation_row(self, index: int) -> tuple[SessionLine, str, bool] | None:
        if not 0 <= index < len(self._line_prefixes):
            return None
        row = self._lines[index]
        as_heard = row.number in self._showing_heard
        clock = self._line_prefixes[index].strip()
        if as_heard and row.has_edit:
            clock = " · ".join(filter(None, (clock, edited_mark())))
        return row, clock, as_heard

    def _line_marker(self, line: Line) -> str:
        index = self._indexes_by_number.get(line.key)
        if index is None:
            return ""
        if self._lines[index].has_edit:
            return edited_mark()
        item = self.transcript.item(index)
        return (
            _tr(" · edited copy").lstrip(" ·")
            if item is not None and item.data(EDITED_COPY_ROLE)
            else ""
        )

    def _marker_action(self, line: Line) -> tuple[str, Callable[[], None]] | None:
        index = self._indexes_by_number.get(line.key)
        if index is None:
            return None
        item = self.transcript.item(index)
        if item is not None and item.data(EDITED_COPY_ROLE):
            return (
                _tr("Show edited copy"),
                lambda number=line.key: self._reveal_edited_copy(number),
            )
        return None

    def _reveal_edited_copy(self, number: int) -> None:
        if not self._saved_open:
            self._saved_open = True
            self._ensure_new_words()
            self._arrange_review()
        target: QListWidgetItem | None = None
        for row_idx in range(self.saved.count()):
            card = self.saved.item(row_idx)
            if card is not None and card.data(Qt.ItemDataRole.UserRole) == number:
                target = card
                break
        if target is None:
            return
        for row_idx in range(self.saved.count()):
            card = self.saved.item(row_idx)
            if card is not None:
                card.setData(Qt.ItemDataRole.BackgroundRole, None)
        target.setBackground(QColor("#fff1a8"))
        self.saved.setCurrentItem(target)
        self.saved.scrollToItem(target, QListWidget.ScrollHint.PositionAtCenter)
        self.saved.setFocus()

    def _line(self, number: int) -> SessionLine:
        return self._lines[self._indexes_by_number[number]]

    def _update_timings(self) -> None:
        self._timed_lines = sorted(
            (row.start_ms, row.number, row.end_ms)
            for row in self._lines
            if row.session_id == self._playback_session_id
            and row.start_ms is not None
            and row.end_ms is not None
        )
        self._timed_end = max((end for _, _, end in self._timed_lines), default=0)
        if self.playback is not None:
            self.playback.set_caption_ranges([(s, e) for s, _, e in self._timed_lines])
            self._sync_playback_saved_markers()

    def _sync_playback_saved_markers(self) -> None:
        if (pb := self.playback) is not None:
            marked = set(self._marked_lines)
            pb.set_saved_positions([s for s, n, _ in self._timed_lines if n in marked])

    def _has_recorded_line(self, line: Line) -> bool:
        index = self._indexes_by_number.get(line.key)
        row = self._lines[index] if index is not None else None
        if row is None or row.start_ms is None or row.end_ms is None:
            return False
        if self.playback is not None and row.session_id == self._playback_session_id:
            return self.playback.covers(row.start_ms, row.end_ms)
        if self._playback_for is None:
            return False
        if row.session_id not in self._recorded_coverage:
            probe = self._playback_for(row.session_id)
            if probe is None:
                ranges: tuple[tuple[float, float], ...] = ()
            else:
                ranges = tuple(probe._ranges) if probe._audio.has_history_timing else ()
                probe.close()
                probe.deleteLater()
            self._recorded_coverage[row.session_id] = ranges
        return any(
            max(row.start_ms, ceil(start)) < min(row.end_ms, end)
            for start, end in self._recorded_coverage[row.session_id]
        )

    def _toggle_recorded_line(self, number: int) -> bool:
        if (
            self._playing_line == number
            and self.playback is not None
            and self.playback._stop is not None
        ):
            self.playback.stop()
            return True
        return self.play_recorded_line(number)

    def play_recorded_line(self, number: int) -> bool:
        line = self._line(number)
        if line.start_ms is None or line.end_ms is None:
            return False
        if self.playback is None or line.session_id != self._playback_session_id:
            replacement = (
                self._playback_for(line.session_id) if self._playback_for else None
            )
            if replacement is None:
                return False
            if self.playback is not None:
                self.playback.stop()
                self.playback.playing_position.disconnect(self._follow_playback)
                self.playback.audio_deleted.disconnect(self._on_audio_deleted)
                self._player_layout.removeWidget(self.playback)
                self.playback.hide()
                self.playback.deleteLater()
            self._playback_session_id = line.session_id
            self._update_timings()
            self._attach_playback(replacement)
        assert self.playback is not None
        return self.playback.play_sentence(line, self.transcript.line_speaker)

    def _set_playing_word(self, item: QStandardItem, number: int) -> None:
        presentation, at = self._presentation, self._playing_at
        if at is None:
            span = None
        elif presentation is not None:
            span = presentation.playing_span(self._line(number), at)
        else:
            timed = _timed_line(self._line(number))
            match = current_word((timed,), at) if timed is not None else None
            span = match.span if match is not None else None
        if span != item.data(PLAYING_WORD_ROLE):
            item.setData(span, PLAYING_WORD_ROLE)
        self.transcript.update()

    def _follow_playback(self, position: int | None) -> None:
        self._playing_at = position
        number = None
        if position is not None:
            index = bisect_right(self._timed_lines, position, key=lambda line: line[0])
            if index and position < self._timed_end:
                number = next(
                    (
                        number
                        for _, number, end in (
                            self._timed_lines[i] for i in range(index - 1, -1, -1)
                        )
                        if position < end
                    ),
                    None,
                )
            if (
                number is None
                and not self._window_complete
                and (not index or position >= self._timed_end)
            ):
                number = self.archive.timed_line_at(self._playback_session_id, position)
                if self._group is not None and number is not None:
                    number = self._group.number(self._playback_session_id, number)
                    if number is not None and not self._group.visible(number):
                        number = None
        if number == self._playing_line:
            if number is not None:
                current = self.transcript.item(self._indexes_by_number.get(number, -1))
                if current is not None:
                    self._set_playing_word(current, number)
            return
        old = (
            self._indexes_by_number.get(self._playing_line)
            if self._playing_line is not None
            else None
        )
        if old is not None:
            previous = self.transcript.item(old)
            assert previous is not None
            previous.setData(False, PLAYING_LINE_ROLE)
            previous.setData(None, PLAYING_WORD_ROLE)
        self._playing_line = number
        self.transcript.update()
        if number is None:
            return
        follow = (
            not self._transcript_pane.isHidden()
            and not self._find_query
            and self.editor.isHidden()
        )
        with self._line_navigation():
            item = (
                self._item_for_line(number)
                if follow
                else self.transcript.item(self._indexes_by_number.get(number, -1))
            )
            if item is None:
                return
            item.setData(True, PLAYING_LINE_ROLE)
            self._set_playing_word(item, number)
            if follow:
                self.transcript.scrollToItem(item)

    def _paint_line(self, item: QStandardItem, number: int) -> None:
        index = self._indexes_by_number[number]
        row, prefix = self._lines[index], self._line_prefixes[index]
        copy_edited = _tr(" · edited copy") if item.data(EDITED_COPY_ROLE) else ""
        item.setText(
            archive_line_text(row, prefix, as_heard=number in self._showing_heard)
            + copy_edited
        )
        if row.has_edit:
            item.setToolTip(_tr("Line as heard: {line}").format(line=row.original))
        self.transcript.invalidate_lines()

    def _line_texts(self, previous_at: str | None) -> list[str]:
        """Format the initial transcript once, formatting a clock only per minute."""
        result, self._line_prefixes = self._time.format_lines(
            self._lines,
            previous_at,
            has_group=self._group is not None,
            source_label=self._source_label,
        )
        return result

    @staticmethod
    def _two_line(original: str, translation: str) -> str:
        return f"{original}\n{translation}" if translation else original

    def _session_details(
        self, header: SessionHeader, *, has_lines: bool
    ) -> tuple[str, list[tuple[Glyph, str, str]]]:
        if not has_lines and not header.keep:
            msg = _tr("This session wasn't kept")
            return msg, [(Glyph.HISTORY, msg, "session_page.chip.status")]
        sources: list[tuple[str, str]] = []
        if self._group is not None:
            seen: set[str] = set()
            for sid, member in self._group.members.items():
                name = display_source_name(
                    self._group.names[sid], app_category=member.app_category
                )
                if name not in seen:
                    seen.add(name)
                    sources.append((member.app_category, name))
        day, time_range, length, resolved, spoken = session_header_parts(
            header, self._zone, sources=sources
        )
        summary = session_header_summary(header, self._zone, sources=sources)
        chips: list[tuple[Glyph, str, str]] = []
        if day:
            chips.append((Glyph.CALENDAR, day, "session_page.chip.date"))
        when = " · ".join(filter(None, (time_range, length)))
        if when:
            chips.append((Glyph.TIMING, when, "session_page.chip.time"))
        for idx, (category, name) in enumerate(resolved):
            glyph = (
                Glyph.MIC
                if category == "microphone"
                or name == QApplication.translate("DesktopApp", "You")
                else Glyph.SPEAKER
            )
            chips.append((glyph, name, f"session_page.chip.source_{idx}"))
        if spoken:
            chips.append((Glyph.LANGUAGES, spoken, "session_page.chip.languages"))
        return summary, chips

    def _local_datetime(self, at: str) -> datetime:
        """Convert transcript instants using the offset at that exact minute."""
        return self._time.local_datetime(at)

    def _selected(self, index: int) -> None:
        valid = index >= 0 and self.transcript.item(index) is not None
        row = self._lines[index] if valid else None
        has_edit = bool(row is not None and row.has_edit)
        has_saved = bool(row is not None and self._sentence_for_row(row) is not None)
        if row is not None and has_edit:
            self.show_as_heard.setText(
                _tr("Show edited")
                if row.number in self._showing_heard
                else _tr("View original")
            )
        self.show_as_heard.setEnabled(has_edit)
        self.show_as_heard.setVisible(has_edit)
        self.adjust_line.setEnabled(has_saved)
        self.adjust_line.setVisible(has_saved)
        self._line_actions_bar.setVisible(has_edit or has_saved)

    def _edit_line_by_number(self, number: int) -> None:
        row_idx = self._indexes_by_number.get(number)
        if row_idx is not None:
            self.transcript.setCurrentRow(row_idx)
        self._open_editor()

    def _toggle_heard(self) -> None:
        item = self.transcript.currentItem()
        if item is None:
            return
        number = item.data(Qt.ItemDataRole.UserRole)
        if number in self._showing_heard:
            self._showing_heard.remove(number)
        else:
            self._showing_heard.add(number)
        self._paint_line(item, number)
        self._selected(self.transcript.currentRow())

    def _keep_for_edit(
        self, row: SessionLine
    ) -> tuple[Vocabulary, SavedSentence] | None:
        learner = self._learner
        if learner is None:
            return None
        ref = self._ref_for_number(row.number)
        owner = learner.of(row.spoken_language or None)
        stores = dict.fromkeys((owner.vocabulary, learner.vocabulary))
        vocabulary, sentence = next(
            (
                (store, saved)
                for store in stores
                for saved in store.sentences_saved_in(ref.session_id)
                if saved.line_number == ref.line_number
                and saved.heard_original.strip() == row.original.strip()
            ),
            (owner.vocabulary, None),
        )
        if sentence is None:
            if not row.spoken_language or not owner.learns(row.spoken_language):
                return None
            if not (row.original.strip() or row.translation.strip()):
                return None
            sentence = vocabulary.save_sentence(
                (SentencePart(row.original, row.translation),),
                row.original,
                row.translation,
                session_id=ref.session_id,
                line_number=ref.line_number,
                spoken_language=row.spoken_language,
            )
        if sentence.id not in self._saved_cards:
            self._sentences[sentence.id] = sentence
            self.refresh_saved_marks()
        return vocabulary, sentence

    def _open_editor(self) -> None:
        item = self.transcript.currentItem()
        if item is None:
            return
        if not self._split_review() and self._saved_open:
            self._show_tab(False)
        row = self._line(item.data(Qt.ItemDataRole.UserRole))
        self.close_save_strip()
        self._editing_line = row
        saved = self._editing_sentence = self._keep_for_edit(row)
        sentence = saved[1] if saved is not None else None
        if sentence is not None and sentence.edited:
            self.editor_original.setText(sentence.original)
            self.editor_translation.setText(sentence.translation)
        else:
            self.editor_original.setText(
                row.edited_original or row.edited or row.original
            )
            self.editor_translation.setText(row.corrected_translation)
        self.as_heard.setText(_tr("As heard: {line}").format(line=row.original))
        self.fix_transcript.setChecked(True)
        self.fix_transcript.setEnabled(saved is not None)
        self.restore_edit.setVisible(
            row.has_edit or (sentence is not None and sentence.edited)
        )
        self.editor.show()
        self.editor_original.setFocus()

    def close_save_strip(self) -> None:
        if (strip := self.save_strip) is not None and shiboken6.isValid(strip):
            strip.close_strip()
        self.save_strip = None
        if shiboken6.isValid(self._save_strip_host):
            self._save_strip_host.hide()
        if shiboken6.isValid(self.transcript):
            self.transcript.set_hover_suppressed(False)

    def _sentence_for_row(self, row: SessionLine) -> SavedSentence | None:
        ref = self._ref_for_number(row.number)
        if self._learner is not None and (saved := self._bookmarked_rows.get(ref)):
            return saved
        return next(
            (
                s
                for s in self._sentences.values()
                if s.session_id == ref.session_id and s.line_number == ref.line_number
            ),
            None,
        )

    def _adjust_current_line(self) -> None:
        item = self.transcript.currentItem()
        if item is None:
            return
        row = self._line(item.data(Qt.ItemDataRole.UserRole))
        sentence = self._sentence_for_row(row)
        if sentence is not None:
            self.adjust_sentence(sentence.id)

    def adjust_sentence(self, sentence_id: str) -> object:
        """Reopen the Save Strip in Adjust mode for a saved sentence in this session."""
        from polyglotic_desktop.ui_next.save_strip_hosts import (
            adjust_session_page_sentence,
        )

        return adjust_session_page_sentence(self, sentence_id)

    def _cancel_edit(self) -> None:
        self._editing_line = None
        self._editing_sentence = None
        self.editor.hide()
        self.transcript.setFocus()

    def reload_line(self, ref: LineRef) -> bool:
        """Refresh a single archive line after an external edit (e.g. from docked panel)."""
        number = (
            self._group.number(ref.session_id, ref.line_number)
            if self._group is not None
            else ref.line_number
            if ref.session_id == self.header.id
            else None
        )
        if number is None or number not in self._indexes_by_number:
            return False
        found = self.archive.lines_for_refs([ref])
        if not found:
            return False
        index = self._indexes_by_number[number]
        self._showing_heard.discard(number)
        self._lines[index] = replace(found[0], number=number)
        if (item := self.transcript.item(index)) is not None:
            self._paint_line(item, number)
        self.refresh_saved_marks()
        self._selected(self.transcript.currentRow())
        return True

    def _restore_edit(self) -> None:
        row = self._editing_line
        if row is None:
            return
        saved = self._editing_sentence
        if saved is not None:
            vocabulary, sentence = saved
            if vocabulary.sentence(sentence.id) is not None:
                vocabulary.restore_as_heard(sentence.id)
        ref = self._ref_for_number(row.number)
        if row.has_edit:
            self.archive.restore_line(ref.session_id, ref.line_number)
            if self._group is not None:
                self._group.edited()
            self.line_edited.emit(ref, None)
        index = self._indexes_by_number.get(row.number, -1)
        item = self.transcript.item(index)
        if item is not None:
            self._lines[index] = replace(
                row,
                edited=None,
                edited_original=None,
                edited_translation=None,
                edited_at=None,
            )
            self._showing_heard.discard(row.number)
            item.setData(False, EDITED_COPY_ROLE)
            item.setToolTip("")
            self._paint_line(item, row.number)
            self._selected(self.transcript.currentRow())
        if saved is not None and saved[1].id in self._saved_cards:
            self._saved_cards[saved[1].id].setText(
                self._two_line(row.original, row.translation)
            )
        elif self._saved_from_marks:
            for mark_idx, mark in enumerate(self._marks):
                if mark.line == row.number and mark.kind == "sentence":
                    card = self.saved.item(mark_idx)
                    if card is not None:
                        card.setText(self._two_line(row.original, row.translation))
        self._saved_rail.sync_saved_visibility()
        self._cancel_edit()

    def _save_edit(self) -> None:
        row = self._editing_line
        if row is None:
            return
        original, translation = (
            self.editor_original.text(),
            self.editor_translation.text(),
        )
        saved = self._editing_sentence
        if saved is not None:
            original, translation = original.strip(), translation.strip()
            if not original and not translation:
                return
            vocabulary, sentence = saved
            if vocabulary.sentence(sentence.id) is None:
                return
            vocabulary.edit_sentence(sentence.id, original, translation)
        fix = self.fix_transcript.isChecked()
        index = self._indexes_by_number.get(row.number, -1)
        item = self.transcript.item(index)
        if fix:
            edited_at = datetime.now(UTC).isoformat()
            ref = self._ref_for_number(row.number)
            self.archive.edit_line(
                ref.session_id, ref.line_number, original, translation, edited_at
            )
            if self._group is not None:
                self._group.edited()
            self.line_edited.emit(ref, (original, translation))
            if item is not None:
                self._showing_heard.discard(row.number)
                self._lines[index] = replace(
                    row,
                    edited_original=original,
                    edited_translation=translation,
                    edited_at=edited_at,
                )
            if saved is None:
                self._mark_saved_cards(row.number, original, translation)
        if item is not None:
            item.setData(not fix and saved is not None, EDITED_COPY_ROLE)
            self._paint_line(item, row.number)
            if not fix and saved is not None:
                item.setToolTip(
                    _tr("The saved copy was edited; the transcript stays as heard.")
                )
            self._selected(self.transcript.currentRow())
        if saved is not None:
            suffix = f" · {edited_mark()}" if fix else _tr(" · edited copy")
            self._saved_cards[saved[1].id].setText(
                self._two_line(original, translation) + suffix
            )
        self._saved_rail.sync_saved_visibility()
        self._editing_line = None
        self._editing_sentence = None
        self.editor.hide()

    def _mark_saved_cards(self, number: int, original: str, translation: str) -> None:
        if not self._saved_from_marks:
            return
        suffix = f" · {edited_mark()}"
        for index, mark in enumerate(self._marks):
            if mark.line != number:
                continue
            card = self.saved.item(index)
            if mark.kind == "sentence":
                card.setText(self._two_line(original, translation) + suffix)
            elif not card.text().endswith(suffix):
                card.setText(card.text() + suffix)

    def _show_find(self) -> None:
        if not self._split_review() and self._saved_open:
            self._show_tab(False)
        self.find_box.setFocus()

    def _set_find_count(self, count: int, row: SessionLine | None, query: str) -> None:
        label = _trn("%Ln line(s)", count)
        if row is not None and _as_heard_only_match(row, query):
            label += " · " + _tr("in the line as heard")
        self.count.setText(label)
        self.count.setVisible(bool(query))

    def _find(self, query: str) -> None:
        self.transcript.find_pattern(query)
        count, first = (
            self._reader.find_session_lines(self.header.id, query)
            if query
            else (0, None)
        )
        self._find_query, self._find_count, self._found_key = query, count, first
        row = (
            self._line(first)
            if first is not None and self.open_at_line(first)
            else None
        )
        self._set_find_count(count, row, query)

    def _find_next(self) -> None:
        if self._found_key is None:
            return
        found = self._reader.find_next_session_line(
            self.header.id, self._find_query, after=self._found_key
        )
        if found is None:
            _, found = self._reader.find_session_lines(self.header.id, self._find_query)
        if found is not None:
            self._found_key = found
            row = self._line(found) if self.open_at_line(found) else None
            self._set_find_count(self._find_count, row, self._find_query)
