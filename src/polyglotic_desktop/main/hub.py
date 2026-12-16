"""Wire the main window, its pages and the tray to the desktop and caption windows."""

from __future__ import annotations

import contextlib
import sys
import time
from collections.abc import Callable, Iterator, Sequence
from dataclasses import asdict, replace
from datetime import UTC, datetime
from functools import partial
from typing import Protocol

from PySide6.QtCore import QPoint, Qt, QTimer, SignalInstance
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QApplication, QMessageBox, QWidget

from polyglotic_desktop.core.history import KeepFor
from polyglotic_desktop.core.learning.first_known import Before, QuickMarks, marks_more
from polyglotic_desktop.core.learning.languages import LearningLanguages, Tier, tier_of
from polyglotic_desktop.core.learning.levels import KnownLine
from polyglotic_desktop.core.learning.vocabulary import Changed, LineSource, Vocabulary
from polyglotic_desktop.core.listening.maintenance import Maintenance
from polyglotic_desktop.core.listening.sources import (
    EVERYTHING_ELSE,
    MIC,
    WHOLE_SYSTEM,
    SourceId,
)
from polyglotic_desktop.core.releases.updates import UpdateNow
from polyglotic_desktop.main.hub_pickers import (
    DeviceLister,
    PerAppCapture,
    adding_app,
    capturing_apps,
    everything_else_change,
    hidden_line,
    picker_of,
    renaming,
    sample_language,
)
from polyglotic_desktop.main.pack_delivery import PackDelivery
from polyglotic_desktop.main.settings_projection import captioned_apps, stop_captioning
from polyglotic_desktop.perf import start_parts
from polyglotic_desktop.platform.sample import sample_file
from polyglotic_desktop.ports.capture import SoundDevices
from polyglotic_desktop.ports.startup import StartWithWindows
from polyglotic_desktop.ui import icons, interface_language, theme
from polyglotic_desktop.ui.app import ConnectionState, DesktopApp
from polyglotic_desktop.ui.apps_with_sound import AppsWithSound
from polyglotic_desktop.ui.learning import LearningTools
from polyglotic_desktop.ui.settings import (
    SOURCE_KEY_EVERYTHING_ELSE,
    SOURCE_KEY_MIC,
    SOURCE_KEY_SAMPLE,
    SOURCE_KEY_SYSTEM,
    AppSettings,
    language_choices_changes,
    learning_changes,
    reset_point_changes,
)
from polyglotic_desktop.ui_next import maintenance as maintenance_words
from polyglotic_desktop.ui_next import style
from polyglotic_desktop.ui_next.account_page import AccountPage as NextAccountPage
from polyglotic_desktop.ui_next.caption_windows import CaptionWindows
from polyglotic_desktop.ui_next.help_page import HelpPage as NextHelpPage
from polyglotic_desktop.ui_next.home import HomePage
from polyglotic_desktop.ui_next.languages import in_sentence, learned_name
from polyglotic_desktop.ui_next.learning_page import LearningPage, reset_question
from polyglotic_desktop.ui_next.level_picker import LevelPicker
from polyglotic_desktop.ui_next.main_window import MainWindow as NextMainWindow
from polyglotic_desktop.ui_next.no_tray import keep_running
from polyglotic_desktop.ui_next.os_words import pc_or_mac
from polyglotic_desktop.ui_next.plan import plan_text
from polyglotic_desktop.ui_next.save_folder import SaveFolder
from polyglotic_desktop.ui_next.settings_page import SettingsPage
from polyglotic_desktop.ui_next.views import known_words
from polyglotic_desktop.ui_next.views.caption_window import Notice, slowed_now
from polyglotic_desktop.ui_next.views.home import (
    HomeState,
    ListeningState,
    LiveSessionStats,
    LiveSessionTracker,
    Picker,
    PickerView,
    every_window_paused,
    live_strip_state,
    offer_start_with_windows,
)
from polyglotic_desktop.ui_next.views.learning import cards as learning_cards
from polyglotic_desktop.ui_next.views.panels import (
    JapaneseReadingsView,
    LanguagesView,
    LookView,
)
from polyglotic_desktop.ui_next.views.plan import PlanLine
from polyglotic_desktop.ui_next.views.sound import Sound, SoundView
from polyglotic_desktop.ui_next.views.words import level_line
from polyglotic_desktop.ui_next.words_page import WordsPage


class _Panels(Protocol):
    look: LookView
    languages: LanguagesView
    japanese_readings: JapaneseReadingsView

    def change_bar_look(self, on: bool, readings: tuple[str, ...]) -> None: ...
    def follow_theme(self) -> None: ...
    def save_look(self) -> None: ...
    def in_use(self, leaving_out: str | None = None) -> list[str]: ...


class _Sources(Protocol):
    ids: dict[str, SourceId]
    sample_on: bool
    sample_kept: bool


def _tr_app(text: str) -> str:
    """A source's own name, as today's interface translates it."""
    return QApplication.translate("DesktopApp", text)


def transcripts_are_kept(history_enabled_at_start: bool, value: AppSettings) -> bool:
    """Whether caption transcripts survive quitting Polyglotic."""
    return history_enabled_at_start and value.history_keep_for in (
        KeepFor.FOREVER.value,
        KeepFor.ASK.value,
    )


def window_theme() -> style.Theme:
    """The window theme now - today's theme module's - for the new
    interface's own windows (each dressed by a stylesheet of its own)."""
    return style.Theme(
        asdict(theme.palette(theme.current, theme.current_theme)),
        theme.HEADING_FAMILY,
        dark=theme.current == "dark",
    )


def not_deleted_notice(code: str) -> str:
    """Home's line when deleting the learning data on this PC left some of
    language `code`'s there (polyglotic-hq 306)."""
    return in_sentence(
        pc_or_mac(
            _tr_app(
                "Some of your {language} learning data couldn't be deleted from this "
                "PC. Restart Polyglotic, then delete it again on Account."
            ),
            _tr_app(
                "Some of your {language} learning data couldn't be deleted from this Mac. "
                "Restart Polyglotic, then delete it again on Account."
            ),
        ),
        language=learned_name(code),
    )


def _learning_settings(value: AppSettings) -> tuple[object, ...]:
    """What Learning's page shows from the settings."""
    reset = tuple(sorted((k, repr(v)) for k, v in value.known_reset.items()))
    return (value.learning_languages, reset)


class Hub:
    """The main window (109's section 7): Home - the state, the app picker,
    the Languages and Timing panels, the caption windows' commands - and
    Words, Account, Settings and Help (109's step 6), wired to the app's
    commands and today's dialogs. It follows the settings, the apps with
    sound, the caption windows and the session's state (`DesktopApp`'s),
    and says the state in the tray's tooltip; the tray and the first run
    bring it forward (`show`); the picker's commands go to
    the settings and the caption windows."""

    def __init__(
        self,
        desktop: DesktopApp,
        windows: CaptionWindows,
        panels: _Panels,
        apps: AppsWithSound,
        per_app: bool | PerAppCapture,
        save_folder: SaveFolder | None = None,
        transcripts_kept: Callable[[], bool] | None = None,
    ) -> None:
        """`save_folder`: where Words' exports open their save dialogs -
        the transcripts' too (`new_interface`)."""
        self.desktop, self.windows, self.apps = desktop, windows, apps
        self.panels, self._app_capture = panels, per_app
        self.sources: _Sources | None = None
        self.busy = False  # the server's pace hint slows live updates
        self.sample: Callable[[bool], None] | None = None
        """Turns the sample on or off (`main`, once listening is wired)."""
        self._samples: dict[str | None, bool] = {}
        """Whether there's a sample, by language learned (`_has_sample`)."""
        self.update_found: UpdateNow | None = None
        """What the updater found after the server refused this version."""
        self._shown = False
        self._retry_at: float | None = None
        """When the session tries to reconnect next (`time.monotonic`)."""
        self._live_tracker = LiveSessionTracker()
        self._live_baselines: dict[str, frozenset[str]] = {}
        self._live_sources: dict[str, SourceId] = {}
        self._live_mono_clock: Callable[[], float] = time.monotonic
        self._live_wall_clock: Callable[[], datetime] = lambda: datetime.now(UTC)
        self._live_session_id_for: Callable[[str], str | None] = lambda _key: None
        self.picker = PickerView(self._picker(), self)
        self.list_devices: Callable[[], SoundDevices] = SoundDevices
        """The speakers and mics plugged in (`main`: the OS's; 372)."""
        self._devices = DeviceLister(lambda: self.list_devices())
        self.read_mic_peak: Callable[[], float | None] = lambda: None
        """The mic's level while it's captioned (`main`: the sources')."""
        self.sound = SoundView(self._sound(), self)
        self.home = HomePage(
            self.picker,
            desktop.pause,
            desktop.lock_windows,
            desktop.hide_windows,
            theme.SOURCE_COLORS,
            sound=self.sound,
        )
        self.home.add_feedback(desktop.report_problem, desktop.suggest)
        self.startup: StartWithWindows | None = None
        """Starting with Windows - the installed app only (`main`)."""
        self._captions = 0  # finished captions shown in this run
        desktop.feed.captioned.connect(self._captioned)
        self.home.start_with_windows_answered.connect(self._start_with_windows)
        self.home.reset_positions_wanted.connect(windows.reset_places)
        self.home.level_wanted.connect(self._level_wanted)
        self.home.add_language_wanted.connect(self._add_language_wanted)
        self.home.level_dismissed.connect(
            lambda: desktop.settings.update(level_line_dismissed=True)
        )
        self.home.join_wanted.connect(
            lambda: windows.separate() if windows.joined_window else windows.join()
        )
        windows.joined_changed.connect(lambda _: self.follow())
        self.window = NextMainWindow(desktop.quit)
        self._live_session_key: str | None = None
        self.open_study: Callable[[str], bool] = lambda _key: False
        self._open_study_docked: Callable[[str], bool] | None = None
        self._release_study: Callable[[], None] | None = None
        self._study_routed = False
        self.window.live_source_wanted.connect(self._open_live_session)
        self.window.stop_live_wanted.connect(self._stop_live_session)
        self.window.start_captions_wanted.connect(lambda: self.start_captioning(None))
        self.home.open_history_wanted.connect(lambda: self.window.go_to("history"))
        self.home.live_context_tick.connect(self._refresh_live_context)
        tr = QApplication.translate
        self.window.add_page("home", tr("MainWindow", "Home"), self.home)
        start_parts.done("page_home")  # with the main window itself
        self.words: WordsPage | None = None
        tools = desktop.tools
        if tools is not None:
            self.words = WordsPage(
                list(tools.every),
                save_folder,
                local_keys=windows.local_keys,
            )
            tools.changed.connect(self.words.learning_changed)  # every language's
            tools.changed.connect(self._live_learning_changed)
            for each in tools.every:  # opened early
                each.read_ahead_done.connect(self.words.learning_changed)
            self.words.change_level_wanted.connect(self.open_language_level)
            self.words.follow_look(panels.look.value)
            self.words.links_wanted.connect(lambda on: panels.change_bar_look(on, ()))
            windows.look_changed.connect(
                lambda: (
                    self.words.follow_look(panels.look.value)
                    if self.words is not None
                    else None
                )
            )
            self.window.add_page("words", tr("MainWindow", "Library"), self.words)
        start_parts.done("page_words")
        self.account = NextAccountPage()
        self.home.sign_in_wanted.connect(self.account.sign_in.trigger)
        self.home.get_plus_wanted.connect(self.account.get_plus.click)
        self.account.add_feedback(desktop.report_problem, desktop.suggest)
        # Learning, between Words and Account (polyglotic-hq 262, 248's Q2 A)
        self.level_of: Callable[[str], KnownLine | None] | None = None
        self._on_language_opened_heard: Callable[[LearningTools], None] | None = None
        self.learning = LearningPage(look=panels.look)
        self.learning.level_wanted.connect(self.set_level)
        self.learning.languages_wanted.connect(self._languages_wanted)
        self.packs: PackDelivery | None = None
        """The dictionary packs (`use_packs`, decision 0122)."""
        self.learning.readings_wanted.connect(
            lambda language: self.open_caption_settings("readings", language=language)
        )
        self.learning.settings_wanted.connect(self._open_settings)
        self.learning.words_wanted.connect(lambda: self.window.go_to("words"))
        self.learning.set_words_available(self.words is not None)
        self.learning.account_wanted.connect(lambda: self.window.go_to("account"))
        self._undo_known: dict[str, tuple[Before, int]] = {}
        """Each language's Undo after a quick mark, this session only: the
        line before it, and how many words it marked (polyglotic-hq 342)."""
        self.ask_reset: Callable[[str, str], bool] = self._ask_reset
        """Reset's question (its title and what it changes): True to reset."""
        self.learning.first_known_wanted.connect(self.mark_first_known)
        self.learning.undo_known_wanted.connect(self.undo_known)
        self.learning.reset_known_wanted.connect(self.reset_known)
        self.window.add_page("learning", tr("MainWindow", "Languages"), self.learning)
        self.window.add_page("account", tr("MainWindow", "Account"), self.account)
        start_parts.done("page_learning_and_account")
        self.settings = SettingsPage(
            interface_language.picker(),
            look=panels.look,
            japanese_readings=panels.japanese_readings,
            session_languages=panels.languages,
            work_with_us=desktop.work_with_us,
            local_keys=windows.local_keys,
        )
        self._wire_local_keys()
        app = QApplication.instance()
        running = interface_language.in_use(app) if app else interface_language.ENGLISH
        system_language = interface_language.pick(
            None, interface_language.windows_languages()
        )
        self.settings.show_running_language(running, system_language)
        self.settings.show_draft(interface_language.is_draft(running))
        self.settings.translation_feedback_wanted.connect(
            lambda: desktop.feedback_wanted.emit("suggestion")
        )
        windows.all_settings_wanted.connect(self.open_caption_settings)
        windows.saved_sentences_wanted.connect(self._open_saved_sentences_fallback)
        windows.saved_sentence_wanted.connect(self.open_saved_sentence)
        self.settings.interface_language_chosen.connect(
            lambda code: desktop.settings.update(interface_language=code or None)
        )
        self.settings.window_theme_chosen.connect(
            lambda mode: desktop.settings.update(window_theme=mode)
        )
        self.settings.text_size_chosen.connect(
            lambda size: desktop.settings.update(interface_text_size=size)
        )
        self.settings.side_panel_tab_chosen.connect(
            lambda tab: desktop.settings.update(side_panel_tab=tab)
        )
        self.settings.open_transcript_on_close_chosen.connect(
            lambda on: desktop.settings.update(open_transcript_on_close=on)
        )
        self.settings.language_link_limit_chosen.connect(self._set_language_link_limit)
        self.settings.start_at_sign_in_chosen.connect(self._start_at_sign_in)
        self.desktop.start_at_sign_in_chosen.connect(self._start_at_sign_in)
        self._link_limits_shown: tuple[tuple[str, int | None], ...] | None = None
        self._show_theme()
        desktop.settings.changed.connect(self._show_theme)
        # the app's text size: `main` applied it at start; a change, at once
        self._text_size = desktop.settings.value.interface_text_size
        desktop.settings.changed.connect(self._follow_text_size)
        self.window.add_page(
            "settings", tr("MainWindow", "Settings"), self.settings, "foot"
        )
        self.window.nav_buttons["settings"].clicked.connect(self.settings.show_rows)
        start_parts.done("page_settings")
        kept = transcripts_kept or (
            lambda: transcripts_are_kept(
                desktop.settings.value.history_enabled, desktop.settings.value
            )
        )
        self.help = NextHelpPage(
            desktop.caption_facts,
            lambda: tools.dictionary_problem if tools is not None else None,
            tools.is_chinese if tools is not None else True,
            lambda: tools.learning_set_aside if tools is not None else None,
            lambda: tools.learning_unsaved if tools is not None else False,
            kept,
        )
        self.help.report_wanted.connect(desktop.check_report_wanted)
        self.help.suggestion_wanted.connect(
            lambda: desktop.feedback_wanted.emit("suggestion")
        )
        self.window.add_page("help", tr("MainWindow", "Help"), self.help, "foot")
        start_parts.done("page_help")
        self.window.go_to("home")
        self.retheme()
        desktop.window_wanted.connect(self.show)
        self.window.hidden_to_tray.connect(desktop.note_in_tray)  # once: still running
        self.window.hidden_to_tray.connect(self.keep_size)
        self.window.closed_without_tray.connect(self._closed_without_tray)  # (571)
        self.keep_running: Callable[[QWidget], bool] = keep_running
        """Asks, where there's no tray, whether to keep running (571)."""
        desktop.themed.connect(panels.follow_theme)
        desktop.themed.connect(self.retheme)
        self.window.text_size_changed.connect(self.retheme)  # the logo at it
        desktop.minutes_changed.connect(self.home.state.set_minutes)
        desktop.home_notice.connect(self.home.state.set_notice)
        desktop.banner_in_view = self.banner_in_view  # else the tray says it too
        desktop.captions_failing.connect(self.home.state.set_failing)
        desktop.captions_failing.connect(self.follow)
        desktop.connection_unstable.connect(self.home.state.set_unstable)
        for each in tools.every if tools is not None else ():
            self._follow_problems(each)
        if tools is not None:  # and its learning data set aside at the start
            self._dictionary_out()
            self._learning_data_changed()
        self._learning_shown: tuple[object, ...] | None = None
        self._ask_level: set[str] = set()
        """Full languages just added on Learning that open in a moment
        (`main`'s `open_added`): asked about their level once they do."""
        """The settings Learning's page shows, as it last showed them."""
        self.show_learning()
        desktop.settings.changed.connect(self._learning_settings_changed)
        if tools is not None:  # a level picked or changed
            tools.changed.connect(self._learning_changed)
        desktop.connection_changed.connect(self._connection_changed)
        desktop.pause.toggled.connect(self.follow)
        desktop.hide_windows.toggled.connect(self.follow)
        self._follow_depth = 0
        self._follow_pending = False
        desktop.settings.changed.connect(self.follow)
        windows.languages_changed.connect(self.follow)
        windows.mic_wanted.connect(self.follow)
        windows.sight_changed.connect(self.follow)
        apps.found.connect(self.follow)
        self.follow()

    def _wire_local_keys(self) -> None:
        settings = self.desktop.settings
        card = self.settings.hotkeys_card
        keys = self.windows.local_keys
        shown: tuple[dict[str, str], dict[str, str], bool] | None = None

        def follow() -> None:
            nonlocal shown
            value = settings.value
            current = value.window_keys, value.line_keys, value.line_keys_on
            if current != shown:
                shown = current
                keys.follow(*current)
                for window in self.windows.windows.values():
                    window.sync_line_shortcuts()
                card.show_local_keys(*current)

        card.window_key_wanted.connect(
            lambda name, key: settings.update(
                window_keys={**settings.value.window_keys, name: key}
            )
        )
        card.line_key_wanted.connect(
            lambda name, key: settings.update(
                line_keys={**settings.value.line_keys, name: key}
            )
        )
        card.line_keys_on_wanted.connect(lambda on: settings.update(line_keys_on=on))
        card.reset_wanted.connect(
            lambda: settings.update(
                hotkeys={},
                hotkey_scopes={},
                window_keys={},
                line_keys={},
                line_keys_on=True,
            )
        )
        settings.changed.connect(follow)
        card.destroyed.connect(lambda: settings.changed.disconnect(follow))
        follow()

    def _follow_problems(self, each: LearningTools) -> None:
        """An open language's dictionary going out (at the start, or when a
        query fails: 199), its learning data found damaged later (206) or
        deleted on this PC with the files set aside (213): Home's banner."""
        each.dictionary_out.connect(
            self._dictionary_out, Qt.ConnectionType.QueuedConnection
        )
        each.learning_damaged.connect(
            self._learning_data_changed, Qt.ConnectionType.QueuedConnection
        )
        each.learning_deleted.connect(
            self._learning_data_changed, Qt.ConnectionType.QueuedConnection
        )
        each.learning_not_deleted.connect(
            partial(self._not_deleted, each.language),
            Qt.ConnectionType.QueuedConnection,
        )

    def _not_deleted(self, code: str) -> None:
        """A deletion on this PC left some of `code`'s learning data (306):
        Home says which language, and how to finish it; the other languages'
        are deleted all the same."""
        self.desktop.home_notice.emit(not_deleted_notice(code))

    def language_opened(self, other: LearningTools) -> None:
        """A full language opened during the run, beside the main one (306):
        its Words section, Home's banner if its dictionary or learning data
        is out, and Learning's cards with its level. One just added on
        Learning, with no level yet, is asked how many words the learner
        knows (323), as the main language is."""
        if self.words is not None:
            self.words.add_learner(other)
            other.read_ahead_done.connect(self.words.learning_changed)
        if self._on_language_opened_heard is not None:
            self._on_language_opened_heard(other)
        self._follow_problems(other)
        self._dictionary_out()
        self._learning_data_changed()
        self.show_learning()
        if other.language in self._ask_level:  # just added on Learning (323)
            self._ask_level.discard(other.language)
            if other.vocabulary.line is None:
                self.change_level(other.language)

    def _dictionary_out(self) -> None:
        """A learner's dictionary is out (polyglotic-hq 199): Home's
        banner says which - the main language's first, else another open
        one's, the rest working on (306) - and Help's check (it asks when
        it runs)."""
        tools = self.desktop.tools
        if tools is not None:
            out = next((t for t in tools.every if t.dictionary_problem), tools)
            self.home.state.set_dictionary_out(out.dictionary_problem, out.is_chinese)

    def _learning_data_changed(self) -> None:
        """A language's learning data was set aside at the start, or found
        damaged since: Home's banner says nothing more is saved until a
        restart (polyglotic-hq 206) - the main language's first, else
        another open one's (306). Or the learner deleted it on this PC: the
        banner no longer names a file set aside that went with it (213).
        Help's check asks when it runs."""
        tools = self.desktop.tools
        if tools is not None:
            found = next(
                (t for t in tools.every if t.learning_unsaved or t.learning_set_aside),
                tools,
            )
            self.home.state.set_learning_set_aside(
                found.learning_set_aside, unsaved=found.learning_unsaved
            )

    def _follow_text_size(self) -> None:
        """The app's text size changed (Settings > App): every window at it
        now - the main window restyles and says so (`text_size_changed`:
        `interface` restyles the others). Only a change: what the settings
        had at start, `main` applied before the first window."""
        size = self.desktop.settings.value.interface_text_size
        if size != self._text_size:
            self._text_size = size
            self.window.set_app_text_size(size)

    def _show_theme(self) -> None:
        value = self.desktop.settings.value
        self.settings.show_window_theme(value.window_theme)
        self.settings.show_text_size(value.interface_text_size)
        self.settings.show_interface_language(value.interface_language or "")
        self.settings.show_keep_for(value.history_keep_for)
        self.settings.show_side_panel_tab(value.side_panel_tab)
        self.settings.show_open_transcript_on_close(value.open_transcript_on_close)
        self._show_link_limits()

    def _show_link_limits(self) -> None:
        value = self.desktop.settings.value
        limits = tuple(
            (code, value.choices_for(code).links_from)
            for code in value.learning_languages.all
        )
        if limits != self._link_limits_shown:
            self._link_limits_shown = limits
            self.settings.show_language_link_limits(limits)

    def _set_language_link_limit(self, code: str, limit: object) -> None:
        links_from = (
            limit
            if isinstance(limit, int) and not isinstance(limit, bool) and limit >= 0
            else None
        )
        value = self.desktop.settings.value
        choices = replace(value.choices_for(code), links_from=links_from)
        self.desktop.settings.update(**language_choices_changes(value, code, choices))

    def show_plan(self, line: PlanLine) -> None:
        """The account's plan, on Home and Account (polyglotic-hq 185)."""
        self.home.state.set_plan(plan_text(line))
        self.account.show_plan(line)

    def show_learning(self) -> None:
        """Learning's page: the languages being learned, each with what its
        dictionary gives and its level."""
        value = self.desktop.settings.value
        tools = self.desktop.tools
        running = tools.language if tools is not None else None
        open_now = {t.language: t for t in tools.every} if tools is not None else {}

        def level_of(code: str) -> KnownLine | None:
            if code in open_now:  # open: live
                return open_now[code].vocabulary.line
            return self.level_of(code) if self.level_of is not None else None

        languages = value.learning_languages
        self._learning_shown = _learning_settings(value)
        packs = tuple(tools.basic) if tools is not None else ()
        delivery = self.packs
        # what "Learn another language" may say of a basic language (330)
        self.learning.pack_line = (
            delivery.line if delivery is not None else lambda _: None
        )
        self.learning.show_learning(
            languages,
            learning_cards(
                languages,
                tuple(open_now),
                level_of,
                packs,
                delivery.line if delivery is not None else lambda _: None,
                self._quick_marks_of,
                delivery.recorded_line if delivery is not None else lambda _: (0, ""),
            ),
            running,
        )
        if delivery is not None:
            self.learning.show_installed(delivery.installed_lines())
            delivery.wanted_list(languages.all)
        if self.words is not None and running is not None:  # whose words (299)
            self.words.show_in_use(tuple(open_now), value.learning)
        self._show_level_line()  # the languages learned decide it too

    def use_packs(self, packs: PackDelivery) -> None:
        """The dictionary packs (decision 0122): Learning's rows follow them,
        its buttons ask them, and Home says once when one is in or failed if
        the learner is elsewhere."""
        self.packs = packs
        packs.on_learning = lambda: (
            self.window.isVisible() and self.window.current == "learning"
        )
        packs.changed.connect(self.show_learning)
        # an old list checked again as Learning opens, not "No dictionary
        # yet" from it until the two-minute check (425)
        self.learning.shown.connect(packs.learning_opened)
        packs.line_changed.connect(
            lambda code: self.learning.show_pack(code, packs.line(code))
        )
        self.learning.pack_wanted.connect(packs.asked)

    def _learning_settings_changed(self) -> None:
        """A setting changed: Learning's page again only if what it shows
        from the settings did - each showing reads another language's
        level from its file (polyglotic-hq 273: on every move of a drag)."""
        if _learning_settings(self.desktop.settings.value) != self._learning_shown:
            self.show_learning()

    def _learning_changed(self, what: str) -> None:
        if what == Changed.LEVEL.value:
            self.show_learning()

    def _show_level_line(self) -> None:
        """Offer Learning or the active language's unset level on Home."""
        tools = self.desktop.tools
        value = self.desktop.settings.value
        no_language = value.learning is None and not value.also_learning
        self.home.show_level_line(
            tools is not None
            and tools.vocabulary.line is None
            and not value.level_line_dismissed
            and value.learning == tools.language,
            add_language=no_language and not value.level_line_dismissed,
        )

    def _add_language_wanted(self) -> None:
        self.window.go_to("learning")
        self.learning.ensureWidgetVisible(self.learning.choices)
        self.learning.choices.setFocus()

    def _level_wanted(self) -> None:
        """The level line's Set your level: the level picker for the
        language learned, in use now; else Learning, where a language is
        chosen first - its card then has Change your level."""
        tools = self.desktop.tools
        if tools is not None and self.desktop.settings.value.learning == tools.language:
            self.change_level()
        else:
            self._add_language_wanted()

    def _languages_wanted(self, languages: LearningLanguages) -> None:
        """Learning's page changed the languages being learned. One added
        whose learning data is open - the main language's, or any other full
        language's open beside it (306) - with no level set yet, is asked
        about how many words the learner knows - once, here, and skippable
        (polyglotic-hq 323); one that opens a moment later is asked as it
        opens (`language_opened`); Home's line still offers it after a
        skip. Removing a language leaves its dictionary and words in place."""
        settings = self.desktop.settings
        before = settings.value.learning_languages
        settings.update(**learning_changes(languages))
        removed = next(
            (code for code in before.also if languages == before.stopped(code)), None
        )
        if removed is not None:
            if self.learning.languages == languages:
                self.learning.show_removed(
                    removed, lambda: self._restore_learning_language(removed, before)
                )
            return
        packs = self.packs
        if packs is not None:
            for code in languages.all:
                line = packs.line(code)
                if (
                    not before.learns(code)
                    and line.size
                    and not line.installed_version
                    and line.progress is None
                ):
                    packs.asked(code, "download")
        tools = self.desktop.tools
        if tools is not None:
            for code in languages.all:
                # a full language; a pack language whose pack is here, so its
                # learning data opens in a moment too (decision 0175) - one
                # whose pack is still to download isn't asked out of the blue
                asked = tier_of(code) is Tier.FULL or code in tools.basic
                if before.learns(code) or not asked:
                    continue
                ours = tools.of(code)
                if ours.language != code:  # opens in a moment (`open_added`):
                    self._ask_level.add(code)  # asked then (`language_opened`)
                elif ours.vocabulary.line is None:
                    self.change_level(code)
                    break  # one question at a time
        if packs is not None and any(
            not before.learns(code) for code in languages.all if code in packs.built_in
        ):
            packs.check_built_in()  # its recorded words, now (decision 0197)

    def _restore_learning_language(self, code: str, before: LearningLanguages) -> None:
        settings = self.desktop.settings
        current = settings.value.learning_languages
        restored = current.restored(code, before)
        if restored != current:
            settings.update(**learning_changes(restored))

    def _quick_marks(self, code: str) -> QuickMarks:
        """A language's Undo and Reset after quick marks (342)."""
        undo = self._undo_known.get(code)
        reset_to = self.desktop.settings.value.reset_point(code)
        return QuickMarks(reset_to, undo[0] if undo is not None else None)

    def _quick_marks_of(self, code: str) -> tuple[QuickMarks, int]:
        undo = self._undo_known.get(code)
        return self._quick_marks(code), undo[1] if undo is not None else 0

    def _set_quick_marks(self, code: str, marks: QuickMarks, marked: int = 0) -> None:
        """Keeps `marks`: Undo for this session, Reset in the settings."""
        if marks.undo_to is not None:
            self._undo_known[code] = (marks.undo_to, marked)
        else:
            self._undo_known.pop(code, None)
        settings = self.desktop.settings
        if settings.value.reset_point(code) != marks.reset_to:
            settings.update(**reset_point_changes(settings.value, code, marks.reset_to))

    def mark_first_known(self, code: str, first: int) -> None:
        """Learning's "Mark known" for the open language `code`: its known
        line moves to the first `first` words; Undo and Reset are offered
        (polyglotic-hq 342). Only forward: a number the line holds already
        marks nothing."""
        tools = self.desktop.tools
        if tools is None:
            return
        vocabulary = tools.of(code or None).vocabulary
        known = known_words.words_known(vocabulary.estimating)
        if not marks_more(known, first):
            return
        marks = self._quick_marks(code).marked(vocabulary.line)
        self._set_quick_marks(code, marks, first - (known or 0))
        # Learning shown again, with Undo
        vocabulary.set_known_words(first, LineSource.FIRST_KNOWN)

    def undo_known(self, code: str) -> None:
        """Undo, right after a quick mark: the line as it was before it."""
        tools = self.desktop.tools
        undone = self._quick_marks(code).undone()
        if tools is None or undone is None:
            return
        before, marks = undone
        self._set_quick_marks(code, marks)
        tools.of(code or None).vocabulary.restore_line(before.line)

    def reset_known(self, code: str) -> None:
        """Reset, asked first with how many words it changes: the line as it
        was before the first quick mark. Words marked by hand stay."""
        tools = self.desktop.tools
        reset = self._quick_marks(code).reset()
        if tools is None or reset is None:
            return
        before, marks = reset
        vocabulary = tools.of(code or None).vocabulary
        back = before.line or KnownLine.starting(vocabulary.scheme)
        now, then = (
            known_words.words_known(vocabulary.estimating),
            known_words.words_known(back),
        )
        title, said = reset_question(
            learned_name(code),
            level_line(before.line),
            max(0, (now or 0) - (then or 0)),
        )
        if self.ask_reset(title, said):
            self._set_quick_marks(code, marks)
            vocabulary.restore_line(before.line)

    def _ask_reset(self, title: str, said: str) -> bool:
        """Reset's question over the main window: Reset, or Cancel (the
        default)."""
        box = QMessageBox(QMessageBox.Icon.Question, title, said, parent=self.window)
        yes = box.addButton(
            QApplication.translate("Learning", "Reset"),
            QMessageBox.ButtonRole.DestructiveRole,
        )
        box.addButton(QMessageBox.StandardButton.Cancel)
        box.setDefaultButton(QMessageBox.StandardButton.Cancel)
        box.exec()
        answer = box.clickedButton() is yes
        box.deleteLater()
        return answer

    def open_language_level(self, code: str = "") -> None:
        tools = self.desktop.tools
        if tools is None:
            return
        target = tools.of(code or None).language
        self.show_learning()
        self.window.go_to("learning")
        self.learning.open_level_list(target)

    def change_level(self, code: str = "") -> None:
        """About how many words do you know? - Home's Set your level, and a language
        just added. Languages' cards have their level list (`set_level`)."""
        tools = self.desktop.tools
        if tools is None:
            return
        tools = tools.of(code or None)
        offered = known_words.choices(tools.language)
        picker = LevelPicker(
            learned_name(tools.language),
            offered,
            known_words.not_sure(tools.language),
            known_words.opens_on(offered, tools.vocabulary.line),
            self.window,
        )
        if picker.exec():
            self.set_level(tools.language, picker.known())
        picker.deleteLater()

    def set_level(self, code: str, known: int) -> None:
        """The open language `code`'s level: about `known` of the most
        common words, as a line in words - from the picker, or a level
        chosen in its card's level list (polyglotic-hq 1032 §2)."""
        tools = self.desktop.tools
        if tools is None:
            return
        tools = tools.of(code or None)
        # said another way: quick marks' Undo and Reset go (342)
        self._set_quick_marks(tools.language, QuickMarks())
        tools.vocabulary.set_known_words(known)

    def _open_settings(self) -> None:
        self.window.go_to("settings")
        self.settings.show_rows()

    def open_caption_settings(
        self, section: str = "word_links", *, language: str | None = None
    ) -> None:
        """Bring the requested settings into view in the main window."""
        self.window.go_to("settings")
        self.settings.show_section(section)
        self.show(picker=False)
        if language is not None:
            self.settings.focus_reading(language)

    def _open_saved_sentences_fallback(self) -> None:
        if not self._study_routed:
            self.open_saved_sentences()

    def wire_study(
        self,
        opener: Callable[[str], bool],
        dock_opener: Callable[[str], bool],
        study_wanted: SignalInstance,
        release: Callable[[], None] | None = None,
    ) -> None:
        self.open_study = opener
        self._open_study_docked = dock_opener
        self._release_study = release
        self._study_routed = True
        study_wanted.connect(lambda key: self._open_study_in_front(key, dock=True))

    def _open_study_in_front(self, key: str, *, dock: bool = False) -> bool:
        opener = (
            self._open_study_docked
            if dock and self._open_study_docked is not None
            else self.open_study
        )
        if not opener(key):
            return False
        if not self.window.isVisible() or self.window.isMinimized():
            self.show(picker=False)
        else:
            self.window.raise_()
            self.window.activateWindow()
        return True

    def open_saved_sentences(self) -> None:
        """A caption window's Saved sentences button (polyglotic-hq 1010):
        the main window in front, on Words, its first language's section
        open and scrolled to its Saved sentences card - once the page is
        laid out: the card fills as it comes into view.
        Without a dictionary there's no Words page: the main window."""
        page = self.words
        if page is None:
            self.show(picker=False)
            return
        self.window.go_to("words")
        page.select_tab(0)
        self.show(picker=False)
        QTimer.singleShot(0, self._to_saved_sentences)

    def open_saved_sentence(self, language: str, sentence_id: str) -> None:
        """The Saved toast's "Open in Polyglotic" (1744)."""
        at = self.words.open_sentence(language, sentence_id) if self.words else None
        if at is None:
            self.open_saved_sentences()
            return
        self.window.go_to("words")
        self.show(picker=False)
        QTimer.singleShot(0, lambda: self._to_saved_sentences(at, sentence_id))

    def _to_saved_sentences(self, at: int = 0, sentence_id: str | None = None) -> None:
        page = self.words
        inner = page.widget() if page is not None else None
        if page is None or inner is None:
            return
        card = page.sentences
        newest = (
            card.select_sentence(sentence_id) if sentence_id else card.select_newest()
        )
        holders: list[QWidget] = []  # the boxes it is in, the outermost first
        holder = card.parentWidget()
        while holder is not None and holder is not page:
            holders.insert(0, holder)
            holder = holder.parentWidget()
        for each in holders:  # each laid out now, as it fills in
            if (layout := each.layout()) is not None:
                layout.activate()
        if newest is not None:
            # The row can gain its final wrapped height only after this event
            # returns (notably when an oldest-first list expands past SHOWN).
            # Reveal against that settled geometry, not its provisional place.
            card.reveal_after_layout(page, newest, centre=sentence_id is not None)
            if sentence_id is not None:
                card.light(newest)
        else:
            top = card.mapTo(inner, QPoint(0, 0)).y()
            page.verticalScrollBar().setValue(max(0, top - style.px(16)))

    def open_hotkeys_settings(self) -> None:
        """The tray's hotkey conflict item: the main window in front, on
        Settings > Hotkeys (polyglotic-hq 966)."""
        self.window.go_to("settings")
        self.settings.show_section("hotkeys")
        self.show(picker=False)

    def show(self, picker: bool = True) -> None:
        """The main window in front - on Home, where the learner picks
        what to caption, while nothing is chosen (with `picker`)."""
        if picker and not self.desktop.settings.value.source_chosen:
            self.window.go_to("home")
        if not self._shown:  # its first time: sized to the screen it opens on
            self._shown = True
            screen = QGuiApplication.primaryScreen()
            if screen is not None:
                kept = self.desktop.settings.value.main_window_size
                self.window.fit_to(screen.availableGeometry(), kept)
        self.window.showNormal()
        self.window.raise_()
        self.window.activateWindow()

    def banner_in_view(self) -> bool:
        """Whether Home's banner is in front of the learner: the main window
        shown on Home, and it - or a dialog over it, such as the report
        just sent from - is the window in front (polyglotic-hq 279)."""
        window = self.window
        if not window.isVisible() or window.isMinimized() or window.current != "home":
            return False
        active = QApplication.activeWindow()
        while active is not None and active is not window:
            active = active.parentWidget()
        return active is window

    def _captioned(self, _source_id: str) -> None:
        """A finished caption shown: after a good session, "Start with
        Windows?" on Home - once ever (polyglotic-hq 176)."""
        first = self._captions == 0
        self._captions += 1
        if first:
            self.follow()
        startup = self.startup
        value = self.desktop.settings.value
        if offer_start_with_windows(
            self._captions,
            value.start_with_windows_asked,
            startup is not None and startup.enabled(),
            startup is not None,
        ):
            self.desktop.settings.update(start_with_windows_asked=True)
            self.home.offer_start_with_windows()

    def _start_with_windows(self, yes: bool) -> None:
        if yes and self.startup is not None:
            self.startup.set_enabled(True)
            self._offer_start_at_sign_in(self.startup.enabled())

    def use_startup(self, startup: StartWithWindows) -> None:
        """Starting at sign-in, where the OS can for this copy: Home may ask
        after a good session, and Settings > App has its switch, as it is
        now (polyglotic-hq 571)."""
        self.startup = startup
        self._offer_start_at_sign_in(startup.enabled())

    def _start_at_sign_in(self, on: bool) -> None:
        """Settings' switch or the tray's item: on or off, as the OS then says it is."""
        if self.startup is None:
            return
        self.startup.set_enabled(on)
        self.desktop.settings.update(start_with_windows_asked=True)  # Home: no need
        self._offer_start_at_sign_in(self.startup.enabled())

    def _offer_start_at_sign_in(self, on: bool) -> None:
        """Settings > App's switch and the tray's item, as the OS says it is."""
        self.settings.offer_start_at_sign_in(on)
        self.desktop.offer_start_at_sign_in(on)

    def _closed_without_tray(self) -> None:
        """The window closed where the desktop has no tray (polyglotic-hq
        571): hidden, the app running on - its caption windows up, the window
        back from the desktop's app launcher. The first time, a box says so
        over it and offers Quit, as the tray's note does where there's one."""
        settings = self.desktop.settings
        if not settings.value.tray_note_shown:
            settings.update(tray_note_shown=True)
            if not self.keep_running(self.window):  # Quit, once the close is done
                QTimer.singleShot(0, self.desktop.quit.trigger)
                return
        if self._release_study is not None:
            self._release_study()
        elif self.window.current == "study":
            self.window.go_to("home")
        self.window.hide()

    def close(self) -> None:
        """The window closes for good (the app is quitting)."""
        self.window.keep_in_tray = self.window.no_tray = False
        self.window.close()

    def flush_words_undo(self) -> None:
        if self.words is not None:
            self.words.flush_undo()

    def keep_size(self) -> None:
        """The main window's size as the learner left it, saved - it opens
        at it next time (polyglotic-hq 586): its size before it was
        maximised or minimised, and nothing if it never showed."""
        if not self._shown:
            return
        window = self.window
        size = window.normalGeometry().size()
        if not size.isValid() or size.isEmpty():
            size = window.size()
        kept = (size.width(), size.height())
        if kept != self.desktop.settings.value.main_window_size:
            self.desktop.settings.update(main_window_size=kept)

    def retheme(self) -> None:
        ratio = self.window.devicePixelRatioF()
        logo = icons.logo(round(style.px(28) * ratio), theme.current == "dark")
        logo.setDevicePixelRatio(ratio)
        self.window.set_theme(window_theme(), logo)

    def set_busy(self, busy: bool) -> None:
        """The server's pace hint: "Busy time" on Home's banner when it
        begins slowing the live updates - as the caption windows say it."""
        if slowed_now(self.busy, busy):
            from polyglotic_desktop.ui_next.caption_window import notice_text

            self.home.state.set_notice(notice_text(Notice.BUSY, None))
        self.busy = busy

    def set_maintenance(self, window: Maintenance | None) -> None:
        """The planned maintenance window the app holds: Home's banner and
        state line say it (polyglotic-hq 319), and the caption windows'
        notice during it, until when (563)."""
        self.home.state.set_maintenance(window)
        maintenance_words.hold(window)
        self.follow()

    def set_update_found(self, found: UpdateNow) -> None:
        """What the updater found after "update required": Home says what
        to do while the server refuses this version."""
        self.update_found = found
        self.follow()

    @property
    def per_app(self) -> bool:
        return capturing_apps(self._app_capture)

    def _live_learning_changed(self, what: str) -> None:
        if not self._live_tracker.active_keys():
            return
        if what == Changed.SENTENCES.value or (
            what in (Changed.EXPOSURES.value, Changed.STATUSES.value)
            and self.home.isVisible()
        ):
            self._refresh_live_context()

    def _live_vocabularies(self) -> tuple[Vocabulary, ...]:
        tools = self.desktop.tools
        if tools is None:
            return ()
        return tuple(dict.fromkeys(each.vocabulary for each in tools.every))

    def _snapshot_live_baseline(self) -> frozenset[str]:
        return frozenset(
            sentence.id
            for vocabulary in self._live_vocabularies()
            for sentence in vocabulary.sentences
        )

    def _source_id_for(self, key: str) -> SourceId | None:
        window = self.windows.windows.get(key)
        if window is not None:
            return window.source
        if key == SOURCE_KEY_SYSTEM:
            return WHOLE_SYSTEM
        if key == SOURCE_KEY_EVERYTHING_ELSE:
            return EVERYTHING_ELSE
        if self.sources is not None:
            return self.sources.ids.get(key)
        return None

    def _live_counts_for(self, key: str) -> tuple[int, int]:
        source = self._source_id_for(key)
        if source is not None:
            self._live_sources[key] = source
        new_words = (
            self.desktop.feed.record.unfamiliar_word_count(source)
            if source is not None
            else 0
        )
        vocabularies = self._live_vocabularies()
        if not vocabularies:
            return (0, new_words)
        baseline_sentences = self._live_baselines.setdefault(
            key, self._snapshot_live_baseline()
        )
        session_id = self._live_session_id_for(source if source is not None else key)
        saved = 0
        for vocabulary in vocabularies:
            for sentence in vocabulary.sentences:
                if sentence.id in baseline_sentences:
                    continue
                if session_id is None or sentence.session_id in (None, session_id):
                    saved += 1
        return saved, new_words

    def _live_stats(
        self, captioned_keys: Sequence[str], listening: bool
    ) -> dict[str, LiveSessionStats]:
        if self.desktop.connection in (
            ConnectionState.NOT_CONNECTED,
            ConnectionState.STOPPED,
        ):
            self._live_tracker.reset()
            self._live_baselines.clear()
            self._live_sources.clear()
            return {}
        mono_now = self._live_mono_clock()
        wall_now = self._live_wall_clock()
        self._live_tracker.sync(
            captioned_keys,
            listening=listening,
            mono_now=mono_now,
            wall_now=wall_now,
        )
        active = set(self._live_tracker.active_keys())
        for stale in tuple(self._live_baselines):
            if stale not in active:
                self._live_baselines.pop(stale, None)
        for stale in tuple(self._live_sources):
            if stale not in active:
                dropped = self._live_sources.pop(stale)
                self.desktop.feed.record.clear_source_words(dropped)
        stats: dict[str, LiveSessionStats] = {}
        for key in captioned_keys:
            if key not in active:
                continue
            saved, new_words = self._live_counts_for(key)
            item = self._live_tracker.stats_for(
                key, mono_now=mono_now, saved_count=saved, new_word_count=new_words
            )
            if item is not None:
                stats[key] = item
        return stats

    def reset_live_context(self) -> None:
        if (
            self._live_tracker.active_keys()
            or self._live_baselines
            or self._live_sources
        ):
            self._live_tracker.reset()
            self._live_baselines.clear()
            self._live_sources.clear()
            self.follow()

    def _refresh_live_context(self) -> None:
        if self._live_tracker.active_keys():
            self.follow()

    def _picker(self, sample_on: bool = False, sample_kept: bool = False) -> Picker:
        capture = self._app_capture
        listening = (
            self.desktop.connection is ConnectionState.LISTENING
            and not self.desktop.pause.isChecked()
            and not self.desktop.captions_are_failing
        )
        captioned_keys = tuple(
            key
            for key, _ in captioned_apps(
                self.desktop.settings.value, self.per_app, lambda name: SourceId(name)
            )
        )
        value = self.desktop.settings.value
        home_page = getattr(self, "home", None)
        had_session = (
            getattr(self, "_captions", 0) > 0
            or (home_page is not None and home_page.has_recent_sessions)
            or value.kept_session_notice_shown
            or value.start_with_windows_asked
            or any(key != SOURCE_KEY_SAMPLE for key in self.windows.stored.by_key)
        )
        return picker_of(
            value,
            self.apps.playing_apps(),
            self.per_app,
            self.windows,
            self.desktop.hide_windows.isChecked(),
            (
                self.sample is not None
                and self._has_sample(sample_language(value, self.desktop.tools)),
                sample_on,
            ),
            sample_kept,
            # here before: Home offers "Try apps again" (0076)
            not isinstance(capture, bool) and capture.fell_back,
            listening,
            live_stats=self._live_stats(captioned_keys, listening),
            had_session=had_session,
        )

    def _has_sample(self, learning: str | None) -> bool:
        """Whether there's a sample in `learning`: looked for once per
        language, not on every setting changed (polyglotic-hq 273) - the
        samples come with the app."""
        found = self._samples.get(learning)
        if found is None:
            found = self._samples[learning] = sample_file(learning) is not None
        return found

    def _connection_changed(self, _state: object, retry_in: float | None) -> None:
        """The session's state changed: Home's countdown runs to the next
        try from now, not from whenever Home is next drawn."""
        now = time.monotonic()
        self._retry_at = now + retry_in if retry_in is not None else None
        if self.desktop.connection is ConnectionState.SIGN_IN_NEEDED:
            self.home.state.set_plan(None)  # the plan was the account's
        self.follow()

    # -- Sound (polyglotic-hq 372): `SoundCommands` ----------------------------------

    def _sound(self) -> Sound:
        """Home's Sound as the settings and the windows are now - the
        devices and the level as last found."""
        value = self.desktop.settings.value
        kept = getattr(self, "sound", None)
        return Sound(
            kept.value.devices if kept is not None else SoundDevices(),
            value.speaker_device,
            value.mic_device,
            value.whole_system,
            self.windows.show_mic_everywhere,
            kept.value.level if kept is not None else None,
            self.windows.show_mic_anywhere,
        )

    def set_speaker_device(self, device: str | None) -> None:
        self.desktop.settings.update(speaker_device=device)

    def set_mic_device(self, device: str | None) -> None:
        self.desktop.settings.update(mic_device=device)

    def set_my_speech(self, on: bool) -> None:
        """In every window, as the tray's "Caption my own speech"."""
        if on:
            if not self.windows.windows:
                self.desktop.caption_mic.setChecked(True)
            else:
                self.windows.set_show_mic_everywhere(True)
        else:
            self.windows.set_show_mic_everywhere(False)
            self.desktop.caption_mic.setChecked(False)

    def look_for_devices(self, found: Callable[[SoundDevices], None]) -> None:
        self._devices.look(found)

    def mic_peak(self) -> float | None:
        return self.read_mic_peak()

    @contextlib.contextmanager
    def _batch_follow(self) -> Iterator[None]:
        """Coalesce synchronous signal cascades into one `follow()` pass."""
        self._follow_depth += 1
        try:
            yield
        finally:
            self._follow_depth -= 1
            if self._follow_depth == 0 and self._follow_pending:
                self._follow_pending = False
                self.follow()

    def follow(self) -> None:
        if self._follow_depth > 0:
            self._follow_pending = True
            return
        value = self.desktop.settings.value
        state = self.desktop.connection
        sources = self.sources
        sample_on = sources is not None and sources.sample_on
        # played to its end, its window kept (208)
        sample_kept = sources is not None and sources.sample_kept
        picker = self._picker(sample_on, sample_kept)
        self.picker.follow(picker)
        if sys.platform == "darwin":
            facts = self.desktop.caption_facts()
            reason = ""
            if any(
                source != MIC and activity.not_allowed
                for source, activity in facts.activity.items()
            ):
                reason = QApplication.translate(
                    "Help", "Polyglotic isn't allowed to hear what the Mac plays"
                )
            elif self.apps.scan_failed and value.source_chosen:
                reason = _tr_app(
                    "The Mac couldn't list audio sources. Check Screen & System Audio Recording in System Settings."
                )
            self.home.state.show_capture_problem(reason)
        self.sound.follow(self._sound())
        self.home.show_joined(
            self.windows.joined_window is not None, len(self.windows.windows)
        )
        # the sample's window, kept for lookups once it has ended, captions
        # nothing: no language in use, nor a window (208's finding; 213)
        kept = SOURCE_KEY_SAMPLE if sample_kept and not sample_on else None
        home_state = HomeState(
            connection=ListeningState(state.value),
            retry_at=self._retry_at,
            paused=self.desktop.pause.isChecked(),
            # the sample playing is captioning: Home follows its session
            chosen=value.source_chosen or sample_on,
            languages=tuple(self.panels.in_use(leaving_out=kept)),
            windows=sum(key != kept for key in self.windows.windows),
            speech_shown=self.windows.show_mic_anywhere,
            update_found=self.update_found,
            unreachable=self.desktop.unreachable,
            windows_paused_after=every_window_paused(picker.captioned),
        )
        self.home.show_state(home_state)
        strip = live_strip_state(
            home_state,
            picker.captioned,
            joined=self.windows.joined_window is not None,
        )
        self._live_session_key = strip.key
        self.window.set_live_sessions(strip.sources, joined=strip.joined)
        self.desktop.show_state_title(self.home.state.title_label.text(), sample_on)
        self.desktop.show_hidden(*hidden_line(picker.captioned))

    # -- the picker's commands ----------------------------------------------------------

    def start_captioning(self, app: str | None) -> None:
        """An explicit start also resumes a session the learner had paused."""
        if app is None:
            self.set_whole_system(True)
        else:
            self.add(app)
        if self.desktop.settings.value.source_chosen:
            self.desktop.pause.setChecked(False)

    def add(self, name: str) -> None:
        value = self.desktop.settings.value
        changes = adding_app(value, name)
        if changes is not None:
            with self._batch_follow():
                if value.whole_system:
                    # one app instead of everything (484): in the window everything
                    # was in - its place, languages and my speech - as a window's
                    # Captioning list switches an app (F12)
                    self.windows.carry(SOURCE_KEY_SYSTEM, name)
                self.desktop.settings.update(**changes)

    def remove(self, key: str) -> None:
        value = self.desktop.settings.value
        with self._batch_follow():
            self.desktop.settings.update(**stop_captioning(value, key))

    def _stop_live_session(self, key: str) -> None:
        if key == SOURCE_KEY_SAMPLE:
            self.try_sample(False)
        elif key:
            self.remove(key)
        elif self.desktop.settings.value.source_chosen:
            self.remove(SOURCE_KEY_SYSTEM)
        else:
            self.try_sample(False)

    def rename(self, key: str, text: str) -> None:
        own = next(
            (a.title for a in self.apps.playing_apps() if a.name == key),
            {
                SOURCE_KEY_SYSTEM: pc_or_mac(
                    _tr_app("Everything the PC plays"),
                    _tr_app("Everything the Mac plays"),
                ),
                SOURCE_KEY_EVERYTHING_ELSE: _tr_app("Everything else"),
                SOURCE_KEY_MIC: _tr_app("You"),
            }.get(key, key),
        )
        value = self.desktop.settings.value
        with self._batch_follow():
            self.desktop.settings.update(**renaming(value, key, text, own))

    def recolour(self, key: str, colour: str) -> None:
        colours = dict(self.desktop.settings.value.source_colors)
        colours[key] = colour
        with self._batch_follow():
            self.desktop.settings.update(source_colors=colours)

    def show_window(self, key: str) -> None:
        """Home's Captions: its window - hidden, every window shown again,
        as Ctrl+Alt+H would (polyglotic-hq 335: "show it to carry on")."""
        if self.desktop.hide_windows.isChecked():
            self.desktop.hide_windows.setChecked(False)
        else:
            self.windows.show_window(key)

    def open_transcript(self, key: str) -> None:
        if not self._open_study_in_front(key):
            self.windows.transcript_wanted.emit(key, None)

    def _open_live_session(self, key: str) -> None:
        # Stored app lists can contain an empty key with a nonempty display
        # label. Keep the primary source fallback for those older settings.
        target = key or self._live_session_key
        if not target:
            return
        if self._study_routed:
            self._open_study_in_front(target)
        elif not self._open_study_in_front(target):
            self.open_transcript(target)

    def set_whole_system(self, on: bool) -> None:
        with self._batch_follow():
            self.desktop.settings.update(whole_system=on)

    def set_everything_else(self, on: bool) -> None:
        changes = everything_else_change(self.desktop.settings.value, on)
        if changes is not None:
            with self._batch_follow():
                self.desktop.settings.update(**changes)

    def set_show_mic(self, key: str, on: bool) -> None:
        with self._batch_follow():
            self.windows.set_show_mic(key, on)
            self.follow()

    def set_translate_into(self, key: str, code: str) -> None:
        with self._batch_follow():
            self.windows.set_language(key, code)
            self.follow()

    def refresh(self) -> None:
        self.apps.look()

    def try_sample(self, on: bool) -> None:
        if self.sample is not None:
            self.sample(on)

    def try_apps_again(self) -> None:
        """Try one-by-one app capture again once the runtime is wired."""
        if self.sources is not None and not isinstance(self._app_capture, bool):
            self._app_capture.try_again()
