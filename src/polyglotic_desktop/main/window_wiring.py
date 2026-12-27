"""Connect caption windows, History and transcripts to the desktop and listening session."""

from __future__ import annotations

from collections.abc import Callable
from functools import partial
from itertools import chain
from typing import TYPE_CHECKING

from PySide6.QtCore import QObject, QTimer
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QApplication

from polyglotic_desktop.app.sessions import TICK_SECONDS, CaptionArchiveSubscription
from polyglotic_desktop.connection.app import AppInfo
from polyglotic_desktop.core.listening.history import copied_text, newest_finished
from polyglotic_desktop.core.listening.sources import MIC, SAMPLE
from polyglotic_desktop.core.shared.open_beta import Account, UsageWarnings, usage_meter
from polyglotic_desktop.main.hub import Hub, window_theme
from polyglotic_desktop.main.panels_and_offers import (
    line_choices,
    pace_word_counter,
    shortcut_text,
)
from polyglotic_desktop.main.qt_listener import QtListener
from polyglotic_desktop.main.releases_and_notices import MicAsked, window_notice
from polyglotic_desktop.main.settings_projection import (
    caption_look,
    captioned_apps,
    second_language_chosen,
    second_languages,
    stop_captioning,
)
from polyglotic_desktop.main.sources import Sources
from polyglotic_desktop.ports.credentials import CredentialStore
from polyglotic_desktop.ports.system import MicPermission
from polyglotic_desktop.ui.app import DesktopApp
from polyglotic_desktop.ui.learning import LearningTools
from polyglotic_desktop.ui.open_beta import system_time_zone
from polyglotic_desktop.ui.settings import SOURCE_KEY_SAMPLE
from polyglotic_desktop.ui_next.caption_windows import CaptionWindows
from polyglotic_desktop.ui_next.transcripts import Transcripts
from polyglotic_desktop.ui_next.usage import exhausted_text, tray_line, warning_text
from polyglotic_desktop.ui_next.views.caption_window import minutes_used_up

if TYPE_CHECKING:
    from polyglotic_desktop.connection.client import Connection
    from polyglotic_desktop.connection.exchange import DataExchange
    from polyglotic_desktop.connection.milestones import Milestones
    from polyglotic_desktop.ui_next.history_page import HistoryPage


def caption_connection(
    server: str,
    credentials: CredentialStore,
    app: AppInfo,
    exchange: DataExchange,
    listener: QtListener,
    windows: CaptionWindows,
    *,
    milestones: Milestones | None = None,
    capture_restarts: Callable[[], int] | None = None,
    tools: LearningTools | None = None,
) -> Connection:
    """Connect the listening session and its quiet ticks to the real caption windows."""
    from polyglotic_desktop.adapters.spoken_words import count_spoken_words
    from polyglotic_desktop.connection.client import Connection

    count_words = pace_word_counter(tools) if tools is not None else count_spoken_words
    return Connection(
        server,
        credentials,
        app,
        exchange,
        listener,
        milestones=milestones,
        capture_restarts=capture_restarts,
        time_zone=system_time_zone(),
        count_words=count_words,
    )


def _wire_window_updates(
    surface: CaptionWindows | Transcripts, desktop: DesktopApp
) -> None:
    desktop.feed.applied.connect(surface.apply)
    desktop.feed.dictionary_ready.connect(surface.dictionary_ready)
    live = desktop.go_live
    live.triggered.connect(surface.go_live)
    surface.set_live_keys(shortcut_text(live))
    live.changed.connect(lambda: surface.set_live_keys(shortcut_text(live)))
    desktop.pause.toggled.connect(surface.set_paused)
    surface.set_paused(desktop.pause.isChecked())
    if desktop.tools is not None:
        desktop.tools.changed.connect(surface.learning_changed)


def wire_caption_windows(
    windows: CaptionWindows,
    desktop: DesktopApp,
    send_settings: Callable[[], None],
    mic_permission: MicPermission | None = None,
    *,
    follow_language_settings: bool = True,
) -> MicAsked:
    """The caption windows in step with the app: captions, notices,
    pause, today's free minutes used (the server's count) and the listening
    mark reach them - and signed out, they go until the learner signs in
    (`CaptionWindows`); lock and hide every window are the app's commands
    (tray, Home, hotkeys), which the windows' own buttons check; "Caption
    my own speech" is on while any window shows my speech - with the OS's
    leave to hear the mic, where it asks (`MicAsked`, returned) - and turns
    it on or off in every window; Learning's changes redraw the highlights; a
    window's close unticks its app; its timing chip sets the session's;
    each window's label follows its app's source as it's found;
    All caption settings... opens Settings > Captions (`Hub`) and Open transcript its
    transcript window (`wire_transcripts`); a music player's Lyrics switch
    is the learner's Lyrics setting."""

    windows.languages_changed.connect(send_settings)
    windows.lyrics_wanted.connect(lambda on: desktop.settings.update(lyrics=on))

    def save_language(key: str, field: str, code: str) -> None:
        value = desktop.settings.value
        languages = dict(value.preset_languages)
        languages[key] = {**languages.get(key, {}), field: code}
        changes: dict[str, object] = {"preset_languages": languages}
        if field == "translate_into" and code and not value.show_translation:
            changes["show_translation"] = True
        desktop.settings.update(**changes)

    windows.save_preset_language = save_language
    if follow_language_settings:  # standalone windows without follow_settings
        desktop.settings.changed.connect(
            lambda: windows.set_preset_languages(
                desktop.settings.value.preset_languages
            )
        )
    asked = MicAsked(windows, desktop, mic_permission)
    windows.mic_wanted.connect(asked.wanted)
    desktop.caption_mic.toggled.connect(
        lambda on: (
            windows.set_show_mic_everywhere(on)
            if on != windows.show_mic_anywhere
            else None
        )
    )
    windows.lock_wanted.connect(lambda: desktop.lock_windows.setChecked(True))
    windows.unlock_wanted.connect(lambda: desktop.lock_windows.setChecked(False))
    windows.hide_wanted.connect(lambda: desktop.hide_windows.setChecked(True))
    # Respect the learner's preference when speech starts in a hidden window.
    windows.show_wanted.connect(lambda: desktop.hide_windows.setChecked(False))
    # what a locked window says unlocks it: the hotkey as it is now - none if
    # it doesn't work here (`hotkeys_not_working`) - set before the windows lock
    lock = desktop.lock_windows
    windows.set_unlock_keys(shortcut_text(lock))
    lock.changed.connect(lambda: windows.set_unlock_keys(shortcut_text(lock)))
    desktop.lock_windows.toggled.connect(windows.set_locked)
    desktop.hide_windows.toggled.connect(windows.set_hidden)
    windows.set_locked(desktop.lock_windows.isChecked())
    windows.set_hidden(desktop.hide_windows.isChecked())
    desktop.text_bigger.triggered.connect(lambda: windows.step_text(1))
    desktop.text_smaller.triggered.connect(lambda: windows.step_text(-1))
    desktop.caption_controls.triggered.connect(windows.open_bar_controls)

    def copy_newest() -> None:
        newest = newest_finished(desktop.feed.history.captions)
        clipboard = QGuiApplication.clipboard()
        if newest is None or clipboard is None:
            return
        clipboard.setText(copied_text(newest))
        windows.show_notice(
            QApplication.translate("CaptionWindows", "Copied the newest caption")
        )

    desktop.copy_caption.triggered.connect(copy_newest)
    windows.stop_wanted.connect(
        lambda key: desktop.settings.update(
            **stop_captioning(desktop.settings.value, key)
        )
    )
    windows.second_language_wanted.connect(
        lambda target, second: desktop.settings.update(
            **second_language_chosen(desktop.settings.value, target, second)
        )
    )

    def relabel() -> None:
        labels = desktop.source_labels()
        windows.set_labels(labels, labels[MIC].name)

    # An app found after its window opened takes its display name.
    desktop.labels_changed.connect(relabel)
    if not windows.labels:
        relabel()
    _wire_window_updates(windows, desktop)
    desktop.feed.captioned.connect(windows.captioned)
    desktop.caption_notice.connect(windows.show_notice)
    desktop.connection_changed.connect(
        lambda state, retry_in: windows.set_connection(
            window_notice(state, desktop.unreachable), retry_in
        )
    )
    desktop.minutes_changed.connect(
        lambda _used, left: windows.set_minutes_used(minutes_used_up(left))
    )
    desktop.captions_failing.connect(windows.set_failing)
    desktop.connection_unstable.connect(windows.set_unstable)
    return asked


def wire_history(
    history: CaptionArchiveSubscription,
    sources: Sources,
    parent: QObject,
    windows: CaptionWindows | None = None,
) -> QTimer:
    """Identify each captured source for local History and retry pending discards."""
    from polyglotic_desktop.main.sentence_audio import bind_history_sources

    bind_history_sources(history, sources, windows)
    tick = QTimer(parent, interval=round(TICK_SECONDS * 1000))
    tick.timeout.connect(history.tick)
    tick.start()
    return tick


def show_history_session_end(
    history: CaptionArchiveSubscription | None,
    windows: CaptionWindows,
) -> None:
    """Finish History once and show each source's retention status when enabled."""
    review = windows.session_review
    on_closed = getattr(windows, "on_closed_session_end", None)
    new_words = review.record.take_new_word_count() if review is not None else 0
    if history is None:
        return

    def dispatch(callback: Callable[[], None]) -> None:
        QTimer.singleShot(0, windows, callback)

    delete_generation = getattr(history, "delete_generation", 0)
    had_windows = bool(getattr(windows, "windows", True))
    finished = history.finish_session(dispatch)
    if history.asks_before_quit:
        return

    saved_count, open_review = (
        review.prepare(finished) if review is not None else (0, None)
    )

    def present(saved: dict[str, tuple[str, int]]) -> None:
        if getattr(history, "delete_generation", 0) != delete_generation or not (
            saved or finished.excluded_sources
        ):
            return
        primary_session = next((sid for sid, _ in saved.values()), None)

        def notify_closed() -> None:
            if primary_session is not None and on_closed is not None:
                on_closed(primary_session, saved_count, new_words)

        if not had_windows or not getattr(windows, "windows", True):
            if hasattr(windows, "finish_session_end"):
                windows.finish_session_end()
            notify_closed()
            return
        if isinstance(windows, CaptionWindows):
            windows._layout.closed_end_notify = notify_closed
        windows.show_session_end(
            kept={
                source: (count, history.end_card_discard(session_id))
                for source, (session_id, count) in saved.items()
            },
            excluded_sources=finished.excluded_sources,
            saved=saved_count,
            new_words=new_words,
            review=open_review,
        )

    if finished.complete.done():
        present(finished.complete.result())
    else:
        finished.complete.add_done_callback(
            lambda saved: dispatch(partial(present, saved.result()))
        )


def open_session_after_close(
    session_id: str,
    *,
    open_on_close: bool,
    quitting: bool,
    hub: Hub,
    history_page: HistoryPage | None,
) -> bool:
    """Open an ended session inside the main window after captions close,
    unless quitting, disabled, empty, or already open."""
    if history_page is not None and history_page.mark_session_ended(session_id):
        return False
    if hub.window.current == "study":
        return False
    if quitting or not open_on_close or history_page is None:
        return False
    if not history_page.archive.lines_after(session_id, None, limit=1):
        return False
    if not history_page.open_session(session_id):
        return False
    hub.window.go_to("history")
    if not hub.window.isVisible() or hub.window.isMinimized():
        hub.show(picker=False)
    else:
        hub.window.raise_()
        hub.window.activateWindow()
    return True


def wire_transcripts(transcripts: Transcripts, desktop: DesktopApp) -> None:
    """Open transcripts from a caption window or the tray. Keep them in
    sync with captions, pause, connection state and saved words. Their
    timing sets the session's. Settings controls how far back they go."""
    transcripts.windows.transcript_wanted.connect(transcripts.show)
    _wire_window_updates(transcripts, desktop)
    # an app's source found after its window opened (every start): the tray's
    # Transcript menu and an open transcript take the name its caption window
    # just took, not its file's (after `wire_caption_windows`' relabel)
    desktop.labels_changed.connect(transcripts.follow)
    desktop.connection_changed.connect(
        lambda state, _retry_in: transcripts.set_connection(
            window_notice(state, desktop.unreachable)
        )
    )
    menu = desktop.tray_menu  # Transcript >, after the caption windows' commands
    actions = menu.actions()
    if desktop.report_problem in actions:
        menu.insertMenu(
            actions[actions.index(desktop.report_problem) - 1], transcripts.menu
        )
    follow_transcripts(transcripts)


def follow_transcripts(transcripts: Transcripts) -> None:
    """The transcripts follow the settings: the window theme, and their
    caption windows' languages, labels and timing."""
    transcripts.set_theme(window_theme())
    transcripts.follow()


def follow_settings(
    windows: CaptionWindows, desktop: DesktopApp, sources: Sources
) -> None:
    """The caption windows follow the settings: the look, the timing,
    second languages, labels, and which apps are captioned."""
    with windows.batch_settings():
        windows.set_preset_languages(desktop.settings.value.preset_languages)
        value = desktop.settings.value
        before = windows.targets()
        windows.set_look(caption_look(value, chain.from_iterable(before.values())))
        windows.set_timestamp_mode(value.caption_timestamp_mode)
        windows.set_settle_after(value.text_settles_after)
        desktop.feed.history.set_settle_after(value.text_settles_after)
        windows.set_second_languages(second_languages(value))
        windows.set_lyrics(value.lyrics)
        captioned = captioned_apps(value, sources.per_app, sources.app_id)
        if sources.sample_shown and not value.source_chosen:  # an app chosen ends it
            captioned.append((SOURCE_KEY_SAMPLE, SAMPLE))
        desktop.set_app_sources(sources.shown())
        labels = desktop.source_labels()
        windows.set_labels(labels, labels[MIC].name)
        windows.set_preset_my_speech(value.my_speech)
        windows.set_original_only(not value.show_translation)
        windows.set_line_choices(line_choices(value))
        windows.set_captioned(captioned)
        if (after := windows.targets()) != before:
            windows.set_look(caption_look(value, chain.from_iterable(after.values())))


def show_usage_meter(
    account: Account | None,
    warnings: UsageWarnings,
    windows: CaptionWindows,
    desktop: DesktopApp,
) -> int | None:
    """Update caption and tray meters and warn once per level per refill.
    Return the new warning percentage, zero at exhaustion or None."""
    meter = usage_meter(account)
    windows.show_usage(meter)
    desktop.show_usage(tray_line(meter) if meter is not None else None)
    level = warnings.crossed(account.id if account is not None else "", meter)
    if meter is not None and level is not None:
        words = exhausted_text(meter) if level == 0 else warning_text(meter)
        desktop.home_notice.emit(words)
        desktop.caption_notice.emit(words)
        windows.offer_upgrade(words)
    return level
