"""Production-composed journeys through the complete History archive."""

from collections.abc import Callable, Iterator
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import Mock

import pytest
from PySide6.QtCore import QEvent, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication
from tests.lexicon.sample import chinese_sample
from tests.ui.fakes import MemorySettingsStore, tools_for
from tests.ui.test_main_wiring import ChangingAppList
from tests.ui_next.history_seed import save_history

from polyglotic_desktop.adapters.sqlite_history import SqliteHistory, history_path
from polyglotic_desktop.core.history import KeepFor, Retention
from polyglotic_desktop.core.lexicon.chinese import ChineseDictionary
from polyglotic_desktop.main import Interface, new_interface
from polyglotic_desktop.ports.history import SessionHeader, SessionLine
from polyglotic_desktop.ui.app import DesktopApp
from polyglotic_desktop.ui_next.history_page import HistoryPage

NOW = datetime(2026, 12, 5, 12, tzinfo=UTC)


@pytest.fixture
def history_app(
    qapp: QApplication, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[Callable[[], Interface]]:
    """Redirect History to ``tmp_path`` so tests can seed before startup."""
    for name in ("LOCALAPPDATA", "XDG_DATA_HOME", "HOME", "USERPROFILE"):
        monkeypatch.setenv(name, str(tmp_path))
    assert tmp_path in history_path().parents
    launched: list[tuple[DesktopApp, Interface]] = []

    def launch() -> Interface:
        store = MemorySettingsStore(
            {
                "learning": "zh",
                "history_enabled": True,
                "history_keep_for": KeepFor.FOREVER.value,
            }
        )
        learning = tools_for(ChineseDictionary(chinese_sample()), "hsk-2025")
        desktop = DesktopApp(store, learning, ChangingAppList())
        built = new_interface(desktop, store, learning, per_app=True)
        window = built.hub.window
        window.resize(1100, 800)
        window.show()
        QApplication.processEvents()
        launched.append((desktop, built))
        return built

    try:
        yield launch
    finally:
        for desktop, built in reversed(launched):
            built.hub.window.keep_in_tray = False
            built.close()
            desktop.close()
            QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)


def _history(built: Interface) -> HistoryPage:
    page = built.hub.window.pages["history"]
    assert isinstance(page, HistoryPage)
    return page


def _ids(page: HistoryPage) -> list[str]:
    return [
        str(item.data(Qt.ItemDataRole.UserRole))
        for row in range(page.list.count())
        if (item := page.list.item(row)).data(Qt.ItemDataRole.UserRole)
    ]


def _memory_seed() -> SqliteHistory:
    return SqliteHistory(Path(":memory:"), rules=Retention(KeepFor.FOREVER), now=NOW)


def _seed(
    archive: SqliteHistory,
    count: int,
    metadata: Callable[[int], tuple[str, str, str]],
) -> None:
    for number in range(count):
        started = NOW - timedelta(minutes=max(0, number - 1))
        title, notes, key_words = metadata(number)
        header = SessionHeader(
            f"session-{number:04d}",
            started.isoformat(),
            started.isoformat(),
            "video",
            "player",
            "es,en",
            title,
            notes,
            True,
            key_words,
        )
        archive.add_lines(
            header,
            [
                SessionLine(
                    header.id, 1, header.started_at, f"ordinary line {number}", ""
                )
            ],
        )


def _search(page: HistoryPage, query: str) -> list[str]:
    page.search.clear()
    if query.isascii():
        QTest.keyClicks(page.search, query)
    else:
        page.search.insert(query)
    QApplication.processEvents()
    return _ids(page)


def test_history_search_finds_old_unicode_metadata_before_scrolling(
    history_app: Callable[[], Interface],
) -> None:
    def metadata(number: int) -> tuple[str, str, str]:
        if number in (1000, 1001, 1002):
            return ("Straße archive", "not the nearby strasz", "road")
        if number == 999:
            return ("Accent lesson", "A Café MiXeD note", "drink")
        if number == 998:
            return ("Keyword lesson", "practice", "Übung MiXeD")
        return (f"Lesson {number}", "near miss strasz", "ubung")

    with closing(_memory_seed()) as seed:
        _seed(seed, 1003, metadata)
        save_history(seed, history_path())
    built = history_app()
    window = built.hub.window
    QTest.mouseClick(window.nav_buttons["history"], Qt.MouseButton.LeftButton)
    page = _history(built)

    assert _search(page, "STRASSE") == [
        "session-1000",
        "session-1001",
        "session-1002",
    ]
    assert "session-0999" not in _ids(page)
    assert _search(page, "cAfÉ mIxEd") == ["session-0999"]
    assert _search(page, "üBUNG mixed") == ["session-0998"]

    _search(page, "STRASSE")
    match = next(
        page.list.item(row)
        for row in range(page.list.count())
        if page.list.item(row).data(Qt.ItemDataRole.UserRole) == "session-1002"
    )
    page.list.setCurrentItem(match)
    QTest.keyClick(page.list, Qt.Key.Key_Return)
    QApplication.processEvents()
    assert page.session is not None and page.session.header.id == "session-1002"
    grab = window.grab().toImage()
    assert not grab.isNull() and grab.width() == window.width()


def test_history_metadata_scroll_reaches_the_next_result_batch(
    history_app: Callable[[], Interface], monkeypatch: pytest.MonkeyPatch
) -> None:
    with closing(_memory_seed()) as seed:
        _seed(
            seed,
            1002,
            lambda number: (f"Needle title {number}", "not transcript", "archive"),
        )
        save_history(seed, history_path())
    built = history_app()
    archive = built.history_archive
    assert archive is not None
    classify = Mock(wraps=archive.search_match_kinds)
    space_used = Mock(wraps=archive.space_used)
    monkeypatch.setattr(archive, "search_match_kinds", classify)
    monkeypatch.setattr(archive, "space_used", space_used)
    window = built.hub.window
    QTest.mouseClick(window.nav_buttons["history"], Qt.MouseButton.LeftButton)
    page = _history(built)
    page.refresh()
    first = _search(page, "needle")
    assert len(first) == page.BATCH_SIZE
    assert first[:2] == ["session-0001", "session-0000"]
    chosen = next(
        page.list.item(row)
        for row in range(page.list.count())
        if page.list.item(row).data(Qt.ItemDataRole.UserRole) == "session-0000"
    )
    page.list.setCurrentItem(chosen)
    before = classify.call_count, space_used.call_count
    assert before[0] and before[1]

    page.list.scrollToBottom()
    QApplication.processEvents()
    assert (classify.call_count, space_used.call_count) == before
    assert page.list.currentItem().data(Qt.ItemDataRole.UserRole) == "session-0000"
    all_ids = _ids(page)
    assert len(all_ids) == 1002
    assert len(set(all_ids)) == 1002
    assert all_ids[-2:] == ["session-1000", "session-1001"]

    oldest = next(
        page.list.item(row)
        for row in range(page.list.count())
        if page.list.item(row).data(Qt.ItemDataRole.UserRole) == "session-1001"
    )
    page.list.setCurrentItem(oldest)
    bar = page.list.verticalScrollBar()
    scroll = bar.value()
    QTest.keyClick(page.list, Qt.Key.Key_Return)
    QApplication.processEvents()
    assert page.session is not None and page.session.header.id == "session-1001"
    page.session.back.click()

    assert page.list.currentItem().data(Qt.ItemDataRole.UserRole) == "session-1001"
    assert bar.value() == scroll
    assert len(_search(page, "needle")) == page.BATCH_SIZE
    assert _ids(page) == first


def test_history_transcript_scroll_finds_a_match_beyond_the_first_batch(
    history_app: Callable[[], Interface],
) -> None:
    """The composed History list pages transcript hits, not only metadata."""
    total = HistoryPage.BATCH_SIZE + 1
    with closing(_memory_seed()) as seed:
        for number, started in enumerate((NOW, NOW - timedelta(minutes=1))):
            header = SessionHeader(
                f"concentrated-{number}",
                started.isoformat(),
                started.isoformat(),
                "video",
                "player",
                "es,en",
                f"Ordinary lesson {number}",
                "",
                True,
            )
            seed.add_session(header)
            lines = [
                SessionLine(
                    header.id,
                    line,
                    header.started_at,
                    "literal CAFé paged caption",
                    "",
                )
                for line in range(1, 1002 if number == 0 else 2)
            ]
            seed.add_lines(header, lines)

        accented = (
            ("indexed-accent", "ÜBUNG CAFÉ indexed", None),
            ("legacy-accent", "ordinary heard text", "ÄNDERUNG legacy"),
            ("modern-accent", "ordinary heard text", None),
        )
        for offset, (session_id, original, edited) in enumerate(accented, start=2):
            started = NOW - timedelta(minutes=offset)
            header = SessionHeader(
                session_id,
                started.isoformat(),
                started.isoformat(),
                "video",
                "player",
                "es,en",
                "Unrelated lesson",
                "",
                True,
            )
            seed.add_session(header)
            seed.add_lines(
                header,
                [SessionLine(session_id, 1, header.started_at, original, "", edited)],
            )
            if session_id == "modern-accent":
                seed.edit_line(session_id, 1, "KORREKTUR CAFÉ", "", header.started_at)
        while seed.index_search_chunk():
            pass
        pending = SessionHeader(
            "pending-accent",
            (NOW - timedelta(minutes=5)).isoformat(),
            (NOW - timedelta(minutes=5)).isoformat(),
            "video",
            "player",
            "es,en",
            "Unrelated lesson",
            "",
            True,
        )
        seed.add_session(pending)
        seed.add_lines(
            pending,
            [SessionLine(pending.id, 1, pending.started_at, "übung café pending", "")],
        )

        for number in range(total):
            started = NOW - timedelta(hours=1, minutes=max(0, number - 1))
            header = SessionHeader(
                f"metadata-{number:04d}",
                started.isoformat(),
                started.isoformat(),
                "video",
                "player",
                "es,en",
                f"PAGÉ archive {number}",
                "",
                True,
            )
            seed.add_session(header)
        older = SessionHeader(
            "transcript-only",
            (NOW - timedelta(days=2)).isoformat(),
            (NOW - timedelta(days=2)).isoformat(),
            "video",
            "player",
            "es,en",
            "Unrelated lesson",
            "",
            True,
        )
        seed.add_session(older)
        seed.add_lines(
            older,
            [SessionLine(older.id, 1, older.started_at, "PAGÉ older transcript", "")],
        )
        save_history(seed, history_path())

    built = history_app()
    window = built.hub.window
    QTest.mouseClick(window.nav_buttons["history"], Qt.MouseButton.LeftButton)
    page = _history(built)
    assert _search(page, "übung café INDEXED") == ["indexed-accent"]
    assert _search(page, "ÜBUNG CAFÉ PENDING") == ["pending-accent"]
    assert _search(page, "änderung LEGACY") == ["legacy-accent"]
    assert page.search_match.text() == "In the fix"
    assert _search(page, "korrektur café") == ["modern-accent"]
    assert page.search_match.text() == "In the fix"
    cafe_matches = [
        "concentrated-0",
        "concentrated-1",
        "indexed-accent",
        "modern-accent",
        "pending-accent",
    ]
    assert _search(page, "CAFé") == cafe_matches
    assert page.list.verticalScrollBar().maximum() == 0
    target = next(
        page.list.item(row)
        for row in range(page.list.count())
        if page.list.item(row).data(Qt.ItemDataRole.UserRole) == "concentrated-1"
    )
    page.list.setCurrentItem(target)
    QTest.keyClick(page.list, Qt.Key.Key_Return)
    QApplication.processEvents()
    assert page.session is not None
    assert page.session.header.id == "concentrated-1"
    assert "CAFé" in page.session.transcript.item(0).text()
    page.session.back.click()

    first = _search(page, "pagé")
    assert len(first) == page.BATCH_SIZE
    assert first[:2] == ["metadata-0001", "metadata-0000"]
    page.list.scrollToBottom()
    QApplication.processEvents()
    listed = _ids(page)
    assert len(listed) == total + 1
    assert len(listed) == len(set(listed))
    assert listed[-1] == "transcript-only"

    assert _search(page, "CAFé") == cafe_matches
    grab = window.grab().toImage()
    assert not grab.isNull() and grab.width() == window.width()


def test_learner_reaches_oldest_of_more_than_one_thousand_sessions(
    qapp: QApplication, tmp_path: Path
) -> None:
    path = tmp_path / "history.db"
    now = datetime(2026, 12, 5, 12, tzinfo=UTC)
    rules = Retention(KeepFor.FOREVER)
    total = 1003
    with closing(_memory_seed()) as seed:
        for number in range(total):
            # Two equal timestamps prove the durable ID tie-breaker has no gap.
            started = now - timedelta(minutes=max(0, number - 1))
            header = SessionHeader(
                f"session-{number:04d}",
                started.isoformat(),
                started.isoformat(),
                "video",
                "player",
                "es,en",
                f"Lesson {number}",
                "",
                True,
            )
            seed.add_session(header)
            if number == total - 1:
                seed.add_lines(
                    header,
                    [
                        SessionLine(
                            header.id, 1, header.started_at, "unique narwhal", ""
                        )
                    ],
                )
        save_history(seed, path)

    archive = SqliteHistory(path, rules=rules, now=now)
    page = HistoryPage(archive, now=now)
    page.resize(800, 500)
    page.show()
    QApplication.processEvents()
    page.list.setCurrentItem(page.list.item(page.list.count() - 1))
    selected = page.list.currentItem().data(Qt.ItemDataRole.UserRole)
    previous_end = page.list.verticalScrollBar().maximum()
    page.list.scrollToBottom()
    QApplication.processEvents()
    listed = _ids(page)
    assert len(listed) == total
    assert len(set(listed)) == total
    assert listed[:2] == ["session-0001", "session-0000"]
    assert listed[-1] == "session-1002"
    assert page.list.currentItem().data(Qt.ItemDataRole.UserRole) == selected
    assert page.list.verticalScrollBar().value() == previous_end

    page.search.setText("unique narwhal")
    assert _ids(page) == ["session-1002"]
    page.search.clear()
    assert page.open_session("session-1002")
    assert page.session is not None and page.session.header.id == "session-1002"

    # A settings save and a fresh adapter do not rewrite the archive.
    page.close()
    archive.set_retention(Retention(KeepFor.DAYS_30), now, delete_existing=False)
    archive.close()
    reopened = SqliteHistory(path, rules=Retention(KeepFor.DAYS_30), now=now)
    try:
        assert reopened.get_session("session-0000") is not None
        assert reopened.get_session("session-1002") is not None
    finally:
        reopened.close()
