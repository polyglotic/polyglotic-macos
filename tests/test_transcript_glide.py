"""Pure-Python tests for live transcript glide (wrapping SceneOrchestrator)."""

import itertools

from polyglotic_desktop.ui_next.views.arrivals import FRAME_MS
from polyglotic_desktop.ui_next.views.scene_orchestrator import Block, Row
from polyglotic_desktop.ui_next.views.transcript_glide import TranscriptGlide

FRAME_SEC = FRAME_MS / 1000
SCOPE = ("t1", 400, 1.0, 300.0, None)


def _block(key: int, height: float = 40.0, text: str = "hello") -> Block:
    return Block(
        key,
        height,
        (Row((0, 0), top=12.0, baseline=10.0, length=len(text), tokens=(key,)),),
    )


def test_first_show_does_not_glide_in() -> None:
    glide = TranscriptGlide()
    scene = glide.frame(
        SCOPE,
        (_block(1),),
        now=10.0,
        viewport=300.0,
        bottom=300.0,
        gap=14.0,
        sliding=True,
    )
    assert scene.camera_y == 0.0
    assert scene.next_frame_at is None
    assert scene.blocks[0].opacity == 1.0
    assert scene.blocks[0].top == 260.0


def test_new_line_glides_smoothly_and_settles_at_rest() -> None:
    glide = TranscriptGlide()
    glide.frame(
        SCOPE,
        (_block(1),),
        now=10.0,
        viewport=300.0,
        bottom=300.0,
        gap=14.0,
        sliding=True,
    )
    now = 11.0
    scene = glide.frame(
        SCOPE,
        (_block(1), _block(2)),
        now=now,
        viewport=300.0,
        bottom=300.0,
        gap=14.0,
        sliding=True,
    )
    assert scene.camera_y > 0.0
    assert scene.next_frame_at is not None
    tops = [scene.blocks[0].top]
    while scene.next_frame_at is not None and now < 15.0:
        now = scene.next_frame_at
        scene = glide.frame(
            SCOPE,
            (_block(1), _block(2)),
            now=now,
            viewport=300.0,
            bottom=300.0,
            gap=14.0,
            sliding=True,
        )
        tops.append(scene.blocks[0].top)
    assert scene.camera_y == 0.0
    assert scene.next_frame_at is None
    # Monotonically moves upward without falling back down.
    assert all(b <= a + 1e-6 for a, b in itertools.pairwise(tops))
    # Every step stays within the 6 px/frame glide limit.
    assert all(a - b <= 6.0 + 0.1 for a, b in itertools.pairwise(tops))
    # Resting position: line 2 at 260, gap 14, line 1 at 206.
    assert abs(scene.blocks[0].top - 206.0) < 1e-6
    assert abs(scene.blocks[1].top - 260.0) < 1e-6


def test_second_arrival_mid_glide_joins_without_jumping() -> None:
    glide = TranscriptGlide()
    glide.frame(
        SCOPE,
        (_block(1),),
        now=10.0,
        viewport=300.0,
        bottom=300.0,
        gap=14.0,
        sliding=True,
    )
    start = glide.frame(
        SCOPE,
        (_block(1), _block(2)),
        now=10.5,
        viewport=300.0,
        bottom=300.0,
        gap=14.0,
        sliding=True,
    )
    assert start.next_frame_at is not None
    mid = glide.frame(
        SCOPE,
        (_block(1), _block(2)),
        now=10.5 + 3 * FRAME_SEC,
        viewport=300.0,
        bottom=300.0,
        gap=14.0,
        sliding=True,
    )
    joined = glide.frame(
        SCOPE,
        (_block(1), _block(2), _block(3)),
        now=10.5 + 3 * FRAME_SEC,
        viewport=300.0,
        bottom=300.0,
        gap=14.0,
        sliding=True,
    )
    assert abs(joined.blocks[0].top - mid.blocks[0].top) < 1e-6
    assert joined.camera_y > mid.camera_y


def test_reduced_motion_settles_immediately_and_cancels_active_glide() -> None:
    glide = TranscriptGlide()
    glide.frame(
        SCOPE,
        (_block(1),),
        now=10.0,
        viewport=300.0,
        bottom=300.0,
        gap=14.0,
        sliding=False,
    )
    instant = glide.frame(
        SCOPE,
        (_block(1), _block(2)),
        now=11.0,
        viewport=300.0,
        bottom=300.0,
        gap=14.0,
        sliding=False,
    )
    assert instant.camera_y == 0.0
    assert instant.next_frame_at is None
    assert all(b.opacity == 1.0 for b in instant.blocks)

    # Turning reduced motion on mid-glide stops motion at once.
    glide.frame(
        SCOPE,
        (_block(1), _block(2), _block(3)),
        now=12.0,
        viewport=300.0,
        bottom=300.0,
        gap=14.0,
        sliding=True,
    )
    cancelled = glide.frame(
        SCOPE,
        (_block(1), _block(2), _block(3)),
        now=12.0 + FRAME_SEC,
        viewport=300.0,
        bottom=300.0,
        gap=14.0,
        sliding=False,
    )
    assert cancelled.camera_y == 0.0
    assert cancelled.next_frame_at is None
    assert all(b.opacity == 1.0 for b in cancelled.blocks)


def test_scope_change_resets_without_entrance_glide() -> None:
    glide = TranscriptGlide()
    glide.frame(
        SCOPE,
        (_block(1),),
        now=10.0,
        viewport=300.0,
        bottom=300.0,
        gap=14.0,
        sliding=True,
    )
    glide.frame(
        SCOPE,
        (_block(1), _block(2)),
        now=11.0,
        viewport=300.0,
        bottom=300.0,
        gap=14.0,
        sliding=True,
    )
    resized = ("t1", 500, 1.0, 300.0, None)
    scene = glide.frame(
        resized,
        (_block(1), _block(2), _block(3)),
        now=11.02,
        viewport=300.0,
        bottom=300.0,
        gap=14.0,
        sliding=True,
    )
    assert scene.camera_y == 0.0
    assert scene.next_frame_at is None
    assert all(b.opacity == 1.0 for b in scene.blocks)


def test_burst_taller_than_viewport_settles_at_once() -> None:
    glide = TranscriptGlide()
    glide.frame(
        SCOPE,
        (_block(1),),
        now=10.0,
        viewport=100.0,
        bottom=100.0,
        gap=14.0,
        sliding=True,
    )
    burst = tuple(_block(k, height=50.0) for k in range(1, 6))
    scene = glide.frame(
        SCOPE,
        burst,
        now=11.0,
        viewport=100.0,
        bottom=100.0,
        gap=14.0,
        sliding=True,
    )
    assert scene.camera_y == 0.0
    assert scene.next_frame_at is None
    assert glide.bursts == 1


def test_shrinking_line_never_falls() -> None:
    glide = TranscriptGlide()
    first = glide.frame(
        SCOPE,
        (_block(1, height=80.0),),
        now=10.0,
        viewport=300.0,
        bottom=300.0,
        gap=14.0,
        sliding=True,
    )
    shrunk = glide.frame(
        SCOPE,
        (_block(1, height=40.0),),
        now=11.0,
        viewport=300.0,
        bottom=300.0,
        gap=14.0,
        sliding=True,
    )
    assert shrunk.blocks[0].top <= first.blocks[0].top + 1e-6


def test_reset_clears_departing_keys_and_next_show_is_initial() -> None:
    glide = TranscriptGlide()
    glide.frame(
        SCOPE,
        (_block(1),),
        now=10.0,
        viewport=300.0,
        bottom=300.0,
        gap=14.0,
        sliding=True,
    )
    assert glide.departing_visible(SCOPE, 1, 40.0, 10.0)
    assert not glide.departing_visible(("other",), 1, 40.0, 10.0)
    glide.reset()
    assert not glide.departing_visible(SCOPE, 1, 40.0, 10.0)
    scene = glide.frame(
        SCOPE,
        (_block(2),),
        now=11.0,
        viewport=300.0,
        bottom=300.0,
        gap=14.0,
        sliding=True,
    )
    assert scene.camera_y == 0.0
    assert scene.next_frame_at is None


def test_departing_line_drops_once_scrolled_above_viewport() -> None:
    glide = TranscriptGlide()
    glide.frame(
        SCOPE,
        (_block(1, height=40.0), _block(2, height=40.0)),
        now=10.0,
        viewport=100.0,
        bottom=100.0,
        gap=14.0,
        sliding=True,
    )
    # Line 1 rested at top=6 (visible). Push it off with line 3.
    assert glide.departing_visible(SCOPE, 1, 40.0, 10.5)
    now = 10.5
    scene = glide.frame(
        SCOPE,
        (_block(1, height=40.0), _block(2, height=40.0), _block(3, height=40.0)),
        now=now,
        viewport=100.0,
        bottom=100.0,
        gap=14.0,
        sliding=True,
    )
    while scene.next_frame_at is not None and now < 15.0:
        now = scene.next_frame_at
        scene = glide.frame(
            SCOPE,
            (_block(2, height=40.0), _block(3, height=40.0)),
            now=now,
            viewport=100.0,
            bottom=100.0,
            gap=14.0,
            sliding=True,
        )
    assert not glide.departing_visible(SCOPE, 1, 40.0, now)


def test_disabling_sliding_mid_glide_drops_departing_block_immediately() -> None:
    from dataclasses import dataclass
    from datetime import UTC, datetime

    from polyglotic_desktop.core.listening.sources import SourceId
    from polyglotic_desktop.ui_next.views.captions import Line
    from polyglotic_desktop.ui_next.views.scroll import Placed

    @dataclass(frozen=True)
    class _FakeLaid:
        height: float = 40.0
        width: float = 100.0
        rows: tuple[object, ...] = ()

    def _line(key: int) -> Line:
        return Line(key, SourceId("app"), False, (), False, False, datetime.now(UTC))

    l1, l2, l3 = _line(1), _line(2), _line(3)
    lines = (l1, l2, l3)
    glide = TranscriptGlide()

    def _call(
        placed: list[Placed[Line]], now: float, sliding: bool
    ) -> tuple[list[object], int | None]:
        blocks, wake = glide.build_blocks(
            active=True,
            scope=SCOPE,
            lines=lines,
            placed=placed,
            pad=16.0,
            width=400,
            heading_gap=3.0,
            line_gap=14.0,
            viewport=100.0,
            now=now,
            sliding=sliding,
            laid_of=lambda _ln: _FakeLaid(),
            prefix_of=lambda _ln: 12.0,
            height_of=lambda _ln: 55.0,
            own_right=lambda _ln: False,
            baseline=lambda _r: 0.0,
            caption_of=lambda _k: None,
        )
        return list(blocks), wake

    # Seed lines 1 & 2 (line 1 visible near top).
    _call([Placed(l1, -24.0), Placed(l2, 45.0)], 10.0, True)
    # Push line 1 off-screen while sliding=True (line 1 stays as departing).
    blocks_mid, wake = _call([Placed(l2, -24.0), Placed(l3, 45.0)], 10.5, True)
    assert wake is not None
    assert [b.line.key for b in blocks_mid] == [1, 2, 3]  # type: ignore[attr-defined]
    # Toggle sliding=False mid-glide: departing line 1 must be dropped immediately.
    blocks_off, wake_off = _call(
        [Placed(l2, -24.0), Placed(l3, 45.0)], 10.5 + FRAME_SEC, False
    )
    assert wake_off is None
    assert [b.line.key for b in blocks_off] == [2, 3]  # type: ignore[attr-defined]
