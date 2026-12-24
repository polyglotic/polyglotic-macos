"""Pure-Python regression tests for clause-default Save Strip bounds and hotkey helpers."""

from __future__ import annotations

from datetime import UTC, datetime

from polyglotic_desktop.core.learning.sentences import SavedSentence, SentencePart
from polyglotic_desktop.core.listening.captions import Language
from polyglotic_desktop.core.listening.display import CaptionRow, RowKind
from polyglotic_desktop.core.listening.sources import SourceId
from polyglotic_desktop.ports.history import SessionLine
from polyglotic_desktop.ui_next.views.captions import Line
from polyglotic_desktop.ui_next.views.save_strip import (
    SaveStripState,
    build_strip_line_from_caption_line,
    build_strip_lines_from_session,
    clause_word_bounds,
    sentence_bounds,
)

NOW = datetime(2026, 12, 22, 12, 0, tzinfo=UTC)
ZH = Language("zh")
EN = Language("en")


def test_clause_default_bounds_on_multi_clause_caption_and_outward_drag() -> None:
    raw = Line(
        key=1,
        source=SourceId("video"),
        by_you=False,
        rows=(
            CaptionRow("今天天气很好", RowKind.ORIGINAL, ZH, 0, True),
            CaptionRow("The weather is great", RowKind.TRANSLATION, EN, 0, False),
            CaptionRow("我们去公园吧", RowKind.ORIGINAL, ZH, 1, True),
            CaptionRow("Let's go to the park", RowKind.TRANSLATION, EN, 1, False),
        ),
        live=False,
        provisional=False,
        started_at=NOW,
        heard=(ZH,),
    )
    line = build_strip_line_from_caption_line(raw, speaker=lambda _ln: "Video")
    assert line is not None
    assert len(line.clause_spans) == 2

    # Without a hint, sentence_bounds keeps full-line default behavior.
    assert sentence_bounds([line], 0) == (0, len(line.words) - 1)

    # Targeting clause 1 selects ONLY clause 1 words, while clause 0 stays loaded.
    c1 = clause_word_bounds([line], 0, clause_index=1)
    assert c1 is not None
    state = SaveStripState([line], *c1)
    assert state.selected_original() == "我们去公园吧"
    assert state.start > 0

    # User can drag start handle outward back into clause 0 freely.
    assert state.set_start(0)
    assert state.selected_original() == "今天天气很好我们去公园吧"

    # Targeting by anchor_char picks clause 0 cleanly.
    c0 = sentence_bounds([line], 0, anchor_char=2)
    assert c0 == (0, c1[0] - 1)
    assert SaveStripState([line], *c0).selected_original() == "今天天气很好"


def test_adjust_defaults_to_clause_when_older_save_lacks_word_bounds() -> None:
    row = SessionLine(
        session_id="sess-1",
        number=1,
        at=NOW.isoformat(),
        original="First clause. Second clause!",
        translation="Primer tramo. Segundo tramo!",
        spoken_language="en",
        source_id="Video",
    )
    lines = build_strip_lines_from_session([row], translation_language="es")
    assert len(lines) == 1
    older = SavedSentence(
        "s-old",
        "First clause. Second clause!",
        "Primer tramo. Segundo tramo!",
        (SentencePart("First clause. Second clause!", "Primer tramo. Segundo tramo!"),),
        NOW,
        session_id="sess-1",
        line_number=1,
        spoken_language="en",
    )
    state = SaveStripState.from_saved_sentence(lines, older, clause_index=1)
    assert state.selected_original() == "Second clause!"
    assert state.start > 0
    # Full line stays available to drag outward.
    assert state.set_start(0)
    assert state.selected_original() == "First clause. Second clause!"


def test_adjust_keeps_explicit_saved_word_bounds_over_clause_hint() -> None:
    row = SessionLine(
        session_id="sess-1",
        number=1,
        at=NOW.isoformat(),
        original="One two. Three four.",
        translation="",
        spoken_language="en",
        source_id="Video",
    )
    lines = build_strip_lines_from_session([row])
    explicit = SavedSentence(
        "s-exp",
        "two. Three",
        "",
        (SentencePart("two. Three", ""),),
        NOW,
        session_id="sess-1",
        line_number=1,
        start_line_id="1",
        start_word_index=1,
        end_line_id="1",
        end_word_index=2,
        spoken_language="en",
    )
    state = SaveStripState.from_saved_sentence(lines, explicit, clause_index=0)
    assert state.selected_original() == "two. Three"
