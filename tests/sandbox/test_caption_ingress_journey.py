"""Listening-worker captions cross the composed app's one queued ingress."""

import threading

from PySide6.QtWidgets import QApplication
from tests.ui.fakes import FakeAppList, MemorySettingsStore
from tools.recorded_captions import clause, finished

from polyglotic_desktop import main
from polyglotic_desktop.core.listening.captions import CaptionUpdate
from polyglotic_desktop.core.listening.sources import SourceId
from polyglotic_desktop.main.qt_listener import QtListener
from polyglotic_desktop.ui.app import DesktopApp

SOURCE = SourceId("made-up-player")
APP_NAME = "Media Player"


def test_worker_captions_reach_the_wired_windows_once_in_order(
    qapp: QApplication,
) -> None:
    store = MemorySettingsStore({"apps": [APP_NAME]})
    desktop = DesktopApp(store, None, FakeAppList())
    interface = main.new_interface(desktop, store, None, per_app=True)
    main.wire_caption_windows(interface.windows, desktop, lambda: None)
    main.wire_transcripts(interface.transcripts, desktop)
    interface.windows.set_captioned([(APP_NAME, SOURCE)])
    interface.transcripts.show(APP_NAME)
    listener = QtListener(desktop, None)
    applied: list[CaptionUpdate] = []
    desktop.feed.applied.connect(applied.append)
    first = finished("known-1", clause("We meet on Tuesday."), source=SOURCE)
    second = finished("known-2", clause("Bring the blue notebook."), source=SOURCE)
    corrected = finished("known-1", clause("We meet on Thursday."), source=SOURCE)
    submitted = threading.Barrier(2)

    def submit() -> None:
        for update in (first, second, corrected):
            listener.caption_updated(update)
        submitted.wait()

    worker = threading.Thread(target=submit)
    try:
        worker.start()
        submitted.wait()
        worker.join()
        assert applied == []
        assert desktop.feed.history.version == 0

        qapp.processEvents()

        assert applied == [first, second, corrected]
        window = interface.windows.windows[APP_NAME]
        visible = [row.text for line in window.view.lines for row in line.rows]
        transcript = interface.transcripts.transcripts[APP_NAME]
        transcribed = [row.text for line in transcript.lines for row in line.rows]
        expected = ["We meet on Thursday.", "Bring the blue notebook."]
        assert visible == expected
        assert transcribed == expected
        assert [str(line.caption_id) for line in window.view.lines] == [
            "known-1",
            "known-2",
        ]
        assert not interface.hub.window.grab().isNull()
    finally:
        worker.join()
        interface.close()
        desktop.close()
