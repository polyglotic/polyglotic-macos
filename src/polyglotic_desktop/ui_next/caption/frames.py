"""Frame progress and the next wake-up for a live caption canvas."""

from __future__ import annotations

import math
from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING

from PySide6.QtGui import QColor

from polyglotic_desktop.core.listening.display import LIVE_TRAIL, RowKind, WordLinks
from polyglotic_desktop.core.listening.established import CORRECTION_SEC
from polyglotic_desktop.ui_next.caption.appearance import CORRECTION
from polyglotic_desktop.ui_next.caption.canvas import Canvas, shown_links
from polyglotic_desktop.ui_next.views.caption_window import CaptionLook
from polyglotic_desktop.ui_next.views.captions import Line
from polyglotic_desktop.ui_next.views.card_window_defaults import (
    LINK_FADE_SEC,
    SCROLL_BAR_FADE_SEC,
    SCROLL_BAR_IDLE_SEC,
)
from polyglotic_desktop.ui_next.views.contrast import readable_on
from polyglotic_desktop.ui_next.views.lab import changes_at, newness

if TYPE_CHECKING:
    from PySide6.QtCore import QTimer

FADE_SEC = 0.375


@dataclass
class Deadline:
    """The earliest future event on the window's monotonic clock."""

    now: float
    at: float | None = None

    def include(self, at: float | None) -> None:
        if at is not None and at > self.now and (self.at is None or at < self.at):
            self.at = at

    def delay_ms(self) -> int | None:
        if self.at is None:
            return None
        return max(1, math.ceil((self.at - self.now) * 1000))


class FrameSchedule:
    """Keep window time separate from the steppable clock used for caption ink."""

    def __init__(
        self, canvas: Canvas, now: float, reduced_motion: Callable[[], bool]
    ) -> None:
        self.canvas = canvas
        self._reduced_motion = reduced_motion
        self._last_tick = now
        self.bar_idle_until: float | None = None
        self.bar_fade_start: float | None = None
        self._corrections: dict[int, tuple[object, float]] = {}
        """Lines showing a quiet correction (decision 0228): what it
        recolours and since when (`clock`)."""
        self._corrected = False
        """A correction showed at the last frame: the next paints it gone."""
        self._arrived: dict[int, float | None] | None = None
        """When each caption in view arrived as text (`clock`), by its key -
        a preview line from when it became its finished caption; None for
        the ones it opened with. How new each is (the Lab's New for)."""
        self._newness_drawn: tuple[tuple[int, float], ...] = ()
        self._link_fades: dict[tuple[int, int, int], float] = {}
        """First fully-visible time for each link in the retained captions."""
        self._link_fades_pending: set[tuple[int, int, int]] = set()
        """Links needing another frame, including their exact finished frame."""

    def wake(self, tick: QTimer, wake: QTimer, now: float) -> None:
        if not tick.isActive():
            wake.stop()
            self._last_tick = now
            tick.start()

    def opacity(self, now: float, alpha: float, target: float) -> float:
        dt = min(0.1, max(0.0, now - self._last_tick))
        self._last_tick = now
        step = dt / FADE_SEC
        if abs(target - alpha) <= max(step, 0.001):
            return target
        return alpha + step if target > alpha else alpha - step

    def cancel_bar_fade(self) -> None:
        self.bar_idle_until = self.bar_fade_start = None

    def bar_idle_ms(self, now: float) -> int:
        idle = SCROLL_BAR_IDLE_SEC.value
        self.bar_fade_start = None
        self.bar_idle_until = now + idle
        return max(1, round(idle * 1000))

    def start_bar_fade(self, now: float) -> bool:
        self.bar_idle_until = None
        if self._reduced_motion() or SCROLL_BAR_FADE_SEC.value <= 0.0:
            return False
        self.bar_fade_start = now
        return True

    def step_bar_fade(self, now: float) -> float | None:
        """None while idle, zero when the overlay should be hidden."""
        idle = self.bar_idle_until
        if idle is not None and now >= idle and not self.start_bar_fade(idle):
            return 0.0
        if self.bar_fade_start is None:
            return None
        fade = SCROLL_BAR_FADE_SEC.value
        elapsed = max(0.0, now - self.bar_fade_start)
        alpha = 1.0 - elapsed / fade if fade > 0.0 else 0.0
        return alpha if alpha > 0.001 else 0.0

    def retain_links(self, lines: Sequence[Line]) -> None:
        if self._link_fades:
            retained = {line.key for line in lines}
            self._link_fades = {
                key: since
                for key, since in self._link_fades.items()
                if key[0] in retained
            }
            self._link_fades_pending.intersection_update(self._link_fades)

    def clear_retired(self, retired: Collection[int]) -> None:
        """Drop arrival age and quiet-correction state for retired keys."""
        if not retired:
            return
        for key in retired:
            if self._arrived is not None:
                self._arrived.pop(key, None)
            self._corrections.pop(key, None)

    def note_corrections(self, now: float) -> None:
        """The lines whose words a quiet correction recolours, and since
        when: from when their caption's update came, once each."""
        if not self._corrections and not self.canvas.view.has_corrected:
            return
        noted: dict[int, tuple[object, float]] = {}
        for line in self.canvas.view.lines:
            what = tuple(
                (row.text, row.corrected) for row in line.rows if row.corrected
            )
            if not what:
                continue
            before = self._corrections.get(line.key)
            noted[line.key] = (
                before if before is not None and before[0] == what else (what, now)
            )
        self._corrections = noted

    def correction_colour(
        self, key: int, now: float, row: QColor, background: str
    ) -> QColor | None:
        """The colour line `key`'s corrected words are drawn in `now` - None
        once its moment is over (or it has none): `CORRECTION` held for the
        first half of `CORRECTION_SEC`, then eased into the `row`'s own."""
        found = self._corrections.get(key)
        if found is None:
            return None
        age = now - found[1]
        if not 0.0 <= age < CORRECTION_SEC:
            return None
        warm = QColor(readable_on(CORRECTION, background))
        share = min(1.0, max(0.0, 2.0 * (1.0 - age / CORRECTION_SEC)))
        return QColor.fromRgbF(
            row.redF() + (warm.redF() - row.redF()) * share,
            row.greenF() + (warm.greenF() - row.greenF()) * share,
            row.blueF() + (warm.blueF() - row.blueF()) * share,
            row.alphaF(),
        )

    def _correcting(self, now: float) -> bool:
        """Whether a quiet correction shows now."""
        return any(
            0.0 <= now - since < CORRECTION_SEC
            for _, since in self._corrections.values()
        )

    def age_of(self, key: int, now: float) -> float | None:
        """How long ago (`clock`) caption `key` arrived as text - None for
        one the window opened with, or not shown."""
        arrived = (self._arrived or {}).get(key)
        return None if arrived is None else now - arrived

    def note_text(self, now: float) -> None:
        """When each caption in view arrived as text: a preview line when
        its finished caption came."""
        keys = [line.key for line in self.canvas.view.lines if not line.provisional]
        known = self._arrived
        if known is None:
            self._arrived = dict.fromkeys(keys)
            return
        self._arrived = {key: known.get(key, now) for key in keys}

    def _newness(self, now: float) -> tuple[bool, float | None]:
        """Whether a caption is fading back now (a frame each tick), and in
        how many seconds one next steps back or starts to (`NEW_FOR_SEC`);
        a repaint when what's new changed since the last."""
        if self._arrived is None:
            return False, None
        state, fading, due = [], False, None
        for key, arrived in self._arrived.items():
            if arrived is None:
                continue
            age = now - arrived
            new = newness(age)
            if new > 0.0:
                state.append((key, round(new, 3)))
            fading = fading or 0.0 < new < 1.0
            soon = changes_at(age)
            if soon is not None:
                due = soon if due is None else min(due, soon)
        drawn = tuple(state)
        if drawn != self._newness_drawn:
            # only the lines whose newness changed: a fade is a frame each
            # tick, and the whole window each tick cost every paint while
            # captions arrived
            before, after = dict(self._newness_drawn), dict(drawn)
            self._newness_drawn = drawn
            for key in sorted(set(before) | set(after)):
                if before.get(key) == after.get(key):
                    continue
                area = self.canvas._layout.line_area(key)
                if area is None:  # not drawn where it was: all of it, to be sure
                    self.canvas.update()
                    break
                self.canvas.update(area)
        return fading, due

    def link_fades(
        self,
        line: Line,
        look: CaptionLook,
        now: float,
        wake: Callable[[], None],
    ) -> dict[tuple[int, int], float] | None:
        """Progress for links whose two complete words have reached the view."""
        if shown_links(look) not in (WordLinks.COLOURS, WordLinks.ARROWS):
            return None
        duration = float(LINK_FADE_SEC.value)
        instant = duration <= 0.0 or self._reduced_motion()
        ends: dict[tuple[int, int], set[RowKind]] = {}
        for row in line.rows:
            visible = len(row.text.removesuffix(LIVE_TRAIL))
            for linked in row.links:
                if linked.end <= visible:
                    ends.setdefault((row.clause, linked.link), set()).add(row.kind)
        result: dict[tuple[int, int], float] = {}
        started = False
        for identity, kinds in ends.items():
            if kinds != {RowKind.ORIGINAL, RowKind.TRANSLATION}:
                continue
            key = (line.key, *identity)
            since = self._link_fades.get(key)
            if since is None:
                since = now - duration if instant else now
                self._link_fades[key] = since
                if not instant:
                    self._link_fades_pending.add(key)
                started = not instant
            result[identity] = (
                1.0 if instant else min(1.0, max(0.0, (now - since) / duration))
            )
        if started:
            wake()
        return result or None

    def _step_links(self, now: float) -> bool:
        duration = float(LINK_FADE_SEC.value)
        if not self._link_fades_pending or duration <= 0.0 or self._reduced_motion():
            return False
        active: dict[int, set[tuple[int, int]]] = {}
        for identity in self._link_fades_pending.copy():
            key, clause, link = identity
            active.setdefault(key, set()).add((clause, link))
            if now - self._link_fades[identity] >= duration:
                self._link_fades_pending.remove(identity)
        for key, links in active.items():
            dirty_area = self.canvas._layout.link_area(key, links)
            if dirty_area is not None:
                self.canvas.update(dirty_area)
        return bool(self._link_fades_pending)

    def tick(self, now: float, deadline: Deadline) -> bool:
        """Request the final paint of each fade before allowing the timer to sleep."""
        moving = self._step_links(now)
        moving = self.canvas.update_arrival_frame() or moving
        correcting = self._correcting(now)  # a quiet correction
        if correcting or self._corrected:  # and one frame more, drawn as usual
            self.canvas.update()
        self._corrected = correcting
        moving = moving or correcting
        fading, new_due = self._newness(now)  # the Lab's New for
        if new_due is not None:
            # Wake just past the boundary so the first changed frame is painted.
            deadline.include(deadline.now + new_due + 0.001)
        return moving or fading
