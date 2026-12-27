"""Pure-Python view models for the Language Exposure Tracker (Progress and Home).

Aggregates local exposure, listening, coverage, and frequency data already kept
on this PC. No Qt, no SQLite, and no app names: source categories are mapped to
broad labels and any unrecognized category collapses to ``other``.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date, timedelta
from enum import StrEnum

from polyglotic_desktop.core.learning.coverage import MIN_TOKENS
from polyglotic_desktop.core.shared import WordStatus
from polyglotic_desktop.ports.learning import StoredCoverage, StoredListening
from polyglotic_desktop.ui_next.views.exposure_heatmap import (
    HEATMAP_DAYS,
    ActivityHeatmap,
    build_heatmap,
)

EXPOSURE_MILESTONE_HOURS: tuple[int, ...] = (10, 50, 100, 250, 500, 1000)
"""Cumulative listening-hour milestones shown on the progress bar."""

COMMON_WORD_BANDS: tuple[int, ...] = (500, 1000, 3000, 5000, 10000)
"""Cumulative top-N frequency bands retained for compatibility."""

DEPTH_BAND_SPECS: tuple[tuple[str, int | None], ...] = (
    ("core_500", 500),
    ("everyday_2k", 2000),
    ("media_5k", 5000),
    ("beyond_5k", None),
)
"""Named vocabulary-depth bands shown in Progress Deeper details."""

DIET_CATEGORIES: tuple[str, ...] = ("video", "streams", "audio", "other")
"""Broad immersion-diet buckets; unrecognized categories map to ``other``."""

OTHER_DIET_THRESHOLD = 0.85
"""When generic 'other' reaches this share, show listening summary stats instead."""

RISING_THRESHOLDS: tuple[int, ...] = (5, 10)
"""Exposure-count crossings highlighted in the rising words list."""

GRADUATE_THRESHOLD = 10
"""Minimum exposure count for non-known words in 'Ready to graduate?'."""

BROAD_CATEGORIES: frozenset[str] = frozenset(
    {
        "video",
        "stream",
        "podcast",
        "game",
        "call",
        "music",
        "browser",
        "microphone",
        "system",
        "other",
    }
)
"""Allowed local-only broad source categories; unknown names become ``other``."""

_TREND_WINDOW_DAYS = 14
_TREND_WINDOWS = 3
_MAX_RECENT_TOPICS = 5
MIN_DAILY_TREND_TOKENS = 20
_BASELINE_LOOKBACK_DAYS = 30
_BEST_RANK = {
    WordStatus.KNOWN: 3,
    WordStatus.IGNORED: 3,
    WordStatus.LEARNING: 2,
    WordStatus.NEW: 1,
}


class ExposureRange(StrEnum):
    """Selectable date window for the Exposure view."""

    WEEK = "7d"
    MONTH = "30d"
    ALL = "all"


def range_days(span: ExposureRange) -> int | None:
    """Return the window length in days (inclusive of today), or None for all time."""
    if span is ExposureRange.WEEK:
        return 7
    if span is ExposureRange.MONTH:
        return 30
    return None


def format_duration(seconds: float) -> str:
    """Format a listening duration in compact hours and minutes (e.g. ``4h 20m``)."""
    total_minutes = max(0, round(seconds / 60.0))
    hours, minutes = divmod(total_minutes, 60)
    if hours == 0:
        return f"{minutes}m"
    if minutes == 0:
        return f"{hours}h"
    return f"{hours}h {minutes}m"


def _broad_category(raw: str) -> str:
    cleaned = raw.strip().lower()
    return cleaned if cleaned in BROAD_CATEGORIES else "other"


def _diet_bucket(raw: str) -> str:
    cat = _broad_category(raw)
    if cat == "video":
        return "video"
    if cat == "stream":
        return "streams"
    if cat in ("podcast", "music", "call", "microphone"):
        return "audio"
    return "other"


@dataclass(frozen=True)
class ExposureWordInput:
    """Read-only per-entry exposure snapshot fed into the view aggregator."""

    entry_id: str
    headword: str
    meaning: str = ""
    heard: int = 0
    first_heard: date | None = None
    last_heard: date | None = None
    today_count: int = 0
    status: WordStatus = WordStatus.NEW
    frequency_rank: int | None = None
    saved: bool = False


@dataclass(frozen=True)
class MilestoneProgress:
    """Progress toward the next cumulative listening-hour milestone."""

    previous_hours: int
    target_hours: int | None
    elapsed_seconds: float
    remaining_seconds: float
    fraction: float


def milestone_for(total_seconds: float) -> MilestoneProgress:
    """Compute progress toward the next milestone in ``EXPOSURE_MILESTONE_HOURS``."""
    elapsed = max(0.0, total_seconds)
    hours = elapsed / 3600.0
    previous = 0
    for target in EXPOSURE_MILESTONE_HOURS:
        if hours < target:
            span = (target - previous) * 3600.0
            within = elapsed - previous * 3600.0
            return MilestoneProgress(
                previous_hours=previous,
                target_hours=target,
                elapsed_seconds=elapsed,
                remaining_seconds=max(0.0, target * 3600.0 - elapsed),
                fraction=max(0.0, min(1.0, within / span)),
            )
        previous = target
    return MilestoneProgress(
        previous_hours=previous,
        target_hours=None,
        elapsed_seconds=elapsed,
        remaining_seconds=0.0,
        fraction=1.0,
    )


@dataclass(frozen=True)
class ExposureHero:
    """Top summary metrics for the Progress Exposure view."""

    input_seconds: float
    all_time_seconds: float
    milestone: MilestoneProgress
    words_heard: int
    words_today: int
    words_per_minute: int | None
    unique_words_met: int
    new_today: int
    marked_known: int


@dataclass(frozen=True)
class ExposureHighlightItem:
    """One row in 'Ready to graduate?', 'Fresh encounters today', or rising lists."""

    entry_id: str
    headword: str
    meaning: str
    heard: int
    crossed_threshold: int | None
    status: WordStatus
    saved: bool
    suggested_action: str
    language: str = ""


@dataclass(frozen=True)
class RisingExposures:
    """Actionable exposure highlights for today."""

    first_time_count: int
    first_time: tuple[ExposureHighlightItem, ...]
    rising: tuple[ExposureHighlightItem, ...]
    ready_to_graduate: tuple[ExposureHighlightItem, ...] = ()


@dataclass(frozen=True)
class FamiliaritySummary:
    """Comprehension breakdown: known, seen 3+x, new/rare, and delta vs baseline."""

    tokens: int
    familiar_tokens: int
    share: float | None
    known_share: float | None
    trend_shares: tuple[float, ...]
    seen_share: float | None = None
    new_share: float | None = None
    delta_vs_30d: float | None = None
    baseline_tokens: int = 0


@dataclass(frozen=True)
class TrendPoint:
    """One daily point in the comprehension & listening-minutes trend chart."""

    day: date
    seconds: float
    familiar_share: float | None
    tokens: int = 0


@dataclass(frozen=True)
class CumulativeFrequencyBand:
    """Cumulative exposure coverage across the top ``top_n`` frequency ranks."""

    top_n: int
    met: int
    known: int
    deck: int

    @property
    def share(self) -> float:
        return self.met / self.top_n if self.top_n > 0 else 0.0


@dataclass(frozen=True)
class DepthBand:
    """One vocabulary depth bucket (Core 500, Everyday 2K, Media 5K, Beyond 5K)."""

    key: str
    met: int
    total: int | None
    known: int = 0
    deck: int = 0

    @property
    def share(self) -> float:
        if self.total is None or self.total <= 0:
            return min(1.0, self.met / 2000.0) if self.met > 0 else 0.0
        return min(1.0, self.met / self.total)


@dataclass(frozen=True)
class CategoryShare:
    """Broad local-only listening category share for the selected range."""

    category: str
    seconds: float
    share: float


@dataclass(frozen=True)
class ListeningSummary:
    """Compact listening stats shown when source categories are mostly 'other'."""

    words_heard: int
    avg_daily_seconds: float
    active_days: int
    total_days: int
    best_day_seconds: float


def should_show_listening_summary(diet: Sequence[CategoryShare]) -> bool:
    """True when generic 'other' dominates the diet (no useful source split)."""
    if not diet:
        return False
    other_share = sum(item.share for item in diet if item.category == "other")
    return other_share >= OTHER_DIET_THRESHOLD


def listening_summary_for(view: ExposureView) -> ListeningSummary:
    """Derive active days, daily average, and best day in the current view range."""
    active_days = sum(1 for p in view.trend_points if p.seconds > 0)
    total_days = len(view.trend_points)
    avg_daily = view.hero.input_seconds / active_days if active_days > 0 else 0.0
    best_day = max((p.seconds for p in view.trend_points), default=0.0)
    return ListeningSummary(
        words_heard=view.hero.words_heard,
        avg_daily_seconds=avg_daily,
        active_days=active_days,
        total_days=total_days,
        best_day_seconds=best_day,
    )


@dataclass(frozen=True)
class LanguageOverview:
    """Compact summary card rendered for each language in 'All languages' mode."""

    language: str
    input_seconds: float
    words_heard: int
    unique_words_met: int
    familiar_share: float | None
    milestone: MilestoneProgress


@dataclass(frozen=True)
class HomeExposurePulse:
    """Compact exposure highlight card rendered at the top of Home."""

    language: str
    week_seconds: float
    words_heard_week: int
    new_words_week: int
    current_streak: int
    milestone: MilestoneProgress


@dataclass(frozen=True)
class ExposureView:
    """Complete immutable view model for the Progress Exposure view."""

    language: str
    today: date
    span: ExposureRange
    hero: ExposureHero
    heatmap: ActivityHeatmap
    highlights: RisingExposures
    familiarity: FamiliaritySummary
    frequency_bands: tuple[CumulativeFrequencyBand, ...]
    categories: tuple[CategoryShare, ...]
    recent_topics: tuple[str, ...]
    trend_points: tuple[TrendPoint, ...] = ()
    depth_bands: tuple[DepthBand, ...] = ()
    diet: tuple[CategoryShare, ...] = ()
    language_overviews: tuple[LanguageOverview, ...] = ()
    is_aggregate: bool = False


def _start_date(today: date, span: ExposureRange) -> date:
    days = range_days(span)
    return date.min if days is None else today - timedelta(days=days - 1)


def _daily_totals(
    listening: Sequence[StoredListening],
    coverage: Sequence[StoredCoverage],
    today: date,
) -> tuple[dict[date, float], dict[date, int], dict[date, StoredCoverage]]:
    seconds_by_day: dict[date, float] = {}
    words_by_day: dict[date, int] = {}
    cov_by_day: dict[date, StoredCoverage] = {}
    for row in listening:
        if row.day > today or row.seconds <= 0:
            continue
        seconds_by_day[row.day] = seconds_by_day.get(row.day, 0.0) + row.seconds
    raw_cov: dict[date, tuple[int, int, int]] = {}
    for cov in coverage:
        if cov.day > today:
            continue
        k, d, n = raw_cov.get(cov.day, (0, 0, 0))
        raw_cov[cov.day] = (k + cov.known, d + cov.deck, n + cov.new)
    for day, (k, d, n) in raw_cov.items():
        clamped = StoredCoverage(day, max(0, k), max(0, d), max(0, n))
        cov_by_day[day] = clamped
        words_by_day[day] = clamped.known + clamped.deck + clamped.new
    return seconds_by_day, words_by_day, cov_by_day


def _crossed_threshold(word: ExposureWordInput) -> int | None:
    if word.today_count <= 0:
        return None
    before = max(0, word.heard - word.today_count)
    for threshold in reversed(RISING_THRESHOLDS):
        if before < threshold <= word.heard:
            return threshold
    return None


def _highlight_item(
    word: ExposureWordInput,
    crossed: int | None,
    action: str,
) -> ExposureHighlightItem:
    return ExposureHighlightItem(
        entry_id=word.entry_id,
        headword=word.headword,
        meaning=word.meaning,
        heard=word.heard,
        crossed_threshold=crossed,
        status=word.status,
        saved=word.saved,
        suggested_action=action,
    )


def _rank_sort(word: ExposureWordInput) -> int:
    return word.frequency_rank if word.frequency_rank is not None else 1_000_000_000


def _build_highlights(
    words: Sequence[ExposureWordInput],
    today: date,
    limit: int,
) -> RisingExposures:
    first_time_today_count = 0
    fresh_recent: list[ExposureWordInput] = []
    fresh_all: list[ExposureWordInput] = []
    rising_all: list[tuple[int, ExposureWordInput]] = []
    graduate_all: list[ExposureWordInput] = []
    recent_cutoff = today - timedelta(days=6)
    for word in words:
        if word.heard <= 0:
            continue
        if word.first_heard == today:
            first_time_today_count += 1
        if word.status in (WordStatus.KNOWN, WordStatus.IGNORED):
            continue
        if word.first_heard is not None and word.first_heard <= today:
            fresh_all.append(word)
            if word.first_heard >= recent_cutoff:
                fresh_recent.append(word)
        if (crossed := _crossed_threshold(word)) is not None:
            rising_all.append((crossed, word))
        if word.heard >= GRADUATE_THRESHOLD:
            graduate_all.append(word)

    fresh_key = lambda w: (
        -(w.first_heard.toordinal() if w.first_heard is not None else 0),
        -(w.last_heard.toordinal() if w.last_heard is not None else 0),
        _rank_sort(w),
        w.headword,
        w.entry_id,
    )
    first_time_pool = fresh_recent if fresh_recent else fresh_all
    first_time_pool.sort(key=fresh_key)
    rising_all.sort(
        key=lambda pair: (-pair[0], -pair[1].heard, pair[1].headword, pair[1].entry_id)
    )
    graduate_all.sort(key=lambda w: (-w.heard, _rank_sort(w), w.headword, w.entry_id))
    cap = max(0, limit)
    return RisingExposures(
        first_time_count=first_time_today_count,
        first_time=tuple(
            _highlight_item(w, None, "saved" if w.saved else "save")
            for w in first_time_pool[:cap]
        ),
        rising=tuple(
            _highlight_item(
                w, threshold, "known" if (threshold >= 10 or w.saved) else "save"
            )
            for threshold, w in rising_all[:cap]
        ),
        ready_to_graduate=tuple(
            _highlight_item(w, GRADUATE_THRESHOLD, "known") for w in graduate_all[:cap]
        ),
    )


def _window_familiarity(
    cov_by_day: Mapping[date, StoredCoverage], start: date, end: date
) -> tuple[int, int, int, int]:
    known = deck = new = 0
    for day, cov in cov_by_day.items():
        if start <= day <= end:
            known += cov.known
            deck += cov.deck
            new += cov.new
    return known, deck, new, known + deck + new


def _build_familiarity(
    cov_by_day: dict[date, StoredCoverage],
    start: date,
    today: date,
) -> FamiliaritySummary:
    known, deck, _new, tokens = _window_familiarity(cov_by_day, start, today)
    familiar = known + deck
    if tokens >= MIN_TOKENS:
        share_val = familiar / tokens
        share: float | None = share_val
        known_share: float | None = known / tokens
        seen_share: float | None = deck / tokens
        new_share: float | None = max(0.0, 1.0 - share_val)
    else:
        share = known_share = seen_share = new_share = None

    # Gentle delta vs the prior 30-day window (only when a real baseline exists).
    base_end = today - timedelta(days=_BASELINE_LOOKBACK_DAYS)
    base_start = base_end - timedelta(days=_BASELINE_LOOKBACK_DAYS - 1)
    b_known, b_deck, _b_new, b_tokens = _window_familiarity(
        cov_by_day, base_start, base_end
    )
    if share is not None and b_tokens >= MIN_TOKENS:
        base_share = (b_known + b_deck) / b_tokens
        delta_vs_30d: float | None = share - base_share
    else:
        delta_vs_30d = None

    trend: list[float] = []
    for index in range(_TREND_WINDOWS - 1, -1, -1):
        end = today - timedelta(days=index * _TREND_WINDOW_DAYS)
        begin = end - timedelta(days=_TREND_WINDOW_DAYS - 1)
        w_known, w_deck, _w_new, w_total = _window_familiarity(cov_by_day, begin, end)
        if w_total >= MIN_TOKENS:
            trend.append((w_known + w_deck) / w_total)

    return FamiliaritySummary(
        tokens=tokens,
        familiar_tokens=familiar,
        share=share,
        known_share=known_share,
        trend_shares=tuple(trend),
        seen_share=seen_share,
        new_share=new_share,
        delta_vs_30d=delta_vs_30d,
        baseline_tokens=b_tokens,
    )


def _build_trend_points(
    seconds_by_day: Mapping[date, float],
    cov_by_day: Mapping[date, StoredCoverage],
    today: date,
    span: ExposureRange,
) -> tuple[TrendPoint, ...]:
    days = range_days(span)
    count = HEATMAP_DAYS if days is None else days
    first = today - timedelta(days=count - 1)
    points: list[TrendPoint] = []
    for offset in range(count):
        day = first + timedelta(days=offset)
        secs = seconds_by_day.get(day, 0.0)
        cov = cov_by_day.get(day)
        if cov is not None:
            tokens = cov.known + cov.deck + cov.new
            fam = (
                (cov.known + cov.deck) / tokens
                if tokens >= MIN_DAILY_TREND_TOKENS
                else None
            )
        else:
            tokens = 0
            fam = None
        points.append(
            TrendPoint(day=day, seconds=secs, familiar_share=fam, tokens=tokens)
        )
    return tuple(points)


def _rank_counts(best_by_rank: Mapping[int, int], cap: int) -> tuple[int, int, int]:
    met = known = deck = 0
    for rank, score in best_by_rank.items():
        if rank <= cap:
            met += 1
            if score == 3:
                known += 1
            elif score == 2:
                deck += 1
    return met, known, deck


def _best_status_by_rank(
    words: Sequence[ExposureWordInput], max_rank: int | None = None
) -> dict[int, int]:
    best: dict[int, int] = {}
    for word in words:
        rank = word.frequency_rank
        if word.heard <= 0 or rank is None or rank < 1:
            continue
        if max_rank is not None and rank > max_rank:
            continue
        score = _BEST_RANK[word.status]
        if score > best.get(rank, 0):
            best[rank] = score
    return best


def _build_frequency_bands(
    words: Sequence[ExposureWordInput],
) -> tuple[CumulativeFrequencyBand, ...]:
    """Deduplicate written forms by ``frequency_rank`` using each rank's best status."""
    best = _best_status_by_rank(words, COMMON_WORD_BANDS[-1])
    return tuple(
        CumulativeFrequencyBand(top_n, *_rank_counts(best, top_n))
        for top_n in COMMON_WORD_BANDS
    )


def _build_depth_bands(words: Sequence[ExposureWordInput]) -> tuple[DepthBand, ...]:
    """Build Core 500, Everyday 2K, Media 5K, and Beyond 5K vocabulary depth bands."""
    all_ranks = _best_status_by_rank(words)
    beyond = {r: s for r, s in all_ranks.items() if r > 5000}
    bands: list[DepthBand] = []
    for key, cap in DEPTH_BAND_SPECS:
        if cap is not None:
            met, known, deck = _rank_counts(all_ranks, cap)
            bands.append(DepthBand(key=key, met=met, total=cap, known=known, deck=deck))
        else:
            known = sum(1 for s in beyond.values() if s == 3)
            deck = sum(1 for s in beyond.values() if s == 2)
            bands.append(
                DepthBand(key=key, met=len(beyond), total=None, known=known, deck=deck)
            )
    return tuple(bands)


def _bucket_shares(
    listening: Sequence[StoredListening],
    start: date,
    today: date,
    bucket_fn: Callable[[str], str],
) -> tuple[CategoryShare, ...]:
    totals: dict[str, float] = {}
    for row in listening:
        if start <= row.day <= today and row.seconds > 0:
            key = bucket_fn(row.category)
            totals[key] = totals.get(key, 0.0) + row.seconds
    grand = sum(totals.values())
    if grand <= 0:
        return ()
    return tuple(
        CategoryShare(category=cat, seconds=secs, share=secs / grand)
        for cat, secs in sorted(totals.items(), key=lambda pair: (-pair[1], pair[0]))
    )


def _range_metrics(
    seconds_by_day: Mapping[date, float],
    words_by_day: Mapping[date, int],
    start: date,
    today: date,
) -> tuple[float, int, int | None]:
    input_seconds = sum(
        secs for day, secs in seconds_by_day.items() if start <= day <= today
    )
    words_heard = sum(
        count for day, count in words_by_day.items() if start <= day <= today
    )
    wpm = (
        round(words_heard / (input_seconds / 60.0))
        if input_seconds >= 60.0 and words_heard > 0
        else None
    )
    return input_seconds, words_heard, wpm


def clean_topics(recent_topics: Sequence[str]) -> tuple[str, ...]:
    seen: set[str] = set()
    kept: list[str] = []
    for raw in recent_topics:
        topic = raw.strip()
        if topic and topic not in seen:
            seen.add(topic)
            kept.append(topic)
            if len(kept) >= _MAX_RECENT_TOPICS:
                break
    return tuple(kept)


def build_home_exposure_pulse(
    language: str,
    today: date,
    *,
    listening: Sequence[StoredListening] = (),
    coverage: Sequence[StoredCoverage] = (),
    words: Sequence[ExposureWordInput] = (),
) -> HomeExposurePulse:
    """Build the compact 7-day exposure summary card for Home."""
    seconds_by_day, words_by_day, _ = _daily_totals(listening, coverage, today)
    week_start = _start_date(today, ExposureRange.WEEK)
    week_seconds, words_heard_week, _ = _range_metrics(
        seconds_by_day, words_by_day, week_start, today
    )
    all_time_seconds = sum(seconds_by_day.values())
    new_words_week = sum(
        1
        for word in words
        if word.heard > 0
        and word.first_heard is not None
        and week_start <= word.first_heard <= today
    )
    heatmap = build_heatmap(seconds_by_day, words_by_day, today)
    return HomeExposurePulse(
        language=language,
        week_seconds=week_seconds,
        words_heard_week=words_heard_week,
        new_words_week=new_words_week,
        current_streak=heatmap.current_streak,
        milestone=milestone_for(all_time_seconds),
    )


def build_exposure_view(
    language: str,
    today: date,
    *,
    span: ExposureRange = ExposureRange.MONTH,
    listening: Sequence[StoredListening] = (),
    coverage: Sequence[StoredCoverage] = (),
    words: Sequence[ExposureWordInput] = (),
    recent_topics: Sequence[str] = (),
    highlight_limit: int = 8,
) -> ExposureView:
    """Build the complete immutable view model for the Progress Exposure view."""
    start = _start_date(today, span)
    seconds_by_day, words_by_day, cov_by_day = _daily_totals(listening, coverage, today)
    all_time_seconds = sum(seconds_by_day.values())
    input_seconds, words_heard, wpm = _range_metrics(
        seconds_by_day, words_by_day, start, today
    )
    words_today = words_by_day.get(today, 0)
    unique_met = sum(1 for word in words if word.heard > 0)
    new_today = sum(1 for word in words if word.heard > 0 and word.first_heard == today)
    marked_known = sum(1 for word in words if word.status is WordStatus.KNOWN)

    hero = ExposureHero(
        input_seconds=input_seconds,
        all_time_seconds=all_time_seconds,
        milestone=milestone_for(all_time_seconds),
        words_heard=words_heard,
        words_today=words_today,
        words_per_minute=wpm,
        unique_words_met=unique_met,
        new_today=new_today,
        marked_known=marked_known,
    )
    return ExposureView(
        language=language,
        today=today,
        span=span,
        hero=hero,
        heatmap=build_heatmap(seconds_by_day, words_by_day, today),
        highlights=_build_highlights(words, today, highlight_limit),
        familiarity=_build_familiarity(cov_by_day, start, today),
        frequency_bands=_build_frequency_bands(words),
        categories=_bucket_shares(listening, start, today, _broad_category),
        recent_topics=clean_topics(recent_topics),
        trend_points=_build_trend_points(seconds_by_day, cov_by_day, today, span),
        depth_bands=_build_depth_bands(words),
        diet=_bucket_shares(listening, start, today, _diet_bucket),
    )


def retarget_exposure_span(
    base: ExposureView,
    *,
    span: ExposureRange,
    listening: Sequence[StoredListening] = (),
    coverage: Sequence[StoredCoverage] = (),
) -> ExposureView:
    """Recompute only range-dependent fields of an existing ExposureView."""
    if base.span is span:
        return base
    today = base.today
    start = _start_date(today, span)
    seconds_by_day, words_by_day, cov_by_day = _daily_totals(listening, coverage, today)
    input_seconds, words_heard, wpm = _range_metrics(
        seconds_by_day, words_by_day, start, today
    )
    hero = replace(
        base.hero,
        input_seconds=input_seconds,
        words_heard=words_heard,
        words_per_minute=wpm,
    )
    return replace(
        base,
        span=span,
        hero=hero,
        familiarity=_build_familiarity(cov_by_day, start, today),
        categories=_bucket_shares(listening, start, today, _broad_category),
        trend_points=_build_trend_points(seconds_by_day, cov_by_day, today, span),
        diet=_bucket_shares(listening, start, today, _diet_bucket),
    )
