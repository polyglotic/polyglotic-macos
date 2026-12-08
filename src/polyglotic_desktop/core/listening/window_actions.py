"""Editable shortcuts which only act inside Polyglotic windows.

These are deliberately separate from :mod:`hotkeys`: a window action is never
offered to an operating-system global-hotkey adapter, even if persisted input
or a future caller mistakenly describes its scope as ``EVERYWHERE``.
"""

from collections.abc import Mapping
from enum import StrEnum

from polyglotic_desktop.core.listening.dictation_keys import DictationKey, Modifier
from polyglotic_desktop.core.listening.hotkeys import Platform, is_typing_key


class WindowAction(StrEnum):
    """Stable IDs already used by the owning window controls."""

    FIND = "find"
    BACK = "back"
    RENAME = "rename"
    SIDE_PANEL = "side_panel"
    """Open or close the side panel (P). 1801: a window action, never a
    global hotkey, so 0.1.x's `hotkeys` map never meets its name."""
    OPEN = "open"
    """Open the current item in Polyglotic (O); a window action like P."""


ORDER = tuple(WindowAction)

_DEFAULT_TEXT = {
    WindowAction.FIND: "ctrl+f",
    WindowAction.RENAME: "f2",
    WindowAction.SIDE_PANEL: "p",
    WindowAction.OPEN: "o",
}

_BACK_TEXT = {
    Platform.WINDOWS: "alt+left",
    Platform.MAC: "win+bracket_left",
    Platform.LINUX: "alt+left",
}

_EDITING_CHORD_KEYS = (
    "v",
    "c",
    "x",
    "z",
    "y",
    "a",
    "backspace",
    "delete",
    "left",
    "right",
    "up",
    "down",
    "home",
    "end",
)

EDITING_CHORDS = frozenset(
    DictationKey(frozenset({held, *shift}), name)
    for held in (Modifier.CTRL, Modifier.WIN)
    for shift in ((), (Modifier.SHIFT,))
    for name in _EDITING_CHORD_KEYS
) | frozenset(
    DictationKey(frozenset({held, *shift}), name)
    for held, name in (
        (Modifier.SHIFT, "insert"),  # paste
        (Modifier.CTRL, "insert"),  # copy
        (Modifier.ALT, "backspace"),  # Windows' edit undo; a Mac's word delete
    )
    for shift in ((), (Modifier.SHIFT,))
)
"""Ctrl (Cmd on a Mac, kept as "win") with V, C, X, Z, Y, A, Backspace,
Delete, Left, Right, Up, Down, Home or End, and their Shift forms; and
Shift+Insert, Ctrl+Insert and Alt+Backspace (with Shift as well): a text
field's own paste, copy, cut, undo, redo, select-all and word, line or
paragraph moves, on every platform. 1801-1 (the 0.2.0 review, 1850 M9): a
window shortcut saved as one of these gives way while a text field has the
focus, so the field's edit is never swallowed; outside a text field the
shortcut still acts. Fixed by the platforms' text fields, not a learner's
setting. 1976 (review 1946 F3) added Insert, Alt+Backspace, Up and Down."""

MAC_OPTION_ARROWS = frozenset(
    DictationKey(frozenset({Modifier.ALT, *shift}), name)
    for shift in ((), (Modifier.SHIFT,))
    for name in ("left", "right", "up", "down")
)
"""Option (kept as "alt") with an arrow, and its Shift form: macOS's word and
paragraph moves, so a text field's on a Mac only. On Windows and Linux
Alt+Left is Back's default (`_BACK_TEXT`) and no text field edits with it,
so there it still acts (1976; Claude's ruling of 2026-12-05)."""

_EDITING_ON = {
    Platform.WINDOWS: EDITING_CHORDS,
    Platform.LINUX: EDITING_CHORDS,
    Platform.MAC: EDITING_CHORDS | MAC_OPTION_ARROWS,
}
"""Each platform's text fields' own chords."""


def defaults(
    platform: Platform = Platform.WINDOWS,
) -> dict[WindowAction, DictationKey]:
    """The existing window shortcuts for ``platform``."""
    found: dict[WindowAction, DictationKey] = {}
    for action in ORDER:
        text = (
            _BACK_TEXT[platform]
            if action is WindowAction.BACK
            else _DEFAULT_TEXT[action]
        )
        key = DictationKey.parse(text)
        assert key is not None
        found[action] = key
    return found


def assignments(
    chosen: Mapping[str, str], platform: Platform = Platform.WINDOWS
) -> dict[WindowAction, DictationKey | None]:
    """Resolve saved edits by action ID; ``""`` clears an assignment.

    Unreadable values retain the default, matching the existing hotkey
    assignment contract. Duplicate keys are resolved at press time in
    ``ORDER`` so the first action owns the chord.
    """
    found: dict[WindowAction, DictationKey | None] = dict(defaults(platform))
    for action in ORDER:
        if action.value not in chosen:
            continue
        text = chosen[action.value]
        if text == "":
            found[action] = None
        elif (key := DictationKey.parse(text)) is not None:
            found[action] = key
    return found


def resolve(
    pressed: DictationKey,
    assigned: Mapping[WindowAction, DictationKey | None],
    *,
    eligible_window: bool,
    editing: bool = False,
    platform: Platform = Platform.WINDOWS,
) -> WindowAction | None:
    """Return the action for a press, only in an eligible app window.

    A typing key, or a text field's own editing chord on ``platform``
    (`EDITING_CHORDS`, and on a Mac `MAC_OPTION_ARROWS` too), remains the
    field's while an editable control has focus. Other modified commands and
    non-typing keys remain available there.
    """
    if not eligible_window or (
        editing and (is_typing_key(pressed) or pressed in _EDITING_ON[platform])
    ):
        return None
    return next((action for action in ORDER if assigned.get(action) == pressed), None)
