"""Qt integration tests for live transcript glide, reduced motion, and static views."""

from collections.abc import Iterator

import pytest
from PySide6.QtWidgets import QApplication
from tests.ui_next.hand_clock import Clock
from tests.ui_next.made_up import EN, finished_updates
from tools.recorded_captions import APP, MIC

from polyglotic_desktop.core.listening.sources import SourceLabel
from polyglotic_desktop.ui_next.archive_canvas import ArchiveList
from polyglotic_desktop.ui_next.transcript_window import TranscriptWindow
from polyglotic_desktop.ui_next.views.arrivals import FRAME_MS
from polyglotic_desktop.ui_next.views.transcript import Transcript, TranscriptChoices

FRAME_SEC = FRAME_MS / 1000
LABEL = SourceLabel("Video", "#4dd0e1")


@pytest.fixture
def window(qapp: QApplication) -> Iterator[TranscriptWindow]:
    transcript = Transcript(APP, EN, mic=MIC)
    for update in finished_updates(3):
        transcript.apply(update)
    shown = TranscriptWindow("Video.exe", transcript, LABEL, TranscriptChoices())
    shown.animate = False
    shown.resize(640, 420)
    shown.show()
    qapp.processEvents()
    shown.list.repaint()
    yield shown
    shown.close()


def _top_of(window: TranscriptWindow, key: int) -> float:
    for line, rect in window.list.placed:
        if line.key == key:
            return rect.top()
    raise AssertionError(f"line {key} not placed")


def test_live_transcript_glides_while_following_and_stops_at_rest(
    window: TranscriptWindow,
) -> None:
    clock = Clock()
    window.list.clock = clock
    window.list.motion_reduced = lambda: False
    window.list.repaint()
    target = window.transcript.lines[-1].key
    before = _top_of(window, target)

    window.transcript.apply(finished_updates(1, start=3)[0])
    window.refresh()
    window.list.repaint()
    assert window.list._state.glide_timer.isActive()
    at_start = _top_of(window, target)
    assert abs(at_start - before) < 1e-6

    clock.now += FRAME_SEC * 2
    window.list.repaint()
    mid = _top_of(window, target)
    assert mid < at_start

    for _ in range(120):
        if not window.list._state.glide_timer.isActive():
            break
        clock.now += FRAME_SEC
        window.list.repaint()
    assert not window.list._state.glide_timer.isActive()
    assert _top_of(window, target) < mid


def test_live_transcript_respects_reduced_motion(window: TranscriptWindow) -> None:
    clock = Clock()
    window.list.clock = clock
    window.list.motion_reduced = lambda: True
    window.list.repaint()
    target = window.transcript.lines[-1].key
    before = _top_of(window, target)

    window.transcript.apply(finished_updates(1, start=3)[0])
    window.refresh()
    window.list.repaint()
    assert not window.list._state.glide_timer.isActive()
    assert _top_of(window, target) < before


def test_saved_tab_and_scrolled_back_stay_static(window: TranscriptWindow) -> None:
    clock = Clock()
    window.list.clock = clock
    window.list.motion_reduced = lambda: False
    window.list.repaint()

    window.list.scroll_by(200)
    window.transcript.apply(finished_updates(1, start=3)[0])
    window.refresh()
    window.list.repaint()
    assert not window.list._state.glide_timer.isActive()

    window.list.show_saved(True)
    window.list.repaint()
    assert not window.list._state.glide_timer.isActive()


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
    window: TranscriptWindow,
) -> None:
    from PySide6.QtCore import QRectF

    from polyglotic_desktop.ui_next.transcript_canvas import PAD
    from polyglotic_desktop.ui_next.views.scroll import Anchor

    first, second, third = window.transcript.lines[:3]
    window.list.placed = [
        (first, QRectF(PAD, PAD - 80.0, 200.0, 40.0)),  # wholly above top clip
        (second, QRectF(PAD, PAD + 12.5, 200.0, 40.0)),  # first visible block
        (third, QRectF(PAD, PAD + 70.0, 200.0, 40.0)),
    ]
    assert window.list._state.hover_anchor() == Anchor(second.key, 12.5)
