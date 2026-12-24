"""The oracle has no Qt dependency. '#' is a delivered pixel, '.' a hole."""

from dataclasses import replace
from itertools import groupby

import pytest
from tests.ui_next.region_trace import Turn, check_repair, covers

CANVAS = (0, 0, 9, 8)
OLD = (2, 4, 5, 2)
NEW = (2, 1, 5, 2)


def _runs(*rows: str) -> tuple[tuple[int, int, int, int], ...]:
    rectangles = []
    for y, row in enumerate(rows):
        x = 0
        for colour, cells in groupby(row):
            width = len(list(cells))
            if colour == "#":
                rectangles.append((x, y, width, 1))
            x += width
    return tuple(rectangles)


OLD_HOLE = _runs(
    "#########",
    "#########",
    "#########",
    "#########",
    "####.####",
    "#########",
    "#########",
    "#########",
)
PARTIAL = Turn(requests=1, paints=(OLD_HOLE,))
FULL = Turn(queued=1, requests=1, paints=((CANVAS,),))


def test_hole_at_old_ink_is_not_full() -> None:
    assert not covers(OLD_HOLE, OLD), "missed the old-only pixel"
    assert not covers(OLD_HOLE, CANVAS)
    assert covers(OLD_HOLE, NEW)
    assert covers((*OLD_HOLE, (4, 4, 1, 1)), CANVAS)


def test_each_pixel_against_independent_row_map() -> None:
    for y in range(8):
        for x in range(9):
            rows = ["#########"] * 8
            rows[y] = "#" * x + "." + "#" * (8 - x)
            clip = _runs(*rows)
            assert covers(clip, OLD) == ("." not in rows[4][2:7] + rows[5][2:7])
            assert covers(clip, NEW) == ("." not in rows[1][2:7] + rows[2][2:7])
            assert not covers(clip, CANVAS)


def test_overlap_cannot_pay_for_missing_ink() -> None:
    strip = (2, 4, 4, 2)
    assert not covers((strip, strip), OLD)
    assert covers((strip, (5, 3, 4, 4)), OLD)
    assert not covers((), OLD)


def test_repair_completes_once() -> None:
    idle = (Turn(), Turn())
    check_repair(CANVAS, PARTIAL, FULL, idle)


@pytest.mark.parametrize(
    ("partial", "repair", "idle", "reason"),
    [
        (replace(PARTIAL, paints=((CANVAS,),)), FULL, (Turn(),), "partial"),
        (replace(PARTIAL, paints=()), FULL, (Turn(),), "partial"),
        (PARTIAL, Turn(), (Turn(),), "queued"),
        (PARTIAL, replace(FULL, queued=0), (Turn(),), "queued"),
        (PARTIAL, replace(FULL, queued=2), (Turn(),), "queued"),
        (PARTIAL, replace(FULL, requests=2), (Turn(),), "request"),
        (PARTIAL, replace(FULL, paints=()), (Turn(),), "paint"),
        (PARTIAL, replace(FULL, paints=FULL.paints * 2), (Turn(),), "paint"),
        (PARTIAL, replace(FULL, paints=(OLD_HOLE,)), (Turn(),), "incomplete"),
        (PARTIAL, FULL, (), "idle"),
        (PARTIAL, FULL, (Turn(), Turn(queued=1)), "idle"),
        (PARTIAL, FULL, (Turn(requests=1),), "idle"),
        (PARTIAL, FULL, (Turn(paints=((CANVAS,),)),), "idle"),
    ],
)
def test_rejects_inconclusive_or_repeated_repair(
    partial: Turn, repair: Turn, idle: tuple[Turn, ...], reason: str
) -> None:
    with pytest.raises(AssertionError, match=reason):
        check_repair(CANVAS, partial, repair, idle)
