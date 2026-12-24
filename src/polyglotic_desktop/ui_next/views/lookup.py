"""Pure-Python lookup card model (`Lookup`), facts (`Card`), clipboard text, and placement.

`Lookup` manages hovered and pinned word lookups, part drill-down (`part`/`back`),
language offers, counterpart lines ("Here:"), and dictionary commands (save,
known, remove). Holds caption text (context): never log it.
"""

import re
import unicodedata
from collections import deque
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field, replace
from enum import StrEnum
from typing import Protocol

from polyglotic_desktop.core.learning.knowing import WordKnowledge
from polyglotic_desktop.core.learning.languages import Tier, learned_code, tier_of
from polyglotic_desktop.core.learning.levels import LanguageChoices
from polyglotic_desktop.core.learning.lookups import LookupContext
from polyglotic_desktop.core.learning.vocabulary import EntryText, Vocabulary
from polyglotic_desktop.core.lexicon import compounds
from polyglotic_desktop.core.lexicon.basic import BasicDictionary
from polyglotic_desktop.core.lexicon.chinese import ChineseDictionary, has_han, is_han
from polyglotic_desktop.core.lexicon.english import (
    EnglishDictionary,
    inside_sentence,
    names_first,
)
from polyglotic_desktop.core.lexicon.entries import DictionaryEntry, DictionarySense
from polyglotic_desktop.core.lexicon.meanings import (
    definitions,
    display_senses,
    meaning_of,
    short_meaning,
)
from polyglotic_desktop.core.lexicon.romaji import romaji
from polyglotic_desktop.core.listening.display import (
    CaptionRow,
    JapaneseReading,
    counterpart,
)
from polyglotic_desktop.core.listening.history import Caption
from polyglotic_desktop.core.shared import EntryFacts, WordInLine, WordStatus
from polyglotic_desktop.core.shared.genders import gender_tag
from polyglotic_desktop.core.shared.language_rules import ReadingLine, rules
from polyglotic_desktop.ports.dictionary import DictionaryProblem, Gender
from polyglotic_desktop.ui_next.views.display_language_data import CHINESE_FOR_ROWS
from polyglotic_desktop.ui_next.views.placement import Rect, Size, fit_card_side

READINGS = 3
"""Readings (dictionary entries) a pinned card shows; the rest are counted."""
SENSES = 3
"""Senses shown per reading."""
PARTS = 8
"""Parts, or Chinese words for an English one, a pinned card lists."""
HOVER_CHINESE_FOR = 3
GAP = 6
"""Pixels between the card and the row it's about."""
MARGIN = 8
"""Pixels the card keeps from the work area's edges."""


_POS = re.compile(r"^\([^)]*\)\s*")
"""A basic pack's part of speech before a meaning: "(noun) house"."""
_STRESS = ("\u0301", "\u0300")  # Russian's stress marks: combining accents


def said(entry: DictionaryEntry) -> str:
    """An entry's headword and how it's said, for the line naming the entry
    an inflected form belongs to: "saber  /saˈbeɾ/", "食べる  たべる". A
    reading that is the headword with its stress marked is said once:
    "рука́", not "рука  рука́"."""
    marked = unicodedata.normalize("NFD", entry.reading)
    for mark in _STRESS:
        marked = marked.replace(mark, "")
    plain = unicodedata.normalize("NFC", marked)
    if entry.reading and all(p == entry.headword for p in plain.split(", ")):
        return entry.reading
    return f"{entry.headword}  {entry.reading}".strip()


class Learner(Protocol):
    """Learning tools contract for lookup cards and caption marks."""

    @property
    def vocabulary(self) -> Vocabulary: ...

    @property
    def dictionary(
        self,
    ) -> ChineseDictionary | EnglishDictionary | BasicDictionary: ...

    @property
    def choices(self) -> LanguageChoices: ...

    def choices_of(self, language: str | None) -> LanguageChoices | None: ...

    @property
    def ready(self) -> bool: ...

    def of(self, language: str | None) -> "Learner": ...

    def word_language(self, word: str, language: str | None) -> str | None: ...

    def found_in(
        self, word: str, language: str | None, fallbacks: Sequence[str] = ()
    ) -> str | None: ...

    def words_in(
        self,
        line: str,
        language: str | None = None,
        said: Iterable[tuple[int, int, str]] = (),
    ) -> list[WordInLine]: ...

    def has_dictionary(self, language: str | None) -> bool: ...

    def learns(self, language: str | None) -> bool: ...

    def word_at(
        self, line: str, index: int, language: str | None = None
    ) -> tuple[int, int] | None: ...

    def lookup(
        self, word: str, language: str | None = None
    ) -> list[DictionaryEntry]: ...

    def is_basic(self, language: str | None) -> bool: ...

    def pack_of(self, language: str | None) -> BasicDictionary | None: ...

    def knowledge_of(self, language: str | None) -> WordKnowledge | None: ...

    def form_reading(self, word: str, language: str | None = None) -> str: ...

    def parts(self, word: str, language: str | None = None) -> list[compounds.Part]: ...

    def facts(self, entry: DictionaryEntry) -> EntryFacts: ...

    @property
    def dictionary_problem(self) -> DictionaryProblem | None: ...


class LanguagesOffer(Protocol):
    """What the card asks of the languages being learned (`main`'s, kept in
    the settings): which language a pinned word's row offers to learn too,
    and the two answers."""

    def asks_about(self, caption_language: str | None) -> str | None:
        """The language to ask about for a row in `caption_language` (a
        learned language's code), or None."""
        ...

    def learn_too(self, code: str) -> None: ...

    def not_now(self, code: str) -> None: ...

    def pack_size(self, code: str) -> int:
        """The download of `code`'s dictionary pack, in bytes, if Learning
        offers one (decision 0122); 0 when there's none to download."""
        ...


class Shows(StrEnum):
    """What kind of card it is."""

    ENTRY = "entry"
    NOT_FOUND = "not_found"
    CHINESE_FOR = "chinese_for"
    """An English word in a Chinese learner's caption: Chinese words for it."""
    DICTIONARY_OUT = "dictionary_out"
    """The learner's dictionary is out: what's wrong (`Card.problem`)."""
    NO_DICTIONARY = "no_dictionary"
    """Row language has no dictionary pack on this PC or is not yet open."""


class PartsTitle(StrEnum):
    INSIDE = "inside"  # "Inside this word"
    WORDS_AND_CHARACTERS = "words_and_characters"  # not in the dictionary
    CHINESE_FOR = "chinese_for"  # "Chinese for it"


@dataclass(frozen=True)
class Reading:
    """One dictionary entry's reading, senses, measure words, and genders."""

    reading: str
    definitions: tuple[DictionarySense, ...]
    measure_words: tuple[str, ...] = ()
    genders: tuple[Gender, ...] = ()

    @property
    def senses(self) -> tuple[str, ...]:
        return tuple(sense.gloss for sense in self.definitions)


@dataclass(frozen=True)
class Part:
    """A component word (or Chinese word for an English one); empty if unknown."""

    word: str
    reading: str
    meaning: str


@dataclass(frozen=True)
class Card:
    """What the card shows (`Lookup.card`)."""

    word: str
    shows: Shows
    pinned: bool
    traditional: bool = False
    other: str = ""
    """The word's other form: traditional or simplified."""
    simplified: tuple[str, ...] = ()
    """Simplified lookup forms for a non-Simplified Chinese word (recording match)."""
    base: str = ""
    """An inflected word's dictionary form ("supe" counts for "saber")."""
    chengyu: bool = False
    status: WordStatus | None = None
    saved: bool = False
    note: str = ""
    readings: tuple[Reading, ...] = ()
    more_readings: int = 0
    guess: str = ""
    """Not in the dictionary (Chinese): best-guess reading."""
    meaning: str = ""
    """Not in the dictionary (Chinese): component meanings joined."""
    heard: int = 0
    parts_title: PartsTitle | None = None
    parts: tuple[Part, ...] = ()
    back_to: str = ""
    context: LookupContext | None = None
    found_at: tuple[int, int] | None = None
    basic: bool = False
    """From a dictionary pack (open data; Save alone until learned)."""
    language: str | None = None
    problem: DictionaryProblem | None = None
    offer: str = ""
    """Unlearned language code to offer ("Learn it too?"), or ""."""
    added: str = ""
    added_pack: int = 0
    saves_to: str = ""
    """Unlearned pack language code that Save will learn too, or ""."""
    counterpart: str = ""
    """Translation counterpart shown as "Here: ...", or ""."""
    counterpart_language: str = ""
    answered_by: str = ""
    """Answering dictionary language code when it differs from the row's."""

    @property
    def actions(self) -> bool:
        """True when pinned on an entry that can be acted on (learned or `saves_to`)."""
        learned = self.status is not None or bool(self.saves_to)
        return self.pinned and self.shows is Shows.ENTRY and learned

    @property
    def known(self) -> bool:
        return self.status is WordStatus.KNOWN

    @property
    def in_deck(self) -> bool:
        return False


def copy_text(card: Card) -> str:
    """Plain-text clipboard summary (word, readings, senses). Never log it."""
    lines = [f"{card.word} {card.other}" if card.other else card.word]
    for reading in card.readings:
        tag = gender_tag(card.language, reading.genders) if reading.genders else ""
        meta = " · ".join(p for p in (tag, reading.reading) if p)
        line = ": ".join(p for p in (meta, "; ".join(reading.senses)) if p)
        if line:
            lines.append(line)
    return "\n".join(lines)


def _machine_last(entries: Sequence[DictionaryEntry]) -> list[DictionaryEntry]:
    """Stable card order: checked readings, then explicitly labelled drafts."""
    return sorted(
        entries,
        key=lambda entry: any(" · Machine-made" in m for m in entry.meanings),
    )


@dataclass(frozen=True)
class WordAt:
    """A word (or a phrase dragged across) in a caption window, to look up:
    the text, its context - the caption's row and its translation - where
    it is in the row (`at`), and where it is on the screen (`rect`), in
    which row (`row`), on which work area (`area`). `key`: the caption's
    line key, the row and `at` - the same word again is the same key."""

    word: str
    context: LookupContext
    at: tuple[int, int]
    rect: Rect
    row: Rect
    area: Rect
    key: tuple[int, int, int, int]
    language: str | None = None
    """The row's language, if known - it picks a basic dictionary."""
    fallbacks: tuple[str, ...] = ()
    """The window's translation target and second language: dictionaries
    tried after the row's."""
    lines: tuple[Rect, ...] = ()
    """Visible text lines on the card's surface (screen coordinates), so
    `place` covers whole lines or sits clear of them."""


def with_counterpart(
    context: LookupContext,
    caption: Caption | None,
    rows: Sequence[CaptionRow],
    index: int,
    span: tuple[int, int],
) -> LookupContext:
    """`context` with the counterpart of the word at `span` in `rows[index]`
    (`caption`'s rows as a caption window or transcript shows them): what
    the card's "Here:" line says. From what the caption
    already holds - nothing read, nothing sent."""
    found = counterpart(caption, rows, index, span) if caption is not None else None
    if found is None:
        return context
    return replace(
        context,
        counterpart=found.words,
        counterpart_language=found.language or "",
    )


@dataclass
class _Shown:
    word: str
    context: LookupContext
    at: tuple[int, int] | None
    history: list[str] = field(default_factory=list)
    language: str | None = None
    """The language it's looked up in (`Lookup.show`)."""
    added: str = ""
    answered_by: str = ""
    """That language, when its dictionary has the word and it isn't the
    row's (`Card.answered_by`)."""


class Lookup:
    """The lookup card's model: what's looked up, and its commands."""

    def __init__(self, learner: Learner, offer: LanguagesOffer | None = None) -> None:
        """`offer`: the languages being learned, for "Learn it too?" (none:
        never asked)."""
        self.learner = learner
        self.japanese_reading = JapaneseReading.KANA
        self.offer = offer
        self.pinned = False
        self._shown: _Shown | None = None
        self._to_save: list[_Shown] = []  # Save's words, waiting (`save`)
        self._pending_lookups: deque[tuple[Learner, EntryFacts, bool]] = deque()

    @property
    def word(self) -> str:
        return self._shown.word if self._shown else ""

    @property
    def showing(self) -> bool:
        return self._shown is not None

    @property
    def is_chinese(self) -> bool:
        """The word shown is looked up in CC-CEDICT, not ECDICT."""
        return isinstance(self._tools().dictionary, ChineseDictionary)

    def _tools(self) -> Learner:
        """The learner for the word shown: its row's own full language's if
        that's learned too, else the main language's (`Learner.of`) - so a
        word is looked up, reported and saved in its own language's
        dictionary and learning data."""
        shown = self._shown
        return self.learner.of(shown.language if shown is not None else None)

    # -- what's looked up ---------------------------------------------------------------

    def show(
        self,
        word: str,
        context: LookupContext,
        pinned: bool,
        at: tuple[int, int] | None = None,
        language: str | None = None,
        fallbacks: Sequence[str] = (),
    ) -> None:
        """Show `word` from the first matching dictionary (or its row/script language)."""
        found = self.learner.found_in(word, language, fallbacks)
        row = learned_code(language or "")
        answered = (
            learned_code(found)
            if found is not None and learned_code(found) != row
            else ""
        )
        chosen = (
            found if found is not None else self.learner.word_language(word, language)
        )
        self._shown = _Shown(word, context, at, language=chosen, answered_by=answered)
        self.pinned = pinned
        self.finish_saves()
        self._report()

    @property
    def basic(self) -> bool:
        """The word shown is looked up in a pack whose language isn't
        learned: nothing is reported or kept."""
        return self._shown is not None and self.learner.is_basic(self._shown.language)

    @property
    def from_pack(self) -> bool:
        """The word shown is looked up in a dictionary pack - its language
        learned or not."""
        return self.basic or isinstance(self._tools().dictionary, BasicDictionary)

    def follow(self, context: LookupContext) -> bool:
        """Update the shown word's context in place; False if unchanged or closed."""
        shown = self._shown
        if shown is None or shown.context == context:
            return False
        shown.context = context
        return True

    def close(self) -> None:
        self._shown = None
        self.pinned = False

    def uses_dictionary(self, language: str) -> bool:
        """Whether the open card is using `language`'s dictionary."""
        return (
            self._shown is not None
            and learned_code(self._shown.language or "") == language
        )

    def part(self, index: int) -> None:
        """Looks up the card's `index`th part (or Chinese word) - Back
        returns. The context stays the line it was found in."""
        parts = self.card().parts
        if self._shown is None or not 0 <= index < len(parts):
            return
        self._shown.history.append(self._shown.word)
        self._shown.word = parts[index].word
        self._report()

    def back(self) -> bool:
        """Back to the word before the part shown; False if there's none."""
        if self._shown is None or not self._shown.history:
            return False
        self._shown.word = self._shown.history.pop()
        return True

    def _report(self) -> None:
        entry = self.entry()
        if entry is not None:
            tools = self._tools()
            facts = tools.facts(entry)
            if getattr(tools.vocabulary, "has_status_owner", False):
                self._pending_lookups.append((tools, facts, self.pinned))
                self._drain_lookups()
            else:
                tools.vocabulary.looked_up(facts, self.pinned)

    def _drain_lookups(self) -> None:
        from polyglotic_desktop.core.learning.status_owner import NotAdmitted

        while self._pending_lookups:
            item = self._pending_lookups.popleft()
            tools, facts, pinned = item
            try:
                tools.vocabulary.looked_up(
                    facts, pinned, done=lambda _: self._drain_lookups()
                )
            except NotAdmitted:
                if not getattr(tools.vocabulary, "status_owner_open", False):
                    continue
                self._pending_lookups.appendleft(item)
                return

    def entry(self) -> DictionaryEntry | None:
        """The entry shown: the word's everyday reading. None from a pack
        whose language isn't learned: nothing of it is reported or kept."""
        if self._shown is None or self.basic:
            return None
        entries = self._entries(self._shown.word)
        return entries[0] if entries else None

    def _entries(self, word: str) -> list[DictionaryEntry]:
        """`word`'s entries in its learner's dictionary. The word shown,
        capitalised inside its sentence, has its names first, as its
        caption counted it ("and Bill said": the name, then bill, 帐单 - `names_first`)."""
        entries = self._tools().lookup(word)
        shown = self._shown
        if not entries and self.pinned and shown is not None and not shown.history:
            tools = self._tools()
            report = getattr(tools, "empty_lookup", None)
            language = shown.language or getattr(tools, "language", None)
            if report is not None and language is not None:
                report(word, language)
        if (
            shown is not None
            and not shown.history
            and word == shown.word
            and shown.at is not None
            and inside_sentence(shown.context.sentence, shown.at[0])
        ):
            return names_first(entries, word)
        return entries

    # -- the commands --------------------------------------------------------------------

    def learn_too(self) -> None:
        """ "Learn X too": the language this card asks about is learned too
        (Learning's list), and the card says so."""
        self._learn_too(self.card().offer)

    def _learn_too(self, code: str) -> None:
        if code and self.offer is not None and self._shown is not None:
            self.offer.learn_too(code)
            self._shown.added = code

    def save(self) -> DictionaryEntry | None:
        """Save the pinned entry, opening its learning data first when necessary."""
        card = self.card()
        shown = self._shown
        if not card.actions or card.saved or shown is None:
            return None
        code = card.saves_to
        if not code:
            return self._save_entry()
        waiting = any(learned_code(s.language or "") == code for s in self._to_save)
        if shown.added != code and not waiting:  # not added by Learn it too, either
            self._learn_too(code)
        self._to_save.append(replace(shown, history=[]))
        self.finish_saves()
        return None  # the pack entry is resolved once its learning data opens

    def finish_saves(self) -> bool:
        """The words Save kept waiting (`save`), each saved once its learning data is open (`main` opens it after the
        language is added), card up or not: `LearningTools.changed` reaches it
        via the card's `refresh` (M1). True while a word is shown: draw again."""
        ready = [s for s in self._to_save if not self.learner.is_basic(s.language)]
        if not ready:
            return self._shown is not None
        self._to_save = [s for s in self._to_save if s not in ready]
        shown, pinned = self._shown, self.pinned
        try:
            for each in ready:
                self._shown, self.pinned = each, True
                self._save_entry()
        finally:
            self._shown, self.pinned = shown, pinned
        return self._shown is not None

    def not_now(self) -> None:
        """ "Not now": not asked about this language again."""
        code = self.card().offer
        if code and self.offer is not None:
            self.offer.not_now(code)

    def add_to_deck(self) -> DictionaryEntry | None:
        """Merged into Save: toggles Saved instead of deck."""
        return self.remove() if self.card().saved else self.save()

    def known(self) -> DictionaryEntry | None:
        """Known - or, known already, back to new."""
        entry = self.entry()
        if entry is None:
            return None
        known = self._status(entry) is WordStatus.KNOWN
        target = WordStatus.NEW if known else WordStatus.KNOWN
        vocabulary = self._tools().vocabulary
        vocabulary.run_admitted(lambda: vocabulary.set_status(entry.entry_id, target))
        return entry

    def _save_entry(self) -> DictionaryEntry | None:
        entry = self.entry()
        shown = self._shown
        if entry is None or shown is None:
            return None
        vocabulary = self._tools().vocabulary
        if vocabulary.saved_word(entry.entry_id) is not None:
            return entry
        text = self._text(entry)
        vocabulary.run_admitted(
            lambda: vocabulary.save(
                entry.entry_id,
                text.headword,
                text.traditional,
                text.reading,
                text.meaning,
                shown.context,
            )
        )
        return entry

    def remove(self) -> DictionaryEntry | None:
        """Out of the saved words."""
        entry = self.entry()
        if entry is None:
            return None
        vocabulary = self._tools().vocabulary
        vocabulary.run_admitted(lambda: vocabulary.unsave(entry.entry_id))
        return entry

    def _status(self, entry: DictionaryEntry) -> WordStatus:
        """The authoritative knowledge model's answer for an entry."""
        tools = self._tools()
        return tools.vocabulary.knowledge.status(tools.facts(entry))

    def _text(self, entry: DictionaryEntry) -> EntryText:
        """What the deck and saved words keep of it."""
        dictionary = self._tools().dictionary
        word = self.word
        meaning = (
            meaning_of(dictionary, word)
            if isinstance(dictionary, ChineseDictionary)
            else short_meaning(self._entries(word))
        )
        return EntryText(
            entry.headword, entry.traditional, entry.reading, meaning, entry.genders
        )

    # -- what it shows -------------------------------------------------------------------

    def card(self) -> Card:
        """What the card shows now. The learner's dictionary out, it says
        so - not "not in the dictionary", which it can't know. Asked after
        the card's own lookups: one of them may be what finds the file
        damaged."""
        self.finish_saves()
        shown = self._shown
        if shown is None:
            return Card("", Shows.NOT_FOUND, False)
        found = self._found(shown)
        if self._no_dictionary(found, shown.language):
            found = Card(
                shown.word,
                Shows.NO_DICTIONARY,
                self.pinned,
                back_to=found.back_to,
                language=learned_code(shown.language or ""),
            )
        problem = self._tools().dictionary_problem
        if problem is not None and not found.basic:
            found = Card(shown.word, Shows.DICTIONARY_OUT, self.pinned, problem=problem)
        if shown.answered_by and not shown.history:
            found = replace(found, answered_by=shown.answered_by)
        if shown.context.counterpart and not shown.history:  # not a part's
            found = replace(
                found,
                counterpart=shown.context.counterpart,
                counterpart_language=shown.context.counterpart_language,
            )
        offer = self.offer
        if offer is not None and self.basic and found.shows is Shows.ENTRY:
            found = replace(found, saves_to=learned_code(shown.language or ""))
        asked = offer.asks_about(shown.language) if offer and self.pinned else None
        if asked or shown.added:
            size = offer.pack_size(shown.added) if offer and shown.added else 0
            return replace(found, offer=asked or "", added=shown.added, added_pack=size)
        return found

    def _no_dictionary(self, found: Card, language: str | None) -> bool:
        """True when a missed lookup belongs to a language without an open dictionary."""
        nothing = found.shows is Shows.NOT_FOUND or (
            found.shows is Shows.CHINESE_FOR and not found.parts
        )
        if not nothing or language is None:
            return False
        if found.basic:  # a pack's: only one removed since (decision 0175)
            return not self.learner.has_dictionary(language)
        code = learned_code(language)
        if tier_of(code) is not Tier.FULL:
            return True
        looked_in = (
            "zh" if isinstance(self._tools().dictionary, ChineseDictionary) else "en"
        )
        return found.shows is Shows.NOT_FOUND and code != looked_in

    def _found(self, shown: _Shown) -> Card:
        """Build the entry card with what the learner keeps of its word:
        status, whether it is saved, times heard and the line it was found in. A pack
        gets those details once its language is learned (decision 0175)."""
        word, language, pinned = shown.word, shown.language, self.pinned
        back_to = shown.history[-1] if shown.history and pinned else ""
        pack = self.from_pack
        han = not pack and has_han(word)
        dictionary = self._tools().dictionary if not pack else None
        if (
            isinstance(dictionary, ChineseDictionary)
            and not han
            and (language is None or learned_code(language) in CHINESE_FOR_ROWS)
        ):
            return self._chinese_for(dictionary, word, back_to)
        entries = self.learner.lookup(word, language) if pack else self._entries(word)
        context = shown.context if pinned and not shown.history else None
        found_at = shown.at if context is not None else None
        if not entries:
            if pack:
                return self._basic_not_found(word, back_to, language)
            return self._not_found(word, back_to, context, found_at)
        limit = READINGS if pinned else 1
        # A checked reading remains ahead of one carrying the explicit draft
        # label. Within an explained reading the Chinese draft itself remains
        # ahead of its English fallback.
        shown_entries = _machine_last(entries)
        other = "" if pack else self._other(word, entries)
        base = "" if han else other
        first = shown_entries[0]
        # an inflected form: "supe -> saber /saˈber/", the reading the lemma's
        if pack and first.headword != word:
            base = said(first)
        readings = tuple(
            self._reading(entry, shown, pack=pack, first=n == 0)
            for n, entry in enumerate(shown_entries[:limit])
        )
        title, parts = (
            self._parts(word, found=True) if pinned and not pack else (None, ())
        )
        found = Card(
            word,
            Shows.ENTRY,
            pinned,
            traditional=not pack
            and any(e.traditional == word and e.headword != word for e in entries),
            other=other if han else "",
            simplified=() if pack else self._simplified(word, entries),
            base=base,
            chengyu=not pack and any(e.idiom for e in entries),
            readings=readings,
            more_readings=max(0, len(entries) - limit) if pinned else 0,
            parts_title=title,
            parts=parts,
            back_to=back_to,
            basic=pack,
            language=language if pack else None,
        )
        # The lookup actions keep their original entry when display readings are reordered.
        entry = self.entry() if pack else entries[0]
        if entry is None:
            return found
        # Project the one learner answer onto any dictionary's entry card.
        vocabulary = self._tools().vocabulary
        saved = vocabulary.saved_word(entry.entry_id)
        return replace(
            found,
            status=self._status(entry),
            saved=saved is not None,
            note=saved.note if saved is not None else "",
            heard=vocabulary.exposures(entry.entry_id).heard if pinned else 0,
            context=context,
            found_at=found_at,
        )

    def _reading(
        self, entry: DictionaryEntry, shown: _Shown, *, pack: bool, first: bool
    ) -> Reading:
        """The dictionary's reading and senses. The card marks pack readings
        as basic and adds status, deck and saved state for a learned language."""
        word, language = shown.word, shown.language
        senses, measure_words = display_senses(entry)
        if pack:
            # the reading as the pack has it: kana, IPA with its slashes, or
            # the word with its stress marked
            reading = entry.reading
            if rules(language).vowel_marks and entry.traditional:
                reading = f"{entry.traditional}  {reading}".strip()
            if rules(language).reading is ReadingLine.FURIGANA and reading:
                latin = romaji(reading)
                reading = {
                    JapaneseReading.ROMAJI: latin,
                    JapaneseReading.BOTH: f"{reading} · {latin}",
                    JapaneseReading.OFF: "",
                }.get(self.japanese_reading, reading)
            if entry.headword != word:
                # the form's own, where the pack marks it ("руку": "ру́ку")
                own = self.learner.form_reading(word, language)
                reading = own if first else said(entry)
        elif self.is_chinese:
            reading = entry.reading
        else:  # IPA; and the entry's word, if it isn't the word looked up
            reading = f"/{entry.reading}/" if entry.reading else ""
            if entry.headword != word:
                reading = f"{entry.headword}  {reading}".strip()
        return Reading(
            reading,
            tuple(senses[: SENSES if self.pinned else 1]),
            tuple(measure_words) if self.pinned and not pack else (),
            entry.genders,
        )

    def _basic_not_found(self, word: str, back_to: str, language: str | None) -> Card:
        """A word the basic dictionary hasn't got: not in it as a whole -
        and, if it's made of words it has (a hyphenated word, a German
        compound), their first meanings joined ("internet + material") and,
        pinned, each part."""
        meanings: list[str] = []
        parts: list[Part] = []
        for part in self.learner.parts(word, language):
            entries = self.learner.lookup(part.form, language) if part.found else []
            if not entries:
                meanings.append("?")
                parts.append(Part(part.form, "", ""))
                continue
            first = entries[0]
            senses = definitions(first)[0]
            meanings.append(_POS.sub("", senses[0]) if senses else "?")
            # Keep the entry's word and reading if it differs from the part as
            # written ("Material  /..."). Otherwise use its reading.
            reading = said(first) if first.headword != part.form else first.reading
            parts.append(Part(part.form, reading, "; ".join(senses[:2])))
        return Card(
            word,
            Shows.NOT_FOUND,
            self.pinned,
            meaning=" + ".join(meanings),
            parts_title=PartsTitle.INSIDE if parts else None,
            parts=tuple(parts[:PARTS]),
            back_to=back_to,
            basic=True,
            language=language,
        )

    def _simplified(
        self, word: str, entries: Sequence[DictionaryEntry]
    ) -> tuple[str, ...]:
        """Simplified forms for a Traditional Chinese word (entry headword first)."""
        dictionary = self._tools().dictionary
        if not isinstance(dictionary, ChineseDictionary) or not has_han(word):
            return ()
        converted = dictionary.simplified(word)
        if converted == word and any(e.headword == word for e in entries):
            return ()
        forms = (entries[0].headword, *((converted,) if converted != word else ()))
        return () if forms == (word,) else tuple(dict.fromkeys(forms))

    @staticmethod
    def _other(word: str, entries: Sequence[DictionaryEntry]) -> str:
        return next(
            (
                f
                for e in entries
                for f in (e.headword, e.traditional)
                if f and f != word
            ),
            "",
        )

    def _not_found(
        self,
        word: str,
        back_to: str,
        context: LookupContext | None,
        found_at: tuple[int, int] | None,
    ) -> Card:
        dictionary = self._tools().dictionary
        if not isinstance(dictionary, ChineseDictionary):
            return Card(word, Shows.NOT_FOUND, self.pinned, back_to=back_to)
        title, parts = (None, ()) if not self.pinned else self._parts(word, found=False)
        return Card(
            word,
            Shows.NOT_FOUND,
            self.pinned,
            guess=dictionary.pinyin_of(word),
            meaning=meaning_of(dictionary, word),
            parts_title=title,
            parts=parts,
            back_to=back_to,
            context=context,
            found_at=found_at,
        )

    def _parts(
        self, word: str, found: bool
    ) -> tuple[PartsTitle | None, tuple[Part, ...]]:
        """The shorter words and the characters inside a Chinese word."""
        dictionary = self._tools().dictionary
        if not isinstance(dictionary, ChineseDictionary) or len(word) < 2:
            return None, ()
        words = dictionary.parts(word) + list(
            dict.fromkeys(c for c in word if is_han(c))
        )
        if not words:
            return None, ()
        title = PartsTitle.INSIDE if found else PartsTitle.WORDS_AND_CHARACTERS
        return title, tuple(self._part(w) for w in words[:PARTS])

    def _part(self, word: str) -> Part:
        entries = self._tools().lookup(word)
        if not entries:
            return Part(word, "", "")
        readings = " / ".join(dict.fromkeys(e.reading for e in entries[:3]))
        return Part(word, readings, "; ".join(definitions(entries[0])[0][:2]))

    def _chinese_for(
        self, dictionary: ChineseDictionary, word: str, back_to: str
    ) -> Card:
        limit = PARTS if self.pinned else HOVER_CHINESE_FOR
        found = list(
            dict.fromkeys(e.headword for e in dictionary.reverse_lookup(word, limit))
        )
        return Card(
            word,
            Shows.CHINESE_FOR,
            self.pinned,
            parts_title=PartsTitle.CHINESE_FOR,
            parts=tuple(self._part(w) for w in found),
            back_to=back_to,
        )


def place(
    word: Rect,
    row: Rect,
    size: Size,
    area: Rect,
    side: bool | None = None,
    lines: Sequence[Rect] = (),
) -> tuple[Rect, bool]:
    """Place a card of `size` above or below `row`, clamped to `area` (avoiding part-lines)."""
    x = min(
        max(word.x + word.width // 2 - size.width // 2, area.x + MARGIN),
        area.right - MARGIN - size.width,
    )
    h, min_y, max_bottom = size.height, area.y + MARGIN, area.bottom - MARGIN
    above, below = row.y - GAP - h, row.bottom + GAP
    overlapping = tuple(
        r for r in lines if r.height > 0 and r.x < x + size.width and x < r.right
    )
    up = fit_card_side(row, h, GAP, min_y, overlapping, above=True)
    down = fit_card_side(row, h, GAP, max_bottom, overlapping, above=False)
    order = (False, True) if side is False else (True, False)
    for is_above in order:
        if (fit := up if is_above else down) is not None:
            return Rect(x, fit[0], size.width, fit[1]), is_above
    for is_above in order:
        if (above >= min_y) if is_above else (below + h <= max_bottom):
            return Rect(x, above if is_above else below, size.width, h), is_above
    if row.y - area.y >= area.bottom - row.bottom:
        return Rect(x, min_y, size.width, h), True
    return Rect(x, max(min_y, max_bottom - h), size.width, h), False
