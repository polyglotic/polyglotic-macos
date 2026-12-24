"""The three shared panels' views - Languages, Timing and Look - as plain
Python, no Qt.

Each setting has one owner, and its control is drawn once: a panel is one
widget class bound to one view, and every panel showing a value binds to
the same view - Settings > Captions, every transcript's rail - so a
change made in one shows in all of them at once.

A view holds one value and two directions:
- **the learner's change** (a command: `set_spoken`, `set_mode`,...): the
  value changes, every panel bound to it is told (`subscribe`), and the
  view hands the new value on (`on_change`) - `main` saves it with the
  settings, and the caption windows follow;
- **a change made elsewhere** (a hotkey, another version's sync, a reset):
  `follow(value)` - the panels are told; nothing is handed on.

The views:
- `LanguagesView` - the session's languages (`SessionLanguages`): what's
  learned, the spoken language, a second language for each language in
  use, live translation, names and slang. "Translate into" is not here:
  each window has its own;
- `WindowLanguageView` - one window's language and "Show my speech here"
  (`WindowLanguage`), shown under "This window" in its transcript's rail;
- `LookView` - how every caption window looks (`CaptionLook`): the choices
  a learner still makes - word links, readings, the own-speech keys and
  contrast. The retired look's setters went with the flattened Settings
  (decision 0306).

Holds no caption text.
"""

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from html import escape
from itertools import product
from unicodedata import normalize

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
    first in the list."""
    mandarin_script: str | None = None
    """Mandarin's captions in "simplified" or "traditional" characters, as
    chosen; None: as this PC reads Chinese (`traditional_here`)."""
    traditional_here: bool = False
    """This PC reads Chinese in Traditional (Taiwan's or Hong Kong's)."""
    lyrics: bool = False
    """The Lyrics switch: music players heard on Detect in songs mode
    (decision 0287)."""

    @property
    def traditional(self) -> bool:
        """Mandarin's captions are shown in Traditional characters."""
        if self.mandarin_script is None:
            return self.traditional_here
        return self.mandarin_script == "traditional"


def captioned(languages: SessionLanguages) -> tuple[str, ...]:
    """The languages captions are in, each once, for Look's face rows: what's spoken -
    as chosen, or heard lately - then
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
of showing them was chosen: the links with their lines."""


def learning_view(
    look: CaptionLook,
    on: bool,
    links: WordLinks,
    readings: tuple[str, ...] = (),
    before: CaptionLook | None = None,
) -> CaptionLook:
    """The look with the whole learning view on, in one click - a caption
    window's word links button: word links shown
    as `links`, linked words in their link's colour in what was said and
    in the translation, pinyin in its word link's colour (a custom colour stays fixed,
    while Grey takes the link colour), and the reading lines of the window's
    languages (`readings`: "zh" for a Chinese window) - so a word, its
    pinyin and its translation all match.

    Off again: word links off, and the rest back to what it was in
    `before` (the look when the one click turned them on), as the
    filled lines button does; not known (turned on in Settings, or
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
        turned the learning view on, while the app runs: off puts it
        back (`learning_view`)."""
        self._remember(saved=True)

    def set_panel(self, panel: str) -> None:
        self.change(self.value.with_panel(panel, self.app_dark))

    def _remember(self, saved: bool = False) -> None:
        links = self.value.word_links
        # Older settings saved the button's default even without an explicit choice.
        if links is not WordLinks.OFF and not (saved and links is WordLinks.COLOURS):
            self.links_when_on = links

    def follow(self, value: CaptionLook) -> None:
        super().follow(value)
        self._remember()

    def change(self, value: CaptionLook) -> None:
        super().change(value)
        self._remember()

    def set_contrast(self, value: int) -> None:
        """How strongly captions stand out (`views.tone`): soft to crisp."""
        low, high = CONTRAST_RANGE
        self.change(replace(self.value, contrast=max(low, min(high, value))))

    def set_language_label(self, label: LanguageLabel) -> None:
        """When each caption names the language spoken."""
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
        """A caption window's word links button: the whole
        learning view in one click (`learning_view`) - word links the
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

    def set_reading_line(self, language: str, on: bool) -> None:
        """`language`'s reading line on or off - pinyin above Chinese, in
        captions and translations alike (decision 0155)."""
        now = set(self.value.reading_lines)
        now = now | {language} if on else now - {language}
        self.change(replace(self.value, reading_lines=tuple(sorted(now))))

    def set_reading_system(self, system: ReadingSystem) -> None:
        """Chinese's readings in pinyin or zhuyin."""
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


_MAC_MODIFIER_ALIASES: dict[str, tuple[str, ...]] = {
    "⌃": ("ctrl", "control"),
    "⌥": ("opt", "option", "alt"),
    "⇧": ("shift",),
    "⌘": ("cmd", "command", "ctrl"),
}
_MAC_KEY_ALIASES: dict[str, tuple[str, ...]] = {
    "←": ("left",),
    "→": ("right",),
    "↑": ("up",),
    "↓": ("down",),
    "↩": ("return", "enter"),
}
_STANDARD_MODIFIER_ORDER = ("⌘", "⌥", "⇧", "⌃")


def _expand_mac_shortcut_part(part: str) -> list[str]:
    """Expand one folded shortcut part containing Apple modifier or key symbols."""
    first = next((i for i, ch in enumerate(part) if ch in _MAC_MODIFIER_ALIASES), -1)
    if first == -1:
        return list(_MAC_KEY_ALIASES.get(part, ()))
    prefix, idx, mods = part[:first].strip(), first, []
    while idx < len(part) and part[idx] in _MAC_MODIFIER_ALIASES:
        mods.append(part[idx])
        idx += 1
    rest = part[idx:].strip()
    if len(rest) > 1 and rest.startswith("+"):
        rest = rest[1:].strip()
    keys = _MAC_KEY_ALIASES.get(rest, (rest,)) if rest else ("",)
    orders = [tuple(mods)]
    if (
        len(mods) > 1
        and (std := tuple(sorted(mods, key=_STANDARD_MODIFIER_ORDER.index)))
        != orders[0]
    ):
        orders.append(std)
    aliases: list[str] = []
    seen: set[str] = set()
    for order in orders:
        for combo in product(*(_MAC_MODIFIER_ALIASES[m] for m in order)):
            canonical = {"ctrl" if tok == "control" else tok for tok in combo}
            if len(canonical) < len(combo):
                continue
            for key in keys:
                joined = "+".join((*combo, key) if key else combo)
                alias = f"{prefix} {joined}" if prefix else joined
                if alias not in seen:
                    seen.add(alias)
                    aliases.append(alias)
    return aliases


def shortcut_search_aliases(value: str) -> str:
    """Return searchable ASCII modifier/key aliases for macOS symbol shortcuts."""
    if not any(ch in _MAC_MODIFIER_ALIASES or ch in _MAC_KEY_ALIASES for ch in value):
        return ""
    return " ".join(
        alias
        for raw in value.split(" / ")
        if (part := raw.strip())
        for alias in _expand_mac_shortcut_part(part)
    )


def searchable_value_text(searchable: str, current: str) -> str:
    """Build the folded search haystack combining entry metadata and current value."""
    if not current:
        return searchable
    folded = normalize("NFKC", current).casefold()
    compact = folded.replace(" + ", "+")
    parts = [searchable, folded]
    if compact != folded:
        parts.append(compact)
    if aliases := shortcut_search_aliases(folded):
        parts.append(aliases)
    return " ".join(parts)


def highlight_matches(text: str, words: Sequence[str], bg: str, fg: str) -> str:
    """Return `text` as safe HTML with every case-insensitive match of `words`
    marked in `bg`/`fg`, merging overlapping spans cleanly."""
    if not text or not words:
        return escape(text, quote=False)
    folded = normalize("NFKC", text).casefold()
    haystack = folded if len(folded) == len(text) else text.lower()
    spans: list[tuple[int, int]] = []
    for word in words:
        if not word:
            continue
        start = 0
        while (pos := haystack.find(word, start)) != -1:
            spans.append((pos, pos + len(word)))
            start = pos + 1
    if not spans:
        return escape(text, quote=False)
    merged: list[tuple[int, int]] = []
    for start, end in sorted(spans):
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    parts: list[str] = []
    cursor = 0
    for start, end in merged:
        if start > cursor:
            parts.append(escape(text[cursor:start], quote=False))
        parts.append(
            f'<span style="background-color: {bg}; color: {fg};">'
            f"{escape(text[start:end], quote=False)}</span>"
        )
        cursor = end
    if cursor < len(text):
        parts.append(escape(text[cursor:], quote=False))
    return "".join(parts)
