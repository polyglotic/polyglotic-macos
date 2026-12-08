"""Colour contrast - WCAG 2.2's ratios, CIEDE2000 colour differences
and the panel opacity that keeps caption text readable over any video -
plain Python, no Qt (polyglotic-hq 248's section 6, 270, 284, 584).

Every caption colour is checked against these rules: its text at least
4.5:1 on its panel, also at the panel's own opacity over a light or a dark
video, an older caption's stepped-back ink included. The colour presets
the rules were first written for went with the Look editors (decision
0306) and the presets (polyglotic-hq DECISIONS #325); their palettes stay
in the tests (`tests/ui_next/colour_palettes.py`) as cases for the rules.

Holds no caption text.
"""

import math
from functools import lru_cache

AA_TEXT = 4.5
"""WCAG 2.2's 1.4.3 for normal text: every caption's text at least this
against its panel (caption text is large, whose floor is 3:1)."""


def _channel(value: int) -> float:
    c = value / 255
    return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4


# Pure and called on every repaint with the same few colours (a look drag:
# 9.5 ms a frame against 4.4 before 799 and 805 added link colours and
# contrast shares, polyglotic-hq 821), so their answers are kept.
COLOUR_CACHE = 4096
"""Colour answers kept per function: a few windows' inks, panels and shares."""


@lru_cache(maxsize=COLOUR_CACHE)
def luminance(colour: str) -> float:
    """WCAG 2.2's relative luminance of "#rrggbb"."""
    digits = colour.lstrip("#")
    r, g, b = (_channel(int(digits[i : i + 2], 16)) for i in (0, 2, 4))
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contrast(text: str, under: str) -> float:
    """WCAG 2.2's contrast ratio of two "#rrggbb" colours (1 to 21)."""
    high, low = sorted((luminance(text), luminance(under)), reverse=True)
    return (high + 0.05) / (low + 0.05)


@lru_cache(maxsize=COLOUR_CACHE)
def contrast_alpha(colour: str, panel: str, retained: float) -> float:
    """Paint alpha that retains `retained` of full ink's WCAG contrast.

    `retained` is a 0..1 ratio. Quantising upward to hundredths matches the
    layout's other alpha searches and guarantees that rounding never dips
    below the requested contrast.
    """
    retained = max(0.0, min(1.0, retained))
    full = contrast(colour, panel)
    target = min(full, max(AA_TEXT, full * retained))
    for step in range(101):
        alpha = step / 100
        if contrast(_mix(panel, colour, alpha), panel) >= target:
            return alpha
    return 1.0


def _lab(colour: str) -> tuple[float, float, float]:
    """`colour` in CIELAB (D65): lightness, then the two colour axes."""
    digits = colour.lstrip("#")
    r, g, b = (_channel(int(digits[i : i + 2], 16)) for i in (0, 2, 4))
    xyz = (
        (0.4124 * r + 0.3576 * g + 0.1805 * b) / 0.95047,
        0.2126 * r + 0.7152 * g + 0.0722 * b,
        (0.0193 * r + 0.1192 * g + 0.9505 * b) / 1.08883,
    )
    x, y, z = (t ** (1 / 3) if t > 0.008856 else 7.787 * t + 16 / 116 for t in xyz)
    return 116 * y - 16, 500 * (x - y), 200 * (y - z)


def ciede2000(a: str, b: str) -> float:
    """How far apart two "#rrggbb" colours look as CIEDE2000 has it (its
    weights all 1). Used to keep word-link colours distinguishable
    (polyglotic-hq 446, 554)."""
    return ciede2000_lab(_lab(a), _lab(b))


def ciede2000_lab(
    lab1: tuple[float, float, float], lab2: tuple[float, float, float]
) -> float:
    """CIEDE2000 between two CIELAB colours (Sharma, Wu and Dalal, 2005)."""
    (l1, a1, b1), (l2, a2, b2) = lab1, lab2
    c_bar = (math.hypot(a1, b1) + math.hypot(a2, b2)) / 2
    g = 0.5 * (1 - math.sqrt(c_bar**7 / (c_bar**7 + 25**7)))
    a1p, a2p = (1 + g) * a1, (1 + g) * a2
    c1p, c2p = math.hypot(a1p, b1), math.hypot(a2p, b2)
    h1p = math.degrees(math.atan2(b1, a1p)) % 360 if c1p else 0.0
    h2p = math.degrees(math.atan2(b2, a2p)) % 360 if c2p else 0.0
    if c1p * c2p == 0:
        dhp = 0.0
    elif abs(h2p - h1p) <= 180:
        dhp = h2p - h1p
    else:
        dhp = h2p - h1p - 360 if h2p > h1p else h2p - h1p + 360
    d_l, d_c = l2 - l1, c2p - c1p
    d_h = 2 * math.sqrt(c1p * c2p) * math.sin(math.radians(dhp / 2))
    l_bar, c_barp = (l1 + l2) / 2, (c1p + c2p) / 2
    if c1p * c2p == 0:
        h_bar = h1p + h2p
    elif abs(h1p - h2p) <= 180:
        h_bar = (h1p + h2p) / 2
    else:
        h_bar = (h1p + h2p + (360 if h1p + h2p < 360 else -360)) / 2
    t = (
        1
        - 0.17 * math.cos(math.radians(h_bar - 30))
        + 0.24 * math.cos(math.radians(2 * h_bar))
        + 0.32 * math.cos(math.radians(3 * h_bar + 6))
        - 0.20 * math.cos(math.radians(4 * h_bar - 63))
    )
    theta = 30 * math.exp(-(((h_bar - 275) / 25) ** 2))
    r_c = 2 * math.sqrt(c_barp**7 / (c_barp**7 + 25**7))
    s_l = 1 + 0.015 * (l_bar - 50) ** 2 / math.sqrt(20 + (l_bar - 50) ** 2)
    s_c = 1 + 0.045 * c_barp
    s_h = 1 + 0.015 * c_barp * t
    r_t = -math.sin(math.radians(2 * theta)) * r_c
    return math.sqrt(
        (d_l / s_l) ** 2
        + (d_c / s_c) ** 2
        + (d_h / s_h) ** 2
        + r_t * (d_c / s_c) * (d_h / s_h)
    )


@lru_cache(maxsize=COLOUR_CACHE)
def readable_at(colour: str, under: str, alpha: float, ratio: float = AA_TEXT) -> str:
    """`colour` drawn `alpha` opaque over `under` (a faint reading, an
    older caption's words) reaching `ratio` against it - or the nearest to
    it that does, as `readable_on` moves it (polyglotic-hq 395: words and
    pinyin in their link's colour)."""
    end = (
        "#000000"
        if contrast("#000000", under) > contrast("#ffffff", under)
        else "#ffffff"
    )
    for step in range(21):
        mixed = _mix(colour, end, step / 20)
        if contrast(_mix(under, mixed, alpha), under) >= ratio:
            return mixed
    return end


PANEL_TEXT_CONTRAST = 4.5
"""Minimum contrast ratio (1–21) for caption ink over a translucent panel.

Below this ratio on black or white video, caption glyphs need an outline.
"""

LARGE_TEXT = 3.0
"""WCAG 2.2's 1.4.3 for large text, which caption text is."""

VIDEOS = ("#f3f5f7", "#000000")
"""A light video and a black one: what a panel that isn't solid is seen
over, at its worst (284)."""


@lru_cache(maxsize=256)
def minimum_panel_opacity(
    panel: str, original: str, translation: str, ratio: float = PANEL_TEXT_CONTRAST
) -> float:
    """Least panel opacity, in one-percent steps, that keeps both inks at
    `ratio` over both representative light and black backgrounds."""
    for percent in range(101):
        opacity = percent / 100
        if all(
            contrast(ink, _mix(video, panel, opacity)) >= ratio
            for ink in (original, translation)
            for video in ("#000000", "#ffffff")
        ):
            return opacity
    return 1.0


def readable_through(
    colour: str, panel: str, opacity: float, alpha: float, ratio: float
) -> str:
    """`colour` drawn `alpha` opaque, readable as a caption's text is
    (polyglotic-hq 431): `ratio` on `panel` drawn solid (`readable_at`),
    and 3:1 - large text's floor - on it seen at its `opacity` over a
    light or a black video (`VIDEOS`). Moved towards white on a dark
    panel, black on a light one, only as far as it needs. 395 checked the
    solid panel only: on Classic's 72 % over a light video, #e040fb was at
    2.4:1."""
    found = readable_at(colour, panel, alpha, ratio)
    if opacity >= 1.0:
        return found
    for video in VIDEOS:
        found = readable_at(found, _mix(video, panel, opacity), alpha, LARGE_TEXT)
    return found


def _mix(colour: str, towards: str, share: float) -> str:
    a, b = colour.lstrip("#"), towards.lstrip("#")
    mixed = (
        round(int(a[i : i + 2], 16) * (1 - share) + int(b[i : i + 2], 16) * share)
        for i in (0, 2, 4)
    )
    return "#" + "".join(f"{c:02x}" for c in mixed)


def readable_on(colour: str, under: str, ratio: float = AA_TEXT) -> str:
    """`colour` if it reaches `ratio` against `under` - or the nearest to it
    that does, towards black on a light panel or white on a dark one: an
    app's label colour, chosen for dark panels, on Paper's cream."""
    if contrast(colour, under) >= ratio:
        return colour
    end = (
        "#000000"
        if contrast("#000000", under) > contrast("#ffffff", under)
        else "#ffffff"
    )
    for step in range(1, 21):
        mixed = _mix(colour, end, step / 20)
        if contrast(mixed, under) >= ratio:
            return mixed
    return end
