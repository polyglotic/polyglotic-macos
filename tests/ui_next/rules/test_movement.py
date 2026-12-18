"""The movement family's rules, each held on a real window at 60 Hz.

Every test here pins one rule of `rules.toml` (`@pins`) or is that rule's
planted break (`@breaks`): the same replay with one fault put into the
running display, which the rule's property must see. The whole matrix is
judged by `python -m tools.scene_replay judge`; these are the quick cases.
"""

from itertools import pairwise
from unittest.mock import patch

import pytest
from PySide6.QtWidgets import QApplication
from tools.scene_replay import drive, plants, properties, streams
from tools.scene_replay.frames import UNIT, Frame
from tools.scene_replay.rulebook import breaks, pins

from polyglotic_desktop.ui_next.views.cards import GLIDE_FASTEST
from polyglotic_desktop.ui_next.views.scene_orchestrator import SceneOrchestrator


def replay(stream: str, setup: str, plant: str | None = None) -> list[Frame]:
    with plants.planted(plant):
        return list(drive.play(streams.load(stream), drive.Setup.named(setup)))


FALLS = [
    ("rules/revised-shorter", "panel+narrow"),
    ("rules/revised-shorter", "panel+narrow+paired"),
    ("rules/revised-shorter", "joined+narrow"),
    ("rules/revised-shorter", "transcript+narrow"),
    ("rules/grows-a-second-line", "panel+readings+narrow"),
    ("lines/a", "panel"),
    ("lines/motion", "panel+narrow+paired"),
    ("rebuild/finished_replaces_live", "panel"),
]


@pins("movement.words-never-fall")
@pytest.mark.parametrize(("stream", "setup"), FALLS)
def test_words_never_fall(qapp: QApplication, stream: str, setup: str) -> None:
    frames = replay(stream, setup)
    assert any(frame.rows for frame in frames)
    assert properties.never_fall(frames) == []


@breaks("movement.words-never-fall")
@pytest.mark.parametrize("setup", ["panel+narrow", "joined+narrow"])
def test_a_one_frame_fall_is_seen(qapp: QApplication, setup: str) -> None:
    broken = properties.never_fall(replay("rules/revised-shorter", setup, "fall"))
    assert broken, "a planted 3 px fall for one frame went unseen"
    assert "fell" in broken[0].what


SIDEWAYS = [
    ("rules/grows-a-second-line", "panel+narrow"),
    ("rules/grows-a-second-line", "panel+narrow+paired"),
    ("rules/revised-shorter", "panel+narrow"),
    ("lines/a", "panel"),
    ("lines/a", "transcript"),
]


@pins("movement.no-sideways-slide")
@pytest.mark.parametrize(("stream", "setup"), SIDEWAYS)
def test_no_row_slides_sideways(qapp: QApplication, stream: str, setup: str) -> None:
    assert properties.no_sideways_slide(replay(stream, setup)) == []


@breaks("movement.no-sideways-slide")
def test_a_row_sliding_in_from_the_right_is_seen(qapp: QApplication) -> None:
    broken = properties.no_sideways_slide(
        replay("rules/grows-a-second-line", "panel+narrow", "slide")
    )
    assert broken, "959's slide from the right, planted, went unseen"


GLIDES = [
    ("lines/a", "panel"),
    ("lines/b", "panel"),
    ("lines/a", "joined"),
    ("lines/c", "panel+narrow"),
    ("rules/grows-a-second-line", "panel+narrow"),
    ("rebuild/two_speakers", "panel"),
]


@pins("movement.the-approved-glide")
def test_the_glides_top_speed_is_the_one_the_rulebook_states() -> None:
    assert GLIDE_FASTEST.value == properties.GLIDE_FASTEST


@pins("movement.the-approved-glide")
@pytest.mark.parametrize(("stream", "setup"), GLIDES)
def test_rows_glide_and_never_jump(qapp: QApplication, stream: str, setup: str) -> None:
    frames = replay(stream, setup)
    assert properties.approved_glide(frames) == []


@pins("movement.the-approved-glide")
def test_rows_glide_when_a_word_moves_to_the_next_row(qapp: QApplication) -> None:
    frames = replay("lines/motion", "panel+narrow+paired")
    assert properties.approved_glide(frames) == []


@breaks("movement.the-approved-glide")
@pytest.mark.parametrize("stream", ["lines/a", "lines/b"])
def test_the_old_step_is_seen_as_a_jump(qapp: QApplication, stream: str) -> None:
    broken = properties.approved_glide(replay(stream, "panel", "step"))
    assert broken and "jump" in broken[0].what


@pins("movement.a-burst-settles-at-once")
def test_a_burst_too_tall_to_follow_settles_at_once(qapp: QApplication) -> None:
    frames = replay("lines/m", "panel")
    assert any(frame.bursts for frame in frames), (
        "the fixture no longer sends more captions together than the window can follow"
    )


@breaks("movement.a-burst-settles-at-once")
def test_a_burst_left_unsettled_is_seen(qapp: QApplication) -> None:
    def leave_moving(_scene: SceneOrchestrator, now: float) -> None:
        pass

    with patch.object(SceneOrchestrator, "_settle_burst", leave_moving):
        frames = replay("lines/m", "panel")
    assert not any(frame.bursts for frame in frames), (
        "the planted break did not stop the burst being settled"
    )


@pins("movement.a-new-row-waits-then-fades-in")
@pytest.mark.parametrize(
    "setup", ["panel+narrow", "panel+readings+narrow", "joined+narrow"]
)
def test_a_second_line_waits_then_fades_in_where_it_stays(
    qapp: QApplication, setup: str
) -> None:
    frames = replay("rules/grows-a-second-line", setup)
    fading = [row for frame in frames for row in frame.rows if 0 < row.opacity < 64]
    assert fading, "no row faded in: the stream no longer carries on to a second line"
    assert properties.waits_then_fades(frames) == []


@pins("movement.a-new-row-waits-then-fades-in")
def test_a_captions_second_part_waits_too(qapp: QApplication) -> None:
    """The new part enters original first, followed by its translation."""
    frames = replay("lines/a", "panel")
    assert properties.waits_then_fades(frames) == []
    first = {
        kind: next(
            f.n
            for f in frames
            for r in f.rows
            if r.clause == 1 and r.kind == kind and r.opacity > 0
        )
        for kind in ("original", "translation")
    }
    assert first["translation"] - first["original"] >= 4


NEW_PARTS = [
    ("lines/a", "joined"),
    ("lines/b", "panel+readings"),
    ("lines/d", "panel+narrow"),
    ("lines/d", "panel+paired"),
    ("lines/e", "joined+narrow+paired"),
    ("lines/j", "panel"),
    ("lines/e", "panel+readings+narrow"),
]


@pins("movement.a-new-row-waits-then-fades-in")
@pytest.mark.parametrize(("stream", "setup"), NEW_PARTS)
def test_a_new_part_waits_in_every_arrangement(
    qapp: QApplication, stream: str, setup: str
) -> None:
    assert properties.waits_then_fades(replay(stream, setup)) == []


@breaks("movement.a-new-row-waits-then-fades-in")
def test_a_second_line_drawn_at_once_is_seen(qapp: QApplication) -> None:
    broken = properties.waits_then_fades(
        replay("rules/grows-a-second-line", "panel+narrow", "no-wait")
    )
    assert broken and "overlaps" in broken[0].what


@breaks("movement.a-new-row-waits-then-fades-in")
def test_a_second_part_drawn_at_once_is_seen(qapp: QApplication) -> None:
    broken = properties.waits_then_fades(replay("lines/a", "panel", "no-wait"))
    assert broken and "overlaps" in broken[0].what


STRESS = [
    "rebuild/join_two_visible_captions",
    "rebuild/clause_resegmentation",
    "rebuild/provisional_to_finished_burst",
    "rebuild/two_speaker_interleave_late_translation",
]
"""The streams that press the display: joins, clauses splitting and merging,
finishing beside new arrivals, two speakers and late translations."""

REFADES = [
    *((stream, "panel") for stream in STRESS),
    *((stream, "joined+narrow") for stream in STRESS),
    ("lines/a", "panel"),
    ("rules/grows-a-second-line", "panel+narrow"),
]


@pins("movement.existing-text-never-refades")
@pytest.mark.parametrize(("stream", "setup"), REFADES)
def test_text_shown_in_full_never_fades_again(
    qapp: QApplication, stream: str, setup: str
) -> None:
    """Through joins, finishing and late translations; and where a caption's
    own revision gives words a new line or part, which waits (`lines/a`,
    `rules/grows-a-second-line`)."""
    frames = replay(stream, setup)
    assert any(row.opacity == UNIT for frame in frames for row in frame.rows)
    assert properties.existing_text_never_refades(frames) == []


@breaks("movement.existing-text-never-refades")
@pytest.mark.parametrize("stream", ["rebuild/finished_replaces_live", "lines/a"])
def test_rows_shown_again_from_nothing_are_seen(
    qapp: QApplication, stream: str
) -> None:
    broken = properties.existing_text_never_refades(replay(stream, "panel", "rewait"))
    assert broken, "rows planted to wait again after a revision went unseen"


CLIPS = [
    *((stream, "panel+narrow") for stream in STRESS),
    *((stream, "joined") for stream in STRESS),
    ("lines/m", "panel"),
]


@pins("movement.no-bottom-clip-at-rest")
@pytest.mark.parametrize(("stream", "setup"), CLIPS)
def test_nothing_rests_past_the_foot(
    qapp: QApplication, stream: str, setup: str
) -> None:
    frames = replay(stream, setup)
    assert any(a.rows and a.rows == b.rows for a, b in pairwise(frames)), (
        "never at rest"
    )
    assert properties.no_bottom_clip_at_rest(frames) == []


@breaks("movement.no-bottom-clip-at-rest")
@pytest.mark.parametrize("setup", ["panel", "panel+narrow+paired"])
def test_rows_resting_past_the_foot_are_seen(qapp: QApplication, setup: str) -> None:
    broken = properties.no_bottom_clip_at_rest(
        replay("rebuild/two_speakers", setup, "sink")
    )
    assert broken and "past the foot" in broken[0].what


JOINS = [
    (stream, setup)
    for stream in ("rebuild/join_two_visible_captions", "rebuild/clause_resegmentation")
    for setup in ("panel", "panel+narrow+paired", "joined")
]


@pins("movement.no-block-vanishes-on-join")
@pytest.mark.parametrize(("stream", "setup"), JOINS)
def test_a_caption_on_screen_never_goes_and_comes_back(
    qapp: QApplication, stream: str, setup: str
) -> None:
    frames = replay(stream, setup)
    assert properties.no_block_vanishes_on_join(frames) == []


@pins("movement.no-block-vanishes-on-join")
def test_a_caption_joined_into_another_goes_for_good(qapp: QApplication) -> None:
    """The join stream's second caption leaves as it joins the first."""
    frames = replay("rebuild/join_two_visible_captions", "panel")
    seen = [{row.key for row in frame.rows} for frame in frames]
    gone = {key for keys in seen for key in keys} - seen[-1]
    assert gone, "no caption joined into another"
    assert properties.no_block_vanishes_on_join(frames) == []


@breaks("movement.no-block-vanishes-on-join")
@pytest.mark.parametrize("setup", ["panel", "joined"])
def test_a_caption_left_out_for_a_few_frames_is_seen(
    qapp: QApplication, setup: str
) -> None:
    broken = properties.no_block_vanishes_on_join(
        replay("rebuild/join_two_visible_captions", setup, "drop")
    )
    assert broken and "came back" in broken[0].what
