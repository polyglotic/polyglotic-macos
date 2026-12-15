"""The transcript windows under the developer switch (`main.wire_transcripts`):
Open transcript and the tray open them, captions reach them, and their
commands are today's."""

import json
import os
import subprocess
import sys
import time
import traceback
from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from typing import cast

import numpy as np
import pytest
from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtGui import QEnterEvent, QGuiApplication
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QPushButton, QSlider, QWidget
from tests.budget_judge import sampled, within
from tests.shell import recorder
from tests.shell.test_record_pause_resume import _frequencies, _tone
from tests.shell.test_recording_retention_quit import _wait_for
from tests.ui.fakes import FakeAppList, MemorySettingsStore
from tests.ui_next.made_up import EN, finished_updates
from tools.pytest_budgets_not_judged import budgets_not_judged

from polyglotic_desktop.adapters.sqlite_history import SqliteHistory
from polyglotic_desktop.app.transcript_player import RecordedSession, Stretch
from polyglotic_desktop.core.history import Retention
from polyglotic_desktop.core.listening.sources import MIC, SourceId
from polyglotic_desktop.main import (
    Panels,
    follow_transcripts,
    wire_caption_windows,
    wire_transcripts,
)
from polyglotic_desktop.perf import budgets
from polyglotic_desktop.ports.capture import PlayingApp, SourceCategory
from polyglotic_desktop.ports.history import LineRef, SessionHeader, SessionLine
from polyglotic_desktop.ports.speaker import Voice
from polyglotic_desktop.ui.app import ConnectionState, DesktopApp
from polyglotic_desktop.ui_next import style
from polyglotic_desktop.ui_next.caption_window import ScreenWorkArea
from polyglotic_desktop.ui_next.caption_windows import CaptionWindows
from polyglotic_desktop.ui_next.history_page import HistoryPage
from polyglotic_desktop.ui_next.line_actions import LineSpeaker
from polyglotic_desktop.ui_next.panels import LanguagesPanel
from polyglotic_desktop.ui_next.session_playback import SessionPlayback
from polyglotic_desktop.ui_next.transcript_window import FOLD_BELOW
from polyglotic_desktop.ui_next.transcripts import (
    DOCK_GAP_PX,
    Transcripts,
)
from polyglotic_desktop.ui_next.views.captions import TRANSCRIPT_LINES
from polyglotic_desktop.ui_next.views.placement import Rect

APP_1 = SourceId("app-1")
KEY = "Web Browser"
LIVE_SOURCES = ("Public lesson", "Public radio")


def _live_recording_process(work: Path, stage: str) -> None:
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "tests.ui.test_next_interface_transcripts",
            str(work),
            stage,
        ],
        env=dict(os.environ, QT_QPA_PLATFORM="offscreen"),
        capture_output=True,
        text=True,
        timeout=70,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_live_recorded_extent_grows_while_inline_playback_leaves_capture_running(
    tmp_path: Path,
) -> None:
    _live_recording_process(tmp_path, "grow")
    _live_recording_process(tmp_path, "reopen")


def test_live_recording_seek_skips_pauses_and_keeps_the_selected_source(
    tmp_path: Path,
) -> None:
    _live_recording_process(tmp_path, "gap")


def _recording_journey(work: Path, stage: str) -> None:
    seed = recorder.seed_data_folder
    adapters = recorder._make_os_adapters
    wrap = recorder._install_main_wrappers
    real_server = recorder.FakeServer
    servers = []
    capturers = {}
    output = []
    failures = []
    kept_folders = []
    both = stage == "gap"
    captions = ("First public passage", "Second public passage")

    def seed_profile(path, *, settings=None, **kwargs):
        if stage != "reopen":
            seed(
                path,
                settings={
                    **(settings or {}),
                    "source_chosen": True,
                    "whole_system": False,
                    "apps": list(LIVE_SOURCES if both else LIVE_SOURCES[:1]),
                    "history_enabled": True,
                    "window_theme": "light",
                    "kept_session_notice_shown": True,
                    "audio_clip_notice_seen": True,
                },
                **kwargs,
            )

    def source_adapters(*args, **kwargs):
        def capture(_pid, name, _trial):
            class Capture(recorder._FakeCapture):
                def start(self, on_audio):
                    capturers[name] = on_audio

            return Capture(args[1], name, level=0)

        return replace(adapters(*args, **kwargs), app_capture=capture)

    def observe_server():
        server = real_server()
        servers.append(server)
        return server

    def observe_sound(self, load, sounding, finished, _fallback=None):
        stream = load()
        if (first := next(stream, None)) is not None:
            output.append((first, stream, finished))
            sounding(time.perf_counter(), len(first) / 16_000)

    def capture_view(view: QWidget, name: str) -> None:
        capture_dir = os.environ.get("POLYGLOTIC_2755_CAPTURES")
        if capture_dir:
            destination = Path(capture_dir)
            destination.mkdir(parents=True, exist_ok=True)
            QTest.qWait(75)
            assert view.grab().save(str(destination / name))

    def install(main_mod, log, state, *, on_exec, **kwargs):
        def exercise(app):
            try:
                interface = state["interface"]
                if stage == "reopen":
                    state["desktop"].show_window()
                    interface.hub.window.go_to("history")
                    page = interface.history_page
                    row = next(
                        page.list.item(index)
                        for index in range(page.list.count())
                        if page.list.item(index).data(Qt.ItemDataRole.UserRole)
                    )
                    page.list.setCurrentItem(row)
                    QTest.keyClick(page.list, Qt.Key.Key_Return)
                    session = page.session
                    assert session is not None and session.playback is not None
                    assert all(
                        any(
                            passage in session.transcript.item(index).text()
                            for index in range(session.transcript.count())
                        )
                        for passage in captions
                    )
                    session.playback.play.click()
                    ((first, remaining, finished),) = output
                    heard = _frequencies([first, *remaining])
                    finished(True)
                    assert any(abs(freq - 440) <= 10 for freq in heard), heard
                    assert any(abs(freq - 880) <= 10 for freq in heard), heard
                    return

                _wait_for(
                    lambda: (
                        state["connection"].listening is not None
                        and len(capturers) >= (2 if both else 1)
                    ),
                    "Caption capture did not start",
                )
                if (joined := interface.windows.joined_window) is not None:
                    joined.controls["separate"].trigger()
                lesson = interface.windows.windows[LIVE_SOURCES[0]]
                transcripts = interface.transcripts
                history = interface.history
                assert history is not None

                def record(window, checked):
                    local = QPointF(window.width() // 2, 25)
                    global_point = QPointF(window.mapToGlobal(local.toPoint()))
                    QApplication.sendEvent(
                        window, QEnterEvent(local, local, global_point)
                    )
                    _wait_for(
                        window.record_button.isVisible, "Caption Record is hidden"
                    )
                    if window.record_button.isChecked() != checked:
                        QTest.mouseClick(
                            window.record_button, Qt.MouseButton.LeftButton
                        )
                    assert window.record_button.isChecked() == checked

                def feed(name, at, hz, seconds):
                    for chunk in range(seconds * 4):
                        capturers[name](at + chunk / 4, _tone(hz).tobytes())

                def deliver(name, at, hz, passage, key, *, seconds=5):
                    window = interface.windows.windows[name]
                    source = str(window.source)
                    feed(name, at, hz, seconds)
                    end = at + seconds - 0.1
                    listening = state["connection"].listening
                    listening._remember_sent(key, "finished", at, end, end, None)
                    servers[-1].send_to_all(
                        {
                            "type": "caption_update",
                            "caption_id": key,
                            "source_id": source,
                            "kind": "finished",
                            "language": "en",
                            "languages_heard": ["en"],
                            "clauses": [
                                {
                                    "original": passage,
                                    "words": [
                                        {
                                            "original": [0, len(passage.split()[0])],
                                            "start": at,
                                            "end": end,
                                        }
                                    ],
                                }
                            ],
                            "processing_ms": 5,
                        }
                    )
                    _wait_for(lambda: history.line_for(key) is not None, passage)

                record(lesson, True)
                start = time.perf_counter()
                # Let playback see a partial first recording before its tail arrives.
                deliver(
                    LIVE_SOURCES[0], start, 440, captions[0], "lesson-first", seconds=2
                )
                transcripts.show(LIVE_SOURCES[0])
                shown = transcripts.shown[LIVE_SOURCES[0]]
                _wait_for(
                    lambda: (
                        (button := shown.findChild(QPushButton, "SessionPlay"))
                        is not None
                        and button.isVisible()
                    ),
                    "The live Transcript did not show playable audio",
                )
                play = shown.findChild(QPushButton, "SessionPlay")
                timeline = shown.findChild(QSlider, "LiveRecordingPosition")
                assert timeline is not None and play is not None
                before = timeline.maximum()
                QTest.mouseClick(play, Qt.MouseButton.LeftButton)
                assert output, "The first cue did not reach the output"
                assert _frequencies([output[-1][0]]) == pytest.approx([440], abs=10)
                output.clear()
                feed(LIVE_SOURCES[0], start + 2, 440, 3)
                if not both:
                    within(
                        budgets.FRAME, lambda: sampled(app, [shown.list.repaint] * 12)
                    )
                    capture_view(shown, "2755-growing-first.png")

                if both:
                    record(lesson, False)
                    other = interface.windows.windows[LIVE_SOURCES[1]]
                    record(other, True)
                    deliver(LIVE_SOURCES[1], start + 5, 1320, "Other source", "radio")
                    transcripts.show(LIVE_SOURCES[1])
                    radio = transcripts.shown[LIVE_SOURCES[1]]
                    assert radio is not shown
                    _wait_for(
                        lambda: (
                            radio.findChild(QSlider, "LiveRecordingPosition")
                            is not None
                        ),
                        "The second source did not expose its own recording",
                    )
                    record(lesson, True)
                    # Closing the first stretch alone can advance the visible
                    # extent by three seconds, before any second cue is sent.
                    _wait_for(
                        lambda: timeline.maximum() > before + 2500,
                        "The first recording's tail did not reach the timeline",
                    )
                second_at = start + (8 if both else 5)
                deliver(LIVE_SOURCES[0], second_at, 880, captions[1], "lesson-second")
                if both:
                    # Flush the Opus page containing the end of the 4.9 s
                    # sentence without extending the caption itself.
                    feed(LIVE_SOURCES[0], second_at + 5, 880, 1)
                second_ms = round((second_at - history.clock_origin.monotonic_s) * 1000)
                # Wait past the first recording's tail. The menu below needs
                # the entire resumed sentence, not just the seek position.
                _wait_for(
                    lambda: (
                        timeline.maximum() > second_ms + 3000
                        and (not both or timeline.maximum() >= second_ms + 4900)
                    ),
                    "The visible recorded extent did not reach the second cue",
                )
                assert lesson.record_button.isChecked()
                assert transcripts.shown[LIVE_SOURCES[0]] is shown
                target = second_ms - 1000 if both else second_ms + 200
                QTest.mouseClick(
                    timeline,
                    Qt.MouseButton.LeftButton,
                    pos=QPoint(
                        round(timeline.width() * target / timeline.maximum()),
                        timeline.height() // 2,
                    ),
                )
                if not output:
                    QTest.mouseClick(play, Qt.MouseButton.LeftButton)
                assert output, "The second cue did not reach the output"
                heard = _frequencies([output[-1][0]])
                assert heard == pytest.approx([880], abs=10)
                assert captions[1] in shown.text()
                line = next(
                    line
                    for line in shown.list.lines
                    if line.caption_id == "lesson-second"
                )
                _wait_for(
                    lambda: shown.list.focused_line == line.key,
                    "Playback did not highlight the selected source's second caption",
                )
                reference = history.line_for("lesson-second")
                assert reference is not None
                folder = work / "data" / "session-recordings" / reference.session_id
                active = [
                    json.loads(path.read_bytes())["end_ms"]
                    for path in folder.glob("*.json")
                ]
                assert len(active) == (2 if both else 1) and active.count(None) == 1
                kept_folders.append(folder)
                if both:
                    output.clear()
                    menu = shown.list.line_menu(line)
                    next(
                        action
                        for action in menu.actions()
                        if action.text() == "Play the recording"
                    ).trigger()
                    assert output, (
                        "Listening to the original line did not play its recording"
                    )
                    assert _frequencies([output[-1][0]]) == pytest.approx([880], abs=10)
                    # Check all 4.9 s of the lesson in 100 ms windows, including
                    # the end that was missing from the last unflushed page.
                    first, remaining, _ = output[-1]
                    rate = first[1]
                    pcm = b"".join(data for data, _ in (first, *remaining))
                    size = 2 * (rate // 10)  # mono 16-bit PCM
                    assert len(pcm) >= 49 * size
                    heard = _frequencies(
                        [(pcm[i : i + size], rate) for i in range(0, 49 * size, size)]
                    )
                    assert heard == pytest.approx([880] * 49, abs=10)
                    transcripts.show(LIVE_SOURCES[0])
                    assert transcripts.shown[LIVE_SOURCES[0]] is shown
                else:
                    capture_view(shown, "2755-growing-follow.png")
                    for _ in range(2):
                        QTest.mouseClick(shown.attach, Qt.MouseButton.LeftButton)
                        assert (
                            shown.findChild(QSlider, "LiveRecordingPosition")
                            is timeline
                        )
                        assert timeline.isVisible()
                back = shown.findChild(QPushButton, "transcript_window.back_to_live")
                assert back is not None and back.isVisible()
                back.click()
                assert shown.transcript.scroll.anchor is None
                assert lesson.record_button.isChecked()
            except Exception as error:  # noqa: BLE001 - forward through shell teardown
                failures.append(error)
                traceback.print_exc()
            finally:
                on_exec(app)

        wrap(main_mod, log, state, on_exec=exercise, **kwargs)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(recorder, "seed_data_folder", seed_profile)
        patch.setattr(recorder, "_make_os_adapters", source_adapters)
        patch.setattr(recorder, "_install_main_wrappers", install)
        patch.setattr(recorder, "FakeServer", observe_server)
        patch.setattr(recorder._FakeSpeaker, "play_clip", observe_sound, raising=False)
        patch.setattr(
            recorder._FakeAppList,
            "playing_apps",
            lambda self: [
                PlayingApp(100 + index, name, True, SourceCategory.BROWSER)
                for index, name in enumerate(LIVE_SOURCES)
            ],
            raising=False,
        )
        receipt = recorder.run_scenario("normal_tray_quit", work)
        if failures:
            raise failures[0]
        assert receipt["exit_code"] == 0 and not receipt["running_note_left"]
        for folder in kept_folders:
            intervals = [
                json.loads(path.read_bytes()) for path in folder.glob("*.json")
            ]
            assert len(intervals) == (2 if both else 1)
            assert all(isinstance(interval["end_ms"], int) for interval in intervals)


@pytest.fixture
def switched(
    qapp: QApplication,
    request: pytest.FixtureRequest,
    profile_store: MemorySettingsStore,
) -> Iterator[tuple[DesktopApp, Transcripts]]:
    old_values = getattr(request, "param", {})
    store = profile_store
    store.values.update({"apps": [KEY], "targets": ["en"], **old_values})
    desktop = DesktopApp(store, None, FakeAppList())
    areas = [Rect(0, 0, 1920, 1040)]
    windows = CaptionWindows(store, MIC, lambda: areas)
    transcripts = Transcripts(windows, store, areas=lambda: areas)
    wire_caption_windows(windows, desktop, lambda: None)
    wire_transcripts(transcripts, desktop)
    windows.set_captioned([(KEY, APP_1)])
    yield desktop, transcripts
    transcripts.close()
    windows.close()
    desktop.close()


@pytest.mark.parametrize("switched", [{"transcript_attached": True}], indirect=True)
def test_the_transcript_opens_attached_beside_the_caption_window(
    switched: tuple[DesktopApp, Transcripts],
) -> None:
    _, transcripts = switched
    caption = transcripts.windows.windows[KEY]
    caption.setGeometry(100, 100, 600, 400)
    before = caption.geometry()
    transcripts.menu.actions()[0].trigger()
    shown = transcripts.shown[KEY]
    assert shown.isVisible()
    assert shown.parentWidget() is caption
    corner = caption.mapToGlobal(QPoint(0, 0))
    assert shown.x() >= corner.x() + before.width()
    assert shown.frameGeometry().top() == caption.frameGeometry().top()
    assert shown.frameGeometry().height() == caption.frameGeometry().height()
    assert caption.geometry() == before


@pytest.mark.row(115)
@pytest.mark.parametrize("switched", [{"transcript_attached": True}], indirect=True)
def test_replaying_the_selected_recording_survives_popping_out_and_attaching(
    switched: tuple[DesktopApp, Transcripts], qapp: QApplication, tmp_path
) -> None:
    desktop, transcripts = switched
    caption = transcripts.windows.windows[KEY]
    caption.setGeometry(100, 100, 600, 560)
    updates = finished_updates(20, source=APP_1)
    for update in updates:
        desktop.feed.apply(update)
    now = datetime.now(UTC)
    stamp = now.isoformat()
    archive = SqliteHistory(tmp_path / "recorded.db", rules=Retention(), now=now)
    selected = SessionHeader(
        "selected", stamp, stamp, "video", APP_1, "en", KEY, "", True
    )
    neighbour = replace(selected, id="neighbour", source_id="other-app")
    pending = replace(selected, id="pending-delete")
    legacy = replace(selected, id="legacy")
    for header in (selected, neighbour, pending, legacy):
        archive.add_lines(
            header,
            [
                SessionLine(
                    header.id, 1, stamp, header.id, "", start_ms=50, end_ms=160
                ),
                SessionLine(
                    header.id, 2, stamp, "Not recorded", "", start_ms=5000, end_ms=5050
                ),
            ],
        )

    assert archive.request_audio_deletion(pending.id)

    class Speaker:
        def __init__(self) -> None:
            self.said: list[str] = []
            self.blocks: list[tuple[bytes, int]] = []

        def play_clip(self, load, sounding, ended, fallback=None):
            self.blocks.append(next(load()))

        def voices(self) -> tuple[Voice, ...]:
            return (Voice("voice", "Voice", "en"),)

        def say(self, text, voice, rate, sounding, ended):
            self.said.append(text)
            ended(True)

        def stop(self):
            pass

    speaker = Speaker()
    page = HistoryPage(archive)
    calls = []

    def playback_for(session_id: str) -> SessionPlayback | None:
        calls.append(session_id)
        if archive.audio_deletion_pending(session_id):
            return None
        sound = 0.25 if session_id == selected.id else -0.25
        stretch = Stretch(
            "speech", 0, 8000, 3200, lambda _at, n: np.full(n, sound, np.float32)
        )
        audio = RecordedSession(
            (stretch,), 8000, has_history_timing=session_id != legacy.id
        )
        return SessionPlayback(audio, speaker, lambda *_: None)

    page.playback_for = playback_for
    transcripts.open_recorded_line = lambda reference, shown: page.open_session(
        reference.session_id, reference.line_number, replay_in=shown
    )
    ids = {
        str(updates[0].caption_id): LineRef(neighbour.id, 1),
        str(updates[1].caption_id): LineRef(selected.id, 2),
        str(updates[2].caption_id): LineRef(selected.id, 1),
    }
    transcripts.windows.line_for = lambda caption_id: ids.get(str(caption_id))
    transcripts.line_speaker = LineSpeaker(
        speaker, lambda _: Voice("voice", "Voice", "en")
    )
    try:
        transcripts.menu.actions()[0].trigger()
        qapp.processEvents()
        shown = transcripts.shown[KEY]
        shown.list.scroll_by(1000)
        anchor = shown.transcript.scroll.anchor
        assert anchor is not None
        lines = {line.caption_id: line for line in shown.transcript.lines}

        def listen(index: int) -> None:
            menu = shown.list.line_menu(lines[updates[index].caption_id])
            next(
                action
                for action in menu.actions()
                if action.text() in ("Play the recording", "Read aloud", "Stop")
            ).trigger()

        listen(0)
        assert page.session is None and len(speaker.said) == 1 and not calls
        listen(1)
        assert (
            page.session is None and len(speaker.said) == 2 and calls == [selected.id]
        )
        listen(2)
        session = page.session
        assert session is not None and session.header.id == selected.id
        assert not session.isWindow() and session.isVisible()
        playback = session.playback
        assert playback is not None
        assert playback.timeline.value() == 50
        ((pcm, rate),) = speaker.blocks
        assert rate == 8000 and np.all(np.frombuffer(pcm, dtype="<i2") == 8192)

        for invalid in (neighbour, pending, legacy):
            assert not page.open_session(invalid.id, 1, replay_in=shown)
            assert page.session is session and playback.timeline.value() == 50
        shown.attach.click()
        qapp.processEvents()
        assert shown.parentWidget() is None
        assert page.session is session and playback.timeline.value() == 50
        shown.attach.click()
        qapp.processEvents()
        assert shown.parentWidget() is caption
        assert page.session is session and playback.timeline.value() == 50
        assert len(speaker.blocks) == 1
        session.back.click()
        assert page.session is None
        assert shown.list.isVisible() and shown.transcript.scroll.anchor == anchor
        assert shown.attach.isVisible()
    finally:
        page.close()
        archive.close()


@pytest.mark.row(94)
def test_your_lines_are_labelled_you_in_the_same_transcript(
    switched: tuple[DesktopApp, Transcripts], qapp: QApplication
) -> None:
    desktop, transcripts = switched
    windows = transcripts.windows
    caption = windows.windows[KEY]
    caption.setGeometry(100, 100, 600, 500)
    windows.set_show_mic(KEY, True)
    app_line = finished_updates(1, source=APP_1)[0]
    your_line = finished_updates(1, source=MIC, start=1)[0]
    for update in (app_line, your_line):
        desktop.feed.apply(update)

    transcripts.show(KEY)
    qapp.processEvents()
    shown = transcripts.shown[KEY]
    shown.list.grab()
    assert KEY in shown.windowTitle()
    drawn = {line.caption_id: line for line, _, _ in shown.list.drawn}
    assert set(drawn) == {app_line.caption_id, your_line.caption_id}
    app_heading = shown.list._headings[drawn[app_line.caption_id].key]
    your_heading = shown.list._headings[drawn[your_line.caption_id].key]
    assert app_heading.you is None
    assert your_heading.you is not None
    start, end = your_heading.you
    assert your_heading.layout.text()[start:end] == "You"


@pytest.mark.parametrize("switched", [{"transcript_attached": True}], indirect=True)
def test_the_attached_transcript_follows_moves_and_resizes(
    switched: tuple[DesktopApp, Transcripts], qapp: QApplication
) -> None:
    _, transcripts = switched
    caption = transcripts.windows.windows[KEY]
    caption.setGeometry(100, 100, 600, 400)
    transcripts.menu.actions()[0].trigger()
    caption.move(220, 140)
    caption.resize(640, 440)
    qapp.processEvents()
    shown = transcripts.shown[KEY]
    assert (
        shown.frameGeometry().left()
        == caption.frameGeometry().right() + 1 + DOCK_GAP_PX
    )
    assert shown.frameGeometry().top() == caption.frameGeometry().top()
    assert shown.frameGeometry().height() == caption.frameGeometry().height()
    caption.setGeometry(1100, 180, 700, 460)
    qapp.processEvents()
    assert (
        shown.frameGeometry().right() + 1 + DOCK_GAP_PX
        == caption.frameGeometry().left()
    )
    assert shown.frameGeometry().top() == caption.frameGeometry().top()
    assert shown.frameGeometry().height() == caption.frameGeometry().height()


@pytest.mark.parametrize("switched", [{"transcript_attached": True}], indirect=True)
def test_with_no_room_on_either_side_it_opens_popped_out(
    switched: tuple[DesktopApp, Transcripts], qapp: QApplication
) -> None:
    _, transcripts = switched
    caption = transcripts.windows.windows[KEY]
    caption.setGeometry(0, 100, 1920, 400)
    transcripts.menu.actions()[0].trigger()
    qapp.processEvents()
    qapp.processEvents()
    shown = transcripts.shown[KEY]
    assert shown.parentWidget() is None
    assert transcripts.attached  # no room is temporary, not the learner's choice
    assert shown.attach.text() == "Attach"
    assert abs(shown.frameGeometry().center().x() - 960) <= 1


def test_a_freely_moved_popped_out_transcript_restores_its_rectangle(
    qapp: QApplication,
) -> None:
    store = MemorySettingsStore({"apps": [KEY], "targets": ["en"]})
    areas = [Rect(0, 0, 1920, 1040)]

    def make() -> tuple[DesktopApp, CaptionWindows, Transcripts]:
        desktop = DesktopApp(store, None, FakeAppList())
        windows = CaptionWindows(store, MIC, lambda: areas)
        transcripts = Transcripts(windows, store, areas=lambda: areas)
        wire_caption_windows(windows, desktop, lambda: None)
        wire_transcripts(transcripts, desktop)
        windows.set_captioned([(KEY, APP_1)])
        return desktop, windows, transcripts

    desktop, windows, transcripts = make()
    transcripts.show(KEY)
    shown = transcripts.shown[KEY]
    shown.attach.click()
    shown.setGeometry(321, 234, 640, 510)
    qapp.processEvents()
    expected = shown.frameGeometry()
    transcripts.save_now()
    saved_places = cast(dict[str, list[int]], store.values["transcript_free_places"])
    assert saved_places[KEY] == [
        expected.x(),
        expected.y(),
        expected.width(),
        expected.height(),
    ]
    transcripts.close()
    windows.close()
    desktop.close()

    desktop, windows, transcripts = make()
    transcripts.show(KEY)
    restored = transcripts.shown[KEY]
    qapp.processEvents()
    assert restored.parentWidget() is None
    assert restored.frameGeometry() == expected
    windows.windows[KEY].setGeometry(100, 100, 600, 400)
    restored.attach.click()
    assert restored.parentWidget() is windows.windows[KEY]
    restored.attach.click()
    qapp.processEvents()
    assert restored.parentWidget() is None
    assert restored.frameGeometry() == expected
    transcripts.save_now()
    saved_places = cast(dict[str, list[int]], store.values["transcript_free_places"])
    assert saved_places[KEY] == [
        expected.x(),
        expected.y(),
        expected.width(),
        expected.height(),
    ]
    transcripts.close()
    windows.close()
    desktop.close()


@pytest.mark.parametrize("switched", [{"transcript_attached": True}], indirect=True)
def test_opening_attached_does_not_take_focus_from_the_captioned_app(
    switched: tuple[DesktopApp, Transcripts], qapp: QApplication
) -> None:
    desktop, transcripts = switched
    video = QWidget()
    video.setWindowTitle("Fake video")
    video.show()
    video.activateWindow()
    qapp.processEvents()
    assert qapp.activeWindow() is video

    caption = transcripts.windows.windows[KEY]
    caption.setGeometry(100, 100, 500, 360)
    caption.show()
    qapp.processEvents()
    video.activateWindow()
    qapp.processEvents()
    transcripts.menu.actions()[0].trigger()
    qapp.processEvents()

    shown = transcripts.shown[KEY]
    if qapp.platformName() not in {"offscreen", "minimal"}:
        assert qapp.activeWindow() is video
    assert shown.isVisible()
    assert shown.parentWidget() is caption
    assert shown.testAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
    video.close()
    desktop.close()


@pytest.mark.timing
def test_opening_attached_is_within_its_budget(
    qapp: QApplication,
) -> None:
    """The caption action opens one attached Side panel per separate host."""
    areas = [Rect(0, 0, 3840, 1040)]
    warm_keys = [f"Warm browser {number}" for number in range(3)]
    warm_store = MemorySettingsStore({"apps": warm_keys, "targets": ["en"]})
    warm_desktop = DesktopApp(warm_store, None, FakeAppList())
    warm_windows = CaptionWindows(warm_store, MIC, lambda: areas)
    warm_transcripts = Transcripts(warm_windows, warm_store, areas=lambda: areas)
    wire_caption_windows(warm_windows, warm_desktop, lambda: None)
    wire_transcripts(warm_transcripts, warm_desktop)
    warm_windows.set_captioned(
        [
            (key, SourceId(f"budget-warm-{number}"))
            for number, key in enumerate(warm_keys)
        ]
    )
    warm_windows.separate()
    for key in warm_keys:
        warm_windows.windows[key].controls["transcript"].trigger()
    qapp.processEvents()
    warm_transcripts.close()
    warm_windows.close()
    warm_desktop.close()

    keys = [f"Browser {number}" for number in range(3)]
    store = MemorySettingsStore({"apps": keys, "targets": ["en"]})
    desktop = DesktopApp(store, None, FakeAppList())
    windows = CaptionWindows(store, MIC, lambda: areas)
    transcripts = Transcripts(windows, store, areas=lambda: areas)
    wire_caption_windows(windows, desktop, lambda: None)
    wire_transcripts(transcripts, desktop)
    windows.set_captioned(
        [(key, SourceId(f"budget-{number}")) for number, key in enumerate(keys)]
    )
    windows.separate()
    qapp.processEvents()  # settle caption paints; time only the learner's click
    controls = [windows.windows[key].controls["transcript"] for key in keys]
    measured = sampled(qapp, [control.trigger for control in controls], warm=False)
    if not budgets_not_judged():
        assert measured.median <= budgets.CLICK.ms, measured.describe()
    assert all(panel.isVisible() for panel in transcripts.side_panels.shown.values())
    assert len(transcripts.side_panels.shown) == len(keys)
    transcripts.close()
    windows.close()
    desktop.close()


def test_attached_transcript_uses_the_owners_logical_screen(
    qapp: QApplication,
) -> None:
    store = MemorySettingsStore(
        {"apps": [KEY], "targets": ["en"], "transcript_attached": True}
    )
    areas = [Rect(-1600, 0, 1600, 900), Rect(0, 0, 1920, 1040)]
    desktop = DesktopApp(store, None, FakeAppList())
    windows = CaptionWindows(store, MIC, lambda: areas)
    transcripts = Transcripts(windows, store, areas=lambda: areas)
    wire_caption_windows(windows, desktop, lambda: None)
    wire_transcripts(transcripts, desktop)
    windows.set_captioned([(KEY, APP_1)])
    caption = windows.windows[KEY]
    caption.setGeometry(-1500, 80, 500, 360)
    before = caption.geometry()
    transcripts.menu.actions()[0].trigger()
    qapp.processEvents()
    shown = transcripts.shown[KEY]
    # Qt's offscreen plugin adds a two-pixel synthetic frame only once a
    # negative-origin window maps; the requested logical gap remains exact.
    assert (
        abs(
            shown.frameGeometry().left()
            - (caption.frameGeometry().right() + 1 + DOCK_GAP_PX)
        )
        <= 2
    )
    assert shown.frameGeometry().top() == caption.frameGeometry().top()
    assert shown.frameGeometry().height() == caption.frameGeometry().height()
    assert caption.geometry() == before

    caption.setGeometry(1500, 120, 400, 410)
    before = caption.geometry()
    qapp.processEvents()
    assert (
        abs(
            shown.frameGeometry().right()
            + 1
            + DOCK_GAP_PX
            - caption.frameGeometry().left()
        )
        <= 2
    )
    assert shown.frameGeometry().top() == caption.frameGeometry().top()
    assert shown.frameGeometry().height() == caption.frameGeometry().height()
    assert caption.geometry() == before
    transcripts.close()
    windows.close()
    desktop.close()


def test_attached_transcript_tracks_between_differently_scaled_screens(
    qapp: QApplication,
) -> None:
    class ScaledScreens:
        """A platform adapter exposing raw pixels and each screen's DPR."""

        physical = (Rect(-1600, 0, 1600, 900), Rect(0, 0, 2880, 1560))
        scales = (1.0, 1.5)

        def work_areas(self) -> list[ScreenWorkArea]:
            return [
                ScreenWorkArea(area, scale, physical_coordinates=True)
                for area, scale in zip(self.physical, self.scales, strict=True)
            ]

    screens = ScaledScreens()
    store = MemorySettingsStore(
        {"apps": [KEY], "targets": ["en"], "transcript_attached": True}
    )
    desktop = DesktopApp(store, None, FakeAppList())
    windows = CaptionWindows(
        store,
        MIC,
        lambda: [screen.logical_geometry() for screen in screens.work_areas()],
    )
    transcripts = Transcripts(windows, store, screens=screens.work_areas)
    wire_caption_windows(windows, desktop, lambda: None)
    wire_transcripts(transcripts, desktop)
    windows.set_captioned([(KEY, APP_1)])
    caption = windows.windows[KEY]

    caption.setGeometry(-1500, 80, 500, 360)
    before = caption.geometry()
    transcripts.menu.actions()[0].trigger()
    qapp.processEvents()
    shown = transcripts.shown[KEY]
    assert (
        abs(
            shown.frameGeometry().left()
            - (caption.frameGeometry().right() + 1 + DOCK_GAP_PX)
        )
        <= 2
    )
    assert shown.frameGeometry().top() == caption.frameGeometry().top()
    assert shown.frameGeometry().height() == caption.frameGeometry().height()
    assert caption.geometry() == before

    # Assert the adapter contract only after the learner path above: reverting
    # production conversion must fail on the visible dock placement first.
    assert [screen.logical_geometry() for screen in screens.work_areas()] == [
        Rect(-1600, 0, 1600, 900),
        Rect(0, 0, 1920, 1040),
    ]
    assert screens.work_areas()[1].geometry.right == 2880

    # At 150%, the primary's logical right edge is 1920, not its physical
    # 2880.  Only the left has room, so physical-coordinate placement fails.
    caption.setGeometry(1400, 120, 500, 410)
    before = caption.geometry()
    qapp.processEvents()
    assert (
        abs(
            shown.frameGeometry().right()
            + 1
            + DOCK_GAP_PX
            - caption.frameGeometry().left()
        )
        <= 2
    )
    assert shown.frameGeometry().top() == caption.frameGeometry().top()
    assert shown.frameGeometry().height() == caption.frameGeometry().height()
    assert caption.geometry() == before
    transcripts.close()
    windows.close()
    desktop.close()


@pytest.mark.timing
def test_following_is_within_one_frame(
    switched: tuple[DesktopApp, Transcripts], qapp: QApplication
) -> None:
    _, transcripts = switched
    caption = transcripts.windows.windows[KEY]
    caption.setGeometry(100, 100, 600, 400)
    caption.controls["transcript"].trigger()
    positions = [(100 + number * 5, 100 + number * 3) for number in range(9)]
    within(
        budgets.FRAME,
        lambda: sampled(qapp, [partial(caption.move, x, y) for x, y in positions]),
    )


def test_two_joined_transcripts_change_mode_and_follow_together(
    qapp: QApplication,
) -> None:
    keys = ["Browser A", "Browser B"]
    store = MemorySettingsStore(
        {"apps": keys, "targets": ["en"], "transcript_attached": True}
    )
    desktop = DesktopApp(store, None, FakeAppList())
    areas = [Rect(0, 0, 3840, 1040)]
    windows = CaptionWindows(store, MIC, lambda: areas)
    transcripts = Transcripts(windows, store, areas=lambda: areas)
    wire_caption_windows(windows, desktop, lambda: None)
    wire_transcripts(transcripts, desktop)
    sources = (SourceId("a"), SourceId("b"))
    windows.set_captioned(list(zip(keys, sources, strict=True)))
    joined = windows.joined_window
    assert joined is not None
    joined.setGeometry(100, 100, 1000, 400)
    batches = [finished_updates(32, source=source) for source in sources]
    for batch in batches:
        for update in batch[:30]:
            desktop.feed.apply(update)
    for action in transcripts.menu.actions():
        action.trigger()
    qapp.processEvents()
    first, second = shown = [transcripts.shown[key] for key in keys]
    assert all(window.parentWidget() is joined for window in shown)
    first.list.scroll_by(1000)
    second.list.scroll_by(1400)
    anchors = [window.transcript.scroll.anchor for window in shown]
    assert all(anchor is not None for anchor in anchors)

    first.attach.click()
    assert all(window.parentWidget() is None for window in shown)
    assert all(window.attach.text() == "Attach" for window in shown)
    for batch in batches:
        desktop.feed.apply(batch[30])
    joined.hide()
    qapp.processEvents()
    assert all(window.isVisible() for window in shown)
    assert [window.transcript.scroll.anchor for window in shown] == anchors

    joined.show()
    joined.setGeometry(100, 100, 1000, 400)
    first.attach.click()
    assert all(window.parentWidget() is joined for window in shown)
    joined.setGeometry(180, 140, 1100, 440)
    qapp.processEvents()
    assert all(
        window.frameGeometry().top() == joined.frameGeometry().top()
        and window.frameGeometry().height() == joined.frameGeometry().height()
        for window in shown
    )
    assert [window.transcript.scroll.anchor for window in shown] == anchors

    second.close()
    first.attach.click()
    qapp.processEvents()
    assert first.isVisible() and first.parentWidget() is None
    assert not second.isVisible() and second.parentWidget() is None
    first.attach.click()
    qapp.processEvents()
    assert first.isVisible() and first.parentWidget() is joined
    assert not second.isVisible() and second.parentWidget() is joined
    for batch in batches:
        desktop.feed.apply(batch[31])
    transcripts.menu.actions()[1].trigger()
    qapp.processEvents()
    assert second.isVisible() and second.parentWidget() is joined
    assert [window.transcript.scroll.anchor for window in shown] == anchors
    for window, batch in zip(shown, batches, strict=True):
        assert [line.caption_id for line in window.transcript.lines] == [
            update.caption_id for update in batch
        ]

    joined.move(220, 200)
    second.close()
    qapp.processEvents()
    assert first.isVisible() and not second.isVisible()

    first_caption = windows.windows[keys[0]]
    joined.controls["separate"].trigger()
    qapp.processEvents()
    assert first.isVisible() and first.parentWidget() is first_caption
    assert not second.isVisible() and second.parentWidget() is windows.windows[keys[1]]
    assert [window.transcript.scroll.anchor for window in shown] == anchors

    first_caption.controls["join"].trigger()
    qapp.processEvents()
    joined_again = windows.joined_window
    assert joined_again is not None
    assert first.isVisible() and first.parentWidget() is joined_again
    assert not second.isVisible() and second.parentWidget() is joined_again
    transcripts.menu.actions()[1].trigger()
    qapp.processEvents()
    assert second.isVisible()
    assert [window.transcript.scroll.anchor for window in shown] == anchors
    transcripts.close()
    windows.close()
    desktop.close()


def test_two_joined_transcripts_fall_back_without_changing_preference(
    qapp: QApplication,
) -> None:
    keys = ["Browser A", "Browser B"]
    store = MemorySettingsStore(
        {"apps": keys, "targets": ["en"], "transcript_attached": True}
    )
    areas = [Rect(-1200, 0, 1200, 800)]

    def make() -> tuple[DesktopApp, CaptionWindows, Transcripts]:
        desktop = DesktopApp(store, None, FakeAppList())
        windows = CaptionWindows(store, MIC, lambda: areas)
        transcripts = Transcripts(windows, store, areas=lambda: areas)
        wire_caption_windows(windows, desktop, lambda: None)
        wire_transcripts(transcripts, desktop)
        windows.set_captioned(
            [(keys[0], SourceId("joined-a")), (keys[1], SourceId("joined-b"))]
        )
        return desktop, windows, transcripts

    desktop, windows, transcripts = make()
    joined = windows.joined_window
    assert joined is not None
    joined.setGeometry(-1200, 100, 1200, 400)
    for action in transcripts.menu.actions():
        action.trigger()
    qapp.processEvents()
    assert all(transcripts.shown[key].parentWidget() is None for key in keys)
    centres = [transcripts.shown[key].frameGeometry().center().x() for key in keys]
    assert all(abs(center + 600) <= 4 for center in centres), centres
    assert transcripts.attached
    transcripts.save_now()
    assert store.values["transcript_attached"] is True
    transcripts.close()
    windows.close()
    desktop.close()

    areas[:] = [Rect(-2000, 0, 4000, 800)]
    desktop, windows, transcripts = make()
    assert transcripts.attached
    joined = windows.joined_window
    assert joined is not None
    joined.setGeometry(-1000, 100, 1000, 400)
    for action in transcripts.menu.actions():
        action.trigger()
    qapp.processEvents()
    assert all(transcripts.shown[key].parentWidget() is joined for key in keys)
    transcripts.close()
    windows.close()
    desktop.close()


@pytest.mark.parametrize("joined", [False, True], ids=["caption", "joined"])
@pytest.mark.parametrize("action", ["hide", "close"])
@pytest.mark.parametrize("popped_out", [False, True], ids=["attached", "popped-out"])
def test_owner_lifecycle_only_closes_or_hides_attached_transcripts(
    qapp: QApplication, joined: bool, action: str, popped_out: bool
) -> None:
    keys = ["Browser A", "Browser B"] if joined else [KEY]
    store = MemorySettingsStore(
        {"apps": keys, "targets": ["en"], "transcript_attached": True}
    )
    areas = [Rect(0, 0, 3840, 1040)]
    desktop = DesktopApp(store, None, FakeAppList())
    windows = CaptionWindows(store, MIC, lambda: areas)
    transcripts = Transcripts(windows, store, areas=lambda: areas)
    wire_caption_windows(windows, desktop, lambda: None)
    wire_transcripts(transcripts, desktop)
    windows.set_captioned(
        [(key, SourceId(f"lifecycle-{number}")) for number, key in enumerate(keys)]
    )
    owner = windows.joined_window if joined else windows.windows[keys[0]]
    assert owner is not None
    owner.setGeometry(100, 100, 800, 400)
    transcripts.menu.actions()[0].trigger()
    shown = transcripts.shown[keys[0]]
    if popped_out:
        shown.attach.click()
    assert shown.isVisible()

    getattr(owner, action)()
    qapp.processEvents()
    assert shown.isVisible() is popped_out
    transcripts.close()
    windows.close()
    desktop.close()


@pytest.mark.parametrize("switched", [{"transcript_attached": True}], indirect=True)
def test_closing_the_caption_window_closes_its_attached_transcript(
    switched: tuple[DesktopApp, Transcripts], qapp: QApplication
) -> None:
    _, transcripts = switched
    caption = transcripts.windows.windows[KEY]
    caption.setGeometry(100, 100, 600, 400)
    caption.show()
    qapp.processEvents()
    transcripts.menu.actions()[0].trigger()
    shown = transcripts.shown[KEY]
    caption.hide()
    qapp.processEvents()
    assert not shown.isVisible()


def test_the_tray_has_a_transcript_per_app_captioned(
    switched: tuple[DesktopApp, Transcripts],
) -> None:
    desktop, transcripts = switched
    menu = desktop.tray_menu
    entries = [a.menu() for a in menu.actions() if a.menu() is not None]
    # the tray's only menu: dictation's language menu is retired (1871)
    assert entries == [transcripts.menu]
    names = [a.text() for a in transcripts.menu.actions()]
    assert names == [KEY]
    transcripts.menu.actions()[0].trigger()
    assert transcripts.shown[KEY].isVisible()
    order = [a.text() for a in menu.actions()]
    assert order.index("Transcript") < order.index("Report a problem…")


def test_the_tray_and_a_transcript_take_the_apps_name_once_its_source_is_found(
    switched: tuple[DesktopApp, Transcripts],
) -> None:
    """At every start the windows open before capture finds the apps: the
    caption windows took the app's name then (141), but the tray's
    Transcript menu kept the file name ("vlc.exe") until a setting changed
    (polyglotic-hq 184)."""
    desktop, transcripts = switched
    transcripts.show(KEY)
    desktop.set_app_sources({APP_1: (KEY, "Browser")})
    assert [a.text() for a in transcripts.menu.actions()] == ["Browser"]
    shown = transcripts.shown[KEY]
    assert shown.label.name == "Browser"
    assert shown.windowTitle() == "Browser - Transcript"


def test_captions_reach_its_transcript_with_the_window_closed(
    switched: tuple[DesktopApp, Transcripts],
) -> None:
    desktop, transcripts = switched
    for update in finished_updates(3, source=APP_1):
        desktop.feed.apply(update)
    assert len(transcripts.transcripts[KEY].lines) == 3


@pytest.mark.parametrize(
    "switched",
    [{"transcript_length": "session", "transcript_ask_at_quit": False}],
    indirect=True,
)
def test_a_transcripts_list_is_the_newest_1000_lines_whatever_the_file_says(
    switched: tuple[DesktopApp, Transcripts],
    profile_store: MemorySettingsStore,
) -> None:
    """The length choice and Quit's question went with the flattened
    Settings (decision 0306): every transcript lists the newest 1,000
    lines; `transcript_length` and `transcript_ask_at_quit` stay on disk,
    unread."""
    desktop, transcripts = switched
    store = profile_store
    desktop.settings.update(locked=True)
    for update in finished_updates(1_030, source=APP_1):
        desktop.feed.apply(update)
    found = transcripts.transcripts[KEY]
    assert len(found.lines) == 1_000
    assert store.values["transcript_length"] == "session"
    assert store.values["transcript_ask_at_quit"] is False


def test_the_live_list_stays_fixed_while_copy_keeps_the_whole_session(
    switched: tuple[DesktopApp, Transcripts], qapp: QApplication
) -> None:
    """Driving the live Transcript feed past `TRANSCRIPT_LINES` keeps the
    viewport fixed on the newest rows while visible Copy all retains both
    the opening and closing rows of the session."""
    desktop, transcripts = switched
    QGuiApplication.clipboard().setText("")
    transcripts.show(KEY)
    shown = transcripts.shown[KEY]
    shown.animate = False
    shown.resize(max(900, style.px(FOLD_BELOW) + 80), 600)
    qapp.processEvents()

    first_text = "Synthetic opening caption row."
    last_text = "Synthetic closing caption row."
    updates = finished_updates(TRANSCRIPT_LINES + 30, source=APP_1)
    updates[0] = replace(
        updates[0],
        clauses=(
            replace(
                updates[0].clauses[0],
                original=first_text,
                translations={EN: "First synthetic translation."},
                links={},
                words=(),
            ),
        ),
    )
    updates[-1] = replace(
        updates[-1],
        clauses=(
            replace(
                updates[-1].clauses[0],
                original=last_text,
                translations={EN: "Last synthetic translation."},
                links={},
                words=(),
            ),
        ),
    )
    for update in updates:
        desktop.feed.apply(update)
    qapp.processEvents()

    shown.list.go_to_oldest()
    qapp.processEvents()
    shown.list.repaint()

    assert len(shown.list.lines) == TRANSCRIPT_LINES
    assert shown.list.lines[0].caption_id == updates[30].caption_id
    assert shown.list.lines[-1].caption_id == updates[-1].caption_id
    assert not shown.list.show_caption(updates[0].caption_id)
    assert shown.list.placed
    assert all(
        line.caption_id != updates[0].caption_id for line, _ in shown.list.placed
    )
    assert all(
        first_text not in row.text for line in shown.list.lines for row in line.rows
    )
    assert any(last_text in row.text for row in shown.list.lines[-1].rows)

    copy_button = shown.buttons["copy"]
    assert copy_button.isVisible()
    copy_button.click()
    qapp.processEvents()
    copied = QGuiApplication.clipboard().text()
    assert first_text in copied
    assert last_text in copied
    assert copied.count("\n\n") == len(updates) - 1


def test_its_commands_are_today_s(
    switched: tuple[DesktopApp, Transcripts],
) -> None:
    desktop, transcripts = switched
    transcripts.show(KEY)
    shown = transcripts.shown[KEY]
    follow_transcripts(transcripts)
    assert "timing" not in shown.buttons  # Instant only (DECISIONS #325)
    desktop.pause.setChecked(True)
    assert shown.notice.text() == "Paused"
    desktop.pause.setChecked(False)
    desktop.set_connection(ConnectionState.WAITING, 5.0)
    assert shown.notice.text() == "Reconnecting"


def test_its_rail_shows_the_session_s_panels(
    switched: tuple[DesktopApp, Transcripts],
) -> None:
    desktop, transcripts = switched
    transcripts.panels = Panels(desktop.settings, transcripts.windows)
    transcripts.show(KEY)
    shown = transcripts.shown[KEY]
    shown.animate = False
    shown.toggle_rail()
    (languages,) = shown.rail.panels  # the look's and Timing went (0306, #325)
    assert isinstance(languages, LanguagesPanel)
    languages.spoken.choose("zh")  # a change in the rail: today's setting
    assert desktop.settings.value.spoken_language == "zh"
    follow_transcripts(transcripts)  # the window theme, today's
    assert shown.theme == transcripts.theme


if __name__ == "__main__":
    _recording_journey(Path(sys.argv[1]), sys.argv[2])
