"""A run-time tripwire on the caption scene's own promises, for the log.

It watches each frame a caption window paints and warns when text already
shown in full fades again, or when the captions at rest reach past the
window's foot while it follows the newest. It logs numbers only - caption
keys, row numbers, counts, opacities, edges in px and what happened - never
a caption's words, their fingerprints or a translation; and at most one
warning in `WARN_EVERY_SEC`, however often the frame repeats.
"""

from __future__ import annotations

import logging
from collections import deque
from math import inf
from typing import TYPE_CHECKING

from polyglotic_desktop.core.shared.tunables import tunable

if TYPE_CHECKING:
    from polyglotic_desktop.ui_next.views.scene_orchestrator import RenderScene, RowKey

log = logging.getLogger(__name__)

WARN_EVERY_SEC = tunable(
    "scene_tripwire.warn_every",
    30.0,
    "s",
    (1.0, 600.0),
    source="scene tripwire: rate-limit repeated frame warnings in the log",
)
"""Seconds (1-600) between two warnings: a fault repeats every frame, and
one line in the log names it."""
FOOT_SLACK_PX = tunable(
    "scene_tripwire.foot_slack",
    2.0,
    "px",
    (0.0, 8.0),
    source="scene tripwire: paint rounding slack at the viewport foot",
)
"""Px (0-8) the captions at rest may reach past the foot before it counts:
the paint's own rounding."""
FULL = 1.0 - 1e-9
"""A row this opaque or more is shown in full."""
GONE_BLOCKS_KEPT = 256
"""Maximum vanished block keys remembered across a session."""


class SceneTripwire:
    """Remembers which rows the last frame showed in full, and their
    words' fingerprints (kept here, never logged); `check` is given each
    frame the window paints. A row whose words changed since is new text,
    and may wait (`movement.a-new-row-waits-then-fades-in`)."""

    def __init__(self) -> None:
        self._full: dict[RowKey, tuple[int, ...]] = {}
        self._full_inside: dict[RowKey, tuple[int, ...]] = {}
        self._inside_blocks: set[int] = set()
        self._gone_blocks: set[int] = set()
        self._gone_order: deque[int] = deque()
        self._gone_rows: dict[RowKey, tuple[int, ...]] = {}
        self._order: dict[int, int] = {}
        self._room: tuple[float, float] | None = None
        self._following: bool | None = None
        self._bursts = 0
        self._warned_at = -inf
        self.tripped = 0
        """Faults seen, warned or not."""

    def check(
        self,
        scene: RenderScene,
        *,
        now: float,
        top: float,
        foot: float,
        following: bool,
        bursts: int,
    ) -> None:
        """`scene` as painted at `now` (monotonic seconds), between the
        surface's `top` and `foot` (px). `bursts`: how many times the
        window has put a burst in place at once (a burst may show rows
        afresh)."""
        shown = {
            (block.key, row.id): (block.opacity * row.opacity, row.tokens)
            for block in scene.blocks
            for row in block.rows
        }
        present_blocks = {
            block.key
            for block in scene.blocks
            if block.opacity > 0 and any(row.opacity > 0 for row in block.rows)
        }
        comparable = (
            bursts == self._bursts
            and self._room == (top, foot)
            and self._following == following
        )
        if comparable:
            jumped: set[int] = set()
            min_old = inf
            for block in reversed(scene.blocks):
                old_index = self._order.get(block.key)
                if old_index is None:
                    continue
                if min_old < old_index:
                    jumped.add(block.key)
                else:
                    min_old = old_index
            for key, (opacity, words) in shown.items():
                if (
                    key[0] not in jumped
                    and opacity < FULL
                    and self._full.get(key) == words
                ):
                    self._trip(
                        now,
                        "a caption row shown in full faded again: line %d, row %d.%d,"
                        " opacity %.3f, %d block(s)",
                        key[0],
                        key[1][0],
                        key[1][1],
                        opacity,
                        len(scene.blocks),
                    )
                    break
            returned = self._gone_blocks & present_blocks
            if returned:
                bkey = min(returned)
                self._gone_blocks.difference_update(returned)
                self._gone_order = deque(
                    k for k in self._gone_order if k in self._gone_blocks
                )
                self._trip(
                    now,
                    "a caption block vanished and returned: line %d, %d block(s)",
                    bkey,
                    len(scene.blocks),
                )
            for bkey in sorted(self._inside_blocks):
                if bkey not in present_blocks and bkey not in self._gone_blocks:
                    self._gone_blocks.add(bkey)
                    self._gone_order.append(bkey)
                    while len(self._gone_blocks) > GONE_BLOCKS_KEPT:
                        self._gone_blocks.discard(self._gone_order.popleft())
            for rkey, words in list(self._gone_rows.items()):
                if rkey[0] not in present_blocks:
                    del self._gone_rows[rkey]
                elif rkey in shown and shown[rkey][0] > 0:
                    del self._gone_rows[rkey]
                    if shown[rkey][1] == words:
                        self._trip(
                            now,
                            "a caption row vanished and returned: line %d, row %d.%d,"
                            " %d block(s)",
                            rkey[0],
                            rkey[1][0],
                            rkey[1][1],
                            len(scene.blocks),
                        )
                        break
            for rkey, words in self._full_inside.items():
                if (
                    rkey[0] in present_blocks
                    and rkey[0] not in jumped
                    and (rkey not in shown or shown[rkey][0] <= 0)
                ):
                    self._gone_rows.setdefault(rkey, words)
        else:
            self._gone_blocks.clear()
            self._gone_order.clear()
            self._gone_rows.clear()
        self._bursts = bursts
        self._room = (top, foot)
        self._following = following
        self._order = {block.key: i for i, block in enumerate(scene.blocks)}
        self._full = {
            key: words for key, (opacity, words) in shown.items() if opacity >= FULL
        }
        self._inside_blocks = {
            block.key
            for block in scene.blocks
            if block.opacity >= FULL
            and block.rows
            and block.top >= top
            and block.bottom <= foot
            and all(row.opacity >= FULL for row in block.rows)
        }
        self._full_inside = {
            (block.key, row.id): row.tokens
            for block in scene.blocks
            if block.top >= top and block.bottom <= foot
            for row in block.rows
            if block.opacity * row.opacity >= FULL
        }
        if following and scene.next_frame_at is None:
            room = foot - top
            for block in scene.blocks:
                if block.bottom > foot + FOOT_SLACK_PX.value and block.height <= room:
                    self._trip(
                        now,
                        "captions at rest reach past the foot: line %d, rect"
                        " %.1f-%.1f px, foot %.1f px, %d block(s)",
                        block.key,
                        block.top,
                        block.bottom,
                        foot,
                        len(scene.blocks),
                    )
                    break

    def _trip(self, now: float, message: str, *numbers: float) -> None:
        self.tripped += 1
        if now - self._warned_at < WARN_EVERY_SEC.value:
            return
        self._warned_at = now
        log.warning(message, *numbers)
