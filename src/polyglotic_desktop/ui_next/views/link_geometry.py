"""Word link geometry in logical pixels, independent of tint and opacity."""

from collections.abc import Sequence
from dataclasses import dataclass

from polyglotic_desktop.core.listening.display import RowKind

Point = tuple[float, float]


@dataclass(frozen=True, slots=True)
class VisualPiece:
    """One shaped span in block coordinates. Keep the signed cursor width."""

    index: int  # position in the row's links
    link: int  # number within the clause
    x: float
    top: float
    width: float
    height: float


@dataclass(frozen=True, slots=True)
class LinkRow:
    """All visible lines (block top, height), even those with no linked pieces.

    The upper and lower reading bands extend each line. A smaller translation
    still takes its arrow width and tip offset from its full text size.
    """

    clause: int
    kind: RowKind
    pixel_size: int
    lines: tuple[tuple[float, float], ...]
    pieces: tuple[VisualPiece, ...]
    band: float = 0.0
    below_band: float = 0.0
    full_px: int = 0


@dataclass(frozen=True, slots=True)
class Bar:
    x: float
    y: float
    width: float
    height: float


@dataclass(frozen=True, slots=True)
class Curve:
    source: tuple[int, int]  # row and link positions for the original tint
    start: Point
    control1: Point
    control2: Point
    end: Point
    width: float


def _scale(pixel_size: int) -> float:
    return max(0.5, pixel_size / 21.0)


def link_room(pixel_size: int, gap: float, thickness: float) -> float:
    """Space below the descent for the underline or the start of a curve."""
    return (gap + thickness) * _scale(pixel_size)


def link_bar(
    x1: float,
    x2: float,
    y: float,
    ascent: float,
    descent: float,
    pixel_size: int,
    gap: float,
    thickness: float,
) -> Bar:
    """One row-local underline, measured below the descenders."""
    scale = _scale(pixel_size)
    return Bar(x1, y + ascent + descent + gap * scale, x2 - x1, thickness * scale)


def arrow_curves(
    rows: Sequence[LinkRow], gap: float, thickness: float, arrow_px: float
) -> list[Curve]:
    """Connect adjacent partners in translation order. Crossings are allowed."""
    bands = [
        (top - row.band, top + height + row.below_band)
        for row in rows
        for top, height in row.lines
    ]
    said: dict[tuple[int, int], list[tuple[int, VisualPiece, float]]] = {}
    for index, row in enumerate(rows):
        if row.kind is RowKind.ORIGINAL:
            drop = row.below_band + link_room(row.pixel_size, gap, thickness)
            for piece in row.pieces:
                said.setdefault((row.clause, piece.link), []).append(
                    (index, piece, drop)
                )

    curves = []
    for row in rows:
        if row.kind is not RowKind.TRANSLATION:
            continue
        scale = _scale(row.full_px or row.pixel_size)
        for under in row.pieces:
            top = under.top - row.band
            for index, over, drop in said.get((row.clause, under.link), ()):
                bottom = over.top + over.height
                if top < bottom - 1.0:
                    continue
                if any(a >= bottom - 1.0 and b <= top + 1.0 for a, b in bands):
                    continue
                x1, y1 = over.x + over.width / 2, bottom + drop
                x2, y2 = under.x + under.width / 2, top + scale
                bend = (y2 - y1) * 0.6
                curves.append(
                    Curve(
                        (index, over.index),
                        (x1, y1),
                        (x1, y1 + bend),
                        (x2, y2 - bend),
                        (x2, y2),
                        arrow_px * scale,
                    )
                )
    return curves
