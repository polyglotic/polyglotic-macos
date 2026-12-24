"""The unified Words list, search and progress by language.

Every word comes from Learning (`Vocabulary`) and the dictionary, through
what `main` hands over (`WordsLearner`: learning tools). A row's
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
from polyglotic_desktop.ports.dictionary import Example, Gender

MAX_ROWS = 300
"""Words listed at once: filter or search for the rest."""
SAVED_WORDS_ROWS = 8
"""Show the first eight matches until the learner chooses Show all."""


class WordsLearner(Protocol):
    """What Words needs of the learning tools (`ui.learning.LearningTools`,
    handed over by `main`)."""

    @property
    def vocabulary(self) -> Vocabulary: ...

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
        Words says so until it's back."""
        ...

    def examples(self, entry_id: EntryId) -> Sequence[Example]: ...

    def describe(self, entry_id: EntryId) -> EntryText | None:
        """A word's text from the dictionary - read ahead for every word met
        at the start, so a search reads nothing."""
        ...

    @property
    def search_lines(self) -> Mapping[EntryId, str]:
        """Each word's search line (`search_line`), made from the text read
        ahead for it (`describe`) on the dictionary's thread: a first search
        makes none."""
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
    genders: tuple[Gender, ...] = ()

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
        return WordText(
            text.headword, text.traditional, text.reading, text.meaning, text.genders
        )
    if saved is not None and saved.headword:
        return WordText(saved.headword, saved.traditional, saved.reading, saved.meaning)
    return None


AzKey = tuple[str, str, str]
"""A–Z sort key: casefolded headword, casefolded reading, then entry ID."""


class WordRows:
    """Rows of words, each one's text looked up the first time it is asked
    for and kept (a dictionary entry doesn't change while the app runs) -
    and, once searched, each word's `search_text`: one look per word, not
    four. A search line read ahead (`ahead`:
    `WordsLearner.search_lines`) is used as it is."""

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
                text = self.text(entry_id)
                search_text = searched[entry_id] = text.search_text if text else ""
            if query in search_text:
                found.append(entry_id)
        return found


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
    """A line said in words: about this many of the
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
    """Which words the unified Words list shows: Saved is default;
    Ignored is included under All."""

    SAVED = "saved"
    UNKNOWN = "unknown"
    KNOWN = "known"
    ALL = "all"


class WordSort(StrEnum):
    """How the unified Words list orders its rows."""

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


def _top_across[K: (tuple[float, int], tuple[int, int, EntryId], AzKey)](
    matched_by_lang: Sequence[tuple[WordsLearner, Sequence[EntryId]]],
    limit: int | None,
    select: Callable[
        [WordsLearner, Sequence[EntryId]], tuple[list[EntryId], Mapping[EntryId, K]]
    ],
) -> list[UnifiedWord]:
    """Take the top `limit` entries across one or more learners using `select`."""
    if len(matched_by_lang) == 1:
        learner, matched = matched_by_lang[0]
        top, _ = select(learner, matched)
        return [UnifiedWord(learner.language, eid) for eid in top]
    pool: list[tuple[K, UnifiedWord]] = []
    for learner, matched in matched_by_lang:
        top, keys = select(learner, matched)
        lang = learner.language
        pool.extend((keys[eid], UnifiedWord(lang, eid)) for eid in top)
    pool.sort(key=itemgetter(0))
    if limit is not None:
        pool = pool[:limit]
    return [item for _, item in pool]


def _pick_by_key[K: (tuple[float, int], tuple[int, int, EntryId])](
    matched: Sequence[EntryId],
    keys: Mapping[EntryId, K],
    limit: int | None,
    *,
    preordered: bool = False,
) -> list[EntryId]:
    if preordered:
        return list(matched[:limit]) if limit is not None else list(matched)
    if limit is not None and len(matched) > limit:
        return heapq.nsmallest(limit, matched, key=keys.__getitem__)
    return sorted(matched, key=keys.__getitem__)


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
    """Filter and take up to `limit` sorted words across open languages."""
    trimmed = query.strip()
    matched_by_lang: list[tuple[WordsLearner, Sequence[EntryId]]] = []
    total = 0
    for learner in learners:
        if language is not None and learner.language != language:
            continue
        raw = _raw_entries(learner.vocabulary, show)
        matched = (
            rows_by_language[learner.language].found(raw, trimmed) if trimmed else raw
        )
        total += len(matched)
        if matched:
            matched_by_lang.append((learner, matched))
    if not matched_by_lang:
        return [], 0
    if sort is WordSort.RECENT:
        fn = lambda lr, m: (
            _pick_by_key(m, (k := lr.vocabulary.recent_keys()), limit),
            k,
        )
        return _top_across(matched_by_lang, limit, fn), total
    if sort is WordSort.MOST_HEARD:
        pre = show is not WordShow.SAVED
        fn2 = lambda lr, m: (
            _pick_by_key(
                m, (k := lr.vocabulary.most_heard_keys()), limit, preordered=pre
            ),
            k,
        )
        return _top_across(matched_by_lang, limit, fn2), total
    return (
        _top_across(
            matched_by_lang,
            limit,
            lambda lr, m: rows_by_language[lr.language].top_az(m, limit),
        ),
        total,
    )
