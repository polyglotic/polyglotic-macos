"""Activation-readiness regressions for split clause captions (R1, R3, R4, I5, I6)."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from polyglotic_desktop.core.learning.knowing import WordKnowledge
from polyglotic_desktop.core.listening.captions import (
    CaptionKind,
    CaptionUpdate,
    Clause,
    Language,
    WordLink,
)
from polyglotic_desktop.core.listening.display import DisplayOptions, RowKind, WordLinks
from polyglotic_desktop.core.listening.sources import SourceId
from polyglotic_desktop.core.listening.timing import CaptionId
from polyglotic_desktop.core.shared import EntryFacts, EntryId, WordInLine
from polyglotic_desktop.ui_next.views.caption_viewport import TranslationSlots
from polyglotic_desktop.ui_next.views.captions import CaptionLines
from polyglotic_desktop.ui_next.views.scroll import Anchor
from polyglotic_desktop.ui_next.views.surface_display import (
    CaptionLook,
    RowEvidence,
    SurfaceDisplay,
    SurfaceDisplayMode,
)
from polyglotic_desktop.ui_next.views.transcript import Transcript

S = SourceId("S")
A = CaptionId("A")
B = CaptionId("B")
EN = Language("en")
LIVE = CaptionKind.LIVE
DONE = CaptionKind.FINISHED
SECOND = (1 << 63) + 1


def _clock() -> datetime:
    return datetime(2026, 1, 1, tzinfo=UTC)


def _linked(text: str, translation: str, *, link: int = 0) -> Clause:
    return Clause(
        text,
        {EN: translation},
        {EN: (WordLink((0, len(text)), (0, len(translation)), True, link),)},
    )


def _split_lines(keep: int = 10) -> CaptionLines:
    lines = CaptionLines(
        (S,),
        EN,
        keep=keep,
        keep_earlier=4,
        clock=_clock,
        options=DisplayOptions(word_links=WordLinks.HOVER),
        split_clauses=True,
    )
    lines.set_models(True)
    return lines


def _word(entry_id: str, text: str, rank: int) -> WordInLine:
    return WordInLine(0, len(text), EntryFacts(EntryId(entry_id), None, rank, False))


def test_r1_stale_marked_and_retired_key_state_are_rejected_and_cleared() -> None:
    from polyglotic_desktop.ui_next import canvas_host
    from polyglotic_desktop.ui_next.render.caption_marks import CaptionMarks, Panel
    from polyglotic_desktop.ui_next.render.caption_selection import Marked

    lines = _split_lines()
    assert lines.apply(
        CaptionUpdate(
            A,
            S,
            LIVE,
            (_linked("one", "ONE"), _linked("two", "TWO"), _linked("three", "THREE")),
        )
    )
    old_third = lines.lines[2]
    assert old_third.key == 3
    stale_mark = Marked.from_hit(
        SimpleNamespace(word_at=lambda text, idx, lang: (0, len(text))),
        old_third,
        SimpleNamespace(index=0, row=old_third.rows[0]),  # type: ignore[arg-type]
        old_third.rows[0].text,
        0,
    )
    assert stale_mark is not None

    # Shrink retires key 3; regrow reuses key 3 with new text and higher revision.
    assert lines.apply(
        CaptionUpdate(A, S, LIVE, (_linked("one", "ONE"), _linked("two", "TWO")))
    )
    assert lines.retired == (3,)
    assert lines.apply(
        CaptionUpdate(
            A,
            S,
            LIVE,
            (_linked("one", "ONE"), _linked("two", "TWO"), _linked("four", "FOUR")),
        )
    )
    reused_third = lines.lines[2]
    assert reused_third.key == 3
    assert reused_third.revision > old_third.revision
    assert not stale_mark.matches(reused_third)

    marks = CaptionMarks(None)
    marks.set_look(WordLinks.HOVER, Panel("#11151d", "#e9ecf1", "#f2c14e"))
    assert canvas_host.hovered_link_partners(marks, reused_third, stale_mark) == []


def test_r1_frames_clear_retired_drops_arrival_and_correction_entries() -> None:
    from polyglotic_desktop.ui_next.caption.frames import FrameSchedule

    fake_canvas = SimpleNamespace(view=SimpleNamespace(lines=()))
    frames = FrameSchedule(fake_canvas, 0.0, lambda: False)  # type: ignore[arg-type]
    frames._arrived = {1: 10.0, 3: 10.0}
    frames._corrections = {1: (("a",), 10.0), 3: (("b",), 10.0)}

    frames.clear_retired((3,))
    assert frames._arrived == {1: 10.0}
    assert set(frames._corrections) == {1}


def test_r4_split_lines_with_pair_zero_stay_isolated_in_surface_display() -> None:
    lines = _split_lines()
    assert lines.apply(
        CaptionUpdate(
            A,
            S,
            DONE,
            (_linked("casa", "house", link=0), _linked("perro", "dog", link=0)),
        )
    )
    line_known, line_unknown = lines.lines
    base = CaptionLook(word_links=WordLinks.COLOURS)
    display = SurfaceDisplay(base).choose(SurfaceDisplayMode.WORD_LINKS)
    model = WordKnowledge.by_line(500)
    w_known = _word("w-casa", "casa", 100)
    w_unknown = _word("w-perro", "perro", 900)

    proj_known = display.project(
        line_known.rows,
        (RowEvidence(model, (w_known,)), None),
    )
    proj_unknown = display.project(
        line_unknown.rows,
        (RowEvidence(model, (w_unknown,)), None),
    )

    assert proj_known.pairs == set()
    assert proj_unknown.pairs == {(0, 0)}


def test_i5_transcript_captions_kept_and_counts_use_parent_captions() -> None:
    lines = _split_lines(keep=2)
    transcript = Transcript(S, EN, clock=_clock)
    transcript.captions = lines
    assert lines.apply(
        CaptionUpdate(A, S, DONE, (_linked("one", "ONE"), _linked("two", "TWO")))
    )
    assert lines.apply(CaptionUpdate(B, S, DONE, (_linked("three", "THREE"),)))
    assert lines.apply(
        CaptionUpdate(CaptionId("C"), S, DONE, (_linked("four", "FOUR"),))
    )

    kept = transcript.captions_kept()
    assert [c.caption_id for c in kept] == [A, B, CaptionId("C")]
    assert all(not c.caption_id.startswith("~c") for c in kept)
    assert transcript.kept == 3
    assert transcript.foot().earlier == 1


def test_i6_retired_key_transition_target_matches_scroll_anchor() -> None:
    lines = _split_lines()
    assert lines.apply(
        CaptionUpdate(
            A,
            S,
            LIVE,
            (_linked("one", "ONE"), _linked("two", "TWO"), _linked("three", "THREE")),
        )
    )
    lines.scroll.anchor = Anchor(3, -4.0)
    assert lines.apply(
        CaptionUpdate(A, S, LIVE, (_linked("one", "ONE"), _linked("two", "TWO")))
    )
    assert lines.retired == (3,)
    assert lines.scroll.anchor == Anchor(2, -4.0)
    assert lines.transition_target(3) == 2


def test_r3_large_int64_key_survives_qt_selection_and_translation_slots() -> None:
    from PySide6.QtWidgets import QApplication

    from polyglotic_desktop.ui_next import canvas_host
    from polyglotic_desktop.ui_next.render.caption_marks import CaptionMarks, Panel
    from polyglotic_desktop.ui_next.render.caption_selection import Marked

    app = QApplication.instance() or QApplication([])
    assert app is not None

    lines = _split_lines()
    assert lines.apply(CaptionUpdate(A, S, DONE, (_linked("one", "ONE"),)))
    assert lines.apply(CaptionUpdate(B, S, DONE, (Clause("two", {}),)))
    second_line = lines.lines[-1]
    assert second_line.key == SECOND

    mark = Marked(second_line.key, 0, 0, 3, revision=second_line.revision)
    assert mark.matches(second_line)
    marks = CaptionMarks(None)
    marks.set_look(WordLinks.HOVER, Panel("#11151d", "#e9ecf1", "#f2c14e"))
    assert canvas_host.hovered_link_partners(marks, second_line, mark) == []

    slots = TranslationSlots()
    reserved = slots.reserve(
        second_line.key,
        [(0, "two")],
        live=False,
        translated=False,
        newest=second_line.key,
        now=1.0,
        wait=2.0,
        shared=False,
        height=20.0,
        room=lambda: 18.0,
        reduced_motion=True,
    )
    assert reserved is not None
    assert SECOND in slots.slots

    assert second_line.rows[0].kind is RowKind.ORIGINAL
    with pytest.raises(OverflowError):
        SECOND.to_bytes(8, "big", signed=True)
    assert (
        replace(mark, revision=second_line.revision + 1).matches(second_line) is False
    )
