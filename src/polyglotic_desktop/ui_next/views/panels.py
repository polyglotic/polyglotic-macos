"""The three shared panels' views - Languages, Timing and Look - as plain
Python, no Qt (polyglotic-hq project 109's structure, sections 1.1 and 4).

Each setting has one owner, and its control is drawn once: a panel is one
widget class bound to one view, and every panel showing a value binds to
the same view - Settings > Captions, every transcript's rail - so a
change made in one shows in all of them at once.

A view holds one value and two directions:
- **the learner's change** (a command: `set_spoken`, `set_mode`, ...): the
  value changes, every panel bound to it is told (`subscribe`), and the
  view hands the new value on (`on_change`) - `main` saves it with the
  settings, and the caption windows follow;
- **a change made elsewhere** (a hotkey, another version's sync, a reset):
  `follow(value)` - the panels are told; nothing is handed on.

The views:
- `LanguagesView` - the session's languages (`SessionLanguages`): what's
  learned, the spoken language, a second language for each language in
  use, live translation, names and slang. "Translate into" is not here:
  each window has its own (DECISIONS.md #53);
- `WindowLanguageView` - one window's language and "Show my speech here"
  (`WindowLanguage`), shown under "This window" in its transcript's rail;
- `LookView` - how every caption window looks (`CaptionLook`): the choices
  a learner still makes - word links, readings, the own-speech keys and
  contrast. The retired look's setters went with the flattened Settings
  (decision 0306).

Holds no caption text.
"""

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace

from polyglotic_desktop.core.learning.levels import LinkChoice
from polyglotic_desktop.core.lexicon.pack_download import PackProgress
from polyglotic_desktop.core.listening.display import (
    JapaneseReading,
    LanguageLabel,
    ReadingColour,
    ReadingSystem,
    WordLinks,
)
from polyglotic_desktop.core.shared.language_rules import rules
from polyglotic_desktop.ui_next.views.caption_window import (
    ORIGINAL_ONLY,
    CaptionLook,
)
from polyglotic_desktop.ui_next.views.tone import (
    CONTRAST_RANGE,
)


class Shared[T]:
    """One value the panels show, and who to tell when it changes."""

    def __init__(self, value: T, on_change: Callable[[T], None] | None = None) -> None:
        self.value = value
        self.on_change = on_change
        self._listeners: list[Callable[[], None]] = []

    def subscribe(self, listener: Callable[[], None]) -> Callable[[], None]:
        """`listener` is called after every change; call what this returns
        to stop (a panel does when it goes)."""
        self._listeners.append(listener)

        def unsubscribe() -> None:
            if listener in self._listeners:
                self._listeners.remove(listener)

        return unsubscribe

    def follow(self, value: T) -> None:
        """The value as it is now, changed elsewhere: shown, not handed on."""
        if value != self.value:
            self.value = value
            self._announce()

    def change(self, value: T) -> None:
        """The learner's change: shown in every panel, then handed on."""
        if value == self.value:
            return
        self.value = value
        self._announce()
        if self.on_change is not None:
            self.on_change(value)

    def _announce(self) -> None:
        for listener in list(self._listeners):
            listener()


# -- Languages -------------------------------------------------------------------------


@dataclass(frozen=True)
class SessionLanguages:
    """The session's languages. `spoken`: None to detect. `second_languages`: for a language in use, the language its
    lines already in it are translated into. `in_use`: the windows'
    languages, a second-language row each. `live_updates`: the caption
    timing is Live updates, the only one live translation applies to."""

    spoken: str | None = None
    second_languages: Mapping[str, str] = field(default_factory=dict)
    in_use: tuple[str, ...] = ()
    live_updates: bool = False
    recent_spoken: tuple[str, ...] = ()
    """The spoken languages named last, newest first (the caption windows'):
    first in the list (polyglotic-hq 317)."""
    mandarin_script: str | None = None
    """Mandarin's captions in "simplified" or "traditional" characters, as
    chosen; None: as this PC reads Chinese (`traditional_here`; 375)."""
    traditional_here: bool = False
    """This PC reads Chinese in Traditional (Taiwan's or Hong Kong's)."""
    lyrics: bool = False
    """The Lyrics switch: music players heard on Detect in songs mode
    (polyglotic-hq 595, decision 0287)."""

    @property
    def traditional(self) -> bool:
        """Mandarin's captions are shown in Traditional characters."""
        if self.mandarin_script is None:
            return self.traditional_here
        return self.mandarin_script == "traditional"


def captioned(languages: SessionLanguages) -> tuple[str, ...]:
    """The languages captions are in, each once, for Look's face rows
    (polyglotic-hq 482): what's spoken - as chosen, or heard lately - then
    each window's language and the second ones. Mandarin shown in
    Traditional characters is "zh-hant", the faces it's drawn in."""
    found = (
        languages.spoken,
        *languages.recent_spoken,
        *languages.in_use,
        *languages.second_languages.values(),
    )
    traditional = languages.traditional
    shown = (
        (rules(code).traditional or code) if traditional else code
        for code in found
        if code and code != ORIGINAL_ONLY
    )
    return tuple(dict.fromkeys(shown))


class LanguagesView(Shared[SessionLanguages]):
    def set_spoken(self, code: str | None) -> None:
        self.change(replace(self.value, spoken=code or None))

    def set_second(self, target: str, second: str | None) -> None:
        """Lines already in `target` are translated into `second` (None:
        not translated)."""
        seconds = dict(self.value.second_languages)
        if second and second != target:
            seconds[target] = second
        else:
            seconds.pop(target, None)
        self.change(replace(self.value, second_languages=seconds))

    def set_traditional(self, on: bool) -> None:
        script = "traditional" if on else "simplified"
        self.change(replace(self.value, mandarin_script=script))

    def set_lyrics(self, on: bool) -> None:
        self.change(replace(self.value, lyrics=on))


@dataclass(frozen=True, slots=True)
class WindowLanguage:
    """One caption window's language - or ORIGINAL_ONLY - and whether it
    shows my speech; `label` is its app's name as the learner sees it."""

    label: str
    translate_into: str = "en"
    show_mic: bool = False

    @property
    def original_only(self) -> bool:
        return self.translate_into == ORIGINAL_ONLY


class WindowLanguageView(Shared[WindowLanguage]):
    def set_translate_into(self, code: str) -> None:
        """A language's code, or ORIGINAL_ONLY."""
        self.change(replace(self.value, translate_into=code))

    def set_show_mic(self, on: bool) -> None:
        self.change(replace(self.value, show_mic=on))


# -- Timing ----------------------------------------------------------------------------


# -- Look ------------------------------------------------------------------------------


LINKS_WHEN_ON = WordLinks.ARROWS
"""What a caption window's word links button turns on when no other way
of showing them was chosen (249, F9): the links with their lines (the
user, 2026-11-17, polyglotic-hq 446: "default switch on with arrows")."""


def learning_view(
    look: CaptionLook,
    on: bool,
    links: WordLinks,
    readings: tuple[str, ...] = (),
    before: CaptionLook | None = None,
) -> CaptionLook:
    """The look with the whole learning view on, in one click - a caption
    window's word links button (polyglotic-hq 446; the user, 2026-11-17:
    "essentially this should be the one click default"): word links shown
    as `links`, linked words in their link's colour in what was said and
    in the translation, pinyin in its word link's colour (a colour the
    learner picked stays theirs, and Grey - the default, which takes the
    link's colour where one joins a word: 532), and the reading lines of the window's
    languages (`readings`: "zh" for a Chinese window) - so a word, its
    pinyin and its translation all match.

    Off again: word links off, and the rest back to what it was in
    `before` (the look when the one click turned them on), as the
    filled lines button does (372); not known (turned on in Settings, or
    before a restart), only word links go off."""
    if on:
        colour = look.reading_colour
        return replace(
            look,
            word_links=links,
            said_in_link_colours=True,
            translation_in_link_colours=True,
            reading_colour=colour
            if colour in (ReadingColour.CUSTOM, ReadingColour.GREY)
            else ReadingColour.LINK,
            reading_lines=tuple(sorted({*look.reading_lines, *readings})),
        )
    if before is None:
        return replace(look, word_links=WordLinks.OFF)
    return replace(
        look,
        word_links=WordLinks.OFF,
        said_in_link_colours=before.said_in_link_colours,
        translation_in_link_colours=before.translation_in_link_colours,
        reading_colour=before.reading_colour,
        reading_lines=before.reading_lines,
    )


@dataclass(frozen=True)
class JapaneseReadings:
    """Why Settings' furigana switch can or cannot affect captions."""

    supported: bool = True
    dictionary_here: bool = False
    progress: PackProgress | None = None


class JapaneseReadingsView(Shared[JapaneseReadings]):
    """The Japanese dictionary's availability as Settings shows it."""

    def __init__(self, value: JapaneseReadings | None = None) -> None:
        super().__init__(value or JapaneseReadings())


class LookView(Shared[CaptionLook]):
    """How every caption window looks."""

    def __init__(
        self,
        value: CaptionLook,
        on_change: Callable[[CaptionLook], None] | None = None,
    ) -> None:
        super().__init__(value, on_change)
        self.app_dark = False
        self.links_when_on = LINKS_WHEN_ON
        """How word links show when a caption window's button turns them on:
        the way last chosen in Look, while the app runs."""
        self.unlinked: CaptionLook | None = None
        """The look as it was when a caption window's word links button
        turned the learning view on (446), while the app runs: off puts it
        back (`learning_view`)."""
        self._remember(saved=True)

    def set_panel(self, panel: str) -> None:
        self.change(self.value.with_panel(panel, self.app_dark))

    def _remember(self, saved: bool = False) -> None:
        links = self.value.word_links
        # a saved Underline is what the button itself turned on before 446,
        # not a way chosen: the button's next click shows the lines (446)
        if links is not WordLinks.OFF and not (saved and links is WordLinks.COLOURS):
            self.links_when_on = links

    def follow(self, value: CaptionLook) -> None:
        super().follow(value)
        self._remember()

    def change(self, value: CaptionLook) -> None:
        super().change(value)
        self._remember()

    def set_contrast(self, value: int) -> None:
        """How strongly captions stand out (`views.tone`; 481): soft to crisp."""
        low, high = CONTRAST_RANGE
        self.change(replace(self.value, contrast=max(low, min(high, value))))

    def set_language_label(self, label: LanguageLabel) -> None:
        """When each caption names the language spoken (PARITY row 57)."""
        chosen = LanguageLabel(label)
        self.change(
            replace(
                self.value,
                language_label=chosen,
                show_language=chosen is not LanguageLabel.NEVER,
            )
        )

    def set_word_links(self, links: WordLinks) -> None:
        """Change how ordinary paired word links are shown."""
        self.change(replace(self.value, word_links=links))

    def set_link_colours(
        self, original: bool, translation: bool, readings: bool
    ) -> None:
        self.change(
            replace(
                self.value,
                said_in_link_colours=original,
                translation_in_link_colours=translation,
                readings_in_link_colours=readings,
            )
        )

    def set_word_link_coverage(self, coverage: LinkChoice) -> None:
        self.change(replace(self.value, word_link_coverage=coverage))

    def set_links_shown(self, on: bool, readings: tuple[str, ...] = ()) -> None:
        """A caption window's word links button (249, F9): the whole
        learning view in one click (`learning_view`, 446) - word links the
        way they were last shown, with their lines if they never were, and
        `readings`, the reading lines of the window clicked - or off,
        back to how it was before."""
        if on == (self.value.word_links is not WordLinks.OFF):
            return
        look = self.value
        if on:
            self.unlinked = look
        self.change(
            learning_view(look, on, self.links_when_on, readings, self.unlinked)
        )
        if not on:
            self.unlinked = None

    def set_readings_shown(self, on: bool, readings: tuple[str, ...] = ()) -> None:
        """The preset dropdown's Readings (polyglotic-hq 556): `readings` -
        the reading lines of the window clicked - on beside those already
        on, or every reading line off."""
        lines = tuple(sorted({*self.value.reading_lines, *readings})) if on else ()
        if on and not lines:
            return  # nothing in that window has a reading to show
        self.change(replace(self.value, reading_lines=lines))

    def set_reading_line(self, language: str, on: bool) -> None:
        """`language`'s reading line on or off - pinyin above Chinese, in
        captions and translations alike (369, decision 0155)."""
        now = set(self.value.reading_lines)
        now = now | {language} if on else now - {language}
        self.change(replace(self.value, reading_lines=tuple(sorted(now))))

    def set_reading_system(self, system: ReadingSystem) -> None:
        """Chinese's readings in pinyin or zhuyin (395)."""
        self.change(replace(self.value, reading_system=system))

    def set_japanese_reading(self, reading: JapaneseReading) -> None:
        """Choose Japanese's kana and/or romaji reading.

        ``reading_lines`` used to hold the Furigana switch.  It remains as
        migration input, but changing the replacement control must not turn
        that retired representation into a second source of truth.
        """
        self.change(replace(self.value, japanese_reading=reading))


def link_text_colours(look: CaptionLook) -> tuple[bool, bool]:
    """Whether original and translation linked words take link colours."""
    return (look.said_in_link_colours, look.translation_in_link_colours)
