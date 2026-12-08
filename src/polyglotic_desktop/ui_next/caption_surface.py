"""Shared dimensions for the Caption and Transcript renderers.

The former generic ``CaptionSurface`` renderer was retired in project 2597.
Caption and Transcript now exercise their shipping renderers directly.
"""

PAD = 14  # px around the lines
GAP = 10  # px between lines, at text size 1.0 (the style's `caption_gap`)
WHEEL_STEP = 48  # px scrolled per notch of the mouse wheel
