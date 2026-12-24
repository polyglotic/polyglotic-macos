"""Seeded full-pipeline live-stream property fuzzer.

Exercises CaptionHistory (via CaptionLines) -> CaptionViewport -> Flow
(via CaptionLayout under PAIRED / share=True, split=True) -> SceneOrchestrator
with real Qt text shaping (`qapp` and `tools.scene_replay.drive.glyphs`).

Asserts across rapid 2x streams, multi-clause splits/joins, mid-speech
revisions, late translations and long-to-short shrinkage:
- zero stranded one-sided / half-paired rows once all clauses are translated;
- zero refades (effective opacity drops) on unchanged shown characters;
- zero bottom clipping past the viewport foot at rest.
"""

import random
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from unittest.mock import patch

import pytest
from PySide6.QtWidgets import QApplication
from tests.budget_judge import Sampled, within
from tools.scene_replay.drive import glyphs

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
from polyglotic_desktop.ui_next.render.caption_layout import (
    CaptionLayout,
    CaptionStyle,
    LaidLine,
    LaidRow,
)
from polyglotic_desktop.ui_next.render.caption_surface import PAD
from polyglotic_desktop.ui_next.views import scroll as _scroll
from polyglotic_desktop.ui_next.views.arrivals import ENTRY_GAP_PX
from polyglotic_desktop.ui_next.views.caption_viewport import (
    CaptionViewport,
    Frame,
    Page,
    row_key,
)
from polyglotic_desktop.ui_next.views.captions import (
    CAPTION_WINDOW_LINES,
    CaptionLines,
    Line,
)
from polyglotic_desktop.ui_next.views.card_window_defaults import TOP_BUFFER_CAPTIONS
from polyglotic_desktop.ui_next.views.flow import Cut, FlowOptions
from polyglotic_desktop.ui_next.views.lab import Join
from polyglotic_desktop.ui_next.views.scene_orchestrator import (
    RenderScene,
    RowKey,
    _Carried,
)

STREAMS = 36
"""Seeded full-pipeline streams played per run."""
EVENTS = 14
"""Updates (2x arrivals, revisions, splits, joins, late translations) per stream."""
FRAME = 1.0 / 60.0
SETTLE_MOST_SEC = 12.0
SETTLING_GAPS = (3, 6, 10)
BOTTOM_TOLERANCE_PX = 1.0
EPSILON = 1e-6

PLAY_BUDGET = Budget(
    "caption_pipeline_fuzz",
    2000.0,
    f"all {STREAMS} seeded full-pipeline caption streams through Qt layout and scene",
)

APP = SourceId("app")
MIC = SourceId("mic")
ZH = Language("zh")
EN = Language("en")
START = datetime(2026, 12, 19, 9, 0, tzinfo=UTC)

HAN = "天气很好我们今天去公园里有花下午回家晚上看电影你想哪河边吃饭茶馆"
WORDS = (
    "today",
    "we",
    "walk",
    "along",
    "the",
    "quiet",
    "river",
    "bright",
    "tea",
    "house",
    "early",
    "home",
)
WIDTHS = (260, 320, 400, 520)
HEIGHTS = (240.0, 320.0, 420.0)


def _baseline(row: LaidRow) -> float:
    return row.layout.lineAt(0).y() if row.layout.lineCount() else 0.0


def _glyph_set(row: LaidRow) -> set[tuple[int, int]]:
    return {(char, glyph) for char, glyph, _ in glyphs(row.layout)}


def _row_ink_bounds(row: LaidRow, y: float) -> tuple[float, float] | None:
    boxes = glyphs(row.layout)
    if not boxes:
        return None
    top = min(y + row.top + box.top() for _, _, box in boxes)
    bottom = max(y + row.top + box.bottom() for _, _, box in boxes)
    return top, bottom


@dataclass
class _Caption:
    id: CaptionId
    source: SourceId
    clauses: list[tuple[str, str | None]]
    live: bool = True


@dataclass
class _Stream:
    """Seeded 2x live stream generator with splits, joins, late translations and shrinkage."""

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
        return CaptionId(f"p{self.serial}")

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

    def english_for(self, said: str) -> str:
        """Translation with realistic width proportional to the Chinese clause."""
        han = max(1, sum("\u3400" <= ch <= "\u9fff" for ch in said))
        words = max(1, round(han * self.rng.uniform(0.32, 0.44)))
        return self.english(words)

    def maybe_translation(self, said: str) -> str | None:
        return self.english_for(said) if self.rng.random() < 0.6 else None

    def arrival(self) -> CaptionUpdate:
        long_draft = self.rng.random() < 0.45
        said = self.han(
            self.rng.randint(14, 24) if long_draft else self.rng.randint(4, 12)
        )
        caption = _Caption(
            self.new_id(),
            self.rng.choice((APP, APP, MIC)),
            [(said, self.maybe_translation(said))],
            live=self.rng.random() < 0.75,
        )
        self.shown.append(caption)
        return self.update(caption)

    def live(self) -> _Caption | None:
        found = [c for c in self.shown if c.live]
        return self.rng.choice(found) if found else None

    def revise(self, caption: _Caption) -> CaptionUpdate:
        said, meant = caption.clauses[-1]
        if self.rng.random() < 0.6:
            added = self.han(self.rng.randint(3, 10))
            said += added
            if meant is not None:
                meant = f"{meant} {self.english_for(added)}"
        else:
            # Long-to-short shrinkage on both sides in step.
            said = said[: max(3, len(said) // 2)]
            if meant is not None:
                meant = self.english_for(said)
        caption.clauses[-1] = (said, meant)
        return self.update(caption)

    def translate(self, caption: _Caption) -> CaptionUpdate:
        missing = [i for i, (_, m) in enumerate(caption.clauses) if not m]
        index = (
            self.rng.choice(missing)
            if missing
            else self.rng.randrange(len(caption.clauses))
        )
        said, _ = caption.clauses[index]
        caption.clauses[index] = (said, self.english_for(said))
        return self.update(caption)

    def split(self, caption: _Caption) -> CaptionUpdate:
        said, meant = caption.clauses[-1]
        cut = self.rng.randint(2, max(2, len(said) - 2)) if len(said) > 4 else 1
        left, right = said[:cut] + "，", said[cut:] + self.han(self.rng.randint(3, 8))
        first_meant = self.english_for(left) if meant else None
        second_meant = (
            self.english_for(right) if meant else self.maybe_translation(right)
        )
        caption.clauses[-1:] = [(left, first_meant), (right, second_meant)]
        return self.update(caption)

    def finish(self, caption: _Caption) -> CaptionUpdate:
        caption.live = False
        if len(caption.clauses) > 1 and self.rng.random() < 0.35:
            said = "".join(s for s, _ in caption.clauses)
            if self.rng.random() < 0.5:
                said = said[: max(4, len(said) // 3)]
            caption.clauses = [(said + "。", self.english_for(said) + ".")]
        else:
            for i, (said, meant) in enumerate(caption.clauses):
                if self.rng.random() < 0.35 and len(said) > 6:
                    said = said[: max(4, len(said) // 3)]
                    meant = self.english_for(said) if meant else None
                if not meant and self.rng.random() < 0.7:
                    meant = self.english_for(said)
                caption.clauses[i] = (
                    said if said.endswith("。") else said + "。",
                    meant,
                )
        return self.update(caption)

    def join(self) -> CaptionUpdate | None:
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

    def next_updates(self) -> list[CaptionUpdate]:
        roll = self.rng.random()
        live = self.live()
        if roll < 0.10:
            return [self.arrival() for _ in range(self.rng.randint(2, 3))]
        if roll < 0.22 and (joined := self.join()) is not None:
            return [joined]
        if live is not None:
            if roll < 0.48:
                return [self.revise(live)]
            if roll < 0.60:
                return [self.split(live)]
            if roll < 0.74:
                return [self.finish(live)]
        if roll < 0.88 and self.shown:
            return [self.translate(self.rng.choice(self.shown))]
        return [self.arrival()]


class _Pipeline:
    """Real CaptionLines -> CaptionLayout (Flow) -> CaptionViewport -> SceneOrchestrator."""

    def __init__(
        self,
        engine: CaptionLayout,
        width: int,
        height: float,
        *,
        preview: bool,
        clock: Callable[[], datetime],
    ) -> None:
        self.engine = engine
        self.width = width
        self.height = height
        self.lines = CaptionLines(
            {APP, MIC},
            EN,
            keep=CAPTION_WINDOW_LINES,
            options=DisplayOptions(preview=preview),
            yours={MIC},
            clock=clock,
        )
        self.lines.set_models(True)
        self.viewport = CaptionViewport(
            layout_page=self._layout_page,
            viewport_key=self._viewport_key,
            signature=self._signature,
            baseline=_baseline,
        )
        self.initial = True

    @property
    def view_height(self) -> float:
        return max(1.0, self.height - 2.0 * PAD)

    @property
    def foot(self) -> float:
        return PAD + self.view_height

    @property
    def gap(self) -> float:
        return self.engine.style.caption_gap

    def _viewport_key(self) -> tuple[object, ...]:
        return (
            self.width,
            self.height,
            self.lines.scroll.anchor,
            self.engine.style.flow,
        )

    def _signature(self) -> tuple[object, ...]:
        return (self.lines.revision, self.engine, self._viewport_key())

    def _laid(self, line: Line) -> LaidLine:
        return self.engine.laid(line, self.width, 1.0)

    def _layout_page(self, offset: float) -> Page:
        measured: dict[int, LaidLine] = {}
        lines = self.lines.lines

        def height(line: Line) -> float:
            if line.key not in measured:
                measured[line.key] = self._laid(line)
            return measured[line.key].height

        buffer_above = TOP_BUFFER_CAPTIONS.value
        placed = self.lines.scroll.placed(lines, height, self.view_height, self.gap)
        if buffer_above > 0:
            placed = _scroll.with_buffer_above(
                placed, lines, height, self.gap, buffer_above
            )
        if offset and placed:
            placed = _scroll.extend_run_on(
                placed,
                lines,
                height,
                self.view_height,
                self.gap,
                offset,
                buffer_above=buffer_above,
            )
        return [
            (
                item.line,
                measured.get(item.line.key) or self._laid(item.line),
                PAD + item.top,
            )
            for item in placed
        ]

    def receive(self, updates: list[CaptionUpdate], now: float) -> None:
        for update in updates:
            self.lines.apply(update)
        known = self.viewport.arrived(self.lines.lines)
        frame = Frame(
            following=lambda: self.lines.scroll.following,
            sliding=True,
            height=self.height,
            gap=self.gap,
            entry_gap=ENTRY_GAP_PX.value,
            paired=self.engine.style.paired_lines,
        )
        self.viewport.prepare(now, frame, initial=self.initial, known=known)
        self.initial = False

    def snapshot(self, now: float) -> tuple[RenderScene, Page]:
        scene = self.viewport.scene.snapshot(now)
        _, drawn, _ = self.viewport.positions(scene, travel=0.0, sliding=True, edge=PAD)
        revealed = self.viewport.reveal(drawn, scene)
        return scene, revealed


def _jumped_above(scene: RenderScene, before: RenderScene) -> set[int]:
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


def _check_no_one_sided_pairs(pipeline: _Pipeline, page: Page) -> list[str]:
    """Once every clause of a caption has a translation, no paired row of that
    caption lacks its original or translation side.

    This invariant assumes translations stay roughly proportional to originals
    (`_Stream.english_for` scales English word count to Han character count and
    shrinks both sides together); extreme length mismatches where one side has
    fewer units than wrapped pairs cannot pair every row.
    """
    broken: list[str] = []
    for line, _laid, _y in page:
        model = line.model
        if model is None or not model.clauses:
            continue
        if not all(
            c.original.strip() and (c.translation or "").strip() for c in model.clauses
        ):
            continue
        kept = pipeline.engine._keeping(line)
        flowed = pipeline.engine._composed(kept, line, pipeline.width, 1.0)
        pairs: dict[int, set[RowKind]] = {}
        for flow_line in flowed.lines:
            pairs.setdefault(flow_line.pair, set()).add(flow_line.side)
        for pair_idx, sides in sorted(pairs.items()):
            if sides != {RowKind.ORIGINAL, RowKind.TRANSLATION}:
                broken.append(
                    f"caption {line.key} pair {pair_idx} has only {sorted(s.value for s in sides)}"
                )
    return broken


def _check_no_bottom_clip_at_rest(
    pipeline: _Pipeline, scene: RenderScene, page: Page
) -> list[str]:
    """At rest, no visible row's shaped bottom extends past the viewport foot
    (unless that caption alone is taller than the viewport)."""
    if scene.next_frame_at is not None:
        return []
    broken: list[str] = []
    foot = pipeline.foot
    view_height = pipeline.view_height
    blocks = {b.key: b for b in scene.blocks}
    for line, laid, y in page:
        block = blocks.get(line.key)
        if block is None or block.opacity <= 0:
            continue
        if laid.height > view_height + BOTTOM_TOLERANCE_PX:
            continue
        for row in laid.rows:
            if row.opacity <= 0:
                continue
            for idx in range(row.layout.lineCount()):
                part = row.layout.lineAt(idx)
                bottom = y + row.top + part.y() + part.height()
                if bottom > foot + BOTTOM_TOLERANCE_PX:
                    broken.append(
                        f"line {line.key} {row.row.kind.value} shaped bottom "
                        f"{bottom:.2f} > foot {foot:.2f}"
                    )
            ink = _row_ink_bounds(row, y)
            if ink is not None and ink[1] > foot + BOTTOM_TOLERANCE_PX:
                broken.append(
                    f"line {line.key} {row.row.kind.value} glyph bottom "
                    f"{ink[1]:.2f} > foot {foot:.2f}"
                )
    return broken


@dataclass
class _RefadeTracker:
    """Tracks full-opacity in-view rows (with real Qt glyphs) across frames."""

    before_scene: RenderScene | None = None
    full_glyphs: dict[RowKey, set[tuple[int, int]]] = field(default_factory=dict)

    def check(self, pipeline: _Pipeline, scene: RenderScene, page: Page) -> list[str]:
        broken: list[str] = []
        blocks = {b.key: b for b in scene.blocks}
        jumped = (
            _jumped_above(scene, self.before_scene)
            if self.before_scene is not None
            else set()
        )
        now_full: dict[RowKey, set[tuple[int, int]]] = {}
        for line, laid, y in page:
            block = blocks.get(line.key)
            block_op = block.opacity if block is not None else 1.0
            for row in laid.rows:
                key = row_key(line, row)
                eff = block_op * row.opacity
                shaped = _glyph_set(row)
                prior = self.full_glyphs.get(key)
                if (
                    prior is not None
                    and line.key not in jumped
                    and eff < 1.0 - EPSILON
                    and (shaped & prior)
                ):
                    broken.append(
                        f"row {key} faded from 1.0 to {eff:.3f} on unchanged glyphs"
                    )
                if eff >= 1.0 - EPSILON and shaped:
                    bounds = _row_ink_bounds(row, y)
                    if (
                        bounds is not None
                        and bounds[0] >= PAD
                        and bounds[1] <= pipeline.foot
                    ):
                        now_full[key] = shaped
        self.before_scene = scene
        self.full_glyphs = now_full
        return broken


def _engine_for(seed: int, cache: dict[Join, CaptionLayout]) -> CaptionLayout:
    join = Join.SPACE if seed % 2 == 0 else Join.ELLIPSIS
    engine = cache.get(join)
    if engine is None:
        style = CaptionStyle(
            flow=FlowOptions(Cut.PAIRED, share=True, split=True, join=join)
        )
        engine = cache[join] = CaptionLayout(style, lines_kept=CAPTION_WINDOW_LINES)
    else:
        engine._kept.clear()
    return engine


def play(seed: int, cache: dict[Join, CaptionLayout] | None = None) -> list[str]:
    """Run one seeded stream through the full pipeline and return any broken invariants."""
    rng = random.Random(seed)
    stream = _Stream(rng)
    engine = _engine_for(seed, cache if cache is not None else {})
    width = rng.choice(WIDTHS)
    height = rng.choice(HEIGHTS)
    pipeline = _Pipeline(
        engine,
        width,
        height,
        preview=bool(seed % 2),
        clock=lambda: START + timedelta(seconds=stream.now),
    )
    refades = _RefadeTracker()
    broken: list[str] = []

    def inspect(what: str) -> RenderScene:
        scene, page = pipeline.snapshot(stream.now)
        for msg in refades.check(pipeline, scene, page):
            broken.append(f"seed {seed}, {stream.now:.3f}s ({what}): {msg}")
        for msg in _check_no_one_sided_pairs(pipeline, page):
            broken.append(f"seed {seed}, {stream.now:.3f}s ({what}): {msg}")
        for msg in _check_no_bottom_clip_at_rest(pipeline, scene, page):
            broken.append(f"seed {seed}, {stream.now:.3f}s ({what}): {msg}")
        return scene

    for _ in range(EVENTS):
        updates = stream.next_updates()
        pipeline.receive(updates, stream.now)
        inspect(f"{len(updates)} {updates[0].kind.value}")
        for _ in range(rng.randint(1, 4)):
            stream.now += FRAME * rng.choice((1, 1, 2, 3))
            pipeline.viewport.scene.advance(stream.now)
            inspect("frame")

    deadline = stream.now + SETTLE_MOST_SEC
    scene = inspect("pre-settle")
    while scene.next_frame_at is not None:
        if stream.now > deadline:
            broken.append(f"seed {seed}: did not settle within {SETTLE_MOST_SEC:g}s")
            break
        stream.now += FRAME * rng.choice(SETTLING_GAPS)
        pipeline.viewport.scene.advance(stream.now)
        scene = inspect("settle")
    return broken


def _run_all(streams: int = STREAMS) -> Iterator[str]:
    cache: dict[Join, CaptionLayout] = {}
    for seed in range(streams):
        yield from play(seed, cache)


def test_full_pipeline_random_streams_keep_all_invariants(qapp: QApplication) -> None:
    broken = list(_run_all())
    assert broken == [], f"{len(broken)} broken, first: {broken[:5]}"


@pytest.mark.timing
def test_full_pipeline_fuzz_runs_within_two_second_budget(qapp: QApplication) -> None:
    def take() -> Sampled:
        started = time.perf_counter()
        broken = list(_run_all())
        took_ms = (time.perf_counter() - started) * 1000.0
        assert broken == [], f"{len(broken)} broken, first: {broken[:5]}"
        return Sampled((took_ms,))

    within(PLAY_BUDGET, take)


def test_pipeline_fuzzer_catches_refade_on_shown_characters(qapp: QApplication) -> None:
    def wait_again(self: _Carried, row: object, retained: bool, rest: float) -> None:
        return None

    with patch.object(_Carried, "shown", wait_again):
        broken = list(_run_all(streams=12))
    assert any("faded from 1.0" in msg for msg in broken)


def test_pipeline_fuzzer_catches_bottom_clip_at_rest(qapp: QApplication) -> None:
    real_laid = CaptionLayout.laid

    def under_measured(
        self: CaptionLayout,
        line: Line,
        width: int,
        text_size: float,
        *,
        fit: float = 1.0,
    ) -> LaidLine:
        laid = real_laid(self, line, width, text_size, fit=fit)
        return replace(laid, height=max(1.0, laid.height - 12.0))

    with patch.object(CaptionLayout, "laid", under_measured):
        broken = list(_run_all(streams=4))
    assert any("bottom" in msg and "> foot" in msg for msg in broken)


def test_pipeline_fuzzer_catches_stranded_one_sided_pair(qapp: QApplication) -> None:
    real_composed = CaptionLayout._composed

    def dropped_translation_side(
        self: CaptionLayout,
        kept: object,
        line: Line,
        width: int,
        text_size: float,
        fit: float = 1.0,
    ) -> object:
        flowed = real_composed(self, kept, line, width, text_size, fit)  # type: ignore[arg-type]
        if not line.live and len(flowed.lines) >= 2:
            return replace(flowed, lines=flowed.lines[:-1])
        return flowed

    with patch.object(CaptionLayout, "_composed", dropped_translation_side):
        broken = list(_run_all(streams=4))
    assert any("has only" in msg for msg in broken)
