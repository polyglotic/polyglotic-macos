"""SQLite archive for caption sessions, kept only on this PC."""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import sys
import threading
from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import datetime
from itertools import chain
from pathlib import Path
from typing import Any, Literal

from polyglotic_desktop.app.sessions import NewSession
from polyglotic_desktop.core.history import (
    Retention,
    may_write_lines,
)
from polyglotic_desktop.ports.history import (
    DeletedSession,
    HeardLine,
    HeardLink,
    HistoryDeleteError,
    HistoryRestoreError,
    HistoryWriteError,
    LineRef,
    SessionHeader,
    SessionLine,
    SessionMark,
)


@contextmanager
def _history_write_errors() -> Iterator[None]:
    """Translate driver write failures at the archive boundary."""
    try:
        yield
    except sqlite3.Error as error:
        raise HistoryWriteError("History storage write failed") from error


SCHEMA_VERSION = 5
SEARCH_INDEX_CHUNK_LINES = 1_000
HEARD_IN_MOST = 10
"""Most kept lines remembered per saved word for Words' "Heard in": 10
(range 1-50), newest kept (DECISIONS #348), so the table stays small however
long History keeps sessions."""
"""Lines indexed in one idle transaction: 1,000 (range 100-10,000), bounding
each background turn while amortising SQLite commit overhead."""
_LINE_EDIT_TABLE = """CREATE TABLE line_edits (session_id TEXT NOT NULL, line INTEGER NOT NULL,
 original TEXT NOT NULL, translation TEXT NOT NULL, edited_at TEXT NOT NULL,
 PRIMARY KEY(session_id, line),
 FOREIGN KEY(session_id, line) REFERENCES lines(session_id, number) ON DELETE CASCADE);
"""

_LINE_SEARCH_TABLE = """CREATE VIRTUAL TABLE lines_search USING fts5(original, translation, edited,
 content=lines, content_rowid=rowid, tokenize='trigram case_sensitive 0',
 detail=none, columnsize=0);
"""

_LINE_EDIT_SEARCH = """CREATE VIRTUAL TABLE line_edits_search USING fts5(original, translation,
 content=line_edits, content_rowid=rowid, tokenize='trigram case_sensitive 0',
 detail=none, columnsize=0);
CREATE TRIGGER line_edits_search_insert AFTER INSERT ON line_edits BEGIN
 INSERT INTO line_edits_search(rowid, original, translation)
 VALUES (new.rowid, new.original, new.translation);
END;
CREATE TRIGGER line_edits_search_delete AFTER DELETE ON line_edits BEGIN
 INSERT INTO line_edits_search(line_edits_search, rowid, original, translation)
 VALUES ('delete', old.rowid, old.original, old.translation);
END;
CREATE TRIGGER line_edits_search_update AFTER UPDATE ON line_edits BEGIN
 INSERT INTO line_edits_search(line_edits_search, rowid, original, translation)
 VALUES ('delete', old.rowid, old.original, old.translation);
 INSERT INTO line_edits_search(rowid, original, translation)
 VALUES (new.rowid, new.original, new.translation);
END;
"""

_LINE_SEARCH_TRIGGERS = """-- New lines wait for the idle indexer: nothing runs on insert. SQLite gives
-- a new row the highest rowid + 1, so when the newest indexed lines are
-- deleted the watermark comes down to the highest left: a later line's
-- reused rowid then lies above it, in the scanned tail, until indexed.
CREATE TRIGGER lines_search_delete AFTER DELETE ON lines BEGIN
 INSERT INTO lines_search(lines_search, rowid, original, translation, edited)
 SELECT 'delete', old.rowid, old.original, old.translation, old.edited
 WHERE old.rowid <= (SELECT value FROM state WHERE key='search_indexed_through');
 UPDATE state SET value = (SELECT coalesce(max(rowid), 0) FROM lines)
 WHERE key='search_indexed_through' AND value > (SELECT coalesce(max(rowid), 0) FROM lines);
END;
CREATE TRIGGER lines_search_update AFTER UPDATE ON lines BEGIN
 INSERT INTO lines_search(lines_search, rowid, original, translation, edited)
 SELECT 'delete', old.rowid, old.original, old.translation, old.edited
 WHERE old.rowid <= (SELECT value FROM state WHERE key='search_indexed_through');
 INSERT INTO lines_search(rowid, original, translation, edited)
 SELECT new.rowid, new.original, new.translation, new.edited
 WHERE new.rowid <= (SELECT value FROM state WHERE key='search_indexed_through');
END;
INSERT INTO state VALUES ('search_indexed_through', 0);
"""

_SCHEMA = (
    """
BEGIN;
CREATE TABLE sessions (id TEXT PRIMARY KEY, started_at TEXT NOT NULL, ended_at TEXT,
 app_category TEXT NOT NULL, source_id TEXT NOT NULL, languages TEXT NOT NULL,
 title TEXT NOT NULL, notes TEXT NOT NULL, keep INTEGER NOT NULL, digest TEXT NOT NULL,
 clock_origin_at TEXT NOT NULL DEFAULT '');
CREATE TABLE lines (session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
 number INTEGER NOT NULL, at TEXT NOT NULL, original TEXT NOT NULL, translation TEXT NOT NULL,
 edited TEXT, spoken_language TEXT NOT NULL DEFAULT '', by_you INTEGER NOT NULL DEFAULT 0,
 source_id TEXT NOT NULL DEFAULT '', start_ms INTEGER, end_ms INTEGER,
 words_json TEXT NOT NULL DEFAULT '[]', links_json TEXT NOT NULL DEFAULT '[]',
 PRIMARY KEY(session_id, number));
CREATE TABLE marks (session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
 line INTEGER NOT NULL, kind TEXT NOT NULL, saved_id TEXT NOT NULL,
 span_start INTEGER NOT NULL, span_end INTEGER NOT NULL,
 PRIMARY KEY(session_id, line, kind, saved_id));
CREATE TABLE heard_in (word_id TEXT NOT NULL,
 session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
 line INTEGER NOT NULL, heard_at TEXT NOT NULL,
 PRIMARY KEY(word_id, session_id, line));
"""
    + _LINE_EDIT_TABLE
    + """CREATE TABLE state (key TEXT PRIMARY KEY, value INTEGER NOT NULL);
CREATE TABLE session_key_words (session_id TEXT PRIMARY KEY REFERENCES sessions(id) ON DELETE CASCADE,
 value TEXT NOT NULL);
CREATE INDEX sessions_newest ON sessions(started_at DESC);
CREATE INDEX heard_in_newest ON heard_in(word_id, heard_at DESC);
"""
    + _LINE_SEARCH_TABLE
    + """"""
    + _LINE_EDIT_SEARCH
    + """"""
    + _LINE_SEARCH_TRIGGERS
    + """PRAGMA user_version=5;
COMMIT;
"""
)

_OPENING = threading.Lock()
"""Held while a store reads the file's version and makes or migrates its
tables. The archive's worker and the interface thread both open the file at
the start: on a new file, one read version 0 while the other was making the
tables, and failed ("table sessions already exists"; the train's Linux
checks, 2026-12-01). The new file's tables are one transaction, so a stop
part-way leaves none."""

_MIGRATE_V1_TO_V2 = (
    """
BEGIN;
"""
    + _LINE_SEARCH_TABLE
    + """"""
    + _LINE_SEARCH_TRIGGERS
    + """PRAGMA user_version=2;
COMMIT;
"""
)

_MIGRATE_V2_TO_V3 = (
    """
BEGIN;
"""
    + _LINE_EDIT_TABLE
    + """"""
    + _LINE_EDIT_SEARCH
    + """PRAGMA user_version=3;
COMMIT;
"""
)

_MIGRATE_V3_TO_V4 = """
BEGIN;
CREATE TABLE session_key_words (session_id TEXT PRIMARY KEY REFERENCES sessions(id) ON DELETE CASCADE,
 value TEXT NOT NULL);
PRAGMA user_version=4;
COMMIT;
"""

_MIGRATE_V4_TO_V5 = """
BEGIN;
ALTER TABLE sessions ADD COLUMN clock_origin_at TEXT NOT NULL DEFAULT '';
ALTER TABLE lines ADD COLUMN spoken_language TEXT NOT NULL DEFAULT '';
ALTER TABLE lines ADD COLUMN by_you INTEGER NOT NULL DEFAULT 0;
ALTER TABLE lines ADD COLUMN source_id TEXT NOT NULL DEFAULT '';
ALTER TABLE lines ADD COLUMN start_ms INTEGER;
ALTER TABLE lines ADD COLUMN end_ms INTEGER;
ALTER TABLE lines ADD COLUMN words_json TEXT NOT NULL DEFAULT '[]';
ALTER TABLE lines ADD COLUMN links_json TEXT NOT NULL DEFAULT '[]';
PRAGMA user_version=5;
COMMIT;
"""


_UPGRADES = (_MIGRATE_V1_TO_V2, _MIGRATE_V2_TO_V3, _MIGRATE_V3_TO_V4, _MIGRATE_V4_TO_V5)


class HistoryIntegrityError(RuntimeError):
    pass


_NO_LINES = hashlib.sha256(b"").hexdigest()


def _digest(rows: Iterable[tuple[object, ...]], start: str = _NO_LINES) -> str:
    """A session's lines, chained in order: each row's digest covers every
    row before it, so lines added after the last extend the stored digest,
    costing their own rows rather than the whole session's."""
    digest = start
    for row in rows:
        digest = hashlib.sha256(f"{digest}{row!r}".encode()).hexdigest()
    return digest


_INSERT_LINE = (
    "INSERT INTO lines (session_id, number, at, original, translation, edited,"
    " spoken_language, by_you, source_id, start_ms, end_ms, words_json, links_json)"
    " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
)


def _line_values(line: SessionLine) -> tuple[object, ...]:
    return (
        line.session_id,
        line.number,
        line.at,
        line.original,
        line.translation,
        line.edited,
        line.spoken_language,
        line.by_you,
        line.source_id,
        line.start_ms,
        line.end_ms,
        line.words_json,
        line.links_json,
    )


class UnsupportedHistorySchema(RuntimeError):
    """An archive's schema version cannot be opened by this build."""


@dataclass(frozen=True, slots=True)
class _NumberedDeletion(DeletedSession):
    """Undo restores the group's original number, even after a rename."""

    number: int = 0


class SqliteHistory:
    """Version-one store, owned by the thread which constructs it."""

    def __init__(
        self, path: Path, *, rules: Retention, now: datetime, existing: bool = False
    ) -> None:
        self.path, self.rules, self._owner = path, rules, threading.get_ident()
        self.opened_existing = path.is_file()
        if existing:
            self._db = sqlite3.connect(path.absolute().as_uri() + "?mode=rw", uri=True)
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            self._db = sqlite3.connect(path)
        try:
            self._db.create_function("casefold", 1, str.casefold, deterministic=True)
            self._db.execute("PRAGMA foreign_keys=ON")
            with _OPENING:  # one opener at a time reads the version and acts on it
                version = self._db.execute("PRAGMA user_version").fetchone()[0]
                if not (0 <= version <= SCHEMA_VERSION):
                    raise UnsupportedHistorySchema(
                        "history database is from an unsupported version"
                    )
                self._db.execute("PRAGMA journal_mode=WAL")
                self._db.execute("PRAGMA synchronous=NORMAL")
                if version == 0:
                    self._db.executescript(_SCHEMA)
                else:
                    # Only metadata is added here. The worker fills the index in
                    # bounded idle turns, while searches scan this unindexed
                    # backlog exactly.
                    for upgrade in _UPGRADES[version - 1 :]:
                        self._db.executescript(upgrade)
                self._db.execute(
                    "CREATE TABLE IF NOT EXISTS pending_audio_deletions (session_id TEXT PRIMARY KEY)"
                )
                self._db.execute(
                    "CREATE TABLE IF NOT EXISTS pending_live_discards (session_id TEXT PRIMARY KEY)"
                )
                self._db.execute(
                    "CREATE TABLE IF NOT EXISTS session_title_numbers ("
                    "session_id TEXT PRIMARY KEY REFERENCES sessions(id) ON DELETE CASCADE,"
                    "highest INTEGER NOT NULL)"
                )
        except BaseException:
            self._db.close()
            raise

    def _thread(self) -> None:
        if threading.get_ident() != self._owner:
            raise RuntimeError("history write is not on its storage thread")

    def close(self) -> None:
        self._thread()
        self._db.close()

    def _scrub_wal(self) -> None:
        """Flush and truncate the WAL after a secure delete so erased text does not linger."""
        busy_timeout = int(self._db.execute("PRAGMA busy_timeout").fetchone()[0])
        self._db.execute("PRAGMA busy_timeout=0")
        try:
            self._db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        except sqlite3.OperationalError:
            pass
        finally:
            self._db.execute(f"PRAGMA busy_timeout={busy_timeout}")

    def space_used(self) -> int:
        """Bytes currently allocated to History's SQLite database.

        SQLite already maintains both values, so this is constant-time and
        does not walk the profile directory when Settings is shown.
        """
        self._thread()
        page_count = self._db.execute("PRAGMA page_count").fetchone()[0]
        page_size = self._db.execute("PRAGMA page_size").fetchone()[0]
        return int(page_count) * int(page_size)

    def session_count(self) -> int:
        self._thread()
        return int(self._db.execute("SELECT count(*) FROM sessions").fetchone()[0])

    def add_session(self, header: SessionHeader) -> None:
        self._thread()
        if may_write_lines(header.source_id, kept=header.keep, rules=self.rules):
            with _history_write_errors(), self._db:
                self._insert_session(header)

    def _default_title(self, header: NewSession) -> str:
        # Read the first member's current title, including any live rename.
        if header.title_from:
            first = self._db.execute(
                "SELECT title FROM sessions WHERE id=?", (header.title_from,)
            ).fetchone()
            if first is not None:
                return str(first[0])

        # Keep the existing column name. Each leader's highest at creation
        # is its own number, independent of later sessions and title edits.
        highest = self._db.execute(
            "SELECT COALESCE(MAX(n.highest), 0) FROM sessions s "
            "JOIN session_title_numbers n ON n.session_id=s.id WHERE s.source_id=?",
            (header.source_id,),
        ).fetchone()[0]
        number, title = header.numbered_title(highest)
        self._db.execute(
            "INSERT INTO session_title_numbers VALUES (?, ?)", (header.id, number)
        )
        return title

    def _insert_session(self, header: SessionHeader) -> None:
        inserted = self._db.execute(
            "INSERT OR IGNORE INTO sessions (id, started_at, ended_at, app_category, source_id, languages, title, notes, keep, digest, clock_origin_at) "
            "SELECT ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ? WHERE NOT EXISTS "
            "(SELECT 1 FROM pending_audio_deletions WHERE session_id=?)",
            (
                header.id,
                header.started_at,
                header.ended_at,
                header.app_category,
                header.source_id,
                header.languages,
                header.title,
                header.notes,
                header.keep,
                _digest(()),
                header.clock_origin_at,
                header.id,
            ),
        )
        if inserted.rowcount and isinstance(header, NewSession) and header.title_source:
            self._db.execute(
                "UPDATE sessions SET title=? WHERE id=?",
                (self._default_title(header), header.id),
            )
        if header.key_words:
            self._db.execute(
                "INSERT OR REPLACE INTO session_key_words(session_id,value) "
                "SELECT ?, ? WHERE EXISTS (SELECT 1 FROM sessions WHERE id=?)",
                (header.id, header.key_words, header.id),
            )

    def add_lines(
        self,
        header: SessionHeader,
        lines: Iterable[SessionLine],
        heard: Iterable[tuple[str, int]] = (),
    ) -> bool:
        """Commit the finished lines and their header together when allowed.

        `heard`: (saved word, line number) pairs for Words' "Heard in",
        written in the same transaction and only for lines this session
        holds, so nothing is written when History may not keep the lines."""
        self._thread()
        if not may_write_lines(
            header.source_id,
            kept=header.keep,
            rules=self.rules,
        ):
            return False
        ready = sorted(lines, key=lambda item: item.number)
        if not ready:
            return False
        with _history_write_errors(), self._db:
            self._insert_session(header)
            previous = self._db.execute(
                "SELECT (SELECT max(number) FROM lines WHERE session_id=?), digest"
                " FROM sessions WHERE id=?",
                (header.id, header.id),
            ).fetchone()
            if previous is None:
                return (
                    False  # an earlier queued write cannot recreate an erased session
                )
            last, stored = previous
            self._db.executemany(
                _INSERT_LINE + " ON CONFLICT(session_id, number) DO NOTHING",
                map(_line_values, ready),
            )
            if last is None or ready[0].number > last:
                rows = (
                    (x.number, x.at, x.original, x.translation, x.edited) for x in ready
                )
                digest = _digest(rows, stored)
            else:  # duplicates are ignored; preserve the digest over stored bytes
                digest = _digest(self._rows(header.id))
            self._db.execute(
                "UPDATE sessions SET digest=?, languages=COALESCE(NULLIF(languages, ''), ?)"
                " WHERE id=?",
                (digest, header.languages, header.id),
            )
            self._insert_heard(header.id, heard)
        return True

    def add_heard(self, session_id: str, heard: Iterable[tuple[str, int]]) -> None:
        """Link saved words to lines already kept in `session_id`."""
        self._thread()
        rows = list(dict.fromkeys(heard))
        if not rows:
            return
        row = self._db.execute(
            "SELECT source_id, keep FROM sessions WHERE id=?", (session_id,)
        ).fetchone()
        if row is None or not may_write_lines(
            row[0], kept=bool(row[1]), rules=self.rules
        ):
            return
        with _history_write_errors(), self._db:
            self._insert_heard(session_id, rows)

    def _insert_heard(self, session_id: str, heard: Iterable[tuple[str, int]]) -> None:
        """Link saved words to stored lines, keeping each word's newest
        `HEARD_IN_MOST`; the caller holds the transaction."""
        rows = list(dict.fromkeys(heard))
        if not rows:
            return
        self._db.executemany(
            "INSERT OR REPLACE INTO heard_in (word_id, session_id, line, heard_at)"
            " SELECT ?, session_id, number, at FROM lines"
            " WHERE session_id=? AND number=?",
            ((word_id, session_id, number) for word_id, number in rows),
        )
        self._trim_heard({word_id for word_id, _ in rows})

    def _trim_heard(self, word_ids: Iterable[str]) -> None:
        self._db.executemany(
            "DELETE FROM heard_in WHERE word_id=? AND rowid NOT IN (SELECT rowid"
            " FROM heard_in WHERE word_id=? ORDER BY heard_at DESC LIMIT ?)",
            ((word_id, word_id, HEARD_IN_MOST) for word_id in word_ids),
        )

    def end_session(self, session_id: str, ended_at: str) -> None:
        """Record a session's end time."""
        self._thread()
        with _history_write_errors(), self._db:
            self._db.execute(
                "UPDATE sessions SET ended_at=? WHERE id=?", (ended_at, session_id)
            )

    def _rows(self, session_id: str) -> list[tuple[object, ...]]:
        return self._db.execute(
            "SELECT number, at, original, translation, edited FROM lines WHERE session_id=? ORDER BY number",
            (session_id,),
        ).fetchall()

    def check(self, session_id: str) -> None:
        rows = self._db.execute(
            "SELECT sessions.digest, lines.number, lines.at, lines.original,"
            " lines.translation, lines.edited FROM sessions"
            " LEFT JOIN lines ON lines.session_id=sessions.id"
            " WHERE sessions.id=? ORDER BY lines.number",
            (session_id,),
        )
        first = rows.fetchone()
        if first is not None:
            stored = first[0]
            digest = _NO_LINES
            if first[1] is not None:
                digest = _digest(row[1:] for row in chain((first,), rows))
            if digest == stored:
                return
        raise HistoryIntegrityError(f"session {session_id!r} did not pass its digest")

    def check_search_index(self) -> None:
        """Ask FTS5 to compare its postings with the external lines table."""
        try:
            self._db.execute(
                "INSERT INTO lines_search(lines_search, rank)"
                " VALUES ('integrity-check', 1)"
            )
            self._db.execute(
                "INSERT INTO line_edits_search(line_edits_search, rank)"
                " VALUES ('integrity-check', 1)"
            )
        except sqlite3.DatabaseError:
            raise HistoryIntegrityError("history search index is out of step") from None

    def index_search_chunk(self, limit: int = SEARCH_INDEX_CHUNK_LINES) -> bool:
        """Index one rowid-ordered backlog chunk; return whether work remains."""
        self._thread()
        with _history_write_errors():
            return self._index_search_chunk(limit)

    def _index_search_chunk(self, limit: int) -> bool:
        busy_timeout = int(self._db.execute("PRAGMA busy_timeout").fetchone()[0])
        # Idle indexing can yield immediately to a History action on another connection.
        self._db.execute("PRAGMA busy_timeout=0")
        try:
            with self._db:
                self._db.execute("BEGIN IMMEDIATE")
                watermark = self._search_watermark()
                rows = self._db.execute(
                    "SELECT rowid, original, translation, edited FROM lines"
                    " WHERE rowid>? ORDER BY rowid LIMIT ?",
                    (watermark, limit),
                ).fetchall()
                if not rows:
                    return False
                self._db.executemany(
                    "INSERT INTO lines_search(rowid, original, translation, edited)"
                    " VALUES (?, ?, ?, ?)",
                    rows,
                )
                self._db.execute(
                    "UPDATE state SET value=? WHERE key='search_indexed_through'",
                    (rows[-1][0],),
                )
                return (
                    self._db.execute(
                        "SELECT EXISTS(SELECT 1 FROM lines WHERE rowid>?)",
                        (rows[-1][0],),
                    ).fetchone()[0]
                    == 1
                )
        except sqlite3.OperationalError as error:
            code = getattr(error, "sqlite_errorcode", 0) & 0xFF
            if code in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
                return True
            raise
        finally:
            self._db.execute(f"PRAGMA busy_timeout={busy_timeout}")

    def _search_watermark(self) -> int:
        return int(
            self._db.execute(
                "SELECT value FROM state WHERE key='search_indexed_through'"
            ).fetchone()[0]
        )

    _HEADER_COLUMNS = "sessions.id, sessions.started_at, ended_at, app_category, source_id, languages, title, notes, keep, coalesce(session_key_words.value, ''), count(CASE WHEN marks.kind<>'word' THEN marks.saved_id END), count(DISTINCT CASE WHEN marks.kind='word' THEN marks.saved_id END), CASE WHEN ended_at IS NULL THEN 0 ELSE max(1, cast(round((julianday(ended_at)-julianday(sessions.started_at))*1440) AS INTEGER)) END, sessions.clock_origin_at"
    _HEADER_JOINS = " LEFT JOIN session_key_words ON session_key_words.session_id=sessions.id LEFT JOIN marks ON marks.session_id=sessions.id"
    _HEADER_GROUP = " GROUP BY sessions.id"

    def session_intervals(self) -> list[tuple[str, str, str | None]]:
        return self._db.execute(
            "SELECT id, started_at, ended_at FROM sessions"
        ).fetchall()

    def caption_language_counts(
        self, session_ids: tuple[str, ...]
    ) -> list[tuple[str, str, int]]:
        return self._db.execute(
            "SELECT lines.session_id, spoken_language, count(*)"
            " FROM json_each(?) AS ids JOIN lines ON lines.session_id=ids.value"
            " WHERE spoken_language<>'' GROUP BY lines.session_id, spoken_language",
            (json.dumps(session_ids),),
        ).fetchall()

    def list_sessions(
        self, *, limit: int = 100, before: tuple[str, str] | None = None
    ) -> list[SessionHeader]:
        where = ""
        parameters: tuple[object, ...] = (limit,)
        if before is not None:
            where = " WHERE (sessions.started_at, sessions.id) < (?, ?)"
            parameters = (*before, limit)
        try:
            rows = self._db.execute(
                f"SELECT {self._HEADER_COLUMNS} FROM sessions{self._HEADER_JOINS}{where}{self._HEADER_GROUP} ORDER BY started_at DESC, sessions.id DESC LIMIT ?",
                parameters,
            ).fetchall()
        except sqlite3.Error as error:
            # Only the Recent card can treat a failed read as unavailable.
            # Retention must distinguish a failed check from an empty archive.
            raise OSError("Could not read History sessions") from error
        return self._headers(rows)

    @staticmethod
    def _search_pattern(query: str) -> str:
        escaped = query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        return f"%{escaped}%"

    @staticmethod
    def _trigram_query(query: str) -> str:
        tokens = sorted({query[n : n + 3] for n in range(len(query) - 2)})
        return " AND ".join('"' + token.replace('"', '""') + '"' for token in tokens)

    def _matching_line_keys(self, query: str, pattern: str) -> tuple[str, list[object]]:
        """Find literal matches in indexed, pending and corrected lines.

        FTS5 trigrams require at least three characters. The detail-less index
        stores no positions or column sizes, so a literal predicate still rejects
        non-contiguous and cross-column matches.
        """
        if len(query) < 3:
            lines = "SELECT session_id, number FROM lines WHERE casefold(original) LIKE ? ESCAPE '\\' OR casefold(translation) LIKE ? ESCAPE '\\' OR casefold(coalesce(edited, '')) LIKE ? ESCAPE '\\'"
            edits = "SELECT session_id, line FROM line_edits WHERE casefold(original) LIKE ? ESCAPE '\\' OR casefold(translation) LIKE ? ESCAPE '\\'"
            parameters: list[object] = [pattern] * 5
        else:
            typed = query.lower()
            folded = query.casefold()
            match = self._trigram_query(typed)
            if folded != typed:
                match = f"({match}) OR ({self._trigram_query(folded)})"
            watermark = self._search_watermark()
            lines = "SELECT lines.session_id, lines.number FROM lines_search JOIN lines ON lines.rowid=lines_search.rowid WHERE lines.rowid<=? AND lines_search MATCH ? AND (casefold(lines.original) LIKE ? ESCAPE '\\' OR casefold(lines.translation) LIKE ? ESCAPE '\\' OR casefold(coalesce(lines.edited, '')) LIKE ? ESCAPE '\\') UNION ALL SELECT session_id, number FROM lines WHERE rowid>? AND (casefold(original) LIKE ? ESCAPE '\\' OR casefold(translation) LIKE ? ESCAPE '\\' OR casefold(coalesce(edited, '')) LIKE ? ESCAPE '\\')"
            edits = "SELECT line_edits.session_id, line_edits.line FROM line_edits_search JOIN line_edits ON line_edits.rowid=line_edits_search.rowid WHERE line_edits_search MATCH ? AND (casefold(line_edits.original) LIKE ? ESCAPE '\\' OR casefold(line_edits.translation) LIKE ? ESCAPE '\\')"
            parameters = [
                watermark,
                match,
                pattern,
                pattern,
                pattern,
                watermark,
                pattern,
                pattern,
                pattern,
                match,
                pattern,
                pattern,
            ]
        return lines + " UNION ALL " + edits, parameters

    def search_sessions(
        self,
        query: str,
        *,
        limit: int = 100,
        before: tuple[str, str] | None = None,
    ) -> list[SessionHeader]:
        """Page distinct headers matching metadata or any transcript line."""
        pattern = self._search_pattern(query.casefold())
        matches, parameters = self._matching_line_keys(query, pattern)
        boundary = (
            ""
            if before is None
            else " WHERE (sessions.started_at, sessions.id) < (?, ?)"
        )
        parameters.append(pattern)
        parameters.extend((*before, limit) if before is not None else (limit,))
        rows = self._db.execute(
            "WITH matching_sessions(id) AS (SELECT session_id FROM ("
            + matches
            + ") UNION SELECT sessions.id FROM sessions"
            " LEFT JOIN session_key_words ON session_key_words.session_id=sessions.id"
            " WHERE casefold(title || ' ' || notes || ' ' ||"
            " coalesce(session_key_words.value, '')) LIKE ? ESCAPE '\\'),"
            " candidates AS (SELECT sessions.id, sessions.started_at FROM matching_sessions"
            " JOIN sessions ON sessions.id=matching_sessions.id"
            + boundary
            + " ORDER BY sessions.started_at DESC, sessions.id DESC LIMIT ?"
            f") SELECT {self._HEADER_COLUMNS} FROM candidates JOIN sessions ON sessions.id=candidates.id{self._HEADER_JOINS}{self._HEADER_GROUP} ORDER BY sessions.started_at DESC, sessions.id DESC",
            parameters,
        ).fetchall()
        return self._headers(rows)

    def search_match_kinds(self, query: str) -> tuple[bool, bool]:
        """Return qualifier flags without loading every matching transcript line."""
        pattern = self._search_pattern(query.casefold())
        matches, parameters = self._matching_line_keys(query, pattern)
        parameters.extend([pattern] * 7)
        row = self._db.execute(
            "WITH matches(session_id, number) AS (" + matches + "),"
            " classified AS (SELECT CASE WHEN (casefold(lines.original) LIKE ? ESCAPE '\\' OR"
            " casefold(lines.translation) LIKE ? ESCAPE '\\') AND ("
            " lines.edited IS NOT NULL OR line_edits.line IS NOT NULL)"
            " THEN 1 ELSE 0 END AS heard, CASE WHEN NOT (casefold(lines.original) LIKE ? ESCAPE '\\' OR"
            " casefold(lines.translation) LIKE ? ESCAPE '\\') AND (casefold(coalesce(lines.edited, '')) LIKE ? ESCAPE '\\' OR"
            " casefold(coalesce(line_edits.original, '')) LIKE ? ESCAPE '\\' OR"
            " casefold(coalesce(line_edits.translation, '')) LIKE ? ESCAPE '\\')"
            " THEN 1 ELSE 0 END AS fixed FROM matches"
            " JOIN lines ON lines.session_id=matches.session_id AND lines.number=matches.number"
            " LEFT JOIN line_edits ON line_edits.session_id=matches.session_id AND line_edits.line=matches.number)"
            " SELECT coalesce(max(heard), 0), coalesce(max(fixed), 0)"
            " FROM classified",
            parameters,
        ).fetchone()
        return bool(row[0]), bool(row[1])

    def get_session(self, session_id: str) -> SessionHeader | None:
        """Read one session by durable identity, irrespective of its age."""
        rows = self._db.execute(
            f"SELECT {self._HEADER_COLUMNS} FROM sessions{self._HEADER_JOINS} WHERE sessions.id=?{self._HEADER_GROUP}",
            (session_id,),
        ).fetchall()
        headers = self._headers(rows)
        return headers[0] if headers else None

    @staticmethod
    def _headers(rows: list[tuple[Any, ...]]) -> list[SessionHeader]:
        return [
            SessionHeader(
                row[0],
                row[1],
                row[2],
                row[3],
                row[4],
                row[5],
                row[6],
                row[7],
                bool(row[8]),
                row[9],
                row[10],
                row[11],
                row[12],
                row[13],
            )
            for row in rows
        ]

    def open_at(
        self, session_id: str, line: int, *, limit: int = 100
    ) -> list[SessionLine]:
        self.check(session_id)
        return self._line_page(session_id, line, limit, ">=")

    _LINE_COLUMNS = (
        "lines.session_id, lines.number, lines.at, lines.original,"
        " lines.translation, lines.edited, line_edits.original,"
        " line_edits.translation, line_edits.edited_at, NULL,"
        " lines.spoken_language, lines.by_you, lines.source_id, lines.start_ms,"
        " lines.end_ms, lines.words_json, lines.links_json"
    )

    def group_line_refs(self, session_ids: tuple[str, ...]) -> list[LineRef]:
        rows = self._db.execute(
            "SELECT session_id, number FROM lines"
            " WHERE session_id IN (SELECT value FROM json_each(?))"
            " ORDER BY julianday(at), at, session_id, number",
            (json.dumps(session_ids),),
        )
        return [LineRef(session_id, number) for session_id, number in rows]

    def lines_for_refs(self, refs: list[LineRef]) -> list[SessionLine]:
        if not refs:
            return []
        by_session: dict[str, list[int]] = {}
        for ref in refs:
            by_session.setdefault(ref.session_id, []).append(ref.line_number)
        if all(
            len(n) >= 32 and (max(n) - min(n) + 1) <= len(n) * 2
            for n in by_session.values()
        ):
            return self._lines_for_dense_refs(refs, by_session)
        rows = self._db.execute(
            f"SELECT {self._LINE_COLUMNS} FROM json_each(?) AS requested"
            " JOIN lines ON lines.session_id=json_extract(requested.value, '$[0]')"
            " AND lines.number=json_extract(requested.value, '$[1]')"
            " LEFT JOIN line_edits ON line_edits.session_id=lines.session_id"
            " AND line_edits.line=lines.number ORDER BY requested.key",
            (json.dumps([(ref.session_id, ref.line_number) for ref in refs]),),
        )
        return [SessionLine(*row) for row in rows]

    def _lines_for_dense_refs(
        self, refs: list[LineRef], by_session: dict[str, list[int]]
    ) -> list[SessionLine]:
        wanted = {(ref.session_id, ref.line_number) for ref in refs}
        found: dict[tuple[str, int], SessionLine] = {}
        sql = (
            f"SELECT {self._LINE_COLUMNS} FROM lines LEFT JOIN line_edits"
            " ON line_edits.session_id=lines.session_id AND line_edits.line=lines.number"
            " WHERE lines.session_id=? AND lines.number BETWEEN ? AND ?"
        )
        for sid, nums in by_session.items():
            for row in self._db.execute(sql, (sid, min(nums), max(nums))):
                if (key := (row[0], row[1])) in wanted:
                    found[key] = SessionLine(*row)
        return [found[k] for r in refs if (k := (r.session_id, r.line_number)) in found]

    def matching_line_refs(
        self, session_ids: tuple[str, ...], query: str
    ) -> list[LineRef]:
        rows = self._db.execute(
            "SELECT lines.session_id, lines.number FROM lines LEFT JOIN line_edits"
            " ON line_edits.session_id=lines.session_id"
            " AND line_edits.line=lines.number"
            " WHERE lines.session_id IN (SELECT value FROM json_each(:sessions)) AND "
            + self._session_match_predicate(),
            {"sessions": json.dumps(session_ids), "needle": query.casefold()},
        )
        return [LineRef(session_id, number) for session_id, number in rows]

    def lines_after(
        self, session_id: str, line: int | None, *, limit: int
    ) -> list[SessionLine]:
        """Read the first or next bounded durable-key page."""
        return self._line_page(session_id, line, limit, ">")

    def lines_before(
        self, session_id: str, line: int, *, limit: int
    ) -> list[SessionLine]:
        """Read a bounded preceding page and return it in display order."""
        return self._line_page(session_id, line, limit, "<")

    def _line_page(
        self,
        session_id: str,
        line: int | None,
        limit: int,
        bound: Literal[">=", ">", "<"],
    ) -> list[SessionLine]:
        boundary = "" if line is None else f" AND lines.number{bound}?"
        parameters = (session_id, limit) if line is None else (session_id, line, limit)
        order = " DESC" if bound == "<" else ""
        rows = self._db.execute(
            f"SELECT {self._LINE_COLUMNS} FROM lines LEFT JOIN line_edits"
            " ON line_edits.session_id=lines.session_id"
            " AND line_edits.line=lines.number WHERE lines.session_id=?"
            f"{boundary} ORDER BY lines.number{order} LIMIT ?",
            parameters,
        ).fetchall()
        if bound == "<":
            rows.reverse()
        return [SessionLine(*row) for row in rows]

    def line_count(self, session_id: str) -> int:
        return int(
            self._db.execute(
                "SELECT count(*) FROM lines WHERE session_id=?", (session_id,)
            ).fetchone()[0]
        )

    def timed_line_at(self, session_id: str, position_ms: int) -> int | None:
        row = self._db.execute(
            "SELECT number FROM lines WHERE session_id=? AND start_ms<=? AND end_ms>?"
            " ORDER BY start_ms DESC, number DESC LIMIT 1",
            (session_id, position_ms, position_ms),
        ).fetchone()
        return int(row[0]) if row is not None else None

    @staticmethod
    def _session_match_predicate() -> str:
        return (
            "(instr(casefold(lines.original), :needle) > 0 OR"
            " instr(casefold(lines.translation), :needle) > 0 OR"
            " instr(casefold(coalesce(nullif(line_edits.original, ''),"
            " lines.edited, '')), :needle) > 0 OR"
            " instr(casefold(coalesce(line_edits.translation, '')), :needle) > 0)"
        )

    def find_session_lines(self, session_id: str, query: str) -> tuple[int, int | None]:
        """Return a count and first durable key without hydrating the matches.

        The selected-session predicate is the exact fallback for Unicode
        casefold expansions that SQLite's trigram candidate set cannot prove.
        """
        needle = query.casefold()
        row = self._db.execute(
            "SELECT count(*), min(lines.number) FROM lines LEFT JOIN line_edits"
            " ON line_edits.session_id=lines.session_id"
            " AND line_edits.line=lines.number WHERE lines.session_id=:session AND "
            + self._session_match_predicate(),
            {"session": session_id, "needle": needle},
        ).fetchone()
        return int(row[0]), int(row[1]) if row[1] is not None else None

    def find_next_session_line(
        self, session_id: str, query: str, *, after: int
    ) -> int | None:
        """Return only the next matching durable key; the caller wraps."""
        needle = query.casefold()
        row = self._db.execute(
            "SELECT lines.number FROM lines LEFT JOIN line_edits"
            " ON line_edits.session_id=lines.session_id"
            " AND line_edits.line=lines.number WHERE lines.session_id=:session"
            " AND lines.number>:after AND "
            + self._session_match_predicate()
            + " ORDER BY lines.number LIMIT 1",
            {"session": session_id, "after": after, "needle": needle},
        ).fetchone()
        return int(row[0]) if row is not None else None

    def edit_line(
        self,
        session_id: str,
        line: int,
        original: str,
        translation: str,
        edited_at: str,
    ) -> None:
        """Put the learner's correction beside the immutable heard line."""
        self._thread()
        with _history_write_errors(), self._db:
            self._db.execute(
                "INSERT INTO line_edits(session_id, line, original, translation, edited_at)"
                " SELECT session_id, number, ?, ?, ? FROM lines"
                " WHERE session_id=? AND number=? ON CONFLICT(session_id, line) DO UPDATE SET"
                " original=excluded.original, translation=excluded.translation,"
                " edited_at=excluded.edited_at",
                (original, translation, edited_at, session_id, line),
            )

    def restore_line(self, session_id: str, line: int) -> None:
        """Return a line to as heard by removing only its correction."""
        self._thread()
        with _history_write_errors(), self._db:
            self._db.execute(
                "DELETE FROM line_edits WHERE session_id=? AND line=?",
                (session_id, line),
            )

    def search_lines(self, query: str, *, limit: int = 50) -> list[SessionLine]:
        """Read matching rows using the same literal search as the History list."""
        needle = query.casefold()
        matches, parameters = self._matching_line_keys(
            query, self._search_pattern(needle)
        )
        rows = self._db.execute(
            "WITH matching_keys(session_id, number) AS (" + matches + "),"
            " matches AS (SELECT DISTINCT session_id, number FROM matching_keys)"
            f" SELECT {self._LINE_COLUMNS} FROM matches"
            " JOIN lines ON (lines.session_id, lines.number)="
            " (matches.session_id, matches.number)"
            " LEFT JOIN line_edits ON (line_edits.session_id, line_edits.line)="
            " (lines.session_id, lines.number)"
            " ORDER BY lines.at DESC, lines.session_id, lines.number LIMIT ?",
            (*parameters, limit),
        )
        result: list[SessionLine] = []
        for row in rows:
            item = SessionLine(*row)
            fields = (
                ("original", item.original),
                ("translation", item.translation),
                ("edited", item.edited or ""),
                ("edited_original", item.edited_original or ""),
                ("edited_translation", item.edited_translation or ""),
            )
            matched = next(name for name, text in fields if needle in text.casefold())
            result.append(replace(item, matched=matched, by_you=bool(item.by_you)))
        return result

    def add_mark(self, mark: SessionMark) -> None:
        self._thread()
        with _history_write_errors(), self._db:
            self._db.execute(
                "INSERT OR REPLACE INTO marks (session_id, line, kind, saved_id, span_start, span_end) "
                "SELECT ?, ?, ?, ?, ?, ? WHERE EXISTS (SELECT 1 FROM sessions WHERE id=?)",
                (
                    mark.session_id,
                    mark.line,
                    mark.kind,
                    mark.saved_id,
                    mark.span_start,
                    mark.span_end,
                    mark.session_id,
                ),
            )

    def remove_mark(self, kind: str, saved_id: str) -> bool:
        self._thread()
        with _history_write_errors(), self._db:
            cursor = self._db.execute(
                "DELETE FROM marks WHERE kind=? AND saved_id=?",
                (kind, saved_id),
            )
            return cursor.rowcount > 0

    def marks(self, session_id: str) -> list[SessionMark]:
        rows = self._db.execute(
            "SELECT session_id, line, kind, saved_id, span_start, span_end FROM marks WHERE session_id=? ORDER BY line",
            (session_id,),
        ).fetchall()
        return [SessionMark(*row) for row in rows]

    def heard_in(self, word_id: str, *, limit: int = 200) -> list[HeardLine]:
        rows = self._db.execute(
            f"SELECT h.heard_at, s.title, s.source_id, {self._LINE_COLUMNS} FROM heard_in h"
            " JOIN sessions s ON s.id=h.session_id"
            " JOIN lines ON (lines.session_id, lines.number)=(h.session_id, h.line)"
            " LEFT JOIN line_edits ON (line_edits.session_id, line_edits.line)="
            " (lines.session_id, lines.number)"
            " WHERE h.word_id=? ORDER BY h.heard_at DESC LIMIT ?",
            (word_id, limit),
        )
        return [
            HeardLine(
                word_id,
                replace(line := SessionLine(*cols), by_you=bool(line.by_you)),
                at,
                title or "",
                source or "",
            )
            for at, title, source, *cols in rows
        ]

    @property
    def notice_shown(self) -> bool:
        row = self._db.execute(
            "SELECT value FROM state WHERE key='notice_shown'"
        ).fetchone()
        return bool(row and row[0])

    def mark_notice_shown(self) -> None:
        self._thread()
        self._db.execute(
            "INSERT OR REPLACE INTO state (key, value) VALUES ('notice_shown', 1)"
        )
        self._db.commit()

    def set_retention(
        self, rules: Retention, now: datetime, *, delete_existing: bool = False
    ) -> None:
        """Apply the capture choice. Older sessions require explicit deletion."""
        self._thread()
        self.rules = rules
        if delete_existing and rules.keep_for.value == 0:
            self.delete_unkept_sessions()

    def request_audio_deletion(self, session_id: str) -> bool:
        self._thread()
        with self._db:
            self._record_audio_deletion(session_id)
            # A stale open player cannot confirm Delete audio during a row Undo.
            return (
                self._db.execute(
                    "SELECT 1 FROM sessions WHERE id=?", (session_id,)
                ).fetchone()
                is not None
            )

    def _record_audio_deletion(self, session_id: str) -> bool:
        added = self._db.execute(
            "INSERT OR IGNORE INTO pending_audio_deletions "
            "SELECT id FROM sessions WHERE id=?",
            (session_id,),
        )
        return added.rowcount > 0

    def audio_deletion_pending(self, session_id: str) -> bool:
        return (
            self._db.execute(
                "SELECT 1 FROM pending_audio_deletions WHERE session_id=?",
                (session_id,),
            ).fetchone()
            is not None
        )

    def pending_audio_deletions(self) -> tuple[str, ...]:
        self._thread()
        return tuple(
            row[0]
            for row in self._db.execute(
                "SELECT session_id FROM pending_audio_deletions"
            )
        )

    def complete_audio_deletion(self, session_id: str) -> None:
        self.complete_audio_deletions((session_id,))

    def complete_audio_deletions(self, session_ids: tuple[str, ...]) -> None:
        self._thread()
        with self._db:
            self._db.executemany(
                "DELETE FROM pending_audio_deletions WHERE session_id=?",
                ((session_id,) for session_id in session_ids),
            )

    def delete_session(self, session_id: str, *, discard_audio: bool = False) -> None:
        self.discard_session(session_id, discard_audio=discard_audio)

    def set_live_discard(self, session_id: str, pending: bool) -> None:
        """Journal the live choice even before a recording has a History row."""
        self._thread()
        with _history_write_errors(), self._db:
            if pending:
                self._db.execute(
                    "INSERT OR IGNORE INTO pending_live_discards VALUES (?)",
                    (session_id,),
                )
            else:
                self._db.execute(
                    "DELETE FROM pending_live_discards WHERE session_id=?",
                    (session_id,),
                )

    def finish_pending_live_discards(self) -> None:
        """Resolve interrupted Undo windows before recovering recordings."""
        self._thread()
        sessions = self._db.execute("SELECT session_id FROM pending_live_discards")
        for (session_id,) in sessions.fetchall():
            self.discard_session(session_id, discard_audio=True)

    def close_orphaned_sessions(
        self, *, exclude: Iterable[str] = ()
    ) -> tuple[str, ...]:
        """Close sessions left open by an earlier process.

        Unkept sessions from an excluded app are discarded (with pending audio
        cleanup). Every other unowned open session ends at its last line's
        timestamp, or at its start time when it has no lines.
        """
        self._thread()
        owned = frozenset(exclude)
        rows = [
            (session_id, source_id, bool(keep))
            for session_id, source_id, keep in self._db.execute(
                "SELECT id, source_id, keep FROM sessions WHERE ended_at IS NULL"
            ).fetchall()
            if session_id not in owned
        ]
        if not rows:
            return ()
        closed: list[str] = []
        to_close: list[tuple[str]] = []
        for session_id, source_id, keep in rows:
            if not keep and self.rules.never_from((source_id,)):
                self.discard_session(session_id, discard_audio=True)
            else:
                to_close.append((session_id,))
                closed.append(session_id)
        if to_close:
            with _history_write_errors(), self._db:
                self._db.executemany(
                    "UPDATE sessions SET ended_at = COALESCE("
                    "(SELECT at FROM lines WHERE lines.session_id = sessions.id"
                    " ORDER BY julianday(at) DESC, number DESC LIMIT 1),"
                    " started_at) WHERE id = ? AND ended_at IS NULL",
                    to_close,
                )
        return tuple(closed)

    def discard_session(
        self,
        session_id: str,
        *,
        discard_audio: bool,
        still_requested: Callable[[], bool] = lambda: True,
        require_session: bool = False,
        only_unkept: bool = False,
    ) -> bool:
        """Erase the session while this specific request still owns its deletion."""
        self._thread()
        try:
            self._db.execute("PRAGMA secure_delete=ON")
            with self._db:
                self._db.execute("BEGIN IMMEDIATE")
                if not still_requested():
                    return False
                row = self._db.execute(
                    "SELECT keep FROM sessions WHERE id=?", (session_id,)
                ).fetchone()
                if row is None:
                    if require_session:
                        return False
                elif only_unkept and row[0]:
                    return False
                if discard_audio:
                    self._db.execute(
                        "INSERT OR IGNORE INTO pending_audio_deletions VALUES (?)",
                        (session_id,),
                    )
                self._db.execute("DELETE FROM sessions WHERE id=?", (session_id,))
                self._db.execute(
                    "DELETE FROM pending_live_discards WHERE session_id=?",
                    (session_id,),
                )
        except (OSError, sqlite3.Error) as error:
            raise HistoryDeleteError("could not discard History session") from error
        self._scrub_wal()
        return True

    def delete_session_for_undo(self, session_id: str) -> DeletedSession | None:
        """Atomically capture and erase every row needed by explicit Undo."""
        self._thread()
        try:
            self._db.execute("PRAGMA secure_delete=ON")
            self._db.execute("BEGIN IMMEDIATE")
            header = self.get_session(session_id)
            if header is None:
                self._db.rollback()
                return None
            number = self._db.execute(
                "SELECT highest FROM session_title_numbers WHERE session_id=?",
                (session_id,),
            ).fetchone()
            lines = tuple(self.open_at(session_id, 0, limit=-1))
            marks = tuple(self.marks(session_id))
            links = tuple(
                HeardLink(*row)
                for row in self._db.execute(
                    "SELECT word_id, session_id, line, heard_at FROM heard_in WHERE session_id=?",
                    (session_id,),
                ).fetchall()
            )
            owns_audio_deletion = self._record_audio_deletion(session_id)
            self._db.execute("DELETE FROM sessions WHERE id=?", (session_id,))
            self._db.commit()
            self._scrub_wal()
        except (sqlite3.DatabaseError, HistoryIntegrityError) as error:
            self._db.rollback()
            raise HistoryDeleteError from error
        except BaseException:
            self._db.rollback()
            raise
        if number is not None:
            return _NumberedDeletion(
                header, lines, marks, links, owns_audio_deletion, number[0]
            )
        return DeletedSession(header, lines, marks, links, owns_audio_deletion)

    def delete_unkept_sessions(self, *, discard_audio: bool = True) -> tuple[str, ...]:
        """Delete every automatically retained session in one transaction."""
        self._thread()
        self._db.execute("PRAGMA secure_delete=ON")
        try:
            self._db.execute("BEGIN IMMEDIATE")
            deleted = tuple(
                row[0]
                for row in self._db.execute(
                    "SELECT id FROM sessions WHERE keep=0"
                ).fetchall()
            )
            if discard_audio and deleted:
                self._db.execute(
                    "INSERT OR IGNORE INTO pending_audio_deletions "
                    "SELECT id FROM sessions WHERE keep=0"
                )
            self._db.execute("DELETE FROM sessions WHERE keep=0")
            self._db.commit()
            if deleted:
                self._scrub_wal()
        except Exception:
            # RAISE(ABORT), disk errors and similar failures leave SQLite's
            # transaction open.  Release it before the worker acknowledges
            # failure so the learner can repair the archive and retry.
            self._db.rollback()
            raise
        return deleted

    def update_session(
        self,
        session_id: str,
        *,
        title: str | None = None,
        notes: str | None = None,
        key_words: str | None = None,
    ) -> None:
        """Keep learner-written session metadata in the archive."""
        self._thread()
        if title is not None:
            self._db.execute(
                "UPDATE sessions SET title=? WHERE id=?", (title, session_id)
            )
        if notes is not None:
            self._db.execute(
                "UPDATE sessions SET notes=? WHERE id=?", (notes, session_id)
            )
        if key_words is not None:
            self._db.execute(
                "INSERT INTO session_key_words(session_id,value) VALUES (?,?) "
                "ON CONFLICT(session_id) DO UPDATE SET value=excluded.value",
                (session_id, key_words),
            )
        self._db.commit()

    def set_session_kept(self, session_id: str, kept: bool = True) -> bool:
        """Keep or unpin a session independently of automatic retention."""
        self._thread()
        with _history_write_errors(), self._db:
            updated = self._db.execute(
                "UPDATE sessions SET keep=? WHERE id=?", (int(kept), session_id)
            )
        return updated.rowcount > 0

    def set_all_sessions_kept(self) -> bool:
        """Keep every session already in the archive in one transaction."""
        self._thread()
        try:
            with self._db:
                self._db.execute("UPDATE sessions SET keep=1 WHERE keep=0")
        except sqlite3.Error:
            return False
        return True

    def restore_session(self, deleted: DeletedSession) -> None:
        """Atomically restore a complete payload while its Undo is available."""
        self._thread()
        header = deleted.header
        try:
            self._db.execute("BEGIN IMMEDIATE")
            self._db.execute(
                "INSERT INTO sessions (id, started_at, ended_at, app_category, source_id, languages, title, notes, keep, digest, clock_origin_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    header.id,
                    header.started_at,
                    header.ended_at,
                    header.app_category,
                    header.source_id,
                    header.languages,
                    header.title,
                    header.notes,
                    header.keep,
                    _digest(
                        (x.number, x.at, x.original, x.translation, x.edited)
                        for x in deleted.lines
                    ),
                    header.clock_origin_at,
                ),
            )
            if isinstance(deleted, _NumberedDeletion):
                self._db.execute(
                    "INSERT INTO session_title_numbers VALUES (?, ?)",
                    (header.id, deleted.number),
                )
            if header.key_words:
                self._db.execute(
                    "INSERT INTO session_key_words(session_id,value) VALUES (?,?)",
                    (header.id, header.key_words),
                )
            self._db.executemany(_INSERT_LINE, map(_line_values, deleted.lines))
            self._db.executemany(
                "INSERT INTO line_edits(session_id,line,original,translation,edited_at) VALUES (?,?,?,?,?)",
                [
                    (
                        x.session_id,
                        x.number,
                        x.edited_original,
                        x.edited_translation,
                        x.edited_at,
                    )
                    for x in deleted.lines
                    if x.edited_original is not None
                ],
            )
            self._db.executemany(
                "INSERT INTO marks(session_id,line,kind,saved_id,span_start,span_end) VALUES (?,?,?,?,?,?)",
                [
                    (x.session_id, x.line, x.kind, x.saved_id, x.span_start, x.span_end)
                    for x in deleted.marks
                ],
            )
            self._db.executemany(
                "INSERT INTO heard_in(word_id,session_id,line,heard_at) VALUES (?,?,?,?)",
                [
                    (x.word_id, x.session_id, x.line, x.heard_at)
                    for x in deleted.heard_links
                ],
            )
            if deleted.owns_audio_deletion:
                self._db.execute(
                    "DELETE FROM pending_audio_deletions WHERE session_id=?",
                    (header.id,),
                )
            self._db.commit()
        except sqlite3.DatabaseError as error:
            self._db.rollback()
            raise HistoryRestoreError from error
        except BaseException:
            self._db.rollback()
            raise

    def discard_session_lines(self, session_id: str) -> None:
        """Don't keep: forget the session's content and keep only a
        content-free header - when it started, when it ended (so how long it
        ran) and the kind of source. Its lines, marks, `heard_in` rows,
        title, notes, key words, source name and languages go (RULES #25,
        #28)."""
        self._thread()
        self._db.execute("PRAGMA secure_delete=ON")
        self._db.execute("DELETE FROM marks WHERE session_id=?", (session_id,))
        self._db.execute("DELETE FROM heard_in WHERE session_id=?", (session_id,))
        self._db.execute("DELETE FROM lines WHERE session_id=?", (session_id,))
        self._db.execute(
            "DELETE FROM session_key_words WHERE session_id=?", (session_id,)
        )
        self._db.execute(
            "DELETE FROM session_title_numbers WHERE session_id=?", (session_id,)
        )
        self._db.execute(
            "UPDATE sessions SET source_id='', languages='', title='', notes='',"
            " digest=? WHERE id=?",
            (_NO_LINES, session_id),
        )
        self._db.commit()
        self._scrub_wal()

    def delete_all(
        self, *, recording_ids: tuple[str, ...] | None = None
    ) -> tuple[str, ...]:
        """Delete the archive and durably remember its History-owned recordings."""
        self._thread()
        self._db.execute("PRAGMA secure_delete=ON")
        with self._db:
            if recording_ids is not None:
                self._db.execute(
                    "INSERT OR IGNORE INTO pending_audio_deletions SELECT id FROM sessions"
                )
                self._db.executemany(
                    "INSERT OR IGNORE INTO pending_audio_deletions VALUES (?)",
                    ((session_id,) for session_id in recording_ids),
                )
            self._db.execute("DELETE FROM sessions")
            self._db.execute(
                "INSERT INTO lines_search(lines_search) VALUES ('delete-all')"
            )
            self._db.execute(
                "INSERT INTO line_edits_search(line_edits_search) VALUES ('delete-all')"
            )
        self._db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        self._db.execute("VACUUM")
        if self._db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0]:
            raise sqlite3.OperationalError(
                "Could not truncate the History write-ahead log"
            )
        return self.pending_audio_deletions() if recording_ids is not None else ()

    def delete_heard(self, word_id: str) -> None:
        self._thread()
        with _history_write_errors(), self._db:
            self._db.execute("DELETE FROM heard_in WHERE word_id=?", (word_id,))

    def delete_heard_many(self, word_ids: Iterable[str]) -> None:
        self._thread()
        rows = [(wid,) for wid in word_ids]
        if not rows:
            return
        with _history_write_errors(), self._db:
            self._db.executemany("DELETE FROM heard_in WHERE word_id=?", rows)

    def mark_heard(self, word_id: str, session_id: str, line: int, at: str) -> None:
        self._thread()
        self._db.execute(
            "INSERT OR REPLACE INTO heard_in (word_id, session_id, line, heard_at) VALUES (?, ?, ?, ?)",
            (word_id, session_id, line, at),
        )
        self._trim_heard((word_id,))
        self._db.commit()


def forget_heard_if_exists(
    path: Path, rules: Retention, word_ids: Iterable[str], *, now: datetime
) -> None:
    """Delete `heard_in` links from an existing archive without creating one."""
    ids = tuple(word_ids)
    if not ids or not path.is_file():
        return
    try:
        existing = SqliteHistory(path, rules=rules, now=now, existing=True)
    except (OSError, sqlite3.Error, UnsupportedHistorySchema):
        return
    try:
        existing.delete_heard_many(ids)
    except (OSError, sqlite3.Error):
        return
    finally:
        existing.close()


def history_path(
    *,
    platform: str | None = None,
    environ: Mapping[str, str] | None = None,
    home: Path | None = None,
) -> Path:
    """The OS-local (not roaming) archive location."""
    platform, environ, home = (
        platform or sys.platform,
        os.environ if environ is None else environ,  # an empty one is still given
        home or Path.home(),
    )
    if platform == "win32":
        return Path(environ["LOCALAPPDATA"]) / "Polyglotic" / "history.db"
    if platform == "darwin":
        return home / "Library" / "Application Support" / "Polyglotic" / "history.db"
    # The XDG spec: an empty value means unset, and a relative one is ignored.
    given = environ.get("XDG_DATA_HOME", "")
    data = Path(given) if given and Path(given).is_absolute() else None
    return (data or home / ".local" / "share") / "polyglotic" / "history.db"
