"""Place the side panel within the caption window's expanded frame."""

from __future__ import annotations

from typing import TYPE_CHECKING

from polyglotic_desktop.core.shared.tunables import tunable
from polyglotic_desktop.ui_next.views.placement import Rect

if TYPE_CHECKING:
    from polyglotic_desktop.ui_next.views.caption_window import CaptionLook

PANEL_MIN_WIDTH_PX = 320
"""Logical pixels. The redesign's minimum usable tab width."""
PANEL_MAX_WIDTH_PX = 560
"""Logical pixels. Leave space for the captions and the app underneath."""
PANEL_WIDTH_PX = tunable(
    "side_panel.width",
    360,
    "px",
    (PANEL_MIN_WIDTH_PX, PANEL_MAX_WIDTH_PX),
    source="Room for tab labels and caption text.",
)
PANEL_HEIGHT_PX = tunable(
    "side_panel.height",
    400,
    "px",
    (240, 640),
    source="Room to read several caption lines.",
)
PANEL_GAP_PX = tunable(
    "side_panel.gap",
    0,
    "px",
    (0, 24),
    source="Join the caption window and docked panel with a hairline seam.",
)
PANEL_REVEAL_MS = tunable(
    "side_panel.reveal",
    140,
    "ms",
    (0, 250),
    source="Briefly reveal the transcript from the caption edge. Zero disables motion.",
)
DOCKED_PANEL_MIN_OPACITY = tunable(
    "side_panel.min_opacity",
    0.88,
    "opacity",
    (0.57, 1.0),
    source="Frosted glass floor for docked SidePanel so dense 12-13 px text stays crisp over busy windows.",
)


def docked_panel_opacity(look: CaptionLook) -> float:
    """Effective docked glass opacity: never more transparent than CaptionWindow or the frosted floor."""
    return min(
        1.0, max(look.opacity, look.text_opacity, DOCKED_PANEL_MIN_OPACITY.value)
    )


CARD_PAD_PX = tunable(
    "side_panel.card_pad",
    8,
    "px",
    (4, 16),
    source="Inset padding inside themed Side panel Saved and Words cards.",
)
DOT_PX = tunable(
    "side_panel.source_dot",
    8,
    "px",
    (6, 12),
    source="Source colour dot diameter on Side panel cards and chips.",
)
MAX_INLINE_MEANINGS = tunable(
    "side_panel.max_inline_meanings",
    3,
    "senses",
    (1, 6),
    source="Maximum dictionary senses shown inline in an expanded Words row.",
)


def panel_place(
    caption: Rect,
    area: Rect,
    *,
    can_move: bool,
    preferred_width: int | None = None,
    inset_top: int = 0,
    inset_bottom: int = 0,
) -> Rect:
    """Align side docks to the paint. Leave the shadow as the gutter on every edge."""
    gap = PANEL_GAP_PX.value
    wanted_width = PANEL_WIDTH_PX.value if preferred_width is None else preferred_width
    width = min(
        max(wanted_width, PANEL_MIN_WIDTH_PX),
        PANEL_MAX_WIDTH_PX,
        area.width,
    )
    right = area.right - caption.right - gap
    left = caption.x - area.x - gap
    on_right = right >= PANEL_MIN_WIDTH_PX
    if on_right or (can_move and left >= PANEL_MIN_WIDTH_PX):
        top, bottom = caption.y + inset_top, caption.bottom - inset_bottom
        height = min(max(bottom - top, PANEL_HEIGHT_PX.value), area.height)
        if can_move:
            y = max(area.y, min(bottom, area.bottom) - height)
        else:
            y = top
            height = max(1, min(height, area.bottom - y))
        if on_right:
            return Rect(caption.right + gap, y, min(width, right), height)
        width = min(width, left)
        return Rect(caption.x - gap - width, y, width, height)

    height = min(max(caption.height, PANEL_HEIGHT_PX.value), area.height)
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
