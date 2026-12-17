"""The Instant caption window traces its own paint."""

from collections.abc import Callable
from dataclasses import replace

from PySide6.QtWidgets import QApplication
from tests.ui.fakes import FakeAppList, MemorySettingsStore
from tests.ui_next.made_up import finished_updates
from tests.ui_next.test_caption_window import window_of

from polyglotic_desktop.core.listening.captions import CaptionUpdate, SpeechTimes
from polyglotic_desktop.core.listening.sources import SourceId
from polyglotic_desktop.main import new_interface, wire_caption_windows
from polyglotic_desktop.main.qt_listener import QtListener
from polyglotic_desktop.perf import trace
from polyglotic_desktop.perf.trace import Tracer, speech_key
from polyglotic_desktop.ui.app import DesktopApp


class Clock:
    """A made-up monotonic clock shared by every trace stage in the journey."""

    now = 10.0

    def __call__(self) -> float:
        return self.now


class FakeTransport:
    """The listening transport boundary, delivering through its real callback."""

    def __init__(self, received: Callable[[CaptionUpdate], None]) -> None:
        self.received = received

    def deliver(self, update: CaptionUpdate) -> None:
        self.received(update)


def test_an_instant_caption_grabs_its_paint_without_a_paced_release(
    qapp: QApplication,
) -> None:
    """The learner-facing receive and paint entry points make the trace."""
    tracer = Tracer()
    before = trace.use(tracer)
    window = window_of(qapp, captions=0)
    try:
        update = finished_updates(1, source=window.source)[0]
        key = speech_key(update.caption_id, update.kind.value, None, 1.0)
        tracer.decided(key, 1.01, 1.02, 1.0)
        seq = tracer.sending(key, "video", 1.0, taken=1.03)
        tracer.mark(seq, "applied", 1.04)
        update = replace(update, times=SpeechTimes(0.0, 1.0, 0.0, 0.0, seq=seq))

        assert window.receive(update)
        window.show()
        picture = window.grab()
        qapp.processEvents()
        tracer.flush()

        assert not picture.isNull()
        [record] = tracer.recent()
        assert record["end"] == "painted"
        assert {"applied", "windowed", "painted"} <= record["t"].keys()
        assert "released" not in record["t"] and "pace" not in record
    finally:
        window.close()
        trace.use(before)


def test_the_wired_app_paints_an_instant_caption_without_a_pace_release(
    qapp: QApplication,
) -> None:
    """The composed app traces a listening answer through its real windows."""
    clock = Clock()
    tracer = Tracer(clock=clock)
    before = trace.use(tracer)
    store = MemorySettingsStore({"apps": ["Made-up Player"], "targets": ["en"]})
    desktop = DesktopApp(store, None, FakeAppList())
    interface = new_interface(desktop, store, None, per_app=True)
    wire_caption_windows(interface.windows, desktop, lambda: None)
    listener = QtListener(desktop, None)
    transport = FakeTransport(listener.caption_updated)
    interface.windows.set_captioned([("Made-up Player", SourceId("made-up-source"))])
    qapp.processEvents()
    window = interface.windows.windows["Made-up Player"]
    try:
        update = finished_updates(1, source=window.source)[0]
        key = speech_key(update.caption_id, update.kind.value, None, 9.0)
        tracer.decided(key, delivered=9.01, detected=9.02, heard=9.0)
        seq = tracer.sending(key, "video", 1.0, taken=9.03)
        update = replace(update, times=SpeechTimes(8.0, 9.0, 0.0, 0.0, seq=seq))

        interface.hub.window.show()
        window.show()
        clock.now = 10.1
        transport.deliver(update)
        qapp.processEvents()  # queued listener -> feed -> production windows
        clock.now = 10.2
        main_picture = interface.hub.window.grab()
        caption_picture = window.grab()
        qapp.processEvents()

        assert [line.caption_id for line in window.view.lines] == [update.caption_id]
        assert not main_picture.isNull() and not caption_picture.isNull()
        [record] = tracer.recent()
        assert record["end"] == "painted"
        assert {"applied", "windowed", "painted"} <= record["t"].keys()
        assert "released" not in record["t"] and "pace" not in record
    finally:
        interface.close()
        desktop.close()
        trace.use(before)
        qapp.processEvents()
