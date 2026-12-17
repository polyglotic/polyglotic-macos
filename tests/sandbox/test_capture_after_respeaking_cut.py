"""Normal microphone capture after the retired re-speaking mask is cut."""

from typing import Any

from PySide6.QtWidgets import QApplication
from tests.test_speech_pipeline import FakeCapture, LoudnessDetector, drain, pattern
from tests.ui.fakes import FakeAppList, MemorySettingsStore
from tools.recorded_captions import clause, finished

from polyglotic_desktop import main
from polyglotic_desktop.core.listening.sources import Source, SourceId
from polyglotic_desktop.core.listening.timing import (
    CaptionTiming,
    SpeechKind,
    TranscriptionRequest,
)
from polyglotic_desktop.platform.speech_pipeline import SpeechPipeline
from polyglotic_desktop.ports.capture import SourceCategory
from polyglotic_desktop.ui.app import DesktopApp

APP_NAME = "Web Browser"
MIC = Source(SourceId("mic"), SourceCategory.MIC)


def test_normal_microphone_caption_reaches_the_production_wired_display(
    qapp: QApplication, linux_startup: dict[str, Any]
) -> None:
    """The supported startup paints, then the mic-to-window path shows You."""
    assert linux_startup["exit_code"] == 0
    assert linux_startup["notes"]["main_window_grab"]["is_null"] is False

    store = MemorySettingsStore({"apps": [APP_NAME], "caption_mic": True})
    desktop = DesktopApp(store, None, FakeAppList())
    interface = main.new_interface(desktop, store, None, per_app=True)
    main.wire_caption_windows(interface.windows, desktop, lambda: None)
    interface.windows.set_captioned([(APP_NAME, SourceId("app-1"))])
    pipeline = SpeechPipeline(
        LoudnessDetector, CaptionTiming(live_update_interval=None)
    )
    try:
        # The capture adapter's callback is the production pipeline boundary.
        pipeline.add_source(
            MIC,
            FakeCapture(pattern((0.5, False), (1.5, True), (1.0, False))),
            hears_the_app=True,
        )
        requests = [
            decision
            for decision, _audio in drain(pipeline)
            if isinstance(decision, TranscriptionRequest)
            and decision.kind is SpeechKind.FINISHED
        ]
        assert len(requests) == 1

        request = requests[0]
        desktop.feed.worker_ingress(
            finished(
                str(request.caption_id),
                clause("Synthetic microphone speech.", ""),
                source=request.source.id,
            )
        )
        qapp.processEvents()

        window = interface.windows.windows[APP_NAME]
        rows = [row.text for line in window.view.lines for row in line.rows]
        assert "Synthetic microphone speech." in rows
        assert len(window.view.lines) == 1
        assert window.view.lines[0].by_you
        assert window.view.lines[0].label.startswith("You")
        assert not window.grab().isNull()
    finally:
        pipeline.stop()
        interface.close()
        desktop.close()
        qapp.processEvents()
