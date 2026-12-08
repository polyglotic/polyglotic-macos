"""Run first-run screens in order, with Back (polyglotic-hq 250).

Every screen after the first has Back, which shows the preceding screen again
with what was entered there: the same screen, not a new instance. Closing a
screen preserves its pre-Back meaning. Level continues without an answer; Your
data without agreement quits (DECISIONS #88); the code screen continues signed
out. Language cannot be skipped (polyglotic-hq 293).

A screen's answer is persisted only by its own Continue action. Back persists
nothing, so agreement to the tester terms belongs to Continue alone. ``main``
provides the steps and ``run`` coordinates them.
"""

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from enum import Enum

from polyglotic_desktop.dialog_widgets import BACK, add_back, add_step, asked

__all__ = ["BACK", "Answer", "Step", "add_back", "add_step", "asked", "run"]

"""Extra results from a first-run screen.

A dialog already uses 0 for closed and 1 for accepted; ``BACK`` is the shared
additional result.
"""


class Answer(Enum):
    NEXT = "next"
    """On to the next screen: answered - or closed, where that goes on."""
    BACK = "back"
    """The screen shown before."""
    QUIT = "quit"
    """Closed where that quits: no further."""


@dataclass(frozen=True)
class Step:
    name: str
    needed: Callable[[], bool]
    """Whether to ask it, when the run first comes to it."""
    ask: Callable[[bool], Answer]
    """Shows the screen - with Back if True - and says what was pressed."""


def run(steps: Sequence[Step], start_at: int = 0) -> bool:
    """Run each needed step in order, returning false if one quits.

    Back returns to the screen shown before, while the first shown screen has
    no Back. Once a step has appeared, returning to it shows it again even if
    it is no longer needed, because its retained input may affect later steps.

    ``start_at`` resumes at that step index, for example after the language
    relaunch. Earlier steps remain in ``behind`` so Back can still reach them.
    """
    at = max(0, min(start_at, len(steps)))
    behind: list[int] = list(range(at))
    """The steps shown, in order: where Back goes."""
    shown: set[int] = set(behind)
    while at < len(steps):
        step = steps[at]
        if at not in shown and not step.needed():
            at += 1
            continue
        shown.add(at)
        answer = step.ask(bool(behind))
        if answer is Answer.QUIT:
            return False
        if answer is Answer.BACK and behind:
            at = behind.pop()
            continue
        behind.append(at)
        at += 1
    return True
