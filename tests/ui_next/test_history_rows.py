"""History's list rows (0.2.0 crosswalk rows 16, 19-22), driven through the page.

Every test builds the real ``HistoryPage`` over a real ``SqliteHistory`` in
``tmp_path``, presses the visible controls and keys, and reads the result back
from the widgets or a freshly opened store.  All sessions are invented, with a
neutral source.
"""

from __future__ import annotations

import sqlite3
import sys
from collections import Counter
from collections.abc import Iterator
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from PySide6.QtCore import (
    QCoreApplication,
    QDate,
    QEvent,
    QLocale,
    Qt,
    QTime,
    QTimer,
    QTimeZone,
)
from PySide6.QtTest import QSignalSpy, QTest
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
)
from tests.budget_judge import sampled, within
from tests.learning.fakes import Clock
from tests.lexicon.sample import english_sample
from tests.ui_next.history_seed import save_history

from polyglotic_desktop.adapters.sqlite_history import SqliteHistory
from polyglotic_desktop.adapters.sqlite_learning import SqliteLearningStore
from polyglotic_desktop.core.history import KeepFor, Retention
from polyglotic_desktop.core.learning.sentences import SentencePart
from polyglotic_desktop.core.learning.vocabulary import Vocabulary
from polyglotic_desktop.core.lexicon.english import EnglishDictionary
from polyglotic_desktop.perf import budgets
from polyglotic_desktop.perf.budgets import Budget
from polyglotic_desktop.ports.history import SessionHeader, SessionLine, SessionMark
from polyglotic_desktop.ui.learning import LearningTools
from polyglotic_desktop.ui_next import style
from polyglotic_desktop.ui_next.archive_canvas import ArchiveList
from polyglotic_desktop.ui_next.history_page import HistoryPage
from polyglotic_desktop.ui_next.os_words import pc_or_mac
from polyglotic_desktop.ui_next.session_page import SessionPage
from polyglotic_desktop.ui_next.toast import current_toast

NOW = datetime(2026, 11, 29, 18, tzinfo=UTC)
UTC_ZONE = QTimeZone(b"UTC")


def _confirm_delete() -> None:
    def accept() -> None:
        dialog = QApplication.activeModalWidget()
        if isinstance(dialog, QMessageBox):
            delete = next(
                (
                    btn
                    for btn in dialog.buttons()
                    if dialog.buttonRole(btn) == QMessageBox.ButtonRole.DestructiveRole
                ),
                None,
            )
            assert delete is not None
            delete.click()

    QTimer.singleShot(0, accept)


def _store(path: Path) -> SqliteHistory:
    return SqliteHistory(path, rules=Retention(KeepFor.FOREVER), now=NOW)


def _session(
    archive: SqliteHistory,
    session_id: str,
    start: datetime,
    title: str,
    *,
    keep: bool = True,
    line: str = "",
) -> SessionHeader:
    header = SessionHeader(
        session_id,
        start.isoformat(),
        (start + timedelta(minutes=4)).isoformat(),
        "video",
        "player",
        "es,en",
        title,
        "",
        keep,
    )
    archive.add_session(header)
    if line:
        archive.add_lines(
            header, [SessionLine(session_id, 1, start.isoformat(), line, "hello")]
        )
    return header


def _spoken_languages(
    archive: SqliteHistory, session_id: str, languages: list[str]
) -> None:
    header = archive.get_session(session_id)
    assert header is not None
    archive.add_lines(
        header,
        [
            SessionLine(
                session_id,
                number,
                header.started_at,
                "Caption",
                "",
                spoken_language=language,
            )
            for number, language in enumerate(languages, 1)
        ],
    )


def _ids(path: Path) -> list[str]:
    fresh = _store(path)
    try:
        return [header.id for header in fresh.list_sessions(limit=1000)]
    finally:
        fresh.close()


def _page(archive: SqliteHistory, **kwargs: object) -> HistoryPage:
    page = HistoryPage(archive, now=NOW, zone=UTC_ZONE, **kwargs)  # type: ignore[arg-type]
    page.resize(900, 600)
    page.show()
    QApplication.processEvents()
    return page


def _flush() -> None:
    QApplication.processEvents()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    QApplication.processEvents()


def _row(page: HistoryPage, session_id: str) -> QListWidgetItem:
    for index in range(page.list.count()):
        item = page.list.item(index)
        if item.data(Qt.ItemDataRole.UserRole) == session_id:
            return item
    raise AssertionError(f"no row for {session_id}")


def _click_row(page: HistoryPage, session_id: str) -> QListWidgetItem:
    item = _row(page, session_id)
    page.list.scrollToItem(item)
    QTest.mouseClick(
        page.list.viewport(),
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier,
        page.list.visualItemRect(item).center(),
    )
    assert page.list.currentItem() is item
    return item


def _visible_labels(page: HistoryPage) -> set[str]:
    return {label.text() for label in page.findChildren(QLabel) if label.isVisible()}


def _short_time(hour: int, minute: int) -> str:
    return QLocale().toString(QTime(hour, minute), QLocale.FormatType.ShortFormat)


@pytest.mark.row(16)
def test_row16_newest_first_with_every_detail_and_the_header_follows_the_keep_choice(
    qapp: QApplication, tmp_path: Path
) -> None:
    archive = _store(tmp_path / "history.db")
    # Added out of order, on two days.
    _session(archive, "a", datetime(2026, 11, 28, 9, tzinfo=UTC), "Lesson one")
    _session(archive, "c", datetime(2026, 11, 29, 15, tzinfo=UTC), "Lesson three")
    _session(archive, "b", datetime(2026, 11, 29, 12, tzinfo=UTC), "Lesson two")
    for session_id in ("a", "b", "c"):
        _spoken_languages(archive, session_id, ["es"] * 11 + ["en"] * 10)
    for line in range(3):
        archive.add_mark(SessionMark("b", line, "sentence", f"sentence-{line}", 0, 4))
    for line in range(12):
        archive.add_mark(SessionMark("a", line, "word", f"word-{line}", 0, 4))
    page = _page(archive)
    try:
        texts = [page.list.item(i).text() for i in range(page.list.count())]
        ids = [
            page.list.item(i).data(Qt.ItemDataRole.UserRole)
            for i in range(page.list.count())
        ]
        assert ids == [None, "c", "b", None, "a"]
        locale = QLocale()
        assert texts[0] == (
            f"Today · {locale.toString(QDate(2026, 11, 29), QLocale.FormatType.LongFormat)}"
        )
        assert texts[3] == (
            f"Yesterday · {locale.toString(QDate(2026, 11, 28), QLocale.FormatType.LongFormat)}"
        )
        details = ["4 min", "player", "Spanish, English"]
        assert texts[1].split(" · ") == [
            f"{_short_time(15, 0)}-{_short_time(15, 4)}",
            "Lesson three",
            *details,
        ]
        assert texts[2].split(" · ") == [
            f"{_short_time(12, 0)}-{_short_time(12, 4)}",
            "Lesson two",
            *details,
            "3 saved",
        ]
        # Sentence and word marks have separate counts.
        assert texts[4].split(" · ") == [
            f"{_short_time(9, 0)}-{_short_time(9, 4)}",
            "Lesson one",
            *details,
            "12 saved words",
        ]
        assert pc_or_mac(
            "On this PC only · Kept until you delete them",
            "On this Mac only · Kept until you delete them",
        ) in _visible_labels(page)
        assert page.change.isVisible()
    finally:
        page.close()

    seven = _page(archive, retention=Retention(KeepFor.DAYS_7))
    try:
        assert seven.keep_for.currentData() is KeepFor.FOREVER
        labels = _visible_labels(seven)
        assert pc_or_mac("On this PC only", "On this Mac only") in labels
        assert "Change" not in labels
        assert "Kept until you delete them" not in labels
        assert seven.keep_question.isVisible()
        assert seven.change.isVisible()
    finally:
        seven.close()

    # Showing a saved 'Don't keep' asks nothing and writes nothing back.
    written: list[Retention] = []
    never = _page(
        archive, retention=Retention(KeepFor.NEVER), retention_changed=written.append
    )
    try:
        assert never.keep_for.currentData() is KeepFor.NEVER
        assert pc_or_mac(
            "On this PC only · Not kept", "On this Mac only · Not kept"
        ) in _visible_labels(never)
        assert not never.keep_question.isVisible()
        assert written == []
    finally:
        never.close()
        archive.close()


@pytest.mark.row(16)
def test_row16_has_saved_chip_filters_to_sessions_with_saved_items_and_preserves_empty_state(
    qapp: QApplication, tmp_path: Path
) -> None:
    archive = _store(tmp_path / "history.db")
    _session(archive, "plain", datetime(2026, 11, 29, 15, tzinfo=UTC), "Plain")
    _session(archive, "with_line", datetime(2026, 11, 29, 12, tzinfo=UTC), "Saved line")
    _session(archive, "with_word", datetime(2026, 11, 28, 9, tzinfo=UTC), "Saved word")
    archive.add_mark(SessionMark("with_line", 1, "sentence", "s-1", 0, 4))
    archive.add_mark(SessionMark("with_word", 1, "word", "w-1", 0, 4))
    page = _page(archive)
    try:
        assert page.has_saved.isVisible() and not page.has_saved.isChecked()
        QTest.mouseClick(page.has_saved, Qt.MouseButton.LeftButton)
        assert page.has_saved.isChecked()
        shown_ids = [
            page.list.item(i).data(Qt.ItemDataRole.UserRole)
            for i in range(page.list.count())
            if page.list.item(i).data(Qt.ItemDataRole.UserRole)
        ]
        assert shown_ids == ["with_line", "with_word"]
        assert not page.no_matches.isVisible()

        QTest.mouseClick(page.has_saved, Qt.MouseButton.LeftButton)
        assert not page.has_saved.isChecked()
        all_ids = [
            page.list.item(i).data(Qt.ItemDataRole.UserRole)
            for i in range(page.list.count())
            if page.list.item(i).data(Qt.ItemDataRole.UserRole)
        ]
        assert all_ids == ["plain", "with_line", "with_word"]
    finally:
        page.close()
        archive.close()

    unsaved_only = _store(tmp_path / "unsaved.db")
    _session(unsaved_only, "plain", datetime(2026, 11, 29, 15, tzinfo=UTC), "Plain")
    filtered_page = _page(unsaved_only)
    try:
        QTest.mouseClick(filtered_page.has_saved, Qt.MouseButton.LeftButton)
        assert not filtered_page.list.isVisible()
        assert not filtered_page.empty.isVisible()
        assert filtered_page.no_matches.isVisible()
    finally:
        filtered_page.close()
        unsaved_only.close()


@pytest.mark.row(19)
@pytest.mark.parametrize("how", ["escape", "enter_unchanged", "enter_new_name"])
def test_row19_f2_enter_keeps_and_escape_leaves_the_row_as_it_was(
    qapp: QApplication, tmp_path: Path, how: str
) -> None:
    path = tmp_path / "history.db"
    archive = _store(path)
    _session(archive, "b", datetime(2026, 11, 29, 12, tzinfo=UTC), "Lesson two")
    _spoken_languages(archive, "b", ["es"] * 11 + ["en"] * 10)
    page = _page(archive)
    wanted = QSignalSpy(page.session_wanted)
    try:
        before = _click_row(page, "b").text()
        QTest.keyClick(page.list, Qt.Key.Key_F2)
        editor = page.list.findChild(QLineEdit)
        assert editor is not None
        assert page.list.state() is QAbstractItemView.State.EditingState
        if how == "escape":
            QTest.keyClicks(editor, " changed")
            QTest.keyClick(editor, Qt.Key.Key_Escape)
        elif how == "enter_unchanged":
            QTest.keyClick(editor, Qt.Key.Key_Return)
        else:
            QTest.keyClick(editor, Qt.Key.Key_A, Qt.KeyboardModifier.ControlModifier)
            QTest.keyClicks(editor, "Market walk")
            QTest.keyClick(editor, Qt.Key.Key_Return)
        _flush()
        assert page.list.state() is not QAbstractItemView.State.EditingState

        reopened = _store(path)
        stored = reopened.list_sessions(limit=10)[0].title
        reopened.close()
        item = _row(page, "b")
        if how == "enter_new_name":
            assert stored == "Market walk"
            assert item.text() == before.replace("Lesson two", "Market walk")
            assert item.text().split(" · ")[1:] == [
                "Market walk",
                "4 min",
                "player",
                "Spanish, English",
            ]
        else:
            assert stored == "Lesson two"
            assert item.text() == before
        assert not item.flags() & Qt.ItemFlag.ItemIsEditable

        # The visible per-tile Rename button opens the same editor.
        after = _click_row(page, "b").text()
        assert page.tile_actions.rename_button.isVisible()
        QTest.mouseClick(page.tile_actions.rename_button, Qt.MouseButton.LeftButton)
        assert page.list.state() is QAbstractItemView.State.EditingState
        editor = page.list.findChild(QLineEdit)
        assert editor is not None
        QTest.keyClick(editor, Qt.Key.Key_Escape)
        _flush()
        item = _row(page, "b")
        assert item.text() == after

        # A double-click (its first press, then the double-click) opens the
        # session rather than editing its name.
        page.list.scrollToItem(item)
        centre = page.list.visualItemRect(item).center()
        for press in (QTest.mouseClick, QTest.mouseDClick):
            press(
                page.list.viewport(),
                Qt.MouseButton.LeftButton,
                Qt.KeyboardModifier.NoModifier,
                centre,
            )
        assert page.list.state() is not QAbstractItemView.State.EditingState
        assert wanted.count() == 1
        assert wanted.at(0) == ["b"]
        assert page.session is not None and page.session.isVisible()
    finally:
        page.close()
        archive.close()


@pytest.mark.row(20)
def test_row20_delete_button_and_toast_undo_and_keep_only_with_a_keep_time(
    qapp: QApplication, tmp_path: Path
) -> None:
    path = tmp_path / "history.db"
    archive = _store(path)
    _session(archive, "a", datetime(2026, 11, 29, 9, tzinfo=UTC), "Lesson one")
    _session(
        archive, "b", datetime(2026, 11, 29, 12, tzinfo=UTC), "Lesson two", line="hola"
    )
    page = _page(archive)
    try:
        _click_row(page, "b")
        assert page.tile_actions.delete_button.isVisible()
        _confirm_delete()
        QTest.mouseClick(page.tile_actions.delete_button, Qt.MouseButton.LeftButton)
        assert "b" not in [
            page.list.item(i).data(Qt.ItemDataRole.UserRole)
            for i in range(page.list.count())
        ]
        assert _ids(path) == ["a"]

        toast = current_toast()
        assert toast is not None
        QTest.mouseClick(toast, Qt.MouseButton.LeftButton)
        assert _ids(path) == ["b", "a"]
        reopened = _store(path)
        assert reopened.open_at("b", 0)[0].original == "hola"
        reopened.close()
        _row(page, "b")

        _click_row(page, "b")
        _confirm_delete()
        QTest.mouseClick(page.tile_actions.delete_button, Qt.MouseButton.LeftButton)
        toast = current_toast()
        assert toast is not None
        toast.dismiss()
        assert current_toast() is None
        assert _ids(path) == ["a"]

        _session(
            archive,
            "u",
            datetime(2026, 11, 29, 15, tzinfo=UTC),
            "Lesson three",
            keep=False,
        )
        page.refresh()
        QTest.mouseClick(page.change, Qt.MouseButton.LeftButton)
        assert page.keep_for.isVisible()
        _click_row(page, "u")
        for choice, offered in (
            (KeepFor.FOREVER, False),
            (KeepFor.NEVER, False),
        ):
            page.keep_for.setCurrentIndex(page.keep_for.findData(choice))
            assert page.tile_actions.keep_button.isVisible() is offered, choice
        page.keep_current()
        reopened = _store(path)
        kept = {header.id: header.keep for header in reopened.list_sessions()}
        reopened.close()
        assert kept["u"] is True
    finally:
        page.close()
        archive.close()


@pytest.mark.row(21)
def test_row21_empty_history_is_one_line_and_starts_captioning(
    qapp: QApplication, tmp_path: Path
) -> None:
    started: list[None] = []
    empty_store = _store(tmp_path / "empty.db")
    page = _page(empty_store, start_captioning=lambda: started.append(None))
    try:
        assert page.empty.isVisible()
        assert not page.list.isVisible()
        assert len(page.empty.findChildren(QLabel)) == 1
        assert page.start_captioning.isVisible()
        assert page.start_captioning.text() == "Start captioning"
        for button in page.tile_actions.buttons:
            assert not button.isVisible()
        QTest.mouseClick(page.start_captioning, Qt.MouseButton.LeftButton)
        assert started == [None]
    finally:
        page.close()
        empty_store.close()

    archive = _store(tmp_path / "one.db")
    _session(archive, "b", datetime(2026, 11, 29, 12, tzinfo=UTC), "Lesson two")
    page = _page(archive, start_captioning=lambda: started.append(None))
    try:
        assert page.list.isVisible() and not page.empty.isVisible()
        _click_row(page, "b")
        _confirm_delete()
        QTest.mouseClick(page.tile_actions.delete_button, Qt.MouseButton.LeftButton)
        assert page.empty.isVisible() and not page.list.isVisible()
        toast = current_toast()
        assert toast is not None
        QTest.mouseClick(toast, Qt.MouseButton.LeftButton)
        assert page.list.isVisible() and not page.empty.isVisible()
        _row(page, "b")
    finally:
        page.close()
        archive.close()


class _CountingHistory(SqliteHistory):
    """The real store, counting the reads the row-22 budget forbids."""

    def __init__(self, path: Path) -> None:
        super().__init__(path, rules=Retention(KeepFor.FOREVER), now=NOW)
        self.calls: Counter[str] = Counter()

    def list_sessions(
        self, *, limit: int = 100, before: tuple[str, str] | None = None
    ) -> list[SessionHeader]:
        self.calls["list_sessions"] += 1
        return super().list_sessions(limit=limit, before=before)

    def search_lines(self, query: str, *, limit: int = 50) -> list[SessionLine]:
        self.calls["search_lines"] += 1
        return super().search_lines(query, limit=limit)

    def search_match_kinds(self, query: str) -> tuple[bool, bool]:
        self.calls["search_match_kinds"] += 1
        return super().search_match_kinds(query)

    def open_at(
        self, session_id: str, line: int, *, limit: int = 100
    ) -> list[SessionLine]:
        self.calls["open_at"] += 1
        return super().open_at(session_id, line, limit=limit)


def _open(page: HistoryPage, session_id: str) -> SessionPage:
    """Open a session the way the learner does: a double-click on its row."""
    item = _click_row(page, session_id)
    QTest.mouseDClick(
        page.list.viewport(),
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier,
        page.list.visualItemRect(item).center(),
    )
    _flush()
    session = page.session
    assert session is not None
    assert session.isVisible() and session.window() is page.window()
    assert session.header.id == session_id
    return session


def _activate(page: HistoryPage) -> None:
    window = (page.session or page).window()
    window.activateWindow()
    assert QTest.qWaitForWindowActive(window)


def test_rename_editor_fits_styled_history_row(
    qapp: QApplication, tmp_path: Path
) -> None:
    archive = _store(tmp_path / "history.db")
    _session(archive, "b", NOW, "Spanish language practice")
    page = _page(archive)
    try:
        page.setStyleSheet(style.stylesheet(style.Theme()))
        item = _click_row(page, "b")
        QTest.mouseClick(page.tile_actions.rename_button, Qt.MouseButton.LeftButton)
        _flush()
        editor = page.list.findChild(QLineEdit)
        assert editor is not None
        assert editor.height() >= editor.sizeHint().height()
        assert page.list.visualItemRect(item).contains(editor.geometry())
    finally:
        page.close()
        archive.close()


def _texts(widget: QListWidget | ArchiveList) -> list[str]:
    texts = []
    for index in range(widget.count()):
        item = widget.item(index)
        assert item is not None
        texts.append(item.text())
    return texts


def _lines(
    archive: SqliteHistory,
    header: SessionHeader,
    rows: list[tuple[timedelta, str, str]],
) -> None:
    start = datetime.fromisoformat(header.started_at)
    archive.add_lines(
        header,
        [
            SessionLine(header.id, number, (start + after).isoformat(), text, meaning)
            for number, (after, text, meaning) in enumerate(rows, start=1)
        ],
    )


@pytest.mark.row(23)
def test_row23_margin_minutes_and_the_panel_lists_the_sessions_saved_lines(
    qapp: QApplication, tmp_path: Path
) -> None:
    archive = _store(tmp_path / "history.db")
    other = _session(archive, "a", datetime(2026, 11, 29, 9, tzinfo=UTC), "Lesson one")
    _lines(
        archive,
        other,
        [(timedelta(), "buenos días", "good morning"), (timedelta(), "adiós", "bye")],
    )
    archive.add_mark(SessionMark("a", 1, "sentence", "saved-a1", 0, 6))
    archive.add_mark(SessionMark("a", 2, "sentence", "saved-a2", 0, 5))
    header = _session(archive, "b", datetime(2026, 11, 29, 12, tzinfo=UTC), "Market")
    _lines(
        archive,
        header,
        [
            (timedelta(seconds=0), "hola", "hello"),
            (timedelta(seconds=20), "amiga", "friend"),
            (timedelta(minutes=1, seconds=5), "el mercado", "the market"),
            (timedelta(minutes=3), "las naranjas", "the oranges"),
        ],
    )
    archive.add_mark(SessionMark("b", 2, "sentence", "saved-b2", 0, 5))
    archive.add_mark(SessionMark("b", 4, "sentence", "saved-b4", 0, 12))
    # Adelaide is UTC+10:30 on this date, so the margin must show local minutes.
    page = HistoryPage(archive, now=NOW, zone=QTimeZone(b"Australia/Adelaide"))
    page.resize(900, 700)
    page.show()
    QApplication.processEvents()
    try:
        session = _open(page, "b")
        rows = _texts(session.transcript)
        first, blank = _short_time(22, 30), " " * (len(_short_time(22, 30)) + 4)
        assert rows == [
            f"{first}    hola\n        hello",
            f"{blank}amiga\n        friend",
            f"{_short_time(22, 31)}    el mercado\n        the market",
            f"{_short_time(22, 33)}    las naranjas\n        the oranges",
        ]
        assert _texts(session.saved) == ["amiga\nfriend", "las naranjas\nthe oranges"]
    finally:
        page.close()
        archive.close()


@pytest.mark.row(26)
def test_row26_note_typed_in_place_and_key_word_kept_with_one_press(
    qapp: QApplication, tmp_path: Path
) -> None:
    path = tmp_path / "history.db"
    archive = _store(path)
    header = _session(archive, "b", datetime(2026, 11, 29, 12, tzinfo=UTC), "Market")
    _lines(archive, header, [(timedelta(), "Naranjas, por favor.", "Oranges, please.")])
    page = _page(archive)
    try:
        session = _open(page, "b")
        QTest.mouseClick(session.saved_tab, Qt.MouseButton.LeftButton)
        assert session.notes.isVisible() and session.key_words.add_input.isVisible()
        QTest.mouseClick(session.notes.viewport(), Qt.MouseButton.LeftButton)
        QTest.keyClicks(session.notes, "ask for the price")
        assert session.notes.toPlainText() == "ask for the price"
        QTest.mouseClick(session.key_words.add_input, Qt.MouseButton.LeftButton)
        QTest.keyClicks(session.key_words.add_input, "Naranjas")
        QTest.mouseClick(session.key_words.add_button, Qt.MouseButton.LeftButton)
        assert session.key_words.text() == "Naranjas"
        assert session.key_words.words() == ("Naranjas",)
    finally:
        page.close()
        archive.close()

    reopened = _store(path)
    try:
        kept = reopened.list_sessions()[0]
        assert (kept.notes, kept.key_words) == ("ask for the price", "Naranjas")
        again = _page(reopened)
        try:
            session = _open(again, "b")
            assert session.notes.toPlainText() == "ask for the price"
            assert session.key_words.text() == "Naranjas"
        finally:
            again.close()
    finally:
        reopened.close()


@pytest.mark.row(27)
def test_row27_ctrl_f_shows_the_count_and_enter_steps_and_wraps(
    qapp: QApplication, tmp_path: Path
) -> None:
    archive = _store(tmp_path / "history.db")
    header = _session(archive, "b", datetime(2026, 11, 29, 12, tzinfo=UTC), "Market")
    words = ["la casa", "un perro", "otra casa", "el gato", "casa grande"]
    _lines(
        archive, header, [(timedelta(seconds=n), w, "") for n, w in enumerate(words)]
    )
    page = _page(archive)
    try:
        session = _open(page, "b")
        assert session.find_box.isVisible()
        # The offscreen platform drops activation when the stack switches
        # pages; a shortcut needs the learner's window to be the active one.
        _activate(page)
        session.transcript.setFocus()
        QTest.keyClick(
            session.transcript, Qt.Key.Key_F, Qt.KeyboardModifier.ControlModifier
        )
        assert session.find_box.isVisible() and session.find_box.hasFocus()
        QTest.keyClicks(session.find_box, "casa")
        assert session.count.isVisible()
        assert session.count.text() == "3 lines"

        def current() -> str:
            item = session.transcript.currentItem()
            assert item is not None
            return item.text().splitlines()[0].split("    ", 1)[-1].strip()

        seen = [current()]
        for _ in range(3):
            QTest.keyClick(session.find_box, Qt.Key.Key_Return)
            seen.append(current())
        assert seen == ["la casa", "otra casa", "casa grande", "la casa"]
    finally:
        page.close()
        archive.close()


def _number(session: SessionPage) -> int | None:
    item = session.transcript.currentItem()
    return None if item is None else int(item.data(Qt.ItemDataRole.UserRole))


def _press(session: SessionPage, key: Qt.Key, modifier: Qt.KeyboardModifier) -> None:
    QTest.keyClick(session.transcript, key, modifier)


def _back_key() -> tuple[Qt.Key, Qt.KeyboardModifier]:
    if sys.platform == "darwin":
        return Qt.Key.Key_BracketLeft, Qt.KeyboardModifier.MetaModifier
    return Qt.Key.Key_Left, Qt.KeyboardModifier.AltModifier


def _numbered(archive: SqliteHistory, header: SessionHeader, count: int) -> None:
    _lines(
        archive,
        header,
        [
            (timedelta(seconds=n), f"línea {n}", f"line {n}")
            for n in range(1, count + 1)
        ],
    )


ROW24_SAVED = (2, 4, 6)


@pytest.mark.row(24)
def test_row24_marks_on_the_right_edge_and_brackets_step_both_ways(
    qapp: QApplication, tmp_path: Path
) -> None:
    archive = _store(tmp_path / "history.db")
    header = _session(archive, "b", datetime(2026, 11, 29, 12, tzinfo=UTC), "Market")
    _numbered(archive, header, 7)
    for number in ROW24_SAVED:
        archive.add_mark(SessionMark("b", number, "sentence", f"saved-{number}", 0, 4))
    page = _page(archive)
    try:
        session = _open(page, "b")
        view = session.transcript
        drawn: list[int] = []
        for index in range(view.count()):
            view.scrollToItem(view.item(index))
            rect = view.visualItemRect(view.item(index))
            assert view.viewport().rect().contains(rect), "the row is on screen"
            image = view.viewport().grab().toImage()
            number = int(view.item(index).data(Qt.ItemDataRole.UserRole))
            mark = view._save_rect(number).toAlignedRect()
            assert rect.contains(mark)
            if any(
                image.pixelColor(x, y) != image.pixelColor(mark.left() - 4, y)
                for x in range(mark.left(), mark.right() + 1)
                for y in range(mark.top(), mark.bottom() + 1)
            ):
                drawn.append(number)
        assert drawn == list(ROW24_SAVED)

        _activate(page)
        view.setFocus()
        none = Qt.KeyboardModifier.NoModifier
        seen = []
        for key in (Qt.Key.Key_BracketRight,) * 3 + (Qt.Key.Key_BracketLeft,) * 3:
            _press(session, key, none)
            seen.append(_number(session))
        # Forward 2, 4, 6; back from 6 to 4, 2, then wrapping to 6.
        assert seen == [2, 4, 6, 4, 2, 6]
        assert seen[-1] == 6 and view.currentItem() is view.item(5)
    finally:
        page.close()
        archive.close()


ROW25_SESSIONS = 40
ROW25_LINES = 200
ROW25_AT = 150


def _many(archive: SqliteHistory) -> None:
    start = datetime(2026, 11, 29, 17, tzinfo=UTC)
    for number in range(ROW25_SESSIONS):
        header = _session(
            archive,
            f"s{number}",
            start - timedelta(minutes=number * 7),
            f"Lesson {number + 1}",
        )
        if number == 30:
            _numbered(archive, header, ROW25_LINES)


def test_row25_opened_at_a_line_is_tinted_and_alt_left_returns(
    qapp: QApplication, tmp_path: Path
) -> None:
    archive = _store(tmp_path / "history.db")
    _many(archive)
    page = _page(archive)
    if page.list.verticalScrollBar().maximum() == 0:
        # Linux's offscreen rows are 12 px: all 41 fit the 600 px page and
        # nothing scrolls. 450 px overflows them yet stays above the session
        # page's minimum height (about 400 px there); below it, opening the
        # session grows the window and Back's restored scroll is clamped.
        page.resize(900, 450)
        QApplication.processEvents()
    try:
        page.list.scrollToItem(
            _row(page, "s35"), QAbstractItemView.ScrollHint.PositionAtCenter
        )
        QApplication.processEvents()
        _click_row(page, "s35")
        bar = page.list.verticalScrollBar()
        assert bar.value() > 0
        where = bar.value()

        # Not crosswalk row 25: no production entry opens History at a line
        # yet (Words and the saved lists are wired by a later unit), so this
        # pins `open_session(id, line)`'s own contract only.
        assert page.open_session("s30", ROW25_AT)
        QApplication.processEvents()
        session = page.session
        assert session is not None and session.isVisible()
        view = session.transcript
        assert _number(session) == ROW25_AT
        current = view.currentItem()
        assert current is not None
        assert view.viewport().rect().contains(view.visualItemRect(current))
        tinted = [
            int(view.item(i).data(Qt.ItemDataRole.UserRole))
            for i in range(view.count())
            if view.item(i).background().style() != Qt.BrushStyle.NoBrush
        ]
        assert tinted == [ROW25_AT]
        _activate(page)
        view.setFocus()
        _press(session, *_back_key())
        assert page.session is None and page.list.isVisible()
        assert page.window().focusWidget() is page.list
        back = page.list.currentItem()
        assert back is not None
        assert back.data(Qt.ItemDataRole.UserRole) == "s35"
        assert bar.value() == where
    finally:
        page.close()
        archive.close()


@pytest.mark.row(25)
def test_row25_alt_left_returns_to_the_same_row_and_scroll(
    qapp: QApplication, tmp_path: Path
) -> None:
    """Back from a session the learner opened by double-click (Alt+Left)
    shows the index again with the same row selected and the list at the
    same scroll."""
    archive = _store(tmp_path / "history.db")
    _many(archive)
    page = _page(archive)
    try:
        bar = page.list.verticalScrollBar()
        # wheel the list part way down, then open a row that sits mid-view
        bar.setValue(bar.maximum() // 2)
        _flush()
        where = bar.value()
        mid = page.list.itemAt(page.list.viewport().rect().center())
        assert mid is not None
        selected = mid.data(Qt.ItemDataRole.UserRole)
        session = _open(page, selected)
        _activate(page)
        session.transcript.setFocus()
        _press(session, *_back_key())
        assert page.session is None and page.list.isVisible()
        assert page.window().focusWidget() is page.list
        back = page.list.currentItem()
        assert back is not None
        assert back.data(Qt.ItemDataRole.UserRole) == selected
        assert bar.value() == where
    finally:
        page.close()
        archive.close()


# A saved-line step: 16 ms (the frame rate's one frame, 1..100) so `[` and `]`
# feel immediate (crosswalk row 24); the app's own budget.
ROW24_STEP = budgets.HISTORY_SAVED_STEP
# A session opened at one line from a freshly opened store and painted with
# the line tinted: 150 ms (1..1,000), for the kept-session upper bound of
# 4,000 lines. The figure is crosswalk row 25's "within 150 ms from disk", but
# no production entry opens History at a line yet, so the row isn't claimed.
ROW25_FROM_DISK = Budget(
    "history_open_at_line_from_disk",
    150.0,
    "a kept 4,000-line session opened at one line from a fresh store, tinted",
)
TIMED_LINES = 4_000


@pytest.mark.row(24)
@pytest.mark.timing
def test_row24_a_step_is_within_16_ms(qapp: QApplication, tmp_path: Path) -> None:
    archive = _store(tmp_path / "history.db")
    header = _session(archive, "b", datetime(2026, 11, 29, 12, tzinfo=UTC), "Long")
    _numbered(archive, header, TIMED_LINES)
    for number in (1, 1_000, 2_000, 3_000, TIMED_LINES):
        archive.add_mark(SessionMark("b", number, "sentence", f"saved-{number}", 0, 4))
    page = _page(archive)
    try:
        session = _open(page, "b")
        _activate(page)
        session.transcript.setFocus()
        none = Qt.KeyboardModifier.NoModifier

        def step(key: Qt.Key) -> None:
            _press(session, key, none)
            session.transcript.viewport().repaint()

        within(
            ROW24_STEP,
            lambda: sampled(
                qapp,
                [lambda: step(Qt.Key.Key_BracketRight)] * 4
                + [lambda: step(Qt.Key.Key_BracketLeft)] * 4,
            ),
        )
        assert _number(session) in (1, 1_000, 2_000, 3_000, TIMED_LINES)
    finally:
        page.close()
        archive.close()


@pytest.mark.timing
def test_row25_open_at_a_line_from_disk_is_within_150_ms(
    qapp: QApplication, tmp_path: Path
) -> None:
    path = tmp_path / "history.db"
    archive = _store(path)
    header = _session(archive, "b", datetime(2026, 11, 29, 12, tzinfo=UTC), "Long")
    _numbered(archive, header, TIMED_LINES)
    archive.close()
    # Each try opens the store afresh, so nothing of the session is in memory.
    stores = [_store(path) for _ in range(5)]
    pages = [_page(store) for store in stores]
    at = TIMED_LINES - 500

    def open_at(page: HistoryPage) -> None:
        page.open_session("b", at)
        assert page.session is not None
        page.session.transcript.viewport().repaint()

    try:
        within(
            ROW25_FROM_DISK,
            lambda: sampled(
                qapp,
                [lambda page=page: open_at(page) for page in pages],  # type: ignore[misc]
                warm=False,
            ),
        )
        for page in pages:
            assert page.session is not None
            assert _number(page.session) == at
    finally:
        for page in pages:
            page.close()
        for store in stores:
            store.close()


ROW28_LINES = 4_000


@pytest.mark.row(28)
def test_row28_every_one_of_4000_lines_is_there_after_first_paint(
    qapp: QApplication, tmp_path: Path
) -> None:
    """The deterministic twin of `test_history_edits_timing.py`'s first paint."""
    path = tmp_path / "history.db"
    archive = _store(path)
    header = _session(archive, "b", datetime(2026, 11, 29, 12, tzinfo=UTC), "Long")
    _numbered(archive, header, ROW28_LINES)
    archive.close()
    fresh = _store(path)
    page = _page(fresh)
    try:
        session = _open(page, "b")
        view = session.transcript
        view.viewport().repaint()
        assert view.count() == ROW28_LINES
        assert [
            view.item(i).data(Qt.ItemDataRole.UserRole) for i in range(view.count())
        ] == list(range(1, ROW28_LINES + 1))
        assert all(
            f"línea {i + 1}\n" in view.item(i).text() for i in range(view.count())
        )
        QTest.keyClick(view, Qt.Key.Key_End)
        QApplication.processEvents()
        view.viewport().repaint()
        last = view.currentItem()
        assert last is not None and last.data(Qt.ItemDataRole.UserRole) == ROW28_LINES
        assert view.viewport().rect().intersects(view.visualItemRect(last))
        assert last.text().endswith(f"línea {ROW28_LINES}\n        line {ROW28_LINES}")
    finally:
        page.close()
        fresh.close()


@pytest.mark.row(22)
def test_row22_1000_sessions_build_once_and_scrolling_reads_nothing(
    qapp: QApplication, tmp_path: Path
) -> None:
    path = tmp_path / "history-1000.db"
    start = datetime(2026, 11, 29, 12, tzinfo=UTC)
    with closing(_store(Path(":memory:"))) as seed:
        for number in range(1000):
            _session(
                seed,
                f"session-{number}",
                start - timedelta(minutes=number * 7),
                f"Lesson {number + 1}",
            )
        save_history(seed, path)
    archive = _CountingHistory(path)
    page = HistoryPage(archive, now=NOW, zone=UTC_ZONE)
    try:
        page.resize(800, 500)
        page.show()
        QApplication.processEvents()
        page.list.viewport().repaint()
        assert page.list.count() >= 1000
        assert archive.calls == Counter(list_sessions=1)

        archive.calls.clear()
        middle = page.list.item(500)
        bar = page.list.verticalScrollBar()
        assert bar.maximum() > 20 * bar.singleStep()
        for step in range(1, 21):
            bar.setValue(step * bar.singleStep())
            page.list.viewport().repaint()
        assert bar.value() == 20 * bar.singleStep()
        assert archive.calls == Counter()
        assert page.list.item(500) is middle
    finally:
        page.close()
        archive.close()


def _listed(page: HistoryPage) -> list[str]:
    """The sessions the index lists now, top to bottom (headings left out)."""
    return [
        page.list.item(i).data(Qt.ItemDataRole.UserRole)
        for i in range(page.list.count())
        if page.list.item(i).data(Qt.ItemDataRole.UserRole)
    ]


def _type_search(page: HistoryPage, text: str) -> None:
    """Clear History's search field and type `text` into it, key by key."""
    page.search.setFocus()
    QTest.keyClick(page.search, Qt.Key.Key_A, Qt.KeyboardModifier.ControlModifier)
    QTest.keyClick(page.search, Qt.Key.Key_Backspace)
    QTest.keyClicks(page.search, text)
    QApplication.processEvents()


@pytest.mark.row(17)
def test_row17_typed_search_finds_a_name_a_note_and_a_line(
    qapp: QApplication, tmp_path: Path
) -> None:
    """Row 17: what the learner types into History's search finds a session
    by its name, by its note and by one of its lines - each query lists
    exactly its session."""
    archive = _store(tmp_path / "history.db")
    start = datetime(2026, 11, 29, 12, tzinfo=UTC)
    _session(archive, "named", start, "Cooking show")
    _session(archive, "noted", start - timedelta(hours=1), "Lesson two")
    archive.update_session("noted", notes="ask about pelicans")
    _session(
        archive, "lined", start - timedelta(hours=2), "Lesson three", line="volcano"
    )
    _session(archive, "combined", start - timedelta(hours=3), "Market")
    archive.update_session("combined", notes="Lesson")
    assert [item.id for item in archive.search_sessions("market lesson")] == [
        "combined"
    ]
    page = _page(archive)
    try:
        _activate(page)
        assert _listed(page) == ["named", "noted", "lined", "combined"]
        _type_search(page, "cooking")
        assert _listed(page) == ["named"]
        _type_search(page, "pelicans")
        assert _listed(page) == ["noted"]
        _type_search(page, "volcano")
        assert _listed(page) == ["lined"]
        _type_search(page, "market lesson")
        assert _listed(page) == ["combined"]
        _type_search(page, "")
        assert _listed(page) == ["named", "noted", "lined", "combined"]
    finally:
        page.close()
        archive.close()


@pytest.mark.row(17)
def test_row17_each_keystroke_runs_one_line_search(
    qapp: QApplication, tmp_path: Path
) -> None:
    """Row 17's deterministic twin of the 30 ms budget: each keystroke in
    History's search filters once - one line search per character typed."""
    archive = _CountingHistory(tmp_path / "history.db")
    _session(
        archive, "a", datetime(2026, 11, 29, 12, tzinfo=UTC), "Lesson", line="hola"
    )
    page = _page(archive)
    try:
        _activate(page)
        page.search.setFocus()
        archive.calls.clear()
        QTest.keyClicks(page.search, "lesso")
        QApplication.processEvents()
        assert archive.calls["search_match_kinds"] == 5
        assert archive.calls["search_lines"] == 0
        assert _listed(page) == ["a"]
    finally:
        page.close()
        archive.close()


def _fixed_session(archive: SqliteHistory) -> SessionHeader:
    """One session whose one line was heard as "la casa roja" and fixed to
    "la cosa roja" (`edit_line`, as the session's editor saves a fix)."""
    header = _session(archive, "f", datetime(2026, 11, 29, 12, tzinfo=UTC), "Market")
    archive.add_lines(
        header,
        [SessionLine("f", 1, header.started_at, "la casa roja", "the red house")],
    )
    archive.edit_line("f", 1, "la cosa roja", "the red thing", header.started_at)
    return header


@pytest.mark.row(101)
def test_row101_history_search_finds_the_misheard_and_the_fixed_word_and_says_which(
    qapp: QApplication, tmp_path: Path
) -> None:
    """Row 101 in History: typing the misheard word finds the session and
    says "In the line as heard"; typing the fixed word finds it too, "In the
    fix"."""
    archive = _store(tmp_path / "history.db")
    _fixed_session(archive)
    _session(archive, "other", datetime(2026, 11, 29, 10, tzinfo=UTC), "Other")
    page = _page(archive)
    try:
        _activate(page)
        _type_search(page, "casa")
        assert _listed(page) == ["f"]
        assert page.search_match.isVisible()
        assert page.search_match.text() == "In the line as heard"
        _type_search(page, "cosa")
        assert _listed(page) == ["f"]
        assert page.search_match.isVisible()
        assert page.search_match.text() == "In the fix"
    finally:
        page.close()
        archive.close()


@pytest.mark.row(101)
def test_row101_history_search_classifies_legacy_and_overlapping_fixes_per_line(
    qapp: QApplication, tmp_path: Path
) -> None:
    """Legacy fixes remain fixes, while an as-heard hit wins only on its row."""
    archive = _store(tmp_path / "history.db")
    start = datetime(2026, 11, 29, 12, tzinfo=UTC)
    header = _session(archive, "f", start, "Market")
    archive.add_lines(
        header,
        [
            SessionLine("f", 1, header.started_at, "plain", "", edited="legacy"),
            SessionLine("f", 2, header.started_at, "shared", ""),
            SessionLine("f", 3, header.started_at, "different", ""),
            SessionLine("f", 4, header.started_at, "both heard", ""),
        ],
    )
    archive.edit_line("f", 2, "shared fixed", "", header.started_at)
    archive.edit_line("f", 3, "both fix", "", header.started_at)
    archive.edit_line("f", 4, "unrelated correction", "", header.started_at)
    page = _page(archive)
    try:
        _activate(page)
        _type_search(page, "legacy")
        assert _listed(page) == ["f"]
        assert page.search_match.text() == "In the fix"

        # Line 2 matches both versions, but its as-heard match takes precedence.
        _type_search(page, "shared")
        assert _listed(page) == ["f"]
        assert page.search_match.text() == "In the line as heard"

        # Different rows can independently contribute both qualifiers.
        _type_search(page, "both")
        assert _listed(page) == ["f"]
        assert page.search_match.text() == "In the line as heard and the fix"
    finally:
        page.close()
        archive.close()


@pytest.mark.row(101)
def test_row101_session_find_finds_both_words_and_says_in_the_line_as_heard(
    qapp: QApplication, tmp_path: Path
) -> None:
    """Row 101 in a session: Ctrl+F, then the misheard word finds the fixed
    line and says "in the line as heard"; the fixed word finds it too."""
    archive = _store(tmp_path / "history.db")
    _fixed_session(archive)
    page = _page(archive)
    try:
        session = _open(page, "f")
        _activate(page)
        session.transcript.setFocus()
        QTest.keyClick(
            session.transcript, Qt.Key.Key_F, Qt.KeyboardModifier.ControlModifier
        )
        assert session.find_box.hasFocus()
        QTest.keyClicks(session.find_box, "casa")
        assert session.count.text() == "1 line · in the line as heard"
        assert session.transcript.currentRow() == 0
        QTest.keyClick(
            session.find_box, Qt.Key.Key_A, Qt.KeyboardModifier.ControlModifier
        )
        QTest.keyClicks(session.find_box, "cosa")
        assert session.count.text() == "1 line"
        assert session.transcript.currentRow() == 0
    finally:
        page.close()
        archive.close()


def _heard_session(archive: SqliteHistory, *, saved: bool = False) -> SessionHeader:
    """One session whose one line was heard as "la casa roja" and not fixed;
    with ``saved``, that line is also a saved sentence of the session."""
    header = _session(archive, "f", datetime(2026, 11, 29, 12, tzinfo=UTC), "Market")
    archive.add_lines(
        header,
        [
            SessionLine(
                "f",
                1,
                header.started_at,
                "la casa roja",
                "the red house",
                spoken_language="es",
            )
        ],
    )
    if saved:
        archive.add_mark(SessionMark("f", 1, "sentence", "saved-f1", 0, 12))
    return header


def _press_e(page: HistoryPage, session: SessionPage) -> None:
    """Select the line by clicking it, then press E, as the learner does."""
    _activate(page)
    item = session.transcript.item(0)
    QTest.mouseClick(
        session.transcript.viewport(),
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier,
        session.transcript.visualItemRect(item).center(),
    )
    assert session.transcript.currentRow() == 0
    QTest.keyClick(session.transcript, Qt.Key.Key_E)
    _flush()


def _type_fix(session: SessionPage, text: str) -> None:
    """Replace the editor's text by typing, then press Save edit.

    The brief says Ctrl+Enter; nothing binds it (only the Save edit button
    saves), so the test clicks the button.  Text is ASCII: ``keyClicks``
    aborts on non-ASCII here."""
    QTest.keyClick(
        session.editor_original, Qt.Key.Key_A, Qt.KeyboardModifier.ControlModifier
    )
    QTest.keyClick(session.editor_original, Qt.Key.Key_Backspace)
    QTest.keyClicks(session.editor_original, text)
    QTest.mouseClick(session.save_edit, Qt.MouseButton.LeftButton)
    _flush()


@pytest.fixture
def edit_learner(qapp: QApplication, tmp_path: Path) -> Iterator[LearningTools]:
    store = SqliteLearningStore(tmp_path / "learning.sqlite")
    learner = LearningTools(
        Vocabulary(store, lambda *_: None, "unknown", Clock()),
        EnglishDictionary(english_sample()),
        pack="es",
    )
    try:
        yield learner
    finally:
        store.close()


@pytest.mark.row(97)
def test_row97_e_saves_the_line_and_opens_the_editor_ticked_with_as_heard_beneath(
    qapp: QApplication, tmp_path: Path, edit_learner: LearningTools
) -> None:
    """Row 97: E on a selected line saves it as a sentence once and opens the
    editor, "Also fix it in the transcript" ticked, "As heard: ..." beneath
    the text being fixed."""
    archive = _store(tmp_path / "history.db")
    _heard_session(archive)
    vocabulary = edit_learner.vocabulary
    partial = vocabulary.save_sentence(
        (SentencePart("casa", "house"),), "casa", "house", "en", "f", 1
    )
    page = _page(
        archive, learner=edit_learner, saved_sentences=vocabulary.sentences_saved_in
    )
    try:
        session = _open(page, "f")
        assert not session.editor.isVisible()
        _press_e(page, session)
        (whole,) = [s for s in vocabulary.sentences_saved_in("f") if s.id != partial.id]
        assert (whole.line_number, whole.heard_original, whole.heard_translation) == (
            1,
            "la casa roja",
            "the red house",
        )
        assert whole.original == "la casa roja"
        assert session.transcript.item(0).data(Qt.ItemDataRole.UserRole + 1)
        assert session.editor.isVisible()
        assert session.editor_original.hasFocus()
        assert session.editor_original.text() == "la casa roja"
        assert session.editor_translation.text() == "the red house"
        assert session.fix_transcript.isVisible()
        assert session.fix_transcript.isChecked()
        assert session.as_heard.isVisible()
        assert session.as_heard.text() == "As heard: la casa roja"
        assert session.as_heard.geometry().top() > (
            session.editor_original.geometry().bottom()
        )
        session.edit_line.click()
        assert {s.id for s in vocabulary.sentences_saved_in("f")} == {
            whole.id,
            partial.id,
        }
    finally:
        page.close()
        archive.close()


@pytest.mark.row(98)
def test_row98_fixed_line_shows_its_mark_and_the_mark_tells_the_line_as_heard(
    qapp: QApplication, tmp_path: Path
) -> None:
    """Row 98: a fix typed in the editor shows on the line with the Edited
    mark, whose tooltip gives the line as heard; reopened from disk, the same."""
    path = tmp_path / "history.db"
    archive = _store(path)
    _heard_session(archive)
    page = _page(archive)
    try:
        session = _open(page, "f")
        _press_e(page, session)
        _type_fix(session, "la cosa roja")
        assert not session.editor.isVisible()
        line = session.transcript.item(0)
        assert line.text().split("\n")[0].endswith("la cosa roja · Edited")
        assert line.toolTip() == "Line as heard: la casa roja"
    finally:
        page.close()
        archive.close()
    reopened = _store(path)
    try:
        (row,) = reopened.open_at("f", 1)
        assert (row.original, row.edited_original) == ("la casa roja", "la cosa roja")
        page = _page(reopened)
        try:
            session = _open(page, "f")
            line = session.transcript.item(0)
            assert line.text().split("\n")[0].endswith("la cosa roja · Edited")
            assert line.toolTip() == "Line as heard: la casa roja"
        finally:
            page.close()
    finally:
        reopened.close()


@pytest.mark.row(98)
def test_row98_the_saved_card_carries_the_same_mark(
    qapp: QApplication, tmp_path: Path
) -> None:
    """Row 98, the saved card: a saved line fixed with E shows the fix and
    the Edited mark on its card in the session's saved list, at once and
    when the session is opened again."""
    path = tmp_path / "history.db"
    archive = _store(path)
    _heard_session(archive, saved=True)
    page = _page(archive)
    try:
        session = _open(page, "f")
        assert _texts(session.saved) == ["la casa roja\nthe red house"]
        _press_e(page, session)
        _type_fix(session, "la cosa roja")
        assert _texts(session.saved) == ["la cosa roja\nthe red house · Edited"]
    finally:
        page.close()
        archive.close()
    reopened = _store(path)
    page = _page(reopened)
    try:
        session = _open(page, "f")
        assert _texts(session.saved) == ["la cosa roja\nthe red house · Edited"]
    finally:
        page.close()
        reopened.close()


def _raw_lines(path: Path) -> list[tuple[object, ...]]:
    """The ``lines`` table's rows exactly as stored, read beside the app."""
    with sqlite3.connect(path) as db:
        return db.execute("SELECT * FROM lines ORDER BY session_id, number").fetchall()


def _first_line(session: SessionPage) -> str:
    return session.transcript.item(0).text()


@pytest.mark.row(99)
def test_row99_show_as_heard_and_show_the_fix_toggle_and_lines_stay_byte_for_byte(
    qapp: QApplication, tmp_path: Path
) -> None:
    """Row 99: one press of Show as heard draws the line as heard and the
    button says Show the fix; a second press returns the fix.  ``lines`` is
    the same on disk before, between and after."""
    path = tmp_path / "history.db"
    archive = _store(path)
    _fixed_session(archive)
    stored = _raw_lines(path)
    assert [row[3] for row in stored] == ["la casa roja"]
    page = _page(archive)
    try:
        session = _open(page, "f")
        _activate(page)
        item = session.transcript.item(0)
        QTest.mouseClick(
            session.transcript.viewport(),
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
            session.transcript.visualItemRect(item).center(),
        )
        assert session.show_as_heard.isVisible()
        assert session.show_as_heard.isEnabled()
        assert session.show_as_heard.text() == "Show as heard"
        assert _first_line(session).split("\n")[0].endswith("la cosa roja · Edited")
        QTest.mouseClick(session.show_as_heard, Qt.MouseButton.LeftButton)
        _flush()
        assert _first_line(session).split("\n")[0].endswith("la casa roja · Edited")
        assert _first_line(session).endswith("the red house")
        assert session.show_as_heard.text() == "Show the fix"
        assert _raw_lines(path) == stored
        QTest.mouseClick(session.show_as_heard, Qt.MouseButton.LeftButton)
        _flush()
        assert _first_line(session).split("\n")[0].endswith("la cosa roja · Edited")
        assert _first_line(session).endswith("the red thing")
        assert session.show_as_heard.text() == "Show as heard"
        assert _raw_lines(path) == stored
    finally:
        page.close()
        archive.close()
    assert _raw_lines(path) == stored


@pytest.mark.row(100)
def test_row100_unticked_edit_keeps_the_line_as_heard_and_lights_the_saved_card(
    qapp: QApplication, tmp_path: Path, edit_learner: LearningTools
) -> None:
    """Row 100: with "Also fix it in the transcript" unticked, a saved edit
    leaves the line as heard with its bookmark and a small "edited copy"
    mark, and the saved card takes the same mark; nothing is fixed on disk."""
    path = tmp_path / "history.db"
    archive = _store(path)
    header = _heard_session(archive, saved=True)
    archive.add_lines(
        header, [SessionLine("f", 2, header.started_at, "otra línea", "another line")]
    )
    stored = _raw_lines(path)
    vocabulary = edit_learner.vocabulary
    whole = vocabulary.save_sentence(
        (SentencePart("la casa roja", "the red house"),),
        "la casa roja",
        "the red house",
        "en",
        "f",
        1,
    )
    page = _page(
        archive, learner=edit_learner, saved_sentences=vocabulary.sentences_saved_in
    )
    try:
        session = _open(page, "f")
        _press_e(page, session)
        # Untick from the keyboard: the box spans the panel, so its middle
        # is past the clickable label.
        session.fix_transcript.setFocus()
        QTest.keyClick(session.fix_transcript, Qt.Key.Key_Space)
        assert not session.fix_transcript.isChecked()
        session.transcript.setCurrentRow(1)
        selected = session.transcript.currentItem()
        assert selected is not None
        other_line = selected.text()
        _type_fix(session, "la cosa roja")
        (corrected,) = vocabulary.sentences_saved_in("f")
        assert (corrected.id, corrected.line_number) == (whole.id, 1)
        assert (corrected.original, corrected.heard_original) == (
            "la cosa roja",
            "la casa roja",
        )
        assert session.transcript.item(1).text() == other_line
        line = _first_line(session)
        assert line.split("\n")[0].endswith("la casa roja")
        assert line.endswith(" · edited copy")
        assert "Edited" not in line
        assert session.transcript.item(0).toolTip() == (
            "The saved copy was edited; the transcript stays as heard."
        )
        assert _texts(session.saved) == ["la cosa roja\nthe red house · edited copy"]
        assert [mark.line for mark in archive.marks("f")] == [1]
    finally:
        page.close()
        archive.close()
    assert _raw_lines(path) == stored
    reopened = _store(path)
    try:
        (row,) = reopened.open_at("f", 1, limit=1)
        assert (row.original, row.edited_original) == ("la casa roja", None)
    finally:
        reopened.close()
    saved_again = SqliteLearningStore(tmp_path / "learning.sqlite")
    try:
        stored_sentence = saved_again.saved_sentence_at("f", 1)
        assert stored_sentence is not None
        assert (stored_sentence.id, stored_sentence.original) == (
            whole.id,
            "la cosa roja",
        )
    finally:
        saved_again.close()


def test_day_headers_use_locale_date_and_midnight_session_groups_on_start_day(
    qapp: QApplication, tmp_path: Path
) -> None:
    """Day headers format dates with Qt's locale (Today/Yesterday + date,
    then date alone) and a midnight-crossing session belongs to its start day."""
    now = datetime(2026, 12, 10, 18, 0, tzinfo=UTC)
    archive = SqliteHistory(
        tmp_path / "history.db", rules=Retention(KeepFor.FOREVER), now=now
    )
    rows = (
        (
            "today",
            datetime(2026, 12, 10, 10, 0, tzinfo=UTC),
            datetime(2026, 12, 10, 10, 49, tzinfo=UTC),
            "Morning study",
        ),
        (
            "midnight",
            datetime(2026, 12, 9, 23, 40, tzinfo=UTC),
            datetime(2026, 12, 10, 0, 15, tzinfo=UTC),
            "Late stream",
        ),
        (
            "yesterday",
            datetime(2026, 12, 9, 18, 30, tzinfo=UTC),
            datetime(2026, 12, 9, 19, 12, tzinfo=UTC),
            "Evening vlog",
        ),
        (
            "older",
            datetime(2026, 12, 7, 20, 0, tzinfo=UTC),
            datetime(2026, 12, 7, 21, 35, tzinfo=UTC),
            "Monday match",
        ),
    )
    for session_id, started, ended, title in rows:
        archive.add_session(
            SessionHeader(
                session_id,
                started.isoformat(),
                ended.isoformat(),
                "video",
                "Video player",
                "ja",
                title,
                "",
                True,
            )
        )

    previous_locale = QLocale()
    try:
        for locale in (previous_locale, QLocale("de_DE")):
            QLocale.setDefault(locale)
            page = HistoryPage(archive, now=now, zone=UTC_ZONE)
            try:
                ids = [
                    page.list.item(i).data(Qt.ItemDataRole.UserRole)
                    for i in range(page.list.count())
                ]
                texts = [page.list.item(i).text() for i in range(page.list.count())]
                assert ids == [
                    None,
                    "today",
                    None,
                    "midnight",
                    "yesterday",
                    None,
                    "older",
                ]
                assert texts[0] == (
                    f"Today · {locale.toString(QDate(2026, 12, 10), QLocale.FormatType.LongFormat)}"
                )
                assert texts[2] == (
                    f"Yesterday · {locale.toString(QDate(2026, 12, 9), QLocale.FormatType.LongFormat)}"
                )
                assert texts[5] == locale.toString(
                    QDate(2026, 12, 7), QLocale.FormatType.LongFormat
                )
            finally:
                page.close()
    finally:
        QLocale.setDefault(previous_locale)
        archive.close()


def test_row_shows_time_range_length_live_now_note_key_words_and_searches_app(
    qapp: QApplication, tmp_path: Path
) -> None:
    """Each row shows time range, title, length or Live now, app, languages,
    and stored note/key words; search matches app alongside title, note,
    key words and transcript lines."""
    now = datetime(2026, 12, 10, 21, 30, tzinfo=UTC)
    archive = SqliteHistory(
        tmp_path / "history.db", rules=Retention(KeepFor.FOREVER), now=now
    )
    archive.add_session(
        SessionHeader(
            "live",
            datetime(2026, 12, 10, 21, 2, tzinfo=UTC).isoformat(),
            None,
            "browser",
            "YouTube",
            "ja,en",
            "Cooking stream",
            "",
            True,
            "カレー",
        )
    )
    archive.add_session(
        SessionHeader(
            "vlog",
            datetime(2026, 12, 9, 20, 15, tzinfo=UTC).isoformat(),
            datetime(2026, 12, 9, 21, 4, tzinfo=UTC).isoformat(),
            "video",
            "Video player",
            "zh",
            "Street food vlog",
            "Hotpot words",
            True,
            "火锅, 排队",
        )
    )
    archive.add_session(
        SessionHeader(
            "match",
            datetime(2026, 12, 7, 22, 10, tzinfo=UTC).isoformat(),
            datetime(2026, 12, 7, 23, 45, tzinfo=UTC).isoformat(),
            "game",
            "Game",
            "ja",
            "Ranked match",
            "",
            True,
            "",
        )
    )
    _spoken_languages(archive, "live", ["ja"] * 11 + ["en"] * 10)
    _spoken_languages(archive, "vlog", ["zh"])
    _spoken_languages(archive, "match", ["ja"])
    page = HistoryPage(archive, now=now, zone=UTC_ZONE)
    page.resize(900, 600)
    page.show()
    QApplication.processEvents()
    try:
        live_parts = _row(page, "live").text().split(" · ")
        assert live_parts == [
            _short_time(21, 2),
            "Cooking stream",
            "Live now",
            "YouTube",
            "Japanese, English",
            "カレー",
        ]
        vlog_parts = _row(page, "vlog").text().split(" · ")
        assert vlog_parts == [
            f"{_short_time(20, 15)}-{_short_time(21, 4)}",
            "Street food vlog",
            "49 min",
            "Video player",
            "Mandarin",
            "Hotpot words",
            "火锅, 排队",
        ]
        match_parts = _row(page, "match").text().split(" · ")
        assert match_parts == [
            f"{_short_time(22, 10)}-{_short_time(23, 45)}",
            "Ranked match",
            "1 h 35 min",
            "Game",
            "Japanese",
        ]
        # Rows with note and key-word chips take more vertical room than plain ones.
        vlog_height = page.list.visualItemRect(_row(page, "vlog")).height()
        match_height = page.list.visualItemRect(_row(page, "match")).height()
        day_height = page.list.visualItemRect(page.list.item(0)).height()
        assert vlog_height > match_height > day_height

        _activate(page)
        _type_search(page, "youtube")
        assert _listed(page) == ["live"]
        _type_search(page, "hotpot")
        assert _listed(page) == ["vlog"]
        page.search.setText("排队")
        QApplication.processEvents()
        assert _listed(page) == ["vlog"]
        _type_search(page, "ranked")
        assert _listed(page) == ["match"]
    finally:
        page.close()
        archive.close()


@pytest.mark.row(97)
def test_row97_session_e_guarded_in_text_inputs_and_editor_cancel_esc_ctrl_enter_restore(
    qapp: QApplication, tmp_path: Path, edit_learner: LearningTools
) -> None:
    """Row 97 polish: E does not hijack text inputs; editor supports Cancel, Esc,
    Ctrl+Enter, and Back to as heard while leaving the lines table untouched."""
    path = tmp_path / "history.db"
    archive = _store(path)
    _heard_session(archive)
    stored = _raw_lines(path)
    vocabulary = edit_learner.vocabulary
    page = _page(
        archive, learner=edit_learner, saved_sentences=vocabulary.sentences_saved_in
    )
    try:
        session = _open(page, "f")
        _activate(page)
        session.transcript.setCurrentRow(0)

        # Typing 'e' in text inputs inserts 'e' and never opens the line editor.
        for field in (session.find_box, session.title, session.key_words.add_input):
            field.clear()
            field.setFocus()
            QTest.keyClick(field, Qt.Key.Key_E)
            _flush()
            assert not session.editor.isVisible()
            assert field.text() == "e"
            field.clear()
        session.notes.clear()
        session.notes.setFocus()
        QTest.keyClick(session.notes, Qt.Key.Key_E)
        _flush()
        assert not session.editor.isVisible()
        assert session.notes.toPlainText() == "e"

        # Open editor with E on transcript; Cancel and Esc dismiss cleanly.
        _press_e(page, session)
        assert session.editor.isVisible()
        assert session.cancel_edit.isVisible()
        assert not session.restore_edit.isVisible()
        session.editor_original.setText("temporary")
        QTest.keyClick(session.editor_original, Qt.Key.Key_Escape)
        _flush()
        assert not session.editor.isVisible()
        assert "la casa roja" in _first_line(session)

        _press_e(page, session)
        QTest.mouseClick(session.cancel_edit, Qt.MouseButton.LeftButton)
        _flush()
        assert not session.editor.isVisible()

        # Ctrl+Enter saves the fix; Back to as heard restores both archive and saved sentence.
        _press_e(page, session)
        session.editor_original.setText("la cosa roja")
        QTest.keyClick(
            session.editor_original,
            Qt.Key.Key_Return,
            Qt.KeyboardModifier.ControlModifier,
        )
        _flush()
        assert not session.editor.isVisible()
        assert "la cosa roja · Edited" in _first_line(session)

        _press_e(page, session)
        assert session.restore_edit.isVisible()
        QTest.mouseClick(session.restore_edit, Qt.MouseButton.LeftButton)
        _flush()
        assert not session.editor.isVisible()
        assert "la casa roja" in _first_line(session)
        assert "Edited" not in _first_line(session)
        (sentence,) = vocabulary.sentences_saved_in("f")
        assert not sentence.edited and sentence.original == "la casa roja"
    finally:
        page.close()
        archive.close()
    assert _raw_lines(path) == stored


@pytest.mark.row(100)
def test_row100_session_clicking_edited_copy_reveals_and_lights_saved_card(
    qapp: QApplication, tmp_path: Path, edit_learner: LearningTools
) -> None:
    """Row 100 polish: clicking 'edited copy' in SessionPage's heading opens the
    Saved rail and selects and lights the corresponding saved card."""
    from typing import cast

    from PySide6.QtCore import QPoint

    from polyglotic_desktop.ui_next.transcript_window import PAD

    archive = _store(tmp_path / "history.db")
    _heard_session(archive, saved=True)
    vocabulary = edit_learner.vocabulary
    vocabulary.save_sentence(
        (SentencePart("la casa roja", "the red house"),),
        "la casa roja",
        "the red house",
        "en",
        "f",
        1,
    )
    page = _page(
        archive, learner=edit_learner, saved_sentences=vocabulary.sentences_saved_in
    )
    try:
        session = _open(page, "f")
        _press_e(page, session)
        session.fix_transcript.setChecked(False)
        _type_fix(session, "la cosa roja")
        # Close the Saved rail so clicking "edited copy" proves it opens and lights the card.
        if session._saved_open:
            session._show_tab(False)
        assert not session._saved_open
        session.transcript.repaint()
        line, rect = session.transcript.placed[0]
        heading = session.transcript._heading(line)
        text = heading.layout.text()
        assert "edited copy" in text
        index = text.index("edited copy") + len("edited copy") // 2
        x, _ = cast(tuple[float, int], heading.layout.lineAt(0).cursorToX(index))
        pos = QPoint(round(PAD + x), round(rect.top() + heading.height / 2))

        QTest.mouseClick(session.transcript, Qt.MouseButton.LeftButton, pos=pos)
        _flush()
        assert session._saved_open
        assert session.saved.currentRow() == 0
        assert session.saved.item(0).background().color().name() == "#fff1a8"
    finally:
        page.close()
        archive.close()


@pytest.mark.row(101)
def test_row101_session_find_checks_translation_plurals_and_avoids_false_as_heard(
    qapp: QApplication, tmp_path: Path
) -> None:
    """Row 101 polish: singular/plural line counts, translation-only as-heard hits,
    no false as-heard on unchanged shared words, and per-row qualifier on Enter."""
    archive = _store(tmp_path / "history.db")
    header = _fixed_session(archive)
    archive.add_lines(
        header,
        [
            SessionLine(
                "f",
                2,
                header.started_at,
                "otra frase",
                "the blue house",
            )
        ],
    )
    archive.edit_line("f", 2, "otra frase", "the blue home", header.started_at)
    page = _page(archive)
    try:
        session = _open(page, "f")
        # Shared unchanged word in an edited line must NOT say "in the line as heard".
        session.find_box.setText("roja")
        assert session.count.text() == "1 line"

        # Translation-only edit matches as-heard translation and says "in the line as heard".
        session.find_box.setText("house")
        assert session.count.text() == "2 lines · in the line as heard"

        # Fixed translation does not say "in the line as heard".
        session.find_box.setText("home")
        assert session.count.text() == "1 line"
    finally:
        page.close()
        archive.close()
