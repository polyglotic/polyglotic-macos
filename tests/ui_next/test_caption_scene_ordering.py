"""Live revisions share one ordered page, even when several precede a paint."""

from collections.abc import Iterator
from dataclasses import replace
from itertools import groupby, pairwise
from unittest.mock import patch

import pytest
import shiboken6
from PySide6.QtWidgets import QApplication
from tests.ui_next.test_arrivals import FRAME, Clock, opened
from tests.ui_next.test_words_never_fall import EN, update
from tools.recorded_captions import MIC

from polyglotic_desktop.core.listening.captions import CaptionKind, Clause
from polyglotic_desktop.core.listening.continuations import CaptionGroups
from polyglotic_desktop.core.listening.display import LongLines, RowKind
from polyglotic_desktop.ui_next.caption_window import CaptionWindow
from polyglotic_desktop.ui_next.views.caption_window import CaptionLook
from polyglotic_desktop.ui_next.views.captions import CaptionLines, Line
from polyglotic_desktop.ui_next.views.scene_orchestrator import (
    Block,
    Layout,
    Reveal,
    SceneOrchestrator,
)


def _parent_id(view: CaptionLines, line: Line) -> str:
    parents = view.parent_captions_of([line])
    return str(parents[0].caption_id if parents else line.caption_id)


def test_simultaneous_arrivals_follow_history_even_with_unordered_keys() -> None:
    scene = SceneOrchestrator()
    keys = [9, 4, 7]
    scene.apply(Layout(tuple(Block(k, 40) for k in keys), 240, 240), 1)
    schedule = list(scene.arrivals.values())
    assert list(scene.arrivals) == keys
    assert all(a.start < b.start for a, b in pairwise(schedule))
    assert not any(b.opacity for b in scene.snapshot(1).blocks)
    for n, reveal in enumerate(schedule, 1):
        assert [
            b.key for b in scene.snapshot(reveal.start + FRAME / 2).blocks if b.opacity
        ] == keys[:n]
    assert all(b.opacity == 1 for b in scene.snapshot(2).blocks)
    assert list(scene.arrivals.values()) == schedule


def test_crossing_sources_are_read_simultaneously_and_expire() -> None:
    scene = SceneOrchestrator()
    scene.apply(Layout((Block(1, 30), Block(2, 30)), 90, 90, initial=True), 0)
    scene.apply(
        Layout((Block(2, 30, replaces=(1,)), Block(3, 30, replaces=(2,))), 90, 90), 1
    )
    assert [(b.key, b.top) for b in scene.snapshot(1).blocks] == [(2, 30), (3, 60)]
    scene.apply(Layout((), 90, 90), 2)
    assert not scene.tops and not scene.arrivals and not scene.reveals


@pytest.fixture
def live(qapp: QApplication) -> Iterator[tuple[CaptionWindow, Clock]]:
    clock = Clock()
    with patch(
        "polyglotic_desktop.ui_next.caption_window.reduced_motion", return_value=False
    ):
        window = opened(
            qapp, clock, captions=0, look=CaptionLook(preview=True), show_mic=True
        )
        try:
            window.view.set_settle_after(120)
            window.resize(410, 650)
            qapp.processEvents()
            yield window, clock
        finally:
            window.close()
            shiboken6.delete(window)


def frames(
    window: CaptionWindow, clock: Clock, expected: list[str], count: int
) -> None:
    for _ in range(count):
        clock.now += FRAME
        window._tick()
        window.canvas.repaint()
        placed = window.canvas.placed
        ids = [
            cid
            for cid, _ in groupby(_parent_id(window.view, ln) for ln, _, _ in placed)
        ]
        assert ids == [cid for cid in expected if cid in ids]
        seen = set()
        boxes = []
        for line, laid, rect in placed:
            for row in laid.rows:
                identity = (line.key, row.row.kind, row.row.clause, row.visual_line)
                assert identity not in seen
                seen.add(identity)
                if row.opacity and row.layout.lineCount():
                    boxes.append(
                        row.layout.lineAt(0)
                        .naturalTextRect()
                        .translated(rect.x(), rect.y() + row.top)
                    )
        for above, below in pairwise(boxes):
            assert above.top() <= below.top()
            assert above.intersected(below).height() <= 1 / 32
    assert [
        cid
        for cid, _ in groupby(_parent_id(window.view, ln) for ln in window.view.lines)
    ] == expected


@pytest.mark.parametrize("mode", LongLines)
def test_preview_revisions_across_you_then_late_translation(
    live: tuple[CaptionWindow, Clock], mode: LongLines
) -> None:
    window, clock = live
    window.set_line_choices(replace(window.line_choices, long_lines=mode))
    first = update("remote", "One lake.")
    assert window.receive(first)
    frames(window, clock, ["remote"], 90)
    key = window.view.lines[0].key
    assert (
        window.view.lines[0].provisional
        and window.frames.age_of(key, clock.now) is None
    )
    mine = replace(update("you", "Two rivers."), source_id=MIC)
    assert window.receive(mine)
    frames(window, clock, ["remote", "you"], 10)
    for established, text in [
        (3, "One clear lake beyond the mountain and the town."),
        (0, "A lake."),
        (6, "A lake at the foot of the mountain in the valley."),
    ]:
        assert window.receive(
            replace(first, clauses=(Clause(text),), established=established)
        )
        frames(window, clock, ["remote", "you"], 4)
    finished = update("remote", text, kind=CaptionKind.FINISHED)
    assert window.receive(finished)
    assert window.frames.age_of(key, clock.now) == 0
    assert window.arriving
    assert window.receive(
        replace(finished, clauses=(Clause(text, {EN: "A quiet lake."}),))
    )
    assert window.receive(replace(mine, kind=CaptionKind.FINISHED))
    frames(window, clock, ["remote", "you"], 180)
    assert not window.arriving
    assert [line.by_you for line, _, _ in window.canvas.placed] == [False, True]
    assert (
        "".join(
            row.row.text
            for _, laid, _ in window.canvas.placed
            for row in laid.rows
            if row.row.kind is RowKind.TRANSLATION and row.opacity == 1
        )
        == "A quiet lake."
    )


def test_settled_rewrite_and_translation_before_the_same_paint(
    live: tuple[CaptionWindow, Clock],
) -> None:
    window, clock = live
    window.view.set_settle_after(0)
    assert window.receive(update("remote", "We walked to this"))
    frames(window, clock, ["remote"], 90)
    assert window.receive(replace(update("you", "Here."), source_id=MIC))
    assert window.receive(update("remote", "He went to this door and"))
    assert window.view.lines[0].rows[0].text.startswith("We walked to this door and")
    assert window.receive(
        update(
            "remote",
            "We walked to this door and",
            "The red door.",
            kind=CaptionKind.FINISHED,
        )
    )
    frames(window, clock, ["remote", "you"], 150)
    first, mine = window.canvas.placed
    assert mine[0].by_you
    rows = first[1].rows
    assert "".join(r.row.text for r in rows if r.row.kind is RowKind.ORIGINAL) == (
        "We walked to this door and"
    )
    assert "".join(r.row.text for r in rows if r.row.kind is RowKind.TRANSLATION) == (
        "The red door."
    )


def test_join_keeps_the_earliest_place_when_the_later_id_survives(
    live: tuple[CaptionWindow, Clock],
) -> None:
    window, clock = live
    first = update("first", "North")
    second = update("second", "South")
    for packet in (first, replace(update("you", "Here."), source_id=MIC), second):
        assert window.receive(packet)
    frames(window, clock, ["first", "you", "second"], 130)
    a, mine, b = window.view.lines
    assert window.receive(
        replace(
            update("second", "North South", kind=CaptionKind.FINISHED),
            replaces=(first.caption_id,),
        )
    )
    assert [line.key for line in window.view.lines] == [a.key, mine.key]
    assert window.canvas._scene.blocks[0].replaces == (a.key, b.key)
    frames(window, clock, ["second", "you"], 90)
    assert [line.key for line, _, _ in window.canvas.placed] == [a.key, mine.key]


def test_continuation_releases_child_once_across_you(
    live: tuple[CaptionWindow, Clock],
) -> None:
    window, clock = live
    done = CaptionKind.FINISHED
    groups = CaptionGroups(window.view._history, lambda _cid: None)
    first = update("first", "North", kind=done)
    second = update("child", "South")
    mine = replace(update("you", "Here.", kind=done), source_id=MIC)
    for packet in (first, mine, second):
        assert window.receive(packet)
    frames(window, clock, ["first", "you", "child"], 100)
    initial = [line.key for line in window.view.lines]
    joined = replace(
        update("child", "North South", kind=done), continues=first.caption_id
    )
    for packet in groups.project(joined):
        assert window.receive(packet)
    assert [line.key for line in window.view.lines] == initial[:2]
    carried = initial[2]
    assert carried in window.canvas._scene.blocks[0].replaces
    frames(window, clock, ["first", "you"], 5)
    assert carried in window.canvas._scene.blocks[0].replaces
    for packet in groups.project(update("child", "South again.", kind=done)):
        assert window.receive(packet)
    assert all(carried not in b.replaces for b in window.canvas._scene.blocks)
    assert window.view.lines[-1].key not in initial
    frames(window, clock, ["first", "you", "child"], 150)
    assert [
        cid
        for cid, _ in groupby(
            _parent_id(window.view, line) for line, _, _ in window.canvas.placed
        )
    ] == [
        "first",
        "you",
        "child",
    ]
    assert window.receive(update("child", "South again.", "Afterwards.", kind=done))
    frames(window, clock, ["first", "you", "child"], 100)
    assert any(
        row.row.text == "Afterwards." and row.opacity == 1
        for _, laid, _ in window.canvas.placed
        for row in laid.rows
    )


def test_late_join_dims_by_display_order_even_with_unordered_keys(
    live: tuple[CaptionWindow, Clock], monkeypatch: pytest.MonkeyPatch
) -> None:
    from tests.ui_next.test_newest_line_brighter import _inks

    window, clock = live
    history = window.view._history
    groups = CaptionGroups(history, lambda _cid: None)
    done = CaptionKind.FINISHED
    first = update("first", "North", kind=done)
    mine = replace(update("you", "Here.", kind=done), source_id=MIC)
    # The joined caption keeps its earliest identity, even if keys run backwards.
    with patch.object(history, "_keys", iter((9, 4, 12))):
        for packet in (first, mine, update("child", "South")):
            assert window.receive(packet)
        joined = replace(
            update("child", "North South", kind=done), continues=first.caption_id
        )
        for packet in groups.project(joined):
            assert window.receive(packet)
    clock.now += 5
    frames(window, clock, ["first", "you"], 2)
    assert [line.key for line in window.view.lines] == [9, 4]
    drawn = _inks(window, monkeypatch)
    assert 0 < drawn[9].alpha < 1
    assert drawn[4].alpha == drawn[4].translation_alpha == 1


def test_a_burst_releases_held_rows_before_the_next_paint(
    live: tuple[CaptionWindow, Clock],
) -> None:
    window, clock = live
    assert window.receive(update("first", "North"))
    canvas = window.canvas
    row = next(iter(canvas.at_rest))
    canvas._scene.reveals[row] = Reveal(1, clock.now, clock.now + 1, clock.now + 2)
    assert canvas._wrap_fades == {row: None}
    assert window.receive(update("second", "North and south. " * 50))
    assert window.receive(update("third", "More text. " * 50))
    assert canvas.bursts == 1
    assert row in canvas.at_rest
    assert not canvas._wrap_fades
    assert not canvas._scene.reveals
