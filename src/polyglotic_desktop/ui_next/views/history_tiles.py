"""Geometry and display tunables shared by History and Words without importing Qt."""

from polyglotic_desktop.core.shared.tunables import tunable

LANGUAGE_TAG_MIN_CAPTIONS = tunable(
    "language_tag_min_captions",
    10,
    "captions",
    (3, 30),
    source="2864: One stray detection must not tag a session",
)
TAG_ALPHA = tunable(
    "history.language_tag_alpha",
    0.16,
    "ratio",
    (0.08, 0.24),
    source="2882: opacity of a History and Words language tag's tinted fill",
)
SESSION_NEW_WORDS_LIMIT = tunable(
    "history.session_new_words_limit",
    100,
    "words",
    (20, 500),
    source="2913: cap SessionPage New words rows so long sessions stay responsive",
)

TILE_RADIUS_PX = tunable(
    "history.tile_radius_px",
    10,
    "px",
    (6, 12),
    source="2882: rounded corner radius of each History session tile",
)
TILE_GAP_Y_PX = tunable(
    "history.tile_gap_y_px",
    3,
    "px",
    (1, 8),
    source="2882: half-gap above and below each History session tile",
)
TILE_PAD_X_PX = tunable(
    "history.tile_pad_x_px",
    12,
    "px",
    (8, 20),
    source="2882: horizontal inner padding of a History session tile",
)
TILE_PAD_Y_PX = tunable(
    "history.tile_pad_y_px",
    10,
    "px",
    (6, 16),
    source="2882: vertical inner padding of a History session tile",
)
TILE_ACTION_GAP_PX = tunable(
    "history.tile_action_gap_px",
    2,
    "px",
    (0, 12),
    source="2882: space between a History tile's icon buttons (1017's mock: 1 px)",
)
TILE_ACTION_INSET_PX = tunable(
    "history.tile_action_inset_px",
    6,
    "px",
    (4, 16),
    source="2882: right and top inset of the tile's action buttons inside a tile",
)
REVIEW_COLUMN_MIN_WIDTH = tunable(
    "session_page.review_column_min_width",
    1100,
    "px",
    (900, 1400),
    source="2970: show Review in a right-hand column at 1100 px and over",
)
REVIEW_DRAWER_MAX_SHARE = tunable(
    "session_page.review_drawer_max_share",
    0.45,
    "ratio",
    (0.25, 0.65),
    source="2970: cap expanded Review drawer height below 1100 px so transcript stays visible",
)
REVIEW_COLUMN_WIDTH = tunable(
    "session_page.review_column_width",
    340,
    "px",
    (280, 440),
    source="2970: preferred width of the right-hand Review column at >= 1100 px",
)


def archive_source_name(source: str) -> str:
    """Display fallback for an archived source absent from the picker."""
    return source[:-4] if source.lower().endswith(".exe") else source
