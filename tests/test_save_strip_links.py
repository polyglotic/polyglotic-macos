"""Regression tests for preserving word links through the Save Strip."""

from __future__ import annotations

import json
from datetime import UTC, datetime

from polyglotic_desktop.core.learning.sentences import (
    SavedSentence,
    SentenceLink,
    SentencePart,
)
from polyglotic_desktop.core.listening.captions import (
    Clause,
    Language,
    WordLink,
)
from polyglotic_desktop.core.listening.display import CaptionRow, LinkedWords, RowKind
from polyglotic_desktop.core.listening.history import Caption
from polyglotic_desktop.core.listening.sources import SourceId
from polyglotic_desktop.core.listening.timing import CaptionId
from polyglotic_desktop.ports.history import LineRef, SessionLine
from polyglotic_desktop.ui_next.views.captions import Line
from polyglotic_desktop.ui_next.views.save_strip import (
    SaveStripState,
    build_strip_line_from_caption_line,
    build_strip_line_from_session,
    build_strip_lines_from_sentence,
    build_strip_lines_from_session,
)
from polyglotic_desktop.ui_next.views.sentence_links import sentence_link_spans

NOW = datetime(2026, 12, 22, 12, 0, tzinfo=UTC)
ZH = Language("zh")
EN = Language("en")


def _saved_from_payload(state: SaveStripState) -> SavedSentence:
    payload = state.build_save_payload()
    return SavedSentence(
        "s-1",
        payload.original,
        payload.translation,
        payload.parts,
        NOW,
        translation_language=payload.translation_language,
        session_id=payload.session_id,
        line_number=payload.line_number,
        spoken_language=payload.language,
        edited_text=payload.edited_text,
    )


def test_history_session_save_strip_preserves_links_from_links_json() -> None:
    links_json = json.dumps(
        [
            {"original": [0, 2], "translation": [0, 5], "key": True},
            {"original": [2, 4], "translation": [6, 11], "key": False},
        ]
    )
    row = SessionLine(
        session_id="sess-1",
        number=1,
        at=NOW.isoformat(),
        original="你好世界",
        translation="Hello world",
        spoken_language="zh",
        source_id="Video",
        start_ms=100,
        end_ms=900,
        links_json=links_json,
    )
    line = build_strip_line_from_session(row, translation_language="en")
    assert line is not None
    state = SaveStripState([line], 0, len(line.words) - 1)
    saved = _saved_from_payload(state)
    assert saved.parts[0].links == (
        SentenceLink((0, 2), (0, 5), True),
        SentenceLink((2, 4), (6, 11), False),
    )
    orig_spans, trans_spans = sentence_link_spans(saved)
    assert [(s.start, s.end, s.key) for s in orig_spans] == [
        (0, 2, True),
        (2, 4, False),
    ]
    assert [(s.start, s.end, s.key) for s in trans_spans] == [
        (0, 5, True),
        (6, 11, False),
    ]


def test_history_session_links_preserve_offsets_with_leading_whitespace() -> None:
    links_json = json.dumps([{"original": [2, 4], "translation": [1, 6], "key": True}])
    row = SessionLine(
        session_id="sess-1",
        number=1,
        at=NOW.isoformat(),
        original="  你好",
        translation=" Hello",
        spoken_language="zh",
        source_id="Video",
        start_ms=100,
        end_ms=500,
        links_json=links_json,
    )
    line = build_strip_line_from_session(row, translation_language="en")
    assert line is not None
    state = SaveStripState([line], 0, len(line.words) - 1)
    saved = _saved_from_payload(state)
    assert saved.original == "你好"
    assert saved.translation == "Hello"
    orig_spans, trans_spans = sentence_link_spans(saved)
    assert [(s.start, s.end) for s in orig_spans] == [(0, 2)]
    assert [(s.start, s.end) for s in trans_spans] == [(0, 5)]


def test_live_caption_save_strip_preserves_clause_and_row_links() -> None:
    clause = Clause(
        "你好世界",
        {EN: "Hello world"},
        {
            EN: (
                WordLink((0, 2), (0, 5), True, 0.9),
                WordLink((2, 4), (6, 11), False, 0.8),
            )
        },
    )
    caption = Caption(
        key=1,
        caption_id=CaptionId("c1"),
        source_id=SourceId("video"),
        by_you=False,
        live=False,
        clauses=(clause,),
        language=ZH,
        languages_heard=(ZH,),
        started_at=NOW,
        updated_at=NOW,
    )
    raw = Line(
        key=1,
        source=SourceId("video"),
        by_you=False,
        rows=(
            CaptionRow("你好世界", RowKind.ORIGINAL, ZH, 0, True),
            CaptionRow("Hello world", RowKind.TRANSLATION, EN, 0, False, target=EN),
        ),
        live=False,
        provisional=False,
        started_at=NOW,
        caption_id=CaptionId("c1"),
        heard=(ZH,),
    )
    line = build_strip_line_from_caption_line(
        raw,
        speaker=lambda _ln: "Video",
        caption_of=lambda _k: caption,
    )
    assert line is not None
    state = SaveStripState([line], 0, len(line.words) - 1)
    saved = _saved_from_payload(state)
    assert saved.parts[0].links == (
        SentenceLink((0, 2), (0, 5), True),
        SentenceLink((2, 4), (6, 11), False),
    )

    # Row-level LinkedWords fallback (when caption_of is unavailable).
    row_line = Line(
        key=2,
        source=SourceId("video"),
        by_you=False,
        rows=(
            CaptionRow(
                "你好",
                RowKind.ORIGINAL,
                ZH,
                0,
                True,
                links=(LinkedWords(0, 2, 0, True),),
            ),
            CaptionRow(
                "Hello",
                RowKind.TRANSLATION,
                EN,
                0,
                False,
                links=(LinkedWords(0, 5, 0, True),),
            ),
        ),
        live=False,
        provisional=False,
        started_at=NOW,
        caption_id=CaptionId("c2"),
        heard=(ZH,),
    )
    built_row = build_strip_line_from_caption_line(
        row_line, speaker=lambda _ln: "Video"
    )
    assert built_row is not None
    row_saved = _saved_from_payload(
        SaveStripState([built_row], 0, len(built_row.words) - 1)
    )
    assert row_saved.parts[0].links == (SentenceLink((0, 2), (0, 5), True),)


def test_live_caption_falls_back_to_archive_links_json() -> None:
    links_json = json.dumps([{"original": [0, 2], "translation": [0, 5], "key": True}])
    archived = SessionLine(
        session_id="sess-1",
        number=4,
        at=NOW.isoformat(),
        original="你好",
        translation="Hello",
        spoken_language="zh",
        source_id="video",
        links_json=links_json,
    )
    raw = Line(
        key=4,
        source=SourceId("video"),
        by_you=False,
        rows=(
            CaptionRow("你好", RowKind.ORIGINAL, ZH, 0, True),
            CaptionRow("Hello", RowKind.TRANSLATION, EN, 0, False),
        ),
        live=False,
        provisional=False,
        started_at=NOW,
        caption_id=CaptionId("c4"),
        heard=(ZH,),
    )
    built = build_strip_line_from_caption_line(
        raw,
        speaker=lambda _ln: "video",
        line_for=lambda _cid: LineRef("sess-1", 4),
        archive_row_for=lambda _ref: archived,
    )
    assert built is not None
    saved = _saved_from_payload(SaveStripState([built], 0, len(built.words) - 1))
    assert saved.parts[0].links == (SentenceLink((0, 2), (0, 5), True),)


def test_multi_line_join_preserves_unedited_part_links_and_clears_trimmed_or_edited() -> (
    None
):
    row1 = SessionLine(
        session_id="sess-1",
        number=1,
        at=NOW.isoformat(),
        original="你好世界",
        translation="Hello world",
        spoken_language="zh",
        source_id="Video",
        start_ms=0,
        end_ms=500,
        links_json=json.dumps(
            [{"original": [0, 2], "translation": [0, 5], "key": True}]
        ),
    )
    row2 = SessionLine(
        session_id="sess-1",
        number=2,
        at=NOW.isoformat(),
        original="早上好",
        translation="Good morning",
        spoken_language="zh",
        source_id="Video",
        start_ms=600,
        end_ms=1100,
        links_json=json.dumps(
            [{"original": [0, 2], "translation": [5, 12], "key": True}]
        ),
    )
    lines = build_strip_lines_from_session([row1, row2], translation_language="en")
    assert len(lines) == 2

    # Full unedited join keeps links on both parts and projects them cleanly.
    full = SaveStripState(lines, lines[0].words[0].index, lines[1].words[-1].index)
    saved_full = _saved_from_payload(full)
    assert saved_full.parts[0].links == (SentenceLink((0, 2), (0, 5), True),)
    assert saved_full.parts[1].links == (SentenceLink((0, 2), (5, 12), True),)
    orig_spans, trans_spans = sentence_link_spans(saved_full)
    assert [(s.start, s.end) for s in orig_spans] == [(0, 2), (4, 6)]
    assert [(s.start, s.end) for s in trans_spans] == [(0, 5), (17, 24)]

    # Trimming line 0 clears ONLY line 0's links; line 1 stays intact and in bounds.
    trimmed = SaveStripState(lines, lines[0].words[1].index, lines[1].words[-1].index)
    saved_trimmed = _saved_from_payload(trimmed)
    assert saved_trimmed.parts[0].links == ()
    assert saved_trimmed.parts[1].links == (SentenceLink((0, 2), (5, 12), True),)
    orig_t, trans_t = sentence_link_spans(saved_trimmed)
    assert [(s.start, s.end) for s in orig_t] == [(3, 5)]
    assert [(s.start, s.end) for s in trans_t] == [(17, 24)]

    # Editing line 0 clears ONLY line 0's links; line 1 keeps its stored links.
    edited = SaveStripState(lines, lines[0].words[0].index, lines[1].words[-1].index)
    edited.apply_line_edit(0, "您好世界", "Hello world")
    saved_edited = _saved_from_payload(edited)
    assert saved_edited.parts[0].links == ()
    assert saved_edited.parts[1].links == (SentenceLink((0, 2), (5, 12), True),)
    assert sentence_link_spans(saved_edited) == ((), ())


def test_unedited_adjust_preserves_existing_links() -> None:
    links = (SentenceLink((0, 2), (0, 5), True),)
    original_sentence = SavedSentence(
        "s-orig",
        "你好世界",
        "Hello world",
        (SentencePart("你好世界", "Hello world", links, "Video"),),
        NOW,
        translation_language="en",
        session_id="sess-1",
        line_number=1,
        spoken_language="zh",
    )
    fallback_lines = build_strip_lines_from_sentence(original_sentence)
    fb_state = SaveStripState(fallback_lines, 0, len(fallback_lines[0].words) - 1)
    assert _saved_from_payload(fb_state).parts[0].links == links

    # Archive-backed Adjust also preserves decoded links.
    row = SessionLine(
        session_id="sess-1",
        number=1,
        at=NOW.isoformat(),
        original="你好世界",
        translation="Hello world",
        spoken_language="zh",
        source_id="Video",
        links_json=json.dumps(
            [{"original": [0, 2], "translation": [0, 5], "key": True}]
        ),
    )
    archive_lines = build_strip_lines_from_session([row], translation_language="en")
    arch_state = SaveStripState(archive_lines, 0, len(archive_lines[0].words) - 1)
    assert _saved_from_payload(arch_state).parts[0].links == links


def test_exact_translation_override_clears_links() -> None:
    row = SessionLine(
        session_id="sess-1",
        number=1,
        at=NOW.isoformat(),
        original="你好世界",
        translation="Hello world",
        spoken_language="zh",
        source_id="Video",
        links_json=json.dumps(
            [{"original": [0, 2], "translation": [0, 5], "key": True}]
        ),
    )
    line = build_strip_line_from_session(row, translation_language="en")
    assert line is not None
    state = SaveStripState([line], 0, len(line.words) - 1)
    assert state.set_exact_translation("你好世界", "Hi everyone")
    saved = _saved_from_payload(state)
    assert saved.parts[0].links == ()
