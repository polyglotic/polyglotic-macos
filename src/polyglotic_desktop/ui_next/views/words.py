"""Words - today's Vocabulary, renamed (polyglotic-hq project 109's
structure, section 7; 049) - as plain Python, no Qt: what a word's row
shows, which rows a search finds, the learner's level in words, and the
page's sections, one per language learned (`language_groups`).

Every word comes from Learning (`Vocabulary`) and the dictionary, through
what `main` hands over (`WordsLearner`: today's learning tools). A row's
text is looked up only when the row is shown (`WordRows`), so a long list
costs nothing until it is scrolled to.
"""

import heapq
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from operator import itemgetter
from typing import Protocol

from polyglotic_desktop.core.learning.levels import KnownLine
from polyglotic_desktop.core.learning.saved_words import SavedWord
from polyglotic_desktop.core.learning.vocabulary import EntryText, Vocabulary
from polyglotic_desktop.core.learning.words_index import SEARCH_LINES, search_line
from polyglotic_desktop.core.lexicon.entries import SCHEMES
from polyglotic_desktop.core.shared import EntryId, WordStatus
from polyglotic_desktop.ports.anki_deck import AnkiDeckWriter
from polyglotic_desktop.ports.dictionary import Example

MAX_ROWS = 300
"""Words listed at once (today's): filter or search for the rest."""
YOUR_WORDS_ROWS = 8
"""Your words lists this many until Show all - the search finds the rest.
Every word met, listed, ran the page's length (the user, polyglotic-hq
250: "only need to show several lines")."""
SAVED_WORDS_ROWS = 8
"""Saved words lists this many until Show all. Every saved word, listed,
ran the page's length as Your words had (polyglotic-hq 258, the user's
F24 in 250)."""
KEEP_HEARING_FIRST = 5
"""Words you keep hearing lists this many first; each Show more adds
`KEEP_HEARING_STEP` (up to `MAX_ROWS`). Twenty at once was a long list
before Your words (the user, polyglotic-hq 250: "should have a show more
button")."""
KEEP_HEARING_STEP = 10


class WordsLearner(Protocol):
    """What Words needs of the learning tools (`ui.learning.LearningTools`,
    handed over by `main`)."""

    @property
    def vocabulary(self) -> Vocabulary: ...

    @property
    def is_chinese(self) -> bool: ...

    @property
    def language(self) -> str:
        """The language these words are in: `zh`, `en`, or a pack
        language's code (`ru`; decision 0175)."""
        ...

    @property
    def deck_writer(self) -> AnkiDeckWriter | None: ...

    @property
    def reading_ahead(self) -> bool:
        """What Words reads for every word met is being read at the start:
        Words says so until it's back (polyglotic-hq 220)."""
        ...

    def examples(self, entry_id: EntryId) -> Sequence[Example]: ...

    def describe(self, entry_id: EntryId) -> EntryText | None:
        """A word's text from the dictionary - read ahead for every word met
        at the start, so a search reads nothing (polyglotic-hq 220)."""
        ...

    @property
    def search_lines(self) -> Mapping[EntryId, str]:
        """Each word's search line (`search_line`), made from the text read
        ahead for it (`describe`) on the dictionary's thread: a first search
        makes none (polyglotic-hq 1044)."""
        ...

    def band_sizes(self) -> tuple[list[int], Mapping[int, int]]: ...


@dataclass(frozen=True, slots=True)
class WordText:
    """A word's row: the headword, its other form (traditional, or none),
    the reading and a short meaning."""

    headword: str
    other: str
    reading: str
    meaning: str

    def matches(self, query: str) -> bool:
        """`query` (lower case, trimmed) is in the word, its other form, the
        reading or the meaning; an empty one matches everything."""
        if not query:
            return True
        return any(
            query in text.lower()
            for text in (self.headword, self.other, self.reading, self.meaning)
        )

    @property
    def search_text(self) -> str:
        """What a search looks in (`search_line`): a query without a line
        break is in it just when it `matches`."""
        return search_line(self.headword, self.other, self.reading, self.meaning)


def word_text(text: EntryText | None, saved: SavedWord | None) -> WordText | None:
    """The dictionary's text for a word (`WordsLearner.describe`), or what
    was kept when it was saved (the dictionary may have dropped it); None if
    neither has it."""
    if text is not None:
        return WordText(text.headword, text.traditional, text.reading, text.meaning)
    if saved is not None and saved.headword:
        return WordText(saved.headword, saved.traditional, saved.reading, saved.meaning)
    return None


AzKey = tuple[str, str, str]
"""A–Z sort key: casefolded headword, casefolded reading, then entry ID."""


class WordRows:
    """Rows of words, each one's text looked up the first time it is asked
    for and kept (a dictionary entry doesn't change while the app runs) -
    and, once searched, each word's `search_text`: one look per word, not
    four (polyglotic-hq 220). A search line read ahead (`ahead`:
    `WordsLearner.search_lines`) is used as it is (polyglotic-hq 1044)."""

    def __init__(
        self,
        text: Callable[[EntryId], WordText | None],
        ahead: Mapping[EntryId, str] | None = None,
        az_ahead: Mapping[EntryId, AzKey] | None = None,
    ) -> None:
        self._text = text
        self._ahead: Mapping[EntryId, str] = {} if ahead is None else ahead
        self._az_ahead: Mapping[EntryId, AzKey] = {} if az_ahead is None else az_ahead
        self._known: dict[EntryId, WordText | None] = {}
        self._searched: dict[EntryId, str] = {}
        self._az: dict[EntryId, AzKey] = {}

    def text(self, entry_id: EntryId) -> WordText | None:
        if entry_id not in self._known:
            self._known[entry_id] = self._text(entry_id)
        return self._known[entry_id]

    def top_az(
        self, entry_ids: Sequence[EntryId], limit: int | None
    ) -> tuple[list[EntryId], Mapping[EntryId, AzKey]]:
        """Top `limit` entries in A–Z order (or all if `limit` is None) and the
        per-entry key map used, reusing read-ahead keys without per-word lookup."""
        ahead = self._az_ahead
        if ahead:
            try:
                if limit is not None and len(entry_ids) > limit:
                    return heapq.nsmallest(
                        limit, entry_ids, key=ahead.__getitem__
                    ), ahead
                return sorted(entry_ids, key=ahead.__getitem__), ahead
            except KeyError:
                pass
        az = self._az
        for entry_id in entry_ids:
            if entry_id in az:
                continue
            key = ahead.get(entry_id)
            if key is None:
                text = self.text(entry_id)
                key = (
                    (text.headword.casefold(), text.reading.casefold(), entry_id)
                    if text is not None
                    else ("", "", entry_id)
                )
            az[entry_id] = key
        if limit is not None and len(entry_ids) > limit:
            return heapq.nsmallest(limit, entry_ids, key=az.__getitem__), az
        return sorted(entry_ids, key=az.__getitem__), az

    def found(self, entry_ids: Sequence[EntryId], query: str) -> list[EntryId]:
        """The words `query` finds, in order - every word with text if the
        query is empty (looked up only when shown)."""
        query = query.strip().lower()
        if not query:
            return list(entry_ids)
        if SEARCH_LINES in query:  # pasted: could span two of a word's texts
            return [
                entry_id
                for entry_id in entry_ids
                if (text := self.text(entry_id)) is not None and text.matches(query)
            ]
        ahead, searched, found = self._ahead, self._searched, []
        for entry_id in entry_ids:
            search_text = ahead.get(entry_id)
            if search_text is None:
                search_text = searched.get(entry_id)
            if search_text is None:
                text = self._known.get(entry_id) or self._text(entry_id)
                search_text = searched[entry_id] = text.search_text if text else ""
            if query in search_text:
                found.append(entry_id)
        return found


@dataclass(frozen=True, slots=True)
class LanguageGroup:
    """A language's section of Words: open or not, and whether it opens and
    closes at all."""

    language: str
    open: bool
    folds: bool


def language_groups(
    languages: Sequence[str], opened: Mapping[str, bool]
) -> list[LanguageGroup]:
    """Words' sections, one per language learned, in order (polyglotic-hq
    250, the user's F23). With one, it's simply open: nothing to fold. With
    several, each opens and closes and stays as the learner left it
    (`opened`, kept between runs); one never touched is open if it's the
    first - the language learned now - and closed otherwise (polyglotic-hq
    248: one language open at a time to start with)."""
    if len(languages) <= 1:
        return [LanguageGroup(language, True, False) for language in languages]
    return [
        LanguageGroup(language, opened.get(language, n == 0), True)
        for n, language in enumerate(languages)
    ]


@dataclass(frozen=True, slots=True)
class LevelLine:
    """The learner's level as Words says it: not picked; a scheme just
    starting; or a scheme and a level's name. `scheme` is the scheme's
    name (or its ID, if it isn't one this version knows)."""

    picked: bool
    scheme: str = ""
    level: str = ""
    """The level's name; empty: just starting (or the scheme unknown)."""
    words: int | None = None
    """A line said in words (polyglotic-hq 323): about this many of the
    most common ones; None for a level of a scheme."""


def level_line(line: KnownLine | None) -> LevelLine:
    if line is None:
        return LevelLine(False)
    if not line.by_level:
        return LevelLine(True, words=line.known)
    scheme = SCHEMES.get(line.scale)
    level = line.known
    if scheme is None:
        return LevelLine(True, line.scale, str(level))
    if level == 0:
        return LevelLine(True, scheme.name)
    return LevelLine(
        True, scheme.name, scheme.levels[min(level, len(scheme.levels)) - 1]
    )


class WordShow(StrEnum):
    """Which words the unified Words list shows (2909): Saved is default;
    Ignored is included under All."""

    SAVED = "saved"
    UNKNOWN = "unknown"
    KNOWN = "known"
    ALL = "all"


class WordSort(StrEnum):
    """How the unified Words list orders its rows (2909)."""

    RECENT = "recent"
    MOST_HEARD = "most_heard"
    AZ = "az"


@dataclass(frozen=True, slots=True)
class UnifiedWord:
    """One word in Words' cross-language list."""

    language: str
    entry_id: EntryId


class MultiWordRows(WordRows):
    """Lookup row text across all open languages by entry ID."""

    def __init__(self, by_language: Mapping[str, WordRows]) -> None:
        self._by_language = by_language
        super().__init__(self._lookup)

    def _lookup(self, entry_id: EntryId) -> WordText | None:
        for rows in self._by_language.values():
            found = rows.text(entry_id)
            if found is not None:
                return found
        return None

    def text_for(self, language: str, entry_id: EntryId) -> WordText | None:
        rows = self._by_language.get(language)
        return rows.text(entry_id) if rows is not None else self.text(entry_id)


def _raw_entries(vocab: Vocabulary, show: WordShow) -> Sequence[EntryId]:
    if show is WordShow.SAVED:
        return [w.entry_id for w in vocab.saved_words]
    if show is WordShow.UNKNOWN:
        return vocab.met_entries(WordStatus.NEW)
    if show is WordShow.KNOWN:
        return vocab.met_entries(WordStatus.KNOWN)
    return vocab.met_entries(None)


def word_list_page(
    learners: Sequence[WordsLearner],
    rows_by_language: Mapping[str, WordRows],
    *,
    language: str | None = None,
    show: WordShow = WordShow.SAVED,
    sort: WordSort = WordSort.RECENT,
    query: str = "",
    limit: int | None = None,
) -> tuple[list[UnifiedWord], int]:
    """Filter and take up to `limit` sorted words across open languages (2909, 2923).

    Uses per-language cached sort keys (`WordsIndex` and `WordRows`) and
    `heapq.nsmallest` so only the displayed slice is ordered, returning
    `(shown, total_matching)`.
    """
    chosen = [
        learner
        for learner in learners
        if language is None or learner.language == language
    ]
    trimmed = query.strip()
    matched_by_lang: list[tuple[WordsLearner, Sequence[EntryId]]] = []
    total = 0
    for learner in chosen:
        raw = _raw_entries(learner.vocabulary, show)
        matched: Sequence[EntryId] = (
            rows_by_language[learner.language].found(raw, trimmed) if trimmed else raw
        )
        total += len(matched)
        if matched:
            matched_by_lang.append((learner, matched))

    if not matched_by_lang:
        return [], 0

    if sort is WordSort.RECENT:
        if len(matched_by_lang) == 1:
            learner, matched = matched_by_lang[0]
            keys = learner.vocabulary.recent_keys()
            top = (
                heapq.nsmallest(limit, matched, key=keys.__getitem__)
                if limit is not None and len(matched) > limit
                else sorted(matched, key=keys.__getitem__)
            )
            return [UnifiedWord(learner.language, eid) for eid in top], total
        recent_pool: list[tuple[tuple[float, int], UnifiedWord]] = []
        for learner, matched in matched_by_lang:
            keys = learner.vocabulary.recent_keys()
            top = (
                heapq.nsmallest(limit, matched, key=keys.__getitem__)
                if limit is not None and len(matched) > limit
                else list(matched)
            )
            lang = learner.language
            recent_pool.extend((keys[eid], UnifiedWord(lang, eid)) for eid in top)
        recent_pool.sort(key=itemgetter(0))
        if limit is not None:
            recent_pool = recent_pool[:limit]
        return [item for _, item in recent_pool], total

    if sort is WordSort.MOST_HEARD:
        preordered = show is not WordShow.SAVED
        if len(matched_by_lang) == 1:
            learner, matched = matched_by_lang[0]
            if preordered:
                top = list(matched[:limit]) if limit is not None else list(matched)
            else:
                heard_keys = learner.vocabulary.most_heard_keys()
                top = (
                    heapq.nsmallest(limit, matched, key=heard_keys.__getitem__)
                    if limit is not None and len(matched) > limit
                    else sorted(matched, key=heard_keys.__getitem__)
                )
            return [UnifiedWord(learner.language, eid) for eid in top], total
        heard_pool: list[tuple[tuple[int, int, EntryId], UnifiedWord]] = []
        for learner, matched in matched_by_lang:
            heard_keys = learner.vocabulary.most_heard_keys()
            if preordered:
                top = list(matched[:limit]) if limit is not None else list(matched)
            elif limit is not None and len(matched) > limit:
                top = heapq.nsmallest(limit, matched, key=heard_keys.__getitem__)
            else:
                top = list(matched)
            lang = learner.language
            heard_pool.extend((heard_keys[eid], UnifiedWord(lang, eid)) for eid in top)
        heard_pool.sort(key=itemgetter(0))
        if limit is not None:
            heard_pool = heard_pool[:limit]
        return [item for _, item in heard_pool], total

    # WordSort.AZ
    if len(matched_by_lang) == 1:
        learner, matched = matched_by_lang[0]
        top, _ = rows_by_language[learner.language].top_az(matched, limit)
        return [UnifiedWord(learner.language, eid) for eid in top], total
    az_pool: list[tuple[AzKey, UnifiedWord]] = []
    for learner, matched in matched_by_lang:
        lang = learner.language
        top, az_keys = rows_by_language[lang].top_az(matched, limit)
        az_pool.extend((az_keys[eid], UnifiedWord(lang, eid)) for eid in top)
    az_pool.sort(key=itemgetter(0))
    if limit is not None:
        az_pool = az_pool[:limit]
    return [item for _, item in az_pool], total


def word_list_entries(
    learners: Sequence[WordsLearner],
    rows_by_language: Mapping[str, WordRows],
    *,
    language: str | None = None,
    show: WordShow = WordShow.SAVED,
    sort: WordSort = WordSort.RECENT,
    query: str = "",
    limit: int | None = None,
) -> list[UnifiedWord]:
    """Filter and sort met/saved words across open languages (2909)."""
    shown, _ = word_list_page(
        learners,
        rows_by_language,
        language=language,
        show=show,
        sort=sort,
        query=query,
        limit=limit,
    )
    return shown
