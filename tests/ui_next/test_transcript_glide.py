"""Qt integration tests for live transcript glide, reduced motion, and static views."""

from collections.abc import Iterator

import pytest
from PySide6.QtWidgets import QApplication
from tests.ui_next.hand_clock import Clock
from tests.ui_next.made_up import EN, finished_updates
from tools.recorded_captions import APP, MIC

from polyglotic_desktop.ui_next.archive_canvas import ArchiveList
from polyglotic_desktop.ui_next.transcript_canvas import CaptionLineCanvas
from polyglotic_desktop.ui_next.views.arrivals import FRAME_MS
from polyglotic_desktop.ui_next.views.transcript import Transcript

FRAME_SEC = FRAME_MS / 1000


@pytest.fixture
def canvas(qapp: QApplication) -> Iterator[CaptionLineCanvas[Transcript]]:
    transcript = Transcript(APP, EN, mic=MIC)
    for update in finished_updates(8):
        transcript.apply(update)
    shown = CaptionLineCanvas(transcript)
    shown.motion_reduced = lambda: True
    shown.resize(640, 220)
    shown.show()
    qapp.processEvents()
    shown.repaint()
    yield shown
    shown.close()


def _top_of(canvas: CaptionLineCanvas[Transcript], key: int) -> float:
    for line, rect in canvas.placed:
        if line.key == key:
            return rect.top()
    raise AssertionError(f"line {key} not placed")


def test_live_transcript_glides_while_following_and_stops_at_rest(
    canvas: CaptionLineCanvas[Transcript],
) -> None:
    clock = Clock()
    canvas.clock = clock
    canvas.motion_reduced = lambda: False
    canvas.repaint()
    target = canvas.transcript.lines[0].key
    canvas.resize(640, 800)
    canvas.repaint()
    target = canvas.transcript.lines[-1].key
    before = _top_of(canvas, target)

    canvas.transcript.apply(finished_updates(1, start=8)[0])
    canvas.changed()
    canvas.repaint()
    assert canvas._state.glide_timer.isActive()
    at_start = _top_of(canvas, target)
    assert abs(at_start - before) < 1e-6

    clock.now += FRAME_SEC * 2
    canvas.repaint()
    mid = _top_of(canvas, target)
    assert mid < at_start

    for _ in range(120):
        if not canvas._state.glide_timer.isActive():
            break
        clock.now += FRAME_SEC
        canvas.repaint()
    assert not canvas._state.glide_timer.isActive()
    assert _top_of(canvas, target) < mid


def test_live_transcript_respects_reduced_motion(
    canvas: CaptionLineCanvas[Transcript],
) -> None:
    clock = Clock()
    canvas.clock = clock
    canvas.motion_reduced = lambda: True
    canvas.resize(640, 800)
    canvas.repaint()
    target = canvas.transcript.lines[-1].key
    before = _top_of(canvas, target)

    canvas.transcript.apply(finished_updates(1, start=8)[0])
    canvas.changed()
    canvas.repaint()
    assert not canvas._state.glide_timer.isActive()
    assert _top_of(canvas, target) < before


def test_saved_tab_and_scrolled_back_stay_static(
    canvas: CaptionLineCanvas[Transcript],
) -> None:
    clock = Clock()
    canvas.clock = clock
    canvas.motion_reduced = lambda: False
    canvas.repaint()

    canvas.scroll_by(200)
    canvas.transcript.apply(finished_updates(1, start=3)[0])
    canvas.changed()
    canvas.repaint()
    assert not canvas._state.glide_timer.isActive()

    canvas.show_saved(True)
    canvas.repaint()
    assert not canvas._state.glide_timer.isActive()


def test_archive_list_never_glides(qapp: QApplication) -> None:
    archive = ArchiveList(
        lambda _i: None,
        lambda _i: "",
        None,
        None,
        None,
        lambda s: __import__("datetime").datetime.fromisoformat(s),
        grouped=False,
    )
    assert archive._paint.glides is False
    assert not archive._state.glide_timer.isActive()
    archive.close()


def test_hover_anchor_skips_blocks_outside_visible_clip(
    canvas: CaptionLineCanvas[Transcript],
) -> None:
    from PySide6.QtCore import QRectF

    from polyglotic_desktop.ui_next.transcript_canvas import PAD
    from polyglotic_desktop.ui_next.views.scroll import Anchor

    first, second, third = canvas.transcript.lines[:3]
    canvas.placed = [
        (first, QRectF(PAD, PAD - 80.0, 200.0, 40.0)),  # wholly above top clip
        (second, QRectF(PAD, PAD + 12.5, 200.0, 40.0)),  # first visible block
        (third, QRectF(PAD, PAD + 70.0, 200.0, 40.0)),
    ]
    assert canvas._state.hover_anchor() == Anchor(second.key, 12.5)
