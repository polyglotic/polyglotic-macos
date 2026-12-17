"""Prepare the application and profile before first run."""

from __future__ import annotations

import logging
import sys
import threading
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING

from PySide6.QtCore import QTimer, QTranslator
from PySide6.QtWidgets import QApplication

from polyglotic_desktop import tunable_config
from polyglotic_desktop.adapters.background_outbox import BackgroundOutbox
from polyglotic_desktop.adapters.crash_trace import CrashTrace
from polyglotic_desktop.adapters.json_settings import (
    JsonSettingsStore,
    ReadOnlySettings,
)
from polyglotic_desktop.adapters.meanings_file import MeaningsShelf
from polyglotic_desktop.adapters.run_health import (
    FREEZE_AFTER_SECONDS,
    FREEZE_POLL_SECONDS,
    FreezeWatch,
    PreviousRun,
    RunningNote,
)
from polyglotic_desktop.adapters.sqlite_outbox import open_outbox
from polyglotic_desktop.adapters.velopack_updates import run_installer_hooks
from polyglotic_desktop.app.history_rollout import HistoryHold
from polyglotic_desktop.connection.app import AppInfo, Release
from polyglotic_desktop.core.history import KeepFor
from polyglotic_desktop.core.lexicon.basic import BasicDictionary
from polyglotic_desktop.main.account_sign_in import SignInFlow as _SignInFlow
from polyglotic_desktop.main.cli import (
    _BUILD_IDENTITY,
    UPDATES,
    arguments,
    refuse_unknown_arguments,
)
from polyglotic_desktop.main.feedback_reports import installed
from polyglotic_desktop.main.history_startup import (
    prepare_history,
    release_archive_path,
)
from polyglotic_desktop.main.host import (
    NoOsAdapters,
    OsAdapters,
    exit_after_start_failure,
    leave_packed_environment,
    os_adapters,
    use_file_dialogs,
    use_input_methods,
    use_qt_platform,
)
from polyglotic_desktop.main.panels_and_offers import (
    fonts_folder,
    meanings_wanted,
    pack_meanings,
)
from polyglotic_desktop.main.releases_and_notices import (
    CRASH_NOTE,
    TASKBAR_ID,
    credentials_entry,
    moved_to_applications,
    this_copys_release,
    updater,
)
from polyglotic_desktop.main.startup_logging import (
    CrashLog,
    LastCrash,
    _start_run_evidence,
    last_crash,
    show_start_failure,
)
from polyglotic_desktop.perf import start_parts, trace
from polyglotic_desktop.perf.watchdog import Watchdog
from polyglotic_desktop.ports.one_copy import CopyLock
from polyglotic_desktop.ui import icons, interface_language, one_copy, theme
from polyglotic_desktop.ui.open_beta import CredentialAccess
from polyglotic_desktop.ui.settings import AppSettings, Settings
from polyglotic_desktop.ui_next import caption_faces, style
from polyglotic_desktop.ui_next.fonts_ahead import FontsAhead
from polyglotic_desktop.ui_next.os_words import on_linux

if TYPE_CHECKING:
    import argparse

    from polyglotic_desktop.main.diagnostics import StartupServices
    from polyglotic_desktop.startup_updates import BackgroundUpdates

log = logging.getLogger("polyglotic_desktop.main")


def import_the_rest() -> None:
    """Load speech and connection dependencies while the Qt thread builds the UI."""
    import polyglotic_desktop.connection.client
    import polyglotic_desktop.connection.exchange
    import polyglotic_desktop.connection.feedback
    import polyglotic_desktop.connection.milestones
    import polyglotic_desktop.connection.sign_in
    import polyglotic_desktop.platform.speech_detection
    import polyglotic_desktop.platform.speech_pipeline  # noqa: F401


def store_copy_here() -> str | None:
    """The Microsoft Store's package this copy runs from, if it does
    (decision 0056) - asked before anything else, Velopack's start-up
    included. None too where this OS has no adapters yet, so that
    `--check-install` still runs and reports what's missing."""
    try:
        return os_adapters().store_package()  # imports only
    except NoOsAdapters:
        return None


VELOPACK_HOOK = "--veloapp-"
"""How the installer's hooks start the app (`--veloapp-install 1.2.3`):
each exits in `run_installer_hooks`, and none waits for one copy."""


@dataclass(frozen=True)
class FirstCopy:
    """Hold the single-instance lock and answer further starts under this name."""

    name: str
    lock: CopyLock


def this_copy(
    argv: list[str] | None = None, *, parsed: argparse.Namespace | None = None
) -> FirstCopy | None:
    """Claim this profile before updates can close the running copy.

    Hooks and diagnostics bypass the lock. Forward commands and second
    starts to the running copy, then exit without opening the profile.
    """
    args = parsed
    if args is None:
        given = sys.argv[1:] if argv is None else argv
        if any(a.startswith(VELOPACK_HOOK) for a in [*given, *sys.argv[1:]]):
            return None
        args = arguments(argv)
    if (
        args.check_install
        or args.check_capture
        or args.check_parity
        or args.check_tls
        or args.check_release
    ):
        return None
    try:
        system = os_adapters()
    except NoOsAdapters:
        return None
    data = args.data or system.data_folder()
    settings = args.data or system.settings_folder()
    package = None if args.data else system.store_package()
    name = one_copy.copy_name(data, one_copy.user(), package=package)
    if args.command is not None:
        sys.exit(tell_the_copy(name, args.command))
    lock = system.copy_lock(name)
    asked = partial(one_copy.ask_to_show, name, system.let_to_front)
    started = one_copy.start(lock.take, asked, show=not args.in_tray)
    if started is one_copy.Start.RUNS:
        return FirstCopy(name, lock)
    if started is not one_copy.Start.NO_ANSWER:
        sys.exit(0)
    use_qt_platform(system.qt_platform)
    app = QApplication(sys.argv[:1])  # the learner's language, from the file as it is
    saved = AppSettings.from_stored(ReadOnlySettings(settings / "settings.json").load())
    start_interface_language(
        app, saved.interface_language, interface_language.windows_languages()
    )
    system.show_error("Polyglotic", one_copy.not_answering())
    sys.exit(1)


def tell_the_copy(name: str, command: str) -> int:
    """Asks the copy that runs under `name` to do `command`, as its hotkey
    does, saying on the terminal what came of it: the process's exit code."""
    told = one_copy.tell(name, command)
    if told is one_copy.Told.DONE:
        return 0
    if told is one_copy.Told.NOT_YET:
        print("Polyglotic is still starting: nothing done", file=sys.stderr)
    else:
        print("Polyglotic isn't running: nothing done", file=sys.stderr)
    return 1


def start_interface_language(
    app: QApplication,
    requested: str | None,
    windows_languages: Sequence[str],
    fonts_listed: bool = True,
) -> list[QTranslator]:
    """Install translators owned by the application before any dialog opens."""
    language = interface_language.pick(requested, windows_languages)
    translators = interface_language.install(app, language)
    app.setProperty("interface_language", language)  # interface_language.in_use
    style.use_interface_language(language, fonts_listed)  # its script's first
    log.info("interface: %s (%d translation files)", language, len(translators))
    return translators


FREEZE_HEARTBEAT_MS = 1000
"""The interface's heartbeat to the freeze watch (ms, 250-1000): one a second."""


def start_freeze_watch(
    app: QApplication,
    trace: CrashTrace,
    *,
    after: float = FREEZE_AFTER_SECONDS,
    poll: float = FREEZE_POLL_SECONDS,
    heartbeat_ms: int = FREEZE_HEARTBEAT_MS,
) -> tuple[FreezeWatch | None, QTimer]:
    """Install the production UI heartbeat and its background freeze watch,
    writing to `trace`'s file as it is at the time (it can start again)."""
    watch = (
        FreezeWatch(lambda: trace.stream, after=after, poll=poll)
        if trace.stream is not None
        else None
    )
    heartbeat = QTimer(app, interval=heartbeat_ms)
    if watch is not None:
        heartbeat.timeout.connect(watch.beat)
    return watch, heartbeat


@dataclass(frozen=True)
class Boot:
    """Resources kept through the event loop, including the second-start server."""

    given_argv: list[str]
    args: argparse.Namespace
    store_copy: str | None
    copy: FirstCopy | None
    system: OsAdapters
    release: Release
    data: Path
    run_note: RunningNote
    previous_run: PreviousRun | None
    previous_crash_report: str | None
    crash_trace: CrashTrace
    crashes: CrashLog
    crashed: LastCrash | None
    updates: BackgroundUpdates
    app: QApplication
    freeze_watch: FreezeWatch | None
    freeze_heartbeat: QTimer
    fonts: FontsAhead
    second_starts: one_copy.SecondStarts | None
    watchdog: Watchdog
    store: JsonSettingsStore
    archive_path: Path | None
    history_start: KeepFor | HistoryHold
    windows_languages: list[str]
    meanings: str
    explained_in: str | None
    explained: MeaningsShelf
    basic: dict[str, BasicDictionary]
    outbox: BackgroundOutbox
    credentials: CredentialAccess
    app_info: AppInfo
    account_sign_in: _SignInFlow


def prepare_start(
    argv: list[str] | None, diagnostic_services: Callable[[], StartupServices]
) -> Boot | None:
    """Handle short-lived starts and prepare the profile for the first window."""
    given_argv = list(sys.argv[1:] if argv is None else argv)
    start_parts.begin()
    leave_packed_environment()
    store_copy = store_copy_here()
    args = refuse_unknown_arguments(argv)
    start_parts.done("arguments")
    # A second start must exit before Velopack or any profile writes.
    copy = this_copy(parsed=args) if args is not None else None
    start_parts.done("one_copy")
    if store_copy is None:
        run_installer_hooks()
    if args is None:
        args = arguments(argv)
    if args.check_install:
        from polyglotic_desktop.main.diagnostics import check_install

        feed = args.updates if args.updates != UPDATES else None
        sys.exit(
            check_install(
                args.check_install,
                args.dictionaries,
                feed,
                args.data,
                args.tunables,
                services=diagnostic_services(),
            )
        )
    system = os_adapters()
    theme.os_mode = system.system_mode
    if args.check_capture:
        from polyglotic_desktop.main.diagnostics import check_capture

        to_capture = {
            "system": lambda: system.system_capture(None),
            "mic": lambda: system.mic_capture(None),
        }
        sys.exit(check_capture(args.check_capture, system.os_name(), to_capture))
    if args.check_parity:
        from polyglotic_desktop.main.diagnostics import check_parity

        sys.exit(check_parity(args.check_parity, system, system.os_name()))
    if args.check_tls:
        from polyglotic_desktop.main.diagnostics import check_tls

        about = AppInfo.this_app(system.os_name(), system.os_version())
        sys.exit(check_tls(args.check_tls, args.server, about))
    if args.check_release:
        from polyglotic_desktop.main.diagnostics import check_release

        about = AppInfo.this_app(system.os_name(), system.os_version())
        channel = this_copys_release().channel
        sys.exit(
            check_release(
                args.check_release,
                args.server,
                args.updates,
                channel,
                about,
                services=diagnostic_services(),
            )
        )
    start_parts.done("arguments")
    taskbar_id = system.taskbar_identity(TASKBAR_ID)
    release = this_copys_release()
    data = args.data or system.data_folder()
    settings_data = args.data or system.settings_folder()
    run_id, run_note, previous_run, previous_crash_report = _start_run_evidence(
        data,
        settings_data,
        release.version,
        system.os_version(),
        migrate=sys.platform == "win32" and args.data is None,
    )
    crash_trace = CrashTrace(data / "logs", run=run_id)
    crash_trace.start()
    # Record crashes during window construction too. Clean exits remove the note.
    try:
        run_note.start()
    except OSError as error:
        log.warning("no running note: %s", type(error).__name__)
    freeze_watch: FreezeWatch | None = None

    def stop_on_start_failure() -> None:
        if freeze_watch is not None:
            freeze_watch.stop()

    crashes = CrashLog(
        partial(show_start_failure, data, system.show_error) if installed() else None,
        data / CRASH_NOTE,
        run_id=run_id,
        on_start_failure=stop_on_start_failure,
        exit_process=exit_after_start_failure,
    )
    crashed = last_crash(data / CRASH_NOTE)
    crashes.install()
    log.info(
        "Polyglotic %s (%s), taskbar ID %s%s",
        release.version,
        release.channel,
        taskbar_id,
        ", the Microsoft Store's package" if store_copy else "",
    )
    # Start updates before building the window so even a broken UI can update.
    from polyglotic_desktop.startup_updates import start_updates

    updates = start_updates(
        store_copy=store_copy is not None,
        feed=args.updates,
        channel=release.channel,
        metered=system.metered,
        apply_on_quit=on_linux(),
        make_updater=updater,
    )

    threading.Thread(target=import_the_rest, name="imports", daemon=True).start()
    start_parts.done("logging_and_updates")
    use_qt_platform(system.qt_platform)
    use_input_methods(system.qt_platform)
    use_file_dialogs(system.qt_platform)
    app = QApplication(sys.argv[:1])
    freeze_watch, freeze_heartbeat = start_freeze_watch(app, crash_trace)
    fonts = FontsAhead(system.read_fonts)
    fonts.begin()
    style.use_text_scale(style.text_scale_of(app.font()))
    app.setApplicationName("Polyglotic")
    app.setWindowIcon(icons.app_icon())
    app.setQuitOnLastWindowClosed(False)
    start_parts.done("application")
    # Answer second starts even during the first-run dialogs.
    second_starts = one_copy.SecondStarts(copy.name, app) if copy else None
    start_parts.done("one_copy")
    watchdog = Watchdog(
        report=lambda ms, _where: trace.tracer().stalled(ms), parent=app
    )
    watchdog.start()
    start_parts.done("application")
    store = JsonSettingsStore(settings_data / "settings.json")
    settings_read = store.load_at_startup()
    archive_path = release_archive_path(
        data, private_profile=bool(args.data or _BUILD_IDENTITY.stamp != "release")
    )
    history_start = prepare_history(
        store, settings_read, data, archive_path, _BUILD_IDENTITY.history_notice
    )
    tunable_config.load(data, args.tunables, settings_read.values or {})
    caption_faces.downloaded = fonts_folder(data)
    startup_settings = Settings(store)
    windows_languages = interface_language.windows_languages()
    start_interface_language(
        app,
        startup_settings.value.interface_language,
        windows_languages,
        fonts_listed=False,
    )
    meanings = args.basic_dictionaries or pack_meanings(interface_language.in_use(app))
    explained_in = (
        None
        if args.basic_dictionaries
        else meanings_wanted(interface_language.in_use(app))
    )
    explained = MeaningsShelf()
    style.use_app_text_size(startup_settings.value.interface_text_size)
    place = system.translocation() if system.translocation else None
    if moved_to_applications(place, startup_settings):
        store.close()
        watchdog.stop()
        run_note.finish()
        return None
    # Packs populate this shared dictionary after the first paint.
    basic: dict[str, BasicDictionary] = {}
    outbox = BackgroundOutbox(lambda: open_outbox(data / "outbox.sqlite"))
    credentials = CredentialAccess(
        system.credentials(credentials_entry(args.server, args.credentials))
    )
    app_info = AppInfo.this_app(
        system.os_name(), system.os_version(), platform_kind=system.platform_kind
    )

    account_sign_in = _SignInFlow(args.server, credentials, app_info)

    start_parts.done("settings")

    return Boot(
        given_argv=given_argv,
        args=args,
        store_copy=store_copy,
        copy=copy,
        system=system,
        release=release,
        data=data,
        run_note=run_note,
        previous_run=previous_run,
        previous_crash_report=previous_crash_report,
        crash_trace=crash_trace,
        crashes=crashes,
        crashed=crashed,
        updates=updates,
        app=app,
        freeze_watch=freeze_watch,
        freeze_heartbeat=freeze_heartbeat,
        fonts=fonts,
        second_starts=second_starts,
        watchdog=watchdog,
        store=store,
        archive_path=archive_path,
        history_start=history_start,
        windows_languages=windows_languages,
        meanings=meanings,
        explained_in=explained_in,
        explained=explained,
        basic=basic,
        outbox=outbox,
        credentials=credentials,
        app_info=app_info,
        account_sign_in=account_sign_in,
    )
