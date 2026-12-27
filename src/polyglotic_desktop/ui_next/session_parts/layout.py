"""Responsive review panel, formatting, and source helpers for SessionPage."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import datetime
from functools import partial
from typing import TYPE_CHECKING

from PySide6.QtCore import QSignalBlocker, QTimer, QTimeZone
from PySide6.QtWidgets import QApplication, QListWidget

from polyglotic_desktop.ui_next.archive_presentation import (
    display_source_name,
    session_header_parts,
    session_header_summary,
)
from polyglotic_desktop.ui_next.kit import style
from polyglotic_desktop.ui_next.kit.glyphs import Glyph
from polyglotic_desktop.ui_next.session_parts.header import SessionClock
from polyglotic_desktop.ui_next.session_review_panel import REVIEW_COLUMN_MIN_WIDTH
from polyglotic_desktop.ui_next.session_words import (
    SessionWordRow,
    fill_partitioned_session_words,
)
from polyglotic_desktop.ui_next.views.history_tiles import SESSION_OPEN_WIDTH

if TYPE_CHECKING:
    from PySide6.QtWidgets import QWidget

    from polyglotic_desktop.core.learning.saved_words import SavedWord
    from polyglotic_desktop.core.learning.vocabulary import (
        Vocabulary,
        VocabularyChanged,
    )
    from polyglotic_desktop.core.shared import LearningEvent
    from polyglotic_desktop.ports.history import SessionHeader
    from polyglotic_desktop.ui_next.session_page import SessionPage


def _tr(text: str) -> str:
    return QApplication.translate("SessionPage", text)


def two_line(original: str, translation: str) -> str:
    """Join original and optional translation into a two-line display string."""
    return f"{original}\n{translation}" if translation else original


class SessionLayout:
    """Owns responsive review layout, word lists, clock, and source-chip state."""

    def __init__(
        self,
        page: SessionPage,
        *,
        zone: QTimeZone | None = None,
        fallback_new_words: tuple[SavedWord, ...] = (),
        timestamp_mode: str = "local",
    ) -> None:
        self._page = page
        self.zone = zone or QTimeZone.systemTimeZone()
        self.time = SessionClock(self.zone)
        self.timestamp_mode = timestamp_mode
        self.fallback_new_words = fallback_new_words
        self.new_words_loaded = False
        self.new_words_sort = "count"
        self.new_word_rows: list[SessionWordRow] = []
        self.unknown_word_rows: list[SessionWordRow] = []
        self.navigating_line = False
        self.saved_open = False
        self.line_prefixes: list[str] = []
        self.source_colors: dict[str, str] = {}
        self.subscribed_vocabs: list[Vocabulary] = []
        self.words_timer = QTimer(page, singleShot=True)
        self.words_timer.timeout.connect(self.ensure_new_words)

    @contextmanager
    def line_navigation(self) -> Iterator[None]:
        """Keep a programmatic scroll from paging past its destination."""
        self.navigating_line = True
        try:
            yield
        finally:
            self.navigating_line = False

    def detach_vocabs(
        self,
        listener: Callable[[LearningEvent | VocabularyChanged], None],
    ) -> None:
        """Unsubscribe and clear all retained vocabulary listeners."""
        for vocab in tuple(self.subscribed_vocabs):
            vocab.unsubscribe(listener)
        self.subscribed_vocabs.clear()

    def apply_window_size(self, owner: QWidget | None = None) -> None:
        """Resize a standalone SessionPage window to fit the active screen."""
        screen = (
            owner.screen() if owner is not None else None
        ) or QApplication.primaryScreen()
        avail = screen.availableGeometry() if screen is not None else None
        wanted_w = SESSION_OPEN_WIDTH.value
        wanted_h = max(620, min(900, round(620 * style.text_scale() / 1.3)))
        if avail is not None:
            wanted_w = min(wanted_w, avail.width())
            wanted_h = min(wanted_h, avail.height())
        self._page.resize(wanted_w, wanted_h)

    def split_review(self) -> bool:
        """Whether the session page is wide enough for a side-by-side review column."""
        return self._page.width() >= REVIEW_COLUMN_MIN_WIDTH.value

    def ensure_new_words(self) -> None:
        """Populate New/Unknown words lazily so 4,000-line first paint stays fast."""
        if self.new_words_loaded:
            return
        self.new_words_loaded = True
        page = self._page
        nav = page._nav
        self.new_word_rows, self.unknown_word_rows = fill_partitioned_session_words(
            page.new_words,
            page.unknown_words,
            page._reader,
            page.header,
            nav.lines,
            complete=nav.window_complete,
            window_limit=page.WINDOW_LINES,
            learner=page._learner,
            fallback=self.fallback_new_words,
            line_ref=lambda n: (
                (ref := nav.ref_for_number(n)).session_id,
                ref.line_number,
            ),
            on_open=page.open_at_line,
            sort_by=self.new_words_sort,
            on_changed=partial(self.sync_review_counts),
        )
        page._saved_rail.sync_new_words_visibility()
        self.sync_review_counts()

    def resort_new_words(self, mode: str) -> None:
        """Rebuild the New words list sorted by ``mode``."""
        self.new_words_sort = mode
        self.new_words_loaded = False
        self.ensure_new_words()

    def show_tab(self, saved: bool) -> None:
        """Switch between the transcript and review drawer tabs."""
        self.saved_open = saved
        if saved:
            self.ensure_new_words()
        self.arrange_review()

    def sync_review_counts(self) -> None:
        """Update saved/new/unknown-word counters in the review panel and narrow tab."""
        page = self._page
        saved_count = page.saved.count()
        words_count = page.new_words.count() if self.new_words_loaded else 0
        unknown_count = page.unknown_words.count() if self.new_words_loaded else 0
        page._saved_rail.set_stats(
            saved=saved_count,
            new_words=words_count,
            unknown_words=unknown_count,
            lines=len(page._nav.lines),
        )
        total = saved_count + words_count + unknown_count
        page.narrow_review_tab.setText(
            _tr("Review ({count})").format(count=total) if total else _tr("Review")
        )

    def arrange_review(self) -> None:
        """Place the review panel as a side column when wide or a drawer when narrow."""
        page = self._page
        column = self.split_review()
        page._narrow_tabs.setVisible(not column)
        page._toolbar_tabs.setVisible(column)
        page.narrow_transcript_tab.setChecked(not self.saved_open)
        page.narrow_review_tab.setChecked(self.saved_open)
        page.transcript_tab.setChecked(column or not self.saved_open)
        page.saved_tab.setChecked(self.saved_open)
        self.sync_review_counts()
        if (
            (column or self.saved_open)
            and not self.new_words_loaded
            and page._learner is not None
            and not self.words_timer.isActive()
        ):
            self.words_timer.start(0)
        with (
            self.line_navigation(),
            QSignalBlocker(page.transcript.verticalScrollBar()),
        ):
            page._review_drawer.apply_layout(
                page._review_layout,
                page._transcript_pane,
                column=column,
                expanded=self.saved_open,
                host_width=page.width(),
                new_words_loaded=self.new_words_loaded,
            )
            current = page.transcript.currentItem()
            if current is not None and not page._transcript_pane.isHidden():
                page.transcript.scrollToItem(
                    current, QListWidget.ScrollHint.EnsureVisible
                )

    def source_color(self, index: int) -> str:
        """Return the chip colour for grouped session row ``index``."""
        lines = self._page._nav.lines
        group = self._page._group
        if group is None or not 0 <= index < len(lines):
            return ""
        return self.source_colors.get(
            group.members[lines[index].session_id].source_id, ""
        )

    def source_label(self, index: int) -> str:
        """Return the displayed speaker/app label when a grouped row's source changes."""
        page = self._page
        if page._group is None:
            return ""
        lines = page._nav.lines
        row = lines[index]
        member = page._group.members[row.session_id]
        if (
            index
            and member.source_id
            == page._group.members[lines[index - 1].session_id].source_id
        ):
            return ""
        return display_source_name(
            page._group.names[row.session_id], app_category=member.app_category
        )

    def line_texts(self, previous_at: str | None) -> list[str]:
        """Format the initial transcript once, formatting a clock only per minute."""
        result, self.line_prefixes = self.time.format_lines(
            self._page._nav.lines,
            previous_at,
            has_group=self._page._group is not None,
            source_label=self.source_label,
            timestamp_mode=self.timestamp_mode,
            session_started_at=self._page.header.started_at,
        )
        return result

    def session_details(
        self, header: SessionHeader, *, has_lines: bool
    ) -> tuple[str, list[tuple[Glyph, str, str]]]:
        """Build header summary text and metadata chips for a session."""
        page = self._page
        if not has_lines and not header.keep:
            msg = _tr("This session wasn't kept")
            return msg, [(Glyph.HISTORY, msg, "session_page.chip.status")]
        sources: list[tuple[str, str]] = []
        if page._group is not None:
            seen: set[str] = set()
            for sid, member in page._group.members.items():
                name = display_source_name(
                    page._group.names[sid], app_category=member.app_category
                )
                if name not in seen:
                    seen.add(name)
                    sources.append((member.app_category, name))
        day, time_range, length, resolved, spoken = session_header_parts(
            header, self.zone, sources=sources
        )
        summary = session_header_summary(header, self.zone, sources=sources)
        chips: list[tuple[Glyph, str, str]] = []
        if day:
            chips.append((Glyph.CALENDAR, day, "session_page.chip.date"))
        when = " · ".join(filter(None, (time_range, length)))
        if when:
            chips.append((Glyph.TIMING, when, "session_page.chip.time"))
        for idx, (category, name) in enumerate(resolved):
            glyph = (
                Glyph.MIC
                if category == "microphone"
                or name == QApplication.translate("DesktopApp", "You")
                else Glyph.SPEAKER
            )
            chips.append((glyph, name, f"session_page.chip.source_{idx}"))
        if spoken:
            chips.append((Glyph.LANGUAGES, spoken, "session_page.chip.languages"))
        return summary, chips

    def local_datetime(self, at: str) -> datetime:
        """Convert transcript instants using the offset at that exact minute."""
        return self.time.local_datetime(at)
