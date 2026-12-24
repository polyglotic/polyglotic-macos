"""Reserve translation room without reshaping the measured caption rows."""

from dataclasses import dataclass, replace

from polyglotic_desktop.core.listening.display import RowKind


@dataclass(frozen=True, slots=True)
class MeasuredRow:
    clause: int
    kind: RowKind
    top: float
    line_count: int


@dataclass(frozen=True, slots=True)
class BlockGeometry:
    """Row tops and breaks are relative to the body, including any label."""

    rows: tuple[MeasuredRow, ...]
    breaks: tuple[float, ...]
    height: float


@dataclass(frozen=True, slots=True)
class Reservation:
    """Requested (clause, space) pairs in pixels."""

    spaces: tuple[tuple[int, float], ...] = ()


def reserve_translation_space(
    block: BlockGeometry, reservation: Reservation
) -> BlockGeometry:
    """Apply a slot to the natural measurement, returning it unchanged on overrun."""
    if not block.breaks:
        return block

    spaces = dict(reservation.spaces)
    rows = []
    breaks: list[float] = []
    start, added = 0, 0.0
    original_end = 0.0
    for index, row in enumerate(block.rows):
        stop = start + max(1, row.line_count)
        if stop > len(block.breaks):
            return block
        rows.append(replace(row, top=row.top + added) if added else row)
        breaks.extend(end + added for end in block.breaks[start:stop])
        start = stop
        # Measure the translation against the unshifted end of the last original.
        end = block.breaks[stop - 1]
        if row.kind is RowKind.ORIGINAL:
            original_end = end
        if index + 1 == len(block.rows) or block.rows[index + 1].clause != row.clause:
            extra = max(0.0, spaces.get(row.clause, 0.0) - (end - original_end))
            breaks[-1] += extra
            added += extra

    if not added:
        return block
    return replace(
        block, rows=tuple(rows), breaks=tuple(breaks), height=block.height + added
    )
