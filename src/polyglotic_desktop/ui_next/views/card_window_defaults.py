"""Settings for the caption window's timing and paint (plain Python). The
names keep "card" from the card stack, which went with Steady in 0.2.0
(polyglotic-hq DECISIONS #325)."""

from polyglotic_desktop.core.shared.tunables import Applies, tunable

CARD_READ_SEC = tunable(
    "caption_window.card_read",
    1.9,
    "seconds",
    (1.0, 4.0),
    source="552 card stack; 556 subtitles; 583 depth",
)
"""How long the newest card stood before the next could push it (the
user, 2026-11-20: "lines getting pushed too much whilst I'm reading it").
No window reads it since the cards went; reading rule R6 still checks it
against `dwell.read_least`."""

TRANSLATION_WAIT_SEC = tunable(
    "caption_window.translation_wait",
    2.5,
    "seconds",
    (1.0, 6.0),
    source="552 card stack; 556 subtitles; 583 depth",
)
"""A translation never waits longer than this to land, moving or not."""

PAINT_ERROR_LOG_INTERVAL_SEC = tunable(
    "caption_window.paint_error_log_interval",
    60.0,
    "seconds",
    (60.0, 60.0),
    source="958: report a persistent paint error at most once a minute",
)

TRANSLATION_WIDTH_RATIO = tunable(
    "caption_window.translation_width_ratio",
    2.0,
    "ratio",
    (1.0, 3.0),
    source="726: Mandarin to English can wrap at nearly twice the source width",
)
"""Estimated translation width over the original, at equal text sizes."""

OWN_BAR_INSET_PX = tunable(
    "caption_window.own_bar_inset",
    16,
    "pixels",
    (10.0, 24.0),
    source="2968: keep the You bar just inside the scroll lane, even when it fades",
)

CARD_BAR_PX = tunable(
    "caption_window.card_bar",
    6,
    "pixels",
    (2.0, 16.0),
    source="552 card stack; 556 subtitles; 583 depth",
    applies=Applies.NEW_WINDOWS,
)
"""The scroll bar's width: in the window's padding, beside the text."""

SCROLL_BAR_IDLE_SEC = tunable(
    "caption_window.scroll_bar_idle",
    1.5,
    "seconds",
    (0.5, 5.0),
    source="951 fade caption scroll bar after idle",
)
"""How long the caption scroll bar stays visible after scrolling or leaving
the right edge before fading out."""

SCROLL_BAR_FADE_SEC = tunable(
    "caption_window.scroll_bar_fade",
    0.25,
    "seconds",
    (0.05, 1.0),
    source="951 caption scroll bar fade-out duration",
)
"""How long the caption scroll bar takes to fade out once idle."""

SCROLL_BAR_EDGE_PX = tunable(
    "caption_window.scroll_bar_edge",
    20,
    "pixels",
    (8.0, 48.0),
    source="951 right-edge hover zone that reveals the scroll bar",
)
"""Width of the right-edge hover strip that reveals the caption scroll bar."""

VIEW_GRACE_SEC = tunable(
    "caption_window.view_grace",
    0.5,
    "seconds",
    (0.2, 2.0),
    source="552 card stack; 556 subtitles; 583 depth",
)

LINK_FADE_SEC = tunable(
    "caption_window.link_fade_seconds",
    0.7,
    "seconds",
    (0.0, 2.0),
    source="1499: let a newly completed word link appear without a colour flash",
)
"""Time for linked glyphs and their connector to reach their final colour."""
"""The mouse came off the words: the view it held goes live this long
after - one glide - unless it comes back (polyglotic-hq 583, the user,
2026-11-21: "The mouse shouldn't hold up delivery, could hold up pushing
text by introducing back to live / new messages alert right?"). Captions
are never held for the mouse: until 583 they waited while it moved over
the words, 2 s at most (554)."""

CAPTION_HOVER_ALPHA = tunable(
    "caption_window.hover_tint",
    0.11,
    "fraction",
    (0.04, 0.25),
    source="950 caption block hover highlight",
)
"""Maximum opacity of the soft tint behind a hovered caption block, scaled by panel opacity."""

TOAST_DURATION_SEC = tunable(
    "toast.duration",
    1.5,
    "seconds",
    (0.5, 5.0),
    source="950 hover copy and save toast",
)
"""Total time a copy or save toast stays visible before disappearing."""

TOAST_FADE_SEC = tunable(
    "toast.fade",
    0.25,
    "seconds",
    (0.05, 1.0),
    source="950 hover copy and save toast",
)
"""Fade-out duration at the end of a copy or save toast."""

LARGE_GLYPH_MIN_PX = tunable(
    "caption_window.large_glyph_min_px",
    64,
    "pixels",
    (32.0, 128.0),
    source="2907: Qt 6 bypasses its raster glyph cache above 64 physical px",
)
"""Physical font pixel size above which caption glyphs are cached as pixmaps."""

LARGE_GLYPH_CACHE_MB = tunable(
    "caption_window.large_glyph_cache_mb",
    16,
    "megabytes",
    (4.0, 64.0),
    source="2907: byte ceiling at 1.0x DPR for cached large-text caption glyph pixmaps",
)
"""Base pixmap memory ceiling at 1.0x DPR for cached large-text caption glyphs."""

LARGE_GLYPH_CACHE_MAX_MB = tunable(
    "caption_window.large_glyph_cache_max_mb",
    64,
    "megabytes",
    (16.0, 128.0),
    source="2924: hard byte ceiling for DPR-scaled large-glyph cache (4x pixel area at 2.0x DPR)",
)
"""Maximum pixmap memory held for cached large-text glyphs at high DPR."""

LARGE_GLYPH_CACHE_ENTRIES = tunable(
    "caption_window.large_glyph_cache_entries",
    4096,
    "entries",
    (256.0, 16384.0),
    source="2924: entry cap so 0-byte empty-rect glyphs cannot grow unbounded",
)
"""Maximum number of cached large-glyph entries (including empty-rect spaces)."""

TOP_BUFFER_CAPTIONS = tunable(
    "caption_window.top_buffer_captions",
    1,
    "captions",
    (1.0, 2.0),
    source="3034: keep one extra caption above the viewport so captions scroll off naturally instead of vanishing",
)
"""Extra captions kept rendered above the caption window's visible top edge."""
