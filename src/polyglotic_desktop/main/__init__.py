# ruff: noqa: F401, I001

"""Desktop startup, wiring and shutdown.

`os_adapters` selects the platform services (decision 0038). `new_interface`
connects shared state in `ui` to the windows in `ui_next`. Keep speech and
connection libraries out of the initial import so `import_the_rest` can
load them in parallel with startup (see `tests/test_start_imports.py`).

Session callbacks run on worker threads. `QtListener` queues captions and
state changes for the Qt thread but can send pace hints directly to the
thread-safe pipeline. `QtExchange` applies remote learning changes on the
Qt thread without sending them back to the server.

`--check-install REPORT` exercises startup without showing windows,
capturing audio or connecting. Keep audio, captions and settings out of
logs. The raw crash trace stays on the device (`adapters.crash_trace`).
"""

from __future__ import annotations

import gc
import importlib.util
import logging
import os
import signal
import sqlite3
import sys
from collections.abc import (
    Callable,
    Iterable,
    Mapping,
    Sequence,
)
from concurrent.futures import Future
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

import shiboken6
from PySide6.QtCore import (
    QEvent,
    QObject,
    Qt,
    QTimer,
    QUrl,
    Signal,
    Slot,
)
from PySide6.QtGui import (
    QDesktopServices,
    QGuiApplication,
)
from PySide6.QtWidgets import QApplication

from polyglotic_desktop.adapters.anki_package import GenankiDeckWriter
from polyglotic_desktop.adapters.background_learning import BackgroundLearningStore
from polyglotic_desktop.adapters.crash_trace import CRASH_TRACE_CHECK_MS
from polyglotic_desktop.adapters.meanings_file import MeaningsShelf
from polyglotic_desktop.adapters.run_health import CleanShutdown
from polyglotic_desktop.adapters.sqlite_dictionary import GuardedDictionary
from polyglotic_desktop.adapters.sqlite_history import (
    SqliteHistory,
    UnsupportedHistorySchema,
    forget_heard_if_exists,
)
from polyglotic_desktop.adapters.sqlite_learning import (
    SqliteLearningStore,
    open_learning_store,
    read_level_file,
)
from polyglotic_desktop.adapters.velopack_updates import (
    AppImage,
    this_appimage,
)
from polyglotic_desktop.app.history_rollout import HistoryHold
from polyglotic_desktop.app.sessions import caption_archive
from polyglotic_desktop.connection.caption_check import captions_reach_server
from polyglotic_desktop.core.history import KeepFor, Retention
from polyglotic_desktop.core.learning.languages import (
    Tier,
    tier_of,
)
from polyglotic_desktop.core.learning.levels import (
    UNKNOWN_LEVEL_LINKS_FROM,
    KnownLine,
)
from polyglotic_desktop.core.learning.vocabulary import (
    EntryText,
    Vocabulary,
    VocabularyChanged,
)
from polyglotic_desktop.core.lexicon.basic import BasicDictionary
from polyglotic_desktop.core.lexicon.basic import absent as absent_dictionary
from polyglotic_desktop.core.lexicon.chinese import ChineseDictionary
from polyglotic_desktop.core.lexicon.english import EnglishDictionary
from polyglotic_desktop.core.lexicon.entries import (
    DEFAULT_CHINESE_SCHEME,
    ENGLISH_FREQUENCY,
    SCHEMES,
)
from polyglotic_desktop.core.lexicon.pack_download import BUILT_IN_FIRST_RETRIES_MIN
from polyglotic_desktop.core.listening.captions import (
    CaptionUpdate,
)
from polyglotic_desktop.core.listening.delays import CAPTION_LOG
from polyglotic_desktop.core.listening.sources import (
    MIC,
    SourceId,
)
from polyglotic_desktop.core.releases.updates import (
    CHECK_EVERY_MIN,
    REPROMPT_AFTER_HOURS,
    Found,
    RestartOffer,
    whats_new,
)
from polyglotic_desktop.core.shared import (
    EntryFacts,
    EntryId,
    LearningEvent,
    WordUnsaved,
)
from polyglotic_desktop.perf import start_parts
from polyglotic_desktop.ports.history import (
    HistoryDeleteError,
    LineRef,
    SessionLine,
)
from polyglotic_desktop.ports.capture import CommonApp, SourceCategory
from polyglotic_desktop.ports.dictionary import DictionaryProblem
from polyglotic_desktop.ports.settings import SettingsStore
from polyglotic_desktop.ports.system import (
    KeyState,
    OnTop,
)
from polyglotic_desktop.ports.updates import Update
from polyglotic_desktop.ui import interface_language
from polyglotic_desktop.ui.app import ConnectionState, DesktopApp
from polyglotic_desktop.ui.learning import LearningTools
from polyglotic_desktop.ui.settings import (
    SOURCE_KEY_EVERYTHING_ELSE,
    SOURCE_KEY_MIC,
    SOURCE_KEY_SYSTEM,
    Settings,
    second_languages_changes,
)
from polyglotic_desktop.ui_next import style
from polyglotic_desktop.ui_next.caption_windows import CaptionWindows
from polyglotic_desktop.ui_next.home import HomePage
from polyglotic_desktop.ui_next.languages import taken_off_note
from polyglotic_desktop.ui_next.level_picker import LevelPicker
from polyglotic_desktop.ui_next.os_words import (
    on_linux,
    pc_or_mac,
)
from polyglotic_desktop.ui_next.save_folder import SaveFolder
from polyglotic_desktop.ui_next.transcripts import Transcripts
from polyglotic_desktop.ui_next.views.app_choices import AppChoice, app_choices
from polyglotic_desktop.ui_next.views.home import RECENT_SESSIONS_LIMIT
from polyglotic_desktop.ui_next.views.panels import (
    SessionLanguages,
)
from polyglotic_desktop.ui_next.views.plan import PlanLine

if TYPE_CHECKING:
    from polyglotic_desktop.main.diagnostics import StartupServices

log = logging.getLogger(__name__)

from polyglotic_desktop.main.account_sign_in import SignedInCohort as SignedInCohort
from polyglotic_desktop.main.account_sign_in import sign_in_problem as sign_in_problem
from polyglotic_desktop.main.host import (
    NoOsAdapters,
    OsAdapters,
    leave_packed_environment,
    linux_adapters,
    macos_adapters,
    os_adapters,
    programs_library_path,
    use_file_dialogs,
    use_input_methods,
    use_qt_platform,
)
from polyglotic_desktop.main.pack_delivery import (
    LIST_OLD_AFTER_SEC,
    PACK_OLD_CLOSED_AFTER_MS,
    PACKS,
    PackDelivery,
    open_pack,
)
from polyglotic_desktop.main.history_startup import archive_for_open
from polyglotic_desktop.main.settings_projection import (
    caption_look,
    captioned_apps,
    chosen_capture,
    readings_by_default,
    second_language_chosen,
    stop_captioning,
    switching_app,
)
from polyglotic_desktop.main.hub import (
    Hub,
    _learning_settings,
    not_deleted_notice,
    transcripts_are_kept,
    window_theme,
)
from polyglotic_desktop.main.hub_pickers import (
    DeviceLister,
    adding_app,
    capturing_apps,
    everything_else_change,
    hidden_line,
    picker_of,
    renaming,
    sample_language,
)
from polyglotic_desktop.main.qt_exchange import (
    OpenedLearner,
    delete_closed_learning_data,
    entry_text,
    learning_file,
    open_side_learner,
)
from polyglotic_desktop.main.feedback_reports import (
    TESTER_COHORTS,
    QtFeedback,
    _json_size,
    ask_for_feedback,
    cohort_known,
    device_facts,
    diagnostics_on_for_testers,
    feedback_versions,
    installed,
    is_tester,
    log_with_timelines,
    new_report,
    non_tester_problem_parts,
    problem_report_parts,
    report_facts,
    submit_report_dialog,
)
from polyglotic_desktop.main.sources import (
    TRIAL_CHECK_MS,
    AppsOneByOne,
    SourcePlan,
    Sources,
    app_capture_line,
    apps_one_by_one,
    fell_back_text,
    plan_sources,
)
from polyglotic_desktop.main.hotkeys import (
    AppHotkeys,
    LocalHotkeys,
    not_working,
)
from polyglotic_desktop.main.qt_listener import (
    connection_state,
    in_maintenance,
    plan_shown,
    unreachable_shown,
)
from polyglotic_desktop.main.startup_logging import (
    CAPTION_LOG_BYTES,
    CAPTION_LOG_FILE,
    CAPTION_LOG_FILES,
    LOG_BYTES,
    LOG_FILES,
    TRACE_BYTES,
    TRACE_DETAIL,
    TRACE_FILE,
    TRACE_FILES,
    ContentFreeLog,
    CrashLog,
    LastCrash,
    _start_run_evidence,
    last_crash,
    show_start_failure,
    start_logging,
    start_trace,
    type_name,
    where,
)
from polyglotic_desktop.main.cli import (
    SERVER,
    UPDATES,
    _BUILD_IDENTITY,
    arguments,
    beside_the_app,
    dictionaries_folder,
    refuse_unknown_arguments,
)
from polyglotic_desktop.main.releases_and_notices import (
    CREDENTIALS_ELSEWHERE,
    FEED_KEYS,
    MaintenanceSoon,
    MicAsked,
    PACKS_KEYS,
    RFC8032_TEST_1,
    SOON_TIMER_MAX_SEC,
    TASKBAR_ID,
    UNREACHABLE_NOTICES,
    WINDOW_NOTICES,
    _open_pack_url,
    _open_url,
    credentials_entry,
    follow_unlock_spot,
    mic_refused_text,
    moved_to_applications,
    pack_storage,
    release_notes,
    show_whats_new,
    tell_how_to_unlock,
    third_party_notices,
    this_copys_release,
    updater,
    verified_feed_folder,
    window_notice,
)
from polyglotic_desktop.main.panels_and_offers import (
    FONTS_KIND,
    Interface,
    PAGES_STYLED_AFTER_START_MS,
    Panels,
    caption_word_breaks,
    fonts_folder,
    languages_settings,
    line_choices,
    look_settings,
    meanings_wanted,
    non_japanese,
    pace_word_counter,
    pack_meanings,
    pack_reader,
    session_languages,
    settings_after_look,
    shortcut_text,
    traditional_here,
)
from polyglotic_desktop.main.window_wiring import (
    _wire_window_updates,
    follow_settings,
    follow_transcripts,
    show_usage_meter,
    wire_caption_windows,
    wire_history,
    wire_transcripts,
)

from polyglotic_desktop.main.boot import prepare_start
from polyglotic_desktop.main.first_window import show_first_window


def _tr_app(text: str) -> str:
    return QApplication.translate("DesktopApp", text)


def new_interface(
    desktop: DesktopApp,
    store: SettingsStore,
    tools: LearningTools | None,
    per_app: bool | AppsOneByOne,
    keys: KeyState | None = None,
    on_top: OnTop | None = None,
    common_apps: Sequence[CommonApp] = (),
    app_category: Callable[[str], SourceCategory] | None = None,
    *,
    app_name: Callable[[str], str | None] | None = None,
    archive_path: Path | Literal["default"] | None = "default",
    history_start: KeepFor | HistoryHold = HistoryHold.RELEASE_OFF,
) -> Interface:
    """Build the same windows for normal startup and the installation check.

    `keys` lets passive popovers detect dismissal outside the app.
    `on_top` keeps captions above games without taking focus.
    `common_apps` supplies choices before audio starts and `app_category`
    identifies music players for language detection."""
    windows = CaptionWindows(
        store,
        MIC,
        parent=desktop,
        keys=keys,
        learner=tools,
        on_top=on_top,
        offer_set_up=True,
        # Cocoa omits mouse events for background windows.
        watch_pointer=QGuiApplication.platformName() == "cocoa",
    )
    if tools is not None:
        windows.word_breaks = caption_word_breaks(tools)
    found_apps = desktop.apps
    assert found_apps is not None  # the app is always given an app list

    def choices_for(key: str) -> list[AppChoice]:
        value = desktop.settings.value
        # Match Home's system-wide fallback (decision 0076).
        if not hub.per_app or value.whole_system or key not in value.apps:
            return []  # everything the PC plays, the mic, the sample: no apps
        found = [(a.name, a.title, a.playing) for a in found_apps.playing_apps()]
        common = [(a.name, a.title) for a in common_apps]
        return app_choices(found, common, key, value.apps)

    def switch(key: str, name: str) -> None:
        changes = switching_app(desktop.settings.value, key, name)
        if changes is not None:
            windows.carry(key, name)  # the new app opens where the old one was
            desktop.settings.update(**changes)

    windows.app_choices = choices_for
    windows.app_wanted.connect(switch)
    if app_category is not None:
        category = app_category
        windows.music_player = lambda key: category(key) is SourceCategory.MUSIC
    if windows.card is not None:
        from polyglotic_desktop.main.pack_start import LearningOffer

        windows.card.model.offer = LearningOffer(desktop.settings)
    # Updates replace the install folder, so save elsewhere by default.
    save_folder = SaveFolder(store)
    # Leave History's archive, worker and subscription unopened when disabled.
    value = desktop.settings.value
    keep_for = (
        history_start
        if isinstance(history_start, KeepFor)
        else next(
            (choice for choice in KeepFor if choice.value == value.history_keep_for),
            KeepFor.FOREVER,
        )
    )
    rules = Retention(keep_for, frozenset(value.history_never_keep_from))

    history_archive = None
    archive_identity = None
    recovered_orphans: frozenset[str] = frozenset()
    if isinstance(history_start, KeepFor) or (
        history_start is HistoryHold.RELEASE_OFF and value.history_enabled
    ):
        try:
            with archive_for_open(archive_path) as path:
                if path is None:
                    raise OSError("History archive unavailable")
                opened = SqliteHistory(path, rules=rules)
            try:
                opened.finish_pending_live_discards()
                recovered_orphans = frozenset(opened.close_orphaned_sessions())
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
            if archive_identity is None or not os.path.samestat(
                archive_identity, history_archive.path.stat()
            ):
                raise OSError("History archive changed during this launch")
            writer = SqliteHistory(history_archive.path, rules=rules, existing=True)
            try:
                if not os.path.samestat(archive_identity, history_archive.path.stat()):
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
    first_kept_pending = bool(
        history is not None and not desktop.settings.value.kept_session_notice_shown
    )

    def keep_caption(update: CaptionUpdate) -> None:
        assert history is not None
        history(update, heard_words=desktop.feed.record.words_for(update))

    def caption_saved(session_id: str) -> None:
        nonlocal first_kept_pending
        assert history is not None
        if (
            first_kept_pending
            and applied_history_rules.keep_for is KeepFor.FOREVER
            and history.has_open_session(session_id)
            and windows.show_kept_notice(
                lambda: hub.open_caption_settings("keep_sessions")
            )
        ):
            first_kept_pending = False
            # Mark on presentation, so a restart cannot repeat an unanswered notice.
            desktop.settings.update(kept_session_notice_shown=True)

    if history is not None:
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
        applied_history_rules = rules

        def follow_history_settings() -> None:
            nonlocal applied_history_rules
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
            if changed_rules != applied_history_rules:
                applied_history_rules = changed_rules
                history.queue_retention(changed_rules)

        desktop.settings.changed.connect(follow_history_settings)
    transcripts = Transcripts(
        windows,
        store,
        learner=tools,
        parent=desktop,
        save_folder=save_folder,
        finished_caption=keep_caption if history is not None else None,
        kept=transcripts_are_kept(history_enabled_at_start, value),
        edit_line=history.recorder.edit_line if history is not None else None,
    )
    panels = Panels(desktop.settings, windows, transcripts)
    windows.links_wanted.connect(panels.change_bar_look)
    transcripts.links_wanted.connect(lambda on: panels.change_bar_look(on, ()))
    windows.panel_wanted.connect(panels.look.set_panel)
    windows.long_lines_wanted.connect(panels.set_long_lines)
    windows.translations_wanted.connect(
        lambda: desktop.settings.update(show_translation=True)
    )
    transcripts.panels = panels  # their rails show the same panels
    start_parts.done("caption_windows")  # with the transcripts and panels
    hub = Hub(
        desktop,
        windows,
        panels,
        found_apps,
        per_app,
        save_folder,
        lambda: transcripts_are_kept(history_enabled_at_start, desktop.settings.value),
    )
    hub.wire_study(
        partial(transcripts.side_panels.open_study, hub.window),
        partial(transcripts.side_panels.open_study, hub.window, dock=True),
        transcripts.side_panels.study_wanted,
        release=transcripts.side_panels.release_study,
    )

    def follow_side_panel_tab() -> None:
        transcripts.side_panels.set_default_tab(desktop.settings.value.side_panel_tab)

    follow_side_panel_tab()
    desktop.settings.changed.connect(follow_side_panel_tab)

    def follow_keep_words() -> None:
        kept = transcripts_are_kept(history_enabled_at_start, desktop.settings.value)
        transcripts.set_kept(kept)
        hub.home.state.set_transcripts_kept(kept)

    follow_keep_words()
    desktop.settings.changed.connect(follow_keep_words)
    hub.settings.audio_clips.recording_available = history_enabled_at_start
    hub.settings.audio_clips.refresh_visibility()
    start_parts.done("hub")  # the main window's wiring, after its pages
    page = None
    refresh_recent_sessions: Callable[[], None] = lambda: None

    def forget_heard_words(word_ids: Iterable[str]) -> None:
        if history is not None:
            for word_id in word_ids:
                history.forget_heard(word_id)
        elif isinstance(archive_path, Path):
            with archive_for_open(archive_path) as path:
                if path is not None:
                    forget_heard_if_exists(path, rules, word_ids)

    def forget_unsaved_heard(event: LearningEvent | VocabularyChanged) -> None:
        if isinstance(event, WordUnsaved):
            forget_heard_words((event.entry_id,))
        elif isinstance(event, VocabularyChanged) and event.unsaved:
            forget_heard_words(event.unsaved)

    learning_tools = tools or desktop.tools
    if learning_tools is not None:
        for each in learning_tools.every:
            each.vocabulary.subscribe(forget_unsaved_heard)
    hub._on_language_opened_heard = lambda other: other.vocabulary.subscribe(
        forget_unsaved_heard
    )

    if history is None:  # nothing kept to lose: the choice is saved as it is
        if history_start is HistoryHold.NEEDS_CHOICE:
            hub.settings.history_restart_note.show()
            hub.settings.keep_for_chosen.connect(desktop.settings.choose_held_history)
        else:
            hub.settings.keep_for_chosen.connect(
                lambda choice: desktop.settings.update(history_keep_for=choice.value)
            )
    else:
        assert history_archive is not None
        # History is switched off by default.  Keep its Qt pages (and the
        # session page they use) out of the start-up import set until the
        # learner has actually enabled it.
        from polyglotic_desktop.core.learning.sentences import SavedSentence
        from polyglotic_desktop.ports.history import SessionHeader
        from polyglotic_desktop.ui_next.archive_presentation import display_source_name
        from polyglotic_desktop.ui_next.history_groups import archive_source_name
        from polyglotic_desktop.ui_next.history_page import (
            HistoryPage,
            delete_failed_notice,
            storage_failed_notice,
        )

        def show_history_failure(message: str) -> None:
            desktop.home_notice.emit(message)
            windows.show_notice(message)

        windows.history_saved.connect(caption_saved, Qt.ConnectionType.QueuedConnection)
        windows.history_write_failed.connect(
            lambda: show_history_failure(storage_failed_notice()),
            Qt.ConnectionType.QueuedConnection,
        )
        windows.history_discard_failed.connect(
            lambda: show_history_failure(delete_failed_notice()),
            Qt.ConnectionType.QueuedConnection,
        )

        if hub.words is not None:
            hub.words.use_history_lines(history_archive)

        def change_history_retention(changed: Retention) -> None:
            desktop.settings.update(history_keep_for=changed.keep_for.value)

        def saved_from_session(session_id: str) -> tuple[SavedSentence, ...]:
            return (
                tuple(
                    sentence
                    for each in tools.every
                    for sentence in each.vocabulary.sentences_saved_in(session_id)
                )
                if tools is not None
                else ()
            )

        def history_source_name(source: str) -> str:
            chosen = desktop.settings.value.source_names.get(source)
            if chosen:
                return chosen
            if source == SOURCE_KEY_SYSTEM:
                return pc_or_mac(_tr_app("PC audio"), _tr_app("Mac audio"))
            if source in (SOURCE_KEY_MIC, "mic", "microphone"):
                return _tr_app("You")
            if source == SOURCE_KEY_EVERYTHING_ELSE:
                return _tr_app("Everything else")
            picker = hub.picker.value
            for app in picker.apps:
                if app.key == source and app.label.casefold() != source.casefold():
                    return app.label
            for available in picker.available:
                if (
                    available.name == source
                    and available.title.casefold() != source.casefold()
                ):
                    return available.title
            known = app_name(source) if app_name else None
            return known or display_source_name(archive_source_name(source))

        def open_live_history_session(session_id: str) -> bool:
            members = page._members.get(session_id) if page is not None else None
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

        def session_title_source(source: str, source_id: str) -> str:
            label = desktop.source_labels().get(SourceId(source))
            if label is not None and label.name.casefold() != source_id.casefold():
                return label.name
            return history_source_name(source_id)

        history.title_source = session_title_source
        page = HistoryPage(
            history_archive,
            source_name=history_source_name,
            saved_sentences=saved_from_session,
            save_folder=save_folder,
            retention=rules,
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
        )
        page.detach_deleted_session = history.detach_session

        def reload_after_edit(ref: LineRef) -> None:
            # The live edit is queued behind the caption's own write.
            history.recorder.flushed().add_done_callback(
                lambda _: QTimer.singleShot(0, page, partial(page.reload_line, ref))
            )

        transcripts.line_edited.connect(reload_after_edit)
        page.line_edited.connect(transcripts.apply_archive_edit)
        windows.history_saved.connect(
            page.archive_changed, Qt.ConnectionType.QueuedConnection
        )
        page.links_wanted.connect(lambda on: panels.change_bar_look(on, ()))
        windows.look_changed.connect(lambda: page.follow_look(panels.look.value))
        hub.window.add_history_page(page, history_kept=True)

        quit_pending = False

        def ask_to_keep_before_quit(finish: Callable[[], None]) -> None:
            nonlocal quit_pending
            if quit_pending:
                return
            quit_pending = True

            def proceed(resolved: bool) -> None:
                nonlocal quit_pending
                if (waiting := history.wait_for_live_choices()) is not None:
                    waiting.add_done_callback(
                        lambda _: QTimer.singleShot(
                            0, windows, partial(proceed, resolved)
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
                    lambda result: QTimer.singleShot(
                        0, windows, partial(proceed, result.result())
                    )
                )

        desktop.before_quit = ask_to_keep_before_quit

        def keep_for_chosen(choice: KeepFor) -> None:
            """Settings' Keep sessions: History's own choice, so Don't keep
            asks first there while sessions are kept (decision 0306)."""
            page.choose_keep_for(choice)
            if not page.keep_question.isHidden():
                hub.window.go_to("history")

        hub.settings.keep_for_chosen.connect(keep_for_chosen)

        from polyglotic_desktop.ui_next import line_actions
        from polyglotic_desktop.ui_next.toast import show_toast

        def show_in_transcript(session_id: str, line: int) -> bool:
            """Open the kept line inside the main window and return to Words on Back."""
            if page.open_session(
                session_id, line, return_to=lambda: hub.window.go_to("words")
            ):
                hub.window.go_to("history")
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

        recent_sessions_pending = False
        recent_sessions_dirty = False

        def deliver_recent_sessions(
            pending: Future[tuple[SessionHeader, ...]],
        ) -> None:
            nonlocal recent_sessions_pending, recent_sessions_dirty
            recent_sessions_pending = False
            again = recent_sessions_dirty
            recent_sessions_dirty = False
            if not pending.cancelled():
                try:
                    headers = pending.result()
                except Exception:  # noqa: BLE001 - worker reports storage failure
                    headers = None
                if headers is not None:
                    hub.home.show_recent_sessions(headers)
            if again:
                fetch_recent_sessions()

        def fetch_recent_sessions() -> None:
            nonlocal recent_sessions_pending, recent_sessions_dirty
            if recent_sessions_pending:
                recent_sessions_dirty = True
                return
            recent_sessions_pending = True
            pending = history.recorder.recent_sessions(RECENT_SESSIONS_LIMIT.value)
            pending.add_done_callback(
                lambda result: QTimer.singleShot(
                    0, hub.home, partial(deliver_recent_sessions, result)
                )
            )

        refresh_recent_sessions = fetch_recent_sessions
        windows.history_saved.connect(
            lambda _session_id: fetch_recent_sessions(),
            Qt.ConnectionType.QueuedConnection,
        )

        def on_recent_sessions_changed() -> None:
            if (
                ended_id := hub.home.just_ended_session_id
            ) is not None and history_archive.get_session(ended_id) is None:
                hub.home.show_just_ended(None)
            fetch_recent_sessions()

        page.recent_sessions_changed.connect(on_recent_sessions_changed)

        def open_recent_session(session_id: str, *, open_saved: bool = False) -> None:
            hub.window.go_to("history")
            if not page.open_session(session_id, open_saved=open_saved):
                if open_saved:
                    hub.home.show_just_ended(None)
                fetch_recent_sessions()

        hub.home.open_recent_session.connect(open_recent_session)
        hub.home.review_just_ended.connect(
            partial(open_recent_session, open_saved=True)
        )
        hub._live_session_id_for = history.session_id_for
        fetch_recent_sessions()
    # the text size changed - Windows' or the app's own (Settings > App)
    hub.window.text_size_changed.connect(transcripts.restyle)
    hub.window.text_size_changed.connect(windows.restyle)  # their chrome
    hub.window.text_size_changed.connect(hub.retheme)  # the logo, at its size
    menu = desktop.tray_menu  # and Qt's other own parts (`style.size_qt_parts`)
    hub.window.text_size_changed.connect(lambda: style.size_qt_parts(menu))
    menu.aboutToShow.connect(lambda: style.size_qt_parts(menu))  # later submenus
    style.size_qt_parts(menu)
    return Interface(
        windows,
        transcripts,
        panels,
        hub,
        history,
        history_archive,
        page.finish_pending_keep_on_close if page is not None else None,
        page,
        refresh_recent_sessions,
        recovered_orphans,
    )


def open_update_folder(appimage: AppImage | None = None) -> None:
    """Open the install folder so the learner can move a read-only AppImage."""
    here = appimage if appimage is not None else this_appimage()
    folder = (
        here.file.parent if here is not None else Path(sys.executable).resolve().parent
    )
    QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder)))


class UpdateShown(QObject):
    """Offer updates on Home and in the tray without interrupting a game or call.

    On metered connections, wait for permission to download. A read-only
    AppImage needs to move to a writable folder before it can update."""

    _found = Signal(object, object, object)

    def __init__(
        self,
        home: HomePage,
        desktop: DesktopApp,
        restart: Callable[[], None],
        download_anyway: Callable[[], None] = lambda: None,
        open_app_folder: Callable[[], None] = lambda: None,
        *,
        clock: Callable[[], float] | None = None,
    ) -> None:
        """`restart`: Restart now (Quit now on Linux); `download_anyway`: Download anyway, on a metered
        connection; `open_app_folder`: recovery action when not writable."""
        super().__init__(desktop)
        self.offer = RestartOffer(clock=clock) if clock is not None else RestartOffer()
        self.home, self.desktop = home, desktop
        self._found.connect(self._show, Qt.ConnectionType.QueuedConnection)
        home.restart_wanted.connect(restart)
        home.update_later.connect(self._later)
        home.download_anyway_wanted.connect(download_anyway)
        home.open_app_folder_wanted.connect(open_app_folder)
        desktop.install_update.triggered.connect(restart)

    def found(
        self, found: Found, downloaded: Update | None, held: Update | None = None
    ) -> None:
        """A look's outcome, from the updates' thread: `held`, an update
        found on a metered connection and not downloaded."""
        self._found.emit(found, downloaded, held)

    @Slot(object, object, object)
    def _show(
        self, found: Found, downloaded: Update | None, held: Update | None
    ) -> None:
        if self.offer.found(downloaded, held):
            asking = self.offer.asking or self.offer.asking_to_download
            if asking is not None:
                log.info(
                    "update %s offered on Home%s",
                    asking.version,
                    "" if self.offer.asking else " to download (metered)",
                )
        # each time: a Download anyway that failed shows its button again
        if (asking := self.offer.asking) is not None:
            self.home.show_update(asking.version, whats_new(asking.notes))
        elif (waiting := self.offer.asking_to_download) is not None:
            self.home.show_update(
                waiting.version, whats_new(waiting.notes), metered_size=waiting.size
            )
        else:
            self.home.show_update(None)
        self.home.show_update_not_writable(
            found is Found.NOT_WRITABLE and downloaded is None
        )
        version = downloaded.version if downloaded else None
        self.desktop.show_update_ready(version)

    def _later(self) -> None:
        log.info(
            "update: Later - suppressed for %dh or until a newer version",
            REPROMPT_AFTER_HOURS,
        )
        self.offer.later()
        self.home.show_update(None)


def start_notice(set_aside: Path | None, taken_off: Sequence[str]) -> str:
    """Summarize settings set aside and unavailable saved languages at startup."""
    said = []
    if set_aside is not None:
        said.append(
            _tr_app(
                "Your settings couldn't be read, so they've been reset."
                " The old file is kept beside them as {name}."
            ).format(name=set_aside.name)
        )
    if taken_off:
        said.append(taken_off_note(taken_off))
    return " ".join(said)


def once_running(call: Callable[[], None]) -> None:
    """Defer dialogs until the event loop starts so Qt honours Quit from the tray."""
    QTimer.singleShot(0, call)


def plus_is_back(connection: ConnectionState | None, line: PlanLine) -> bool:
    """Return whether restored Plus access should resume listening after close code 4009."""
    return connection is ConnectionState.PLUS_ENDED and line.has_plus


def kept_level(data: Path, code: str) -> KnownLine | None:
    """Read the saved level without opening an inactive language's store (decision 0048)."""
    if tier_of(code) is Tier.NONE:
        return None
    stored = read_level_file(learning_file(data, code))
    return KnownLine.stored(stored.scheme, stored.midpoint) if stored else None


def learner_dictionary(english: bool) -> str:
    """The learner's dictionary - its file's name, and the start of every
    entry ID in their learning data: CC-CEDICT for a Chinese learner,
    ECDICT for an English one."""
    return "ecdict" if english else "cedict"


ENGLISH_IN_ENGLISH = "ecdict-en.sqlite"
"""The English dictionary with its meanings in English (decision 0211):
ECDICT's entries, IDs, inflections and ranks, the meanings from Open
English WordNet and our own (`tools.dictionaries.english_meanings`)."""


def learner_dictionary_file(dictionaries: Path, english: bool, meanings: str) -> Path:
    """Choose CC-CEDICT for Chinese and ECDICT for English (decision 0211).

    Use Chinese meanings for English when requested or when the English
    meanings file is absent."""
    chinese = dictionaries / f"{learner_dictionary(english)}.sqlite"
    if not english or meanings == "zh":
        return chinese
    in_english = dictionaries / ENGLISH_IN_ENGLISH
    if in_english.is_file():
        return in_english
    log.info("dictionary: %s not found, English meanings in Chinese", in_english.name)
    return chinese


def installer_packs(dictionaries: Path) -> Path:
    """Where a build made with `--packs` keeps the packs it carries
    (decision 0124): `dictionaries/packs` in the app's folder, read before
    any download and never written; from source, nowhere."""
    return dictionaries / "packs" if installed() else dictionaries / "no-packs"


def packs_folder(dictionaries: Path, data: Path) -> Path:
    """Where the dictionary packs are kept (decision 0089): an installed
    copy's with the learner's data (`data`), never in the install folder -
    an update replaces that whole folder, and the Microsoft Store's can't
    be written - so a pack stays through every update; from source, in
    `dictionaries` (`build/dictionaries`), where `tools.dictionaries.packs`
    writes them."""
    if installed():
        return data / "dictionaries"
    return dictionaries / "packs"


def learner_tools(
    dictionaries: Path,
    english: bool,
    data: Path,
    basic: dict[str, BasicDictionary] | None = None,
    meanings: str = "en",
    explained: MeaningsShelf | None = None,
) -> tuple[LearningTools, BackgroundLearningStore]:
    """Open the language's own vocabulary, dictionary and learning store.

    A downloaded meanings file takes precedence over the bundled meanings
    (decision 0234). A dictionary failure at startup or during a lookup
    leaves captions running and the learner's data intact.

    Set unreadable learning data aside and start fresh at startup. A failed
    save disables further saves for the session. A newer store format blocks
    startup to prevent data loss."""
    file = GuardedDictionary(learner_dictionary_file(dictionaries, english, meanings))
    dictionary: ChineseDictionary | EnglishDictionary = (
        EnglishDictionary(file) if english else ChineseDictionary(file)
    )
    if isinstance(dictionary, EnglishDictionary) and explained is not None:
        dictionary.explain_in(explained.view(learner_dictionary(english)))
    scheme = ENGLISH_FREQUENCY if english else DEFAULT_CHINESE_SCHEME
    tools, store = _learner(
        lambda: dictionary,
        learning_file(data, "en" if english else "zh"),
        scheme.id,
        basic,
        dictionary_problem=lambda: file.problem,
    )
    file.on_problem = lambda _: tools.dictionary_out.emit()  # a query failed
    return tools, store


def pack_learner_tools(
    code: str, data: Path, basic: dict[str, BasicDictionary]
) -> tuple[LearningTools, BackgroundLearningStore]:
    """Use a separate learning store per pack language (decision 0175).

    Look up the current pack on each query so replacements take effect
    immediately. Pack languages use frequency ranks and a word count
    instead of named levels."""
    nothing = absent_dictionary(code)
    return _learner(
        lambda: basic.get(code, nothing),
        learning_file(data, code),
        ENGLISH_FREQUENCY.id,
        basic,
        pack=code,
        starting=KnownLine.words(UNKNOWN_LEVEL_LINKS_FROM),
    )


def characters_of(
    dictionary_now: Callable[[], object], scheme: Callable[[], str]
) -> Callable[[EntryFacts], Sequence[EntryFacts]]:
    """Cache character entries per compound and scheme for learning load.
    Skip single characters and characters without their own entry."""
    kept: dict[tuple[EntryId, str], tuple[EntryFacts, ...]] = {}

    def parts(word: EntryFacts) -> Sequence[EntryFacts]:
        key = (word.entry_id, scheme())
        found = kept.get(key)
        if found is None:
            found = ()
            dictionary = dictionary_now()
            if isinstance(dictionary, ChineseDictionary):
                entry = dictionary.entry(word.entry_id)
                text = entry.headword if entry is not None else ""
                if len(text) >= 2:
                    each = [dictionary.words_in(c, key[1]) for c in text]
                    if all(len(w) == 1 for w in each):
                        found = tuple(w[0].entry for w in each)
            kept[key] = found
        return found

    return parts


def _learner(
    dictionary_now: Callable[
        [], ChineseDictionary | EnglishDictionary | BasicDictionary
    ],
    path: Path,
    scheme_id: str,
    basic: dict[str, BasicDictionary] | None,
    dictionary_problem: Callable[[], DictionaryProblem | None] | None = None,
    pack: str | None = None,
    starting: KnownLine | None = None,
) -> tuple[LearningTools, BackgroundLearningStore]:
    """A language's vocabulary over its learning data at `path`, and its
    tools (`learner_tools`, `pack_learner_tools`). `dictionary_now`: the
    language's dictionary, asked each time - a pack's can change during
    the run."""

    def facts(entry_id: EntryId, scheme: str) -> EntryFacts | None:
        return dictionary_now().facts(entry_id, scheme)

    def level_words(scheme: str, level: int) -> int | None:
        found = SCHEMES.get(scheme)
        return found.words_at(level) if found else None

    path.parent.mkdir(parents=True, exist_ok=True)
    opened: list[SqliteLearningStore] = []

    def open_store() -> SqliteLearningStore:
        opened.append(open_learning_store(path))
        return opened[-1]

    # Learning's saves on a thread of their own: never waited for here
    store = BackgroundLearningStore(open_store)

    def describe(entry_id: EntryId) -> EntryText | None:
        from polyglotic_desktop.ui.learning import describe_entry

        return describe_entry(dictionary_now(), entry_id)

    def vocabulary_over(store: BackgroundLearningStore) -> Vocabulary:
        return Vocabulary(
            store,
            facts,
            scheme_id,
            level_words=level_words,
            starting=starting,
            describe=describe,
        )

    vocabulary = vocabulary_over(store)
    if store.out:  # The first read can reveal damage SQLite's check missed.
        store.close()
        store = BackgroundLearningStore(open_store)
        vocabulary = vocabulary_over(store)
    # after a dictionary update (decision 0007): one query, not one a word met
    vocabulary.follow_merged_entries(dictionary_now().merged_ids())
    tools = LearningTools(
        vocabulary,
        dictionary_now(),
        deck_writer=GenankiDeckWriter(),
        basic=basic,
        dictionary_problem=dictionary_problem,
        learning_data_new=opened[-1].created,
        learning_set_aside=next((o.set_aside for o in opened if o.set_aside), None),
        pack=pack,
    )
    found = dictionary_now()
    if isinstance(found, ChineseDictionary):
        vocabulary.knowledge.parts = characters_of(
            dictionary_now, lambda: vocabulary.scheme
        )
    store.on_damaged = tools.learning_damaged.emit
    store.on_deleted = tools.learning_deleted.emit
    store.on_not_deleted = tools.learning_not_deleted.emit
    return tools, store


def shortcut_command(environ: Mapping[str, str] | None = None) -> str:
    """Return the desktop shortcut command for this AppImage or source checkout."""
    env = os.environ if environ is None else environ
    found = env.get("APPIMAGE") or f"{sys.executable} -m polyglotic_desktop.main"
    if " " in found and env.get("APPIMAGE"):
        return f'"{found}"'
    return found


def windows_deleted() -> None:
    """Delete windows while both Python and Qt are alive to avoid exit crashes.

    Process deferred deletions first, then query Qt after each deletion
    because a window can own other windows."""
    QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    for _ in range(1000):  # a bound, never reached: each pass deletes one
        alive = QApplication.topLevelWidgets()
        if not alive:
            break
        shiboken6.delete(alive[0])
    QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)


QUIT_SIGNALS = ("SIGINT", "SIGTERM")
"""Handle process termination through the same cleanup as tray Quit."""


def quit_on_signals(app: QApplication) -> None:
    """Each of `QUIT_SIGNALS` ends the event loop, so the one quit path
    (`aboutToQuit`) runs. Python runs the handler on the interface thread
    between two of its own steps - its timers run some every second - and
    the handler only asks the loop, at its next turn. Before this nothing
    handled Ctrl+C: Python raised KeyboardInterrupt inside whichever slot
    ran next, and `CrashLog` lets that one pass."""

    def asked(_number: int, _frame: object) -> None:
        QTimer.singleShot(0, lambda: app.exit(0))

    for name in QUIT_SIGNALS:
        number = getattr(signal, name, None)
        if number is not None:
            signal.signal(number, asked)


def main(argv: list[str] | None = None) -> None:
    """Defer garbage collection through first paint and restore it on early exits."""
    collecting = gc.isenabled()
    gc.disable()
    try:
        _start_and_run(argv, gc.enable if collecting else lambda: None)
    finally:
        if collecting:
            gc.enable()


def _diagnostic_services() -> StartupServices:
    """The ordinary startup operations deliberately shared with diagnostics."""
    from polyglotic_desktop.main import diagnostics

    return diagnostics.StartupServices(
        installed=installed,
        this_copys_release=this_copys_release,
        programs_library_path=programs_library_path,
        os_adapters=os_adapters,
        learner_dictionary=learner_dictionary,
        learner_tools=learner_tools,
        new_interface=new_interface,
        new_report=new_report,
        installer_packs=installer_packs,
        updater=updater,
        window_theme=window_theme,
        wire_caption_windows=wire_caption_windows,
        wire_transcripts=wire_transcripts,
        open_pack=open_pack,
        updates=UPDATES,
        feed_keys=FEED_KEYS,
        rfc8032_test_1=RFC8032_TEST_1,
        lazy_exports=_LAZY_EXPORTS,
        load_lazy_export=__getattr__,
    )


def _start_and_run(argv: list[str] | None, shown: Callable[[], None]) -> None:
    """`main`'s start and run; `shown` is called once the window has painted."""
    boot = prepare_start(argv, _diagnostic_services)
    if boot is None:
        return
    opened = show_first_window(
        boot,
        shown,
        learner_tools=learner_tools,
        new_interface=new_interface,
        kept_level=kept_level,
        start_notice=start_notice,
        windows_deleted=windows_deleted,
        relaunch=lambda argv: _lazy("relaunch_app")(argv),
    )
    if opened is None:
        return

    app, args, system = boot.app, boot.args, boot.system
    data, release, updates = boot.data, boot.release, boot.updates
    store, outbox, run_note = boot.store, boot.outbox, boot.run_note
    credentials, app_info = boot.credentials, boot.app_info
    account_sign_in = boot.account_sign_in
    crashes, crashed = boot.crashes, boot.crashed
    previous_run, previous_crash_report = boot.previous_run, boot.previous_crash_report
    freeze_watch, freeze_heartbeat = boot.freeze_watch, boot.freeze_heartbeat
    meanings, explained = boot.meanings, boot.explained
    desktop, interface, per_app = opened.desktop, opened.interface, opened.per_app
    windows, hub = interface.windows, interface.hub
    over, started = opened.over, opened.started
    tools, learning_store = started.tools, started.learning_store

    show_whats_new(
        hub,
        desktop.settings,
        release.version,
        started.new,
        interface_language.in_use(app) == interface_language.ENGLISH,
    )
    if desktop.apps is not None:
        desktop.apps.look()

    # Keep connection and speech imports off the first paint path.
    from polyglotic_desktop.main.listening_control import chosen, wire_listening
    from polyglotic_desktop.main.live_session import caption_timing, wire_live_session
    from polyglotic_desktop.main.window_wiring import caption_connection
    from polyglotic_desktop.platform.speech_pipeline import SpeechPipeline
    from polyglotic_desktop.startup_updates import (
        _periodic_update_checks,
        language_restart_action,
    )

    beta = account_sign_in.accounts

    # Read-ahead competes with window construction. Begin after the first paint.
    from polyglotic_desktop.main.learning_sync import LearningSync

    learning = LearningSync(
        tools, desktop, data, outbox, learner_dictionary(opened.english)
    )
    exchanged, exchange = learning.qt, learning.exchange

    value = desktop.settings.value
    timing = caption_timing(value)

    from polyglotic_desktop.main.recording_setup import setup_recording

    setup = setup_recording(
        data,
        interface,
        desktop,
        tools,
        exchanged,
        audio_clipping=value.audio_clipping,
        you_label=_tr_app("You"),
    )
    recording = setup.coordinator
    clips, session_audio = recording.clips, recording.session_audio
    archive = interface.history_archive

    live = wire_live_session(
        desktop,
        interface,
        tools,
        recording,
        chosen=partial(chosen, desktop, windows),
        timing=timing,
        clips=clips,
        outputs_playing=system.outputs_playing,
        make_pipeline=SpeechPipeline,
        outbox=outbox,
        exchange=exchange,
        app_info=app_info,
        first=started.first,
        updates=updates,
        connect=partial(
            caption_connection, args.server, credentials, app_info, exchange
        ),
    )
    pipeline, listener, connection = live.pipeline, live.listener, live.connection
    from polyglotic_desktop.main.reports import Reports

    reports = Reports(
        desktop,
        windows,
        over,
        data=data,
        server=args.server,
        credentials=credentials,
        app_info=app_info,
        exchange=exchange,
        held_speech=pipeline.held_speech,
        shown=lambda: sources.shown(),
        facts=lambda parts: report_facts(
            app_info, release.channel, parts, per_app.line, system.sound_devices
        ),
        submit=submit_report_dialog,
    )
    crashes.session = lambda: listener.session_id
    reports.connect(listener, account_sign_in.cohort.take)
    desktop.set_activity(pipeline.activity)
    settings_page = hub.settings

    relaunch_at_exit = False

    def restart_for_language() -> None:
        """Save state and release the lock before relaunching in the new language."""

        def relaunch_at_quit() -> None:
            nonlocal relaunch_at_exit
            relaunch_at_exit = language_restart_action(updates)

        desktop.request_quit(relaunch_at_quit)

    settings_page.language_restart_wanted.connect(restart_for_language)

    def restart_into_update() -> None:
        """Quit cleanly before applying the update. Windows and macOS relaunch
        the app. On Linux the AppImage replaces itself on exit."""

        def apply_at_quit() -> None:
            if on_linux():
                log.info("quit now: the update applies as the app quits")
            else:
                log.info("restart now: the update applies as the app quits")
                updates.restart_when_quitting()

        desktop.request_quit(apply_at_quit)

    from polyglotic_desktop.main.releases_and_notices import recover_not_writable

    def recover_update_folder() -> None:
        recover_not_writable(
            desktop=desktop,
            parent=hub.home,
            place=system.translocation() if system.translocation else None,
        )

    update_shown = UpdateShown(
        hub.home,
        desktop,
        restart_into_update,
        updates.download_anyway,
        recover_update_folder,
    )
    updates.tell(update_shown.found)
    settings_page.set_notices(third_party_notices())

    if previous_run is not None and previous_crash_report is not None:
        # Modeless: captioning and startup continue while the learner decides.
        _lazy("offer_previous_crash")(
            previous_crash_report,
            over,
            lambda details: reports.open_report_dialog(
                "problem", None, crash_details=details
            ),
        )
    elif crashed is not None and crashed.offer_at_start(previous_run, release.version):
        hub.home.offer_crash_report(crashed.at_start)
        hub.home.crash_report_wanted.connect(
            lambda: reports.open_feedback("problem", crashed.session_id)
        )
    settings_page.set_version(
        release.version, release.channel, store=boot.store_copy is not None
    )

    learning.connect_counted(connection.learned)

    control = wire_listening(
        desktop,
        hub,
        live,
        credentials=credentials,
        signing_out=lambda: auth.signing_out(),
        recording=recording,
        system=system,
    )

    from polyglotic_desktop.main.account_status import AccountStatus
    from polyglotic_desktop.main.auth import wire_auth
    from polyglotic_desktop.main.billing import BillingController

    account_status = AccountStatus(
        hub,
        desktop,
        windows,
        credentials,
        account_sign_in,
        show_usage_meter=show_usage_meter,
        plus_is_back=plus_is_back,
    )
    billing = BillingController(
        hub, account_sign_in, account_status, lambda: captions_reach_server(args.server)
    )
    auth = wire_auth(
        app,
        desktop,
        hub,
        windows,
        credentials=credentials,
        account_sign_in=account_sign_in,
        beta=beta,
        status=account_status,
        billing=billing,
        listener=listener,
        connection=connection,
        reports=reports,
        exchange=exchange,
        exchanged=exchanged,
        history_enabled=lambda: (
            desktop.settings.value.history_enabled
            if boot.history_start is HistoryHold.RELEASE_OFF
            else archive is not None
        ),
        set_aside_copies=lambda: sum(
            s.set_aside_copies() for s in (learning_store, *learning.beside)
        ),
        forget_recent=pipeline.forget_recent,
        transition=control.transition,
        once_running=once_running,
        code_asked=started.code_asked,
    )
    apps = desktop.apps
    assert apps is not None  # main always gives DesktopApp the app list
    aloud = system.sound_out()
    from polyglotic_desktop.main.voices import start_voices

    voices = start_voices(
        system,
        desktop,
        interface,
        tools,
        pipeline,
        clips,
        hub.settings.audio_clips,
        recording,
        session_audio,
    )
    # the pages not on show in the window's stylesheet once the start is
    # done, so a first click on one doesn't wait for it (decision 0158)
    QTimer.singleShot(PAGES_STYLED_AFTER_START_MS, hub.window.style_ahead)
    from polyglotic_desktop.main.pack_start import schedule_pack_updates, start_packs

    packs = start_packs(
        desktop,
        hub,
        windows,
        interface.panels,
        folder=packs_folder(args.dictionaries, data),
        basic=boot.basic,
        meanings=meanings,
        reader=pack_reader(release.version),
        storage=pack_storage(args.packs_from, args.packs_key, installed()),
        metered=system.metered,
        installer=installer_packs(args.dictionaries),
        open_url=_open_pack_url,
        recordings=voices.recordings,
        dictionaries=args.dictionaries,
        explained=explained,
        explained_in=boot.explained_in,
        traditional_japanese_glosses=interface_language.in_use(app) == "zh_TW",
        font_folder=fonts_folder(data),
        font_reader=pack_reader(app_info.app_version),
    )
    trace_kept_small = QTimer(desktop, interval=CRASH_TRACE_CHECK_MS)
    trace_kept_small.timeout.connect(boot.crash_trace.keep_small)
    trace_kept_small.start()
    schedule_pack_updates(desktop, packs)

    from polyglotic_desktop.main.capture_setup import start_capture
    from polyglotic_desktop.main.dictation_setup import start_dictation

    follow_demand = partial(control.transition, "follow")
    capture = start_capture(
        desktop,
        interface,
        system,
        apps=apps,
        per_app=per_app,
        aloud=aloud,
        pipeline=pipeline,
        connection=connection,
        exchange=exchange,
        recording=recording,
        clips=clips,
        handoff=control.handoff,
        initially_signed_in=auth.initially_signed_in,
        bindings=setup.bindings,
        start_dictation=partial(
            start_dictation,
            app=app,
            desktop=desktop,
            hub=hub,
            system=system,
            pipeline=pipeline,
            listener=listener,
            speech_queue=control.queue,
            mic_held=voices.dictation_has_mic,
            signed_in=lambda: credentials.load() is not None,
            follow_demand=follow_demand,
        ),
        follow_demand=follow_demand,
        on_linux=on_linux,
    )
    sources = capture.sources
    dictation = capture.dictation

    sharing = learning.start_sharing(
        hub,
        windows,
        packs,
        setup.sentence_clips,
        interface.history,
        own=opened.own,
        load_full=lambda code: learner_tools(
            args.dictionaries, code == "en", data, tools.basic, meanings, explained
        ),
        load_pack=pack_learner_tools,
        follow_mandarin=live.mandarin.follow,
    )
    checking = QTimer(desktop, interval=CHECK_EVERY_MIN * 60_000)
    _periodic_update_checks(checking, updates)
    checking.start()
    if not auth.async_credentials:
        reports.send_waiting()  # reports kept from last time
    resending = reports.start_resending()

    settings_page.show_command(shortcut_command())
    from polyglotic_desktop.main.shortcuts import start_shortcuts

    shortcuts = start_shortcuts(
        app,
        desktop,
        hub,
        system,
        global_hotkeys=_BUILD_IDENTITY.global_hotkeys,
        dictation_key_box=dictation.key_box,
        front_changed=windows.front_changed.emit,
    )

    sources.seed_titles(desktop.settings.value)
    capture.settings.follow_windows()
    if not windows.windows:  # no change for set_captioned to announce
        windows.mic_wanted.emit(False)
    capture.settings.connect()
    auth.start()
    sources.follow(desktop.settings.value)

    def stop_live_controls() -> None:
        # The last layout saves still go to the settings store. Stop the
        # runtime listeners first so those saves cannot start input again.
        interface.quitting = True
        capture.settings.disconnect()
        shortcuts.stop_hotkeys()
        dictation.key.stop()

    import time

    from polyglotic_desktop.adapters.run_health import QUIT_DEADLINE_SECONDS
    from polyglotic_desktop.connection.client import CONNECTION_CLOSE_TIMEOUT_SEC

    quit_started = 0.0

    def note_quit_start() -> None:
        nonlocal quit_started
        quit_started = time.monotonic()

    def connection_close() -> None:
        elapsed = 0.0 if quit_started == 0.0 else time.monotonic() - quit_started
        remaining = max(0.0, QUIT_DEADLINE_SECONDS - 1.0 - elapsed)
        connection.close(timeout=min(CONNECTION_CLOSE_TIMEOUT_SEC, remaining))

    application_parts = (
        note_quit_start,
        credentials.close,
        freeze_heartbeat.stop,
        freeze_watch.stop if freeze_watch is not None else None,
        resending.stop,
        reports.sender.close,
        reports.problem_sender.close,
        stop_live_controls,
        dictation.controller.stop,
        dictation.mic.stop,
        shortcuts.in_front.stop,
        capture.looking.stop,
        capture.hearing.stop,
        sharing.stop,
        checking.stop,
        voices.speaker.close if voices.speaker is not None else None,
        pipeline.stop,
        hub.flush_words_undo,
        exchanged.finish_pending_sentence_saves,
        interface.close,  # the windows' choices and History discard go to their workers
        clips.close,
        desktop.close,
        store.close,  # after the last save: written before the app ends
        updates.at_exit,
        boot.watchdog.stop,
        connection_close,  # bounded drain before outbox closes
        outbox.close,  # after the connection's last: what waits is written
        partial(exchanged.close_learning, learning_store, learning.beside),
    )
    quit_cleanly = CleanShutdown(
        [
            ("application parts", close)
            for close in application_parts
            if close is not None
        ]
        + [("language packs", packs.close), ("running note", run_note.finish)],
        timed_out=lambda part: log.error(
            "quit: the 3 second limit ended the app while closing %s", part
        ),
        timeout_details=lambda detail: log.error(
            "quit: shutdown callback timings (%s)", detail
        ),
        before_force_exit=run_note.finish,
    )
    # Every quit source converges here: tray Quit, the last window and an
    # update's restart end the event loop (aboutToQuit); Windows' session
    # end calls it before its handler returns; Ctrl+C and a termination
    # signal end the loop (`quit_on_signals`). It's idempotent because a
    # session end brings more than one notification. (A second start has
    # no quit to ask for: `one_copy.COMMANDS`.)
    app.aboutToQuit.connect(quit_cleanly)
    session_end = _lazy("WindowsSessionEnd")(quit_cleanly)
    native_session_filter = None
    if os.name == "nt":
        native_session_filter = _lazy("NativeSessionFilter")(session_end)
        app.installNativeEventFilter(native_session_filter)
    try:
        quit_on_signals(app)
        crashes.running = True
        code = app.exec()
    finally:
        if native_session_filter is not None:
            app.removeNativeEventFilter(native_session_filter)
    windows_deleted()
    if relaunch_at_exit:
        if boot.copy is not None:
            boot.copy.lock.release()
        _lazy("relaunch_app")(boot.given_argv)
    sys.exit(code)


_LAZY_EXPORTS: dict[str, tuple[str, str]] = {
    "NativeSessionFilter": ("adapters.windows_session", "NativeSessionFilter"),
    "WindowsSessionEnd": ("adapters.windows_session", "WindowsSessionEnd"),
    "offer_previous_crash": ("ui_next.crash_offer", "offer_previous_crash"),
    "relaunch_app": ("adapters.relaunch", "relaunch"),
}


def __getattr__(name: str) -> Any:
    if (target := _LAZY_EXPORTS.get(name)) is not None:
        module_name, attr = target
        value = getattr(
            importlib.import_module(f"polyglotic_desktop.{module_name}"), attr
        )
        globals()[name] = value
        return value
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def _lazy(name: str) -> Any:
    return globals().get(name) or __getattr__(name)


if __name__ == "__main__":
    main()
