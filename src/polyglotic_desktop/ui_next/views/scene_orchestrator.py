"""A measured page of captions on one vertical tape. Times are monotonic seconds."""

import re
import zlib
from collections import Counter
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
_CHARACTERS = (
    "\u1100-\u11ff\u2e80-\u9fff\ua960-\ua97f\uac00-\ud7ff\uf900-\ufaff\uff66-\uff9f"
)
_TOKEN = re.compile(rf"(?=[^\W_])[{_CHARACTERS}]|[^\W_{_CHARACTERS}]+")


def row_tokens(text: str) -> tuple[int, ...]:
    """Fingerprints of a row's words, each Han, Kana and Hangul character one word."""
    return tuple(zlib.crc32(t.encode()) for t in _TOKEN.findall(text.casefold()))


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
    tokens: tuple[int, ...] = ()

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


def _alike(tokens: tuple[int, ...], words: Counter[int]) -> Counter[int] | None:
    """The shown words making up at least half of `tokens`, if any."""
    matched = Counter(tokens) & words
    return matched if matched and 2 * matched.total() >= len(tokens) else None


@dataclass(eq=False, slots=True)
class _ShownRow:
    y: float
    at: int
    length: int
    words: Counter[int]


class _Carried:
    """What a join's captions showed, so their words stay shown in the joined one.

    A caption's own revision isn't a join: words carried onto a new line or
    part wait for clear space (`movement.a-new-row-waits-then-fades-in`), as
    do words that would have to fall to reach their row.
    """

    def __init__(self, key: int, parents: tuple[PlacedBlock, ...]) -> None:
        self._join = len(parents) > 1 or any(p.key != key for p in parents)
        self._slot = parents[0].key if parents else key
        self._own: dict[RowId, _ShownRow] = {}
        self._sources: tuple[list[_ShownRow], list[_ShownRow]] = ([], [])
        self._hashed = [False, False]
        self._at = [0, 0]
        shown = [0, 0]
        for p in parents if self._join else ():
            for r in p.rows:
                if r.opacity * p.opacity:
                    kind = r.id[0] % 2
                    source = _ShownRow(
                        p.top + r.anchor, shown[kind], r.length, Counter(r.tokens)
                    )
                    self._sources[kind].append(source)
                    if p.key == self._slot:
                        self._own[r.id] = source
                    self._hashed[kind] |= bool(r.tokens)
                    shown[kind] += r.length

    def shown(self, row: Row, retained: bool, rest: float) -> float | None:
        """How far below `rest` the row stays where it was shown, None if it waits.

        A retained row keeps its place, taking its row's words with it unless
        the join put another caption's words there. Any other row needs shown
        words no higher than where it comes to rest.
        """
        kind = row.id[0] % 2
        sources = self._sources[kind]
        at = self._at[kind]
        self._at[kind] += row.length
        if retained:
            words = Counter(row.tokens)
            own = self._own.get(row.id)
            if own and (not own.words or _alike(row.tokens, own.words)):
                sources.remove(own)
                words -= own.words
            for source in sources:
                taken = words & source.words
                source.words -= taken
                words -= taken
            return 0.0
        if not self._join:
            return None
        if not (row.tokens and self._hashed[kind]):
            here = next((s for s in sources if s.at <= at < s.at + s.length), None)
            return max(0.0, here.y - rest) if here and here.y > rest - 1e-6 else None
        above = [s for s in sources if s.y > rest - 1e-6]
        matched = _alike(row.tokens, sum((s.words for s in above), Counter()))
        if not matched:
            return None
        y = inf
        for source in above:
            taken = matched & source.words
            if taken:
                source.words -= taken
                matched -= taken
                y = min(y, source.y)
        return max(0.0, y - rest)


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
        camera = self._camera.clone()
        pushes = self._pushes
        hurry = self._hurry_at
        deadline = self._deadline
        if not pushes:
            if hurry < inf and hurry <= now:
                camera.to(hurry)
                late = hurry + camera.px / GLIDE_FASTEST.value > deadline
                if late or self._clear:
                    camera.hurry(hurry, finish_by=deadline if late else None)
            camera.to(now)
            return camera
        held = sum(px for _, px in pushes)
        camera.px -= held
        at = inf
        for at, px in (*pushes, (inf, 0.0)):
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
    ) -> tuple[dict[int, PlacedBlock], dict[int, tuple[PlacedBlock, ...]]]:
        """Read every predecessor from the same frame, including overlapping joins."""
        old = {b.key: i for i, b in enumerate(self.blocks)}
        frame = () if initial else self.snapshot(now).blocks
        replaced = {key for b in incoming for key in b.replaces}
        result = []
        slots = {}
        previous = {}
        parent_indices: dict[int, list[int]] = {}
        for b in incoming:
            if b.key in replaced and not b.replaces:
                continue
            keys = b.replaces if b.key in replaced else (*b.replaces, b.key)
            parents = sorted({old[k] for k in keys if k in old})
            if parents:
                slot = slots[b.key] = parents[0]
                if frame:
                    previous[b.key] = frame[slot]
                    parent_indices[b.key] = parents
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
        retained_slots = [slots[b.key] for b in retained]
        parent_frames = {
            key: tuple(
                frame[i]
                for i in indices
                if i < next((s for s in retained_slots if s > slots[key]), len(frame))
            )
            for key, indices in parent_indices.items()
        }
        ordered = iter(retained)
        self.blocks = tuple(next(ordered) if b.key in slots else b for b in result)
        return previous, parent_frames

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
        previous, parent_frames = self._merge(event.blocks, now, event.initial)
        camera = self.motion(now)
        self._positions(event, previous)
        new = {
            b.key for b in self.blocks if b.key not in prior and b.key not in previous
        }
        schedule = {}
        start = now
        for b in self.blocks:
            if b.key in new:
                self._sequence += 1
                schedule[b.key] = Reveal(
                    self._sequence, now, start, start + COVER_FADE_SEC
                )
                start += _FRAME
            elif b.key in prior and prior[b.key].provisional and not b.provisional:
                # Already shown, so finishing it never waits behind an arrival.
                self._sequence += 1
                schedule[b.key] = Reveal(self._sequence, now, now, now)
            else:
                schedule[b.key] = (
                    self.arrivals.get(b.key) or self.arrivals[previous[b.key].key]
                )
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
        waiting = self._prepare_slots(event, previous, new, parent_frames)
        self._schedule(waiting, now, event.bottom)

    def _prepare_slots(
        self,
        event: Layout,
        previous: dict[int, PlacedBlock],
        new: set[int],
        parent_frames: dict[int, tuple[PlacedBlock, ...]],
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
            carried = _Carried(b.key, parent_frames.get(b.key, ()))
            for i, row in enumerate(b.rows):
                key = b.key, row.id
                rest = self.tops[b.key] + row.anchor
                delta = carried.shown(row, key in retained, rest)
                if delta is not None:
                    if key in retained:
                        delta = max(0.0, retained[key] - rest)
                        rise = max(rise, delta)
                    else:
                        # Held where its words were shown, it only ever rises.
                        self._clear.pop(key, None)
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
        if not self._distance or not waiting:
            self._deadline = self._hurry_at = inf
        overloaded = self._distance > GLIDE_FASTEST.value * LIVE_ROW_CLEAR_SEC.value
        if not waiting or not overloaded:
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
        tops = self.tops
        arrivals = self.arrivals
        reveals = self.reveals
        inserts = self._inserts
        trailing = self._trailing
        move_rows = bool(left and (inserts or gap))
        for b in reversed(self.blocks):
            b_key = b.key
            top = tops[b_key]
            y = top + offset
            rows = b.rows
            reveal = arrivals[b_key]
            opacity = reveal.opacity(now)
            if move_rows:
                if rows:
                    row0 = rows[0]
                    key0 = (b_key, row0.id)
                    shift0 = (
                        left
                        if key0 in trailing
                        else min(offset, inserts.get(key0, inf))
                    )
                    y = (top + row0.top + shift0) - row0.top
                    moved_rows: list[Row] = []
                    for r in rows:
                        key = (b_key, r.id)
                        shift = (
                            left
                            if key in trailing
                            else min(offset, inserts.get(key, inf))
                        )
                        new_top = (top + r.top + shift) - y
                        if reveals and (fade := reveals.get(key)) is not None:
                            new_opacity = fade.row_opacity(now, opacity)
                        else:
                            new_opacity = r.opacity
                        if new_top != r.top or new_opacity != r.opacity:
                            moved_rows.append(
                                Row(
                                    r.id,
                                    new_top,
                                    r.baseline,
                                    r.length,
                                    r.start,
                                    new_opacity,
                                    r.tokens,
                                )
                            )
                        else:
                            moved_rows.append(r)
                    rows = tuple(moved_rows)
            elif reveals:
                # The painter also applies block opacity. Take the weaker fade once.
                changed = False
                next_rows: list[Row] = []
                for r in rows:
                    fade = reveals.get((b_key, r.id))
                    new_opacity = (
                        fade.row_opacity(now, opacity)
                        if fade is not None
                        else r.opacity
                    )
                    if new_opacity != r.opacity:
                        changed = True
                        next_rows.append(
                            Row(
                                r.id,
                                r.top,
                                r.baseline,
                                r.length,
                                r.start,
                                new_opacity,
                                r.tokens,
                            )
                        )
                    else:
                        next_rows.append(r)
                if changed:
                    rows = tuple(next_rows)
            # Newly reserved rows occupy their slot as the camera clears it.
            y = min(y, bottom)
            height = min(b.height, bottom - y)
            if y + height > bottom:
                height = nextafter(height, 0.0)
            phase = "fading" if opacity < 1 else "visible"
            if now < reveal.start:
                phase = "waiting"
            placed.append(
                PlacedBlock(b_key, y, height, b.audio_spans, opacity, phase, rows)
            )
            bottom = y
            if playhead_ms is not None and any(
                s.start_ms <= playhead_ms < s.end_ms for s in b.audio_spans
            ):
                active = b_key
        for mapping in (arrivals, reveals):
            for rev in mapping.values():
                if now < rev.end:
                    due = rev.start if now < rev.start else min(now + _FRAME, rev.end)
                    wake = min(wake, due) if wake is not None else due
        return RenderScene(tuple(reversed(placed)), left, wake, active)
