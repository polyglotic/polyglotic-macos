"""`main`'s wiring, with fakes for capture and the session: the session's
calls reach the interface on the Qt thread, its states show on Home, the
settings become the server's settings, and the sources follow the user's
choice. Made-up apps only."""

import threading
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock, patch

import pytest
from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QCloseEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QWidget,
)
from tests.ui.fakes import FakeAppList, MemorySettingsStore, chinese_tools
from tools.recorded_captions import clause, finished

from polyglotic_desktop.adapters.json_settings import JsonSettingsStore
from polyglotic_desktop.connection import listening
from polyglotic_desktop.connection.reconnect import StopReason
from polyglotic_desktop.connection.session import SessionState, Status
from polyglotic_desktop.core.history import KeepFor
from polyglotic_desktop.core.listening.captions import (
    CaptionKind,
    CaptionUpdate,
    Clause,
    Language,
)
from polyglotic_desktop.core.listening.recent_speech import HeldSpeech
from polyglotic_desktop.core.listening.recheck import RecheckOutcome, RecheckResult
from polyglotic_desktop.core.listening.settings import ListeningSettings
from polyglotic_desktop.core.listening.sources import (
    Capture,
    CaptureMode,
    Source,
    SourceId,
)
from polyglotic_desktop.core.listening.timing import CaptionId
from polyglotic_desktop.main import (
    SourcePlan,
    Sources,
    connection_state,
    new_interface,
    once_running,
    plan_sources,
    plus_is_back,
    start_notice,
)
from polyglotic_desktop.main.qt_listener import QtListener, wire_continuation_refresh
from polyglotic_desktop.main.settings_projection import listening_settings
from polyglotic_desktop.main.window_wiring import wire_caption_windows, wire_transcripts
from polyglotic_desktop.platform.audio_buffer import AudioBuffer
from polyglotic_desktop.ports.capture import (
    AppList,
    AudioCallback,
    PlayingApp,
    SourceCategory,
)
from polyglotic_desktop.ports.history import LineRef
from polyglotic_desktop.ui.app import ConnectionState, DesktopApp
from polyglotic_desktop.ui.settings import AppSettings, Settings
from polyglotic_desktop.ui_next.views.plan import PlanLine, PlanWords

BROWSER = PlayingApp(20, "Web Browser", True, SourceCategory.BROWSER)
CHAT = PlayingApp(30, "Chat App", True, SourceCategory.CALL)


class FakeCapture:
    def __init__(self, name: str) -> None:
        self.name = name

    def start(self, on_audio: AudioCallback) -> None: ...

    def stop(self) -> None: ...

    @property
    def capturing(self) -> str | None:
        return self.name

    @property
    def error(self) -> str | None:
        return None

    restarts = 0


class FakePipeline:
    def __init__(self) -> None:
        self.calls: list[str] = []
        self.pace: float | None = None
        self.references: dict[int, str] = {}
        self.sources: list[Source] = []
        self.buffers: dict[str, AudioBuffer] = {}
        self.hear_the_app: dict[str, bool] = {}
        self.holding = True  # False during planned maintenance.

    def hold_speech(self, holding: bool) -> None:
        self.holding = holding

    def add_source(
        self,
        source: Source,
        capture: FakeCapture,
        reference: AudioBuffer | None = None,
        hears_the_app: bool = False,
    ) -> AudioBuffer:
        self.calls.append(
            f"{source.id}:{source.category}:{capture.name}:{bool(reference)}"
        )
        self.sources.append(source)
        self.hear_the_app[source.id] = hears_the_app
        buffer = AudioBuffer()
        self.buffers[source.id] = buffer
        return buffer

    def add_reference(self, capture: FakeCapture) -> AudioBuffer:
        self.calls.append(f"reference:{capture.name}")
        buffer = AudioBuffer()
        self.references[id(buffer)] = capture.name
        return buffer

    def remove_source(self, source_id: str) -> None:
        self.calls.append(f"remove:{source_id}")
        self.buffers.pop(source_id, None)

    def remove_reference(self, buffer: AudioBuffer) -> None:
        self.calls.append(f"remove reference:{self.references.pop(id(buffer))}")

    def stop(self) -> None:
        self.calls.append("stop")

    def set_pace_hint(self, seconds: float | None) -> None:
        self.pace = seconds


def test_the_settings_become_the_servers_settings() -> None:
    value = AppSettings.from_stored(
        {
            "targets": ["en", "zh"],
            "second_languages": {"en": "zh"},
            "spoken_language": "zh",
            "spelling_hints": ["Caleb"],
        }
    )
    settings = listening_settings(value)
    assert settings.targets == (Language("en"), Language("zh"))
    assert settings.second_languages == {
        Language("en"): Language("zh"),
        Language("zh"): Language("en"),
    }
    assert settings.spoken_language == Language("zh") and settings.translate_live
    assert listening.settings(settings, 2).spelling_hints == ()
    assert listening_settings(AppSettings()).spoken_language is None


@pytest.mark.parametrize(
    "stored",
    [
        {},
        {"translate_live": False},
        {"caption_mode_chosen": "words", "caption_path": "acquisition"},
        {"caption_mode_chosen": "calm", "translate_live": False},
        {"preset": "video", "caption_mode_chosen": "scrolling"},
        {"preset": "learning", "caption_timing": "steady"},
    ],
)
def test_instant_translates_live_whatever_an_old_file_chose(
    stored: dict[str, object],
) -> None:
    """Request live translation only when a window displays it, regardless of legacy
    settings."""
    value = AppSettings.from_stored(stored)
    zh = (Language("zh"),)
    assert listening_settings(value, {SourceId("app"): zh}).translate_live
    assert not listening_settings(value, {SourceId("app"): ()}).translate_live
    both = {SourceId("app"): zh, SourceId("video"): ()}
    assert listening_settings(value, both).translate_live
    assert listening_settings(value).translate_live  # no windows: shown, today's


def test_the_sessions_states_as_home_shows_them() -> None:
    assert connection_state(Status(SessionState.LISTENING)) == (
        ConnectionState.LISTENING,
        None,
    )
    assert connection_state(Status(SessionState.WAITING, retry_in=3.0)) == (
        ConnectionState.WAITING,
        3.0,
    )
    stopped = Status(SessionState.STOPPED, stopped=StopReason.SIGN_IN_NEEDED)
    assert connection_state(stopped)[0] is ConnectionState.SIGN_IN_NEEDED
    update = Status(SessionState.STOPPED, stopped=StopReason.UPDATE_REQUIRED)
    assert connection_state(update)[0] is ConnectionState.UPDATE_NEEDED
    assert connection_state(Status(SessionState.STOPPED))[0] is ConnectionState.STOPPED
    moved = Status(SessionState.STOPPED, stopped=StopReason.LISTENING_MOVED)
    assert connection_state(moved) == (ConnectionState.MOVED, None)
    # Close code 4009 means Plus ended.
    ended = Status(SessionState.STOPPED, stopped=StopReason.LIMIT_REACHED)
    assert connection_state(ended) == (ConnectionState.PLUS_ENDED, None)
    busy = Status(SessionState.WAITING, retry_in=24.0, server_busy=True)
    assert connection_state(busy) == (ConnectionState.SERVER_BUSY, 24.0)
    trying = Status(SessionState.CONNECTING)
    assert connection_state(trying, ConnectionState.SERVER_BUSY) == (
        ConnectionState.SERVER_BUSY,
        None,
    )


def test_each_try_while_reconnecting_still_says_reconnecting() -> None:
    """Keep Reconnecting visible throughout retries."""
    trying = Status(SessionState.CONNECTING)
    assert connection_state(trying, ConnectionState.WAITING) == (
        ConnectionState.WAITING,
        None,
    )
    assert connection_state(trying, ConnectionState.NOT_CONNECTED) == (
        ConnectionState.CONNECTING,
        None,
    )
    back = Status(SessionState.LISTENING)
    assert (
        connection_state(back, ConnectionState.WAITING)[0] is ConnectionState.LISTENING
    )
    # Keep the Plus notice visible during plan checks.
    assert connection_state(trying, ConnectionState.PLUS_ENDED) == (
        ConnectionState.PLUS_ENDED,
        None,
    )
    assert (
        connection_state(back, ConnectionState.PLUS_ENDED)[0]
        is ConnectionState.LISTENING
    )


def test_update_needed_stays_while_the_session_asks_again() -> None:
    """Keep the version refusal visible throughout retries."""
    trying = Status(SessionState.CONNECTING)
    assert connection_state(trying, ConnectionState.UPDATE_NEEDED) == (
        ConnectionState.UPDATE_NEEDED,
        None,
    )
    back = Status(SessionState.LISTENING)
    assert connection_state(back, ConnectionState.UPDATE_NEEDED)[0] is (
        ConnectionState.LISTENING
    )


def test_the_sessions_calls_reach_the_interface_on_the_qt_thread(
    qapp: QApplication,
) -> None:
    chosen = MemorySettingsStore({"app_name": "Web Browser"})
    desktop = DesktopApp(chosen, None, FakeAppList())
    pipeline = FakePipeline()
    listener = QtListener(desktop, pipeline)  # type: ignore[arg-type]

    def session_thread() -> None:
        listener.status_changed(Status(SessionState.LISTENING))
        listener.caption_updated(finished("a", clause("你好。", "Hello.")))
        listener.pace_changed(2.0)

    thread = threading.Thread(target=session_thread)
    thread.start()
    thread.join()
    assert desktop.history.version == 0  # waiting for the Qt thread
    assert pipeline.pace == 2.0  # the pipeline is thread-safe
    QApplication.processEvents()
    assert [c.original for c in desktop.history.captions] == ["你好。"]
    assert desktop.connection is ConnectionState.LISTENING
    desktop.close()


@pytest.mark.parametrize(
    ("history_enabled", "notice_already_shown", "expected_notices"),
    [
        (True, False, 1),
        (False, False, 0),
        (True, True, 0),
    ],
    ids=("first-kept-session", "history-off", "after-restart"),
)
def test_kept_session_notice_is_gated_through_the_real_history_wiring(
    qapp: QApplication,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    history_enabled: bool,
    notice_already_shown: bool,
    expected_notices: int,
) -> None:
    """The composition root, rather than a UI fake, owns the once-only gate."""
    for name in ("LOCALAPPDATA", "XDG_DATA_HOME", "HOME", "USERPROFILE"):
        monkeypatch.setenv(name, str(tmp_path))
    settings_path = tmp_path / "settings.json"
    initial_store = JsonSettingsStore(settings_path)
    initial = Settings(initial_store)
    initial.update(
        learning="zh",
        history_enabled=history_enabled,
        kept_session_notice_shown=notice_already_shown,
    )
    initial_store.close()

    # Opening the same file models the restart case as well as normal startup.
    store = JsonSettingsStore(settings_path)
    desktop = DesktopApp(store, None, FakeAppList())
    built = new_interface(
        desktop,
        store,
        None,
        per_app=True,
        history_start=KeepFor.FOREVER if history_enabled else None,
    )
    shown = Mock(return_value=True)
    monkeypatch.setattr(built.windows, "show_kept_notice", shown)
    try:
        built.transcripts.apply(finished("kept-1", clause("First kept caption.")))
        built.transcripts.apply(finished("kept-2", clause("Second kept caption.")))
        if built.history is not None:
            assert built.history.recorder.flush()
        QApplication.processEvents()

        assert shown.call_count == expected_notices
        assert desktop.settings.value.kept_session_notice_shown is (
            history_enabled or notice_already_shown
        )
        store.flush()
        reopened_store = JsonSettingsStore(settings_path)
        try:
            assert Settings(reopened_store).value.kept_session_notice_shown is (
                history_enabled or notice_already_shown
            )
        finally:
            reopened_store.close()
    finally:
        built.close()
        desktop.close()
        store.close()


def test_history_bindings_follow_one_interface(
    qapp: QApplication, history_file: Path
) -> None:
    """Use a file for the independent History writer and the next launch."""
    from tests.ui.test_history_heard_in_wiring import (
        APP_NAME,
        SOURCE,
        caption,
        english_tools,
        save_word,
    )
    from tests.ui.test_main_updates import wait_for

    store = MemorySettingsStore(
        {
            "learning": "en",
            "also_learning": ["zh"],
            "apps": [APP_NAME],
            "history_enabled": True,
            "history_keep_for": KeepFor.FOREVER.value,
        }
    )
    tools = english_tools()
    texts = ["我的电脑又卡了。", "一起打游戏吧。", "我喝茶。"]
    with (
        closing(DesktopApp(store, tools, FakeAppList())) as desktop,
        closing(
            new_interface(
                desktop,
                store,
                tools,
                per_app=True,
                archive_path=history_file,
                history_start=KeepFor.FOREVER,
            )
        ) as built,
    ):
        history, archive, page = (
            built.history,
            built.history_archive,
            built.history_page,
        )
        assert history is not None and archive is not None and page is not None
        home = built.hub.home
        with patch.object(
            home, "show_recent_sessions", wraps=home.show_recent_sessions
        ) as initial:
            wait_for(lambda: initial.called)
            initial.assert_called_once_with(())

        wire_caption_windows(built.windows, desktop, lambda: None)
        wire_transcripts(built.transcripts, desktop)
        # Keep caption rendering from synchronously preparing `other` before line 431.
        built.windows.word_breaks = None
        built.windows.set_captioned([(APP_NAME, SOURCE)])
        desktop.set_connection(ConnectionState.LISTENING)
        other = chinese_tools(ready=False)
        tools.learn_beside(other)
        built.hub.language_opened(other)
        computer = save_word(other, "电脑")

        with (
            patch.object(
                home, "show_recent_sessions", wraps=home.show_recent_sessions
            ) as refresh,
            patch.object(
                built.windows, "show_kept_notice", wraps=built.windows.show_kept_notice
            ) as notice,
        ):
            # Three commits before Qt delivers any save. The first starts a
            # read, the next two should cause just one follow-up read.
            for number, text in enumerate(texts, 1):
                desktop.feed.apply(caption(text, number, "zh"))
                assert history.recorder.flush()
            wait_for(lambda: refresh.call_count >= 2)
            assert history.recorder.flush()
            qapp.processEvents()
            assert refresh.call_count == 2
            notice.assert_called_once()
            assert desktop.settings.value.kept_session_notice_shown
        sid = home.recent_rows[0].session_id
        assert sid is not None
        assert [row.original for row in archive.open_at(sid, 1)] == texts
        assert archive.heard_in(computer) == []
        assert desktop.feed.record.pending
        other.prepare()
        wait_for(lambda: not desktop.feed.record.pending)
        assert history.recorder.flush()
        assert [hit.line.original for hit in archive.heard_in(computer)] == [texts[0]]

        built.hub.window.show()
        built.hub.window.go_to("history")
        assert page.open_session(sid, 3)
        built.transcripts.show(APP_NAME)
        qapp.processEvents()
        shown = built.transcripts.side_panels.shown[built.windows.windows[APP_NAME]]
        shown.select_tab("transcript")
        menu = shown.canvas.line_menu(shown.model.all_lines[-1])
        try:
            edit = next(action for action in menu.actions() if action.text() == "Edit")
            menu.popup(shown.canvas.mapToGlobal(shown.canvas.rect().center()))
            qapp.processEvents()
            QTest.mouseClick(
                menu, Qt.MouseButton.LeftButton, pos=menu.actionGeometry(edit).center()
            )
        finally:
            menu.close()
            menu.deleteLater()
        qapp.processEvents()
        original = shown.findChild(QLineEdit, "transcript_window.editor.original")
        save = shown.findChild(QPushButton, "transcript_window.editor.save")
        assert original is not None and save is not None
        assert original.isVisible() and save.isVisible()
        assert original.text() == texts[2]
        original.selectAll()
        QTest.keyClicks(original, "Fixed text")
        with patch.object(page, "reload_line", wraps=page.reload_line) as reload_line:
            QTest.mouseClick(save, Qt.MouseButton.LeftButton)
            assert history.recorder.flush()
            wait_for(lambda: reload_line.called)
            reload_line.assert_called_once_with(LineRef(sid, 3))
        assert page.session is not None
        assert "Fixed text" in page.session.transcript.item(2).text()
        other.vocabulary.unsave(computer)
        assert history.recorder.flush()

    with (
        closing(DesktopApp(store, None, FakeAppList())) as restarted,
        closing(
            new_interface(
                restarted,
                store,
                None,
                per_app=True,
                archive_path=history_file,
                history_start=KeepFor.FOREVER,
            )
        ) as reopened,
    ):
        reopened.hub.window.show()
        reopened.hub.window.go_to("home")
        recent = reopened.hub.home.recent_rows[0]
        wait_for(recent.isVisible)
        assert recent.session_id == sid
        QTest.mouseClick(recent, Qt.MouseButton.LeftButton)
        assert reopened.history_page is not None
        assert reopened.history_page.session is not None
        assert reopened.history_archive is not None
        rows = reopened.history_archive.open_at(sid, 1)
        assert [row.original for row in rows] == texts
        assert [row.edited_original for row in rows] == [None, None, "Fixed text"]
        assert reopened.history_archive.heard_in(computer) == []
        assert restarted.settings.value.kept_session_notice_shown


def test_closed_interface_stops_following_history(
    qapp: QApplication, history_file: Path
) -> None:
    """The writer uses its own connection. Close before Qt delivers its read."""
    from tests.ui.test_history_heard_in_wiring import save_word

    tools = chinese_tools()
    computer = save_word(tools, "电脑")
    store = MemorySettingsStore({"learning": "zh"})
    with closing(DesktopApp(store, tools, FakeAppList())) as desktop:
        built = new_interface(
            desktop,
            store,
            tools,
            per_app=True,
            archive_path=history_file,
            history_start=KeepFor.FOREVER,
        )
        home, history = built.hub.home, built.history
        assert history is not None
        with (
            patch.object(
                home, "show_recent_sessions", wraps=home.show_recent_sessions
            ) as show,
            patch.object(history, "forget_heard", wraps=history.forget_heard) as forget,
        ):
            with closing(built):
                built.transcripts.apply(finished("last", clause("Last caption.")))
                assert history.recorder.flush()
            qapp.processEvents()
            tools.vocabulary.unsave(computer)
            show.assert_not_called()
            forget.assert_not_called()
            assert desktop.feed.record.on_delayed_words is None


def test_minutes_and_notices_reach_home_on_the_qt_thread(qapp: QApplication) -> None:
    """Show the session's minutes and notices on Home."""
    desktop = DesktopApp(
        MemorySettingsStore({"whole_system": False}), None, FakeAppList()
    )
    listener = QtListener(desktop, FakePipeline())  # type: ignore[arg-type]
    minutes: list[tuple[float, object]] = []
    notices: list[str] = []
    desktop.minutes_changed.connect(lambda used, left: minutes.append((used, left)))
    desktop.home_notice.connect(notices.append)

    def session_thread() -> None:
        listener.minutes_changed(42.5, None)
        listener.notice("models_warming_up")

    thread = threading.Thread(target=session_thread)
    thread.start()
    thread.join()
    assert minutes == [] and notices == []  # not yet
    QApplication.processEvents()
    assert minutes == [(42.5, None)]
    assert len(notices) == 1 and "Captioning is starting" in notices[0]
    desktop.close()


def test_captions_failing_reach_the_qt_thread_in_order_with_captions(
    qapp: QApplication,
) -> None:
    """`processing_failed` from the session's thread: two in a row say
    captions are failing; a caption after them, queued behind, ends it."""
    desktop = DesktopApp(
        MemorySettingsStore({"whole_system": False}), None, FakeAppList()
    )
    listener = QtListener(desktop, FakePipeline())  # type: ignore[arg-type]
    failing: list[bool] = []
    desktop.captions_failing.connect(failing.append)

    def session_thread() -> None:
        listener.caption_failed()
        listener.caption_failed()
        listener.caption_updated(finished("c1", clause("你好。")))

    thread = threading.Thread(target=session_thread)
    thread.start()
    thread.join()
    assert failing == []  # not yet
    QApplication.processEvents()
    assert failing == [True, False]
    desktop.close()


def test_the_sources_the_settings_ask_for() -> None:
    apps = [BROWSER, CHAT]
    chosen = AppSettings(whole_system=False, apps=("Web Browser",))
    assert plan_sources(chosen, apps, per_app=True).apps == (
        (20, "Web Browser", SourceCategory.BROWSER),
    )
    several = AppSettings(whole_system=False, apps=("Chat App", "Web Browser", "Gone"))
    assert plan_sources(several, apps, per_app=True).apps == (
        (30, "Chat App", SourceCategory.CALL),
        (20, "Web Browser", SourceCategory.BROWSER),
    )  # in the order picked; one not open joins when it opens
    assert plan_sources(chosen, [], per_app=True) == plan_sources(
        AppSettings(whole_system=False, apps=("Gone",)), apps, True
    )  # not open: nothing until it is
    assert not plan_sources(chosen, [], per_app=True).whole_system
    assert plan_sources(chosen, apps, per_app=False).whole_system  # Windows 10
    everything = replace(several, whole_system=True, caption_mic=True)
    plan = plan_sources(everything, apps, per_app=True)
    assert plan.whole_system and plan.mic and plan.apps == ()


class ChangingAppList:
    """Apps that open and close as a test says."""

    def __init__(self, *apps: PlayingApp) -> None:
        self.apps = list(apps)

    def playing_apps(self) -> list[PlayingApp]:
        return list(self.apps)


def sources_with(pipeline: FakePipeline, apps: AppList) -> Sources:
    return Sources(
        pipeline,  # type: ignore[arg-type]
        apps,
        True,
        lambda pid, name: FakeCapture(f"app {pid}"),
        lambda _device: FakeCapture("system"),
        lambda _device: FakeCapture("mic"),
        everything_else_capture=lambda pid: FakeCapture(f"all but {pid}"),
    )


def test_nothing_is_captured_until_the_learner_picks() -> None:
    """Keep capture idle when all sources are disabled."""
    nothing = SourcePlan((), False, False)
    assert (
        plan_sources(AppSettings(whole_system=False), [BROWSER], per_app=True)
        == nothing
    )
    assert (
        plan_sources(AppSettings(whole_system=False), [BROWSER], per_app=False)
        == nothing
    )
    assert plan_sources(AppSettings(caption_mic=True), [], True).mic
    assert not AppSettings(whole_system=False).source_chosen
    assert AppSettings().source_chosen
    assert AppSettings(whole_system=False, apps=("Web Browser",)).source_chosen
    assert AppSettings(whole_system=True).source_chosen
    pipeline = FakePipeline()
    sources = sources_with(pipeline, FakeAppList())
    sources.follow(AppSettings(whole_system=False))
    assert pipeline.calls == []  # no capture started


def test_nothing_is_captured_while_signed_out() -> None:
    """A signed-out session must not capture speech when an app is added."""
    pipeline = FakePipeline()
    sources = sources_with(pipeline, FakeAppList())
    sources.signed_in = False  # as `main` builds it with no device token
    value = AppSettings(whole_system=False, apps=("Web Browser",), caption_mic=True)
    sources.follow(value)
    assert pipeline.calls == []  # an app picked, the mic on: nothing captured
    sources.set_signed_in(True)
    assert pipeline.calls == [
        f"app-1:{SourceCategory.BROWSER}:app 20:False",
        "reference:system",
        f"mic:{SourceCategory.MIC}:mic:True",
    ]
    pipeline.calls.clear()
    sources.set_signed_in(False)  # signed out, or the token refused
    assert pipeline.calls == ["remove:app-1", "remove:mic", "remove reference:system"]


def test_sources_follow_the_settings_and_only_restart_on_a_change() -> None:
    pipeline = FakePipeline()
    sources = sources_with(pipeline, FakeAppList())
    value = AppSettings(whole_system=False, apps=("Web Browser",), caption_mic=True)
    sources.follow(value)
    assert pipeline.calls == [
        f"app-1:{SourceCategory.BROWSER}:app 20:False",
        "reference:system",  # the mic's bleed check needs what the PC played
        f"mic:{SourceCategory.MIC}:mic:True",
    ]
    pipeline.calls.clear()
    sources.follow(value)  # nothing changed: nothing restarted
    assert pipeline.calls == []
    sources.follow(replace(value, whole_system=True))
    assert pipeline.calls == [
        "remove:app-1",
        "remove:mic",  # its reference changes
        "remove reference:system",
        f"system:{SourceCategory.SYSTEM}:system:False",
        f"mic:{SourceCategory.MIC}:mic:True",  # the system's own buffer as reference
    ]


def test_an_app_closing_or_opening_leaves_the_other_sources_running() -> None:
    """Start and stop capture independently as selected apps open and close."""
    pipeline = FakePipeline()
    apps = ChangingAppList(BROWSER, CHAT)
    sources = sources_with(pipeline, apps)
    value = AppSettings(
        whole_system=False, apps=("Web Browser", "Chat App"), caption_mic=True
    )
    sources.follow(value)
    assert pipeline.calls == [
        f"app-1:{SourceCategory.BROWSER}:app 20:False",
        f"app-2:{SourceCategory.CALL}:app 30:False",
        "reference:system",
        f"mic:{SourceCategory.MIC}:mic:True",
    ]
    pipeline.calls.clear()
    apps.apps = [BROWSER]  # the chat app closed
    sources.follow(value)
    assert pipeline.calls == ["remove:app-2"]
    pipeline.calls.clear()
    apps.apps = [BROWSER, replace(CHAT, process_id=31)]  # and opened again
    sources.follow(value)
    assert pipeline.calls == [f"app-2:{SourceCategory.CALL}:app 31:False"]
    pipeline.calls.clear()
    sources.follow(replace(value, apps=("Chat App",)))  # the browser unticked
    assert pipeline.calls == ["remove:app-1"]
    pipeline.calls.clear()
    sources.follow(replace(value, apps=("Chat App", "Web Browser")))
    assert pipeline.calls == [f"app-1:{SourceCategory.BROWSER}:app 20:False"]
    assert sources.ids == {"Web Browser": "app-1", "Chat App": "app-2"}
    pipeline.calls.clear()
    sources.follow(replace(value, caption_mic=False))
    assert pipeline.calls == ["remove:mic", "remove reference:system"]


def test_two_instances_of_one_app_keep_one_source_whatever_their_order() -> None:
    """Prefer a playing process, then the lowest process ID. A change in enumeration
    order must not interrupt speech."""
    other = replace(BROWSER, process_id=25)
    assert plan_sources(
        AppSettings(whole_system=False, apps=("Web Browser",)),
        [other, BROWSER],
        per_app=True,
    ).apps == ((20, "Web Browser", SourceCategory.BROWSER),)
    silent = replace(BROWSER, playing=False)
    assert plan_sources(
        AppSettings(whole_system=False, apps=("Web Browser",)),
        [silent, other],
        per_app=True,
    ).apps == ((25, "Web Browser", SourceCategory.BROWSER),)  # the one playing
    pipeline = FakePipeline()
    apps = ChangingAppList(other, BROWSER)
    sources = sources_with(pipeline, apps)
    value = AppSettings(whole_system=False, apps=("Web Browser",))
    sources.follow(value)
    assert pipeline.calls == [f"app-1:{SourceCategory.BROWSER}:app 20:False"]
    pipeline.calls.clear()
    apps.apps = [BROWSER, other]  # the same two, listed the other way round
    sources.follow(value)
    assert pipeline.calls == []


def test_everything_else_leaves_its_app_out_so_nothing_is_heard_twice() -> None:
    """Exclude the selected app from the audio captured for everything else."""
    pipeline = FakePipeline()
    apps = ChangingAppList(CHAT)
    told: list[Capture] = []
    sources = Sources(
        pipeline,  # type: ignore[arg-type]
        apps,
        True,
        lambda pid, name: FakeCapture(f"app {pid}"),
        lambda _device: FakeCapture("system"),
        lambda _device: FakeCapture("mic"),
        on_capture=told.append,
        everything_else_capture=lambda pid: FakeCapture(f"all but {pid}"),
    )
    value = AppSettings(
        whole_system=False, apps=("Chat App",), everything_else=True, caption_mic=True
    )
    sources.follow(value)
    assert pipeline.calls == [
        f"app-1:{SourceCategory.CALL}:app 30:False",
        f"everything_else:{SourceCategory.SYSTEM}:all but 30:False",
        "reference:system",  # not everything else's: the app's is apart
        f"mic:{SourceCategory.MIC}:mic:True",
    ]
    assert told[-1] == Capture(CaptureMode.APPS_PLUS_REST, 1, my_speech=True)
    pipeline.calls.clear()
    apps.apps = []  # the app closed: everything else is everything
    sources.follow(value)
    assert pipeline.calls == [
        "remove:app-1",
        "remove:everything_else",
        f"everything_else:{SourceCategory.SYSTEM}:system:False",
    ]
    pipeline.calls.clear()
    apps.apps = [replace(CHAT, process_id=31)]  # and opened again
    sources.follow(value)
    assert pipeline.calls == [
        "remove:everything_else",
        f"app-1:{SourceCategory.CALL}:app 31:False",
        f"everything_else:{SourceCategory.SYSTEM}:all but 31:False",
    ]
    pipeline.calls.clear()
    sources.follow(replace(value, everything_else=False))  # turned off
    assert pipeline.calls == ["remove:everything_else"]
    assert told[-1] == Capture(CaptureMode.APPS, 1, my_speech=True)


def test_the_sources_that_can_hear_the_app_are_hushed_while_it_speaks() -> None:
    """Prevent spoken dictionary words from being captioned again."""
    pipeline = FakePipeline()
    sources = sources_with(pipeline, ChangingAppList(CHAT))
    sources.follow(
        AppSettings(
            whole_system=False,
            apps=("Chat App",),
            everything_else=True,
            caption_mic=True,
        )
    )
    assert pipeline.hear_the_app == {
        "app-1": False,
        "everything_else": True,
        "mic": True,
    }
    pipeline.hear_the_app.clear()
    sources.follow(AppSettings(whole_system=True, caption_mic=True))
    assert pipeline.hear_the_app == {"system": True, "mic": True}


def test_everything_else_is_never_beside_two_apps_or_on_windows_10() -> None:
    """Windows leaves one app out of a capture: with two apps (kept on from
    before) it isn't captured - it would hear the second app twice."""
    pipeline = FakePipeline()
    sources = sources_with(pipeline, ChangingAppList(BROWSER, CHAT))
    sources.follow(
        AppSettings(
            whole_system=False, apps=("Chat App", "Web Browser"), everything_else=True
        )
    )
    assert not any("everything_else" in call for call in pipeline.calls)
    value = AppSettings(whole_system=False, apps=("Chat App",), everything_else=True)
    assert plan_sources(value, [CHAT], per_app=False) == SourcePlan((), True, False)


def test_sources_say_which_app_each_source_is_for_its_label() -> None:
    """Update source labels when the selection changes."""
    shown: list[dict[SourceId, tuple[str, str]]] = []
    known = replace(CHAT, known_name="Chat")
    apps = ChangingAppList(BROWSER, known)
    pipeline = FakePipeline()
    sources = Sources(
        pipeline,  # type: ignore[arg-type]
        apps,
        True,
        lambda pid, name: FakeCapture(f"app {pid}"),
        lambda _device: FakeCapture("system"),
        lambda _device: FakeCapture("mic"),
        lambda found: shown.append(dict(found)),
        everything_else_capture=lambda pid: FakeCapture(f"all but {pid}"),
    )
    sources.follow(AppSettings(whole_system=False, apps=("Chat App", "Web Browser")))
    assert shown[-1] == {
        "app-1": ("Chat App", "Chat"),
        "app-2": ("Web Browser", "Web Browser"),
    }
    apps.apps = [BROWSER]  # closed: its captions keep their label
    sources.follow(AppSettings(whole_system=False, apps=("Chat App", "Web Browser")))
    assert shown[-1][SourceId("app-1")] == ("Chat App", "Chat")
    # Send only the source ID and category.
    assert [x.id for x in pipeline.sources] == ["app-1", "app-2"]
    assert "chat" not in repr(pipeline.sources).lower()


def test_quit_while_the_first_runs_sign_in_shows_ends_the_app(
    qapp: QApplication,
) -> None:
    """Quit must work inside the sign-in dialog's nested event loop."""
    desktop = DesktopApp(None, None, None)
    answers: list[int] = []

    def sign_in() -> None:
        dialog = QDialog()
        QTimer.singleShot(50, desktop.quit.trigger)  # the tray's Quit
        answers.append(dialog.exec())

    once_running(sign_in)
    assert answers == []  # not before the loop runs
    guard = QTimer(singleShot=True, interval=5000)
    guard.timeout.connect(lambda: qapp.exit(9))
    guard.start()
    assert qapp.exec() == 0
    guard.stop()
    assert answers == [0]


class KeptOpen(QWidget):
    """A window that refuses to close and stays shown."""

    def closeEvent(self, event: QCloseEvent) -> None:
        event.ignore()


def test_quit_ends_the_app_even_if_a_window_refuses_to_close(
    qapp: QApplication,
) -> None:
    """A window that normally hides on close must not veto Quit."""
    desktop = DesktopApp(None, None, None)
    refusing = KeptOpen()
    refusing.show()
    caption_window = QWidget(None, Qt.WindowType.Tool)
    caption_window.show()
    QTimer.singleShot(50, desktop.quit.trigger)
    guard = QTimer(singleShot=True, interval=3000)
    guard.timeout.connect(lambda: qapp.exit(9))
    guard.start()
    try:
        assert qapp.exec() == 0  # 9: Quit was ignored
    finally:
        guard.stop()
        refusing.hide()
        caption_window.hide()


def test_home_says_once_at_start_what_was_reset_or_taken_off(
    qapp: QApplication,
) -> None:
    """Combine startup warnings about settings and unsupported languages into one
    notice."""
    assert start_notice(None, ()) == ""
    taken = start_notice(None, ("mn", "kk"))
    assert "Mongolian and Kazakh" in taken and "aren't offered any more" in taken
    both = start_notice(Path("settings.unreadable.json"), ("kk",))
    assert both.startswith("Your settings couldn't be read") and "Kazakh" in both


def test_listening_starts_again_once_a_plan_with_plus_arrives() -> None:
    """Resume listening when a new plan restores Plus after close code 4009."""
    back = PlanLine(PlanWords.RENEWS, has_plus=True)
    still_ended = PlanLine(PlanWords.ENDED, get_plus=True, has_plus=False)
    assert plus_is_back(ConnectionState.PLUS_ENDED, back)
    assert not plus_is_back(ConnectionState.PLUS_ENDED, still_ended)
    assert not plus_is_back(ConnectionState.STOPPED, back)  # stopped for another reason
    assert not plus_is_back(ConnectionState.LISTENING, back)


def test_the_accounts_cohort_reaches_the_interface_from_welcome(
    qapp: QApplication,
) -> None:
    """Apply reporting options from the cohort in each welcome message."""
    desktop = DesktopApp(MemorySettingsStore({}), None, FakeAppList())
    listener = QtListener(desktop, FakePipeline())  # type: ignore[arg-type]
    seen: list[str] = []
    listener.cohort_seen.connect(seen.append)
    thread = threading.Thread(
        target=lambda: listener.status_changed(
            Status(SessionState.LISTENING, cohort="alpha")
        )
    )
    thread.start()
    thread.join()
    QApplication.processEvents()
    assert seen == ["alpha"]
    listener.status_changed(Status(SessionState.WAITING, retry_in=1.0))
    QApplication.processEvents()
    assert seen == ["alpha"]  # only a welcome says it
    desktop.close()


@pytest.mark.parametrize("overtaken", [False, True])
def test_invalidated_display_group_refreshes_only_its_later_audio(
    qapp: QApplication, overtaken: bool
) -> None:
    desktop = DesktopApp(MemorySettingsStore({}), None, None)
    pipeline, connection = Mock(), Mock()
    listener = QtListener(desktop, None)
    feed = desktop.feed
    first = finished("a", clause("目前在。", "Currently at."))
    whole = replace(
        finished("b", clause("目前在上海。", "Currently in Shanghai.")),
        continues=first.caption_id,
    )
    audio = HeldSpeech(
        whole.caption_id, whole.source_id, SourceCategory.BROWSER, 5, 6, b"later audio"
    )
    pipeline.get.return_value = audio
    connection.recheck.return_value = True
    wire_continuation_refresh(
        feed,
        listener,
        pipeline,
        connection,
        lambda: ListeningSettings(targets=(Language("en"),)),
    )
    received: list[CaptionUpdate] = []
    feed.received.connect(received.append)
    try:
        feed.apply(first)
        feed.apply(whole)
        feed.apply(
            CaptionUpdate(first.caption_id, first.source_id, CaptionKind.WITHDRAWN)
        )
        pipeline.get.assert_called_once_with(whole.caption_id)
        request = connection.recheck.call_args.args[0]
        assert (
            request.caption_id,
            request.audio,
            request.speech_start,
            request.speech_end,
        ) == (
            whole.caption_id,
            audio.audio,
            audio.start,
            audio.end,
        )
        if overtaken:
            feed.apply(finished("b", clause("北京。", "Beijing.")))
        heard = len(received)
        listener.rechecked(
            RecheckResult(CaptionId("b"), RecheckOutcome.CHECKED, (Clause("上海。"),))
        )
        qapp.processEvents()
        assert [c.original for c in feed.history.captions] == (
            ["北京。"] if overtaken else ["上海。"]
        )
        assert len(received) == heard
    finally:
        desktop.close()
        desktop.deleteLater()


def test_a_chat_app_starts_capture_with_no_notice(
    qapp: QApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Start capture the same way for every app category."""

    def no_box(_box: QMessageBox) -> None:
        pytest.fail("following an app showed a message box")

    monkeypatch.setattr(QMessageBox, "open", no_box)
    monkeypatch.setattr(QMessageBox, "exec", no_box)
    settings = Settings(MemorySettingsStore())
    try:
        for app in (
            CHAT,
            BROWSER,
            PlayingApp(40, "Another App", True, SourceCategory.CALL),
        ):
            pipeline = FakePipeline()
            sources = Sources(
                pipeline,  # type: ignore[arg-type]
                ChangingAppList(app),
                True,
                lambda pid, name: FakeCapture(f"app {pid}"),
                lambda _device: FakeCapture("system"),
                lambda _device: FakeCapture("mic"),
                everything_else_capture=lambda pid: FakeCapture(f"all but {pid}"),
            )
            sources.follow(
                replace(settings.value, whole_system=False, apps=(app.name,))
            )
            qapp.processEvents()
            assert [source.category for source in pipeline.sources] == [app.category]
    finally:
        qapp.processEvents()
