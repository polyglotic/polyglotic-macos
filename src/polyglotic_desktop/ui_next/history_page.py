"""The kept-session index shown from Learning > History."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import Future
from datetime import UTC, datetime
from typing import TYPE_CHECKING, ClassVar, Protocol

from PySide6.QtCore import (
    QEvent,
    QObject,
    QPoint,
    QSignalBlocker,
    QSize,
    Qt,
    QTimer,
    QTimeZone,
    Signal,
)
from PySide6.QtGui import QCloseEvent, QKeyEvent, QShowEvent
from PySide6.QtWidgets import (
    QApplication,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QPushButton,
    QStackedWidget,
    QToolButton,
    QWidget,
)

from polyglotic_desktop.core.collections import CollectionStore
from polyglotic_desktop.core.history import KeepFor, Retention
from polyglotic_desktop.core.listening.window_actions import WindowAction
from polyglotic_desktop.dialog_widgets import single_shot_weak
from polyglotic_desktop.os_words import pc_or_mac
from polyglotic_desktop.ports.history import LineRef, SessionHeader, SessionIndex
from polyglotic_desktop.ui_next.explain import DescribedCombo
from polyglotic_desktop.ui_next.history.delegate import (
    AUDIO_ROLE as _AUDIO_ROLE,
)
from polyglotic_desktop.ui_next.history.delegate import DayHeading as _DayHeading
from polyglotic_desktop.ui_next.history.delegate import (
    HistoryItemDelegate as _HistoryItemDelegate,
)
from polyglotic_desktop.ui_next.history.delegate import RowMetrics as _RowMetrics
from polyglotic_desktop.ui_next.history.delegate import SessionRow as _SessionRow
from polyglotic_desktop.ui_next.history.delegate import (
    tile_background as _tile_background,
)
from polyglotic_desktop.ui_next.history.page_ops import (
    HistoryIndex,
    HistoryUndoState,
    saved_sentences_for,
    unique_vocabularies,
)
from polyglotic_desktop.ui_next.history.retention import (
    confirm_delete_sessions,
    confirm_discard_on_quit,
    confirm_quit_with_failed_discard,
    delete_sessions_flow,
    existing_action_finished,
    finish_existing_action,
    keep_policy_label,
    start_existing_action,
)
from polyglotic_desktop.ui_next.history.row_builder import (
    DisplayCacheEntry,
    DisplayCacheKey,
    apply_audio_marks,
    formatted_size,
    visible_session_ids,
)
from polyglotic_desktop.ui_next.history.ui import (
    build_history_ui,
    build_row_menu,
    clear_tile_actions,
    detach_session,
    handle_event_filter,
    open_session_page,
    start_rename,
    sync_tile_actions,
)
from polyglotic_desktop.ui_next.history_groups import archive_source_name
from polyglotic_desktop.ui_next.history_tile_actions import HistoryTileActions
from polyglotic_desktop.ui_next.kit import style
from polyglotic_desktop.ui_next.kit.form import choose_data, say
from polyglotic_desktop.ui_next.kit.line_actions import LocalKeys
from polyglotic_desktop.ui_next.kit.list_keys import (
    focus_is_typing,
    is_delete_key,
    is_select_all_key,
    is_undo_key,
)
from polyglotic_desktop.ui_next.kit.toast import current_toast
from polyglotic_desktop.ui_next.line_karaoke import LineSpeaker
from polyglotic_desktop.ui_next.save_folder import SaveFolder
from polyglotic_desktop.ui_next.session_page import SessionPage
from polyglotic_desktop.ui_next.session_playback import SessionPlayback
from polyglotic_desktop.ui_next.views.caption_window import CaptionLook
from polyglotic_desktop.ui_next.views.history_tiles import (
    TILE_GAP_Y_PX,
    TILE_PAD_X_PX,
    TILE_PAD_Y_PX,
)
from polyglotic_desktop.ui_next.views.lookup import Learner

if TYPE_CHECKING:
    from PySide6.QtWidgets import QLineEdit, QVBoxLayout

    from polyglotic_desktop.core.learning.sentences import SavedSentence
    from polyglotic_desktop.core.learning.vocabulary import Vocabulary
    from polyglotic_desktop.ui_next.lookup_card import LookupCard
    from polyglotic_desktop.ui_next.selection_reading import SelectionReading

__all__ = [
    "TILE_GAP_Y_PX",
    "TILE_PAD_X_PX",
    "TILE_PAD_Y_PX",
    "_AUDIO_ROLE",
    "HistoryPage",
    "_DayHeading",
    "_HistoryItemDelegate",
    "_HistoryLearner",
    "_RowMetrics",
    "_SessionRow",
    "_tile_background",
    "delete_failed_notice",
    "storage_failed_notice",
]

_AudioRead = Future[tuple[set[str], set[str]]]


def _tr(text: str) -> str:
    return QApplication.translate("HistoryPage", text)


def storage_failed_notice() -> str:
    return _tr("History could not finish saving this session.")


def delete_failed_notice() -> str:
    return _tr("Could not delete the session. Try again.")


class _HistoryLearner(Learner, Protocol):
    @property
    def every(self) -> Sequence[Learner]: ...


class HistoryPage(QWidget):
    """A cheap, item-view-backed list: Qt creates only visible row delegates."""

    BATCH_SIZE = 1000
    _formatted_size = staticmethod(formatted_size)
    session_wanted = Signal(str)
    collection_requested = Signal(str)
    line_edited = Signal(object, object)
    links_wanted = Signal(bool)
    session_header_collapsed_changed = Signal(bool)
    recent_sessions_changed = Signal()
    _keep_finished = Signal(object)
    _delete_finished = Signal(object)
    _shared_display_cache: ClassVar[dict[DisplayCacheKey, DisplayCacheEntry]] = {}

    _pages: QStackedWidget
    _index_page: QWidget
    _index_layout: QVBoxLayout
    _heading_label: QLabel
    kept: QLabel
    change: QPushButton
    keep_for: DescribedCombo
    keep_question: QWidget
    delete_existing: QPushButton
    keep_existing: QPushButton
    search: QLineEdit
    has_saved: QToolButton
    space: QLabel
    search_match: QLabel
    list: QListWidget
    _delegate: _HistoryItemDelegate
    tile_actions: HistoryTileActions
    no_matches: QLabel
    empty: QWidget
    start_captioning: QPushButton

    def __init__(
        self,
        archive: SessionIndex,
        *,
        retention_changed: Callable[[Retention], None] | None = None,
        retention_display_changed: Callable[[KeepFor], None] | None = None,
        prepare_keep_existing: Callable[[], Future[bool]] | None = None,
        prepare_delete_existing: Callable[[], Future[bool]] | None = None,
        supersede_discard: Callable[[str], None] | None = None,
        retention: Retention | None = None,
        now: datetime | Callable[[], datetime] | None = None,
        zone: QTimeZone | None = None,
        start_captioning: Callable[[], None] | None = None,
        save_folder: SaveFolder | None = None,
        caption_look: Callable[[], CaptionLook] | None = None,
        learner: _HistoryLearner | None = None,
        card: LookupCard | None = None,
        say_it: SelectionReading | None = None,
        source_name: Callable[[str], str] | None = None,
        is_live: Callable[[str], bool] | None = None,
        open_live_session: Callable[[str], bool] | None = None,
        open_keep_settings: Callable[[], None] | None = None,
        local_keys: LocalKeys | None = None,
        on_collection: Callable[[str], None] | None = None,
        session_header_collapsed: bool = False,
    ) -> None:
        super().__init__()
        self.archive = archive
        self._session_header_collapsed = bool(session_header_collapsed)
        self._local_keys, self._on_collection = local_keys or LocalKeys(), on_collection
        self._session_collections: dict[str, tuple[str, ...]] = {}
        self.collections: CollectionStore | None = None
        self._on_collections_changed: Callable[[], None] | None = None
        self._save_folder, self._caption_look = save_folder, caption_look
        self._learner, self._card, self._say_it = learner, card, say_it
        self._source_name = source_name or archive_source_name
        self._is_live, self._open_live_session = is_live, open_live_session
        self._editing = self._embedded_in_library = False
        self.read_audio: Callable[[tuple[str, ...]], _AudioRead] | None = None
        self._audio_read: _AudioRead | None = None
        self._recorded_audio: set[str] = set()
        self._marked_audio: set[str] = set()
        self._audio_timer = QTimer(self, singleShot=True)
        self._audio_timer.timeout.connect(self._read_visible_audio)
        self.line_speaker: LineSpeaker | None = None
        self.playback_for: Callable[[str], SessionPlayback | None] = lambda _: None
        self.detach_deleted_session: Callable[[str], None] = lambda _: None
        self.finish_deleted_recording: Callable[[str], None] = lambda _: None
        self.finish_deleted_recording_on_close: Callable[[str], None] | None = None
        self.session: SessionPage | None = None
        self._open_session_ids: frozenset[str] = frozenset()
        self._seen_reviews: set[str] = set()
        self._undo = HistoryUndoState()
        self._retention = retention or Retention()
        self._finite_choice_pending = self._retention.keep_for in (
            KeepFor.DAYS_7,
            KeepFor.DAYS_30,
        )
        self._retention_changed = retention_changed
        self._retention_display_changed = retention_display_changed
        self._prepare_keep_existing = prepare_keep_existing
        self.prepare_delete_existing = prepare_delete_existing
        self._supersede_discard = supersede_discard
        self._pending_keep: Future[bool] | None = None
        self._pending_delete: Future[bool] | None = None
        self._keep_deadline = QTimer(self, singleShot=True, interval=5_000)
        self._keep_deadline.timeout.connect(self._cancel_unclaimed_keep)
        done = existing_action_finished
        self._keep_finished.connect(lambda p: done(self, p, keep=True))
        self._delete_finished.connect(lambda p: done(self, p, keep=False))
        self._clock = (
            (lambda: datetime.now(UTC))
            if now is None
            else now
            if callable(now)
            else lambda: now
        )
        self._zone = zone or QTimeZone.systemTimeZone()
        self._index = HistoryIndex(
            archive,
            batch_size=self.BATCH_SIZE,
            source_name=self._source_name,
            is_live=is_live,
            clock=self._clock,
            zone=self._zone,
        )
        self._day_timer = QTimer(self, interval=60_000)
        self._day_timer.timeout.connect(self._refresh_day)
        self._day_timer.start()
        self._hovered_row: int | None = None
        self._action_row: int | None = None
        self._session_host_open: Callable[[SessionPage], None] | None = None
        self._session_host_close: Callable[[SessionPage], None] | None = None
        build_history_ui(self, start_captioning, open_keep_settings, on_collection)
        self.refresh()
        if self._finite_choice_pending:
            self.keep_question.show()

    @property
    def _members(self) -> dict[str, tuple[SessionHeader, ...]]:
        return self._index.members

    def _vocabularies(self) -> tuple[Vocabulary, ...]:
        return unique_vocabularies(self._learner)

    @property
    def session_header_collapsed(self) -> bool:
        return self._session_header_collapsed

    def set_session_header_collapsed(self, collapsed: bool) -> None:
        """Remember the session header collapse state and emit when it changes."""
        collapsed = bool(collapsed)
        if collapsed == self._session_header_collapsed:
            return
        self._session_header_collapsed = collapsed
        self.session_header_collapsed_changed.emit(collapsed)

    def _saved_sentences(self, session_id: str) -> tuple[SavedSentence, ...]:
        return saved_sentences_for(self._learner, session_id)

    def _show_keep_choice(self) -> None:
        self.kept.setText(
            keep_policy_label(
                self.keep_for.currentData(), pending=self._finite_choice_pending
            )
        )

    def discard_on_quit(self) -> bool:
        return confirm_discard_on_quit(self.window())

    def quit_with_failed_discard(self) -> bool:
        return confirm_quit_with_failed_discard(self.window())

    def rename_current(self) -> None:
        if (session_id := self._selected_id()) is not None:
            self.rename_session(session_id)

    def rename_session(self, session_id: str) -> None:
        start_rename(self, session_id)

    def _renamed(self, item: QListWidgetItem) -> None:
        session_id = item.data(Qt.ItemDataRole.UserRole)
        if session_id and self._editing:
            for member in self._index.members[session_id]:
                self.archive.update_session(member.id, title=item.text())

    def _editor_closed(self) -> None:
        if not self._editing:
            return
        session_id = self._selected_id()
        self._editing = False
        self._delegate.editing_row = None
        self._delegate.editing_title_h = 0
        self.refresh()
        self._select_session(session_id)

    def _delete_from_tile(self, session_id: str) -> None:
        selected = self._selected_session_ids()
        self.delete_sessions(
            selected if len(selected) > 1 and session_id in selected else (session_id,)
        )

    def delete_current(self) -> None:
        if selected := self._selected_session_ids():
            self.delete_sessions(selected)
        elif (session_id := self._selected_id()) is not None:
            self.delete_sessions((session_id,))

    def delete_session(self, session_id: str) -> None:
        self.delete_sessions((session_id,))

    def _confirm_delete_sessions(
        self, count: int, *, excluded_live: int = 0, collections: Sequence[str] = ()
    ) -> tuple[bool, bool]:
        parent = (
            self.session
            if self.session is not None and self.session.isVisible()
            else self.window()
        )
        return confirm_delete_sessions(
            parent, count, excluded_live=excluded_live, collections=collections
        )

    def delete_sessions(self, session_ids: Sequence[str]) -> None:
        delete_sessions_flow(self, session_ids)

    def undo_delete(self) -> bool:
        return self._undo.undo()

    def _finalize_pending_undo(self, *, closing: bool = False) -> None:
        session_ids, finish_undo, finalize = self._undo.drain()
        if finish_undo is not None:
            finish_undo(closing)
        elif finalize is not None:
            finalize()
        if (toast := current_toast()) and (
            bool(session_ids) or toast.text() == _tr("Session deleted — Undo")
        ):
            toast.dismiss()

    def prepare_delete_all(self) -> tuple[str, ...]:
        self._close_session()
        session_ids, _, finalize = self._undo.drain()
        if finalize is not None:
            finalize()
        if (toast := current_toast()) and session_ids:
            toast.dismiss()
        return session_ids

    def _set_members_kept(self, session_id: str, kept: bool) -> None:
        if members := self._index.members.get(session_id):
            for member in members:
                if kept and self._supersede_discard is not None:
                    self._supersede_discard(member.id)
                self.archive.set_session_kept(member.id, kept)
            self.refresh()
            self._select_session(session_id)

    def keep_current(self) -> None:
        if (session_id := self._selected_id()) is not None:
            self.keep_session(session_id)

    def keep_session(self, session_id: str) -> None:
        self._set_members_kept(session_id, True)

    def toggle_keep_session(self, session_id: str) -> None:
        if members := self._index.members.get(session_id):
            self._set_members_kept(session_id, not all(m.keep for m in members))

    def _refresh_pin_state(self) -> None:
        selected, scroll = self._selected_id(), self.list.verticalScrollBar().value()
        self._rebuild_rows()
        if selected is not None:
            self._restore_index(selected, scroll)
        self._selection_changed()

    def _delete_existing(self) -> None:
        if self._pending_delete is not None:
            return
        self._finalize_pending_undo()
        if self.prepare_delete_existing is not None:
            start_existing_action(self, self.prepare_delete_existing(), keep=False)
        else:
            finish_existing_action(self, True, keep=False)

    def _keep_existing(self) -> None:
        if self._pending_keep is not None:
            return
        if self._prepare_keep_existing is None:
            finish_existing_action(
                self, self.archive.set_all_sessions_kept(), keep=True
            )
            return
        start_existing_action(self, self._prepare_keep_existing(), keep=True)
        self._keep_deadline.start()

    def choose_keep_for(self, choice: KeepFor) -> None:
        if self._pending_keep is None:
            self.keep_for.setCurrentIndex(self.keep_for.findData(choice))
        elif self._retention_display_changed is not None:
            self._retention_display_changed(self.keep_for.currentData())

    def _cancel_unclaimed_keep(self) -> None:
        if self._pending_keep is not None:
            self._pending_keep.cancel()

    def finish_pending_keep_on_close(self) -> None:
        self._close_session()
        self._finalize_pending_undo(closing=True)
        if self._pending_keep is not None and self._pending_keep.done():
            existing_action_finished(self, self._pending_keep, keep=True)
        if self._pending_delete is not None and self._pending_delete.done():
            existing_action_finished(self, self._pending_delete, keep=False)

    def _set_keep_choice(self, choice: KeepFor) -> None:
        self.keep_question.hide()
        self._finite_choice_pending = False
        choose_data(self.keep_for, choice)
        self._show_keep_choice()
        self._refresh_pin_state()

    def refresh(self) -> None:
        depth = len(self._index.loaded_headers) if self._index.archive_dirty else 0
        used = self._index.refresh_intervals()
        self.space.setText(
            pc_or_mac(
                _tr("The transcript database uses {size} on this PC"),
                _tr("The transcript database uses {size} on this Mac"),
            ).format(size=formatted_size(used))
        )
        self._refilter(depth=depth)

    def _refilter(self, *, depth: int = 0) -> None:
        query = self.search.text().strip()
        heard, fixed = self._index.load_query(
            query, depth=depth, selected_id=self._selected_id()
        )
        match_words = (
            _tr("In the line as heard and the fix")
            if heard and fixed
            else _tr("In the line as heard")
            if heard
            else _tr("In the fix")
            if fixed
            else ""
        )
        say(self.search_match, match_words)
        self._rebuild_rows()
        if not query:
            self.recent_sessions_changed.emit()

    def _rebuild_rows(self) -> None:
        if self._audio_read is not None:
            self._audio_read.cancel()
            self._audio_read = None
        self._marked_audio.clear()
        only_saved = self.has_saved.isChecked()
        rows = self._index.build_rows(
            self._session_collections,
            self._shared_display_cache,
            only_saved=only_saved,
            show_pin=self._pin_mode(),
        )
        self._hovered_row = None
        self._delegate.hovered_row = None
        clear_tile_actions(self)
        self._delegate.set_rows([entry for _, _, entry in rows], self.list.font())
        bar = self.list.verticalScrollBar()
        with QSignalBlocker(self.list), QSignalBlocker(bar):
            self.list.clear()
            self.list.addItems([text for text, _, _ in rows])
            for index, (_, session_id, entry_data) in enumerate(rows):
                item = self.list.item(index)
                if session_id is None:
                    item.setFlags(Qt.ItemFlag.NoItemFlags)
                else:
                    item.setData(Qt.ItemDataRole.UserRole, session_id)
                    if (
                        isinstance(entry_data, _SessionRow)
                        and entry_data.collection_names
                    ):
                        item.setToolTip(
                            _tr(
                                "Pinned in {collections} — protected from automatic expiry"
                            ).format(collections=", ".join(entry_data.collection_names))
                        )
                    self._index.register_row_members(session_id, index)
            bar.setValue(0)
        has_rows = bool(rows)
        filtered = bool(self.search.text().strip()) or only_saved
        self.list.setVisible(has_rows)
        self.empty.setVisible(not has_rows and not filtered)
        self.no_matches.setVisible(not has_rows and filtered)
        self._sync_embedded_list_height()
        if self._recorded_audio:
            self._update_audio_marks(
                set(), self._recorded_audio.intersection(self._index.rows_by_id)
            )
        self.refresh_audio()
        self._selection_changed()

    def _load_more_at_end(self, value: int) -> None:
        if (
            value
            and value == self.list.verticalScrollBar().maximum()
            and self._index.append_older(self.search.text().strip())
        ):
            selected = self._selected_id()
            self._rebuild_rows()
            self._restore_index(selected, value)

    def _refresh_day(self) -> None:
        if self._index.day_changed():
            self.refresh()

    def _request_collection(self, session_id: str) -> None:
        self.collection_requested.emit(session_id)
        if self._on_collection is not None:
            self._on_collection(session_id)

    def set_collection_handler(self, handler: Callable[[str], None] | None) -> None:
        self._on_collection = handler
        self.tile_actions.set_on_collection(
            self._request_collection if handler is not None else None
        )
        sync_tile_actions(self)

    def set_session_collections(self, mapping: Mapping[str, Sequence[str]]) -> None:
        updated = {
            sid: clean
            for sid, names in mapping.items()
            if (clean := tuple(n.strip() for n in names if n.strip()))
        }
        if updated == self._session_collections:
            return
        self._session_collections = updated
        if self.session is not None:
            self.session._header_bar.set_collections(
                self._session_collections.get(self.session.header.id, ())
            )
        if self._index.loaded_headers:
            selected, scroll = (
                self._selected_id(),
                self.list.verticalScrollBar().value(),
            )
            self._rebuild_rows()
            self._restore_index(selected, scroll)

    def _pin_mode(self) -> bool:
        return self._finite_choice_pending or self.keep_for.currentData() is KeepFor.ASK

    def _is_kept(self, session_id: str | None) -> bool:
        return self._index.is_kept(session_id)

    def _can_keep(self, session_id: str | None) -> bool:
        return self._index.can_keep(session_id, pin_mode=self._pin_mode())

    def _session_id_at(self, row: int | None) -> str | None:
        if row is None or not (0 <= row < self.list.count()):
            return None
        item = self.list.item(row)
        sid = item.data(Qt.ItemDataRole.UserRole) if item is not None else None
        return str(sid) if sid else None

    def _select_first_session(self) -> None:
        for row in range(self.list.count()):
            if self._session_id_at(row) is not None:
                self.list.setCurrentRow(row)
                return

    def _active_action_row(self) -> int | None:
        if self._editing or self.list.isHidden():
            return None
        if (
            self.tile_actions.has_child_focus()
            and self._session_id_at(self._action_row) is not None
        ):
            return self._action_row
        if self._session_id_at(self._hovered_row) is not None:
            return self._hovered_row
        current = self.list.currentRow()
        return current if self._session_id_at(current) is not None else None

    def _repaint_row(self, row: int | None) -> None:
        if row is not None and 0 <= row < self.list.count():
            self.list.viewport().update(self.list.visualItemRect(self.list.item(row)))

    def _clear_hover(self) -> None:
        old, self._hovered_row = self._hovered_row, None
        self._delegate.hovered_row = None
        self._repaint_row(old)
        sync_tile_actions(self)

    def _on_scroll(self, value: int) -> None:
        if self._action_row is not None or not self.tile_actions.isHidden():
            sync_tile_actions(self)
        self._load_more_at_end(value)
        self.refresh_audio()

    def archive_changed(self, session_id: str) -> None:
        if session_id in self._index.rows_by_id and not self.search.text().strip():
            if self._is_live is not None and self._is_live(session_id):
                return
            if self.archive.get_session(session_id) in self._index.members[session_id]:
                return
        self._index.archive_dirty = True
        if (
            self.isVisible() or (self.session is not None and self.session.isVisible())
        ) and not self._editing:
            self._refresh_archive()

    def _refresh_archive(self) -> None:
        selected, scroll = self._selected_id(), self.list.verticalScrollBar().value()
        self.refresh()
        self._restore_index(selected, scroll)

    def refresh_audio(self) -> None:
        if self.read_audio is not None and self.isVisible() and not self._editing:
            self._audio_timer.start(0)

    def forget_audio(self, session_id: str) -> None:
        self._audio_read = None
        active = self._marked_audio - self._recorded_audio - {session_id}
        self._update_audio_marks(active, self._recorded_audio - {session_id})
        self.refresh_audio()

    def _read_visible_audio(self) -> None:
        if self.read_audio is None or not self.isVisible() or self._editing:
            return
        if sessions := visible_session_ids(self.list, self._index.members):
            if self._audio_read is not None:
                self._audio_read.cancel()
            self._audio_read = self.read_audio(sessions)
            self._audio_read.add_done_callback(
                lambda r: single_shot_weak(0, self, lambda page: page._show_audio(r))
            )

    def _show_audio(self, result: _AudioRead) -> None:
        if result is not self._audio_read or self._editing or not self.isVisible():
            return
        self._audio_read = None
        self._update_audio_marks(*result.result())

    def _update_audio_marks(self, active: set[str], recorded: set[str]) -> None:
        apply_audio_marks(
            self.list,
            self._index.rows_by_id,
            self._index.members,
            self._marked_audio,
            active,
            recorded,
        )
        self._marked_audio = active | recorded
        self._recorded_audio = recorded

    @property
    def embedded_in_library(self) -> bool:
        return self._embedded_in_library

    def set_embedded_in_library(
        self,
        on: bool,
        *,
        on_open_session: Callable[[SessionPage], None] | None = None,
        on_close_session: Callable[[SessionPage], None] | None = None,
    ) -> None:
        """Render History as a compact section inside Library Overview."""
        self._embedded_in_library = on
        self._session_host_open = on_open_session if on else None
        self._session_host_close = on_close_session if on else None
        if on:
            self._index_layout.setContentsMargins(0, 8, 0, 0)
            self._heading_label.setObjectName("CardTitle")
        else:
            self._index_layout.setContentsMargins(24, 18, 24, 16)
            self._heading_label.setObjectName("PageTitle")
            self.list.setMinimumHeight(0)
            self.list.setMaximumHeight(16_777_215)
            self.list.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        label_style = self._heading_label.style()
        label_style.unpolish(self._heading_label)
        label_style.polish(self._heading_label)
        self._sync_embedded_list_height()
        self.updateGeometry()

    def _sync_embedded_list_height(self) -> None:
        if not self._embedded_in_library:
            return
        cap = style.px(640)
        total = 0
        for i in range(self.list.count()):
            total += self._delegate.row_height(i)
            if total > cap:
                break
        if total <= cap:
            self.list.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            self.list.setFixedHeight(max(total + 4, style.px(72)) if total else 0)
        else:
            self.list.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
            self.list.setFixedHeight(cap)

    def sizeHint(self) -> QSize:
        if self._embedded_in_library:
            return QSize(
                super().sizeHint().width(), self._index_layout.sizeHint().height()
            )
        return QSize(960, 680)

    def showEvent(self, event: QShowEvent) -> None:
        super().showEvent(event)
        if self._index.archive_dirty and not self._editing:
            self._refresh_archive()
        self.refresh_audio()
        if (
            self._action_row is not None
            or self._selected_id() in self._index.rows_by_id
        ):
            sync_tile_actions(self)

    def changeEvent(self, event: QEvent) -> None:
        super().changeEvent(event)
        if (
            event.type() in (QEvent.Type.StyleChange, QEvent.Type.PaletteChange)
            and self.session is not None
        ):
            self.session.set_theme(style.current())

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        return (
            True
            if handle_event_filter(self, watched, event)
            else super().eventFilter(watched, event)
        )

    def _selection_changed(self) -> None:
        sync_tile_actions(self)

    def closeEvent(self, event: QCloseEvent) -> None:
        self._close_session()
        super().closeEvent(event)

    def _activate_session(self, item: QListWidgetItem) -> None:
        if session_id := item.data(Qt.ItemDataRole.UserRole):
            self._open_tile(str(session_id))

    def open_session(
        self,
        session_id: str,
        line: int | None = None,
        *,
        open_saved: bool = False,
        return_to: Callable[[], None] | None = None,
        allow_live_study: bool = True,
        pop_out: bool = False,
    ) -> bool:
        return open_session_page(
            self,
            session_id,
            line,
            open_saved=open_saved,
            return_to=return_to,
            allow_live_study=allow_live_study,
            pop_out=pop_out,
        )

    def reload_line(self, ref: LineRef) -> bool:
        return self.session is not None and self.session.reload_line(ref)

    def mark_session_ended(self, session_id: str) -> bool:
        if self.session is None or session_id not in self._open_session_ids:
            return False
        self.session.mark_ended()
        return True

    def use_say_it(self, reading: SelectionReading | None) -> None:
        self._say_it = reading
        if self.session is not None:
            self.session.transcript.use_say_it(reading)

    def _close_session(self) -> None:
        if (session := self.session) is not None:
            detach_session(self, session)
            session.close()
            session.deleteLater()

    def follow_look(self, look: CaptionLook) -> None:
        if self.session is not None:
            self.session.follow_look(look)

    def search_for(self, query: str) -> None:
        self._close_session()
        self.search.setText(query)
        self.search.setFocus(Qt.FocusReason.OtherFocusReason)

    def _restore_index(self, selected: str | None, scroll: int) -> None:
        bar = self.list.verticalScrollBar()
        with QSignalBlocker(bar):
            self._select_session(selected)
            bar.setValue(scroll)

    def _select_session(self, session_id: str | None) -> None:
        if (row := self._index.rows_by_id.get(session_id or "")) is not None:
            self.list.setCurrentRow(row)

    def _selected_id(self) -> str | None:
        return self._session_id_at(self.list.currentRow())

    def _selected_session_ids(self) -> tuple[str, ...]:
        rows = sorted({self.list.row(item) for item in self.list.selectedItems()})
        return tuple(sid for row in rows if (sid := self._session_id_at(row)))

    def _open_tile(self, session_id: str) -> None:
        self.session_wanted.emit(session_id)
        self.open_session(session_id)

    def _shown_keep_for(self) -> KeepFor:
        return (
            KeepFor.FOREVER if self._finite_choice_pending else self._retention.keep_for
        )

    def _window_key_bindings(self) -> dict[WindowAction, Callable[[], object]]:
        return {
            WindowAction.FIND: self._focus_search,
            WindowAction.RENAME: self._rename_by_key,
        }

    def _sync_local_keys(self) -> None:
        self.tile_actions.set_rename_key(
            self._local_keys.window_key_label(WindowAction.RENAME)
        )

    def _focus_search(self) -> None:
        self.search.setFocus(Qt.FocusReason.ShortcutFocusReason)
        self.search.selectAll()

    def _rename_by_key(self) -> bool:
        if self._editing or self._selected_id() is None:
            return False
        self.rename_current()
        return True

    def keyPressEvent(self, event: QKeyEvent) -> None:
        action = self._local_keys.window_action(self, event)
        if action is WindowAction.FIND:
            self._focus_search()
            return event.accept()
        if action is WindowAction.RENAME and self._rename_by_key():
            return event.accept()
        if not self._editing and not focus_is_typing():
            if is_undo_key(event) and self.undo_delete():
                return event.accept()
            if is_select_all_key(event) and self.list.isVisible():
                self.list.selectAll()
                return event.accept()
            if is_delete_key(event) and (
                self.list.hasFocus() or self.tile_actions.has_child_focus()
            ):
                self.delete_current()
                return event.accept()
        super().keyPressEvent(event)

    def _build_row_menu(self, session_id: str) -> QMenu:
        return build_row_menu(self, session_id)

    def _show_row_menu(self, pos: QPoint) -> None:
        item = self.list.itemAt(pos)
        if item is None or not (session_id := item.data(Qt.ItemDataRole.UserRole)):
            return
        if self.list.currentRow() != (row := self.list.row(item)):
            self.list.setCurrentRow(row)
        build_row_menu(self, str(session_id)).exec(
            self.list.viewport().mapToGlobal(pos)
        )
