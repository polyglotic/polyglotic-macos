"""The settings the interface offers, remembered through the `SettingsStore`
port.

`AppSettings` lists every setting with its default - the proof of
concept's `settings.py` catalogue, without its model, translator,
assistant and Discord keys - and reads stored values leniently: a value
missing, of the wrong type or out of range falls back to its default, so
an old or hand-edited file never stops the app. `Settings` holds the
current ones, saves every change and says so (`changed`).

What reaches the server (spoken language, targets, second languages,
live translation) is `main`'s to turn into the connection's
`ListeningSettings`, and the caption windows' look (`main.caption_look`);
capture reads the source choice. Keys only today's overlays used
(`targets`, `text_scale`, `overlay_geometry`, `overlay_position`,
`overlay_width`) stay: the new interface's settings migration reads them
once, and an older app run afterwards still finds them (polyglotic-hq
RELEASING.md section 5). Holds no caption text.
"""

import re
from collections.abc import Callable, Iterable, Mapping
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
from polyglotic_desktop.core.learning.languages import FULL, LearningLanguages
from polyglotic_desktop.core.learning.levels import LanguageChoices, LinkChoice
from polyglotic_desktop.core.listening.clip_limits import CLIPPING_DEFAULT
from polyglotic_desktop.core.listening.dictation_keys import (
    DEFAULT_KEY,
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
from polyglotic_desktop.core.listening.hidden import PAUSE_AFTER_MIN, PAUSE_CHOICES
from polyglotic_desktop.core.listening.hotkeys import (
    LIVE_SPACE,
    Hotkey,
    HotkeyScope,
)
from polyglotic_desktop.core.listening.hotkeys import RETIRED as RETIRED_HOTKEYS
from polyglotic_desktop.core.listening.hotkeys import refusal as hotkey_refusal
from polyglotic_desktop.core.listening.line_keys import LineKey
from polyglotic_desktop.core.listening.settling import (
    SETTLE_AFTER_SEC,
    SETTLE_RANGE,
)
from polyglotic_desktop.core.listening.sources import colors_for
from polyglotic_desktop.core.listening.timing import (
    LIVE_UPDATE_INTERVAL_SEC,
    MAX_WAIT_FOR_TEXT_SEC,
    MAX_WAIT_RANGE,
)
from polyglotic_desktop.core.listening.window_actions import WindowAction
from polyglotic_desktop.ports.settings import SettingsStore
from polyglotic_desktop.ui.languages import NOT_OFFERED
from polyglotic_desktop.ui.theme import (
    DEFAULT_THEME,
    SOURCE_COLORS,
    THEMES,
    WINDOW_THEMES,
)

TEXT_SCALES = (0.7, 2.0)
MAX_SOURCE_NAME = 40  # characters in a source's label
SOURCE_KEY_SYSTEM, SOURCE_KEY_MIC = "system", "mic"  # beside apps' names
SOURCE_KEY_EVERYTHING_ELSE = "everything_else"  # beside the one app picked
SOURCE_KEY_SAMPLE = "sample"  # Home's sample, while it's on (polyglotic-hq 176)
_COLOR = re.compile("#[0-9a-f]{6}")
_LANGUAGE_CODE = re.compile("[a-z]{2,3}(_[A-Z]{2})?")  # an interface language
_LEARNED_CODE = re.compile("[a-z]{2,3}")  # a language learned (`learned_code`)
LIVE_INTERVALS = (0.5, 20.0)  # seconds, with Live updates
ORIGINAL_COLOR = "#ffffff"  # white is what was said, in its own language
TRANSLATION_COLOR = "#ffd76e"  # yellow is always a translation
BACKGROUND_COLOR = "#0a0c10"  # the panel behind the text, near black
OPACITY = 0.88
"""How solid the panel is by default: the least at which what was said
and its translation reach 7:1 against it over a white scene behind it,
and the pinyin above them too (polyglotic-hq 584; the user, 2026-11-21:
"Default brightness / vibrance / contrast for everyday mode is not
readable enough"). At 0.72, until then, the translation was at 5.8:1."""
OLD_OPACITY = 0.72
"""The panel's default before 584: a file without the record of changes
holding it can't say it was chosen (`_at_old_default`)."""
# today's overlays' places: presets, or where the learner put them
# ("custom"); and their width, as a share of the screen's
POSITIONS = ("bottom_left", "bottom_centre", "top_centre", "custom")
# how a new caption arrives in the new interface's caption windows (its
# `views.arrivals.Arrival`'s values, which ui can't import)
ARRIVALS = ("step_and_slide", "step")
# the app's own text size, Settings > App (the new interface's
# `style.APP_TEXT_SIZES`' keys, which ui can't import; decisions 0084, 0244)
APP_TEXT_SIZES = ("smaller", "normal", "larger", "largest")
OLD_TEXT_SIZE = "app_text_size"
"""Where 0.1.9 and before kept the app's text size, on their steps (0.9,
1.0, 1.2, 1.45): read once, never written, so a version before them still
finds its own after a rollback (`interface_text_size`; decision 0244)."""
OLD_TEXT_SIZES = {"smaller": "smaller", "larger": "normal", "largest": "larger"}
"""A text size 0.1.9 or before kept, chosen, as the nearest of today's
steps by its size on screen (decision 0244): its Smaller (0.9) is today's
Smaller (1.0), its Larger (1.2) today's Normal (1.3) and its Largest
(1.45) today's Larger (1.45). Its Normal (1.0) isn't here: every file
held it, chosen or not, so it follows today's default (polyglotic-hq
524)."""
MANDARIN_SCRIPTS = ("simplified", "traditional")
"""How Mandarin's captions are written (`mandarin_script`)."""
TRANSCRIPT_LENGTHS = ("newest", "three_hours", "session")
"""How far back a transcript's list may go: `TranscriptLength`'s values."""
SIDE_PANEL_TABS = ("saved", "words", "transcript")
"""Which tab the caption side panel opens on (default: "saved"; 3 tabs)."""
FIRST_RUN_STEPS = ("consent", "done")
"""Where first-run set-up resumes after step 1's language relaunch, or done
once set-up finishes (polyglotic-hq 658)."""
WIDTH_SHARES = (0.2, 1.0)
OLD_LIVE_DEFAULT = 1.5  # the interval before there were caption modes
# Add-only keys for bindings 0.1.12 rejects (polyglotic-hq 977; RULES #8):
# legacy keys keep only values 0.1.12 accepts so rolling back never resets
# `hotkeys` or hold keys.
HOTKEYS_V2 = "hotkeys_v2"
DICTATION_V2 = "dictation_key_v2"
_STORED_ONLY_KEYS = frozenset(
    {
        HOTKEYS_V2,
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
"""The retired Video mode's settings (polyglotic-hq 2401), among `RETIRED`."""
DORMANT_RETIRED_KEYS = frozenset(
    {
        "caption_arrival",
        # Live translation follows the visible rows. Keep the old switch for rollback.
        "translate_live",
        # Old recognition-only hints stay for rollback and are never sent (1871).
        "spelling_hints",
        # The caption and Transcript renderers use the fixed technical values.
        "link_detail",
        "link_line",  # underline thickness (F14)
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
        # The spoken word's class was used for both ends of each link.
        # Off for new and existing settings until the taggers agreed (799).
        "colour_links_by_word_class",
        # 0.1.7's previews had one switch for both rows (395, 431). The
        # rollback reader keeps off as off even when both default on (446).
        "link_words_coloured",
        "said_in_link_colours",  # what was said's linked words (431, 446)
        "translation_in_link_colours",  # the translation's (431, 446)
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
        # the presets (polyglotic-hq 556, 587, 638)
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
        # the recording-mode chooser, replaced by Clipping and Record (2875):
        # every older file opens with Clipping on (#350)
        "audio_clip_mode",
        *RETIRED_VIDEO_KEYS,
        *DORMANT_RETIRED_KEYS,
    }
)
"""Settings 0.2.0 retired with the presets, every timing but Instant and
Video (polyglotic-hq DECISIONS #325, 2401; 1663's rule, its map's section
1): never removed from the file and never checked. Each is a key
`AppSettings` doesn't know, so `Settings` keeps it as filed - the presets'
maps whole - and writes it back on every save, for a rollback. Only a file
on another preset than Everyday is read, for Everyday's values as saved
(`_on_everyday`)."""
EVERYDAY = "everyday"
"""The one setup 0.2.0 keeps: 0.1.x's Everyday preset, on Instant (the
founder, 2026-12-06: "Basically just want everyday mode left over on
instant")."""
OTHER_BUILT_INS = frozenset({"conversation", "learning", "video"})
"""0.1.x's other built-in presets (Video until 2401); the learner's own,
Custom among them, are in the file's `own_presets`."""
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
`use_presets.PRESET_SETTINGS` less the retired timings). Choosing a preset
copied its values into these flat settings, so a file on another preset
reads them from Everyday's instead (`_on_everyday`)."""
ROLLBACK_MARKERS: Mapping[str, object] = {"preset": "everyday", "built_ins": 7}
"""Two retired keys a file without them is saved with, as 0.1.x's writer
saved every file (its default preset, its built-ins' version 7): the last
release then reads the file as one of its own, the flat values Everyday's
as edited - never as one from before the presets, which it would move into
a Custom preset with its older defaults (a fade after 4 s for "never").
A file's own `built_ins` is kept as filed; its preset is always saved as
Everyday (`saved_file`; polyglotic-hq 2301)."""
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
"""The settings that follow the app's default until changed on this PC
(`AppSettings.changed`) - turned on for a new learner by polyglotic-hq 478
(the user, 2026-11-18: "Default all functional features as on") and 484
(everything the PC plays: "Make the first time launch easier, everything
the PC plays should be [the default]"); the live-update interval, 1.0 s
since polyglotic-hq 494 (DECISIONS.md #211; 1.5 before:
`OLD_LIVE_DEFAULT`, never counted as changed); and the reading lines, on
over every language but the learner's own (the user, 2026-11-18: "default
pinyin/script assistance on for next release"; polyglotic-hq 511) - in a
file from before the record too, where none were on (`[]`, what an
untouched file holds; `from_stored`); the app's text size, larger by
default since polyglotic-hq 524 (decision 0244: one chosen before keeps
its size, `OLD_TEXT_SIZES`); and the readings' colour, grey since
polyglotic-hq 532 (its word link's before); and how solid the panel is,
0.88 since polyglotic-hq 584 (0.72 before: `OLD_OPACITY`, never counted
as changed). Another setting is kept as stored, as before. A name added here later follows its new default
only where the record began before it was changed."""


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
    # Open the kept session page when a caption window closes (3041; RULES #58).
    open_transcript_on_close: bool = True
    # Clipping (#349, #350): a live Save keeps that sentence's clip. Record,
    # which keeps the session's audio in History, is separate.
    audio_clipping: bool = CLIPPING_DEFAULT.value == "on"
    audio_clip_notice_seen: bool = False
    # the language being learned, whose learning data runs: "zh" or "en"
    # (core.learning.languages' FULL); None until chosen on Learning - the
    # first run asks none (polyglotic-hq 293) - and a change applies from
    # the next start. With it,
    # on Learning, the others learned too, in the order added (any caption
    # language's code), and those a lookup asked about once and was told
    # "Not now" (core.learning.languages.LearningLanguages)
    learning: str | None = None
    also_learning: tuple[str, ...] = ()
    not_now_learning: tuple[str, ...] = ()
    # the interface's own language ("en", "zh_CN"; ui.interface_language) -
    # None: Windows'. Chosen as first-run step 1 or in Settings (decision 0034, 658)
    interface_language: str | None = None
    # first-run progress kept across the language relaunch (polyglotic-hq 658):
    # "consent" resumes at step 2; "done" once first run finished; None before
    first_run_step: str | None = None
    # languages
    targets: tuple[str, ...] = ("en",)  # an overlay each
    # each target's second language as chosen (target -> second); one not
    # chosen is English's, but English's own (`SECOND_BY_DEFAULT`), and
    # the targets chosen to have none where that would be English
    # (`second_language_of`; polyglotic-hq 555)
    second_languages: dict[str, str] = field(default_factory=dict)
    no_second_language: tuple[str, ...] = ()
    spoken_language: str | None = None  # None: detect
    # Mandarin's captions in "simplified" or "traditional" characters,
    # converted on this PC (polyglotic-hq 375); None: like this PC -
    # Traditional on a Taiwan or Hong Kong Windows (`shows_traditional`)
    mandarin_script: str | None = None
    # the Lyrics switch (polyglotic-hq 595, DECISIONS.md #248; decision
    # 0287): a known music player heard on Detect is heard in songs mode -
    # singing sent even where speech detection hears only music
    # (`core.listening.songs`). Off by default: music or singing alone gives
    # no captions until the learner turns it on
    lyrics: bool = False
    preset_languages: dict[str, dict[str, str]] = field(default_factory=dict)
    """Each window's language choices by its key, as the windows' language
    menus save them (named for the presets that once held them). Missing fields follow
    the window's saved choices. An empty string means Detect or Original only."""
    preset_second_languages: dict[str, str] = field(default_factory=dict)
    """Second languages by translation language. An empty string leaves the line as is."""
    # captions: how the overlays look and when they update
    show_original: bool = True
    # on for a new learner (polyglotic-hq 478): the links with their lines,
    # as a caption window's word links button turns them on (446)
    word_links: str = WordLinks.ARROWS.value
    colour_original_links: bool = True
    colour_translation_links: bool = True
    # readings (pinyin, furigana) in their word link's colour: on, as they
    # were before the switch, so a file without it reads as on (2866)
    colour_reading_links: bool = True
    word_link_coverage: str = LinkChoice.EVERY.value
    text_scale: float = 1.0
    opacity: float = OPACITY  # the panel's: follows the default until changed
    show_language: bool = True
    language_label: str = LanguageLabel.ON_CHANGE.value
    fade_after: float | None = None  # seconds of quiet; None: never (the default, F15)
    # how a new caption arrives: "step_and_slide" (the default) or "step"
    # (ui_next.views.arrivals; polyglotic-hq DECISIONS.md #104)
    # a hidden caption window: minutes it still listens (None: always), and
    # whether it comes back when its app's speech starts (polyglotic-hq 335)
    pause_hidden_after: int | None = PAUSE_AFTER_MIN
    # the languages with a reading line over their text ("zh": pinyin above
    # Chinese), and its size (core.listening.display; polyglotic-hq 369).
    # Until changed (`FOLLOW_DEFAULT`) every language with one but the
    # learner's own (`main.readings_by_default`; polyglotic-hq 511): () here
    # is "not chosen", not "none"
    reading_lines: tuple[str, ...] = ()
    # only over the words past what the learner knows: off - readings over
    # every word, as the user's picture shows (2026-11-18, DECISIONS #206)
    reading_past: bool = False
    # English's respelling only over the words past what the learner knows:
    # its own choice, on at first (polyglotic-hq 511, DECISIONS #200)
    respelling_past: bool = True
    # the reading line's colour: its line's, its word link's or one picked
    # (`reading_custom_color`); and linked words in their link's colour (395)
    reading_system: str = ReadingSystem.PINYIN.value  # or zhuyin (395)
    japanese_reading: str = JapaneseReading.BOTH.value
    # grey, its word link's where one joins it (532; the link's, else its
    # line's, since 446); follows the default until changed (`FOLLOW_DEFAULT`)
    reading_colour: str = ReadingColour.GREY.value
    # how strongly captions stand out, soft to crisp, and how vivid their
    # colours are, muted to vivid: -100 to 100 each, 0 the look as it was
    # (ui_next.views.tone; polyglotic-hq 481)
    caption_panel: str = "dark"
    caption_contrast: int = 0
    long_lines: str = LongLines.GROUPED.value
    # seconds, with Instant; follows the default until changed
    # (`FOLLOW_DEFAULT`; 1.5 until polyglotic-hq 494)
    live_update_interval: float = LIVE_UPDATE_INTERVAL_SEC
    # the longest wait for text, in every caption mode: speech never runs
    # longer than this many seconds without a line on screen (2 to 6;
    # core.listening.timing's `max_wait`, polyglotic-hq 277)
    max_wait_for_text: float = MAX_WAIT_FOR_TEXT_SEC
    # how long shown text may still change, in seconds (0 to 3; 0: never
    # once shown - core.listening.settling's `SETTLE_RANGE`, polyglotic-hq
    # 309, decision 0099)
    text_settles_after: float = SETTLE_AFTER_SEC
    # Retired word-introduction modes. Kept as raw keys, so editing and saving
    # an old file does not rewrite the learner's choice.
    # Off by default. Both keys follow the default only until explicitly changed,
    # preserving a learner's 0.1.13 choice (`FOLLOW_DEFAULT`).
    # what the learner chose for each language they learn, by its code
    # (core.learning.levels.LanguageChoices, read leniently): the learning
    # window's size. Only languages with a choice; {} none (polyglotic-hq 323)
    language_choices: dict[str, dict[str, object]] = field(default_factory=dict)
    # Older versions without this marker wrote Past known automatically
    # for added languages. Keep the legacy map for rollback, but only use
    # explicit choices when migrating global coverage.
    language_links_chosen: bool = True
    # the learning load's rules for each language learned, by its code, as
    # versions before 0.2.0 kept them: the load went with Learning's card
    # (1872, DECISIONS #301), and what a file has here stays, unread
    # where each language learned goes back to on Learning's Reset after
    # "Mark the first N words known" (core.learning.first_known.Before, read
    # leniently): its known line before the first quick mark; {} none was
    # set. Only languages with a Reset offered (polyglotic-hq 342)
    known_reset: dict[str, dict[str, object]] = field(default_factory=dict)
    locked: bool = False
    # Linux on a Wayland desktop: a locked caption window's corner keeps taking
    # the mouse, so resting on its lock offers Unlock over another app's
    # window (`UnlockSpot.catch`; polyglotic-hq 570, DECISIONS #243 item 6).
    # Not in Settings: a switch to take it out again if it gets in the way
    unlock_spot: bool = True
    # Linux: the first lock said at length how to unlock again (polyglotic-hq
    # 570; `main.tell_how_to_unlock`)
    unlock_told: bool = False
    overlay_geometry: dict[str, list[int]] = field(default_factory=dict)
    # the display: the captions' font and colours, the panel behind them,
    # where the overlays go and how wide (project 054)
    # each captioned language's face, by its code: a family, "" its default;
    # a language not named takes `caption_font` (polyglotic-hq 482). Absent
    # or "" entries follow the current default (so upgrading to 952 moves
    # untouched Chinese defaults to the platform's plain CJK UI face), while
    # explicit family names (e.g. brush/kai choices or Quiet/Paper looks) stay.
    overlay_position: str = "bottom_centre"  # a preset, or "custom": dragged
    overlay_width: float | None = None  # a share of the screen; None: half
    # the main window (Settings, Appearance): its theme - "margin", "glaze" or
    # "signal" (project 098) - and light or dark: "system", "light" or "dark"
    theme: str = DEFAULT_THEME
    window_theme: str = "light"
    # the app's own text size (Settings > App), on top of Windows' Text size:
    # "smaller", "normal", "larger" or "largest" - every window of the app
    # but the captions, which keep their own (polyglotic-hq 292). On the
    # steps of decision 0244, larger than 0.1.9's (`OLD_TEXT_SIZE`, their
    # key): follows the default until changed (`FOLLOW_DEFAULT`)
    interface_text_size: str = "normal"
    # how far back each transcript window's list goes (Settings > App): the
    # newest 1,000 lines, the last three hours or the whole session -
    # `ui_next.views.transcript.TranscriptLength`'s values (polyglotic-hq 334)
    # Quit asks to save a transcript of more than 300 lines that isn't saved,
    # with three hours or the whole session kept; "Don't ask again" turns it
    # off, Settings > App > Transcripts back on (polyglotic-hq 334)
    # Say it reads a selection's translation first, not what was said: the
    # side used last, remembered app-wide (polyglotic-hq 495)
    say_it_translation_first: bool = False
    # languages whose "a better voice can be added" notice was ticked
    # "Don't show again" (polyglotic-hq 518)
    better_voice_quiet: tuple[str, ...] = ()
    # the tray said once that closing the main window keeps the app running
    # there (polyglotic-hq 135, finding 10): never again on this PC
    tray_note_shown: bool = False
    # the main window's size (width, height) as the learner left it, opened
    # at again - kept to the screen and its minimum (polyglotic-hq 586);
    # None: the usual first size
    main_window_size: tuple[int, int] | None = None
    # "Start Polyglotic with Windows?" was asked, after a good session -
    # once only, whatever the answer (polyglotic-hq 176)
    start_with_windows_asked: bool = False
    # on a Mac, "Move Polyglotic to Applications?" was asked, the app run
    # from macOS's temporary copy - once only, whatever the answer
    # (polyglotic-hq 433, decision 0205)
    applications_offered: bool = False
    # Home's line asking for the level (the first run doesn't: polyglotic-hq
    # 293) was answered Not now - never again; setting the level ends it too
    level_line_dismissed: bool = False
    # Home's notice of the alpha's end was dismissed for this end date (as
    # the server wrote it): hidden until then; a new date is a new notice
    # (polyglotic-hq 1353, 2064)
    alpha_notice_dismissed_until: str | None = None
    # the version whose release notes the learner has seen: Home's What's
    # new card shows each newer version's after an update, until it's
    # closed; a fresh install starts at its own (polyglotic-hq 345,
    # `core.releases.notes`). None: kept by no version yet (0.1.5 and before)
    whats_new_seen: str | None = None
    # the account's test group, as the server last said (`welcome.cohort`);
    # None signed out or not yet known. The alpha's testers get "Report a
    # problem" with everything attached (polyglotic-hq 275)
    cohort: str | None = None
    # the planned maintenance window the server last told of (its times and
    # how far this PC's clock was ahead of the server's: core.listening.
    # maintenance's `stored`), so the app still says it after a restart while
    # the server can't be reached; empty: none (polyglotic-hq 319)
    maintenance: dict[str, object] = field(default_factory=dict)
    # audio: what's listened to - everything the PC plays for a new learner,
    # from the first launch until they pick apps (polyglotic-hq 484, the
    # user, 2026-11-18; it was nothing until they picked, DECISIONS.md #25,
    # until then). Follows the default until changed (`FOLLOW_DEFAULT`), so
    # a learner from 0.1.7 or before keeps what they had
    whole_system: bool = True  # everything the PC plays, not chosen apps
    # the apps picked, by name (they stay on this PC): each captioned at once,
    # as a source of its own
    apps: tuple[str, ...] = ()
    # Call apps whose first-capture notice was shown, kept on this PC.
    # everything else the PC plays too, in a window of its own - with one
    # app picked only (`captions_everything_else`; DECISIONS.md #59)
    everything_else: bool = False
    caption_mic: bool = False  # the user's own speech, captioned "You"
    # which speakers everything the PC plays is heard from, and which mic
    # is captioned (and dictation's): the OS's id for each, kept on this PC
    # only (polyglotic-hq 372) - None: Windows' default, also used while
    # the one chosen isn't plugged in
    speaker_device: str | None = None
    mic_device: str | None = None
    # capturing apps one by one failed on this PC, where Windows doesn't
    # promise it (Windows 10 version 2004 to 22H2; decision 0076): the
    # Windows build and app version it failed with ("windows", "app") and
    # why ("why": Windows' code, "no answer" or "silent") - content-free.
    # Empty: it didn't, or it's tried again (a Windows or app update, or
    # Home's "Try apps again")
    app_capture_fell_back: dict[str, str] = field(default_factory=dict)
    # each source's label, on this PC only - by key: an app's name, or
    # "system" (everything the PC plays), "everything_else" (beside one
    # app) or "mic": the learner's own name
    # for it (none: its own), and its colour (none: one of SOURCE_COLORS)
    source_names: dict[str, str] = field(default_factory=dict)
    source_colors: dict[str, str] = field(default_factory=dict)
    show_source: bool = True  # each caption's source above it, in its colour
    # each caption's delay on the line above it: from its speech's start and
    # end to shown, and the server's share (polyglotic-hq 271; the tray's
    # "Show each caption's delay"). For finding out why captions come late.
    show_delay: bool = False
    # dictation (polyglotic-hq 283, decision 0073): on for a new learner
    # (478; off until turned on before) - the mic is sent only while
    # `dictation_key` (a DictationKey as kept:
    # "right_ctrl", "ctrl+alt+d", 283's "insert"...; polyglotic-hq 289) is
    # held; heard as `dictation_language` - None: whatever language is
    # detected, each hold; else that one, forced (one of the speech model's,
    # DICTATION_LANGUAGES); English in Australian spelling if
    # `dictation_australian`
    dictation: bool = True
    dictation_key: str = str(DEFAULT_KEY)
    # each hotkey's key (polyglotic-hq 567, 966; decision 0273), by its name
    # (`core.listening.hotkeys.Hotkey`: "lock", "live"...): a DictationKey as
    # kept ("ctrl+alt+l", "f9", "space"), or "" for none; a hotkey not in it
    # has its default (Ctrl+Alt+L, P, H and Space for live; the rest none)
    hotkeys: dict[str, str] = field(default_factory=dict)
    # each hotkey's scope (polyglotic-hq 966), by its name: "app" (In
    # Polyglotic's windows) or "everywhere"; missing uses `default_scope(key)`
    hotkey_scopes: dict[str, str] = field(default_factory=dict)
    # 0.2.0's keys, kept apart from `hotkeys` so 0.1.x (which refuses that
    # whole map for one name it doesn't know) never meets them, and carries
    # them unchanged as keys it doesn't know (1801 DEEP-3, decision 3; RULES
    # #8). Each window key by its window action's name
    # (`core.listening.window_actions.WindowAction`: "find", "side_panel",
    # "open"...), each line key by its name (`core.listening.line_keys.
    # LineKey`: "save", "copy"...): a DictationKey as kept, or "" for none; a
    # name not in them has its default. `line_keys_on`: the Line keys switch.
    window_keys: dict[str, str] = field(default_factory=dict)
    line_keys: dict[str, str] = field(default_factory=dict)
    line_keys_on: bool = True
    # what each caption shows beside `show_original` - its translation, or
    # none in every window ("Original only", once the presets' Show); and my speech in
    # every window (True), in none (False) or as each window has it (None)
    show_translation: bool = True
    my_speech: bool | None = None
    # the settings changed on this PC since this record began (0.1.8), by
    # name - by the learner, or by the app for them: a switch that follows
    # the app's default (`FOLLOW_DEFAULT`) and isn't here takes the default
    # of the version running. Settings from before the record count as all
    # changed: they can't say which were (polyglotic-hq 478, decision 0220)
    changed: tuple[str, ...] = ()

    def second_language_of(self, target: str) -> str | None:
        """The language `target`'s lines already in it are translated into
        (its second language): the learner's choice, else English - but
        for English itself, or where none was chosen (polyglotic-hq 555)."""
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
        a quick mark; None: no Reset is offered (polyglotic-hq 342)."""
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
        # Keep legacy key fields strictly 0.1.12-valid so a rollback never makes
        # 0.1.12 reject the whole `hotkeys` map or reset hold keys (977).
        legacy: dict[str, str] = {}
        add_only: dict[str, str] = {}
        for name, key in self.hotkeys.items():
            selected = legacy if _is_legacy_hotkey(name, key) else add_only
            selected[name] = key
        values["hotkeys"] = legacy
        values[HOTKEYS_V2] = add_only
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
            # A different valid retention value can be a choice from 0.1.x.
            if found["history_keep_for"] == KeepFor.NEVER.value:
                found["history_keep_for"] = KeepFor.ASK.value
        # Overlay 0.1.13's add-only key fields over the legacy ones (977).
        hotkeys_v2 = stored.get(HOTKEYS_V2)
        if _hotkeys(hotkeys_v2):
            assert isinstance(hotkeys_v2, dict)
            if hotkeys_v2:
                found["hotkeys"] = {**found.get("hotkeys", {}), **hotkeys_v2}
        dictation_v2 = stored.get(DICTATION_V2)
        if _hold_key(dictation_v2, typing_in_app=True):
            found["dictation_key"] = dictation_v2
        # 0.2.0's keys are read entry by entry: one read wrong loses only
        # itself (1801 DEEP-3), unlike `hotkeys`
        for name, known in (
            ("window_keys", _WINDOW_KEY_NAMES),
            ("line_keys", _LINE_KEY_NAMES),
        ):
            if name in found:
                found[name] = _kept_keys(found[name], known)
        # Languages that were offered once and aren't now (DECISIONS.md #40):
        # off the choices, and the default if that leaves none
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
        # a switch nobody changed follows today's default (478); settings
        # without the record (0.1.7 and before, or not valid) can't say
        # which were changed, so each valid one they hold counts as changed -
        # but no reading lines (`[]`), which every untouched file holds: they
        # were never on by default, so they follow it now (polyglotic-hq 511,
        # the user, 2026-11-18: "default pinyin/script assistance on"). A
        # learner who turned them on and off again before can't be told apart

        # Keep format markers for retired and future settings so an
        # unrelated save remains byte-equivalent. Default-following checks
        # only ask for their own names, so foreign markers are harmless.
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
        # Before these timing values followed defaults, every file contained
        # 3 seconds. A different valid value was a learner choice and stays;
        # an untouched 3 follows today's quicker defaults.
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
        # what's captioned is one choice (484): apps picked by a learner who
        # never chose everything the PC plays - in a record begun while its
        # default was off, or a file without it - are captioned, not everything
        if found.get("apps") and "whole_system" not in changed:
            found["whole_system"] = False
        # a text size 0.1.9 or before kept on its steps, chosen: the nearest
        # of today's, and a choice (decision 0244; its Normal follows today's)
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
        # Files from before the four-way choice stored the Furigana switch
        # in reading_lines. Only its change marker distinguishes an explicit
        # off from the empty placeholder every old file contained. Unchosen
        # old values follow today's Both default; chosen values preserve the
        # old on/off state. In new files japanese_reading is authoritative.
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
        """Everything else the PC plays is captioned, in a window of its
        own beside the one app picked: Windows leaves only one app out of a
        capture, so only with one app (polyglotic-hq DECISIONS.md #59). Not
        with everything the PC plays, nor where apps can't be captioned on
        their own (older Windows 10, or where trying it failed: decision
        0076) - `main` checks that."""
        return self.everything_else and not self.whole_system and len(self.apps) == 1

    def source_colors_for(self, others: Iterable[str] = ()) -> dict[str, str]:
        """Each source's colour, by key: the learner's choice, or the first
        of SOURCE_COLORS no other source has - handed out to the mic (blue,
        as "You" always was), then what's captioned (everything the PC
        plays, or the apps picked and everything else), then `others`, in
        that order."""
        captioned = [SOURCE_KEY_SYSTEM] if self.whole_system else list(self.apps)
        if self.captions_everything_else:
            captioned.append(SOURCE_KEY_EVERYTHING_ELSE)
        keys = [SOURCE_KEY_MIC, *captioned, *others]
        return colors_for(list(dict.fromkeys(keys)), self.source_colors, SOURCE_COLORS)


SECOND_BY_DEFAULT = "en"
"""Every target's second language until the learner chooses, but
English's own (polyglotic-hq 555; the user, 2026-11-20: "Default secondary
language caption to english once their language has been selected"): a
learner reading Japanese captions sees what is already said in Japanese
translated into English, and one reading English sees no second line."""


def default_second(target: str) -> str | None:
    """`target`'s second language until the learner chooses."""
    return None if target == SECOND_BY_DEFAULT else SECOND_BY_DEFAULT


def second_languages_changes(
    value: AppSettings, chosen: Mapping[str, str | None]
) -> dict[str, object]:
    """The settings change that gives each target in `chosen` its second
    language there - None, "" or the target itself for none. The default
    isn't kept as a choice, so it follows the app's; none is kept only where
    the default has one (`no_second_language`). Other targets' stay."""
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
    """The settings a change to the languages being learned makes. The
    main one applies from the next start."""
    return {
        "learning": languages.main,
        "also_learning": languages.also,
        "not_now_learning": languages.not_now,
    }


def language_choices_changes(
    value: AppSettings, code: str, choices: LanguageChoices
) -> dict[str, object]:
    """The settings change that keeps `choices` for the language `code`:
    the other languages' as they are, what this version doesn't read for
    `code` too (an older version's window), and no entry for one with
    nothing kept."""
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


def removed_targets(stored: Mapping[str, object]) -> tuple[str, ...]:
    """The target languages a stored setting names that aren't offered any
    more, in the order stored."""
    targets = stored.get("targets")
    if not _languages(targets):
        return ()
    assert isinstance(targets, list | tuple)
    return tuple(t for t in targets if t in NOT_OFFERED)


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
    """A setting a file without the record of changes holds at a default
    that can't have been a choice: the live-update interval at 1.5 s, which
    every version before the record saved, chosen or not - so it follows
    today's (1.0 s, polyglotic-hq
    494); and the panel at 72 %, saved by every version before 584 - so
    it follows today's 88 %."""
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
    """A file on another preset than Everyday - a built-in or one of the
    learner's own - lands on Everyday's values as last saved: its own
    changes (`preset_values["everyday"]`, only read) over the app's
    defaults, the record of changes naming the ones it saved and no other
    preset setting that follows the default, as 0.1.x's `chosen` did. A
    preset the file doesn't have reads as Everyday with the flat values, as
    0.1.x's `from_flat` read it. The presets' maps stay as filed (`RETIRED`;
    polyglotic-hq 2301, the founder, 2026-12-06)."""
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


def _is_legacy_hotkey(name: str, text: str) -> bool:
    """Whether 0.1.12's `_hotkeys` accepts `name: text`."""
    if name not in _HOTKEY_NAMES:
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
    """Hotkeys' keys by their names (polyglotic-hq 567): each a hotkey's,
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
    """Hotkeys' scopes by their names (polyglotic-hq 966): each a hotkey's,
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
    alone). Window actions have no key rule of their own
    (`window_actions.resolve` only decides at a press), so theirs is the
    hotkeys' one. One entry read wrong loses only itself."""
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


def with_changed(before: AppSettings, after: AppSettings) -> AppSettings:
    """`after`, with every setting that differs from `before` named in its
    record of changes (`AppSettings.changed`; 478)."""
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
    """What a save writes: the keys this version doesn't know as they were
    (`RETIRED`, a newer version's), over `ROLLBACK_MARKERS`, under today's
    settings. Its preset is always Everyday, the one 0.2.0 has, whose
    values the flat settings are (`_on_everyday`): a rollback opens on it,
    every other preset still in the maps as filed."""
    return {
        **ROLLBACK_MARKERS,
        **foreign_settings(stored),
        "preset": EVERYDAY,
        **value.to_stored(),
    }


class Settings(QObject):
    """The current settings: every change saved and announced."""

    changed = Signal()

    def __init__(
        self, store: SettingsStore | None, parent: QObject | None = None
    ) -> None:
        super().__init__(parent)
        self._profile = SettingsSection(store)
        self.value = AppSettings.from_stored(self._profile.values)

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

        # keys this version doesn't know - a newer version's, after a
        # rollback, or a retired setting's (`RETIRED`: the presets' maps
        # among them, whole) - are kept on every save, so going back and
        # forth loses nothing (polyglotic-hq project 107, 104's G11; 1663)
        def encode(stored: Mapping[str, object]) -> dict[str, object]:
            written = saved_file(stored, new)
            return confirm_history_choice(written) if confirm_history else written

        self._profile.save_document(encode, honor_empty=True)
        self.changed.emit()
