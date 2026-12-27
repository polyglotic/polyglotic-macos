"""Search, pagination, line-edit, mark, and heard-in queries for SqliteHistory."""

from __future__ import annotations

import json
import sqlite3
from dataclasses import replace
from typing import TYPE_CHECKING, Any, Literal

from polyglotic_desktop.adapters.sqlite_common import zero_busy_timeout
from polyglotic_desktop.adapters.sqlite_history_schema import (
    SEARCH_INDEX_CHUNK_LINES,
    _history_write_errors,
)
from polyglotic_desktop.ports.history import (
    HeardLine,
    HistoryReadError,
    LineRef,
    SessionHeader,
    SessionLine,
    SessionMark,
)


class HistoryQueriesMixin:
    """Read, search, edit, and mark methods mixed into SqliteHistory."""

    if TYPE_CHECKING:
        _db: sqlite3.Connection

        def _thread(self) -> None: ...
        def _rows(self, session_id: str) -> list[tuple[object, ...]]: ...
        def _scrub_wal(self) -> None: ...
        def check(self, session_id: str) -> None: ...

    def index_search_chunk(self, limit: int = SEARCH_INDEX_CHUNK_LINES) -> bool:
        """Index one rowid-ordered backlog chunk; return whether work remains."""
        self._thread()
        with _history_write_errors():
            return self._index_search_chunk(limit)

    def _index_search_chunk(self, limit: int) -> bool:
        # Idle indexing can yield immediately to a History action on another connection.
        with zero_busy_timeout(self._db):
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

    @staticmethod
    def _line_like(prefix: str = "") -> str:
        return (
            f"(casefold({prefix}original) LIKE ? ESCAPE '\\' OR"
            f" casefold({prefix}translation) LIKE ? ESCAPE '\\' OR"
            f" casefold(coalesce({prefix}edited, '')) LIKE ? ESCAPE '\\')"
        )

    def _matching_line_keys(self, query: str, pattern: str) -> tuple[str, list[object]]:
        """Find literal matches in indexed, pending and corrected lines.

        FTS5 trigrams require at least three characters. The detail-less index
        stores no positions or column sizes, so a literal predicate still rejects
        non-contiguous and cross-column matches.
        """
        if len(query) < 3:
            lines = f"SELECT session_id, number FROM lines WHERE {self._line_like()}"
            edits = "SELECT session_id, line FROM line_edits WHERE casefold(original) LIKE ? ESCAPE '\\' OR casefold(translation) LIKE ? ESCAPE '\\'"
            parameters: list[object] = [pattern] * 5
        else:
            typed = query.lower()
            folded = query.casefold()
            match = self._trigram_query(typed)
            if folded != typed:
                match = f"({match}) OR ({self._trigram_query(folded)})"
            watermark = self._search_watermark()
            lines = (
                "SELECT lines.session_id, lines.number FROM lines_search"
                " JOIN lines ON lines.rowid=lines_search.rowid"
                f" WHERE lines.rowid<=? AND lines_search MATCH ? AND {self._line_like('lines.')}"
                " UNION ALL SELECT session_id, number FROM lines"
                f" WHERE rowid>? AND {self._line_like()}"
            )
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
        " COALESCE(NULLIF(line_edits.edited_language, ''), lines.spoken_language),"
        " lines.by_you, lines.source_id, lines.start_ms,"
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
        *,
        spoken_language: str | None = None,
    ) -> None:
        """Put the learner's correction beside the immutable heard line."""
        self._thread()
        edited_lang = (spoken_language or "").strip()
        with _history_write_errors(), self._db:
            self._db.execute(
                "INSERT INTO line_edits(session_id, line, original, translation, edited_at, edited_language)"
                " SELECT session_id, number, ?, ?, ?, ? FROM lines"
                " WHERE session_id=? AND number=? ON CONFLICT(session_id, line) DO UPDATE SET"
                " original=excluded.original, translation=excluded.translation,"
                " edited_at=excluded.edited_at,"
                " edited_language=CASE WHEN excluded.edited_language<>'' THEN excluded.edited_language ELSE line_edits.edited_language END",
                (original, translation, edited_at, edited_lang, session_id, line),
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
        try:
            rows = self._db.execute(
                f"SELECT h.heard_at, s.title, s.source_id, {self._LINE_COLUMNS} FROM heard_in h"
                " JOIN sessions s ON s.id=h.session_id"
                " JOIN lines ON (lines.session_id, lines.number)=(h.session_id, h.line)"
                " LEFT JOIN line_edits ON (line_edits.session_id, line_edits.line)="
                " (lines.session_id, lines.number)"
                " WHERE h.word_id=? ORDER BY h.heard_at DESC LIMIT ?",
                (word_id, limit),
            ).fetchall()
        except sqlite3.Error as exc:
            raise HistoryReadError(str(exc)) from exc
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
