"""No widget in the app flashes up as a window of its own (2060).

A widget made with no parent and shown before a layout gives it one is a
top-level window for that moment: Qt shows it, it takes the focus, and the
main window's keys (Back, `[`, `]`, E, Ctrl+F) go dead until the learner
clicks (#1722, `session_page.py`'s "Keep key word"). This walks the app as
`tests/ui/fakes.py`'s `Built` makes it - every sidebar page by its button,
each Settings section, the Account page, and a kept History session with a
suggested key word - recording every window shown that isn't one of the
app's own.

Not walked: Sign in's flow. Its handler is connected in `main`'s full run
(`_start_and_run`, with the network), which `Built` doesn't make, so the
Account page's Sign in button does nothing here.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from PySide6.QtCore import QEvent, QObject, Qt
from PySide6.QtWidgets import QApplication, QDialog, QMenu, QWidget
from tests.ui.fakes import Built

from polyglotic_desktop.adapters.sqlite_history import SqliteHistory
from polyglotic_desktop.core.history import KeepFor, Retention
from polyglotic_desktop.ports.history import SessionHeader, SessionLine
from polyglotic_desktop.ui_next.caption_window import CaptionWindow
from polyglotic_desktop.ui_next.history_page import HistoryPage
from polyglotic_desktop.ui_next.joined_window import JoinedWindow
from polyglotic_desktop.ui_next.main_window import MainWindow
from polyglotic_desktop.ui_next.settings_page import ROW_ORDER
from polyglotic_desktop.ui_next.toast import Toast
from polyglotic_desktop.ui_next.transcript_window import TranscriptWindow

APP_WINDOWS: tuple[type[QWidget], ...] = (
    MainWindow,  # the app's window, with the sidebar and its pages
    CaptionWindow,  # one per captioned app, over whatever the learner watches
    JoinedWindow,  # the captioned apps' captions together, when joined
    TranscriptWindow,  # a caption window's transcript, popped out on its own
    Toast,  # a short note; a ToolTip window that never takes the focus
)
"""The app's own deliberate top-level windows. Dialogs, menus, tool tips
and popups are windows by design too, and are left out by kind."""

BY_DESIGN = (Qt.WindowType.Popup, Qt.WindowType.ToolTip)


def stray(widget: QWidget) -> bool:
    """A window with no parent widget that the app didn't mean as one."""
    if not widget.isWindow() or widget.parentWidget() is not None:
        return False
    if isinstance(widget, (*APP_WINDOWS, QDialog, QMenu)):
        return False
    kind = widget.windowType()
    return not any(kind == each for each in BY_DESIGN)


class _StrayShows(QObject):
    def __init__(self) -> None:
        super().__init__()
        self.shown: list[str] = []

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if (
            event.type() == QEvent.Type.Show
            and isinstance(watched, QWidget)
            and stray(watched)
        ):
            self.shown.append(f"{type(watched).__name__} {watched.objectName()!r}")
        return False


@dataclass
class Walked:
    stray: list[str] = field(default_factory=list)
    visited: list[str] = field(default_factory=list)
    active_at_start: bool = False
    main_active: bool = False


def _kept_session(path: Path) -> SqliteHistory:
    """A kept session whose first line suggests a key word (as #1722's)."""
    archive = SqliteHistory(
        path, rules=Retention(KeepFor.FOREVER), now=datetime(2026, 11, 29, tzinfo=UTC)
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
        [SessionLine("one", 0, header.started_at, "hola amigos", "hello friends")],
    )
    return archive


@pytest.fixture(scope="module")
def walked(
    qapp: QApplication, tmp_path_factory: pytest.TempPathFactory
) -> Iterator[Walked]:
    """One `Built()` for the module: the whole walk, recorded once."""
    before = set(QApplication.topLevelWidgets())
    shows = _StrayShows()
    result = Walked()
    # Watching from before the app is built: a widget shown while a page is
    # being made counts as much as one shown on a visit.
    qapp.installEventFilter(shows)
    built = Built(tools=True)
    hub = built.hub
    archive = _kept_session(tmp_path_factory.mktemp("history") / "history.db")
    try:
        history = HistoryPage(archive)
        hub.window.add_history_page(history, history_kept=True)
        hub.show(picker=False)
        hub.window.activateWindow()
        qapp.processEvents()
        result.active_at_start = QApplication.activeWindow() is hub.window
        for key, button in hub.window.nav_buttons.items():
            button.click()
            qapp.processEvents()
            result.visited.append(key)
            if key == "settings":
                for section in (*ROW_ORDER, "captions"):
                    hub.settings.show_section(section)
                    qapp.processEvents()
                    result.visited.append(f"settings/{section}")
            if key == "history":
                assert history.open_session("one")
                qapp.processEvents()
                session = history.session
                assert session is not None and session.isVisible()
                assert session.window() is hub.window
                assert hub.window.isAncestorOf(session)
                session.saved_tab.click()
                assert session.key_words.add_input.isVisible()
                assert session.key_words.add_input.window() is hub.window
                session.back.click()
                qapp.processEvents()
                assert history.session is None and history.list.isVisible()
                assert QApplication.activeWindow() is hub.window
                result.visited.append("history/one")
        result.main_active = QApplication.activeWindow() is hub.window
    finally:
        qapp.removeEventFilter(shows)
    result.stray = shows.shown
    yield result
    built.close()
    archive.close()
    # `Built` leaves two menus it made with no parent (Dictation language's
    # and one unnamed), never shown; they go with the module's app here.
    for left in set(QApplication.topLevelWidgets()) - before:
        if isinstance(left, QMenu):
            left.deleteLater()
    qapp.processEvents()


def test_no_widget_shows_as_a_window_of_its_own_on_any_page(walked: Walked) -> None:
    assert {"home", "settings/captions", "account", "history/one"} <= set(
        walked.visited
    )
    assert walked.stray == []


def test_the_main_window_keeps_focus_after_visiting_every_page(
    walked: Walked,
) -> None:
    # One `activateWindow()` when the app opens, none after: the main window
    # kept the focus throughout.
    assert walked.active_at_start
    assert walked.main_active
