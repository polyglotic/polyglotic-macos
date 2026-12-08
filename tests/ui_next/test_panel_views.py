"""The shared panels' views, without Qt (polyglotic-hq project 109's
structure, section 4): one value each, the learner's changes handed on,
changes made elsewhere only shown."""

import itertools
import statistics

import pytest

from polyglotic_desktop.core.listening.display import WordLinks
from polyglotic_desktop.core.listening.sources import Source, SourceId
from polyglotic_desktop.core.listening.timing import (
    FRAME_SEC,
    INSTANT_RULES,
    LIVE_MIN_AUDIO_SEC,
    CaptionTiming,
    SpeechKind,
    TranscriptionRequest,
)
from polyglotic_desktop.ports.capture import SourceCategory
from polyglotic_desktop.ui_next.views.caption_window import ORIGINAL_ONLY, CaptionLook
from polyglotic_desktop.ui_next.views.panels import (
    LanguagesView,
    LookView,
    SessionLanguages,
    WindowLanguage,
    WindowLanguageView,
)


def test_a_change_is_shown_to_every_panel_then_handed_on() -> None:
    handed: list[SessionLanguages] = []
    view = LanguagesView(SessionLanguages(), handed.append)
    told: list[str] = []
    view.subscribe(lambda: told.append("home"))
    view.subscribe(lambda: told.append("rail"))
    view.set_spoken("zh")
    assert told == ["home", "rail"]
    assert handed == [SessionLanguages(spoken="zh")]
    view.set_spoken("zh")  # no change: nobody told, nothing handed on
    assert len(told) == 2 and len(handed) == 1


def test_a_change_made_elsewhere_is_shown_but_not_handed_on() -> None:
    handed: list[SessionLanguages] = []
    view = LanguagesView(SessionLanguages(), handed.append)
    told: list[bool] = []
    view.subscribe(lambda: told.append(True))
    view.follow(SessionLanguages(spoken="ja"))
    assert told == [True] and handed == []
    view.follow(SessionLanguages(spoken="ja"))
    assert told == [True]


def test_a_panel_that_goes_stops_being_told() -> None:
    view = LanguagesView(SessionLanguages())
    told: list[bool] = []
    stop = view.subscribe(lambda: told.append(True))
    stop()
    stop()  # twice is harmless
    view.set_spoken("ko")
    assert told == []


def test_a_second_language_per_language_in_use() -> None:
    view = LanguagesView(SessionLanguages(in_use=("en", "ja")))
    view.set_second("en", "zh")
    assert view.value.second_languages == {"en": "zh"}
    view.set_second("en", "en")  # into itself: none
    view.set_second("ja", None)
    assert view.value.second_languages == {}


def test_names_and_slang_are_retired() -> None:
    # 1663 U4: spelling hints went; the settings field stays on disk, unread
    view = LanguagesView(SessionLanguages())
    assert not hasattr(view, "set_hints")
    assert not hasattr(view.value, "spelling_hints")


def test_this_windows_language_and_my_speech() -> None:
    handed: list[WindowLanguage] = []
    view = WindowLanguageView(WindowLanguage("Discord"), handed.append)
    view.set_translate_into(ORIGINAL_ONLY)
    view.set_show_mic(True)
    assert view.value.original_only and view.value.show_mic
    assert handed[-1] == WindowLanguage("Discord", ORIGINAL_ONLY, True)


def test_look_changes() -> None:
    """What the rows and the window's own choices still change (decision
    0306): word links, contrast and the lab; colours, faces, opacity and
    fade stay the frozen look's."""
    view = LookView(CaptionLook())
    view.set_word_links(WordLinks.HOVER)
    view.set_contrast(25)
    value = view.value
    assert value.word_links is WordLinks.HOVER and value.contrast == 25
    assert (value.opacity, value.faces) == (CaptionLook().opacity, ())
    for gone in ("set_opacity", "set_colour", "set_face", "set_fade_after", "reset"):
        assert not hasattr(view, gone), gone


# -- Instant's text comes as often as its interval or longest wait (295) -------------

APP = Source(SourceId("app"), SourceCategory.VIDEO)
INTERVALS = (0.5, 0.75, 1.0, 1.5, 2.0, 3.0, 4.0, 6.0)
"""Live-update intervals 0.1.x's Timing panel offered, in seconds."""
WAITS = (2.0, 2.5, 3.0, 4.0, 5.0, 6.0)
"""Its longest waits for text, in seconds."""


def _live_updates(
    interval: float, max_wait: float, seconds: float, finished: bool = False
) -> list[float]:
    """When core's timing asks for live updates in `seconds` of unbroken
    speech in Instant, at `interval` and the longest wait `max_wait` -
    with `finished`, for finished captions too: any text."""
    followed = CaptionTiming(interval, rules=INSTANT_RULES, max_wait=max_wait)
    followed.add_source(APP)
    asked = []
    for frame in range(1, int(seconds / FRAME_SEC) + 1):
        end = frame * FRAME_SEC
        for decision in followed.frame(APP.id, end, True):
            if isinstance(decision, TranscriptionRequest) and (
                finished or decision.kind is SpeechKind.LIVE
            ):
                asked.append(end)
    return asked


def test_live_updates_come_at_the_interval_or_the_longest_wait() -> None:
    """Live updates' text updates at its interval, or at the longest wait
    for text when that's shorter (core.listening.timing). Since 296
    unbroken speech is finished in pieces of 6s, each starting its live
    updates afresh: text comes at least that often - a live update or a
    finished piece - and the first update of a piece waits for a second
    of speech."""
    for interval in INTERVALS:
        for wait in WAITS:
            every = min(interval, wait)
            asked = _live_updates(interval, wait, 18.0, finished=True)
            gaps = [b - a for a, b in itertools.pairwise(asked)]
            assert gaps, (interval, wait)
            longest = max(every, LIVE_MIN_AUDIO_SEC) + FRAME_SEC
            assert all(gap <= longest for gap in gaps), (interval, wait, gaps)
            assert statistics.median_high(gaps) == pytest.approx(
                every, abs=FRAME_SEC
            ), (interval, wait, gaps)
