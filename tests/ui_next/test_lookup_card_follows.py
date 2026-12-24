"""An open lookup card follows its word's caption: a word hovered while its caption
was still being spoken, or before its translation came, says "Here:" as soon as the
caption has it - no new caption, no new hover. The same lookup, drawn again once where
it is; a word no longer shown, or other words at its place, change nothing. Offscreen,
made-up captions (a made-up Korean word: no learner's text), the sample dictionary."""

from collections.abc import Callable
from typing import Any

import pytest
from PySide6.QtWidgets import QApplication
from tests.ui_next.test_lookup_card import (
    card,
    find,
    keys,
    mouse,
    problem,
    tools,
    window,
    windows,
)
from tests.ui_next.test_transcript_lookup import both, click_list, listed
from tests.ui_next.test_transcript_lookup import find as find_in_transcript
from tools.recorded_captions import clause, finished, live

from polyglotic_desktop.core.listening.captions import CaptionUpdate, Language
from polyglotic_desktop.ui_next.caption_window import CaptionWindow
from polyglotic_desktop.ui_next.caption_windows import CaptionWindows
from polyglotic_desktop.ui_next.lookup_card import LookupCard, _Painted
from polyglotic_desktop.ui_next.transcripts import Transcripts
from polyglotic_desktop.ui_next.views.lookup import Shows, place
from polyglotic_desktop.ui_next.views.placement import Rect, Size

__all__ = ["both", "keys", "problem", "windows"]  # fixtures, from the cards' tests

KO = Language("ko")
EAT = clause("토리밥 먹어요", "I eat toribap", (("토리밥", "toribap"),))
"""A made-up Korean word (no dictionary pack for Korean here: "Here:" is
the card's main content) and its link."""
SETTLED_SEC = 2.0
"""Seconds for a caption arriving in a test to step into place: longer
than any slide in."""
BROKE = clause("我的电脑坏了", "My computer broke", (("电脑", "computer"),))


def _here(painted: _Painted) -> list[str]:
    return [
        b.layout.text() for b in painted.blocks if b.layout.text().startswith("Here")
    ]


def _arrive(windows: CaptionWindows, qapp: QApplication, update: CaptionUpdate) -> None:
    """`update` into the windows and drawn - the mouse never moves - once
    it has stepped into place: the window's clock stands still
    (`at_one_moment`), so a caption arriving later than the fixture's would
    stay where its slide begins, below the window's foot, with no time
    passing."""
    shown = window(windows)
    windows.apply(update)
    later = shown.clock() + SETTLED_SEC
    shown.clock = lambda: later
    qapp.processEvents()
    shown.canvas.repaint()


def _hovered(shown: CaptionWindow, shared: LookupCard, text: str) -> None:
    """The mouse rests on `text` in the newest line holding it: shown."""
    _, point = find(shown, text)
    assert 0 <= point.y() < shown.height(), "drawn in the window, not below it"
    mouse(shown, "move", point, held=False)
    shared._hover.timeout.emit()  # the mouse rested
    assert shared.isVisible() and shared.model.word == text


def test_a_korean_word_says_here_once_its_caption_finishes(
    windows: CaptionWindows, qapp: QApplication
) -> None:
    """A hovered live word without a dictionary entry gains context as soon as the
    caption finishes."""
    shown, shared = window(windows), card(windows)
    _arrive(windows, qapp, live("ko-1111", EAT, language=KO))
    _hovered(shown, shared, "토리밥")
    assert shared.model.card().shows is Shows.NO_DICTIONARY
    assert _here(shared.card_layout.painted) == []
    _arrive(windows, qapp, finished("ko-1111", EAT, language=KO))
    assert shared.isVisible() and shared.model.word == "토리밥"
    assert _here(shared.card_layout.painted) == ["Here: toribap"]
    assert shared.request is not None
    assert shared.request.context.counterpart == "toribap"


def test_a_card_about_to_show_takes_its_line_as_it_is_then(
    windows: CaptionWindows, qapp: QApplication
) -> None:
    """Hovered while spoken, finished before the hover delay is up: the card
    shows the finished line's "Here:"."""
    shown, shared = window(windows), card(windows)
    _arrive(windows, qapp, live("ko-1111", EAT, language=KO))
    _, point = find(shown, "토리밥")
    mouse(shown, "move", point, held=False)
    assert not shared.isVisible()
    _arrive(windows, qapp, finished("ko-1111", EAT, language=KO))
    shared._hover.timeout.emit()
    assert _here(shared.card_layout.painted) == ["Here: toribap"]


def test_a_late_line_for_a_word_no_longer_shown_changes_nothing(
    windows: CaptionWindows, qapp: QApplication
) -> None:
    """The mouse went on to 모라콩, in a finished line: 토리밥's caption
    finishing after it never puts its "Here:" on 모라콩's card."""
    shown, shared = window(windows), card(windows)
    like = clause("모라콩 좋아요", "I like moracong", (("모라콩", "moracong"),))
    _arrive(windows, qapp, finished("ko-1111-before", like, language=KO))
    _arrive(windows, qapp, live("ko-1111", EAT, language=KO))
    _hovered(shown, shared, "토리밥")
    _, other = find(shown, "모라콩")
    mouse(shown, "move", other, held=False)
    shared._follow.timeout.emit()
    assert shared.model.word == "모라콩"
    assert _here(shared.card_layout.painted) == ["Here: moracong"]
    _arrive(windows, qapp, finished("ko-1111", EAT, language=KO))
    assert shared.model.word == "모라콩"
    assert _here(shared.card_layout.painted) == ["Here: moracong"]


def test_other_words_at_the_same_place_are_not_followed(
    windows: CaptionWindows, qapp: QApplication
) -> None:
    """The finished caption says another word where the hovered one was:
    the card keeps its own word, without the other's "Here:"."""
    shown, shared = window(windows), card(windows)
    _arrive(windows, qapp, live("ko-1111", EAT, language=KO))
    _hovered(shown, shared, "토리밥")
    other = clause("토리반 먹어요", "I eat toriban", (("토리반", "toriban"),))
    _arrive(windows, qapp, finished("ko-1111", other, language=KO))
    assert shared.model.word == "토리밥"
    assert _here(shared.card_layout.painted) == []


def test_following_draws_once_in_place_and_looks_up_nothing_again(
    windows: CaptionWindows, qapp: QApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    """电脑, a sample dictionary entry, hovered while spoken: once finished
    the card grows by its "Here:" line on the side it was on, from the same
    edge, centred on the word as it was - drawn once, the lookup neither
    reported nor announced again. A caption since that changes nothing on
    the word draws nothing."""
    shown, shared = window(windows), card(windows)
    _arrive(windows, qapp, live("zh-1111", BROKE))
    lookups: list[object] = []
    vocabulary = tools(windows).vocabulary
    looked_up = vocabulary.looked_up

    def counted(*args: Any, **kwargs: Any) -> Any:
        lookups.append(args)
        return looked_up(*args, **kwargs)

    monkeypatch.setattr(vocabulary, "looked_up", counted)
    opened: list[None] = []
    shared.opened.connect(lambda: opened.append(None))
    _, point = find(shown, "电脑坏")  # the new line's 电脑, not an older one's
    mouse(shown, "move", point, held=False)
    shared._hover.timeout.emit()
    assert shared.model.word == "电脑" and _here(shared.card_layout.painted) == []
    assert len(lookups) == 1 and len(opened) == 1
    before, above = shared.geometry(), shared.above
    renders: list[bool] = []
    render: Callable[..., None] = shared._render

    def drawn(keep_side: bool = False) -> None:
        renders.append(keep_side)
        render(keep_side)

    monkeypatch.setattr(shared, "_render", drawn)
    _arrive(windows, qapp, finished("zh-1111", BROKE))
    assert _here(shared.card_layout.painted) == ["Here: computer"]
    assert renders == [True]
    assert len(lookups) == 1 and len(opened) == 1
    assert shared.model.word == "电脑" and shared.above == above
    after = shared.geometry()
    if above:
        assert after.bottom() == before.bottom()
    else:
        assert after.top() == before.top()
    assert abs(after.center().x() - before.center().x()) <= 1
    drawn_so_far = len(renders)
    _arrive(windows, qapp, finished("zh-1111-next", clause("这个游戏")))
    shown.canvas.repaint()
    assert len(renders) == drawn_so_far and len(lookups) == 1


def test_a_transcript_card_says_here_once_the_translation_comes(
    both: tuple[CaptionWindows, Transcripts], qapp: QApplication
) -> None:
    """Finished before its translation (video can do that): a word clicked
    in the transcript says "Here:" when the translation arrives."""
    windows, transcripts = both
    shown, shared = listed(transcripts), card(windows)
    alone = finished("ko-1111", clause("토리밥 먹어요"), language=KO)
    windows.apply(alone)
    transcripts.apply(alone)
    qapp.processEvents()
    shown.repaint()
    later = shown.clock() + SETTLED_SEC
    shown.clock = lambda: later
    shown.repaint()
    _, point = find_in_transcript(shown, "토리밥")
    click_list(shown, point)
    assert shared.pinned and shared.model.word == "토리밥"
    assert _here(shared.card_layout.painted) == []
    translated = finished("ko-1111", EAT, language=KO)
    windows.apply(translated)
    transcripts.apply(translated)
    qapp.processEvents()
    shown.repaint()
    assert shared.pinned and shared.model.word == "토리밥"
    assert _here(shared.card_layout.painted) == ["Here: toribap"]


def test_a_card_below_its_word_stays_below_as_it_grows() -> None:
    """Room on both sides: a new card goes above; one already below stays
    below - its side kept while it fits there."""
    area, word, row = (
        Rect(0, 0, 1920, 1040),
        Rect(900, 500, 60, 30),
        Rect(0, 500, 1920, 30),
    )
    size = Size(300, 120)
    assert place(word, row, size, area)[1] is True
    rect, above = place(word, row, size, area, side=False)
    assert above is False and rect.y > row.bottom
    assert place(word, row, size, area, side=True)[1] is True
    tall = Size(300, 1000)  # fits on neither side whole: the usual rule
    assert place(word, row, tall, area, side=False) == place(word, row, tall, area)


def test_no_card_up_follows_nothing(
    windows: CaptionWindows, qapp: QApplication
) -> None:
    """With no card up a paint asks the card for a key, gets none, and
    nothing else happens: no card opens."""
    shown, shared = window(windows), card(windows)
    assert shared.following(shown) is None
    _arrive(windows, qapp, finished("zh-1111", BROKE))
    assert not shared.isVisible() and shared.request is None
