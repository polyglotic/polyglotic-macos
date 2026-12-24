"""Hotkey handling and persistence."""

import json
from datetime import datetime
from pathlib import Path

import pytest

from polyglotic_desktop.adapters.json_settings import JsonSettingsStore
from polyglotic_desktop.core.listening.captions import Clause, Language
from polyglotic_desktop.core.listening.dictation_keys import (
    KEYS,
    MEDIA_KEYS,
    PUNCTUATION,
    DictationKey,
    Refusal,
)
from polyglotic_desktop.core.listening.history import (
    Caption,
    copied_text,
    newest_finished,
)
from polyglotic_desktop.core.listening.hotkeys import (
    ALTERNATIVE_COUNT,
    DICTATE,
    ORDER,
    Hotkey,
    HotkeyScope,
    Platform,
    candidate_alternatives,
    clashes,
    default_scope,
    defaults,
    find_free_alternatives,
    holder,
    is_typing_key,
    keys,
    refusal,
    scopes,
)
from polyglotic_desktop.core.listening.sources import SourceId
from polyglotic_desktop.core.listening.timing import CaptionId
from polyglotic_desktop.core.listening.window_actions import WindowAction
from polyglotic_desktop.core.listening.window_actions import (
    assignments as window_action_assignments,
)
from polyglotic_desktop.core.listening.window_actions import defaults as window_defaults
from polyglotic_desktop.core.listening.window_actions import (
    resolve as resolve_window_action,
)
from polyglotic_desktop.ui.settings import AppSettings, Settings


def key(text: str) -> DictationKey:
    found = DictationKey.parse(text)
    assert found is not None
    return found


def test_lock_pause_hide_record_and_back_to_live_have_keys_and_the_rest_none() -> None:
    """Ctrl+Alt+L, P, H and R default to Everywhere; Space defaults to In
    Polyglotic's windows for Back to live; the learner can bind any key to any."""
    found = {h.value: str(k) if k else None for h, k in defaults().items()}
    assert found == {
        "lock": "ctrl+alt+l",
        "pause": "ctrl+alt+p",
        "hide": "ctrl+alt+h",
        "live": "space",
        "copy": None,
        "bigger": None,
        "smaller": None,
        "bar": None,
        "record": "ctrl+alt+r",
    }
    for hotkey, each in defaults().items():
        assert each is None or refusal(each, hotkey=hotkey) is None
    assert refusal(key("space"), hotkey=Hotkey.HIDE) is None
    resolved_scopes = scopes(defaults())
    assert resolved_scopes[Hotkey.LOCK] is HotkeyScope.EVERYWHERE
    assert resolved_scopes[Hotkey.PAUSE] is HotkeyScope.EVERYWHERE
    assert resolved_scopes[Hotkey.HIDE] is HotkeyScope.EVERYWHERE
    assert resolved_scopes[Hotkey.RECORD] is HotkeyScope.EVERYWHERE
    assert resolved_scopes[Hotkey.LIVE] is HotkeyScope.APP


def test_on_a_mac_they_re_control_command() -> None:
    """⌃⌘ and the letter, kept in Qt's names."""
    assert str(defaults(Platform.MAC)[Hotkey.LIVE]) == "space"
    assert str(keys({}, Platform.MAC)[Hotkey.LOCK]) == "ctrl+win+l"
    assert str(defaults(Platform.MAC)[Hotkey.RECORD]) == "ctrl+win+r"


def test_on_linux_they_re_ctrl_alt_shift() -> None:
    """Ctrl+Alt+L locks the screen on Cinnamon, MATE and Xfce: Linux's own
    are Ctrl+Alt+Shift and the letter -
    none of them a key the app refuses."""
    found = {k.value: str(v) for k, v in defaults(Platform.LINUX).items() if v}
    assert found == {
        "lock": "ctrl+alt+shift+l",
        "pause": "ctrl+alt+shift+p",
        "hide": "ctrl+alt+shift+h",
        "record": "ctrl+alt+shift+e",
        "live": "space",
    }
    for hotkey, each in defaults(Platform.LINUX).items():
        assert each is None or refusal(each, hotkey=hotkey) is None
    assert str(keys({}, Platform.LINUX)[Hotkey.LOCK]) == "ctrl+alt+shift+l"


def test_the_learner_s_keys_cleared_ones_and_ones_read_wrong() -> None:
    found = keys({"live": "f9", "lock": "", "pause": "nonsense", "else": "f8"})
    assert found[Hotkey.LIVE] == key("f9")
    assert found[Hotkey.LOCK] is None  # cleared: does nothing
    assert found[Hotkey.PAUSE] == key("ctrl+alt+p")  # unreadable: its default
    assert found[Hotkey.COPY] is None
    assert list(found) == list(ORDER)


def test_window_actions_are_editable_and_never_register_globally() -> None:
    """Editable commands remain an in-window, text-safe contract."""
    rebound = window_action_assignments(
        {"find": "ctrl+g", "back": "ctrl+left", "rename": "r"}
    )

    # The former defaults cease to act after assignment.
    for old in ("ctrl+f", "alt+left", "f2"):
        assert resolve_window_action(key(old), rebound, eligible_window=True) is None

    assert (
        resolve_window_action(key("ctrl+g"), rebound, eligible_window=True)
        is WindowAction.FIND
    )
    assert (
        resolve_window_action(key("ctrl+left"), rebound, eligible_window=True)
        is WindowAction.BACK
    )
    assert (
        resolve_window_action(key("r"), rebound, eligible_window=True)
        is WindowAction.RENAME
    )
    assert resolve_window_action(key("ctrl+g"), rebound, eligible_window=False) is None

    # A bare editable binding types normally while an editor owns the focus.
    assert (
        resolve_window_action(key("r"), rebound, eligible_window=True, editing=True)
        is None
    )
    assert (
        resolve_window_action(
            key("ctrl+g"), rebound, eligible_window=True, editing=True
        )
        is WindowAction.FIND
    )

    # The settings-to-registration boundary accepts only global Hotkey IDs.
    planted = AppSettings.from_stored(
        {
            "hotkeys": {
                action.value: str(binding) for action, binding in rebound.items()
            },
            "hotkey_scopes": {
                action.value: HotkeyScope.EVERYWHERE.value for action in WindowAction
            },
        }
    )
    registered = keys(planted.hotkeys)
    registered_scopes = scopes(registered, planted.hotkey_scopes)
    global_names = {
        action.value
        for action, binding in registered.items()
        if binding is not None and registered_scopes[action] is HotkeyScope.EVERYWHERE
    }
    assert not global_names.intersection(action.value for action in WindowAction)


@pytest.mark.parametrize(
    "chord", ["ctrl+v", "ctrl+z", "ctrl+a", "ctrl+backspace", "ctrl+left"]
)
def test_a_saved_editing_chord_never_takes_the_key_from_a_text_field(
    chord: str,
) -> None:
    saved = window_action_assignments({"find": chord})

    assert (
        resolve_window_action(key(chord), saved, eligible_window=True, editing=True)
        is None
    )
    assert (
        resolve_window_action(key(chord), saved, eligible_window=True)
        is WindowAction.FIND
    )


def test_default_window_keys_still_work_while_editing() -> None:
    assigned = window_action_assignments({})

    for pressed, action in (
        ("ctrl+f", WindowAction.FIND),
        ("alt+left", WindowAction.BACK),
        ("f2", WindowAction.RENAME),
    ):
        assert (
            resolve_window_action(
                key(pressed), assigned, eligible_window=True, editing=True
            )
            is action
        )


def test_macos_back_uses_command_left_bracket_and_option_left_edits() -> None:
    mac = window_action_assignments({}, Platform.MAC)

    assert (
        resolve_window_action(
            key("win+bracket_left"), mac, eligible_window=True, editing=True
        )
        is WindowAction.BACK
    )
    assert (
        resolve_window_action(key("alt+left"), mac, eligible_window=True, editing=True)
        is None
    )
    for platform in (Platform.WINDOWS, Platform.LINUX):
        assigned = window_action_assignments({}, platform)
        assert (
            resolve_window_action(key("alt+left"), assigned, eligible_window=True)
            is WindowAction.BACK
        )


@pytest.mark.parametrize(
    "kept",
    [
        "a",
        "z",
        "0",
        "9",
        "space",
        "enter",
        "tab",
        "backspace",
        "delete",
        "left",
        "right",
        "up",
        "down",
        "home",
        "end",
        "page_up",
        "page_down",
        "f1",
        "f9",
        "f12",
        "f24",
        "pause",
        "insert",
        "scroll_lock",
        "print_screen",
        "menu",
        "escape",
        "ctrl+c",
        "alt+j",
        "shift+a",
        "ctrl+shift+f2",
        *PUNCTUATION,
        *MEDIA_KEYS,
    ],
)
def test_every_non_modifier_key_is_valid(kept: str) -> None:
    """Every key alone or with modifiers is accepted as a hotkey."""
    parsed = key(kept)
    assert refusal(parsed) is None
    assert str(parsed) == kept


def test_every_key_in_keys_parses_and_only_modifiers_alone_or_dupes_are_refused() -> (
    None
):
    for name in KEYS:
        assert refusal(key(name)) is None
    assert refusal(key("right_ctrl")) is Refusal.HELD_ALONE
    assert refusal(key("ctrl+win")) is Refusal.HELD_ALONE
    assert refusal(key("ctrl+alt+j"), [key("ctrl+alt+j")]) is Refusal.APP_HOTKEY


def test_typing_keys_default_to_app_and_combinations_or_non_typing_to_everywhere() -> (
    None
):
    for typing in (
        "a",
        "7",
        "space",
        "enter",
        "tab",
        "backspace",
        "left",
        "comma",
        "slash",
        "shift+a",
    ):
        parsed = key(typing)
        assert is_typing_key(parsed), typing
        assert default_scope(parsed) is HotkeyScope.APP, typing
    for global_key in (
        "f9",
        "f12",
        "pause",
        "insert",
        "media_play",
        "volume_up",
        "ctrl+c",
        "ctrl+alt+l",
        "alt+j",
        "shift+f9",
    ):
        parsed = key(global_key)
        assert not is_typing_key(parsed), global_key
        assert default_scope(parsed) is HotkeyScope.EVERYWHERE, global_key


def test_scopes_respect_saved_choice_and_fall_back_to_default() -> None:
    chosen = keys({"copy": "space", "bigger": "f9", "hide": ""})
    resolved = scopes(
        chosen, {"copy": "everywhere", "bigger": "app", "lock": "invalid"}
    )
    assert resolved[Hotkey.COPY] is HotkeyScope.EVERYWHERE
    assert resolved[Hotkey.BIGGER] is HotkeyScope.APP
    assert resolved[Hotkey.LOCK] is HotkeyScope.EVERYWHERE  # invalid -> default
    assert resolved[Hotkey.LIVE] is HotkeyScope.APP  # Space default
    assert resolved[Hotkey.HIDE] is HotkeyScope.EVERYWHERE  # unset


def test_whose_key_it_is() -> None:
    taken = {"lock": key("ctrl+alt+l"), DICTATE: key("right_ctrl"), "copy": None}
    assert holder(key("ctrl+alt+l"), taken) == "lock"
    assert holder(key("ctrl+alt+l"), taken, but="lock") is None
    assert holder(key("right_ctrl"), taken) == DICTATE
    assert holder(key("f9"), taken) is None


def test_two_sharing_a_key_the_first_keeps_it() -> None:
    """A file edited by hand, or dictation's key made a hotkey's: the first
    in order keeps it, the others are named as not working."""
    shared = clashes(
        {
            DICTATE: key("insert"),
            "lock": key("insert"),
            "pause": key("ctrl+alt+p"),
            "live": key("ctrl+alt+p"),
            "copy": None,
            "preset": None,
        }
    )
    assert shared == {"lock": DICTATE, "live": "pause"}


def test_candidate_and_find_free_alternatives_skip_busy_and_app_keys() -> None:
    current = key("ctrl+alt+p")
    used = {key("ctrl+alt+l"), key("ctrl+alt+h"), key("ctrl+alt+shift+p")}
    candidates = candidate_alternatives(Hotkey.PAUSE, current, used, Platform.WINDOWS)
    assert current not in candidates
    assert all(c not in used for c in candidates)
    assert all(not is_typing_key(c) for c in candidates)
    busy = {str(candidates[0])}
    tested: list[str] = []

    def can_take(text: str) -> bool:
        tested.append(text)
        return text not in busy

    found = find_free_alternatives(candidates, can_take)
    assert len(found) == ALTERNATIVE_COUNT.value == 2
    assert found == [candidates[1], candidates[2]]
    assert tested == [str(candidates[0]), str(candidates[1]), str(candidates[2])]


def test_the_settings_keep_hotkeys_and_scopes_and_refuse_a_file_edited_wrong() -> None:
    kept = AppSettings.from_stored(
        {
            "hotkeys": {"live": "f9", "copy": "space", "hide": ""},
            "hotkey_scopes": {"copy": "everywhere", "live": "app"},
        }
    )
    assert kept.hotkeys == {"live": "f9", "copy": "space", "hide": ""}
    assert kept.hotkey_scopes == {"copy": "everywhere", "live": "app"}
    for wrong in (
        {"live": "right_ctrl"},  # a modifier alone
        {"jump": "f9"},  # no such hotkey
        {"live": "not_a_key"},
        {"live": 9},
        ["live", "f9"],
    ):
        assert AppSettings.from_stored({"hotkeys": wrong}).hotkeys == {}
    for wrong_scope in (
        {"live": "global"},
        {"jump": "app"},
        {"live": 1},
        ["app"],
    ):
        assert (
            AppSettings.from_stored({"hotkey_scopes": wrong_scope}).hotkey_scopes == {}
        )
    assert AppSettings().hotkeys == {}
    assert AppSettings().hotkey_scopes == {}
    # `to_stored` keeps only 0.1.12-valid entries in `hotkeys` and puts
    # newer bindings in `hotkeys_v2`; malformed `hotkeys_v2` leaves valid
    # `hotkeys` intact.
    stored = kept.to_stored()
    assert stored["hotkeys"] == {"live": "f9", "hide": ""}
    assert stored["hotkeys_v2"] == {"copy": "space"}
    assert AppSettings.from_stored(stored) == kept
    assert AppSettings.from_stored(
        {"hotkeys": {"live": "f9"}, "hotkeys_v2": {"copy": "right_ctrl"}}
    ).hotkeys == {"live": "f9"}


def caption(n: int, original: str, live: bool = False, **translations: str) -> Caption:
    now = datetime(2026, 11, 20, 22, 0)
    clause = Clause(
        original, {Language(code): text for code, text in translations.items()}
    )
    return Caption(
        key=n,
        caption_id=CaptionId(f"c{n}"),
        source_id=SourceId("app-1"),
        by_you=False,
        live=live,
        clauses=(clause,),
        language=Language("zh"),
        languages_heard=(Language("zh"),),
        started_at=now,
        updated_at=now,
    )


def test_the_newest_finished_caption_is_copied_with_its_translation() -> None:
    """Copy the newest caption: a live one still being spoken isn't
    it; what was said, then the translation, a line each."""
    older = caption(1, "你好", en="Hello")
    newest = caption(2, "明天见", en="See you tomorrow")
    speaking = caption(3, "我们", live=True)
    assert newest_finished((older, newest, speaking)) == newest
    assert newest_finished((speaking,)) is None
    assert copied_text(newest) == "明天见\nSee you tomorrow"
    assert copied_text(caption(4, "好的")) == "好的"


def test_p_and_o_are_window_actions_and_never_global_hotkeys() -> None:
    assert {"side_panel", "open"}.isdisjoint(hotkey.value for hotkey in Hotkey)
    assert {"side_panel", "open"}.isdisjoint(hotkey.value for hotkey in ORDER)
    for platform in Platform:
        found = window_defaults(platform)
        assert found[WindowAction.SIDE_PANEL] == DictationKey.parse("p")
        assert found[WindowAction.OPEN] == DictationKey.parse("o")
        assert "side_panel" not in {h.value for h in keys({}, platform)}
        # a P kept under `hotkeys` by a hand-edited file is no hotkey either
        assert set(keys({"side_panel": "p"}, platform)) == set(Hotkey)


def test_a_saved_p_key_and_a_cleared_o_key_reopen_from_a_fresh_load(
    tmp_path: Path,
) -> None:
    path = tmp_path / "settings.json"
    store = JsonSettingsStore(path)
    try:
        Settings(store).update(window_keys={"side_panel": "f9", "open": ""})
    finally:
        store.close()

    on_disk = json.loads(path.read_text(encoding="utf-8"))
    assert on_disk["window_keys"] == {"side_panel": "f9", "open": ""}
    assert {"side_panel", "open"}.isdisjoint(on_disk["hotkeys"])
    assert {"side_panel", "open"}.isdisjoint(on_disk["hotkeys_v2"])

    fresh = JsonSettingsStore(path)
    try:
        reopened = Settings(fresh).value
    finally:
        fresh.close()
    assert reopened.window_keys == {"side_panel": "f9", "open": ""}
    found = window_action_assignments(reopened.window_keys)
    assert found[WindowAction.SIDE_PANEL] == key("f9")
    assert found[WindowAction.OPEN] is None
    assert found[WindowAction.FIND] == key("ctrl+f")  # not set: its default


def test_one_bad_window_key_loses_only_itself() -> None:
    read = AppSettings.from_stored(
        {
            "window_keys": {
                "find": "f9",
                "back": "",
                "side_panel": "right_ctrl",  # a modifier alone
                "open": "not_a_key",
                "rename": 9,
                "jump": "f8",  # no such window action
            },
            "line_keys": {"save": "f7", "copy": "shift", "skip": "k"},
        }
    )
    assert read.window_keys == {"find": "f9", "back": ""}
    assert read.line_keys == {"save": "f7"}
    found = window_action_assignments(read.window_keys)
    assert found[WindowAction.FIND] == key("f9")
    assert found[WindowAction.BACK] is None
    assert found[WindowAction.SIDE_PANEL] == key("p")  # its default again
    assert found[WindowAction.OPEN] == key("o")
    for not_a_map in (["find", "f9"], "f9", None):
        assert AppSettings.from_stored({"window_keys": not_a_map}).window_keys == {}
    # unlike the hotkeys' map, which 0.1.x reads the same way
    assert (
        AppSettings.from_stored({"hotkeys": {"live": "f9", "jump": "f8"}}).hotkeys == {}
    )


def test_record_hotkey_serializes_to_v3_and_scopes_v2_for_rollback() -> None:
    """Saving record keeps its key in hotkeys_v3 and scope in hotkey_scopes_v2 so older releases preserve both."""
    stored = AppSettings(
        hotkeys={"lock": "ctrl+alt+l", "copy": "space", "record": "r"},
        hotkey_scopes={"lock": "app", "record": "app"},
    ).to_stored()
    assert stored["hotkeys"] == {"lock": "ctrl+alt+l"}
    assert stored["hotkeys_v2"] == {"copy": "space"}
    assert stored["hotkeys_v3"] == {"record": "r"}
    assert stored["hotkey_scopes"] == {"lock": "app"}
    assert "record" not in stored["hotkey_scopes"]
    assert stored["hotkey_scopes_v2"] == {"record": "app"}
    restored = AppSettings.from_stored(stored)
    assert restored.hotkeys == {"lock": "ctrl+alt+l", "copy": "space", "record": "r"}
    assert restored.hotkey_scopes == {"lock": "app", "record": "app"}
    resolved_keys = keys(restored.hotkeys)
    assert str(resolved_keys[Hotkey.RECORD]) == "r"
    assert scopes(resolved_keys)[Hotkey.RECORD] is HotkeyScope.APP
    # Clearing record also stays out of legacy hotkeys and hotkeys_v2.
    cleared = AppSettings(hotkeys={"record": ""}).to_stored()
    assert "record" not in cleared["hotkeys"]  # type: ignore[operator]
    assert "record" not in cleared["hotkeys_v2"]  # type: ignore[operator]
    assert cleared["hotkeys_v3"] == {"record": ""}
    assert keys(AppSettings.from_stored(cleared).hotkeys)[Hotkey.RECORD] is None
    # Malformed hotkeys_v3 / hotkey_scopes_v2 leave valid legacy and v2 maps intact.
    bad_v3 = AppSettings.from_stored(
        {
            "hotkeys": {"lock": "ctrl+alt+l"},
            "hotkeys_v2": {"copy": "space"},
            "hotkeys_v3": {"record": "right_ctrl"},
            "hotkey_scopes": {"lock": "app"},
            "hotkey_scopes_v2": {"record": "bogus"},
        }
    )
    assert bad_v3.hotkeys == {"lock": "ctrl+alt+l", "copy": "space"}
    assert bad_v3.hotkey_scopes == {"lock": "app"}
