"""Fixed caption age and clause display rules from the retired Caption Lab.

The 0.2.0 cleanup retains the historical `caption_lab` document only for
rollback through Settings (polyglotic-hq 2405).

Plain Python, no Qt. Holds no caption text.
"""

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


class Join(StrEnum):
    """What stands between two clauses run together on a line."""

    ELLIPSIS = "ellipsis"
    """An ellipsis where one clause ends and the next begins."""
    LINE_ENDS = "line_ends"
    """And one at the end of every line that runs on to the next."""
    SPACE = "space"
    """Nothing but a space."""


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
