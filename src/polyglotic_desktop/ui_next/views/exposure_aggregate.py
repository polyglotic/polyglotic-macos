"""Multi-language aggregation for the Progress 'All languages' exposure view."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date, timedelta

from polyglotic_desktop.core.learning.coverage import MIN_TOKENS
from polyglotic_desktop.ui_next.views.exposure import (
    MIN_DAILY_TREND_TOKENS,
    CategoryShare,
    ExposureHero,
    ExposureRange,
    ExposureView,
    FamiliaritySummary,
    LanguageOverview,
    RisingExposures,
    TrendPoint,
    build_exposure_view,
    clean_topics,
    milestone_for,
    range_days,
)
from polyglotic_desktop.ui_next.views.exposure_heatmap import (
    HEATMAP_DAYS,
    build_heatmap,
)


def _aggregate_shares(
    views: Sequence[ExposureView], field: str
) -> tuple[CategoryShare, ...]:
    totals: dict[str, float] = {}
    for view in views:
        for item in getattr(view, field):
            totals[item.category] = totals.get(item.category, 0.0) + item.seconds
    grand = sum(totals.values())
    if grand <= 0:
        return ()
    return tuple(
        CategoryShare(category=c, seconds=s, share=s / grand)
        for c, s in sorted(totals.items(), key=lambda p: (-p[1], p[0]))
    )


def _aggregate_hero(views: Sequence[ExposureView]) -> ExposureHero:
    input_seconds = sum(v.hero.input_seconds for v in views)
    all_time_seconds = sum(v.hero.all_time_seconds for v in views)
    words_heard = sum(v.hero.words_heard for v in views)
    wpm = (
        round(words_heard / (input_seconds / 60.0))
        if input_seconds >= 60.0 and words_heard > 0
        else None
    )
    return ExposureHero(
        input_seconds=input_seconds,
        all_time_seconds=all_time_seconds,
        milestone=milestone_for(all_time_seconds),
        words_heard=words_heard,
        words_today=sum(v.hero.words_today for v in views),
        words_per_minute=wpm,
        unique_words_met=sum(v.hero.unique_words_met for v in views),
        new_today=sum(v.hero.new_today for v in views),
        marked_known=sum(v.hero.marked_known for v in views),
    )


def _weighted_share(views: Sequence[ExposureView], field: str, total: int) -> float:
    return (
        sum(
            (getattr(v.familiarity, field) or 0.0) * v.familiarity.tokens
            for v in views
            if getattr(v.familiarity, field) is not None
        )
        / total
    )


def _aggregate_familiarity(views: Sequence[ExposureView]) -> FamiliaritySummary:
    total = sum(v.familiarity.tokens for v in views)
    familiar = sum(v.familiarity.familiar_tokens for v in views)
    if total >= MIN_TOKENS:
        fam = familiar / total
        shares: tuple[float | None, ...] = (
            fam,
            _weighted_share(views, "known_share", total),
            _weighted_share(views, "seen_share", total),
            max(0.0, 1.0 - fam),
        )
    else:
        shares = (None, None, None, None)
    deltas = [
        (v.familiarity.delta_vs_30d, v.familiarity.tokens)
        for v in views
        if v.familiarity.delta_vs_30d is not None and v.familiarity.tokens > 0
    ]
    weight = sum(w for _, w in deltas)
    return FamiliaritySummary(
        tokens=total,
        familiar_tokens=familiar,
        share=shares[0],
        known_share=shares[1],
        trend_shares=(),
        seen_share=shares[2],
        new_share=shares[3],
        delta_vs_30d=(sum(d * w for d, w in deltas) / weight if weight > 0 else None),
        baseline_tokens=sum(v.familiarity.baseline_tokens for v in views),
    )


def _aggregate_trend(
    views: Sequence[ExposureView], today: date, span: ExposureRange
) -> tuple[TrendPoint, ...]:
    secs: dict[date, float] = {}
    fam_num: dict[date, float] = {}
    fam_den: dict[date, int] = {}
    for view in views:
        for pt in view.trend_points:
            secs[pt.day] = secs.get(pt.day, 0.0) + pt.seconds
            if pt.familiar_share is not None and pt.tokens > 0:
                fam_num[pt.day] = (
                    fam_num.get(pt.day, 0.0) + pt.familiar_share * pt.tokens
                )
                fam_den[pt.day] = fam_den.get(pt.day, 0) + pt.tokens
    days = range_days(span)
    count = HEATMAP_DAYS if days is None else days
    first = today - timedelta(days=count - 1)
    return tuple(
        TrendPoint(
            day=(d := first + timedelta(days=offset)),
            seconds=secs.get(d, 0.0),
            familiar_share=(
                fam_num[d] / fam_den[d]
                if fam_den.get(d, 0) >= MIN_DAILY_TREND_TOKENS
                else None
            ),
            tokens=fam_den.get(d, 0),
        )
        for offset in range(count)
    )


def build_all_languages_view(
    views: Sequence[ExposureView],
    today: date,
    *,
    span: ExposureRange = ExposureRange.MONTH,
    recent_topics: Sequence[str] = (),
) -> ExposureView:
    """Aggregate multiple per-language ExposureViews for the 'All languages' view."""
    if not views:
        return build_exposure_view("all", today, span=span, recent_topics=recent_topics)
    seconds_by_day: dict[date, float] = {}
    words_by_day: dict[date, int] = {}
    for view in views:
        for cell in view.heatmap.days:
            if cell.seconds > 0:
                seconds_by_day[cell.day] = (
                    seconds_by_day.get(cell.day, 0.0) + cell.seconds
                )
            if cell.words > 0:
                words_by_day[cell.day] = words_by_day.get(cell.day, 0) + cell.words
    return ExposureView(
        language="all",
        today=today,
        span=span,
        hero=_aggregate_hero(views),
        heatmap=build_heatmap(seconds_by_day, words_by_day, today),
        highlights=RisingExposures(
            first_time_count=sum(v.highlights.first_time_count for v in views),
            first_time=(),
            rising=(),
            ready_to_graduate=(),
        ),
        familiarity=_aggregate_familiarity(views),
        frequency_bands=(),
        categories=_aggregate_shares(views, "categories"),
        recent_topics=clean_topics(recent_topics),
        trend_points=_aggregate_trend(views, today, span),
        depth_bands=(),
        diet=_aggregate_shares(views, "diet"),
        language_overviews=tuple(
            LanguageOverview(
                language=v.language,
                input_seconds=v.hero.input_seconds,
                words_heard=v.hero.words_heard,
                unique_words_met=v.hero.unique_words_met,
                familiar_share=v.familiarity.share,
                milestone=v.hero.milestone,
            )
            for v in views
        ),
        is_aggregate=True,
    )
