"""The moved caption feed through the composed, offscreen application."""

from PySide6.QtWidgets import QApplication
from tests.ui.fakes import FakeAppList, MemorySettingsStore

from polyglotic_desktop import main
from polyglotic_desktop.core.listening.captions import CaptionUpdate
from polyglotic_desktop.core.listening.sources import SourceId
from polyglotic_desktop.ui.app import DesktopApp
from polyglotic_desktop.ui.recorded_captions import clause, finished

SOURCE = SourceId("app")
APP_NAME = "Video Player"


def test_finished_caption_and_correction_reach_the_wired_surfaces_once_in_order(
    qapp: QApplication,
) -> None:
    store = MemorySettingsStore({"apps": [APP_NAME]})
    desktop = DesktopApp(store, None, FakeAppList())
    interface = main.new_interface(desktop, store, None, per_app=True)
    main.wire_caption_windows(interface.windows, desktop, lambda: None)
    main.wire_transcripts(interface.transcripts, desktop)
    interface.windows.set_captioned([(APP_NAME, SOURCE)])
    interface.transcripts.show(APP_NAME)
    applied: list[CaptionUpdate] = []
    desktop.feed.applied.connect(applied.append)

    first = finished("caption-1", clause("We meet on Tuesday."), source=SOURCE)
    corrected = finished("caption-1", clause("We meet on Thursday."), source=SOURCE)
    try:
        desktop.feed.worker_ingress(first)
        qapp.processEvents()
        desktop.feed.worker_ingress(corrected)
        qapp.processEvents()

        caption_window = interface.windows.windows[APP_NAME]
        originals = [
            row.text for line in caption_window.view.lines for row in line.rows
        ]
        transcript = interface.transcripts.transcripts[APP_NAME]
        transcript_text = [row.text for line in transcript.lines for row in line.rows]

        assert applied == [first, corrected]
        assert [update.caption_id for update in applied] == ["caption-1", "caption-1"]
        assert "We meet on Tuesday." not in originals
        assert originals.count("We meet on Thursday.") == 1
        assert "We meet on Tuesday." not in transcript_text
        assert transcript_text.count("We meet on Thursday.") == 1
        assert not interface.hub.window.grab().isNull()
    finally:
        interface.close()
        desktop.close()
