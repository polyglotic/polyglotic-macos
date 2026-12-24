"""Dock against the painted caption without moving its shadow box."""

import pytest

from polyglotic_desktop.ui_next.views.panel_placement import panel_place
from polyglotic_desktop.ui_next.views.placement import Rect


@pytest.mark.parametrize(("x", "dock_x"), [(100, 660), (640, 280)])
def test_side_dock_uses_the_painted_vertical_span(x: int, dock_x: int) -> None:
    dock = panel_place(
        Rect(x, 100, 560, 500),
        Rect(0, 0, 1200, 800),
        can_move=True,
        inset_top=5,
        inset_bottom=5,
    )
    assert (dock.y, dock.bottom) == (105, 595)
    assert dock == Rect(dock_x, 105, 360, 490)


@pytest.mark.parametrize(
    ("caption", "area", "can_move", "expected"),
    [
        # A short caption leaves the extra height above the painted bottom.
        (
            Rect(100, 360, 500, 220),
            Rect(0, 0, 1200, 700),
            True,
            Rect(600, 173, 460, 400),
        ),
        (Rect(100, 20, 500, 220), Rect(0, 0, 1200, 700), True, Rect(600, 0, 460, 400)),
        # Left of the primary screen, with only 340 px on the left.
        (
            Rect(-860, -90, 780, 500),
            Rect(-1200, -100, 1200, 700),
            True,
            Rect(-1200, -87, 340, 490),
        ),
        # Neither side fits. Stack clear of the whole caption, including its shadow.
        (Rect(100, 80, 800, 220), Rect(0, 0, 960, 640), True, Rect(100, 300, 460, 340)),
        (Rect(100, 400, 800, 220), Rect(0, 0, 960, 640), True, Rect(100, 0, 460, 400)),
        # The compositor owns the origin. Never expand up or left on Wayland.
        (
            Rect(40, 380, 540, 200),
            Rect(0, 0, 1200, 640),
            False,
            Rect(580, 383, 460, 257),
        ),
        (
            Rect(650, 50, 500, 180),
            Rect(0, 0, 1200, 640),
            False,
            Rect(650, 230, 460, 400),
        ),
    ],
)
def test_short_and_constrained_docks_keep_controls_on_screen(
    caption: Rect, area: Rect, can_move: bool, expected: Rect
) -> None:
    dock = panel_place(
        caption,
        area,
        can_move=can_move,
        preferred_width=460,
        inset_top=3,
        inset_bottom=7,
    )
    assert dock == expected
