"""Pure-Python tests for the Language Exposure Tracker view models."""

from __future__ import annotations

from datetime import date, timedelta

import pytest

from polyglotic_desktop.core.shared import WordStatus
from polyglotic_desktop.ports.learning import StoredCoverage, StoredListening
from polyglotic_desktop.ui_next.views.exposure import (
    COMMON_WORD_BANDS,
    ExposureRange,
    ExposureWordInput,
    build_exposure_view,
    build_home_exposure_pulse,
    format_duration,
    milestone_for,
)
from polyglotic_desktop.ui_next.views.exposure_aggregate import build_all_languages_view
from polyglotic_desktop.ui_next.views.exposure_heatmap import HEATMAP_DAYS

TODAY = date(2026, 12, 22)


def test_empty_learner_has_zero_totals_and_blank_heatmap() -> None:
    view = build_exposure_view("zh", TODAY)
    assert view.language == "zh"
    assert view.span is ExposureRange.MONTH
    assert view.hero.input_seconds == 0.0
    assert view.hero.all_time_seconds == 0.0
    assert view.hero.words_heard == 0
    assert view.hero.words_today == 0
    assert view.hero.words_per_minute is None
    assert view.hero.unique_words_met == 0
    assert view.hero.new_today == 0
    assert view.hero.marked_known == 0
    assert view.hero.milestone.previous_hours == 0
    assert view.hero.milestone.target_hours == 10
    assert view.hero.milestone.fraction == 0.0
    assert len(view.heatmap.days) == HEATMAP_DAYS
    assert view.heatmap.days[-1].day == TODAY
    assert view.heatmap.current_streak == 0
    assert view.heatmap.longest_streak == 0
    assert view.heatmap.best_day is None
    assert all(cell.intensity == 0 for cell in view.heatmap.days)
    assert view.highlights.first_time_count == 0
    assert view.highlights.first_time == ()
    assert view.highlights.rising == ()
    assert view.familiarity.share is None
    assert view.familiarity.trend_shares == ()
    assert [b.top_n for b in view.frequency_bands] == list(COMMON_WORD_BANDS)
    assert all(b.met == 0 and b.share == 0.0 for b in view.frequency_bands)
    assert view.categories == ()
    assert view.recent_topics == ()


def test_single_day_metrics_and_duration_formatting() -> None:
    listening = [
        StoredListening(TODAY, "video", 1200.0),  # 20 min
        StoredListening(TODAY, "podcast", 600.0),  # 10 min
    ]
    coverage = [StoredCoverage(TODAY, known=200, deck=100, new=100)]
    words = [
        ExposureWordInput(
            "w1",
            "轨道",
            "orbit",
            heard=1,
            first_heard=TODAY,
            today_count=1,
            frequency_rank=1200,
        ),
        ExposureWordInput(
            "w2",
            "缓冲",
            "buffer",
            heard=2,
            first_heard=TODAY,
            today_count=2,
            status=WordStatus.LEARNING,
            frequency_rank=400,
            saved=True,
        ),
        ExposureWordInput(
            "w3",
            "知道",
            "know",
            heard=20,
            first_heard=TODAY - timedelta(days=20),
            status=WordStatus.KNOWN,
            frequency_rank=50,
        ),
    ]
    view = build_exposure_view(
        "zh",
        TODAY,
        span=ExposureRange.WEEK,
        listening=listening,
        coverage=coverage,
        words=words,
        recent_topics=["Arcane S2", "  ", "Arcane S2", "Standup"],
    )
    assert view.hero.input_seconds == 1800.0
    assert view.hero.words_heard == 400
    assert view.hero.words_today == 400
    assert view.hero.words_per_minute == 13  # round(400 / 30)
    assert view.hero.unique_words_met == 3
    assert view.hero.new_today == 2
    assert view.hero.marked_known == 1
    assert view.heatmap.current_streak == 1
    assert view.heatmap.longest_streak == 1
    assert view.heatmap.best_day == TODAY
    assert view.heatmap.days[-1].intensity == 4
    assert view.highlights.first_time_count == 2
    # Sorted by frequency rank: w2 (400) before w1 (1200).
    assert [item.entry_id for item in view.highlights.first_time] == ["w2", "w1"]
    assert view.highlights.first_time[0].suggested_action == "saved"
    assert view.highlights.first_time[1].suggested_action == "save"
    assert view.familiarity.tokens == 400
    assert view.familiarity.familiar_tokens == 300
    assert view.familiarity.share == pytest.approx(0.75)
    assert view.familiarity.known_share == pytest.approx(0.50)
    assert view.recent_topics == ("Arcane S2", "Standup")

    assert format_duration(0) == "0m"
    assert format_duration(35 * 60) == "35m"
    assert format_duration(4 * 3600) == "4h"
    assert format_duration(4 * 3600 + 20 * 60) == "4h 20m"
    assert format_duration(4 * 3600 + 59 * 60 + 40) == "5h"


def test_heatmap_buckets_and_streaks_across_12_weeks() -> None:
    listening: list[StoredListening] = []
    # Older 10-day streak outside the 84-day window.
    old_start = TODAY - timedelta(days=120)
    for i in range(10):
        listening.append(StoredListening(old_start + timedelta(days=i), "video", 900.0))
    # Current 4-day streak ending yesterday (opening app before listening today).
    for i in range(1, 5):
        secs = i * 900.0  # 15m, 30m, 45m, 60m
        listening.append(StoredListening(TODAY - timedelta(days=i), "video", secs))
    # Best day was 20 days ago (2h).
    best_day = TODAY - timedelta(days=20)
    listening.append(StoredListening(best_day, "video", 7200.0))
    # A future entry is ignored.
    listening.append(StoredListening(TODAY + timedelta(days=1), "video", 9999.0))

    view = build_exposure_view("zh", TODAY, listening=listening)
    assert len(view.heatmap.days) == HEATMAP_DAYS
    assert view.heatmap.current_streak == 4
    assert view.heatmap.longest_streak == 10
    assert view.heatmap.best_day == best_day
    assert view.heatmap.best_day_seconds == 7200.0

    by_day = {cell.day: cell for cell in view.heatmap.days}
    assert by_day[TODAY].intensity == 0
    assert by_day[TODAY - timedelta(days=1)].intensity == 1  # 900 / 7200 = 0.125
    assert by_day[TODAY - timedelta(days=2)].intensity == 1  # 1800 / 7200 = 0.25
    assert by_day[TODAY - timedelta(days=3)].intensity == 2  # 2700 / 7200 = 0.375
    assert by_day[TODAY - timedelta(days=4)].intensity == 2  # 3600 / 7200 = 0.50
    assert by_day[best_day].intensity == 4


def test_heatmap_short_first_day_uses_floor() -> None:
    view = build_exposure_view(
        "en", TODAY, listening=[StoredListening(TODAY, "video", 120.0)]
    )
    assert view.heatmap.days[-1].intensity == 1


@pytest.mark.parametrize(
    ("hours", "prev_h", "target_h", "fraction"),
    [
        (0.0, 0, 10, 0.0),
        (5.0, 0, 10, 0.5),
        (10.0, 10, 50, 0.0),
        (30.0, 10, 50, 0.5),
        (100.0, 100, 250, 0.0),
        (250.0, 250, 500, 0.0),
        (500.0, 500, 1000, 0.0),
        (999.0, 500, 1000, 0.998),
        (1000.0, 1000, None, 1.0),
        (1500.0, 1000, None, 1.0),
    ],
)
def test_milestone_transitions(
    hours: float, prev_h: int, target_h: int | None, fraction: float
) -> None:
    progress = milestone_for(hours * 3600.0)
    assert progress.previous_hours == prev_h
    assert progress.target_hours == target_h
    assert progress.fraction == pytest.approx(fraction)
    if target_h is None:
        assert progress.remaining_seconds == 0.0
    else:
        assert progress.remaining_seconds == pytest.approx((target_h - hours) * 3600.0)


def test_rising_exposures_detect_5x_and_10x_crossings() -> None:
    words = [
        # Crossed 10x today (8 -> 10) -> should show 10x, action "known".
        ExposureWordInput("a", "安排", "arrange", heard=10, today_count=2),
        # Crossed both 5x and 10x today (3 -> 11) -> report highest (10x).
        ExposureWordInput("b", "影响", "impact", heard=11, today_count=8),
        # Crossed 5x today (4 -> 6) -> 5x, action "save".
        ExposureWordInput("c", "确认", "confirm", heard=6, today_count=2),
        # Crossed 5x and already saved -> action "known".
        ExposureWordInput("d", "计划", "plan", heard=5, today_count=1, saved=True),
        # Already past 5x before today (5 -> 7) -> no crossing.
        ExposureWordInput("e", "开始", "start", heard=7, today_count=2),
        # Crossed 10x but already KNOWN -> excluded.
        ExposureWordInput(
            "f", "我们", "we", heard=10, today_count=3, status=WordStatus.KNOWN
        ),
        # No count today -> excluded.
        ExposureWordInput("g", "问题", "issue", heard=5, today_count=0),
    ]
    view = build_exposure_view("zh", TODAY, words=words)
    assert [
        (i.entry_id, i.crossed_threshold, i.suggested_action)
        for i in view.highlights.rising
    ] == [
        ("b", 10, "known"),
        ("a", 10, "known"),
        ("c", 5, "save"),
        ("d", 5, "known"),
    ]


def test_cumulative_frequency_bands_deduplicate_shared_ranks() -> None:
    words = [
        # Two entries share rank 100 (e.g., 还 hái / huán); best status wins.
        ExposureWordInput(
            "h1", "还", heard=3, status=WordStatus.NEW, frequency_rank=100
        ),
        ExposureWordInput(
            "h2", "还", heard=5, status=WordStatus.KNOWN, frequency_rank=100
        ),
        ExposureWordInput(
            "w2", "跑", heard=2, status=WordStatus.LEARNING, frequency_rank=800
        ),
        ExposureWordInput(
            "w3", "书", heard=1, status=WordStatus.NEW, frequency_rank=2500
        ),
        ExposureWordInput(
            "w4", "远", heard=1, status=WordStatus.NEW, frequency_rank=9000
        ),
        # Unheard or beyond 10,000 do not count.
        ExposureWordInput(
            "w5", "未听", heard=0, status=WordStatus.NEW, frequency_rank=50
        ),
        ExposureWordInput(
            "w6", "罕见", heard=4, status=WordStatus.NEW, frequency_rank=12000
        ),
    ]
    view = build_exposure_view("zh", TODAY, words=words)
    bands = {b.top_n: b for b in view.frequency_bands}
    assert (bands[500].met, bands[500].known, bands[500].deck) == (1, 1, 0)
    assert (bands[1000].met, bands[1000].known, bands[1000].deck) == (2, 1, 1)
    assert (bands[3000].met, bands[3000].known, bands[3000].deck) == (3, 1, 1)
    assert (bands[5000].met, bands[5000].known, bands[5000].deck) == (3, 1, 1)
    assert (bands[10000].met, bands[10000].known, bands[10000].deck) == (4, 1, 1)
    assert bands[500].share == pytest.approx(1 / 500)


def test_categories_stay_broad_and_respect_selected_range() -> None:
    listening = [
        StoredListening(TODAY, "Video", 600.0),
        StoredListening(TODAY - timedelta(days=3), "podcast", 300.0),
        # Unrecognized app name must collapse to "other".
        StoredListening(TODAY - timedelta(days=4), "vlc.exe", 100.0),
        # Outside 7-day range, inside 30-day range.
        StoredListening(TODAY - timedelta(days=10), "game", 1000.0),
    ]
    week = build_exposure_view(
        "zh", TODAY, span=ExposureRange.WEEK, listening=listening
    )
    assert [(c.category, c.seconds) for c in week.categories] == [
        ("video", 600.0),
        ("podcast", 300.0),
        ("other", 100.0),
    ]
    assert week.categories[0].share == pytest.approx(0.6)
    assert week.categories[2].share == pytest.approx(0.1)

    month = build_exposure_view(
        "zh", TODAY, span=ExposureRange.MONTH, listening=listening
    )
    assert month.categories[0].category == "game"
    assert month.hero.input_seconds == 2000.0
    assert month.hero.all_time_seconds == 2000.0

    # Milestone bar always reflects all-time seconds even in 7d range.
    assert week.hero.input_seconds == 1000.0
    assert week.hero.all_time_seconds == 2000.0
    assert week.hero.milestone.elapsed_seconds == 2000.0


def test_familiarity_trend_windows_and_home_pulse() -> None:
    coverage = [
        StoredCoverage(TODAY - timedelta(days=35), known=100, deck=50, new=100),  # 60%
        StoredCoverage(
            TODAY - timedelta(days=20), known=150, deck=50, new=100
        ),  # 66.7%
        StoredCoverage(TODAY - timedelta(days=2), known=180, deck=60, new=60),  # 80%
        # Too small alone (<200), combined into newest 14-day window above.
        StoredCoverage(TODAY, known=0, deck=0, new=0),
    ]
    listening = [
        StoredListening(TODAY - timedelta(days=35), "video", 36000.0),  # 10h
        StoredListening(TODAY - timedelta(days=2), "video", 3600.0),  # 1h
        StoredListening(TODAY, "video", 1800.0),  # 30m
    ]
    words = [
        ExposureWordInput("n1", "一", heard=1, first_heard=TODAY),
        ExposureWordInput("n2", "二", heard=1, first_heard=TODAY - timedelta(days=6)),
        ExposureWordInput("old", "三", heard=5, first_heard=TODAY - timedelta(days=7)),
    ]
    view = build_exposure_view(
        "zh", TODAY, span=ExposureRange.ALL, listening=listening, coverage=coverage
    )
    assert view.familiarity.trend_shares == pytest.approx([0.6, 200 / 300, 0.8])

    pulse = build_home_exposure_pulse(
        "zh", TODAY, listening=listening, coverage=coverage, words=words
    )
    assert pulse.language == "zh"
    assert pulse.week_seconds == 5400.0
    assert pulse.words_heard_week == 300
    assert pulse.new_words_week == 2
    assert pulse.current_streak == 1
    assert pulse.milestone.previous_hours == 10
    assert pulse.milestone.target_hours == 50


def test_coverage_deltas_sum_before_clamping() -> None:
    coverage = [
        StoredCoverage(TODAY, known=-5, deck=0, new=0),
        StoredCoverage(TODAY, known=10, deck=2, new=3),
    ]
    view = build_exposure_view("zh", TODAY, coverage=coverage)
    assert view.hero.words_heard == 10
    assert view.hero.words_today == 10


def test_familiarity_breakdown_delta_vs_30d_and_trend_points() -> None:
    # Early learner (no baseline 30-59 days ago): delta_vs_30d is None.
    early = build_exposure_view(
        "zh",
        TODAY,
        span=ExposureRange.MONTH,
        listening=[StoredListening(TODAY, "video", 1800.0)],
        coverage=[StoredCoverage(TODAY, known=120, deck=40, new=40)],
    )
    assert early.familiarity.share == pytest.approx(0.80)
    assert early.familiarity.known_share == pytest.approx(0.60)
    assert early.familiarity.seen_share == pytest.approx(0.20)
    assert early.familiarity.new_share == pytest.approx(0.20)
    assert early.familiarity.delta_vs_30d is None
    assert len(early.trend_points) == 30
    assert early.trend_points[-1].familiar_share == pytest.approx(0.80)

    # With baseline 40 days ago (50% familiar) vs today (75% familiar): +25%.
    with_base = build_exposure_view(
        "zh",
        TODAY,
        span=ExposureRange.MONTH,
        listening=[
            StoredListening(TODAY - timedelta(days=40), "stream", 1800.0),
            StoredListening(TODAY, "podcast", 1200.0),
        ],
        coverage=[
            StoredCoverage(TODAY - timedelta(days=40), known=100, deck=0, new=100),
            StoredCoverage(TODAY, known=150, deck=75, new=75),
        ],
    )
    assert with_base.familiarity.share == pytest.approx(0.75)
    assert with_base.familiarity.delta_vs_30d == pytest.approx(0.25)
    assert with_base.heatmap.active_last_7_days == 1


def test_ready_to_graduate_depth_bands_and_diet_buckets() -> None:
    words = [
        ExposureWordInput("g1", "竟然", "unexpectedly", heard=14, frequency_rank=300),
        ExposureWordInput("g2", "一半", "half", heard=11, frequency_rank=1200),
        ExposureWordInput(
            "g3", "知道", "know", heard=20, status=WordStatus.KNOWN, frequency_rank=50
        ),
        ExposureWordInput("g4", "少见", "rare", heard=10, frequency_rank=8000),
        ExposureWordInput("g5", "偶尔", "sometimes", heard=9, frequency_rank=4000),
    ]
    listening = [
        StoredListening(TODAY, "video", 3600.0),
        StoredListening(TODAY, "stream", 1800.0),
        StoredListening(TODAY, "podcast", 900.0),
        StoredListening(TODAY, "music", 900.0),
        StoredListening(TODAY, "YouTube.exe", 1800.0),  # unknown -> other
    ]
    view = build_exposure_view("zh", TODAY, listening=listening, words=words)
    assert [i.entry_id for i in view.highlights.ready_to_graduate] == [
        "g1",
        "g2",
        "g4",
    ]
    depth = {b.key: b for b in view.depth_bands}
    assert depth["core_500"].met == 2
    assert depth["core_500"].total == 500
    assert depth["everyday_2k"].met == 3
    assert depth["media_5k"].met == 4
    assert depth["beyond_5k"].met == 1
    assert depth["beyond_5k"].total is None

    diet = {c.category: c for c in view.diet}
    assert set(diet) == {"video", "streams", "audio", "other"}
    assert diet["video"].seconds == 3600.0
    assert diet["streams"].seconds == 1800.0
    assert diet["audio"].seconds == 1800.0
    assert diet["other"].seconds == 1800.0


def test_all_languages_aggregate_weights_familiarity_and_builds_overviews() -> None:
    zh = build_exposure_view(
        "zh",
        TODAY,
        span=ExposureRange.MONTH,
        listening=[StoredListening(TODAY, "video", 3600.0)],
        coverage=[StoredCoverage(TODAY, known=180, deck=60, new=60)],  # 80% of 300
        words=[ExposureWordInput("z1", "电脑", heard=3, first_heard=TODAY)],
    )
    en = build_exposure_view(
        "en",
        TODAY,
        span=ExposureRange.MONTH,
        listening=[StoredListening(TODAY, "podcast", 1800.0)],
        coverage=[StoredCoverage(TODAY, known=50, deck=50, new=100)],  # 50% of 200
        words=[ExposureWordInput("e1", "run", heard=5, first_heard=TODAY)],
    )
    agg = build_all_languages_view([zh, en], TODAY, span=ExposureRange.MONTH)
    assert agg.is_aggregate is True
    assert agg.hero.input_seconds == 5400.0
    assert agg.hero.words_heard == 500
    assert agg.hero.unique_words_met == 2
    # Weighted: (240 + 100) / 500 = 0.68
    assert agg.familiarity.share == pytest.approx(0.68)
    assert [o.language for o in agg.language_overviews] == ["zh", "en"]
    assert agg.language_overviews[0].familiar_share == pytest.approx(0.80)
    assert agg.language_overviews[1].familiar_share == pytest.approx(0.50)
    assert agg.highlights.ready_to_graduate == ()
    assert agg.highlights.first_time == ()


def test_retarget_exposure_span_matches_full_rebuild() -> None:
    from polyglotic_desktop.ui_next.views.exposure import retarget_exposure_span

    listening = [
        StoredListening(TODAY - timedelta(days=20), "video", 3600.0),
        StoredListening(TODAY - timedelta(days=3), "stream", 1800.0),
        StoredListening(TODAY, "podcast", 900.0),
    ]
    coverage = [
        StoredCoverage(TODAY - timedelta(days=20), known=50, deck=50, new=100),
        StoredCoverage(TODAY - timedelta(days=3), known=120, deck=30, new=50),
        StoredCoverage(TODAY, known=80, deck=20, new=0),
    ]
    words = [
        ExposureWordInput(
            "w1",
            "电脑",
            "computer",
            heard=12,
            first_heard=TODAY - timedelta(days=20),
            frequency_rank=200,
        ),
        ExposureWordInput(
            "w2",
            "游戏",
            "game",
            heard=1,
            first_heard=TODAY,
            today_count=1,
            frequency_rank=1500,
        ),
    ]
    month = build_exposure_view(
        "zh",
        TODAY,
        span=ExposureRange.MONTH,
        listening=listening,
        coverage=coverage,
        words=words,
        recent_topics=("tech",),
    )
    for target in (ExposureRange.WEEK, ExposureRange.ALL, ExposureRange.MONTH):
        fast = retarget_exposure_span(
            month, span=target, listening=listening, coverage=coverage
        )
        full = build_exposure_view(
            "zh",
            TODAY,
            span=target,
            listening=listening,
            coverage=coverage,
            words=words,
            recent_topics=("tech",),
        )
        assert fast == full
