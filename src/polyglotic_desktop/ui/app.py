"""Shared state and commands for desktop windows, hotkeys and the tray.

`main` connects `DesktopApp` to capture, the listening session and the OS.
Caption updates and hotkeys can arrive on any thread. The UI handles them
on the Qt thread. Source names and colours stay on this PC.

Tray actions and shortcuts share commands. Hide unavailable shortcuts so
the interface can still explain how to unlock a caption window. On Windows
the taskbar theme can differ from the app theme.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Collection, Mapping
from typing import TYPE_CHECKING

from PySide6.QtCore import (
    QLocale,
    QObject,
    QRect,
    Qt,
    QTimer,
    Signal,
    SignalInstance,
    Slot,
)
from PySide6.QtGui import QAction, QCursor, QGuiApplication, QIcon, QKeySequence
from PySide6.QtWidgets import QApplication, QMenu, QSystemTrayIcon

from polyglotic_desktop.core.listening.check import Facts, SourceActivity, Ticked
from polyglotic_desktop.core.listening.failing import FailingCaptions
from polyglotic_desktop.core.listening.held_back import LIVE_UPDATES_HELD_BACK
from polyglotic_desktop.core.listening.history import CaptionHistory
from polyglotic_desktop.core.listening.hotkeys import CONFLICT_NOTIFY_MS, Hotkey
from polyglotic_desktop.core.listening.hotkeys import keys as hotkey_keys
from polyglotic_desktop.core.listening.sources import (
    EVERYTHING_ELSE,
    MIC,
    SAMPLE,
    WHOLE_SYSTEM,
    SourceId,
    SourceLabel,
)  # fmt: skip
from polyglotic_desktop.core.listening.unreachable import Unreachable
from polyglotic_desktop.core.listening.unstable import UnstableConnection
from polyglotic_desktop.core.listening.warm_up import (
    MODELS_WARMING_UP,
    SERVER_RESTARTING,
    TRANSLATOR_WARMING_UP,
    warm_up_over,
)  # fmt: skip
from polyglotic_desktop.os_words import (
    on_a_mac,
    on_linux,
    pc_mac_or_linux,
    pc_or_mac,
    platform,
)  # fmt: skip
from polyglotic_desktop.ui import theme
from polyglotic_desktop.ui.apps_with_sound import AppsWithSound
from polyglotic_desktop.ui.captions import CaptionFeed, ConnectionState, key_sequence
from polyglotic_desktop.ui.icons import (
    DARK_TRAY_MENU,
    DESKTOP_SHOWS_TRAY_MENU,
    TIP_MAX,
    TrayState,
    fitted_tip,
    menu_bar_icon,
    tray_icon,
    tray_menu_place,
    with_idle_dot,
)
from polyglotic_desktop.ui.settings import (
    SOURCE_KEY_EVERYTHING_ELSE,
    SOURCE_KEY_MIC,
    SOURCE_KEY_SAMPLE,
    SOURCE_KEY_SYSTEM,
    Settings,
)  # fmt: skip

if TYPE_CHECKING:
    from polyglotic_desktop.core.listening.captions import CaptionUpdate
    from polyglotic_desktop.core.listening.dictation_keys import DictationKey
    from polyglotic_desktop.ports.capture import AppList
    from polyglotic_desktop.ports.settings import SettingsStore
    from polyglotic_desktop.ui.learning import LearningTools

log = logging.getLogger(__name__)


class DesktopApp(QObject):
    hotkey_pressed = Signal(str)
    """A hotkey's name (`Hotkey`), from any thread (queued to the Qt
    thread)."""
    feedback_wanted = Signal(str)
    """The feedback form, opened on a kind (`problem`, `suggestion`, ...)."""
    check_report_wanted = Signal(str)
    """The feedback form for a problem, with Help's check result (ticks and
    crosses, no content) to attach."""
    window_wanted = Signal(bool)
    """True lets the tray open the source picker when no source is selected.
    False keeps the current page."""
    caption_notice = Signal(str)
    """A notice the caption windows show briefly (a server notice;
    listening moved)."""
    connection_changed = Signal(object, object)
    """The listening session's state (a ConnectionState) and the seconds
    until it tries again (or None)."""
    minutes_changed = Signal(float, object)
    connection_unstable = Signal(bool)
    """The listening session's connection keeps dropping or has stalled
    (True), or it has held again (False): said on Home and the caption
    windows (core.listening.unstable)."""
    captions_failing = Signal(bool)
    """Captions are failing on the server (True), or that's over (False):
    said on Home and the caption windows (core.listening.failing)."""
    """This month's minutes (used, left or None)."""
    home_notice = Signal(str)
    """A line Home shows for a while (a server notice, what became of a
    report); empty: the one it shows is over (a warm-up, once captions
    show it is)."""
    themed = Signal()
    """The window's theme changed (the `theme` module has the new colours)."""
    labels_changed = Signal()
    """Which app a source is changed (`set_app_sources`): its captions'
    label (`source_labels`) may be another."""
    hotkeys_settings_wanted = Signal()
    """The tray's hotkey conflict item: opens Settings > Hotkeys."""
    start_at_sign_in_chosen = Signal(bool)
    """The tray's Start at sign-in, ticked or not: `main` asks the OS."""

    def __init__(
        self,
        store: SettingsStore | None,
        tools: LearningTools | None,
        apps: AppList | None,
        your_sources: tuple[SourceId, ...] = (MIC,),
        history: CaptionHistory | None = None,
        light_taskbar: Callable[[], bool] | None = None,
        activate_from_tray: Callable[[], None] | None = None,
    ) -> None:
        super().__init__()
        self.settings = Settings(store, self)
        value = self.settings.value
        # the window's theme first: what's built next takes its colours
        self._look = (value.theme, value.window_theme)
        theme.apply(self._look[1], self._look[0])
        hints = QGuiApplication.styleHints()
        hints.colorSchemeChanged.connect(self._system_theme)
        self.tools = tools
        if tools is not None:  # the learner's choices for its language
            self._follow_language_choices()
            self.settings.changed.connect(self._follow_language_choices)
        self.history = history or CaptionHistory(your_sources=your_sources)
        self.feed = CaptionFeed(self.history, tools, self)
        self.feed.captioned.connect(self._captioned)
        self.feed.applied.connect(self._applied)
        self._warming_up: str | None = None
        """The warm-up notice on Home's banner, if one is: it comes off once
        the captions show the warm-up is over (`warm_up_over`)."""
        self._restarting = False
        """The server's restart notice is on Home's banner: it comes off once
        the session listens again (`set_connection`)."""
        self.connection = ConnectionState.NOT_CONNECTED
        """The listening session's state now (`set_connection`)."""
        self.retry_in: float | None = None
        self.unreachable: Unreachable | None = None
        """Why the server can't be reached, while the session waits to try
        again (`set_connection`; None: not known, or not waiting)."""
        self.open_window = self._action(
            "app.open", self.tr("Open Polyglotic"), on=self.show_window
        )
        self.pause = self._action(
            "app.pause", self.tr("Pause captions"), checkable=True
        )
        self.caption_mic = self._action(
            "app.caption_mic",
            self.tr("Caption my own speech"),
            checked=value.caption_mic,
            on=lambda on: self.settings.update(caption_mic=on),
        )
        self.dictation = self._action(
            "app.dictation",
            self.tr("Dictation (preview)"),
            checked=value.dictation,
            on=lambda on: self.settings.update(dictation=on),
        )
        self.lock_windows = self._action(
            "windows.lock",
            self.tr("Lock all caption windows"),
            checked=value.locked,
            tip=self.tr("Clicks pass through to the windows underneath"),
            on=lambda on: self.settings.update(locked=on),
        )
        self.hide_windows = self._action(
            "windows.hide", self.tr("Hide all caption windows"), checkable=True
        )
        self.start_at_sign_in = self._action(
            "app.start_at_sign_in",
            self.tr("Start at sign-in"),
            checkable=True,
            visible=False,
        )
        self.start_at_sign_in.triggered.connect(self.start_at_sign_in_chosen)
        self.quit = self._action("app.quit", self.tr("Quit"), on=self._quit)
        self.quitting = False
        self.before_quit: Callable[[Callable[[], None]], None] | None = None
        self.install_update = self._action("app.install_update", "", visible=False)
        """The tray's "Restart to install version X", while an update is
        downloaded: `main` quits and installs it."""
        self.usage = self._action("account.usage", "", visible=False)
        """On capped plans, the usage line opens Upgrade."""
        self.hotkey_conflict = self._action(
            "app.hotkey_conflict",
            "",
            visible=False,
            on=self.hotkeys_settings_wanted,
        )
        """The tray's conflict item when another program holds a hotkey:
        opens Settings > Hotkeys to switch to a free key."""
        self.report_problem, self.suggest, self.work_with_us = (
            self._action(
                f"feedback.{kind}",
                text,
                on=lambda _=False, k=kind: self.feedback_wanted.emit(k),
            )
            for kind, text in (
                ("problem", self.tr("Report a problem…")),
                ("suggestion", self.tr("Suggest something…")),
                ("work_with_us", self.tr("Help build Polyglotic…")),
            )
        )
        self.quit.setToolTip(
            pc_mac_or_linux(
                self.tr("Quit Polyglotic - closing the window keeps it in the tray"),
                self.tr(
                    "Quit Polyglotic - closing the window keeps it in the menu bar"
                ),
                # Linux desktops may have no tray.
                self.tr("Quit Polyglotic - closing the window keeps it running"),
            )
        )
        self.pause.toggled.connect(
            lambda on: self.pause.setText(
                self.tr("Resume") if on else self.tr("Pause captions")
            )
        )
        self.go_live = self._action(
            "captions.live", QApplication.translate("Hotkeys", "Back to live")
        )
        self.copy_caption = self._action(
            "captions.copy",
            QApplication.translate("Hotkeys", "Copy the newest caption"),
        )
        self.text_bigger = self._action(
            "captions.bigger", QApplication.translate("Hotkeys", "Caption text bigger")
        )
        self.text_smaller = self._action(
            "captions.smaller",
            QApplication.translate("Hotkeys", "Caption text smaller"),
        )
        self.caption_controls = self._action(
            "captions.bar",
            QApplication.translate("Hotkeys", "Open a caption window's controls"),
        )
        self.toggle_record = self._action(
            "captions.record",
            QApplication.translate("Hotkeys", "Start or stop recording"),
        )
        self.hotkeys = {
            Hotkey.LOCK.value: self.lock_windows, Hotkey.PAUSE.value: self.pause,
            Hotkey.HIDE.value: self.hide_windows, Hotkey.LIVE.value: self.go_live,
            Hotkey.COPY.value: self.copy_caption, Hotkey.BIGGER.value: self.text_bigger,
            Hotkey.SMALLER.value: self.text_smaller, Hotkey.BAR.value: self.caption_controls,
            Hotkey.RECORD.value: self.toggle_record,
        }  # fmt: skip
        """Commands keyed by hotkey name."""
        self._activity: Callable[[], dict[SourceId, SourceActivity]] = dict
        self._last_caption: float | None = None
        self._drops = UnstableConnection()
        """The listening session's drops (`set_connection`)."""
        self._stalled = self._unstable = False
        self._held = QTimer(self, singleShot=True)
        self._held.timeout.connect(self._held_again)
        self._failures = FailingCaptions()
        """Finished captions failed on the server in a row (`caption_failed`)."""
        self.feed.captioned.connect(self._captions_back)
        # found off the interface thread; main's sources read the same one
        self.apps = AppsWithSound(apps, self) if apps is not None else None
        self.settings.changed.connect(self._settings_changed)
        for action in self.hotkeys.values():
            # shown in menus; the OS's hotkey does the work, from anywhere
            action.setShortcutContext(Qt.ShortcutContext.WidgetShortcut)
            action.setShortcutVisibleInContextMenu(True)
        self.set_hotkeys(hotkey_keys(value.hotkeys, platform()))
        self.hotkey_pressed.connect(self._hotkey, Qt.ConnectionType.QueuedConnection)
        self.tray: QSystemTrayIcon | None = None
        self.tray_icons: Callable[[TrayState, bool], QIcon] = (
            menu_bar_icon if on_a_mac() else tray_icon
        )
        """The tray's icon for a state and a light taskbar: on a Mac the menu
        bar's template, which macOS draws light or dark itself."""
        self.tray_menu = self._tray_menu()
        self.tray_menu.aboutToShow.connect(self._style_tray_menu)
        self.sample_playing = False
        self.state_title = ""
        """The state Home shows, for the tray's tooltip (`show_state_title`)."""
        self.hidden_line = ""
        """Hidden caption windows' line in the tray's tooltip (`show_hidden`)."""
        self.usage_line = ""
        """A capped plan's allowance left, in the tray's tooltip (`show_usage`)."""
        self.hotkey_conflict_line = ""
        """Hotkey conflict line in the tray's tooltip (`show_hotkey_conflicts`)."""
        self._last_hotkey_conflicts: tuple[tuple[str, str, bool], ...] = ()
        self.banner_in_view: Callable[[], bool] = lambda: False
        """Suppress duplicate tray notifications while the Home banner is visible."""
        # Windows doesn't say when only the taskbar turns light or dark
        self._activate_from_tray = activate_from_tray
        self._light_taskbar = light_taskbar or (lambda: theme.system_theme() == "light")
        self._taskbar_check = QTimer(self, interval=10_000)
        self._taskbar_check.timeout.connect(self._show_tray_state)
        self.pause.toggled.connect(self._show_tray_state)
        # where the OS's light or dark is read by the app, not Qt (Linux's
        # portal: `theme.os_mode`), nothing tells Qt it changed: asked again
        # every 10 s, and followed as Qt's change is
        self._os_mode = theme.system_theme()
        self._os_mode_check = QTimer(self, interval=10_000)
        self._os_mode_check.timeout.connect(self._follow_os_mode)
        if theme.os_mode is not None:
            self._os_mode_check.start()
        self._apps: dict[SourceId, tuple[str, str]] = {}

    # -- source labels ----------------------------------------------------------------

    def set_app_sources(self, apps: dict[SourceId, tuple[str, str]]) -> None:
        """Each app captured: its source id -> (its name, what it's called
        on screen). From `main`'s `Sources`, on the Qt thread."""
        if dict(apps) != self._apps:
            self._apps = dict(apps)
            self.labels_changed.emit()

    def source_labels(self) -> dict[SourceId, SourceLabel]:
        """Use local names and colours, applying the learner's overrides."""
        value = self.settings.value
        rows = {
            SOURCE_KEY_MIC: (MIC, self.tr("You")),
            SOURCE_KEY_SYSTEM: (
                WHOLE_SYSTEM,
                pc_or_mac(
                    self.tr("Everything the PC plays"),
                    self.tr("Everything the Mac plays"),
                ),
            ),
            **{name: (sid, title) for sid, (name, title) in self._apps.items()},
            # last: the colours the others had before it existed stay theirs
            SOURCE_KEY_EVERYTHING_ELSE: (EVERYTHING_ELSE, self.tr("Everything else")),
            SOURCE_KEY_SAMPLE: (SAMPLE, self.tr("Sample")),
        }
        colors = value.source_colors_for({k: label for k, (_, label) in rows.items()})
        return {
            sid: SourceLabel(value.source_names.get(key) or own, colors[key])
            for key, (sid, own) in rows.items()
        }

    def set_activity(
        self, provider: Callable[[], dict[SourceId, SourceActivity]]
    ) -> None:
        """What each source being captured has done (`main`'s pipeline), for
        Help's check."""
        self._activity = provider

    def caption_facts(self) -> Facts:
        """What Help's "no captions?" check looks at, as it is now."""
        value = self.settings.value
        labels = self.source_labels()
        activity = self._activity()
        by_name = {name: sid for sid, (name, _) in self._apps.items()}
        ticked: list[Ticked] = []
        for name in value.apps:
            found = by_name.get(name)
            if found is not None:
                ticked.append(Ticked(found, labels[found].name, "app"))
            elif WHOLE_SYSTEM in activity:  # no per-app capture here (Windows 10)
                ticked.append(Ticked(WHOLE_SYSTEM, labels[WHOLE_SYSTEM].name, "system"))
            else:
                shown = value.source_names.get(name) or name
                ticked.append(Ticked(SourceId(f"app:{name}"), shown, "app"))
        if value.whole_system and all(t.id != WHOLE_SYSTEM for t in ticked):
            ticked.append(Ticked(WHOLE_SYSTEM, labels[WHOLE_SYSTEM].name, "system"))
        if value.captions_everything_else and WHOLE_SYSTEM not in activity:
            ticked.append(
                Ticked(EVERYTHING_ELSE, labels[EVERYTHING_ELSE].name, "system")
            )
        if value.caption_mic:
            ticked.append(Ticked(MIC, labels[MIC].name, "mic"))
        return Facts(
            now=time.monotonic(),
            connection=str(self.connection),
            paused=self.pause.isChecked(),
            overlays_hidden=self.hide_windows.isChecked(),
            ticked=ticked,
            activity=activity,
            last_caption=self._last_caption,
            failing=self.captions_are_failing,
            unreachable=self.unreachable,
        )

    def _action(
        self,
        name: str,
        text: str,
        *,
        checkable: bool = False,
        checked: bool | None = None,
        visible: bool = True,
        tip: str = "",
        on: Callable[..., object] | SignalInstance | None = None,
    ) -> QAction:
        action = QAction(text, self)
        action.setObjectName(name)
        is_check = checkable or checked is not None
        action.setCheckable(is_check)
        if checked is not None:
            action.setChecked(checked)
        if not visible:
            action.setVisible(False)
        if tip:
            action.setToolTip(tip)
        if on is not None:
            (action.toggled if is_check else action.triggered).connect(on)
        return action

    def _tray_menu(self) -> QMenu:
        menu = QMenu()
        menu.setDefaultAction(self.open_window)
        for item in (
            self.open_window, self.install_update, self.usage, self.hotkey_conflict,
            None, self.pause, self.lock_windows, self.hide_windows, self.caption_mic,
            self.dictation, self.start_at_sign_in, None, self.report_problem,
            self.suggest, None, self.quit,
        ):  # fmt: skip
            menu.addSeparator() if item is None else menu.addAction(item)
        return menu

    def show_update_ready(self, version: str | None) -> None:
        """Keep the update in the tray after Later without interrupting the user.
        Linux applies the AppImage update on quit."""
        self.install_update.setVisible(version is not None)
        if version is not None:
            text = (
                self.tr("Quit to finish updating to {version}")
                if on_linux()
                else self.tr("Restart to install version {version}")
            )
            self.install_update.setText(text.format(version=version))

    def show_usage(self, line: str | None) -> None:
        """Show the remaining allowance in the tray. Unlimited plans omit it."""
        self.usage_line = line or ""
        self.usage.setText(self.usage_line)
        self.usage.setVisible(bool(line))
        if self.tray is not None:
            self.tray.setToolTip(self._tooltip())

    def offer_start_at_sign_in(self, on: bool) -> None:
        """Start at sign-in offered in the tray - the OS can, for this copy -
        ticked as it is now (`on`), without saying it was chosen."""
        self.start_at_sign_in.setVisible(True)
        self.start_at_sign_in.setChecked(on)

    def offer_dictation(self, offered: bool) -> None:
        """Hide dictation on platforms that lack support for it."""
        self.dictation.setVisible(offered)

    def show_dictation_key(self, key: str) -> None:
        """Dictation's key, in words ("Right Ctrl"), at the right of its
        line in the tray menu, as a hotkey is."""
        self.dictation.setText(f"{self.tr('Dictation (preview)')}\t{key}")
        self.dictation.setToolTip(
            self.tr(
                "Hold {key} and speak: your words are typed where your cursor is"
            ).format(key=key)
        )

    def set_hotkeys(self, keys: Mapping[Hotkey, DictationKey | None]) -> None:
        """Show each binding on its command. None clears the shortcut.
        Qt writes Control+Command on macOS as Meta+Ctrl."""
        for hotkey, key in keys.items():
            self.hotkeys[hotkey.value].setShortcut(key_sequence(key))

    def hotkeys_not_working(self, keys: Collection[str]) -> None:
        """These hotkeys don't work here - another app already has them, or
        they weren't registered: stop showing them, so a locked caption
        window says where else to unlock it, and say so
        in the log."""
        named = [
            self.hotkeys[key].shortcut().toString()
            for key in keys
            if key in self.hotkeys and not self.hotkeys[key].shortcut().isEmpty()
        ]
        if named:
            log.warning("hotkey(s) not working, not shown: %s", ", ".join(named))
        for key in keys:
            if key in self.hotkeys:
                self.hotkeys[key].setShortcut(QKeySequence())

    def show_hotkey_conflicts(
        self, conflicts: Mapping[str, tuple[str, str, bool]]
    ) -> None:
        """Report hotkeys held by another program in the tray menu, tooltip,
        and tray notification.

        `conflicts`: hotkey name -> `(label, key_text, shared)` where `shared`
        is True if a fallback hook is sharing the chord so it still works."""
        ordered = tuple(
            (name, key_text, shared)
            for name, (_label, key_text, shared) in sorted(conflicts.items())
        )
        if not conflicts:
            self.hotkey_conflict.setVisible(False)
            self.hotkey_conflict.setText("")
            self.hotkey_conflict_line = ""
            self._last_hotkey_conflicts = ()
        else:
            items = list(conflicts.values())
            keys_joined = QLocale().createSeparatedList([k for _, k, _ in items])
            self.hotkey_conflict.setText(
                self.tr("Hotkey conflict: {keys}").format(keys=keys_joined)
            )
            self.hotkey_conflict.setVisible(True)
            self.hotkey_conflict_line = self.tr("Another program uses {keys}").format(
                keys=keys_joined
            )
        if self.tray is not None:
            self.tray.setToolTip(self._tooltip())
        if not conflicts or ordered == self._last_hotkey_conflicts:
            return
        self._last_hotkey_conflicts = ordered
        if len(items) == 1:
            label_text, key_text, shared = items[0]
            title, body = (
                (
                    self.tr("Hotkey shared with another program"),
                    self.tr(
                        "Another program also uses {key} ({name}). Polyglotic shares it"
                        " so it still works; open Settings > Hotkeys to switch."
                    ).format(key=key_text, name=label_text),
                )
                if shared
                else (
                    self.tr("Hotkey conflict"),
                    self.tr(
                        "{name} ({key}) is used by another program. Open Settings >"
                        " Hotkeys to choose a free key."
                    ).format(name=label_text, key=key_text),
                )
            )
        else:
            title = self.tr("Hotkey conflicts")
            body = self.tr(
                "Another program uses {keys}. Open Settings > Hotkeys to choose"
                " free keys."
            ).format(keys=keys_joined)
        if self.tray is not None:
            self.tray.showMessage(
                title, body, self.tray.icon(), CONFLICT_NOTIFY_MS.value
            )

    @Slot(str)
    def _hotkey(self, key: str) -> None:
        action = self.hotkeys.get(key)
        if action is not None:
            action.trigger()

    def show_tray(self) -> None:
        """The tray icon, where Windows has a tray: closing the main window
        then keeps the app running there (`tray` is set)."""
        if not QSystemTrayIcon.isSystemTrayAvailable():
            return
        tray = QSystemTrayIcon(self)
        tray.setToolTip(self._tooltip())
        if DESKTOP_SHOWS_TRAY_MENU:  # Linux: the tray shows it
            tray.setContextMenu(self.tray_menu)
        # elsewhere no setContextMenu: Qt would open it against the whole
        # screen, over the taskbar (`show_tray_menu` opens it above)
        tray.activated.connect(self._tray_activated)
        self.tray = tray
        self._show_tray_state()
        tray.show()
        self._taskbar_check.start()

    def _tray_activated(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        if self._activate_from_tray is not None and reason in (
            QSystemTrayIcon.ActivationReason.Trigger,
            QSystemTrayIcon.ActivationReason.DoubleClick,
            QSystemTrayIcon.ActivationReason.Context,
        ):
            self._activate_from_tray()
        if reason in (
            QSystemTrayIcon.ActivationReason.Trigger,
            QSystemTrayIcon.ActivationReason.DoubleClick,
        ):
            self.show_window()
        elif (
            reason is QSystemTrayIcon.ActivationReason.Context
            and not DESKTOP_SHOWS_TRAY_MENU  # there, it's open already
        ):
            if self._activate_from_tray:
                # Cocoa finishes making the accessory active after the
                # status-item callback. A popup opened during that change
                # closes as soon as its temporary window loses focus.
                QTimer.singleShot(150, self, self.show_tray_menu)
            else:
                self.show_tray_menu()

    def show_tray_menu(self) -> None:
        """Position the menu at the cursor or, for keyboard activation, the icon.
        Refresh the taskbar theme before measuring the menu."""
        at = QCursor.pos()
        icon = self.tray.geometry() if self.tray is not None else QRect()
        if icon.isValid() and not icon.contains(at):
            at = icon.center()
        screen = QGuiApplication.screenAt(at) or QGuiApplication.primaryScreen()
        menu = self.tray_menu
        self._style_tray_menu()  # before measuring: dark and light differ in size
        menu.popup(tray_menu_place(at, menu.sizeHint(), screen.availableGeometry()))

    def show_state_title(self, title: str, sample_playing: bool = False) -> None:
        """The state Home shows ("Listening", "Paused", ...): the tray's
        tooltip says it too."""
        if self.sample_playing != sample_playing:
            self.sample_playing = sample_playing
            self._show_tray_state()
        self.state_title = title
        if self.tray is not None:
            self.tray.setToolTip(self._tooltip())

    def show_hidden(self, captioning: list[str], paused_after: int | None) -> None:
        """Include apps still captioning and the hidden timeout for paused
        windows in the tray tooltip."""
        lines = []
        if captioning:
            names = QLocale().createSeparatedList(captioning)
            lines.append(self.tr("Hidden windows captioning {apps}").format(apps=names))
        if paused_after is not None:
            lines.append(
                self.tr(
                    "Hidden windows paused after %n minutes - show them to resume",
                    "",
                    paused_after,
                )
            )
        self.hidden_line = "\n".join(lines)
        if self.tray is not None:
            self.tray.setToolTip(self._tooltip())

    def _tooltip(self) -> str:
        title = f"Polyglotic - {self.state_title}" if self.state_title else "Polyglotic"
        idle = self.tr("Nothing selected to caption") if self._needs_source else ""
        # the usage line sits in the middle: the first to go when it's too long
        return fitted_tip(
            [
                title,
                idle,
                self.usage_line,
                self.hotkey_conflict_line,
                *self.hidden_line.split("\n"),
            ]
        )

    @property
    def _needs_source(self) -> bool:
        return not self.settings.value.source_chosen and not self.sample_playing

    @property
    def tray_state(self) -> TrayState:
        """As Home says it: paused if the learner paused captions;
        listening while the listening session is live and something is
        picked to caption; idle otherwise."""
        if self.pause.isChecked():
            return TrayState.PAUSED
        live = self.connection is ConnectionState.LISTENING
        if live and not self._needs_source:
            return TrayState.LISTENING
        return TrayState.IDLE

    def _show_tray_state(self) -> None:
        if self.tray is not None:
            light = self._light_taskbar()
            icon = self.tray_icons(self.tray_state, light)
            self.tray.setIcon(
                with_idle_dot(icon, theme.current_palette().WARNING)
                if self._needs_source
                else icon
            )
            self.tray.setToolTip(self._tooltip())
            self._style_tray_menu(light)

    def _style_tray_menu(self, light: bool | None = None) -> None:
        """Match the menu and submenus to the taskbar. Qt follows the app
        theme, which may differ. Refresh again just before showing the menu."""
        if light is None:
            light = self._light_taskbar()
        sheet = "" if light else DARK_TRAY_MENU
        submenus = [a.menu() for a in self.tray_menu.actions()]
        for menu in [self.tray_menu, *(m for m in submenus if isinstance(m, QMenu))]:
            if menu.styleSheet() != sheet:
                menu.setStyleSheet(sheet)

    def note_in_tray(self) -> None:
        """Explain once per PC how to quit after closing the main window."""
        if self.tray is None or self.settings.value.tray_note_shown:
            return
        title, text = self.tray_note()
        self.tray.showMessage(title, text, self.tray.icon(), 10_000)
        self.settings.update(tray_note_shown=True)

    def tray_note(self) -> tuple[str, str]:
        """The tray's one-time message (title, text), for the state the
        tray shows: captioning, paused, or neither."""
        state = self.tray_state
        if state is TrayState.LISTENING:
            title = self.tr("Polyglotic is still captioning")
        elif state is TrayState.PAUSED:
            title = self.tr("Captions are paused")
            return title, pc_mac_or_linux(
                self.tr("Use the tray icon to resume or quit."),
                self.tr("Use the menu bar icon to resume or quit."),
                # Linux: the tray is the panel's - GNOME's top bar, KDE's, Xfce's
                self.tr("Use the panel icon to resume or quit."),
            )
        else:
            title = self.tr("Polyglotic is still running")
        return title, pc_mac_or_linux(
            self.tr("Use the tray icon to quit."),
            self.tr("Use the menu bar icon to quit."),
            self.tr("Use the panel icon to quit."),
        )

    def show_window(self) -> None:
        """Raise the main window, prompting for sources if none are chosen."""
        self.window_wanted.emit(True)

    def set_minutes(self, used: float, left: float | None) -> None:
        """This month's minutes, as the server counts them."""
        self.minutes_changed.emit(used, left)

    def show_notice(self, code: str) -> None:
        """A server notice (protocol.md, `notice`): on Home for a while and
        briefly on the caption windows. A code this app doesn't know isn't
        shown."""
        text = self._notice_text(code)
        if text is None:
            return
        self._warming_up = (
            code if code in (MODELS_WARMING_UP, TRANSLATOR_WARMING_UP) else None
        )
        self._restarting = code == SERVER_RESTARTING
        self.home_notice.emit(text)
        self.caption_notice.emit(text)

    def show_feedback(self, outcome: str, just_sent: bool) -> None:
        """Show a report's outcome on Home and, when Home isn't in view, in the tray."""
        if outcome in ("waiting", "sign_in") and not just_sent:
            return
        text = {
            "sent": self.tr("Thanks - we have your report.")
            if just_sent
            else self.tr("Thanks - your earlier report reached us."),
            "refused": self.tr(
                "The server couldn't take your report. Please write to us instead."
            ),
            "waiting": self.tr(
                "Your report is saved, and will be sent when the server can be reached."
            ),
            "sign_in": self.tr(
                "Your report is saved, and will be sent once you're signed in."
            ),
        }.get(outcome)
        if text is not None:
            self._warming_up = None
            self._restarting = False
            self.home_notice.emit(text)
            if self.tray is not None and not self.banner_in_view():
                self.tray.showMessage("Polyglotic", text, self.tray.icon(), 10_000)

    def _notice_text(self, code: str) -> str | None:
        return {
            MODELS_WARMING_UP: self.tr(
                "Captioning is starting - the first captions may be slow."
            ),
            TRANSLATOR_WARMING_UP: self.tr(
                "Translation is starting - captions appear first."
            ),
            SERVER_RESTARTING: self.tr(
                "Polyglotic's server is restarting - captions resume shortly."
            ),
            # the app's own notice, not the server's: several apps talking
            # at once in Live updates
            LIVE_UPDATES_HELD_BACK: self.tr(
                "Lots of speech at once - captions update less often"
            ),
        }.get(code)

    def set_connection(
        self,
        state: ConnectionState,
        retry_in: float | None = None,
        unreachable: Unreachable | None = None,
    ) -> None:
        """The listening session's state: kept, announced, and in the tray.
        `unreachable`: why the server can't be reached, if it's known - a
        restart's said by the state line from then on, so the banner's
        notice of it goes (it said the same)."""
        moved_now = (
            state is ConnectionState.MOVED
            and self.connection is not ConnectionState.MOVED
        )
        self._note_drop(state)
        if state is not self.connection and self._failures.captioned():
            self.captions_failing.emit(False)  # the state line says what's next
        if self._restarting and (
            (state is ConnectionState.LISTENING and state is not self.connection)
            or unreachable is Unreachable.RESTARTING
        ):  # the restart is over: Home said so for two minutes
            self._restarting = False
            self.home_notice.emit("")
        self.connection, self.retry_in = state, retry_in
        self.unreachable = unreachable
        if moved_now:  # one line on the caption windows, once (Home keeps the banner)
            self.caption_notice.emit(self.tr("Listening continues on another device"))
        self.connection_changed.emit(state, retry_in)
        self._show_tray_state()

    def source_listening_opened(self) -> None:
        """A session just opened says Connecting at once: Home said
        "Stopped" - the last session's end - until the new one's first
        word."""
        if self.connection in (ConnectionState.STOPPED, ConnectionState.NOT_CONNECTED):
            self.set_connection(ConnectionState.CONNECTING)

    def _note_drop(self, state: ConnectionState) -> None:
        """Listening, then reconnecting, is a drop; listening over (any state
        but those) forgets them (core.listening.unstable)."""
        now = time.monotonic()
        reconnecting = (ConnectionState.WAITING, ConnectionState.CONNECTING)
        if self.connection is ConnectionState.LISTENING and state in reconnecting:
            self._drops.dropped(now)
            clears_at = self._drops.clears_at()
            if clears_at is not None:
                self._held.start(max(0, round((clears_at - now) * 1000)))
        elif state not in (ConnectionState.LISTENING, *reconnecting):
            self._held.stop()
            self._drops.stopped(now)
            self._stalled = False
        self._say_unstable(now)

    def _held_again(self) -> None:
        """The connection has held since its last drop: the notice comes off."""
        self._say_unstable(time.monotonic())

    @Slot(bool)
    def connection_stalled(self, stalled: bool) -> None:
        """The connection stalled, or answers flow again
        (core.listening.unstable.stalled)."""
        self._stalled = stalled
        self._say_unstable(time.monotonic())

    def _say_unstable(self, now: float) -> None:
        """`connection_unstable` when it changes: drops that add up, or a
        stall now."""
        dropping = self._drops.unstable(now)
        unstable = dropping or self._stalled
        if unstable != self._unstable:
            self._unstable = unstable
            log.info(
                'the "Connection unstable" notice %s (drops that add up: %s; stalled: %s)',
                "is on" if unstable else "is off",
                "yes" if dropping else "no",
                "yes" if self._stalled else "no",
            )
            self.connection_unstable.emit(unstable)

    @property
    def captions_are_failing(self) -> bool:
        return self._failures.failing

    @Slot()
    def caption_failed(self) -> None:
        """A finished caption failed on the server (`processing_failed`)."""
        if self._failures.failed():
            self.captions_failing.emit(True)

    def _captions_back(self, _source_id: str) -> None:
        """A caption arrived: captions failing on the server are over."""
        if self._failures.captioned():
            self.captions_failing.emit(False)

    def _follow_language_choices(self) -> None:
        """The learning tools have what the settings keep for their language
        (which words are linked) and for each other language learned;
        captions follow a change at once."""
        if self.tools is not None:
            value = self.settings.value
            self.tools.set_choices(
                value.choices_for(self.tools.language),
                {c: value.choices_for(c) for c in value.learning_languages.all},
            )

    def _captioned(self, _source_id: str) -> None:
        self._last_caption = time.monotonic()

    @Slot(object)
    def _applied(self, update: CaptionUpdate) -> None:
        """A caption update shown: a warm-up notice on Home that it shows
        is over comes off (the caption windows' went after a few seconds)."""
        if self._warming_up is not None and warm_up_over(self._warming_up, update):
            self._warming_up = None
            self.home_notice.emit("")

    # -- keeping things in step -------------------------------------------------------

    def _settings_changed(self) -> None:
        value = self.settings.value
        if (value.theme, value.window_theme) != self._look:
            self._look = (value.theme, value.window_theme)
            self._retheme()
        for action, wanted in (
            (self.caption_mic, value.caption_mic),
            (self.lock_windows, value.locked),
            (self.dictation, value.dictation),
        ):
            if action.isChecked() != wanted:
                action.setChecked(wanted)

        self._show_tray_state()

    def _follow_os_mode(self) -> None:
        """The OS's light or dark as `theme.os_mode` reads it, followed when
        it changes."""
        mode = theme.system_theme()
        if mode != self._os_mode:
            self._os_mode = mode
            self._system_theme()

    def _system_theme(self) -> None:
        """Windows switched between light and dark: followed if the
        learner chose "system"; the tray's icon follows the taskbar."""
        if self._look[1] == "system":
            self._retheme()
        self._show_tray_state()

    def _retheme(self) -> None:
        theme.apply(self._look[1], self._look[0])
        self.themed.emit()

    def _quit(self) -> None:
        self.request_quit()

    def request_quit(self, on_approval: Callable[[], None] | None = None) -> None:
        """Close after confirming pending choices using `exit()` so Qt 6 does
        not abort when a tray-kept window refuses close."""

        def finish() -> None:
            self.quitting = True
            if on_approval is not None:
                on_approval()
            app = QApplication.instance()
            if app is not None:
                app.exit(0)

        if self.before_quit is None:
            finish()
        else:
            self.before_quit(finish)

    def close(self) -> None:
        self._taskbar_check.stop()
        self._os_mode_check.stop()
        if self.tray is not None:
            self.tray.hide()
        if self.apps is not None:
            self.apps.stop()  # its thread ends; no look starts after this


__all__ = [
    "DARK_TRAY_MENU", "DESKTOP_SHOWS_TRAY_MENU", "TIP_MAX", "ConnectionState",
    "DesktopApp", "fitted_tip", "key_sequence", "tray_menu_place",
]  # fmt: skip
