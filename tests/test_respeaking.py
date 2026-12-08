"""Historical re-spoken captions keep their marks, labels, and exports."""

import csv
import io
from dataclasses import replace
from datetime import UTC, datetime

from polyglotic_desktop.core.listening.captions import (
    CaptionKind,
    CaptionUpdate,
    Clause,
    Language,
)
from polyglotic_desktop.core.listening.history import CaptionHistory
from polyglotic_desktop.core.listening.sources import SourceId, SourceLabel
from polyglotic_desktop.core.listening.timing import CaptionId
from polyglotic_desktop.core.listening.transcript import as_csv, as_text
from polyglotic_desktop.ui_next.views.captions import Labels

DISCORD = SourceId("app-1")


def finished(caption_id: str, text: str = "我们明天见") -> CaptionUpdate:
    return CaptionUpdate(
        CaptionId(caption_id),
        DISCORD,
        CaptionKind.FINISHED,
        (Clause(text, {Language("en"): "See you tomorrow"}),),
        Language("zh"),
    )


AT = datetime(2026, 11, 20, 11, 0, tzinfo=UTC)


def history_with(respoken: bool) -> CaptionHistory:
    history = CaptionHistory(clock=lambda: AT)

    history.apply(replace(finished("r1"), respoken=respoken))
    return history


def test_the_mark_is_kept_in_the_history_as_theirs() -> None:
    (caption,) = history_with(True).captions
    assert caption.respoken and not caption.by_you and caption.source_id == DISCORD
    (plain,) = history_with(False).captions
    assert not plain.respoken


def test_its_label_names_whose_and_that_it_was_re_spoken() -> None:
    """Even with each caption's source hidden: whose it is shows."""
    (caption,) = history_with(True).captions
    labels = Labels({DISCORD: SourceLabel("Discord", "#4dd0e1")}, respoken="re-spoken")
    assert labels.of(caption) == ("Discord  re-spoken", "#4dd0e1")
    (plain,) = history_with(False).captions
    assert labels.of(plain) == ("", "")


def test_the_transcript_saves_it_as_theirs_marked_re_spoken() -> None:
    (caption,) = history_with(True).captions
    names = {DISCORD: "Discord"}
    text = as_text([caption], [Language("en")], sources=names)
    assert text.startswith("[11:00:00] Discord (re-spoken): 我们明天见")
    assert as_text([caption], [Language("en")]).startswith(
        "[11:00:00] (re-spoken): 我们明天见"
    )
    rows = list(csv.reader(io.StringIO(as_csv([caption], [Language("en")]))))
    assert rows[0][:4] == ["time", "you", "source", "respoken"]
    assert rows[1][1] == "no" and rows[1][3] == "yes"
