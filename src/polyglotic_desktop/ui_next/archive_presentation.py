"""Display the word links and known reading languages in a kept caption."""

from __future__ import annotations

import json
from collections.abc import Iterator, Sequence
from datetime import UTC, datetime
from functools import lru_cache

from PySide6.QtCore import QDateTime, QLocale, Qt, QTimeZone
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QApplication

from polyglotic_desktop.app.transcript_player import TimedLine, WordSpan, current_word
from polyglotic_desktop.core.learning.levels import LinkChoice
from polyglotic_desktop.core.listening.caption_model import Words
from polyglotic_desktop.core.listening.captions import Language
from polyglotic_desktop.core.listening.display import (
    CaptionRow,
    LinkDetail,
    LinkedWords,
    RowKind,
    WordLinks,
)
from polyglotic_desktop.core.listening.sources import SourceId
from polyglotic_desktop.ports.history import SessionHeader, SessionLine
from polyglotic_desktop.ui_next import reading_lines
from polyglotic_desktop.ui_next.caption_layout import CaptionLayout, Ink
from polyglotic_desktop.ui_next.caption_marks import CaptionMarks, Panel
from polyglotic_desktop.ui_next.heard_card import duration
from polyglotic_desktop.ui_next.languages import language_name
from polyglotic_desktop.ui_next.line_actions import edited_mark
from polyglotic_desktop.ui_next.os_words import pc_or_mac
from polyglotic_desktop.ui_next.transcript_window import TranscriptColors, _style_for
from polyglotic_desktop.ui_next.views.caption_window import CaptionLook
from polyglotic_desktop.ui_next.views.captions import Line
from polyglotic_desktop.ui_next.views.history_tiles import archive_source_name
from polyglotic_desktop.ui_next.views.lookup import Learner
from polyglotic_desktop.ui_next.views.sentence_links import json_link_spans


def _on_clock(at: str, zone: QTimeZone) -> QDateTime:
    moment = datetime.fromisoformat(at).astimezone(UTC)
    return QDateTime.fromSecsSinceEpoch(int(moment.timestamp()), zone)


def display_source_name(source: str, *, app_category: str = "") -> str:
    """Human-readable, translated speaker/source label: never raw 'system'."""
    clean = source.strip()
    lower = clean.casefold()
    if lower in ("mic", "microphone") or (not clean and app_category == "microphone"):
        return QApplication.translate("DesktopApp", "You")
    if lower == "system" or (not clean and app_category == "system"):
        return pc_or_mac(
            QApplication.translate("SessionPage", "PC audio"),
            QApplication.translate("SessionPage", "Mac audio"),
        )
    if lower == "everything_else":
        return QApplication.translate("DesktopApp", "Everything else")
    return archive_source_name(clean)


def session_header_parts(
    header: SessionHeader,
    zone: QTimeZone,
    *,
    sources: Sequence[tuple[str, str]] = (),
) -> tuple[str, str, str, tuple[tuple[str, str], ...], str]:
    """Return ``(day, time_range, length, [(category, name), ...], languages)``."""
    locale = QLocale()
    started = _on_clock(header.started_at, zone)
    day = locale.toString(started.date(), QLocale.FormatType.LongFormat)
    start_time = locale.toString(started.time(), QLocale.FormatType.ShortFormat)
    ended = _on_clock(header.ended_at, zone) if header.ended_at else None
    end_time = (
        locale.toString(ended.time(), QLocale.FormatType.ShortFormat)
        if ended is not None and ended > started
        else ""
    )
    time_range = (
        f"{start_time}-{end_time}"
        if end_time and end_time != start_time
        else start_time
    )
    minutes = header.duration_minutes
    if not minutes and ended is not None and ended >= started:
        minutes = max(1, round(started.secsTo(ended) / 60))
    length = duration(minutes * 60) if minutes > 0 else ""
    spoken = ", ".join(
        language_name(code)
        for raw in header.languages.split(",")
        if (code := raw.strip())
    )
    if sources:
        resolved = tuple(
            (cat, display_source_name(name, app_category=cat))
            for cat, name in sources
            if name.strip()
        )
    else:
        raw_parts = [p.strip() for p in header.source_id.split(" · ") if p.strip()]
        resolved = tuple(
            (
                "microphone"
                if p.casefold() in ("mic", "microphone", "you")
                or (len(raw_parts) == 1 and header.app_category == "microphone")
                else header.app_category
                if len(raw_parts) == 1
                else "",
                display_source_name(
                    p, app_category=header.app_category if len(raw_parts) == 1 else ""
                ),
            )
            for p in raw_parts
        )
    return day, time_range, length, resolved, spoken


def session_header_summary(
    header: SessionHeader,
    zone: QTimeZone,
    *,
    sources: Sequence[tuple[str, str]] = (),
) -> str:
    """The session header meta line: date · time span · duration · sources · languages."""
    day, time_range, length, resolved, spoken = session_header_parts(
        header, zone, sources=sources
    )
    source_text = " · ".join(dict.fromkeys(name for _, name in resolved))
    return " · ".join(filter(None, (day, time_range, length, source_text, spoken)))


def archive_line_text(row: SessionLine, prefix: str, *, as_heard: bool = False) -> str:
    """The list text for selection, accessibility and rows without rich layout."""
    fixed = row.edited_original or row.edited
    shown = row.original if as_heard else fixed or row.original
    mark = f" · {edited_mark()}" if row.has_edit else ""
    translation = row.translation if as_heard else row.corrected_translation
    return f"{prefix}{shown}{mark}\n        {translation}"


def _span(value: object, limit: int) -> tuple[int, int] | None:
    if isinstance(value, list) and len(value) == 2:
        start, end = value
        if type(start) is int and type(end) is int and 0 <= start < end <= limit:
            return start, end
    return None


def _entries(raw: str) -> Iterator[tuple[int, dict[str, object]]]:
    try:
        entries = json.loads(raw)
    except (TypeError, ValueError, RecursionError):
        return
    if isinstance(entries, list):
        for index, entry in enumerate(entries):
            if isinstance(entry, dict):
                yield index, entry


def _timed_line(row: SessionLine) -> TimedLine | None:
    if (
        row.has_edit
        or row.start_ms is None
        or row.end_ms is None
        or row.start_ms >= row.end_ms
    ):
        return None
    words: list[WordSpan] = []
    for _, entry in _entries(row.words_json):
        span = _span(entry.get("original"), len(row.original))
        start, end = entry.get("start_ms"), entry.get("end_ms")
        if span and type(start) is int and type(end) is int and start < end:
            words.append(WordSpan(span, start, end))
    if not words:
        return None
    words.sort(key=lambda word: word.start_ms)
    return TimedLine((0, len(row.original)), row.start_ms, row.end_ms, tuple(words))


def _links(
    row: SessionLine, detail: LinkDetail
) -> tuple[tuple[LinkedWords, ...], tuple[LinkedWords, ...]]:
    return json_link_spans(row.original, row.translation, row.links_json, detail)


class ArchivePresentation:
    def __init__(
        self,
        look: CaptionLook,
        learner: Learner | None,
        colors: TranscriptColors,
        *,
        timed_playback: bool = False,
    ) -> None:
        self.detail = look.link_detail
        self.timed_playback = timed_playback
        self.timed_line = lru_cache(maxsize=160)(_timed_line)
        self._link_playback = (
            look.word_links is not WordLinks.OFF
            and look.word_link_coverage is not LinkChoice.OFF
        )
        self.links = look.word_links in (WordLinks.COLOURS, WordLinks.ARROWS) and (
            look.word_link_coverage is not LinkChoice.OFF
        )
        self.read_languages = look.reading_lines if learner is not None else ()
        readings = (
            reading_lines.source_of(
                learner, look.reading_past, look.respelling_past, look.japanese_reading
            )
            if learner is not None and self.read_languages
            else None
        )
        self.layout = CaptionLayout(
            _style_for(look),
            lines_kept=120,
            readings=readings,
        )
        self.marks = CaptionMarks(learner)
        self.marks.set_look(
            look.word_links,
            Panel(colors.background, colors.text, colors.translation),
            coverage=look.word_link_coverage,
        )
        self.ink = Ink(
            QColor(colors.text),
            QColor(colors.translation),
            QColor(colors.faint),
            panel=colors.background,
            said_in_link_colours=look.said_in_link_colours,
            translation_in_link_colours=look.translation_in_link_colours,
        )
        self.line = lru_cache(maxsize=160)(self._line)

    def _line(self, row: SessionLine, clock: str, as_heard: bool) -> Line | None:
        if not as_heard and row.has_edit:
            return None
        timed = self.timed_playback and self.timed_line(row) is not None
        original, translation = (
            _links(row, self.detail)
            if self.links or (timed and self._link_playback)
            else ((), ())
        )
        language = Language(row.spoken_language) if row.spoken_language else None
        if (
            not original
            and not timed
            and reading_lines.language_of(language) not in self.read_languages
        ):
            return None
        rows = [CaptionRow(row.original, RowKind.ORIGINAL, language, 0, True, original)]
        if row.translation:
            rows.append(
                CaptionRow(
                    row.translation, RowKind.TRANSLATION, None, 0, False, translation
                )
            )
        return Line(
            row.number,
            SourceId(row.source_id),
            row.by_you,
            tuple(rows),
            False,
            False,
            datetime.fromisoformat(row.at),
            label=clock,
            heard=(language,) if language is not None else (),
        )

    def playing_span(self, row: SessionLine, position: int) -> tuple[int, int] | None:
        timed = self.timed_line(row)
        if timed is None:
            return None
        match = current_word((timed,), position)
        return match.span if match is not None else None

    def playing_words(self, line: Line, span: tuple[int, int]) -> list[Words]:
        heard = Words(RowKind.ORIGINAL, 0, *span)
        if len(line.rows) < 2 or not line.rows[0].links:
            return [heard]
        hidden = self.marks.hidden_links(line)
        matched = {
            link.link
            for link in line.rows[0].links
            if link.start < heard.end
            and heard.start < link.end
            and (0, link.link) not in hidden
        }
        return [
            heard,
            *(
                Words(RowKind.TRANSLATION, 0, link.start, link.end)
                for link in line.rows[1].links
                if link.link in matched
            ),
        ]


PLAYING_LINE_ROLE = Qt.ItemDataRole.UserRole + 2
EDITED_COPY_ROLE = Qt.ItemDataRole.UserRole + 3
PLAYING_WORD_ROLE = Qt.ItemDataRole.UserRole + 4
