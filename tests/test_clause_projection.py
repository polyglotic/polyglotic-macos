"""Clause projection through the same parent histories the feed and views use."""

import sys
from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, datetime
from types import FrameType
from unittest.mock import Mock

import pytest

from polyglotic_desktop.app.listening.caption_feed import (
    CaptionSessionRecord,
    CaptionTools,
    CaptionWordSplit,
)
from polyglotic_desktop.core.listening.captions import (
    CaptionKind,
    CaptionUpdate,
    Clause,
    Language,
    SpeechTimes,
    WordLink,
    WordTime,
)
from polyglotic_desktop.core.listening.clause_projection import ClauseDelta
from polyglotic_desktop.core.listening.continuations import CaptionGroups
from polyglotic_desktop.core.listening.display import DisplayOptions, WordLinks
from polyglotic_desktop.core.listening.history import CaptionHistory
from polyglotic_desktop.core.listening.sources import SourceId, SourceLabel
from polyglotic_desktop.core.listening.timing import CaptionId
from polyglotic_desktop.ui_next.views.captions import CaptionLines, Labels, Line
from polyglotic_desktop.ui_next.views.scroll import Anchor

S, OTHER = SourceId("S"), SourceId("T")
A, B = CaptionId("A"), CaptionId("B")
EN = Language("en")
LIVE, DONE = CaptionKind.LIVE, CaptionKind.FINISHED
SECOND = 9223372036854775809


def clock() -> datetime:
    return datetime(2026, 1, 1, tzinfo=UTC)


def linked(text: str) -> Clause:
    return Clause(text, {EN: text.upper()}, {EN: (WordLink((0, 1), (0, 1), True, 1),)})


def view(keep: int = 10) -> CaptionLines:
    lines = CaptionLines(
        (S, OTHER),
        EN,
        keep=keep,
        keep_earlier=4,
        clock=clock,
        options=DisplayOptions(word_links=WordLinks.HOVER),
        split_clauses=True,
    )
    lines.set_models(True)
    return lines


def test_live_join_keeps_first_slots() -> None:
    lines = view()
    a = CaptionUpdate(A, S, LIVE, (linked("one"), linked("two")), established=3)
    b = CaptionUpdate(B, S, LIVE, (linked("four"),))
    assert lines.apply(a)
    assert lines.apply(b)
    assert [line.key for line in lines.lines] == [1, 2, SECOND]
    first, second, fourth = lines.lines
    original = lines.caption(first.key)
    assert [line.caption_id for line in lines.lines] == ["A", "~c1:S1:A1:01:1", "B"]
    assert [line.rows[0].established for line in lines.lines] == [3, 0, 0]
    assert all(line.live for line in lines.lines)
    assert first.rows[0].links and first.rows[-1].text == "ONE"
    assert second.rows[0].links == () and second.rows[-1].text == "TWO …"
    assert first.model and first.model.live and first.model.clauses[0].settled
    assert second.model and not second.model.clauses[0].settled

    grown = replace(a, clauses=(linked("one"), linked("too"), linked("three")))
    assert lines.apply(grown)
    assert [line.key for line in lines.lines] == [1, 2, 3, SECOND]
    assert lines.lines[0] is first and lines.lines[-1] is fourth
    assert lines.caption(1) is original
    assert lines.lines[1].rows[0].links and lines.lines[1].rows[-1].text == "TOO"
    tail = lines.lines[2]
    lines.scroll.anchor = Anchor(3, -4)
    assert lines.apply(replace(grown, clauses=grown.clauses[:2]))
    assert lines.caption(3) is None and lines.retired == (3,)
    assert lines.scroll.anchor == Anchor(2, -4)
    assert lines.lines[1].rows[-1].text == "TOO …"
    assert lines.lines[1].rows[0].links == ()
    lines.apply(replace(b, replaces=(A,)))
    assert [line.key for line in lines.lines] == [1, 2, SECOND]
    assert lines.lines[0].model is first.model and lines.lines[0].rows is first.rows
    assert lines.lines[0].replaces == (3,)

    finish = replace(
        b, kind=DONE, clauses=(*grown.clauses[:2], linked("four")), replaces=(A,)
    )
    revision = lines.revision
    lines.scroll.anchor = Anchor(SECOND, -3)
    assert lines.apply(finish) and lines.revision == revision + 1
    joined = lines.lines
    assert [line.key for line in joined] == [1, 2, 3]
    assert [line.replaces for line in joined] == [(1, SECOND), (2,), ()]
    assert lines.caption(SECOND) is None and lines.retired == (SECOND,)
    assert lines.scroll.anchor == Anchor(1, -3)
    assert joined[2].revision > tail.revision
    assert lines.captions_of([fourth, tail]) == []
    assert [c.original for c in lines.captions_of(joined)] == ["one", "too", "four"]
    for line in joined:
        assert not line.live and line.model and not line.model.live
        assert line.model.caption_id == line.caption_id
        assert line.rows[0].links[0].link == line.rows[1].links[0].link == 0
        assert line.rows[0].clause == line.rows[1].clause == 0
        (link,) = line.model.links
        assert link.number == link.original[0].clause == link.translation[0].clause == 0
    assert not lines.apply(replace(finish, processing_ms=42))
    assert not lines.apply(a)
    assert lines.lines is joined and lines.revision == revision + 1


def test_corrections_cross_clauses_and_survive_the_finish() -> None:
    lines = view()
    a = CaptionUpdate(A, S, LIVE, (Clause("一二甲"), Clause("乙丙六七")), established=7)
    lines.apply(a)
    next_a = replace(a, clauses=(Clause("一二三"), Clause("四五六七")), established=5)
    lines.apply(next_a)
    assert [c.established for c in lines.captions_of(lines.lines)] == [3, 2]
    assert [line.rows[0].corrected for line in lines.lines] == [((2, 3),), ((0, 2),)]
    lines.apply(replace(next_a, established=7))
    lines.apply(replace(a, kind=DONE))
    assert [c.established for c in lines.captions_of(lines.lines)] == [0, 0]
    assert [line.rows[0].corrected for line in lines.lines] == [((2, 3),), ((0, 2),)]
    assert lines.has_corrected
    lines.apply(CaptionUpdate(A, S, CaptionKind.WITHDRAWN))
    assert not lines.has_corrected and lines.retired == (1, 2)


def deliver(
    record: CaptionSessionRecord, update: CaptionUpdate, *views: CaptionLines
) -> ClauseDelta:
    try:
        record.apply(update)
        delivery = record.delivery_for(update)
        assert delivery is not None
        for lines in views:
            lines.apply(update, accepted=delivery.delta)
        return delivery.delta
    finally:
        record.clear_last_split()


def test_late_view_receives_repeated_accepted_finish() -> None:
    tools = Mock(spec=CaptionTools, vocabulary=Mock(), ready=True)
    tools.every = (tools,)
    tools.of.return_value = tools
    tools.words_in.return_value = []
    record = CaptionSessionRecord(
        CaptionHistory(clock=clock), tools, split_clauses=True
    )
    first, late = view(), view()
    late.show_sources((S,))
    combined = CaptionLines((S,), EN, keep=10, clock=clock)
    deliver(record, CaptionUpdate(A, OTHER, LIVE, (linked("draft"),)), first, late)
    deliver(record, CaptionUpdate(B, OTHER, LIVE, (linked("one"),)), first, late)
    finish = CaptionUpdate(
        B,
        OTHER,
        DONE,
        (Clause("one", words=(WordTime((0, 3), 10.2, 10.6),)), linked("two")),
        replaces=(A,),
        times=SpeechTimes(10, 12, 13, 14),
        processing_ms=20,
    )
    accepted = deliver(record, finish, first, late)
    assert accepted.block and not combined.apply(finish)
    original, revision = first.lines, first.revision
    late.show_sources((S, OTHER))
    combined.show_sources((S, OTHER))
    assert not late.lines and not combined.lines

    repeat = replace(finish, processing_ms=55)
    assert combined.apply(repeat)
    assert [line.caption_id for line in combined.lines] == ["B"]
    with visits_during_update() as visits:
        delta = deliver(record, repeat, first, late)
    assert delta.applied and delta.block is None
    assert [[row.text for row in line.rows] for line in late.lines] == [
        ["one", "ONE"],
        ["two", "TWO"],
    ]
    assert delta.repeat is accepted.block
    assert visits["_freeze"] == 1 and visits["_line"] == 2
    assert not visits["_children"] and not visits["_rebuild"]
    assert [line.caption_id for line in late.lines] == ["A", "~c1:T1:A1:01:1"]
    occurrence = accepted.block.occurrence
    assert (occurrence.anchor, occurrence.generation, occurrence.members) == (
        A,
        0,
        (A, B),
    )
    assert occurrence.speech == (10, 12)
    assert all(line.occurrence is occurrence for line in (*original, *late.lines))
    one, two = late.captions_of(late.lines)
    assert one.clauses[0].words == (WordTime((0, 3), 10.2, 10.6),)
    assert two.clauses[0].words == ()
    assert first.lines is original and first.revision == revision
    tools.vocabulary.caption_finished.assert_called_once()
    tools.ready = False
    shown = late.lines
    deliver(record, repeat, first, late)
    assert not record.pending
    assert late.lines is shown and first.lines is original


def test_rejected_finish_cannot_seed_late_view() -> None:
    record = CaptionSessionRecord(CaptionHistory(clock=clock), None, split_clauses=True)
    late = view()
    late.show_sources((S,))
    combined = CaptionLines((S, OTHER), EN, keep=10, clock=clock)
    a = CaptionUpdate(A, OTHER, DONE, (linked("gone"),))
    b = CaptionUpdate(B, OTHER, DONE, (linked("kept"),))
    for update in (a, CaptionUpdate(A, OTHER, CaptionKind.WITHDRAWN)):
        deliver(record, update, late)
        assert combined.apply(update)
    first = view()
    deliver(record, b, first, late)
    assert combined.apply(b)
    late.show_sources((S, OTHER))
    stale = replace(b, kind=LIVE)
    assert not combined.apply(a) and not combined.apply(stale)
    assert [line.caption_id for line in combined.lines] == ["B"]

    repeat = replace(b, processing_ms=42)
    revision = late.revision
    assert record.apply(repeat)
    try:
        for rejected in (a, stale, replace(b, source_id=S)):
            delta = deliver(record, rejected, first, late)
            assert not delta.applied and delta.block is None
            assert not late.lines and late.revision == revision
            assert record.delivery_for(rejected) is None
        # An inner correction arrives at the first view before the outer emission
        # resumes. The late view still needs the answer frozen for that emission.
        late.show_sources((S,))
        deliver(record, replace(b, clauses=(linked("new"),)), first, late)
        late.show_sources((S, OTHER))
        outer = record.delivery_for(repeat)
        assert outer and outer.delta.applied and outer.delta.block is None
        assert not late.apply(a, accepted=outer.delta)
        assert not late.apply(stale, accepted=outer.delta)
        assert not late.apply(replace(b, source_id=S), accepted=outer.delta)
        assert late.apply(repeat, accepted=outer.delta)
        assert [line.rows[0].text for line in late.lines] == ["kept"]
        assert not first.apply(repeat, accepted=outer.delta)
        assert [line.rows[0].text for line in first.lines] == ["new"]
        deliver(record, CaptionUpdate(B, OTHER, CaptionKind.WITHDRAWN), first, late)
        assert not late.apply(repeat, accepted=outer.delta) and not late.lines
    finally:
        record.clear_last_split()
    assert record.delivery_for(repeat) is None


def test_repeat_updates_a_restored_answer_that_missed_a_correction() -> None:
    record = CaptionSessionRecord(CaptionHistory(clock=clock), None, split_clauses=True)
    late = view(1)
    a = CaptionUpdate(A, OTHER, DONE, (linked("old"),))
    deliver(record, a, late)
    late.show_sources((S,))
    corrected = replace(a, clauses=(linked("new"),))
    deliver(record, corrected, late)
    deliver(record, CaptionUpdate(B, S, DONE, (linked("next"),)), late)
    late.set_limits(2)
    late.show_sources((S, OTHER))
    assert [line.rows[0].text for line in late.lines] == ["old", "next"]
    deliver(record, replace(corrected, processing_ms=40), late)
    assert [line.rows[0].text for line in late.lines] == ["new", "next"]
    assert late.lines[0].caption_id == "~c1:T1:A1:11:0"


def test_one_accepted_finish_despite_different_view_histories() -> None:
    history = CaptionHistory(clock=clock)
    record = CaptionSessionRecord(history, None, split_clauses=True)
    wide, narrow = view(), view(1)
    wide.set_settle_after(0)
    narrow.set_settle_after(0)
    a = CaptionUpdate(A, S, LIVE, (linked("first draft"), linked("second")))
    b = CaptionUpdate(B, S, LIVE, (linked("four"),))
    deliver(record, a, wide, narrow)
    deliver(record, b, wide, narrow)
    deliver(
        record,
        replace(a, clauses=(linked("one"), linked("too"), linked("three"))),
        wide,
    )
    deliver(record, replace(a, clauses=(linked("one"), linked("too"))), wide)
    deliver(record, replace(b, replaces=(A,)), wide, narrow)
    done = replace(
        b,
        kind=DONE,
        clauses=(linked("one"), linked("too"), linked("four")),
        replaces=(A,),
    )
    delta = deliver(record, done, wide, narrow)
    assert delta.block and delta.block.occurrence.members == (A, B)
    assert delta.block.parent.caption_id == B
    assert history.version == 6 and history.caption(A) is None
    assert history.caption(B) and len(history.captions) == 1
    assert [line.key for line in wide.lines] == [1, 2, 3]
    assert [line.key for line in narrow.lines] == [SECOND, SECOND + 1, SECOND + 2]
    for lines in wide, narrow:
        assert [c.original for c in lines.captions_of(lines.lines)] == [
            "one",
            "too",
            "four",
        ]
        assert [line.caption_id for line in lines.lines] == [
            "A",
            "~c1:S1:A1:01:1",
            "~c1:S1:A1:01:2",
        ]
    before = wide.lines, narrow.lines
    assert deliver(record, done, wide, narrow).block is None
    assert deliver(record, a, wide, narrow).block is None
    assert wide.lines is before[0] and narrow.lines is before[1]
    assert history.version == 7
    assert record.delivery_for(done) is None


def test_continuation_restores_occurrence_and_timing_before_independent_b() -> None:
    history = CaptionHistory(clock=clock)
    record = CaptionSessionRecord(history, None, split_clauses=True)
    refresh: list[CaptionId] = []
    groups = CaptionGroups(history, refresh.append)
    left, right = view(), view()
    right.apply(CaptionUpdate(CaptionId("z"), OTHER, DONE, (linked("z"),)))
    word = WordTime((0, 3), 100.3, 100.9)
    a = CaptionUpdate(
        A,
        S,
        DONE,
        (replace(linked("one"), words=(word,)), linked("two")),
        times=SpeechTimes(100.2, 101, 102, 103, 1),
    )
    together = CaptionUpdate(B, S, DONE, (linked("combined"),), continues=A)
    b = CaptionUpdate(B, S, DONE, (linked("three"),))
    (first,) = groups.project(a)
    first_block = deliver(record, first, left, right).block
    assert first_block and first_block.occurrence.speech == (100.2, 101)
    (combined,) = groups.project(together)
    joined = deliver(record, combined, left, right)
    assert joined.block and joined.block.occurrence.members == (A, B)
    assert joined.block.occurrence.generation == 1
    assert left.lines[0].caption_id == right.lines[-1].caption_id == "~c1:S1:A1:11:0"
    restored, separate = groups.project(b)
    assert restored.times is None
    undo = deliver(record, restored, left, right)
    assert (
        undo.reused and undo.block and undo.block.occurrence == first_block.occurrence
    )
    assert undo.block.children[0].clauses[0].words == (word,)
    independent = deliver(record, separate, left, right)
    assert independent.block and independent.block.occurrence.members == (B,)
    for lines in left, right:
        assert [c.caption_id for c in lines.lines[-3:]] == ["A", "~c1:S1:A1:01:1", "B"]
        assert [c.original for c in lines.captions_of(lines.lines[-3:])] == [
            "one",
            "two",
            "three",
        ]
    assert not refresh


def test_frozen_reentrant_delivery_and_material_finish_generations() -> None:
    record = CaptionSessionRecord(CaptionHistory(clock=clock), None, split_clauses=True)
    translations = {EN: "ONE"}
    first = CaptionUpdate(
        A, S, DONE, (Clause("one", translations),), times=SpeechTimes(1, 2, 3, 4, 5)
    )
    assert record.apply(first)
    outer = record.delivery_for(first)
    assert outer and outer.delta.block
    assert record.delivery_for(replace(first)) is None
    translations[EN] = "CHANGED"
    assert outer.delta.block.parent.translation(EN) == "ONE"
    assert outer.delta.block.children[0].translation(EN) == "ONE"
    second = replace(first, clauses=(Clause("one", {EN: "TWO"}),))
    inner = deliver(record, second)
    assert inner.block and inner.block.children[0].caption_id == "~c1:S1:A1:11:0"
    assert record.delivery_for(first) is outer and record.delivery_for(second) is None
    record.clear_last_split()
    assert record.delivery_for(first) is None
    replay = replace(second, times=SpeechTimes(1, 2, 8, 9, 10), processing_ms=55)
    assert deliver(record, replay).block is None
    retimed = deliver(record, replace(second, times=SpeechTimes(1, 2.5, 8, 9)))
    assert retimed.block and retimed.block.occurrence.generation == 2
    assert deliver(record, replace(second, source_id=OTHER)).block is None
    assert record.history.version == 4


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("123", "~c1:S3:1231:01:0"),
        ("card:x", "~c1:S6:card:x1:01:0"),
        ("~c:猫", "~c1:S4:~c:猫1:01:0"),
        ("", "~c1:S0:1:01:0"),
    ],
)
def test_reserved_handles_and_uncompacted_empty_ordinals(
    raw: str, expected: str
) -> None:
    lines = view()
    fr = Language("fr")
    lines.set_language(EN, fr)
    only = Clause(
        "",
        {fr: "bonjour"},
        written_in={fr: Language("de")},
        translations_continued=frozenset({fr}),
    )
    update = CaptionUpdate(
        CaptionId(raw),
        S,
        DONE,
        (replace(linked("hi"), original_continues=True), Clause(""), only),
    )
    lines.apply(update)
    first, third = lines.lines
    assert first.caption_id == expected and third.caption_id == expected[:-1] + "2"
    assert first.rows[0].continues and third.rows[-1].continues
    assert third.key == 3 and third.rows[-1].text == "bonjour"
    assert third.rows[-1].target == fr and third.rows[-1].language == "de"
    assert lines.apply(replace(update, clauses=()))
    assert not lines.lines and lines.retired == (1, 3)


def test_nonadjacent_join_relabels_successor_and_preserves_other_sources() -> None:
    lines = view()
    lines.set_labels(
        Labels(
            sources={S: SourceLabel("S", "blue"), OTHER: SourceLabel("T", "red")},
            show_time=True,
            show_source=True,
        )
    )
    lines.apply(CaptionUpdate(A, S, LIVE, (linked("one"),)))
    lines.apply(CaptionUpdate(CaptionId("other"), OTHER, DONE, (linked("other"),)))
    lines.apply(CaptionUpdate(B, S, LIVE, (linked("three"),)))
    lines.apply(CaptionUpdate(CaptionId("end"), OTHER, DONE, (linked("end"),)))
    _, middle, absorbed, last = lines.lines
    assert last.label.startswith("T")
    lines.show_sources((S,))
    assert not lines.apply(
        CaptionUpdate(CaptionId("end"), OTHER, CaptionKind.WITHDRAWN)
    )
    lines.apply(
        CaptionUpdate(CaptionId("C"), S, DONE, (linked("joined"),), replaces=(B, A))
    )
    joined, other, end = lines.lines
    assert joined.key == 1 and joined.caption_id == A
    assert joined.replaces == (1, absorbed.key)
    assert other is middle and end.model is last.model and not end.label.startswith("T")
    assert lines.retired == (absorbed.key,)
    assert lines.caption(absorbed.key) is None


def test_retention_restores_whole_blocks_and_updates_heading_and_anchor() -> None:
    lines = view(2)
    lines.set_labels(
        Labels(sources={S: SourceLabel("S", "blue")}, show_source=True, show_time=True)
    )
    a = CaptionUpdate(A, S, DONE, (linked("one"), linked("two")))
    lines.apply(a)
    lines.apply(replace(a, clauses=(linked("one"), linked("fixed"))))
    lines.apply(CaptionUpdate(B, S, DONE, (linked("three"),)))
    first, sibling, next_line = lines.lines
    assert (
        first.label.startswith("S") and sibling.label == "" and not sibling.group_start
    )
    assert not next_line.label.startswith("S")
    lines.scroll.anchor = Anchor(2, -7)
    lines.apply(CaptionUpdate(CaptionId("C"), S, LIVE, (linked("a"), linked("b"))))
    assert lines.retired == (1, 2) and lines.scroll.anchor == Anchor(SECOND, -7)
    assert [c.original for c in lines.earlier] == ["one", "fixed"]
    assert lines.lines[0].label.startswith("S")
    lines.set_limits(3)
    assert not lines.earlier
    assert [line.caption_id for line in lines.lines[:2]] == [
        "~c1:S1:A1:11:0",
        "~c1:S1:A1:11:1",
    ]
    assert not lines.lines[2].label.startswith("S")
    assert lines.lines[2].model is next_line.model
    assert lines.captions_of([first, sibling]) == []
    lines.drop_drafts(S)
    assert [line.key for line in lines.lines] == [1, 2, SECOND]
    assert len(lines.retired) == 2 and all(
        lines.caption(key) is None for key in lines.retired
    )
    lines.set_limits(0)
    assert not lines.lines and lines.scroll.anchor is None
    assert not lines.apply(CaptionUpdate(CaptionId("D"), S, DONE, (linked("four"),)))
    assert [c.original for c in lines.earlier] == ["one", "fixed", "three", "four"]
    lines.set_limits(4)
    assert not lines.earlier and len(lines.lines) == 4


def test_live_revision_covers_timing_and_boundary_changes_and_ignores_replaces() -> (
    None
):
    lines = view()
    lines.apply(CaptionUpdate(B, OTHER, LIVE, (linked("other"),)))
    a = CaptionUpdate(
        A, S, LIVE, (Clause("一二"), Clause("三")), replaces=(B,), established=2
    )
    assert lines.apply(a)
    assert lines.apply(replace(a, clauses=(Clause("一"), Clause("二三"))))
    other, first, last = lines.lines
    assert [c.established for c in lines.captions_of([first, last])] == [1, 1]
    assert lines.apply(
        replace(
            a, clauses=(Clause("一"), Clause("二三")), times=SpeechTimes(1, 2, 3, 4)
        )
    )
    assert lines.lines[0] is other and lines.lines[1].model is first.model
    assert lines.captions_of([first, last]) == []
    assert not lines.apply(replace(a, kind=DONE))
    lines.drop_drafts(S)
    assert list(lines.lines) == [other] and lines.apply(a)
    assert lines.lines[1].caption_id == "~c1:S1:A1:11:0"


def test_partial_or_unproven_words_are_omitted_without_losing_text() -> None:
    lines = view()
    first = WordTime((0, 3), 100.3, 100.9)
    second = WordTime((4, 7), 100.8, 100.85)
    vectors = (
        (first, second),
        (first,),
        (second, first),
        (first, replace(second, end=float("inf"))),
        (first, replace(second, original=(4, 8))),
        (first, replace(second, start=100.1)),
    )
    a = CaptionUpdate(A, S, DONE, tuple(Clause("one two", words=w) for w in vectors))
    assert lines.apply(a)
    assert [c.clauses[0].words for c in lines.captions_of(lines.lines)] == [
        (first, second),
        (),
        (),
        (),
        (),
        (),
    ]
    # The first of three clauses has settled even at this fixed clock.
    tail = (Clause("cat"), Clause("dog"))
    lines.apply(CaptionUpdate(B, S, LIVE, (Clause("old", words=(first,)), *tail)))
    lines.apply(CaptionUpdate(B, S, DONE, (Clause("new", words=(first,)), *tail)))
    kept, _, _ = lines.captions_of(lines.lines[-3:])
    assert kept.original == "old" and not kept.clauses[0].words


def test_correcting_the_first_answer_releases_the_second_raw_member() -> None:
    record = CaptionSessionRecord(CaptionHistory(clock=clock), None, split_clauses=True)
    refresh: list[CaptionId] = []
    groups = CaptionGroups(record.history, refresh.append)
    for update in (
        CaptionUpdate(A, S, DONE, (linked("one"),)),
        CaptionUpdate(B, S, DONE, (linked("together"),), continues=A),
        CaptionUpdate(A, S, DONE, (linked("fixed"),)),
    ):
        (shown,) = groups.project(update)
        block = deliver(record, shown).block
    assert block and block.occurrence.generation == 2
    assert block.occurrence.members == (A,) and refresh == [B]


def test_continuation_undo_when_the_later_draft_arrived_first() -> None:
    record = CaptionSessionRecord(CaptionHistory(clock=clock), None, split_clauses=True)
    groups = CaptionGroups(record.history, lambda _: None)
    lines = view()
    for update in (
        CaptionUpdate(B, S, LIVE, (linked("draft"),)),
        CaptionUpdate(A, S, DONE, (linked("first"),), times=SpeechTimes(1, 2, 3, 4)),
        CaptionUpdate(B, S, DONE, (linked("both"),), continues=A),
    ):
        (shown,) = groups.project(update)
        deliver(record, shown, lines)
    assert [line.key for line in lines.lines] == [1]
    first, second = groups.project(CaptionUpdate(B, S, DONE, (linked("later"),)))
    restored = deliver(record, first, lines)
    assert restored.reused and restored.block
    assert restored.block.occurrence.members == (A,)
    assert restored.block.occurrence.speech == (1, 2)
    deliver(record, second, lines)
    assert [line.caption_id for line in lines.lines] == ["A", "~c1:S1:B1:11:0"]


def test_empty_join_retires_every_slot_and_falls_back_to_the_next_parent() -> None:
    lines = view()
    lines.apply(CaptionUpdate(A, S, LIVE, (linked("a"), linked("b"))))
    lines.apply(CaptionUpdate(B, S, LIVE, (linked("c"),)))
    lines.apply(CaptionUpdate(CaptionId("later"), S, DONE, (linked("d"),)))
    last = lines.lines[-1]
    lines.scroll.anchor = Anchor(2, -1)
    assert lines.apply(CaptionUpdate(B, S, DONE, (), replaces=(A,)))
    assert lines.retired == (1, 2, SECOND) and lines.lines == (last,)
    assert lines.scroll.anchor == Anchor(last.key, -1)


def test_parent_learning_is_counted_once_and_the_default_view_stays_combined() -> None:
    tools = Mock(spec=CaptionTools)
    tools.vocabulary = Mock()
    tools.ready = True
    tools.every = (tools,)
    tools.of.return_value = tools
    tools.words_in.return_value = []
    record = CaptionSessionRecord(
        CaptionHistory(clock=clock), tools, split_clauses=True
    )
    legacy = CaptionLines((S,), EN, keep=3, clock=clock)
    a = CaptionUpdate(A, S, DONE, (linked("one"), linked("two")))
    assert legacy.apply(a)
    (single,) = legacy.lines
    assert single.caption_id == A and len(legacy.captions_of([single])[0].clauses) == 2
    assert record.apply(a)
    delivery = record.delivery_for(a)
    assert (
        delivery
        and delivery.words
        and delivery.words.clauses == (("one", ()), ("two", ()))
    )
    assert record.words_for(a) is delivery.words
    tools.vocabulary.caption_finished.assert_called_once()
    record.clear_last_split()
    assert record.words_for(a) is None
    delayed: list[tuple[CaptionUpdate, CaptionWordSplit]] = []
    record.on_delayed_words = lambda u, words: delayed.append((u, words))
    tools.ready = False
    b = replace(a, caption_id=B)
    assert deliver(record, b).block and not delayed
    assert len(record.pending) == 1
    tools.ready = True
    record.count_waiting()
    assert delayed == [(b, delivery.words)]
    assert tools.vocabulary.caption_finished.call_count == 2
    assert record.words_for(b) is None


@contextmanager
def visits_during_update() -> Iterator[Counter[str]]:
    visits: Counter[str] = Counter()

    def count_calls(frame: FrameType, event: str, value: object) -> None:
        name = frame.f_code.co_name
        if event == "call" and name in (
            "_freeze",
            "_line",
            "_clause_model",
            "_rebuild",
            "_show_block",
            "visible",
        ):
            visits[name] += 1
        if (
            event == "return"
            and name in ("_children", "clause_offsets")
            and value is not None
        ):
            visits[name] += 1

    previous = sys.getprofile()
    sys.setprofile(count_calls)
    try:
        yield visits
    finally:
        sys.setprofile(previous)


@pytest.mark.parametrize("count", [1, 2, 8, 32])
@pytest.mark.parametrize("keep", [3, 1000, 4000])
def test_middle_update_visits_only_changed_clauses(count: int, keep: int) -> None:
    lines = view(keep)
    for n in range(keep):
        lines.apply(CaptionUpdate(CaptionId(f"p{n}"), S, LIVE, (Clause("old"),)))
    before = lines.lines
    revision = lines.revision
    middle = keep // 2
    lines.scroll.anchor = Anchor(before[middle - 1].key, -2)
    update = CaptionUpdate(
        before[middle].caption_id, S, LIVE, tuple(linked(str(i)) for i in range(count))
    )
    with visits_during_update() as visits:
        assert lines.apply(update)
    assert lines.revision == revision + 1
    # One projection pass and one row pass over the singleton children.
    assert visits["_freeze"] == 1 and visits["clause_offsets"] == count * 2
    assert visits["_children"] == visits["_line"] == visits["_clause_model"] == count
    assert (
        visits["_show_block"] <= 2
        and visits["visible"] <= 10
        and not visits["_rebuild"]
    )
    after = lines.lines
    assert len(after) == keep + count - 1
    assert all(a is b for a, b in zip(before[:middle], after[:middle], strict=True))
    assert all(
        a is b
        for a, b in zip(before[middle + 1 :], after[middle + count :], strict=True)
    )
    assert lines.scroll.anchor == Anchor(before[middle - 1].key, -2)
    with visits_during_update() as idle:
        assert lines.lines is after and lines.revision == revision + 1
    assert not idle

    measured: set[int] = set()

    def height(line: Line) -> float:
        measured.add(line.key)
        return 20.0

    assert lines.scroll.placed(after, height, 38, 1)
    lines.scroll.scroll_by(20, after, height, 38, 1)
    assert lines.scroll.placed(after, height, 38, 1)
    assert len(measured) <= 6


def test_only_the_new_child_is_built_when_a_full_view_evicts_a_parent() -> None:
    lines = view(1000)
    lines.apply(CaptionUpdate(A, S, DONE, (linked("a"), linked("b"))))
    for i in range(999):
        lines.apply(CaptionUpdate(CaptionId(str(i)), S, DONE, (Clause("kept"),)))
    before = lines.lines
    with visits_during_update() as visits:
        assert lines.apply(CaptionUpdate(B, S, DONE, (linked("new"),)))
    assert visits["_line"] == visits["_clause_model"] == visits["_children"] == 1
    assert visits["visible"] <= 10 and not visits["_rebuild"]
    assert lines.retired == (1, 2)
    assert all(a is b for a, b in zip(before[2:], lines.lines[:-1], strict=True))


def test_empty_trailing_live_clause_keeps_live_tail_on_last_visible_child() -> None:
    lines = view()
    lines.apply(
        CaptionUpdate(A, S, LIVE, (linked("one"), Clause("", {})), established=1)
    )
    assert len(lines.lines) == 1
    assert lines.lines[0].rows[-1].text == "ONE …"
    child = lines.captions_of(lines.lines)[0]
    assert child.live_tail is True


def test_projection_metadata_caches_stay_bounded_while_keeping_active_ids() -> None:
    lines = view(keep=5)
    proj = lines._projection
    assert proj is not None
    # Seed many finished captions so evicted IDs far exceed the retention window.
    for i in range(900):
        cid = CaptionId(f"evict-{i}")
        assert lines.apply(CaptionUpdate(cid, S, DONE, (linked(f"w{i}"),)))
    # Active blocks + earlier captions keep their source and generation entries.
    for block in proj.blocks.values():
        assert proj._sources.get(block.parent.caption_id) == S
        assert block.occurrence.anchor in proj._generations
    for occ, _ in proj._earlier:
        assert occ.anchor in proj._generations
    # Inactive history is bounded (far below the 900 total seen captions).
    assert len(proj._sources) < 500
    assert len(proj._generations) < 500


def test_parent_captions_of_and_earlier_parents_resolve_split_rows_to_parents() -> None:
    lines = view(keep=2)
    assert lines.apply(CaptionUpdate(A, S, DONE, (linked("one"), linked("two"))))
    assert lines.apply(CaptionUpdate(B, S, DONE, (linked("three"),)))
    first, second, third = lines.lines
    # Deduplicated parent order even when both split children are selected.
    parents = lines.parent_captions_of([first, second, third])
    assert [c.caption_id for c in parents] == [A, B]
    assert [len(c.clauses) for c in parents] == [2, 1]
    assert all(not c.caption_id.startswith("~c") for c in parents)
    # Stale revision is rejected.
    assert lines.parent_captions_of([replace(first, revision=first.revision + 1)]) == []
    # Push A into earlier: earlier_parents returns the parent, not split ~c handles.
    assert lines.apply(CaptionUpdate(CaptionId("C"), S, DONE, (linked("four"),)))
    assert [c.caption_id for c in lines.earlier_parents] == [A]
    assert len(lines.earlier_parents[0].clauses) == 2
