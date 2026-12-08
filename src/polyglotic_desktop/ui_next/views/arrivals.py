"""Motion and contrast of the caption list. The card stack's Glide sets its pace."""

from enum import StrEnum

from polyglotic_desktop.core.shared.tunables import tunable

OLDER_ALPHA = 0.85
OLDER_TRANSLATION_ALPHA = 0.85
"""Contrast retained by older captions, as a share of the newest line's
WCAG contrast ratio (0..1). This is deliberately contrast, not paint alpha:
`contrast_alpha` converts it for each look and text colour. The named setting
is a percentage in the Lab, with a supported 50--100 % range and an 85 %
default; original, translation and reading rows therefore keep the same light
fade on light and dark panels."""
FRAME_MS = 16
GLIDE_SETTLE_SEC = 0.75
"""Seconds allowed for secondary translation gaps to follow the spring."""
ENTRY_GAP_PX = tunable(
    "arrivals.entry_gap_px",
    18.0,
    "px at text size 1.0",
    (0.0, 40.0),
    source="827 new rows close on the pair above",
)
"""How much further below its resting place a new caption starts, at text
size 1.0: the gap it closes as it rises to meet the line above."""
WRAP_WAIT_MOST_SEC = tunable(
    "arrivals.wrap_wait_most_sec",
    0.5,
    "s",
    (0.0, 2.0),
    source="1950 a caption paints top-down at 2x speed",
)
"""How long a new row waits for its place to clear, from its first held
paint, before the glide that blocks it starts to catch up
(`Glide.hurry`); the rows that came with it or after it
and aren't drawn yet wait with it. An ordinary glide has cleared a row's
place by then: the spring is within 2 % of its place 5.8 / omega = 0.725 s
after a step (`Glide`, omega 8), and a 30 px step has 2.7 px left at
0.5 s. Only the almost endless glide at 2x reaches it. Lower ends ordinary
glides early: 0.4 s turned 2 of `tests/ui_next/rules/test_movement.py`'s
cases red, 0.3 s 10 (1950's desk, with the row then drawn over the text)."""
LIVE_ROW_CLEAR_SEC = tunable(
    "arrivals.live_row_clear_sec",
    1.5,
    "s",
    (0.75, 3.0),
    source="2706 large text live paint delay",
)
"""Deadline from the first held paint for live animation to clear its backlog.
A tall window at large text sizes can take several seconds to clear at the
ordinary glide speed. Speed up only when that pace would miss the deadline."""
TOP_FADE_PAIRS = tunable(
    "lines.top_fade_pairs",
    1.0,
    "pairs",
    (0.0, 2.0),
    source="827 caption pairs fade as they cross the top edge",
)


def visible_ink(top: float, bottom: float, edge: float) -> float:
    """Opacity of a leaving pair over the configured distance from its foot."""
    band = (bottom - top) * TOP_FADE_PAIRS.value
    if band <= 0:
        return 1.0
    return max(0.0, min(1.0, (bottom - edge) / band))


class Arrival(StrEnum):
    """How a new caption arrives (the look's `arrival`)."""

    STEP = "step"
    STEP_AND_SLIDE = "step_and_slide"

    @property
    def slides(self) -> bool:
        return self is Arrival.STEP_AND_SLIDE


def effective(arrival: Arrival, reduced_motion: bool) -> Arrival:
    """The arrival to draw: with Windows' animation effects off, nothing
    slides - step and slide is the step."""
    return Arrival.STEP if reduced_motion else arrival


def older_alphas(
    high_contrast: bool,
    following: bool,
    older: tuple[float, float] = (OLDER_ALPHA, OLDER_TRANSLATION_ALPHA),
) -> tuple[float, float]:
    """How much of the newest caption's contrast older rows retain:
    B's step, which both arrivals take - `older` - none with Windows' high
    contrast, or while the learner has scrolled back (not `following` the
    newest)."""
    if high_contrast or not following:
        return 1.0, 1.0
    return older


def ease_out(t: float) -> float:
    """Cubic fade curve, clamped to its 0..1 domain."""
    t = min(1.0, max(0.0, t))
    return 1.0 - (1.0 - t) ** 3
