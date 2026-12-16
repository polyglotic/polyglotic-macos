"""Words' read model (`WordsIndex`, polyglotic-hq 1044, 933 learning-3): it
answers as the three scans it replaced did, in every state - after any
generated run of learning changes, the facts read ahead midway or not - and
keeps up by the changes themselves: a counted caption works out only its
own words, nothing is built at the start, a level change keeps the order.

The scans are main's before 1044 (`old_*`, from 1c868cf54), kept here as
the reference. Made-up words only."""

import random
from collections import Counter
from collections.abc import Callable, Iterator
from datetime import UTC, date, datetime

import pytest
from tests.learning.fakes import Clock, MemoryLearningStore

from polyglotic_desktop.core.learning import words_index
from polyglotic_desktop.core.learning.bands import Tally, by_frequency, by_level
from polyglotic_desktop.core.learning.exposures import ExposureCount
from polyglotic_desktop.core.learning.lookups import LookupContext
from polyglotic_desktop.core.learning.statuses import StatusSource
from polyglotic_desktop.core.learning.vocabulary import (
    KEEP_HEARING_MIN,
    EntryText,
    FactsRead,
    Vocabulary,
)
from polyglotic_desktop.core.learning.words_index import Touched, Watched, WordsIndex
from polyglotic_desktop.core.shared import (
    EntryFacts,
    EntryId,
    Level,
    WordInLine,
    WordSaved,
    WordStatus,
    WordStatusChanged,
    WordUnsaved,
)
from polyglotic_desktop.ports.learning import (
    StoredExposures,
    StoredSavedWord,
    StoredStatus,
)

WORDS = 36
SCHEMES = ("hsk-2025", "hsk-3.0")
RUNS = 500
STEPS = 24


def eid(n: int) -> EntryId:
    return EntryId(f"made-up:{n}")


MERGED = {eid(7): eid(6), eid(19): eid(18)}
"""Entries a dictionary update merged into another (decision 0007): their
facts name the one they went into."""
MISSING = {eid(5), eid(23)}
"""Entries the dictionary no longer has."""
NAMES = {eid(11), eid(29)}


class Dictionary:
    """A made-up dictionary's facts in each scheme, counting its reads."""

    def __init__(self) -> None:
        self.reads = 0

    def __call__(self, entry_id: EntryId, scheme: str) -> EntryFacts | None:
        self.reads += 1
        if entry_id in MISSING or not entry_id.startswith("made-up:"):
            return None
        into = MERGED.get(entry_id, entry_id)
        n = int(into.split(":")[1])
        level = 1 + n % 6 if scheme == SCHEMES[0] else 1 + n % 4
        return EntryFacts(into, level, n * 300 + 1, into in NAMES)

    def describe(self, entry_id: EntryId) -> EntryText | None:
        if self(entry_id, SCHEMES[0]) is None:
            return None
        return EntryText(f"w{entry_id}", "", "wō", "a made-up word")


AT = datetime(2026, 11, 20, 9, 0, tzinfo=UTC)


def store(rng: random.Random) -> MemoryLearningStore:
    """A made-up learner: some words heard (the merged and missing ones
    among them), some given a status, some saved."""
    found = MemoryLearningStore()
    for n in rng.sample(range(1, WORDS + 1), WORDS // 2):
        heard = rng.randrange(6)
        found.exposures[eid(n)] = StoredExposures(
            eid(n), heard, rng.randrange(2), 0, date(2026, 11, 1)
        )
    for n in rng.sample(range(1, WORDS + 1), WORDS // 6):
        status = rng.choice(tuple(WordStatus)).value
        found.statuses[eid(n)] = StoredStatus(eid(n), status, "learner", AT)
    for n in rng.sample(range(1, WORDS + 1), WORDS // 9):
        found.words[eid(n)] = StoredSavedWord(
            eid(n), f"w{n}", "", "wō", "a made-up word", "", "", AT
        )
    return found


# -- the scans Words read before 1044 (main, 1c868cf54) ------------------------------


def old_status(v: Vocabulary, entry_id: EntryId) -> WordStatus:
    facts = v._facts_of(entry_id)
    own = v._statuses.get(facts.entry_id if facts else entry_id)
    if own is not None:
        return own.status
    return v.knowledge.status(facts) if facts else WordStatus.NEW


def old_met_entries(v: Vocabulary, status: WordStatus | None = None) -> list[EntryId]:
    exposures = v._exposures
    heard = [(-c.heard, -c.heard_by_you, e) for e, c in exposures.items()]
    others = (set(v._statuses) | set(v._saved)).difference(exposures)
    heard += [(0, 0, e) for e in others]
    if status is not None:
        heard = [row for row in heard if old_status(v, row[2]) is status]
    heard.sort()
    return [entry_id for _, _, entry_id in heard]


def old_met_words(v: Vocabulary) -> list[tuple[EntryFacts, WordStatus]]:
    found = []
    for entry_id, count in v._exposures.items():
        if count.heard <= 0:
            continue
        facts = v._facts_of(entry_id)
        if facts is None or facts.is_name:
            continue
        own = v._statuses.get(facts.entry_id)
        found.append((facts, own.status if own else v.knowledge.status(facts)))
    return found


def old_keep_hearing(v: Vocabulary, limit: int) -> list[tuple[EntryId, ExposureCount]]:
    found: list[tuple[EntryId, ExposureCount]] = []
    often = [
        (-c.heard, e, c) for e, c in v._exposures.items() if c.heard >= KEEP_HEARING_MIN
    ]
    often.sort()
    for _, entry_id, count in often:
        if len(found) >= limit:
            break
        facts = v._facts_of(entry_id)
        if facts is None or facts.is_name:
            continue
        own = v._statuses.get(facts.entry_id)
        if (own.status if own else v.knowledge.status(facts)) is WordStatus.NEW:
            found.append((entry_id, count))
    return found


def fresh_build(v: Vocabulary) -> WordsIndex:
    """A new index over the same maps and facts, built from nothing."""
    return WordsIndex(
        v._statuses,
        v._saved,
        v._exposures,
        Touched(),
        v._facts_of,
        v.knowledge.status,
        KEEP_HEARING_MIN,
    )


def check(v: Vocabulary) -> None:
    """The index equals a fresh build, and Vocabulary's answers the old scans'."""
    current, fresh = v.words_index, fresh_build(v)
    current.warm()
    fresh.warm()
    assert current.met_entries() == fresh.met_entries()
    assert current._met == fresh._met
    limit = len(v._exposures)
    assert current.keep_hearing(limit) == fresh.keep_hearing(limit)
    assert v.met_entries() == old_met_entries(v)
    for status in WordStatus:
        assert current.met_entries(status) == fresh.met_entries(status)
        assert v.met_entries(status) == old_met_entries(v, status)
    old = old_met_words(v)
    assert Counter(v.met_words()) == Counter(old)
    for sizes in ([1000, 1000, 3000, 5000], [3, 0, 7, 1]):
        assert v.bands.by_frequency(sizes) == by_frequency(old, sizes)
    levels = {level: 10 * level for level in range(8)}
    assert v.bands.by_level(levels) == by_level(old, levels)
    for limit in (1, 3, 51):
        assert v.keep_hearing(limit) == old_keep_hearing(v, limit)


# -- the generated runs ----------------------------------------------------------------


class Run:
    """One generated run of learning changes on a made-up learner."""

    def __init__(self, seed: int) -> None:
        self.rng = random.Random(seed)
        self.dictionary = Dictionary()
        self.clock = Clock(AT)
        self.v = Vocabulary(store(self.rng), self.dictionary, SCHEMES[0], self.clock)
        self.captions = 0
        self.read_ahead_at = self.rng.randrange(STEPS)
        self.ahead: Callable[[], FactsRead] | None = None

    def any_entry(self) -> EntryId:
        return eid(self.rng.randrange(1, WORDS + 3))  # a few beyond the dictionary

    def heard_words(self) -> list[WordInLine]:
        words = []
        for _ in range(self.rng.randrange(1, 6)):
            facts = self.dictionary(self.any_entry(), self.v.scheme)
            if facts is not None:
                words.append(WordInLine(0, 2, facts))
        return words

    def step(self, n: int) -> None:
        rng, v = self.rng, self.v
        self.clock.advance(minutes=1)
        if n == self.read_ahead_at:  # the read ahead is asked for...
            self.ahead = v.facts_to_read()
        if self.ahead is not None and rng.random() < 0.3:  # ...and lands later
            v.know_facts(self.ahead())
            self.ahead = None
        change = rng.randrange(100)
        if change < 34:
            self.captions += 1
            v.caption_finished(
                f"c{self.captions}", self.heard_words(), rng.random() < 0.2
            )
        elif change < 40 and self.captions:
            v.caption_withdrawn(f"c{rng.randrange(1, self.captions + 1)}")
        elif change < 58:
            source = rng.choice((StatusSource.LEARNER, StatusSource.ESTIMATED))
            picked = [self.any_entry() for _ in range(rng.randrange(1, 4))]
            v.set_statuses(picked, rng.choice(tuple(WordStatus)), source)
        elif change < 72:
            entry_id = self.any_entry()
            if v.saved_word(entry_id) is not None and rng.random() < 0.6:
                v.unsave(entry_id)
            else:
                v.save(
                    entry_id, "w", "", "wō", "a made-up word", LookupContext("a line"),
                )  # fmt: skip
        elif change < 75:
            v.unsave(self.any_entry())
        elif change < 85:
            pick = rng.randrange(4)
            if pick == 0:
                v.set_level(Level(rng.choice(SCHEMES), rng.randrange(1, 7)))
            elif pick == 1:
                v.set_known_words(rng.randrange(1, WORDS * 300))
            elif pick == 2:
                v.restore_line(None)
            else:
                v.set_level(Level(v.scheme, rng.randrange(1, 7)))
        elif change < 93:
            events: list[WordStatusChanged | WordSaved | WordUnsaved] = []
            for _ in range(rng.randrange(1, 4)):
                at = self.clock() if rng.random() < 0.7 else AT
                entry_id = self.any_entry()
                kind = rng.randrange(3)
                if kind == 0:
                    events.append(
                        WordStatusChanged(entry_id, rng.choice(tuple(WordStatus)), at)
                    )
                elif kind == 1:
                    events.append(WordSaved(entry_id, at))
                else:
                    events.append(WordUnsaved(entry_id, at))
            v.apply_from_server(events, self.dictionary.describe)
        elif change < 97:
            v.follow_merged_entries(MERGED)
        elif change < 99:
            v.listened("video")
        else:
            v.delete_learning_data()


@pytest.fixture(params=["moved", "sorted"])
def reordering(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> str:
    """Each way the order catches up: each entry moved, or sorted whole."""
    if request.param == "sorted":
        monkeypatch.setattr(words_index, "SORT_FROM", 2)
    return str(request.param)


def test_generated_changes_equal_a_fresh_build_and_the_old_scans(
    reordering: str,
) -> None:
    """500 seeded runs of 24 changes through `Vocabulary` - captions counted
    and withdrawn, statuses set (one or several, the learner's or
    estimated), words saved, moved and removed, categories added and
    removed, level changes (a scheme of its own included), the server's
    statuses and saves, merged entries followed, learning data deleted -
    with the read ahead asked for at a random step and landing later, or
    not at all; the index read after some steps and not others, so changes
    pile up between reads. After each, it equals a fresh build and the old
    scans."""
    for seed in range(RUNS):
        run = Run(seed)
        for n in range(STEPS):
            run.step(n)
            if run.rng.random() < 0.6:
                check(run.v)
        check(run.v)


# -- keeping up by the changes themselves ----------------------------------------------


@pytest.fixture
def estimates(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[EntryFacts]]:
    """Each status the index estimates, counted: its own estimator (the
    learner's `WordKnowledge.status`), wrapped as each index is made."""
    seen: list[EntryFacts] = []
    real = WordsIndex.__init__

    def made(self: WordsIndex, *args: object) -> None:
        *before, estimated, keep = args

        def counted(facts: EntryFacts) -> WordStatus:
            seen.append(facts)
            return estimated(facts)  # type: ignore[operator]

        real(self, *before, counted, keep)  # type: ignore[arg-type, call-arg]

    monkeypatch.setattr(WordsIndex, "__init__", made)
    yield seen


@pytest.fixture
def sorts(monkeypatch: pytest.MonkeyPatch) -> list[WordsIndex]:
    """Each time an index sorts its order whole, by index."""
    seen: list[WordsIndex] = []
    real = WordsIndex._sort

    def counted(self: WordsIndex) -> None:
        seen.append(self)
        real(self)

    monkeypatch.setattr(WordsIndex, "_sort", counted)
    return seen


def learner() -> tuple[Vocabulary, Dictionary]:
    dictionary = Dictionary()
    found = MemoryLearningStore()
    for n in range(1, WORDS + 1):
        found.exposures[eid(n)] = StoredExposures(eid(n), n % 7, 0, 0)
    return Vocabulary(found, dictionary, SCHEMES[0], Clock(AT)), dictionary


def test_nothing_is_built_at_the_start(
    estimates: list[EntryFacts], sorts: list[WordsIndex]
) -> None:
    """A learner's vocabulary made at the start works nothing out for
    Words; the order alone (what `prepare` asks for first) reads no facts."""
    v, dictionary = learner()
    assert (estimates, sorts) == ([], [])
    reads = dictionary.reads
    assert len(v.met_entries()) == WORDS
    assert (dictionary.reads, estimates, sorts) == (reads, [], [v.words_index])


def test_a_counted_caption_works_out_only_its_own_words(
    estimates: list[EntryFacts], sorts: list[WordsIndex]
) -> None:
    """Once built, a finished caption counted and Words read again estimates
    the caption's words alone, reads nothing from the dictionary and sorts
    nothing whole - before 1044's rework, every word met was worked out
    again (five passes at 30,000 words met)."""
    v, dictionary = learner()
    v.know_facts(v.facts_to_read()())
    check(v)
    reads, estimates[:], sorts[:] = dictionary.reads, [], []
    heard = [
        WordInLine(0, 2, f) for n in (3, 4, 9) if (f := dictionary(eid(n), SCHEMES[0]))
    ]
    dictionary.reads = reads
    v.caption_finished("c1", heard, False)
    v.met_words()
    v.met_entries()
    v.keep_hearing(51)
    assert sorted(f.entry_id for f in estimates) == [eid(3), eid(4), eid(9)]
    assert dictionary.reads == reads
    assert v.words_index not in sorts
    check(v)


def test_counting_a_caption_only_names_its_words(estimates: list[EntryFacts]) -> None:
    """The caption path itself works nothing out: it names the entries."""
    v, dictionary = learner()
    v.words_index.warm()
    estimates[:] = []
    facts = dictionary(eid(2), SCHEMES[0])
    assert facts is not None
    v.caption_finished("c1", [WordInLine(0, 2, facts)], False)
    assert estimates == []
    assert v._touched.entries == {eid(2)}


def test_a_level_change_estimates_again_and_keeps_the_order(
    sorts: list[WordsIndex],
) -> None:
    v, dictionary = learner()
    v.words_index.warm()
    v.set_level(Level(SCHEMES[0], 3))
    check(v)
    reads = dictionary.reads
    v.set_level(Level(SCHEMES[1], 2))  # facts of their own: read again
    check(v)
    assert dictionary.reads > reads
    assert sorts.count(v.words_index) == 1  # built once, never sorted again


def test_a_level_change_counts_again_only_the_words_it_changed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Only a word whose status the line changed is counted again in the
    bands: before 1044's finish every word met was, and a level change and
    the next read took 37.2 ms at 30,000 words met on gpubox (main: 29.2)."""
    v, _ = learner()
    v.set_status(eid(4), WordStatus.IGNORED)  # its own: the line can't move it
    v.words_index.warm()
    before = {facts.entry_id: s for facts, s in v.met_words()}
    counted: list[EntryFacts] = []
    real = Tally.add

    def add(self: Tally, word: tuple[EntryFacts, WordStatus]) -> None:
        counted.append(word[0])
        real(self, word)

    monkeypatch.setattr(Tally, "add", add)
    v.set_level(Level(SCHEMES[0], 1))
    after = {facts.entry_id: s for facts, s in v.met_words()}
    changed = sorted(e for e in after if after[e] is not before[e])
    assert changed and len(changed) < len(after)
    assert sorted(f.entry_id for f in counted) == changed
    assert after[eid(4)] is WordStatus.IGNORED
    check(v)


def test_the_read_ahead_landing_builds_the_index_for_words() -> None:
    v, _ = learner()
    v.know_facts(v.facts_to_read()())
    assert v.words_index._statused and v.words_index._ordered
    check(v)


def test_every_write_to_a_watched_map_names_its_entry() -> None:
    touched = Touched()
    a, b, c, d, e, f = (eid(n) for n in range(1, 7))
    watched = Watched(touched, {a: 1, b: 2})
    assert touched.entries == set()
    watched[c] = 3
    del watched[a]
    watched.pop(b)
    watched.pop(d, None)
    watched.setdefault(e, 5)
    watched.update({f: 6})
    watched |= {a: 7}
    key, _ = watched.popitem()
    assert touched.entries == {a, b, c, d, e, f, key}
    assert not touched.everything
    watched.clear()
    assert touched.everything
