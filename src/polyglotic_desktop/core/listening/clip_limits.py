"""Limits on locally held and saved audio."""

from polyglotic_desktop.core.shared.tunables import tunable

RECENT_SECONDS = 120  # the learner's "last two minutes" choice
MARGIN = tunable(
    "audio_clips.sentence_margin",
    0.2,
    "seconds",
    (0, 1),
    source="Keep the consonants just outside a finished caption's speech boundaries",
)
BLOCK_SECONDS = tunable(
    "audio_clips.block_seconds",
    4,
    "seconds",
    (1, 10),
    source="Commit whole-session FLAC in short, independently playable blocks",
)
BACKLOG_BYTES = tunable(
    "audio_clips.backlog_bytes",
    1024**2,
    "bytes",
    (256 * 1024, 4 * 1024**2),
    source="Stop the local tap if disk work falls behind, without blocking caption capture",
)

OPUS_BITRATE_KBPS = tunable(
    "audio_clips.opus_bitrate_kbps",
    24,
    "kbit/s",
    (12, 64),
    source="Keep speech clear while making unattended whole-session recording small",
)
SESSION_GAP_FILL_SECONDS = tunable(
    "audio_clips.session_gap_fill_seconds",
    2,
    "seconds",
    (0, 10),
    source=(
        "Bridge a short capture gap in a session recording with silence, as the"
        " capture timeline does; a longer one starts a new stretch at History's"
        " time instead of filling the outage"
    ),
)
MIN_FREE_GIB = tunable(
    "audio_clips.min_free_gib",
    2,
    "GiB",
    (1, 20),
    source="Leave room for the learner's other files during unlimited session recording",
)

STORE_MIB = tunable(
    "audio_clips.store_mib",
    256,
    "MiB",
    (8, 2048),
    source="Local recording allowance, including the database index; keep earlier saves when full",
)

HISTORY_MIB = tunable(
    "audio_clips.history_mib",
    32,
    "MiB",
    (4, 128),
    source="Bound compressed unsaved caption audio per active source",
)
