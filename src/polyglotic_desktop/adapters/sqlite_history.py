"""SQLite archive for caption sessions, kept only on this PC."""

from __future__ import annotations

import sqlite3
import threading
from collections.abc import Collection, Iterable
from itertools import chain
from pathlib import Path

from polyglotic_desktop.adapters.sqlite_common import (
    existing_tables,
    is_memory_sqlite,
    is_sqlite_uri,
    open_sqlite,
    try_truncate_wal,
)
from polyglotic_desktop.adapters.sqlite_history_queries import HistoryQueriesMixin
from polyglotic_desktop.adapters.sqlite_history_retention import HistoryRetentionMixin
from polyglotic_desktop.adapters.sqlite_history_schema import (
    _INSERT_LINE,
    _NO_LINES,
    _OPENING,
    _SCHEMA,
    _UPGRADES,
    HEARD_IN_MOST,
    SCHEMA_VERSION,
    SEARCH_INDEX_CHUNK_LINES,
    HistoryIntegrityError,
    UnsupportedHistorySchema,
    _digest,
    _history_write_errors,
    _line_values,
    history_path,
    legacy_windows_history_path,
)
from polyglotic_desktop.app.sessions import NewSession
from polyglotic_desktop.core.history import Retention, may_write_lines
from polyglotic_desktop.ports.history import (
    SessionHeader,
    SessionLine,
)

__all__ = [
    "HEARD_IN_MOST",
    "SCHEMA_VERSION",
    "SEARCH_INDEX_CHUNK_LINES",
    "HistoryIntegrityError",
    "SqliteHistory",
    "UnsupportedHistorySchema",
    "_digest",
    "_history_write_errors",
    "forget_heard_if_exists",
    "history_path",
    "legacy_windows_history_path",
]


class SqliteHistory(HistoryQueriesMixin, HistoryRetentionMixin):
    """History store owned by the thread which constructs it."""

    def __init__(
        self, path: Path | str, *, rules: Retention, existing: bool = False
    ) -> None:
        self.path: Path | str = path
        self.rules, self._owner = rules, threading.get_ident()
        # A file URI would turn SQLite's private database name into a real path.
        memory = is_memory_sqlite(path)
        self.opened_existing = not memory and isinstance(path, Path) and path.is_file()
        if existing:
            if str(path) == ":memory:":
                raise sqlite3.OperationalError("cannot reopen :memory:")
            if is_sqlite_uri(path):
                self._db = open_sqlite(path, connect=sqlite3.connect)
            else:
                assert isinstance(path, Path)
                self._db = sqlite3.connect(
                    path.absolute().as_uri() + "?mode=rw", uri=True
                )
        else:
            if not memory and isinstance(path, Path):
                path.parent.mkdir(parents=True, exist_ok=True)
            self._db = open_sqlite(path, connect=sqlite3.connect)
        try:
            self._db.create_function("casefold", 1, str.casefold, deterministic=True)
            self._db.execute("PRAGMA foreign_keys=ON")
            with _OPENING:  # one opener at a time reads the version and acts on it
                version = self._db.execute("PRAGMA user_version").fetchone()[0]
                if not (0 <= version <= SCHEMA_VERSION):
                    raise UnsupportedHistorySchema(
                        "history database is from an unsupported version"
                    )
                if not memory:
                    if (
                        not existing
                        or str(
                            self._db.execute("PRAGMA journal_mode").fetchone()[0]
                        ).lower()
                        != "wal"
                    ):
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
                present = (
                    existing_tables(
                        self._db,
                        (
                            "pending_audio_deletions",
                            "pending_live_discards",
                            "session_title_numbers",
                        ),
                    )
                    if existing and version == SCHEMA_VERSION
                    else set()
                )
                if "pending_audio_deletions" not in present:
                    self._db.execute(
                        "CREATE TABLE IF NOT EXISTS pending_audio_deletions (session_id TEXT PRIMARY KEY)"
                    )
                if "pending_live_discards" not in present:
                    self._db.execute(
                        "CREATE TABLE IF NOT EXISTS pending_live_discards (session_id TEXT PRIMARY KEY)"
                    )
                if "session_title_numbers" not in present:
                    self._db.execute(
                        "CREATE TABLE IF NOT EXISTS session_title_numbers ("
                        "session_id TEXT PRIMARY KEY REFERENCES sessions(id) ON DELETE CASCADE,"
                        "highest INTEGER NOT NULL)"
                    )
                edit_cols = {
                    str(row[1])
                    for row in self._db.execute(
                        "PRAGMA table_info(line_edits)"
                    ).fetchall()
                }
                if edit_cols and "edited_language" not in edit_cols:
                    self._db.execute(
                        "ALTER TABLE line_edits ADD COLUMN edited_language TEXT NOT NULL DEFAULT ''"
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
        try_truncate_wal(self._db)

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
            self._insert_heard(header.id, dict.fromkeys(heard))
        return True

    def add_heard(self, session_id: str, heard: Iterable[tuple[str, int]]) -> None:
        """Link saved words to lines already kept in `session_id`."""
        self._thread()
        rows = dict.fromkeys(heard)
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

    def _insert_heard(self, session_id: str, rows: Collection[tuple[str, int]]) -> None:
        """Link saved words to stored lines, keeping each word's newest
        `HEARD_IN_MOST`; the caller holds the transaction."""
        if not rows:
            return
        self._db.executemany(
            "INSERT OR REPLACE INTO heard_in (word_id, session_id, line, heard_at)"
            " SELECT ?, session_id, number, at FROM lines"
            " WHERE session_id=? AND number=?",
            ((word_id, session_id, number) for word_id, number in rows),
        )
        word_ids = {word_id for word_id, _ in rows}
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


def forget_heard_if_exists(
    path: Path | str, rules: Retention, word_ids: Iterable[str]
) -> None:
    """Delete `heard_in` links from an existing archive without creating one."""
    ids = tuple(word_ids)
    if (
        not ids
        or is_memory_sqlite(path)
        or not isinstance(path, Path)
        or not path.is_file()
    ):
        return
    try:
        existing = SqliteHistory(path, rules=rules, existing=True)
    except (OSError, sqlite3.Error, UnsupportedHistorySchema):
        return
    try:
        existing.delete_heard_many(ids)
    except (OSError, sqlite3.Error):
        return
    finally:
        existing.close()
