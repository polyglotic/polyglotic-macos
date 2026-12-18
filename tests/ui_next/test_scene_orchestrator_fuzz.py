"""Seeded random caption streams through the caption history, the lines a
window shows and the scene that places them, with no window or Qt.

Each stream mixes two speakers' arrivals, growing and shrinking live text,
late translations, finishing, joins (adjacent, across the other speaker and
from above the view), clauses that split and merge, withdrawals, bursts,
resizes and uneven frame gaps. After every update and every frame the scene
must keep its captions in order without overlap, never fade text that was
already fully shown, keep a finite camera offset that is never negative, and
come to rest within `SETTLE_MOST_SEC` once the updates stop.

Rows are measured by a fixed number of characters a line: what the scene is
given has the shape a canvas gives it, without fonts.
"""

import math
import random
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from unittest.mock import patch

import pytest
from tests.budget_judge import Sampled, within

from polyglotic_desktop.core.listening.captions import (
    CaptionKind,
    CaptionUpdate,
    Clause,
    Language,
)
from polyglotic_desktop.core.listening.display import DisplayOptions, RowKind
from polyglotic_desktop.core.listening.sources import SourceId
from polyglotic_desktop.core.listening.timing import CaptionId
from polyglotic_desktop.perf.budgets import Budget
from polyglotic_desktop.ui_next.views import scene_orchestrator
from polyglotic_desktop.ui_next.views.captions import (
    CAPTION_WINDOW_LINES,
    CaptionLines,
    Line,
)
from polyglotic_desktop.ui_next.views.cards import Glide
from polyglotic_desktop.ui_next.views.scene_orchestrator import (
    Block,
    Layout,
    PlacedBlock,
    RenderScene,
    Row,
    SceneOrchestrator,
    _Carried,
    row_tokens,
)

STREAMS = 200
"""Random streams a run plays, each from its own seed."""
PLAY_BUDGET_SEC = 1.0
"""Seconds all `STREAMS` may take together on the reference PC (scaled by
machine timing factor via `budget_judge`): quick enough to run with every
change."""
PLAY_BUDGET = Budget(
    "scene_orchestrator_fuzz",
    PLAY_BUDGET_SEC * 1000.0,
    f"all {STREAMS} seeded caption streams played through the orchestrator",
)
EVENTS = 12
"""Updates (or bursts, or resizes) in one stream."""
FRAME = 0.016
SETTLE_MOST_SEC = 12.0
"""Simulated seconds after the last update within which the scene must stop
asking for frames: well past the slowest glide, wait and fade combined."""
SETTLING_GAPS = (3, 5, 8)
"""Frames between looks once the updates stop: the settle is judged at a
coarser step."""
EPSILON = 1e-6

APP = SourceId("app")
MIC = SourceId("mic")
ZH = Language("zh")
EN = Language("en")
START = datetime(2026, 12, 18, 9, 0, tzinfo=UTC)

HAN = "天气很好我们今天去公园里有花下午回家晚上看电影你想哪河边吃饭"
WORDS = ("the", "lake", "river", "town", "walks", "bright", "slowly", "home", "film")

ORIGINAL_CHARS = 12
TRANSLATION_CHARS = 24
ORIGINAL_PX = 30.0
TRANSLATION_PX = 22.0
GAP_PX = 10.0
ENTRY_GAP_PX = 18.0
WIDTHS = (220.0, 300.0, 420.0, 560.0)
"""Window heights a stream starts at or is resized to, in px."""


def _measured(line: Line) -> Block:
    """`line` as a canvas measures it, each painted line a row: the
    original's at `ORIGINAL_CHARS` a line, its translation's at
    `TRANSLATION_CHARS`."""
    rows = []
    top = 0.0
    for row in line.rows:
        translation = row.kind is RowKind.TRANSLATION
        chars, height = (
            (TRANSLATION_CHARS, TRANSLATION_PX)
            if translation
            else (ORIGINAL_CHARS, ORIGINAL_PX)
        )
        side = 2 * row.clause + int(translation)
        for visual, start in enumerate(range(0, max(1, len(row.text)), chars)):
            text = row.text[start : start + chars]
            rows.append(
                Row((side, visual), top, 0.0, len(text), start, tokens=row_tokens(text))
            )
            top += height
    return Block(line.key, top, tuple(rows), provisional=line.provisional)


@dataclass
class _Caption:
    id: CaptionId
    source: SourceId
    clauses: list[tuple[str, str | None]]
    live: bool = True


@dataclass
class _Stream:
    """One seeded stream's state: what the server has said so far."""

    rng: random.Random
    now: float = 0.0
    shown: list[_Caption] = field(default_factory=list)
    serial: int = 0

    def han(self, count: int) -> str:
        return "".join(self.rng.choice(HAN) for _ in range(count))

    def english(self, count: int) -> str:
        return " ".join(self.rng.choice(WORDS) for _ in range(count))

    def new_id(self) -> CaptionId:
        self.serial += 1
        return CaptionId(f"c{self.serial}")

    def update(
        self, caption: _Caption, *, replaces: tuple[CaptionId, ...] = ()
    ) -> CaptionUpdate:
        clauses = tuple(
            Clause(said, {EN: meant} if meant else {})
            for said, meant in caption.clauses
        )
        return CaptionUpdate(
            caption.id,
            caption.source,
            CaptionKind.LIVE if caption.live else CaptionKind.FINISHED,
            clauses,
            ZH,
            (ZH,),
            replaces=replaces,
        )

    def arrival(self) -> CaptionUpdate:
        caption = _Caption(
            self.new_id(),
            self.rng.choice((APP, APP, MIC)),
            [(self.han(self.rng.randint(1, 30)), self.maybe_translation())],
            live=self.rng.random() < 0.7,
        )
        self.shown.append(caption)
        return self.update(caption)

    def maybe_translation(self) -> str | None:
        return self.english(self.rng.randint(1, 8)) if self.rng.random() < 0.6 else None

    def live(self) -> _Caption | None:
        found = [c for c in self.shown if c.live]
        return self.rng.choice(found) if found else None

    def revise(self, caption: _Caption, grow: bool) -> CaptionUpdate:
        said, meant = caption.clauses[-1]
        if grow:
            said += self.han(self.rng.randint(1, 16))
        else:
            said = said[: max(1, len(said) - self.rng.randint(1, 8))]
        caption.clauses[-1] = (said, meant)
        return self.update(caption)

    def translate(self, caption: _Caption) -> CaptionUpdate:
        n = self.rng.randrange(len(caption.clauses))
        said, _ = caption.clauses[n]
        caption.clauses[n] = (said, self.english(self.rng.randint(2, 10)))
        return self.update(caption)

    def finish(self, caption: _Caption) -> CaptionUpdate:
        caption.live = False
        said, meant = caption.clauses[-1]
        caption.clauses[-1] = (said + "。", meant)
        return self.update(caption)

    def split(self, caption: _Caption) -> CaptionUpdate:
        """A live caption's last clause becomes two (1 -> 2)."""
        said, meant = caption.clauses[-1]
        cut = self.rng.randint(1, max(1, len(said)))
        caption.clauses[-1:] = [
            (said[:cut] + "，", meant),
            (said[cut:] + self.han(self.rng.randint(1, 6)), self.maybe_translation()),
        ]
        return self.update(caption)

    def merge(self, caption: _Caption) -> CaptionUpdate:
        """A caption of several clauses finishes as one (2 -> 1)."""
        said = "".join(s for s, _ in caption.clauses) + "。"
        meant = " ".join(m for _, m in caption.clauses if m) or None
        caption.clauses = [(said, meant)]
        caption.live = False
        return self.update(caption)

    def join(self) -> CaptionUpdate | None:
        """Two of one speaker's captions joined into a new finished one,
        whichever lies between them: adjacent, across the other speaker, or
        reaching above the view."""
        pairs = [
            (a, b)
            for i, a in enumerate(self.shown)
            for b in self.shown[i + 1 :]
            if a.source == b.source
        ]
        if not pairs:
            return None
        a, b = self.rng.choice(pairs)
        joined = _Caption(self.new_id(), a.source, [*a.clauses, *b.clauses], live=False)
        self.shown[self.shown.index(a)] = joined
        self.shown.remove(b)
        return self.update(joined, replaces=(a.id, b.id))

    def withdraw(self, caption: _Caption) -> CaptionUpdate:
        self.shown.remove(caption)
        return CaptionUpdate(caption.id, caption.source, CaptionKind.WITHDRAWN)

    def next_updates(self) -> list[CaptionUpdate] | float:
        """The next updates to arrive together, or a window height to
        resize to."""
        roll = self.rng.random()
        live = self.live()
        if roll < 0.06:
            return self.rng.choice(WIDTHS)
        if roll < 0.14:
            return [self.arrival() for _ in range(self.rng.randint(3, 6))]
        if roll < 0.24 and (joined := self.join()) is not None:
            return [joined]
        if live is not None:
            if roll < 0.44:
                return [self.revise(live, grow=self.rng.random() < 0.7)]
            if roll < 0.52:
                return [self.split(live)]
            if roll < 0.62:
                multi = len(live.clauses) > 1 and self.rng.random() < 0.6
                return [self.merge(live) if multi else self.finish(live)]
            if roll < 0.66:
                return [self.withdraw(live)]
        if roll < 0.76 and self.shown:
            return [self.translate(self.rng.choice(self.shown))]
        return [self.arrival()]


@dataclass
class _Window:
    """What a caption window does with the lines and the scene: measure
    the page that shows, tell the scene, and read its frames."""

    lines: CaptionLines
    height: float
    scene: SceneOrchestrator = field(default_factory=SceneOrchestrator)
    initial: bool = True
    parents: tuple[int, ...] = ()
    _cache: dict[int, tuple[Line, Block]] = field(default_factory=dict)

    def _measure(self, line: Line) -> Block:
        cached = self._cache.get(line.key)
        if cached is not None and cached[0] is line:
            return cached[1]
        block = _measured(line)
        self._cache[line.key] = (line, block)
        return block

    def receive(self, update: CaptionUpdate) -> None:
        if update.replaces:
            merged = {update.caption_id, *update.replaces}
            self.parents = tuple(
                line.key
                for line in self.lines.lines
                if line.source == update.source_id and line.caption_id in merged
            )
        self.lines.apply(update)

    def lay_out(self, now: float) -> None:
        lines = self.lines.lines
        placed = self.lines.scroll.placed(
            lines,
            lambda ln: self._measure(ln).height,
            self.height,
            GAP_PX,
            buffer_above=1,
        )
        if not self.initial and self.scene.blocks:
            # As the canvas: older history fetched above the stack stays out.
            joined = any(key in self.scene.tops for key in self.parents)
            for index, each in enumerate(placed):
                key = each.line.key
                if key in self.scene.tops or (joined and key in self.parents):
                    placed = placed[index:]
                    break
        blocks = []
        for each in placed:
            block = self._measure(each.line)
            if block.key in self.parents:
                block = Block(
                    block.key,
                    block.height,
                    block.rows,
                    self.parents,
                    provisional=block.provisional,
                )
            blocks.append(block)
        bottom = placed[-1].top + blocks[-1].height if placed else 0.0
        self.scene.apply(
            Layout(
                tuple(blocks),
                self.height,
                bottom,
                GAP_PX,
                ENTRY_GAP_PX,
                initial=self.initial,
            ),
            now,
        )
        self.initial = False
        self.parents = ()


Check = Callable[[RenderScene, RenderScene | None], list[str]]


def _ordered(scene: RenderScene, _before: RenderScene | None) -> list[str]:
    """Each block that takes room starts below the one before, and none
    overlaps the next (neither block slots nor visible rows). A block
    squashed to nothing while the stack makes room for it takes none."""
    found = []
    prev_roomy_top: float | None = None
    prev_roomy_key = 0
    prev_block: PlacedBlock | None = None
    for block in scene.blocks:
        if prev_block is not None:
            if prev_block.bottom > block.top + EPSILON:
                found.append(f"block {prev_block.key} overlaps block {block.key}")
            if prev_block.opacity > 0 and block.opacity > 0:
                above_max = -math.inf
                for r in prev_block.rows:
                    if r.opacity > 0:
                        edge = (
                            prev_block.top
                            + r.top
                            + (TRANSLATION_PX if r.id[0] % 2 else ORIGINAL_PX)
                        )
                        above_max = max(above_max, edge)
                if above_max > -math.inf:
                    below_min = math.inf
                    for r in block.rows:
                        if r.opacity > 0:
                            edge = block.top + r.top
                            below_min = min(below_min, edge)
                    if above_max > below_min + EPSILON:
                        found.append(
                            f"visible row of block {prev_block.key} overlaps block {block.key}"
                        )
        if block.height > EPSILON:
            if prev_roomy_top is not None and block.top <= prev_roomy_top + EPSILON:
                found.append(f"block {block.key} is not below block {prev_roomy_key}")
            prev_roomy_top = block.top
            prev_roomy_key = block.key
        prev_block = block
    return found


_LAST_FULL: tuple[RenderScene | None, set[tuple[int, tuple[int, int]]]] = (None, set())


def _full_rows(scene: RenderScene) -> set[tuple[int, tuple[int, int]]]:
    return {
        (block.key, row.id)
        for block in scene.blocks
        if block.opacity >= 1.0
        for row in block.rows
        if row.opacity >= 1.0
    }


def _jumped_above(scene: RenderScene, before: RenderScene) -> set[int]:
    """Blocks moved above an intervening retained block by a cross-speaker
    join: rows coming from below that block must wait to clear it rather than
    collide with it."""
    old_order = {b.key: i for i, b in enumerate(before.blocks)}
    new_order = {b.key: i for i, b in enumerate(scene.blocks)}
    shared = old_order.keys() & new_order.keys()
    return {
        key
        for key in shared
        if any(
            old_order[other] < old_order[key] and new_order[other] > new_order[key]
            for other in shared
        )
    }


def _never_refades(scene: RenderScene, before: RenderScene | None) -> list[str]:
    global _LAST_FULL
    if before is None:
        _LAST_FULL = (scene, _full_rows(scene))
        return []
    last_scene, last_full = _LAST_FULL
    was = last_full if before is last_scene else _full_rows(before)
    now_full: set[tuple[int, tuple[int, int]]] = set()
    faded: list[tuple[int, tuple[int, int], float]] = []
    for block in scene.blocks:
        b_key = block.key
        b_op = block.opacity
        if b_op >= 1.0:
            for row in block.rows:
                key = (b_key, row.id)
                if row.opacity >= 1.0:
                    now_full.add(key)
                elif key in was:
                    faded.append((b_key, row.id, row.opacity))
        else:
            for row in block.rows:
                key = (b_key, row.id)
                if key in was:
                    faded.append((b_key, row.id, b_op * row.opacity))
    _LAST_FULL = (scene, now_full)
    if not faded:
        return []
    jumped = _jumped_above(scene, before)
    return [
        f"row {row} of block {key} faded from full to {now:.3f}"
        for key, row, now in faded
        if key not in jumped
    ]


def _camera(scene: RenderScene, _before: RenderScene | None) -> list[str]:
    if not math.isfinite(scene.camera_y) or scene.camera_y < -EPSILON:
        return [f"camera offset {scene.camera_y}"]
    return []


CHECKS: tuple[Check, ...] = (_ordered, _never_refades, _camera)


@dataclass
class _Run:
    seed: int
    window: _Window
    checks: tuple[Check, ...]
    before: RenderScene | None = None
    broken: list[str] = field(default_factory=list)

    def look(self, now: float, what: str) -> None:
        scene = self.window.scene.snapshot(now)
        for check in self.checks:
            for problem in check(scene, self.before):
                self.broken.append(f"seed {self.seed}, {now:.3f} s, {what}: {problem}")
        self.before = scene

    def frames(
        self, stream: _Stream, count: int, gaps: tuple[int, ...] = (1, 1, 2, 3, 5)
    ) -> None:
        """`count` frames, each some frames after the last: a window
        that misses frames under load."""
        for _ in range(count):
            stream.now += FRAME * stream.rng.choice(gaps)
            self.window.scene.advance(stream.now)
            self.look(stream.now, "frame")


def play(seed: int, checks: tuple[Check, ...] = CHECKS) -> list[str]:
    """Everything one seeded stream breaks, as messages naming the seed."""
    stream = _Stream(random.Random(seed))
    lines = CaptionLines(
        {APP, MIC},
        EN,
        keep=CAPTION_WINDOW_LINES,
        options=DisplayOptions(preview=bool(seed % 2)),
        yours={MIC},
        clock=lambda: START + timedelta(seconds=stream.now),
    )
    run = _Run(seed, _Window(lines, stream.rng.choice(WIDTHS)), checks)
    for _ in range(EVENTS):
        step = stream.next_updates()
        if isinstance(step, float):
            run.window.height = step
            run.window.initial = True
            what = f"resize to {step:g}"
        else:
            for update in step:
                run.window.receive(update)
            what = f"{len(step)} update(s), {step[0].kind.value}"
        run.window.lay_out(stream.now)
        run.look(stream.now, what)
        run.frames(stream, stream.rng.randint(0, 6))
    resting = stream.now + SETTLE_MOST_SEC
    while run.before is not None and run.before.next_frame_at is not None:
        if stream.now > resting:
            run.broken.append(f"seed {seed}: still moving {SETTLE_MOST_SEC:g} s on")
            break
        run.frames(stream, 1, SETTLING_GAPS)
    return run.broken


def _all(checks: tuple[Check, ...] = CHECKS, streams: int = STREAMS) -> Iterator[str]:
    for seed in range(streams):
        yield from play(seed, checks)


def test_the_fuzzer_needs_no_qt() -> None:
    subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "import sys, tests.ui_next.test_scene_orchestrator_fuzz;"
                " assert 'PySide6' not in sys.modules"
            ),
        ],
        check=True,
    )


def test_random_streams_keep_every_invariant() -> None:
    broken = list(_all())
    assert broken == [], f"{len(broken)} broken, first: {broken[:5]}"


@pytest.mark.timing
def test_every_stream_plays_within_the_budget() -> None:
    def take() -> Sampled:
        started = time.perf_counter()
        broken = list(_all())
        took_ms = (time.perf_counter() - started) * 1000.0
        assert broken == []
        return Sampled((took_ms,))

    within(PLAY_BUDGET, take)


PLANTED_STREAMS = 40
"""Streams a planted fault is played through: enough for each to show."""


def test_a_shown_row_made_to_wait_again_is_caught() -> None:
    def wait(self: _Carried, row: Row, retained: bool, rest: float) -> float | None:
        return None

    with patch.object(_Carried, "shown", wait):
        broken = list(_all(streams=PLANTED_STREAMS))
    assert any("faded from full" in each for each in broken)


def test_captions_placed_out_of_order_are_caught() -> None:
    """The snapshot builds its blocks from the foot up: one that forgets to
    turn them round hands them out newest first."""
    real = SceneOrchestrator.snapshot

    def unturned(
        self: SceneOrchestrator, now: float, playhead_ms: int | None = None
    ) -> RenderScene:
        scene = real(self, now, playhead_ms)
        return replace(scene, blocks=scene.blocks[::-1])

    with patch.object(SceneOrchestrator, "snapshot", unturned):
        broken = list(_all(streams=PLANTED_STREAMS))
    assert any("overlaps" in each for each in broken)
    assert any("is not below" in each for each in broken)


def test_a_camera_above_the_page_is_caught() -> None:
    real = SceneOrchestrator.motion

    def upside_down(self: SceneOrchestrator, now: float) -> Glide:
        camera = real(self, now)
        camera.px = -abs(camera.px) - 1.0
        return camera

    with patch.object(SceneOrchestrator, "motion", upside_down):
        broken = list(_all(streams=PLANTED_STREAMS))
    assert any("camera offset" in each for each in broken)


def test_a_fade_that_never_ends_is_caught() -> None:
    with patch.object(scene_orchestrator, "COVER_FADE_SEC", 1e9):
        broken = list(_all(streams=PLANTED_STREAMS))
    assert any("still moving" in each for each in broken)


def test_the_streams_cover_every_kind_of_event() -> None:
    """The generator still makes what the invariants are proved over."""
    seen: set[str] = set()
    provisional_finished = 0
    for seed in range(STREAMS):
        stream = _Stream(random.Random(seed))
        preview = bool(seed % 2)
        was_live: set[CaptionId] = set()
        for _ in range(EVENTS):
            step = stream.next_updates()
            if isinstance(step, float):
                seen.add("resize")
                continue
            if len(step) > 1:
                seen.add("burst")
            for update in step:
                seen.add(update.kind.value)
                if preview and update.kind is CaptionKind.LIVE:
                    was_live.add(update.caption_id)
                elif (
                    preview
                    and update.kind is CaptionKind.FINISHED
                    and update.caption_id in was_live
                ):
                    provisional_finished += 1
                    was_live.discard(update.caption_id)
                if update.replaces:
                    seen.add("join")
                if len(update.clauses) > 1:
                    seen.add("clauses")
    assert provisional_finished > 0
    assert seen >= {
        "resize",
        "burst",
        "live",
        "finished",
        "withdrawn",
        "join",
        "clauses",
    }


@pytest.mark.parametrize("check", CHECKS, ids=lambda c: c.__name__)
def test_each_invariant_judges_frames(check: Check) -> None:
    """Every check is reached by the frames the streams make."""
    reached = False

    def noting(scene: RenderScene, before: RenderScene | None) -> list[str]:
        nonlocal reached
        reached = reached or bool(scene.blocks and before is not None and before.blocks)
        return check(scene, before)

    assert play(0, (noting,)) == []
    assert reached
