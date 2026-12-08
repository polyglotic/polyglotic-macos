"""A listening session's summary (core.listening.summary), and its event.

Caption delay as seen, minutes, captions and the main source category;
rewrite and erasure rates from live updates against finished captions
(by character for Chinese, by word otherwise); dropped captions - late,
failed, or never answered; reconnects; and the tracking plan's
`listening_session_ended` properties, exactly the server's example's.
"""

from collections.abc import Callable
from dataclasses import fields, replace
from pathlib import Path

import pytest
import sudachidict_small
from tests.lexicon.sample import chinese_sample
from tests.test_protocol import example

from polyglotic_desktop.adapters.japanese_split import JapaneseSplit
from polyglotic_desktop.adapters.spoken_words import spoken_word_counter
from polyglotic_desktop.connection import listening, protocol
from polyglotic_desktop.core.lexicon.chinese import ChineseDictionary
from polyglotic_desktop.core.listening.captions import (
    CaptionKind,
    CaptionUpdate,
    Clause,
    Language,
    WordTime,
)
from polyglotic_desktop.core.listening.recheck import (
    FlagOutcome,
    LineFlagged,
    RecheckRequest,
)
from polyglotic_desktop.core.listening.sources import (
    Capture,
    CaptureMode,
    Source,
    SourceId,
)
from polyglotic_desktop.core.listening.summary import (
    ListeningSessionEnded,
    SessionAction,
    SessionSummary,
    words,
)
from polyglotic_desktop.core.listening.timing import (
    CaptionId,
    SpeechKind,
    TranscriptionRequest,
)
from polyglotic_desktop.ports.capture import SourceCategory

VIDEO = Source(SourceId("app"), SourceCategory.VIDEO)
MIC = Source(SourceId("mic"), SourceCategory.MIC)
EN = Language("en")
JA = Language("ja")
ZH = Language("zh")
SUDACHI_DIC = Path(sudachidict_small.__file__).parent / "resources" / "system.dic"


def finished(
    caption: str,
    start: float,
    end: float,
    source: Source = VIDEO,
    replaces: tuple[str, ...] = (),
    voiced_seconds: float | None = None,
) -> TranscriptionRequest:
    return TranscriptionRequest(
        CaptionId(caption),
        SpeechKind.FINISHED,
        source,
        start,
        end,
        replaces=tuple(CaptionId(r) for r in replaces),
        voiced_seconds=voiced_seconds,
    )


def update(
    caption: str,
    kind: CaptionKind,
    text: str = "",
    translation: str = "",
    replaces: tuple[str, ...] = (),
    token_spans: tuple[tuple[int, int], ...] | None = None,
) -> CaptionUpdate:
    if token_spans is None:
        token_spans = tuple(
            (match.start(), match.end())
            for match in __import__("re").finditer(r"\S+", text)
        )
    tokens = tuple(
        WordTime(span, float(n), float(n + 1)) for n, span in enumerate(token_spans)
    )
    clauses = (Clause(text, {EN: translation}, words=tokens),) if text else ()
    return CaptionUpdate(
        CaptionId(caption),
        SourceId("app"),
        kind,
        clauses,
        replaces=tuple(CaptionId(r) for r in replaces),
    )


def test_words_count_chinese_by_character() -> None:
    assert words("你好，今天天气") == {"你": 1, "好": 1, "今": 1, "天": 2, "气": 1}
    assert words("Hello, today's weather") == {
        "hello": 1,
        "today": 1,
        "s": 1,
        "weather": 1,
    }


def test_delay_minutes_captions_and_the_main_source() -> None:
    summary = SessionSummary(live_interval=1.5, target=EN)
    for n, (end, back, source) in enumerate(
        [
            (10.0, 11.2, VIDEO),
            (20.0, 21.0, VIDEO),
            (30.0, 32.0, MIC),
            (40.0, 41.1, VIDEO),
        ]
    ):
        caption = f"c{n}"
        summary.speech_sent(finished(caption, end - 6.0, end, source), at=end + 0.8)
        summary.caption_updated(update(caption, CaptionKind.FINISHED, "好"), at=back)
    ended = summary.ended(at=50.0)
    assert (ended.captions, ended.speech_minutes) == (4, 0.4)
    assert ended.source_category is SourceCategory.VIDEO
    assert (ended.delay_p50_ms, ended.delay_p95_ms) == (1100, 2000)
    assert (ended.dropped, ended.reconnects, ended.live_interval_seconds) == (0, 0, 1.5)
    assert ended.caption_mode == "live"


def test_speaking_pace_separates_them_and_you_and_excludes_gaps_between_captions() -> (
    None
):
    summary = SessionSummary(live_interval=1.5, target=EN)
    summary.speech_sent(finished("them", 0.0, 2.0, voiced_seconds=1.5), at=2.0)
    summary.caption_updated(
        update("them", CaptionKind.FINISHED, "one two three four"), at=3.0
    )
    summary.speech_sent(
        finished("you", 100.0, 101.0, MIC, voiced_seconds=0.8), at=200.0
    )
    summary.caption_updated(
        update("you", CaptionKind.FINISHED, "one two three"), at=201.0
    )
    ended = summary.ended(at=500.0)
    assert (ended.pace_them_mean, ended.pace_them_peak) == (120, 120)
    assert (ended.pace_you_mean, ended.pace_you_peak) == (180, 180)
    assert ended.pace_them_seconds_61_120 == 2
    assert ended.pace_you_seconds_121_180 == 1


def test_english_caption_counts_twenty_words_over_eight_second_span_as_150_wpm() -> (
    None
):
    text = (
        "The quick brown fox jumps over the lazy dog while twenty birds "
        "fly quietly across the bright blue morning sky."
    )
    # Deliberately give mismatched server timings and shorter voiced time.
    bogus_spans = tuple((i, i + 1) for i in range(30))
    summary = SessionSummary(live_interval=1.5, target=EN)
    summary.speech_sent(finished("en20", 10.0, 18.0, voiced_seconds=6.5), at=18.0)
    caption = replace(
        update("en20", CaptionKind.FINISHED, text, token_spans=bogus_spans),
        language=EN,
    )
    summary.caption_updated(caption, at=18.2)
    assert summary.pace(18.2)[:2] == (150, 150)
    assert summary.ended(18.2).pace_them_mean == 150


def test_japanese_caption_counts_sudachi_words_not_per_character_timings() -> None:
    text = "私は昨日、寿司を食べました。"
    # Server word timings split per character (12 non-punctuation characters).
    char_spans = tuple((i, i + 1) for i, ch in enumerate(text) if ch not in "、。")
    assert len(char_spans) == 12
    japanese = JapaneseSplit(SUDACHI_DIC)
    counter = spoken_word_counter(lambda code: japanese if code == "ja" else None)
    summary = SessionSummary(live_interval=1.5, target=EN, count_words=counter)
    # 8 Sudachi mode C words (私/は/昨日/寿司/を/食べ/まし/た) over 4.0 s -> 120 wpm.
    summary.speech_sent(finished("ja", 0.0, 4.0, voiced_seconds=3.2), at=4.0)
    caption = replace(
        update("ja", CaptionKind.FINISHED, text, token_spans=char_spans),
        language=JA,
    )
    summary.caption_updated(caption, at=4.1)
    assert summary.pace(4.1)[:2] == (120, 120)
    assert summary.ended(4.1).pace_them_seconds_61_120 == 4


def test_chinese_caption_counts_dictionary_words_not_per_character_timings() -> None:
    text = "这个人打游戏，画蛇添足！"
    # Server word timings split per Han character (10 characters).
    char_spans = tuple((i, i + 1) for i, ch in enumerate(text) if ch not in "，！")
    assert len(char_spans) == 10
    chinese = ChineseDictionary(chinese_sample())
    counter = spoken_word_counter(lambda code: chinese if code == "zh" else None)
    summary = SessionSummary(live_interval=1.5, target=EN, count_words=counter)
    # 4 dictionary words (这个/人/打游戏/画蛇添足) over 2.0 s -> 120 wpm.
    summary.speech_sent(finished("zh", 0.0, 2.0, voiced_seconds=1.6), at=2.0)
    caption = replace(
        update("zh", CaptionKind.FINISHED, text, token_spans=char_spans),
        language=ZH,
    )
    summary.caption_updated(caption, at=2.1)
    assert summary.pace(2.1)[:2] == (120, 120)
    assert summary.ended(2.1).pace_them_seconds_61_120 == 2


def test_pace_counts_every_clause_with_word_counter_even_when_timings_exist() -> None:
    seen: list[tuple[str, str | None]] = []

    def count_words(text: str, language: str | None) -> int:
        seen.append((text, language))
        return len(text.split())

    summary = SessionSummary(live_interval=None, count_words=count_words)
    summary.speech_sent(finished("both", 0.0, 1.0, voiced_seconds=0.8), at=1.0)
    timed = update(
        "both", CaptionKind.FINISHED, "wait", token_spans=((0, 1), (1, 2), (2, 4))
    )
    mixed = replace(
        timed,
        language=EN,
        clauses=(*timed.clauses, Clause("hold on", {Language("es"): "espera"})),
    )
    summary.caption_updated(mixed, at=1.1)
    assert seen == [("wait", EN), ("hold on", EN)]
    assert summary.pace(1.1)[:2] == (180, 180)
    assert summary.ended(1.1).pace_them_mean == 180


def test_pace_falls_back_to_voiced_seconds_only_when_speech_span_is_missing() -> None:
    summary = SessionSummary(live_interval=1.5)
    summary.speech_sent(finished("missing-span", 5.0, 5.0, voiced_seconds=2.0), at=5.0)
    summary.caption_updated(
        update("missing-span", CaptionKind.FINISHED, "one two three four"), 5.1
    )
    assert summary.pace(5.1)[:2] == (120, 120)
    assert summary.ended(5.1).pace_them_seconds_61_120 == 2


def test_caption_pace_needs_one_second_of_spoken_span() -> None:
    summary = SessionSummary(live_interval=1.5)
    summary.speech_sent(finished("short", 0.0, 0.9, voiced_seconds=0.9), at=0.9)
    summary.caption_updated(update("short", CaptionKind.LIVE, "one"), 1.0)
    summary.caption_updated(update("short", CaptionKind.FINISHED, "one"), 1.1)
    summary.speech_sent(finished("long", 5.0, 6.0, voiced_seconds=0.7), at=6.0)
    summary.caption_updated(update("long", CaptionKind.FINISHED, "one two"), 6.3)
    assert summary.pace(6.3)[:2] == (95, 95)
    ended = summary.ended(6.3)
    assert (ended.pace_them_mean, ended.pace_them_seconds_61_120) == (95, 2)


def test_joined_caption_refreshes_live_pace_using_its_additional_speech() -> None:
    summary = SessionSummary(live_interval=1.5)
    summary.speech_sent(finished("joined", 0.0, 2.0, voiced_seconds=1.0), at=2.0)
    summary.caption_updated(update("joined", CaptionKind.FINISHED, "one"), 2.1)
    summary.speech_sent(finished("joined", 0.0, 5.0, voiced_seconds=2.0), at=5.0)
    joined = update("joined", CaptionKind.FINISHED, "one two three")
    summary.caption_updated(joined, 5.3)
    assert summary.pace(10.0)[:2] == (36, 30)
    assert summary.pace(12.5)[:2] == (18, 30)
    assert summary.pace(15.0)[:2] == (0, 30)


def test_continuation_caption_pace_uses_the_spoken_span_of_both_pieces() -> None:
    summary = SessionSummary(live_interval=1.5)
    summary.speech_sent(finished("first", 0.0, 2.0, voiced_seconds=1.0), at=2.0)
    summary.caption_updated(update("first", CaptionKind.FINISHED, "one"), 2.1)
    summary.speech_sent(finished("second", 2.0, 4.0, voiced_seconds=1.0), at=4.0)
    combined = replace(
        update("second", CaptionKind.FINISHED, "one two three"),
        continues=CaptionId("first"),
    )
    summary.caption_updated(combined, 4.1)
    assert summary.pace(4.1)[:2] == (45, 60)
    assert summary.ended(4.1).pace_them_mean == 60


def test_a_content_free_pace_line_is_logged_each_minute(
    caplog: pytest.LogCaptureFixture,
) -> None:
    summary = SessionSummary(live_interval=1.5, target=EN, started=0.0)
    summary.speech_sent(finished("first", 0.0, 1.0, voiced_seconds=1.0), at=1.0)
    summary.caption_updated(update("first", CaptionKind.FINISHED, "one"), at=1.1)
    summary.speech_sent(finished("next", 60.0, 61.0, voiced_seconds=1.0), at=61.0)
    with caplog.at_level("INFO"):
        summary.caption_updated(
            update("next", CaptionKind.FINISHED, "two three"), at=61.1
        )
    assert "pace: them" in caplog.text
    assert "drawn original" in caplog.text
    assert "one" not in caplog.text and "two" not in caplog.text


def test_the_caption_mode_is_instant_whatever_the_interval() -> None:
    """Without a mode given: Instant (`live`), the only one since 0.2.0
    (polyglotic-hq DECISIONS #325) - with live updates off too, where
    0.1.x said `steady` (059, Low 8). Whether anything was captioned or
    not."""
    assert SessionSummary(live_interval=None).ended(5.0).caption_mode == "live"
    assert SessionSummary(live_interval=1.5).ended(5.0).caption_mode == "live"
    summary = SessionSummary(live_interval=None, target=EN)
    summary.speech_sent(finished("c1", 0.0, 3.0), at=3.8)
    summary.caption_updated(update("c1", CaptionKind.FINISHED, "好"), at=4.5)
    ended = summary.ended(at=10.0)
    assert (ended.captions, ended.caption_mode) == (1, "live")
    assert listening.session_ended(ended)["caption_mode"] == "live"


def test_the_caption_mode_is_the_learners() -> None:
    """The shipped Instant session keeps the version-1 tracking value `live`."""
    assert SessionSummary(2.0).ended(5.0).caption_mode == "live"
    summary = SessionSummary(2.0, target=EN)
    summary.speech_sent(finished("c1", 0.0, 3.0), at=3.6)
    summary.caption_updated(update("c1", CaptionKind.FINISHED, "好"), at=4.5)
    ended = summary.ended(at=10.0)
    assert (ended.captions, ended.caption_mode) == (1, "live")
    assert ended.live_interval_seconds == 2.0
    assert listening.session_ended(ended)["caption_mode"] == "live"


def test_rewrites_count_words_shown_live_that_didnt_survive() -> None:
    summary = SessionSummary(live_interval=1.5, target=EN)
    summary.speech_sent(finished("c1", 0.0, 3.0), at=3.8)
    summary.caption_updated(update("c1", CaptionKind.LIVE, "今天天", "Today day"), 1.0)
    summary.caption_updated(
        update("c1", CaptionKind.LIVE, "今天田七", "Today field"), 2.0
    )
    summary.caption_updated(
        update("c1", CaptionKind.FINISHED, "今天天气", "Today's weather"), 4.5
    )
    ended = summary.ended(at=5.0)
    # live: 今天天 (all kept), 今天田七 (田 and 七 not kept); finished has 4 characters
    assert ended.rewrite_ratio == 0.5
    # live: "today day" (day gone), "today field" (field gone); finished: today, s, weather
    assert ended.erasure_ratio == round(2 / 3, 3)


def test_a_join_takes_in_the_live_caption_it_replaces() -> None:
    summary = SessionSummary(live_interval=1.5, target=EN)
    summary.speech_sent(finished("a", 0.0, 2.0), at=2.8)
    summary.caption_updated(update("a", CaptionKind.FINISHED, "你好"), at=3.5)
    summary.caption_updated(update("b", CaptionKind.LIVE, "朋有"), at=4.5)
    summary.speech_sent(finished("a", 0.0, 5.0, replaces=("b",)), at=5.8)
    summary.caption_updated(
        update("a", CaptionKind.FINISHED, "你好朋友", replaces=("b",)), at=6.5
    )
    ended = summary.ended(at=10.0)
    assert ended.captions == 1 and ended.speech_minutes == round(5 / 60, 2)
    assert ended.rewrite_ratio == 0.25  # 有 of 4 characters


def test_withdrawn_captions_dont_count() -> None:
    summary = SessionSummary(live_interval=None)
    summary.speech_sent(finished("a", 0.0, 2.0), at=2.8)
    summary.caption_updated(update("a", CaptionKind.WITHDRAWN), at=3.0)
    ended = summary.ended(at=4.0)
    assert (ended.captions, ended.source_category, ended.speech_minutes) == (
        0,
        None,
        0.0,
    )


def test_a_session_with_nothing_captioned_is_summarised_too() -> None:
    """project 034: the tracking plan takes it (S2b) - its dropped captions
    and reconnects are what such a session has to say. Before, nothing was
    sent."""
    summary = SessionSummary(live_interval=1.5)
    summary.speech_sent(finished("lost", 0.0, 2.0), at=2.8)
    summary.reconnected()
    ended = summary.ended(at=20.0)
    assert (ended.captions, ended.dropped, ended.reconnects) == (0, 1, 1)
    assert ended.delay_p50_ms is None and ended.delay_p95_ms is None
    props = listening.session_ended(ended)
    assert props == {
        "speech_minutes": 0.0,
        "captions": 0,
        "source_category": "none",
        "caption_mode": "live",
        "rewrite_ratio": 0.0,
        "erasure_ratio": 0.0,
        "dropped": 1,
        "reconnects": 1,
        "live_interval_seconds": 1.5,
        "lookups": 0,
        "saves": 0,
        **NOTHING_DONE,
        **NOTHING_RECOVERED,
        **NO_PACE,
    }  # no delays: optional in the tracking plan since S2b; no capture: not told


def test_dropped_late_failed_or_never_answered() -> None:
    summary = SessionSummary(live_interval=1.5)
    summary.speech_sent(finished("ok", 0.0, 1.0), at=1.8)
    summary.caption_updated(update("ok", CaptionKind.FINISHED, "ok"), at=2.5)
    summary.speech_sent(finished("late", 2.0, 3.0), at=3.8)
    summary.caption_updated(update("late", CaptionKind.FINISHED, "late"), at=14.0)
    summary.speech_sent(finished("failed", 4.0, 5.0), at=5.8)
    summary.failed(CaptionId("failed"))
    summary.speech_sent(finished("lost", 6.0, 7.0), at=7.8)
    summary.speech_sent(finished("waiting", 8.0, 9.0), at=29.0)
    summary.reconnected()
    ended = summary.ended(at=30.0)
    assert ended.dropped == 3  # late, failed, lost - not the one just sent
    assert ended.reconnects == 1 and ended.captions == 2


NOTHING_DONE = {
    "transcripts_opened": 0,
    "lines_flagged": 0,
    "original_only": False,
    "joined_window": False,
}
"""What the learner did (project 134): always in the summary, 0 or no if nothing."""

NOTHING_RECOVERED = {
    "capture_restarts": 0,
    "session_failures": 0,
    "unreadable_dropped": 0,
}
"""What the app recovered from by itself (566): always in the summary, 0 if nothing."""

NO_PACE = {
    "pace_them_mean": 0,
    "pace_them_peak": 0,
    "pace_you_mean": 0,
    "pace_you_peak": 0,
    **{
        f"pace_them_seconds_{band}": 0
        for band in ("1_60", "61_120", "121_180", "181_240", "241_plus")
    },
    **{
        f"pace_you_seconds_{band}": 0
        for band in ("1_60", "61_120", "121_180", "181_240", "241_plus")
    },
}


def test_the_event_has_exactly_the_tracking_plans_properties() -> None:
    summary = ListeningSessionEnded(
        speech_minutes=18.5,
        captions=212,
        source_category=SourceCategory.VIDEO,
        caption_mode="live",
        delay_p50_ms=1180,
        delay_p95_ms=1720,
        rewrite_ratio=0.21,
        erasure_ratio=0.14,
        dropped=1,
        reconnects=0,
        live_interval_seconds=1.5,
        lookups=6,
        saves=2,
    )
    (_first, expected) = example("usage")["events"]
    assert expected["name"] == listening.SESSION_ENDED
    # the copy from before the server's example counted lookups and saves
    # (polyglotic-server, 051) lacks them; the refreshed copy has these
    counts = {"lookups": 6, "saves": 2}
    assert (
        listening.session_ended(summary)
        == expected["props"] | counts | NOTHING_DONE | NOTHING_RECOVERED | NO_PACE
    )
    off = ListeningSessionEnded(**{**summary.__dict__, "live_interval_seconds": None})
    assert "live_interval_seconds" not in listening.session_ended(off)  # optional


def test_the_summary_counts_what_the_app_recovered_from() -> None:
    """polyglotic-hq 566 (from 557; decision 0266): a session that failed
    inside the app and tried again, captures that restarted and waiting
    rows dropped unread were only in the log, which is seen only when a
    tester sends a report. The summary counts them: the session's own
    failures here, the others as `ended` is told them."""
    summary = SessionSummary(1.5, EN)
    summary.session_failed()
    summary.session_failed()
    summary.reconnected()  # the server closing it: not a failure
    ended = summary.ended(20.0, capture_restarts=3, unreadable_dropped=1)
    recovered = (ended.session_failures, ended.capture_restarts)
    assert recovered + (ended.unreadable_dropped, ended.reconnects) == (2, 3, 1, 1)
    props = listening.session_ended(ended)
    assert {name: props[name] for name in NOTHING_RECOVERED} == {
        "capture_restarts": 3,
        "session_failures": 2,
        "unreadable_dropped": 1,
    }
    nothing = SessionSummary(None).ended(1.0)
    assert (nothing.capture_restarts, nothing.session_failures) == (0, 0)


def test_lookups_and_saves_are_counted_per_session() -> None:
    """polyglotic-hq DECISIONS.md #20: lookups shown and words saved during
    the session are counts in its summary - the only usage statistics
    about them. Nothing captioned still counts them."""
    summary = SessionSummary(1.5, EN)
    for _ in range(3):
        summary.looked_up()
    summary.saved()
    ended = summary.ended(20.0)
    assert (ended.lookups, ended.saves) == (3, 1)
    props = listening.session_ended(ended)
    assert (props["lookups"], props["saves"]) == (3, 1)
    assert SessionSummary(None).ended(1.0).lookups == 0


def test_the_summary_names_the_platform_and_nothing_more_about_the_pc() -> None:
    """polyglotic-server's tracking plan (051): `platform` - windows, macos,
    linux, android or ios - so the summaries of a later phone app can be
    told apart. Never the OS version."""
    ended = SessionSummary(1.5, EN).ended(5.0)
    assert "platform" not in listening.session_ended(ended)
    props = listening.session_ended(ended, platform="windows")
    assert props["platform"] == "windows"


def test_no_app_is_named_in_a_session_summary() -> None:
    """Usage statistics carry the category only (polyglotic-hq DECISIONS.md
    #304, 2026-12-05, replacing #30): a summary of a call app on the
    known-apps list (Discord), a browser on it (Chrome) and a game not on
    it, through the session and out as `listening_session_ended`, names
    none of them - not even the well-known ones."""
    discord = Source(SourceId("app-1"), SourceCategory.CALL)
    chrome = Source(SourceId("app-2"), SourceCategory.BROWSER)
    game = Source(SourceId("app-3"), SourceCategory.GAME)  # not on the list
    summary = SessionSummary(live_interval=None)
    for n, (source, seconds) in enumerate(
        [(discord, 4.0), (chrome, 6.0), (game, 20.0), (discord, 3.0)]
    ):
        caption = f"c{n}"
        summary.speech_sent(finished(caption, 0.0, seconds, source), at=seconds)
        summary.caption_updated(update(caption, CaptionKind.FINISHED, "好"), at=seconds)
    ended = summary.ended(at=60.0)
    # nothing to carry a name: a source is its id and category, and the
    # summary has no field for an app
    assert [f.name for f in fields(Source)] == ["id", "category"]
    assert "known_app" not in {f.name for f in fields(ended)}
    props = listening.session_ended(ended)
    assert props["source_category"] == "game"  # the most speech: the category
    assert "known_app" not in props
    sent = str(props).lower()
    for name in ("discord", "chrome", "app-1", "app-2", "app-3"):
        assert name not in sent, name


def test_a_known_apps_name_never_goes_with_its_speech() -> None:
    """The speech frame carries the source's id and category only (and its
    own languages, when it has them)."""
    discord = Source(SourceId("app-1"), SourceCategory.CALL)
    header = listening.speech_header(finished("c1", 0.0, 2.0, discord))
    assert "discord" not in header.model_dump_json()
    assert protocol.dump(header)["source"] == {"id": "app-1", "category": "other"}


CALL = Source(SourceId("app-1"), SourceCategory.CALL)


def _ended_with_a_call() -> object:
    summary = SessionSummary(live_interval=None)
    summary.speech_sent(finished("c1", 0.0, 4.0, CALL), at=4.0)
    summary.caption_updated(update("c1", CaptionKind.FINISHED, "好"), at=4.5)
    return listening.session_ended(summary.ended(at=60.0))


SENT_WITH_A_CALL: dict[str, Callable[[], object]] = {
    "speech": lambda: protocol.dump(
        listening.speech_header(finished("c1", 0.0, 2.0, CALL))
    ),
    "recheck": lambda: protocol.dump(
        listening.recheck_header(
            RecheckRequest(CaptionId("c1"), CALL, 0.0, 2.0, b"held", None, (EN,))
        )
    ),
    "source_selected": lambda: listening.source_selected(
        Capture(CaptureMode.APPS, 1, False), SourceCategory.CALL
    ),
    "session_ended": _ended_with_a_call,
    "line_flagged": lambda: listening.line_flagged(
        LineFlagged(ZH, SourceCategory.CALL, FlagOutcome.SAME, None)
    ),
    "problem_report": lambda: _reported_with_a_call(),
    "report_log": lambda: _reported_log_with_a_call(),
}


def _reported_with_a_call() -> object:
    # main (and Qt) only for this case: the rest of the file stays core-only
    from tests.test_report_facts_any_os import held, sent_report_body

    return sent_report_body([held("app-1", SourceCategory.CALL)])["speech"]


def _reported_log_with_a_call() -> object:
    # main only for this case, as above
    import tempfile
    from pathlib import Path

    from tests.test_report_facts_any_os import reported_timelines_with_a_call

    with tempfile.TemporaryDirectory() as folder:
        return reported_timelines_with_a_call(Path(folder))


def _texts(sent: object) -> list[str]:
    if isinstance(sent, dict):
        return [t for value in sent.values() for t in _texts(value)]
    if isinstance(sent, list | tuple):
        return [t for value in sent for t in _texts(value)]
    return [sent] if isinstance(sent, str) else []


@pytest.mark.parametrize("message", list(SENT_WITH_A_CALL))
def test_no_message_or_event_says_call(message: str) -> None:
    """The app doesn't know about calls (polyglotic-hq DECISIONS.md #279,
    2026-12-05): a call app's speech, recheck, selection, session summary
    and flagged line each leave the app as `other`, never `call`."""
    texts = _texts(SENT_WITH_A_CALL[message]())
    assert "call" not in texts
    assert "other" in texts


def test_a_summary_never_carries_preset_steps() -> None:
    """The presets went in 0.2.0 (polyglotic-hq DECISIONS #325): their
    steps (587) are never counted, so never sent - optional in the plan,
    as they were in a session without one."""
    sent = listening.session_ended(SessionSummary(live_interval=None).ended(5.0))
    assert not any(name.startswith("preset_") for name in sent)
    assert not hasattr(SessionSummary, "preset_step")


def test_songs_mode_is_counted_only_where_it_was_used() -> None:
    """polyglotic-hq 595: how long a music player was heard in songs mode,
    and how often the Lyrics switch was turned - numbers only, and left
    out of a session that had neither (a server without them in its plan
    drops only the sessions that used it)."""
    quiet = listening.session_ended(SessionSummary(None, started=0.0).ended(60.0))
    assert "lyrics_seconds" not in quiet and "lyrics_switches" not in quiet

    summary = SessionSummary(None, started=0.0)
    summary.songs(True, 10.0)
    summary.songs(False, 25.0)
    summary.did(SessionAction.LYRICS_SWITCHED)
    summary.songs(True, 40.0)  # on again until the session ends
    props = listening.session_ended(summary.ended(60.0))
    assert props["lyrics_seconds"] == 35.0 and props["lyrics_switches"] == 1

    switched = SessionSummary(None, started=0.0)  # on and off, never heard
    switched.did(SessionAction.LYRICS_SWITCHED)
    switched.did(SessionAction.LYRICS_SWITCHED)
    ended = switched.ended(60.0)
    assert ended.lyrics_seconds == 0.0 and ended.lyrics_switches == 2
