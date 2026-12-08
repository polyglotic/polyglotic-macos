"""The ten colour palettes the caption windows offered as colour presets
until the Look editors went (polyglotic-hq 248's section 6; decision 0306)
- kept here as cases for the contrast rules (`ui_next.views.contrast`) and
the UI lab's scenes. Classic, the app's look, first. Made-up test data:
no learner's choice."""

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
"""248's ten, in its order; Classic - today's look - first, the default.
Ember's panel 85 -> 88 %, Paper's 94 -> 96 % and Quiet's 55 -> 85 % (284):
the least that keeps every caption, older ones included, at 4.5:1 over a
light video (#f3f5f7) and a black one. Quiet stays muted in its colours;
its see-through panel couldn't (a white scene behind 55 % left its
yellow at 2.1:1). Classic's 72 -> 88 % (584): the app's default look,
its text and translation at 7:1 over a white scene (`ui.settings.OPACITY`)."""

BY_KEY = {preset.key: preset for preset in PRESETS}
