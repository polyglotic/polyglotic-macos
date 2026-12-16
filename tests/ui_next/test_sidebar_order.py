"""The sidebar's order and names (0.2.0 crosswalk row 41, signed): Home,
Words, Languages, History, Account at the top; Settings and Help at its
foot - whatever order `main` adds the pages in (History comes last, from
`new_interface`). Built through `main.new_interface`, as the app's start
builds it; read as shown, top to bottom. Made-up settings; offscreen."""

import threading
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from PySide6.QtCore import QEvent, QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QPushButton
from tests.budget_judge import sampled, within
from tests.lexicon.sample import chinese_sample
from tests.ui.fakes import MemorySettingsStore, tools_for
from tests.ui.test_main_wiring import ChangingAppList

from polyglotic_desktop.adapters.sqlite_history import SqliteHistory, history_path
from polyglotic_desktop.core.history import KeepFor, Retention
from polyglotic_desktop.core.learning.lookups import LookupContext
from polyglotic_desktop.core.learning.sentences import SentencePart
from polyglotic_desktop.core.lexicon.chinese import ChineseDictionary
from polyglotic_desktop.core.listening.captions import (
    CaptionKind,
    CaptionUpdate,
    Clause,
    Language,
)
from polyglotic_desktop.core.listening.sources import SourceId
from polyglotic_desktop.core.listening.timing import CaptionId
from polyglotic_desktop.core.shared import EntryId, WordStatus
from polyglotic_desktop.main import Interface, new_interface, wire_transcripts
from polyglotic_desktop.perf.budgets import Budget
from polyglotic_desktop.ports.history import SessionHeader, SessionLine, SessionMark
from polyglotic_desktop.ui.app import ConnectionState, DesktopApp
from polyglotic_desktop.ui_next.main_window import MainWindow


@pytest.fixture
def local_data(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """`history_path()` on every OS, pointed into the test's folder."""
    for name in ("LOCALAPPDATA", "XDG_DATA_HOME", "HOME", "USERPROFILE"):
        monkeypatch.setenv(name, str(tmp_path))
    path = history_path()
    assert tmp_path in path.parents
    return path


def started(history_enabled: bool) -> Iterator[Interface]:
    store = MemorySettingsStore(
        {
            "learning": "zh",
            "history_enabled": history_enabled,
            "history_keep_for": KeepFor.FOREVER.value,
        }
    )
    tools = tools_for(ChineseDictionary(chinese_sample()), "hsk-2025")  # Words
    desktop = DesktopApp(store, tools, ChangingAppList())
    built = new_interface(desktop, store, tools, per_app=True)
    window = built.hub.window
    window.show()
    QApplication.processEvents()
    yield built
    window.keep_in_tray = False
    built.close()
    desktop.close()
    QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)


@pytest.fixture
def with_history(qapp: QApplication, local_data: Path) -> Iterator[Interface]:
    yield from started(history_enabled=True)


@pytest.fixture
def without_history(qapp: QApplication, local_data: Path) -> Iterator[Interface]:
    yield from started(history_enabled=False)


def shown_top_to_bottom(
    window: MainWindow, buttons: list[QPushButton]
) -> list[QPushButton]:
    """The buttons as the learner sees them: by where each is drawn."""
    return sorted(
        (b for b in buttons if b.isVisible()),
        key=lambda b: b.mapTo(window, QPoint(0, 0)).y(),
    )


def names(buttons: list[QPushButton]) -> list[str]:
    return [b.text() for b in buttons]


@pytest.mark.row(41)
def test_sidebar_reads_home_words_languages_history_account_then_settings_and_help(
    with_history: Interface,
) -> None:
    window = with_history.hub.window
    top = shown_top_to_bottom(window, window.top_buttons)
    foot = shown_top_to_bottom(window, window.foot_buttons)
    assert names(top) == ["Home", "Library", "Languages", "History", "Account"]
    assert names(foot) == ["Settings", "Help"]
    assert top[-1].mapTo(window, QPoint(0, 0)).y() < (
        foot[0].mapTo(window, QPoint(0, 0)).y()
    )  # Settings and Help below


@pytest.mark.row(41)
def test_tab_walks_the_sidebar_in_its_visible_order(with_history: Interface) -> None:
    window = with_history.hub.window
    top = shown_top_to_bottom(window, window.top_buttons)
    window.activateWindow()
    top[0].setFocus(Qt.FocusReason.OtherFocusReason)
    QApplication.processEvents()
    walked = [QApplication.focusWidget()]
    for _ in top[1:]:
        focused = QApplication.focusWidget()
        assert focused is not None
        QTest.keyClick(focused, Qt.Key.Key_Tab)
        walked.append(QApplication.focusWidget())
    assert walked == top
    assert names(top) == ["Home", "Library", "Languages", "History", "Account"]


@pytest.mark.row(41)
def test_with_history_off_the_sidebar_reads_home_words_languages_account(
    without_history: Interface,
) -> None:
    window = without_history.hub.window
    assert "history" not in window.nav_buttons
    top = shown_top_to_bottom(window, window.top_buttons)
    assert names(top) == ["Home", "Library", "Languages", "Account"]
    assert names(shown_top_to_bottom(window, window.foot_buttons)) == [
        "Settings",
        "Help",
    ]


def test_languages_opens_the_same_page_learning_did(
    without_history: Interface,
) -> None:
    window = without_history.hub.window
    (languages,) = [b for b in window.top_buttons if b.text() == "Languages"]
    QTest.mouseClick(languages, Qt.MouseButton.LeftButton)
    QApplication.processEvents()
    assert window.current == "learning"
    assert window.stack.currentWidget() is window.pages["learning"]
    assert languages.isChecked()


def test_sidebar_live_strip_appears_above_home_only_while_captioning_and_opens_live_session(
    with_history: Interface,
) -> None:
    window = with_history.hub.window
    desktop = with_history.hub.desktop
    wire_transcripts(with_history.transcripts, desktop)
    strip = window.live_strips[0]
    assert strip.objectName() == "sidebar.live_strip"
    assert not strip.isVisible()

    # Start captioning a named app through the real Hub wiring.
    desktop.settings.update(
        whole_system=False,
        apps=("Discord",),
        source_names={"Discord": "Evening stream"},
    )
    with_history.windows.set_captioned([("Discord", SourceId("app-1"))])
    desktop.set_connection(ConnectionState.LISTENING)
    QApplication.processEvents()

    assert strip.isVisible()
    assert strip.text() == "Live · Evening stream · Discord"
    home_button = window.nav_buttons["home"]
    assert (
        strip.mapTo(window, QPoint(0, 0)).y()
        < home_button.mapTo(window, QPoint(0, 0)).y()
    )

    # Clicking the live strip brings the active source into Study.
    QTest.mouseClick(strip, Qt.MouseButton.LeftButton)
    QApplication.processEvents()
    assert window.current == "study"
    assert window.stack.currentWidget() is window.pages["study"]
    caption = with_history.windows.windows["Discord"]
    assert caption.isVisible() and window.isAncestorOf(caption)

    # Pausing or disconnecting hides the live strip again.
    desktop.pause.setChecked(True)
    QApplication.processEvents()
    assert not strip.isVisible()

    desktop.pause.setChecked(False)
    QApplication.processEvents()
    assert strip.isVisible()

    desktop.set_connection(ConnectionState.NOT_CONNECTED)
    QApplication.processEvents()
    assert not strip.isVisible()


@pytest.mark.row(79)
def test_row79_sidebar_live_strip_lists_two_sources_highlights_active_study_and_combines_when_joined(
    with_history: Interface,
) -> None:
    window = with_history.hub.window
    desktop = with_history.hub.desktop
    wire_transcripts(with_history.transcripts, desktop)

    desktop.settings.update(
        whole_system=False,
        apps=("Discord", "Browser"),
    )
    with_history.windows.set_captioned(
        [("Discord", SourceId("app-1")), ("Browser", SourceId("app-2"))]
    )
    with_history.windows.separate()
    desktop.set_connection(ConnectionState.LISTENING)
    QApplication.processEvents()

    visible = [s for s in window.live_strips if s.isVisible()]
    assert [s.text() for s in visible] == ["Live · Discord", "Live · Browser"]
    assert all(not s.isChecked() for s in visible)
    home_y = window.nav_buttons["home"].mapTo(window, QPoint(0, 0)).y()
    assert all(s.mapTo(window, QPoint(0, 0)).y() < home_y for s in visible)

    QTest.mouseClick(visible[1], Qt.MouseButton.LeftButton)
    QApplication.processEvents()
    assert window.current == "study"
    assert visible[1].isChecked() and not visible[0].isChecked()
    assert with_history.windows.windows["Browser"].in_study
    assert not with_history.windows.windows["Discord"].in_study

    QTest.mouseClick(visible[0], Qt.MouseButton.LeftButton)
    QApplication.processEvents()
    assert window.current == "study"
    assert visible[0].isChecked() and not visible[1].isChecked()
    assert with_history.windows.windows["Discord"].in_study
    assert not with_history.windows.windows["Browser"].in_study

    window.go_to("home")
    QApplication.processEvents()
    assert all(not s.isChecked() for s in visible)

    with_history.windows.join()
    QApplication.processEvents()
    joined_visible = [s for s in window.live_strips if s.isVisible()]
    assert [s.text() for s in joined_visible] == ["Live · Discord · Browser"]
    QTest.mouseClick(joined_visible[0], Qt.MouseButton.LeftButton)
    QApplication.processEvents()
    assert window.current == "study"
    assert joined_visible[0].isChecked()
    assert with_history.windows.joined_window is not None
    assert with_history.windows.joined_window.in_study


def test_home_recent_opens_the_only_session_with_its_save_counts(
    qapp: QApplication, local_data: Path
) -> None:
    archive = SqliteHistory(
        local_data,
        rules=Retention(KeepFor.FOREVER),
        now=datetime(2026, 11, 30, 12, tzinfo=UTC),
    )
    try:
        header = SessionHeader(
            id="session-home-1",
            started_at="2026-11-29T19:15:00+00:00",
            ended_at="2026-11-29T19:42:00+00:00",
            app_category="video",
            source_id="Video Player",
            languages="ja, en",
            title="Evening lecture",
            notes="",
            keep=True,
            saved_count=2,
            new_word_count=5,
            duration_minutes=27,
        )
        archive.add_lines(
            header,
            [
                SessionLine(
                    header.id,
                    0,
                    "2026-11-29T19:16:00+00:00",
                    "Made-up line one",
                    "Made-up translation one",
                )
            ],
        )
        archive.add_mark(SessionMark(header.id, 0, "sentence", "sent-1", 0, 16))
        archive.add_mark(SessionMark(header.id, 0, "word", "word-1", 0, 7))
    finally:
        archive.close()

    store = MemorySettingsStore(
        {
            "learning": "zh",
            "history_enabled": True,
            "history_keep_for": KeepFor.FOREVER.value,
        }
    )
    tools = tools_for(ChineseDictionary(chinese_sample()), "hsk-2025")
    desktop = DesktopApp(store, tools, ChangingAppList())
    built = new_interface(desktop, store, tools, per_app=True)
    window = built.hub.window
    window.show()
    try:
        assert built.history is not None
        assert built.history.recorder.flush()
        for _ in range(20):
            QApplication.processEvents()
            if built.hub.home.recent_sessions.isVisibleTo(built.hub.home):
                break
        home_page = built.hub.home
        assert home_page.recent_sessions.isVisibleTo(home_page)
        (row,) = home_page.recent_rows
        assert row.title_label.text() == "Evening lecture"
        assert "Video Player" in row.meta_label.text()
        assert "1 saved · 1 saved word" in row.meta_label.text()

        QTest.mouseClick(row, Qt.MouseButton.LeftButton)
        QApplication.processEvents()
        assert window.current == "history"
        assert built.history_page is not None
        assert built.history_page.session is not None
        assert built.history_page.session.header.id == "session-home-1"
    finally:
        window.keep_in_tray = False
        built.close()
        desktop.close()
        QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)


def test_home_recent_stays_hidden_when_history_is_off_or_empty(
    without_history: Interface, with_history: Interface
) -> None:
    assert not without_history.hub.home.recent_sessions.isVisibleTo(
        without_history.hub.home
    )
    assert with_history.history is not None
    assert with_history.history.recorder.flush()
    QApplication.processEvents()
    assert not with_history.hub.home.recent_sessions.isVisibleTo(with_history.hub.home)


@pytest.mark.row(78)
def test_home_recent_loads_three_off_thread_and_all_of_history_opens_history(
    qapp: QApplication, local_data: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Observe the actual Home query. History can also read larger pages on the UI thread.
    reads: list[threading.Thread] = []
    list_sessions = SqliteHistory.list_sessions

    def observe(
        archive: SqliteHistory,
        *,
        limit: int = 100,
        before: tuple[str, str] | None = None,
    ) -> list[SessionHeader]:
        if limit == 3 and before is None:
            reads.append(threading.current_thread())
        return list_sessions(archive, limit=limit, before=before)

    monkeypatch.setattr(SqliteHistory, "list_sessions", observe)

    archive = SqliteHistory(
        local_data,
        rules=Retention(KeepFor.FOREVER),
        now=datetime(2026, 11, 30, 12, tzinfo=UTC),
    )
    try:
        for index in range(4):
            header = SessionHeader(
                id=f"session-recent-{index}",
                started_at=f"2026-11-{29 - index:02d}T19:15:00+00:00",
                ended_at=f"2026-11-{29 - index:02d}T19:42:00+00:00",
                app_category="video",
                source_id="Video Player",
                languages="ja, en",
                title=f"Recent session {index + 1}",
                notes="",
                keep=True,
            )
            archive.add_lines(
                header,
                [
                    SessionLine(
                        header.id,
                        0,
                        f"2026-11-{29 - index:02d}T19:16:00+00:00",
                        f"Line {index}",
                        f"Translation {index}",
                    )
                ],
            )
    finally:
        archive.close()

    store = MemorySettingsStore(
        {
            "learning": "zh",
            "history_enabled": True,
            "history_keep_for": KeepFor.FOREVER.value,
        }
    )
    tools = tools_for(ChineseDictionary(chinese_sample()), "hsk-2025")
    desktop = DesktopApp(store, tools, ChangingAppList())
    built = new_interface(desktop, store, tools, per_app=True)
    window = built.hub.window
    window.show()
    try:
        assert built.history is not None
        assert built.history.recorder.flush()
        assert reads and all(
            thread is built.history.recorder._thread for thread in reads
        )
        for _ in range(20):
            QApplication.processEvents()
            if built.hub.home.recent_sessions.isVisibleTo(built.hub.home):
                break
        home_page = built.hub.home
        visible = [
            slot for slot in home_page.recent_rows if slot.isVisibleTo(home_page)
        ]
        assert [slot.title_label.text() for slot in visible] == [
            "Recent session 1",
            "Recent session 2",
            "Recent session 3",
        ]

        # Clicking the second recent row opens History at that exact session ID.
        QTest.mouseClick(visible[1], Qt.MouseButton.LeftButton)
        QApplication.processEvents()
        assert window.current == "history"
        assert built.history_page is not None
        assert built.history_page.session is not None
        assert built.history_page.session.header.id == "session-recent-1"

        # Returning to Home and clicking All of History opens the History page.
        built.history_page.session.close()
        window.go_to("home")
        QApplication.processEvents()
        assert window.current == "home"
        QTest.mouseClick(home_page.all_history, Qt.MouseButton.LeftButton)
        QApplication.processEvents()
        assert window.current == "history"
    finally:
        window.keep_in_tray = False
        built.close()
        desktop.close()
        QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)


@pytest.mark.row(75)
def test_home_live_context_updates_from_real_vocabulary_saves_and_clock(
    with_history: Interface,
) -> None:
    hub = with_history.hub
    desktop = hub.desktop
    tools = desktop.tools
    assert tools is not None
    mono = [1_000.0]
    hub._live_mono_clock = lambda: mono[0]

    desktop.settings.update(whole_system=False, apps=("Discord",))
    with_history.windows.set_captioned([("Discord", SourceId("Discord"))])
    desktop.set_connection(ConnectionState.LISTENING)
    QApplication.processEvents()

    row = hub.home.picker_card.rows["Discord"]
    assert row.live_meta is not None
    assert row.live_meta.isVisibleTo(hub.home)
    assert row.live_meta.text() == "0 min · 0 saved · 0 new words"

    # Advance live elapsed clock, save one real sentence, and encounter one unfamiliar word.
    mono[0] += 14 * 60
    saved_sentence = tools.vocabulary.save_sentence(
        (SentencePart("你好", "hello"),),
        "你好",
        "hello",
        "en",
        session_id=with_history.history.session_id_for("Discord")
        if with_history.history is not None
        else None,
    )
    # Saving a word without encountering a caption must not inflate encountered new words.
    tools.vocabulary.save(
        EntryId("zh:你好"),
        "你好",
        "你好",
        "nǐ hǎo",
        "hello",
        LookupContext("你好", "hello"),
    )
    desktop.feed.record.apply(
        CaptionUpdate(
            CaptionId("cap-discord-1"),
            SourceId("Discord"),
            CaptionKind.FINISHED,
            (Clause("电脑", {}),),
            Language("zh"),
            (Language("zh"),),
        )
    )
    hub.home.live_context_tick.emit()
    QApplication.processEvents()

    assert row.live_meta.text() == "14 min · 1 saved · 1 new word"

    tools.vocabulary.unsave_sentence(saved_sentence.id)
    QApplication.processEvents()
    assert row.live_meta.text() == "14 min · 0 saved · 1 new word"

    desktop.set_connection(ConnectionState.NOT_CONNECTED)
    QApplication.processEvents()
    assert not row.live_meta.isVisibleTo(hub.home)


@pytest.mark.row(75)
def test_home_live_new_words_isolated_per_source_and_excludes_known_words(
    with_history: Interface,
) -> None:
    hub = with_history.hub
    desktop = hub.desktop
    tools = desktop.tools
    assert tools is not None
    assert with_history.history is not None
    mono = [2_000.0]
    hub._live_mono_clock = lambda: mono[0]

    source_a = SourceId("app-1")
    source_b = SourceId("app-2")
    desktop.settings.update(whole_system=False, apps=("Discord", "Video Player"))
    with_history.windows.set_captioned(
        [("Discord", source_a), ("Video Player", source_b)]
    )
    desktop.set_connection(ConnectionState.LISTENING)
    QApplication.processEvents()

    desktop.feed.record.apply(
        CaptionUpdate(
            CaptionId("a-1"),
            source_a,
            CaptionKind.FINISHED,
            (Clause("电脑 游戏", {}),),
            Language("zh"),
            (Language("zh"),),
        )
    )
    desktop.feed.record.apply(
        CaptionUpdate(
            CaptionId("b-1"),
            source_b,
            CaptionKind.FINISHED,
            (Clause("电脑", {}),),
            Language("zh"),
            (Language("zh"),),
        )
    )
    tools.vocabulary.save_sentence(
        (SentencePart("电脑", "computer"),),
        "电脑",
        "computer",
        "en",
        session_id=with_history.history.session_id_for(source_a),
    )
    hub.home.live_context_tick.emit()
    QApplication.processEvents()

    row_a = hub.home.picker_card.rows["Discord"]
    row_b = hub.home.picker_card.rows["Video Player"]
    assert row_a.live_meta is not None and row_b.live_meta is not None
    assert row_a.live_meta.text() == "0 min · 1 saved · 2 new words"
    assert row_b.live_meta.text() == "0 min · 0 saved · 1 new word"

    # Marking a word known updates encountered unfamiliar counts live.
    computer = tools.words_in("电脑")[0].entry
    tools.vocabulary.set_status(computer.entry_id, WordStatus.KNOWN)
    QApplication.processEvents()
    assert row_a.live_meta.text() == "0 min · 1 saved · 1 new word"
    assert row_b.live_meta.text() == "0 min · 0 saved · 0 new words"


@pytest.mark.row(16, 64)
def test_history_change_routes_to_settings_keep_sessions_and_lights_row(
    with_history: Interface,
) -> None:
    page = with_history.history_page
    assert page is not None
    window = with_history.hub.window
    window.go_to("history")
    QApplication.processEvents()
    assert window.current == "history"
    assert page.change.isVisible()

    QTest.mouseClick(page.change, Qt.MouseButton.LeftButton)
    QApplication.processEvents()

    assert window.current == "settings"
    assert not page.keep_for.isVisible()
    keep_row = with_history.hub.settings.rows["keep_sessions"]
    assert keep_row.isVisible()
    assert keep_row.property("lit") is True


@pytest.mark.row(74, 75)
@pytest.mark.timing
def test_home_first_show_within_30ms_and_with_data_within_100ms(
    qapp: QApplication, local_data: Path
) -> None:
    """Part 2 §9 budgets: Home 30 ms first show and 100 ms with data."""
    from polyglotic_desktop.ui_next.home import HomePage
    from polyglotic_desktop.ui_next.views.home import (
        AppRow,
        AppStatus,
        LiveSessionStats,
        Picker,
        PickerView,
    )

    archive = SqliteHistory(
        local_data,
        rules=Retention(KeepFor.FOREVER),
        now=datetime(2026, 11, 30, 12, tzinfo=UTC),
    )
    start = datetime(2026, 11, 30, 10, tzinfo=UTC)
    headers: list[SessionHeader] = []
    try:
        for index in range(12):
            at = start - timedelta(hours=index + 1)
            header = SessionHeader(
                id=f"budget-{index}",
                started_at=at.isoformat(),
                ended_at=(at + timedelta(minutes=20)).isoformat(),
                app_category="video",
                source_id="Video Player",
                languages="ja, en",
                title=f"Budget session {index + 1}",
                notes="",
                keep=True,
            )
            archive.add_session(header)
        headers = archive.list_sessions(limit=3)
    finally:
        archive.close()

    class _NoopCommands:
        def __getattr__(self, _name: str) -> object:
            return lambda *_args: None

    home_first_show = Budget("home_first_show", 30.0, "Home first show (Part 2 §9)")
    home_with_data = Budget("home_with_data", 100.0, "Home with data (Part 2 §9)")
    pages: list[HomePage] = []

    def build_and_show(*, with_data: bool) -> None:
        if pages:
            pages.pop().close()
        from PySide6.QtGui import QAction

        live_row = AppRow(
            "Discord",
            "Discord",
            "#4dd0e1",
            AppStatus.PLAYING,
            live=LiveSessionStats(840, 3, 7) if with_data else None,
        )
        picker = Picker(captioned=(live_row,) if with_data else ())
        view = PickerView(picker, _NoopCommands())  # type: ignore[arg-type]
        pause, lock, hide = QAction("Pause"), QAction("Lock"), QAction("Hide")
        page = HomePage(view, pause, lock, hide, colours=("#4dd0e1", "#a5d66f"))
        page._actions = (pause, lock, hide)  # type: ignore[attr-defined]
        page.resize(1000, 740)
        if with_data:
            page.show_recent_sessions(headers, now=start)
        page.show()
        page.viewport().repaint()
        pages.append(page)

    try:
        within(
            home_first_show,
            lambda: sampled(
                qapp, [lambda: build_and_show(with_data=False)], warm=False
            ),
        )
        within(
            home_with_data,
            lambda: sampled(qapp, [lambda: build_and_show(with_data=True)], warm=False),
        )
    finally:
        for page in pages:
            page.close()
