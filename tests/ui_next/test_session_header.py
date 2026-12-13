"""Opened kept sessions show the 1017 header: date · time range · app · length."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

from PySide6.QtCore import QByteArray, QDate, QLocale, QPoint, Qt, QTime, QTimeZone
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication
from tools.ui_lab.design import record

from polyglotic_desktop.adapters.sqlite_history import SqliteHistory
from polyglotic_desktop.core.history import KeepFor, Retention
from polyglotic_desktop.ports.history import SessionHeader, SessionLine
from polyglotic_desktop.ui_next.history_page import HistoryPage


def _open_row(page: HistoryPage, session_id: str) -> None:
    listing = page.list
    item = next(
        listing.item(index)
        for index in range(listing.count())
        if listing.item(index).data(Qt.ItemDataRole.UserRole) == session_id
    )
    listing.scrollToItem(item)
    QApplication.processEvents()
    QTest.mouseClick(
        listing.viewport(),
        Qt.MouseButton.LeftButton,
        pos=listing.visualItemRect(item).center(),
    )
    assert listing.currentItem() is item
    QTest.keyClick(listing, Qt.Key.Key_Return)
    QApplication.processEvents()
    assert page.session is not None


def _keep_session(
    archive: SqliteHistory,
    session_id: str,
    started_at: str,
    ended_at: str | None,
    source_id: str,
    title: str,
) -> None:
    header = SessionHeader(
        session_id,
        started_at,
        ended_at,
        "video",
        source_id,
        "ja,en",
        title,
        "",
        True,
    )
    archive.add_lines(
        header,
        [SessionLine(session_id, 1, started_at, "こんにちは", "Hello")],
    )


def test_opened_session_header_shows_locale_date_time_range_app_and_length(
    qapp: QApplication, tmp_path: Path
) -> None:
    now = datetime(2026, 12, 11, 1, tzinfo=UTC)
    zone = QTimeZone(QByteArray(b"Australia/Melbourne"))
    assert zone.isValid()

    archive = SqliteHistory(
        tmp_path / "history.db", rules=Retention(KeepFor.FOREVER), now=now
    )
    # 2026-12-10 21:02-21:51 AEDT (+11:00) -> 49 min
    _keep_session(
        archive,
        "evening",
        "2026-12-10T10:02:00+00:00",
        "2026-12-10T10:51:00+00:00",
        "Netflix",
        "Evening drama",
    )
    # 13:30 UTC is 00:30 the next day (2026-12-11) in Melbourne -> 1 h 35 min
    _keep_session(
        archive,
        "late-night",
        "2026-12-10T13:30:00+00:00",
        "2026-12-10T15:05:00+00:00",
        "Video player",
        "Late film",
    )
    # Unended session omits end time and length cleanly.
    _keep_session(
        archive,
        "open-ended",
        "2026-12-10T10:02:00+00:00",
        None,
        "YouTube",
        "Live stream",
    )

    previous_locale = QLocale()
    try:
        en_au = QLocale(QLocale.Language.English, QLocale.Country.Australia)
        QLocale.setDefault(en_au)
        page = HistoryPage(archive, now=now, zone=zone)
        page.resize(900, 600)
        page.show()
        qapp.processEvents()
        try:
            _open_row(page, "evening")
            session = page.session
            assert session is not None and session.status.isVisible()
            title_left = session.title.mapTo(session, QPoint()).x()
            title_ink = [
                piece.rect.left()
                for piece in record(session).pieces
                if piece.widget is session.title
            ]
            assert title_ink and min(title_ink) - title_left >= 6
            expected_date = en_au.toString(
                QDate(2026, 12, 10), QLocale.FormatType.LongFormat
            )
            start_2102 = en_au.toString(QTime(21, 2), QLocale.FormatType.ShortFormat)
            end_2151 = en_au.toString(QTime(21, 51), QLocale.FormatType.ShortFormat)
            assert session.status.text().split(" · ") == [
                expected_date,
                f"{start_2102}-{end_2151}",
                "49 min",
                "Netflix",
                "Japanese, English",
            ]
            session.back.click()
            qapp.processEvents()

            _open_row(page, "late-night")
            session = page.session
            assert session is not None
            next_day = en_au.toString(
                QDate(2026, 12, 11), QLocale.FormatType.LongFormat
            )
            start_0030 = en_au.toString(QTime(0, 30), QLocale.FormatType.ShortFormat)
            end_0205 = en_au.toString(QTime(2, 5), QLocale.FormatType.ShortFormat)
            assert session.status.text().split(" · ") == [
                next_day,
                f"{start_0030}-{end_0205}",
                "1 h 35 min",
                "Video player",
                "Japanese, English",
            ]
            session.back.click()
            qapp.processEvents()

            _open_row(page, "open-ended")
            session = page.session
            assert session is not None
            assert session.status.text().split(" · ") == [
                expected_date,
                start_2102,
                "YouTube",
                "Japanese, English",
            ]
            session.back.click()
            qapp.processEvents()

            ja_jp = QLocale(QLocale.Language.Japanese, QLocale.Country.Japan)
            QLocale.setDefault(ja_jp)
            _open_row(page, "evening")
            session = page.session
            assert session is not None
            parts = session.status.text().split(" · ")
            assert parts[0] == ja_jp.toString(
                QDate(2026, 12, 10), QLocale.FormatType.LongFormat
            )
            for english_word in ("Thu", "Thursday", "Dec", "December"):
                assert english_word not in parts[0]
            ja_start = ja_jp.toString(QTime(21, 2), QLocale.FormatType.ShortFormat)
            ja_end = ja_jp.toString(QTime(21, 51), QLocale.FormatType.ShortFormat)
            assert parts[1:] == [
                f"{ja_start}-{ja_end}",
                f"{ja_jp.toString(49)} min",
                "Netflix",
                "Japanese, English",
            ]
            session.back.click()
            qapp.processEvents()
        finally:
            page.close()
    finally:
        QLocale.setDefault(previous_locale)
        archive.close()
