"""History's search reads its index, and an edit never rewrites the heard line.

Rows 17 and 99 (U11, 2021). A real `SqliteHistory` in `tmp_path`; every
line here is made up.
"""

import re
import sqlite3
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path

from tests.ui_next.history_seed import save_history

from polyglotic_desktop.adapters.sqlite_history import SqliteHistory
from polyglotic_desktop.core.history import KeepFor, Retention
from polyglotic_desktop.ports.history import SessionHeader, SessionLine

NOW = datetime(2026, 11, 29, 12, tzinfo=UTC)
READS_LINES = re.compile(r"\b(lines|line_edits)\b")
"""A query-plan step on the lines or their fixes (not their `_search` index)."""
BY_KEY = re.compile(
    r"^SEARCH (lines|line_edits) USING "
    r"(INTEGER PRIMARY KEY \(rowid[=>]\?\)|INDEX \S+ \([^<>]*\))(?: LEFT-JOIN)?$"
)
"""The only ways a search may read them: one row by its rowid (from the
index), the unindexed tail past the watermark (`rowid>?`), or by an index
equality. A `SCAN`, or a rowid range over the indexed rows (`rowid<?`), reads
every line: a scan in all but name."""


def _open(path: Path) -> SqliteHistory:
    return SqliteHistory(path, rules=Retention(KeepFor.FOREVER), now=NOW)


def _session(store: SqliteHistory, n: int, texts: list[str]) -> SessionHeader:
    start = NOW - timedelta(hours=n)
    header = SessionHeader(
        f"s{n:03}",
        start.isoformat(),
        (start + timedelta(minutes=5)).isoformat(),
        "video",
        "local-source",
        "es,en",
        f"Made-up lesson {n}",
        "",
        True,
    )
    store.add_session(header)
    store.add_lines(
        header,
        [
            SessionLine(header.id, i, start.isoformat(), text, f"meaning {i}")
            for i, text in enumerate(texts)
        ],
    )
    return header


def test_a_three_letter_search_uses_the_index_not_a_scan(tmp_path: Path) -> None:
    path = tmp_path / "history.db"
    with closing(_open(Path(":memory:"))) as seed:
        for n in range(200):
            _session(seed, n, [f"linea {n} uno", f"otra frase {n}", "nada aqui"])
        seed.edit_line("s007", 1, "la casa roja", "the red house", NOW.isoformat())
        seed.edit_line("s150", 2, "una casa", "a house", NOW.isoformat())
        exact = _session(seed, 200, ["Eine Stra\u00dfe"])
        expanded = _session(seed, 201, ["Eine Strasse"])
        while seed.index_search_chunk():
            pass
        save_history(seed, path)

    store = _open(path)
    try:
        assert [row.id for row in store.search_sessions("Stra\u00dfe")] == [
            exact.id,
            expanded.id,
        ]

        statements: list[str] = []
        store._db.set_trace_callback(statements.append)
        try:
            found = store.search_lines("casa")
            kinds = store.search_match_kinds("casa")
        finally:
            store._db.set_trace_callback(None)

        assert {(line.session_id, line.number) for line in found} == {
            ("s007", 1),
            ("s150", 2),
        }
        assert kinds == (False, True)
        selects = [
            s for s in statements if s.lstrip().upper().startswith(("SELECT", "WITH"))
        ]
        assert selects, "search_lines ran no SELECT"
        probe = sqlite3.connect(path)
        probe.create_function("casefold", 1, str.casefold, deterministic=True)
        try:
            scans = {
                select: [
                    step[3]
                    for step in probe.execute(f"EXPLAIN QUERY PLAN {select}")
                    if READS_LINES.search(step[3]) and not BY_KEY.match(step[3])
                ]
                for select in selects
            }
        finally:
            probe.close()
        assert {s: steps for s, steps in scans.items() if steps} == {}
    finally:
        store.close()


def test_lines_on_disk_are_unchanged_by_an_edit(tmp_path: Path) -> None:
    path = tmp_path / "history.db"
    store = _open(path)
    _session(store, 1, ["la cassa roja", "otra frase"])
    store.edit_line("s001", 0, "la casa roja", "the red house", NOW.isoformat())
    store.close()

    reopened = _open(path)
    raw = sqlite3.connect(path)
    try:
        heard = raw.execute(
            "SELECT original, translation FROM lines"
            " WHERE session_id='s001' AND number=0"
        ).fetchone()
        fix = raw.execute(
            "SELECT original, translation FROM line_edits"
            " WHERE session_id='s001' AND line=0"
        ).fetchone()
    finally:
        raw.close()
    assert heard == ("la cassa roja", "meaning 0")
    assert fix == ("la casa roja", "the red house")
    for word in ("cassa", "casa"):
        assert [(x.session_id, x.number) for x in reopened.search_lines(word)] == [
            ("s001", 0)
        ], word
    reopened.close()
