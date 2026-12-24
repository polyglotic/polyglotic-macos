"""Shared dimensions for the caption and transcript renderers.

`GAP` is the spacing at text scale 1.0. The caption style supplies
the scaled gap. Wheel movement is measured per notch.
"""

PAD = 14  # px around the lines
GAP = 10  # px between lines, at text size 1.0 (the style's `caption_gap`)
WHEEL_STEP = 48  # px scrolled per notch of the mouse wheel
