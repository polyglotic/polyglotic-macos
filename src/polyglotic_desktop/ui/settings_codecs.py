"""Settings storage keys, validation checks, and legacy migrations."""

import re
from collections.abc import Callable, Iterable, Mapping

from polyglotic_desktop.app.settings import HISTORY_ASK_ENABLED, SETTINGS_VERSION_KEY
from polyglotic_desktop.core.learning.languages import FULL
from polyglotic_desktop.core.learning.levels import LinkChoice
from polyglotic_desktop.core.listening.dictation_keys import (
    DIGITS,
    EDITING,
    FUNCTION_KEYS,
    LETTERS,
    LONE_MODIFIERS,
    OTHER_KEYS,
    DictationKey,
    refusal,
)
from polyglotic_desktop.core.listening.display import (
    READING_LANGUAGES,
    JapaneseReading,
    LanguageLabel,
    LongLines,
    ReadingColour,
    ReadingSystem,
    WordLinks,
)
from polyglotic_desktop.core.listening.hidden import PAUSE_CHOICES
from polyglotic_desktop.core.listening.hotkeys import LIVE_SPACE, Hotkey, HotkeyScope
from polyglotic_desktop.core.listening.hotkeys import RETIRED as RETIRED_HOTKEYS
from polyglotic_desktop.core.listening.hotkeys import refusal as hotkey_refusal
from polyglotic_desktop.core.listening.line_keys import LineKey
from polyglotic_desktop.core.listening.settling import SETTLE_RANGE
from polyglotic_desktop.core.listening.timing import MAX_WAIT_RANGE
from polyglotic_desktop.core.listening.window_actions import WindowAction
from polyglotic_desktop.ui.languages import NOT_OFFERED
from polyglotic_desktop.ui.theme import THEMES, WINDOW_THEMES

TEXT_SCALES = (0.7, 2.0)
MAX_SOURCE_NAME = 40  # characters in a source's label
SOURCE_KEY_SYSTEM, SOURCE_KEY_MIC = "system", "mic"  # beside apps' names
SOURCE_KEY_EVERYTHING_ELSE = "everything_else"  # beside the one app picked
SOURCE_KEY_SAMPLE = "sample"  # Home's sample, while it's on
_COLOR = re.compile("#[0-9a-f]{6}")
_LANGUAGE_CODE = re.compile("[a-z]{2,3}(_[A-Z]{2})?")  # an interface language
_LEARNED_CODE = re.compile("[a-z]{2,3}")  # a language learned (`learned_code`)
LIVE_INTERVALS = (0.5, 20.0)  # seconds, with Live updates
ORIGINAL_COLOR = "#ffffff"  # white is what was said, in its own language
TRANSLATION_COLOR = "#ffd76e"  # yellow is always a translation
BACKGROUND_COLOR = "#0a0c10"  # the panel behind the text, near black
OPACITY = 0.88
"""Minimum opacity for 7:1 contrast over white for both rows and pinyin."""
OLD_OPACITY = 0.72
"""Legacy default for files without a change record. See `_at_old_default`."""
POSITIONS = ("bottom_left", "bottom_centre", "top_centre", "custom")
ARRIVALS = ("step_and_slide", "step")
# Mirror the keys in ui_next.style.APP_TEXT_SIZES without importing it.
APP_TEXT_SIZES = ("smaller", "normal", "larger", "largest")
OLD_TEXT_SIZE = "app_text_size"
"""Read the text size key used through 0.1.9. Leave it intact for rollback."""
OLD_TEXT_SIZES = {"smaller": "smaller", "larger": "normal", "largest": "larger"}
"""Map older choices to the nearest display size. Every old file stored
Normal by default, so let it follow the current default."""
MANDARIN_SCRIPTS = ("simplified", "traditional")
"""How Mandarin's captions are written (`mandarin_script`)."""
TRANSCRIPT_LENGTHS = ("newest", "three_hours", "session")
"""How far back a transcript's list may go: `TranscriptLength`'s values."""
SIDE_PANEL_TABS = ("saved", "words", "transcript")
"""Which tab the caption side panel opens on (default: "saved"; 3 tabs)."""
CAPTION_TIMESTAMP_MODES = ("local", "elapsed", "both")
"""How caption and transcript timestamps display (local clock, elapsed timer, or both)."""
FIRST_RUN_STEPS = ("consent", "done")
"""Where first-run set-up resumes after step 1's language relaunch, or done
once set-up finishes."""
WIDTH_SHARES = (0.2, 1.0)
OLD_LIVE_DEFAULT = 1.5  # the interval before there were caption modes
# Keep new bindings separate. A single unsupported binding can make
# 0.1.12 reject the entire hotkey map or reset a hold key, and 0.1.15-0.2.1
# validate `hotkeys_v2` against their own hotkey list.
HOTKEYS_V2 = "hotkeys_v2"
HOTKEYS_V3 = "hotkeys_v3"
HOTKEY_SCOPES_V2 = "hotkey_scopes_v2"
DICTATION_V2 = "dictation_key_v2"
_STORED_ONLY_KEYS = frozenset(
    {
        HOTKEYS_V2,
        HOTKEYS_V3,
        HOTKEY_SCOPES_V2,
        DICTATION_V2,
        HISTORY_ASK_ENABLED,
        SETTINGS_VERSION_KEY,
    }
)
RETIRED_VIDEO_KEYS = frozenset(
    {
        "subtitles",
        "subtitle_size",
        "subtitle_width",
        "video_layout",
        "video_lines_shown",
        "video_timing_explained",
    }
)
"""The retired Video mode's settings, among `RETIRED`."""
DORMANT_RETIRED_KEYS = frozenset(
    {
        "caption_arrival",
        # Live translation follows the visible rows. Keep the old switch for rollback.
        "translate_live",
        # Old recognition-only hints stay for rollback and are never sent.
        "spelling_hints",
        # The caption and Transcript renderers use the fixed technical values.
        "link_detail",
        "link_line",  # underline thickness
        "link_gap",  # space below the text
        "reading_size",
        "show_hidden_on_speech",
        "reading_custom_color",
        "quiet_view",
        # Quiet view's selected word groups, row placement and active set size.
        "quiet_words",
        "marks_in",
        "curriculum_size",
        "caption_vibrance",
        "caption_weight",
        "caption_edge",
        "original_color",
        "translation_color",
        "background_color",
        "colour_links_by_word_class",
        # Older previews used one switch for both rows.
        "link_words_coloured",
        "said_in_link_colours",
        "translation_in_link_colours",
        "caption_font",
        "caption_faces",
        "common_words_only",
        "marks_off",
        "learning_load",
        "history_game_notice_seen",
        "call_notices_shown",
        "transcript_length",
        "transcript_ask_at_quit",
        "dictation_language",
        "dictation_australian",
        "type_what",
        "last_respeak_key",
        "respeak_key",
        "respeak_key_v2",
        "type_theirs",
        "legacy_respeaking",
    }
)
"""Inactive 0.1.x keys kept byte-equivalently as raw settings for rollback."""
RETIRED = frozenset(
    {
        "preset",
        "preset_values",
        "preset_names",
        "preset_parents",
        "own_presets",
        "built_ins",
        # the retired Caption Lab document, preserved whole for rollback
        "caption_lab",
        # every timing but Instant, with its playout and display
        "caption_mode_chosen",
        "caption_timing",
        "steady_newest_word",
        "steady_two_zones",
        "steady_cards",
        "steady_words_ahead",
        "caption_path",
        "translation_after",
        # Older settings open with Clipping enabled.
        "audio_clip_mode",
        *RETIRED_VIDEO_KEYS,
        *DORMANT_RETIRED_KEYS,
    }
)
"""Preserve retired values and complete preset maps on save for rollback.
`_on_everyday` reads saved Everyday choices when switching from another preset."""
EVERYDAY = "everyday"
OTHER_BUILT_INS = frozenset({"conversation", "learning", "video"})
"""Other built-in presets from 0.1.x. Custom presets live in `own_presets`."""
PRESET_HELD = (
    "show_original",
    "show_translation",
    "show_language",
    "show_source",
    "fade_after",
    "word_links",
    "reading_lines",
    "japanese_reading",
    "reading_past",
    "opacity",
    "caption_contrast",
    "long_lines",
    "lyrics",
    "preset_languages",
    "preset_second_languages",
    "my_speech",
)
"""The settings a 0.1.x preset held that 0.2.0 still has (0.1.x's
`use_presets.PRESET_SETTINGS` less the retired timings)."""
ROLLBACK_MARKERS: Mapping[str, object] = {"preset": "everyday", "built_ins": 7}
"""Two retired keys a file without them is saved with, as 0.1.x's writer
saved every file (its default preset, its built-ins' version 7)."""
_LEGACY_KEYS = frozenset((*LETTERS, *DIGITS, *FUNCTION_KEYS, *EDITING, *OTHER_KEYS))
"""Non-modifier keys 0.1.12's `DictationKey.parse` knew (before punctuation
and media keys were added in 0.1.13)."""
_HOTKEY_NAMES = frozenset(h.value for h in Hotkey) | RETIRED_HOTKEYS
"""Every hotkey's name a file may hold: today's and the retired ones."""
FOLLOW_DEFAULT = (
    "dictation",
    "word_links",
    "reading_past",
    "whole_system",
    "live_update_interval",
    "max_wait_for_text",
    "text_settles_after",
    "reading_lines",
    "interface_text_size",
    "reading_colour",
    "opacity",
)
"""These settings follow the running version's defaults until changed
on this PC. `from_stored` handles files that predate `AppSettings.changed`."""

_INVALID = object()
_LIST_FIELDS = (
    "targets",
    "apps",
    "also_learning",
    "not_now_learning",
    "better_voice_quiet",
    "no_second_language",
    "reading_lines",
    "changed",
)
# stored as lists
_TUPLES = (*_LIST_FIELDS, "main_window_size", "history_never_keep_from")


def removed_targets(stored: Mapping[str, object]) -> tuple[str, ...]:
    """The target languages a stored setting names that aren't offered any
    more, in the order stored."""
    targets = stored.get("targets")
    if not _languages(targets):
        return ()
    assert isinstance(targets, list | tuple)
    return tuple(t for t in targets if t in NOT_OFFERED)


def _old_text_size(as_filed: Mapping[str, object]) -> str | None:
    """The app's text size a file from 0.1.9 or before chose, as the
    nearest of today's steps (`OLD_TEXT_SIZES`): None for one written since
    (`interface_text_size`), Normal - which every file held, chosen or not
    - or not valid."""
    if "interface_text_size" in as_filed:
        return None
    old = as_filed.get(OLD_TEXT_SIZE)
    return OLD_TEXT_SIZES.get(old) if isinstance(old, str) else None


def _before_built_ins_7(stored: Mapping[str, object]) -> bool:
    """A file saved before the longest wait and the settle time followed
    today's defaults: neither this version's (`SETTINGS_VERSION_KEY`) nor
    one whose presets were at version 7 (`built_ins`, kept on disk and
    otherwise not read)."""
    if SETTINGS_VERSION_KEY in stored:
        return False
    built = stored.get("built_ins", 0)
    return not (isinstance(built, int) and not isinstance(built, bool) and built >= 7)


def _at_old_default(name: str, as_filed: Mapping[str, object]) -> bool:
    """Recognise defaults written automatically before change tracking.
    Those values can follow current defaults without overriding a choice."""
    if name == "opacity":
        return as_filed.get(name) == OLD_OPACITY
    if name in ("max_wait_for_text", "text_settles_after"):
        return as_filed.get(name) == 3.0
    return name == "live_update_interval" and as_filed.get(name) == OLD_LIVE_DEFAULT


def _migrated(stored: Mapping[str, object]) -> Mapping[str, object]:
    """What an older version stored, in today's settings: one app picked
    (`app_name`, before several could be) is `apps` with that app alone;
    overlays moved before there were position presets are where they
    were put ("custom"); the long-line choices 0.1.x named "carry" and
    "ellipsis", by today's names; and a file on another preset, on
    Everyday's values (`_on_everyday`)."""
    found = dict(stored)
    _on_everyday(found)
    old = found.get("app_name")
    if "apps" not in found and isinstance(old, str):
        found["apps"] = [old]
    if "overlay_position" not in found and found.get("overlay_geometry"):
        found["overlay_position"] = "custom"
    long_lines = found.get("long_lines")
    if long_lines == "carry":
        found["long_lines"] = LongLines.GROUPED.value
    elif long_lines == "ellipsis":
        found["long_lines"] = LongLines.DISPLAY_NEW_LINES.value
    return found


def _on_everyday(found: dict[str, object]) -> None:
    """Restore saved Everyday overrides when leaving another 0.1.x preset.

    Only saved overrides count as choices. Fall back to the flat settings
    for unknown presets and preserve the original maps for rollback.
    """
    preset = found.get("preset")
    own = found.get("own_presets")
    if not isinstance(preset, str) or preset == EVERYDAY:
        return
    if preset not in OTHER_BUILT_INS and not (
        isinstance(own, list | tuple) and preset in own
    ):
        return
    maps = found.get("preset_values")
    saved = maps.get(EVERYDAY) if isinstance(maps, Mapping) else None
    everyday = (
        {k: v for k, v in saved.items() if k in PRESET_HELD}
        if isinstance(saved, Mapping)
        else {}
    )
    for name in PRESET_HELD:
        if name in everyday:
            found[name] = everyday[name]
        else:
            found.pop(name, None)
    changed = found.get("changed")
    if isinstance(changed, list | tuple) and _languages(changed):
        following = {
            name
            for name in PRESET_HELD
            if name in FOLLOW_DEFAULT and name not in everyday
        }
        kept = [name for name in changed if name not in following]
        found["changed"] = [
            *kept,
            *(n for n in everyday if n in FOLLOW_DEFAULT and n not in kept),
        ]


def _valid(name: str, value: object, default: object) -> object:
    check = _CHECKS.get(name)
    if check is not None:
        return value if check(value) else _INVALID
    if isinstance(default, bool):
        return value if isinstance(value, bool) else _INVALID
    return _INVALID


def _number_in(
    low: float, high: float, optional: bool = False, *, whole: bool = False
) -> Callable[[object], bool]:
    def check(value: object) -> bool:
        if value is None:
            return optional
        return (
            isinstance(value, int | float)
            and not isinstance(value, bool)
            and (not whole or isinstance(value, int))
            and low <= value <= high
        )

    return check


_window_dimension = _number_in(1, 16_384, whole=True)


def _window_size(value: object) -> bool:
    """A window's (width, height): two whole numbers, as no screen is
    larger than 16384 px."""
    return (
        isinstance(value, list | tuple)
        and len(value) == 2
        and all(map(_window_dimension, value))
    )


def _text_choice(
    choices: Iterable[str], *, optional: bool = False
) -> Callable[[object], bool]:
    allowed = frozenset(choices)

    return lambda value: (
        optional if value is None else isinstance(value, str) and value in allowed
    )


def _listed(check: Callable[[object], bool]) -> Callable[[object], bool]:
    return lambda value: isinstance(value, list | tuple) and all(map(check, value))


def _text_or_none(value: object) -> bool:
    return value is None or isinstance(value, str)


def _hold_key(value: object, *, typing_in_app: bool = False) -> bool:
    """Validate a saved hold key, including one kept from an older release."""
    key = DictationKey.parse(value) if isinstance(value, str) else None
    return key is not None and refusal(key, typing_in_app=typing_in_app) is None


def _is_legacy_hold_key(value: str) -> bool:
    """Whether 0.1.12's `_dictation_key` accepts `value`."""
    key = DictationKey.parse(value)
    if key is None:
        return False
    if (
        key.key is not None
        and key.key not in _LEGACY_KEYS
        and key.key not in LONE_MODIFIERS
    ):
        return False
    return refusal(key, typing_in_app=False) is None


def _is_legacy_hotkey_name(name: str) -> bool:
    """Whether older releases recognise `name` inside `hotkeys` / `hotkey_scopes`."""
    return name in _HOTKEY_NAMES and name != Hotkey.RECORD.value


def _is_legacy_hotkey(name: str, text: str) -> bool:
    """Whether 0.1.12's `_hotkeys` accepts `name: text`."""
    if not _is_legacy_hotkey_name(name):
        return False
    if text == "":
        return True
    key = DictationKey.parse(text)
    if key is None or key.key is None or key.key not in _LEGACY_KEYS:
        return False
    if name == Hotkey.LIVE.value and key == LIVE_SPACE:
        return True
    return refusal(key, typing_in_app=False) is None


def _hotkeys(value: object) -> bool:
    """Hotkeys' keys by their names: each a hotkey's,
    to a key one can be or "" (none). One read wrong makes them all their
    defaults - a file edited by hand."""
    if not isinstance(value, dict):
        return False
    for name, text in value.items():
        if name not in _HOTKEY_NAMES or not isinstance(text, str):
            return False
        if name in RETIRED_HOTKEYS:  # kept as filed, never bound
            continue
        key = DictationKey.parse(text) if text else None
        if text and (
            key is None or hotkey_refusal(key, hotkey=Hotkey(name)) is not None
        ):
            return False
    return True


def _hotkey_scopes(value: object) -> bool:
    """Hotkeys' scopes by their names: each a hotkey's,
    to "app" or "everywhere"."""
    if not isinstance(value, dict):
        return False
    return all(
        name in _HOTKEY_NAMES and _is_hotkey_scope(scope)
        for name, scope in value.items()
    )


_is_hotkey_scope = _text_choice(HotkeyScope)
_WINDOW_KEY_NAMES = frozenset(a.value for a in WindowAction)
_LINE_KEY_NAMES = frozenset(k.value for k in LineKey)


def _kept_keys(value: Mapping[str, object], names: frozenset[str]) -> dict[str, str]:
    """The entries of a map of 0.2.0's keys (`window_keys`, `line_keys`)
    that can be kept, each on its own: a name in `names` to "" (none) or a
    key the hotkeys' rule doesn't refuse (`hotkeys.refusal`: a modifier
    alone). One entry read wrong loses only itself."""
    kept: dict[str, str] = {}
    for name, text in value.items():
        if name not in names or not isinstance(text, str):
            continue
        key = DictationKey.parse(text) if text else None
        if text and (key is None or hotkey_refusal(key) is not None):
            continue
        kept[name] = text
    return kept


def _learned_code(value: object) -> bool:
    """A language code such as `ja`, `zh` or `yue`."""
    return isinstance(value, str) and bool(_LEARNED_CODE.fullmatch(value))


_languages = _listed(lambda value: isinstance(value, str))
_codes = _listed(_learned_code)


def _preset_languages(value: object) -> bool:
    return isinstance(value, dict) and all(
        isinstance(key, str)
        and _text_map(choices)
        and choices.keys() <= {"spoken_language", "translate_into"}
        for key, choices in value.items()
    )


def _text_map(value: object, valid: Callable[[str], bool] | None = None) -> bool:
    """A map of strings to strings, each value passing any supplied check."""
    return isinstance(value, dict) and all(
        isinstance(k, str) and isinstance(v, str) and (valid is None or valid(v))
        for k, v in value.items()
    )


def _choices_map(value: object) -> bool:
    """Languages' codes, each to a map of its choices (read leniently by
    `LanguageChoices.from_stored`: one value not valid loses only itself)."""
    return isinstance(value, dict) and all(
        _learned_code(k)
        and isinstance(v, dict)
        and all(isinstance(name, str) for name in v)
        for k, v in value.items()
    )


def _geometry(value: object) -> bool:
    return isinstance(value, dict) and all(
        isinstance(k, str)
        and isinstance(v, list)
        and len(v) == 4
        and all(isinstance(n, int) for n in v)
        for k, v in value.items()
    )


_CHECKS: dict[str, Callable[[object], bool]] = {
    "alpha_notice_dismissed_until": _text_or_none,
    "history_keep_for": lambda v: (
        isinstance(v, int) and not isinstance(v, bool) and v in {-2, -1, 0, 7, 30}
    ),
    "history_never_keep_from": _languages,
    "side_panel_tab": _text_choice(SIDE_PANEL_TABS),
    "caption_timestamp_mode": _text_choice(CAPTION_TIMESTAMP_MODES),
    "learning": _text_choice(FULL, optional=True),
    "also_learning": _codes,
    "not_now_learning": _codes,
    "better_voice_quiet": _codes,
    "interface_language": lambda v: (
        v is None or (isinstance(v, str) and bool(_LANGUAGE_CODE.fullmatch(v)))
    ),
    "first_run_step": _text_choice(FIRST_RUN_STEPS, optional=True),
    "targets": _languages,
    "second_languages": _text_map,
    "no_second_language": _languages,
    "spoken_language": _text_or_none,
    "mandarin_script": _text_choice(MANDARIN_SCRIPTS, optional=True),
    "speaker_device": _text_or_none,
    "mic_device": _text_or_none,
    "dictation_key": lambda v: _hold_key(v, typing_in_app=True),
    "hotkeys": _hotkeys,
    "hotkey_scopes": _hotkey_scopes,
    # a map, read entry by entry in `from_stored` (`_kept_keys`)
    "window_keys": lambda v: isinstance(v, dict),
    "line_keys": lambda v: isinstance(v, dict),
    "preset_languages": _preset_languages,
    "preset_second_languages": _text_map,
    "cohort": _text_or_none,
    "whats_new_seen": _text_or_none,
    "word_links": _text_choice(WordLinks),
    "language_label": _text_choice(LanguageLabel),
    "word_link_coverage": _text_choice(LinkChoice),
    "text_scale": _number_in(*TEXT_SCALES),
    "opacity": _number_in(0.0, 1.0),
    "fade_after": _number_in(1.0, 600.0, optional=True),
    "pause_hidden_after": lambda v: (
        v is None
        or (isinstance(v, int) and not isinstance(v, bool) and v in PAUSE_CHOICES)
    ),
    "reading_lines": _listed(_text_choice(READING_LANGUAGES)),
    "caption_panel": _text_choice(("dark", "light", "app")),
    "caption_contrast": _number_in(-100, 100, whole=True),
    "reading_colour": _text_choice(ReadingColour),
    "reading_system": _text_choice(ReadingSystem),
    "japanese_reading": _text_choice(JapaneseReading),
    "language_choices": _choices_map,
    "known_reset": _choices_map,
    "long_lines": _text_choice(LongLines),
    "live_update_interval": _number_in(*LIVE_INTERVALS),
    "max_wait_for_text": _number_in(*MAX_WAIT_RANGE),
    "text_settles_after": _number_in(*SETTLE_RANGE),
    "overlay_geometry": _geometry,
    "main_window_size": lambda v: v is None or _window_size(v),
    "overlay_position": _text_choice(POSITIONS),
    "window_theme": _text_choice(WINDOW_THEMES),
    "theme": _text_choice(THEMES),
    "interface_text_size": _text_choice(APP_TEXT_SIZES),
    "overlay_width": _number_in(*WIDTH_SHARES, optional=True),
    "apps": _languages,  # a list of strings
    "source_names": lambda v: _text_map(
        v, lambda name: 0 < len(name) <= MAX_SOURCE_NAME
    ),
    "source_colors": lambda v: _text_map(v, lambda c: bool(_COLOR.fullmatch(c))),
    "app_capture_fell_back": lambda v: _text_map(v, lambda text: len(text) <= 100),
    # read whole by core.listening.maintenance.from_stored, which refuses the rest
    "maintenance": lambda v: isinstance(v, dict) and len(v) <= 3,
    "changed": _languages,  # a list of settings' names
    "my_speech": lambda v: v is None or isinstance(v, bool),
}
