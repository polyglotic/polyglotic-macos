"""Settings across versions (polyglotic-hq RELEASING.md section 5; project
132): the build before the switch-over (`main` at #154, 2026-11-07) run
after this one still reads the settings file and loses nothing - every
key it knew is still there, with the value it reads back - and this one,
run again after it, finds its windows' choices as they were.

The older build's reader is the one here: `AppSettings.from_stored` and
its checks didn't change at the switch-over (only `look()` and
`target_languages` went), and saving keeps the keys a version doesn't know
(G11). Made-up apps; settings in a temporary folder."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from PySide6.QtWidgets import QApplication
from tests.ui.fakes import FakeAppList, MemorySettingsStore
from tools.settings_corpus.reopen import (
    PROVISION_COMMAND,
    RELEASE_WRITERS,
    ReleaseSourceUnavailable,
    load_release_src,
    release_writer_required,
)

from polyglotic_desktop.adapters.json_settings import JsonSettingsStore
from polyglotic_desktop.core.listening.sources import SourceId
from polyglotic_desktop.main import new_interface
from polyglotic_desktop.ui.app import DesktopApp
from polyglotic_desktop.ui.settings import RETIRED as RETIRED_SETTINGS
from polyglotic_desktop.ui.settings import AppSettings, Settings
from polyglotic_desktop.ui_next.views.caption_window import STORED_KEY
from polyglotic_desktop.ui_next.views.transcript import STORED_KEY as TRANSCRIPTS_KEY
from polyglotic_desktop.ui_next.views.transcript import TranscriptChoices

ROOT = Path(__file__).resolve().parents[2]
LAST_RELEASE_REF = RELEASE_WRITERS["0.1.12"].commit  # its rollback test is 0.1.12's

BEFORE_THE_SWITCH = {
    # every key the build before the switch-over knew, none at its default
    "learning": "zh",
    "targets": ["ja", "en"],
    "second_languages": {"ja": "en"},
    "spoken_language": "zh",
    "translate_live": False,
    "spelling_hints": ["Caleb"],
    "show_original": False,
    "word_links": "colours",
    "link_detail": "key",
    "text_scale": 1.3,
    "opacity": 0.6,
    "show_language": False,
    "fade_after": None,
    "caption_timing": "live",
    "live_update_interval": 2.0,
    "common_words_only": False,
    "locked": True,
    "overlay_geometry": {"ja": [100, 200, 700, 260]},
    "caption_font": "Georgia",
    "original_color": "#cfe8ff",
    "translation_color": "#ffb347",
    "background_color": "#1b2a41",
    "overlay_position": "custom",
    "overlay_width": 0.6,
    "theme": "glaze",
    "window_theme": "light",
    "whole_system": False,
    "apps": ["Video Player"],
    "caption_mic": True,
    "source_names": {"Video Player": "Films"},
    "source_colors": {"Video Player": "#ff6e9c"},
    "show_source": False,
}
OWNED_BY_THE_OLDER_BUILD = (  # the new interface reads them, never writes them
    "targets",
    "text_scale",
    "overlay_geometry",
    "overlay_position",
    "overlay_width",
)
PLAYER = SourceId("app-10")
RETIRED = ("translate_live", "caption_timing")
"""Keys this build no longer writes: live translation is always on (810), and
the build before reads the key's default, True, so it loses nothing; and
the caption timing, Instant only since 0.2.0 (polyglotic-hq DECISIONS #325)
- a file that holds one keeps it as filed (`settings.RETIRED`), so the
build before reads it back."""


def older_keys(values: dict[str, object]) -> dict[str, object]:
    """The keys the build before the switch-over knew. Its reader here is
    this build's, which knows settings added since (`everything_else`,
    polyglotic-hq 139); the older build keeps them as they are (G11)."""
    return {k: values[k] for k in BEFORE_THE_SWITCH if k not in RETIRED}


def test_every_key_before_the_switch_is_still_a_setting() -> None:
    store = MemorySettingsStore(BEFORE_THE_SWITCH)
    settings = Settings(store)
    settings.update(locked=not settings.value.locked)
    stored = store.values
    # all valid: none read as its default (keys added since are this build's)
    unchanged = older_keys(BEFORE_THE_SWITCH)
    unchanged["locked"] = False
    assert older_keys(stored) == unchanged


def test_the_build_before_the_switch_runs_after_this_one_and_loses_nothing(
    qapp: QApplication, tmp_path: Path
) -> None:
    store = JsonSettingsStore(tmp_path / "settings.json")
    store.save(BEFORE_THE_SWITCH)  # a learner of the older build

    # this build runs: the settings migrated, then changed in the new interface
    desktop = DesktopApp(store, None, FakeAppList())
    built = new_interface(desktop, store, None, per_app=True)
    built.windows.set_captioned([("Video Player", PLAYER)])
    built.windows.windows["Video Player"].set_language("ko")
    built.hub.picker.add("Web Browser")
    built.panels.look.set_contrast(20)  # Settings' Caption contrast row
    built.hub.settings.window_theme_chosen.emit("light")
    desktop.lock_windows.setChecked(False)
    built.transcripts.follow()
    built.transcripts.stored.by_key["Video Player"] = TranscriptChoices(text_size=1.4)
    built.transcripts.save_now()
    built.close()
    desktop.close()
    saved = store.load()
    assert STORED_KEY in saved and TRANSCRIPTS_KEY in saved  # the new keys
    for key in OWNED_BY_THE_OLDER_BUILD:
        assert saved[key] == BEFORE_THE_SWITCH[key], key
    changed = {
        "apps": ["Video Player", "Web Browser"],
        "source_colors": {"Video Player": "#ff6e9c", "Web Browser": "#4dd0e1"},
        "caption_contrast": 20,
        "window_theme": "light",
        "locked": False,
    }
    assert {k: saved[k] for k in changed} == changed
    assert saved["caption_timing"] == BEFORE_THE_SWITCH["caption_timing"]  # as filed
    unchanged = set(BEFORE_THE_SWITCH) - set(changed) - set(RETIRED)
    assert {k: saved[k] for k in unchanged} == {
        k: BEFORE_THE_SWITCH[k] for k in unchanged
    }

    # the older build runs next: it reads every key back as written
    older = Settings(store)
    typed = older.value.to_stored()
    active_keys = set(older_keys(saved)) - RETIRED_SETTINGS
    assert {k: typed[k] for k in active_keys} == {k: saved[k] for k in active_keys}
    older.update(opacity=0.5)  # and saves a change
    after = store.load()
    assert after[STORED_KEY] == saved[STORED_KEY]  # the windows' choices kept
    assert after[TRANSCRIPTS_KEY] == saved[TRANSCRIPTS_KEY]
    for key in set(BEFORE_THE_SWITCH) & RETIRED_SETTINGS & saved.keys():
        assert after[key] == saved[key]

    # this build again: its windows as they were
    reopened = DesktopApp(store, None, FakeAppList())
    again = new_interface(reopened, store, None, per_app=True)
    assert again.windows.stored.by_key["Video Player"].translate_into == "ko"
    again.close()
    reopened.close()


def _extract_release_src(ref: str, dest: Path) -> Path:
    """Extract `src/polyglotic_desktop` at git commit `ref` into `dest`."""
    try:
        return load_release_src(ref, dest)
    except ReleaseSourceUnavailable as exc:
        if release_writer_required():
            pytest.fail(f"{exc} (provision with `{PROVISION_COMMAND}`)")
        pytest.skip(str(exc))


_ROLLBACK_CHECK_SCRIPT = """
import json
import sys
from dataclasses import fields, replace
from pathlib import Path

old_src, in_path, out_path = Path(sys.argv[1]).resolve(), Path(sys.argv[2]), Path(sys.argv[3])
sys.path.insert(0, str(old_src))
import polyglotic_desktop
from polyglotic_desktop.ui.settings import _INVALID, _valid, AppSettings

loaded_from = Path(polyglotic_desktop.__file__).resolve()
assert loaded_from.is_relative_to(old_src), loaded_from

stored = json.loads(in_path.read_text(encoding="utf-8"))
defaults = AppSettings()
rejected = {
    f.name: stored[f.name]
    for f in fields(AppSettings)
    if f.name in stored and _valid(f.name, stored[f.name], getattr(defaults, f.name)) is _INVALID
}
assert not rejected, f"0.1.12 rejected existing keys: {rejected}"

value = AppSettings.from_stored(stored)
known = {f.name for f in fields(AppSettings)}
unknown = {k: v for k, v in stored.items() if k not in known}
changed = replace(value, transcript_ask_at_quit=not value.transcript_ask_at_quit)
saved = {**unknown, **changed.to_stored()}
out_path.write_text(json.dumps(saved), encoding="utf-8")
print(json.dumps({
    "hotkeys": value.hotkeys,
    "dictation_key": value.dictation_key,
    "respeak_key": value.respeak_key,
    "last_respeak_key": value.last_respeak_key,
    "theme": value.theme,
    "window_theme": value.window_theme,
    "learning": value.learning,
    "opacity": value.opacity,
    "caption_mode_chosen": value.caption_mode_chosen,
    "japanese_reading": value.japanese_reading,
    "type_what": value.type_what,
    "saved_hotkeys": saved["hotkeys"],
    "unknown_keys": sorted(unknown),
}))
"""


def _run_release_reader(
    old_src: Path, stored: dict[str, object], tmp_path: Path, stem: str
) -> tuple[dict[str, object], dict[str, object]]:
    in_path = tmp_path / f"{stem}_in.json"
    out_path = tmp_path / f"{stem}_out.json"
    in_path.write_text(json.dumps(stored), encoding="utf-8")
    env = {
        **os.environ,
        "PYTHONPATH": str(old_src),
        "PYTHONDONTWRITEBYTECODE": "1",
    }
    done = subprocess.run(
        [
            sys.executable,
            "-B",
            "-c",
            _ROLLBACK_CHECK_SCRIPT,
            str(old_src),
            str(in_path),
            str(out_path),
        ],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 0, (
        f"0.1.12 reader failed:\nSTDOUT:\n{done.stdout}\nSTDERR:\n{done.stderr}"
    )
    report = json.loads(done.stdout)
    after = json.loads(out_path.read_text(encoding="utf-8"))
    return report, after


def test_rollback_to_0_1_12_keeps_hotkeys_and_settings_and_round_trips(
    tmp_path: Path,
) -> None:
    """0.1.12 (`c51062c4a`) reading a settings file written by 0.1.13 must
    accept every existing key without resetting `hotkeys` or hold keys, and
    saving an unrelated change in 0.1.12 must preserve every 0.1.13 choice."""
    old_src = _extract_release_src(LAST_RELEASE_REF, tmp_path / "v0_1_12")
    legacy_hotkeys = {
        "lock": "ctrl+alt+l",
        "pause": "f9",
        "copy": "ctrl+alt+c",
        "live": "space",
        "smaller": "",
    }
    new_only_hotkeys = {
        "hide": "space",
        "bigger": "a",
        "preset": "media_play",
        "bar": "ctrl+alt+comma",
    }
    all_hotkeys = {**legacy_hotkeys, **new_only_hotkeys}
    scopes = {"hide": "app", "bigger": "everywhere", "pause": "app"}

    # Case 1: 0.1.13-only typing/media/punctuation hotkeys and hold keys.
    retired = {
        "respeak_key": "f9",
        "respeak_key_v2": "media_play",
        "last_respeak_key": "f8",
        "last_respeak_key_v2": "ctrl+alt+comma",
        "type_theirs": True,
        "type_what": "translation",
    }
    v13_stored: dict[str, object] = {
        "hotkeys": all_hotkeys,
        "hotkey_scopes": scopes,
        "dictation_key": "semicolon",
        **retired,
        "learning": "zh",
        "theme": "glaze",
        "window_theme": "light",
        "opacity": 0.8,
        "caption_mode_chosen": "steady",
        "japanese_reading": "romaji",
        "video_lines_shown": 1,
        "transcript_ask_at_quit": True,
    }
    current_store = MemorySettingsStore(v13_stored)
    current = Settings(current_store)
    current.update(locked=True)
    v13_new_keys = current.value
    v13_on_disk = current_store.values
    assert v13_new_keys.hotkeys == all_hotkeys
    assert v13_new_keys.hotkey_scopes == scopes
    assert v13_new_keys.dictation_key == "semicolon"
    assert {key: v13_on_disk[key] for key in retired} == retired

    report, after = _run_release_reader(old_src, v13_on_disk, tmp_path, "new_keys")
    assert report["hotkeys"] == legacy_hotkeys
    assert report["saved_hotkeys"] == legacy_hotkeys
    assert report["theme"] == "glaze"
    assert report["window_theme"] == "light"
    assert report["learning"] == "zh"
    assert report["opacity"] == 0.8
    assert report["caption_mode_chosen"] == "steady"
    assert report["japanese_reading"] == "romaji"
    assert report["type_what"] == "translation"
    assert report["last_respeak_key"] == "f8"
    assert {key: after[key] for key in retired} == retired

    reopened = AppSettings.from_stored(after)
    assert reopened.hotkeys == all_hotkeys
    assert reopened.hotkey_scopes == scopes
    assert reopened.dictation_key == "semicolon"
    assert after["transcript_ask_at_quit"] is False  # changed in 0.1.12

    # Case 2: 0.1.12-valid hold keys survive alongside 0.1.13-only hotkeys.
    v13_legacy_stored = {
        "hotkeys": all_hotkeys,
        "hotkey_scopes": scopes,
        "dictation_key": "f10",
        "respeak_key": "f7",
        "last_respeak_key": "f7",
    }
    legacy_store = MemorySettingsStore(v13_legacy_stored)
    Settings(legacy_store).update(locked=True)
    report2, after2 = _run_release_reader(
        old_src, legacy_store.values, tmp_path, "legacy_hold"
    )
    assert report2["hotkeys"] == legacy_hotkeys
    assert report2["dictation_key"] == "f10"
    assert report2["respeak_key"] == "f7"
    assert report2["last_respeak_key"] == "f7"
    assert after2["respeak_key"] == "f7"
    assert after2["last_respeak_key"] == "f7"

    reopened2 = AppSettings.from_stored(after2)
    assert reopened2.hotkeys == all_hotkeys
    assert reopened2.dictation_key == "f10"


def test_resetting_v2_keys_in_settings_does_not_leave_stale_values(
    qapp: QApplication, tmp_path: Path
) -> None:
    """Clearing or replacing 0.1.13-only hotkeys or dictation keys through `Settings`
    must clear the add-only v2 keys too, rather than letting `_unknown` keep
    old values alive on disk."""
    store = JsonSettingsStore(tmp_path / "settings.json")
    try:
        settings = Settings(store)
        settings.update(
            hotkeys={"lock": "ctrl+alt+l", "hide": "space"},
            hotkey_scopes={"hide": "app"},
            dictation_key="semicolon",
        )
        store.flush()
        reloaded = AppSettings.from_stored(store.load())
        assert reloaded.hotkeys == {"lock": "ctrl+alt+l", "hide": "space"}
        assert reloaded.dictation_key == "semicolon"

        settings.update(
            hotkeys={},
            hotkey_scopes={},
            dictation_key="f9",
        )
        store.flush()
        after_reset = AppSettings.from_stored(store.load())
        assert after_reset.hotkeys == {}
        assert after_reset.hotkey_scopes == {}
        assert after_reset.dictation_key == "f9"
    finally:
        store.close()
