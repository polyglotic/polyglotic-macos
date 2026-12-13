"""Rows 13, 14, 15 and the rest of 89: studying beside the captions in the
attached or popped-out transcript (polyglotic-hq 2109, Decision 301).

Each test names its plant: the one-line production change it must catch."""

from collections.abc import Callable, Iterator

import pytest
from PySide6.QtWidgets import QApplication
from tests.ui.fakes import FakeAppList, MemorySettingsStore
from tests.ui_next.made_up import finished_updates
from tests.ui_next.test_attached_transcript_rows import (
    AREA,
    KEY,
    Attached,
)
from tests.ui_next.test_lookup_card import chinese_tools
from tools.recorded_captions import APP, MIC

from polyglotic_desktop.core.listening.sources import MIC as SOURCE_MIC
from polyglotic_desktop.core.listening.sources import SourceId, SourceLabel
from polyglotic_desktop.main import wire_caption_windows, wire_transcripts
from polyglotic_desktop.ports.speaker import Voice
from polyglotic_desktop.ui.app import DesktopApp
from polyglotic_desktop.ui_next import line_actions
from polyglotic_desktop.ui_next.caption_window import CaptionWindow
from polyglotic_desktop.ui_next.caption_windows import CaptionWindows
from polyglotic_desktop.ui_next.line_actions import LineActionKey, LineSpeaker
from polyglotic_desktop.ui_next.side_panel import SidePanel
from polyglotic_desktop.ui_next.transcript_window import TranscriptWindow
from polyglotic_desktop.ui_next.transcripts import DOCK_GAP_PX, Transcripts

OPEN_IN_VIDEO_MS = 30
"""Row 89's budget for opening the transcript in Video, subtitles showing,
in ms (one frame pair at 60 Hz, as row 6's `OPEN_ATTACHED_MS`; 10-50 is the
range the row was argued over). Judged on gpubox's complete run,
`timing`-marked here."""


class SpeakerFake:
    """The Speaker port, saying nothing."""

    def say(self, text, voice, rate, sounding, ended) -> None:
        pass

    def stop(self) -> None:
        pass

    def voices(self) -> tuple[Voice, ...]:
        return (Voice("made-up", "Made-up voice", "zh"),)


def opened(made: Attached) -> TranscriptWindow:
    """The transcript, opened from its caption window's Transcript button,
    as `main` wires it."""
    made.transcripts.show(KEY)
    shown = made.transcripts.shown[KEY]
    if shown.parentWidget() is None:
        shown.attach.click()
    made.qapp.processEvents()
    return shown


@pytest.fixture
def attached(qapp: QApplication) -> Iterator[Attached]:
    made = Attached(qapp)
    yield made
    made.close()


@pytest.mark.row(13)
def test_row13_the_line_menu_offers_save_listen_copy_first_with_their_keys(
    qapp: QApplication,
) -> None:
    # Plant (transcript_window.py): Copy first again.
    tools = chinese_tools()
    windows = CaptionWindows(None, MIC, lambda: [AREA], learner=tools)
    windows.set_labels({APP: SourceLabel("Discord", "#4dd0e1")}, "You")
    transcripts = Transcripts(windows, None, learner=tools, areas=lambda: [AREA])
    speaker = SpeakerFake()
    transcripts.line_speaker = LineSpeaker(
        speaker, lambda _language: speaker.voices()[0]
    )  # as `main` gives it
    windows.set_captioned([(KEY, APP)])
    try:
        for update in finished_updates(30):
            windows.apply(update)
            transcripts.apply(update)
        caption = windows.windows[KEY]
        caption.controls["transcript"].trigger()
        shown = caption.window().findChild(SidePanel)
        assert shown is not None
        shown.tabs["transcript"].click()
        shown.canvas.repaint()
        qapp.processEvents()
        line, _laid, at = shown.canvas.drawn[-1]
        menu = shown.canvas.menu_at(at.y() + 1)  # the line under the pointer
        assert menu is not None
        bar = line_actions.actions()  # the caption's hover bar's declarations
        wanted = [
            line_actions.by_key(bar, key)
            for key in (LineActionKey.SAVE, LineActionKey.LISTEN, LineActionKey.COPY)
        ]
        items = menu.actions()
        assert [(a.text(), a.shortcut()) for a in items[:3]] == [
            (w.name, w.shortcut) for w in wanted
        ]
        assert [a.text() for a in items[3:]][:1] == ["Copy what was said"]
        menu.deleteLater()
        assert line.key in {drawn.key for drawn, _, _ in shown.canvas.drawn}
    finally:
        transcripts.close()
        windows.close()


def assert_beside(shown: TranscriptWindow, caption: CaptionWindow) -> None:
    """Row 13's arrangement: the frames share top and height, one gap apart."""
    frame, band = shown.frameGeometry(), caption.frameGeometry()
    assert shown.parentWidget() is caption
    assert frame.top() == band.top()
    assert frame.height() == band.height()
    assert frame.left() - (band.right() + 1) == DOCK_GAP_PX


@pytest.mark.row(13)
def test_row13_the_attached_transcript_sits_beside_the_captions_one_gap_apart(
    attached: Attached,
) -> None:
    # Plant (transcripts.py `_place`): 8 px more gap.
    before = attached.caption.frameGeometry()
    shown = opened(attached)
    assert_beside(shown, attached.caption)
    assert attached.caption.frameGeometry() == before


@pytest.mark.row(15)
@pytest.mark.row(14)
def test_row15_pop_out_leaves_the_captions_still_and_attach_brings_it_back_in_one_press(
    attached: Attached,
) -> None:
    # Plant (transcripts.py `_toggle_attachment`): skip `_place`.
    shown = opened(attached)
    caption = attached.caption
    before = caption.frameGeometry()
    assert shown.attach.text() == "Pop out"
    shown.attach.click()  # Pop out
    attached.qapp.processEvents()
    assert shown.parentWidget() is None
    assert shown.isVisible()
    assert caption.isVisible()
    assert caption.frameGeometry() == before  # 0 px
    assert shown.attach.text() == "Attach"
    shown.attach.click()  # one press of Attach
    attached.qapp.processEvents()
    assert_beside(shown, caption)
    assert caption.frameGeometry() == before


class Restartable:
    """The app's caption windows and transcripts over one settings store,
    made again as a restart makes them (`main`'s wiring)."""

    def __init__(self, qapp: QApplication) -> None:
        self.qapp = qapp
        self.store = MemorySettingsStore({"apps": [KEY], "targets": ["en"]})
        self.made: list[Callable[[], None]] = []

    def start(self) -> tuple[CaptionWindows, Transcripts]:
        desktop = DesktopApp(self.store, None, FakeAppList())
        windows = CaptionWindows(self.store, SOURCE_MIC, lambda: [AREA])
        transcripts = Transcripts(windows, self.store, areas=lambda: [AREA])
        wire_caption_windows(windows, desktop, lambda: None)
        wire_transcripts(transcripts, desktop)
        windows.set_captioned([(KEY, SourceId("app-1"))])
        windows.windows[KEY].setGeometry(100, 600, 600, 300)
        self.qapp.processEvents()

        def stop() -> None:
            transcripts.close()
            windows.close()
            desktop.close()

        self.made.append(stop)
        return windows, transcripts

    def stop(self) -> None:
        while self.made:
            self.made.pop()()


@pytest.fixture
def restartable(qapp: QApplication) -> Iterator[Restartable]:
    made = Restartable(qapp)
    yield made
    made.stop()


@pytest.mark.row(14)
def test_row14_the_arrangement_and_close_each_do_one_thing_and_survive_a_restart(
    restartable: Restartable,
) -> None:
    # Plant (transcripts.py `save_now`): ATTACHED_KEY not saved.
    qapp = restartable.qapp
    windows, transcripts = restartable.start()
    caption = windows.windows[KEY]
    transcripts.show(KEY)
    shown = transcripts.shown[KEY]
    shown.attach.click()
    assert shown.parentWidget() is caption
    shown.attach.click()  # Pop out: it only moves the transcript
    assert shown.parentWidget() is None
    assert caption.isVisible()
    shown.setGeometry(321, 134, 640, 410)
    qapp.processEvents()
    expected = shown.frameGeometry()
    before = caption.frameGeometry()
    shown.close()  # the frame's x: it only closes the transcript
    qapp.processEvents()
    assert not shown.isVisible()
    assert caption.isVisible()
    assert caption.frameGeometry() == before
    transcripts.save_now()
    restartable.stop()

    windows, transcripts = restartable.start()  # the restart
    transcripts.show(KEY)
    qapp.processEvents()
    restored = transcripts.shown[KEY]
    assert restored.parentWidget() is None  # still popped out
    assert restored.attach.text() == "Attach"
    assert restored.frameGeometry() == expected  # at its rectangle
    assert restartable.store.values["transcript_attached"] is False
