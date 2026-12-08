"""The level as a known line with its learning window, and statuses
estimated from it (polyglotic-hq 323; before it, project 019's curve)."""

import math

import pytest
from tests.learning.fakes import facts

from polyglotic_desktop.core.learning.knowing import (
    Confidence,
    Reason,
    WordKnowledge,
)
from polyglotic_desktop.core.learning.levels import (
    DEFAULT_WINDOW,
    WORDS,
    KnownLine,
    LanguageChoices,
    LinkChoice,
    place,
)
from polyglotic_desktop.core.learning.statuses import StatusRecord, StatusSource
from polyglotic_desktop.core.shared import Level, WordStatus


def test_a_picked_level_counts_words_at_or_below_it_as_known() -> None:
    line = KnownLine.picked(Level("hsk-2025", 4))
    assert line == KnownLine("hsk-2025", 4) and line.by_level
    assert [line.knows(facts("w", level=level)) for level in range(1, 8)] == [
        True, True, True, True, False, False, False,
    ]  # fmt: skip
    assert not line.knows(facts("w", level=None))  # not on the HSK lists


def test_just_starting_knows_nothing_yet() -> None:
    line = KnownLine.picked(Level("hsk-2025", 0))
    assert line.known == 0
    assert not line.knows(facts("w", level=1))
    assert not KnownLine.words(0).knows(facts("w", level=None, rank=1))


def test_a_levels_window_is_the_next_level() -> None:
    line = KnownLine.picked(Level("hsk-2025", 2))
    window = line.window()
    assert [
        window.reaches(facts("w", level=level)) for level in (1, 2, 3, 4, None)
    ] == [True, True, True, False, False]


def _as_the_curve_did(midpoint: float, level: int | None) -> tuple[bool, bool]:
    """Known and within reach as the level curve gave them before 323
    (slope 2, known from a chance of 0.6, reach one level past the
    midpoint) - written out here, the curve being gone."""
    if level is None:
        return False, False
    chance = 1.0 / (1.0 + math.exp(2.0 * (level - midpoint)))
    return chance >= 0.6, level <= midpoint + 1.0


@pytest.mark.parametrize("scheme", ["hsk-2025", "hsk-2021", "en-frequency"])
@pytest.mark.parametrize("picked", range(8))
def test_a_level_kept_before_323_reads_as_it_always_did(
    scheme: str, picked: int
) -> None:
    """Every level a learner has stored - a scheme and the midpoint half a
    level above the level picked - gives each word what the curve gave
    it: nothing they see changes until they change their level."""
    stored = picked + 0.5
    line = KnownLine.stored(scheme, stored)
    assert line == KnownLine.picked(Level(scheme, picked))
    assert line.midpoint == stored  # and is kept as it was
    for level in [*range(1, 9), None]:
        word = facts("w", level=level, rank=5, level_words=1)  # by level alone
        known, within_reach = _as_the_curve_did(stored, level)
        assert line.knows(word) is known
        assert line.window().reaches(word) is within_reach


def test_a_line_in_words_knows_the_most_common_words() -> None:
    line = KnownLine.words(3000)
    assert line == KnownLine(WORDS, 3000) and not line.by_level
    assert line.knows(facts("w", level=None, rank=3000))
    assert not line.knows(facts("w", level=None, rank=3001))
    assert not line.knows(facts("w", level=None, rank=None))
    window = line.window()
    assert DEFAULT_WINDOW == 1000 and window.last == 4000
    assert window.reaches(facts("w", level=None, rank=4000))
    assert not window.reaches(facts("w", level=None, rank=4001))  # rarer
    assert window.reaches(facts("w", level=None, rank=10))
    # kept as the store's two values, and read back
    assert (line.scale, line.midpoint) == ("words", 3000.0)
    assert KnownLine.stored("words", 3000.0) == line


def test_a_window_an_older_app_kept_is_read_as_nothing_and_kept() -> None:
    """The window's size is the factory one since 0.2.0 (1663 U5): a size
    kept by an older version is not read, and a new choice keeps it."""
    older = {"window": "unlimited", "links": "off", "later": 1}
    assert LanguageChoices.from_stored(older) == LanguageChoices(LinkChoice.OFF)
    assert LanguageChoices.from_stored({"window": 3000}) == LanguageChoices()
    assert LanguageChoices(LinkChoice.PAST_KNOWN, 1500).kept_with(older) == {
        "window": "unlimited",
        "later": 1,
        "links": "past_known",
        "links_from": 1500,
    }
    assert LanguageChoices().kept_with({"window": 2000, "links": "off"}) == {
        "window": 2000
    }
    assert LanguageChoices().kept_with(None) == {}


def test_a_words_place_is_the_better_of_its_rank_and_its_levels_vocabulary() -> None:
    assert place(facts("w", level=None, rank=250)) == 250
    assert place(facts("w", level=1, rank=6361, level_words=300)) == 300
    assert place(facts("w", level=4, rank=40, level_words=2000)) == 40
    assert place(facts("w", level=7, rank=None, level_words=11000)) == 11000
    assert place(facts("w", level=None, rank=None)) is None


def status_on(line: KnownLine, own: StatusRecord | None = None) -> WordKnowledge:
    """What a learner with `line` knows, `own` set on every word if given."""
    return WordKnowledge(lambda _: own, lambda: line, line)


def test_default_statuses_are_computed_from_the_line() -> None:
    status = status_on(KnownLine.picked(Level("hsk-2025", 3))).status
    assert status(facts("easy", level=2)) is WordStatus.KNOWN
    assert status(facts("hard", level=5)) is WordStatus.NEW
    assert status(facts("off-list", level=None)) is WordStatus.NEW
    assert status(facts("Beijing", is_name=True)) is WordStatus.IGNORED
    # just starting, everything is new
    starting = status_on(KnownLine.picked(Level("hsk-2025", 0))).status
    assert starting(facts("easy", level=1)) is WordStatus.NEW
    words = status_on(KnownLine.words(1000)).status
    assert words(facts("a", level=None, rank=900)) is WordStatus.KNOWN
    assert words(facts("b", level=None, rank=1100)) is WordStatus.NEW


def test_an_explicit_status_wins_over_the_estimate() -> None:
    line = KnownLine.picked(Level("hsk-2025", 6))
    easy = facts("easy", level=1)
    explicit = StatusRecord(WordStatus.LEARNING, StatusSource.LEARNER)
    found = status_on(line, explicit).known(easy)
    assert (found.status, found.confidence, found.reason) == (
        WordStatus.LEARNING,
        Confidence.SURE,
        Reason.SAID,
    )
    assert status_on(line).status(easy) is WordStatus.KNOWN
    assert explicit.is_learners_own
    assert not StatusRecord(WordStatus.KNOWN, StatusSource.ESTIMATED).is_learners_own
    # the same on a line in words: a common word the learner put in the deck
    in_words = status_on(KnownLine.words(3000), explicit)
    assert in_words.status(facts("a", rank=5)) is WordStatus.LEARNING
