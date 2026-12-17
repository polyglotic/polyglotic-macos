"""One listening-session record feeds both caption surfaces."""

import threading
from collections.abc import Sequence
from dataclasses import replace
from typing import Any

import pytest
from PySide6.QtWidgets import QApplication
from tests.ui.fakes import FakeAppList, MemorySettingsStore, chinese_tools
from tools.recorded_captions import clause, finished, live

from polyglotic_desktop import main
from polyglotic_desktop.core.listening.captions import SpeechTimes
from polyglotic_desktop.core.listening.sources import SourceId
from polyglotic_desktop.core.shared import WordInLine
from polyglotic_desktop.main.qt_listener import QtListener
from polyglotic_desktop.perf import trace
from polyglotic_desktop.ui.app import DesktopApp

SOURCE = SourceId("made-up-player")
APP_NAME = "Video Player"


def test_provisional_finish_and_correction_update_one_session_row(
    qapp: QApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The worker route preserves one identity and counts a delayed row once."""
    store = MemorySettingsStore({"apps": [APP_NAME]})
    tools = chinese_tools(ready=False)
    desktop = DesktopApp(store, tools, FakeAppList())
    interface = main.new_interface(desktop, store, None, per_app=True)
    main.wire_caption_windows(interface.windows, desktop, lambda: None)
    main.wire_transcripts(interface.transcripts, desktop)
    interface.windows.set_captioned([(APP_NAME, SOURCE)])
    interface.transcripts.show(APP_NAME)
    listener = QtListener(desktop, None)
    observations: list[str] = []
    desktop.feed.received.connect(lambda _update: observations.append("received"))
    desktop.feed.changed.connect(lambda: observations.append("changed"))
    desktop.feed.applied.connect(lambda _update: observations.append("applied"))
    desktop.feed.captioned.connect(lambda _source: observations.append("captioned"))
    ready: list[bool] = []
    desktop.feed.dictionary_ready.connect(lambda: ready.append(True))

    provisional = live("caption-1", clause("我的电脑"), source=SOURCE)
    completed = finished("caption-1", clause("我的电脑。"), source=SOURCE)
    corrected = finished("caption-1", clause("我的电脑又卡了。"), source=SOURCE)
    try:
        listener.caption_updated(provisional)
        qapp.processEvents()
        original_identity = desktop.feed.history.captions[0].key
        for update in (completed, corrected, corrected):
            listener.caption_updated(update)
            qapp.processEvents()

        (row,) = desktop.feed.history.captions
        caption_window = interface.windows.windows[APP_NAME]
        transcript = interface.transcripts.transcripts[APP_NAME]
        assert len(caption_window.view.lines) == len(transcript.lines) == 1
        assert caption_window.view.lines[0].key == transcript.lines[0].key
        assert row.key == original_identity
        assert [part.text for part in caption_window.view.lines[0].rows] == [
            "我的电脑又卡了。"
        ]
        assert [part.text for part in transcript.lines[0].rows] == ["我的电脑又卡了。"]
        assert observations == [
            "received",
            "changed",
            "applied",
            "received",
            "changed",
            "applied",
            "captioned",
            "received",
            "changed",
            "applied",
            "captioned",
            "received",
            "changed",
            "applied",
            "captioned",
        ]

        computer = tools.lookup("电脑")[0].entry_id
        assert tools.vocabulary.exposures(computer).heard == 0
        tools.prepare()
        for _ in range(200):
            qapp.processEvents()
            if ready:
                break
            threading.Event().wait(0.01)
        assert ready == [True]
        assert tools.vocabulary.exposures(computer).heard == 1

        boundary: list[tuple[str, int]] = []

        tracer = trace.tracer()
        mark = tracer.mark

        def observe_mark(seq: int | None, stage: str) -> None:
            if seq == 2491:
                boundary.append((stage, desktop.feed.history.version))
            mark(seq, stage)

        monkeypatch.setattr(tracer, "mark", observe_mark)
        count_finished = tools.vocabulary.caption_finished

        def observe_count(
            caption_id: str,
            words: Sequence[WordInLine],
            by_you: bool,
            source: str = "",
            forms: Sequence[str] = (),
            **count_options: Any,
        ) -> None:
            boundary.append(("exposure", desktop.feed.history.version))
            count_finished(caption_id, words, by_you, source, forms, **count_options)

        monkeypatch.setattr(tools.vocabulary, "caption_finished", observe_count)
        version = desktop.feed.history.version
        timed_correction = replace(
            corrected, times=SpeechTimes(0.0, 1.0, 1.1, 1.2, seq=2491)
        )
        listener.caption_updated(timed_correction)
        qapp.processEvents()

        assert boundary == [
            ("handed", version),
            ("applied", version + 1),
            ("exposure", version + 1),
        ]
        assert tools.vocabulary.exposures(computer).heard == 1
        assert not interface.hub.window.grab().isNull()
    finally:
        interface.close()
        desktop.close()
