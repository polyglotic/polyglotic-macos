"""The settings 0.2.0 retired with the presets and every timing but Instant
(polyglotic-hq DECISIONS #325; 1663's U7 and its deletion map's section 1).

`RETIRED` names each. `AppSettings` knows none of them, so `Settings` keeps
each as filed and writes it back on every save, its preset as Everyday;
and no module reads one, but the settings' version gate and the move of a
file on another preset to Everyday's values as saved (the founder,
2026-12-06: "Basically just want everyday mode left over on instant")."""

import ast
from dataclasses import fields
from pathlib import Path

from tests.ui.fakes import MemorySettingsStore

from polyglotic_desktop.ui.settings import (
    EVERYDAY,
    FOLLOW_DEFAULT,
    PRESET_HELD,
    RETIRED,
    ROLLBACK_MARKERS,
    AppSettings,
    Settings,
)

SRC = Path(__file__).parents[2] / "src" / "polyglotic_desktop"
READ_HERE = {"ui/settings.py": {"built_ins", "preset_values", "own_presets"}}
"""Retired keys a module may still read, never changing them:
`_before_built_ins_7` reads a 0.1.x file's version to tell an old default
from a choice, and `_on_everyday` reads Everyday's saved values and which
presets the file has."""
SHARED = {"preset"}
"""Retired names that are also another thing's: a caption window's
position (`views.caption_window.Preset`) and the retired hotkey's name."""
LINK_INK_FIELDS = {"said_in_link_colours", "translation_in_link_colours"}
OTHER_USES = {
    "core/listening/sources.py": {"type_theirs"},  # saved source identity
    "ui_next/caption_layout.py": LINK_INK_FIELDS,
    "ui_next/caption_window.py": LINK_INK_FIELDS,
    "ui_next/views/panels.py": LINK_INK_FIELDS,
}
"""These names still belong to the source enum and the in-memory link inks."""


# These typed renderer and wire fields share earlier settings' spellings.
# The exact receiver or constructor still matters: value.link_gap and
# raw strings such as "link_gap" are forbidden in these same modules.
RUNTIME_READS = {
    "connection/listening.py": {"chosen.translate_live"},
    "core/listening/display.py": {"options.link_detail"},
    "main/__init__.py": {
        "look.said_in_link_colours",
        "look.translation_in_link_colours",
    },
    "ui_next/archive_presentation.py": {
        "look.link_detail",
        "look.link_line",
        "look.link_gap",
        "look.said_in_link_colours",
        "look.translation_in_link_colours",
    },
    "ui_next/caption/canvas.py": {"style.link_gap"},
    "ui_next/caption_layout.py": {
        "style.link_gap",
        "self.style.link_gap",
        "ink.said_in_link_colours",
        "ink.translation_in_link_colours",
    },
    "ui_next/caption_window.py": {
        "look.link_detail",
        "look.link_line",
        "look.link_gap",
        "look.reading_size",
        "look.said_in_link_colours",
        "look.translation_in_link_colours",
    },
    "ui_next/panels.py": {
        "look.said_in_link_colours",
        "look.translation_in_link_colours",
    },
    "ui_next/transcript_window.py": {"look.reading_size"},
    "ui_next/views/panels.py": {
        "before.said_in_link_colours",
        "before.translation_in_link_colours",
    },
}
RUNTIME_WRITES = {
    "connection/listening.py": {"protocol.Settings": {"translate_live"}},
    "main/settings_projection.py": {
        "CaptionLook": {"said_in_link_colours", "translation_in_link_colours"},
        "ListeningSettings": {"translate_live"},
    },
    "ui_next/archive_presentation.py": {
        "replace(_style_for(look))": {"link_gap"},
        "Ink": {"said_in_link_colours", "translation_in_link_colours"},
    },
    "ui_next/caption_window.py": {
        "CaptionStyle": {"link_gap"},
        "replace(unfinished_ink(ink))": {
            "said_in_link_colours",
            "translation_in_link_colours",
        },
    },
    "ui_next/views/panels.py": {
        "replace(look)": {"said_in_link_colours", "translation_in_link_colours"},
    },
}


def test_no_retired_setting_is_a_setting_today() -> None:
    assert RETIRED.isdisjoint(f.name for f in fields(AppSettings))
    base: dict[str, object] = {"opacity": 0.6, "changed": ["opacity"]}
    # all but `preset`, whose another-than-Everyday moves a file to
    # Everyday's values (the tests below)
    retired = {name: "x" for name in RETIRED - {"preset"}}
    assert AppSettings.from_stored(base | retired) == AppSettings.from_stored(base)


def test_every_retired_key_is_written_back_as_filed() -> None:
    filed: dict[str, object] = {name: {"as": [name, 1]} for name in RETIRED}
    store = MemorySettingsStore(dict(filed))
    Settings(store).update(opacity=0.5)
    kept = RETIRED - {"preset"}
    assert {name: store.values[name] for name in kept} == {
        name: filed[name] for name in kept
    }
    assert store.values["preset"] == EVERYDAY  # the one setup, its values flat


LEARNING_FILE: dict[str, object] = {
    "preset": "learning",
    "built_ins": 7,
    "own_presets": ["own1"],
    "changed": ["opacity", "word_links", "common_words_only", "dictation"],
    # Learning's look, copied flat when it was chosen (0.1.x's `chosen`)
    "opacity": 0.4,
    "word_links": "arrows",
    "common_words_only": True,
    "show_source": False,
    "dictation": True,
    "preset_values": {
        "everyday": {
            "opacity": 0.62,
            "word_links": "hover",
            "caption_mode_chosen": "steady",
        },
        "learning": {"opacity": 0.4, "show_source": False},
        "own1": {"opacity": 0.9},
    },
    "preset_names": {"own1": "Evenings"},
    "preset_parents": {"own1": "learning"},
}
"""A made-up 0.1.x file on Learning, with Everyday's own changes saved."""


def test_a_file_on_another_preset_opens_on_everydays_values_as_saved() -> None:
    store = MemorySettingsStore(dict(LEARNING_FILE))
    settings = Settings(store)
    value, defaults = settings.value, AppSettings()
    assert value.opacity == 0.62 and value.word_links == "hover"  # as saved
    assert not hasattr(value, "common_words_only")
    assert value.show_source == defaults.show_source
    assert value.dictation is True  # not a preset's: the learner's own
    assert "common_words_only" in value.changed  # dormant format marker kept
    assert {"opacity", "word_links", "dictation"} <= set(value.changed)

    settings.update(dictation=False)  # any save
    saved = store.values
    for key in ("preset_values", "preset_names", "preset_parents", "own_presets"):
        assert saved[key] == LEARNING_FILE[key], key  # every preset, for a rollback
    assert saved["preset"] == EVERYDAY and saved["built_ins"] == 7
    again = Settings(store).value  # on Everyday now: read once, kept after
    assert (again.opacity, again.word_links) == (0.62, "hover")
    Settings(store).update(opacity=0.5)
    assert Settings(store).value.opacity == 0.5


def test_an_own_preset_without_everydays_changes_opens_on_the_defaults() -> None:
    filed: dict[str, object] = {
        "preset": "own1",
        "own_presets": ["own1"],
        "changed": ["opacity", "reading_lines"],
        "opacity": 0.9,
        "reading_lines": ["pinyin"],
        "caption_edge": "outline",
        "preset_values": {"own1": {"opacity": 0.9}},
    }
    value, defaults = AppSettings.from_stored(filed), AppSettings()
    assert value.opacity == defaults.opacity
    assert value.reading_lines == defaults.reading_lines
    assert not hasattr(value, "caption_edge")
    assert not {"opacity", "reading_lines"} & set(value.changed)


def test_a_preset_the_file_does_not_have_keeps_its_flat_values() -> None:
    """As 0.1.x's `from_flat` read it: Everyday, with the values as shown."""
    filed: dict[str, object] = {
        "preset": "own9",  # not among its own presets
        "own_presets": ["own1"],
        "changed": ["opacity"],
        "opacity": 0.3,
        "preset_values": {EVERYDAY: {"opacity": 0.62}},
    }
    assert AppSettings.from_stored(filed).opacity == 0.3


def test_a_file_on_everyday_keeps_its_values() -> None:
    filed: dict[str, object] = {
        "preset": EVERYDAY,
        "changed": ["opacity"],
        "opacity": 0.3,
        "preset_values": {EVERYDAY: {"opacity": 0.62}},
    }
    assert AppSettings.from_stored(filed).opacity == 0.3


def test_everyday_held_settings_are_settings_today() -> None:
    names = {f.name for f in fields(AppSettings)}
    assert set(PRESET_HELD) <= names
    assert set(FOLLOW_DEFAULT) <= names


def test_a_file_without_the_presets_is_saved_as_0_1_x_saved_one() -> None:
    """A file from before the presets, or a new one, is saved with 0.1.x's
    default preset and built-ins' version: the last release, after a
    rollback, reads it as its own and never moves it into a Custom preset
    with its older defaults (the reopen check's fade after 4 s)."""
    store = MemorySettingsStore({"opacity": 0.6, "changed": ["opacity"]})
    Settings(store).update(opacity=0.5)
    assert {k: store.values[k] for k in ROLLBACK_MARKERS} == {
        "preset": "everyday",
        "built_ins": 7,
    }
    assert set(ROLLBACK_MARKERS) <= RETIRED
    fresh = MemorySettingsStore({})
    Settings(fresh).update(opacity=0.5)
    assert {k: fresh.values[k] for k in ROLLBACK_MARKERS} == dict(ROLLBACK_MARKERS)


def registry(tree: ast.Module) -> set[int]:
    """The nodes of `RETIRED = ...` and `RETIRED_VIDEO_KEYS = ...`
    themselves, which name every one."""
    found: set[int] = set()
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(
            isinstance(t, ast.Name)
            and t.id in ("RETIRED", "RETIRED_VIDEO_KEYS", "DORMANT_RETIRED_KEYS")
            for t in node.targets
        ):
            found |= {id(each) for each in ast.walk(node)}
    return found


def runtime_fields(here: str, tree: ast.Module) -> set[int]:
    reads = RUNTIME_READS.get(here, set())
    writes = RUNTIME_WRITES.get(here, {})
    if not reads and not writes:
        return set()
    found: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and reads and ast.unparse(node) in reads:
            found.add(id(node))
        elif isinstance(node, ast.Call) and writes:
            call = ast.unparse(node.func)
            if call == "replace" and node.args:
                call = f"replace({ast.unparse(node.args[0])})"
            fields = writes.get(call, set())
            found.update(
                id(keyword) for keyword in node.keywords if keyword.arg in fields
            )
    return found


def test_no_module_reads_a_retired_setting() -> None:
    found = []
    for path in sorted(SRC.rglob("*.py")):
        here = path.relative_to(SRC).as_posix()
        retired = (
            RETIRED - READ_HERE.get(here, set()) - OTHER_USES.get(here, set()) - SHARED
        )
        tree = ast.parse(path.read_bytes(), filename=str(path))
        skip = registry(tree) if here == "ui/settings.py" else set()
        skip |= runtime_fields(here, tree)
        for node in ast.walk(tree):
            if id(node) in skip:
                continue
            if isinstance(node, ast.Constant) and node.value in retired:
                name = node.value
            elif isinstance(node, ast.Attribute) and node.attr in retired:
                name = node.attr
            elif isinstance(node, ast.keyword) and node.arg in retired:
                name = node.arg
            else:
                continue
            found.append(f"{here}:{getattr(node, 'lineno', '?')}: {name}")
    assert found == []


def test_older_recording_modes_open_with_clipping_on() -> None:
    """Every older recording mode opens with Clipping on (#350), the mode
    kept as filed for a rollback; a learner's off stays off (2875)."""
    assert AppSettings().audio_clipping is True
    for mode in ("sentence", "recent", "session"):
        older = AppSettings.from_stored({"audio_clip_mode": mode})
        assert older.audio_clipping is True
    assert AppSettings.from_stored({"audio_clipping": False}).audio_clipping is False
    store = MemorySettingsStore({"audio_clip_mode": "recent"})
    Settings(store).update(opacity=0.5)
    assert store.values["audio_clip_mode"] == "recent"
    assert store.values["audio_clipping"] is True
