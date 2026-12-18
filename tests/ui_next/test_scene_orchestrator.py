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
    RowId,
    SceneOrchestrator,
    row_tokens,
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


def words(row_id: RowId, top: float, text: str, start: int = 0) -> Row:
    return Row(row_id, top, length=len(text), start=start, tokens=row_tokens(text))


def test_row_tokens_hash_words_and_characters_but_not_punctuation() -> None:
    assert row_tokens("Hello, World") == row_tokens("hello world…")
    assert row_tokens("hello world") != row_tokens("world hello")
    assert len(row_tokens("我们周末，好不好？")) == 7
    assert row_tokens("我们") == row_tokens("我 们")
    assert row_tokens("好、不好。「行」") == row_tokens("好不好行")
    assert len(row_tokens("ありがとう 한국어 ok")) == 9
    assert row_tokens("... — !?") == ()
    assert all(0 <= t < 2**32 for t in row_tokens("we could go out"))


@pytest.mark.parametrize("key", [1, 3], ids=["first-key", "new-key"])
@pytest.mark.parametrize("edited", [False, True], ids=["same", "edited"])
def test_a_join_keeps_both_captions_shown_and_reveals_only_new_words(
    key: int, edited: bool
) -> None:
    scene = SceneOrchestrator()
    first = Block(
        1,
        64,
        (words((0, 0), 0, "we could go out"), words((1, 0), 32, "on pourrait sortir")),
    )
    second = Block(
        2, 64, (words((0, 0), 0, "this weekend"), words((1, 0), 32, "ce week-end"))
    )
    page = Layout((first, second), 400, 400, gap=8, entry_gap=18)
    scene.apply(replace(page, initial=True), 0)
    joined = Block(
        key,
        192,
        (
            words((0, 0), 0, "we could go out" + "," * edited),
            words((0, 1), 32, "this weekend" + ", together" * edited, start=16),
            words((0, 2), 64, "and eat dinner", start=40),
            words((1, 0), 96, "on pourrait sortir"),
            words((1, 1), 128, "ce week-end" + " ensemble" * edited, start=19),
            words((1, 2), 160, "et dîner", start=40),
        ),
        replaces=(1, 2),
    )
    before = {
        (b.key, r.id): b.top + r.anchor
        for b in scene.snapshot(1).blocks
        for r in b.rows
    }
    scene.apply(replace(page, blocks=(joined,)), 1)
    # Where each shown row's words were: its words never fall to reach it.
    was = {
        (0, 0): before[1, (0, 0)],
        (0, 1): before[2, (0, 0)],
        (1, 0): before[1, (1, 0)],
        (1, 1): before[2, (1, 0)],
    }
    fresh: dict[RowId, list[float]] = {(0, 2): [], (1, 2): []}
    for i in range(150):
        shot = scene.snapshot(1 + i * FRAME)
        (block,) = shot.blocks
        assert block.key == key and block.opacity == 1
        for row in block.rows:
            if row.id in was:
                assert row.opacity == 1, (i, row.id)
                y = block.top + row.anchor
                assert y <= was[row.id] + 1e-6, (i, row.id, was[row.id], y)
                was[row.id] = y
            else:
                fresh[row.id].append(row.opacity)
    for seen in fresh.values():
        assert seen[0] == 0 and seen[-1] == 1
        assert any(0 < o < 1 for o in seen)
    assert shot.next_frame_at is None


@pytest.mark.parametrize("edited", [False, True], ids=["same", "edited"])
@pytest.mark.parametrize("measured", ["tokens", "lengths"])
def test_a_join_in_two_parts_keeps_both_captions_shown(
    edited: bool, measured: str
) -> None:
    def row(row_id: RowId, top: float, text: str) -> Row:
        made = words(row_id, top, text)
        return made if measured == "tokens" else replace(made, tokens=())

    scene = SceneOrchestrator()
    first = Block(
        1, 64, (row((0, 0), 0, "we could go out"), row((1, 0), 32, "on pourrait"))
    )
    second = Block(
        2, 64, (row((0, 0), 0, "this weekend"), row((1, 0), 32, "ce week-end"))
    )
    page = Layout((first, second), 400, 400, gap=8, entry_gap=18)
    scene.apply(replace(page, initial=True), 0)
    joined = Block(
        1,
        128,
        (
            row((0, 0), 0, "we could go out"),
            row((1, 0), 32, "on pourrait"),
            row((2, 0), 64, "this weekend" + "!" * edited),
            row((3, 0), 96, "ce week-end" + "!" * edited),
        ),
        replaces=(1, 2),
    )
    scene.apply(replace(page, blocks=(joined,)), 1)
    for i in range(100):
        shot = scene.snapshot(1 + i * FRAME)
        (block,) = shot.blocks
        assert block.opacity == 1
        assert [r.opacity for r in block.rows] == [1, 1, 1, 1], i
    assert shot.next_frame_at is None


@pytest.mark.parametrize(
    "change", ["new-clause", "new-wrap", "first-translation", "own-split"]
)
def test_new_clauses_wraps_and_first_translations_still_reveal(change: str) -> None:
    scene = SceneOrchestrator()
    rows: tuple[Row, ...] = (words((0, 0), 0, "we could go out"),)
    grown: tuple[Row, ...]
    if change != "first-translation":
        rows += (words((1, 0), 32, "on pourrait sortir"),)
    page = Layout((Block(1, 32 * len(rows), rows),), 400, 400, gap=8, entry_gap=18)
    scene.apply(replace(page, initial=True), 0)
    if change == "new-clause":
        grown = (*rows, words((2, 0), 64, "this weekend"), words((3, 0), 96, "ce"))
        fresh = {(2, 0), (3, 0)}
    elif change == "new-wrap":
        wrap = words((0, 1), 32, "this weekend", start=16)
        grown = (rows[0], wrap, replace(rows[1], top=64))
        fresh = {(0, 1)}
    elif change == "first-translation":
        grown = (
            words((0, 0), 0, "we could go"),
            words((1, 0), 32, "on pourrait"),
            words((2, 0), 64, "out"),
            words((3, 0), 96, "sortir"),
        )
        fresh = {(1, 0), (2, 0), (3, 0)}
    else:
        # A caption finishing as two parts isn't a join: its second part waits.
        grown = (
            words((0, 0), 0, "we could"),
            words((1, 0), 32, "on pourrait"),
            words((2, 0), 64, "go out"),
            words((3, 0), 96, "sortir"),
        )
        fresh = {(2, 0), (3, 0)}
    scene.apply(replace(page, blocks=(Block(1, 32 * len(grown), grown),)), 1)
    first = scene.snapshot(1).blocks[0]
    assert {r.id for r in first.rows if r.opacity < 1} == fresh
    last = scene.snapshot(4).blocks[0]
    assert all(r.opacity == 1 for r in last.rows)


def test_finishing_a_shown_caption_below_an_insertion_never_blinks() -> None:
    scene = SceneOrchestrator()
    live = replace(line(2), provisional=True)
    scene.apply(Layout((live,), 400, 400, gap=8, initial=True), 0)
    assert scene.snapshot(0).blocks[0].opacity == 1
    finished = Layout((line(1), line(2)), 400, 400, gap=8)
    scene.apply(finished, 1)
    scene.apply(finished, 1 + FRAME / 3)
    for i in range(100):
        shot = scene.snapshot(1 + i * FRAME / 2)
        below = shot.blocks[1]
        assert below.key == 2 and below.opacity * below.rows[0].opacity == 1, i
    assert scene.snapshot(4).blocks[0].opacity == 1


@pytest.mark.parametrize("measured", ["tokens", "lengths"])
def test_a_join_never_drops_a_shown_word_to_a_lower_row(measured: str) -> None:
    def row(row_id: RowId, top: float, text: str) -> Row:
        made = words(row_id, top, text)
        return made if measured == "tokens" else replace(made, tokens=())

    scene = SceneOrchestrator()
    first = Block(1, 64, (row((0, 0), 0, "first quartz"), row((1, 0), 32, "here")))
    second = Block(2, 64, (row((0, 0), 0, "last"), row((1, 0), 32, "last")))
    page = Layout((first, second), 400, 400, gap=8, entry_gap=18)
    scene.apply(replace(page, initial=True), 0)
    before = {
        (b.key, r.id): b.top + r.anchor
        for b in scene.snapshot(1).blocks
        for r in b.rows
    }
    # The join moves "quartz" from the first row down to a clause of its own.
    joined = Block(
        1,
        144,
        (
            row((0, 0), 0, "first"),
            row((1, 0), 32, "here"),
            row((2, 0), 72, "quartz"),
            row((3, 0), 104, "last"),
        ),
        replaces=(1, 2),
    )
    scene.apply(replace(page, blocks=(joined,)), 1)
    was = {
        (0, 0): before[1, (0, 0)],
        (1, 0): before[1, (1, 0)],
        (3, 0): before[2, (1, 0)],
    }
    moved: list[float] = []
    for i in range(150):
        (block,) = scene.snapshot(1 + i * FRAME).blocks
        for r in block.rows:
            if r.id in was:
                y = block.top + r.anchor
                assert r.opacity == 1 and y <= was[r.id] + 1e-6, (i, r.id, y)
                was[r.id] = y
            elif r.id == (2, 0):
                moved.append(r.opacity)
    assert moved[0] == 0 and moved[-1] == 1
    assert any(0 < o < 1 for o in moved)


@pytest.mark.parametrize("measured", ["tokens", "lengths"])
@pytest.mark.parametrize("replaces", [(1, 2), (1, 1, 2)], ids=["join", "repeated"])
def test_a_join_reveals_a_new_row_repeating_an_earlier_caption(
    measured: str, replaces: tuple[int, ...]
) -> None:
    def row(row_id: RowId, top: float, text: str) -> Row:
        made = words(row_id, top, text)
        return made if measured == "tokens" else replace(made, tokens=())

    scene = SceneOrchestrator()
    first = Block(
        1, 64, (row((0, 0), 0, "we could go out"), row((1, 0), 32, "on pourrait"))
    )
    second = Block(
        2, 64, (row((0, 0), 0, "this weekend"), row((1, 0), 32, "ce week-end"))
    )
    page = Layout((first, second), 400, 400, gap=8, entry_gap=18)
    scene.apply(replace(page, initial=True), 0)
    joined = Block(
        1,
        192,
        (
            row((0, 0), 0, "we could go out"),
            row((1, 0), 32, "on pourrait"),
            row((2, 0), 64, "this weekend"),
            row((3, 0), 96, "ce week-end"),
            row((4, 0), 128, "we could go"),
            row((5, 0), 160, "on pourrait"),
        ),
        replaces=replaces,
    )
    scene.apply(replace(page, blocks=(joined,)), 1)
    fresh: dict[RowId, list[float]] = {(4, 0): [], (5, 0): []}
    for i in range(150):
        (block,) = scene.snapshot(1 + i * FRAME).blocks
        for r in block.rows:
            if r.id in fresh:
                fresh[r.id].append(r.opacity)
            else:
                assert r.opacity == 1, (i, r.id)
    for seen in fresh.values():
        assert seen[0] < 1 and seen[-1] == 1
        assert any(0 < o < 1 for o in seen)


def test_a_join_lets_shown_words_wait_rather_than_fall() -> None:
    scene = SceneOrchestrator()
    first = Block(
        1, 64, (words((0, 0), 0, "we could go out"), words((1, 0), 32, "on pourrait"))
    )
    second = Block(
        2, 64, (words((0, 0), 0, "this weekend"), words((1, 0), 32, "ce week-end"))
    )
    page = Layout((first, second), 400, 400, gap=8, entry_gap=18)
    scene.apply(replace(page, initial=True), 0)
    (_, old) = scene.snapshot(1).blocks
    # New words above put "this weekend" lower than it was shown.
    joined = Block(
        1,
        160,
        (
            words((0, 0), 0, "we could go out"),
            words((1, 0), 32, "on pourrait"),
            words((2, 0), 64, "and so"),
            words((3, 0), 96, "alors"),
            words((4, 0), 128, "this weekend"),
        ),
        replaces=(1, 2),
    )
    scene.apply(replace(page, blocks=(joined,)), 1)
    (block,) = scene.snapshot(1).blocks
    lower = block.top + block.rows[4].anchor
    assert lower > old.top + old.rows[0].anchor
    assert [r.opacity == 1 for r in block.rows] == [True, True, False, False, False]
    assert all(r.opacity == 1 for r in scene.snapshot(4).blocks[0].rows)


def test_a_cross_speaker_join_waits_for_space_above_an_intervening_caption() -> None:
    """Joining two captions across another speaker keeps the upper caption's
    rows visible while the lower caption's rows wait to clear the intervening
    speaker rather than colliding with it."""
    scene = SceneOrchestrator()
    first = Block(
        1, 64, (words((0, 0), 0, "afternoon home"), words((1, 0), 32, "go home"))
    )
    middle = Block(2, 32, (words((0, 0), 0, "sounds lovely"),))
    third = Block(
        3, 64, (words((0, 0), 0, "evening film"), words((1, 0), 32, "watch a film"))
    )
    page = Layout((first, middle, third), 400, 400, gap=8, entry_gap=18)
    scene.apply(replace(page, initial=True), 0)
    joined = Block(
        1,
        128,
        (
            words((0, 0), 0, "afternoon home"),
            words((1, 0), 32, "go home"),
            words((2, 0), 64, "evening film"),
            words((3, 0), 96, "watch a film"),
        ),
        replaces=(1, 3),
    )
    scene.apply(replace(page, blocks=(joined, middle)), 1.0)
    for i in range(180):
        blocks = scene.snapshot(1.0 + i * FRAME).blocks
        upper, lower = blocks[0], blocks[1]
        assert upper.rows[0].opacity == 1 and upper.rows[1].opacity == 1
        lower_top = lower.top + lower.rows[0].top
        for row in upper.rows:
            if row.opacity > 0:
                assert upper.top + row.top + 32 <= lower_top + 1e-6, (i, row.id)
    assert all(r.opacity == 1 for r in scene.snapshot(5.0).blocks[0].rows)


def test_a_glide_without_waiting_rows_does_not_snap_to_an_expired_deadline() -> None:
    """When a join shifts blocks up with no waiting rows while a glide is
    still active at an expired deadline, the glide moves smoothly rather than
    snapping the entire distance in one frame."""
    scene = SceneOrchestrator()
    first = Block(1, 64, (words((0, 0), 0, "first line"), words((1, 0), 32, "one")))
    second = Block(2, 64, (words((0, 0), 0, "second line"), words((1, 0), 32, "two")))
    third = Block(3, 240, (words((0, 0), 0, "third line"), words((1, 0), 32, "three")))
    page = Layout((first,), 400, 400, gap=8, entry_gap=18)
    scene.apply(replace(page, initial=True), 0.0)
    scene.apply(replace(page, blocks=(first, second)), 0.1)
    scene.apply(replace(page, blocks=(first, second, third)), 0.5)
    deadline = scene._deadline
    assert deadline < float("inf")
    assert scene.motion(deadline).px > 0
    # Grow block 1 at the expired deadline with all rows retained (no waiting rows).
    taller = Block(1, 144, (words((0, 0), 0, "first line"), words((1, 0), 32, "one")))
    scene.apply(replace(page, blocks=(taller, second)), deadline)
    at_start = scene.snapshot(deadline).blocks[0].top
    next_frame = scene.snapshot(deadline + FRAME).blocks[0].top
    assert abs(at_start - next_frame) < 20.0
    assert scene.snapshot(deadline + 3.0).next_frame_at is None


def test_an_overloaded_glide_without_waiting_rows_clears_armed_hurry() -> None:
    """When an update with no waiting rows pushes the glide past the overload
    threshold while a prior hurry deadline is armed, it clears hurry rather
    than snapping the entire distance in one frame."""
    scene = SceneOrchestrator()
    first = Block(1, 64, (words((0, 0), 0, "first line"), words((1, 0), 32, "one")))
    second = Block(2, 64, (words((0, 0), 0, "second line"), words((1, 0), 32, "two")))
    third = Block(3, 500, (words((0, 0), 0, "third line"), words((1, 0), 32, "three")))
    page = Layout((first,), 400, 400, gap=8, entry_gap=18)
    scene.apply(replace(page, initial=True), 0.0)
    scene.apply(replace(page, blocks=(first, second)), 0.1)
    scene.apply(replace(page, blocks=(first, second, third)), 0.5)
    now = scene._deadline - FRAME
    assert scene.motion(now).catching_up
    # Grow block 1 beyond the overload threshold (> 450 px) with all rows retained.
    taller = Block(1, 600, (words((0, 0), 0, "first line"), words((1, 0), 32, "one")))
    scene.apply(replace(page, blocks=(taller, second)), now)
    assert not scene._camera.catching_up
    at_start = scene.snapshot(now).blocks[0].top
    next_frame = scene.snapshot(now + FRAME).blocks[0].top
    assert abs(at_start - next_frame) < 20.0
    assert scene.snapshot(now + 10.0).next_frame_at is None
