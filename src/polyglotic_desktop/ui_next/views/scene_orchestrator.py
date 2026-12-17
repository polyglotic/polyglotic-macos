"""A measured page of captions on one vertical tape. Times are monotonic seconds."""

from copy import copy
from dataclasses import dataclass, replace
from math import inf, nextafter

from polyglotic_desktop.ui_next.views.arrivals import (
    FRAME_MS,
    LIVE_ROW_CLEAR_SEC,
    ROW_RELEASE_GAP_SEC,
    WRAP_WAIT_MOST_SEC,
    ease_out,
)
from polyglotic_desktop.ui_next.views.cards import GLIDE_FASTEST, Glide

type RowId = tuple[int, int]
type RowKey = tuple[int, RowId]

COVER_FADE_SEC = 0.3
"""Seconds (0.1-1) to reveal a row once clear, short enough to keep up with speech."""
_FRAME = FRAME_MS / 1000


@dataclass(frozen=True, slots=True)
class AudioSpan:
    track_id: str
    start_ms: int
    end_ms: int


@dataclass(frozen=True, slots=True)
class Row:
    id: RowId
    top: float
    baseline: float = 0.0
    length: int = 0
    start: int = 0
    opacity: float = 1.0

    @property
    def anchor(self) -> float:
        return self.top + self.baseline


@dataclass(frozen=True, slots=True)
class Block:
    key: int
    height: float
    rows: tuple[Row, ...] = ()
    replaces: tuple[int, ...] = ()
    audio_spans: tuple[AudioSpan, ...] = ()
    provisional: bool = False


@dataclass(frozen=True, slots=True)
class Layout:
    """Complete measured slice in history order. The bottom may be outside the view."""

    blocks: tuple[Block, ...]
    viewport: float
    bottom: float
    gap: float = 0.0
    entry_gap: float = 0.0
    sliding: bool = True
    paired: bool = False
    initial: bool = False


@dataclass(frozen=True, slots=True)
class Reveal:
    arrival_seq: int
    arrived: float
    start: float
    end: float

    def opacity(self, now: float) -> float:
        if now >= self.end:
            return 1.0
        if now < self.start:
            return 0.0
        return ease_out((now - self.start) / (self.end - self.start))

    def row_opacity(self, now: float, block: float) -> float:
        if now < self.start:
            return 0.0
        return min(1.0, self.opacity(now + _FRAME) / (block or 1.0))


@dataclass(frozen=True, slots=True)
class PlacedBlock:
    key: int
    top: float
    height: float
    audio_spans: tuple[AudioSpan, ...]
    opacity: float
    phase: str
    rows: tuple[Row, ...]

    @property
    def bottom(self) -> float:
        return self.top + self.height


@dataclass(frozen=True, slots=True)
class RenderScene:
    blocks: tuple[PlacedBlock, ...]
    camera_y: float
    next_frame_at: float | None
    active_key: int | None


def run_on_stack(raw: dict[int, float], before: dict[int, float], left: float) -> float:
    """Include the departing captions until the first retained slot clears them."""
    for key, top in raw.items():
        if key in before:
            return left + max(0.0, before[key] - top)
    return 0.0


def _union(spans: tuple[AudioSpan, ...]) -> tuple[AudioSpan, ...]:
    tracks: dict[str, AudioSpan] = {}
    for span in spans:
        old = tracks.get(span.track_id, span)
        tracks[span.track_id] = AudioSpan(
            span.track_id,
            min(old.start_ms, span.start_ms),
            max(old.end_ms, span.end_ms),
        )
    return tuple(tracks.values())


class SceneOrchestrator:
    """Only events change the tape. Even a skipped frame consumes no animation time."""

    def __init__(self) -> None:
        self.blocks: tuple[Block, ...] = ()
        self.tops: dict[int, float] = {}
        self.reveals: dict[RowKey, Reveal] = {}
        self.arrivals: dict[int, Reveal] = {}
        self.bursts = 0
        self._burst_at = -inf
        self._sequence = 0
        self._camera = Glide()
        self._hurry_at = inf
        self._deadline = inf
        self._spacer = 0.0
        self._distance = 0.0
        self._batch_at = -inf
        self._batch: dict[int, float] = {}
        self._batch_room = 0.0
        self._pushes: list[tuple[float, float]] = []
        self._trailing: set[RowKey] = set()
        self._inserts: dict[RowKey, float] = {}
        self._clear: dict[RowKey, float] = {}

    def motion(self, now: float) -> Glide:
        """Evaluate the spring from its last input, including a possible deadline."""
        camera = copy(self._camera)
        held = sum(px for _, px in self._pushes)
        camera.px -= held
        hurry = self._hurry_at
        deadline = self._deadline
        for at, px in (*self._pushes, (inf, 0.0)):
            if hurry < at and hurry <= now:
                camera.to(hurry)
                late = hurry + camera.px / GLIDE_FASTEST.value > deadline
                if late or self._clear:
                    camera.hurry(hurry, finish_by=deadline if late else None)
            if at > now:
                break
            camera.push(at, px, rounding_speed=(1 / 64) / _FRAME)
            if at > hurry:
                deadline = max(deadline, at + WRAP_WAIT_MOST_SEC.value)
                hurry = at
            held -= px
        camera.to(now)
        if at != inf:
            camera.px += max(0.0, held)
        return camera

    def advance(self, now: float) -> Glide:
        self._camera = self.motion(now)
        for at, _ in self._pushes:
            if self._hurry_at < at <= now:
                self._deadline = max(self._deadline, at + WRAP_WAIT_MOST_SEC.value)
        self._pushes = [(at, px) for at, px in self._pushes if at > now]
        self._hurry_at = max(now, self._hurry_at)
        return self._camera

    def stop(self) -> None:
        self._camera.stop()
        self._pushes.clear()
        self._hurry_at = self._deadline = inf
        self.reveals.clear()
        self.arrivals = {
            key: replace(r, start=-inf, end=-inf) for key, r in self.arrivals.items()
        }

    def _settle_burst(self, now: float) -> None:
        self.bursts += int(not 0 <= now - self._burst_at < _FRAME)
        self._burst_at = now
        self.stop()

    def _merge(
        self, incoming: tuple[Block, ...], now: float, initial: bool
    ) -> dict[int, PlacedBlock]:
        """Read every predecessor from the same frame, including overlapping joins."""
        old = {b.key: i for i, b in enumerate(self.blocks)}
        frame = () if initial else self.snapshot(now).blocks
        replaced = {key for b in incoming for key in b.replaces}
        result = []
        slots = {}
        previous = {}
        for b in incoming:
            if b.key in replaced and not b.replaces:
                continue
            keys = b.replaces if b.key in replaced else (*b.replaces, b.key)
            parents = [old[k] for k in keys if k in old]
            if parents:
                slot = slots[b.key] = min(parents)
                if frame:
                    previous[b.key] = frame[slot]
            # A layout-only update carries no new timing.
            sources = b.replaces if b.replaces or b.audio_spans else keys
            spans = tuple(
                s for k in sources if k in old for s in self.blocks[old[k]].audio_spans
            )
            if spans or b.audio_spans:
                b = replace(b, audio_spans=_union(spans + b.audio_spans))
            result.append(b)
        # New slots come from history. Retained slots keep their relative order.
        retained = sorted(
            (b for b in result if b.key in slots), key=lambda b: slots[b.key]
        )
        ordered = iter(retained)
        self.blocks = tuple(next(ordered) if b.key in slots else b for b in result)
        return previous

    def _positions(self, layout: Layout, previous: dict[int, PlacedBlock]) -> None:
        """A shrink leaves the old slot available. Later growth uses it first."""
        bottom = layout.bottom
        self.tops = {}
        self._clear.clear()
        for block in reversed(self.blocks):
            y = bottom - block.height
            old = previous.get(block.key)
            if old:
                first = block.rows[0].anchor if block.rows else 0.0
                was = old.rows[0].anchor if old.rows else 0.0
                y = min(y, old.top + was - first)
                prior = {r.id: r for r in old.rows if r.opacity}
                for row in block.rows:
                    same = prior.get(row.id)
                    if same:
                        y = min(y, old.top + same.anchor - row.anchor)
                    else:
                        side, wrap = row.id
                        above = prior.get((side, wrap - 1) if wrap else (side - 2, 0))
                        if above and (
                            row.start < above.start + above.length
                            if wrap
                            else any(
                                r.id == above.id and r.length < above.length
                                for r in block.rows
                            )
                        ):
                            y = min(y, old.top + above.anchor - row.anchor)
                            self._clear[block.key, row.id] = 0.0
            self.tops[block.key] = y
            bottom = y - layout.gap

    def apply(self, event: Layout, now: float) -> None:
        if not self._batch or not 0 <= now - self._batch_at < _FRAME:
            self._batch_at = now
            self._batch.clear()
            # Keep the caption being read alongside a simultaneous batch.
            self._batch_room = event.viewport
            if self.blocks:
                self._batch_room -= self.blocks[-1].height + event.gap
        prior = {b.key: b for b in self.blocks}
        previous = self._merge(event.blocks, now, event.initial)
        camera = self.motion(now)
        self._positions(event, previous)
        new = {b.key for b in self.blocks if b.key not in prior}
        schedule = {}
        start = now
        for b in self.blocks:
            if b.key in new or (prior[b.key].provisional and not b.provisional):
                self._sequence += 1
                end = start + COVER_FADE_SEC if b.key in new else start
                schedule[b.key] = Reveal(self._sequence, now, start, end)
                if b.key in new:
                    start += _FRAME
            else:
                schedule[b.key] = self.arrivals[b.key]
                start = max(start, schedule[b.key].start + _FRAME)
        self.arrivals = schedule
        if event.initial or not event.sliding or not self.blocks:
            self._batch.clear()
            self._burst_at = -inf
            self.stop()
            return
        for b in self.blocks:
            if b.key in new and b.key not in previous:
                self._batch[b.key] = b.height + event.gap
        full = sum(self._batch.values()) - event.gap > self._batch_room
        if (len(self._batch) > 1 and full) or 0 <= now - self._burst_at < _FRAME:
            self._settle_burst(now)
            return
        self._camera = camera
        if not camera.px:
            self._deadline = self._hurry_at = inf
        self._camera.px -= sum(px for at, px in self._pushes if at > now)
        self._pushes.clear()
        self._hurry_at = max(now, self._hurry_at)
        waiting = self._prepare_slots(event, previous, new)
        self._schedule(waiting, now, event.bottom)

    def _prepare_slots(
        self,
        event: Layout,
        previous: dict[int, PlacedBlock],
        new: set[int],
    ) -> dict[RowKey, float]:
        """Pin retained rows below insertions. Only trailing rows enter from the foot."""
        retained = {
            (key, r.id): b.top + r.anchor
            for key, b in previous.items()
            for r in b.rows
            if r.opacity * b.opacity
        }
        first = self.blocks[0]
        rise = 0.0
        if new and (not previous or (first.rows and not retained)):
            first_top = first.rows[0].top if first.rows else 0
            rise = event.bottom - self.tops[first.key] - first_top
        inserts = {}
        waiting: dict[RowKey, float] = {}
        tail: dict[RowKey, float] = {}
        for b in self.blocks:
            if b.key in previous and (not b.rows or not retained):
                rise = max(rise, previous[b.key].top - self.tops[b.key])
            for i, row in enumerate(b.rows):
                key = b.key, row.id
                if key in retained:
                    delta = max(0.0, retained[key] - self.tops[b.key] - row.anchor)
                    rise = max(rise, delta)
                    inserts[key] = delta
                    if tail:
                        foot = next(reversed(tail.values()))
                        for pending, end in tail.items():
                            # Original wraps above their translation fade at rest.
                            grouped = pending[0] == b.key and pending[1][0] % 2 == 0
                            limit = 0.0 if grouped else delta + foot - end
                            self._clear.setdefault(pending, limit)
                    tail.clear()
                else:
                    waiting[key] = self.tops[b.key] + row.top
                    end = b.rows[i + 1].top if i + 1 < len(b.rows) else b.height
                    tail[key] = self.tops[b.key] + end
        self._trailing = set(tail)
        leading = next(iter(tail), None)
        self._spacer = 0.0
        if leading and not leading[1][1] and leading not in self.reveals:
            self._spacer = event.entry_gap if rise or leading[0] in new else 0.0
        self._distance = rise + self._spacer
        self._inserts = {k: d for k, d in inserts.items() if d < rise - 1e-8}
        return waiting

    def _schedule(
        self, waiting: dict[RowKey, float], now: float, bottom: float
    ) -> None:
        """The offset includes unreleased tape. Feed only released distances to Glide."""
        prior = self.reveals
        self.reveals = {
            k: r
            for k, r in prior.items()
            if k not in waiting and r.start <= now < r.end and k[0] in self.tops
        }
        camera = self._camera
        if not self._distance:
            self._deadline = self._hurry_at = inf
        overloaded = self._distance > GLIDE_FASTEST.value * LIVE_ROW_CLEAR_SEC.value
        if not overloaded and (waiting or now < self._hurry_at):
            camera.hurry(now, on=False)
        oldest = min((prior[k].arrived for k in waiting if k in prior), default=now)
        gap = min(
            ROW_RELEASE_GAP_SEC.value,
            WRAP_WAIT_MOST_SEC.value / max(1, len(waiting) - 1),
        )
        last = max((r.start for r in self.reveals.values()), default=-inf)
        start = max(now, last + gap)
        remaining = self._distance
        available = remaining
        if self._clear:
            available = min(self._inserts.values(), default=remaining)
        deferred = {}
        for i, key in enumerate(reversed(waiting), 1):
            if key in self._clear or (i == len(waiting) and start <= now):
                break
            px = min(available, max(0.0, bottom - waiting[key]))
            available -= px
            deferred[key] = px
            remaining -= px
            bottom = waiting[key]
        if abs(remaining - camera.px) > 1e-8:
            if remaining:
                camera.push(now, remaining - camera.px, rounding_speed=1 / 64 / _FRAME)
            else:
                camera.stop()
        if waiting and self._distance:
            last_push = now if self._clear else start + (len(waiting) - 1) * gap
            self._hurry_at = (
                now if overloaded else max(last_push, oldest + WRAP_WAIT_MOST_SEC.value)
            )
            self._deadline = max(
                self._hurry_at + WRAP_WAIT_MOST_SEC.value,
                min(self._deadline, oldest + LIVE_ROW_CLEAR_SEC.value - _FRAME),
            )
        for key in waiting:
            if key in self._clear and remaining:
                # Deferred pushes still count toward the offset of the moving rows.
                limit = max(0.0, self._clear[key] - (self._distance - remaining))
                lo = start
                clear = start if self.motion(start).px <= limit else self._deadline
                while clear - lo > _FRAME / 2:
                    mid = (lo + clear) / 2
                    if self.motion(mid).px > limit:
                        lo = mid
                    else:
                        clear = mid
                start = max(start, clear)
            if key in deferred:
                self._pushes.append((start, deferred[key]))
            seq = self.arrivals[key[0]].arrival_seq
            arrived = prior[key].arrived if key in prior else now
            if not self._distance and len(waiting) == 1 and key not in prior:
                continue
            self.reveals[key] = Reveal(seq, arrived, start, start + COVER_FADE_SEC)
            start += gap
        camera.px = self._distance

    def snapshot(self, now: float, playhead_ms: int | None = None) -> RenderScene:
        left = self.motion(now).px
        gap = self._spacer * left / self._distance if self._distance else 0.0
        offset = left - gap
        active = None
        placed = []
        bottom = inf
        wake = now + _FRAME if left else None
        for b in reversed(self.blocks):
            top = self.tops[b.key]
            y = top + offset
            rows = b.rows
            if left and (self._inserts or gap):
                moved = []
                for row in rows:
                    key = b.key, row.id
                    shift = min(offset, self._inserts.get(key, inf))
                    if key in self._trailing:
                        shift = left
                    moved.append(replace(row, top=top + row.top + shift))
                if moved:
                    y = moved[0].top - rows[0].top
                    rows = tuple(replace(r, top=r.top - y) for r in moved)
            reveal = self.arrivals[b.key]
            opacity = reveal.opacity(now)
            if self.reveals:
                # The painter also applies block opacity. Take the weaker fade once.
                rows = tuple(
                    replace(r, opacity=fade.row_opacity(now, opacity))
                    if (fade := self.reveals.get((b.key, r.id)))
                    else r
                    for r in rows
                )
            # Newly reserved rows occupy their slot as the camera clears it.
            y = min(y, bottom)
            height = min(b.height, bottom - y)
            if y + height > bottom:
                height = nextafter(height, 0.0)
            phase = "fading" if opacity < 1 else "visible"
            if now < reveal.start:
                phase = "waiting"
            placed.append(
                PlacedBlock(b.key, y, height, b.audio_spans, opacity, phase, rows)
            )
            bottom = y
            if playhead_ms is not None and any(
                s.start_ms <= playhead_ms < s.end_ms for s in b.audio_spans
            ):
                active = b.key
        for r in (*self.arrivals.values(), *self.reveals.values()):
            if now < r.end:
                due = r.start if now < r.start else min(now + _FRAME, r.end)
                wake = min(wake, due) if wake is not None else due
        return RenderScene(tuple(reversed(placed)), left, wake, active)
