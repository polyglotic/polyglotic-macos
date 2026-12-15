"""Place the side panel within the caption window's expanded frame."""

from __future__ import annotations

from typing import TYPE_CHECKING

from polyglotic_desktop.core.shared.tunables import tunable
from polyglotic_desktop.ui_next.views.placement import Rect

if TYPE_CHECKING:
    from polyglotic_desktop.ui_next.views.caption_window import CaptionLook

PANEL_MIN_WIDTH_PX = 320
"""Logical pixels. The redesign's minimum usable tab width (1017 §4)."""
PANEL_MAX_WIDTH_PX = 560
"""Logical pixels. Leave space for the captions and the app underneath."""
PANEL_WIDTH_PX = tunable(
    "side_panel.width",
    360,
    "px",
    (PANEL_MIN_WIDTH_PX, PANEL_MAX_WIDTH_PX),
    source="HQ 1017 section 4. Room for tab labels and caption text.",
)
PANEL_HEIGHT_PX = tunable(
    "side_panel.height",
    400,
    "px",
    (240, 640),
    source="HQ 1017 section 4. Room to read several caption lines.",
)
PANEL_GAP_PX = tunable(
    "side_panel.gap",
    0,
    "px",
    (0, 24),
    source="HQ 3043: Option A 'one piece of glass' joins caption window and docked panel with a hairline seam.",
)
DOCKED_PANEL_MIN_OPACITY = tunable(
    "side_panel.min_opacity",
    0.58,
    "opacity",
    (0.57, 1.0),
    source="HQ 3353 / DECISIONS #386: follow CaptionLook.opacity down to the WCAG AA (4.5:1) readability floor for small text over bright/dark backdrops.",
)


def docked_panel_opacity(look: CaptionLook) -> float:
    """Effective docked glass opacity: follows CaptionLook.opacity above the AA floor."""
    return min(1.0, max(look.opacity, DOCKED_PANEL_MIN_OPACITY.value))


CARD_PAD_PX = tunable(
    "side_panel.card_pad",
    8,
    "px",
    (4, 16),
    source="2951 row 6: inset padding inside themed Side panel Saved and Words cards.",
)
DOT_PX = tunable(
    "side_panel.source_dot",
    8,
    "px",
    (6, 12),
    source="2951 row 6/90: source colour dot diameter on Side panel cards and chips.",
)
MAX_INLINE_MEANINGS = tunable(
    "side_panel.max_inline_meanings",
    3,
    "senses",
    (1, 6),
    source="2951 row 8: maximum dictionary senses shown inline in an expanded Words row.",
)


def panel_place(
    caption: Rect, area: Rect, *, can_move: bool, preferred_width: int | None = None
) -> Rect:
    """Keep the caption fixed and put the panel on the edge with room."""
    gap = PANEL_GAP_PX.value
    wanted_width = PANEL_WIDTH_PX.value if preferred_width is None else preferred_width
    width = min(
        max(wanted_width, PANEL_MIN_WIDTH_PX),
        PANEL_MAX_WIDTH_PX,
        area.width,
    )
    height = min(max(caption.height, PANEL_HEIGHT_PX.value), area.height)
    y = (
        max(area.y, min(caption.bottom - height, area.bottom - height))
        if can_move
        else caption.y
    )
    if not can_move:
        height = max(1, min(height, area.bottom - y))
    right = area.right - caption.right - gap
    left = caption.x - area.x - gap
    if right >= PANEL_MIN_WIDTH_PX:
        return Rect(caption.right + gap, y, min(width, right), height)
    if can_move and left >= PANEL_MIN_WIDTH_PX:
        width = min(width, left)
        return Rect(caption.x - gap - width, y, width, height)

    below = area.bottom - caption.bottom - gap
    above = caption.y - area.y - gap if can_move else 0
    x = max(area.x, min(caption.x, area.right - width)) if can_move else caption.x
    if below >= above:
        return Rect(
            x,
            caption.bottom + gap,
            min(width, max(1, area.right - x)),
            min(height, max(1, below)),
        )
    height = min(height, above)
    return Rect(x, caption.y - gap - height, width, height)
