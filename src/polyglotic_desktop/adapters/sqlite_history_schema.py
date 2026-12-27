"""Schema DDL, migrations, write-error translation, and paths for History SQLite."""

from __future__ import annotations

import hashlib
import os
import sqlite3
import sys
import threading
from collections.abc import Iterable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from polyglotic_desktop.ports.history import (
    DeletedSession,
    HistoryWriteError,
    SessionLine,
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
(range 1-50), newest kept, so the table stays small however
long History keeps sessions."""
"""Lines indexed in one idle transaction: 1,000 (range 100-10,000), bounding
each background turn while amortising SQLite commit overhead."""
_LINE_EDIT_TABLE = """CREATE TABLE line_edits (session_id TEXT NOT NULL, line INTEGER NOT NULL,
 original TEXT NOT NULL, translation TEXT NOT NULL, edited_at TEXT NOT NULL,
 edited_language TEXT NOT NULL DEFAULT '',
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
    + _LINE_EDIT_SEARCH
    + _LINE_SEARCH_TRIGGERS
    + """PRAGMA user_version=5;
COMMIT;
"""
)

_OPENING = threading.Lock()
"""Serialize version checks and migrations across the worker and UI threads.
Otherwise both can see version 0 and try to create the same tables."""

_MIGRATE_V1_TO_V2 = (
    """
BEGIN;
"""
    + _LINE_SEARCH_TABLE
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
        return Path(environ["LOCALAPPDATA"]) / "Polyglotic Data" / "history.db"
    if platform == "darwin":
        return home / "Library" / "Application Support" / "Polyglotic" / "history.db"
    # The XDG spec: an empty value means unset, and a relative one is ignored.
    given = environ.get("XDG_DATA_HOME", "")
    data = Path(given) if given and Path(given).is_absolute() else None
    return (data or home / ".local" / "share") / "polyglotic" / "history.db"


def legacy_windows_history_path(
    *,
    platform: str | None = None,
    environ: Mapping[str, str] | None = None,
) -> Path | None:
    """Pre-0.2.0 Windows archive location inside Velopack's install folder."""
    platform = platform or sys.platform
    if platform != "win32":
        return None
    environ = os.environ if environ is None else environ
    local = environ.get("LOCALAPPDATA")
    return Path(local) / "Polyglotic" / "history.db" if local else None
