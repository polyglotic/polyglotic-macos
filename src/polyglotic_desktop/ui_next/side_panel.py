"""The caption window's inline session review."""

from __future__ import annotations

from collections.abc import Callable, Collection
from typing import TYPE_CHECKING

from PySide6.QtCore import QRect, QSize, Qt, QTimer, Signal
from PySide6.QtGui import (
    QCursor,
    QHideEvent,
    QKeyEvent,
    QPaintEvent,
    QResizeEvent,
    QShowEvent,
    QWheelEvent,
)
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QPushButton,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from polyglotic_desktop.core.collections import CollectionKind, CollectionStore
from polyglotic_desktop.core.learning.vocabulary import Changed
from polyglotic_desktop.core.listening.line_keys import LineKey
from polyglotic_desktop.core.listening.sources import SourceId, SourceLabel
from polyglotic_desktop.core.listening.timing import CaptionId
from polyglotic_desktop.core.listening.window_actions import WindowAction
from polyglotic_desktop.core.shared import EntryId
from polyglotic_desktop.ui_next.kit import above_all, style
from polyglotic_desktop.ui_next.kit.above_all import CaptionTopLevel
from polyglotic_desktop.ui_next.kit.form import column, fill, named, note
from polyglotic_desktop.ui_next.kit.glyphs import Glyph
from polyglotic_desktop.ui_next.kit.line_actions import (
    LocalKeys,
    SavedOccurrences,
    attach_icon_tooltip,
    bind_window_keys,
)
from polyglotic_desktop.ui_next.line_karaoke import LineSpeaker
from polyglotic_desktop.ui_next.panel_cards import SavedCard, SavedCardKeys
from polyglotic_desktop.ui_next.panel_glass import (
    PanelResizeGrip,
    PanelReveal,
    build_tab_strip,
    header_glyph_button,
    paint_glass_surface,
)
from polyglotic_desktop.ui_next.panel_saved import (
    PanelSavedView,
    PanelWordsList,
    SourceChipBar,
)
from polyglotic_desktop.ui_next.render.caption_marks import Learner
from polyglotic_desktop.ui_next.render.live_pill import LivePill, live_tip
from polyglotic_desktop.ui_next.session_playback import SessionPlayback
from polyglotic_desktop.ui_next.side_panel_parts.controls import SidePanelControls
from polyglotic_desktop.ui_next.side_panel_parts.lifecycle import SidePanelLifecycle
from polyglotic_desktop.ui_next.side_panel_parts.recording import SidePanelRecording
from polyglotic_desktop.ui_next.side_panel_parts.saved import SidePanelSaved
from polyglotic_desktop.ui_next.surfaces.transcript_controls import make_search_edit
from polyglotic_desktop.ui_next.surfaces.transcript_surface import (
    close_host_save_strip,
    create_mark_feedback,
    create_viewing_mode,
    current_display,
)
from polyglotic_desktop.ui_next.transcript_canvas import CaptionLineCanvas
from polyglotic_desktop.ui_next.transcript_editing import TranscriptEditing
from polyglotic_desktop.ui_next.views.caption_window import CaptionLook
from polyglotic_desktop.ui_next.views.captions import Line
from polyglotic_desktop.ui_next.views.panel_placement import docked_panel_opacity
from polyglotic_desktop.ui_next.views.side_panel import PanelSources, PanelTranscript


def _tr(text: str) -> str:
    return QApplication.translate("SidePanel", text)


def _button(text: str, action: Callable[[], None]) -> QPushButton:
    button = QPushButton(text)
    button.clicked.connect(action)
    return button


if TYPE_CHECKING:
    from polyglotic_desktop.app.transcript_player import RecordedSession
    from polyglotic_desktop.ports.history import SessionIndex
    from polyglotic_desktop.ui_next.save_strip import SaveStripWidget
    from polyglotic_desktop.ui_next.selection_reading import SelectionReading
    from polyglotic_desktop.ui_next.views.placement import Rect


class SidePanel(above_all.DockedPanel):
    close_requested = Signal()
    visibility_changed = Signal(object)
    popout_requested = Signal()
    popout_session_requested = Signal()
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
        self._host = host
        self._in_study = False
        self._local_keys = local_keys or LocalKeys()
        self.learner = learner
        self.you = you
        self.setObjectName("caption.side_panel")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self.setAccessibleName(_tr("Side panel"))
        self.model = PanelTranscript()
        self.save_strip: SaveStripWidget | None = None
        self.collections: CollectionStore | None = None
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
        self.controls = SidePanelControls(self)
        self.recording = SidePanelRecording(self)
        self.lifecycle = SidePanelLifecycle(self, look)

        layout = column(self, margins=(4, 6, 4, 6), spacing=6)
        self._build_header(layout, look)
        self._build_body(layout, learner, you, saved)
        self._build_footer(layout)
        self.saved = SidePanelSaved(self, learner, looked_up=looked_up)

        self.refresh_timer = QTimer(self, singleShot=True)
        self.refresh_timer.timeout.connect(self.lifecycle.refresh_pending)
        self.dock_reveal = PanelReveal(self, host)
        self._reveal_on_show = False
        self.resize_grip = PanelResizeGrip(self, host)
        self.resize_grip.resized.connect(self.width_changed.emit)
        self.select_tab("saved")
        self.lifecycle.apply_surface()
        self._local_keys.watch(self, self.controls.sync_controls)
        bind_window_keys(
            self,
            self._local_keys,
            {
                WindowAction.FIND: self.controls.focus_search,
                WindowAction.BACK: self.controls.back_by_key,
            },
        )

    def _build_header(self, layout: QVBoxLayout, look: CaptionLook) -> None:
        header = QHBoxLayout()
        header.setSpacing(1)
        layout.addLayout(header)
        tab_frame, self.tabs = build_tab_strip(
            self,
            (
                ("transcript", _tr("Transcript")),
                ("words", _tr("Words")),
                ("saved", _tr("Saved")),
            ),
            self._on_tab_clicked,
        )
        self.local_view = create_viewing_mode(
            self, look, "caption.side_panel.view", compact=True
        )
        self.local_view.changed.connect(self.apply_view)
        self.popout_button = header_glyph_button(
            Glyph.SHOW_IN_TRANSCRIPT,
            self,
            "caption.side_panel.popout",
            _tr("Open in Polyglotic"),
            self.popout_requested.emit,
        )
        self.popout_session_button = header_glyph_button(
            Glyph.EXPORT,
            self,
            "caption.side_panel.popout_session",
            QApplication.translate("SessionPage", "Pop out"),
            self.popout_session_requested.emit,
        )
        self.close_button = header_glyph_button(
            Glyph.CLOSE,
            self,
            "caption.side_panel.close",
            _tr("Close side panel"),
            self.close_requested.emit,
        )
        fill(
            header,
            tab_frame,
            1,
            self.local_view.button,
            self.popout_button,
            self.close_button,
        )

    def _build_body(
        self,
        layout: QVBoxLayout,
        learner: Learner | None,
        you: SourceLabel,
        saved: SavedOccurrences,
    ) -> None:
        self.source_bar = SourceChipBar(self)
        self.source_bar.source_chosen.connect(self.select_source)
        self.search = make_search_edit(
            self,
            _tr("Find in transcript"),
            clear_label=QApplication.translate("Words", "Clear search"),
        )
        self.search.textChanged.connect(self.controls.search)
        self.search.returnPressed.connect(self.controls.jump_first_match)
        self.search_status = note("", "caption.side_panel.search_status", hidden=True)
        self.search_status.setParent(self)
        self.body = QStackedWidget()
        search_row = QHBoxLayout()
        search_row.setContentsMargins(0, 0, 0, 0)
        search_row.setSpacing(4)
        search_row.addWidget(self.search, 1)
        search_row.addWidget(self.popout_session_button)
        fill(layout, self.source_bar, search_row, self.search_status)
        layout.addWidget(self.body, 1)

        self.saved_view = PanelSavedView(self)
        self.saved_view.card_selected.connect(
            lambda c: self.saved.saved_card_selected(c)
        )
        self.saved_view.play_wanted.connect(self.controls.play_saved_line)
        self.saved_view.reveal_wanted.connect(self._reveal_saved_line)
        self.saved_view.copy_wanted.connect(
            lambda line: self.controls.copy_line(line.key, "both")
        )
        self.saved_view.unsave_wanted.connect(self._unsave_line)
        self.saved_view.adjust_wanted.connect(self._adjust_saved_line)
        self.saved_view.collection_wanted.connect(self._open_collection_menu)
        self.saved_view.edit_committed.connect(
            lambda ln, o, t, f: self.saved.edit_saved_line(ln, o, t, f)
        )
        self.saved_view.edit_restored.connect(
            lambda line: (
                self.canvas.editing.commit_saved(line, "", "", restore=True)
                if self.canvas.editing is not None
                else None
            )
        )
        self._build_canvas(learner, you, saved)
        self._editor_slot = column()
        layout.addLayout(self._editor_slot)
        self.words = PanelWordsList(self)
        self.words.currentRowChanged.connect(self.controls.sync_controls)
        self.words.save_changed.connect(self._on_word_save_changed)
        self.words.reveal_wanted.connect(self._on_reveal_word_row)
        self.words.expanded_changed.connect(self.controls.sync_controls)
        self.empty_words = note(_tr("No new words this session yet"), role="Dim")
        self.empty_words.setAlignment(Qt.AlignmentFlag.AlignCenter)
        for page in (self.saved_view, self.canvas, self.words, self.empty_words):
            self.body.addWidget(page)

    def _build_canvas(
        self, learner: Learner | None, you: SourceLabel, saved: SavedOccurrences
    ) -> None:
        self.canvas = CaptionLineCanvas(
            self.model,
            learner,
            you,
            self,
            self.local_view.look,
            saved,
            local_keys=self._local_keys,
        )
        self.canvas.set_display(current_display(self.local_view))
        self.mark_feedback = create_mark_feedback(
            self, self.canvas, background=lambda: self.local_view.look.background
        )
        self.canvas._line_bookmarks.on_unsave_finalized = (
            self._remove_unsaved_from_collections
        )
        if learner is not None:
            from polyglotic_desktop.ui_next.save_strip_hosts import (
                open_side_panel_strip,
            )

            self.canvas.on_save_strip = lambda line: open_side_panel_strip(
                self, line_key=line.key
            )
            self.canvas.on_drag_select = lambda a, b, c, d: open_side_panel_strip(
                self, char_selection=(a, b, c, d)
            )
            self.canvas.editing = TranscriptEditing(
                host_widget=self,
                canvas=self.canvas,
                model=lambda: self.model,
                mount_editor=self.mount_editor,
                reveal_saved=self.reveal_saved_copy,
                refresh=self.refresh,
            )
            self.canvas.line_marker = self.canvas.editing.marker
        self.canvas.line_clicked.connect(self.controls.select_line)
        self.canvas.copy_wanted.connect(self.controls.copy_line)
        self.canvas.saved_changed.connect(self.refresh)
        self.canvas.scrolled.connect(self.controls.on_canvas_scrolled)
        self.canvas.recorded_listen = self.recording.listen
        self.canvas.has_recorded_line = self.recording.has_recorded_line
        self.canvas.is_recorded_playing = self.recording.is_playing

    def _build_footer(self, layout: QVBoxLayout) -> None:
        self.player_box = named(
            QFrame(self), "caption.side_panel.player_box", panelFooter=True
        )
        self.player_slot = column(self.player_box)
        self.player_box.hide()
        layout.addWidget(self.player_box)

        self.footer = footer = QHBoxLayout()
        footer.setSpacing(6)
        layout.addLayout(footer)
        self.previous = _button("‹", lambda: self.controls.step(-1))
        self.next = _button("›", lambda: self.controls.step(1))
        attach_icon_tooltip(self.previous)
        attach_icon_tooltip(self.next)
        self.step_count = note(
            "", "caption.side_panel.step_count", wrap=False, hidden=True
        )
        self.reveal_button = _button(
            _tr("Show in transcript"), self.controls.reveal_selection
        )
        self.back = _button(_tr("Back"), self.controls.return_to_previous)
        self.live = named(LivePill(self), "side_panel.back_to_live")
        self.live.setText(self.controls.live_text, self.controls.live_short)
        self.live.clicked.connect(self.go_live)
        self.footer_controls = (
            self.previous,
            self.next,
            self.step_count,
            self.reveal_button,
            self.back,
        )
        fill(footer, *self.footer_controls, 1, self.live)

        self.review_box = named(QWidget(), "caption.side_panel.review")
        column(self.review_box)
        self.review_box.hide()
        layout.addWidget(self.review_box)

    @property
    def saved_cards(self) -> list[SavedCard]:
        return self.saved_view.cards

    @property
    def source_chips(self) -> dict[SourceId | None, QPushButton]:
        return self.source_bar.chips

    def mount_editor(self, editor: QWidget) -> None:
        self._editor_slot.addWidget(editor)

    def close_save_strip(self) -> None:
        close_host_save_strip(self, self.canvas)

    def _adjust_saved_line(self, line: Line) -> None:
        from polyglotic_desktop.ui_next.save_strip_hosts import open_side_panel_strip

        open_side_panel_strip(self, adjust=line)

    def reveal_saved_copy(self, line: Line) -> None:
        self.select_tab("saved")
        self.controls.selected = line.key
        self.controls.selected_word_entry = None
        self.canvas.focused_line = line.key
        self.saved_view.reveal_card(line.key)
        self.controls.sync_controls()

    @property
    def docked_glass(self) -> bool:
        return not self._in_study

    def dock_rect(self, caption: Rect, area: Rect, width: int | None) -> Rect:
        from polyglotic_desktop.ui_next.caption.panel_paint import panel_insets
        from polyglotic_desktop.ui_next.views.panel_placement import panel_place

        insets = panel_insets(self.lifecycle.look.background)
        return panel_place(
            caption,
            area,
            can_move=not QApplication.platformName().startswith("wayland"),
            preferred_width=width,
            inset_top=insets.top,
            inset_bottom=insets.bottom,
        )

    def place_dock(self, dock: QRect, old_size: QSize, old_caption: QRect) -> None:
        self.dock_reveal.settle()
        self._reveal_on_show = self.isHidden()
        if self._host.size() == old_size and self._host.caption_rect() != old_caption:
            QApplication.sendEvent(self._host, QResizeEvent(old_size, old_size))
        self.setGeometry(dock)
        self.resize_grip.place()

    @property
    def glass_opacity(self) -> float:
        return docked_panel_opacity(self.lifecycle.look)

    def paintEvent(self, event: QPaintEvent) -> None:
        if self.docked_glass:
            paint_glass_surface(self, self._host, self.lifecycle.look)
        else:
            super().paintEvent(event)

    def view_state(self) -> dict[str, object]:
        return {
            "tab": self.controls.tab,
            "anchor": self.model.scroll.anchor,
            "saved_scroll": self.saved_view.scroll_area.verticalScrollBar().value(),
            "words_scroll": self.words.verticalScrollBar().value(),
            "words_row": self.words.currentRow(),
        }

    def restore_view_state(self, state: dict[str, object]) -> None:
        self.lifecycle.restore_view_state(state)

    def set_in_study(self, shown: bool) -> None:
        if self._in_study == shown:
            return
        self._in_study = shown
        self._reveal_on_show = False
        self.dock_reveal.settle()
        self.close_button.setVisible(not shown)
        self.popout_button.setVisible(not shown)
        self.resize_grip.setVisible(not shown)
        self.lifecycle.apply_surface()

    def wheelEvent(self, event: QWheelEvent) -> None:
        event.accept()

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        self.dock_reveal.settle()
        self.resize_grip.place()
        self.mark_feedback.place_undo()
        self.controls.fit_live_pill()

    def showEvent(self, event: QShowEvent) -> None:
        self.lifecycle.flush_pending_appearance()
        super().showEvent(event)
        if self._reveal_on_show:
            self._reveal_on_show = False
            self.dock_reveal.open_from_seam()
        self.visibility_changed.emit(self._host)
        self.resize_grip.place()
        self.controls.fit_live_pill()
        self.recording.poll()

    def hideEvent(self, event: QHideEvent) -> None:
        self.mark_feedback.stop()
        self.local_view.dismiss()
        self.close_save_strip()
        self.controls.stop_listen()
        self.recording.poll_timer.stop()
        self.dock_reveal.settle()
        self.recording.clear()
        super().hideEvent(event)
        self.visibility_changed.emit(self._host)

    # -- source, look, refresh, review, reset -----------------------------------------

    def follow(self, sources: PanelSources) -> None:
        self.lifecycle.follow(sources)

    def apply_view(self) -> None:
        self.canvas.set_display(current_display(self.local_view))
        self.local_view.restyle()
        self.mark_feedback.restyle(self.local_view.look.background)

    def select_source(self, source: SourceId | None) -> None:
        self.lifecycle.select_source(source)

    def follow_look(self, look: CaptionLook) -> None:
        self.lifecycle.follow_look(look)

    def set_live_keys(self, keys: str) -> None:
        self.live.set_key(keys)
        self.live.setToolTip(live_tip(keys))
        if self.recording.player is not None:
            self.recording.player.sync_live_pill_height()
        self.controls.fit_live_pill()

    def set_theme(self, theme: style.Theme) -> None:
        if theme == self.lifecycle.theme:
            return
        self.lifecycle.theme = theme
        if not self.isVisible():
            self.lifecycle.surface_dirty = True
            return
        if not self.docked_glass:
            self.lifecycle.apply_surface()

    def dictionary_ready(self) -> None:
        self.canvas.dictionary_ready()
        self.saved.words.dictionary_ready()
        self.saved.words_revision = -1
        self.refresh_soon()

    def learning_changed(self, what: str) -> None:
        self.canvas.learning_changed(what)
        self.saved.words_revision = -1
        if what == Changed.SAVED_WORDS.value:
            self.saved.saved_words_dirty = True
            if not self.refresh_timer.isActive():
                self.refresh_timer.start()
        else:
            self.refresh_soon()

    def word_looked_up(self) -> None:
        self.saved.words_revision = -1
        self.refresh_soon()

    def refresh_soon(self) -> None:
        if self.isVisible() and not self.refresh_timer.isActive():
            self.refresh_timer.start()

    def refresh(self) -> None:
        self.lifecycle.refresh()

    def review(self, caption_id: CaptionId | None) -> bool:
        return self.lifecycle.review(caption_id)

    def reset_session(self) -> None:
        self.lifecycle.reset_session()

    def shutdown(self) -> None:
        self.lifecycle.shutdown()

    # -- navigation & controls --------------------------------------------------------

    def _on_tab_clicked(self) -> None:
        sender = self.sender()
        if isinstance(sender, QPushButton) and isinstance(
            key := sender.property("tabKey"), str
        ):
            self.select_tab(key)

    def select_tab(self, tab: str) -> None:
        self.controls.return_to = self.controls.word_walk = None
        self.controls.display_tab(tab)
        self.lifecycle.sync_tab_surface()

    def _reveal_saved_line(self, line: Line) -> None:
        self.controls.return_to, self.controls.word_walk = ("saved", line.key, -1), None
        self.controls.show_line(line)

    def reveal(self, caption_id: CaptionId) -> bool:
        return self.controls.reveal(caption_id)

    def edit_line(self, caption_id: CaptionId) -> bool:
        return self.controls.edit_line(caption_id)

    def go_live(self) -> None:
        self.controls.go_live()

    def saved_card_keys(self) -> SavedCardKeys:
        label = self._local_keys.line_key_label
        return SavedCardKeys(
            show=label(LineKey.SHOW_IN_TRANSCRIPT),
            edit=label(LineKey.EDIT),
            copy=label(LineKey.COPY),
            save=label(LineKey.SAVE),
            play=label(LineKey.LISTEN),
        )

    def control_keys(self) -> tuple[str, str, str, str, str]:
        w, ln = self._local_keys.window_key_label, self._local_keys.line_key_label
        return (
            w(WindowAction.SIDE_PANEL),
            w(WindowAction.OPEN),
            w(WindowAction.BACK),
            ln(LineKey.PREVIOUS_SAVED),
            ln(LineKey.NEXT_SAVED),
        )

    def _remove_unsaved_from_collections(self, lang: str, sid: str) -> None:
        if self.collections is not None:
            self.collections.remove_item(CollectionKind.SENTENCE, lang, sid)

    def sentence_collections(
        self, store: CollectionStore, lang: str, sid: str
    ) -> tuple[str, ...]:
        names = {c.id: c.name for c in store.list_collections()}
        ids = store.collections_for_item(CollectionKind.SENTENCE, lang, sid)
        return tuple(names[cid] for cid in ids if cid in names)

    def _open_collection_menu(self, line: Line) -> None:
        if (store := self.collections) is None or (
            target := self.saved.sentence_target(line)
        ) is None:
            return
        from polyglotic_desktop.ui_next.collections.picker import build_collection_menu

        lang, sid = target
        build_collection_menu(
            store,
            kind=CollectionKind.SENTENCE,
            language=lang,
            item_id=sid,
            parent=self,
            on_changed=self.saved.render_saved_cards,
        ).popup(QCursor.pos())

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if self._handle_key_press(event):
            return
        super().keyPressEvent(event)

    def _handle_key_press(self, event: QKeyEvent) -> bool:
        c = self.controls
        win = self._local_keys.window_action(self, event)
        if win is WindowAction.FIND:
            c.focus_search()
            event.accept()
            return True
        if win is WindowAction.BACK and c.back_by_key():
            event.accept()
            return True
        act = self._local_keys.line_action(self, event)
        if act is LineKey.EDIT:
            if c.tab == "transcript" and self.canvas.editing is not None:
                self.canvas.editing.edit_focused()
                event.accept()
                return True
            if c.tab == "saved" and (sel := c.saved_selection()) is not None:
                for card in self.saved_cards:
                    if card.saved_word is None and card.line.key == sel.key:
                        card.open_editor()
                        event.accept()
                        return True
        if act is LineKey.LISTEN and c.listen_by_key():
            event.accept()
            return True
        if act is LineKey.SHOW_IN_TRANSCRIPT and c.tab in ("saved", "words"):
            c.reveal_selection()
            event.accept()
            return True
        if (
            c.tab == "transcript"
            and self.recording.player is not None
            and self.recording.player.handle_arrow_key(event)
        ):
            return True
        if c.tab in ("transcript", "words"):
            plain = not event.modifiers()
            if act is LineKey.PREVIOUS_SAVED or (
                plain and event.key() == Qt.Key.Key_BracketLeft
            ):
                c.step(-1)
                event.accept()
                return True
            if act is LineKey.NEXT_SAVED or (
                plain and event.key() == Qt.Key.Key_BracketRight
            ):
                c.step(1)
                event.accept()
                return True
        return False

    # -- words & saved ----------------------------------------------------------------

    def _on_word_save_changed(self) -> None:
        self.saved.words_revision, self.saved.saved_words_dirty = -1, True
        self.refresh()

    def _on_reveal_word_row(self, _widget: object) -> None:
        self.controls.word_walk = None
        self.controls.reveal_word(0)

    def use_line_speaker(
        self, speaker: LineSpeaker | None, reading: SelectionReading | None = None
    ) -> None:
        self.saved.use_line_speaker(speaker, reading)

    def _unsave_line(self, line: Line) -> None:
        self.canvas.save_line(line)
        self.refresh()
