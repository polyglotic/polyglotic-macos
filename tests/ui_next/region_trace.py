"""Check delivered paint events in canvas-local logical pixels, without Qt."""

from dataclasses import dataclass

type Rect = tuple[int, int, int, int]  # x, y, width, height
type Region = tuple[Rect, ...]


@dataclass(frozen=True)
class Turn:
    """A dispatch of canvas UpdateLater, then top-level UpdateRequest."""

    queued: int = 0
    requests: int = 0
    paints: tuple[Region, ...] = ()


def covers(region: Region, area: Rect) -> bool:
    """Sweep only the vertical bands whose set of covering rectangles changes."""
    x, y, width, height = area
    bottom = y + height
    edges = {y}
    for _, top, _, h in region:
        edges.update(edge for edge in (top, top + h) if y < edge < bottom)
    for row in edges:
        right = x
        for left, top, w, h in sorted(region):
            if left <= right and top <= row < top + h:
                right = max(right, left + w)
        if right < x + width:
            return False
    return True


def check_idle(idle: tuple[Turn, ...]) -> None:
    assert idle, "missing idle observation"
    for turn in idle:
        assert turn == Turn(), f"activity at idle: {turn}"


def check_repair(
    canvas: Rect, partial: Turn, correction: Turn, idle: tuple[Turn, ...]
) -> None:
    assert partial.queued == 0 and partial.requests == 1, f"partial setup: {partial}"
    assert len(partial.paints) == 1 and not covers(partial.paints[0], canvas), (
        f"expected one partial paint: {partial}"
    )
    assert correction.queued == 1, f"expected one queued correction: {correction}"
    assert correction.requests == 1, f"expected one update request: {correction}"
    assert len(correction.paints) == 1, f"expected one repair paint: {correction}"
    assert covers(correction.paints[0], canvas), f"incomplete repair: {correction}"
    check_idle(idle)
