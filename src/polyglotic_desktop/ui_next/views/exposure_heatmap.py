"""Pure-Python 12-week daily listening heatmap aggregation."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta

HEATMAP_DAYS = 84
"""Twelve weeks of daily activity cells, ending on ``today`` inclusive."""

_HEATMAP_FLOOR_SECONDS = 1800.0  # 30 min floor so a short first day stays light.


@dataclass(frozen=True)
class HeatmapDay:
    """One daily cell in the 12-week activity heatmap."""

    day: date
    seconds: float
    words: int
    intensity: int


@dataclass(frozen=True)
class ActivityHeatmap:
    """Twelve-week daily heatmap plus gentle rhythm and best-day metrics."""

    days: tuple[HeatmapDay, ...]
    current_streak: int
    longest_streak: int
    best_day: date | None
    best_day_seconds: float
    active_last_7_days: int = 0


def build_heatmap(
    seconds_by_day: dict[date, float],
    words_by_day: dict[date, int],
    today: date,
) -> ActivityHeatmap:
    """Build an 84-day heatmap, momentum metrics, and best-day summary."""
    active_days = {
        day
        for day in set(seconds_by_day) | set(words_by_day)
        if seconds_by_day.get(day, 0.0) > 0 or words_by_day.get(day, 0) > 0
    }
    first = today - timedelta(days=HEATMAP_DAYS - 1)
    window_days = [first + timedelta(days=offset) for offset in range(HEATMAP_DAYS)]
    peak = max((seconds_by_day.get(day, 0.0) for day in window_days), default=0.0)
    scale = max(peak, _HEATMAP_FLOOR_SECONDS)
    cells: list[HeatmapDay] = []
    for day in window_days:
        secs = seconds_by_day.get(day, 0.0)
        words = words_by_day.get(day, 0)
        if secs <= 0 and words <= 0:
            intensity = 0
        elif secs <= 0:
            intensity = 1
        else:
            ratio = secs / scale
            intensity = (
                1
                if ratio <= 0.25
                else 2
                if ratio <= 0.50
                else 3
                if ratio <= 0.75
                else 4
            )
        cells.append(
            HeatmapDay(day=day, seconds=secs, words=words, intensity=intensity)
        )

    anchor = (
        today
        if today in active_days
        else today - timedelta(days=1)
        if (today - timedelta(days=1)) in active_days
        else None
    )
    current = 0
    while anchor is not None and anchor in active_days:
        current += 1
        anchor -= timedelta(days=1)

    longest = run = 0
    previous_day: date | None = None
    for day in sorted(active_days):
        run = (
            run + 1
            if previous_day is not None and (day - previous_day).days == 1
            else 1
        )
        longest = max(longest, run)
        previous_day = day

    best_day: date | None = None
    best_seconds = 0.0
    for day, secs in seconds_by_day.items():
        if secs > best_seconds or (
            secs == best_seconds and secs > 0 and (best_day is None or day < best_day)
        ):
            best_day, best_seconds = day, secs

    week_start = today - timedelta(days=6)
    active_7 = sum(1 for day in active_days if week_start <= day <= today)
    return ActivityHeatmap(
        days=tuple(cells),
        current_streak=current,
        longest_streak=longest,
        best_day=best_day,
        best_day_seconds=best_seconds,
        active_last_7_days=active_7,
    )
