"""History's large synthetic archive budgets (projects 1027 and 1057).

The 10,000-session case is opt-in for the slow-budget CI run; the 1,000 case
keeps the same 700-line shape in ordinary checks. Both timings are judged by
the repository's budget judge rather than by an ad-hoc stopwatch assertion.
"""

from __future__ import annotations

import os
import sqlite3
import statistics
import time
from collections.abc import Callable, Iterator, Sequence
from datetime import UTC, datetime
from functools import partial
from pathlib import Path

import pytest
from tests import budget_judge
from tests.budget_judge import Sampled, within

from polyglotic_desktop.adapters.sqlite_history import SqliteHistory
from polyglotic_desktop.core.history import KeepFor, Retention
from polyglotic_desktop.perf.budgets import Budget
from polyglotic_desktop.ports.history import SessionHeader, SessionLine

HEADERS = Budget("history_headers", 20.0, "History first 1,000 session headers")
OPEN = Budget("history_open_at_line", 100.0, "History opens a session at a line")
SEARCH = Budget("history_search_10000", 300.0, "History search at 10,000 sessions")
HEADER_PAGE = 1_000
"""A full page of session headers, as requested by the History UI."""
LINES_PER_SESSION = 700
RUNS = 10
NOW = datetime(2026, 11, 28, tzinfo=UTC)

WRITE_BUDGET = 0.10
"""A held batch's write may cost at most 10% more with the index (1057's brief)."""
BROKEN_BELOW = -0.20
"""An overhead under -20% means the comparison itself is broken: the indexed
side does strictly more work, so only noise can make it that much faster."""


def write_judged_here() -> bool:
    """Whether this machine judges `WRITE_BUDGET`: a ratio of two timed
    batches. GitHub's shared VMs are too noisy for it (the public copy read
    +10.3 % and a broken negative on 2026-12-01 where gpubox passed), so there
    it is noted, not judged - the public copy's own rule for budgets: the
    train's own runners judge them."""
    return os.environ.get("RUNNER_ENVIRONMENT") != "github-hosted"


WRITE_ROUNDS = 5
"""Baseline and indexed batches alternate this many times (at least 5), and
the medians are compared, so warm-up, file growth and fsync noise fall on both."""
BATCHES_PER_ROUND = 20
LINES_PER_BATCH = 50
PLANTED_SESSIONS = 100
PLANTED_SLOW_TRIGGER = """CREATE TRIGGER planted_slow_index AFTER INSERT ON lines BEGIN
 INSERT INTO lines_search(rowid, original, translation, edited)
 VALUES (new.rowid, new.original, new.translation, new.edited);
END"""


def _write_batches(store: SqliteHistory, prefix: str) -> float:
    """Seconds to write BATCHES_PER_ROUND held batches of all-new lines, the
    common write path, timing only `add_lines`."""
    spent = 0.0
    for batch in range(BATCHES_PER_ROUND):
        item = SessionHeader(
            f"{prefix}-{batch}",
            NOW.isoformat(),
            None,
            "video",
            "made-up",
            "en",
            "Invented",
            "",
            False,
        )
        store.add_session(item)
        lines = [
            SessionLine(item.id, n, NOW.isoformat(), f"invented {n}", "made up")
            for n in range(LINES_PER_BATCH)
        ]
        started = time.perf_counter()
        store.add_lines(item, lines)
        spent += time.perf_counter() - started
    return spent


def _write_overhead(archive: SqliteHistory, *, extra: str = "") -> float:
    """The index's cost on the write path, in the same file: the baseline has
    the search triggers dropped (today's write path, no index work), the
    indexed side has them (plus `extra`, a planted fault). The two alternate,
    which goes first swapping each round, and the medians are compared."""
    db = archive._db
    triggers = [
        sql
        for (sql,) in db.execute(
            "SELECT sql FROM sqlite_master WHERE type='trigger'"
            " AND tbl_name='lines' AND name LIKE 'lines_search%'"
        )
    ]
    names = [
        name
        for (name,) in db.execute(
            "SELECT name FROM sqlite_master WHERE type='trigger'"
            " AND tbl_name='lines' AND name LIKE 'lines_search%'"
        )
    ]
    assert triggers, "the search triggers are missing"

    def plain(prefix: str) -> float:
        for name in names:
            db.execute(f"DROP TRIGGER {name}")
        db.commit()
        try:
            return _write_batches(archive, prefix)
        finally:
            for sql in triggers:
                db.execute(sql)
            db.commit()

    def indexed(prefix: str) -> float:
        if not extra:
            return _write_batches(archive, prefix)
        db.execute(extra)
        db.commit()
        try:
            return _write_batches(archive, prefix)
        finally:
            db.execute("DROP TRIGGER planted_slow_index")
            db.commit()

    baseline: list[float] = []
    with_index: list[float] = []
    for round_ in range(WRITE_ROUNDS):
        sides = [(baseline, plain, "old"), (with_index, indexed, "new")]
        for into, write, prefix in sides if round_ % 2 == 0 else sides[::-1]:
            into.append(write(f"{prefix}-{round_}"))
    return statistics.median(with_index) / statistics.median(baseline) - 1


def _fixture_lines(
    session: int, session_id: str
) -> Iterator[tuple[str, int, str, str, str]]:
    for number in range(LINES_PER_SESSION):
        yield (
            session_id,
            number,
            f"2026-11-28T00:{session % 60:02d}:{number % 60:02d}+00:00",
            f"Made-up lesson {session} line {number} ordinary words",
            "An invented translation",
        )


def _fill(path: Path, sessions: int) -> None:
    archive = SqliteHistory(path, rules=Retention(KeepFor.FOREVER), now=NOW)
    db = archive._db
    db.execute("BEGIN")
    for session in range(sessions - 1):
        session_id = f"synthetic-{session}"
        db.execute(
            "INSERT INTO sessions (id, started_at, ended_at, app_category, source_id,"
            " languages, title, notes, keep, digest) VALUES (?, ?, NULL, 'video',"
            " 'made-up', 'en', 'Invented', '', 0, 'benchmark')",
            (session_id, f"2026-11-28T00:{session % 60:02d}:00+00:00"),
        )
        db.executemany(
            "INSERT INTO lines(session_id, number, at, original, translation, edited)"
            " VALUES (?, ?, ?, ?, ?, NULL)",
            _fixture_lines(session, session_id),
        )
    db.commit()

    # The opened session needs the same digest as a real saved transcript.
    last = sessions - 1
    session_id = f"synthetic-{last}"
    header = SessionHeader(
        session_id,
        f"2026-11-28T00:{last % 60:02d}:00+00:00",
        None,
        "video",
        "made-up",
        "en",
        "Invented",
        "",
        False,
    )
    archive.add_lines(
        header, (SessionLine(*row) for row in _fixture_lines(last, session_id))
    )
    while archive.index_search_chunk(10_000):
        pass
    archive.close()


def _sample(read: Callable[[], Sequence[object]]) -> Sampled:
    runs = []
    for _ in range(RUNS):
        started = time.perf_counter()
        result = read()
        runs.append((time.perf_counter() - started) * 1_000)
        assert result
    return Sampled(tuple(runs))


@pytest.mark.parametrize("sessions", [1_000, 10_000])
@pytest.mark.slow_budget
def test_history_search_write_and_size_budgets(tmp_path: Path, sessions: int) -> None:
    if sessions == 10_000 and os.environ.get("POLYGLOTIC_SLOW_BUDGETS") != "1":
        pytest.skip("10,000 sessions run in the slow-budget CI job")
    path = tmp_path / f"history-{sessions}.db"
    _fill(path, sessions)
    archive = SqliteHistory(path, rules=Retention(KeepFor.FOREVER), now=NOW)
    headers = partial(archive.list_sessions, limit=HEADER_PAGE)
    open_at_line = partial(
        archive.open_at, f"synthetic-{sessions - 1}", LINES_PER_SESSION // 2
    )
    assert len(headers()) == HEADER_PAGE
    assert any(row.number == LINES_PER_SESSION // 2 for row in open_at_line())
    within(HEADERS, partial(_sample, headers))
    within(OPEN, partial(_sample, open_at_line))
    sample: list[Sampled] = []

    def take() -> Sampled:
        found = _sample(
            partial(archive.search_lines, f"lesson {sessions - 1} line 699")
        )
        sample.append(found)
        return found

    within(SEARCH, take)

    write_overhead = _write_overhead(archive)
    archive.index_search_chunk(10_000)
    archive.close()

    indexed_size = path.stat().st_size
    measured = sqlite3.connect(path)
    content_size = sum(
        row[0]
        for row in measured.execute(
            "SELECT sum(pgsize) FROM dbstat WHERE name NOT LIKE 'lines_search%'"
        )
    )
    measured.close()
    growth = indexed_size / content_size - 1
    budget_judge.NOTES.append(
        f"history {sessions}x{LINES_PER_SESSION}: search p95 "
        f"{statistics.quantiles(sample[-1].runs, n=20)[18]:.1f} ms; "
        f"write {write_overhead:+.1%}; "
        f"database {indexed_size / 1_048_576:.1f} MiB, index growth {growth:.1%}"
    )
    assert growth <= 0.60
    if not write_judged_here():
        return
    assert write_overhead >= BROKEN_BELOW, (
        f"a broken measurement: {write_overhead:+.1%}"
    )
    assert write_overhead <= WRITE_BUDGET


def test_the_write_comparison_catches_a_planted_slow_write(tmp_path: Path) -> None:
    """The write measurement is only worth its budget if it sees a slow write:
    the first design's unconditional index-on-insert trigger (63-76% on Codex
    Cloud) is planted on a small archive and must come out over budget."""
    path = tmp_path / "history-planted.db"
    _fill(path, PLANTED_SESSIONS)
    archive = SqliteHistory(path, rules=Retention(KeepFor.FOREVER), now=NOW)
    try:
        overhead = _write_overhead(archive, extra=PLANTED_SLOW_TRIGGER)
    finally:
        archive.close()
    assert overhead > WRITE_BUDGET, f"the planted slow write measured {overhead:+.1%}"


def test_the_write_budget_is_judged_on_the_trains_runners_only(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """2026-12-01: the public copy on GitHub's shared VMs failed this budget
    twice (+10.3 %, then a broken negative) where gpubox passed it."""
    monkeypatch.setenv("RUNNER_ENVIRONMENT", "github-hosted")
    assert not write_judged_here()
    monkeypatch.setenv("RUNNER_ENVIRONMENT", "self-hosted")
    assert write_judged_here()
    monkeypatch.delenv("RUNNER_ENVIRONMENT")
    assert write_judged_here()
