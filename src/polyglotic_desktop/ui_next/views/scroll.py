"""Where a surface's lines are scrolled to, measuring only what shows.

A caption window or a transcript follows the newest line - drawn at the
bottom, older ones above it - until the learner scrolls back. Then it
holds the line at its top where it is, as new lines arrive, the window is
resized or the text size changes, until they scroll down to the newest
again and it follows once more.

Lines are measured only as they're walked over: `height` is asked for the
lines that show and the few a scroll steps across, never the whole list
(project 108: a list view re-measuring 1,000 rows on a width change took
26-41 ms). Heights are in pixels, from the widget that lays the lines
out; nothing here knows Qt.
"""

from bisect import bisect_left
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Protocol


class Keyed(Protocol):
    """A line with a key that grows with each new line (the caption
    history's: oldest first, in key order)."""

    @property
    def key(self) -> int: ...


@dataclass(frozen=True, slots=True)
class Anchor:
    """The line held at the top of the view while scrolled back, and where
    its top is: 0, or above the view (negative) when partly scrolled past."""

    key: int
    offset: float


@dataclass(frozen=True, slots=True)
class Placed[L: Keyed]:
    """A line that shows, and where its top is from the top of the view."""

    line: L
    top: float


def scroll_bar_metrics(
    lines: Sequence[Keyed],
    page: int,
    first_key: int | None,
    *,
    reserve_live: bool = False,
) -> tuple[int, int, int]:
    """Maximum, value and page in lines. Following live is the last stop.

    An overflowing caption overlay reserves that stop even if just one
    tall line is clipped. A transcript counts every partly visible line.
    """
    reserved = int(reserve_live)
    maximum = max(reserved, len(lines) - page)
    value = maximum
    if first_key is not None and lines:
        value = min(_index(lines, first_key), maximum - reserved)
    return maximum, value, max(1, page)


def caption_bar_metrics[L: Keyed](
    lines: Sequence[L],
    placed: Sequence[Placed[L]],
    anchor: Anchor | None,
    height: Callable[[L], float],
    view_height: float,
) -> tuple[int, int, int]:
    """Count whole visible captions, allowing half a pixel for rounding."""
    if not lines or not placed:
        return 0, 0, 1
    if (
        anchor is None
        and len(placed) == len(lines)
        and placed[0].top >= -0.5
        and placed[-1].top + height(placed[-1].line) <= view_height + 0.5
    ):
        return 0, 0, len(placed)
    whole = sum(
        1
        for item in placed
        if item.top >= -0.5 and item.top + height(item.line) <= view_height + 0.5
    )
    page = max(1, min(whole or len(placed), len(lines) - 1))
    return scroll_bar_metrics(
        lines, page, anchor.key if anchor is not None else None, reserve_live=True
    )


class Scroll:
    """Following the newest line (`anchor` None), or held at a line."""

    def __init__(self) -> None:
        self.anchor: Anchor | None = None
        self.sticky = False
        """Held until `follow` is asked for: text that shrinks below the
        held line (a caption withdrawn or set again) never lets go of it
        (Steady's cards: a window scrolled back went live by itself)."""

    @property
    def following(self) -> bool:
        return self.anchor is None

    def follow(self) -> None:
        """Back to the newest line, and following it."""
        self.anchor = None

    def placed[L: Keyed](
        self,
        lines: Sequence[L],
        height: Callable[[L], float],
        view_height: float,
        gap: float,
        *,
        align_top: bool = False,
        buffer_above: int = 0,
    ) -> list[Placed[L]]:
        """The lines that show in a view `view_height` tall, top to bottom,
        `gap` apart. Held at a line whose newer lines no longer reach the
        bottom of the view (scrolled down to the newest, or the text
        shrank): following again. With `align_top`, a short list starts at the
        top of the view instead of leaving an empty gap above its first line.
        `buffer_above` keeps that many extra captions wholly above the top edge."""
        if not lines:
            return []
        if self.anchor is not None:
            start = _index(lines, self.anchor.key)
            held = _down(
                lines, start, self.anchor.offset, height, view_height, gap, self.sticky
            )
            if held is not None:
                if not held:
                    return held
                # A held caption can become shorter after it settles or reflows.
                # Keep the reader scrolled back, but clamp the held range so the
                # newest caption cannot leave blank room beneath it.
                bottom = held[-1].top + height(held[-1].line)
                newest_shows = held[-1].line.key == lines[-1].key
                if self.sticky and newest_shows and bottom < view_height - 0.5:
                    held = _up(lines, height, view_height, gap)
                    if align_top:
                        held = _align_top(held)
                    self.anchor = Anchor(held[0].line.key, held[0].top)
                return with_buffer_above(held, lines, height, gap, buffer_above)
            if not self.sticky:
                self.anchor = None
        shown = _up(lines, height, view_height, gap)
        if align_top:
            shown = _align_top(shown)
        return with_buffer_above(shown, lines, height, gap, buffer_above)

    def scroll_by[L: Keyed](
        self,
        dy: float,
        lines: Sequence[L],
        height: Callable[[L], float],
        view_height: float,
        gap: float,
        *,
        origin: Placed[L] | None = None,
        align_top: bool = False,
    ) -> None:
        """Scrolls `dy` pixels: back to older lines if positive, towards the
        newest if negative. Stops at the oldest line's top; reaching the
        newest line's bottom follows again. A painted origin can differ from
        bottom alignment when an oversized caption still shows its original."""
        if origin is None:
            shown = self.placed(lines, height, view_height, gap, align_top=align_top)
            if not shown:
                return
            origin = shown[0]
        index = _index(lines, origin.line.key)
        offset = origin.top + dy
        while offset > 0 and index > 0:  # room above: the line before shows
            index -= 1
            offset -= height(lines[index]) + gap
        offset = min(offset, 0.0)  # the oldest line's top stays at the top
        while index < len(lines) - 1:  # the top line scrolled past: the next
            below = offset + height(lines[index]) + gap
            if below > 0:
                break
            offset, index = below, index + 1
        # Scrolling towards the newest can end a sticky hold. A reflow
        # alone can't put the reader back at live.
        sticky = dy > 0 and self.sticky and not self.following
        self.anchor = Anchor(lines[index].key, offset)
        if _down(lines, index, offset, height, view_height, gap, sticky) is None:
            self.follow()


def _index(lines: Sequence[Keyed], key: int) -> int:
    """The line with `key` - or, if it went (withdrawn, or dropped from the
    front), the next one still kept."""
    return min(bisect_left(lines, key, key=lambda line: line.key), len(lines) - 1)


def _align_top[L: Keyed](placed: list[Placed[L]]) -> list[Placed[L]]:
    """Shift a short list to the top of the viewport so no empty gap sits above it."""
    if not placed or placed[0].top <= 0.0:
        return placed
    shift = placed[0].top
    return [Placed(item.line, item.top - shift) for item in placed]


def _up[L: Keyed](
    lines: Sequence[L], height: Callable[[L], float], view_height: float, gap: float
) -> list[Placed[L]]:
    """Following: the newest line at the bottom, older ones up to the top."""
    shown: list[Placed[L]] = []
    y = view_height
    for line in reversed(lines):
        y -= height(line)
        shown.append(Placed(line, y))
        if y <= 0:
            break
        y -= gap
    shown.reverse()
    return shown


def _down[L: Keyed](
    lines: Sequence[L],
    start: int,
    offset: float,
    height: Callable[[L], float],
    view_height: float,
    gap: float,
    sticky: bool,
) -> list[Placed[L]] | None:
    """Held: the line at `start` with its top at `offset`, newer ones below
    it to the bottom of the view. When the end fits, retain a sticky reading
    position while it still shows text. Otherwise follow the end."""
    shown: list[Placed[L]] = []
    y = offset
    index = start
    while index < len(lines) and y < view_height:
        line = lines[index]
        h = height(line)
        if y + h > 0:  # a line now wholly above the view (it shrank) is skipped
            shown.append(Placed(line, y))
        y += h + gap
        index += 1
    if index == len(lines) and y - gap <= view_height and not (sticky and shown):
        return None
    return shown


def with_buffer_above[L: Keyed](
    placed: list[Placed[L]],
    lines: Sequence[L],
    height: Callable[[L], float],
    gap: float,
    buffer_above: int,
    *,
    offset: float = 0.0,
) -> list[Placed[L]]:
    """Keep up to `buffer_above` extra captions wholly above the viewport (`bottom + offset <= 0`)."""
    if buffer_above <= 0 or not placed or not lines:
        return placed
    first_index = _index(lines, placed[0].line.key)
    if first_index <= 0 or lines[first_index].key != placed[0].line.key:
        return placed
    above = 0
    for item in placed:
        if item.top + height(item.line) + offset <= 0.0:
            above += 1
        else:
            break
    if above >= buffer_above:
        return placed
    extra: list[Placed[L]] = []
    y = placed[0].top
    index = first_index
    while index > 0 and above < buffer_above:
        index -= 1
        line = lines[index]
        h = height(line)
        bottom = y - gap
        y = bottom - h
        extra.append(Placed(line, y))
        if bottom + offset <= 0.0:
            above += 1
    extra.reverse()
    return extra + placed


def extend_run_on[L: Keyed](
    placed: list[Placed[L]],
    lines: Sequence[L],
    height: Callable[[L], float],
    view_height: float,
    gap: float,
    offset: float,
    *,
    buffer_above: int = 0,
) -> list[Placed[L]]:
    """`placed` plus lines beyond it that show at `offset` px, keeping `buffer_above` above the top."""
    if not placed or not lines:
        return list(placed)
    out = list(placed)
    if offset > 0.0:  # drawn lower: older lines show above
        at = _index(lines, out[0].line.key)
        if lines[at].key != out[0].line.key:
            at = 0
        y = out[0].top
        while at > 0 and y + offset > 0.0:
            at -= 1
            y -= height(lines[at]) + gap
            out.insert(0, Placed(lines[at], y))
        return with_buffer_above(out, lines, height, gap, buffer_above, offset=offset)
    at = _index(lines, out[-1].line.key)
    if lines[at].key != out[-1].line.key:
        at = len(lines) - 1
    y = out[-1].top + height(out[-1].line) + gap
    while at < len(lines) - 1 and y + offset < view_height:
        at += 1
        out.append(Placed(lines[at], y))
        y += height(lines[at]) + gap
    return out
