"""The shared, Qt-free key registry for line and window commands (U06)."""

import json
from pathlib import Path

import pytest

from polyglotic_desktop.adapters.json_settings import JsonSettingsStore
from polyglotic_desktop.core.listening.dictation_keys import DictationKey
from polyglotic_desktop.core.listening.hotkeys import (
    Hotkey,
    HotkeyScope,
    Platform,
    clashes,
    defaults,
    keys,
)
from polyglotic_desktop.core.listening.line_keys import (
    LINE_KEY_COUNT,
    LineKey,
    WindowKey,
    line_keys,
    line_scopes,
    window_keys,
    window_scopes,
)
from polyglotic_desktop.ui.settings import Settings


def key(text: str) -> DictationKey:
    found = DictationKey.parse(text)
    assert found is not None
    return found


@pytest.mark.row(53)
def test_seven_line_keys_share_one_switch_and_off_disables_all_seven() -> None:
    """Plant: leave `]` outside the switch."""
    assert LINE_KEY_COUNT == 7
    assert set(line_keys({})) == set(LineKey)
    assert all(line_keys({}).values())
    assert line_keys({}, enabled=False) == dict.fromkeys(LineKey)


@pytest.mark.row(53)
def test_line_key_scope_is_in_polyglotics_windows_and_cannot_be_changed() -> None:
    """Plant: allow Everywhere."""
    chosen = line_keys({})
    assert set(line_scopes(chosen, {"save": "everywhere"}).values()) == {
        HotkeyScope.APP
    }


@pytest.mark.row(54)
def test_find_back_rename_can_be_rebound_but_never_to_everywhere() -> None:
    """Plant: ignore the chosen platform; or accept Everywhere for Rename."""
    expected = {
        Platform.MAC: ("ctrl+f", "win+bracket_left", "f2", "p", "o"),
        Platform.WINDOWS: ("ctrl+f", "alt+left", "f2", "p", "o"),
        Platform.LINUX: ("ctrl+f", "alt+left", "f2", "p", "o"),
    }
    for platform, texts in expected.items():
        assert (
            tuple(str(value) for value in window_keys({}, platform).values()) == texts
        )

    assert key("alt+left") not in window_keys({}, Platform.MAC).values()
    chosen = window_keys({"find": "f9", "back": "enter", "rename": "r"}, Platform.LINUX)
    assert chosen == {
        WindowKey.FIND: key("f9"),
        WindowKey.BACK: key("enter"),
        WindowKey.RENAME: key("r"),
        WindowKey.SIDE_PANEL: key("p"),
        WindowKey.OPEN: key("o"),
    }
    saved = {name.value: "everywhere" for name in WindowKey}
    assert set(window_scopes(chosen, saved).values()) == {HotkeyScope.APP}


@pytest.mark.row(51)
def test_side_panel_p_and_open_in_polyglotic_o_are_registered_with_defaults() -> None:
    """Plant: drop O from the defaults. 1801 DEEP-3: they're window keys."""
    for platform in Platform:
        found = window_keys({}, platform)
        assert found[WindowKey.SIDE_PANEL] == key("p")
        assert found[WindowKey.OPEN] == key("o")
        active = [value for value in found.values() if value is not None]
        assert len(active) == len(set(active))
        assert set(active).isdisjoint(
            value for value in defaults(platform).values() if value is not None
        )


@pytest.mark.row(52)
def test_a_clash_names_the_holder_and_offers_a_free_key() -> None:
    """Plant: `clashes()` ignores the line scope."""
    lines = line_keys({LineKey.SAVE.value: "p"})
    taken: dict[str, DictationKey | None] = {
        action.value: value for action, value in window_keys({}).items()
    }
    taken.update({line.value: value for line, value in lines.items()})
    assert clashes(taken)[LineKey.SAVE.value] == WindowKey.SIDE_PANEL.value
    free = line_keys({LineKey.SAVE.value: "f9"})[LineKey.SAVE]
    assert free == key("f9")
    assert not clashes({WindowKey.SIDE_PANEL.value: key("p"), "save": free})


@pytest.mark.row(51)
def test_profiles_from_0_1_15_load_with_their_keys_unchanged(
    tmp_path: Path,
) -> None:
    """Plant: replace a saved line key with its default."""
    corpus = Path("tools/settings_corpus/files")
    filenames = (
        "13_v0_1_13_hotkeys_and_scopes.json",
        "14_v0_1_15_frosted_off.json",
    )
    for filename in filenames:
        profile = tmp_path / filename
        profile.write_bytes((corpus / filename).read_bytes())
        store = JsonSettingsStore(profile)
        try:
            decoded = store.load()
        finally:
            store.close()
        stored_keys = decoded["hotkeys"]
        assert isinstance(stored_keys, dict)
        resolved = line_keys(stored_keys)
        assert resolved[LineKey.COPY] == key("ctrl+alt+c")
        # The released Windows chord remains saved when decoded on Mac, where
        # it differs from the canonical platform default.
        assert keys(stored_keys, Platform.MAC)[Hotkey.LOCK] == key("ctrl+alt+l")


def test_line_keys_have_no_defaults_outside_the_exhaustive_registry() -> None:
    """The seven values are the complete line-key default policy."""
    assert set(line_keys({})) == set(LineKey)


@pytest.mark.row(53)
def test_the_line_keys_switch_off_is_kept(tmp_path: Path) -> None:
    """1801 DEEP-3, decision 3: the Line keys switch turned off is saved in
    its own `line_keys_on` and a fresh start keeps all seven off, with the
    line key set before. Plant: default the switch on at load."""
    path = tmp_path / "settings.json"
    store = JsonSettingsStore(path)
    try:
        Settings(store).update(line_keys_on=False, line_keys={"save": "f9"})
    finally:
        store.close()
    on_disk = json.loads(path.read_text(encoding="utf-8"))
    assert on_disk["line_keys_on"] is False
    assert on_disk["line_keys"] == {"save": "f9"}

    fresh = JsonSettingsStore(path)
    try:
        reopened = Settings(fresh).value
    finally:
        fresh.close()
    assert reopened.line_keys_on is False
    assert reopened.line_keys == {"save": "f9"}
    assert line_keys(reopened.line_keys, enabled=reopened.line_keys_on) == (
        dict.fromkeys(LineKey)
    )
    assert line_keys(reopened.line_keys)[LineKey.SAVE] == key("f9")
