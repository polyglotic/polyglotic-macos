"""The caption look's fixed values, once the Lab's (polyglotic-hq 284;
retired in 0.2.0 with the moderate cuts the user signed on 2026-12-03,
REMOVALS.md's Caption Lab X1-X24, project 2405). Each control is the
default it shipped with, named once here. Your own speech is fixed on the
right with a side bar, no tint and its standard "You" label (2583).

The retired `caption_lab` document is preserved by Settings' raw-key path;
this presentation value no longer reads or writes that document.

Plain Python, no Qt. Holds no caption text.
"""

from dataclasses import dataclass
from enum import StrEnum

NEW_FOR_SEC = 3.0
"""Seconds a caption stays at full ink after it arrives, beside the newest
(which always is): the Lab's New for, as it shipped (284)."""
FADE_BACK_SEC = 1.5
"""Seconds it then takes to fade back to an older caption's ink: slow
enough to see as a fade, quicker than the next caption at a typical pace."""
OLDER_STEPS = 5
"""Older captions dim a step for each caption back, reaching an older
caption's ink this many captions back (305: the Lab's Older captions dim
step by step, as it shipped)."""


class OwnLabel(StrEnum):
    """How the label over the user's own speech ("You") looks."""

    AS_NOW = "as_now"
    """Small, in the mic's colour, like an app's name."""
    BADGE = "badge"
    """In a small filled badge of that colour."""
    NONE = "none"
    """Not shown: the other marks say whose it is."""


class Join(StrEnum):
    """What stands between two clauses run together on a line."""

    ELLIPSIS = "ellipsis"
    """An ellipsis where one clause ends and the next begins."""
    LINE_ENDS = "line_ends"
    """And one at the end of every line that runs on to the next."""
    SPACE = "space"
    """Nothing but a space."""


@dataclass(frozen=True, slots=True)
class CaptionLab:
    """Your own speech's fixed look (2583): on the right with a side bar,
    no tint and the standard label. Low-level callers can still compose
    other values while the old saved choices remain dormant for rollback.
    A surface composes its captions a clause a row: the other shapes were
    Steady's, which went with it (polyglotic-hq DECISIONS #325)."""

    own_right: bool = True
    own_tint: bool = False
    own_bar: bool = True
    own_label: OwnLabel = OwnLabel.AS_NOW


def newness(age: float | None) -> float:
    """How new a caption is, 1.0 to 0.0 - 1.0 drawn at full ink, 0.0 at an
    older caption's - `age` seconds after it arrived (None: it was there
    when the window opened, or it isn't known): new for `NEW_FOR_SEC`, then
    fading back over `FADE_BACK_SEC`."""
    if age is None or age < 0.0:
        return 0.0
    if age < NEW_FOR_SEC:
        return 1.0
    return max(0.0, 1.0 - (age - NEW_FOR_SEC) / FADE_BACK_SEC)


def by_place(place: int) -> float:
    """How new a caption looks by its place, counting back from the newest
    (0): a step less each caption back, over `OLDER_STEPS` captions."""
    if place <= 0:
        return 1.0
    return max(0.0, 1.0 - place / OLDER_STEPS)


def ink_between(older: float, new: float) -> float:
    """An ink part way from an older caption's (`new` 0.0) to full (1.0)."""
    return older + (1.0 - older) * new


def changes_at(age: float) -> float | None:
    """How long after `age` a caption's newness next changes on its own -
    when its fade starts - or None if it won't (it's old, or its fade is
    under way: drawn every frame)."""
    if age < NEW_FOR_SEC:
        return NEW_FOR_SEC - age
    return None
