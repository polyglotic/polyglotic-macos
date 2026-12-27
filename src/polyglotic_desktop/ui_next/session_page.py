"""A kept session's transcript and its learner-written details."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from functools import partial
from typing import TYPE_CHECKING

import shiboken6
from PySide6.QtCore import QSignalBlocker, Qt, Signal
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QApplication,
    QBoxLayout,
    QComboBox,
    QHBoxLayout,
    QListWidget,
    QPushButton,
    QWidget,
)

from polyglotic_desktop.app.session_recall import session_recall
from polyglotic_desktop.app.transcript_player import current_word
from polyglotic_desktop.core.learning.vocabulary import Changed, VocabularyChanged
from polyglotic_desktop.core.listening.window_actions import WindowAction
from polyglotic_desktop.dialog_widgets import single_shot_weak
from polyglotic_desktop.ui_next.archive_canvas import ArchiveList
from polyglotic_desktop.ui_next.archive_presentation import (
    ArchivePresentation,
    display_source_name,
)
from polyglotic_desktop.ui_next.history_groups import GroupTranscript
from polyglotic_desktop.ui_next.kit import style
from polyglotic_desktop.ui_next.kit.controls import GlyphButton
from polyglotic_desktop.ui_next.kit.form import column, fill, named, note
from polyglotic_desktop.ui_next.kit.line_actions import (
    LocalKeys,
    bind_window_keys,
    edited_mark,
    key_tooltip,
)
from polyglotic_desktop.ui_next.line_karaoke import LineSpeaker
from polyglotic_desktop.ui_next.lookup_card import LookupCard
from polyglotic_desktop.ui_next.render.word_links_control import (
    WordLinksToggle,
    word_links_button,
)
from polyglotic_desktop.ui_next.save_folder import SaveFolder
from polyglotic_desktop.ui_next.save_strip import SaveStripWidget
from polyglotic_desktop.ui_next.selection_reading import SelectionReading
from polyglotic_desktop.ui_next.session_parts.document_io import saved_mark_entries
from polyglotic_desktop.ui_next.session_parts.editing import SessionEditing
from polyglotic_desktop.ui_next.session_parts.editor import SessionLineEditor
from polyglotic_desktop.ui_next.session_parts.header import (
    SessionHeaderBar,
    SessionMetaChips,
    SessionToolbar,
)
from polyglotic_desktop.ui_next.session_parts.layout import SessionLayout, two_line
from polyglotic_desktop.ui_next.session_parts.navigation import SessionNavigation
from polyglotic_desktop.ui_next.session_parts.playback import (
    SessionPlaybackController,
)
from polyglotic_desktop.ui_next.session_parts.shell import TranscriptShell
from polyglotic_desktop.ui_next.session_playback import SessionPlayback
from polyglotic_desktop.ui_next.session_recall import SessionRecall
from polyglotic_desktop.ui_next.session_review_panel import (
    KeyWordsField,
    SessionReviewDrawer,
    SessionReviewPanel,
)
from polyglotic_desktop.ui_next.transcript_canvas import TranscriptColors
from polyglotic_desktop.ui_next.views.caption_window import CaptionLook
from polyglotic_desktop.ui_next.views.lookup import Learner

if TYPE_CHECKING:
    from PySide6.QtCore import QEvent, QObject, QTimeZone
    from PySide6.QtGui import (
        QCloseEvent,
        QHideEvent,
        QKeyEvent,
        QResizeEvent,
        QShowEvent,
    )
    from PySide6.QtWidgets import (
        QCheckBox,
        QLabel,
        QLineEdit,
        QMenu,
        QPlainTextEdit,
        QVBoxLayout,
    )

    from polyglotic_desktop.core.learning.saved_words import SavedWord
    from polyglotic_desktop.core.learning.sentences import SavedSentence
    from polyglotic_desktop.core.shared import LearningEvent
    from polyglotic_desktop.ports.history import (
        LineRef,
        SessionHeader,
        SessionIndex,
        SessionLine,
    )


def _tr(text: str) -> str:
    return QApplication.translate("SessionPage", text)


class SessionPage(TranscriptShell):
    """A kept transcript; corrections live in the archive side table while saved
    sentences keep their own identity in Learning."""

    back_wanted = Signal()
    closed = Signal()
    links_wanted = Signal(bool)
    pop_out_wanted = Signal()
    header_collapsed_changed = Signal(bool)
    line_edited = Signal(object, object)
    WINDOW_LINES = 4000
    LAYOUT_BATCH = 32

    _header_bar: SessionHeaderBar
    back: QPushButton
    pop_out_button: QPushButton
    save_button: QPushButton
    more_button: GlyphButton
    collapse_header_button: GlyphButton
    title: QLineEdit
    edit_title_button: GlyphButton
    status: SessionMetaChips
    _player_host: QWidget
    _player_layout: QVBoxLayout
    _narrow_tabs: QWidget
    narrow_transcript_tab: QPushButton
    narrow_review_tab: QPushButton
    _review: QWidget
    _review_layout: QBoxLayout
    _transcript_pane: QWidget
    _toolbar_tabs: QWidget
    transcript_tab: QPushButton
    saved_tab: QPushButton
    links_button: GlyphButton
    all_sources: QPushButton
    source_buttons: dict[str, QPushButton]
    find_box: QLineEdit
    count: QLabel
    save_strip: SaveStripWidget | None
    transcript: ArchiveList
    editor: SessionLineEditor
    editor_original: QLineEdit
    editor_translation: QLineEdit
    editor_language: QComboBox
    editor_stale_hint: QLabel
    as_heard: QLabel
    fix_transcript: QCheckBox
    save_edit: QPushButton
    cancel_edit: QPushButton
    restore_edit: QPushButton
    _save_strip_host: QWidget
    _save_strip_slot: QVBoxLayout
    _line_actions_bar: QWidget
    show_as_heard: QPushButton
    adjust_line: QPushButton
    copy_clip: QPushButton
    save_clip: QPushButton
    share_clip: QPushButton
    _saved_rail: SessionReviewPanel
    _review_drawer: SessionReviewDrawer
    quick_recall: SessionRecall
    saved: QListWidget
    new_words: QListWidget
    unknown_words: QListWidget
    notes: QPlainTextEdit
    key_words: KeyWordsField
    playback: SessionPlayback | None

    def __init__(
        self,
        archive: SessionIndex,
        header: SessionHeader,
        *,
        at_line: int | None = None,
        group: GroupTranscript | None = None,
        playback_session_id: str | None = None,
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
        header_collapsed: bool = False,
        timestamp_mode: str = "local",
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
        self.archive, self.header = archive, header
        self._group = group
        self._reader = group or archive
        self._learner = learner
        self.collections: object | None = None
        self._clock = now or (lambda: datetime.now(UTC))
        self._links = WordLinksToggle(look)
        self._save_folder = save_folder or SaveFolder()
        self._layout = SessionLayout(
            self,
            zone=zone,
            fallback_new_words=tuple(new_words),
            timestamp_mode=timestamp_mode,
        )
        self._nav = SessionNavigation(
            self,
            saved_sentences=saved_sentences,
            saved_sentences_for=saved_sentences_for,
        )
        self._playback = SessionPlaybackController(
            self,
            session_id=playback_session_id or header.id,
            playback_for=playback_for,
            has_timed_playback=playback_for is not None
            or (playback is not None and playback.has_history_timing),
            fallback_span=lambda timed, at: (
                m.span if (m := current_word((timed,), at)) is not None else None
            ),
            tr=_tr,
        )
        self._editing = SessionEditing(
            self, delete_session_cb=delete_session, is_valid=shiboken6.isValid
        )
        if as_window:
            self._layout.apply_window_size(owner)
        self._presentation = self._make_presentation(look) if look is not None else None
        anchored = self._nav.window_at(at_line) if at_line is not None else None
        lines, previous_at = anchored or (
            self._reader.lines_after(header.id, None, limit=self.WINDOW_LINES),
            None,
        )
        root = column(self, spacing=0)
        self.playback = None
        _build_header_and_tabs(
            self,
            root,
            header,
            has_lines=bool(lines),
            as_window=as_window,
            session_state=session_state,
            has_playback=playback is not None,
            header_collapsed=header_collapsed,
        )
        self._review = QWidget(self)
        self._review_layout = QBoxLayout(QBoxLayout.Direction.TopToBottom, self._review)
        self._review_layout.setContentsMargins(0, 0, 0, 0)
        self._review_layout.setSpacing(0)
        root.addWidget(self._review, 1)
        transcript_layout = _build_transcript_pane(
            self,
            header,
            lines=lines,
            previous_at=previous_at,
            anchored=anchored is not None,
            group=group,
            saved_sentences=saved_sentences,
            look=look,
            learner=learner,
            card=card,
            say_it=say_it,
            line_speaker=line_speaker,
        )
        _build_editor_and_actions(self, transcript_layout)
        _build_review_panel(
            self,
            archive,
            header,
            saved_sentences=saved_sentences,
            open_saved=open_saved,
            review_seen=review_seen,
        )
        _bind_session_controls(
            self,
            open_saved=open_saved,
            at_line=at_line,
            playback_bar=playback,
            playback_for=playback_for,
        )

    def pop_out(self) -> None:
        """Detach an embedded session view into its own standalone window."""
        if not self.isWindow():
            owner = self.window()
            self.setParent(None, Qt.WindowType.Window)
            self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
            self._layout.apply_window_size(owner)
            self.pop_out_button.hide()
            self.show()
            self.raise_()
            self.activateWindow()

    def set_session_state(self, state: str | None) -> None:
        self.status.set_session_state(state)

    @property
    def header_collapsed(self) -> bool:
        return self._header_bar.header_collapsed

    def set_header_collapsed(self, collapsed: bool) -> None:
        """Collapse or expand the session title and metadata block."""
        collapsed = bool(collapsed)
        if collapsed == self._header_bar.header_collapsed:
            return
        self._header_bar.set_header_collapsed(collapsed)
        self.header_collapsed_changed.emit(collapsed)

    def mark_ended(self) -> None:
        self.set_session_state("ended")

    def toggle_playback(self) -> bool:
        return self._playback_call("toggle_playback")

    def _on_vocabulary_changed(self, event: LearningEvent | VocabularyChanged) -> None:
        parts = (self, self.transcript, self.saved, self.new_words, self.unknown_words)
        if not all(shiboken6.isValid(w) for w in parts):
            return self._layout.detach_vocabs(self._on_vocabulary_changed)
        if isinstance(event, VocabularyChanged):
            self.transcript.learning_changed(event.what.value)
            if event.what is Changed.SENTENCES:
                self._nav.refresh_saved_marks()
            for row in (*self._layout.new_word_rows, *self._layout.unknown_word_rows):
                row.sync()
            self._layout.sync_review_counts()

    def _sync_window_tooltips(self) -> None:
        key = self._local_keys.window_key_label(WindowAction.BACK)
        self.back.setToolTip(key_tooltip(self.back.text(), key))
        self._header_bar.set_rename_key(
            self._local_keys.window_key_label(WindowAction.RENAME)
        )

    def set_theme(self, theme: style.Theme) -> None:
        """Apply a Light or Dark window theme to the session header, chrome, and canvas."""
        if (
            self.styleSheet()
            and getattr(self, "_applied_theme_scale", None) == style.text_scale()
            and self.theme == theme
        ):
            return
        self.apply_theme(theme)
        self.transcript.colors = TranscriptColors.of(theme)
        self._header_bar.refresh_theme()
        self.transcript.update()

    def _focus_title(self) -> None:
        self.title.setFocus(Qt.FocusReason.ShortcutFocusReason)
        self.title.selectAll()

    def more_menu(self) -> QMenu:
        return self._editing.more_menu()

    def jump_previous_caption(self) -> bool:
        return self._playback_call("jump_previous_caption")

    def jump_next_caption(self) -> bool:
        return self._playback_call("jump_next_caption")

    def _playback_call(self, method: str) -> bool:
        if self.playback is None or not self.playback.isVisible():
            return False
        return bool(getattr(self.playback, method)())

    def _make_presentation(self, look: CaptionLook) -> ArchivePresentation | None:
        p = ArchivePresentation(
            look,
            self._learner,
            TranscriptColors.of(self.theme),
            timed_playback=self._playback.has_timed_playback,
        )
        return p if (p.has_links or p.read_languages or p.timed_playback) else None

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
        self._editing.close_save_strip()
        super().hideEvent(event)

    def closeEvent(self, event: QCloseEvent) -> None:
        self._editing.close_save_strip()
        # Finish keyboard edits before the archive owner can close the store.
        if self.title.isModified():
            self.title.setModified(False)
            self.title.editingFinished.emit()
        if self.key_words.isModified():
            self.key_words._commit_input()
        self._layout.detach_vocabs(self._on_vocabulary_changed)
        if shiboken6.isValid(self.transcript):
            self.transcript.use_say_it(None)
        super().closeEvent(event)
        if event.isAccepted():
            if self.playback is not None:
                self.playback.stop()
            self.closed.emit()

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        self._layout.arrange_review()

    def showEvent(self, event: QShowEvent) -> None:
        super().showEvent(event)
        self._layout.arrange_review()
        if self._layout.split_review() or self._layout.saved_open:
            single_shot_weak(0, self, lambda p: p._layout.ensure_new_words())
        if self._nav.center_line_on_show:
            self._nav.center_line_on_show = False
            if (item := self.transcript.currentItem()) is not None:
                with self._layout.line_navigation():
                    self.transcript.scrollToItem(
                        item, QListWidget.ScrollHint.PositionAtCenter
                    )

    def save_as(self) -> bool:
        return self._save_document(
            self._save_folder, self._editing.write_transcript, "*.txt"
        )

    def open_at_line(self, number: int) -> bool:
        return self._nav.open_at_line(number)

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        return self._nav.handle_event_filter(watched, event, super().eventFilter)

    def keyPressEvent(self, event: QKeyEvent) -> None:
        self._nav.handle_key_press(event, super().keyPressEvent)

    def refresh_saved_marks(self) -> None:
        self._nav.refresh_saved_marks()

    def step_saved(self, direction: int) -> None:
        self._nav.step_saved(direction)

    def play_recorded_line(self, number: int) -> bool:
        return self._playback.play_recorded_line(number)

    def close_save_strip(self) -> None:
        self._editing.close_save_strip()

    def adjust_sentence(self, sentence_id: str) -> object:
        from polyglotic_desktop.ui_next.save_strip_hosts import open_session_page_strip

        return open_session_page_strip(self, sentence_id=sentence_id)

    def reload_line(self, ref: LineRef) -> bool:
        return self._editing.reload_line(ref)


def _build_header_and_tabs(
    page: SessionPage,
    root: QVBoxLayout,
    header: SessionHeader,
    *,
    has_lines: bool,
    as_window: bool,
    session_state: str | None,
    has_playback: bool,
    header_collapsed: bool = False,
) -> None:
    status_text, detail_chips = page._layout.session_details(
        header, has_lines=has_lines
    )
    bar = SessionHeaderBar(
        header.title,
        status_text,
        chips=detail_chips,
        audio_kept=has_playback,
        session_state=session_state,
        can_export=has_lines,
        on_back=page.back_wanted.emit,
        on_export=page.save_as,
        on_more=page._editing.open_more_menu,
        on_rename=page._editing.rename,
        on_pop_out=page.pop_out_wanted.emit if not as_window else None,
        header_collapsed=header_collapsed,
        on_toggle_header=page.header_collapsed_changed.emit,
        parent=page,
    )
    root.addWidget(bar)
    page._header_bar = bar
    page.back, page.pop_out_button, page.save_button = (
        bar.back,
        bar.pop_out_button,
        bar.save_button,
    )
    page.more_button, page.title, page.edit_title_button, page.status = (
        bar.more_button,
        bar.title,
        bar.edit_title_button,
        bar.status,
    )
    page.collapse_header_button = bar.collapse_header_button

    page._player_host = named(QWidget(page), "session_page.player_slot")
    page._player_layout = column(page._player_host, spacing=0)
    page._player_host.hide()
    root.addWidget(page._player_host)

    page._narrow_tabs = named(QWidget(page), "session_page.narrow_tabs")
    narrow_row = QHBoxLayout(page._narrow_tabs)
    narrow_row.setContentsMargins(16, 4, 16, 4)
    narrow_row.setSpacing(8)
    narrow_seg, page.narrow_transcript_tab, page.narrow_review_tab = (
        page._transcript_tabs(page._layout.show_tab)
    )
    named(page.narrow_transcript_tab, "session_page.tab_transcript")
    named(page.narrow_review_tab, "session_page.tab_review")
    fill(narrow_row, narrow_seg, 1)
    page._narrow_tabs.hide()
    root.addWidget(page._narrow_tabs)


def _build_transcript_pane(
    page: SessionPage,
    header: SessionHeader,
    *,
    lines: list[SessionLine],
    previous_at: str | None,
    anchored: bool,
    group: GroupTranscript | None,
    saved_sentences: Sequence[SavedSentence],
    look: CaptionLook | None,
    learner: Learner | None,
    card: LookupCard | None,
    say_it: SelectionReading | None,
    line_speaker: LineSpeaker | None,
) -> QVBoxLayout:
    page._transcript_pane = QWidget(page._review)
    transcript_layout = column(page._transcript_pane, spacing=0)

    tabs, page.transcript_tab, page.saved_tab = page._transcript_tabs(
        page._layout.show_tab
    )
    page._toolbar_tabs = tabs
    page.links_button = word_links_button(page, "session_page.links")
    page.links_button.setChecked(page._links.is_on)
    page.links_button.clicked.connect(page._toggle_links)
    toolbar = SessionToolbar(
        tabs,
        page.links_button,
        group=group,
        on_select_source=page._nav.select_source,
        parent=page._transcript_pane,
    )
    page._layout.source_colors = toolbar.source_colors
    if toolbar.all_sources is not None:
        page.all_sources = toolbar.all_sources
    page.source_buttons = getattr(toolbar, "source_buttons", {})
    page.find_box = toolbar.find_box
    transcript_layout.addWidget(toolbar)

    page.count = note("", "session_page.find_count", "foot", wrap=False, hidden=True)
    page.count.setParent(page._transcript_pane)
    page.count.setContentsMargins(16, 4, 16, 0)
    transcript_layout.addWidget(page.count)

    page.save_strip = None
    page.transcript = ArchiveList(
        page._editing.presentation_row,
        page._layout.source_label,
        page._presentation,
        learner,
        look,
        page._layout.local_datetime,
        grouped=group is not None,
        source_color=page._layout.source_color,
    )
    page.transcript.colors = TranscriptColors.of(page.theme)
    page.transcript.timestamp_mode = page._layout.timestamp_mode
    if page.header.started_at:
        page.transcript.session_started_at = page._layout.local_datetime(
            page.header.started_at
        )
    page.transcript.card = card
    page.transcript.use_say_it(say_it)
    if learner is not None:
        from polyglotic_desktop.ui_next.save_strip_hosts import open_session_page_strip

        page.transcript.on_save_strip = lambda line: open_session_page_strip(
            page, line_key=line.key
        )
        page.transcript.on_drag_select = lambda a, b, c, d: open_session_page_strip(
            page, char_selection=(a, b, c, d)
        )
        page.transcript.sentence_vocabulary = lambda language, save: save(
            learner.of(language).vocabulary
        )
        learners: Sequence[Learner] = tuple(getattr(learner, "every", (learner,)))
        for vocab in dict.fromkeys(each.vocabulary for each in learners):
            vocab.subscribe(page._on_vocabulary_changed)
            page._layout.subscribed_vocabs.append(vocab)
        if page._layout.subscribed_vocabs:
            layout_ctrl, listener = page._layout, page._on_vocabulary_changed
            page.destroyed.connect(
                lambda *_args, _ctrl=layout_ctrl, _fn=listener: _ctrl.detach_vocabs(_fn)
            )
    page.transcript.line_speaker = line_speaker
    page.transcript.copy_wanted.connect(page._editing.copy_line)
    page.transcript.saved_changed.connect(page._nav.refresh_saved_marks)
    page.transcript.line_for = lambda key: page._nav.ref_for_number(int(str(key)))
    page.transcript.line_marker = page._editing.line_marker
    page.transcript.marker_action = page._editing.marker_action
    page.transcript.line_editor = page._editing.edit_line_by_number
    page.transcript.setAccessibleName(_tr("Transcript"))
    transcript_layout.addWidget(page.transcript, 1)

    page._nav.marks = page._reader.marks(header.id)
    page._nav.marked_lines = page._nav.saved_numbers(saved_sentences)
    page._nav.replace_window(lines, previous_at=previous_at, anchored=anchored)
    return transcript_layout


def _build_editor_and_actions(
    page: SessionPage, transcript_layout: QVBoxLayout
) -> None:
    ed = page.editor = SessionLineEditor(
        on_save=page._editing.save_edit,
        on_cancel=page._editing.cancel_edit,
        on_restore=page._editing.restore_edit,
        parent=page._transcript_pane,
    )
    page.editor_original, page.editor_translation = ed.original, ed.translation
    page.editor_language, page.editor_stale_hint = ed.language, ed.stale_hint
    page.as_heard, page.fix_transcript = ed.as_heard, ed.fix_transcript
    page.save_edit, page.cancel_edit, page.restore_edit = (
        ed.save_button,
        ed.cancel_button,
        ed.restore_button,
    )
    page.editor_original.textChanged.connect(page._editing.on_editor_original_changed)
    page.editor_translation.textChanged.connect(
        page._editing.on_editor_translation_changed
    )
    page.editor_language.activated.connect(
        lambda _i: setattr(page._editing, "_edit_language_touched", True)
    )
    page._editing.editor_widgets = (
        ed,
        page.editor_original,
        page.editor_translation,
        page.editor_language,
        page.fix_transcript,
    )
    for target in page._editing.editor_widgets:
        target.installEventFilter(page)
    page._save_strip_host = QWidget(page._transcript_pane)
    page._save_strip_slot = column(
        page._save_strip_host, margins=(16, 4, 16, 4), spacing=0
    )
    page._save_strip_host.hide()

    page._line_actions_bar = named(
        QWidget(page._transcript_pane), "session_page.line_actions_bar"
    )
    line_actions = QHBoxLayout(page._line_actions_bar)
    line_actions.setContentsMargins(16, 8, 16, 8)
    line_actions.setSpacing(8)

    def _action_btn(text: str, name: str, slot: Callable[[], object]) -> QPushButton:
        btn = named(QPushButton(text, page._line_actions_bar), name, kind="quiet")
        btn.setCursor(Qt.CursorShape.PointingHandCursor)
        btn.setEnabled(False)
        btn.hide()
        btn.clicked.connect(slot)
        return btn

    tr_saved = QApplication.translate
    page.show_as_heard = _action_btn(
        _tr("View original"), "session_page.view_original", page._editing.toggle_heard
    )
    page.adjust_line = _action_btn(
        _tr("Adjust"), "session_page.adjust_saved", page._editing.adjust_current_line
    )
    page.copy_clip = _action_btn(
        tr_saved("SavedSentences", "Copy audio clip"),
        "session_page.copy_audio_clip",
        partial(page._editing.export_current_clip, copy=True),
    )
    page.save_clip = _action_btn(
        tr_saved("SavedSentences", "Save audio clip…"),
        "session_page.save_audio_clip",
        partial(page._editing.export_current_clip, copy=False),
    )
    page.share_clip = _action_btn(
        tr_saved("SavedSentences", "Share for help…"),
        "session_page.share_for_help",
        page._editing.share_current_clip,
    )
    fill(
        line_actions,
        page.show_as_heard,
        page.adjust_line,
        page.copy_clip,
        page.save_clip,
        page.share_clip,
        1,
    )
    page._line_actions_bar.hide()
    fill(transcript_layout, ed, page._save_strip_host, page._line_actions_bar)
    page.transcript.selection.currentChanged.connect(
        lambda index: page._editing.selected_line(index.row())
    )
    page.transcript.edge_reached.connect(page._nav.load_adjacent_at_edge)
    page.transcript.installEventFilter(page)


def _build_review_panel(
    page: SessionPage,
    archive: SessionIndex,
    header: SessionHeader,
    *,
    saved_sentences: Sequence[SavedSentence],
    open_saved: bool,
    review_seen: bool,
) -> None:
    rail = page._saved_rail = SessionReviewPanel(
        recall_loader=lambda: session_recall(page._reader, header.id),
        initial_notes=header.notes,
        initial_key_words=header.key_words,
        on_notes_changed=lambda text: archive.update_session(header.id, notes=text),
        on_key_words_changed=lambda words: archive.update_session(
            header.id, key_words=words
        ),
        on_sort_new_words=page._layout.resort_new_words,
    )
    page._review_drawer = SessionReviewDrawer(rail, parent=page._review)
    page.quick_recall = rail.quick_recall
    page.quick_recall.line_wanted.connect(page.open_at_line)
    page.saved, page.new_words, page.unknown_words = (
        rail.saved,
        rail.new_words,
        rail.unknown_words,
    )
    for lst in (page.saved, page.new_words, page.unknown_words):
        lst.installEventFilter(page)
    page.notes, page.key_words = rail.notes, rail.key_words

    nav = page._nav
    nav.saved_from_marks = not saved_sentences
    if saved_sentences:
        for s in saved_sentences:
            nav.add_saved(
                two_line(s.original, s.translation),
                nav.sentence_number(s),
                s.id,
            )
    else:
        for text, line_number, sentence_id in saved_mark_entries(
            nav.marks,
            page._reader,
            header.id,
            nav.lines,
            nav.indexes_by_number,
            fallback_words=page._layout.fallback_new_words,
            learner=page._learner,
            edited_mark_text=edited_mark(),
        ):
            nav.add_saved(text, line_number, sentence_id)
    page.saved.itemActivated.connect(nav.open_saved)
    rail.sync_saved_visibility()
    page.saved_tab.setText(page._saved_tab_text(page.saved.count()))

    page._layout.saved_open = bool(
        open_saved or (not review_seen and page.saved.count() > 0)
    )
    if (
        page._layout.saved_open
        or page._layout.split_review()
        or (page._learner is None and page._layout.fallback_new_words)
    ):
        page._layout.ensure_new_words()

    page._review_layout.addWidget(page._review_drawer)
    page._review_layout.addWidget(page._transcript_pane, 1)
    page._layout.arrange_review()


def _bind_session_controls(
    page: SessionPage,
    *,
    open_saved: bool,
    at_line: int | None,
    playback_bar: SessionPlayback | None,
    playback_for: Callable[[str], SessionPlayback | None] | None,
) -> None:
    page.find_box.textChanged.connect(page._nav.find)
    page.find_box.returnPressed.connect(page._nav.find_next)
    for keys, slot in (
        ("[", lambda: page._nav.step_saved(-1)),
        ("]", lambda: page._nav.step_saved(1)),
        ("Ctrl+[", page.jump_previous_caption),
        ("Ctrl+]", page.jump_next_caption),
    ):
        QShortcut(QKeySequence(keys), page, slot)
    page._sync_window_tooltips()
    page._local_keys.watch(page, page._sync_window_tooltips)
    bind_window_keys(
        page,
        page._local_keys,
        {
            WindowAction.FIND: page._nav.show_find,
            WindowAction.BACK: page.back_wanted.emit,
            WindowAction.RENAME: page._focus_title,
        },
    )
    target_line = (
        at_line
        if at_line is not None
        else min(page._nav.marked_lines)
        if open_saved and page._nav.marked_lines
        else None
    )
    if target_line is not None:
        page._nav.open_at_line(target_line)
    if playback_bar is not None:
        page._playback.attach(playback_bar)
        playback_bar.play.installEventFilter(page)
    elif playback_for is not None:
        page._playback.connect_recorded()
