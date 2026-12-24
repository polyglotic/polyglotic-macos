"""Pure-Python tests for partitioning session words into New vs Unknown."""

from __future__ import annotations

from datetime import date
from types import SimpleNamespace

from polyglotic_desktop.core.learning.exposures import ExposureCount
from polyglotic_desktop.core.shared import EntryFacts, EntryId
from polyglotic_desktop.ui_next.session_words import (
    SessionWord,
    _session_utc_date,
    partition_session_words,
)

TODAY = date(2026, 12, 22)
EARLIER = date(2026, 12, 20)


def _word(eid: str, rank: int = 100) -> SessionWord:
    entry_id = EntryId(eid)
    return SessionWord(
        entry_id=entry_id,
        facts=EntryFacts(entry_id, rank, None, False),
        text=eid,
        headword=eid,
        traditional=eid,
        reading="",
        meaning="",
        language="zh",
        count=1,
        frequency_rank=rank,
        line_number=1,
        session_id="s1",
        source_line_number=1,
        source_sentence="",
        source_translation="",
    )


def _learner(first_heard_map: dict[EntryId, date | None]) -> object:
    vocab = SimpleNamespace(
        exposures=lambda eid: ExposureCount(first_heard=first_heard_map.get(eid))
    )
    return SimpleNamespace(of=lambda _lang: SimpleNamespace(vocabulary=vocab))


def test_session_utc_date_parses_iso_and_handles_invalid() -> None:
    assert _session_utc_date("2026-12-22T23:30:00Z") == date(2026, 12, 22)
    # 2026-12-22T01:00+11:00 is 2026-12-21T14:00Z in UTC.
    assert _session_utc_date("2026-12-22T01:00:00+11:00") == date(2026, 12, 21)
    assert _session_utc_date("") is None
    assert _session_utc_date("not-a-date") is None


def test_partition_session_words_splits_first_heard_today_vs_other_without_dups() -> (
    None
):
    w_new_1 = _word("w1", 10)
    w_prior = _word("w2", 20)
    w_untracked = _word("w3", 30)
    w_new_2 = _word("w4", 40)
    learner = _learner(
        {
            w_new_1.entry_id: TODAY,
            w_prior.entry_id: EARLIER,
            w_untracked.entry_id: None,
            w_new_2.entry_id: TODAY,
        }
    )
    new_words, unknown_words = partition_session_words(
        [w_new_1, w_prior, w_untracked, w_new_2],
        learner,  # type: ignore[arg-type]
        TODAY,
    )
    assert [w.entry_id for w in new_words] == [w_new_1.entry_id, w_new_2.entry_id]
    assert [w.entry_id for w in unknown_words] == [
        w_prior.entry_id,
        w_untracked.entry_id,
    ]
    assert {w.entry_id for w in new_words}.isdisjoint(w.entry_id for w in unknown_words)


def test_partition_session_words_falls_back_to_unknown_without_date_or_learner() -> (
    None
):
    words = [_word("w1"), _word("w2")]
    new_words, unknown_words = partition_session_words(words, None, TODAY)
    assert new_words == [] and unknown_words == words
    new_words, unknown_words = partition_session_words(
        words,
        _learner({EntryId("w1"): TODAY}),  # type: ignore[arg-type]
        None,
    )
    assert new_words == [] and unknown_words == words
