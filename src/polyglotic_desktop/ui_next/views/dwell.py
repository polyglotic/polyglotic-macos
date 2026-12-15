"""Reading settings for the live caption queue and override validation.

The queue times originals and translations by script. Keep the former
card settings registered so existing override files still load and pass
through the same reading rules.
"""

from polyglotic_desktop.core.shared.tunables import tunable

READ_START_SEC = tunable(
    "dwell.read_start",
    0.35,
    "seconds",
    (0.2, 0.6),
    source="585 reading need; 583 cards",
)
"""Seconds: finding the line before reading it."""
SAID_PACE = tunable(
    "dwell.said_pace",
    3.25,
    "CJK-characters/s",
    (1.5, 9.0),
    source="585 reading need; 583 cards",
)
"""Characters a second: what was said in Chinese or Japanese, read by
a learner."""
SAID_PACE_SPACED = tunable(
    "dwell.said_pace_spaced",
    10.0,
    "letters/s",
    (5.0, 20.0),
    source="585 reading need; 583 cards",
)
"""Letters a second: what was said in other writing, read by a
learner."""
MEANT_PACE = tunable(
    "dwell.meant_pace",
    9.0,
    "CJK-characters/s",
    (5.0, 12.0),
    source="585 reading need; 583 cards",
)
"""Characters a second: a translation in Chinese or Japanese - the
reader's own language."""
MEANT_PACE_SPACED = tunable(
    "dwell.meant_pace_spaced",
    17.0,
    "letters/s",
    (10.0, 25.0),
    source="585 reading need; 583 cards",
)
"""Letters a second: a translation in other writing (subtitle
standards' 17)."""
READ_LEAST_SEC = tunable(
    "dwell.read_least", 1.0, "seconds", (0.8, 3.0), source="585 reading need; 583 cards"
)
"""Seconds: the least any line needs, however short."""
READ_MOST_SEC = tunable(
    "dwell.read_most", 7.0, "seconds", (1.0, 10.0), source="585 reading need; 583 cards"
)
"""Seconds: the most any line needs (the subtitle standards' longest)."""
READ_SWITCH_SEC = tunable(
    "dwell.read_switch",
    0.25,
    "seconds",
    (0.1, 0.6),
    source="585/3104: eye switch between caption tracks",
)
"""Seconds: eye switch cost between caption tracks in the 585 reading queue."""
LATE_TRANSLATION_SEC = tunable(
    "dwell.late_translation",
    0.75,
    "seconds",
    (0.5, 2.0),
    source="3104/3199: delay after finish that marks a translation late for reading hold",
)
"""Seconds after a caption finishes before a newly arriving translation is treated as late."""
AFTER_LAST_WORD_SEC = tunable(
    "dwell.after_last_word",
    1.0,
    "seconds",
    (0.5, 3.0),
    source="585 reading need; 583 cards",
)
"""Seconds: what was said stays this long after its last word, at
least - a word just come is read too."""
TRANSLATION_AWAITED_SEC = tunable(
    "dwell.translation_awaited",
    2.5,
    "seconds",
    (1.0, 6.0),
    source="585 reading need; 583 cards",
)
"""Seconds: a card with no translation yet waits for one this long
after its last word, then may go (585: translations came 2.2 s after the
last word at p50)."""
# Rule R5 still limits the per-mode hold overrides.
HOLD_EVERYDAY = tunable(
    "dwell.hold_everyday", 0.0, "seconds", (0, 8), source="585 rule 5"
)
HOLD_CONVERSATION = tunable(
    "dwell.hold_conversation", 0.0, "seconds", (0, 8), source="585 rule 5"
)
HOLD_LEARNING = tunable(
    "dwell.hold_learning", 0.0, "seconds", (0, 10), source="585 rule 5"
)
