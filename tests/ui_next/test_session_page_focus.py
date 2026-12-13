"""Opening a kept session shows no window of its own (2040).

The suggested key word's "Keep key word" button was made without a parent
and shown before the page's layout gave it one, so Qt showed it for a moment
as a top-level window. That window took the focus from the main window, and
the session's window shortcuts (Back, ``[``, ``]``, E, Ctrl+F) stayed dead
until the learner clicked the main window.

Each test builds the page through the app's route: a shown main window with
History in it, and ``HistoryPage.open_session``.
"""

from datetime import UTC, datetime, timedelta

from PySide6.QtCore import QEvent, QObject
from PySide6.QtGui import QAction, QKeySequence
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QWidget

from polyglotic_desktop.adapters.sqlite_history import SqliteHistory
from polyglotic_desktop.core.history import KeepFor, Retention
from polyglotic_desktop.ports.history import SessionHeader, SessionLine
from polyglotic_desktop.ui_next.history_page import HistoryPage
from polyglotic_desktop.ui_next.main_window import MainWindow


class _WindowShows(QObject):
    """Records every widget that is shown as a window of its own."""

    def __init__(self) -> None:
        super().__init__()
        self.shown: list[QWidget] = []

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if (
            event.type() == QEvent.Type.Show
            and isinstance(watched, QWidget)
            and watched.isWindow()
        ):
            self.shown.append(watched)
        return False


def _app_with_a_kept_session(qapp, tmp_path, first_line: str):
    archive = SqliteHistory(
        tmp_path / "history.db",
        rules=Retention(KeepFor.FOREVER),
        now=datetime(2026, 11, 29, tzinfo=UTC),
    )
    start = datetime(2026, 11, 29, 12, tzinfo=UTC)
    header = SessionHeader(
        "one",
        start.isoformat(),
        (start + timedelta(minutes=4)).isoformat(),
        "video",
        "player",
        "es,en",
        "Lesson",
        "",
        True,
        "",
    )
    archive.add_session(header)
    archive.add_lines(
        header,
        [
            SessionLine("one", 0, header.started_at, first_line, "meaning"),
            SessionLine("one", 1, header.started_at, "segunda línea", "second"),
        ],
    )
    history = HistoryPage(archive)
    window = MainWindow(QAction("Quit"))
    window.add_page("home", "Home", QWidget())
    window.add_history_page(history, history_kept=True)
    window.go_to("history")
    window.resize(1000, 740)
    window.show()
    window.activateWindow()
    qapp.processEvents()
    assert QApplication.activeWindow() is window
    return window, history


def test_opening_a_kept_session_shows_no_window_but_the_main_one(qapp, tmp_path):
    window, history = _app_with_a_kept_session(qapp, tmp_path, "hola amigos")
    shows = _WindowShows()
    qapp.installEventFilter(shows)
    try:
        assert history.open_session("one")
        qapp.processEvents()
    finally:
        qapp.removeEventFilter(shows)

    session = history.session
    assert session is not None
    assert [w for w in shows.shown if w is not window] == [session]
    assert session.isWindow() and not session.key_words.add_button.isWindow()
    assert session.key_words.add_button.window() is session
    assert QApplication.activeWindow() is session


def test_back_works_by_key_right_after_opening_a_session(qapp, tmp_path):
    window, history = _app_with_a_kept_session(qapp, tmp_path, "hola amigos")
    assert history.open_session("one")
    qapp.processEvents()
    session = history.session
    assert session is not None and session.isVisible()

    # The platform's Back shortcut goes to the active Transcript window.
    back = QKeySequence.keyBindings(QKeySequence.StandardKey.Back)[0][0]
    target = QApplication.focusWidget() or session
    QTest.keyClick(target, back.key(), back.keyboardModifiers())
    qapp.processEvents()

    assert history.session is None and history.list.isVisible()
    assert QApplication.activeWindow() is window


def test_the_keep_key_word_button_still_shows_only_with_a_suggestion(qapp, tmp_path):
    _window, history = _app_with_a_kept_session(qapp, tmp_path, "hola amigos")
    assert history.open_session("one")
    qapp.processEvents()
    with_word = history.session
    assert with_word is not None
    with_word.saved_tab.click()
    assert with_word.key_words.add_button.isVisible()
    assert with_word.key_words.add_button.window() is with_word
    assert not with_word.key_words.add_button.isEnabled()
    with_word.key_words.add_input.setText("hola")
    assert with_word.key_words.add_button.isEnabled()
    with_word.key_words.add_button.click()
    assert with_word.key_words.words() == ("hola",)
    assert not with_word.key_words.add_button.isEnabled()

    window_no, history_no = _app_with_a_kept_session(qapp, tmp_path / "none", "... !?")
    assert history_no.open_session("one")
    qapp.processEvents()
    without = history_no.session
    assert without is not None
    without.saved_tab.click()
    assert without.key_words.words() == ()
    assert not without.key_words.add_button.isEnabled()
    assert without.key_words.add_button.window() is without
    assert without.key_words.add_button.window() is not window_no
