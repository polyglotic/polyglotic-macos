"""Revisions that change height while captions are entering the window."""

from dataclasses import replace
from itertools import combinations, pairwise
from unittest.mock import patch

import pytest
from PySide6.QtCore import QRectF
from PySide6.QtWidgets import QApplication
from tests.ui_next.made_up import finished_updates
from tests.ui_next.test_arrivals import FRAME, Clock, opened

from polyglotic_desktop.core.listening.captions import Clause
from polyglotic_desktop.ui_next.render.caption_surface import PAD
from polyglotic_desktop.ui_next.views.arrivals import Arrival
from polyglotic_desktop.ui_next.views.caption_window import CaptionLook

# The text layout rounds independently positioned wraps to 1/64 px.
ROUNDING_PX = 1 / 32


@pytest.mark.parametrize("width", [360, 760])
@pytest.mark.parametrize("arrival", [Arrival.STEP_AND_SLIDE, Arrival.STEP])
@pytest.mark.parametrize("during", [True, False], ids=["during", "after"])
@pytest.mark.parametrize("grow", [True, False], ids=["grow", "shrink"])
@pytest.mark.parametrize("revise_incoming", [False, True], ids=["older", "incoming"])
def test_a_height_revision_keeps_painted_caption_rows_in_order(
    qapp: QApplication,
    width: int,
    arrival: Arrival,
    during: bool,
    grow: bool,
    revise_incoming: bool,
    request: pytest.FixtureRequest,
) -> None:
    clock = Clock()
    with patch(
        "polyglotic_desktop.ui_next.caption_window.reduced_motion", return_value=False
    ):
        window = opened(qapp, clock, captions=0, look=CaptionLook(arrival=arrival))
        try:
            window.resize(width, 520)
            window.set_language("")
            qapp.processEvents()
            short = "We put fresh apples and pears in a large wooden basket. " * 2
            long = short * 2
            first, second, third, fourth, fifth = [
                replace(update, clauses=(Clause(short),))
                for update in finished_updates(5)
            ]
            edited = third if revise_incoming else second
            revised = replace(edited, clauses=(Clause(long if grow else short),))
            if not grow:
                original = replace(edited, clauses=(Clause(long),))
                if revise_incoming:
                    third = original
                else:
                    second = original
            for update in (first, second):
                assert window.receive(update)
                clock.now += 5
                window.grab()

            assert window.receive(third)
            revision_frame = None
            placed: set[int] = set()
            previous: dict[int, float] = {}
            issues: dict[str, tuple[object, ...]] = {}
            for frame in range(480):
                clock.now += FRAME
                revise_now = (
                    frame == 12 if during else frame > 0 and not window.arriving
                )
                if revision_frame is None and revise_now:
                    if arrival.slides:
                        assert window.arriving is during
                    assert window.receive(revised)
                    revision_frame = frame
                if revision_frame is not None and frame == revision_frame + 4:
                    assert window.receive(fourth)
                if revision_frame is not None and frame == revision_frame + 10:
                    assert window.receive(fifth)
                window._tick()
                picture = window.grab()
                assert not picture.isNull()
                canvas = window.canvas
                foot = PAD + canvas._view_height()
                clip = QRectF(
                    0, canvas.clear_top, canvas.width(), foot - canvas.clear_top
                )
                rows = []
                first_tops = {}
                fully_visible = set()
                for line, laid, rect in canvas.placed:
                    for row in laid.rows:
                        if row.opacity <= 0:
                            continue
                        for n in range(row.layout.lineCount()):
                            part = row.layout.lineAt(n)
                            bounds = part.naturalTextRect().translated(
                                rect.x(), rect.y() + row.top
                            )
                            visible = bounds.intersected(clip)
                            if not visible.isEmpty():
                                rows.append(((line.key, row.visual_line + n), visible))
                            if row.visual_line + n == 0:
                                first_tops[line.key] = bounds.top()
                                if clip.contains(bounds):
                                    fully_visible.add(line.key)
                prior_issues = len(issues)
                for (a, above), (b, below) in combinations(rows, 2):
                    overlap = above.intersected(below).height()
                    if a[0] != b[0] and overlap > ROUNDING_PX:
                        issues.setdefault("overlap", (frame, a, b, overlap))
                for (a, above), (b, below) in pairwise(rows):
                    if above.top() > below.top() + ROUNDING_PX:
                        issues.setdefault(
                            "order", (frame, a, b, above.top(), below.top())
                        )
                for key in previous.keys() & first_tops.keys():
                    if first_tops[key] > previous[key] + ROUNDING_PX:
                        issues.setdefault(
                            "restart", (frame, key, previous[key], first_tops[key])
                        )
                if len(issues) > prior_issues:
                    tmp_path = request.getfixturevalue("tmp_path")
                    assert picture.save(str(tmp_path / f"2877-frame-{frame}.png"))
                placed.update(fully_visible)
                previous = {key: first_tops[key] for key in placed & first_tops.keys()}
                if (
                    revision_frame is not None
                    and frame > revision_frame + 10
                    and not window.arriving
                ):
                    break
            assert not issues, (
                f"revision={revision_frame}, width={window.width()}, {issues}"
            )
            assert revision_frame is not None and not window.arriving
            assert {line.key for line in window.view.lines[-3:]} <= placed
        finally:
            window.close()
