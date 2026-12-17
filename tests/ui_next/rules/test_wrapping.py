"""The wrapping family's rules, each held on a real window (see
`test_movement.py` for how a rule's test and its planted break are marked)."""

from typing import Any
from unittest.mock import patch

import pytest
from PySide6.QtWidgets import QApplication
from tools.scene_replay import drive, plants, properties, streams
from tools.scene_replay.frames import Frame
from tools.scene_replay.rulebook import breaks, pins

from polyglotic_desktop.ui_next.views.flow import Flow


def replay(stream: str, setup: str, plant: str | None = None) -> list[Frame]:
    with plants.planted(plant):
        return list(drive.play(streams.load(stream), drive.Setup.named(setup)))


SINGLE = [
    "panel+narrow",
    "panel+narrow+paired",
    "panel+readings+narrow",
    "joined+narrow",
]


@pins("wrapping.every-row-is-a-single-line")
@pytest.mark.parametrize("setup", SINGLE)
def test_every_row_is_a_single_line(qapp: QApplication, setup: str) -> None:
    frames = replay("rules/one-long-line", setup)
    assert any(frame.rows for frame in frames)
    assert properties.single_line(frames) == []


@pins("wrapping.every-row-is-a-single-line")
def test_a_long_caption_carries_on_in_rows_of_its_own(qapp: QApplication) -> None:
    last = replay("rules/one-long-line", "panel+narrow")[-1]
    originals = [row for row in last.rows if row.kind == "original"]
    assert len(originals) > 1, "the caption fits one row: the stream is too short"
    assert len({row.top for row in originals}) == len(originals)


@pins("wrapping.every-row-is-a-single-line")
def test_the_transcript_is_where_a_row_does_wrap(qapp: QApplication) -> None:
    """A long Transcript line continues in separate composed rows."""
    frames = replay("rules/one-long-line", "transcript+narrow")
    originals = [row for row in frames[-1].rows if row.kind == "original"]
    assert len(originals) > 1
    assert len({row.key for row in originals}) == 1
    assert len({row.top for row in originals}) == len(originals)
    assert properties.single_line(frames) == []


@breaks("wrapping.every-row-is-a-single-line")
def test_a_row_left_wrapped_is_seen(qapp: QApplication) -> None:
    broken = properties.single_line(
        replay("rules/one-long-line", "panel+narrow", "wrap")
    )
    assert broken and "lines" in broken[0].what


def _rebroken(
    frames: list[Frame], *, line: int | None = 1, kind: str = "original"
) -> list[tuple[int, tuple[object, ...]]]:
    """Surviving characters whose newest layout puts them on another row
    (`line` None: any caption's)."""
    found = []
    before: dict[tuple[object, ...], int] = {}
    for frame in frames:
        now: dict[tuple[object, ...], int] = {
            (
                row.surface,
                row.key,
                row.kind,
                row.clause,
                char.index,
                char.glyph,
            ): row.visual
            for row in frame.rows
            if row.opacity > 0
            and (line is None or row.key == line)
            and row.kind == kind
            for char in row.chars
        }
        for key in before.keys() & now.keys():
            if before[key] != now[key]:
                found.append((frame.n, key))
        before = now
    return found


@pins("wrapping.live-breaks-follow-the-newest-text")
@pytest.mark.parametrize("setup", ["panel+narrow+paired", "joined+narrow+paired"])
def test_a_live_captions_breaks_follow_its_newest_text(
    qapp: QApplication, setup: str
) -> None:
    assert not _rebroken(replay("lines/motion", setup), line=None)


@breaks("wrapping.live-breaks-follow-the-newest-text")
def test_frozen_live_breaks_are_seen(qapp: QApplication) -> None:
    """Removing the retained breaks must move previously shown words."""
    real = Flow.compose

    def refit(self: Flow, *args: Any, **kwargs: Any) -> Any:
        kwargs["frozen"] = None
        return real(self, *args, **kwargs)

    with patch.object(Flow, "compose", refit):
        frames = replay("lines/motion", "panel+narrow+paired")
    assert _rebroken(frames, line=None)
