"""History connections owned by one desktop interface."""

from __future__ import annotations

import logging
import os
import sqlite3
from collections.abc import Callable, Iterable
from concurrent.futures import Future
from dataclasses import dataclass, field
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Literal
from weakref import WeakSet

from PySide6.QtCore import QObject, Qt

from polyglotic_desktop.adapters.sqlite_history import (
    SqliteHistory,
    UnsupportedHistorySchema,
    forget_heard_if_exists,
)
from polyglotic_desktop.app.history_rollout import HistoryHold
from polyglotic_desktop.app.sessions import caption_archive
from polyglotic_desktop.core.history import KeepFor, Retention
from polyglotic_desktop.core.learning.vocabulary import VocabularyChanged
from polyglotic_desktop.core.listening.sources import MIC, SourceId
from polyglotic_desktop.core.shared import WordUnsaved
from polyglotic_desktop.dialog_widgets import single_shot_weak
from polyglotic_desktop.main.history_startup import archive_for_open
from polyglotic_desktop.main.hub import transcripts_are_kept
from polyglotic_desktop.perf import start_parts
from polyglotic_desktop.ports.history import HistoryDeleteError, SessionLine
from polyglotic_desktop.ui_next.views.home import RECENT_SESSIONS_LIMIT

if TYPE_CHECKING:
    from PySide6.QtCore import QMetaObject

    from polyglotic_desktop.app.sessions import CaptionArchiveSubscription
    from polyglotic_desktop.core.learning.vocabulary import Vocabulary
    from polyglotic_desktop.core.listening.captions import CaptionUpdate
    from polyglotic_desktop.core.shared import LearningEvent
    from polyglotic_desktop.main.hub import Hub
    from polyglotic_desktop.main.panels_and_offers import Interface, Panels
    from polyglotic_desktop.ports.history import LineRef, SessionHeader
    from polyglotic_desktop.ui.app import DesktopApp
    from polyglotic_desktop.ui.learning import LearningTools
    from polyglotic_desktop.ui_next.caption_windows import CaptionWindows
    from polyglotic_desktop.ui_next.history_page import HistoryPage
    from polyglotic_desktop.ui_next.save_folder import SaveFolder
    from polyglotic_desktop.ui_next.transcripts import Transcripts


log = logging.getLogger(__name__)


@dataclass(eq=False)
class HistoryBindings:
    """Prepare recording before transcripts exist, then attach their views once."""

    desktop: DesktopApp
    windows: CaptionWindows
    tools: LearningTools | None
    archive_path: Path | str | Literal["default"] | None
    history_start: KeepFor | HistoryHold | None
    rules: Retention
    archive: SqliteHistory | None
    history: CaptionArchiveSubscription | None
    recovered_orphans: frozenset[str]
    page: HistoryPage | None = None
    _hub: Hub | None = None
    _closed: bool = False
    # Following unsaves must not keep a language alive after it has been removed.
    _vocabularies: WeakSet[Vocabulary] = field(default_factory=WeakSet)
    _settings_connections: list[QMetaObject.Connection] = field(default_factory=list)
    _recent_pending: bool = False
    _recent_dirty: bool = False
    _recovery_pending: bool = False
    _deferred_page_args: (
        tuple[Panels, Transcripts, SaveFolder, Callable[[str], str]] | None
    ) = None

    @classmethod
    def prepare(
        cls,
        desktop: DesktopApp,
        windows: CaptionWindows,
        tools: LearningTools | None,
        *,
        archive_path: Path | str | Literal["default"] | None,
        history_start: KeepFor | HistoryHold | None,
        open_archive: type[SqliteHistory],
        defer_recovery: bool = False,
    ) -> HistoryBindings:
        # Even Never can read existing sessions. Only a resolved policy opens History.
        value = desktop.settings.value
        rules = Retention(
            history_start if isinstance(history_start, KeepFor) else KeepFor.NEVER,
            frozenset(value.history_never_keep_from),
        )

        history_archive = None
        archive_identity = None
        recovered_orphans: frozenset[str] = frozenset()
        recovery_pending = False
        if isinstance(history_start, KeepFor):
            try:
                if archive_path is None or isinstance(archive_path, Path):
                    with archive_for_open(archive_path) as path:
                        if path is None:
                            raise OSError("History archive unavailable")
                        opened = open_archive(path, rules=rules)
                elif archive_path == "default":
                    with archive_for_open("default") as path:
                        if path is None:
                            raise OSError("History archive unavailable")
                        opened = open_archive(path, rules=rules)
                else:
                    opened = open_archive(archive_path, rules=rules)
                try:
                    if defer_recovery:
                        recovery_pending = True
                    else:
                        opened.finish_pending_live_discards()
                        recovered_orphans = frozenset(opened.close_orphaned_sessions())
                    if isinstance(opened.path, Path):
                        archive_identity = opened.path.stat()
                except (OSError, sqlite3.Error, HistoryDeleteError):
                    opened.close()
                    raise
            except (
                OSError,
                sqlite3.Error,
                HistoryDeleteError,
                UnsupportedHistorySchema,
            ):
                log.warning("History is unavailable on this launch")
            else:
                history_archive = opened

        def open_history_writer() -> SqliteHistory:
            assert history_archive is not None
            try:
                if isinstance(history_archive.path, Path) and (
                    archive_identity is None
                    or not os.path.samestat(
                        archive_identity, history_archive.path.stat()
                    )
                ):
                    raise OSError("History archive changed during this launch")
                writer = open_archive(history_archive.path, rules=rules, existing=True)
                try:
                    if isinstance(history_archive.path, Path) and (
                        archive_identity is None
                        or not os.path.samestat(
                            archive_identity, history_archive.path.stat()
                        )
                    ):
                        raise OSError("History archive changed during this launch")
                except OSError:
                    writer.close()
                    raise
                return writer
            except (sqlite3.Error, UnsupportedHistorySchema) as error:
                raise OSError("History connection could not be opened") from error

        history_enabled_at_start = history_archive is not None
        windows.recording_available = history_enabled_at_start
        history = caption_archive(
            open_history_writer,
            rules=rules,
            now=lambda: datetime.now(UTC),
            enabled=history_enabled_at_start,
            saved=windows.history_saved.emit,
            failed=windows.history_write_failed.emit,
            discard_failed=windows.history_discard_failed.emit,
        )
        bindings = cls(
            desktop,
            windows,
            tools,
            archive_path,
            history_start,
            rules,
            history_archive,
            history,
            recovered_orphans,
            _recovery_pending=recovery_pending,
        )
        if history is not None:
            bindings._wire_live(history)
        return bindings

    @property
    def available(self) -> bool:
        return self.archive is not None

    def keep_caption(self, update: CaptionUpdate) -> None:
        history = self.history
        assert history is not None
        history(update, heard_words=self.desktop.feed.record.words_for(update))

    def _wire_live(self, history: CaptionArchiveSubscription) -> None:
        desktop, windows = self.desktop, self.windows
        history_archive, tools = self.archive, self.tools
        self._first_kept_pending = not desktop.settings.value.kept_session_notice_shown
        windows.line_for = history.line_for

        def _archive_row_for(ref: LineRef) -> SessionLine | None:
            if history_archive is not None:
                try:
                    rows = history_archive.open_at(
                        ref.session_id, ref.line_number, limit=1
                    )
                except Exception:  # noqa: BLE001 - archive unavailable
                    rows = []
                if rows and rows[0].number == ref.line_number:
                    return rows[0]
            span = history.live_line_span(ref.session_id, ref.line_number)
            if span is not None:
                sid, src, start_ms, end_ms, _label = span
                return SessionLine(
                    session_id=sid,
                    number=ref.line_number,
                    at="",
                    original="",
                    translation="",
                    source_id=src,
                    start_ms=start_ms,
                    end_ms=end_ms,
                )
            return None

        windows.archive_row_for = _archive_row_for
        desktop.feed.record.on_delayed_words = history.link_heard
        if tools is not None:
            for each in tools.every:
                each.vocabulary.session_marks = history.session_marks
        self._applied_rules = self.rules

        def follow_history_settings() -> None:
            current = desktop.settings.value
            current_keep_for = next(
                (
                    choice
                    for choice in KeepFor
                    if choice.value == current.history_keep_for
                ),
                KeepFor.FOREVER,
            )
            changed_rules = Retention(
                current_keep_for,
                frozenset(current.history_never_keep_from),
            )
            if changed_rules != self._applied_rules:
                self._applied_rules = changed_rules
                history.queue_retention(changed_rules)

        self._settings_connections.append(
            desktop.settings.changed.connect(follow_history_settings)
        )

    def _caption_saved(self, session_id: str) -> None:
        if self._closed:
            return
        hub, history = self._hub, self.history
        assert hub is not None and history is not None
        if (
            self._first_kept_pending
            and self._applied_rules.keep_for is KeepFor.FOREVER
            and history.has_open_session(session_id)
            and self.windows.show_kept_notice(
                lambda: hub.open_caption_settings("keep_sessions")
            )
        ):
            self._first_kept_pending = False
            # Mark on presentation, so a restart cannot repeat an unanswered notice.
            self.desktop.settings.update(kept_session_notice_shown=True)

    def _subscribe(self, tools: LearningTools) -> None:
        vocabulary = tools.vocabulary
        if vocabulary not in self._vocabularies:
            self._vocabularies.add(vocabulary)
            vocabulary.subscribe(self._forget_unsaved_heard)

    def _forget_heard_words(self, word_ids: Iterable[str]) -> None:
        history, archive_path = self.history, self.archive_path
        if history is not None:
            for word_id in word_ids:
                history.forget_heard(word_id)
        elif isinstance(archive_path, Path):
            with archive_for_open(archive_path) as path:
                if path is not None:
                    forget_heard_if_exists(path, self.rules, word_ids)

    def _forget_unsaved_heard(self, event: LearningEvent | VocabularyChanged) -> None:
        if isinstance(event, WordUnsaved):
            self._forget_heard_words((event.entry_id,))
        elif isinstance(event, VocabularyChanged) and event.unsaved:
            self._forget_heard_words(event.unsaved)

    def attach(
        self,
        hub: Hub,
        panels: Panels,
        transcripts: Transcripts,
        save_folder: SaveFolder,
        history_source_name: Callable[[str], str],
        *,
        defer_page: bool = False,
    ) -> None:
        assert self._hub is None and not self._closed
        self._hub = hub
        desktop, tools = self.desktop, self.tools
        history, history_archive = self.history, self.archive

        def follow_keep_words() -> None:
            kept = transcripts_are_kept(self.available, desktop.settings.value)
            transcripts.set_kept(kept)
            hub.home.state.set_transcripts_kept(kept)

        follow_keep_words()
        self._settings_connections.append(
            desktop.settings.changed.connect(follow_keep_words)
        )
        hub.settings.audio_clips.recording_available = self.available
        hub.settings.audio_clips.refresh_visibility()
        start_parts.done("hub")  # the main window's wiring, after its pages

        learning_tools = tools or desktop.tools
        if learning_tools is not None:
            for each in learning_tools.every:
                self._subscribe(each)
        hub._on_language_opened_heard = self._subscribe

        if history is None:  # nothing kept to lose: the choice is saved as it is
            if self.history_start is HistoryHold.NEEDS_CHOICE:
                hub.settings.history_restart_note.show()
                hub.settings.keep_for_chosen.connect(
                    desktop.settings.choose_held_history
                )
            else:
                hub.settings.keep_for_chosen.connect(
                    lambda choice: desktop.settings.update(
                        history_keep_for=choice.value
                    )
                )
            return

        assert history_archive is not None
        if hub.words is not None:
            hub.words.use_history_lines(history_archive)
        if defer_page:
            self._deferred_page_args = (
                panels,
                transcripts,
                save_folder,
                history_source_name,
            )
            return
        self._attach_history_page(panels, transcripts, save_folder, history_source_name)

    def complete_deferred_setup(self, interface: Interface) -> None:
        """Run deferred orphan recovery and HistoryPage attachment after first paint."""
        if self._closed:
            return
        if self._recovery_pending and self.archive is not None:
            self._recovery_pending = False
            try:
                self.archive.finish_pending_live_discards()
                recovered = frozenset(self.archive.close_orphaned_sessions())
            except (OSError, sqlite3.Error, HistoryDeleteError):
                log.warning("Deferred History recovery failed on this launch")
                interface.history_recovery_failed = True
            else:
                self.recovered_orphans = recovered
                interface.recovered_orphans = recovered
                interface.history_recovery_failed = False
        if self._deferred_page_args is not None:
            panels, transcripts, save_folder, history_source_name = (
                self._deferred_page_args
            )
            self._deferred_page_args = None
            self._attach_history_page(
                panels, transcripts, save_folder, history_source_name
            )
            if self.page is not None:
                interface.history_page = self.page
                interface.finish_history_close = self.page.finish_pending_keep_on_close
            hub, history = self._hub, self.history
            if hub is not None and history is not None:
                hub.home.open_recent_session.connect(self.open_recent_session)
                hub.home.review_just_ended.connect(
                    partial(self.open_recent_session, open_saved=True)
                )
                hub._live_session_id_for = history.session_id_for

    def _attach_history_page(
        self,
        panels: Panels,
        transcripts: Transcripts,
        save_folder: SaveFolder,
        history_source_name: Callable[[str], str],
    ) -> None:
        hub, history, history_archive = self._hub, self.history, self.archive
        assert hub is not None and history is not None and history_archive is not None
        desktop, windows, tools = self.desktop, self.windows, self.tools
        # Load the History pages only when the archive is available.
        from polyglotic_desktop.ui_next.history_page import (
            HistoryPage,
            delete_failed_notice,
            storage_failed_notice,
        )

        def show_history_failure(message: str) -> None:
            if self._closed:
                return
            desktop.home_notice.emit(message)
            windows.show_notice(message)

        windows.history_saved.connect(
            self._caption_saved, Qt.ConnectionType.QueuedConnection
        )
        windows.history_write_failed.connect(
            lambda: show_history_failure(storage_failed_notice()),
            Qt.ConnectionType.QueuedConnection,
        )
        windows.history_discard_failed.connect(
            lambda: show_history_failure(delete_failed_notice()),
            Qt.ConnectionType.QueuedConnection,
        )

        def change_history_retention(changed: Retention) -> None:
            desktop.settings.update(history_keep_for=changed.keep_for.value)

        def open_live_history_session(session_id: str) -> bool:
            members = (
                self.page._members.get(session_id) if self.page is not None else None
            )
            member_ids = {member.id for member in members} if members else {session_id}
            for key, window in windows.windows.items():
                live_id = history.session_id_for(window.source)
                if live_id is not None and live_id in member_ids:
                    return hub._open_study_in_front(key)
            mic_id = history.session_id_for(MIC)
            if mic_id is not None and mic_id in member_ids:
                for key, window in windows.windows.items():
                    if window.choices.show_mic:
                        return hub._open_study_in_front(key)
            return False

        def open_live_session_window(key: str) -> bool:
            window = windows.windows.get(key)
            if window is None or self.page is None:
                return False
            live_id = history.session_id_for(window.source)
            if live_id is None:
                return False
            return self.page.open_session(live_id, allow_live_study=False, pop_out=True)

        transcripts.side_panels.open_session_window = open_live_session_window

        def session_title_source(source: str, source_id: str) -> str:
            label = desktop.source_labels().get(SourceId(source))
            if label is not None and label.name.casefold() != source_id.casefold():
                return label.name
            return history_source_name(source_id)

        history.title_source = session_title_source
        self.page = page = HistoryPage(
            history_archive,
            source_name=history_source_name,
            save_folder=save_folder,
            retention=self.rules,
            retention_changed=change_history_retention,
            retention_display_changed=lambda choice: hub.settings.show_keep_for(
                choice.value
            ),
            prepare_keep_existing=history.recorder.keep_existing,
            prepare_delete_existing=history.delete_for_never,
            supersede_discard=history.recorder.supersede_discard,
            start_captioning=hub.picker.start,
            caption_look=lambda: panels.look.value,
            learner=tools,
            is_live=history.has_open_session,
            open_keep_settings=lambda: hub.open_caption_settings("keep_sessions"),
            local_keys=windows.local_keys,
            card=windows.card,
            open_live_session=open_live_history_session,
            session_header_collapsed=hub.desktop.settings.value.session_header_collapsed,
        )
        page.session_header_collapsed_changed.connect(
            lambda on: hub.desktop.settings.update(session_header_collapsed=on)
        )
        page.detach_deleted_session = history.detach_session

        def reload_line(ref: LineRef) -> None:
            if not self._closed:
                page.reload_line(ref)

        def reload_after_edit(ref: LineRef) -> None:
            # The live edit is queued behind the caption's own write.
            history.recorder.flushed().add_done_callback(
                lambda _: single_shot_weak(0, page, lambda _p: reload_line(ref))
            )

        def archive_changed(session_id: str) -> None:
            # A queued save can outlive the reader, even while the page still exists.
            if not self._closed:
                page.archive_changed(session_id)

        transcripts.line_edited.connect(reload_after_edit)
        page.line_edited.connect(transcripts.apply_archive_edit)
        windows.history_saved.connect(
            archive_changed, Qt.ConnectionType.QueuedConnection
        )
        page.links_wanted.connect(lambda on: panels.change_bar_look(on, ()))
        windows.look_changed.connect(lambda: page.follow_look(panels.look.value))
        hub.window.add_history_page(page, history_kept=True)

        self._wire_quit(history, page)
        self._wire_navigation(hub, page)
        windows.history_saved.connect(
            lambda _session_id: self.fetch_recent_sessions(),
            Qt.ConnectionType.QueuedConnection,
        )

        def on_recent_sessions_changed() -> None:
            if self._closed:
                return
            if (
                ended_id := hub.home.just_ended_session_id
            ) is not None and history_archive.get_session(ended_id) is None:
                hub.home.show_just_ended(None)
            self.fetch_recent_sessions()

        page.recent_sessions_changed.connect(on_recent_sessions_changed)

    def _wire_quit(
        self, history: CaptionArchiveSubscription, page: HistoryPage
    ) -> None:
        windows = self.windows
        quit_pending = False

        def ask_to_keep_before_quit(finish: Callable[[], None]) -> None:
            nonlocal quit_pending
            if quit_pending:
                return
            quit_pending = True

            def proceed(resolved: bool) -> None:
                nonlocal quit_pending
                if self._closed:
                    return
                if (waiting := history.wait_for_live_choices()) is not None:
                    waiting.add_done_callback(
                        lambda _: single_shot_weak(
                            0, windows, lambda _w: proceed(resolved)
                        )
                    )
                    return
                if not resolved and not page.quit_with_failed_discard():
                    quit_pending = False
                    return
                if history.has_sessions_to_ask_about() and page.discard_on_quit():
                    history.discard_on_quit()
                finish()

            rechecked = history.recorder.retry_discards_before_quit()
            if rechecked is None:
                proceed(True)
            else:
                rechecked.add_done_callback(
                    lambda result: single_shot_weak(
                        0, windows, lambda _w: proceed(result.result())
                    )
                )

        self.desktop.before_quit = ask_to_keep_before_quit

    @staticmethod
    def _wire_navigation(hub: Hub, page: HistoryPage) -> None:
        def keep_for_chosen(choice: KeepFor) -> None:
            """Settings' Keep sessions: History's own choice, so Don't keep
            asks first there while sessions are kept (decision 0306)."""
            page.choose_keep_for(choice)
            if not page.keep_question.isHidden():
                hub.window.go_to("history")

        hub.settings.keep_for_chosen.connect(keep_for_chosen)

        from polyglotic_desktop.ui_next.kit import line_actions
        from polyglotic_desktop.ui_next.kit.toast import show_toast

        def show_in_transcript(session_id: str, line: int) -> bool:
            """Open the kept line inside the main window and return to Words on Back."""
            if page.open_session(
                session_id, line, return_to=lambda: hub.window.go_to("words")
            ):
                hub.window.go_to("words" if page.embedded_in_library else "history")
                return True
            hub.window.go_to("words")
            gone = line_actions.actions(has_line=False, session_was_kept=False)
            show = line_actions.by_key(
                gone, line_actions.LineActionKey.SHOW_IN_TRANSCRIPT
            )
            show_toast(show.reason, hub.window)
            return False

        def find_word_in_history(word: str) -> None:
            page.search_for(word)
            hub.window.go_to("history")

        if hub.words is not None:
            hub.words.use_transcript_opener(show_in_transcript)
            hub.words.use_history_finder(find_word_in_history)

    def _deliver_recent_sessions(
        self, pending: Future[tuple[SessionHeader, ...]]
    ) -> None:
        if self._closed:
            return
        hub = self._hub
        assert hub is not None
        self._recent_pending = False
        again = self._recent_dirty
        self._recent_dirty = False
        if not pending.cancelled():
            try:
                headers = pending.result()
            except Exception:  # noqa: BLE001 - worker reports storage failure
                headers = None
            if headers is not None:
                hub.home.show_recent_sessions(headers)
        if again:
            self.fetch_recent_sessions()

    def fetch_recent_sessions(self) -> None:
        history, hub = self.history, self._hub
        if history is None or self._closed:
            return
        assert hub is not None
        if self._recent_pending:
            self._recent_dirty = True
            return
        self._recent_pending = True
        pending = history.recorder.recent_sessions(RECENT_SESSIONS_LIMIT.value)
        pending.add_done_callback(
            lambda result: single_shot_weak(
                0,
                hub.home,
                lambda _h: self._deliver_recent_sessions(result),
            )
        )

    def open_recent_session(self, session_id: str, *, open_saved: bool = False) -> None:
        if self._closed:
            return
        hub, page = self._hub, self.page
        assert hub is not None and page is not None
        hub.window.go_to("history")
        if not page.open_session(session_id, open_saved=open_saved):
            if open_saved:
                hub.home.show_just_ended(None)
            self.fetch_recent_sessions()

    def detach(self) -> None:
        """Stop external subscriptions before the interface closes the recorder."""
        self._closed = True
        self._recovery_pending = False
        self._deferred_page_args = None
        for connection in self._settings_connections:
            QObject.disconnect(connection)
        self._settings_connections.clear()
        if self._hub is not None:
            self._hub._on_language_opened_heard = None
        for vocabulary in self._vocabularies:
            vocabulary.unsubscribe(self._forget_unsaved_heard)
            if (
                self.history is not None
                and vocabulary.session_marks is self.history.session_marks
            ):
                vocabulary.session_marks = None
        self._vocabularies.clear()
        if self.history is not None:
            self.desktop.before_quit = None
