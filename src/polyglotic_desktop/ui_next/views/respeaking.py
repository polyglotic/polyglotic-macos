"""Tuning for the caption bar's microphone meter."""

from polyglotic_desktop.core.shared.tunables import tunable

MIC_METER_WIDTH = tunable(
    "respeaking.meter_width",
    4,
    "logical pixels",
    (2, 8),
    source="A narrow level track beside the caption bar microphone",
)
MIC_LEVEL_MS = tunable(
    "own_speech.meter_ms",
    100,
    "milliseconds",
    (40, 500),
    source="651: how often the bar's own-speech mic button refreshes its level meter",
)
