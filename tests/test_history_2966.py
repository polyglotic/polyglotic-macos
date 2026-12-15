"""Project 2966: Desk verification and regression tests for 2962 (History batching,
dense ref reads, SessionLine.with_number, GroupTranscript._numbers).
"""

from __future__ import annotations

import json
import random
import threading
import time
from dataclasses import fields, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from tools.pytest_budgets_not_judged import budgets_not_judged

from polyglotic_desktop.adapters.run_health import CleanShutdown
from polyglotic_desktop.adapters.sqlite_history import SqliteHistory
from polyglotic_desktop.app.session_marks import AddMarkOp
from polyglotic_desktop.app.sessions import (
    WRITE_BATCH_LINES,
    SessionRecorder,
    caption_archive,
)
from polyglotic_desktop.core.history import KeepFor, Retention
from polyglotic_desktop.core.listening.captions import (
    CaptionKind,
    CaptionUpdate,
    Clause,
    Language,
)
from polyglotic_desktop.core.listening.sources import SourceId
from polyglotic_desktop.core.listening.timing import CaptionId
from polyglotic_desktop.ports.history import (
    LineRef,
    SessionHeader,
    SessionLine,
    SessionMark,
)
from polyglotic_desktop.ui_next.history_groups import GroupTranscript

NOW = datetime(2026, 12, 12, 9, 0, tzinfo=UTC)


def _header(session_id: str = "session-1", source_id: str = "app-1") -> SessionHeader:
    return SessionHeader(
        id=session_id,
        started_at=NOW.isoformat(),
        ended_at=None,
        app_category="browser",
        source_id=source_id,
        languages="en",
        title="",
        notes="",
        keep=False,
    )


def _update(
    cid: str,
    text: str,
    *,
    source: str = "app",
    lang: str = "en",
    languages_heard: tuple[str, ...] = ("en",),
) -> CaptionUpdate:
    return CaptionUpdate(
        CaptionId(cid),
        SourceId(source),
        CaptionKind.FINISHED,
        (Clause(text, {Language("es"): f"es:{text}"}),),
        Language(lang),
        tuple(Language(code) for code in languages_heard),
    )


def test_urgent_ops_never_overtake_pending_finished_captions(tmp_path: Path) -> None:
    """2966: edit_line, pin, queue_mark, recent_sessions, latest_session, end,
    delete, and mid-session language-header updates must never overtake or lose
    pending batched _Finished captions."""
    archive_path = tmp_path / "history.db"
    subscription = caption_archive(
        lambda: SqliteHistory(archive_path, rules=Retention(KeepFor.FOREVER), now=NOW),
        rules=Retention(KeepFor.FOREVER),
        now=lambda: NOW,
        enabled=True,
    )
    assert subscription is not None
    try:
        # Line 1 with empty languages_heard, then line 2 populates languages_heard
        # (triggers SessionHeader replacement mid-session, like a language switch).
        ref1 = subscription(
            _update("c-1", "First line", languages_heard=()),
        )
        ref2 = subscription(
            _update("c-2", "Second line", lang="ja", languages_heard=("ja",)),
        )
        assert ref1 is not None and ref2 is not None
        assert ref1.session_id == ref2.session_id
        session_id = ref1.session_id

        # Immediately issue urgent ops while lines 1-2 would otherwise sit in
        # FINISHED_BATCH_WAIT_SECONDS (20 ms).
        subscription.recorder.edit_line(ref1, ("First edited", "Primero editado"))
        pinned = subscription.recorder.pin(session_id)
        subscription.recorder.queue_mark(
            AddMarkOp(
                SessionMark(session_id, ref2.line_number, "sentence", "s-1", 0, 6)
            )
        )
        latest = subscription.recorder.latest_session()
        recent = subscription.recorder.recent_sessions(limit=5)

        assert pinned.result(timeout=5) is True
        latest_header = latest.result(timeout=5)
        recent_headers = recent.result(timeout=5)
        assert latest_header is not None and latest_header.id == session_id
        assert [h.id for h in recent_headers] == [session_id]

        # Queue another session and delete it immediately after a finished caption.
        ref_del = subscription(_update("c-del", "Temporary", source="other-app"))
        assert ref_del is not None
        subscription.recorder.delete(ref_del.session_id, only_unkept=False)

        finished = subscription.finish_session()
        ended = finished.complete.result(timeout=5)
        assert "app" in ended
        assert ended["app"] == (session_id, 2)
    finally:
        subscription.close()

    reopened = SqliteHistory(archive_path, rules=Retention(KeepFor.FOREVER), now=NOW)
    try:
        header = reopened.get_session(session_id)
        assert header is not None
        assert header.keep is True
        assert header.ended_at is not None
        assert reopened.get_session(ref_del.session_id) is None

        lines = reopened.lines_after(session_id, None, limit=10)
        assert [row.number for row in lines] == [1, 2]
        assert lines[0].original == "First line"
        assert lines[0].edited_original == "First edited"
        assert lines[0].edited_translation == "Primero editado"
        assert lines[1].original == "Second line"
        assert lines[1].spoken_language == "ja"

        marks = reopened.marks(session_id)
        assert len(marks) == 1
        assert marks[0].line == 2
        assert marks[0].saved_id == "s-1"
    finally:
        reopened.close()


def test_clean_shutdown_drains_batched_finished_captions_without_loss(
    tmp_path: Path,
) -> None:
    _drain_batched_captions(tmp_path)


@pytest.mark.timing
def test_clean_shutdown_drains_batched_captions_within_deadline(tmp_path: Path) -> None:
    elapsed = _drain_batched_captions(tmp_path)
    if not budgets_not_judged():
        assert elapsed < 3.0


def _drain_batched_captions(tmp_path: Path) -> float:
    """2966: CleanShutdown's 3 s deadline must drain every pending batched
    _Finished caption cleanly on quit without losing a single line."""
    archive_path = tmp_path / "history.db"
    subscription = caption_archive(
        lambda: SqliteHistory(archive_path, rules=Retention(KeepFor.FOREVER), now=NOW),
        rules=Retention(KeepFor.FOREVER),
        now=lambda: NOW,
        enabled=True,
    )
    assert subscription is not None
    timed_out: list[str] = []
    forced: list[int] = []
    count = 35
    refs = [
        subscription(_update(f"q-{i}", f"Caption {i}")) for i in range(1, count + 1)
    ]
    assert all(ref is not None for ref in refs)
    session_id = refs[0].session_id  # type: ignore[union-attr]

    shutdown = CleanShutdown(
        [("history", subscription.close)],
        deadline=3.0,
        timed_out=timed_out.append,
        force_exit=forced.append,
    )
    started = time.monotonic()
    shutdown()
    elapsed = time.monotonic() - started

    assert timed_out == []
    assert forced == []

    reopened = SqliteHistory(archive_path, rules=Retention(KeepFor.FOREVER), now=NOW)
    try:
        header = reopened.get_session(session_id)
        assert header is not None
        assert header.ended_at is not None
        loaded = reopened.lines_after(session_id, None, limit=count + 5)
        assert [row.original for row in loaded] == [
            f"Caption {i}" for i in range(1, count + 1)
        ]
    finally:
        reopened.close()
    return elapsed


def test_write_batching_different_header_finished_preserves_urgent_pending() -> None:
    """2966 regression: when _Write batching peeks a _Finished for a different
    header, pushing it to `taken` must not convert it into _Write and decrement
    `_urgent_pending` / clear `_urgent` while a real urgent op is still queued."""
    entered_a = threading.Event()
    release_a = threading.Event()
    urgent_during_b: list[tuple[int, bool]] = []

    def write(header: SessionHeader, lines: list[SessionLine]) -> None:
        if header.id == "sess-a":
            entered_a.set()
            assert release_a.wait(timeout=5)
        elif header.id == "sess-b":
            urgent_during_b.append(
                (recorder._urgent_pending, recorder._urgent.is_set())
            )

    recorder = SessionRecorder(write, enabled=True)
    header_a = _header("sess-a", "app-a")
    header_b = _header("sess-b", "app-b")
    header_c = _header("sess-c", "app-c")
    try:
        # 1. Queue a _Write (urgent) for sess-a; worker enters write(sess-a) and blocks.
        # Actually, _Write batches for 5 ms BEFORE calling write(), so queue a
        # blocker _Write(sess-a) first, wait until write(sess-a) is entered, THEN
        # enqueue: _Write(sess-a2), _Finished(sess-b), _Finished(sess-c), _Flush.
        recorder.write(
            header_a, [SessionLine("sess-a", 1, NOW.isoformat(), "a1", "ta1")]
        )
        assert entered_a.wait(timeout=5)

        header_a2 = _header("sess-a2", "app-a2")
        recorder.write(
            header_a2, [SessionLine("sess-a2", 1, NOW.isoformat(), "a2", "ta2")]
        )
        recorder.finished_caption(
            header_b, 1, NOW, _update("b-1", "b1", source="app-b"), 0.0, False
        )
        recorder.finished_caption(
            header_c, 1, NOW, _update("c-1", "c1", source="app-c"), 0.0, False
        )
        flushed = recorder.flushed()

        release_a.set()
        flushed.result(timeout=5)

        assert len(urgent_during_b) == 1
        pending, event_set = urgent_during_b[0]
        assert pending >= 1, (
            f"_urgent_pending dropped to {pending} while _Flush was still queued"
        )
        assert event_set is True, (
            "_urgent event was cleared prematurely while _Flush was still queued"
        )
    finally:
        release_a.set()
        recorder.close()


def test_finished_caption_burst_above_batch_size_keeps_urgent_until_drained() -> None:
    """2966 regression: when more than WRITE_BATCH_LINES finished captions are
    queued, batch 1 must not clear `_urgent` while another full batch is waiting."""
    entered_gate = threading.Event()
    release_gate = threading.Event()
    first_batch_done = threading.Event()
    urgent_after_first_batch: list[bool] = []
    batches: list[int] = []

    def write(header: SessionHeader, lines: list[SessionLine]) -> None:
        if header.id == "gate":
            entered_gate.set()
            assert release_gate.wait(timeout=5)
            return
        batches.append(len(lines))
        if len(batches) == 1:
            urgent_after_first_batch.append(recorder._urgent.is_set())
            first_batch_done.set()

    recorder = SessionRecorder(write, enabled=True)
    gate = _header("gate", "gate")
    burst = _header("burst", "app")
    try:
        recorder.write(gate, [SessionLine("gate", 1, NOW.isoformat(), "g", "tg")])
        assert entered_gate.wait(timeout=5)

        total = WRITE_BATCH_LINES * 2 + 10
        for i in range(1, total + 1):
            recorder.finished_caption(
                burst, i, NOW, _update(f"burst-{i}", f"Line {i}"), 0.0, False
            )

        release_gate.set()
        assert first_batch_done.wait(timeout=5)
        assert recorder.flush(timeout=5)
        assert sum(batches) == total
        assert batches[0] == WRITE_BATCH_LINES
        assert urgent_after_first_batch == [True]
    finally:
        release_gate.set()
        recorder.close()


def _json_each_lines_for_refs(
    archive: SqliteHistory, refs: list[LineRef]
) -> list[SessionLine]:
    """Reference implementation matching the pre-2962 json_each SQL path."""
    if not refs:
        return []
    rows = archive._db.execute(
        f"SELECT {archive._LINE_COLUMNS} FROM json_each(?) AS requested"
        " JOIN lines ON lines.session_id=json_extract(requested.value, '$[0]')"
        " AND lines.number=json_extract(requested.value, '$[1]')"
        " LEFT JOIN line_edits ON line_edits.session_id=lines.session_id"
        " AND line_edits.line=lines.number ORDER BY requested.key",
        (json.dumps([(ref.session_id, ref.line_number) for ref in refs]),),
    )
    return [SessionLine(*row) for row in rows]


def test_lines_for_dense_refs_matches_json_each_on_random_ref_sets(
    tmp_path: Path,
) -> None:
    """2966 property-style check: _lines_for_dense_refs must match the json_each
    path byte-for-byte across gaps, multiple sessions, edited/restored lines,
    deleted/missing lines, duplicates, and unsorted refs."""
    archive = SqliteHistory(
        tmp_path / "history.db", rules=Retention(KeepFor.FOREVER), now=NOW
    )
    sessions = [_header(f"s-{i}", f"app-{i}") for i in range(4)]
    try:
        for s_idx, header in enumerate(sessions):
            # Intentionally create gaps in line numbers (skip multiples of 7).
            lines = [
                SessionLine(
                    header.id,
                    n,
                    (NOW + timedelta(seconds=n * 3 + s_idx)).isoformat(),
                    f"orig-{s_idx}-{n}",
                    f"trans-{s_idx}-{n}",
                    spoken_language="ja" if s_idx % 2 else "en",
                    by_you=bool(n % 2),
                    source_id=header.source_id,
                    start_ms=n * 100,
                    end_ms=n * 100 + 80,
                )
                for n in range(1, 90)
                if n % 7 != 0
            ]
            archive.add_lines(header, lines)

        # Apply edits to a subset of lines, and edit+restore another subset.
        for s_idx, header in enumerate(sessions):
            for n in (2, 11, 25, 44, 67):
                archive.edit_line(
                    header.id,
                    n,
                    f"edited-orig-{s_idx}-{n}",
                    "" if n == 25 else f"edited-trans-{s_idx}-{n}",
                    (NOW + timedelta(minutes=2)).isoformat(),
                )
            archive.edit_line(
                header.id,
                30,
                "temp",
                "temp-t",
                (NOW + timedelta(minutes=3)).isoformat(),
            )
            archive.restore_line(header.id, 30)

        # Delete one session completely to test deleted-session refs.
        archive.delete_session("s-3")

        rng = random.Random(2966)
        session_ids = ["s-0", "s-1", "s-2", "s-3", "missing-session"]
        for trial in range(60):
            mode = trial % 5
            if mode == 0:
                # Dense multi-session with gaps and nearby missing numbers (hits dense path!).
                refs = [
                    LineRef(sid, n)
                    for n in range(1, 55)
                    for sid in ("s-0", "s-1")
                    if rng.random() < 0.85
                ]
                refs.extend([LineRef("s-0", 7), LineRef("s-1", 14), LineRef("s-0", 58)])
            elif mode == 1:
                # Unsorted / shuffled with duplicates across sessions including deleted.
                pool = [
                    LineRef(rng.choice(session_ids), rng.randint(0, 95))
                    for _ in range(rng.randint(1, 80))
                ]
                refs = pool + rng.choices(pool, k=min(20, len(pool)))
                rng.shuffle(refs)
            elif mode == 2:
                # Dense single session reversed with duplicates and edited lines.
                refs = [LineRef("s-2", n) for n in range(50, 0, -1)]
                refs.extend([LineRef("s-2", 11), LineRef("s-2", 25), LineRef("s-2", 7)])
            elif mode == 3:
                # All missing / deleted refs.
                refs = [LineRef("s-3", n) for n in range(1, 45)] + [
                    LineRef("s-0", n * 7) for n in range(1, 10)
                ]
            else:
                # Sparse + dense mix.
                refs = [
                    LineRef(rng.choice(("s-0", "s-1", "s-2")), rng.randint(1, 89))
                    for _ in range(rng.randint(0, 120))
                ]

            by_session: dict[str, list[int]] = {}
            for ref in refs:
                by_session.setdefault(ref.session_id, []).append(ref.line_number)

            expected = _json_each_lines_for_refs(archive, refs)
            dense_direct = (
                archive._lines_for_dense_refs(refs, by_session) if refs else []
            )
            via_public = archive.lines_for_refs(refs)
            assert dense_direct == expected, f"trial {trial} mode {mode}"
            assert via_public == expected, f"trial {trial} mode {mode}"
    finally:
        archive.close()


def test_session_line_with_number_and_group_transcript_numbering(
    tmp_path: Path,
) -> None:
    """2966: SessionLine.with_number preserves every dataclass field (including
    compare=False `matched`), and GroupTranscript._numbers preserves numbering
    across pages, source filters, marks, and search."""
    original = SessionLine(
        session_id="s-1",
        number=42,
        at=NOW.isoformat(),
        original="hello",
        translation="hola",
        edited="hello!",
        edited_original="hello!",
        edited_translation="hola!",
        edited_at=(NOW + timedelta(seconds=5)).isoformat(),
        matched="hel",
        spoken_language="en",
        by_you=True,
        source_id="mic",
        start_ms=100,
        end_ms=250,
        words_json='[{"original":[0,5],"start_ms":100,"end_ms":250}]',
        links_json='[{"original":[0,5],"translation":[0,4],"key":"k","confidence":1.0}]',
    )
    projected = original.with_number(7)
    replaced = replace(original, number=7)
    assert projected == replaced
    for f in fields(SessionLine):
        assert getattr(projected, f.name) == getattr(replaced, f.name), f.name
    assert projected.matched == "hel"

    # GroupTranscript numbering across 3 interleaved sessions and multiple pages.
    archive = SqliteHistory(
        tmp_path / "group.db", rules=Retention(KeepFor.FOREVER), now=NOW
    )
    h_a = _header("ga", "AppA")
    h_b = _header("gb", "AppB")
    h_c = _header("gc", "AppC")
    try:
        for idx, h in enumerate((h_a, h_b, h_c)):
            archive.add_lines(
                h,
                [
                    SessionLine(
                        h.id,
                        n,
                        (NOW + timedelta(seconds=n * 3 + idx)).isoformat(),
                        f"{h.source_id} needle-{n}"
                        if n % 5 == 0
                        else f"{h.source_id} line-{n}",
                        f"t-{h.source_id}-{n}",
                    )
                    for n in range(1, 21)
                ],
            )
        archive.add_mark(SessionMark("gb", 10, "sentence", "saved-10", 0, 4))

        group = GroupTranscript(
            archive,
            [h_a, h_b, h_c],
            {"ga": "AppA", "gb": "AppB", "gc": "AppC"},
        )

        # Page through all 60 lines in chunks of 15 via lines_after.
        collected: list[SessionLine] = []
        cursor: int | None = None
        while True:
            page = group.lines_after("ga", cursor, limit=15)
            if not page:
                break
            collected.extend(page)
            cursor = page[-1].number
        assert [row.number for row in collected] == list(range(60))

        # Verify lines_before and open_at match exact projected numbers.
        before = group.lines_before("ga", 30, limit=10)
        assert [row.number for row in before] == list(range(20, 30))
        opened = group.open_at("ga", 25, limit=10)
        assert [row.number for row in opened] == list(range(25, 35))
        all_after = group.all_lines_after("ga", 54, limit=10)
        assert [row.number for row in all_after] == list(range(55, 60))

        # Verify ref <-> number round-trip and mark projection.
        for n in range(60):
            ref = group.ref(n)
            assert group.number(ref.session_id, ref.line_number) == n
        marks = group.marks("ga")
        assert len(marks) == 1
        assert marks[0].line == group.number("gb", 10)

        # Verify source filter keeps original group numbers (not renumbered to 0..19).
        group.select_source("AppB")
        filtered = group.lines_after("ga", None, limit=30)
        assert len(filtered) == 20
        assert [row.number for row in filtered] == [1 + 3 * i for i in range(20)]
        assert all(row.session_id == "gb" for row in filtered)

        # Verify search finds projected group numbers under source filter.
        count, first = group.find_session_lines("ga", "needle-")
        assert count == 4
        assert first is not None
        assert first == group.number("gb", 5)
        nxt = group.find_next_session_line("ga", "needle-", after=first)
        assert nxt == group.number("gb", 10)
    finally:
        archive.close()
