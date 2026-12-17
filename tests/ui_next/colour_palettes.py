"""Caption colour presets for compatibility tests (decision 0306)."""

from dataclasses import dataclass


@dataclass(frozen=True)
class ColourPreset:
    """A matched set of colours ("#rrggbb") and the panel's opacity (0-1)."""

    key: str
    original: str
    translation: str
    background: str
    opacity: float


PRESETS: tuple[ColourPreset, ...] = (
    ColourPreset("classic", "#ffffff", "#ffd76e", "#0a0c10", 0.88),
    ColourPreset("broadcast", "#ffffff", "#ffe600", "#000000", 1.0),
    ColourPreset("teletext", "#ffffff", "#5ee3ff", "#000000", 1.0),
    ColourPreset("ember", "#dcecff", "#ffa64d", "#0b1a33", 0.88),
    ColourPreset("violet", "#efe7ff", "#ffd166", "#1b1033", 0.85),
    ColourPreset("forest", "#eefff2", "#9af28a", "#0f1f16", 0.85),
    ColourPreset("paper", "#1a1a1a", "#7a3e00", "#f6f1e6", 0.96),
    ColourPreset("quiet", "#e6e6e6", "#ffb347", "#1b1f26", 0.85),
    ColourPreset("high_contrast", "#ffffff", "#ffff00", "#000000", 1.0),
    ColourPreset("clear", "#ffffff", "#e69f00", "#000000", 1.0),
)
"""Classic is the default palette."""

BY_KEY = {preset.key: preset for preset in PRESETS}
