import json
import logging
from datetime import time

from PySide6.QtCore import QObject
from tools.follow_trace import problems, records, replay

from polyglotic_desktop.perf import trace
from polyglotic_desktop.ui_next.follow_trace import record, watch_window


def test_record_is_content_free_and_only_written_when_detail_is_on(caplog) -> None:
    tracer = trace.Tracer()
    before = trace.use(tracer)
    try:
        with caplog.at_level(logging.INFO, logger=trace.TRACE_LOG):
            record(2, "scrolled_back", {"following": False, "source_count": 2})
            assert not caplog.records
            tracer.detail = True
            record(2, "scrolled_back", {"following": False, "source_count": 2})
        payload = json.loads(caplog.records[0].message)
        assert payload == {
            "action": "scrolled_back",
            "following": False,
            "kind": "follow",
            "source_count": 2,
            "window": 2,
        }
        assert "words from a caption" not in caplog.text
    finally:
        trace.use(before)


def test_a_window_is_watched_only_while_detail_is_on() -> None:
    """2026-12-01: `watch_window` put a Python event filter on every caption
    window for every learner, mouse moves included, though only the owner's
    detail trace reads it. With the trace off, nothing is installed."""
    tracer = trace.Tracer()
    before = trace.use(tracer)
    try:
        off = QObject()
        watch_window(off)
        assert not hasattr(off, "_follow_trace_watcher")
        tracer.detail = True
        on = QObject()
        watch_window(on)
        assert getattr(on, "_follow_trace_watcher").parent() is on  # noqa: B009
    finally:
        trace.use(before)


def test_reader_filters_by_time_and_flags_each_invariant() -> None:
    items = [
        "2026-12-01 00:37:59,000 " + json.dumps({"kind": "follow"}),
        "2026-12-01 00:38:01,000 "
        + json.dumps(
            {
                "kind": "follow",
                "window": 0,
                "action": "pill_shown",
                "following": True,
                "pill": True,
                "view_height": 100,
                "newest_bottom": 70,
                "line_height": 20,
            }
        ),
    ]
    found = list(records(items, time(0, 38)))
    assert len(found) == 1
    assert problems(found[0][1]) == [
        "following with pill shown",
        "following but not at bottom",
        "more than one line empty below newest content",
    ]


def test_reader_flags_hidden_pill_while_scrolled_back() -> None:
    assert problems(
        {"following": False, "pill": False, "view_height": 100, "newest_bottom": 100}
    ) == ["not following with pill hidden"]


def test_replay_writes_plain_pytest_steps() -> None:
    result = replay(
        [
            {"action": "scrolled_back"},
            {"action": "back_to_live"},
            {"action": "resized"},
            {"action": "source_filter_changed"},
        ]
    )
    assert result.startswith("def test_replayed_follow_sighting(window, qapp):")
    assert "window.canvas.scroll_by(48)  # scrolled_back" in result
    assert "window.go_live()  # back_to_live" in result
    assert "window.resize(960, 320)  # resized" in result
    assert "window.set_show_mic" in result
