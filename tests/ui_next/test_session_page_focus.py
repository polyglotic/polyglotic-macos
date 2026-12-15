"""Opening a kept session shows no window of its own (2040).

The suggested key word's "Keep key word" button was made without a parent
and shown before the page's layout gave it one, so Qt showed it for a moment
as a top-level window. That window took the focus from the main window, and
the session's window shortcuts (Back, ``[``, ``]``, E, Ctrl+F) stayed dead
until the learner clicked the main window.

Each test builds the page through the app's route: a shown main window with
History in it, and ``HistoryPage.open_session``.
"""

import sys
from datetime import UTC, datetime, timedelta

from PySide6.QtCore import QEvent, QObject, Qt
from PySide6.QtGui import QAction, QKeyEvent
from PySide6.QtTest import QSignalSpy, QTest
from PySide6.QtWidgets import (
    QApplication,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QWidget,
)
from tests.lexicon.sample import chinese_sample
from tests.ui.fakes import tools_for

from polyglotic_desktop.adapters.sqlite_history import SqliteHistory
from polyglotic_desktop.core.history import KeepFor, Retention
from polyglotic_desktop.core.lexicon.chinese import ChineseDictionary
from polyglotic_desktop.ports.history import SessionHeader, SessionLine, SessionMark
from polyglotic_desktop.ui_next.history_page import HistoryPage
from polyglotic_desktop.ui_next.main_window import MainWindow
from polyglotic_desktop.ui_next.session_words import SessionWord, SessionWordRow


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
    assert [w for w in shows.shown if w is not window] == []
    assert not session.isWindow() and not session.key_words.add_button.isWindow()
    assert session.window() is window
    assert session.key_words.add_button.window() is window
    assert QApplication.activeWindow() is window


def test_back_works_by_key_right_after_opening_a_session(qapp, tmp_path):
    window, history = _app_with_a_kept_session(qapp, tmp_path, "hola amigos")
    assert history.open_session("one")
    qapp.processEvents()
    session = history.session
    assert session is not None and session.isVisible()

    # Dispatch Polyglotic's documented WindowAction.BACK key (⌃[ /
    # MetaModifier + Key_BracketLeft on macOS; Alt+Left elsewhere) rather than
    # QKeySequence.StandardKey.Back, which on macOS resolves to ⌘[ / ⌘← and
    # collides with SessionPage's Previous caption (Ctrl+[) and editing chords.
    back_key, back_mods = (
        (Qt.Key.Key_BracketLeft, Qt.KeyboardModifier.MetaModifier)
        if sys.platform == "darwin"
        else (Qt.Key.Key_Left, Qt.KeyboardModifier.AltModifier)
    )
    target = QApplication.focusWidget() or session
    QTest.keyClick(target, back_key, back_mods)
    qapp.processEvents()

    assert history.session is None and history.list.isVisible()
    assert QApplication.activeWindow() is window
    assert window.focusWidget() is history.list


def test_the_keep_key_word_button_still_shows_only_with_a_suggestion(qapp, tmp_path):
    _window, history = _app_with_a_kept_session(qapp, tmp_path, "hola amigos")
    assert history.open_session("one")
    qapp.processEvents()
    with_word = history.session
    assert with_word is not None
    with_word.saved_tab.click()
    assert with_word.key_words.add_button.isVisible()
    assert with_word.key_words.add_button.window() is _window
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
    assert without.key_words.add_button.window() is window_no


class _SuppressNativeReturn(QObject):
    """Simulate Cocoa QListWidget not activating items on Return/Enter."""

    def __init__(self) -> None:
        super().__init__()
        self.swallowed = 0

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if (
            event.type() == QEvent.Type.KeyPress
            and isinstance(event, QKeyEvent)
            and event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter)
        ):
            self.swallowed += 1
            event.accept()
            return True
        return False


def _install_cocoa_return_guard(
    listing: QListWidget, owner: QObject
) -> _SuppressNativeReturn:
    """Place a Return/Enter suppressor beneath `owner`'s real eventFilter.

    Qt invokes object event filters in LIFO order, so `owner.eventFilter` runs
    first; only Return/Enter presses it fails to handle reach the suppressor,
    mirroring Cocoa's QListWidget which never emits itemActivated on Return.
    """
    guard = _SuppressNativeReturn()
    listing.removeEventFilter(owner)
    listing.installEventFilter(guard)
    listing.installEventFilter(owner)
    return guard


def test_history_list_return_and_keypad_enter_activate_once_without_native_activation(
    qapp, tmp_path
):
    window, history = _app_with_a_kept_session(qapp, tmp_path, "hola amigos")
    listing = history.list
    guard = _install_cocoa_return_guard(listing, history)
    try:

        def session_row() -> QListWidgetItem:
            return next(
                listing.item(i)
                for i in range(listing.count())
                if listing.item(i).data(Qt.ItemDataRole.UserRole) == "one"
            )

        heading = listing.item(0)
        assert heading is not None and heading.flags() == Qt.ItemFlag.NoItemFlags
        activated = QSignalSpy(listing.itemActivated)

        # Disabled section heading never activates on Return.
        listing.setFocus()
        listing.setCurrentItem(heading)
        QTest.keyClick(listing, Qt.Key.Key_Return)
        qapp.processEvents()
        assert activated.count() == 0 and history.session is None

        # Modified Return (Ctrl+Return) is ignored on a session row.
        listing.setCurrentItem(session_row())
        QTest.keyClick(listing, Qt.Key.Key_Return, Qt.KeyboardModifier.ControlModifier)
        qapp.processEvents()
        assert activated.count() == 0 and history.session is None

        # Inline rename (`self._editing`) keeps Return for committing the title.
        history.rename_session("one")
        qapp.processEvents()
        assert history._editing
        editor = listing.findChild(QLineEdit)
        assert editor is not None
        editor.setText("Renamed")
        QTest.keyClick(editor, Qt.Key.Key_Return)
        qapp.processEvents()
        assert not history._editing
        assert history.session is None
        assert activated.count() == 0
        updated = history.archive.get_session("one")
        assert updated is not None and updated.title == "Renamed"

        # Bare Return activates once through HistoryPage.eventFilter, never reaching
        # the suppressed native QListWidget path.
        guard.swallowed = 0
        listing.setFocus()
        listing.setCurrentItem(session_row())
        QTest.keyClick(listing, Qt.Key.Key_Return)
        qapp.processEvents()
        assert activated.count() == 1
        assert guard.swallowed == 0
        assert history.session is not None and history.session.header.id == "one"
        history.session.back.click()
        qapp.processEvents()
        assert history.session is None

        # Keypad Enter activates once too.
        listing.setFocus()
        listing.setCurrentItem(session_row())
        QTest.keyClick(listing, Qt.Key.Key_Enter, Qt.KeyboardModifier.KeypadModifier)
        qapp.processEvents()
        assert activated.count() == 2
        assert guard.swallowed == 0
        assert history.session is not None and history.session.header.id == "one"
        history.session.back.click()
        qapp.processEvents()

        # Without the suppressor, native QListWidget must not double-activate.
        listing.removeEventFilter(guard)
        listing.setFocus()
        listing.setCurrentItem(session_row())
        QTest.keyClick(listing, Qt.Key.Key_Return)
        qapp.processEvents()
        assert activated.count() == 3
        assert history.session is not None and history.session.header.id == "one"
    finally:
        window.close()
        history.archive.close()


def test_session_saved_return_and_keypad_enter_activate_once_without_native_activation(
    qapp, tmp_path
):
    window, history = _app_with_a_kept_session(qapp, tmp_path, "hola amigos")
    history.archive.add_mark(SessionMark("one", 0, "sentence", "saved-0", 0, 4))
    history.archive.add_mark(SessionMark("one", 1, "sentence", "saved-1", 0, 4))
    try:
        assert history.open_session("one", 0, open_saved=True)
        qapp.processEvents()
        session = history.session
        assert session is not None
        if not session._split_review():
            QTest.mouseClick(session.narrow_review_tab, Qt.MouseButton.LeftButton)
            qapp.processEvents()

        saved = session.saved
        assert saved.count() == 2
        guard = _install_cocoa_return_guard(saved, session)
        activated = QSignalSpy(saved.itemActivated)
        item0 = next(
            saved.item(i)
            for i in range(saved.count())
            if saved.item(i).data(Qt.ItemDataRole.UserRole) == 0
        )
        item1 = next(
            saved.item(i)
            for i in range(saved.count())
            if saved.item(i).data(Qt.ItemDataRole.UserRole) == 1
        )

        # Ctrl+Return does not activate.
        saved.setCurrentItem(item1)
        QTest.keyClick(saved, Qt.Key.Key_Return, Qt.KeyboardModifier.ControlModifier)
        qapp.processEvents()
        assert activated.count() == 0
        assert session.transcript.currentItem().data(Qt.ItemDataRole.UserRole) == 0

        # Disabled item does not activate.
        disabled = QListWidgetItem("heading", saved)
        disabled.setFlags(Qt.ItemFlag.NoItemFlags)
        saved.setCurrentItem(disabled)
        QTest.keyClick(saved, Qt.Key.Key_Return)
        qapp.processEvents()
        assert activated.count() == 0

        # Bare Return jumps to line 1 once via SessionPage.eventFilter.
        guard.swallowed = 0
        saved.setCurrentItem(item1)
        QTest.keyClick(saved, Qt.Key.Key_Return)
        qapp.processEvents()
        assert activated.count() == 1
        assert guard.swallowed == 0
        assert session.transcript.currentItem().data(Qt.ItemDataRole.UserRole) == 1

        # Keypad Enter jumps back to line 0 once.
        saved.setCurrentItem(item0)
        QTest.keyClick(saved, Qt.Key.Key_Enter, Qt.KeyboardModifier.KeypadModifier)
        qapp.processEvents()
        assert activated.count() == 2
        assert guard.swallowed == 0
        assert session.transcript.currentItem().data(Qt.ItemDataRole.UserRole) == 0

        # Without the suppressor, native QListWidget must not double-activate.
        saved.removeEventFilter(guard)
        saved.setCurrentItem(item1)
        QTest.keyClick(saved, Qt.Key.Key_Return)
        qapp.processEvents()
        assert activated.count() == 3
        assert session.transcript.currentItem().data(Qt.ItemDataRole.UserRole) == 1

        # SessionPage.eventFilter also activates session.new_words on Return.
        word_item = QListWidgetItem("hola", session.new_words)
        session.new_words.setCurrentItem(word_item)
        new_words_guard = _install_cocoa_return_guard(session.new_words, session)
        new_words_activated = QSignalSpy(session.new_words.itemActivated)
        session.new_words.setFocus()
        QTest.keyClick(session.new_words, Qt.Key.Key_Return)
        qapp.processEvents()
        assert new_words_guard.swallowed == 0
        assert new_words_activated.count() == 1
    finally:
        window.close()
        history.archive.close()


def test_session_new_words_return_and_keypad_enter_activate_once_and_respect_row_buttons(
    qapp, tmp_path
):
    """3258: SessionPage.new_words jumps to the word's transcript line on
    unmodified Return/Keypad Enter without native QListWidget activation
    (Cocoa), avoids double-activation on Windows/Linux, and never steals
    Return from focused child buttons inside SessionWordRow."""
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
        "zh",
        "Lesson",
        "",
        True,
        "",
    )
    archive.add_session(header)
    archive.add_lines(
        header,
        [
            SessionLine(
                "one", 0, header.started_at, "电脑", "computer", spoken_language="zh"
            ),
            SessionLine(
                "one", 1, header.started_at, "足球", "soccer ball", spoken_language="zh"
            ),
        ],
    )
    learner = tools_for(ChineseDictionary(chinese_sample()), "hsk-2025")
    history = HistoryPage(archive, learner=learner)
    window = MainWindow(QAction("Quit"))
    window.add_page("home", "Home", QWidget())
    window.add_history_page(history, history_kept=True)
    window.go_to("history")
    window.resize(1120, 740)
    window.show()
    window.activateWindow()
    qapp.processEvents()
    try:
        assert history.open_session("one", 0, open_saved=True)
        qapp.processEvents()
        session = history.session
        assert session is not None
        if not session._split_review():
            QTest.mouseClick(session.narrow_review_tab, Qt.MouseButton.LeftButton)
            qapp.processEvents()

        words = session.new_words
        assert words.count() >= 2
        item0 = next(
            words.item(i)
            for i in range(words.count())
            if isinstance(
                w := words.item(i).data(Qt.ItemDataRole.UserRole), SessionWord
            )
            and w.line_number == 0
        )
        item1 = next(
            words.item(i)
            for i in range(words.count())
            if isinstance(
                w := words.item(i).data(Qt.ItemDataRole.UserRole), SessionWord
            )
            and w.line_number == 1
        )
        row1 = words.itemWidget(item1)
        assert isinstance(row1, SessionWordRow)

        guard = _install_cocoa_return_guard(words, session)
        activated = QSignalSpy(words.itemActivated)

        # Ctrl+Return does not activate.
        words.setFocus()
        words.setCurrentItem(item1)
        QTest.keyClick(words, Qt.Key.Key_Return, Qt.KeyboardModifier.ControlModifier)
        qapp.processEvents()
        assert activated.count() == 0
        assert session.transcript.currentItem().data(Qt.ItemDataRole.UserRole) == 0

        # Disabled item does not activate.
        disabled = QListWidgetItem("heading", words)
        disabled.setFlags(Qt.ItemFlag.NoItemFlags)
        words.setCurrentItem(disabled)
        QTest.keyClick(words, Qt.Key.Key_Return)
        qapp.processEvents()
        assert activated.count() == 0

        # Focused child buttons inside SessionWordRow never have Return stolen
        # by SessionPage.eventFilter, and Space still toggles them.
        words.setCurrentItem(item1)
        guard.swallowed = 0
        row1.save_button.setFocus()
        qapp.processEvents()
        assert QApplication.focusWidget() is row1.save_button
        QTest.keyClick(row1.save_button, Qt.Key.Key_Return)
        qapp.processEvents()
        assert activated.count() == 0
        assert guard.swallowed == 1
        assert session.transcript.currentItem().data(Qt.ItemDataRole.UserRole) == 0

        row1.known_button.setFocus()
        qapp.processEvents()
        assert QApplication.focusWidget() is row1.known_button
        QTest.keyClick(row1.known_button, Qt.Key.Key_Return)
        qapp.processEvents()
        assert activated.count() == 0
        assert guard.swallowed == 2
        assert session.transcript.currentItem().data(Qt.ItemDataRole.UserRole) == 0

        assert not row1.save_button.isChecked()
        row1.save_button.setFocus()
        qapp.processEvents()
        QTest.keyClick(row1.save_button, Qt.Key.Key_Space)
        qapp.processEvents()
        assert row1.save_button.isChecked()
        assert activated.count() == 0

        # Bare Return on session.new_words jumps to line 1 once via eventFilter.
        guard.swallowed = 0
        words.setFocus()
        words.setCurrentItem(item1)
        QTest.keyClick(words, Qt.Key.Key_Return)
        qapp.processEvents()
        assert activated.count() == 1
        assert guard.swallowed == 0
        assert session.transcript.currentItem().data(Qt.ItemDataRole.UserRole) == 1

        # Keypad Enter jumps back to line 0 once.
        words.setFocus()
        words.setCurrentItem(item0)
        QTest.keyClick(words, Qt.Key.Key_Enter, Qt.KeyboardModifier.KeypadModifier)
        qapp.processEvents()
        assert activated.count() == 2
        assert guard.swallowed == 0
        assert session.transcript.currentItem().data(Qt.ItemDataRole.UserRole) == 0

        # Without the suppressor, native QListWidget must not double-activate.
        words.removeEventFilter(guard)
        words.setFocus()
        words.setCurrentItem(item1)
        QTest.keyClick(words, Qt.Key.Key_Return)
        qapp.processEvents()
        assert activated.count() == 3
        assert session.transcript.currentItem().data(Qt.ItemDataRole.UserRole) == 1
    finally:
        window.close()
        window.deleteLater()
        archive.close()
        qapp.processEvents()
