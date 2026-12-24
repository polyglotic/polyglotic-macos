"""First-run choices and the first window through its initial paint."""

from __future__ import annotations

import logging
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Protocol

from PySide6.QtCore import QLocale
from PySide6.QtWidgets import QApplication, QWidget

from polyglotic_desktop.adapters.background_learning import BackgroundLearningStore
from polyglotic_desktop.adapters.meanings_file import MeaningsShelf
from polyglotic_desktop.app.history_rollout import HISTORY_UPGRADE_HOLD, HistoryHold
from polyglotic_desktop.core.history import KeepFor
from polyglotic_desktop.core.learning.languages import learned_code, starting_language
from polyglotic_desktop.core.learning.levels import KnownLine
from polyglotic_desktop.core.lexicon.basic import BasicDictionary
from polyglotic_desktop.core.listening.sources import MIC
from polyglotic_desktop.dialog_widgets import TextDialog
from polyglotic_desktop.main.boot import Boot
from polyglotic_desktop.main.feedback_reports import installed, is_tester
from polyglotic_desktop.main.hub import window_theme
from polyglotic_desktop.main.panels_and_offers import Interface
from polyglotic_desktop.main.qt_exchange import learning_file
from polyglotic_desktop.main.sources import AppsOneByOne
from polyglotic_desktop.perf import start_parts
from polyglotic_desktop.ports.capture import CommonApp, SourceCategory
from polyglotic_desktop.ports.consent import Agreement, ConsentChoice
from polyglotic_desktop.ports.settings import SettingsStore
from polyglotic_desktop.ports.system import KeyState, OnTop
from polyglotic_desktop.ui import interface_language, theme
from polyglotic_desktop.ui.app import DesktopApp
from polyglotic_desktop.ui.learning import LearningTools
from polyglotic_desktop.ui.open_beta import EmailSignIn
from polyglotic_desktop.ui.settings import AppSettings, Settings, with_changed
from polyglotic_desktop.ui.sign_in import SignInDialog
from polyglotic_desktop.ui_next.consent import ConsentDialog, agreement_needed
from polyglotic_desktop.ui_next.first_run import BACK, Answer, Step, asked
from polyglotic_desktop.ui_next.first_run import run as run_first_run
from polyglotic_desktop.ui_next.first_window import made_ahead
from polyglotic_desktop.ui_next.kit import style
from polyglotic_desktop.ui_next.kit.fonts_ahead import FontsAhead
from polyglotic_desktop.ui_next.kit.languages import caption_language_of, own_targets
from polyglotic_desktop.ui_next.language_picker import LanguagePicker
from polyglotic_desktop.ui_next.views.caption_window import STORED_KEY

log = logging.getLogger("polyglotic_desktop.main")


class NotAgreed(Exception):
    """The learner closed language selection or declined required consent."""


class RestartForLanguage(Exception):
    """Resume at consent in the chosen interface language after releasing
    open handles and the single-instance lock."""


def translate_into_chosen(stored: Mapping[str, object], value: AppSettings) -> bool:
    """Whether the learner has already chosen a translate-into language
    (explicitly in settings, or by saving caption windows)."""
    return "targets" in value.changed or STORED_KEY in stored


def apply_interface_language_choice(
    settings: Settings,
    stored: Mapping[str, object],
    code: str,
    *,
    step: str | None = None,
) -> None:
    """Save chosen interface language `code` (and first-run `step`, if given).
    If the learner hasn't chosen a translate-into language yet, default
    `targets` to `code`'s caption language without marking `targets` as
    explicitly chosen."""
    before = settings.value
    updates: dict[str, object] = {"interface_language": code}
    if step is not None:
        updates["first_run_step"] = step
    after = with_changed(before, replace(before, **updates))  # type: ignore[arg-type]
    target = caption_language_of(code)
    if target is not None and not translate_into_chosen(stored, before):
        after = replace(after, targets=(target,))
    settings.change(after)


@dataclass(frozen=True)
class FirstChoice:
    """Data sharing choices and agreement from the consent screen."""

    choices: tuple[bool, bool, bool, bool]
    agreement: Agreement | None


@dataclass(frozen=True)
class FirstRun:
    """Startup results. `code_asked` prevents another sign-in prompt over
    the main window. Resuming at consent still counts as `new`."""

    tools: LearningTools
    learning_store: BackgroundLearningStore
    first: FirstChoice | None
    code_asked: bool
    new: bool = False


def first_run(
    store: SettingsStore,
    learner: Callable[[bool], tuple[LearningTools, BackgroundLearningStore]],
    consent: ConsentChoice | None,
    sign_in_dialog: Callable[[], EmailSignIn | SignInDialog] | None = None,
    *,
    sign_in_needed: Callable[[], bool] = lambda: True,
    windows_languages: Sequence[str] = (),
    kept: Callable[[str], bool] = lambda _: False,
    running_language: str | None = None,
    country: str | None = None,
    history_enabled: bool | None = None,
) -> FirstRun:
    """Collect required startup choices before opening the main window.

    A fresh profile needing consent starts with the interface language.
    Changing it saves progress and raises `RestartForLanguage`. A revised
    agreement can require consent again on an existing profile.

    Back reuses each dialog with its input intact. Closing either required
    screen raises `NotAgreed`. After consent, `SignInFlow` can offer
    sign-in if needed. Closing that dialog continues signed out."""
    raw = store.load()
    fresh_start = not (raw.keys() - {HISTORY_UPGRADE_HOLD})
    settings = Settings(store)
    resuming = settings.value.first_run_step == "consent"
    new = fresh_start or resuming
    ask_language_step = fresh_start and agreement_needed(consent)
    if fresh_start and not ask_language_step:
        own = own_targets(windows_languages)
        if own and (own[0],) != settings.value.targets:
            settings.update(targets=(own[0],))
    preselected = interface_language.pick(
        settings.value.interface_language, windows_languages
    )
    running = preselected if running_language is None else running_language
    chosen = starting_language(
        settings.value.learning,
        learned_code(windows_languages[0]) if windows_languages else None,
        kept,
    )
    learning, learning_store = learner(chosen == "en")
    sheet: str | None = None
    first: FirstChoice | None = None
    screens: dict[str, TextDialog] = {}
    answered = False
    """Only offer sign-in here when startup has shown the consent screen."""
    code_asked = False
    restart_needed = False

    def screen(key: str, make: Callable[[], TextDialog]) -> TextDialog:
        """The screen for `key`, made once: shown again, it has what was
        entered on it."""
        nonlocal sheet
        if key not in screens:
            if sheet is None:
                # The setup screens open before DesktopApp applies the
                # learner's theme. They share a stylesheet on this run.
                theme.apply(settings.value.window_theme, settings.value.theme)
                sheet = style.stylesheet(window_theme())
            screens[key] = make()
            screens[key].setStyleSheet(sheet)
        return screens[key]

    def ask_language(back: bool) -> Answer:
        nonlocal restart_needed
        shown = screen(
            "language",
            lambda: LanguagePicker(interface_language.picker(), preselected),
        )
        assert isinstance(shown, LanguagePicker)
        result = asked(shown, shown.back, back)
        if result == BACK:
            return Answer.BACK
        if not result:  # closed: quit cleanly without saving
            return Answer.QUIT
        picked = shown.chosen()
        apply_interface_language_choice(settings, store.load(), picked, step="consent")
        if picked != running:
            restart_needed = True
            return Answer.QUIT
        return Answer.NEXT

    def ask_consent(back: bool) -> Answer:
        nonlocal first, answered
        answered = True
        tester = None if settings.value.cohort is None else is_tester(settings.value)
        shown = screen(
            "consent",
            lambda: ConsentDialog(
                consent,
                tester=tester,
                country=country,
                history_enabled=(
                    settings.value.history_enabled
                    if history_enabled is None
                    else history_enabled
                ),
            ),
        )
        assert isinstance(shown, ConsentDialog)
        result = asked(shown, shown.back, back)
        if result == BACK:
            return Answer.BACK
        if not result:  # closed, or Quit: no yes, no further
            return Answer.QUIT
        first = FirstChoice(shown.choices(), shown.agreement())
        return Answer.NEXT

    def ask_code(back: bool) -> Answer:
        nonlocal code_asked
        code_asked = True
        assert sign_in_dialog is not None
        shown = screen("code", sign_in_dialog)
        assert isinstance(shown, (SignInDialog, EmailSignIn))
        result = asked(shown, shown.back, back)
        return Answer.BACK if result == BACK else Answer.NEXT  # in, or signed out

    agreed = run_first_run(
        [
            Step("language", lambda: ask_language_step, ask_language),
            Step("consent", lambda: agreement_needed(consent), ask_consent),
            Step(
                "code",
                lambda: answered and sign_in_dialog is not None and sign_in_needed(),
                ask_code,
            ),
        ],
        start_at=1 if resuming else 0,
    )
    for shown in screens.values():
        shown.deleteLater()
    if restart_needed:
        learning_store.close()
        raise RestartForLanguage
    if not agreed:
        learning_store.close()  # no further
        raise NotAgreed
    if settings.value.first_run_step == "consent":
        settings.update(first_run_step="done")
    return FirstRun(learning, learning_store, first, code_asked, new)


def fonts_then_language(fonts: FontsAhead, app: QApplication) -> None:
    """Wait for system fonts before measuring any text in the chosen language."""
    fonts.wait()
    style.use_interface_language(interface_language.in_use(app))


def usage_statistics_country(
    consent: ConsentChoice | None,
    system_locale: Callable[[], QLocale] | None = None,
) -> str | None:
    """Return the OS country used for a fresh profile's usage default.

    The OS region is private input to the default, not diagnostic data: record
    which source was consulted without recording the country it returned.
    """
    if consent is not None:
        return None
    log.info("usage-statistics default country source: OS region")
    read_locale = QLocale.system if system_locale is None else system_locale
    return QLocale.territoryToCode(read_locale().territory()) or None


def first_run_from_os_region[FirstRunResult](
    consent: ConsentChoice | None,
    start: Callable[[str | None], FirstRunResult],
    system_locale: Callable[[], QLocale] | None = None,
) -> FirstRunResult:
    """Start the first-run flow with the fresh profile's OS-region default.

    This narrow startup seam keeps the country handoff testable without
    replacing the many collaborators owned by ``main``'s full startup.
    """
    return start(usage_statistics_country(consent, system_locale))


class BuildInterface(Protocol):
    def __call__(
        self,
        desktop: DesktopApp,
        store: SettingsStore,
        tools: LearningTools,
        per_app: AppsOneByOne,
        keys: KeyState | None,
        on_top: OnTop | None,
        common_apps: Sequence[CommonApp],
        app_category: Callable[[str], SourceCategory],
        /,
        *,
        app_name: Callable[[str], str | None],
        archive_path: Path | None,
        history_start: KeepFor | HistoryHold,
    ) -> Interface: ...


if TYPE_CHECKING:
    from polyglotic_desktop.main.status_wiring import StatusPoster


class _LearnerToolsBuilder(Protocol):
    def __call__(
        self,
        dictionaries: Path,
        english: bool,
        data: Path,
        basic: dict[str, BasicDictionary],
        meanings: str,
        explained: MeaningsShelf,
        *,
        status_post: Callable[[Callable[[], None]], None] | None = None,
    ) -> tuple[LearningTools, BackgroundLearningStore]: ...


@dataclass(frozen=True)
class FirstWindow:
    started: FirstRun
    own: str | None
    english: bool
    desktop: DesktopApp
    per_app: AppsOneByOne
    interface: Interface
    over: QWidget
    status_poster: StatusPoster | None = None


def show_first_window(
    boot: Boot,
    shown: Callable[[], None],
    *,
    learner_tools: _LearnerToolsBuilder,
    new_interface: BuildInterface,
    kept_level: Callable[[Path, str], KnownLine | None],
    start_notice: Callable[[Path | None, Sequence[str]], str],
    windows_deleted: Callable[[], None],
    relaunch: Callable[[list[str]], None],
) -> FirstWindow | None:
    """Complete first run and paint the window before starting the freeze watch."""
    from polyglotic_desktop.main.status_wiring import StatusPoster

    args, system, app = boot.args, boot.system, boot.app
    store, data = boot.store, boot.data
    windows_languages, history_start = boot.windows_languages, boot.history_start
    credentials, account_sign_in = boot.credentials, boot.account_sign_in
    second_starts = boot.second_starts
    poster = StatusPoster(app)

    def tools_then_fonts(
        english: bool,
    ) -> tuple[LearningTools, BackgroundLearningStore]:
        """The learner's tools, made while Windows' fonts are read; then the
        fonts, before the first run's first screen or the window."""
        made = learner_tools(
            args.dictionaries,
            english,
            data,
            boot.basic,
            boot.meanings,
            boot.explained,
            status_post=poster.post,
        )
        start_parts.done("learner")
        made_ahead(system.make_native_window)
        start_parts.done("first_window")
        fonts_then_language(boot.fonts, app)
        start_parts.done("fonts")
        return made

    current_consent = boot.outbox.consent()
    own = learned_code(windows_languages[0]) if windows_languages else None
    first_run_sign_in_needed = credentials.first_run_sign_in_needed()
    try:
        started = first_run_from_os_region(
            current_consent,
            lambda country: first_run(
                store,
                tools_then_fonts,
                current_consent,
                windows_languages=windows_languages,
                kept=lambda code: learning_file(data, code).exists(),
                running_language=interface_language.in_use(app),
                sign_in_dialog=partial(account_sign_in.first_dialog, app),
                sign_in_needed=lambda: first_run_sign_in_needed,
                country=country,
                history_enabled=isinstance(history_start, KeepFor),
            ),
        )
    except (RestartForLanguage, NotAgreed) as ending:
        restart = isinstance(ending, RestartForLanguage)
        if restart:
            log.info("interface language changed during first run: relaunching")
            if second_starts is not None:
                second_starts.close()
        else:
            log.info("the tester agreement wasn't accepted: quitting")
        boot.outbox.close()
        store.close()
        boot.watchdog.stop()
        if restart:
            windows_deleted()
            if boot.copy is not None:
                boot.copy.lock.release()
        boot.run_note.finish()  # before a new copy writes its own
        if restart:
            relaunch(boot.given_argv)
        return None
    if account_sign_in.first_account is not None:
        account_sign_in.supported = True
    tools = started.tools
    start_parts.done("learner")
    english = not tools.is_chinese
    desktop = DesktopApp(
        store,
        tools,
        system.app_list(),
        your_sources=(MIC,),
        light_taskbar=system.light_taskbar,
        activate_from_tray=system.activate_from_tray,
    )
    per_app = AppsOneByOne(
        system.app_capture_support(),
        desktop.settings,
        system.windows_build(),
        boot.release.version,
        desktop,
    )
    start_parts.done("app")
    interface = new_interface(
        desktop,
        store,
        tools,
        per_app,
        system.keys,
        system.on_top(),
        system.common_apps,
        system.app_category,
        app_name=system.app_name,
        archive_path=boot.archive_path,
        history_start=history_start,
    )
    windows, hub = interface.windows, interface.hub
    hub.account.set_market(account_sign_in.market)
    over: QWidget = hub.window
    hub.level_of = partial(kept_level, data)
    hub.show_learning()

    desktop.show_tray()
    hub.window.keep_in_tray = desktop.tray is not None
    hub.window.no_tray = desktop.tray is None
    hub.window.follows_text_size = True
    if second_starts is not None:
        second_starts.show_with(desktop.show_window)
        second_starts.do_with(desktop.hotkey_pressed.emit)
    if notice := start_notice(store.set_aside, windows.taken_off):
        desktop.home_notice.emit(notice)
    credentials.attach_notice(desktop.home_notice.emit)
    if installed() and boot.store_copy is None and system.start_at_sign_in is not None:
        hub.use_startup(system.start_at_sign_in(sys.executable))
    start_parts.done("tray")
    if not (args.in_tray and desktop.tray is not None):
        desktop.show_window()
    start_parts.done("window_shown")
    app.processEvents()
    start_parts.done("first_paint")
    start_parts.end()
    shown()  # Restore garbage collection after first paint.
    if boot.freeze_watch is not None:
        boot.freeze_watch.start()
        boot.freeze_heartbeat.start()
    return FirstWindow(
        started, own, english, desktop, per_app, interface, over, status_poster=poster
    )
