"""Share vocabulary, dictionaries and change signals across learning views.

Each learned language with a dictionary has its own `LearningTools`.
Views use `of` to select tools for the line's language. They only need to
connect to the main language's signals because it forwards changes from
the other languages in `also`.
"""

import threading
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass

from PySide6.QtCore import QObject, Signal, Slot

from polyglotic_desktop.core.learning.bands import FREQUENCY_BANDS
from polyglotic_desktop.core.learning.exposures import in_learned_language
from polyglotic_desktop.core.learning.knowing import WordKnowledge
from polyglotic_desktop.core.learning.languages import learned_code
from polyglotic_desktop.core.learning.levels import (
    UNKNOWN_LEVEL_LINKS_FROM,
    LanguageChoices,
)
from polyglotic_desktop.core.learning.vocabulary import (
    Changed,
    EntryText,
    FactsRead,
    Vocabulary,
    VocabularyChanged,
)
from polyglotic_desktop.core.learning.words_index import search_line
from polyglotic_desktop.core.lexicon import compounds
from polyglotic_desktop.core.lexicon.basic import BasicDictionary, absent
from polyglotic_desktop.core.lexicon.chinese import (
    ChineseDictionary,
    has_han,
)
from polyglotic_desktop.core.lexicon.english import EnglishDictionary
from polyglotic_desktop.core.lexicon.english import word_at as english_word_at
from polyglotic_desktop.core.lexicon.entries import DictionaryEntry
from polyglotic_desktop.core.lexicon.meanings import short_meaning
from polyglotic_desktop.core.lexicon.scripts import fits, written_in
from polyglotic_desktop.core.shared import (
    EntryFacts,
    EntryId,
    LearningEvent,
    WordInLine,
)
from polyglotic_desktop.core.shared.language_rules import Han, rules
from polyglotic_desktop.ports.anki_deck import AnkiDeckWriter
from polyglotic_desktop.ports.dictionary import DictionaryProblem, Example
from polyglotic_desktop.ports.learning import SetAsideLearningData

_BASIC_KNOWLEDGE = WordKnowledge.by_line(UNKNOWN_LEVEL_LINKS_FROM)
"""What the learner knows in a basic dictionary's language: a line alone
(`LearningTools.knowledge_of`)."""


@dataclass(frozen=True)
class _ReadAhead:
    """What `prepare`'s thread read for Words: facts, and the bands' sizes
    (the scheme, by frequency, by level)."""

    facts: FactsRead
    band_sizes: tuple[str, list[int], Mapping[int, int]]


class LearningTools(QObject):
    changed = Signal(str)  # a core.learning.vocabulary.Changed value
    dictionary_out = Signal()
    """The learner's dictionary went out after the start: a query failed on
    a damaged file - `dictionary_problem` says why.
    Emitted on the thread whose query failed - connect queued."""
    learning_damaged = Signal(object)
    """The learning data was found damaged after the start - a save or a
    read failed: nothing more is saved on this PC this
    session. Its `SetAsideLearningData`, or None if it couldn't be set
    aside. Emitted on the store's thread - connect queued."""
    learning_deleted = Signal()
    """Local deletion updates `learning_set_aside` to exclude removed files.
    Use a queued connection because the store emits this on its thread."""
    learning_not_deleted = Signal()
    """That deletion left some of this language's learning data on this PC
    - the store couldn't be emptied, or a file set aside from it couldn't
    be deleted: Home says which language. Emitted on
    the store's thread, after `learning_deleted` - connect queued."""
    dictionary_ready = Signal()
    """Word split preparation finished on the reader thread. Connect queued.
    Emit even on failure so captions can retry the read on demand."""
    read_ahead_done = Signal()
    """`prepare`'s read of what Words reads is back (`read_ahead`) - or
    failed, and Words reads what it needs itself. Emitted on this thread."""
    _read = Signal(object)  # a _ReadAhead or None, from `prepare`'s thread
    _described = Signal(object)  # (texts, search lines), from `prepare`'s thread

    def __init__(
        self,
        vocabulary: Vocabulary,
        dictionary: ChineseDictionary | EnglishDictionary | BasicDictionary,
        parent: QObject | None = None,
        deck_writer: AnkiDeckWriter | None = None,
        basic: dict[str, BasicDictionary] | None = None,
        dictionary_problem: Callable[[], DictionaryProblem | None] | None = None,
        learning_data_new: bool = False,
        learning_set_aside: SetAsideLearningData | None = None,
        pack: str | None = None,
    ) -> None:
        """For a pack language, `pack` identifies the current dictionary by
        language code. `dictionary_problem` explains a dictionary failure.
        A fresh learning store can replace a damaged file recorded in
        `learning_set_aside`."""
        super().__init__(parent)
        # The line cache pulls in the lexicon's composition machinery.  Keep
        # it behind construction so importing the composition root remains
        # cheap; main creates LearningTools after the first window exists.
        from polyglotic_desktop.app.learning.word_data import LineWordsCache

        # Views call this on the Qt interface thread. Pace owns a separate
        # cache because its counter may run on the listening/session thread.
        self._line_words = LineWordsCache()
        self.learning_data_new = learning_data_new
        """The learning data on this PC was started at this start: what the
        server keeps syncs back from the start."""
        self.learning_set_aside = learning_set_aside
        """The learning data file that couldn't be read at this start, or
        was found damaged since, kept where this says - Home and Help tell
        the learner."""
        self.learning_unsaved = False
        """Found damaged since the start: nothing is saved on this PC until
        the next start (`learning_damaged`)."""
        self.learning_damaged.connect(self._learning_damaged)
        self.learning_deleted.connect(self._learning_deleted)
        self.vocabulary = vocabulary
        self.empty_lookup: Callable[[str, str], bool] = lambda _word, _language: False
        self._dictionary = dictionary
        self._pack = pack
        self._absent: BasicDictionary | None = None
        self.choices = LanguageChoices()
        """What the learner chose for this language (which words are
        linked): the settings', handed over by `main`
        (`set_choices`)."""
        self._choices_by_language: dict[str, LanguageChoices] = {}
        """And for every language learned, by its code (`choices_of`)."""
        self._problem = dictionary_problem or (lambda: None)
        self.deck_writer = deck_writer  # None: no deck file export
        self._band_sizes: tuple[str, list[int], Mapping[int, int]] | None = None
        self.read_ahead = False
        """What Words reads for every word met has been read ahead
        (`prepare`) and handed over."""
        self.reading_ahead = False
        """Words waits for `read_ahead_done` to avoid a duplicate read."""
        self._read.connect(self._ahead)  # queued: emitted on `prepare`'s thread
        self._texts: dict[EntryId, EntryText] = {}
        self._search_lines: dict[EntryId, str] = {}
        """Each text read ahead's search line (`search_line`), made with it."""
        self._az_keys: dict[EntryId, tuple[str, str, str]] = {}
        """Each text read ahead's A–Z sort key, made off the interface thread."""
        self.texts_read_ahead = False
        """Every word met's text (`describe`) has been read ahead (`prepare`)
        and handed over: Words' first search reads nothing from the
        dictionary."""
        self._described.connect(self._know_texts)  # queued, as `_read`
        self.basic: dict[str, BasicDictionary] = basic if basic is not None else {}
        """All languages share this mapping with `main` so a newly downloaded
        pack is available on the next hover."""
        self._beside = False
        """Open beside another language's tools (`learn_beside`): the basic
        packs it shares are warmed by those."""
        self.also: dict[str, LearningTools] = {}
        """The other full languages learned, by code, each open beside this
        one with its own dictionary and learning data (`learn_beside`);
        empty in each of them."""
        vocabulary.subscribe(self._on_event)

    @property
    def dictionary(self) -> ChineseDictionary | EnglishDictionary | BasicDictionary:
        """The learner's dictionary. A pack language's is its pack as the
        lookups hold it now (`basic`): one downloaded again during the run
        is the dictionary from then on, and one removed leaves a
        dictionary that finds nothing (`lexicon.basic.absent`) - the
        learning data stays open either way."""
        if self._pack is None:
            return self._dictionary
        found = self.basic.get(self._pack)
        if found is not None:
            return found
        if self._absent is None:
            self._absent = absent(self._pack)
        return self._absent

    def learn_beside(self, other: "LearningTools") -> None:
        """`other` - another language's tools - open beside these: a
        line in its language goes to it (`of`); its changes and its word
        split's readiness come out of these (`changed`, `dictionary_ready`)
        too, so views connect to these alone. A line in a pack's language
        that isn't learned stays with these (`of`). Each language once;
        never these' own."""
        code = other.language
        if code == self.language or code in self.also:
            return
        self.also[code] = other
        other._beside = True
        other.set_choices(
            self._choices_by_language.get(code, LanguageChoices()),
            self._choices_by_language,
        )
        other.changed.connect(self.changed)
        other.dictionary_ready.connect(self.dictionary_ready)

    def _has_own(self, language: str) -> bool:
        code = learned_code(language)
        return (
            code == self.language
            or code in self.also
            or language in self.basic
            or code in self.basic
        )

    def _resolve_language(self, language: str | None) -> str | None:
        """Fall back to a related language only when the requested one has
        no tools here, e.g. Malay in an Indonesian stream."""
        if not language or self._has_own(language):
            return language
        fallback = rules(language).close_to
        if fallback is not None and self._has_own(fallback):
            return fallback
        return language

    def of(self, language: str | None) -> "LearningTools":
        """The tools for a line in `language`: its own language's if that's
        learned too and open (`also`: a full dictionary's, or a pack's),
        else these - the main language's, which also look up a pack's
        language that isn't learned and say "Learn it too?". Unknown
        (None): these."""
        resolved = self._resolve_language(language)
        if resolved is not None:
            found = self.also.get(learned_code(resolved))
            if found is not None:
                return found
        return self

    def word_language(self, word: str, language: str | None) -> str | None:
        """Use the word's script if it identifies a learned language with an
        available dictionary. Otherwise use the row's language."""
        own = written_in(word, language)
        if own is None:
            return language
        if own == self.language or own in self.also:
            return own
        if own in self.basic and self.choices_of(own) is not None:
            return own
        return language

    def has_dictionary(self, language: str | None) -> bool:
        """Whether a word in `language` can be looked up here: its full
        dictionary is open (these' or `also`), or its basic pack is."""
        resolved = self._resolve_language(language)
        if not resolved:
            return False
        code = learned_code(resolved)
        other = self.also.get(code)
        return (
            code == self.language
            or (other is not None and other._pack is None)
            or resolved in self.basic
            or code in self.basic
        )

    def dictionaries_for(
        self, word: str, language: str | None, fallbacks: Sequence[str] = ()
    ) -> list[str]:
        """Try dictionaries in this order until one recognises the word.
        1. its own script's language, where that's learned
           (`word_language`);
        2. the row's language;
        3. and 4. `fallbacks`: the window's translation target, then its
           second translation language;
        5. every other language learned with a dictionary here whose
           writing fits the word (`lexicon.scripts.fits`).
        Only those with a dictionary here (`has_dictionary`), each once;
        Chinese's only for a word with Chinese characters - another is
        "Chinese for it", never a Latin headword of CC-CEDICT's."""
        learned = [self.language, *self.also] + [
            code for code in self.basic if self.choices_of(code) is not None
        ]
        steps = [
            self.word_language(word, language),
            language,
            *fallbacks,
            *(code for code in learned if fits(word, code)),
        ]
        chain: list[str] = []
        for code in steps:
            if not self.has_dictionary(code):
                continue
            assert code is not None
            if learned_code(code) in {learned_code(c) for c in chain}:
                continue
            if (
                rules(code).han is Han.MANDARIN
                and code not in self.basic
                and not has_han(word)
            ):
                continue
            chain.append(code)
        return chain

    def found_in(
        self, word: str, language: str | None, fallbacks: Sequence[str] = ()
    ) -> str | None:
        """The first language of `dictionaries_for` whose dictionary has
        `word`; None if none has it."""
        return next(
            (
                code
                for code in self.dictionaries_for(word, language, fallbacks)
                if self.lookup(word, code)
            ),
            None,
        )

    @property
    def every(self) -> "tuple[LearningTools, ...]":
        """These, then each other full language's (`also`), in order."""
        return (self, *self.also.values())

    @Slot(object)
    def _learning_damaged(self, aside: SetAsideLearningData | None) -> None:
        self.learning_unsaved = True
        if aside is not None:
            self.learning_set_aside = aside

    @Slot()
    def _learning_deleted(self) -> None:
        """Forgotten once it's gone: one that couldn't be deleted (in use),
        or a folder set aside (kept: what's in it may not be the app's), is
        still named. `learning_unsaved` stays: the store is still out until
        a restart."""
        aside = self.learning_set_aside
        if aside is not None and not aside.path.exists():
            self.learning_set_aside = None

    def _on_event(self, event: LearningEvent | VocabularyChanged) -> None:
        if isinstance(event, VocabularyChanged):
            self.changed.emit(event.what.value)

    @property
    def dictionary_problem(self) -> DictionaryProblem | None:
        """Why the learner's dictionary is out - None while it answers.
        While it's out, it answers nothing: captions run without word marks
        or counting, and a lookup says what's wrong and how to fix it."""
        return self._problem()

    @property
    def ready(self) -> bool:
        """Whether every word split - these' and each other full language's
        (`also`) - answers without reading its dictionary first
        (`ChineseDictionary.ready`; an English dictionary always)."""
        return all(tools.dictionary.ready for tools in self.every)

    def prepare(self) -> None:
        """Prepare each language's dictionary on its own thread.

        Show captions immediately. Count and mark words after
        `dictionary_ready`, then hand off vocabulary facts and search
        text to the UI thread as each read completes."""
        if self.basic and not self._beside:  # the packs are shared: once
            threading.Thread(
                target=self._warm_basic, name="basic dictionaries", daemon=True
            ).start()
        for other in self.also.values():
            other.prepare()
        dictionary = self.dictionary
        splits = isinstance(dictionary, ChineseDictionary) and not dictionary.ready
        facts = self.vocabulary.facts_to_read()
        scheme = self.vocabulary.scheme
        met = [e for e in self.vocabulary.met_entries() if e not in self._texts]

        def read() -> None:
            ahead = None
            try:
                if splits and isinstance(dictionary, ChineseDictionary):
                    try:
                        dictionary.prepare()
                    finally:  # failed too: see `dictionary_ready`
                        self.dictionary_ready.emit()
                sizes = (
                    scheme,
                    dictionary.words_in_ranks(FREQUENCY_BANDS),
                    dictionary.words_at_levels(scheme),
                )
                ahead = _ReadAhead(facts(), sizes)
            finally:  # failed too: Words isn't left waiting
                self._read.emit(ahead)
            texts, lines, az = {}, {}, {}
            for entry_id in met:
                text = _text(dictionary, entry_id)
                if text is not None:
                    texts[entry_id] = text
                    lines[entry_id] = search_line(
                        text.headword, text.traditional, text.reading, text.meaning
                    )
                    az[entry_id] = (
                        text.headword.casefold(),
                        text.reading.casefold(),
                        entry_id,
                    )
            self._described.emit((texts, lines, az))

        self.reading_ahead = True
        threading.Thread(target=read, name="dictionary", daemon=True).start()

    @Slot(object)
    def _ahead(self, ahead: _ReadAhead | None) -> None:
        if ahead is not None:
            self.vocabulary.know_facts(ahead.facts)
            if self._band_sizes is None:
                self._band_sizes = ahead.band_sizes
            self.read_ahead = True
        self.reading_ahead = False
        self.read_ahead_done.emit()

    @Slot(object)
    def _know_texts(
        self,
        read: tuple[
            Mapping[EntryId, EntryText],
            Mapping[EntryId, str],
            Mapping[EntryId, tuple[str, str, str]],
        ],
    ) -> None:
        """Texts read ahead, and their search lines and A–Z sort keys. A word
        the read didn't find is asked for again when wanted - the dictionary
        may have been out."""
        texts, lines, az = read
        for entry_id, text in texts.items():
            if self._texts.setdefault(entry_id, text) is text:
                self._search_lines[entry_id] = lines[entry_id]
                self._az_keys[entry_id] = az[entry_id]
        self.texts_read_ahead = True

    @property
    def search_lines(self) -> Mapping[EntryId, str]:
        """Each word's search line, from the text read ahead for it
        (`WordsLearner.search_lines`)."""
        return self._search_lines

    @property
    def az_keys(self) -> Mapping[EntryId, tuple[str, str, str]]:
        """Each word's A–Z sort key, from the text read ahead for it."""
        return self._az_keys

    def _warm_basic(self) -> None:
        """Each basic dictionary's word split reads its data on first use -
        simplemma's Spanish about 0.5 s - so a first word here, off the
        interface thread, keeps the first hover from waiting on it."""
        for basic in self.basic.values():
            basic.words("a")

    @property
    def is_chinese(self) -> bool:
        """For a Chinese learner (CC-CEDICT), not an English one (ECDICT)."""
        return isinstance(self.dictionary, ChineseDictionary)

    @property
    def language(self) -> str:
        """The language being learned: `zh`, `en`, or a pack's (`ru`)."""
        if self._pack is not None:
            return self._pack
        return "zh" if self.is_chinese else "en"

    def learns(self, caption_language: str | None) -> bool:
        """Whether a caption in `caption_language` counts as heard - its
        exposures, coverage and listening time: only one in the language
        being learned (`exposures.in_learned_language`)."""
        return in_learned_language(caption_language, self.language)

    def set_choices(
        self,
        choices: LanguageChoices,
        learned: Mapping[str, LanguageChoices] | None = None,
    ) -> None:
        """The learner's choices for this language, from the settings, and
        (`learned`) for each other language they learn, by its code: what
        captions mark and link follows, as it does a change of level
        (`changed`). Each other full language open beside these (`also`)
        gets its own, so its lines follow its links."""
        by_language = {**(learned or {}), self.language: choices}
        if (choices, by_language) != (self.choices, self._choices_by_language):
            self.choices, self._choices_by_language = choices, by_language
            self.changed.emit(Changed.LEVEL.value)
        for other in self.also.values():  # each open beside: its own
            other.set_choices(
                by_language.get(other.language, LanguageChoices()), learned
            )

    def choices_of(self, language: str | None) -> LanguageChoices | None:
        """What the learner chose for a row in `language`; None if it isn't
        a language they learn."""
        if not language:
            return None
        return self._choices_by_language.get(learned_code(language))

    def band_sizes(self) -> tuple[list[int], Mapping[int, int]]:
        """How many words each of Words' frequency bands has
        (`FREQUENCY_BANDS`), and each level of the learner's scheme - read
        from the dictionary once per scheme (about 40 ms for CC-CEDICT)."""
        scheme = self.vocabulary.scheme
        if self._band_sizes is None or self._band_sizes[0] != scheme:
            self._band_sizes = (
                scheme,
                self.dictionary.words_in_ranks(FREQUENCY_BANDS),
                self.dictionary.words_at_levels(scheme),
            )
        return self._band_sizes[1], self._band_sizes[2]

    def words_in(
        self,
        line: str,
        language: str | None = None,
        said: Iterable[tuple[int, int, str]] = (),
    ) -> list[WordInLine]:
        """Split the line with its language's tools or the pack for an
        unlearned language. Each `said` item maps a span to its translation.
        A phonetic translation can identify a Chinese name, e.g. 万里 in
        黄万里 ("Huang Wanli")."""
        language = self._resolve_language(language)
        if language is not None and self.is_basic(language):
            basic_dictionary = self.basic[language]
            return list(
                self._line_words.line_words(
                    basic_dictionary, line, language, self.vocabulary.scheme, said
                ).words
            )
        tools = self.of(language)
        dictionary = tools.dictionary
        return list(
            tools._line_words.line_words(
                dictionary,
                line,
                language or tools.language,
                tools.vocabulary.scheme,
                said,
            ).words
        )

    def pack_of(self, language: str | None) -> BasicDictionary | None:
        """Use the shared pack for readings even in languages the learner
        isn't studying. Return None if no pack is installed."""
        resolved = self._resolve_language(language)
        if not resolved:
            return None
        return self.basic.get(resolved) or self.basic.get(learned_code(resolved))

    def is_basic(self, language: str | None) -> bool:
        """Whether a row in `language` is looked up in a pack only - no
        learning data is open for it (it isn't learned, or its pack came
        after the start and its data opens in a moment): nothing is kept
        of its words. A pack's language learned and open is its own tools'
        (`of`), like Chinese and English."""
        resolved = self._resolve_language(language)
        if resolved is None or resolved not in self.basic:
            return False
        code = learned_code(resolved)
        return code != self.language and code not in self.also

    def knowledge_of(self, language: str | None) -> WordKnowledge | None:
        """Use the learned language's knowledge model when available.
        For other installed packs use ranks and the link threshold without
        storing progress. Return None when no dictionary covers the row."""
        resolved = self._resolve_language(language)
        if self.is_basic(resolved):
            return _BASIC_KNOWLEDGE
        tools = self.of(resolved)
        return tools.vocabulary.knowledge if tools.learns(resolved) else None

    def word_at(
        self, line: str, index: int, language: str | None = None
    ) -> tuple[int, int] | None:
        """Find the word at `index`, or return None if unknown.

        Use the script to recognise words from other learned languages.
        A basic pack keeps its own split for Latin text as well as its own
        script so mixed text such as Japanese with embedded English splits
        at the right boundary."""
        language = self._resolve_language(language)
        here = self.word_language(line[index : index + 1], language)
        if language is not None and language in self.basic and here in (language, "en"):
            pack_dictionary = self.basic[language]
            return self._line_words.line_words(
                pack_dictionary, line, language, self.vocabulary.scheme
            ).word_at(index)
        if here is not None and here in self.basic:
            pack_dictionary = self.basic[here]
            return self._line_words.line_words(
                pack_dictionary, line, here, self.vocabulary.scheme
            ).word_at(index)
        tools = self.of(here)
        dictionary = tools.dictionary
        if isinstance(dictionary, ChineseDictionary) and has_han(
            line[index : index + 1]
        ):
            return tools._line_words.line_words(
                dictionary, line, here or tools.language, tools.vocabulary.scheme
            ).word_at(index)
        if isinstance(dictionary, EnglishDictionary):
            return tools._line_words.line_words(
                dictionary, line, here or tools.language, tools.vocabulary.scheme
            ).word_at(index)
        return english_word_at(line, index)

    def lookup(self, word: str, language: str | None = None) -> list[DictionaryEntry]:
        """The entries for `word` from a row in `language`: in its basic
        dictionary if there's one, else its own full language's if that's
        learned (`of`), else the main language's."""
        resolved = self._resolve_language(language)
        if resolved is not None and resolved in self.basic:
            return self.basic[resolved].lookup(word)
        return self.of(resolved).dictionary.lookup(word)

    def form_reading(self, word: str, language: str | None = None) -> str:
        """How `word` itself is said, where a basic dictionary's pack marks
        it (Russian's stress on an inflected form) - "" otherwise."""
        resolved = self._resolve_language(language)
        if resolved is not None and resolved in self.basic:
            return self.basic[resolved].form_reading(word)
        return ""

    def parts(self, word: str, language: str | None = None) -> list[compounds.Part]:
        """The words a word a basic dictionary hasn't got is made of (a
        hyphenated word, a German compound: `BasicDictionary.parts`) - []
        in any other row."""
        resolved = self._resolve_language(language)
        if resolved is not None and resolved in self.basic:
            return self.basic[resolved].parts(word)
        return []

    def entry(self, entry_id: EntryId) -> DictionaryEntry | None:
        return self.dictionary.entry(entry_id)

    def examples(self, entry_id: EntryId) -> Sequence[Example]:
        return self.dictionary.examples(entry_id)

    def describe(self, entry_id: EntryId) -> EntryText | None:
        """An entry's text from the dictionary - Words' rows and its search,
        and words in the Anki file that were put in the deck without a
        lookup here: read ahead for every word met (`prepare`), else read
        now."""
        text = self._texts.get(entry_id)
        return text if text is not None else _text(self.dictionary, entry_id)

    def facts(self, entry: DictionaryEntry) -> EntryFacts:
        return entry.facts(self.vocabulary.scheme)


def describe_entry(
    dictionary: ChineseDictionary | EnglishDictionary | BasicDictionary,
    entry_id: EntryId,
) -> EntryText | None:
    """An entry's text (`LearningTools.describe`), read from the dictionary."""
    entry = dictionary.entry(entry_id)
    if entry is None:
        return None
    return EntryText(
        entry.headword,
        entry.traditional,
        entry.reading,
        short_meaning([entry]),
        entry.genders,
    )


_text = describe_entry
