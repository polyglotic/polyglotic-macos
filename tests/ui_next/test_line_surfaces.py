"""Line actions retain their owner through changes of host and playback source."""

from collections.abc import Callable, Iterator
from contextlib import closing

import pytest
from PySide6.QtCore import QEvent, Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QApplication
from shiboken6 import isValid
from tests.ui_next.made_up import FakeSpeaker
from tests.ui_next.test_save_strip import (
    APP,
    _caption_hosts,
    _make_caption_update,
    _make_caption_window,
    _MemoryLearning,
)

from polyglotic_desktop.core.learning.vocabulary import Vocabulary
from polyglotic_desktop.core.listening.caption_model import Words
from polyglotic_desktop.core.listening.display import RowKind
from polyglotic_desktop.core.listening.read_aloud import Stretch
from polyglotic_desktop.ports.speaker import Voice
from polyglotic_desktop.ui_next.caption_window import CaptionWindow
from polyglotic_desktop.ui_next.joined_window import JoinedWindow
from polyglotic_desktop.ui_next.line_karaoke import LineSpeaker
from polyglotic_desktop.ui_next.selection_reading import SelectionReading
from polyglotic_desktop.ui_next.views.caption_window import JoinedChoices
from polyglotic_desktop.ui_next.views.sentences import SideAloud


@pytest.fixture
def caption(qapp: QApplication) -> Iterator[CaptionWindow]:
    with closing(_MemoryLearning()) as learner:
        win = _make_caption_window(qapp, learner, lines_spec=[("First.", "First.")])
        try:
            yield win
        finally:
            if isValid(win):
                win.close()
                win.deleteLater()


@pytest.mark.parametrize("action", ["hide", "close", "join"])
def test_leaving_caption_closes_strip_and_releases_scroll(
    caption: CaptionWindow, action: str
) -> None:
    host = JoinedWindow(JoinedChoices())
    try:
        if action != "hide":
            # A hidden window can change host or close without another hide event.
            caption.hide()
        caption._set_hovered_line(caption.view.lines[-1].key)
        caption.line_save_button.click()
        strip = caption.save_strip
        assert strip is not None and not caption.view.scroll.following
        if action == "hide":
            caption.hide()
        elif action == "close":
            caption.close()
        else:
            caption.set_host(host)
        assert caption.save_strip is None
        assert strip.isHidden()
        assert caption.view.scroll.following and not caption.view.scroll.sticky
    finally:
        if caption.host is host:
            caption.set_host(None)
        host.close()
        host.deleteLater()


@pytest.mark.parametrize("surface", ["caption", "transcript"])
@pytest.mark.parametrize("success", [True, False])
def test_deferred_direct_save_releases_reservation_after_deletion(
    qapp: QApplication, surface: str, success: bool
) -> None:
    with closing(_MemoryLearning()) as learner:
        pending: list[Callable[[Vocabulary | None], None]] = []
        with _caption_hosts(learner) as (windows, transcripts):
            windows.set_captioned([("app", APP)])
            update = _make_caption_update("first", "First.", "First.")
            windows.apply(update)
            transcripts.apply(update)
            transcripts.show("app")
            win = windows.windows["app"]
            panel = transcripts.side_panels.shown[win]
            panel.select_tab("transcript")
            canvas = panel.canvas
            owner = win if surface == "caption" else canvas
            owner.sentence_vocabulary = lambda language, done: pending.append(done)
            line = win.view.lines[-1] if surface == "caption" else canvas.lines[-1]
            assert owner.toggle_sentence_save(line.key)
            bookmarks = windows.saved_occurrences
            assert bookmarks.pending
        qapp.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        assert not isValid(owner)
        (complete,) = pending
        complete(learner.vocabulary if success else None)
        assert not bookmarks.pending and not bookmarks.entries
        assert not learner.vocabulary.sentences


def test_listen_rebind_and_delete_stop_only_the_playing_window(
    caption: CaptionWindow, qapp: QApplication
) -> None:
    output = FakeSpeaker()
    speaker = LineSpeaker(output, lambda _: output.voices()[0], pc_voice_noticed=True)
    caption.line_speaker = speaker
    caption._set_hovered_line(caption.view.lines[-1].key)
    caption.line_listen_button.click()
    assert output.said
    stops = output.stops
    caption.line_speaker = None
    assert output.stops == stops + 1
    caption.line_speaker = speaker
    caption.line_listen_button.click()
    assert len(output.said) == 2
    stops = output.stops
    caption.deleteLater()
    qapp.sendPostedEvents(caption, QEvent.Type.DeferredDelete)
    assert output.stops == stops + 1


class _Reader(FakeSpeaker):
    def voices(self) -> tuple[Voice, ...]:
        return (Voice("test", "Test", "en-US"),)

    def read(self, chunks, voice, rate, sounding, ended, spoken) -> None:
        spoken(0, 0, 4)


def test_reader_rebind_respects_the_active_surface(qapp: QApplication) -> None:
    with (
        closing(_MemoryLearning()) as learner,
        _caption_hosts(learner) as (windows, transcripts),
    ):
        windows.set_captioned([("app", APP)])
        transcripts.show("app")
        win = windows.windows["app"]
        panel = transcripts.side_panels.shown[win]
        panel.select_tab("transcript")
        canvas = panel.canvas
        reading = SelectionReading(_Reader())
        win.use_say_it(reading)
        canvas.use_say_it(reading)
        kind = RowKind.ORIGINAL
        words = Words(kind, 0, 0, 4)
        side = SideAloud(kind, "en", (Stretch("Read", 0),), ((1, words),))
        reading.toggle(canvas, side)
        assert canvas.said_now == {1: [words]} and not win.canvas.said_now
        win.use_say_it(None)
        assert reading.reads(canvas, side)
        canvas.use_say_it(None)
        assert not canvas.said_now and reading.reading is None


def test_overlay_pill_paints_styled_background_and_border(
    caption: CaptionWindow, qapp: QApplication
) -> None:
    pill = caption.line_actions
    assert pill.testAttribute(Qt.WidgetAttribute.WA_StyledBackground)
    caption.show()
    caption._set_hovered_line(caption.view.lines[-1].key)
    qapp.processEvents()
    assert pill.isVisible()
    image = pill.grab().toImage()
    backdrop = QColor(caption.look.background)
    edge = image.pixelColor(0, image.height() // 2)
    pad = image.pixelColor(2, image.height() // 2)
    assert pad.rgb() == backdrop.rgb()
    assert edge.rgb() != pad.rgb()
