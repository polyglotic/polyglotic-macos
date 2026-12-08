"""Bands: the words the learner has met, by how common they are or by
level, and where they stand in each (glossary: band; polyglotic-hq
project 155, section 5.2, mock 2).

A band is a run of frequency ranks (the top 1,000, 1,001-2,000, 2,001-
5,000, 5,001-10,000) or one level of the learner's level scheme (HSK 1
to 7-9). Each counts its words met - heard in at least one finished
caption from what the PC played, names left out - as known (or ignored),
in the deck, or new, by their status now; the rest of the band's words
are not heard yet. A word met but ranked past the last band, or with no
rank, is "rarer".

Frequency bands count written forms: entries that share a written form
share its rank (还 hái and huán), so a rank is one word, with the best
status among its met entries. Level bands count entries. Each band's
size is the dictionary's (Lexicon's), handed in.
"""

from bisect import bisect_right
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Protocol

from polyglotic_desktop.core.shared import EntryFacts, WordStatus

FREQUENCY_BANDS: tuple[tuple[int, int], ...] = (
    (1, 1000),
    (1001, 2000),
    (2001, 5000),
    (5001, 10000),
)
"""The runs of frequency ranks Words shows (155's mock 2), commonest first."""

MetWord = tuple[EntryFacts, WordStatus]
"""A word the learner has met, and its status now."""

_BEST = {
    WordStatus.KNOWN: 3,
    WordStatus.IGNORED: 3,
    WordStatus.LEARNING: 2,
    WordStatus.NEW: 1,
}


@dataclass(frozen=True)
class Band:
    """A band's words met, by status, and its size (None: no size - the
    rarer words)."""

    known: int = 0
    deck: int = 0
    new: int = 0
    size: int | None = None

    @property
    def met(self) -> int:
        return self.known + self.deck + self.new

    @property
    def not_heard(self) -> int:
        """The band's words not heard yet (0 for one without a size)."""
        return max(0, (self.size or 0) - self.met)


def _band(statuses: Iterable[WordStatus], size: int | None) -> Band:
    known = deck = new = 0
    for status in statuses:
        if status is WordStatus.LEARNING:
            deck += 1
        elif status is WordStatus.NEW:
            new += 1
        else:
            known += 1
    return Band(known, deck, new, size)


def by_frequency(
    met: Iterable[MetWord], sizes: Sequence[int]
) -> tuple[list[Band], Band]:
    """The `FREQUENCY_BANDS`, each with its size from `sizes` (in the same
    order), and the rarer words met. One pass over the words met and one
    over their ranks, counting as it goes: Words counts them at each show,
    and a pass over every rank for each band took a fifth of its first show
    at 30,000 words met (polyglotic-hq 1044)."""
    best: dict[int, int] = {}  # a rank's best status, as `_BEST` ranks it
    rarer = [0, 0, 0, 0]  # by `_BEST`: new 1, deck 2, known 3
    last = FREQUENCY_BANDS[-1][1]
    for facts, status in met:
        rank, value = facts.frequency_rank, _BEST[status]
        if rank is None or rank > last:
            rarer[value] += 1
        elif value > best.get(rank, 0):
            best[rank] = value
    counts = [[0, 0, 0, 0] for _ in FREQUENCY_BANDS]
    for rank, value in best.items():
        band = _band_of(rank)
        if band is not None:
            counts[band][value] += 1
    bands = [
        Band(count[3], count[2], count[1], size)
        for count, size in zip(counts, sizes, strict=True)
    ]
    return bands, Band(rarer[3], rarer[2], rarer[1], None)


def by_level(met: Iterable[MetWord], sizes: Mapping[int, int]) -> dict[int, Band]:
    """Each level of `sizes` (level -> its words), lowest first, with the
    words met at it."""
    statuses: dict[int, list[WordStatus]] = {level: [] for level in sizes}
    for facts, status in met:
        if facts.level in statuses:
            statuses[facts.level].append(status)
    return {level: _band(statuses[level], sizes[level]) for level in sorted(statuses)}


class BandCounts(Protocol):
    """The word-band counts kept by Learning and supplied to Words."""

    def by_frequency(self, sizes: Sequence[int]) -> tuple[list[Band], Band]: ...

    def by_level(self, sizes: Mapping[int, int]) -> dict[int, Band]: ...


class Tally:
    """The bands' counts kept as words met come and go (polyglotic-hq 1044):
    what `by_frequency` and `by_level` count of the words met added and not
    removed, each answered without a pass over them - Words' read model
    keeps one, so a first show after a caption counts nothing again."""

    def __init__(self) -> None:
        self._at_rank: dict[int, list[int]] = {}
        """Each rank's words met by status, as `_BEST` ranks them."""
        self._ranks = [[0, 0, 0, 0] for _ in FREQUENCY_BANDS]
        """Each band's ranks by their best status."""
        self._rarer = [0, 0, 0, 0]
        self._levels: dict[int | None, list[int]] = {}

    def add(self, word: MetWord) -> None:
        self._count(word, 1)

    def remove(self, word: MetWord) -> None:
        self._count(word, -1)

    def _count(self, word: MetWord, by: int) -> None:
        facts, status = word
        value = _BEST[status]
        self._levels.setdefault(facts.level, [0, 0, 0, 0])[value] += by
        rank = facts.frequency_rank
        if rank is None or rank > FREQUENCY_BANDS[-1][1]:
            self._rarer[value] += by
            return
        counts = self._at_rank.setdefault(rank, [0, 0, 0, 0])
        was = _best(counts)
        counts[value] += by
        now = _best(counts)
        band = _band_of(rank)
        if was != now and band is not None:
            self._ranks[band][was] -= 1
            self._ranks[band][now] += 1

    def by_frequency(self, sizes: Sequence[int]) -> tuple[list[Band], Band]:
        bands = [
            Band(count[3], count[2], count[1], size)
            for count, size in zip(self._ranks, sizes, strict=True)
        ]
        rarer = self._rarer
        return bands, Band(rarer[3], rarer[2], rarer[1], None)

    def by_level(self, sizes: Mapping[int, int]) -> dict[int, Band]:
        none = [0, 0, 0, 0]
        found = {}
        for level in sorted(sizes):
            count = self._levels.get(level, none)
            found[level] = Band(count[3], count[2], count[1], sizes[level])
        return found


def _best(counts: list[int]) -> int:
    """The best status among a rank's counts (`_BEST`'s), 0 for none."""
    return 3 if counts[3] else 2 if counts[2] else 1 if counts[1] else 0


_STARTS = [first for first, _ in FREQUENCY_BANDS]


def _band_of(rank: int) -> int | None:
    """Which of `FREQUENCY_BANDS` a rank is in, if any."""
    band = bisect_right(_STARTS, rank) - 1
    return band if band >= 0 and rank <= FREQUENCY_BANDS[band][1] else None
