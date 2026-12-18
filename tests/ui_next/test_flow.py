"""All layouts use views.flow (decision 0132). Fixed widths of 20 px for Chinese
characters and 10 px for Latin characters make line breaks reproducible."""

import itertools
import random
from dataclasses import replace

import pytest
from tools.recorded_captions import (
    BOUGHT,
    COMPUTER,
    CONTROLS,
    FRUIT,
    GAME,
    MIC,
    OKAY,
    RESTART,
    WEEKEND,
    ZH,
    clause,
    finished,
    live,
)

from polyglotic_desktop.core.listening.caption_model import (
    CaptionModel,
    caption_model,
)
from polyglotic_desktop.core.listening.captions import Clause, Language
from polyglotic_desktop.core.listening.display import RowKind
from polyglotic_desktop.core.listening.history import CaptionHistory
from polyglotic_desktop.ui_next.views.flow import (
    Cut,
    Flow,
    Flowed,
    FlowOptions,
)
from polyglotic_desktop.ui_next.views.lab import Join

EN = Language("en")
SAID, MEANT = RowKind.ORIGINAL, RowKind.TRANSLATION
ROWS = FlowOptions()
STACKED = ROWS
PAIRED = FlowOptions(share=True, split=True)
NEW_LINES = FlowOptions(Cut.PAIRED, share=True, split=True, join=Join.SPACE)
EVERY = (ROWS, PAIRED, NEW_LINES)
ALL = (GAME, CONTROLS, COMPUTER, RESTART, WEEKEND, OKAY, FRUIT, BOUGHT)
CROSSED = clause(
    "我昨天在图书馆借了三本关于历史的书，",
    "I borrowed three books about history from the library yesterday,",
    (("昨天", "yesterday"), ("图书馆", "library"), ("借", "borrowed"),
     ("三本", "three"), ("历史", "history"), ("书", "books")),
)  # fmt: skip


class Pitch:
    """Fonts of a fixed pitch."""

    ascent, below = 20.0, 8.0

    def font(self, side: RowKind, language: Language | None, text: str) -> "Pitch":
        return self

    def width(self, text: str) -> float:
        return sum(20.0 if ord(c) > 0x2E80 else 10.0 for c in text)


def models(*updates: object, target: Language = EN) -> list[CaptionModel]:
    history = CaptionHistory((MIC,))
    for update in updates:
        history.apply(update)  # type: ignore[arg-type]
    return [caption_model(caption, target) for caption in history.captions]


def one(*clauses: Clause) -> list[CaptionModel]:
    return models(finished("a", *clauses))


def text_of(
    captions: list[CaptionModel], flowed: Flowed, pair: int, side: RowKind
) -> str:
    return " | ".join(
        captions[run.caption].text(run.words).strip()
        for line in flowed.lines
        if line.pair == pair and line.side is side
        for run in line.runs
    )


def where(flowed: Flowed) -> dict[tuple[int, RowKind, int, int], tuple[int, float]]:
    """Each character's line - counted among the lines of its side: with
    the translation below, a new line of what was said moves every
    translation line down, as it must - and the x its run starts at."""
    found = {}
    count = {SAID: 0, MEANT: 0}
    for line in flowed.lines:
        n = count[line.side]
        count[line.side] += 1
        for run in line.runs:
            for char in range(run.words.start, run.words.end):
                key = (run.caption, run.words.side, run.words.clause, char)
                assert key not in found, "a character on two lines"
                found[key] = (n, run.x)
    return found


# -- every way of filling the window, one composer ----------------------------------


def test_a_clause_a_row_is_a_line_pair_for_each_clause() -> None:
    captions = one(GAME, CONTROLS)
    flowed = Flow(Pitch()).compose(captions, 900, ROWS)
    assert [(line.pair, line.side) for line in flowed.lines] == [
        (0, SAID), (0, MEANT), (1, SAID), (1, MEANT),
    ]  # fmt: skip
    assert all(not line.joins for line in flowed.lines)


def test_line_by_line_cuts_a_clause_where_no_link_crosses() -> None:
    """但是 | 操作有点难 over but | the controls ...: the cut both sides can take."""
    captions = one(GAME, CONTROLS)
    flowed = Flow(Pitch()).compose(captions, 420, PAIRED)
    assert text_of(captions, flowed, 0, SAID).endswith("但是")
    assert text_of(captions, flowed, 0, MEANT).endswith("but the")
    assert text_of(captions, flowed, 1, SAID).startswith("操作有点难。")
    assert text_of(captions, flowed, 1, MEANT).startswith("controls are a bit hard.")


def test_unlinked_translation_follows_character_share_at_a_word_boundary() -> None:
    class MixedPitch(Pitch):
        def width(self, text: str) -> float:
            return sum(50 if c in "甲乙" else 10 for c in text)

    captions = one(clause("甲乙丙丁戊己庚辛", "a b c d e f g h"))
    flowed = Flow(MixedPitch()).compose(captions, 134, NEW_LINES)
    # The first two glyphs use most of the ink, but say one quarter of the text.
    assert text_of(captions, flowed, 0, SAID) == "甲乙"
    assert text_of(captions, flowed, 0, MEANT) == "a b"


def test_where_the_languages_order_words_differently_the_pair_is_still_filled() -> None:
    """Today's line by line had nowhere to cut this clause and wrapped it as a clause
    row: now a line pair, then the rest."""
    captions = one(CROSSED)
    flowed = Flow(Pitch()).compose(captions, 420, PAIRED)
    assert [(line.pair, line.side) for line in flowed.lines] == [
        (0, SAID), (0, MEANT), (1, SAID), (1, MEANT),
    ]  # fmt: skip
    assert flowed.lines[1].end > 0.8 * 420  # the wider language fills its line


# -- what holds in every one of them -------------------------------------------------


@pytest.mark.parametrize("options", EVERY)
@pytest.mark.parametrize("join", list(Join))
def test_every_character_is_on_a_line_once_inside_the_width(
    options: FlowOptions, join: Join
) -> None:
    captions = models(
        finished("a", *ALL[:4]), finished("b", CROSSED), live("c", *ALL[4:])
    )
    flow = Flow(Pitch())
    for width in range(160, 1300, 37):
        flowed = flow.compose(captions, width, replace(options, join=join))
        placed = where(flowed)
        for n, caption in enumerate(captions):
            for c, part in enumerate(caption.clauses):
                for side in (SAID, MEANT):
                    for char in range(len(part.text(side))):
                        assert (n, side, c, char) in placed
        for line in flowed.lines:
            assert all(
                a.x + a.width <= b.x + 0.5 for a, b in itertools.pairwise(line.runs)
            )
            assert line.runs[-1].x + line.runs[-1].width <= width + 0.5
        tops = [line.top for line in flowed.lines]
        assert tops == sorted(tops) and flowed.height >= tops[-1]


@pytest.mark.parametrize("options", EVERY)
@pytest.mark.parametrize("join", list(Join))
def test_text_already_shown_never_moves_when_a_clause_or_caption_comes(
    options: FlowOptions, join: Join
) -> None:
    """Today's pour moved a word down a line in 2-3 % of growths with an ellipsis
    between clauses."""
    flow = Flow(Pitch())
    chosen = replace(options, join=join)
    for width in range(200, 1200, 23):
        for count in range(1, len(ALL)):
            # two captions, the second growing by a clause
            before = models(finished("a", *ALL[:2]), finished("b", *ALL[2 : 2 + count]))
            after = models(finished("a", *ALL[:2]), finished("b", *ALL[2 : 3 + count]))
            was = where(flow.compose(before, width, chosen))
            now = where(flow.compose(after, width, chosen))
            assert all(now[key] == at for key, at in was.items()), (width, count)
        alone = where(flow.compose(models(finished("a", *ALL[:3])), width, chosen))
        joined = where(
            flow.compose(
                models(finished("a", *ALL[:3]), finished("b", *ALL[3:5])), width, chosen
            )
        )
        assert all(joined[key] == at for key, at in alone.items()), width


def test_a_resize_measures_nothing_again() -> None:
    captions = one(*ALL)
    flow = Flow(Pitch())
    flow.compose(captions, 900, PAIRED)
    measured = flow.measured
    assert measured == 2 * len(ALL)
    for width in range(300, 900, 10):
        flow.compose(captions, width, PAIRED)
        flow.compose(captions, width, ROWS)
    assert flow.measured == measured


def test_your_own_speech_is_lined_up_on_the_right() -> None:
    captions = one(GAME)
    flowed = Flow(Pitch()).compose(captions, 900, ROWS, right=True)
    assert all(abs(line.end - 900) < 0.5 for line in flowed.lines)


def test_a_caption_still_being_spoken_trails_off() -> None:
    captions = models(live("a", GAME))
    flowed = Flow(Pitch()).compose(captions, 900, ROWS)
    assert len(flowed.lines[-1].joins) == 1
    assert not Flow(Pitch()).compose(captions, 900, ROWS, trail=False).lines[-1].joins


def test_every_closed_live_pair_keeps_its_unit_break_when_more_arrives() -> None:
    flow = Flow(Pitch())
    before = models(
        live("a", clause("one two three four five", "un deux trois quatre cinq"))
    )
    first = flow.compose(before, 100, PAIRED)
    assert len(first.frozen) == 3  # not merely the first closed pair

    after = models(
        live(
            "a",
            clause("one two three four five six", "un deux trois quatre cinq six"),
        )
    )
    revised = flow.compose(after, 100, PAIRED, frozen=first.frozen)
    for pair, expected in enumerate(("one two", "three", "four")):
        assert text_of(after, revised, pair, SAID) == expected


def test_a_correction_before_a_closed_break_is_remapped_by_units() -> None:
    flow = Flow(Pitch())
    before = models(live("a", clause("one two three four", "un deux trois quatre")))
    first = flow.compose(before, 100, PAIRED)
    corrected = models(live("a", clause("one too three four", "un deux trois quatre")))
    revised = flow.compose(corrected, 100, PAIRED, frozen=first.frozen)
    assert text_of(corrected, revised, 0, SAID) == "one too"


def test_a_correction_before_it_does_not_rewrap_the_open_growing_line() -> None:
    """The closed boundary, rather than a fresh fit, anchors the open line."""
    flow = Flow(Pitch())
    before = models(
        live("a", clause("one two three four five", "un deux trois quatre cinq"))
    )
    first = flow.compose(before, 100, PAIRED)
    open_start = min(
        run.words.start
        for line in first.lines
        if line.pair == max(item.pair for item in first.lines) and line.side is SAID
        for run in line.runs
    )

    corrected = models(
        live("a", clause("one too three four five", "un deux trois quatre cinq"))
    )
    revised = flow.compose(corrected, 100, PAIRED, frozen=first.frozen)
    assert (
        min(
            run.words.start
            for line in revised.lines
            if line.pair == max(item.pair for item in revised.lines)
            and line.side is SAID
            for run in line.runs
        )
        == open_start
    )


def test_an_overflowing_frozen_pair_is_condensed_and_refitted() -> None:
    """A correction may make retained units too wide; no line may overflow."""
    flow = Flow(Pitch())
    before = models(live("a", clause("one two three four", "un deux trois quatre")))
    first = flow.compose(before, 100, PAIRED)
    corrected = models(
        live("a", clause("wonderful two three four", "formidable deux trois quatre"))
    )
    revised = flow.compose(corrected, 100, PAIRED, frozen=first.frozen)
    assert all(line.end <= 100.5 for line in revised.lines)
    assert (
        "".join(
            corrected[run.caption].text(run.words)
            for line in revised.lines
            if line.side is SAID
            for run in line.runs
        ).replace(" ", "")
        == "wonderfultwothreefour"
    )


def test_growing_lines_always_leave_room_for_the_real_ellipsis() -> None:
    captions = models(live("a", clause("one two three four", "un deux trois quatre")))
    flowed = Flow(Pitch()).compose(captions, 100, PAIRED)
    for line in flowed.lines[:-2]:
        assert line.continues
        assert line.end == max(r.x + r.width for r in line.runs) + Pitch().width("...")
        assert line.end <= 100.5


def test_originals_hidden_only_the_translations_are_laid() -> None:
    captions = one(GAME, CONTROLS)
    hidden = FlowOptions(share=True, split=True, show_original=False)
    flowed = Flow(Pitch()).compose(captions, 900, hidden)
    assert {line.side for line in flowed.lines} == {MEANT}


def test_finished_caption_keeps_final_pair_open_for_joining_or_revision() -> None:
    flow = Flow(Pitch())
    before = models(
        finished(
            "a",
            clause("and all of this", "還有這些", into=ZH),
            language=EN,
        ),
        target=ZH,
    )
    first = flow.compose(before, 600, NEW_LINES)

    after = models(
        finished(
            "a",
            clause("and all of this stuff.", "還有這些東西。", into=ZH),
            language=EN,
        ),
        target=ZH,
    )
    revised = flow.compose(
        after, 600, NEW_LINES, frozen=first.frozen, prior_units=first.units
    )
    assert len({line.pair for line in revised.lines}) == 1
    assert text_of(after, revised, 0, SAID) == "and all of this stuff."
    assert text_of(after, revised, 0, MEANT) == "還有這些東西。"
    assert first.frozen == ()


def test_two_pair_finished_caption_freezes_closed_pair_but_keeps_final_pair_open() -> (
    None
):
    flow = Flow(Pitch())
    before = models(finished("a", clause("one two three four", "un deux trois quatre")))
    first = flow.compose(before, 180, PAIRED)
    assert len({line.pair for line in first.lines}) == 2

    after = models(
        finished("a", clause("one two three four a", "un deux trois quatre a"))
    )
    revised = flow.compose(
        after, 180, PAIRED, frozen=first.frozen, prior_units=first.units
    )
    assert len({line.pair for line in revised.lines}) == 2
    assert text_of(after, revised, 0, SAID) == text_of(before, first, 0, SAID)
    assert text_of(after, revised, 0, MEANT) == text_of(before, first, 0, MEANT)
    assert text_of(after, revised, 1, SAID).endswith("a")
    assert text_of(after, revised, 1, MEANT).endswith("a")
    assert len(first.frozen) == 1
    assert revised.frozen == first.frozen


def test_live_wrap_then_shorter_finish_drops_stale_frozen_break() -> None:
    """A live draft that wrapped onto two pairs and then finishes shorter
    stays paired on one row instead of stranding its last word."""
    flow = Flow(Pitch())
    live_long = models(
        live(
            "a",
            clause(
                "and all of this extra temporary wording that wraps onto line two",
                "還有這些臨時很長的文字會換到第二行。",
                into=ZH,
            ),
            language=EN,
        ),
        target=ZH,
    )
    first = flow.compose(live_long, 300, PAIRED)
    assert len({line.pair for line in first.lines}) >= 2
    assert first.frozen

    short_done = models(
        finished(
            "a",
            clause("and all of this stuff.", "還有這些東西。", into=ZH),
            language=EN,
        ),
        target=ZH,
    )
    revised = flow.compose(
        short_done, 300, PAIRED, frozen=first.frozen, prior_units=first.units
    )
    assert len({line.pair for line in revised.lines}) == 1
    assert text_of(short_done, revised, 0, SAID) == "and all of this stuff."
    assert text_of(short_done, revised, 0, MEANT) == "還有這些東西。"
    assert revised.frozen == ()


def test_half_paired_orphan_frozen_cut_is_dropped_when_clause_fits_one_line() -> None:
    """In a multi-clause caption, a stale frozen cut that would strand one side
    alone (without a following shared clause) is dropped when the clause fits."""
    flow = Flow(Pitch())
    caption = models(
        finished(
            "a",
            clause("first clause.", "第一句。", into=ZH),
            clause("and all of this stuff.", "還有這些", into=ZH),
            language=EN,
        ),
        target=ZH,
    )
    # Boundary cuts the final clause after 4 original words ("and all of this")
    # while taking all 4 translation chars ("還有這些"), which would strand
    # "stuff." alone on a half-paired row if honoured.
    for options in (PAIRED, NEW_LINES):
        revised = flow.compose(caption, 360, options, frozen=((2, 4), (6, 8)))
        pairs: dict[int, set[RowKind]] = {}
        for line in revised.lines:
            pairs.setdefault(line.pair, set()).add(line.side)
        assert all(sides == {SAID, MEANT} for sides in pairs.values())
        last_pair = max(pairs)
        assert text_of(caption, revised, last_pair, SAID).endswith(
            "and all of this stuff."
        )
        assert text_of(caption, revised, last_pair, MEANT).endswith("還有這些")


def test_fuzz_single_clause_short_finish_never_strands_half_paired_orphan() -> None:
    """Across randomized live-wrap -> shorter-finish transitions, any
    single-clause finished caption that fits in width stays on one paired row."""
    rng = random.Random(20261219)
    en_words = [
        "and",
        "all",
        "of",
        "this",
        "stuff",
        "really",
        "worked",
        "before",
        "today",
        "here",
        "now",
        "again",
    ]
    zh_chars = list("還有這些東西真的可以一起看得很清楚明白")
    checked = 0
    for _ in range(120):
        width = float(rng.choice((220, 260, 300, 340, 400)))
        flow = Flow(Pitch())
        long_en = " ".join(rng.choices(en_words, k=rng.randint(10, 18)))
        long_zh = "".join(rng.choices(zh_chars, k=rng.randint(10, 18))) + "。"
        live_model = models(
            live("a", clause(long_en, long_zh, into=ZH), language=EN), target=ZH
        )
        first = flow.compose(live_model, width, PAIRED)
        if not first.frozen:
            continue

        short_en = " ".join(rng.choices(en_words, k=rng.randint(2, 5))) + "."
        short_zh = "".join(rng.choices(zh_chars, k=rng.randint(2, 6))) + "。"
        done_model = models(
            finished("a", clause(short_en, short_zh, into=ZH), language=EN), target=ZH
        )
        unsplit = flow.compose(done_model, width, PAIRED, frozen=None)
        if len({line.pair for line in unsplit.lines}) != 1:
            continue

        revised = flow.compose(
            done_model, width, PAIRED, frozen=first.frozen, prior_units=first.units
        )
        pairs: dict[int, set[RowKind]] = {}
        for line in revised.lines:
            pairs.setdefault(line.pair, set()).add(line.side)
        assert list(pairs) == [0]
        assert pairs[0] == {SAID, MEANT}
        checked += 1
    assert checked >= 80


def test_mid_row_clause_revision_keeps_closed_pair_when_full_clause_does_not_fit() -> (
    None
):
    """A clause starting partway along a closed live pair must not drop its
    frozen boundary and push a word down off that pair when the whole clause
    still does not fit after the preceding text on the same pair."""
    flow = Flow(Pitch())
    before = models(
        live(
            "a",
            clause("here again stuff here now now,", "清得", into=ZH),
            clause("worked of today this it.", "看還白", into=ZH),
            language=EN,
        ),
        target=ZH,
    )
    first = flow.compose(before, 280, PAIRED)
    assert text_of(before, first, 1, SAID) == "now, | worked of today"
    assert text_of(before, first, 1, MEANT) == "看還"

    shortened = models(
        live(
            "a",
            clause("here again stuff here now now,", "清得", into=ZH),
            clause("worked of today this.", "看還", into=ZH),
            language=EN,
        ),
        target=ZH,
    )
    second = flow.compose(
        shortened, 280, PAIRED, frozen=first.frozen, prior_units=first.units
    )
    assert text_of(shortened, second, 1, SAID) == "now, | worked of today"
    assert text_of(shortened, second, 1, MEANT) == "看還"

    still_three = models(
        live(
            "a",
            clause("here again stuff here now now,", "清得", into=ZH),
            clause("worked of today this.", "看還明", into=ZH),
            language=EN,
        ),
        target=ZH,
    )
    second_full = flow.compose(
        still_three, 280, PAIRED, frozen=first.frozen, prior_units=first.units
    )
    assert text_of(still_three, second_full, 1, SAID) == "now, | worked of today"
    assert text_of(still_three, second_full, 1, MEANT) == "看還"
    assert text_of(still_three, second_full, 2, SAID) == "this."
    assert text_of(still_three, second_full, 2, MEANT) == "明"

    fits_after = models(
        live(
            "a",
            clause("here again stuff here now now,", "清得", into=ZH),
            clause("worked of today.", "看還", into=ZH),
            language=EN,
        ),
        target=ZH,
    )
    third = flow.compose(
        fits_after, 280, PAIRED, frozen=first.frozen, prior_units=first.units
    )
    assert len({line.pair for line in third.lines}) == 2
    assert text_of(fits_after, third, 1, SAID) == "now, | worked of today."
    assert text_of(fits_after, third, 1, MEANT) == "看還"


@pytest.mark.parametrize("options", (PAIRED, NEW_LINES))
def test_bumped_clause_rolls_back_speculative_frozen_cut_on_fresh_pair(
    options: FlowOptions,
) -> None:
    """When a clause cannot fit on a partial pair and is bumped to a fresh
    pair, any speculative mid-row frozen cut is rolled back so the uncut
    clause is re-evaluated against the fresh pair's room."""
    flow = Flow(Pitch())
    before = models(
        live(
            "a",
            clause("this before,", "以白西有白", into=ZH),
            clause("again of before.", "得起有這真有以", into=ZH),
            language=EN,
        ),
        target=ZH,
    )
    first = flow.compose(before, 280, options)
    revised_model = models(
        live(
            "a",
            clause("this before this today,", "以白西有白看明", into=ZH),
            clause("again of.", "得", into=ZH),
            language=EN,
        ),
        target=ZH,
    )
    revised = flow.compose(
        revised_model, 280, options, frozen=first.frozen, prior_units=first.units
    )
    pairs: dict[int, set[RowKind]] = {}
    for line in revised.lines:
        pairs.setdefault(line.pair, set()).add(line.side)
    assert list(pairs) == [0, 1]
    assert all(sides == {SAID, MEANT} for sides in pairs.values())
    assert text_of(revised_model, revised, 0, SAID) == "this before this today,"
    assert text_of(revised_model, revised, 0, MEANT) == "以白西有白看明"
    assert text_of(revised_model, revised, 1, SAID) == "again of."
    assert text_of(revised_model, revised, 1, MEANT) == "得"

    before_three = models(
        live(
            "a",
            clause("here before,", "西楚可", into=ZH),
            clause("really this,", "明很的", into=ZH),
            clause("and really before before.", "很清的東清得明白", into=ZH),
            language=EN,
        ),
        target=ZH,
    )
    first_three = flow.compose(before_three, 400, options)
    revised_three_model = models(
        live(
            "a",
            clause("here before and stuff,", "西楚可東", into=ZH),
            clause("really this,", "明很的", into=ZH),
            clause("and really.", "很", into=ZH),
            language=EN,
        ),
        target=ZH,
    )
    revised_three = flow.compose(
        revised_three_model,
        400,
        options,
        frozen=first_three.frozen,
        prior_units=first_three.units,
    )
    pairs_three: dict[int, set[RowKind]] = {}
    for line in revised_three.lines:
        pairs_three.setdefault(line.pair, set()).add(line.side)
    assert list(pairs_three) == [0, 1]
    assert all(sides == {SAID, MEANT} for sides in pairs_three.values())
    assert text_of(revised_three_model, revised_three, 1, SAID) == "and really."
    assert text_of(revised_three_model, revised_three, 1, MEANT) == "很"

    before_interior = models(
        live(
            "a",
            clause("this before,", "以白西有白", into=ZH),
            clause("again of before today.", "得起有這真有以", into=ZH),
            language=EN,
        ),
        target=ZH,
    )
    first_interior = flow.compose(before_interior, 280, options)
    revised_interior_model = models(
        live(
            "a",
            clause("this before this today,", "以白西有白看", into=ZH),
            clause("again of this.", "得起明", into=ZH),
            language=EN,
        ),
        target=ZH,
    )
    revised_interior = flow.compose(
        revised_interior_model,
        280,
        options,
        frozen=first_interior.frozen,
        prior_units=first_interior.units,
    )
    pairs_interior: dict[int, set[RowKind]] = {}
    for line in revised_interior.lines:
        pairs_interior.setdefault(line.pair, set()).add(line.side)
    assert list(pairs_interior) == [0, 1]
    assert all(sides == {SAID, MEANT} for sides in pairs_interior.values())
    assert (
        text_of(revised_interior_model, revised_interior, 1, SAID) == "again of this."
    )
    assert text_of(revised_interior_model, revised_interior, 1, MEANT) == "得起明"


@pytest.mark.parametrize("options", (PAIRED, NEW_LINES))
def test_overflowed_frozen_cut_reunites_with_clause_tail_without_one_sided_pairs(
    options: FlowOptions,
) -> None:
    """Overflowing one side of a frozen cut reunites the remainder with the
    clause's unplaced tail so subsequent splits stay paired instead of
    stranding a one-sided pair."""
    flow = Flow(Pitch())
    caption = models(
        live(
            "a",
            clause(
                "一二三四五六七八九十",
                "river river house quiet home we walk along bright river house",
                into=EN,
            ),
            language=ZH,
        ),
        target=EN,
    )
    revised = flow.compose(caption, 280, options, frozen=((6, 11),))
    pairs: dict[int, set[RowKind]] = {}
    for line in revised.lines:
        pairs.setdefault(line.pair, set()).add(line.side)
    assert list(pairs) == [0, 1, 2]
    assert all(sides == {SAID, MEANT} for sides in pairs.values())
    assert text_of(caption, revised, 0, SAID) == "一二三四五六"
    assert text_of(caption, revised, 0, MEANT) == "river river house quiet"
    assert text_of(caption, revised, 1, SAID) == "七八九"
    assert text_of(caption, revised, 1, MEANT) == "home we walk along bright"
    assert text_of(caption, revised, 2, SAID) == "十"
    assert text_of(caption, revised, 2, MEANT) == "river house"


@pytest.mark.parametrize("options", (PAIRED, NEW_LINES))
def test_shortened_translation_rewrite_keeps_translation_on_final_pair(
    options: FlowOptions,
) -> None:
    """When a translation rewrite shortens past an interior frozen boundary
    (`len(new) <= at < len(old)`) while the original still spans past that
    boundary, the closed pair leaves at least one translation unit for the
    final pair instead of stranding a one-sided original row."""
    flow = Flow(Pitch())
    han = "天气很好我们今天去公园里有花下午回家晚上看电影你想哪河边吃饭茶馆天气很好我们今天去公"
    before = models(
        live("a", clause(han, " ".join(["to"] * 28), into=EN), language=ZH),
        target=EN,
    )
    first = flow.compose(before, 720, options)
    assert len(first.frozen) == 1
    orig_at, trans_at = first.frozen[0]
    assert 0 < orig_at < len(han)
    assert 19 <= trans_at < 28

    after = models(
        live("a", clause(han, " ".join(["we"] * 19), into=EN), language=ZH),
        target=EN,
    )
    revised = flow.compose(
        after, 720, options, frozen=first.frozen, prior_units=first.units
    )
    pairs: dict[int, set[RowKind]] = {}
    for line in revised.lines:
        pairs.setdefault(line.pair, set()).add(line.side)
    assert list(pairs) == [0, 1]
    assert all(sides == {SAID, MEANT} for sides in pairs.values())
    assert text_of(after, revised, 1, SAID) == han[orig_at:]
    assert text_of(after, revised, 1, MEANT) == "we"


@pytest.mark.parametrize("options", (PAIRED, NEW_LINES))
def test_mid_row_single_unit_clause_bumps_to_fresh_pair_without_one_sided_tail(
    options: FlowOptions,
) -> None:
    """A clause with only one unit on either side cannot split into two paired
    halves; starting mid-row on a non-empty pair, it bumps intact to a fresh
    pair instead of stranding a one-sided tail."""
    flow = Flow(Pitch())
    caption = models(
        finished(
            "a",
            clause("天气很好我们今天", "today we walk", into=EN),
            clause("下午回家看电影", "home", into=EN),
            language=ZH,
        ),
        target=EN,
    )
    flowed = flow.compose(caption, 280, options)
    pairs: dict[int, set[RowKind]] = {}
    for line in flowed.lines:
        pairs.setdefault(line.pair, set()).add(line.side)
    assert list(pairs) == [0, 1]
    assert all(sides == {SAID, MEANT} for sides in pairs.values())
    assert text_of(caption, flowed, 1, SAID) == "下午回家看电影"
    assert text_of(caption, flowed, 1, MEANT) == "home"


# -- run-on, a caption at a time (a surface lays each caption out by itself) ---------
