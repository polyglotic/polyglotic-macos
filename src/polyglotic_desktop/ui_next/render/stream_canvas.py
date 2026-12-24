"""Paint a projected stream and query only the last completed paint."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol

from PySide6.QtCore import QPointF, QRectF, Qt

from polyglotic_desktop.ui_next.render.caption_layout import (
    CaptionLayout,
    Ink,
    LaidLine,
    LaidRow,
    Marks,
    painted_char_under,
)
from polyglotic_desktop.ui_next.views.arrivals import visible_ink
from polyglotic_desktop.ui_next.views.captions import Line
from polyglotic_desktop.ui_next.views.scroll import Anchor, Placed, Scroll
from polyglotic_desktop.ui_next.views.stream_frame import Block, StreamFrame

if TYPE_CHECKING:
    from PySide6.QtGui import QPainter


class _Hold(Protocol):
    anchor: Anchor | None


def row_baseline(row: LaidRow) -> float:
    """First visual line baseline offset within ``row``, or ``0.0`` if empty."""
    return row.layout.lineAt(0).y() if row.layout.lineCount() else 0.0


def placed_keeping_hold(
    scroll: Scroll,
    hold: _Hold,
    lines: Sequence[Line],
    height: Callable[[Line], float],
    viewport: float,
    gap: float,
    *,
    align_top: bool = False,
) -> list[Placed[Line]]:
    """Place lines while keeping an owning hover-hold anchor synchronized."""
    owned = hold.anchor is not None and hold.anchor == scroll.anchor
    items = scroll.placed(lines, height, viewport, gap, align_top=align_top)
    if owned and scroll.anchor is not None:
        hold.anchor = scroll.anchor
    return items


@dataclass(slots=True)
class TextPaint:
    ink: Ink
    marks: Marks | None
    link_fades: dict[tuple[int, int], float] | None = None
    after: Callable[[], None] | None = None


def _pair_fades(
    block: Block[LaidLine], top: float, offset: float
) -> dict[int, float] | None:
    if not offset or block.y >= top:
        return None
    pairs: dict[int, tuple[float, float]] = {}
    for row in block.resource.rows:
        start = block.y + row.top
        end = start + row.layout.boundingRect().height()
        clause = row.row.clause
        first, last = pairs.get(clause, (start, end))
        pairs[clause] = min(first, start), max(last, end)
    return {
        clause: visible_ink(first, last, top)
        for clause, (first, last) in pairs.items()
        if last - offset <= top
    } or None


class StreamCanvas:
    """One viewer. The host supplies time, placement, decorations and repaint requests."""

    def __init__(self) -> None:
        self.frame: StreamFrame[LaidLine] = StreamFrame.submit((), top=0, foot=0)
        self.staged = self.frame
        self.drawn: list[tuple[Line, LaidLine, QPointF]] = []
        self._origins = self.drawn
        self.repair_pending = False

    def stage(self, candidate: StreamFrame[LaidLine], *, partial: bool) -> None:
        # A region can have a full bounding rectangle but holes through moving ink.
        self.repair_pending = partial and (
            self.repair_pending or not self.frame.can_patch(candidate)
        )
        if self.repair_pending:
            self.staged, self._origins = self.frame, self.drawn
        else:
            self.staged = candidate
            self._origins = [
                (b.line, b.resource, QPointF(b.x, b.y)) for b in candidate.blocks
            ]

    def commit(self) -> None:
        """Called only after the host also finished its overlays and ended the painter."""
        self.frame, self.drawn = self.staged, self._origins

    def finish_paint(self, pending: bool, request_repaint: Callable[[], None]) -> bool:
        """Commit a clean frame, or request one full repaint if a partial patch stalled."""
        if self.repair_pending:
            if not pending:
                request_repaint()
            return False
        self.commit()
        return True

    def paint(
        self,
        painter: QPainter,
        engine: CaptionLayout,
        width: int,
        decorate: Callable[[Block[LaidLine], QPointF, QRectF], TextPaint],
        *,
        left: float | None = None,
        damaged: Callable[[QRectF], bool] | None = None,
    ) -> list[tuple[Line, LaidLine, QRectF]]:
        page = self.staged
        placed = []
        painter.save()
        painter.setClipRect(
            QRectF(0, page.top, width, max(0.0, page.foot - page.top)),
            Qt.ClipOperation.IntersectClip,
        )
        for block, (line, laid, at) in zip(page.blocks, self._origins, strict=True):
            rect = QRectF(
                block.x if left is None else left,
                block.y - block.prefix,
                page.width,
                block.prefix + block.height,
            )
            placed.append((line, laid, rect))
            if damaged and not damaged(rect):
                continue
            part = block.height < laid.height - 0.01
            if block.opacity < 1 or part:
                painter.save()
                painter.setOpacity(painter.opacity() * block.opacity)
            if part:
                painter.setClipRect(
                    QRectF(0, block.y, width, block.height),
                    Qt.ClipOperation.IntersectClip,
                )
            text = decorate(block, at, rect)
            engine.paint(
                painter,
                line,
                laid,
                at,
                text.ink,
                text.marks,
                pair_opacity=_pair_fades(block, page.top, page.offset),
                link_fades=text.link_fades,
            )
            if text.after:
                text.after()
            if block.opacity < 1 or part:
                painter.restore()
        painter.restore()
        return placed

    def hit(self, pos: QPointF) -> tuple[Line, LaidRow, QPointF, int] | None:
        page = self.frame
        if not page.top <= pos.y() < page.foot:
            return None
        # Run-on rows can overlap. Keep looking until a character is found.
        return painted_char_under(
            (
                drawn
                for b, drawn in zip(page.blocks, self.drawn, strict=True)
                if b.y <= pos.y() < b.y + b.height
            ),
            pos,
        )
