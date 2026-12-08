"""The end card's rows (0.2.0 crosswalk rows 86, 107 and 108) on real caption
windows.

Each test shows a real `CaptionWindows`, records one finished caption into a
real History archive in ``tmp_path`` (History switched on in the fixture, as
`main` does once the learner has it on), ends the session through `main`'s
`show_history_session_end`, clicks the card's visible buttons, and lets the
card go by its own timer (its clock edge). What was kept is read back from a
freshly opened archive. Made-up captions only.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
from PySide6.QtCore import QCoreApplication, QEvent, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QLabel,
    QLineEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)
from tests.ui.fakes import MemorySettingsStore

from polyglotic_desktop.adapters.sqlite_history import SqliteHistory
from polyglotic_desktop.app.sessions import CaptionArchiveSubscription, caption_archive
from polyglotic_desktop.core.history import (
    AppCategory,
    AppFacts,
    KeepFor,
    Retention,
    SourceFacts,
)
from polyglotic_desktop.core.listening.captions import (
    CaptionKind,
    CaptionUpdate,
    Clause,
    Language,
)
from polyglotic_desktop.core.listening.sources import MIC, SourceId
from polyglotic_desktop.core.listening.timing import CaptionId
from polyglotic_desktop.main import show_history_session_end
from polyglotic_desktop.ui_next.caption_windows import CaptionWindows
from polyglotic_desktop.ui_next.end_session import EndSessionCard
from polyglotic_desktop.ui_next.views.placement import Rect

NOW = datetime(2026, 11, 29, tzinfo=UTC)
PLAYER = ("Video Player", SourceId("app"))
OTHER = ("Music Player", SourceId("other"))
LINE = "learner's made-up line"


@pytest.fixture(autouse=True)
def close_the_tests_windows(qapp: QApplication) -> Iterator[None]:
    before = {id(widget) for widget in qapp.topLevelWidgets()}
    yield
    for widget in qapp.topLevelWidgets():
        if id(widget) not in before:
            widget.close()
            widget.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)


def _history(path: Path) -> CaptionArchiveSubscription:
    """A real archive with History on, fed one finished caption."""
    rules = Retention(KeepFor.FOREVER)
    history = caption_archive(
        lambda: SqliteHistory(path, rules=rules, now=NOW),
        rules=rules,
        now=lambda: NOW,
        enabled=True,
    )
    assert history is not None
    history.describe = lambda _source: SourceFacts(
        AppFacts(AppCategory.VIDEO, ("player.exe",))
    )
    language = Language("en")
    history(
        CaptionUpdate(
            CaptionId("line-1"),
            SourceId("video"),
            CaptionKind.FINISHED,
            (Clause(LINE, {language: "invented translation"}),),
            language,
            (language,),
        )
    )
    return history


def _windows(qapp: QApplication, *apps: tuple[str, SourceId]) -> CaptionWindows:
    store = MemorySettingsStore({"apps": [name for name, _ in apps], "targets": ["zh"]})
    windows = CaptionWindows(store, MIC, lambda: [Rect(0, 0, 1920, 1040)])
    windows.set_captioned(list(apps))
    for window in windows.windows.values():
        window.show()
    qapp.processEvents()
    return windows


def _end(
    history: CaptionArchiveSubscription, windows: CaptionWindows
) -> list[EndSessionCard]:
    # no game notice to pass: it went in 1872 (polyglotic-hq DECISIONS #301),
    # so a first session and a later one take the one path
    show_history_session_end(SimpleNamespace(captions=1), history, windows)
    assert history.recorder.flush()
    QApplication.processEvents()
    cards = [
        card
        for window in windows.windows.values()
        for card in window.findChildren(EndSessionCard, "caption.end_session")
        if card.isVisible()
    ]
    assert len(cards) == len(windows.windows)
    return cards


def _quiet_line(card: EndSessionCard) -> list[str]:
    """The quiet line as drawn: the visible status, separator and action."""
    names = (
        "caption.end_session.status",
        "caption.end_session.separator",
        "caption.end_session.dont_keep",
        "caption.end_session.undo",
    )
    return [
        child.text()
        for child in card.findChildren(QWidget)
        if isinstance(child, (QLabel, QPushButton))
        and child.objectName() in names
        and child.isVisible()
    ]


def _click(card: EndSessionCard, name: str) -> None:
    button = card.findChild(QPushButton, name)
    assert button is not None and button.isVisible(), name
    QTest.mouseClick(button, Qt.MouseButton.LeftButton)
    QApplication.processEvents()


def _card_goes(cards: list[EndSessionCard]) -> None:
    for card in cards:
        card._timer.timeout.emit()  # the card's own clock edge
    QApplication.processEvents()


def _kept(history: CaptionArchiveSubscription, path: Path) -> tuple[int, list[str]]:
    """Sessions and line texts in a freshly opened archive."""
    assert history.recorder.flush()
    history.close()
    archive = SqliteHistory(path, rules=Retention(KeepFor.FOREVER), now=NOW)
    try:
        sessions = archive._db.execute("SELECT count(*) FROM sessions").fetchone()[0]
        lines = [row[0] for row in archive._db.execute("SELECT original FROM lines")]
        return sessions, lines
    finally:
        archive.close()


@pytest.mark.row(107)
def test_the_card_says_kept_with_dont_keep_asks_nothing_and_takes_no_focus(
    qapp: QApplication, tmp_path: Path
) -> None:
    elsewhere = QWidget()
    edit = QLineEdit(elsewhere)
    QVBoxLayout(elsewhere).addWidget(edit)
    elsewhere.show()
    elsewhere.activateWindow()
    assert QTest.qWaitForWindowActive(elsewhere)
    edit.setFocus()
    qapp.processEvents()
    assert qapp.focusWidget() is edit
    windows = _windows(qapp, PLAYER)
    elsewhere.activateWindow()
    assert QTest.qWaitForWindowActive(elsewhere)
    edit.setFocus()
    qapp.processEvents()
    assert qapp.focusWidget() is edit
    tops = {id(w) for w in qapp.topLevelWidgets() if w.isVisible()}

    (card,) = _end(_history(tmp_path / "history.db"), windows)

    assert _quiet_line(card) == ["Session kept in History", "·", "Don't keep"]
    assert qapp.focusWidget() is edit
    assert qapp.activeWindow() is elsewhere
    assert {id(w) for w in qapp.topLevelWidgets() if w.isVisible()} == tops
    assert not any(
        isinstance(w, QDialog) and w.isVisible() for w in qapp.topLevelWidgets()
    )


@pytest.mark.row(107)
def test_doing_nothing_keeps_the_session_and_its_lines(
    qapp: QApplication, tmp_path: Path
) -> None:
    path = tmp_path / "history.db"
    history = _history(path)
    cards = _end(history, _windows(qapp, PLAYER))

    _card_goes(cards)

    assert _kept(history, path) == (1, [LINE])


@pytest.mark.row(108)
def test_dont_keep_shows_not_kept_with_undo_and_the_lines_go_when_the_card_goes(
    qapp: QApplication, tmp_path: Path
) -> None:
    path = tmp_path / "history.db"
    history = _history(path)
    (card,) = _end(history, _windows(qapp, PLAYER))

    _click(card, "caption.end_session.dont_keep")

    assert _quiet_line(card) == ["Not kept", "·", "Undo"]
    assert history.recorder.flush()
    live = SqliteHistory(path, rules=Retention(KeepFor.FOREVER), now=NOW)
    try:  # Don't keep alone deletes nothing yet
        assert [r[0] for r in live._db.execute("SELECT original FROM lines")] == [LINE]
    finally:
        live.close()
    _card_goes([card])
    assert _kept(history, path)[1] == []


@pytest.mark.row(108)
def test_undo_while_the_card_shows_keeps_everything(
    qapp: QApplication, tmp_path: Path
) -> None:
    path = tmp_path / "history.db"
    history = _history(path)
    (card,) = _end(history, _windows(qapp, PLAYER))

    _click(card, "caption.end_session.dont_keep")
    _click(card, "caption.end_session.undo")
    assert _quiet_line(card) == ["Session kept in History", "·", "Don't keep"]
    _card_goes([card])

    assert _kept(history, path) == (1, [LINE])


@pytest.mark.row(108)
def test_what_was_saved_from_a_session_stays_saved_after_dont_keep(
    qapp: QApplication, tmp_path: Path
) -> None:
    from polyglotic_desktop.adapters.sqlite_learning import SqliteLearningStore
    from polyglotic_desktop.ports.learning import (
        StoredCategory,
        StoredSentence,
        StoredSentencePart,
    )

    learning_path = tmp_path / "learning.sqlite"
    learning = SqliteLearningStore(learning_path)
    learning.save_category(StoredCategory("saved", "Saved", "#6fc3ff", 0))
    saved = StoredSentence(
        "saved-line-1",
        LINE,
        "invented translation",
        (StoredSentencePart(LINE, "invented translation", (), ""),),
        "en",
        "saved",
        NOW,
    )
    learning.save_sentence(saved)
    learning.close()
    path = tmp_path / "history.db"
    history = _history(path)
    (card,) = _end(history, _windows(qapp, PLAYER))

    _click(card, "caption.end_session.dont_keep")
    _card_goes([card])

    assert _kept(history, path)[1] == []  # the session's lines went
    learning = SqliteLearningStore(learning_path)
    try:
        assert learning.saved_sentences() == [saved]
    finally:
        learning.close()


@pytest.mark.row(86)
def test_the_first_session_ends_with_the_same_card_as_any_other(
    qapp: QApplication, tmp_path: Path
) -> None:
    """The first session ends (the game notice never seen) with the card any
    later session gets: the same texts and buttons, and no game line."""

    def drawn(card: EndSessionCard) -> list[tuple[str, str]]:
        return [
            (child.objectName(), child.text())
            for child in card.findChildren(QWidget)
            if isinstance(child, (QLabel, QPushButton)) and child.isVisible()
        ]

    windows = _windows(qapp, PLAYER)
    (first,) = _end(_history(tmp_path / "first.db"), windows)
    first_drawn = drawn(first)
    _card_goes([first])
    (later,) = _end(_history(tmp_path / "later.db"), windows)

    assert first_drawn == drawn(later)
    assert not hasattr(first, "game")  # the game line itself went (U5)
    assert first.findChild(QPushButton, "caption.end_session.never_keep_game") is None
    assert ("caption.end_session.dont_keep", "Don't keep") in first_drawn


@pytest.mark.row(108)
def test_two_windows_one_dont_keep_reads_not_kept_on_both(
    qapp: QApplication, tmp_path: Path
) -> None:
    first, second = _end(
        _history(tmp_path / "history.db"), _windows(qapp, PLAYER, OTHER)
    )

    _click(first, "caption.end_session.dont_keep")

    assert _quiet_line(first) == ["Not kept", "·", "Undo"]
    assert _quiet_line(second) == ["Not kept", "·", "Undo"]


@pytest.mark.row(108)
@pytest.mark.parametrize(
    "close_first", [False, True], ids=["both-open", "first-closed"]
)
def test_undo_on_the_other_window_keeps_the_session(
    qapp: QApplication, tmp_path: Path, close_first: bool
) -> None:
    path = tmp_path / "history.db"
    history = _history(path)
    windows = _windows(qapp, PLAYER, OTHER)
    first, second = _end(history, windows)

    _click(first, "caption.end_session.dont_keep")
    if close_first:
        windows.set_captioned([OTHER])
        assert _quiet_line(second) == ["Not kept", "·", "Undo"]
    _click(second, "caption.end_session.undo")

    if close_first:
        _card_goes([second])
    else:
        assert _quiet_line(first) == ["Session kept in History", "·", "Don't keep"]
        _card_goes([first, second])

    assert _kept(history, path) == (1, [LINE])


@pytest.mark.row(108)
def test_one_end_deletes_once(qapp: QApplication, tmp_path: Path) -> None:
    path = tmp_path / "history.db"
    history = _history(path)
    deleted: list[str] = []
    real_delete = history.delete_session

    def delete_session(session_id: str) -> None:
        deleted.append(session_id)
        real_delete(session_id)

    history.delete_session = delete_session  # type: ignore[method-assign]
    first, second = _end(history, _windows(qapp, PLAYER, OTHER))

    _click(first, "caption.end_session.dont_keep")
    _card_goes([first, second])

    assert len(deleted) == 1
    assert _kept(history, path)[1] == []
