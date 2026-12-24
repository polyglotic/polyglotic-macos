"""Pure-Python ordering and stability checks for PanelTranscript keys."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from polyglotic_desktop.core.listening.captions import (
    CaptionKind,
    CaptionUpdate,
    Clause,
    Language,
)
from polyglotic_desktop.core.listening.sources import SourceId, SourceLabel
from polyglotic_desktop.core.listening.timing import CaptionId
from polyglotic_desktop.ui_next.views.captions import CaptionLines
from polyglotic_desktop.ui_next.views.side_panel import PanelTranscript
from polyglotic_desktop.ui_next.views.transcript import (
    SESSION_LINES,
    TRANSCRIPT_LINES,
    Transcript,
)

APP_A = SourceId("app-a")
APP_B = SourceId("app-b")
EN = Language("en")
T0 = datetime(2026, 12, 22, 10, 0, 0, tzinfo=UTC)


def _update(cid: str, source: SourceId, text: str) -> CaptionUpdate:
    return CaptionUpdate(
        CaptionId(cid),
        source,
        CaptionKind.FINISHED,
        (Clause(text), Clause("Second clause here.")),
        EN,
        (EN,),
    )


def test_panel_transcript_keys_do_not_overflow_or_collide_with_clause_keys() -> None:
    tick = [T0]

    def clock() -> datetime:
        return tick[0]

    tx_a = Transcript(APP_A, None, clock=clock)
    tx_b = Transcript(APP_B, None, clock=clock)
    # Opt in explicitly to clause projection while default split_clauses stays False.
    tx_a.captions = CaptionLines(
        (APP_A,),
        None,
        keep=TRANSCRIPT_LINES,
        keep_earlier=SESSION_LINES,
        clock=clock,
        split_clauses=True,
    )
    tx_b.captions = CaptionLines(
        (APP_B,),
        None,
        keep=TRANSCRIPT_LINES,
        keep_earlier=SESSION_LINES,
        clock=clock,
        split_clauses=True,
    )
    panel = PanelTranscript()
    panel.sources = {
        APP_A: (SourceLabel("A", "#4dd0e1"), tx_a),
        APP_B: (SourceLabel("B", "#ff8a65"), tx_b),
    }

    assert tx_a.apply(_update("a1", APP_A, "First clause A."))
    tick[0] = T0 + timedelta(seconds=1)
    assert tx_b.apply(_update("b1", APP_B, "First clause B."))
    tick[0] = T0 + timedelta(seconds=2)
    assert tx_a.apply(_update("a2", APP_A, "Third clause A."))
    tick[0] = T0 + timedelta(seconds=3)
    assert tx_b.apply(_update("b2", APP_B, "Third clause B."))

    # Confirm clause projection produced keys >= 2**63 on both sources.
    assert any(line.key >= (1 << 63) for line in tx_a.all_lines)
    assert any(line.key >= (1 << 63) for line in tx_b.all_lines)

    assert panel.refresh()
    first = panel.all_lines
    keys = [line.key for line in first]
    assert len(keys) == len(set(keys))
    assert keys == sorted(keys)
    assert [line.source for line in first] == [
        APP_A,
        APP_A,
        APP_B,
        APP_B,
        APP_A,
        APP_A,
        APP_B,
        APP_B,
    ]

    # Adding a new line preserves every earlier projected key.
    tick[0] = T0 + timedelta(seconds=4)
    assert tx_a.apply(_update("a3", APP_A, "Fourth clause A."))
    assert panel.refresh()
    assert [line.key for line in panel.all_lines[: len(keys)]] == keys
