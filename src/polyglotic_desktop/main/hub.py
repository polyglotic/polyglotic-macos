"""Wire the main window, its pages and the tray to the desktop and caption windows."""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import asdict
from datetime import UTC, datetime

from PySide6.QtCore import QTimer, SignalInstance
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QApplication, QWidget

from polyglotic_desktop.core.history import KeepFor
from polyglotic_desktop.core.learning.languages import LearningLanguages
from polyglotic_desktop.core.learning.levels import KnownLine
from polyglotic_desktop.core.listening.maintenance import Maintenance
from polyglotic_desktop.core.releases.updates import UpdateNow
from polyglotic_desktop.main.hub_learning import (
    LearningController,
    _learning_settings,
    not_deleted_notice,
)
from polyglotic_desktop.main.hub_live import LiveController, _Panels, _Sources
from polyglotic_desktop.main.hub_pickers import PerAppCapture
from polyglotic_desktop.main.hub_settings import SettingsController
from polyglotic_desktop.main.pack_delivery import PackDelivery
from polyglotic_desktop.perf import start_parts
from polyglotic_desktop.ports.capture import SoundDevices
from polyglotic_desktop.ports.startup import StartWithWindows
from polyglotic_desktop.ui import icons, interface_language, theme
from polyglotic_desktop.ui.app import DesktopApp
from polyglotic_desktop.ui.apps_with_sound import AppsWithSound
from polyglotic_desktop.ui.learning import LearningTools
from polyglotic_desktop.ui.settings import AppSettings
from polyglotic_desktop.ui_next import maintenance as maintenance_words
from polyglotic_desktop.ui_next import style
from polyglotic_desktop.ui_next.account_page import AccountPage as NextAccountPage
from polyglotic_desktop.ui_next.caption_windows import CaptionWindows
from polyglotic_desktop.ui_next.help_page import HelpPage as NextHelpPage
from polyglotic_desktop.ui_next.home import HomePage
from polyglotic_desktop.ui_next.learning_page import LearningPage
from polyglotic_desktop.ui_next.main_window import MainWindow as NextMainWindow
from polyglotic_desktop.ui_next.no_tray import keep_running
from polyglotic_desktop.ui_next.plan import plan_text
from polyglotic_desktop.ui_next.save_folder import SaveFolder
from polyglotic_desktop.ui_next.settings_page import SettingsPage
from polyglotic_desktop.ui_next.views.caption_window import Notice, slowed_now
from polyglotic_desktop.ui_next.views.home import PickerView, offer_start_with_windows
from polyglotic_desktop.ui_next.views.plan import PlanLine
from polyglotic_desktop.ui_next.views.sound import SoundView
from polyglotic_desktop.ui_next.words_page import WordsPage

__all__ = [
    "Hub",
    "_learning_settings",
    "not_deleted_notice",
    "transcripts_are_kept",
    "window_theme",
]


def _tr_app(text: str) -> str:
    return QApplication.translate("DesktopApp", text)


def transcripts_are_kept(history_enabled_at_start: bool, value: AppSettings) -> bool:
    """Whether caption transcripts survive quitting Polyglotic."""
    return history_enabled_at_start and value.history_keep_for in (
        KeepFor.FOREVER.value,
        KeepFor.ASK.value,
    )


def window_theme() -> style.Theme:
    """Adapt the shared palette to each window's stylesheet."""
    return style.Theme(
        asdict(theme.palette(theme.current, theme.current_theme)),
        theme.HEADING_FAMILY,
        dark=theme.current == "dark",
    )


class Hub:
    """Connect the main window to `DesktopApp`, the source picker and the
    caption windows. Home and the tray reflect the same session state."""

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
        self.panels = panels
        self.sources: _Sources | None = None
        self.busy = False  # the server's pace hint slows live updates
        self.sample: Callable[[bool], None] | None = None
        """Turns the sample on or off (`main`, once listening is wired)."""
        self.update_found: UpdateNow | None = None
        """What the updater found after the server refused this version."""
        self._shown = False
        self._live_mono_clock: Callable[[], float] = time.monotonic
        self._live_wall_clock: Callable[[], datetime] = lambda: datetime.now(UTC)
        self._live_session_id_for: Callable[[str], str | None] = lambda _key: None
        self._live = LiveController(self, per_app)
        self.picker = PickerView(self._live.picker_state(), self)
        self.list_devices: Callable[[], SoundDevices] = SoundDevices
        """Audio devices supplied by the OS."""
        self.read_mic_peak: Callable[[], float | None] = lambda: None
        """The mic's level while it's captioned (`main`: the sources')."""
        self.sound = SoundView(self._live.sound_state(), self)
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
        self._learn = LearningController(self)
        self.home.level_wanted.connect(self._learn.level_wanted)
        self.home.add_language_wanted.connect(self._learn.add_language_wanted)
        self.home.level_dismissed.connect(
            lambda: desktop.settings.update(level_line_dismissed=True)
        )
        self.home.join_wanted.connect(
            lambda: windows.separate() if windows.joined_window else windows.join()
        )
        windows.joined_changed.connect(lambda _: self.follow())
        self.window = NextMainWindow(desktop.quit)
        self.open_study: Callable[[str], bool] = lambda _key: False
        self._open_study_docked: Callable[[str], bool] | None = None
        self._release_study: Callable[[], None] | None = None
        self._study_routed = False
        self.window.live_source_wanted.connect(self._open_live_session)
        self.window.stop_live_wanted.connect(self._live.stop_live_session)
        self.window.start_captions_wanted.connect(lambda: self.start_captioning(None))
        self.home.open_history_wanted.connect(lambda: self.window.go_to("history"))
        self.home.live_context_tick.connect(self._live.refresh_live_context)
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
            tools.changed.connect(self._live.learning_changed)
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
        self.ask_reset: Callable[[str, str], bool] = self._learn.ask_reset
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
        self._settings = SettingsController(
            desktop, windows, self.window, self.settings
        )
        windows.all_settings_wanted.connect(self._open_settings)
        windows.saved_sentences_wanted.connect(self._open_saved_sentences_fallback)
        windows.saved_sentence_wanted.connect(self.open_saved_sentence)
        self._settings.follow(self._start_at_sign_in)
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
        self.window.closed_without_tray.connect(self._closed_without_tray)
        self.keep_running: Callable[[QWidget], bool] = keep_running
        """Ask whether to keep running when there is no tray."""
        desktop.themed.connect(panels.follow_theme)
        desktop.themed.connect(self.retheme)
        self.window.text_size_changed.connect(self.retheme)  # the logo at it
        desktop.minutes_changed.connect(self.home.state.set_minutes)
        desktop.home_notice.connect(self.home.state.set_notice)
        desktop.banner_in_view = self.banner_in_view  # else the tray says it too
        desktop.captions_failing.connect(self.home.state.set_failing)
        desktop.captions_failing.connect(self.follow)
        desktop.connection_unstable.connect(self.home.state.set_unstable)
        self._learn.start()
        self._live.start()

    def show_plan(self, line: PlanLine) -> None:
        """Show the account plan on Home and Account."""
        self.home.state.set_plan(plan_text(line))
        self.account.show_plan(line)

    def language_opened(self, other: LearningTools) -> None:
        self._learn.language_opened(other)

    def show_learning(self) -> None:
        self._learn.show_learning()

    def use_packs(self, packs: PackDelivery) -> None:
        self._learn.use_packs(packs)

    def _languages_wanted(self, languages: LearningLanguages) -> None:
        self._learn.languages_wanted(languages)

    def mark_first_known(self, code: str, first: int) -> None:
        self._learn.mark_first_known(code, first)

    def undo_known(self, code: str) -> None:
        self._learn.undo_known(code)

    def reset_known(self, code: str) -> None:
        self._learn.reset_known(code)

    def open_language_level(self, code: str = "") -> None:
        self._learn.open_language_level(code)

    def change_level(self, code: str = "") -> None:
        self._learn.change_level(code)

    def set_level(self, code: str, known: int) -> None:
        self._learn.set_level(code, known)

    def _open_settings(self) -> None:
        self.window.go_to("settings")
        self.settings.show_rows()
        if not self.window.isVisible() or self.window.isMinimized():
            self.show(picker=False)
        else:
            self.window.raise_()
            self.window.activateWindow()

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
        self._learn.open_saved_sentences()

    def open_saved_sentence(self, language: str, sentence_id: str) -> None:
        self._learn.open_saved_sentence(language, sentence_id)

    def open_hotkeys_settings(self) -> None:
        """Open Settings at Hotkeys from the tray's conflict notice."""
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
        """Count dialogs over Home as foreground for banner visibility."""
        window = self.window
        if not window.isVisible() or window.isMinimized() or window.current != "home":
            return False
        active = QApplication.activeWindow()
        while active is not None and active is not window:
            active = active.parentWidget()
        return active is window

    def _captioned(self, _source_id: str) -> None:
        """Offer launch at sign-in once after a successful session."""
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
        """Share launch at sign-in availability between Home and Settings."""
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
        """Without a tray, keep captions running and explain once how to
        reopen the window or quit."""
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
        """Save the normal size only if the window was shown."""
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
        if self.windows.card is not None:
            self.windows.card.set_theme(self.window.theme)

    def set_busy(self, busy: bool) -> None:
        """The server's pace hint: "Busy time" on Home's banner when it
        begins slowing the live updates - as the caption windows say it."""
        if slowed_now(self.busy, busy):
            from polyglotic_desktop.ui_next.caption_window import notice_text

            self.home.state.set_notice(notice_text(Notice.BUSY, None))
        self.busy = busy

    def set_maintenance(self, window: Maintenance | None) -> None:
        """Show scheduled maintenance on Home and in caption windows."""
        self.home.state.set_maintenance(window)
        maintenance_words.hold(window)
        self.follow()

    def set_update_found(self, found: UpdateNow) -> None:
        """What the updater found after "update required": Home says what
        to do while the server refuses this version."""
        self.update_found = found
        self.follow()

    def open_transcript(self, key: str) -> None:
        if not self._open_study_in_front(key):
            self.windows.transcript_wanted.emit(key, None)

    def _open_live_session(self, key: str) -> None:
        # Stored app lists can contain an empty key with a nonempty display
        # label. Keep the primary source fallback for those older settings.
        target = key or self._live.session_key
        if not target:
            return
        if self._study_routed:
            self._open_study_in_front(target)
        elif not self._open_study_in_front(target):
            self.open_transcript(target)

    @property
    def per_app(self) -> bool:
        return self._live.per_app

    def reset_live_context(self) -> None:
        self._live.reset_live_context()

    def set_speaker_device(self, device: str | None) -> None:
        self._live.set_speaker_device(device)

    def set_mic_device(self, device: str | None) -> None:
        self._live.set_mic_device(device)

    def set_my_speech(self, on: bool) -> None:
        self._live.set_my_speech(on)

    def look_for_devices(self, found: Callable[[SoundDevices], None]) -> None:
        self._live.look_for_devices(found)

    def mic_peak(self) -> float | None:
        return self._live.mic_peak()

    def follow(self) -> None:
        self._live.follow()

    def start_captioning(self, app: str | None) -> None:
        self._live.start_captioning(app)

    def add(self, name: str) -> None:
        self._live.add(name)

    def remove(self, key: str) -> None:
        self._live.remove(key)

    def rename(self, key: str, text: str) -> None:
        self._live.rename(key, text)

    def recolour(self, key: str, colour: str) -> None:
        self._live.recolour(key, colour)

    def show_window(self, key: str) -> None:
        self._live.show_window(key)

    def set_whole_system(self, on: bool) -> None:
        self._live.set_whole_system(on)

    def set_everything_else(self, on: bool) -> None:
        self._live.set_everything_else(on)

    def set_show_mic(self, key: str, on: bool) -> None:
        self._live.set_show_mic(key, on)

    def set_translate_into(self, key: str, code: str) -> None:
        self._live.set_translate_into(key, code)

    def refresh(self) -> None:
        self._live.refresh()

    def try_sample(self, on: bool) -> None:
        self._live.try_sample(on)

    def try_apps_again(self) -> None:
        self._live.try_apps_again()
