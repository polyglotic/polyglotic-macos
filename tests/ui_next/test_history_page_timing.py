"""History's page budgets (polyglotic-hq 1140), offscreen and judged.

The data is made in ``tmp_path`` before any measurement.  The timed work is
therefore the same work a learner waits for: building and first painting the
index or transcript, changing a filter, scrolling, and switching pages.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from itertools import cycle
from pathlib import Path

import pytest
from PySide6.QtGui import QAction
from PySide6.QtWidgets import QApplication
from tests.budget_judge import Sampled, sampled, within

from polyglotic_desktop.adapters.sqlite_history import SqliteHistory
from polyglotic_desktop.core.history import KeepFor, Retention
from polyglotic_desktop.perf import budgets
from polyglotic_desktop.ports.history import SessionHeader, SessionLine, SessionMark
from polyglotic_desktop.ui_next.history_page import HistoryPage
from polyglotic_desktop.ui_next.main_window import MainWindow
from polyglotic_desktop.ui_next.session_page import SessionPage

SESSIONS = 1_000
LINES = 4_000


def _archive(path: Path, *, sessions: int, lines: int = 0) -> SqliteHistory:
    archive = SqliteHistory(
        path,
        rules=Retention(KeepFor.FOREVER),
        now=datetime(2026, 11, 29, tzinfo=UTC),
    )
    start = datetime(2026, 11, 29, 12, tzinfo=UTC)
    for number in range(sessions):
        at = start - timedelta(minutes=number * 7)
        header = SessionHeader(
            f"session-{number}",
            at.isoformat(),
            (at + timedelta(minutes=4)).isoformat(),
            "video",
            "Video Player",
            "es, en",
            f"Spanish lesson {number + 1}",
            "A note about greetings",
            True,
            "hola",
        )
        archive.add_session(header)
        if number == 0 and lines:
            archive.add_lines(
                header,
                (
                    SessionLine(
                        header.id,
                        line,
                        (at + timedelta(seconds=line * 3)).isoformat(),
                        f"Invented transcript line {line + 1}",
                        f"Translation {line + 1}",
                    )
                    for line in range(lines)
                ),
            )
    return archive


@pytest.fixture
def many_sessions(tmp_path: Path) -> Iterator[SqliteHistory]:
    archive = _archive(tmp_path / "history-1000.db", sessions=SESSIONS)
    yield archive
    archive.close()


@pytest.fixture
def long_session(tmp_path: Path) -> Iterator[tuple[SqliteHistory, SessionHeader]]:
    archive = _archive(tmp_path / "history-4000.db", sessions=1, lines=LINES)
    yield archive, archive.list_sessions(limit=1)[0]
    archive.close()


@pytest.mark.row(22)
def test_1000_sessions_first_show_is_within_50_ms(
    qapp: QApplication, many_sessions: SqliteHistory
) -> None:
    pages: list[HistoryPage] = []

    def first_show() -> None:
        if pages:
            pages.pop().close()
        page = HistoryPage(many_sessions)
        page.resize(800, 700)
        page.show()
        page.list.viewport().repaint()
        pages.append(page)

    try:
        within(
            budgets.PAGE_SWITCH_COLD,
            lambda: sampled(qapp, [first_show], warm=False),
        )
        assert pages[-1].list.count() >= SESSIONS
    finally:
        for page in pages:
            page.close()


@pytest.mark.row(22)
def test_1000_sessions_scroll_frame_is_within_8_ms(
    qapp: QApplication, many_sessions: SqliteHistory
) -> None:
    page = HistoryPage(many_sessions)
    page.resize(800, 500)
    page.show()
    qapp.processEvents()
    bar = page.list.verticalScrollBar()
    steps = iter(range(1, 21))

    def scroll() -> None:
        bar.setValue(next(steps) * bar.singleStep())
        page.list.viewport().repaint()

    try:
        within(budgets.FRAME, lambda: sampled(qapp, [scroll] * 8))
    finally:
        page.close()


@pytest.mark.row(17)
@pytest.mark.timing
def test_1000_sessions_filter_keystroke_is_within_30_ms(
    qapp: QApplication, many_sessions: SqliteHistory
) -> None:
    page = HistoryPage(many_sessions)
    page.resize(800, 700)
    page.show()
    qapp.processEvents()
    queries = cycle(("lesson", "spanish", "greetings", "hola"))

    def filter_once() -> None:
        page.search.setText(next(queries))
        page.list.viewport().repaint()

    try:
        within(budgets.CLICK, lambda: sampled(qapp, [filter_once] * 6))
    finally:
        page.close()


@pytest.mark.timing
def test_4000_line_session_first_paint_is_within_100_ms_and_has_every_line(
    qapp: QApplication, long_session: tuple[SqliteHistory, SessionHeader]
) -> None:
    archive, header = long_session
    pages: list[SessionPage] = []

    def first_paint() -> None:
        if pages:
            pages.pop().close()
        page = SessionPage(archive, header, at_line=LINES - 1)
        page.resize(800, 700)
        page.show()
        page.transcript.viewport().repaint()
        pages.append(page)

    try:
        within(
            budgets.HISTORY_SESSION_FIRST_PAINT,
            lambda: sampled(qapp, [first_paint], warm=False),
        )
        assert pages[-1].transcript.count() == LINES
        assert pages[-1].transcript.currentRow() == LINES - 1
    finally:
        for page in pages:
            page.close()


def test_live_open_and_saved_steps_meet_their_budgets(
    qapp: QApplication, long_session: tuple[SqliteHistory, SessionHeader]
) -> None:
    archive, header = long_session
    for number in (1, LINES // 2, LINES - 1):
        archive.add_mark(
            SessionMark(header.id, number, "sentence", f"saved-{number}", 0, 4)
        )
    page = SessionPage(archive, header)
    page.resize(800, 700)
    page.show()
    qapp.processEvents()
    try:
        within(
            budgets.HISTORY_LIVE_LINE_OPEN,
            lambda: sampled(qapp, [lambda: page.open_at_line(LINES // 2)] * 6),
        )
        within(
            budgets.HISTORY_SAVED_STEP,
            lambda: sampled(qapp, [lambda: page.step_saved(1)] * 8),
        )
    finally:
        page.close()


def test_cold_switch_to_1000_session_history_meets_words_page_budget(
    qapp: QApplication, many_sessions: SqliteHistory
) -> None:
    """Words and History share PAGE_SWITCH_COLD; History may not exceed it."""
    window = MainWindow(QAction("Quit"))
    window.add_page("home", "Home", HistoryPage(many_sessions))
    window.add_history_page(HistoryPage(many_sessions), history_kept=True)
    window.resize(1000, 740)
    window.show()
    qapp.processEvents()

    def cold_switch() -> None:
        window.go_to("history")

    def take() -> Sampled:
        window.go_to("home")
        window.pages["history"].setStyleSheet("")
        qapp.processEvents()
        return sampled(qapp, [cold_switch], warm=False)

    try:
        within(budgets.PAGE_SWITCH_COLD, take)
        assert window.current == "history"
    finally:
        window.close()
