"""585's reading constraints for a complete candidate layer. No files or windows."""

from collections.abc import Mapping
from itertools import pairwise
from typing import cast

from polyglotic_desktop.core.shared.tunables import Tunable, Value, tunable
from polyglotic_desktop.ui_next.views import cards, dwell
from polyglotic_desktop.ui_next.views.card_window_defaults import CARD_READ_SEC

LAG = tunable(
    "dwell.reference_lag",
    2.2,
    "seconds",
    (0, 10),
    source="585 median translation lag",
)
HOLD_LIMITS = (
    (dwell.HOLD_CONVERSATION, 1),
    (dwell.HOLD_EVERYDAY, 4),
    (dwell.HOLD_LEARNING, 8),
)  # constant: 585 rule 5 budgets in seconds


def reading_rule(
    values: Mapping[str, Value], updates: Mapping[str, Value]
) -> str | None:
    def get[T: Value](item: Tunable[T]) -> T:
        return cast(T, values[item.name])

    if get(dwell.READ_LEAST_SEC) > get(dwell.READ_MOST_SEC):
        return "R1: dwell.read_least must not exceed dwell.read_most"
    # All four reading paces have strictly positive ranges.
    scales, ink = get(cards.DEPTH_SCALES), get(cards.DEPTH_INK)
    if len(ink) != len(scales) or any(
        steps[0] != 1 or any(back >= front for front, back in pairwise(steps))
        for steps in (scales, ink)
    ):
        return "R3: depth scales and ink need matching, descending steps from full size and ink"
    for hold, budget in HOLD_LIMITS:
        if get(hold) > budget:
            return f"R5: {hold.name} exceeds its {budget} second hold budget"
    if get(CARD_READ_SEC) < get(dwell.READ_LEAST_SEC):
        return "R6: caption_window.card_read must cover dwell.read_least"
    if get(dwell.TRANSLATION_AWAITED_SEC) < get(LAG):
        return "R8: dwell.translation_awaited must cover dwell.reference_lag"
    return None
