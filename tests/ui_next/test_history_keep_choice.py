from concurrent.futures import Future
from datetime import UTC, datetime
from pathlib import Path

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from polyglotic_desktop.adapters.sqlite_history import SqliteHistory
from polyglotic_desktop.core.history import KeepFor, Retention
from polyglotic_desktop.ports.history import SessionHeader
from polyglotic_desktop.ui_next.history_page import HistoryPage


def _archive(tmp_path: Path, retention: Retention) -> SqliteHistory:
    now = datetime.now(UTC)
    archive = SqliteHistory(tmp_path / "history.db", rules=retention, now=now)
    archive.add_session(
        SessionHeader(
            id="one",
            started_at=now.isoformat(),
            ended_at=now.isoformat(),
            app_category="video",
            source_id="player",
            languages="es,en",
            title="Lesson",
            notes="",
            keep=False,
        )
    )
    return archive


def _choose(page: HistoryPage, keep_for: KeepFor) -> None:
    QTest.mouseClick(page.change, Qt.MouseButton.LeftButton)
    combo = page.keep_for
    assert combo.isVisible()
    combo.showPopup()
    view = combo.view()
    assert view.isVisible()
    QTest.keyClick(view, Qt.Key.Key_Home)
    for _ in range(combo.findData(keep_for)):
        QTest.keyClick(view, Qt.Key.Key_Down)
    QTest.keyClick(view, Qt.Key.Key_Return)
    assert combo.currentData() is keep_for


@pytest.mark.parametrize("use_callback", [True, False], ids=["settings", "archive"])
def test_choosing_7_days_is_saved_for_the_next_start(
    qapp: QApplication, tmp_path: Path, use_callback: bool
) -> None:
    initial = Retention(KeepFor.FOREVER, frozenset({"Excluded App"}))
    archive = _archive(tmp_path, initial)
    saved: list[Retention] = []
    page = HistoryPage(
        archive,
        retention=initial,
        retention_changed=saved.append if use_callback else None,
    )
    page.show()

    assert page.keep_for.findData(KeepFor.DAYS_7) == -1
    assert [page.keep_for.itemData(i) for i in range(page.keep_for.count())] == [
        KeepFor.FOREVER,
        KeepFor.ASK,
        KeepFor.NEVER,
    ]
    assert saved == []
    assert [session.id for session in archive.list_sessions()] == ["one"]


def test_going_back_to_until_you_delete_them_is_saved(
    qapp: QApplication, tmp_path: Path
) -> None:
    initial = Retention(KeepFor.DAYS_30)
    archive = _archive(tmp_path, initial)
    saved: list[Retention] = []
    page = HistoryPage(archive, retention=initial, retention_changed=saved.append)
    page.show()

    assert page.keep_question.isVisibleTo(page)
    QTest.mouseClick(page.keep_existing, Qt.MouseButton.LeftButton)
    assert saved == [Retention(KeepFor.FOREVER)]
    assert page.keep_for.findData(KeepFor.DAYS_30) == -1


def test_the_menu_opens_on_the_saved_choice_and_a_refresh_changes_nothing(
    qapp: QApplication, tmp_path: Path
) -> None:
    initial = Retention(KeepFor.DAYS_30)
    archive = _archive(tmp_path, initial)
    saved: list[Retention] = []
    page = HistoryPage(archive, retention=initial, retention_changed=saved.append)
    page.show()
    QTest.mouseClick(page.change, Qt.MouseButton.LeftButton)
    assert page.keep_for.currentData() is KeepFor.FOREVER
    assert page.keep_question.isVisibleTo(page)

    page.refresh()
    page.refresh()

    assert page.keep_for.currentData() is KeepFor.FOREVER
    assert saved == []
    assert archive.rules == initial


@pytest.mark.parametrize("delete", [True, False], ids=["delete", "keep"])
def test_dont_keep_still_asks_before_deleting_sessions(
    qapp: QApplication, tmp_path: Path, delete: bool
) -> None:
    initial = Retention(KeepFor.FOREVER)
    archive = _archive(tmp_path, initial)
    saved: list[Retention] = []
    page = HistoryPage(archive, retention=initial, retention_changed=saved.append)
    page.show()

    _choose(page, KeepFor.NEVER)

    assert page.keep_question.isVisible()
    assert saved == []
    assert [session.id for session in archive.list_sessions()] == ["one"]

    button = page.delete_existing if delete else page.keep_existing
    QTest.mouseClick(button, Qt.MouseButton.LeftButton)

    assert not page.keep_question.isVisible()
    assert saved == [Retention(KeepFor.NEVER)]
    assert [session.id for session in archive.list_sessions()] == (
        [] if delete else ["one"]
    )


@pytest.mark.parametrize("failure", ["flush", "transaction"])
def test_keep_them_failure_preserves_policy_archive_and_allows_retry(
    qapp: QApplication, tmp_path: Path, failure: str
) -> None:
    initial = Retention(KeepFor.FOREVER, frozenset({"game"}))
    archive = _archive(tmp_path, initial)
    saved: list[Retention] = []
    attempts = iter((failure != "flush", True))

    def keep_existing() -> Future[bool]:
        result: Future[bool] = Future()
        result.set_result(next(attempts) and archive.set_all_sessions_kept())
        return result

    page = HistoryPage(
        archive,
        retention=initial,
        retention_changed=saved.append,
        prepare_keep_existing=keep_existing,
    )
    page.show()
    if failure == "transaction":
        archive._db.execute(
            "CREATE TRIGGER fail_keep BEFORE UPDATE OF keep ON sessions "
            "WHEN NEW.keep=1 BEGIN SELECT RAISE(ABORT, 'synthetic failure'); END"
        )

    _choose(page, KeepFor.NEVER)
    QTest.mouseClick(page.keep_existing, Qt.MouseButton.LeftButton)
    qapp.processEvents()

    assert page.keep_for.currentData() is KeepFor.FOREVER
    assert saved == []
    assert [row.keep for row in archive.list_sessions()] == [False]

    if failure == "transaction":
        archive._db.execute("DROP TRIGGER fail_keep")
    _choose(page, KeepFor.NEVER)
    QTest.mouseClick(page.keep_existing, Qt.MouseButton.LeftButton)
    qapp.processEvents()

    assert saved == [Retention(KeepFor.NEVER, initial.never_keep_from)]
    kept = archive.list_sessions()
    assert len(kept) == 1 and kept[0].keep
