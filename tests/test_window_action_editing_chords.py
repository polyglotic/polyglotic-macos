"""A window shortcut saved as a text field's own edit gives way to the field
in every form `EDITING_CHORDS` names - the Shift forms and the Mac's Cmd
(kept as "win") forms as well as plain Ctrl - and a chord that isn't an
edit still acts while editing (1957; desk 1801-2's note 1 on #1558, 1850
M9). Through the module's entry: `assignments` -> `resolve`."""

import pytest

from polyglotic_desktop.core.listening.dictation_keys import DictationKey
from polyglotic_desktop.core.listening.hotkeys import Platform
from polyglotic_desktop.core.listening.window_actions import (
    WindowAction,
    assignments,
    resolve,
)

SHIFT_FORMS = (
    "ctrl+shift+z",  # redo
    "ctrl+shift+left",  # select a word back
    "ctrl+shift+home",  # select to the start
    "ctrl+shift+end",  # select to the end
)
"""Ctrl editing chords with Shift held: a text field's on Windows and Linux."""

COMMAND_FORMS = (
    "win+v",  # paste
    "win+z",  # undo
    "win+a",  # select all
    "win+backspace",  # delete to the line's start
    "shift+win+z",  # redo (modifiers in their written order: ctrl, alt, shift, win)
)
"""The Mac's Cmd editing chords (Cmd is kept as "win")."""

NOT_EDITING = (
    "ctrl+shift+f",  # Shift with a key no text field edits with
    "shift+win+f",  # the same with Cmd
    "ctrl+alt+z",  # Alt makes it no field's own chord
)
"""Chords holding Ctrl or Cmd that no text field uses: still the window's."""


def find_saved_as(
    chord: str, platform: Platform
) -> tuple[DictationKey, dict[WindowAction, DictationKey | None]]:
    """The chord pressed, and Find saved as it on `platform`."""
    pressed = DictationKey.parse(chord)
    assert pressed is not None, chord
    return pressed, assignments({"find": chord}, platform)


def assert_gives_way_only_while_editing(chord: str, platform: Platform) -> None:
    pressed, saved = find_saved_as(chord, platform)
    while_editing = resolve(pressed, saved, eligible_window=True, editing=True)
    elsewhere = resolve(pressed, saved, eligible_window=True, editing=False)
    assert while_editing is None, (chord, platform)
    assert elsewhere is WindowAction.FIND, (chord, platform)


@pytest.mark.parametrize("platform", [Platform.WINDOWS, Platform.LINUX])
@pytest.mark.parametrize("chord", SHIFT_FORMS)
def test_shift_forms_of_editing_chords_give_way_to_a_text_field(
    chord: str, platform: Platform
) -> None:
    assert_gives_way_only_while_editing(chord, platform)


@pytest.mark.parametrize("chord", COMMAND_FORMS)
def test_command_forms_on_a_mac_give_way_to_a_text_field(chord: str) -> None:
    assert_gives_way_only_while_editing(chord, Platform.MAC)


@pytest.mark.parametrize("chord", NOT_EDITING)
def test_a_chord_that_is_not_an_editing_chord_still_acts_while_editing(
    chord: str,
) -> None:
    pressed, saved = find_saved_as(chord, Platform.WINDOWS)
    assert (
        resolve(pressed, saved, eligible_window=True, editing=True) is WindowAction.FIND
    ), chord


ALL_PLATFORMS = (Platform.WINDOWS, Platform.LINUX, Platform.MAC)

INSERT_AND_ALT_BACKSPACE = (
    "shift+insert",  # paste
    "ctrl+insert",  # copy
    "alt+backspace",  # Windows' edit-control undo; a Mac's Option word delete
)
"""Editing chords on every platform that hold no Ctrl or Cmd with a letter."""

MAC_OPTION_AND_CMD_ARROWS = (
    "alt+left",  # Option: a word back
    "alt+right",  # a word on
    "alt+up",  # to the paragraph's start
    "alt+down",  # to the paragraph's end
    "alt+shift+left",  # select a word back (written order: ctrl, alt, shift, win)
    "win+up",  # Cmd: to the text's start
    "win+down",  # to the text's end
    "shift+win+down",  # select to the end
)
"""The Mac's Option and Cmd arrows: macOS's standard word and line moves."""

CTRL_UP_AND_DOWN = ("ctrl+up", "ctrl+down", "ctrl+shift+up")
"""Ctrl with Up and Down: a paragraph move in Windows and Linux text fields."""


def assert_gives_way_on(chord: str, platform: Platform) -> None:
    """As `assert_gives_way_only_while_editing`, telling `resolve` the platform."""
    pressed, saved = find_saved_as(chord, platform)
    while_editing = resolve(
        pressed, saved, eligible_window=True, editing=True, platform=platform
    )
    elsewhere = resolve(
        pressed, saved, eligible_window=True, editing=False, platform=platform
    )
    assert while_editing is None, (chord, platform)
    assert elsewhere is WindowAction.FIND, (chord, platform)


@pytest.mark.parametrize("platform", ALL_PLATFORMS)
@pytest.mark.parametrize("chord", INSERT_AND_ALT_BACKSPACE)
def test_insert_and_alt_backspace_chords_give_way_to_a_text_field(
    chord: str, platform: Platform
) -> None:
    assert_gives_way_on(chord, platform)


@pytest.mark.parametrize("chord", MAC_OPTION_AND_CMD_ARROWS)
def test_option_and_cmd_arrows_on_a_mac_give_way_to_a_text_field(chord: str) -> None:
    assert_gives_way_on(chord, Platform.MAC)


@pytest.mark.parametrize("platform", [Platform.WINDOWS, Platform.LINUX])
def test_alt_left_still_goes_back_in_a_text_field_on_windows_and_linux(
    platform: Platform,
) -> None:
    pressed = DictationKey.parse("alt+left")
    assert pressed is not None
    saved = assignments({"back": "alt+left"}, platform)
    assert (
        resolve(pressed, saved, eligible_window=True, editing=True, platform=platform)
        is WindowAction.BACK
    ), platform


@pytest.mark.parametrize("platform", [Platform.WINDOWS, Platform.LINUX])
@pytest.mark.parametrize("chord", CTRL_UP_AND_DOWN)
def test_ctrl_arrows_up_and_down_give_way_on_windows_and_linux(
    chord: str, platform: Platform
) -> None:
    assert_gives_way_on(chord, platform)
