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
from PySide6.QtWidgets import (
    QApplication,
)

from polyglotic_desktop.adapters.run_health import hard_exit
from polyglotic_desktop.core.listening.hotkeys import (
    DICTATE,
)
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


@dataclass(frozen=True)
class OsAdapters:
    """The OS's own pieces, as `main` wires them - each a port's
    implementation (`ports/capture.py`, `ports/credentials.py`,
    `ports/system.py`), picked by `os_adapters` (decision 0038)."""

    app_list: Callable[[], AppList]
    app_capture_support: Callable[[], AppCaptureSupport]
    """Whether this Windows captures one app alone: yes, try, or no
    (decision 0076)."""
    app_capture_trial: Callable[[], AppCaptureTrial]
    app_capture: Callable[[int, str, AppCaptureTrial | None], AudioCapture]
    everything_else_capture: Callable[[int, AppCaptureTrial | None], AudioCapture]
    windows_build: Callable[[], str]
    """Windows' build and update (`19045.5131`), for the log's line on
    capturing apps one by one (decision 0076)."""
    system_capture: Callable[[str | None], AudioCapture]
    speaker_capture: Callable[[str | None], AudioCapture]
    mic_capture: Callable[[str | None], AudioCapture]
    """Everything an output plays, and a mic: the device chosen by its id
    (None: Windows' default, also while the one chosen is unplugged)."""
    outputs_playing: Callable[[], int | None]
    """How many outputs play sound now (None: Windows can't say), for the
    caption log's line on each mic-bleed check (polyglotic-hq 290)."""
    credentials: Callable[[str | None], CredentialStore]
    """The device token's store: a named one (`credentials_entry`), else the
    app's."""
    hotkeys: Callable[[Mapping[str, Callable[[], None]]], Hotkeys]
    sound_out: Callable[[], SoundOut]
    """Plays the sample aloud (176)."""
    speaker: Callable[[Recordings], SpeakerThread] | None
    """Says a looked-up word aloud in one of the OS's own voices (polyglotic-hq
    286, decision 0077) - or the word's recording where a pack has one
    (decision 0133): the `Speaker` port on a thread of its own. None where
    the OS has none: the word card offers no voice, recorded words
    included."""
    start_at_sign_in: Callable[[str], StartWithWindows] | None
    """The app, at this executable, starting when the learner signs in (176).
    None where the OS has none: Home never offers it."""
    copy_lock: Callable[[str], CopyLock]
    """The lock the one copy for this name holds (polyglotic-hq 310)."""
    let_to_front: LetToFront
    keys: KeyState
    on_top: Callable[[], OnTop]
    foreground_watch: Callable[[Callable[[], None]], ForegroundWatch]
    light_taskbar: LightTaskbar
    taskbar_identity: TaskbarIdentity
    """The app's ID on the taskbar (decision 0051)."""
    store_package: StorePackage
    """The Microsoft Store's package this copy runs from, if it does
    (decision 0056)."""
    os_name: Callable[[], Os]
    os_version: OsVersion
    data_folder: DataFolder
    settings_folder: DataFolder
    show_error: ErrorBox
    seconds_since_launch: LaunchClock
    read_fonts: Callable[[], bool]
    """Has Qt read the OS's fonts now, on the calling thread, without
    holding Python's interpreter (`ui_next.fonts_ahead`, decision 0112)."""
    make_native_window: Callable[[int], bool]
    """Gives the QWidget at an address its window of the OS's, on the
    calling thread, without holding the interpreter
    (`ui_next.first_window`, decision 0113)."""
    hold_key: Callable[
        [str, Callable[[], None], Callable[[], None], Callable[[], None]], HoldKey
    ]
    """Dictation's key, held (polyglotic-hq 283, 289): the key as kept, and
    what to call when it goes down, comes up, and is part of a shortcut."""
    type_text: TypeText
    keyboard_window: KeyboardWindow
    type_text_for: Callable[[str, int], bool]
    activate_from_tray: Callable[[], None] | None = None
    window_is_ours: Callable[[int], bool] = lambda _window: False
    clipboard_typing: bool = False
    typing_permission: TypingPermission | None = None
    """The OS's leave to type, where it asks for one: a Mac's Accessibility
    (polyglotic-hq 438). None on Windows, which asks none."""
    mic_permission: MicPermission | None = None
    """The OS's leave to hear the microphone, where it asks the learner: a
    Mac's (polyglotic-hq 478). None on Windows, which asks none."""
    common_apps: tuple[CommonApp, ...] = ()
    """Browsers and the main apps a caption window lists before they play."""
    app_category: Callable[[str], SourceCategory] = lambda name: SourceCategory.OTHER
    """The category of the app of a name (its executable's; a Mac's bundle
    id) on the known-apps list, playing or not: a music player's window is
    heard on Detect (polyglotic-hq 568)."""
    app_name: Callable[[str], str | None] = lambda _source: None
    """The app label the picker uses for a known app, also when closed."""
    sound_devices: Callable[[], SoundDevices] = SoundDevices
    """The speakers and mics plugged in, for Home's Sound (polyglotic-hq 372)."""
    metered: Callable[[], bool] = lambda: False
    """Whether the OS calls the connection metered: a dictionary pack's
    download asks first on one (decision 0122), and an update found waits
    for the learner (polyglotic-hq 345)."""
    system_mode: Callable[[], str | None] | None = None
    """The OS's own light or dark ("light", "dark", None: no preference)
    where Qt doesn't read it: Linux's settings portal (polyglotic-hq 571).
    None: Qt's (Windows, the Mac). Like this PC follows it (`theme.os_mode`)."""
    translocation: Callable[[], Translocation] | None = None
    """Whether macOS runs the app from a temporary copy it can't update
    itself in, and the move to Applications (polyglotic-hq 433). None where
    an OS has no such thing (Windows)."""
    unlock_spot: bool = False
    """Whether a locked caption window's corner must keep taking the mouse
    for resting on its lock to offer Unlock (`UnlockSpot.catch`): where the
    app can't read the mouse over another app's window - Linux on a Wayland
    desktop, where it's an X11 program (polyglotic-hq 547, 570). False: the
    mouse is read anywhere (Windows, a Mac, an Xorg session)."""
    qt_platform: str | None = None
    """The Qt platform the app's windows need on this OS, whatever the
    session would pick (`use_qt_platform`): Linux's `xcb` - the app is an
    X11 program, through XWayland on a Wayland desktop, where a window can
    stay on top, place itself and let clicks through (decision 0258); the
    packed app carries no other. None: Qt's own choice (Windows, a Mac)."""
    platform_kind: str | None = None
    dictation: bool = True
    """Whether dictation is offered at all: False where the OS has none yet
    (Linux, until polyglotic-hq 546's slice 8) - the tray, Settings and Help
    don't show it and its key isn't taken (574)."""
    list_voices_at_start: bool = True
    """Whether to list the OS's voices shortly after start
    (`VOICES_AFTER_START_MS`): False on Linux (polyglotic-hq 646), where
    listing them starts speech-dispatcher and its never-paused dummy stream -
    instead, voices are listed only when a card first asks."""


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
    """First thing at a start, on Linux: every program the app starts - the
    browser a link opens above all - gets the library path from outside
    the packed app, not the app's own folder that PyInstaller's loader put
    there (`platform.linux.system.leave_packed_environment`; polyglotic-hq
    561). Nothing to do elsewhere: Windows and the Mac set no such path."""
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
    """The adapters of the OS this runs on (`system`: `sys.platform`'s
    name) - the one place that picks them, imported only now, so the rest
    of the app (and its tests) load on any OS. Raises `NoOsAdapters` naming
    what's missing where there are none yet (polyglotic-hq 171: macOS and
    Linux; macOS's since 409, capturing nothing until 411's; Linux's since
    550)."""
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
        app_capture_trial=capture.Trial,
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
    """The Mac's (polyglotic-hq 409, 411, 428, 429): its own system, Keychain
    and one copy; its capture - Core Audio taps and the mic - with the apps
    playing, the sound devices and the known apps; its hotkeys (Carbon),
    voices (AVFoundation) and login item (ServiceManagement); the caption
    windows over full-screen apps and every Space; dictation's key and its
    words typed; Esc and clicks elsewhere, read (`keys`); and what the Mac
    build doesn't have yet saying so through its port
    (`platform/macos/not_yet`)."""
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
        """Dictation's key - and, the first time it's taken during a run
        without the Accessibility permission its words are typed with,
        macOS's box asking for it (polyglotic-hq 429)."""
        text_input.allowed()
        return hold_key.MacHoldKey(key, on_down, on_up, on_other)

    return OsAdapters(
        app_list=apps.MacAppList,
        app_capture_support=capture.app_capture_support,
        app_capture_trial=capture.Trial,
        app_capture=capture.AppCapture,
        everything_else_capture=capture.EverythingElseCapture,
        windows_build=capture.no_windows_build,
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
        store_package=not_yet.none_found,
        os_name=mac.os_name,
        os_version=mac.os_version,
        data_folder=mac.data_folder,
        settings_folder=mac.data_folder,
        show_error=mac.show_error,
        seconds_since_launch=mac.seconds_since_launch,
        read_fonts=not_yet.not_done,
        make_native_window=not_yet.not_made,
        hold_key=dictation_key,
        type_text=text_input.type_text,
        keyboard_window=text_input.keyboard_window,
        type_text_for=text_input.type_text_for,
        window_is_ours=text_input.window_is_ours,
        typing_permission=text_input.Permission(),
        mic_permission=mic_permission.Permission(),
        metered=not_yet.not_metered,
        common_apps=categories.COMMON_APPS,
        app_name=categories.shown_name,
        app_category=categories.category_of,
        sound_devices=devices.sound_devices,
        translocation=translocation.MacTranslocation,
    )


def linux_adapters() -> OsAdapters:
    """Linux's (polyglotic-hq 546, 547, 550, 561): its own system, the
    desktop's keyring and one copy; one app at a time, everything else,
    everything the PC plays and the mic through the sound server
    (libpulse), with the apps playing, the known apps and the sound
    devices; the caption windows above everything as override-redirect
    windows; light or dark and a metered connection as the desktop says
    them over D-Bus (571); the hotkeys where the session lets an X11 app
    take them (570, decision 0293); a word said in a pack's recording, else
    the system's basic voice, speech-dispatcher, and Home's sample played
    aloud through the sound server (591); starting at sign-in as an XDG
    autostart entry (571); and what the first Linux build doesn't have yet
    saying so through its port (`platform/linux/not_yet`): dictation."""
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
        found.follow()  # while it's on, a moved AppImage still starts (571)
        return found

    def speaker(recordings: Recordings) -> SpeakerThread:
        """The recordings, then speech-dispatcher's voices (591), imported
        only now: never on the start's path. Without speech-dispatcher the
        recordings still play."""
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
        app_capture_trial=capture.Trial,
        app_capture=capture.AppCapture,
        everything_else_capture=capture.EverythingElseCapture,
        windows_build=capture.no_windows_build,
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
        # the menu entry and icon, written by the AppImage itself (561)
        taskbar_identity=partial(
            menu_entry.taskbar_identity, icon=icons.ICONS / "polyglotic.svg"
        ),
        store_package=not_yet.none_found,
        platform_kind=linux.platform_kind(),
        os_name=linux.os_name,
        os_version=linux.os_version,
        data_folder=linux.data_folder,
        settings_folder=linux.data_folder,
        show_error=linux.show_error,
        seconds_since_launch=linux.seconds_since_launch,
        read_fonts=not_yet.not_done,
        make_native_window=not_yet.not_made,
        hold_key=hold,
        dictation=False,
        list_voices_at_start=False,  # 646: start speech-dispatcher on demand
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
    if app is None or QThread.currentThread() is not app.thread():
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
    app.exit(1)
    return blocker


def exit_after_start_failure(code: int) -> None:
    """Flush log handlers and exit immediately after the start-failure box."""
    logging.shutdown()
    if sys.stderr is not None:
        with contextlib.suppress(OSError):
            sys.stderr.flush()
    hard_exit(code)
