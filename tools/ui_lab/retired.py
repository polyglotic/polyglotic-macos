"""The lab states the Languages redesign retired (polyglotic-hq 1032's
PARITY row 73; 2896): each one re-shot where it lives now, or removed with
the reason - none dropped silently. `tests/tools/test_ui_lab_retired.py`
holds this to the lab: a state that pictures one is a state with a golden,
and a removed one has neither.

Four of the seven were never the Learning page's: "learning" in their
names is the learner's learning data (Home's banner, Help's check) or a
word's Learning status (the lookup card). They stay where they are.
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class Retired:
    """`now`: the lab state that pictures it now ("": removed); `why`."""

    now: str
    why: str


WINDOW_CUT = (
    "removed: 2402 (desktop #1821, 2026-12-06) cut the per-language learning"
    " window for one word-knowledge model, so no window size is chosen - not"
    " on Languages, not in Settings › Words in captions"
)

LANGUAGES = {
    "ui_next.w4_learning_window_custom": Retired("", WINDOW_CUT),
    "ui_next.w4_learning_window_unlimited": Retired("", WINDOW_CUT),
    "ui_next.w4_learning_both_open": Retired(
        "ui_next.w4_learning_both_open",
        "re-shot on the card: Chinese and English both open (306), each card"
        " with its own level, Change and level list (2867, 2896); its golden"
        " is approved with 2867's other Languages states",
    ),
    "ui_next.w4_learning_set_aside": Retired(
        "ui_next.w4_learning_set_aside",
        "kept as it is: Home's banner for learning data set aside at the"
        " start (206), never the Learning page's",
    ),
    "ui_next.w4_learning_unsaved": Retired(
        "ui_next.w4_learning_unsaved",
        "kept as it is: Home's banner for learning data found damaged since"
        " the start (206), never the Learning page's",
    ),
    "ui_next.w4_help_learning_set_aside": Retired(
        "ui_next.w4_help_learning_set_aside",
        "kept as it is: Help's check names the set-aside learning data's"
        " file for a report (206), never the Learning page's",
    ),
    "ui_next.w3_learning_action": Retired(
        "ui_next.w3_learning_action",
        "kept as it is: a lookup card's Learning and Known, a word's status,"
        " in a caption window - never the Learning page's",
    ),
}
"""PARITY row 73's seven, by their names there."""
