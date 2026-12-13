"""The bands: words met by frequency band (a written form once, its best
status) or by level, each known / in the deck / new / not heard yet against
the dictionary's size; the rarer words apart; and the words met - heard in
a finished caption from what the PC played, names never (polyglotic-hq
project 163, 155's L1)."""

import random

from tests.learning.fakes import facts, words_of
from tests.learning.test_vocabulary import ENTRIES, Setup, eid

from polyglotic_desktop.core.learning.bands import (
    FREQUENCY_BANDS,
    Band,
    Tally,
    by_frequency,
    by_level,
)
from polyglotic_desktop.core.shared import EntryFacts, EntryId, Level, WordStatus

K, D, N, I = WordStatus.KNOWN, WordStatus.LEARNING, WordStatus.NEW, WordStatus.IGNORED


def word(rank: int | None, level: int | None = None, name: str = "") -> EntryFacts:
    return facts(name or f"r{rank}", level=level, rank=rank)


def test_frequency_bands_by_status_against_their_sizes() -> None:
    met = [
        (word(5), K),
        (word(6), I),  # ignored: known
        (word(900), D),
        (word(1500), N),
        (word(9000), N),
        (word(12000), K),  # past the last band: rarer
        (word(None), N),  # no rank: rarer
    ]
    bands, rarer = by_frequency(met, [1000, 1000, 3000, 5000])
    assert bands == [
        Band(known=2, deck=1, new=0, size=1000),
        Band(known=0, deck=0, new=1, size=1000),
        Band(size=3000),
        Band(known=0, deck=0, new=1, size=5000),
    ]
    assert bands[0].not_heard == 997 and bands[2].not_heard == 3000
    assert rarer == Band(known=1, deck=0, new=1, size=None) and rarer.not_heard == 0


def test_a_written_form_counts_once_with_its_best_status() -> None:
    """还 hái and huán share a rank: one word, known if either is."""
    hai, huan = facts("hai", rank=40), facts("huan", rank=40)
    bands, _ = by_frequency([(hai, N), (huan, K)], [1000, 1000, 3000, 5000])
    assert bands[0] == Band(known=1, size=1000)


def test_a_band_never_has_fewer_than_none_not_heard() -> None:
    assert Band(known=3, size=2).not_heard == 0


def test_level_bands() -> None:
    met = [(word(1, 1), K), (word(2, 1), D), (word(3, 2), N), (word(4, None), N)]
    assert by_level(met, {1: 300, 2: 200, 7: 5600}) == {
        1: Band(known=1, deck=1, size=300),
        2: Band(new=1, size=200),
        7: Band(size=5600),
    }


def test_words_met_are_heard_from_what_the_pc_played_names_never() -> None:
    s = Setup()
    s.vocab.set_level(Level("hsk-2025", 1))
    s.vocab.caption_finished("c1", words_of("我 今天 和 张伟 去 超市", ENTRIES), False)
    s.vocab.caption_finished("c2", words_of("酸奶", ENTRIES), True)  # the mic
    s.vocab.set_status(eid("超市"), WordStatus.IGNORED)
    met = {f.entry_id: status for f, status in s.vocab.met_words()}
    assert met == {
        eid("我"): K,  # level 1: estimated known
        eid("今天"): K,
        eid("和"): K,
        eid("去"): K,
        eid("超市"): I,
    }


def test_a_words_facts_are_read_from_the_dictionary_once() -> None:
    read: list[EntryId] = []
    s = Setup()

    def counting(entry_id: EntryId, scheme: str) -> EntryFacts | None:
        read.append(entry_id)
        return ENTRIES["我"] if entry_id == eid("我") else None

    s.vocab._facts = counting
    s.vocab.caption_finished("c1", words_of("我", ENTRIES), False)
    read.clear()
    for _ in range(3):
        s.vocab.met_words()
        s.vocab.vocabulary_list()
    assert read == []  # the counting looked it up already: kept since


def pass_per_band(
    met: list[tuple[EntryFacts, WordStatus]], sizes: list[int]
) -> tuple[list[Band], Band]:
    """`by_frequency` as it was before polyglotic-hq 1044 (main, 1c868cf54):
    the best status per rank, then a pass over every rank for each band."""
    best_of = {K: 3, I: 3, D: 2, N: 1}
    best: dict[int, WordStatus] = {}
    rarer: list[WordStatus] = []
    last = FREQUENCY_BANDS[-1][1]
    for found, status in met:
        rank = found.frequency_rank
        if rank is None or rank > last:
            rarer.append(status)
        elif rank not in best or best_of[status] > best_of[best[rank]]:
            best[rank] = status

    def band(statuses: list[WordStatus], size: int | None) -> Band:
        return Band(
            sum(s in (K, I) for s in statuses),
            statuses.count(D),
            statuses.count(N),
            size,
        )

    bands = [
        band([s for r, s in best.items() if first <= r <= end], size)
        for (first, end), size in zip(FREQUENCY_BANDS, sizes, strict=True)
    ]
    return bands, band(rarer, None)


def test_frequency_bands_counted_in_one_pass_equal_a_pass_per_band() -> None:
    """300 seeded sets of words met - ranks in each band, at its edges,
    past the last, none, below the first; written forms shared by several
    entries with different statuses - give the bands they gave before."""
    rng = random.Random(1044)
    edges = [r for first, end in FREQUENCY_BANDS for r in (first, end)]
    for _ in range(300):
        met: list[tuple[EntryFacts, WordStatus]] = []
        for n in range(rng.randrange(60)):
            pick = rng.random()
            if pick < 0.1:
                rank: int | None = None
            elif pick < 0.3:
                rank = rng.choice(edges) + rng.choice((-1, 0, 1))
            elif pick < 0.35:
                rank = rng.choice((0, -3))
            else:
                rank = rng.randrange(1, 12_000)
            if met and rng.random() < 0.2:  # a written form another shares
                rank = met[-1][0].frequency_rank
            met.append((word(rank, name=f"w{n}"), rng.choice((K, D, N, I))))
        sizes = [rng.randrange(1, 5000) for _ in FREQUENCY_BANDS]
        assert by_frequency(met, sizes) == pass_per_band(met, sizes)


def test_band_counts_kept_as_words_come_and_go_equal_counting_at_once() -> None:
    """200 seeded runs of words met added and removed - shared ranks with
    different statuses, ranks at the bands' edges, past the last, none,
    below the first; levels in the sizes and not - kept in a `Tally` give
    what counting the words met at once gives, after each change."""
    rng = random.Random(1044)
    edges = [r for first, end in FREQUENCY_BANDS for r in (first, end)]
    levels = {1: 5, 2: 6, 3: 0, 4: 1}
    for _ in range(200):
        tally, met = Tally(), list[tuple[EntryFacts, WordStatus]]()
        for step in range(40):
            if met and rng.random() < 0.35:
                tally.remove(met.pop(rng.randrange(len(met))))
            else:
                pick = rng.random()
                rank: int | None = (
                    None
                    if pick < 0.1
                    else rng.choice(edges) + rng.choice((-1, 0, 1))
                    if pick < 0.4
                    else 0
                    if pick < 0.45
                    else rng.randrange(1, 12_000)
                )
                if met and rng.random() < 0.3:  # a written form another shares
                    rank = met[-1][0].frequency_rank
                level = rng.choice((None, 1, 2, 3, 9))
                status = rng.choice((K, D, N, I))
                met.append((word(rank, level=level, name=f"w{step}"), status))
                tally.add(met[-1])
            sizes = [rng.randrange(1, 5000) for _ in FREQUENCY_BANDS]
            assert tally.by_frequency(sizes) == by_frequency(met, sizes)
            assert tally.by_level(levels) == by_level(met, levels)
