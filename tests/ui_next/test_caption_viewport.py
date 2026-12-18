"""Pure-Python tests for CaptionViewport and TranslationSlots. No Qt."""

import subprocess
import sys
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime

import pytest

from polyglotic_desktop.core.listening.captions import (
    CaptionKind,
    CaptionUpdate,
    Clause,
    Language,
)
from polyglotic_desktop.core.listening.display import CaptionRow, RowKind
from polyglotic_desktop.core.listening.sources import SourceId
from polyglotic_desktop.core.listening.timing import CaptionId
from polyglotic_desktop.ui_next.views.arrivals import (
    FRAME_MS,
    GLIDE_SETTLE_SEC,
    ease_out,
)
from polyglotic_desktop.ui_next.views.caption_viewport import (
    SLOTS_KEPT,
    CaptionViewport,
    Frame,
    Page,
    Reserved,
    TranslationSlots,
    row_key,
    translation_space_left,
)
from polyglotic_desktop.ui_next.views.captions import CaptionLines, Line
from polyglotic_desktop.ui_next.views.scene_orchestrator import (
    PlacedBlock,
    RenderScene,
    Row,
)

SOURCE = SourceId("app")
EN = Language("en")
STAMP = datetime(2026, 12, 18, 0, 0, tzinfo=UTC)


@dataclass(frozen=True)
class FakeRow:
    row: CaptionRow
    top: float = 0.0
    start: int = 0
    visual_line: int = 0
    opacity: float = 1.0
    baseline: float = 12.0


@dataclass(frozen=True)
class FakeLaid:
    height: float
    rows: tuple[FakeRow, ...]
    link_paint: object = "cached"


def _line(
    key: int,
    text: str = "hello",
    *,
    caption_id: str | None = None,
    source: SourceId = SOURCE,
    provisional: bool = False,
    replaces: tuple[int, ...] = (),
) -> Line:
    return Line(
        key=key,
        source=source,
        by_you=False,
        rows=(CaptionRow(text, RowKind.ORIGINAL, EN, clause=0, starts_clause=True),),
        live=provisional,
        provisional=provisional,
        started_at=STAMP,
        caption_id=CaptionId(caption_id or f"c{key}"),
        replaces=replaces,
    )


def _laid(
    text: str = "hello",
    *,
    height: float = 30.0,
    tops: tuple[float, ...] = (0.0,),
    kind: RowKind = RowKind.ORIGINAL,
) -> FakeLaid:
    rows = tuple(
        FakeRow(
            CaptionRow(text, kind, EN, clause=0, starts_clause=index == 0),
            top=top,
            visual_line=index,
        )
        for index, top in enumerate(tops)
    )
    return FakeLaid(height=height, rows=rows)


def _frame(
    *,
    following: bool | Callable[[], bool] = True,
    sliding: bool = True,
    height: float = 200.0,
    gap: float = 10.0,
    entry_gap: float = 12.0,
    paired: bool = False,
) -> Frame:
    check = following if callable(following) else (lambda: following)
    return Frame(
        following=check,
        sliding=sliding,
        height=height,
        gap=gap,
        entry_gap=entry_gap,
        paired=paired,
    )


def test_import_needs_no_qt() -> None:
    subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "import sys; "
                "import polyglotic_desktop.ui_next.views.caption_viewport; "
                "assert 'PySide6' not in sys.modules; "
                "assert 'shiboken6' not in sys.modules"
            ),
        ],
        check=True,
    )


def test_row_key_encodes_clause_kind_and_visual_line() -> None:
    line = _line(7)
    orig = FakeRow(
        CaptionRow("hi", RowKind.ORIGINAL, EN, clause=2, starts_clause=True),
        visual_line=1,
    )
    trans = FakeRow(
        CaptionRow("salut", RowKind.TRANSLATION, EN, clause=2, starts_clause=False),
        visual_line=0,
    )
    assert row_key(line, orig) == (7, (4, 1))
    assert row_key(line, trans) == (7, (5, 0))


def test_translation_space_left_before_during_and_after_expiry() -> None:
    assert translation_space_left(None, 5.0, False) == 1.0
    assert translation_space_left(10.0, 10.0, False) == 1.0
    assert translation_space_left(10.0, 10.0, True) == 1.0
    assert translation_space_left(10.0, 10.01, True) == 0.0

    half = 10.0 + GLIDE_SETTLE_SEC / 2
    expected = 1.0 - ease_out(0.5)
    assert translation_space_left(10.0, half, False) == pytest.approx(expected)
    assert 0.0 < expected < 1.0
    assert translation_space_left(
        10.0, 10.0 + GLIDE_SETTLE_SEC, False
    ) == pytest.approx(0.0)


def test_translation_slots_style_invalidation_clears_slots_and_room_cache() -> None:
    slots = TranslationSlots()
    probes = 0

    def measure() -> float:
        nonlocal probes
        probes += 1
        return 24.0 + probes

    slots.style((1.0, 400))
    assert slots.room(measure) == 25.0
    assert slots.room(measure) == 25.0
    assert probes == 1

    slots.reserve(
        1,
        [(0, "hello")],
        live=True,
        translated=False,
        newest=1,
        now=1.0,
        wait=2.0,
        shared=False,
        height=30.0,
        room=lambda: slots.room(measure),
        reduced_motion=False,
    )
    assert 1 in slots.slots

    # Same style keeps both slots and cached room measurement.
    slots.style((1.0, 400))
    assert 1 in slots.slots
    assert slots.room(measure) == 25.0
    assert probes == 1

    # New style invalidates both slots and cached room measurement.
    slots.style((1.2, 400))
    assert slots.slots == {}
    assert slots.room(measure) == 26.0
    assert probes == 2


def test_translation_slots_live_vs_finished_expiry_and_collapse() -> None:
    slots = TranslationSlots()
    room_calls = 0

    def room() -> float:
        nonlocal room_calls
        room_calls += 1
        return 20.0

    live = slots.reserve(
        1,
        [(0, "bonjour")],
        live=True,
        translated=False,
        newest=1,
        now=10.0,
        wait=3.0,
        shared=False,
        height=30.0,
        room=room,
        reduced_motion=False,
    )
    assert live == Reserved(spaces={0: 20.0}, deadline=False)
    assert slots.slots[1].until is None
    assert room_calls == 1

    # Repeated reserve for unchanged live text reuses the slot without re-measuring.
    again = slots.reserve(
        1,
        [(0, "bonjour")],
        live=True,
        translated=False,
        newest=1,
        now=10.5,
        wait=3.0,
        shared=False,
        height=30.0,
        room=room,
        reduced_motion=False,
    )
    assert again == Reserved(spaces={0: 20.0}, deadline=False)
    assert room_calls == 1

    # Finishing starts the wait deadline.
    finished = slots.reserve(
        1,
        [(0, "bonjour")],
        live=False,
        translated=False,
        newest=1,
        now=11.0,
        wait=3.0,
        shared=False,
        height=30.0,
        room=room,
        reduced_motion=False,
    )
    assert finished == Reserved(spaces={0: 20.0}, deadline=True)
    assert slots.slots[1].until == pytest.approx(14.0)
    assert room_calls == 2

    # Mid-collapse eases the reserved space down.
    mid = 14.0 + GLIDE_SETTLE_SEC / 2
    collapsing = slots.reserve(
        1,
        [(0, "bonjour")],
        live=False,
        translated=False,
        newest=1,
        now=mid,
        wait=3.0,
        shared=False,
        height=30.0,
        room=room,
        reduced_motion=False,
    )
    assert collapsing is not None
    assert collapsing.deadline is False
    assert collapsing.spaces[0] == pytest.approx(20.0 * (1.0 - ease_out(0.5)))

    # With reduced motion, an expired deadline drops the reserved space immediately.
    dropped = slots.reserve(
        1,
        [(0, "bonjour")],
        live=False,
        translated=False,
        newest=1,
        now=14.01,
        wait=3.0,
        shared=False,
        height=30.0,
        room=room,
        reduced_motion=True,
    )
    assert dropped == Reserved(deadline=False)


def test_translation_slots_shared_height_and_already_translated_clause() -> None:
    slots = TranslationSlots()

    untranslated = slots.reserve(
        1,
        [(0, "one")],
        live=False,
        translated=False,
        newest=1,
        now=1.0,
        wait=2.0,
        shared=True,
        height=30.0,
        room=lambda: 18.0,
        reduced_motion=False,
    )
    assert untranslated == Reserved(height=48.0, deadline=True)

    partial = slots.reserve(
        2,
        [(1, "two")],
        live=False,
        translated=True,
        newest=2,
        now=1.0,
        wait=2.0,
        shared=True,
        height=30.0,
        room=lambda: 18.0,
        reduced_motion=False,
    )
    assert partial == Reserved(height=30.0, deadline=True)


def test_translation_slots_fill_freezes_room_until_next_caption_arrives() -> None:
    slots = TranslationSlots()
    slots.reserve(
        1,
        [(0, "hello")],
        live=False,
        translated=False,
        newest=1,
        now=10.0,
        wait=2.0,
        shared=True,
        height=30.0,
        room=lambda: 20.0,
        reduced_motion=False,
    )

    # Translation arrives halfway through the collapse; remaining room is frozen.
    mid = 12.0 + GLIDE_SETTLE_SEC / 2
    share = 1.0 - ease_out(0.5)
    filled = slots.reserve(
        1,
        [],
        live=False,
        translated=True,
        newest=1,
        now=mid,
        wait=2.0,
        shared=True,
        height=30.0,
        room=lambda: 99.0,
        reduced_motion=False,
    )
    assert filled is not None
    assert filled.height == pytest.approx(30.0 + 20.0 * share)
    assert filled.deadline is False
    assert slots.slots[1].until is None
    assert slots.slots[1].filled_at == 1

    # Still frozen while caption 1 remains newest, even after expiry would have ended.
    still = slots.reserve(
        1,
        [],
        live=False,
        translated=True,
        newest=1,
        now=mid + 10.0,
        wait=2.0,
        shared=True,
        height=30.0,
        room=lambda: 99.0,
        reduced_motion=False,
    )
    assert still is not None
    assert still.height == pytest.approx(30.0 + 20.0 * share)
    assert still.deadline is False

    # Once a newer caption arrives, the filled slot is reclaimed.
    reclaimed = slots.reserve(
        1,
        [],
        live=False,
        translated=True,
        newest=2,
        now=mid + 10.1,
        wait=2.0,
        shared=True,
        height=30.0,
        room=lambda: 99.0,
        reduced_motion=False,
    )
    assert reclaimed is None
    assert 1 not in slots.slots


def test_translation_slots_evicts_oldest_beyond_slots_kept() -> None:
    slots = TranslationSlots()
    for key in range(SLOTS_KEPT + 3):
        slots.reserve(
            key,
            [(0, f"text {key}")],
            live=True,
            translated=False,
            newest=key,
            now=float(key),
            wait=2.0,
            shared=False,
            height=20.0,
            room=lambda: 15.0,
            reduced_motion=False,
        )
    assert len(slots.slots) == SLOTS_KEPT
    assert list(slots.slots) == list(range(3, SLOTS_KEPT + 3))


def test_translation_slots_next_expiry_waits_collapses_and_stops() -> None:
    slots = TranslationSlots()
    assert slots.next_expiry(0.0, False) is None

    # Live slot has no deadline.
    slots.reserve(
        1,
        [(0, "live")],
        live=True,
        translated=False,
        newest=1,
        now=0.0,
        wait=2.0,
        shared=False,
        height=20.0,
        room=lambda: 15.0,
        reduced_motion=False,
    )
    assert slots.next_expiry(0.0, False) is None

    # Two finished slots with different deadlines.
    slots.reserve(
        2,
        [(0, "first")],
        live=False,
        translated=False,
        newest=2,
        now=1.0,
        wait=2.0,
        shared=False,
        height=20.0,
        room=lambda: 15.0,
        reduced_motion=False,
    )
    slots.reserve(
        3,
        [(0, "second")],
        live=False,
        translated=False,
        newest=3,
        now=1.5,
        wait=2.0,
        shared=False,
        height=20.0,
        room=lambda: 15.0,
        reduced_motion=False,
    )
    assert slots.next_expiry(2.9999, False) == 1
    assert slots.next_expiry(2.0, False) == 1000

    # At slot 2's deadline: normal motion ticks each frame; reduced motion jumps to slot 3.
    assert slots.next_expiry(3.0, False) == FRAME_MS
    assert slots.next_expiry(3.0, True) == 500

    # After all collapses complete, no timer wake is needed.
    assert slots.next_expiry(3.5 + GLIDE_SETTLE_SEC, False) is None


def test_viewport_arrived_hold_and_reset_on_viewport_change() -> None:
    key_state = [(400, 200)]
    pages: list[Page] = [[(_line(1), _laid("one"), 160.0)]]
    viewport = CaptionViewport(
        layout_page=lambda _offset: list(pages[0]),
        viewport_key=lambda: tuple(key_state),
        signature=lambda: (len(pages[0]), tuple(key_state)),
        baseline=lambda row: row.baseline,
    )

    assert viewport.arrived([_line(1)]) is None
    assert viewport.known == {1}
    assert viewport.arrived([_line(1), _line(2)]) == {1}
    assert viewport.known == {1, 2}

    viewport.hold()
    assert viewport.key == ((400, 200),)

    # Initial prepare sets rest positions without gliding.
    page = viewport.prepare(1.0, _frame(), initial=True)
    assert [ln.key for ln, _, _ in page] == [1]
    assert viewport.scene.snapshot(1.0).camera_y == 0.0

    # Adding caption 2 with same viewport key starts a glide.
    pages[0] = [(_line(1), _laid("one"), 120.0), (_line(2), _laid("two"), 160.0)]
    viewport.prepare(2.0, _frame(), initial=False)
    assert viewport.scene.snapshot(2.0).camera_y > 0.0

    # Changing viewport key resets the scene at rest (no glide).
    key_state[0] = (500, 200)
    viewport.prepare(2.05, _frame(), initial=False)
    assert viewport.scene.snapshot(2.05).camera_y == 0.0


def test_viewport_held_scroll_keeps_glide_page_when_not_following() -> None:
    page_a: Page = [(_line(1), _laid("one"), 160.0)]
    page_b: Page = [(_line(2), _laid("two"), 160.0)]
    current = [page_a]
    viewport = CaptionViewport(
        layout_page=lambda _offset: list(current[0]),
        viewport_key=lambda: ("anchor-1",),
        signature=lambda: ("sig",),
        baseline=lambda row: row.baseline,
    )

    viewport.prepare(1.0, _frame(following=True), initial=True)
    current[0] = page_b
    held = viewport.prepare(2.0, _frame(following=False), initial=False)
    assert [ln.key for ln, _, _ in held] == [1]
    assert viewport.scene.snapshot(2.0).camera_y == 0.0


def test_viewport_glides_when_layout_drops_non_sticky_hold() -> None:
    following = [False]
    anchor: list[int | None] = [1]
    dropped = [False]
    held_page: Page = [
        (_line(1, "one"), _laid("one", height=40.0), 100.0),
        (_line(2, "two"), _laid("two", height=40.0), 150.0),
    ]
    live_page: Page = [
        (_line(1, "one"), _laid("one", height=40.0), 50.0),
        (_line(2, "two"), _laid("two", height=40.0), 100.0),
        (_line(3, "three"), _laid("three", height=40.0), 150.0),
    ]

    def layout_page(_offset: float) -> Page:
        if dropped[0]:
            following[0] = True
            anchor[0] = None
            return list(live_page)
        return list(held_page)

    viewport = CaptionViewport(
        layout_page=layout_page,
        viewport_key=lambda: (anchor[0],),
        signature=lambda: (dropped[0], anchor[0]),
        baseline=lambda row: row.baseline,
    )

    viewport.prepare(1.0, _frame(following=lambda: following[0]), initial=True)
    assert not following[0]
    assert viewport.scene.snapshot(1.0).camera_y == 0.0

    # Dropping a non-sticky hold inside layout_page(0) flips following
    # False -> True during layout, so prepare() must glide rather than jump.
    dropped[0] = True
    result = viewport.prepare(
        2.0, _frame(following=lambda: following[0]), initial=False
    )
    assert following[0]
    assert [ln.key for ln, _, _ in result] == [1, 2, 3]
    shot = viewport.scene.snapshot(2.0)
    assert shot.camera_y > 0.0
    assert shot.next_frame_at is not None


def test_viewport_returning_to_live_glides_only_new_captions() -> None:
    vp_key = ["scrolled"]
    page_now: Page = [(_line(1), _laid("one"), 160.0)]
    viewport = CaptionViewport(
        layout_page=lambda _offset: list(page_now),
        viewport_key=lambda: (vp_key[0],),
        signature=lambda: (vp_key[0], len(page_now)),
        baseline=lambda row: row.baseline,
    )

    viewport.prepare(1.0, _frame(following=False), initial=True)

    # Return to live with caption 1 already known and caption 2 newly arrived.
    vp_key[0] = "live"
    page_now[:] = [(_line(1), _laid("one"), 120.0), (_line(2), _laid("two"), 160.0)]
    result = viewport.prepare(2.0, _frame(following=True), initial=False, known={1})
    assert [ln.key for ln, _, _ in result] == [1, 2]
    shot = viewport.scene.snapshot(2.0)
    assert shot.camera_y > 0.0
    assert shot.next_frame_at is not None


def test_viewport_run_on_windowing_and_tall_caption_offset() -> None:
    offsets: list[float] = []
    history: Page = [
        (_line(1), _laid("one", height=40.0), 10.0),
        (_line(2), _laid("two", height=40.0), 60.0),
        (_line(3), _laid("three", height=40.0), 110.0),
    ]
    resting: list[Page] = [history[:2]]

    def layout_page(offset: float) -> Page:
        offsets.append(offset)
        if offset > 0:
            return list(history)
        return list(resting[0])

    viewport = CaptionViewport(
        layout_page=layout_page,
        viewport_key=lambda: ("vp",),
        signature=lambda: (len(resting[0]),),
        baseline=lambda row: row.baseline,
    )

    # Initial page has captions 1 and 2.
    viewport.prepare(1.0, _frame(height=160.0), initial=True)

    # Caption 3 spans the whole resting page alone (neither 1 nor 2 in resting page).
    resting[0] = [(_line(3), _laid("three", height=150.0), 10.0)]
    offsets.clear()
    page = viewport.prepare(2.0, _frame(height=160.0, gap=10.0), initial=False)
    assert len(offsets) == 2
    assert offsets[0] == 0
    assert offsets[1] == pytest.approx(160.0)
    assert [ln.key for ln, _, _ in page] == [1, 2, 3]


def test_viewport_run_on_trims_older_history_but_preserves_join_under_older_key() -> (
    None
):
    l1 = _line(1, "older", caption_id="c1")
    l2 = _line(2, "second", caption_id="c2")
    l3 = _line(3, "third", caption_id="c3")
    l4 = _line(4, "fourth", caption_id="c4")

    full_page: Page = [
        (l1, _laid("older"), -40.0),
        (l2, _laid("second"), 10.0),
        (l3, _laid("third"), 60.0),
        (l4, _laid("fourth"), 110.0),
    ]
    resting: list[Page] = [
        [(l2, _laid("second"), 60.0), (l3, _laid("third"), 110.0)],
    ]

    def layout_page(offset: float) -> Page:
        return list(full_page) if offset > 0 else list(resting[0])

    viewport = CaptionViewport(
        layout_page=layout_page,
        viewport_key=lambda: ("vp",),
        signature=lambda: (len(resting[0]),),
        baseline=lambda row: row.baseline,
    )

    # Start with captions 2 and 3 on screen (caption 1 is older history above them).
    viewport.prepare(1.0, _frame(height=160.0), initial=True)

    # Caption 4 arrives: run-on fetches l1..l4, and ordinary older history l1 is trimmed.
    resting[0] = [
        (l2, _laid("second"), 10.0),
        (l3, _laid("third"), 60.0),
        (l4, _laid("fourth"), 110.0),
    ]
    page = viewport.prepare(2.0, _frame(height=160.0), initial=False)
    assert [ln.key for ln, _, _ in page] == [2, 3, 4]

    # Now caption 1 and caption 2 join under caption 1's key while caption 2 is in tops.
    l1_joined = _line(1, "older second", caption_id="c1", replaces=(1, 2))

    full_page[:] = [
        (_line(0, "ancient", caption_id="c0"), _laid("ancient"), -90.0),
        (l1_joined, _laid("older second"), 10.0),
        (l3, _laid("third"), 60.0),
        (l4, _laid("fourth"), 110.0),
    ]
    resting[0] = [
        (l1_joined, _laid("older second"), 10.0),
        (l3, _laid("third"), 60.0),
        (l4, _laid("fourth"), 110.0),
    ]
    joined_page = viewport.prepare(2.05, _frame(height=160.0), initial=False)
    # Ancient history (0) is trimmed, but joined caption 1 is kept because parent 2 was on screen.
    assert [ln.key for ln, _, _ in joined_page] == [1, 3, 4]


def test_viewport_positions_trims_resting_syncs_row_tops_and_handles_travel() -> None:
    sig = ["s1"]
    l1 = _line(1, "top")
    l2 = _line(2, "bottom")
    laid1 = _laid("top", height=40.0, tops=(0.0,))
    laid2 = _laid("bottom", height=160.0, tops=(0.0,))
    layout_calls: list[float] = []

    def layout_page(offset: float) -> Page:
        layout_calls.append(offset)
        return [(l1, laid1, -40.0), (l2, laid2, 10.0)]

    viewport = CaptionViewport(
        layout_page=layout_page,
        viewport_key=lambda: ("vp",),
        signature=lambda: (sig[0],),
        baseline=lambda row: row.baseline,
    )

    viewport.prepare(1.0, _frame(height=200.0, gap=10.0), initial=True)
    # l1 rests at y=-40 (bottom 0 <= edge 12), kept while buffered, trimmed once unbuffered.
    rest_scene = RenderScene(
        blocks=(
            PlacedBlock(1, -40.0, 40.0, (), 1.0, "rest", (Row((0, 0), 0.0),)),
            PlacedBlock(2, 10.0, 160.0, (), 1.0, "rest", (Row((0, 0), 0.0),)),
        ),
        camera_y=0.0,
        next_frame_at=None,
        active_key=None,
    )
    buffered_page, _, _ = viewport.positions(
        rest_scene, travel=0.0, sliding=True, edge=12.0
    )
    assert [ln.key for ln, _, _ in buffered_page] == [1, 2]

    viewport.buffer_keys = {2}
    page, drawn, moved = viewport.positions(
        rest_scene, travel=0.0, sliding=True, edge=12.0
    )
    assert [ln.key for ln, _, _ in page] == [2]
    assert [ln.key for ln, _, _ in drawn] == [2]
    assert moved == 0.0
    assert viewport.rest_page == page

    # During a glide, row tops from the scene are applied and link_paint is invalidated.
    glide_scene = RenderScene(
        blocks=(
            PlacedBlock(1, -20.0, 40.0, (), 1.0, "glide", (Row((0, 0), 5.0),)),
            PlacedBlock(2, 30.0, 160.0, (), 1.0, "glide", (Row((0, 0), 0.0),)),
        ),
        camera_y=20.0,
        next_frame_at=1.016,
        active_key=None,
    )
    page, drawn, moved = viewport.positions(
        glide_scene, travel=0.0, sliding=True, edge=12.0
    )
    assert [ln.key for ln, _, _ in page] == [1, 2]
    assert drawn[0][2] == -20.0
    assert drawn[0][1].rows[0].top == 5.0
    assert drawn[0][1].link_paint is None
    assert drawn[1][1].link_paint == "cached"
    assert moved == 20.0

    # Active live-return travel or invalidated signature re-lays out at travel + offset.
    layout_calls.clear()
    page, drawn, moved = viewport.positions(
        glide_scene, travel=15.0, sliding=True, edge=12.0
    )
    assert layout_calls == [35.0]
    assert drawn[1][2] == pytest.approx(10.0 + 35.0)
    assert moved == 20.0

    # Forget glide page forces re-layout even when travel is 0.
    viewport.forget_glide_page()
    assert viewport.glide_page == []
    assert viewport.glide_page_key is None
    layout_calls.clear()
    page, drawn, moved = viewport.positions(
        rest_scene, travel=0.0, sliding=False, edge=12.0
    )
    assert layout_calls == [0.0]
    assert moved == 0.0


def test_viewport_reveal_drops_hidden_rows_and_updates_fading_opacity() -> None:
    l1 = _line(1, "first")
    l2 = _line(2, "second")
    laid1 = _laid("first", height=60.0, tops=(0.0, 30.0))
    laid2 = _laid("second", height=30.0, tops=(0.0,))
    page: Page = [(l1, laid1, 40.0), (l2, laid2, 110.0)]

    # Fully opaque scene returns the original page list unchanged.
    full = RenderScene(
        blocks=(
            PlacedBlock(
                1, 40.0, 60.0, (), 1.0, "rest", (Row((0, 0), 0.0), Row((0, 1), 30.0))
            ),
            PlacedBlock(2, 110.0, 30.0, (), 1.0, "rest", (Row((0, 0), 0.0),)),
        ),
        camera_y=0.0,
        next_frame_at=None,
        active_key=None,
    )
    assert CaptionViewport.reveal(page, full) is page

    # Partial reveal drops opacity-0 row, fades partial row, and leaves l2 cached.
    fading = RenderScene(
        blocks=(
            PlacedBlock(
                1,
                40.0,
                60.0,
                (),
                1.0,
                "glide",
                (Row((0, 0), 0.0, opacity=0.4), Row((0, 1), 30.0, opacity=0.0)),
            ),
            PlacedBlock(2, 110.0, 30.0, (), 1.0, "glide", (Row((0, 0), 0.0),)),
        ),
        camera_y=10.0,
        next_frame_at=1.016,
        active_key=None,
    )
    revealed = CaptionViewport.reveal(page, fading)
    assert len(revealed[0][1].rows) == 1
    assert revealed[0][1].rows[0].opacity == pytest.approx(0.4)
    assert revealed[0][1].link_paint is None
    assert revealed[1][1] is laid2


def test_join_propagates_from_history_through_viewport_to_scene() -> None:
    """CaptionHistory -> CaptionLines -> CaptionViewport -> SceneOrchestrator
    propagates Line.replaces end-to-end and keeps carried words opaque."""
    view = CaptionLines((SOURCE,), None, keep=20)

    def layout_page(_offset: float) -> Page:
        page: Page = []
        y = 180.0
        for line in reversed(view.lines):
            rows = tuple(
                FakeRow(row, top=index * 24.0, visual_line=0)
                for index, row in enumerate(line.rows)
            )
            laid = FakeLaid(height=24.0 * len(rows), rows=rows)
            y -= laid.height
            page.append((line, laid, y))
            y -= 10.0
        page.reverse()
        return page

    viewport = CaptionViewport(
        layout_page=layout_page,
        viewport_key=lambda: ("vp",),
        signature=lambda: (view.revision,),
        baseline=lambda row: row.baseline,
    )

    view.apply(
        CaptionUpdate(
            CaptionId("c1"),
            SOURCE,
            CaptionKind.FINISHED,
            (Clause("hello world"),),
            EN,
        )
    )
    view.apply(
        CaptionUpdate(
            CaptionId("c2"),
            SOURCE,
            CaptionKind.FINISHED,
            (Clause("how are you"),),
            EN,
        )
    )
    k1, k2 = (line.key for line in view.lines)
    viewport.prepare(1.0, _frame(height=200.0, gap=10.0), initial=True)

    # Join c1 and c2 directly through CaptionLines with no side-channel call.
    view.apply(
        CaptionUpdate(
            CaptionId("c2"),
            SOURCE,
            CaptionKind.FINISHED,
            (Clause("hello world"), Clause("how are you")),
            EN,
            replaces=(CaptionId("c1"),),
        )
    )
    assert len(view.lines) == 1
    assert view.lines[0].key == k1
    assert view.lines[0].replaces == (k1, k2)

    viewport.prepare(2.0, _frame(height=200.0, gap=10.0), initial=False)
    scene = viewport.scene.snapshot(2.0)
    assert len(scene.blocks) == 1
    assert scene.blocks[0].key == k1
    assert scene.blocks[0].opacity == pytest.approx(1.0)
    assert [r.opacity for r in scene.blocks[0].rows] == [1.0, 1.0]
