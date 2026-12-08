"""Kept Transcript renders saved links without losing its opening budget."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import cast

import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import QFontMetricsF
from PySide6.QtWidgets import QApplication
from tests.budget_judge import sampled, within

from polyglotic_desktop.adapters.sqlite_history import SqliteHistory
from polyglotic_desktop.core.history import KeepFor, Retention
from polyglotic_desktop.core.listening.display import WordLinks
from polyglotic_desktop.perf import budgets
from polyglotic_desktop.ports.history import SessionHeader, SessionLine
from polyglotic_desktop.ui_next import style
from polyglotic_desktop.ui_next.archive_presentation import ArchivePresentation
from polyglotic_desktop.ui_next.history_page import HistoryPage
from polyglotic_desktop.ui_next.session_page import SessionPage
from polyglotic_desktop.ui_next.transcript_window import TranscriptColors
from polyglotic_desktop.ui_next.views.caption_window import CaptionLook
from polyglotic_desktop.ui_next.views.lookup import Learner

LOOK = CaptionLook(word_links=WordLinks.ARROWS)
LINKS = '[{"original":[0,4],"translation":[0,5],"key":true,"confidence":0.9}]'


def test_kept_row_reuses_verified_links_and_does_not_guess_language(qapp):
    view = ArchivePresentation(LOOK, None, TranscriptColors())
    row = SessionLine(
        "session",
        17,
        "2026-11-30T12:00:00+00:00",
        "Hola",
        "Hello",
        spoken_language="es",
        links_json=LINKS,
    )
    line = view.line(row, "12:00", False)
    assert line is not None
    assert line.rows[0].language == "es"
    assert line.rows[1].language is None
    assert line.rows[0].links[0].link == line.rows[1].links[0].link
    assert view.marks(line, 0) and view.marks(line, 1)
    assert view.line(replace(row, edited_translation="Hi"), "", False) is None
    assert view.line(replace(row, edited_translation="Hi"), "", True) is not None
    assert (
        view.line(
            replace(row, links_json='[{"original":[true,4],"translation":[0,5]}]'),
            "",
            False,
        )
        is None
    )


def test_history_opens_readings_for_the_known_spoken_language_only(qapp, tmp_path):
    start = datetime(2026, 11, 30, 12, tzinfo=UTC)
    archive = SqliteHistory(
        tmp_path / "readings.db", rules=Retention(KeepFor.FOREVER), now=start
    )
    header = SessionHeader(
        "readings",
        start.isoformat(),
        start.isoformat(),
        "video",
        "Video",
        "ko",
        "Lesson",
        "",
        True,
    )
    archive.add_session(header)
    row = SessionLine(
        header.id, 0, start.isoformat(), "여보세요", "안녕하세요", spoken_language="ko"
    )
    archive.add_lines(header, (row, replace(row, number=1, spoken_language="")))
    look = CaptionLook(reading_lines=("ko",))
    learner = cast(Learner, SimpleNamespace(ready=False))
    page = HistoryPage(archive, caption_look=lambda: look, learner=learner)
    try:
        assert page.open_session(header.id)
        session = page.session
        assert session is not None
        presentation = session._presentation
        assert presentation is not None
        line = presentation.line(row, "12:00", False)
        assert line is not None
        laid = presentation.layout.laid(line, 600, 1.0)
        source = laid.rows[0]
        assert laid.label is not None and source.above and source.above_font is not None
        ascent = QFontMetricsF(source.above_font).ascent()
        assert min(source.top + reading.y - ascent for reading in source.above) >= (
            laid.label.boundingRect().bottom()
        )
        assert not laid.rows[1].above
        assert presentation.line(replace(row, spoken_language=""), "", False) is None
        assert session.transcript.item(1).text().strip().startswith("여보세요")
        scale = style.windows_text_scale()
        try:
            style.use_text_scale(2.0)
            session.resize(560, 700)
            session.show()
            qapp.processEvents()
            session.transcript.viewport().repaint()
            assert (
                session.transcript.visualItemRect(session.transcript.item(0)).height()
                > laid.height
            )
        finally:
            style.use_text_scale(scale)
        session.close()
        look = CaptionLook()
        assert page.open_session(header.id)
        session = page.session
        assert session is not None and session._presentation is None
        session.close()
    finally:
        if page.session is not None:
            page.session.close()
        page.close()
        archive.close()


@pytest.mark.timing
@pytest.mark.parametrize("at_line", [None, 3999])
def test_4000_linked_rows_open_within_the_session_budget(
    qapp: QApplication, tmp_path, at_line: int | None
):
    start = datetime(2026, 11, 30, 12, tzinfo=UTC)
    archive = SqliteHistory(
        tmp_path / "linked.db", rules=Retention(KeepFor.FOREVER), now=start
    )
    header = SessionHeader(
        "linked",
        start.isoformat(),
        start.isoformat(),
        "video",
        "Video",
        "es, en",
        "Lesson",
        "",
        True,
    )
    archive.add_session(header)
    archive.add_lines(
        header,
        (
            SessionLine(
                header.id,
                n,
                (start + timedelta(seconds=n)).isoformat(),
                f"Hola original {n}",
                f"Hello translation {n}",
                spoken_language="es",
                links_json=LINKS,
            )
            for n in range(4000)
        ),
    )
    pages = []

    def open_transcript():
        if pages:
            pages.pop().close()
        page = SessionPage(archive, header, at_line=at_line, look=LOOK)
        page.resize(800, 700)
        page.show()
        page.transcript.viewport().repaint()
        pages.append(page)

    try:
        within(
            budgets.HISTORY_SESSION_FIRST_PAINT,
            lambda: sampled(qapp, [open_transcript], warm=False),
        )
        view = pages[-1].transcript
        if at_line is None:
            assert view.count() == 4000
            assert view.viewport().rect().intersects(view.visualItemRect(view.item(0)))
            return
        assert (
            view.viewport().rect().intersects(view.visualItemRect(view.currentItem()))
        )
        assert view.currentItem().data(Qt.ItemDataRole.UserRole)[2] == 3999
        earlier = view.item(0).data(Qt.ItemDataRole.UserRole)[2]
        view.verticalScrollBar().setValue(view.verticalScrollBar().minimum())
        qapp.processEvents()
        assert view.item(0).data(Qt.ItemDataRole.UserRole)[2] < earlier
        pages[-1].find_box.setText("original 3")
        assert view.currentItem().data(Qt.ItemDataRole.UserRole)[2] == 3
        assert (
            view.viewport().rect().intersects(view.visualItemRect(view.currentItem()))
        )
    finally:
        for page in pages:
            page.close()
        archive.close()
