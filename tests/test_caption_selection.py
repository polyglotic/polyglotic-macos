"""A selection in a caption window, as places in its captions (polyglotic-hq
340's design, 358): the words it holds and their text, across clauses,
sides and captions, and through the captions' updates. Made-up captions."""

from polyglotic_desktop.core.listening.caption_model import (
    CaptionModel,
    Words,
    caption_model,
)
from polyglotic_desktop.core.listening.captions import Language
from polyglotic_desktop.core.listening.display import RowKind
from polyglotic_desktop.core.listening.history import CaptionHistory
from polyglotic_desktop.core.listening.selection import (
    Place,
    Selection,
    selected,
    selected_text,
)
from polyglotic_desktop.ui.recorded_captions import (
    COMPUTER,
    FRUIT,
    GAME,
    OKAY,
    RESTART,
    WEEKEND,
    finished,
    live,
)

EN = Language("en")
SAID, MEANT = RowKind.ORIGINAL, RowKind.TRANSLATION


def models(*updates: object) -> list[CaptionModel]:
    history = CaptionHistory()
    for update in updates:
        history.apply(update)  # type: ignore[arg-type]
    return [caption_model(caption, EN) for caption in history.captions]


def three() -> list[CaptionModel]:
    return models(
        finished("a", WEEKEND, OKAY), finished("b", COMPUTER, RESTART),
        finished("c", GAME),
    )  # fmt: skip


def test_within_a_clause_it_is_a_phrase_of_its_words() -> None:
    a, _, _ = three()
    chosen = Selection(Place(a.key, 0, 2, SAID), Place(a.key, 0, 4, SAID))
    assert selected(three(), chosen) == [(a.key, Words(SAID, 0, 2, 4))]
    assert selected_text(three(), chosen) == "周末"


def test_across_clauses_and_captions_on_one_side() -> None:
    """From part way through the first caption's second clause to part way
    through the third caption: a caption a line, its clauses joined."""
    captions = three()
    a, b, c = captions
    chosen = Selection(Place(a.key, 1, 0, SAID), Place(c.key, 0, 4, SAID))
    assert selected_text(captions, chosen) == (
        "好不好？\nokay?\n我的电脑又卡了，我得重新启动。\n"
        "My computer froze again, I have to restart it.\n这个游戏"
    )
    assert [key for key, _ in selected(captions, chosen)] == [
        a.key, a.key, b.key, b.key, b.key, b.key, c.key,
    ]  # fmt: skip


def test_dragged_backwards_it_holds_the_same_words() -> None:
    captions = three()
    a, _, c = captions
    forwards = Selection(Place(a.key, 1, 0, SAID), Place(c.key, 0, 4, SAID))
    backwards = Selection(forwards.focus, forwards.anchor)
    assert selected(captions, backwards) == selected(captions, forwards)


def test_translations_alone_are_spaced_as_they_read() -> None:
    captions = three()
    a, b, _ = captions
    start = WEEKEND.translations[EN].index("this")
    chosen = Selection(Place(a.key, 0, start, MEANT), Place(b.key, 0, 11, MEANT))
    assert selected_text(captions, chosen) == (
        "this weekend, okay?\n好不好？\n我的电脑又卡了，\nMy computer"
    )


def test_from_one_side_to_the_other_keeps_both_partial_endpoints() -> None:
    """Cross-side selection clips its first and last rows at the carets."""
    captions = three()
    a, b, _ = captions
    chosen = Selection(Place(a.key, 1, 2, SAID), Place(b.key, 0, 3, MEANT))
    assert selected_text(captions, chosen).splitlines() == [
        "好？",
        "okay?",
        "我的电脑又卡了，",
        "My",
    ]


def test_translation_suffix_through_next_original_prefix_follows_rows() -> None:
    captions = three()
    a, b, _ = captions
    translation = a.clauses[1].text(MEANT)
    original = b.clauses[0].text(SAID)
    chosen = Selection(
        Place(a.key, 1, len(translation) - 3, MEANT),
        Place(b.key, 0, 2, SAID),
    )
    assert selected_text(captions, chosen) == f"{translation[-3:]}\n{original[:2]}"
    assert selected(captions, Selection(chosen.focus, chosen.anchor)) == selected(
        captions, chosen
    )


def test_cross_side_backwards_has_the_same_exact_characters() -> None:
    captions = three()
    a, b, _ = captions
    forwards = Selection(Place(a.key, 1, 2, SAID), Place(b.key, 0, 3, MEANT))
    assert selected(captions, Selection(forwards.focus, forwards.anchor)) == selected(
        captions, forwards
    )


def test_a_caption_gone_from_the_window_drops_out() -> None:
    captions = three()
    a, _, c = captions
    chosen = Selection(Place(a.key, 0, 0, SAID), Place(c.key, 0, 2, SAID))
    without_b = [a, c]
    assert selected_text(without_b, chosen) == (
        "我们周末一起去打游戏吧，好不好？\n"
        "Let's go play games together this weekend, okay?\n这个"
    )


def test_it_keeps_its_words_as_the_captions_grow() -> None:
    """It names places, not lines: a caption that grows, and another that
    arrives, leave the words held as they were."""
    history = CaptionHistory()
    history.apply(finished("a", WEEKEND))
    history.apply(live("b", COMPUTER))
    before = [caption_model(caption, EN) for caption in history.captions]
    a, b = before
    chosen = Selection(Place(a.key, 0, 2, SAID), Place(b.key, 0, 4, SAID))
    held = selected_text(before, chosen)
    history.apply(finished("b", COMPUTER, RESTART))
    history.apply(finished("c", FRUIT))
    after = [caption_model(caption, EN) for caption in history.captions]
    assert (
        selected_text(after, chosen)
        == held
        == (
            "周末一起去打游戏吧，\nLet's go play games together this weekend,\n我的电脑"
        )
    )


def test_a_clause_rewritten_shorter_ends_where_its_text_does() -> None:
    (a,) = models(finished("a", OKAY))
    chosen = Selection(Place(a.key, 0, 0, SAID), Place(a.key, 0, 99, SAID))
    assert selected(models(finished("a", OKAY)), chosen) == [
        (a.key, Words(SAID, 0, 0, len("好不好？")))
    ]


def test_an_empty_selection_holds_nothing() -> None:
    a, _, _ = three()
    at = Place(a.key, 0, 3, SAID)
    assert selected(three(), Selection(at, at)) == []
    assert selected_text(three(), Selection(at, at)) == ""
