"""Keep global and local shortcuts in sync with both key editors."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING

from polyglotic_desktop.core.listening.dictation_keys import DictationKey
from polyglotic_desktop.core.listening.hotkeys import DICTATE, Hotkey, HotkeyScope
from polyglotic_desktop.core.listening.hotkeys import keys as hotkey_keys
from polyglotic_desktop.core.listening.hotkeys import scopes as hotkey_scopes
from polyglotic_desktop.main.hotkeys import AppHotkeys, LocalHotkeys
from polyglotic_desktop.ui_next.dictation_key import key_words
from polyglotic_desktop.ui_next.home import own_hotkey
from polyglotic_desktop.ui_next.hotkeys_card import (
    hotkey_names as settings_hotkey_names,
)
from polyglotic_desktop.ui_next.os_words import platform

if TYPE_CHECKING:
    from PySide6.QtWidgets import QApplication

    from polyglotic_desktop.main.host import OsAdapters
    from polyglotic_desktop.main.hub import Hub
    from polyglotic_desktop.ports.system import ForegroundWatch
    from polyglotic_desktop.ui.app import DesktopApp


@dataclass(frozen=True)
class Shortcuts:
    """Input stops before dictation, the foreground watch after it."""

    stop_hotkeys: Callable[[], None]
    in_front: ForegroundWatch


def start_shortcuts(
    app: QApplication,
    desktop: DesktopApp,
    hub: Hub,
    system: OsAdapters,
    *,
    global_hotkeys: bool,
    dictation_key_box: Callable[[bool], None],
    front_changed: Callable[[], None],
) -> Shortcuts:
    settings_page = hub.settings
    hotkeys = AppHotkeys(system.hotkeys, desktop.hotkey_pressed.emit)
    local_hotkeys = LocalHotkeys(app, desktop.hotkey_pressed.emit)
    hotkeys_shown: object = None

    def follow_hotkeys() -> None:
        """The hotkeys taken as the settings say (polyglotic-hq 567, 966) - again
        when a key or scope changes - and shown where they're named: the tray's
        commands and conflict notice, Settings > Hotkeys, Home and Help."""
        nonlocal hotkeys_shown
        value = desktop.settings.value
        here = platform()
        keys = hotkey_keys(value.hotkeys, here)
        scopes = hotkey_scopes(keys, value.hotkey_scopes)
        if not global_hotkeys:
            scopes = dict.fromkeys(scopes, HotkeyScope.APP)
        dictation = (
            DictationKey.parse(value.dictation_key)
            if system.dictation and value.dictation
            else None
        )
        changed = hotkeys.follow(keys, {DICTATE: dictation}, scopes, platform=here)
        local_hotkeys.set_bindings(hotkeys.local_bound)
        shown = (
            keys,
            scopes,
            hotkeys.bound,
            hotkeys.local_bound,
            hotkeys.taken,
            hotkeys.shared,
            hotkeys.alternatives,
            hotkeys.available,
        )
        if not changed and shown == hotkeys_shown:
            return
        hotkeys_shown = shown
        desktop.set_hotkeys(keys)
        desktop.hotkeys_not_working(hotkeys.not_working(desktop.hotkeys))
        names = settings_hotkey_names()
        conflicts: dict[str, tuple[str, str, bool]] = {}
        if hotkeys.available:
            for hotkey in Hotkey:
                key = keys.get(hotkey)
                if key is None:
                    continue
                if hotkey.value in hotkeys.taken:
                    conflicts[hotkey.value] = (
                        names[hotkey.value],
                        key_words(key),
                        False,
                    )
                elif hotkey.value in hotkeys.shared:
                    conflicts[hotkey.value] = (
                        names[hotkey.value],
                        key_words(key),
                        True,
                    )
        desktop.show_hotkey_conflicts(conflicts)
        settings_page.show_hotkeys(
            {h.value: str(k) if k else "" for h, k in keys.items()},
            hotkeys.taken,
            scopes={h.value: s.value for h, s in scopes.items()},
            shared=hotkeys.shared,
            alternatives=hotkeys.alternatives,
            unavailable=not hotkeys.available,
        )
        # Help names Ctrl+Alt+L, P and H only while they're those and work (400)
        hub.help.show_hotkeys(
            [
                letter
                for letter, hotkey in (
                    ("L", Hotkey.LOCK),
                    ("P", Hotkey.PAUSE),
                    ("H", Hotkey.HIDE),
                )
                if own_hotkey(desktop.hotkeys[hotkey.value], letter)
            ]
        )

    def key_box(listening: bool) -> None:
        """A key box in Settings listens - a hotkey's or dictation's: every
        key the app holds lets keys through meanwhile, so the box gets the
        one pressed (and says whose it is) instead of its action running."""
        hotkeys.box_listening = listening
        follow_hotkeys()
        dictation_key_box(listening)

    def hotkey_wanted(name: str, key: str) -> None:
        # Changing or clearing a key resets its scope to the new key's default.
        updated_scopes = {
            k: v for k, v in desktop.settings.value.hotkey_scopes.items() if k != name
        }
        desktop.settings.update(
            hotkeys={**desktop.settings.value.hotkeys, name: key},
            hotkey_scopes=updated_scopes,
        )

    def hotkey_scope_wanted(name: str, scope: str) -> None:
        desktop.settings.update(
            hotkey_scopes={**desktop.settings.value.hotkey_scopes, name: scope}
        )

    settings_page.hotkey_wanted.connect(hotkey_wanted)
    settings_page.hotkey_scope_wanted.connect(hotkey_scope_wanted)
    settings_page.hotkeys_reset.connect(
        lambda: desktop.settings.update(
            hotkeys={},
            hotkey_scopes={},
            window_keys={},
            line_keys={},
            line_keys_on=True,
        )
    )
    settings_page.hotkey_listening.connect(key_box)
    settings_page.dictation_key_listening.connect(key_box)
    desktop.settings.changed.connect(follow_hotkeys)
    follow_hotkeys()
    # a game that is itself always on top comes to the front: the caption
    # windows go back above it (on the interface's thread)
    in_front = system.foreground_watch(front_changed)

    in_front.start()

    def stop_hotkeys() -> None:
        desktop.settings.changed.disconnect(follow_hotkeys)
        settings_page.hotkey_listening.disconnect(key_box)
        settings_page.dictation_key_listening.disconnect(key_box)
        local_hotkeys.set_bindings({})
        hotkeys.stop()

    return Shortcuts(stop_hotkeys, in_front)
