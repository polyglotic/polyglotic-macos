"""Geometry and display tunables shared by History and Words without importing Qt."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass

from polyglotic_desktop.core.shared.tunables import tunable
from polyglotic_desktop.ports.history import SessionHeader

LANGUAGE_TAG_MIN_CAPTIONS = tunable(
    "language_tag_min_captions",
    10,
    "captions",
    (3, 30),
    source="2864: One stray detection must not tag a session",
)
LANGUAGE_TAG_MIN_SHARE = tunable(
    "history.language_tag_min_share",
    0.2,
    "ratio",
    (0.1, 0.5),
    source="3198: Show a secondary language pill in short mixed sessions at or above this share",
)
LANGUAGE_TAG_SHARE_MIN_CAPTIONS = tunable(
    "history.language_tag_share_min_captions",
    2,
    "captions",
    (2, 5),
    source="3198: Never let a single stray caption trigger a secondary language pill via share",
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
    8,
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
SESSION_OPEN_WIDTH = tunable(
    "session_page.open_width",
    1180,
    "px",
    (900, 1600),
    source="3041: open session view wide enough for side-by-side transcript and review",
)
REVIEW_COLUMN_MIN_WIDTH = tunable(
    "session_page.review_column_min_width",
    860,
    "px",
    (700, 1400),
    source="3041: show Review in a right-hand column at 860 px and over, tabs below",
)
REVIEW_COLUMN_WIDTH = tunable(
    "session_page.review_column_width",
    340,
    "px",
    (280, 440),
    source="2970: preferred width of the right-hand Review column at >= threshold",
)


def archive_source_name(source: str) -> str:
    """Display fallback for an archived source absent from the picker."""
    return source[:-4] if source.lower().endswith(".exe") else source


@dataclass(frozen=True, slots=True)
class DeletionPlan:
    """Resolved non-live sessions to delete and how many live rows were left out."""

    members: tuple[SessionHeader, ...]
    excluded_live: int


def is_live_session(
    header: SessionHeader, is_live: Callable[[str], bool] | None = None
) -> bool:
    """Whether `header` belongs to an active live session."""
    if header.ended_at is not None:
        return False
    return True if is_live is None else is_live(header.id)


def collected_names_for(
    session_ids: Sequence[str],
    session_collections: Mapping[str, Sequence[str]],
) -> tuple[str, ...]:
    """Return deduplicated collection names across ``session_ids`` in first-seen order."""
    seen: set[str] = set()
    names: list[str] = []
    for session_id in session_ids:
        for raw in session_collections.get(session_id, ()):
            name = raw.strip()
            if name and name not in seen:
                seen.add(name)
                names.append(name)
    return tuple(names)


def plan_session_deletion(
    session_ids: Sequence[str],
    members_by_id: Mapping[str, tuple[SessionHeader, ...]],
    is_live: Callable[[str], bool] | None = None,
) -> DeletionPlan:
    """Expand selected row IDs into deletable members, excluding any live group."""
    deletable: list[SessionHeader] = []
    seen_groups: set[tuple[str, ...]] = set()
    seen_members: set[str] = set()
    excluded_live = 0
    for session_id in session_ids:
        members = members_by_id.get(session_id)
        if not members:
            continue
        group_key = tuple(member.id for member in members)
        if group_key in seen_groups:
            continue
        seen_groups.add(group_key)
        if any(is_live_session(member, is_live) for member in members):
            excluded_live += 1
            continue
        for member in members:
            if member.id not in seen_members:
                seen_members.add(member.id)
                deletable.append(member)
    return DeletionPlan(tuple(deletable), excluded_live)
