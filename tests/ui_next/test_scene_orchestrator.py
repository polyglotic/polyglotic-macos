"""Measured caption storyboards. No window, event loop or wall clock."""

import pickle
import subprocess
import sys
from dataclasses import replace
from itertools import pairwise
from statistics import quantiles

import pytest

from polyglotic_desktop.ui_next.views.arrivals import (
    LIVE_ROW_CLEAR_SEC,
    WRAP_WAIT_MOST_SEC,
)
from polyglotic_desktop.ui_next.views.scene_orchestrator import (
    AudioSpan,
    Block,
    Layout,
    Row,
    SceneOrchestrator,
)

FRAME = 0.016


def test_import_needs_no_qt() -> None:
    subprocess.run(
        [
            sys.executable,
            "-c",
            "import sys; import polyglotic_desktop.ui_next.views.scene_orchestrator; assert 'PySide6' not in sys.modules",
        ],
        check=True,
    )


def line(key: int, count: int = 1, height: float = 32) -> Block:
    return Block(
        key, height * count, tuple(Row((0, i), height * i) for i in range(count))
    )


def test_revisions_between_paints_resize_and_new_lines_stay_ordered() -> None:
    scene = SceneOrchestrator()
    first, second = line(9), line(4)
    sequence = {
        0: Layout((first, second), 400, 400, initial=True),
        2: Layout((first, second, line(7), line(2)), 400, 400),
        6: Layout((first, line(4, 3), line(7), line(2)), 400, 400),
        7: Layout((first, second, line(7), line(2, 2)), 400, 400),
        9: Layout((first, line(4, 2), line(7), line(2, 3)), 400, 400),
        11: Layout((first, second, line(7), line(2, 2)), 400, 400),
        44: Layout((first, second, line(7, 2), line(2, 4)), 320, 320, initial=True),
    }
    for frame in range(160):
        now = frame * FRAME
        if frame in sequence:
            scene.apply(sequence[frame], now)
        before = pickle.dumps(scene)
        shot = scene.snapshot(now)
        assert [b.key for b in shot.blocks] == ([9, 4] if frame < 2 else [9, 4, 7, 2])
        assert all(a.bottom <= b.top for a, b in pairwise(shot.blocks))
        assert all(0 <= b.height <= 32 * len(b.rows) for b in shot.blocks)
        assert all(
            r.top >= 0 and r.top + 32 <= b.height + 1e-8
            for b in shot.blocks
            for r in b.rows
            if r.opacity * b.opacity
        )
        ink = [
            b.top + r.top for b in shot.blocks for r in b.rows if r.opacity * b.opacity
        ]
        assert all(a + 32 <= b + 1e-8 for a, b in pairwise(ink))
        scene.snapshot(now + 4, playhead_ms=500)
        assert all(scene.snapshot(now) == shot for _ in range(10))
        assert pickle.dumps(scene) == before
    assert shot.camera_y == 0 and shot.next_frame_at is None


@pytest.mark.parametrize("before", [(1,), (1, 3)], ids=["two-arrivals", "insertion"])
def test_new_captions_reveal_only_inside_their_slots(before: tuple[int, ...]) -> None:
    scene = SceneOrchestrator()
    page = Layout(tuple(line(k) for k in before), 400, 400, gap=10, entry_gap=18)
    scene.apply(replace(page, initial=True), 0)
    scene.apply(replace(page, blocks=(line(1), line(2), line(3))), 1)
    shots = [scene.snapshot(1 + i * FRAME) for i in range(120)]
    assert shots[0].camera_y > 0
    for shot in shots:
        assert [b.key for b in shot.blocks] == [1, 2, 3]
        ink = []
        for b in shot.blocks:
            for r in b.rows:
                if r.opacity * b.opacity:
                    assert r.top >= 0 and r.top + 32 <= b.height + 1e-8
                    ink.append(b.top + r.top)
        assert all(a + 32 <= b + 1e-8 for a, b in pairwise(ink))
        _, middle, last = shot.blocks
        if 3 in before:
            assert last.top == 368 and last.opacity * last.rows[0].opacity == 1
            if shot.camera_y:
                assert middle.opacity * middle.rows[0].opacity == 0
        else:
            assert last.top - middle.bottom == pytest.approx(10)
    assert any(0 < s.blocks[1].opacity * s.blocks[1].rows[0].opacity < 1 for s in shots)
    assert shots[-1].next_frame_at is None
    assert all(b.opacity * b.rows[0].opacity == 1 for b in shots[-1].blocks)


def test_audio_revision_shrinks_before_a_join_unions_the_replaced_spans() -> None:
    scene = SceneOrchestrator()
    a = Block(1, 32, audio_spans=(AudioSpan("a", 0, 900),))
    b = Block(2, 32, audio_spans=(AudioSpan("a", 450, 500),))
    scene.apply(Layout((a, b), 400, 400, initial=True), 0)
    revised = replace(a, audio_spans=(AudioSpan("a", 0, 400),))
    scene.apply(Layout((revised, b), 400, 400), 1)
    assert scene.snapshot(1, 399).active_key == 1
    assert scene.snapshot(1, 400).active_key is None
    joined = Block(3, 32, replaces=(1, 2))
    scene.apply(Layout((joined,), 400, 400), 2)
    assert scene.snapshot(2).blocks[0].audio_spans == (AudioSpan("a", 0, 500),)


def test_join_across_another_speaker_inherits_the_first_slot_and_tracks() -> None:
    scene = SceneOrchestrator()
    a = Block(9, 32, audio_spans=(AudioSpan("a", 10, 50), AudioSpan("b", 80, 90)))
    mine = Block(3, 32, audio_spans=(AudioSpan("mic", 130, 160),))
    b = Block(4, 32, audio_spans=(AudioSpan("a", 70, 110),))
    scene.apply(Layout((a, mine, b), 400, 400, initial=True), 0)
    joined = Block(20, 32, replaces=(4, 9), audio_spans=(AudioSpan("b", 60, 65),))
    scene.apply(Layout((mine, joined), 400, 400), 1)
    shot = scene.snapshot(1)
    assert [(b.key, b.top) for b in shot.blocks] == [(20, 304), (3, 336)]
    assert set(shot.blocks[0].audio_spans) == {
        AudioSpan("a", 10, 110),
        AudioSpan("b", 60, 90),
    }
    scene.apply(Layout((line(20), mine), 400, 400), 2)
    assert scene.snapshot(2).active_key is None
    for ms, key in [
        (9, None),
        (10, 20),
        (58, 20),
        (109, 20),
        (110, None),
        (130, 3),
        (160, None),
    ]:
        assert scene.snapshot(2, ms).active_key == key


def test_single_speed_limited_camera_and_wakes() -> None:
    scene = SceneOrchestrator()
    lines = (line(5), line(2))
    scene.apply(Layout(lines, 500, 500, initial=True), 0)
    scene.apply(Layout((*lines, line(3, 5)), 500, 500), 1)
    frames = [scene.snapshot(1 + i * FRAME) for i in range(240)]
    assert frames[0].camera_y == 160
    assert frames[0].next_frame_at == pytest.approx(1.016)
    for a, b in pairwise(frames):
        assert 0 <= a.camera_y - b.camera_y <= 300 * FRAME
        assert a.blocks[1].top - a.blocks[0].top == pytest.approx(32)
        if a.camera_y:
            assert a.next_frame_at is not None
    assert frames[-1].camera_y == 0 and frames[-1].next_frame_at is None


def test_a_waiting_wrap_hurries_then_fades_even_without_paints() -> None:
    scene = SceneOrchestrator()
    scene.apply(Layout((line(1),), 900, 900, initial=True), 0)
    scene.apply(Layout((line(1, 3, 240),), 900, 900), 1)
    shots = [scene.snapshot(1 + i * FRAME) for i in range(130)]
    assert all(s.blocks[0].rows[1].opacity > 0 for s in shots[1:])
    assert any(s.blocks[0].rows[1].opacity > s.blocks[0].rows[2].opacity for s in shots)
    assert any(a.camera_y - b.camera_y > 300 * FRAME for a, b in pairwise(shots[32:]))
    assert shots[94].camera_y == 0
    assert shots[94].blocks[0].rows[1].opacity == 1
    assert shots[94].next_frame_at is None
    assert all(
        s.blocks[0].rows[1].opacity >= s.blocks[0].rows[2].opacity for s in shots
    )
    assert shots[-1].next_frame_at is None


def test_a_burst_or_reduced_motion_stops_a_pending_glide() -> None:
    for sliding in (True, False):
        scene = SceneOrchestrator()
        scene.apply(Layout((line(1),), 200, 200), 0)
        assert scene.snapshot(FRAME).camera_y > 0
        event = Layout((line(1), line(2, 4), line(3, 3)), 200, 200)
        scene.apply(replace(event, sliding=sliding), FRAME)
        shot = scene.snapshot(FRAME)
        assert shot.camera_y == 0 and shot.next_frame_at is None
        assert all(b.opacity == 1 for b in shot.blocks)
        assert scene.bursts == int(sliding)


def test_a_continuous_burst_settles_once_until_the_next_frame() -> None:
    scene = SceneOrchestrator()
    scene.apply(Layout((line(0, 3), line(1, 4)), 200, 200), 0)
    for i in range(2, 22):
        scene.apply(Layout((line(i - 1), line(i)), 200, 200), i / 1000)
    assert scene.bursts == 1
    assert scene.snapshot(2 * FRAME).next_frame_at is None
    scene.apply(Layout((line(21), line(22)), 200, 200), 3 * FRAME)
    assert scene.snapshot(4 * FRAME).camera_y > 0


@pytest.mark.parametrize("height", [50, 56])
def test_simultaneous_short_pairs_displace_the_prior_caption(height: int) -> None:
    scene = SceneOrchestrator()
    blocks = tuple(line(i, 2, height / 2) for i in range(1, 6))
    page = Layout(blocks, 260, 246, gap=8)
    scene.apply(replace(page, blocks=blocks[:1], initial=True), 0)
    for n in range(2, 6):
        scene.apply(replace(page, blocks=blocks[:n]), 0.5)
    shot = scene.snapshot(0.5)
    assert scene.bursts == 1
    assert shot.camera_y == 0 and shot.next_frame_at is None
    assert all(b.opacity * r.opacity == 1 for b in shot.blocks for r in b.rows)


@pytest.mark.parametrize("height", [300, 320, 360])
def test_one_tall_caption_compresses_wraps_without_a_snap(height: int) -> None:
    scene = SceneOrchestrator()
    scene.apply(Layout((line(1),), height, height, initial=True), 0)
    scene.apply(Layout((line(1), line(2, 9, 44)), height, height), 1)
    first = scene.snapshot(1 + FRAME).blocks[-1]
    assert first.opacity * first.rows[0].opacity > 0.15
    assert first.rows[-1].opacity == 0
    last = scene.snapshot(1 + WRAP_WAIT_MOST_SEC.value).blocks[-1]
    assert all(r.opacity * last.opacity > 0 for r in last.rows)
    assert scene.bursts == 0


@pytest.mark.parametrize("speed", [1, 2])
def test_compact_minute_of_live_speech_with_late_translations(speed: int) -> None:
    scene = SceneOrchestrator()
    arrived: dict[tuple[int, tuple[int, int]], float] = {}
    lag: dict[tuple[int, tuple[int, int]], float] = {}
    blocks: dict[int, Block] = {}
    # Five original rows per caption. A translation follows the next speaker
    # by 600 ms, above live ink that must stay visible throughout the insert.
    tick = 0
    for frame in range(int(60 / FRAME)):
        now = frame * FRAME
        if now >= tick / 5:
            key, elapsed = divmod(tick * speed, 50)
            tick += 1
            blocks[key] = line(key, 1 + elapsed // 10)
            if key and elapsed == 3 * speed:
                rows = line(key, 5).rows + tuple(
                    Row((1, i), 160 + i * 32) for i in range(5)
                )
                blocks[key - 1] = Block(key - 1, 320, rows)
            page = tuple(blocks.values())[-3:]
            scene.apply(
                Layout(page, 320, 320, gap=8, entry_gap=18, initial=not frame), now
            )
            for block in page:
                for row in block.rows:
                    arrived.setdefault((block.key, row.id), now)
        scene.advance(now)
        held = False
        foot = -float("inf")
        for b in scene.snapshot(now).blocks:
            for r in b.rows:
                k = b.key, r.id
                top = b.top + r.top
                if b.opacity * r.opacity:
                    assert foot <= top + 1e-8
                    foot = top + 32
                    if k not in lag:
                        assert not held
                        lag[k] = now - arrived[k]
                else:
                    assert k not in lag
                    held |= top < 320
        if held:
            assert foot >= 320
    assert scene.bursts == 0 and lag.keys() == arrived.keys()
    assert max(lag.values()) <= LIVE_ROW_CLEAR_SEC.value + FRAME
    translations = [t for (_, (side, _)), t in lag.items() if side]
    assert quantiles(translations, n=20)[-1] <= 1.0
    if speed == 1:
        originals = [t for (_, (side, _)), t in lag.items() if not side]
        first = [t for (_, row_id), t in lag.items() if row_id == (0, 0)]
        assert max(first) <= FRAME + 1e-8
        assert quantiles(originals, n=20)[-1] <= FRAME + 1e-8


def test_fractional_slots_stay_disjoint_across_zero() -> None:
    scene = SceneOrchestrator()
    scene.apply(Layout((Block(1, 1.1), Block(2, 0.1)), 10, 0.2, initial=True), 0)
    above, below = scene.snapshot(0).blocks
    assert above.bottom <= below.top


def test_events_between_frames_append_to_the_pending_reveal_queue() -> None:
    scene = SceneOrchestrator()
    for n in range(2, 6):
        scene.apply(Layout(tuple(line(k) for k in range(n)), 400, 400), 1)
    for i in range(25):
        shot = scene.snapshot(1 + FRAME * i)
        assert all(a.opacity >= b.opacity for a, b in pairwise(shot.blocks))
        assert all(a.bottom <= b.top for a, b in pairwise(shot.blocks))
        assert all(0 <= b.height <= 32 * len(b.rows) for b in shot.blocks)
        assert all(
            r.top >= 0 and r.top + 32 <= b.height + 1e-8
            for b in shot.blocks
            for r in b.rows
            if r.opacity * b.opacity
        )
    assert all(b.opacity == 1 for b in shot.blocks)


def test_refresh_during_paired_reflow_uses_the_wraps_own_deadline() -> None:
    scene = SceneOrchestrator()
    first = Row((0, 0), 0, length=9)
    second = Row((0, 1), 66, length=4, start=9)
    initial = Block(1, 132, (first, second))
    scene.apply(Layout((initial,), 600, 600, paired=True, initial=True), 0)
    rows = (
        replace(first, length=8),
        replace(second, start=8, length=8),
        Row((0, 2), 132, length=1, start=16),
    )
    expanded = Layout((Block(1, 198, rows),), 600, 600, paired=True)
    scene.apply(expanded, 3)
    previous = scene.snapshot(3)
    for i in range(1, 100):
        now = 3 + i * FRAME
        if i == 25:
            scene.apply(expanded, now)
        current = scene.snapshot(now)
        assert 0 <= previous.camera_y - current.camera_y <= 300 * FRAME
        previous = current
    assert previous.next_frame_at is None


def test_same_frame_arrival_delays_unseen_ink_but_keeps_fading_ink() -> None:
    for wait in (0.0, 0.05):
        scene = SceneOrchestrator()
        first = line(1, 2)
        scene.apply(Layout((first,), 400, 400, initial=True), 0)
        wrap = replace(first.rows[1], start=2)
        initial = replace(first, rows=(first.rows[0], wrap))
        scene.apply(Layout((initial,), 400, 400), 1)
        scene.apply(Layout((first,), 400, 400), 2)
        assert scene.snapshot(2 + wait).blocks[0].rows[1].opacity == 1
        scene.apply(Layout((first, line(2)), 400, 400), 2 + wait)
        shots = [scene.snapshot(2 + wait + i * FRAME) for i in range(90)]
        assert shots[2].camera_y > 0
        for shot in shots:
            if shot.camera_y:
                assert shot.blocks[0].rows[1].opacity == 1
        assert shots[-1].blocks[0].rows[1].opacity == 1


@pytest.mark.parametrize("growing", [False, True])
def test_compact_glide_advances_only_for_released_rows(growing: bool) -> None:
    scene = SceneOrchestrator()
    scene.apply(Layout((line(1),), 320, 320, initial=True), 0)
    blocks = (line(1, 6),) if growing else (line(1), line(2, 5))
    scene.apply(Layout(blocks, 320, 320), 1)
    first: dict[tuple[int, int], int] = {}
    for i in range(110):
        now = 1 + i * FRAME
        shot = scene.snapshot(now)
        scene.snapshot(now + 2)
        assert shot == scene.snapshot(now)
        drawn = [(b, r) for b in shot.blocks for r in b.rows if r.opacity * b.opacity]
        assert 320 - max(b.top + r.top + 32 for b, r in drawn) < 32
        for _, r in drawn[1:]:
            first.setdefault(r.id, i * 16)
        assert list(first) == [
            r.id for r in blocks[-1].rows[int(growing) :][: len(first)]
        ]
    assert len(first) == 5
    assert min(b - a for a, b in pairwise(first.values())) >= 80
    assert shot.camera_y == 0 and scene.bursts == 0


def test_compact_continuous_speech_keeps_gliding_and_never_blanks_a_revision() -> None:
    scene = SceneOrchestrator()
    first = Block(
        1, 64, (Row((0, 0), 0, length=10), Row((0, 1), 32, start=10, length=10))
    )
    scene.apply(Layout((first,), 320, 320, initial=True), 0)
    revised = replace(
        first,
        height=96,
        rows=(first.rows[0], replace(first.rows[1], start=9), Row((1, 0), 64)),
    )
    blocks = [revised]
    for i in range(500):
        now = 1 + i * FRAME
        if i % 45 == 0 and i < 400:
            blocks.append(line(len(blocks) + 1, 5, 68))
            scene.apply(Layout(tuple(blocks), 320, 320), now)
        shot = scene.snapshot(now)
        assert shot.blocks[0].rows[1].opacity == 1
        assert all(a.bottom <= b.top for a, b in pairwise(shot.blocks))
        visible = [bool(b.opacity * r.opacity) for b in shot.blocks for r in b.rows]
        assert visible == sorted(visible, reverse=True)
        assert scene.bursts == 0
    assert all(visible) and shot.camera_y == 0


@pytest.mark.parametrize("foot", [300, 320])
def test_a_late_translation_and_new_caption_share_the_queue_without_a_hole(
    foot: int,
) -> None:
    scene = SceneOrchestrator()
    scene.apply(Layout((line(1), line(2)), 320, foot, initial=True), 0)
    translated = Block(1, 64, (Row((0, 0), 0), Row((1, 0), 32)))
    scene.apply(Layout((translated, line(2), line(3, 5)), 320, 320), 1)
    first: dict[tuple[int, tuple[int, int]], int] = {}
    for i in range(130):
        shot = scene.snapshot(1 + i * FRAME)
        ink = []
        for b in shot.blocks:
            for r in b.rows:
                if r.opacity * b.opacity:
                    ink.append(b.top + r.top)
                    if b.key == 3 or r.id == (1, 0):
                        first.setdefault((b.key, r.id), i * 16)
        assert all(a + 32 <= b + 1e-8 for a, b in pairwise(ink))
        assert 320 - (ink[-1] + 32) < 32
        assert shot.blocks[1].rows[0].opacity == 1
        if len(first) < 2:
            assert shot.blocks[1].top == foot - 32
    assert list(first) == [(1, (1, 0)), *((3, (0, i)) for i in range(5))]
    assert min(b - a for a, b in pairwise(first.values())) >= 80
    assert shot.next_frame_at is None
