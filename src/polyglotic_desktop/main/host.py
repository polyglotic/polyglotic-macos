"""Startup operating-system adapter selection."""

from __future__ import annotations

import contextlib
import logging
import os
import sys
from collections.abc import (
    Callable,
    Mapping,
    MutableMapping,
)
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING

import shiboken6
from PySide6.QtCore import (
    QCoreApplication,
    QEvent,
    QObject,
    QThread,
    QTimer,
    QTimerEvent,
)
from PySide6.QtWidgets import QApplication

from polyglotic_desktop.adapters.run_health import hard_exit
from polyglotic_desktop.core.listening.hotkeys import DICTATE
from polyglotic_desktop.platform.sample import SoundOut
from polyglotic_desktop.ports.capture import (
    AppCaptureSupport,
    AppCaptureTrial,
    AppList,
    AudioCapture,
    CommonApp,
    SoundDevices,
    SourceCategory,
)
from polyglotic_desktop.ports.credentials import CredentialStore
from polyglotic_desktop.ports.one_copy import CopyLock, LetToFront
from polyglotic_desktop.ports.startup import StartWithWindows
from polyglotic_desktop.ports.system import (
    DataFolder,
    ErrorBox,
    ForegroundWatch,
    HoldKey,
    Hotkeys,
    KeyboardWindow,
    KeyState,
    LaunchClock,
    LightTaskbar,
    MicPermission,
    OnTop,
    OsVersion,
    StorePackage,
    TaskbarIdentity,
    Translocation,
    TypeText,
    TypingPermission,
)
from polyglotic_desktop.ui import (
    icons,
)
from polyglotic_desktop.ui_next.hotkeys_card import (
    hotkey_names as settings_hotkey_names,
)

if TYPE_CHECKING:
    from polyglotic_desktop.connection.protocol import Os
    from polyglotic_desktop.platform.recorded_voices import Recordings
    from polyglotic_desktop.platform.speaking import SpeakerThread

log = logging.getLogger("polyglotic_desktop.main")


class NoOsAdapters(RuntimeError):
    """This OS has no adapters yet: what's missing is in the message."""


def history_relocation_lock(target: Path) -> contextlib.AbstractContextManager[bool]:
    if sys.platform != "win32":  # Windows path simulations on other hosts
        return contextlib.nullcontext(True)
    from polyglotic_desktop.platform.windows import one_copy

    return one_copy.history_relocation_lock(target)


def mac_translocation() -> Translocation | None:
    """Return macOS translocation helper when on macOS, else None."""
    if sys.platform != "darwin":
        return None
    from polyglotic_desktop.platform.macos.translocation import MacTranslocation

    return MacTranslocation()


def macos_update_writable() -> Callable[[], bool] | None:
    """Return the macOS app bundle writability check when on macOS, else None."""
    if sys.platform != "darwin":
        return None
    from polyglotic_desktop.platform.macos.translocation import MacTranslocation

    return MacTranslocation().writable


@dataclass(frozen=True)
class OsAdapters:
    """The OS's own pieces, as `main` wires them - each a port's
    implementation (`ports/capture.py`, `ports/credentials.py`,
    `ports/system.py`), picked by `os_adapters` (decision 0038)."""

    app_list: Callable[[], AppList]
    app_capture_support: Callable[[], AppCaptureSupport]
    """Whether this Windows captures one app alone: yes, try, or no
    (decision 0076)."""
    app_capture: Callable[[int, str, AppCaptureTrial | None], AudioCapture]
    everything_else_capture: Callable[[int, AppCaptureTrial | None], AudioCapture]
    system_capture: Callable[[str | None], AudioCapture]
    speaker_capture: Callable[[str | None], AudioCapture]
    mic_capture: Callable[[str | None], AudioCapture]
    """Everything an output plays, and a mic: the device chosen by its id
    (None: Windows' default, also while the one chosen is unplugged)."""
    outputs_playing: Callable[[], int | None]
    """Active output count for mic bleed checks, or None if unknown."""
    credentials: Callable[[str | None], CredentialStore]
    """The device token's store: a named one (`credentials_entry`), else the
    app's."""
    hotkeys: Callable[[Mapping[str, Callable[[], None]]], Hotkeys]
    sound_out: Callable[[], SoundOut]
    """Play the sample aloud."""
    speaker: Callable[[Recordings], SpeakerThread] | None
    """Play word recordings first (decision 0133), then fall back to an OS
    voice (decision 0077). Without a speaker the card offers neither."""
    start_at_sign_in: Callable[[str], StartWithWindows] | None
    """Offer launch at sign-in only when the OS supports it."""
    copy_lock: Callable[[str], CopyLock]
    """Single-instance lock for this app name."""
    let_to_front: LetToFront
    keys: KeyState
    on_top: Callable[[], OnTop]
    foreground_watch: Callable[[Callable[[], None]], ForegroundWatch]
    light_taskbar: LightTaskbar
    taskbar_identity: TaskbarIdentity
    """The app's ID on the taskbar (decision 0051)."""
    os_name: Callable[[], Os]
    os_version: OsVersion
    data_folder: DataFolder
    settings_folder: DataFolder
    show_error: ErrorBox
    seconds_since_launch: LaunchClock
    hold_key: Callable[
        [str, Callable[[], None], Callable[[], None], Callable[[], None]], HoldKey
    ]
    """Bind dictation key press, release and shortcut callbacks."""
    type_text: TypeText
    keyboard_window: KeyboardWindow
    type_text_for: Callable[[str, int], bool]
    windows_build: Callable[[], str] = lambda: ""
    """Windows' build and update (`19045.5131`), for the log's line on
    capturing apps one by one (decision 0076)."""
    store_package: StorePackage = lambda: None
    """The Microsoft Store's package this copy runs from, if it does
    (decision 0056)."""
    read_fonts: Callable[[], bool] = lambda: False
    """Has Qt read the OS's fonts now, on the calling thread, without
    holding Python's interpreter (`ui_next.fonts_ahead`, decision 0112)."""
    make_native_window: Callable[[int], bool] = lambda _widget: False
    """Gives the QWidget at an address its window of the OS's, on the
    calling thread, without holding the interpreter
    (`ui_next.first_window`, decision 0113)."""
    activate_from_tray: Callable[[], None] | None = None
    window_is_ours: Callable[[int], bool] = lambda _window: False
    clipboard_typing: bool = False
    typing_permission: TypingPermission | None = None
    """Accessibility permission for typing on macOS."""
    mic_permission: MicPermission | None = None
    """Microphone access on platforms that require an explicit request."""
    common_apps: tuple[CommonApp, ...] = ()
    """Browsers and the main apps a caption window lists before they play."""
    app_category: Callable[[str], SourceCategory] = lambda name: SourceCategory.OTHER
    """Classify known apps even when silent so music players can use Detect."""
    app_name: Callable[[str], str | None] = lambda _source: None
    """The app label the picker uses for a known app, also when closed."""
    sound_devices: Callable[[], SoundDevices] = SoundDevices
    """Audio devices for Home's Sound controls."""
    metered: Callable[[], bool] = lambda: False
    """On metered connections, ask before downloading dictionary packs
    (decision 0122) or updates."""
    system_mode: Callable[[], str | None] | None = None
    """Read the Linux portal's theme preference when Qt cannot detect it."""
    translocation: Callable[[], Translocation] | None = None
    """Detect a translocated Mac app and offer to move it to Applications."""
    unlock_spot: bool = False
    """Keep the unlock corner interactive where the app cannot track the
    pointer over other windows, as on Wayland."""
    qt_platform: str | None = None
    """The Qt platform the app's windows need on this OS, whatever the
    session would pick (`use_qt_platform`): Linux's `xcb` - the app is an
    X11 program, through XWayland on a Wayland desktop, where a window can
    stay on top, place itself and let clicks through (decision 0258); the
    packed app carries no other. None: Qt's own choice (Windows, a Mac)."""
    platform_kind: str | None = None
    dictation: bool = True
    """Hide dictation controls and leave the key free when unsupported."""
    list_voices_at_start: bool = True
    """Defer voice enumeration on Linux until requested because starting
    speech-dispatcher opens a persistent audio stream."""


QT_PLATFORM_KEPT = ("offscreen", "minimal")

"""Qt platforms asked for that `use_qt_platform` leaves alone: the tests',
the install check's and CI's, which show no window."""


def use_qt_platform(
    wanted: str | None, environ: MutableMapping[str, str] | None = None
) -> None:
    """Qt's platform as the OS's adapters need it (`OsAdapters.qt_platform`),
    set before the application is made - unless none is needed, or one that
    shows no window was asked for."""
    env = os.environ if environ is None else environ
    if wanted is None or env.get("QT_QPA_PLATFORM", "") in QT_PLATFORM_KEPT:
        return
    env["QT_QPA_PLATFORM"] = wanted


def use_input_methods(platform: str | None) -> None:
    """On X11 - Linux's `xcb` (`OsAdapters.qt_platform`) - Qt's input
    method plugins asked for as the app carries them, before the
    application is made: IBus's for Fcitx5 too, and where the session names
    none (decision 0279, `platform/linux/input_method`). Elsewhere nothing."""
    if platform != "xcb":
        return
    from polyglotic_desktop.platform.linux import input_method

    if added := input_method.use_carried_plugins():
        log.info("input methods: %s", ", ".join(f"{k}={v}" for k, v in added.items()))


def use_file_dialogs(platform: str | None) -> None:
    """On X11 - Linux's `xcb` (`OsAdapters.qt_platform`) - the desktop's own
    file dialogs, through its portal, asked for before the application is
    made: Qt's portal theme, which the packed app carries (decision 0280,
    `platform/linux/file_dialogs`). Elsewhere nothing."""
    if platform != "xcb":
        return
    from polyglotic_desktop.platform.linux import file_dialogs

    if added := file_dialogs.use_portal_dialogs():
        log.info("file dialogs: %s", ", ".join(f"{k}={v}" for k, v in added.items()))


def leave_packed_environment(
    system: str = sys.platform, environ: MutableMapping[str, str] | None = None
) -> None:
    """Restore the system library path for processes launched from the
    bundled Linux app, including the browser."""
    if system.startswith("linux"):
        from polyglotic_desktop.platform.linux import system as linux

        linux.leave_packed_environment(environ)


def programs_library_path(environ: Mapping[str, str] | None = None) -> str:
    """Whose libraries a program the app starts would load, for the install
    check: "the app's" while the library path names the packed app's own
    folder, else "the system's"."""
    path = (os.environ if environ is None else environ).get("LD_LIBRARY_PATH", "")
    folder: str | None = getattr(sys, "_MEIPASS", None)
    if not folder:
        return "the system's"
    mine = any(
        part and os.path.realpath(part) == os.path.realpath(folder)
        for part in path.split(os.pathsep)
    )
    return "the app's" if mine else "the system's"


def os_adapters(system: str = sys.platform) -> OsAdapters:
    """Import only the current platform's adapters. Raise `NoOsAdapters`
    for an unsupported system."""
    if system == "darwin":
        return macos_adapters()
    if system.startswith("linux"):
        return linux_adapters()
    if system != "win32":
        raise NoOsAdapters(
            f"Polyglotic has no adapters for this OS ({system}) yet:"
            " a platform package would provide ports/capture.py's,"
            " ports/credentials.py's and ports/system.py's (decision 0038)"
        )
    from polyglotic_desktop.adapters import windows_credentials
    from polyglotic_desktop.platform.windows import (
        apps,
        capture,
        categories,
        devices,
        error_box,
        hotkeys,
        keys,
        on_top,
        package,
        process,
        qt_calls,
        sound,
        startup,
        taskbar,
        text_input,
    )
    from polyglotic_desktop.platform.windows import one_copy as copies
    from polyglotic_desktop.platform.windows import system as windows

    def speaker(recordings: Recordings) -> SpeakerThread:
        """Windows' voices, imported only now: never on the start's path -
        and before them the words recorded for a language (decision 0133)."""
        from polyglotic_desktop.platform.recorded_voices import RecordedVoices
        from polyglotic_desktop.platform.speaking import SpeakerThread
        from polyglotic_desktop.platform.windows import voices

        said = RecordedVoices(voices.WindowsVoices(), recordings)
        return SpeakerThread(said, voices.WaveOut)

    def credentials(target: str | None) -> CredentialStore:
        store = windows_credentials.WindowsCredentialStore
        return store(target) if target else store()

    def metered() -> bool:
        """Imported when first asked - a pack's download, or an update found
        (on the updates' thread): never on the interface thread at the start."""
        from polyglotic_desktop.platform.windows import network_cost

        return network_cost.metered()

    return OsAdapters(
        app_list=apps.WindowsAppList,
        app_capture_support=capture.app_capture_support,
        app_capture=capture.AppCapture,
        everything_else_capture=capture.EverythingElseCapture,
        windows_build=windows.windows_build,
        system_capture=capture.SystemCapture,
        speaker_capture=partial(capture.SystemCapture, strict_device=True),
        mic_capture=capture.MicCapture,
        outputs_playing=devices.outputs_playing,
        credentials=credentials,
        hotkeys=hotkeys.GlobalHotkeys,
        sound_out=sound.PlayAloud,
        speaker=speaker,
        start_at_sign_in=startup.RunAtSignIn,
        copy_lock=copies.NamedMutex,
        let_to_front=copies.let_to_front,
        keys=keys.held,
        on_top=on_top.WindowsOnTop,
        foreground_watch=on_top.ForegroundWatch,
        light_taskbar=taskbar.light_taskbar,
        taskbar_identity=taskbar.app_identity,
        store_package=package.store_package,
        os_name=windows.os_name,
        os_version=windows.os_version,
        data_folder=windows.data_folder,
        settings_folder=windows.settings_folder,
        show_error=error_box.show_error,
        seconds_since_launch=process.seconds_since_launch,
        read_fonts=qt_calls.read_fonts,
        make_native_window=qt_calls.make_native_window,
        hold_key=hotkeys.HoldKey,
        type_text=text_input.type_text,
        keyboard_window=text_input.keyboard_window,
        type_text_for=text_input.type_text_for,
        window_is_ours=text_input.window_is_ours,
        common_apps=categories.COMMON_APPS,
        app_name=categories.known_name,
        app_category=categories.category_of,
        sound_devices=devices.sound_devices,
        metered=metered,
    )


def macos_adapters() -> OsAdapters:
    """Build the macOS adapters."""
    from polyglotic_desktop.platform.macos import (
        apps,
        capture,
        categories,
        devices,
        hold_key,
        hotkeys,
        keychain,
        keys,
        mic_permission,
        not_yet,
        on_top,
        one_copy,
        startup,
        text_input,
        translocation,
    )
    from polyglotic_desktop.platform.macos import system as mac

    def speaker(recordings: Recordings) -> SpeakerThread:
        """macOS's voices, imported only now: never on the start's path -
        and before them the words recorded for a language (decision 0133)."""
        from polyglotic_desktop.platform.macos import voices
        from polyglotic_desktop.platform.recorded_voices import RecordedVoices
        from polyglotic_desktop.platform.speaking import SpeakerThread

        said = RecordedVoices(voices.MacVoices(), recordings)
        return SpeakerThread(said, voices.AudioPlayer)

    def credentials(service: str | None) -> CredentialStore:
        return keychain.KeychainStore(service) if service else keychain.KeychainStore()

    def dictation_key(
        key: str,
        on_down: Callable[[], None],
        on_up: Callable[[], None],
        on_other: Callable[[], None],
    ) -> HoldKey:
        """Request Accessibility permission when binding dictation."""
        text_input.allowed()
        return hold_key.MacHoldKey(key, on_down, on_up, on_other)

    return OsAdapters(
        app_list=apps.MacAppList,
        app_capture_support=capture.app_capture_support,
        app_capture=capture.AppCapture,
        everything_else_capture=capture.EverythingElseCapture,
        system_capture=capture.SystemCapture,
        speaker_capture=capture.SpeakerCapture,
        mic_capture=capture.MicCapture,
        outputs_playing=devices.outputs_playing,
        credentials=credentials,
        hotkeys=hotkeys.MacHotkeys,
        sound_out=not_yet.NoSound,
        speaker=speaker,
        start_at_sign_in=startup.LoginItem,
        copy_lock=one_copy.FileLock,
        let_to_front=one_copy.let_to_front,
        keys=keys.MacKeys(),
        on_top=on_top.MacOnTop,
        foreground_watch=on_top.FrontWatch,
        light_taskbar=mac.light_menu_bar,
        activate_from_tray=on_top.activate_from_status_item,
        taskbar_identity=not_yet.same_name,
        os_name=mac.os_name,
        os_version=mac.os_version,
        data_folder=mac.data_folder,
        settings_folder=mac.data_folder,
        show_error=mac.show_error,
        seconds_since_launch=mac.seconds_since_launch,
        hold_key=dictation_key,
        type_text=text_input.type_text,
        keyboard_window=text_input.keyboard_window,
        type_text_for=text_input.type_text_for,
        window_is_ours=text_input.window_is_ours,
        typing_permission=text_input.Permission(),
        mic_permission=mic_permission.Permission(),
        common_apps=categories.COMMON_APPS,
        app_name=categories.shown_name,
        app_category=categories.category_of,
        sound_devices=devices.sound_devices,
        translocation=translocation.MacTranslocation,
    )


def linux_adapters() -> OsAdapters:
    """Build Linux adapters with X11 hotkeys where supported (decision 0293)."""
    from polyglotic_desktop.platform.linux import (
        apps,
        capture,
        categories,
        devices,
        hints,
        hotkeys,
        menu_entry,
        not_yet,
        on_top,
        one_copy,
        secret_service,
        startup,
        text_input,
    )
    from polyglotic_desktop.platform.linux import system as linux

    wayland = linux.wayland_session(os.environ)

    def hold(
        key: str,
        down: Callable[[], None],
        up: Callable[[], None],
        other: Callable[[], None],
    ) -> HoldKey:
        if wayland:
            from polyglotic_desktop.platform.linux.shortcut_portal import HoldShortcut

            return HoldShortcut(
                key, down, up, other, description=settings_hotkey_names()[DICTATE]
            )
        return hotkeys.HoldCombination(key, down, up, other)

    def own_window(window: int) -> bool:
        return QApplication.focusWindow() is not None or any(
            int(w.winId()) == window
            for w in QApplication.topLevelWindows()
            if w.isVisible()
        )

    def paste(text: str, window: int) -> bool:
        if (
            not window
            or text_input.keyboard_window() != window
            or own_window(window)
            or "PYTEST_CURRENT_TEST" in os.environ
        ):
            return False
        QApplication.clipboard().setText(text)
        return text_input.paste(window)

    def credentials(entry: str | None) -> CredentialStore:
        store = secret_service.SecretServiceStore
        return store(entry) if entry else store()

    def start_at_sign_in(executable: str) -> StartWithWindows:
        found = startup.XdgAutostart(executable)
        found.follow()  # Keep sign-in working when the AppImage moves.
        return found

    def speaker(recordings: Recordings) -> SpeakerThread:
        """Load voices on demand. Recordings work without speech-dispatcher."""
        from polyglotic_desktop.platform.linux import sound, voices
        from polyglotic_desktop.platform.recorded_voices import RecordedVoices
        from polyglotic_desktop.platform.speaking import SpeakerThread

        said = RecordedVoices(voices.DispatcherVoices(), recordings)
        return SpeakerThread(said, sound.PulseOutput)

    def sound_out() -> SoundOut:
        from polyglotic_desktop.platform.linux import sound

        return sound.PlayAloud()

    return OsAdapters(
        app_list=apps.LinuxAppList,
        app_capture_support=capture.app_capture_support,
        app_capture=capture.AppCapture,
        everything_else_capture=capture.EverythingElseCapture,
        system_capture=capture.SystemCapture,
        speaker_capture=partial(capture.SystemCapture, strict_device=True),
        mic_capture=capture.MicCapture,
        outputs_playing=devices.outputs_playing,
        credentials=credentials,
        hotkeys=hotkeys.for_this_session,
        sound_out=sound_out,
        speaker=speaker,
        start_at_sign_in=start_at_sign_in,
        copy_lock=one_copy.FileLock,
        let_to_front=one_copy.let_to_front,
        keys=not_yet.no_keys,
        on_top=on_top.LinuxOnTop,
        foreground_watch=not_yet.NoForegroundWatch,
        light_taskbar=hints.light_panel,
        taskbar_identity=partial(
            menu_entry.taskbar_identity, icon=icons.ICONS / "polyglotic.svg"
        ),
        platform_kind=linux.platform_kind(),
        os_name=linux.os_name,
        os_version=linux.os_version,
        data_folder=linux.data_folder,
        settings_folder=linux.data_folder,
        show_error=linux.show_error,
        seconds_since_launch=linux.seconds_since_launch,
        hold_key=hold,
        dictation=False,
        list_voices_at_start=False,  # Start speech-dispatcher on demand.
        type_text=not_yet.type_nothing,
        keyboard_window=text_input.keyboard_window,
        type_text_for=paste,
        window_is_ours=own_window,
        clipboard_typing=wayland,
        metered=hints.metered,
        system_mode=hints.prefers,
        sound_devices=devices.sound_devices,
        common_apps=categories.COMMON_APPS,
        app_name=categories.shown_name,
        unlock_spot=wayland,
        qt_platform="xcb",
    )


class _StartupEventBlocker(QObject):
    """Blocks Qt events and kills firing timers once startup has failed."""

    def __init__(self, app: QCoreApplication) -> None:
        super().__init__(app)
        self._app = app
        app.installEventFilter(self)

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if event.type() == QEvent.Type.Timer and isinstance(event, QTimerEvent):
            watched.killTimer(event.timerId())
        return True

    def release(self) -> None:
        if shiboken6.isValid(self._app) and shiboken6.isValid(self):
            self._app.removeEventFilter(self)
            self.setParent(None)


def stop_qt_startup() -> _StartupEventBlocker | None:
    """Stop queued Qt start-up work before showing the start-failure box."""
    app = QCoreApplication.instance()
    thread = QThread.currentThread()
    if app is None or thread is not app.thread():
        return None
    blocker = _StartupEventBlocker(app)
    for timer in app.findChildren(QTimer):
        timer.stop()
    if isinstance(app, QApplication):
        for widget in app.topLevelWidgets():
            for timer in widget.findChildren(QTimer):
                timer.stop()
        for window in app.topLevelWindows():
            window.setVisible(False)
    QCoreApplication.removePostedEvents(None, 0)  # type: ignore[arg-type]  # Qt accepts nullptr for all receivers
    if thread.loopLevel() > 0:
        app.exit(1)
    return blocker


def exit_after_start_failure(code: int) -> None:
    """Flush log handlers and exit immediately after the start-failure box."""
    logging.shutdown()
    if sys.stderr is not None:
        with contextlib.suppress(OSError):
            sys.stderr.flush()
    hard_exit(code)
