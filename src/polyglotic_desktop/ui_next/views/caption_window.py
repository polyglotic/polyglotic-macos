"""Caption window preferences, appearance and notices.

Store each source's choices separately from the joined window's geometry
so separating restores the individual placements. `views.migration` seeds
profiles that lack per-source settings.

When reading saved choices, distinguish missing values from explicit
choices. In particular, older settings files can describe a window
without saying whether the learner chose to keep it separate.

Translation sizes are independent of the caption text size. Older
files express the translation size as a share of the original, so
convert that share using the saved text size before applying changes.
"""

from collections.abc import Collection, Mapping
from dataclasses import dataclass, field, replace
from enum import StrEnum

from polyglotic_desktop.core.learning.levels import LinkChoice
from polyglotic_desktop.core.listening.captions import Language
from polyglotic_desktop.core.listening.display import (
    JapaneseReading,
    LanguageLabel,
    LinkDetail,
    LinkGap,
    LinkLine,
    LongLines,
    ReadingColour,
    ReadingSize,
    ReadingSystem,
    WordLinks,
)
from polyglotic_desktop.core.listening.hidden import PAUSE_AFTER_MIN
from polyglotic_desktop.core.listening.sources import SAMPLE
from polyglotic_desktop.core.listening.spoken import SPOKEN_LANGUAGES as SPOKEN
from polyglotic_desktop.core.listening.spoken import with_recent
from polyglotic_desktop.core.shared.tunables import tunable
from polyglotic_desktop.ui_next.views.arrivals import Arrival
from polyglotic_desktop.ui_next.views.captions import CAPTION_TEXT_SIZES, TEXT_SIZES
from polyglotic_desktop.ui_next.views.placement import DEFAULT_HEIGHT, Preset, Rect

STORED_KEY = "caption_windows"
"""The setting the windows' own choices are stored under."""

LIMIT = 3
"""Caption windows at most: one per app captioned."""

TEXT_STEP = 0.1
"""A text size step (A- / A+, Ctrl+wheel): 10 % - a caption window's from
60 to 400 % (`CAPTION_TEXT_SIZES`), a transcript's from 70 to 200 %."""
FINE_STEP = 0.05
"""A caption window's text size on its settings' slider: 5 %, to land
between A- and A+'s steps."""

TRANSLATION_SIZES = CAPTION_TEXT_SIZES
"""A translation's independent text size: 60 to 400 %, the same range as
what was said (`CAPTION_TEXT_SIZES`). Changing one never
changes the other."""

LEGACY_TRANSLATION_SHARES = (
    0.5,
    2.0,
)  # constant: legacy relative translation_size bounds
"""Range of legacy relative `translation_size` shares, kept for migrating
old settings files and writing rollback-safe legacy shares."""


ORIGINAL_ONLY = ""
"""`translate_into` for a window captioned without translation."""

_ABSENT = object()
"""A retired setting which was not present, so saving must not create it."""

DETECT = "detect"
"""A window's stored spoken language when it is Detect (the protocol's
word for it)."""
SPOKEN_LANGUAGES: tuple[str, ...] = tuple(str(code) for code in SPOKEN)
"""The spoken languages a window can name: every one the speech model can
be told (`core.listening.spoken`); any other stored value is read as the base's.
"""


@dataclass(frozen=True, slots=True)
class WindowChoices:
    """One source's preferences. Caption and translation sizes are independent.
    A missing geometry uses the default slot for the chosen preset."""

    translate_into: str = "en"
    text_size: float = 1.0
    show_mic: bool = False
    preset: Preset = Preset.BOTTOM_CENTRE
    geometry: Rect | None = None
    spoken_language: str | None = None
    translation_size: float = 1.0
    opacity: float = 0.88
    language_sizes: Mapping[Language, float] = field(default_factory=dict)
    show_pace: bool = False
    _retired_show_pace: bool | None = field(default=None, repr=False, compare=False)
    _retired_show_caption_info: object = field(
        default=_ABSENT, repr=False, compare=False
    )

    @property
    def target(self) -> Language | None:
        """The translation shown; None: Original only."""
        return Language(self.translate_into) if self.translate_into else None

    @property
    def spoken(self) -> Language | None:
        """The language its app's speech is in; None: Detect."""
        return Language(self.spoken_language) if self.spoken_language else None

    def to_stored(self) -> dict[str, object]:
        low, high = LEGACY_TRANSLATION_SHARES
        legacy_share = round(
            min(
                high,
                max(
                    low,
                    self.translation_size / max(self.text_size, CAPTION_TEXT_SIZES[0]),
                ),
            ),
            2,
        )
        stored: dict[str, object] = {
            "translate_into": self.translate_into,
            "text_size": self.text_size,
            "show_mic": self.show_mic,
            "show_pace": self.show_pace
            if self._retired_show_pace is None
            else self._retired_show_pace,
            "position": self.preset.value,
            "geometry": self.geometry.as_list() if self.geometry else None,
            "spoken_language": self.spoken_language or DETECT,
            "translation_size": legacy_share,
            "translation_text_size": self.translation_size,
            "opacity": self.opacity,
            "language_sizes": {
                str(code): size for code, size in self.language_sizes.items()
            },
        }
        if self._retired_show_caption_info is not _ABSENT:
            stored["show_caption_info"] = self._retired_show_caption_info
        return stored

    @classmethod
    def from_stored(cls, stored: object, base: "WindowChoices") -> "WindowChoices":
        """Fall back to `base` for missing or invalid choices.
        Preserve the rendered translation size when loading settings that
        lack an independent `translation_text_size`."""
        if not isinstance(stored, Mapping):
            return base
        found: dict[str, object] = {}
        language = stored.get("translate_into")
        if isinstance(language, str):
            found["translate_into"] = language
        size = text_size(stored.get("text_size"))
        if size is not None:
            found["text_size"] = size
        # a stored "mode" is left: every window is a panel, one saved as a
        # Strip too
        # Preserve show_pace for rollback without loading the retired window UI.
        if isinstance(stored.get("show_pace"), bool):
            found["_retired_show_pace"] = stored["show_pace"]
        if isinstance(stored.get("show_mic"), bool):
            found["show_mic"] = stored["show_mic"]
        # Preserve the retired switch literally for rollback without loading its UI.
        if "show_caption_info" in stored:
            found["_retired_show_caption_info"] = stored["show_caption_info"]
        else:
            found["_retired_show_caption_info"] = _ABSENT
        if stored.get("position") in {p.value for p in Preset}:
            found["preset"] = Preset(stored["position"])
        geometry = rect_from(stored.get("geometry"))
        if geometry is not None and stored.get("mode") == STRIP:
            geometry = as_panel(geometry)
        if geometry is not None or stored.get("geometry", 0) is None:
            found["geometry"] = geometry
        spoken = stored.get("spoken_language")
        if spoken == DETECT or spoken in SPOKEN_LANGUAGES:
            found["spoken_language"] = None if spoken == DETECT else spoken
        if "translation_text_size" in stored:
            independent = translation_size(stored.get("translation_text_size"))
            if independent is not None:
                found["translation_size"] = independent
        else:
            legacy = _legacy_translation_share(stored.get("translation_size"))
            if size is not None or legacy is not None:
                caption = size if size is not None else base.text_size
                share = legacy if legacy is not None else 1.0
                low, high = TRANSLATION_SIZES
                found["translation_size"] = round(
                    min(high, max(low, caption * share)), 2
                )
        opacity = panel_opacity(stored.get("opacity"))
        if opacity is not None:
            found["opacity"] = opacity
        found["language_sizes"] = {
            Language(code): size
            for code, size in _sizes(stored.get("language_sizes")).items()
        }
        return replace(base, **found)  # type: ignore[arg-type]


@dataclass(frozen=True, slots=True)
class LineChoices:
    """How every caption window lays its lines out: long lines' choice.
    What was left of the presets' menu."""

    long_lines: LongLines = LongLines.GROUPED


@dataclass(frozen=True, slots=True)
class JoinedChoices:
    """The joined window: whether the windows are joined - so a
    new app adds a column - and the joined window's own place. Each
    window's own is kept apart, for separating.

    Joined by default: a second app's window joins the first's as it
    opens; one window
    alone shows on its
    own. "Separate windows" is the learner's choice (`chosen`), kept: new
    windows then open on their own until "Join windows"."""

    on: bool = True
    preset: Preset = Preset.BOTTOM_CENTRE
    geometry: Rect | None = None
    shares: tuple[float, ...] = ()
    """Each column's share of its width, as the dividers were dragged; ()
    or another
    number of columns: equal."""
    chosen: bool = False
    """The learner joined or separated the windows: `on` is theirs, kept.
    Until then it follows the default."""

    def to_stored(self) -> dict[str, object]:
        return {
            "on": self.on,
            "chosen": self.chosen,
            "position": self.preset.value,
            "geometry": self.geometry.as_list() if self.geometry else None,
            "shares": [round(s, 4) for s in self.shares],
        }

    @classmethod
    def from_stored(cls, stored: object) -> "JoinedChoices":
        """Default to joined windows unless the learner chose otherwise.
        Older settings saved false even when the learner never joined windows.
        Use saved geometry or column widths as evidence of a previous join."""
        if not isinstance(stored, Mapping):
            return cls()
        found: dict[str, object] = {}
        if stored.get("position") in {p.value for p in Preset}:
            found["preset"] = Preset(stored["position"])
        geometry = rect_from(stored.get("geometry"))
        if geometry is not None and stored.get("mode") == STRIP:
            geometry = as_panel(geometry)
        found["geometry"] = geometry
        shares = stored.get("shares")
        if (
            isinstance(shares, list)
            and 2 <= len(shares) <= LIMIT
            and all(
                isinstance(s, int | float) and not isinstance(s, bool) for s in shares
            )
            and all(0 < s < 1 for s in shares)
        ):
            found["shares"] = tuple(float(s) for s in shares)
        on, chosen = stored.get("on"), stored.get("chosen")
        if not isinstance(chosen, bool):  # before 554
            chosen = on is True or geometry is not None or "shares" in found
        if chosen and isinstance(on, bool):
            found["on"], found["chosen"] = on, True
        return cls(**found)  # type: ignore[arg-type]


@dataclass
class StoredWindows:
    """Per-source choices and defaults for new windows.

    During `first_use`, even a source absent from the migrated profile can
    inherit shared settings. `set_up` suppresses language prompts for
    existing profiles and learners who chose a default. Keep the retired
    `declined_spoken` answers intact when saving older profiles."""

    by_key: dict[str, WindowChoices] = field(default_factory=dict)
    last: WindowChoices = field(default_factory=WindowChoices)
    first_use: bool = False
    joined: JoinedChoices = field(default_factory=JoinedChoices)
    looked_up: bool = False
    saved_line: bool = False
    opened_panel: bool = False
    pc_voice_noticed: bool = False
    recent_spoken: tuple[str, ...] = ()
    declined_spoken: dict[str, tuple[str, ...]] = field(default_factory=dict)
    reading_hinted: bool = False
    respeaking_hinted: bool = False
    set_up: bool = False
    start_like_this: bool = False
    kept_languages: dict[str, str] = field(default_factory=dict)
    """While every window shows the original only (`set_original_only`):
    each window's
    translation language from before, by
    its key, given back when translations show again."""
    pending_spoken_sizes: dict[str, float] = field(default_factory=dict)
    """Legacy original sizes waiting for the first detected language in a window."""

    def migrate_language_sizes(self) -> None:
        """Keep named languages from the last-used window first, then the rest."""
        for choices in (self.last, *self.by_key.values()):
            for code, size in (
                (choices.spoken, choices.text_size),
                (choices.target, choices.translation_size),
            ):
                if code:
                    choices.language_sizes.setdefault(code, size)  # type: ignore[attr-defined]
        self.pending_spoken_sizes = {
            key: choices.text_size
            for key, choices in self.by_key.items()
            if choices.spoken is None and choices.text_size != WindowChoices().text_size
        }

    def spoken_named(self, code: str | None) -> None:
        """A window was set to hear `code` (None: Detect): first among the
        recent ones, if it's a language."""
        self.recent_spoken = with_recent(self.recent_spoken, code)

    @property
    def first_window(self) -> bool:
        """The next window opened is a new learner's first: Use as my default
        isn't chosen and no window is kept but the sample's."""
        return not self.set_up and all(key == SAMPLE for key in self.by_key)

    def for_new(
        self,
        index: int,
        key: str = "",
        set_up: bool = False,
        music_player: bool = False,
        my_speech: bool | None = None,
    ) -> WindowChoices:
        """Inherit translation and text sizes from the last window. Speech
        defaults to Detect after migration unless `start_like_this` is set.
        Music players always start on Detect.

        During setup the first real window shows microphone input unless
        a preset overrides it. The sample always excludes the microphone."""
        first = set_up and self.first_window and key != SAMPLE
        last = self.last
        if not self.first_use:
            choices = WindowChoices(
                last.translate_into,
                last.text_size,
                translation_size=last.translation_size,
                spoken_language=last.spoken_language if self.start_like_this else None,
            )
        elif index == 0:
            choices = last
        else:
            preset = (
                Preset.BOTTOM_CENTRE if last.preset is Preset.CUSTOM else last.preset
            )
            choices = replace(last, preset=preset, geometry=None)
        if music_player:
            choices = replace(choices, spoken_language=None)
        if key == SAMPLE:
            return replace(choices, show_mic=False)
        if my_speech is not None:
            return replace(choices, show_mic=my_speech)
        return replace(choices, show_mic=True) if first else choices

    def only_offered(self, offered: Collection[str]) -> "StoredWindows":
        """These choices with each translation language one of `offered` or
        ORIGINAL_ONLY: one that isn't - taken off the list, a newer
        version's, edited
        by hand - would go to the server as
        a source's targets. A window's then takes the last window's; the
        last window's, the default's."""

        def kept(choices: WindowChoices, fallback: str) -> WindowChoices:
            language = choices.translate_into
            if language == ORIGINAL_ONLY or language in offered:
                return choices
            return replace(choices, translate_into=fallback)

        last = kept(self.last, WindowChoices().translate_into)
        by_key = {k: kept(c, last.translate_into) for k, c in self.by_key.items()}
        return replace(self, by_key=by_key, last=last)

    def to_stored(self) -> dict[str, object]:
        stored: dict[str, object] = {
            "windows": {k: c.to_stored() for k, c in self.by_key.items()},
            "last": self.last.to_stored(),
            "joined": self.joined.to_stored(),
            "looked_up": self.looked_up,
            "reading_hinted": self.reading_hinted,
            "respeaking_hinted": self.respeaking_hinted,
            "recent_spoken": list(self.recent_spoken),
            "declined_spoken": {k: list(v) for k, v in self.declined_spoken.items()},
            "set_up": self.set_up,
            "start_like_this": self.start_like_this,
            "kept_languages": dict(self.kept_languages),
        }
        if self.pending_spoken_sizes:
            stored["pending_spoken_sizes"] = dict(self.pending_spoken_sizes)
        if self.saved_line:
            stored["saved_line"] = True
        if self.opened_panel:
            stored["opened_panel"] = True
        if self.pc_voice_noticed:
            stored["pc_voice_noticed"] = True
        return stored

    @classmethod
    def from_stored(
        cls, own: Mapping[str, object], base: WindowChoices
    ) -> "StoredWindows":
        """Fill gaps in the last window from `base`, then use it for each source."""
        last = WindowChoices.from_stored(own.get("last"), base)
        windows = own.get("windows")
        by_key = {}
        if isinstance(windows, Mapping):
            by_key = {
                str(key): WindowChoices.from_stored(value, last)
                for key, value in windows.items()
            }
        recent = own.get("recent_spoken")
        declined = own.get("declined_spoken")
        stored = cls(
            by_key,
            last,
            joined=JoinedChoices.from_stored(own.get("joined")),
            looked_up=own.get("looked_up") is True,
            saved_line=own.get("saved_line") is True,
            opened_panel=own.get("opened_panel") is True,
            pc_voice_noticed=own.get("pc_voice_noticed") is True,
            reading_hinted=own.get("reading_hinted") is True,
            respeaking_hinted=own.get("respeaking_hinted") is True,
            recent_spoken=with_recent(
                (c for c in recent if isinstance(c, str))
                if isinstance(recent, list)
                else (),
                None,
            ),
            declined_spoken={
                str(key): tuple(c for c in codes if c in SPOKEN_LANGUAGES)
                for key, codes in declined.items()
                if isinstance(codes, list)
            }
            if isinstance(declined, Mapping)
            else {},
            # Existing windows saved before the set-up flag was introduced
            # count as configured. For newer windows, ask on each open
            # until the learner chooses Use as my default.
            set_up=own.get("set_up") is True or ("set_up" not in own and bool(by_key)),
            start_like_this=own.get("start_like_this") is True,
            kept_languages=_kept_languages(own.get("kept_languages")),
            pending_spoken_sizes=_sizes(own.get("pending_spoken_sizes")),
        )
        legacy_sizes = {
            Language(code): size
            for code, size in _sizes(own.get("language_sizes")).items()
        }
        if legacy_sizes:
            stored.by_key = {
                key: replace(value, language_sizes=dict(legacy_sizes))
                for key, value in stored.by_key.items()
            }
            stored.last = replace(stored.last, language_sizes=dict(legacy_sizes))
        elif not any(value.language_sizes for value in stored.by_key.values()):
            stored.migrate_language_sizes()
        return stored


def _sizes(value: object) -> dict[str, float]:
    if not isinstance(value, Mapping):
        return {}
    return {
        code: size
        for code, raw in value.items()
        if isinstance(code, str) and code and (size := text_size(raw)) is not None
    }


def _kept_languages(value: object) -> dict[str, str]:
    """The windows' languages kept while the original only shows:
    a window's key to a language's code; anything else left out."""
    if not isinstance(value, Mapping):
        return {}
    return {
        str(k): v for k, v in value.items() if isinstance(v, str) and 0 < len(v) <= 10
    }


def text_size(value: object) -> float | None:
    """A caption window's stored text size, if it is one
    (CAPTION_TEXT_SIZES: 60 to 400 %), to two places."""
    if (
        isinstance(value, int | float)
        and not isinstance(value, bool)
        and CAPTION_TEXT_SIZES[0] <= value <= CAPTION_TEXT_SIZES[1]
    ):
        return round(float(value), 2)
    return None


def _legacy_translation_share(value: object) -> float | None:
    """A pre-655 stored relative translation share (50 to 200 %), if valid."""
    if (
        isinstance(value, int | float)
        and not isinstance(value, bool)
        and LEGACY_TRANSLATION_SHARES[0] <= value <= LEGACY_TRANSLATION_SHARES[1]
    ):
        return round(float(value), 2)
    return None


def translation_size(value: object) -> float | None:
    """A stored independent translation size, if it is one (TRANSLATION_SIZES),
    to two places."""
    if (
        isinstance(value, int | float)
        and not isinstance(value, bool)
        and TRANSLATION_SIZES[0] <= value <= TRANSLATION_SIZES[1]
    ):
        return round(float(value), 2)
    return None


def panel_opacity(value: object) -> float | None:
    """A caption panel's stored opacity, from transparent to solid."""
    if (
        isinstance(value, int | float)
        and not isinstance(value, bool)
        and 0 <= value <= 1
    ):
        return round(float(value), 2)
    return None


def stepped_translation(size: float, steps: int) -> float:
    """A translation size `steps` steps of TEXT_STEP up (or down), kept
    within TRANSLATION_SIZES."""
    low, high = TRANSLATION_SIZES
    return round(min(high, max(low, size + steps * TEXT_STEP)), 2)


STRIP = "strip"
"""A stored window's "mode" when it was a Strip: the height followed its
newest caption. The Strip went; such a window opens as a panel (`as_panel`)."""


def as_panel(strip: Rect) -> Rect:
    """A window saved as a Strip, as a panel: at least DEFAULT_HEIGHT tall,
    grown upwards from its bottom edge (most sat at the bottom; opening
    pulls it back onto its screen, `placement.at_start`)."""
    height = max(strip.height, DEFAULT_HEIGHT)
    return Rect(strip.x, strip.bottom - height, strip.width, height)


def rect_from(value: object) -> Rect | None:
    """A stored place (x, y, width, height), if it is one."""
    if (
        isinstance(value, list)
        and len(value) == 4
        and all(isinstance(n, int) and not isinstance(n, bool) for n in value)
        and value[2] > 0
        and value[3] > 0
    ):
        return Rect(*value)
    return None


class TextEdge(StrEnum):
    """What's drawn around captions' letters (Visibility):
    `views.tone.EDGE_PASSES`
    says how."""

    NONE = "none"
    """Nothing: the panel alone keeps them readable."""
    SHADOW = "shadow"
    """A soft shadow down and to the right."""
    OUTLINE = "outline"
    """An outline all round: the most readable over a busy, bright video."""


LIGHT_PANEL = "#eceef2"
LIGHT_TEXT = "#15171c"
LIGHT_TRANSLATION = "#614500"
LIGHT_ICON = "#3d434e"
LIGHT_SAVED = "#d8e2f5"
LIGHT_PLAYING = "#fae39c"
LIGHT_BACKING = 0.95
"""Minimum opacity across the light panel (0..1). Even over black the
light panel then carries the link colours and their thinner curves."""


@dataclass(frozen=True, slots=True)
class CaptionLook:
    """Shared colours, typography, panel and fade settings. A missing
    font uses the default family and a missing fade delay disables fading."""

    opacity: float = 0.88  # Classic's, the app's
    background: str = "#0a0c10"
    original: str = "#ffffff"
    translation: str = "#ffd76e"
    font: str | None = None
    """Shared fallback font for languages without their own entry in `faces`."""
    faces: tuple[tuple[str, str], ...] = ()
    """Each captioned language's face, by its code ("zh", "zh-hant" for
    Mandarin shown in Traditional): a family, or "" for the language's
    default (Look's rows, `face_chosen`)."""
    show_original: bool = True
    show_language: bool = True
    language_label: LanguageLabel = LanguageLabel.ON_CHANGE
    show_source: bool = True
    show_delay: bool = False  # each caption's delay on the line above it
    fade_after: float | None = None

    word_links: WordLinks = WordLinks.OFF
    word_link_coverage: LinkChoice = LinkChoice.EVERY
    link_detail: LinkDetail = LinkDetail.MOST
    link_line: LinkLine = LinkLine.MEDIUM
    link_gap: LinkGap = LinkGap.MEDIUM
    """A word link's underline: how thick, and how far below the text's
    descenders."""
    preview: bool = False
    """Quick preview: live captions are a provisional line."""
    arrival: Arrival = Arrival.STEP_AND_SLIDE
    """How a new caption arrives: step and slide (D), the older ones a step
    back and the text rising into place - or the step alone (B), which is
    also what D becomes with Windows' animations off (`views.arrivals`)."""
    pause_hidden_after: int | None = PAUSE_AFTER_MIN
    """Minutes a hidden window still listens before its listening pauses;
    None: never (`core.listening.hidden`)."""
    show_on_speech: bool = False
    """A hidden window comes back when its app's speech starts."""
    reading_lines: tuple[str, ...] = ()
    """Languages with readings on either side of a caption. The app
    resolves defaults and explicit choices in `reading_lines_of`."""
    reading_size: ReadingSize = ReadingSize.SMALL
    """How big a reading is beside its text."""
    reading_past: bool = False
    """Readings only over the words past what the learner knows (the
    words word links "past what I know" would link, decision 0130)."""
    respelling_past: bool = True
    """English's respelling the same way - its own choice, on at first."""
    reading_system: ReadingSystem = ReadingSystem.PINYIN
    """Chinese's reading line in pinyin or zhuyin."""
    japanese_reading: JapaneseReading = JapaneseReading.BOTH
    """Japanese readings as kana, romaji, both, or off."""
    reading_colour: ReadingColour = ReadingColour.GREY
    """What colour a reading is drawn in: a muted grey
    by default, its word link's where one joins it, so word links on show
    a word and its pinyin alike and the rest sit behind their text."""
    reading_custom: str = "#9ad0ff"
    """The colour picked for readings, with `reading_colour` CUSTOM (kept
    while another is chosen, so Custom brings it back)."""
    said_in_link_colours: bool = True
    """Linked words in what was said take their link's colour, as their
    underline has."""
    translation_in_link_colours: bool = True
    """Colour linked words in the translation.

    The original and translated rows have independent switches.
    Both default to on and have no effect when word links are off.
    """
    readings_in_link_colours: bool = True
    """A reading takes its word link's colour where `reading_colour` gives
    it one; off, it's drawn as with no links shown."""
    contrast: int = 0
    """How strongly captions stand out from their panel: soft (-100,
    towards Quick preview's faintness) to crisp (100, full ink).
    Zero keeps the original contrast (`views.tone`)."""
    vibrance: int = 0
    """How vivid captions' colours are: muted (-100) to vivid (100); 0 is
    the look as it was (`views.tone.vibrant`)."""
    thickness: int = 500
    """The captions' font weight (`views.tone.THICKNESSES`): Medium, 500,
    as they've always asked for."""
    edge: TextEdge = TextEdge.NONE
    """What's drawn around the letters (Visibility, `views.tone.TextEdge`):
    nothing, as always."""

    panel: str = "dark"

    def with_panel(self, panel: str, app_dark: bool) -> "CaptionLook":
        light = panel == "light" or (panel == "app" and not app_dark)
        dark = CaptionLook()
        return replace(
            self,
            panel=panel,
            background=LIGHT_PANEL if light else dark.background,
            original=LIGHT_TEXT if light else dark.original,
            translation=LIGHT_TRANSLATION if light else dark.translation,
        )

    @property
    def text_opacity(self) -> float:
        if self.background == LIGHT_PANEL:
            return max(self.opacity, LIGHT_BACKING)
        return self.opacity


def face_chosen(look: CaptionLook, language: str) -> str | None:
    """The face the learner chose for `language`'s captions: its own row's
    (`faces`), else the one font chosen for every language as a fallback;
    None for the language's default."""
    return dict(look.faces).get(language, look.font or "") or None


INTRO_SEC = 8.0
"""How long a caption window put somewhere new shows itself when fading is
off (with fading on: the fade-after time)."""


def intro_seconds(fade_after: float | None) -> float:
    """Seconds to show a window after a reset, join or separation.

    Use the configured fade delay, or `INTRO_SEC` when fading is off.
    A window waiting for its first audio stays visible independently
    of this interval (see `shows`).
    """
    return fade_after or INTRO_SEC


def shows(
    *,
    awake: bool,
    introducing: bool,
    empty: bool,
    quiet: float,
    fade_after: float | None,
) -> bool:
    """Whether a caption window shows, or fades out. It shows while it's
    `awake` (hovered, its band or a notice showing, paused, scrolled back,
    the listening mark), while `introducing` itself somewhere new
     and while it's `empty`: its app is chosen and it
    waits for audio, saying so, until its first captions. With
    captions, it fades
    after `fade_after`
    seconds of `quiet` (None: never)."""
    if awake or introducing or empty:
        return True
    return not fade_after or quiet <= fade_after


class Notice(StrEnum):
    """What a caption window says on its notice line, by name (the
    wording: `caption_window.notice_text`,): the session's
    states, today's free minutes used, and a busy time."""

    PAUSED = "paused"
    RECONNECTING = "reconnecting"
    SERVER_BUSY = "server_busy"
    """Waiting to reconnect because the server is full - not the learner's
    connection (`server_busy`)."""
    # waiting to reconnect, and why the server can't be reached
    # (core.listening.unreachable)
    OFFLINE = "offline"
    """This PC seems to be offline."""
    CANT_REACH = "cant_reach"
    """Nothing answered: the learner's internet, or our server."""
    SERVER_RESTARTING = "server_restarting"
    SERVER_PROBLEM = "server_problem"
    """Our server failed the session."""
    BLOCKED = "blocked"
    """A proxy or firewall on this network: Home says what to do."""
    NOT_SECURE = "not_secure"
    """The secure connection failed: Home says what to do."""
    CLOCK = "clock"
    """This PC's date or time looks wrong: Home says where to set it."""
    TOO_MANY_SESSIONS = "too_many_sessions"
    """Open on too many of the account's PCs: Home says what to do."""
    TOO_MANY_TRIES = "too_many_tries"
    """Too many failed sign-ins from this network: it waits."""
    MAINTENANCE = "maintenance"
    """Polyglotic's server is in a planned maintenance window: Home says
    until when."""
    NOT_SIGNED_IN = "not_signed_in"
    UPDATE_NEEDED = "update_needed"
    STOPPED = "stopped"
    PLUS_ENDED = "plus_ended"
    """The server closed listening because Plus ended (4009)."""
    ALLOWANCE_EXHAUSTED = "allowance_exhausted"
    CROSS_BORDER_CONSENT_REQUIRED = "cross_border_consent_required"
    MINUTES_USED = "minutes_used"
    """Today's free minutes are used (the server says none are left)."""
    FAILING = "failing"
    """Captions are failing on the server (core.listening.failing)."""
    UNSTABLE = "unstable"
    """The connection keeps dropping (core.listening.unstable)."""
    BUSY = "busy"
    """A busy time: the server slows live updates (`pace`) - said briefly."""


COUNTING = (
    Notice.RECONNECTING,
    Notice.OFFLINE,
    Notice.CANT_REACH,
    Notice.SERVER_RESTARTING,
    Notice.SERVER_PROBLEM,
    Notice.TOO_MANY_TRIES,
)
"""The notices that count down to the next try. The ones the learner can
do something about (a blocked network, the PC's clock) say "see Home"
instead: there's no room for both on a caption window."""


def minutes_used_up(left: float | None) -> bool:
    """Whether the server's count says no captioning minutes are left
    (protocol.md, `minutes`; None: no limit)."""
    return left is not None and left <= 0


def slowed_now(before: bool, busy: bool) -> bool:
    """Whether to say "busy time": the server's pace hint has just begun
    slowing live updates (`busy`, from not) - said once (087 section 5.5:
    the fact, never noise over a game)."""
    return busy and not before


NOTICE_SEC = 6.0
"""A server notice shows this long."""


class Notices:
    """The one notice line a window shows: the newest brief notice (a
    server notice, a busy time, a preset's name on snapping) while it
    lasts, and otherwise the session's state - Paused before anything
    else, then today's free minutes used, then captions failing on the
    server, then the connection's state - and while it has none to say
    (listening), an unstable connection - and with none of those, a `hint`
    ("Click any word", until the first lookup). A new notice replaces the
    one before. Times in seconds on one clock; nothing here reads it."""

    def __init__(self) -> None:
        self.paused = False
        self.minutes_used = False
        self.failing = False
        self.unstable = False
        self.state: Notice | None = None
        self.retry_at: float | None = None
        self.hint: str | None = None
        self.hint_key: str = ""
        self._brief: tuple[str, float] | None = None

    def brief(self, text: str, now: float, seconds: float = NOTICE_SEC) -> None:
        self._brief = (text, now + seconds)

    def showing(self, now: float) -> tuple[Notice | None, str | None]:
        """What shows now: a brief notice's text, or the state (or
        neither)."""
        if self._brief is not None:
            if now < self._brief[1]:
                return None, self._brief[0]
            self._brief = None
        if self.paused:
            return Notice.PAUSED, None
        if self.minutes_used:
            return Notice.MINUTES_USED, None
        if self.failing:
            return Notice.FAILING, None
        if self.state is None and self.unstable:
            return Notice.UNSTABLE, None
        if self.state is None and self.hint:
            return None, self.hint
        return self.state, None

    def retry_in(self, now: float) -> int | None:
        """Whole seconds until the next try to reconnect, while waiting."""
        if self.state not in COUNTING or self.retry_at is None:
            return None
        return max(0, round(self.retry_at - now))

    def next_change(self, now: float) -> float | None:
        """When what shows may change by itself (a brief notice ending, the
        retry count ticking down) - None if it won't."""
        due = []
        if self._brief is not None:
            due.append(self._brief[1])
        if self.retry_in(now) and not (
            self.paused or self.minutes_used or self.failing
        ):
            due.append(now + 1.0)
        return min(due) if due else None


def stepped(size: float, steps: int, sizes: tuple[float, float] = TEXT_SIZES) -> float:
    """A text size `steps` steps of TEXT_STEP up (or down), kept within
    `sizes` (a transcript's TEXT_SIZES; a caption window's
    CAPTION_TEXT_SIZES)."""
    low, high = sizes
    return round(min(high, max(low, size + steps * TEXT_STEP)), 2)


NOTICE_EDGE = tunable(
    "caption_window.notice_edge",
    8,
    "logical pixels at 100 % text size",
    (2, 24),
    source="1893: the least room between the notice line and each side of its"
    " window; a longer line wraps inside it, so the cap's reset and Get Plus"
    " stay on screen in a 640 px window. 8 is NOTICE_GAP, its room from the bar;"
    " under 2 its rounded border meets the edge, over 24 a 320 px window wraps"
    " lines that fit",
)
END_CARD_SEC = tunable(
    "history.end_card",
    12.0,
    "seconds",
    (5.0, 30.0),
    source="1137: enough time to read the session result and undo Don't keep",
)
NOTICE_KEYCAP_GAP_PX = tunable(
    "caption_window.notice_keycap_gap_px",
    7,
    "logical pixels at 100 % text size",
    (2, 16),
    source="2915: gap between a first-run hint's text and its keycap, matching LivePill",
)
