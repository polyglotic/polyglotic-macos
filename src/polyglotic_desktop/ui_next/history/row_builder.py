"""Display-row building, archive querying, and audio-mark helpers for HistoryPage."""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from typing import TYPE_CHECKING, cast

from PySide6.QtCore import QDate, QDateTime, QLocale, Qt, QTime, QTimeZone
from PySide6.QtWidgets import QApplication, QListWidget

from polyglotic_desktop.ui_next.archive_presentation import display_source_name
from polyglotic_desktop.ui_next.history.delegate import (
    AUDIO_ROLE,
    DayHeading,
    SessionRow,
)
from polyglotic_desktop.ui_next.history_groups import summarize
from polyglotic_desktop.ui_next.kit.languages import duration as format_duration
from polyglotic_desktop.ui_next.kit.languages import language_name
from polyglotic_desktop.ui_next.language_tags import spoken_tag_text
from polyglotic_desktop.ui_next.views.history_tiles import (
    collected_names_for,
    is_live_session,
)

if TYPE_CHECKING:
    from polyglotic_desktop.ports.history import SessionHeader, SessionIndex

type DisplayCacheKey = tuple[SessionHeader, bool, bool, tuple[str, ...], str, int, str]
type DisplayCacheEntry = tuple[str, str, SessionRow, str, str]


def _tr(text: str) -> str:
    return QApplication.translate("HistoryPage", text)


def _trn(text: str, n: int) -> str:
    return QApplication.translate("HistoryPage", text, None, n)


def formatted_size(size: int) -> str:
    units = ((1_000_000_000, "GB"), (1_000_000, "MB"), (1_000, "kB"))
    divisor, unit = next(((n, word) for n, word in units if size >= n), units[-1])
    value = size / divisor
    return f"{QLocale().toString(value, 'f', 1 if value < 10 else 0)} {unit}"


def language_tags(codes: str) -> tuple[tuple[str, str], ...]:
    return tuple(
        (c, spoken_tag_text(c) or language_name(c))
        for raw in codes.split(",")
        if (c := raw.strip())
    )


def key_word_chips(words: str) -> tuple[str, ...]:
    return tuple(w for raw in words.split(",") if (w := raw.strip()))


def day_heading(day: QDate, today: QDate, locale: QLocale | None = None) -> str:
    text = (locale or QLocale()).toString(day, QLocale.FormatType.LongFormat)
    if day == today:
        return _tr("Today · {date}").format(date=text)
    if day == today.addDays(-1):
        return _tr("Yesterday · {date}").format(date=text)
    return text


def on_clock(at: datetime, zone: QTimeZone) -> QDateTime:
    return QDateTime.fromSecsSinceEpoch(int(at.astimezone(UTC).timestamp()), zone)


def display_source(header: SessionHeader, source_name: Callable[[str], str]) -> str:
    name = source_name(header.source_id)
    return (
        display_source_name(header.source_id, app_category=header.app_category)
        if name == header.source_id
        else display_source_name(name)
    )


def read_headers(
    archive: SessionIndex,
    query: str,
    *,
    batch_size: int,
    before: tuple[str, str] | None,
    cached_recent: list[SessionHeader] | None,
    source_name: Callable[[str], str],
) -> tuple[list[SessionHeader], list[SessionHeader] | None, bool]:
    if before is None and cached_recent is not None:
        scanned = cached_recent
    else:
        scanned = archive.list_sessions(limit=batch_size, before=before)
        if before is None:
            cached_recent = scanned
    if not query:
        return scanned.copy(), cached_recent, len(scanned) == batch_size
    batch = archive.search_sessions(query, limit=batch_size, before=before)
    needle = query.casefold()
    by_id = {h.id: h for h in batch}
    for h in scanned:
        if h.id not in by_id:
            parts = (
                h.title,
                h.notes,
                h.key_words,
                h.source_id,
                display_source(h, source_name),
            )
            if needle in " ".join(p for p in parts if p).casefold():
                by_id[h.id] = h
    has_more = (
        len(by_id) > batch_size
        or len(batch) == batch_size
        or len(scanned) == batch_size
    )
    if len(by_id) != len(batch):
        batch = sorted(by_id.values(), key=lambda h: (h.started_at, h.id), reverse=True)
    return batch[:batch_size], cached_recent, has_more


def group_headers(
    archive: SessionIndex,
    loaded_headers: list[SessionHeader],
    overlaps: dict[str, tuple[str, ...]],
    members_map: dict[str, tuple[SessionHeader, ...]],
    caption_counts: dict[str, Counter[str]],
    source_name: Callable[[str], str],
) -> list[SessionHeader]:
    known = {h.id: h for h in loaded_headers}
    members_map.clear()
    groups: list[tuple[SessionHeader, ...]] = []
    for h in loaded_headers:
        if h.id in members_map:
            continue
        ids = overlaps.get(h.id, (h.id,))
        members = tuple(
            m
            for sid in ids
            if (m := known.get(sid) or archive.get_session(sid)) is not None
        )
        groups.append(members)
        members_map.update(dict.fromkeys((m.id for m in members), members))
    missing = tuple(k for k in members_map if k not in caption_counts)
    if missing:
        caption_counts.update((sid, Counter()) for sid in missing)
        for sid, code, count in archive.caption_language_counts(missing):
            caption_counts[sid][code] = count
    summaries = [
        summarize(
            members,
            {m.id: display_source(m, source_name) for m in members},
            caption_counts,
        )
        for members in groups
    ]
    return sorted(summaries, key=lambda h: (h.started_at, h.id), reverse=True)


def visible_session_ids(
    listing: QListWidget, members_map: dict[str, tuple[SessionHeader, ...]]
) -> tuple[str, ...]:
    viewport = listing.viewport().rect()
    first = listing.indexAt(viewport.topLeft()).row()
    sessions: list[str] = []
    for row in range(max(0, first), listing.count()):
        item = listing.item(row)
        if listing.visualItemRect(item).top() > viewport.bottom():
            break
        if sid := item.data(Qt.ItemDataRole.UserRole):
            sessions.extend(m.id for m in members_map[sid])
    return tuple(sessions)


def recorded_audio_label() -> str:
    """Localized badge label for sessions with recorded audio."""
    return _tr("Recorded audio")


def apply_audio_marks(
    listing: QListWidget,
    rows_by_id: dict[str, int],
    members_map: dict[str, tuple[SessionHeader, ...]],
    marked: set[str],
    active: set[str],
    recorded: set[str],
) -> None:
    for session in active | recorded | marked:
        if (row := rows_by_id.get(session)) is None:
            continue
        item = listing.item(row)
        ids = {h.id for h in members_map[session]}
        label = (
            _tr("Recording")
            if ids & active
            else _tr("Recorded audio")
            if ids & recorded
            else ""
        )
        if label != (previous := item.data(AUDIO_ROLE) or ""):
            item.setData(AUDIO_ROLE, label)
            text = item.text().removesuffix(" · " + previous if previous else "")
            item.setText(text + " · " + label if label else text)


def build_history_rows(
    headers: list[SessionHeader],
    members_by_id: Mapping[str, tuple[SessionHeader, ...]],
    session_collections: Mapping[str, tuple[str, ...]],
    cache: dict[DisplayCacheKey, DisplayCacheEntry],
    *,
    now: datetime,
    zone: QTimeZone,
    only_saved: bool,
    show_pin: bool,
    is_live: Callable[[str], bool] | None,
) -> tuple[
    list[tuple[str, str | None, DayHeading | SessionRow]], dict[str, str], QDate
]:
    locale = QLocale()
    time_cache: dict[tuple[int, int], str] = {}
    day_cache: dict[int, tuple[str, str]] = {}
    duration_cache: dict[int, str] = {}
    language_cache: dict[str, tuple[tuple[str, str], ...]] = {}
    key_words_cache: dict[str, tuple[str, ...]] = {}
    today = on_clock(now, zone).date()
    ctx = (
        locale.name(),
        today.toJulianDay(),
        cast(bytes, zone.id().data()).decode("ascii", errors="replace"),
    )

    def short_time(at: QDateTime) -> str:
        key = (at.time().hour(), at.time().minute())
        if key not in time_cache:
            time_cache[key] = locale.toString(
                QTime(*key), QLocale.FormatType.ShortFormat
            )
        return time_cache[key]

    rows: list[tuple[str, str | None, DayHeading | SessionRow]] = []
    titles: dict[str, str] = {}
    prev_day = ""
    for header in headers:
        if only_saved and not (header.saved_count or header.new_word_count):
            continue
        members = members_by_id.get(header.id, (header,))
        live = any(is_live_session(m, is_live) for m in members)
        pinned = bool(header.keep and show_pin)
        collections = collected_names_for(
            tuple(m.id for m in members), session_collections
        )
        key = (header, live, pinned, collections, *ctx)
        if (entry := cache.get(key)) is None:
            entry = _build_entry(
                header,
                live=live,
                pinned=pinned,
                collections=collections,
                today=today,
                locale=locale,
                zone=zone,
                short_time=short_time,
                day_cache=day_cache,
                duration_cache=duration_cache,
                language_cache=language_cache,
                key_words_cache=key_words_cache,
            )
            if len(cache) >= 4096:
                cache.clear()
            cache[key] = entry
        day, heading, row_data, row_text, title = entry
        if day != prev_day:
            rows.append((heading, None, DayHeading(heading, first=not rows)))
            prev_day = day
        rows.append((row_text, header.id, row_data))
        titles[header.id] = title
    return rows, titles, today


def _build_entry(
    header: SessionHeader,
    *,
    live: bool,
    pinned: bool,
    collections: tuple[str, ...],
    today: QDate,
    locale: QLocale,
    zone: QTimeZone,
    short_time: Callable[[QDateTime], str],
    day_cache: dict[int, tuple[str, str]],
    duration_cache: dict[int, str],
    language_cache: dict[str, tuple[tuple[str, str], ...]],
    key_words_cache: dict[str, tuple[str, ...]],
) -> DisplayCacheEntry:
    started_dt = datetime.fromisoformat(header.started_at)
    local_started = on_clock(started_dt, zone)
    local_day = local_started.date()
    julian = local_day.toJulianDay()
    if julian not in day_cache:
        day_cache[julian] = (
            local_day.toString(Qt.DateFormat.ISODate),
            day_heading(local_day, today, locale),
        )
    day, heading = day_cache[julian]
    start_text = short_time(local_started)
    if live:
        time_range, length = start_text, _tr("Live now")
    elif header.ended_at is None:
        time_range, length = start_text, ""
    else:
        ended_dt = datetime.fromisoformat(header.ended_at)
        local_ended = on_clock(ended_dt, zone)
        end_text = short_time(local_ended)
        time_range = (
            f"{start_text}-{end_text}"
            if local_ended.date() != local_day or end_text != start_text
            else start_text
        )
        minutes = header.duration_minutes or (
            max(1, round(s / 60))
            if (s := (ended_dt - started_dt).total_seconds()) > 0
            else 0
        )
        if minutes and minutes not in duration_cache:
            duration_cache[minutes] = format_duration(minutes * 60)
        length = duration_cache[minutes] if minutes else ""
    if header.languages not in language_cache:
        language_cache[header.languages] = language_tags(header.languages)
    if header.key_words not in key_words_cache:
        key_words_cache[header.key_words] = key_word_chips(header.key_words)
    tags, key_words = (
        language_cache[header.languages],
        key_words_cache[header.key_words],
    )
    title, note = header.title or _tr("Untitled"), header.notes.strip()
    counts = tuple(
        p
        for p in (
            _trn("%n saved", header.saved_count) if header.saved_count else "",
            #: Words saved during the session. Each grouped session counts separately.
            _trn("%n saved word(s)", header.new_word_count)
            if header.new_word_count
            else "",
        )
        if p
    )
    row_data = SessionRow(
        time_range,
        title,
        live,
        length,
        header.source_id,
        tags,
        counts,
        note,
        key_words,
        pinned,
        collections,
    )
    row_text = " · ".join(
        filter(
            None,
            (
                time_range,
                title,
                length,
                header.source_id,
                ", ".join(n for _, n in tags),
                *counts,
                _tr("Kept") if pinned else "",
                _tr("Pinned") if collections else "",
                note,
                ", ".join(key_words),
            ),
        )
    )
    return day, heading, row_data, row_text, title
