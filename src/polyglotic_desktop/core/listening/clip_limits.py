"""Limits on locally held and saved audio."""

from polyglotic_desktop.core.shared.tunables import tunable

# How long each captioned source's unsaved speech is held for Clipping, and
# the length of an older profile's "last two minutes" clips.
RECENT_SECONDS = 120
CLIPPING_DEFAULT = tunable(
    "audio_clips.clipping_default",
    "on",
    "choice",
    ("on", "off"),
    source=(
        "DECISIONS #350 (the founder, 2026-12-10): a live Save keeps its"
        " sentence's clip unless the learner turns Clipping off; it applies to"
        " new settings and to older ones, whose recording mode it replaces"
    ),
)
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

# SessionAudioWriter uses the capture clock (VAD_SAMPLE_RATE Hz, mono).
# libsndfile encodes Ogg Opus in AUDIO mode with 20 ms packets. Its encoder
# keeps libopus's defaults for DTX and in-band FEC (both off for local files).
OPUS_BITRATE_KBPS = tunable(
    "audio_clips.opus_bitrate_kbps",
    48,
    "kbit/s",
    (12, 64),
    source="Preserve music and consonants in kept mono audio, about 22 MB per hour",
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
SKIP_SILENCE_AFTER_SECONDS = tunable(
    "playback.skip_silence_after_seconds",
    2.0,
    "seconds",
    (0.5, 30.0),
    source="2970: skip stretches with no caption line longer than 2 s during playback",
)
SKIP_SILENCE_LEAD_IN_SECONDS = tunable(
    "playback.skip_silence_lead_in_seconds",
    0.3,
    "seconds",
    (0.0, 1.0),
    source="2970: keep a short lead-in before the next caption when skipping silence",
)
