"""Desktop settings persisted through `SettingsStore`.

`AppSettings` falls back to defaults for missing or invalid values.
`Settings` saves changes and emits `changed`. Keep legacy overlay keys
for migration and rollback. Settings contain no caption text.
"""

from collections.abc import Iterable, Mapping
from dataclasses import asdict, dataclass, field, fields, replace
from typing import Any

from PySide6.QtCore import QObject, Signal

from polyglotic_desktop.app.history_rollout import confirm_history_choice
from polyglotic_desktop.app.settings import (
    HISTORY_ASK_ENABLED,
    SETTINGS_VERSION,
    SETTINGS_VERSION_KEY,
    SettingsSection,
    rollback_history_availability,
)
from polyglotic_desktop.core.history import KeepFor
from polyglotic_desktop.core.learning.first_known import Before
from polyglotic_desktop.core.learning.languages import LearningLanguages
from polyglotic_desktop.core.learning.levels import LanguageChoices, LinkChoice
from polyglotic_desktop.core.listening.clip_limits import CLIPPING_DEFAULT
from polyglotic_desktop.core.listening.dictation_keys import DEFAULT_KEY
from polyglotic_desktop.core.listening.display import (
    JapaneseReading,
    LanguageLabel,
    LongLines,
    ReadingColour,
    ReadingSystem,
    WordLinks,
)
from polyglotic_desktop.core.listening.hidden import PAUSE_AFTER_MIN
from polyglotic_desktop.core.listening.settling import SETTLE_AFTER_SEC
from polyglotic_desktop.core.listening.sources import colors_for
from polyglotic_desktop.core.listening.timing import (
    LIVE_UPDATE_INTERVAL_SEC,
    MAX_WAIT_FOR_TEXT_SEC,
)
from polyglotic_desktop.ports.settings import SettingsStore
from polyglotic_desktop.ui.languages import NOT_OFFERED
from polyglotic_desktop.ui.settings_codecs import (
    _INVALID,
    _LINE_KEY_NAMES,
    _LIST_FIELDS,
    _STORED_ONLY_KEYS,
    _TUPLES,
    _WINDOW_KEY_NAMES,
    APP_TEXT_SIZES,
    ARRIVALS,
    BACKGROUND_COLOR,
    DICTATION_V2,
    DORMANT_RETIRED_KEYS,
    EVERYDAY,
    FIRST_RUN_STEPS,
    FOLLOW_DEFAULT,
    HOTKEY_SCOPES_V2,
    HOTKEYS_V2,
    HOTKEYS_V3,
    LIVE_INTERVALS,
    MANDARIN_SCRIPTS,
    MAX_SOURCE_NAME,
    OLD_OPACITY,
    OLD_TEXT_SIZE,
    OLD_TEXT_SIZES,
    OPACITY,
    ORIGINAL_COLOR,
    POSITIONS,
    PRESET_HELD,
    RETIRED,
    RETIRED_VIDEO_KEYS,
    ROLLBACK_MARKERS,
    SIDE_PANEL_TABS,
    SOURCE_KEY_EVERYTHING_ELSE,
    SOURCE_KEY_MIC,
    SOURCE_KEY_SAMPLE,
    SOURCE_KEY_SYSTEM,
    TEXT_SCALES,
    TRANSCRIPT_LENGTHS,
    TRANSLATION_COLOR,
    WIDTH_SHARES,
    _at_old_default,
    _before_built_ins_7,
    _hold_key,
    _hotkey_scopes,
    _hotkeys,
    _is_legacy_hold_key,
    _is_legacy_hotkey,
    _is_legacy_hotkey_name,
    _kept_keys,
    _migrated,
    _number_in,
    _old_text_size,
    _valid,
    removed_targets,
)
from polyglotic_desktop.ui.theme import DEFAULT_THEME, SOURCE_COLORS

__all__ = [
    "APP_TEXT_SIZES",
    "ARRIVALS",
    "BACKGROUND_COLOR",
    "DORMANT_RETIRED_KEYS",
    "EVERYDAY",
    "FIRST_RUN_STEPS",
    "FOLLOW_DEFAULT",
    "LIVE_INTERVALS",
    "MANDARIN_SCRIPTS",
    "MAX_SOURCE_NAME",
    "OLD_OPACITY",
    "OLD_TEXT_SIZE",
    "OLD_TEXT_SIZES",
    "OPACITY",
    "ORIGINAL_COLOR",
    "POSITIONS",
    "PRESET_HELD",
    "RETIRED",
    "RETIRED_VIDEO_KEYS",
    "ROLLBACK_MARKERS",
    "SIDE_PANEL_TABS",
    "SOURCE_KEY_EVERYTHING_ELSE",
    "SOURCE_KEY_MIC",
    "SOURCE_KEY_SAMPLE",
    "SOURCE_KEY_SYSTEM",
    "TEXT_SCALES",
    "TRANSCRIPT_LENGTHS",
    "TRANSLATION_COLOR",
    "WIDTH_SHARES",
    "_INVALID",
    "AppSettings",
    "Settings",
    "_valid",
    "default_second",
    "foreign_settings",
    "language_choices_changes",
    "learning_changes",
    "removed_targets",
    "reset_point_changes",
    "saved_file",
    "second_languages_changes",
    "with_changed",
]


@dataclass(frozen=True)
class AppSettings:
    # Hidden release gate for the local session archive; no UI until legal review.
    history_enabled: bool = False
    # One-time acknowledgement shown with the first locally kept session.
    kept_session_notice_shown: bool = False
    history_keep_for: int = -1
    history_never_keep_from: tuple[str, ...] = ()
    # Which tab the caption window's side panel opens on first (SIDE_PANEL_TABS;
    # UI preference only, never changes what data is kept).
    side_panel_tab: str = "saved"
    caption_timestamp_mode: str = "local"
    open_transcript_on_close: bool = True
    # Clipping saves individual sentences. Record keeps session audio in History.
    audio_clipping: bool = CLIPPING_DEFAULT.value == "on"
    audio_clip_notice_seen: bool = False
    # The primary learning language takes effect on restart. Preserve the
    # order of additional languages and remember declined lookup prompts.
    learning: str | None = None
    also_learning: tuple[str, ...] = ()
    not_now_learning: tuple[str, ...] = ()
    # None follows the system display language.
    interface_language: str | None = None
    # Resume at consent after restarting in the chosen interface language.
    first_run_step: str | None = None
    # languages
    targets: tuple[str, ...] = ("en",)  # an overlay each
    # Distinguish an explicit opt-out from an unset second language.
    second_languages: dict[str, str] = field(default_factory=dict)
    no_second_language: tuple[str, ...] = ()
    spoken_language: str | None = None  # None: detect
    # Convert locally. None follows the script selected by `shows_traditional`.
    mandarin_script: str | None = None
    # With Detect, known music players can send singing for captioning
    # even when speech detection identifies only music.
    lyrics: bool = False
    preset_languages: dict[str, dict[str, str]] = field(default_factory=dict)
    """Each window's language choices by its key, as the windows' language
    menus save them (named for the presets that once held them). Missing fields follow
    the window's saved choices. An empty string means Detect or Original only."""
    preset_second_languages: dict[str, str] = field(default_factory=dict)
    """Second languages by translation language. An empty string leaves the line as is."""
    # captions: how the overlays look and when they update
    show_original: bool = True
    word_links: str = WordLinks.ARROWS.value
    colour_original_links: bool = True
    colour_translation_links: bool = True
    # Older files always coloured linked readings. Preserve that default.
    colour_reading_links: bool = True
    word_link_coverage: str = LinkChoice.EVERY.value
    text_scale: float = 1.0
    opacity: float = OPACITY  # the panel's: follows the default until changed
    show_language: bool = True
    language_label: str = LanguageLabel.ON_CHANGE.value
    fade_after: float | None = None  # seconds of quiet, None disables fading
    # Minutes to keep listening while hidden. None keeps listening indefinitely.
    pause_hidden_after: int | None = PAUSE_AFTER_MIN
    # Until explicitly changed, () lets `main.readings_by_default` enable
    # readings for every supported language except the learner's own.
    reading_lines: tuple[str, ...] = ()
    # Limit readings to words beyond the learner’s level.
    reading_past: bool = False
    # English respelling has an independent threshold switch.
    respelling_past: bool = True
    reading_system: str = ReadingSystem.PINYIN.value  # or zhuyin
    japanese_reading: str = JapaneseReading.BOTH.value
    reading_colour: str = ReadingColour.GREY.value
    caption_panel: str = "dark"
    caption_contrast: int = 0
    long_lines: str = LongLines.GROUPED.value
    # Seconds between live updates in Instant mode.
    live_update_interval: float = LIVE_UPDATE_INTERVAL_SEC
    # Maximum wait for text in any caption mode, in seconds (2 to 6).
    max_wait_for_text: float = MAX_WAIT_FOR_TEXT_SEC
    # Seconds shown text may still change (0 to 3). Zero freezes it immediately.
    text_settles_after: float = SETTLE_AFTER_SEC
    # Only languages with an explicit choice have entries.
    language_choices: dict[str, dict[str, object]] = field(default_factory=dict)
    # Older versions without this marker wrote Past known automatically
    # for added languages. Keep the legacy map for rollback, but only use
    # explicit choices when migrating global coverage.
    language_links_chosen: bool = True
    # Reset restores the known level before the first quick mark, per language.
    known_reset: dict[str, dict[str, object]] = field(default_factory=dict)
    locked: bool = False
    # On Wayland the corner of a locked caption window can still receive
    # pointer events so the learner can unlock it over another app.
    unlock_spot: bool = True
    # Explain how to unlock only on the first lock on Linux.
    unlock_told: bool = False
    overlay_geometry: dict[str, list[int]] = field(default_factory=dict)
    overlay_position: str = "bottom_centre"  # a preset, or "custom": dragged
    overlay_width: float | None = None  # a share of the screen; None: half
    theme: str = DEFAULT_THEME
    window_theme: str = "light"
    # Scales the interface on top of OS text sizing. Captions scale separately.
    interface_text_size: str = "normal"
    # Say it remembers the last side used across all windows.
    say_it_translation_first: bool = False
    # languages whose "a better voice can be added" notice was ticked
    # "Don't show again"
    better_voice_quiet: tuple[str, ...] = ()
    # Explain closing to the tray once per PC.
    tray_note_shown: bool = False
    # the main window's size (width, height) as the learner left it, opened
    # at again - kept to the screen and its minimum;
    # None: the usual first size
    main_window_size: tuple[int, int] | None = None
    # Collapse the main window sidebar to an icon-only rail.
    sidebar_collapsed: bool = False
    # Collapse the session page title and metadata block to its action row.
    session_header_collapsed: bool = False
    # "Start Polyglotic with Windows?" was asked, after a good session -
    # once only, whatever the answer
    start_with_windows_asked: bool = False
    # Offer to move the translocated macOS app only once, even if declined.
    applications_offered: bool = False
    # Dismiss the level prompt after either setting a level or choosing Not now.
    level_line_dismissed: bool = False
    # A new alpha end date triggers a new notice.
    alpha_notice_dismissed_until: str | None = None
    # A fresh install starts at its own version. Older files may omit this key.
    whats_new_seen: str | None = None
    # the account's test group, as the server last said (`welcome.cohort`);
    # None signed out or not yet known. The alpha's testers get "Report a
    # problem" with everything attached
    cohort: str | None = None
    # the planned maintenance window the server last told of (its times and
    # how far this PC's clock was ahead of the server's: core.listening.
    # maintenance's `stored`), so the app still says it after a restart while
    # the server can't be reached; empty: none
    maintenance: dict[str, object] = field(default_factory=dict)
    whole_system: bool = True  # Capture all playback until the learner picks apps.
    # the apps picked, by name (they stay on this PC): each captioned at once,
    # as a source of its own
    apps: tuple[str, ...] = ()
    # Windows can exclude only one selected app from system capture.
    everything_else: bool = False
    caption_mic: bool = False  # the user's own speech, captioned "You"
    # Device IDs stay on this PC. Use the OS default when the selection is
    # missing or the device is disconnected.
    speaker_device: str | None = None
    mic_device: str | None = None
    # Keep only the Windows build, app version and failure code when
    # per-app capture fails. Retry after an update or on explicit request.
    app_capture_fell_back: dict[str, str] = field(default_factory=dict)
    # each source's label, on this PC only - by key: an app's name, or
    # "system" (everything the PC plays), "everything_else" (beside one
    # app) or "mic": the learner's own name
    # for it (none: its own), and its colour (none: one of SOURCE_COLORS)
    source_names: dict[str, str] = field(default_factory=dict)
    source_colors: dict[str, str] = field(default_factory=dict)
    show_source: bool = True  # each caption's source above it, in its colour
    # Show the delay from speech to display and the server’s share.
    show_delay: bool = False
    # Keep caption windows above other apps (False: regular windows).
    caption_on_top: bool = True
    # Enabling dictation arms the hold key. It does not start recording.
    dictation: bool = True
    dictation_key: str = str(DEFAULT_KEY)
    # A missing hotkey uses its default. An empty string disables it.
    hotkeys: dict[str, str] = field(default_factory=dict)
    # Missing scopes use `default_scope(key)`.
    hotkey_scopes: dict[str, str] = field(default_factory=dict)
    # Keep window and line bindings separate because 0.1.x rejects the
    # whole hotkey map for one unknown name. It preserves unknown top-level keys.
    window_keys: dict[str, str] = field(default_factory=dict)
    line_keys: dict[str, str] = field(default_factory=dict)
    line_keys_on: bool = True
    # what each caption shows beside `show_original` - its translation, or
    # none in every window ("Original only", once the presets' Show); and my speech in
    # every window (True), in none (False) or as each window has it (None)
    show_translation: bool = True
    my_speech: bool | None = None
    # Settings changed since tracking began in 0.1.8. Unmarked entries
    # in FOLLOW_DEFAULT take the running version's default.
    changed: tuple[str, ...] = ()

    def second_language_of(self, target: str) -> str | None:
        """The language `target`'s lines already in it are translated into
        (its second language): the learner's choice, else English - but
        for English itself, or where none was chosen."""
        if target in self.preset_second_languages:
            second = self.preset_second_languages[target]
            return second if second and second != target else None
        chosen = self.second_languages.get(target)
        if chosen and chosen != target:
            return chosen
        if target in self.no_second_language:
            return None
        return default_second(target)

    def second_languages_for(self, targets: Iterable[str]) -> dict[str, str]:
        """Each of `targets`' second language (`second_language_of`) that
        has one, beside every one chosen."""
        return {
            target: second
            for target in dict.fromkeys(
                (*self.second_languages, *self.preset_second_languages, *targets)
            )
            if (second := self.second_language_of(target)) is not None
        }

    @property
    def learning_languages(self) -> LearningLanguages:
        """The languages being learned (Learning's list)."""
        return LearningLanguages.of(
            self.learning, self.also_learning, self.not_now_learning
        )

    def choices_for(self, code: str) -> LanguageChoices:
        """What the learner chose for the language `code` (its word
        links); the defaults where nothing was."""
        stored = self.language_choices.get(code)
        choices = LanguageChoices.from_stored(stored)
        if (
            not self.language_links_chosen
            and choices.links is LinkChoice.PAST_KNOWN
            and stored is not None
            and "links_from" not in stored
        ):
            return replace(choices, links=LinkChoice.EVERY)
        return choices

    def reset_point(self, code: str) -> Before | None:
        """Where Reset takes the language `code`'s known line back to after
        a quick mark; None: no Reset is offered."""
        stored = self.known_reset.get(code)
        return Before.from_stored(stored) if stored is not None else None

    @property
    def live_interval(self) -> float | None:
        """The live-update interval Instant follows (None: none)."""
        return self.live_update_interval

    def to_stored(self) -> dict[str, object]:
        values = asdict(self)
        for name in _LIST_FIELDS:
            values[name] = list(getattr(self, name))
        # Keep legacy key fields strictly 0.1.12-valid, `hotkeys_v2` valid for
        # 0.1.15-0.2.1, and newer hotkeys (like `record`) in `hotkeys_v3` so a
        # rollback never wipes the map or drops the newer binding on save.
        legacy: dict[str, str] = {}
        v2: dict[str, str] = {}
        v3: dict[str, str] = {}
        for name, key in self.hotkeys.items():
            if not _is_legacy_hotkey_name(name):
                v3[name] = key
            elif _is_legacy_hotkey(name, key):
                legacy[name] = key
            else:
                v2[name] = key
        values["hotkeys"] = legacy
        values[HOTKEYS_V2] = v2
        values[HOTKEYS_V3] = v3
        # Older releases reject the entire hotkey_scopes map if it holds an
        # unknown hotkey name, so keep new scopes in HOTKEY_SCOPES_V2.
        legacy_scopes: dict[str, str] = {}
        add_only_scopes: dict[str, str] = {}
        for name, scope in self.hotkey_scopes.items():
            target = legacy_scopes if _is_legacy_hotkey_name(name) else add_only_scopes
            target[name] = scope
        values["hotkey_scopes"] = legacy_scopes
        values[HOTKEY_SCOPES_V2] = add_only_scopes
        if _is_legacy_hold_key(self.dictation_key):
            values[DICTATION_V2] = None
        else:
            values["dictation_key"] = str(DEFAULT_KEY)
            values[DICTATION_V2] = self.dictation_key
        if self.history_keep_for == KeepFor.ASK.value:
            # Older releases reject Ask and fall back to Auto-save. Their
            # Never can also sweep old sessions, so keep their archive closed.
            values["history_keep_for"] = KeepFor.NEVER.value
            values["history_enabled"] = False
            values[HISTORY_ASK_ENABLED] = self.history_enabled
        values[SETTINGS_VERSION_KEY] = SETTINGS_VERSION
        return values

    @classmethod
    def from_stored(cls, stored: Mapping[str, object]) -> "AppSettings":
        """Settings from what was stored: anything missing or not valid
        takes its default. The one app an older version kept (`app_name`)
        becomes the only app picked."""
        as_filed = stored  # as the file has it, before `_migrated` fills it in
        stored = _migrated(stored)
        defaults = cls()
        found: dict[str, Any] = {}
        for f in fields(cls):
            if f.name not in stored:
                continue
            value = _valid(f.name, stored[f.name], getattr(defaults, f.name))
            if value is not _INVALID:
                found[f.name] = (
                    tuple(value)
                    if f.name in _TUPLES and isinstance(value, list | tuple)
                    else value
                )
        if "history_never_keep_from" in found:
            found["history_never_keep_from"] = tuple(
                name
                for name in found["history_never_keep_from"]
                if name not in (SOURCE_KEY_SYSTEM, SOURCE_KEY_EVERYTHING_ELSE)
            )
        ask_enabled = rollback_history_availability(as_filed)
        if ask_enabled is not None and "history_keep_for" in found:
            found["history_enabled"] = ask_enabled
            if found["history_keep_for"] == KeepFor.NEVER.value:
                found["history_keep_for"] = KeepFor.ASK.value
        for v_key in (HOTKEYS_V2, HOTKEYS_V3):
            extra_hotkeys = stored.get(v_key)
            if _hotkeys(extra_hotkeys):
                assert isinstance(extra_hotkeys, dict)
                if extra_hotkeys:
                    found["hotkeys"] = {**found.get("hotkeys", {}), **extra_hotkeys}
        hotkey_scopes_v2 = stored.get(HOTKEY_SCOPES_V2)
        if _hotkey_scopes(hotkey_scopes_v2):
            assert isinstance(hotkey_scopes_v2, dict)
            if hotkey_scopes_v2:
                found["hotkey_scopes"] = {
                    **found.get("hotkey_scopes", {}),
                    **hotkey_scopes_v2,
                }
        dictation_v2 = stored.get(DICTATION_V2)
        if _hold_key(dictation_v2, typing_in_app=True):
            found["dictation_key"] = dictation_v2
        for name, known in (
            ("window_keys", _WINDOW_KEY_NAMES),
            ("line_keys", _LINE_KEY_NAMES),
        ):
            if name in found:
                found[name] = _kept_keys(found[name], known)
        if removed_targets(stored):
            kept = tuple(t for t in found["targets"] if t not in NOT_OFFERED)
            found["targets"] = kept or defaults.targets
        if "second_languages" in found:
            found["second_languages"] = {
                t: s
                for t, s in found["second_languages"].items()
                if t not in NOT_OFFERED and s not in NOT_OFFERED
            }
        if as_filed.get("language_links_chosen") is not True and found.get(
            "language_choices"
        ):
            found["language_links_chosen"] = False
        changed = found.get("changed")
        if changed is None:
            changed = tuple(
                f.name
                for f in fields(cls)
                if f.name in as_filed
                and f.name in found
                and not _at_old_default(f.name, as_filed)
                and not (f.name == "reading_lines" and not found[f.name])
            )
            found["changed"] = changed
        for name in ("max_wait_for_text", "text_settles_after"):
            if (
                _before_built_ins_7(stored)
                and name in found
                and found[name] != 3.0
                and name not in changed
            ):
                changed = (*changed, name)
                found["changed"] = changed
        for name in FOLLOW_DEFAULT:
            if name not in changed:
                found.pop(name, None)
        apps = found.get("apps", ())
        if apps and "whole_system" not in changed:
            found["whole_system"] = False
        if "" in apps:
            found["apps"] = tuple(key for key in apps if key)
            if not found["apps"] and "whole_system" not in changed:
                found["changed"] = (*changed, "whole_system")
            if len(found["apps"]) == 1:
                found["everything_else"] = False
        old_size = _old_text_size(as_filed)
        if old_size is not None:
            found["interface_text_size"] = old_size
            if "interface_text_size" not in found["changed"]:
                found["changed"] = (*found["changed"], "interface_text_size")
        value = replace(defaults, **found)
        if "word_link_coverage" not in as_filed and value.learning is not None:
            value = replace(
                value, word_link_coverage=value.choices_for(value.learning).links.value
            )
        if "japanese_reading" not in as_filed and "reading_lines" in as_filed:
            old_lines = as_filed["reading_lines"]
            old_on = isinstance(old_lines, list | tuple) and "ja" in old_lines
            explicitly_chosen = "reading_lines" in changed
            value = replace(
                value,
                japanese_reading=(
                    JapaneseReading.KANA.value
                    if old_on
                    else (
                        JapaneseReading.BOTH.value
                        if not explicitly_chosen
                        else JapaneseReading.OFF.value
                    )
                ),
            )
        if "language_label" not in as_filed and as_filed.get("show_language") is False:
            value = replace(value, language_label=LanguageLabel.NEVER.value)
        return value

    @property
    def source_chosen(self) -> bool:
        """The learner has picked what to caption: apps, or everything the
        PC plays. Until then nothing the PC plays is captioned."""
        return self.whole_system or bool(self.apps)

    @property
    def captions_everything_else(self) -> bool:
        """Windows can exclude only one app from system capture.
        `main` checks whether per-app capture is available on this PC."""
        return self.everything_else and not self.whole_system and len(self.apps) == 1

    def source_colors_for(self, others: Iterable[str] = ()) -> dict[str, str]:
        """Each source's colour, by key: the learner's choice, or the first
        of SOURCE_COLORS no other source has."""
        captioned = [SOURCE_KEY_SYSTEM] if self.whole_system else list(self.apps)
        if self.captions_everything_else:
            captioned.append(SOURCE_KEY_EVERYTHING_ELSE)
        keys = [SOURCE_KEY_MIC, *captioned, *others]
        return colors_for(list(dict.fromkeys(keys)), self.source_colors, SOURCE_COLORS)


SECOND_BY_DEFAULT = "en"
"""English is the default second language except for English itself."""


def default_second(target: str) -> str | None:
    """`target`'s second language until the learner chooses."""
    return None if target == SECOND_BY_DEFAULT else SECOND_BY_DEFAULT


def second_languages_changes(
    value: AppSettings, chosen: Mapping[str, str | None]
) -> dict[str, object]:
    """The settings change that gives each target in `chosen` its second
    language there - None, "" or the target itself for none."""
    seconds = dict(value.second_languages)
    none = [t for t in value.no_second_language if t not in chosen]
    for target, second in chosen.items():
        seconds.pop(target, None)
        default = default_second(target)
        if not second or second == target:
            if default is not None:
                none.append(target)
        elif second != default:
            seconds[target] = second
    return {"second_languages": seconds, "no_second_language": tuple(none)}


def learning_changes(languages: LearningLanguages) -> dict[str, object]:
    """The settings a change to the languages being learned makes."""
    return {
        "learning": languages.main,
        "also_learning": languages.also,
        "not_now_learning": languages.not_now,
    }


def language_choices_changes(
    value: AppSettings, code: str, choices: LanguageChoices
) -> dict[str, object]:
    """The settings change that keeps `choices` for the language `code`."""
    kept = {k: dict(v) for k, v in value.language_choices.items() if k != code}
    stored = choices.kept_with(value.language_choices.get(code))
    if stored:
        kept[code] = stored
    return {"language_choices": kept}


def reset_point_changes(
    value: AppSettings, code: str, before: Before | None
) -> dict[str, object]:
    """The settings change that keeps `before` as where Reset takes the
    language `code` back to (None: no Reset), the others as they are."""
    kept = {k: dict(v) for k, v in value.known_reset.items() if k != code}
    if before is not None:
        kept[code] = before.to_stored()
    return {"known_reset": kept}


def with_changed(before: AppSettings, after: AppSettings) -> AppSettings:
    """Record each differing setting in `after.changed`."""
    moved = [
        f.name
        for f in fields(AppSettings)
        if f.name != "changed"
        and f.name not in after.changed
        and getattr(before, f.name) != getattr(after, f.name)
    ]
    return replace(after, changed=(*after.changed, *moved)) if moved else after


_TYPED_STORAGE_KEYS = {f.name for f in fields(AppSettings)} | _STORED_ONLY_KEYS


def foreign_settings(stored: Mapping[str, object]) -> dict[str, object]:
    """Old, future and side-section values owned outside this settings codec."""
    return {
        key: value for key, value in stored.items() if key not in _TYPED_STORAGE_KEYS
    }


def saved_file(stored: Mapping[str, object], value: AppSettings) -> dict[str, object]:
    """What a save writes: unknown keys over `ROLLBACK_MARKERS`, under today's settings."""
    return {
        **ROLLBACK_MARKERS,
        **foreign_settings(stored),
        "preset": EVERYDAY,
        **value.to_stored(),
    }


_RECORDING_VOLUME = "recording_volume"
_valid_volume = _number_in(0.0, 1.0)


class Settings(QObject):
    """The current settings: every change saved and announced."""

    changed = Signal()
    recording_volume_changed = Signal(float)

    def __init__(
        self, store: SettingsStore | None, parent: QObject | None = None
    ) -> None:
        super().__init__(parent)
        self._profile = SettingsSection(store)
        self.value = AppSettings.from_stored(self._profile.values)
        level = self._profile.values.get(_RECORDING_VOLUME)
        self.recording_volume = (
            float(level)
            if isinstance(level, int | float) and _valid_volume(level)
            else 1.0
        )

    def set_recording_volume(self, level: float) -> None:
        """Save linear amplitude separately so playback never reconfigures capture."""
        if not _valid_volume(level) or self.recording_volume == level:
            return
        self.recording_volume = level
        self._profile.save_document(
            lambda current: {**current, _RECORDING_VOLUME: level}, honor_empty=True
        )
        self.recording_volume_changed.emit(level)

    def update(self, **changes: object) -> None:
        """Update selected settings and record every explicit change."""
        new = replace(self.value, **changes)  # type: ignore[arg-type]
        if new != self.value:
            self.change(with_changed(self.value, new))

    def choose_held_history(self, choice: KeepFor) -> None:
        """Remember a learner's explicit choice even when it is already displayed."""
        new = replace(self.value, history_keep_for=choice.value)
        self.change(with_changed(self.value, new), confirm_history=True)

    def change(self, new: AppSettings, *, confirm_history: bool = False) -> None:
        """The settings become `new`, saved in the file and announced:
        `update` for a few settings, or the whole value."""
        if new == self.value and not confirm_history:
            return
        self.value = new

        def encode(stored: Mapping[str, object]) -> dict[str, object]:
            written = saved_file(stored, new)
            return confirm_history_choice(written) if confirm_history else written

        self._profile.save_document(encode, honor_empty=True)
        self.changed.emit()
