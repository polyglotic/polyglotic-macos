"""Vertical placement of live caption rows between deliberate viewport changes."""

from collections.abc import Iterator, Mapping
from difflib import SequenceMatcher


def row_tops[K](natural: dict[K, float], previous: Mapping[K, float]) -> dict[K, float]:
    """Fit new rows into gaps left by edits, preserving the order and row pitches.

    A retained row bounds its own top. A new row follows the preceding row
    into any available gap. Work back from the foot so a bound on a lower
    row also makes room above it. Rows sharing a baseline move together.
    """
    if not previous or not natural:
        return natural
    if all(previous.get(k, y) >= y for k, y in natural.items()):
        return natural
    offsets: dict[float, float] = {}
    carry = 0.0
    ordered = sorted(natural, key=natural.__getitem__)
    for key in ordered:
        y = natural[key]
        if key in previous:
            carry = min(0.0, previous[key] - y)
        carry = offsets[y] = min(offsets.get(y, 0.0), carry)
    lift = 0.0
    for y in reversed(offsets):
        lift = offsets[y] = min(lift, offsets[y])
    return {k: y + offsets[y] for k, y in natural.items()}


def run_on_stack[K](
    raw: Mapping[K, float],
    before: Mapping[K, float],
    left: float,
    row_travel: Mapping[K, float],
    stack_travel: float,
) -> float:
    """Stack displacement (px) needed to keep departing run-on rows in rest_rows."""
    kept = raw.keys() & before.keys()
    if not kept:
        return 0.0
    anchor = min(kept, key=before.__getitem__)
    risen = max(0.0, before[anchor] - raw[anchor])
    return left * row_travel.get(anchor, stack_travel) + risen


def moved_characters[K](
    old: str, sources: list[K], new: str, destinations: list[K]
) -> Iterator[tuple[K, K]]:
    """Surviving characters whose row changed, including across a clause split.

    The common prefix and suffix survive as they are; only the middle that
    differs is diffed (review 1720, finding 6: a whole-text diff cost
    0.2-1 ms a correction)."""
    common = min(len(old), len(new))
    if old[:common] == new[:common]:
        blocks = [(0, 0, common)]  # ordinary appends and truncations
    else:
        head = 0
        while old[head] == new[head]:
            head += 1
        tail = 0
        while tail < common - head and old[-1 - tail] == new[-1 - tail]:
            tail += 1
        blocks = [(0, 0, head)]
        blocks += [
            (head + a, head + b, n)
            for a, b, n in SequenceMatcher(
                None,
                old[head : len(old) - tail],
                new[head : len(new) - tail],
                autojunk=False,
            ).get_matching_blocks()
        ]
        blocks.append((len(old) - tail, len(new) - tail, tail))
    for a, b, length in blocks:
        for source, dest in zip(
            sources[a : a + length], destinations[b : b + length], strict=True
        ):
            if source != dest:
                yield source, dest
