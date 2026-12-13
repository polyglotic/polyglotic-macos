"""Find through the kept transcript's search bar and real archive (rows 27 and 101)."""

from datetime import UTC, datetime
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from polyglotic_desktop.adapters.sqlite_history import SqliteHistory
from polyglotic_desktop.core.history import KeepFor, Retention
from polyglotic_desktop.ports.history import SessionHeader, SessionLine
from polyglotic_desktop.ui_next.session_page import SessionPage

STARTED = datetime(2026, 11, 29, 12, tzinfo=UTC)


def _kept_session(archive: SqliteHistory, heard: tuple[str, ...]) -> SessionHeader:
    started = STARTED.isoformat()
    header = SessionHeader(
        "one", started, started, "video", "lesson", "es,en", "Lesson", "", True
    )
    archive.add_session(header)
    archive.add_lines(
        header,
        [
            SessionLine(header.id, number, started, original, "")
            for number, original in enumerate(heard, 10)
        ],
    )
    return header


def _current_line(page: SessionPage) -> int:
    item = page.transcript.currentItem()
    assert item is not None
    return int(item.data(Qt.ItemDataRole.UserRole))


def test_find_counts_lines_and_steps_in_order_and_wraps(
    qapp: QApplication, tmp_path: Path
) -> None:
    archive = SqliteHistory(
        tmp_path / "history.db", rules=Retention(KeepFor.FOREVER), now=STARTED
    )
    header = _kept_session(archive, ("casa", "la casa", "perro", "casas"))
    page = SessionPage(archive, header)
    try:
        page.find_box.setText("casa")
        assert page.count.text() == "3 lines"
        for expected in (10, 11, 13, 10):
            assert _current_line(page) == expected
            QTest.keyClick(page.find_box, Qt.Key.Key_Return)

        page.find_box.clear()
        assert page.count.isHidden()
        selected = _current_line(page)
        QTest.keyClick(page.find_box, Qt.Key.Key_Return)
        assert _current_line(page) == selected
    finally:
        page.close()
        archive.close()


def test_the_misheard_word_finds_a_fixed_line_and_says_as_heard(
    qapp: QApplication, tmp_path: Path
) -> None:
    archive = SqliteHistory(
        tmp_path / "history.db", rules=Retention(KeepFor.FOREVER), now=STARTED
    )
    header = _kept_session(archive, ("otra frase", "la cassa"))
    archive.edit_line(header.id, 11, "la casa", "", header.started_at)
    page = SessionPage(archive, header)
    try:
        page.find_box.setText("CASSA")
        assert _current_line(page) == 11
        assert page.count.text() == "1 line · in the line as heard"

        page.find_box.setText("Casa")
        assert _current_line(page) == 11
        assert page.count.text() == "1 line"
    finally:
        page.close()
        archive.close()
