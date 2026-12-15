"""Calibrate a Linux click against GPUbox using the UI lab's fixed Qt work."""

import re
from collections.abc import Callable
from statistics import median

from tools.ui_lab.machines import TIMING_FACTOR_MAX, TIMING_FACTOR_MIN

REFERENCE_MS = 2.29
"""Median of 365 gated reference steps, GPUbox, 2026-12-15 AEDT.
Train #2009, run 49266881700, ui-lab-timings artifact 16759219430,
summary.json reference_ms, normal English 100%. See HQ 3113."""

STEPS = 11
"""One full UI lab load window, five neighbours on each side (ADR 0169).
Each step is itself the median of 12 switches. Never time the click to set its limit."""


def click_factor(platform: str, runner: str, step: Callable[[], float]) -> float:
    """Use the registry's multiplier bounds. Only Sola's Linux CI scales."""
    if platform != "linux" or not re.fullmatch(r"sola-lg-[0-9]+", runner):
        return 1.0
    measured = median(step() for _ in range(STEPS))
    return min(TIMING_FACTOR_MAX, max(TIMING_FACTOR_MIN, measured / REFERENCE_MS))
