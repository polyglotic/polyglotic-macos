"""Caption geometry in logical pixels, independent of fonts and paint devices."""

import subprocess
import sys
from dataclasses import replace

from polyglotic_desktop.core.listening.display import RowKind
from polyglotic_desktop.ui_next.views import link_geometry as links
from polyglotic_desktop.ui_next.views import row_geometry as rows


def test_link_bar_and_arrow_curve_geometry_matches_worked_handoff() -> None:
    # Two measured pieces of one link. The ink at x=32..48 belongs to other words.
    original = links.LinkRow(
        clause=0,
        kind=RowKind.ORIGINAL,
        pixel_size=21,
        lines=((0, 16), (20, 16)),
        pieces=(
            links.VisualPiece(0, 7, 20, 20, 12, 16),
            links.VisualPiece(0, 7, 48, 20, 8, 16),
        ),
        below_band=2,
    )
    translation = links.LinkRow(
        clause=0,
        kind=RowKind.TRANSLATION,
        pixel_size=21,
        lines=((54, 16),),
        pieces=(links.VisualPiece(0, 7, 8, 54, 16, 16),),
        band=2,
    )
    assert links.link_bar(20, 32, 20, 12, 4, 21, 2, 2.2) == links.Bar(20, 38, 12, 2.2)
    assert links.link_bar(48, 56, 20, 12, 4, 21, 2, 2.2) == links.Bar(48, 38, 8, 2.2)
    expected = [
        links.Curve((0, 0), (26, 42.2), (26, 48.68), (16, 46.52), (16, 53), 1.7),
        links.Curve((0, 0), (52, 42.2), (52, 48.68), (16, 46.52), (16, 53), 1.7),
    ]
    assert links.arrow_curves((original, translation), 2, 2.2, 1.7) == expected

    # A line with no links blocks both curves exactly at the one-pixel limits.
    between = replace(original, lines=((37, 14),), pieces=(), band=2)
    assert links.arrow_curves((original, between, translation), 2, 2.2, 1.7) == []
    for outside in (replace(between, band=2.25), replace(between, below_band=2.25)):
        assert (
            links.arrow_curves((original, outside, translation), 2, 2.2, 1.7)
            == expected
        )
    at_limit = replace(
        translation, lines=((37, 16),), pieces=(links.VisualPiece(0, 7, 8, 37, 16, 16),)
    )
    assert len(links.arrow_curves((original, at_limit), 2, 2.2, 1.7)) == 2
    below_limit = replace(
        translation,
        lines=((36.75, 16),),
        pieces=(links.VisualPiece(0, 7, 8, 36.75, 16, 16),),
    )
    assert links.arrow_curves((original, below_limit), 2, 2.2, 1.7) == []


def test_crossing_links_keep_encounter_order_and_clause_and_full_size() -> None:
    original = links.LinkRow(
        clause=3,
        kind=RowKind.ORIGINAL,
        pixel_size=8,
        lines=((0, 16),),
        pieces=(
            links.VisualPiece(0, 5, 4, 0, 12, 16),
            links.VisualPiece(1, 6, 36, 0, -12, 16),
        ),
    )
    translation = links.LinkRow(
        clause=3,
        kind=RowKind.TRANSLATION,
        pixel_size=10,
        full_px=42,
        lines=((30, 16),),
        pieces=(
            links.VisualPiece(0, 6, 4, 30, 12, 16),
            links.VisualPiece(1, 5, 24, 30, 12, 16),
        ),
    )
    other = replace(original, clause=4)
    curves = links.arrow_curves((other, original, translation), 2, 2, 1.7)
    assert [(c.source, c.start, c.end, c.width) for c in curves] == [
        ((1, 1), (30, 18), (10, 32), 3.4),
        ((1, 0), (10, 18), (30, 32), 3.4),
    ]
    assert links.link_bar(36, 24, 0, 12, 4, 8, 2, 2) == links.Bar(36, 17, -12, 1)


def test_row_reservation_shifts_following_rows_without_mutating_inputs() -> None:
    measured = (
        rows.MeasuredRow(0, RowKind.ORIGINAL, 0, 1),
        rows.MeasuredRow(0, RowKind.ORIGINAL, 20, 1),
        rows.MeasuredRow(0, RowKind.TRANSLATION, 54, 1),
        rows.MeasuredRow(1, RowKind.ORIGINAL, 72, 2),
        rows.MeasuredRow(1, RowKind.TRANSLATION, 116, 1),
        rows.MeasuredRow(2, RowKind.ORIGINAL, 132, 0),
    )
    block = rows.BlockGeometry(measured, (20, 40, 72, 92, 112, 132, 152), 152)
    slots = rows.Reservation(spaces=((0, 46), (1, 24.5), (2, 10)))
    reserved = rows.reserve_translation_space(block, slots)
    assert tuple(row.top for row in reserved.rows) == (0, 20, 54, 86, 130, 150.5)
    assert reserved.breaks == (20, 40, 86, 106, 126, 150.5, 180.5)
    assert reserved.height == 180.5
    assert tuple(row.top for row in block.rows) == (0, 20, 54, 72, 116, 132)
    assert block.breaks == (20, 40, 72, 92, 112, 132, 152)
    assert block.height == 152

    filled = rows.Reservation(spaces=((0, 31), (1, 20)))
    assert rows.reserve_translation_space(block, filled) is block
    for breaks in ((), (20, 40, 72, 92)):
        incomplete = replace(block, breaks=breaks)
        assert rows.reserve_translation_space(incomplete, slots) is incomplete

    # With no new original, the previous natural end still anchors the slot.
    split = rows.BlockGeometry(
        (measured[0], replace(measured[2], clause=1, top=34)), (20, 52), 52
    )
    spaces = rows.Reservation(spaces=((0, 10), (1, 46)))
    assert rows.reserve_translation_space(split, spaces).breaks == (30, 76)


def test_views_geometry_modules_stay_qt_free() -> None:
    # A fresh process also works when the surrounding UI suite has loaded Qt.
    subprocess.run(
        [
            sys.executable,
            "-B",
            "-c",
            """
import sys
from polyglotic_desktop.ui_next.views import link_geometry, row_geometry
loaded = [name for name in sys.modules if name.startswith(("PySide", "PyQt", "shiboken"))]
assert not loaded, loaded
""",
        ],
        check=True,
    )
