"""Qt-free registry of caption-line keys and app-window key policy.

All values use the existing ``hotkeys`` and ``hotkey_scopes`` mappings. Line
commands share one switch; both groups are always local to Polyglotic windows.
"""

from collections.abc import Mapping
from enum import StrEnum

from polyglotic_desktop.core.listening.dictation_keys import DictationKey
from polyglotic_desktop.core.listening.hotkeys import HotkeyScope, Platform
from polyglotic_desktop.core.listening.window_actions import WindowAction, assignments


class LineKey(StrEnum):
    """A command operating on the current caption line."""

    SAVE = "save"
    LISTEN = "listen"
    COPY = "copy"
    EDIT = "edit"
    SHOW_IN_TRANSCRIPT = "show_in_transcript"
    PREVIOUS_SAVED = "previous_saved"
    NEXT_SAVED = "next_saved"


LINE_KEY_COUNT = len(LineKey)
"""Seven: row 53's whole set of caption-line commands under one switch. A
design count, not a judgement value (#40), so a constant, not a tunable."""

WindowKey = WindowAction
"""The canonical rebindable app-window commands from ``window_actions``."""

_LINE_DEFAULTS = {
    LineKey.SAVE: "s",
    LineKey.LISTEN: "l",
    LineKey.COPY: "ctrl+c",
    LineKey.EDIT: "e",
    LineKey.SHOW_IN_TRANSCRIPT: "t",
    LineKey.PREVIOUS_SAVED: "bracket_left",
    LineKey.NEXT_SAVED: "bracket_right",
}


def line_keys(
    chosen: Mapping[str, str], *, enabled: bool = True
) -> dict[LineKey, DictationKey | None]:
    """Resolve all seven line keys; the one switch disables the whole set."""
    if not enabled:
        return dict.fromkeys(LineKey)
    found: dict[LineKey, DictationKey | None] = {}
    for name in LineKey:
        text = chosen.get(name.value, _LINE_DEFAULTS[name])
        found[name] = None if text == "" else DictationKey.parse(text)
    return found


def line_scopes(
    chosen_keys: Mapping[LineKey, DictationKey | None],
    chosen_scopes: Mapping[str, str] | None = None,
) -> dict[LineKey, HotkeyScope]:
    """Fix every line command to app-only, ignoring stored global values."""
    del chosen_scopes
    return {name: HotkeyScope.APP for name in chosen_keys}


def window_keys(
    chosen: Mapping[str, str], platform: Platform = Platform.WINDOWS
) -> dict[WindowAction, DictationKey | None]:
    """Resolve the canonical Find, Back, and Rename window assignments."""
    return assignments(chosen, platform)


def window_scopes(
    chosen_keys: Mapping[WindowAction, DictationKey | None],
    chosen_scopes: Mapping[str, str] | None = None,
) -> dict[WindowAction, HotkeyScope]:
    """Fix every window command to app-only, ignoring stored global values."""
    del chosen_scopes
    return {name: HotkeyScope.APP for name in chosen_keys}
