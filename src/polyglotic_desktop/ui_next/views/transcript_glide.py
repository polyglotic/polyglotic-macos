"""Live transcript glide state machine, reusing SceneOrchestrator without Qt.

Tracks the live layout scope (transcript identity, width, scale, viewport height
and search pattern). While following live with motion enabled, applies resting
blocks to `SceneOrchestrator` and returns the sampled `RenderScene`.
"""

import bisect
import math
from collections.abc import Callable, Sequence
from dataclasses import replace
from typing import Any

from polyglotic_desktop.ui_next.views.caption_viewport import Laid, row_key
from polyglotic_desktop.ui_next.views.captions import Line
from polyglotic_desktop.ui_next.views.scene_orchestrator import (
    Block,
    Layout,
    PlacedBlock,
    RenderScene,
    Row,
    SceneOrchestrator,
    row_tokens,
)
from polyglotic_desktop.ui_next.views.scroll import Placed
from polyglotic_desktop.ui_next.views.stream_frame import Block as FrameBlock


def scene_blocks_from_laid(
    entries: Sequence[tuple[Line, Laid, float]],
    baseline: Callable[[Any], float],
) -> tuple[Block, ...]:
    """Convert `(line, laid, prefix)` entries into `SceneOrchestrator` blocks."""
    return tuple(
        Block(
            line.key,
            prefix + laid.height,
            tuple(
                Row(
                    row_key(line, row)[1],
                    prefix + row.top,
                    baseline(row),
                    len(row.row.text),
                    row.start,
                    tokens=row_tokens(row.row.text),
                )
                for row in laid.rows
            ),
            line.replaces,
            provisional=line.provisional,
        )
        for line, laid, prefix in entries
    )


def project_laid_rows(laid: Any, block: PlacedBlock, prefix: float) -> Any:
    """Apply `block`'s per-row top shifts and opacities to `laid`, if any changed."""
    if len(block.rows) != len(laid.rows) or not any(
        pr.opacity < 1.0 or abs((pr.top - prefix) - row.top) > 1e-8
        for pr, row in zip(block.rows, laid.rows, strict=True)
    ):
        return laid
    rows = tuple(
        replace(row, top=pr.top - prefix, opacity=pr.opacity)
        for pr, row in zip(block.rows, laid.rows, strict=True)
        if pr.opacity > 0.0
    )
    return replace(laid, rows=rows, link_paint=None)


class TranscriptGlide:
    """Per-viewer glide state wrapping `SceneOrchestrator`."""

    def __init__(self) -> None:
        self.scene = SceneOrchestrator()
        self._scope: tuple[object, ...] = ()
        self._last_input: tuple[object, ...] | None = None

    @property
    def bursts(self) -> int:
        return self.scene.bursts

    def departing_visible(
        self, scope: tuple[object, ...], key: int, height: float, now: float
    ) -> bool:
        """True if `key` is in `scope`'s current scene and still visible at `now`."""
        if scope != self._scope:
            return False
        top = self.scene.tops.get(key)
        return top is not None and top + self.scene.motion(now).px + height > 0.0

    def reset(self) -> None:
        """Stop any glide and treat the next live frame as an initial seed."""
        self.scene = SceneOrchestrator()
        self._scope = ()
        self._last_input = None

    def frame(
        self,
        scope: tuple[object, ...],
        blocks: tuple[Block, ...],
        *,
        now: float,
        viewport: float,
        bottom: float,
        gap: float,
        sliding: bool,
    ) -> RenderScene:
        """Return the `RenderScene` at `now` for `blocks` inside `scope`."""
        initial = scope != self._scope
        if initial:
            self._scope = scope
            self.scene = SceneOrchestrator()
            self._last_input = None
        input_key = (blocks, bottom, gap, viewport, sliding)
        if initial or input_key != self._last_input:
            self._last_input = input_key
            self.scene.apply(
                Layout(
                    blocks,
                    viewport,
                    bottom,
                    gap=gap,
                    entry_gap=0.0,
                    sliding=sliding,
                    paired=False,
                    initial=initial,
                ),
                now,
            )
        return self.scene.snapshot(now)

    def project[T](
        self,
        scope: tuple[object, ...],
        entries: Sequence[tuple[Line, T, float]],
        *,
        baseline: Callable[[Any], float],
        now: float,
        viewport: float,
        bottom: float,
        gap: float,
        sliding: bool,
    ) -> tuple[list[tuple[Line, Any, float, float, float]], float | None]:
        """Run one glide step and return `(line, laid, top, prefix, opacity)` entries and next wake time."""
        blocks = scene_blocks_from_laid(entries, baseline)  # type: ignore[arg-type]
        scene = self.frame(
            scope,
            blocks,
            now=now,
            viewport=viewport,
            bottom=bottom,
            gap=gap,
            sliding=sliding,
        )
        by_key = {ln.key: (ln, laid, prefix) for ln, laid, prefix in entries}
        projected = [
            (
                ln,
                project_laid_rows(laid, pb, prefix),
                pb.top,
                prefix,
                pb.opacity,
            )
            for pb in scene.blocks
            for ln, laid, prefix in (by_key[pb.key],)
        ]
        return projected, scene.next_frame_at

    def build_blocks[T: Laid](
        self,
        *,
        active: bool,
        scope: tuple[object, ...],
        lines: Sequence[Line],
        placed: list[Placed[Line]],
        pad: float,
        width: int,
        heading_gap: float,
        line_gap: float,
        viewport: float,
        now: float,
        sliding: bool,
        laid_of: Callable[[Line], T],
        prefix_of: Callable[[Line], float],
        height_of: Callable[[Line], float],
        own_right: Callable[[Line], bool],
        baseline: Callable[[Any], float],
        caption_of: Callable[[int], Any],
    ) -> tuple[list[FrameBlock[T]], int | None]:
        """Return projected `StreamFrame` blocks and optional next wake delay in ms."""
        joined = any(item.line.replaces for item in placed)

        def make(
            line: Line, laid: T, top: float, prefix: float, op: float = 1.0
        ) -> FrameBlock[T]:
            orig = caption_of(line.key) if joined else None
            x = pad + (width - laid.width if own_right(line) else 0.0)  # type: ignore[attr-defined]
            return FrameBlock(
                line,
                x,
                pad + top + prefix,
                laid.height,
                laid,
                prefix=prefix,
                opacity=op,
                raw_key=orig.key if orig is not None else None,
            )

        if not active or not placed:
            self.reset()
            return [
                make(
                    it.line, laid_of(it.line), it.top, prefix_of(it.line) + heading_gap
                )
                for it in placed
            ], None
        items = list(placed)
        idx = bisect.bisect_left(lines, items[0].line.key, key=lambda ln: ln.key)
        top = items[0].top
        while (
            sliding
            and idx > 0
            and self.departing_visible(
                scope, lines[idx - 1].key, height_of(lines[idx - 1]), now
            )
        ):
            idx -= 1
            ln = lines[idx]
            top -= height_of(ln) + line_gap
            items.insert(0, Placed(ln, top))
            joined = joined or bool(ln.replaces)
        entries = [
            (it.line, laid_of(it.line), prefix_of(it.line) + heading_gap)
            for it in items
        ]
        bottom = placed[-1].top + height_of(placed[-1].line)
        rows, wake = self.project(
            scope,
            entries,
            baseline=baseline,
            now=now,
            viewport=viewport,
            bottom=bottom,
            gap=line_gap,
            sliding=sliding,
        )
        wake_ms = max(1, math.ceil((wake - now) * 1000)) if wake is not None else None
        return [
            make(ln, laid, y, prefix, op) for ln, laid, y, prefix, op in rows
        ], wake_ms
