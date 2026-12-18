"""The caption scene's run-time tripwire: what it sees, how often it warns,
and that its warnings carry numbers only."""

import logging
from unittest.mock import patch

import pytest
from PySide6.QtWidgets import QApplication
from tools.scene_replay import drive, plants, streams

from polyglotic_desktop.ui_next.views import scene_tripwire
from polyglotic_desktop.ui_next.views.scene_orchestrator import (
    Block,
    Layout,
    PlacedBlock,
    RenderScene,
    Row,
    SceneOrchestrator,
    row_tokens,
)
from polyglotic_desktop.ui_next.views.scene_tripwire import (
    FOOT_SLACK_PX,
    GONE_BLOCKS_KEPT,
    WARN_EVERY_SEC,
    SceneTripwire,
)

TRIPWIRE = scene_tripwire.__name__
SAID = "the secret lake by the quiet town"
MEANT = "una frase privada"
FOOT = 300.0


def scene(*blocks: PlacedBlock, moving: bool = False) -> RenderScene:
    return RenderScene(blocks, 0.0, 1.0 if moving else None, None)


def block(
    key: int, top: float, height: float = 60.0, opacity: float = 1.0, text: str = SAID
) -> PlacedBlock:
    rows = (
        Row((0, 0), 0.0, tokens=row_tokens(text), opacity=opacity),
        Row((1, 0), 30.0, tokens=row_tokens(MEANT)),
    )
    return PlacedBlock(key, top, height, (), 1.0, "visible", rows)


@pytest.fixture
def warnings(caplog: pytest.LogCaptureFixture) -> pytest.LogCaptureFixture:
    caplog.set_level(logging.WARNING, logger=TRIPWIRE)
    return caplog


def check(
    wire: SceneTripwire,
    shown: RenderScene,
    now: float,
    *,
    top: float = 10.0,
    foot: float = FOOT,
    following: bool = True,
    bursts: int = 0,
) -> None:
    wire.check(shown, now=now, top=top, foot=foot, following=following, bursts=bursts)


def test_a_row_shown_in_full_that_fades_again_warns(
    warnings: pytest.LogCaptureFixture,
) -> None:
    wire = SceneTripwire()
    check(wire, scene(block(1, 100)), 1.0)
    check(wire, scene(block(1, 100, opacity=0.4)), 1.1)
    assert wire.tripped == 1
    assert [r.getMessage() for r in warnings.records] == [
        (
            "a caption row shown in full faded again: line 1, row 0.0, opacity 0.400,"
            " 1 block(s)"
        )
    ]


def test_a_burst_or_new_words_may_fade_in(warnings: pytest.LogCaptureFixture) -> None:
    wire = SceneTripwire()
    check(wire, scene(block(1, 100)), 1.0)
    check(wire, scene(block(1, 100, opacity=0.0)), 1.1, bursts=1)
    check(wire, scene(block(1, 100)), 1.2, bursts=1)
    check(wire, scene(block(1, 100, opacity=0.2, text="other words")), 1.3, bursts=1)
    assert wire.tripped == 0
    assert warnings.records == []


def test_a_visible_block_that_vanishes_and_returns_warns(
    warnings: pytest.LogCaptureFixture,
) -> None:
    wire = SceneTripwire()
    check(wire, scene(block(1, 80), block(2, 160)), 1.0)
    check(wire, scene(block(2, 160)), 1.1)
    assert wire.tripped == 0
    check(wire, scene(block(1, 80), block(2, 160)), 1.2)
    assert wire.tripped == 1
    assert [r.getMessage() for r in warnings.records] == [
        "a caption block vanished and returned: line 1, 2 block(s)"
    ]


def test_a_visible_row_that_vanishes_and_returns_warns(
    warnings: pytest.LogCaptureFixture,
) -> None:
    wire = SceneTripwire()
    full = block(1, 80)
    missing_row = PlacedBlock(1, 80.0, 60.0, (), 1.0, "visible", full.rows[1:])
    check(wire, scene(full), 1.0)
    check(wire, scene(missing_row), 1.1)
    assert wire.tripped == 0
    check(wire, scene(full), 1.2)
    assert wire.tripped == 1
    assert [r.getMessage() for r in warnings.records] == [
        "a caption row vanished and returned: line 1, row 0.0, 1 block(s)"
    ]


def test_captions_at_rest_past_the_foot_warn(
    warnings: pytest.LogCaptureFixture,
) -> None:
    wire = SceneTripwire()
    check(wire, scene(block(1, 150), block(2, 250)), 1.0)
    assert [r.getMessage() for r in warnings.records] == [
        (
            "captions at rest reach past the foot: line 2, rect 250.0-310.0 px,"
            " foot 300.0 px, 2 block(s)"
        )
    ]


@pytest.mark.parametrize(
    ("shown", "following"),
    [
        (scene(block(1, 150), block(2, 250), moving=True), True),  # still gliding
        (scene(block(1, 150), block(2, 250)), False),  # scrolled back
        (scene(block(1, 160), block(2, 241)), True),  # within the slack
        (scene(block(2, 200, height=400)), True),  # one caption taller than the room
        (scene(block(1, -300), block(2, 0, height=400)), True),
    ],
)
def test_the_foot_is_judged_at_rest_while_following(
    warnings: pytest.LogCaptureFixture, shown: RenderScene, following: bool
) -> None:
    wire = SceneTripwire()
    check(wire, shown, 1.0, following=following)
    assert wire.tripped == 0
    assert warnings.records == []


def test_one_warning_at_most_every_thirty_seconds(
    warnings: pytest.LogCaptureFixture,
) -> None:
    wire = SceneTripwire()
    past = scene(block(1, 150), block(2, 250))
    for n in range(100):
        check(wire, past, 1.0 + n * 0.25)
    assert WARN_EVERY_SEC.value == 30.0
    assert FOOT_SLACK_PX.value == 2.0
    assert wire.tripped == 100
    assert len(warnings.records) == 1
    check(wire, past, 1.0 + WARN_EVERY_SEC.value)
    assert len(warnings.records) == 2


def test_room_or_following_transition_does_not_false_trip_refade(
    warnings: pytest.LogCaptureFixture,
) -> None:
    wire = SceneTripwire()
    check(wire, scene(block(1, 100)), 1.0, foot=FOOT, following=True)
    # Room resize lets a row fade in without tripping.
    check(
        wire, scene(block(1, 100, opacity=0.3)), 1.1, foot=FOOT + 40.0, following=True
    )
    check(wire, scene(block(1, 100)), 1.2, foot=FOOT + 40.0, following=True)
    # Following -> not following transition lets a row fade in without tripping.
    check(
        wire, scene(block(1, 100, opacity=0.3)), 1.3, foot=FOOT + 40.0, following=False
    )
    assert wire.tripped == 0
    assert warnings.records == []


def test_cross_speaker_block_jump_does_not_false_trip_refade(
    warnings: pytest.LogCaptureFixture,
) -> None:
    """When a cross-speaker join moves a block above an intervening retained
    block, its waiting rows clear the intervening block without tripping."""
    wire = SceneTripwire()
    # Before: [2, 3, 1, 5] — block 1 lies below intervening block 3.
    check(
        wire,
        scene(block(2, 20), block(3, 90), block(1, 160), block(5, 230)),
        1.0,
    )
    # After: [1, 3, 5] — block 1 jumped above block 3 and its row waits at 0.0.
    check(
        wire,
        scene(block(1, 20, opacity=0.0), block(3, 90), block(5, 160)),
        1.1,
    )
    # Row fades back in once clear of block 3.
    check(
        wire,
        scene(block(1, 20, opacity=0.5), block(3, 90), block(5, 160)),
        1.2,
    )
    check(
        wire,
        scene(block(1, 20, opacity=1.0), block(3, 90), block(5, 160)),
        1.3,
    )
    assert wire.tripped == 0
    assert warnings.records == []


def test_gone_blocks_is_bounded_over_long_sessions(
    warnings: pytest.LogCaptureFixture,
) -> None:
    wire = SceneTripwire()
    total = GONE_BLOCKS_KEPT + 20
    for key in range(1, total + 1):
        check(wire, scene(block(key, 80)), float(key))
    assert len(wire._gone_blocks) == GONE_BLOCKS_KEPT
    # Evicted earliest block does not trip; a recently vanished block still does.
    check(wire, scene(block(1, 80), block(total, 160)), float(total + 1))
    assert wire.tripped == 0
    check(
        wire,
        scene(block(total - 1, 80), block(total, 160)),
        float(total + 2),
    )
    assert wire.tripped == 1
    assert "vanished and returned" in warnings.records[-1].getMessage()


def test_single_normal_height_caption_past_the_foot_warns(
    warnings: pytest.LogCaptureFixture,
) -> None:
    wire = SceneTripwire()
    check(wire, scene(block(1, 250, height=60)), 1.0)
    assert wire.tripped == 1
    assert [r.getMessage() for r in warnings.records] == [
        (
            "captions at rest reach past the foot: line 1, rect 250.0-310.0 px,"
            " foot 300.0 px, 1 block(s)"
        )
    ]


def test_warnings_carry_no_words_or_their_fingerprints(
    warnings: pytest.LogCaptureFixture,
) -> None:
    """Scenes from the real orchestrator, made from private words."""
    texts = (SAID, MEANT)
    scenes = SceneOrchestrator()
    rows = tuple(
        Row((side, 0), 30.0 * side, length=len(text), tokens=row_tokens(text))
        for side, text in enumerate(texts)
    )
    scenes.apply(Layout((Block(7, 60.0, rows), Block(8, 60.0, rows)), FOOT, FOOT), 0.0)
    wire = SceneTripwire()
    settled = scenes.snapshot(10.0)
    check(wire, settled, 10.0)
    faded = RenderScene(
        tuple(
            PlacedBlock(b.key, b.top, b.height, (), 0.5, "fading", b.rows)
            for b in settled.blocks
        ),
        0.0,
        None,
        None,
    )
    check(wire, faded, 40.5)
    assert len(warnings.records) == 1
    fingerprints = {token for text in texts for token in row_tokens(text)}
    for record in warnings.records:
        message = record.getMessage()
        assert not any(word in message for text in texts for word in text.split())
        assert all(isinstance(arg, int | float) for arg in record.args or ())
        assert not fingerprints & set(record.args or ())
        assert not any(str(token) in message for token in fingerprints)


def _played(stream: str, setup: str) -> None:
    for _ in drive.play(streams.load(stream), drive.Setup.named(setup)):
        pass


def _tripwire_warnings(caplog: pytest.LogCaptureFixture) -> list[logging.LogRecord]:
    return [r for r in caplog.records if r.name == TRIPWIRE]


def test_a_window_playing_its_captions_never_warns(
    qapp: QApplication, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.WARNING, logger=TRIPWIRE):
        _played("rebuild/join_two_visible_captions", "panel+narrow")
        _played("rebuild/two_speaker_interleave_late_translation", "joined")
    assert _tripwire_warnings(caplog) == []


def test_a_window_whose_shown_rows_fade_again_warns_once(
    qapp: QApplication, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.WARNING, logger=TRIPWIRE), plants.planted("rewait"):
        _played("rebuild/clause_resegmentation", "panel")
    found = _tripwire_warnings(caplog)
    assert len(found) == 1
    assert "faded again" in found[0].getMessage()


def test_a_window_resting_past_its_foot_warns_once(
    qapp: QApplication, caplog: pytest.LogCaptureFixture
) -> None:
    real = SceneOrchestrator._positions

    def sunk(
        self: SceneOrchestrator, layout: Layout, previous: dict[int, PlacedBlock]
    ) -> None:
        real(self, layout, previous)
        for key in self.tops:
            self.tops[key] += plants.SINK_PX

    with (
        caplog.at_level(logging.WARNING, logger=TRIPWIRE),
        patch.object(SceneOrchestrator, "_positions", sunk),
    ):
        _played("rebuild/two_speakers", "panel")
    found = _tripwire_warnings(caplog)
    assert len(found) == 1
    assert "past the foot" in found[0].getMessage()
