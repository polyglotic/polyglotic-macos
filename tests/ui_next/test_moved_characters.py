"""Which surviving characters of a revised live caption changed row
(`views.row_positions.moved_characters`, `Canvas._follow_words`' one
question each live revision, original and translation): the same answer
for appends, truncations, corrections and clause splits, worked out by
comparing only the part that changed (review 1720, finding 6). Plain
Python; the expected pairs are written out by hand, a row number a
character."""

import statistics
from difflib import SequenceMatcher
from time import perf_counter

import pytest
from tools.pytest_budgets_not_judged import budgets_not_judged

from polyglotic_desktop.ui_next.views import row_positions
from polyglotic_desktop.ui_next.views.row_positions import moved_characters

CASES = [
    # an append: "b" wraps to the new row 1 with "cd"
    ("ab", [0, 0], "abcd", [0, 1, 1, 1], [(0, 1)]),
    # a truncation: what is left moves up to row 1
    ("abcd", [0, 0, 1, 1], "ab", [1, 1], [(0, 1), (0, 1)]),
    # a corrected middle word: " sat" survives, "sat" now on row 1
    ("the cat sat", [0] * 11, "the dog sat", [0] * 8 + [1] * 3, [(0, 1)] * 3),
    # a changed first word: " there" survives, all of it on row 1 now
    ("hi there", [0] * 8, "yo there", [1] * 8, [(0, 1)] * 6),
    # a changed last word: "go " survives; "go" from row 0, the space from 1
    ("go now", [0, 0, 1, 1, 1, 1], "go later", [1] * 8, [(0, 1), (0, 1)]),
    # a clause split: " two" moves with the new clause to row 1
    ("one two", [0] * 7, "one. two", [0] * 4 + [1] * 4, [(0, 1)] * 4),
    # identical text on new rows
    ("abc", [0, 0, 0], "abc", [0, 1, 1], [(0, 1), (0, 1)]),
]


@pytest.mark.parametrize(
    ("old", "sources", "new", "destinations", "moved"),
    CASES,
    ids=[
        "append",
        "truncation",
        "corrected-middle-word",
        "changed-first-word",
        "changed-last-word",
        "clause-split",
        "identical-on-new-rows",
    ],
)
def test_a_correction_moves_the_same_characters_as_before(
    old: str,
    sources: list[int],
    new: str,
    destinations: list[int],
    moved: list[tuple[int, int]],
) -> None:
    assert len(old) == len(sources) and len(new) == len(destinations)
    assert list(moved_characters(old, sources, new, destinations)) == moved


WORDS = ["apple"] * 25
OLD = " ".join(WORDS) + "."
NEW = " ".join([*WORDS[:12], "mango", *WORDS[13:]]) + "."
"""Two 150-character texts that differ in one five-letter word."""


def test_a_one_word_correction_compares_only_the_middle(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The deterministic twin of the timed test below: a one-word
    correction diffs the word, not both whole captions (0.2-1 ms an update
    with 150-300 characters, 1720)."""
    assert len(OLD) == len(NEW) == 150
    given: list[tuple[int, int]] = []

    class Recorded(SequenceMatcher[str]):
        def __init__(self, isjunk: None, a: str, b: str, autojunk: bool) -> None:
            given.append((len(a), len(b)))
            super().__init__(isjunk, a, b, autojunk)

    monkeypatch.setattr(row_positions, "SequenceMatcher", Recorded)
    rows = [0] * 75 + [1] * 75  # the caption rewrapped: its second half on row 1
    moved = list(moved_characters(OLD, [0] * 150, NEW, rows))
    assert given, "the correction was compared"
    assert all(a <= 16 and b <= 16 for a, b in given), given
    # each surviving character on row 1 moved there; "mango" (72-76) is new
    assert moved == [(0, 1)] * (150 - 77)


@pytest.mark.timing
def test_a_one_word_correction_within_0_05_ms() -> None:
    """1720's budget for a correction of two 150-character texts: the
    median of 50 calls under 0.05 ms (judged on gpubox's Windows lane)."""
    rows = [0] * 75 + [1] * 75
    times = []
    for _ in range(50):
        start = perf_counter()
        for _pair in moved_characters(OLD, [0] * 150, NEW, rows):
            pass
        times.append((perf_counter() - start) * 1000)
    if not budgets_not_judged():
        assert statistics.median(times) < 0.05
