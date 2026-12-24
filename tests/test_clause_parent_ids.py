"""Regression tests for resolving `~c` clause handles to parent caption IDs."""

from __future__ import annotations

import threading
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

from polyglotic_desktop.app.sessions import CaptionArchiveSubscription
from polyglotic_desktop.core.history import (
    AppCategory,
    AppFacts,
    KeepFor,
    Retention,
    SourceFacts,
)
from polyglotic_desktop.core.listening.captions import (
    CaptionKind,
    CaptionUpdate,
    Clause,
    Language,
)
from polyglotic_desktop.core.listening.clause_id import (
    parent_caption_id,
    parse_clause_handle,
)
from polyglotic_desktop.core.listening.clause_projection import Occurrence
from polyglotic_desktop.core.listening.history import CaptionHistory
from polyglotic_desktop.core.listening.recent_speech import HeldSpeech, RecentSpeech
from polyglotic_desktop.core.listening.sources import SourceId
from polyglotic_desktop.core.listening.timing import CaptionId
from polyglotic_desktop.platform.audio_buffer import PcmRing
from polyglotic_desktop.platform.clip_recorder import (
    ClipRecorder,
    _Caption,
    _Window,
)
from polyglotic_desktop.platform.clip_store import ClipStore
from polyglotic_desktop.ports.capture import SourceCategory
from polyglotic_desktop.ports.history import LineRef


@pytest.mark.parametrize(
    ("source", "raw", "generation", "ordinal"),
    [
        ("app:demo", "1", 0, 0),
        ("made-up-player", "known-1", 1, 0),
        ("app", "app-00040", 0, 1),
        ("S", "123", 0, 0),
        ("S", "card:x", 0, 0),
        ("S", "~c:猫", 0, 0),
        ("S", "", 0, 0),
        ("src:with:colons", "id:with:colons", 2, 5),
    ],
)
def test_clause_handle_round_trips_to_parent_caption_id(
    source: str, raw: str, generation: int, ordinal: int
) -> None:
    occurrence = Occurrence(CaptionId(raw), generation, (CaptionId(raw),), None)
    handle = occurrence.handle(SourceId(source), ordinal)
    assert parent_caption_id(handle) == CaptionId(raw)
    if handle.startswith("~c"):
        assert parse_clause_handle(handle) == (
            source,
            CaptionId(raw),
            generation,
            ordinal,
        )


@pytest.mark.parametrize(
    "raw",
    [
        "plain-id",
        "123",
        "card:x",
        "~c:猫",
        "~c99:short",
        "~c1:a2:bc",
        "~c1:S1:A1:x1:0",
        "~c1:S1:A1:01:0extra",
        "~c٢:ab1:11:01:0",
        "",
    ],
)
def test_non_clause_and_malformed_ids_pass_through_safely(raw: str) -> None:
    assert parse_clause_handle(raw) is None
    assert parent_caption_id(raw) == CaptionId(raw)


def test_history_resolves_clause_handle_to_parent_caption() -> None:
    history = CaptionHistory()
    source = SourceId("app:demo")
    parent_id = CaptionId("1")
    clause_id = Occurrence(parent_id, 0, (parent_id,), None).handle(source, 0)
    assert clause_id == CaptionId("~c8:app:demo1:11:01:0")

    update = CaptionUpdate(
        parent_id,
        source,
        CaptionKind.LIVE,
        (Clause("hello", {}),),
        language=Language("en"),
    )
    history.apply(update)

    found = history.caption(clause_id)
    assert found is not None
    assert found.caption_id == parent_id

    ended = history.ended(clause_id)
    assert ended is not None
    assert ended.caption_id == parent_id

    history.apply(CaptionUpdate(parent_id, source, CaptionKind.WITHDRAWN, ()))
    assert history.dismissed(clause_id) is True


def test_recent_speech_resolves_clause_handle_to_parent_audio() -> None:
    speech = RecentSpeech(clock=lambda: 10.0)
    source = SourceId("app:demo")
    parent_id = CaptionId("1")
    clause_id = Occurrence(parent_id, 0, (parent_id,), None).handle(source, 1)
    held = HeldSpeech(
        caption_id=parent_id,
        source_id=source,
        category=SourceCategory.VIDEO,
        start=1.0,
        end=2.5,
        audio=b"opus-bytes",
    )
    speech.add(held)
    assert speech.get(clause_id) == held


def test_session_archive_line_for_and_link_heard_resolve_clause_handles() -> None:
    linked: list[tuple[str, int, object]] = []
    recorder = SimpleNamespace(
        finished_caption=lambda *_args, **_kwargs: None,
        link_heard=lambda sid, line, words: linked.append((sid, line, words)),
        forget_heard=lambda _word_id: None,
        queue_mark=lambda *_args, **_kwargs: None,
    )
    archive = CaptionArchiveSubscription(
        recorder=recorder,  # type: ignore[arg-type]
        now=lambda: datetime(2026, 12, 22, 6, 0, tzinfo=UTC),
        rules=Retention(keep_for=KeepFor.FOREVER, never_keep_from=frozenset()),
        perf_clock=lambda: 100.0,
    )
    archive.describe = lambda _source: SourceFacts(AppFacts(AppCategory.VIDEO))
    source = SourceId("app:demo")
    parent_id = CaptionId("1")
    clause_id = Occurrence(parent_id, 0, (parent_id,), None).handle(source, 0)
    finished_update = CaptionUpdate(
        parent_id,
        source,
        CaptionKind.FINISHED,
        (Clause("hello", {}),),
        language=Language("en"),
    )
    ref = archive(finished_update)
    assert isinstance(ref, LineRef)
    assert archive.line_for(clause_id) == ref

    heard = (("word-1", "hello"),)
    archive.link_heard(
        CaptionUpdate(
            clause_id,
            source,
            CaptionKind.FINISHED,
            (Clause("hello", {}),),
            language=Language("en"),
        ),
        heard,  # type: ignore[arg-type]
    )
    assert linked == [(ref.session_id, ref.line_number, heard)]


def test_clip_recorder_held_clip_resolves_clause_handle(tmp_path: Path) -> None:
    recorder = ClipRecorder(ClipStore(tmp_path))
    source = SourceId("app:demo")
    parent_id = CaptionId("1")
    clause_id = Occurrence(parent_id, 0, (parent_id,), None).handle(source, 0)
    window = _Window(source, "Demo", "session-1", threading.RLock())
    window.captions[parent_id] = _Caption(
        start=0,
        end=16000,
        at=0,
        ring=PcmRing(1),
        late_capture=False,
        audio=b"flac-bytes",
    )
    recorder._clipping[source] = window
    try:
        read = recorder.held_clip(source, clause_id)
        assert read is not None
        assert read() == b"flac-bytes"
    finally:
        recorder.close()


def test_review_line_for_pattern_parses_clause_handle_without_value_error() -> None:
    clause_id = "~c8:app:demo1:11:01:0"
    assert int(parent_caption_id(clause_id)) == 1
