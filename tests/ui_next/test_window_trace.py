"""Record both arrival and paint times to distinguish delayed updates from delayed
rendering."""

from collections.abc import Iterator
from dataclasses import replace

import pytest
from PySide6.QtWidgets import QApplication
from tests.ui_next.made_up import finished_updates
from tests.ui_next.test_caption_window import window_of

from polyglotic_desktop.core.listening.captions import CaptionUpdate, SpeechTimes
from polyglotic_desktop.perf import trace
from polyglotic_desktop.perf.trace import Tracer, speech_key
from polyglotic_desktop.ui_next.views.captions import CaptionLines


@pytest.fixture
def tracer() -> Iterator[Tracer]:
    made = Tracer()
    before = trace.use(made)
    yield made
    trace.use(before)


def numbered(tracer: Tracer, updates: list[CaptionUpdate]) -> list[CaptionUpdate]:
    """`updates`, each sent and answered as numbered frames."""
    out = []
    for n, update in enumerate(updates):
        seq = tracer.sending(
            speech_key(update.caption_id, update.kind.value, None, float(n)),
            "video",
            1.0,
            taken=tracer.clock(),
        )
        tracer.mark(seq, "applied")
        out.append(replace(update, times=SpeechTimes(0.0, float(n), 0.0, 0.0, seq=seq)))
    return out


def test_the_mouse_holds_no_update(qapp: QApplication, tracer: Tracer) -> None:
    # with the mouse on the words, updates are windowed at once - the view holds
    # instead - and no record says the mouse held one
    window = window_of(qapp, captions=2)
    try:
        window._hold()  # the mouse on the words
        updates = numbered(tracer, finished_updates(2, start=2))
        for update in updates:
            assert window.receive(update) is True
        window.repaint()
        tracer.flush()
        done = {r["seq"]: r for r in tracer.recent()}
        for update in updates:
            assert update.times is not None
            record = done[update.times.seq]
            assert record.get("held") != "mouse"
            assert "windowed" in record["t"] and record["end"] == "painted"
    finally:
        window.close()


def test_only_a_window_marks_an_update_on_screen(tracer: Tracer) -> None:
    """Collecting transcript lines does not mean the learner has seen them."""
    (update,) = numbered(tracer, finished_updates(1, start=2))
    lines = CaptionLines((update.source_id,), None, keep=10)
    assert lines.apply(update)
    tracer.flush()
    [done] = tracer.recent()
    assert "windowed" not in done["t"]
