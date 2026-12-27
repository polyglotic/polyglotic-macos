"""Retention, discard, orphan recovery, undo, and deletion for SqliteHistory."""

from __future__ import annotations

import sqlite3
from collections.abc import Callable, Collection, Iterable
from typing import TYPE_CHECKING

from polyglotic_desktop.adapters.sqlite_history_schema import (
    _INSERT_LINE,
    HistoryIntegrityError,
    _digest,
    _history_write_errors,
    _line_values,
    _NumberedDeletion,
)
from polyglotic_desktop.core.history import Retention
from polyglotic_desktop.ports.history import (
    DeletedSession,
    HeardLine,
    HeardLink,
    HistoryDeleteError,
    HistoryRestoreError,
    SessionHeader,
    SessionLine,
    SessionMark,
)


class HistoryRetentionMixin:
    """Retention, discard, restore, and deletion methods mixed into SqliteHistory."""

    if TYPE_CHECKING:
        _db: sqlite3.Connection
        rules: Retention

        def _thread(self) -> None: ...
        def _scrub_wal(self) -> None: ...
        def get_session(self, session_id: str) -> SessionHeader | None: ...
        def open_at(
            self, session_id: str, line: int, *, limit: int
        ) -> list[SessionLine]: ...
        def lines_after(
            self, session_id: str, line: int | None, *, limit: int
        ) -> list[SessionLine]: ...
        def marks(self, session_id: str) -> list[SessionMark]: ...
        def heard_in(self, word_id: str, *, limit: int = 200) -> list[HeardLine]: ...

    def set_retention(self, rules: Retention) -> None:
        """Apply the capture choice. Older sessions require explicit deletion."""
        self._thread()
        self.rules = rules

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

    def delete_unkept_sessions(
        self, *, discard_audio: bool = True, pinned: Collection[str] = ()
    ) -> tuple[str, ...]:
        """Delete automatically retained sessions except any pinned by collections."""
        self._thread()
        pinned_set = frozenset(pinned)
        self._db.execute("PRAGMA secure_delete=ON")
        try:
            self._db.execute("BEGIN IMMEDIATE")
            candidates = (
                row[0]
                for row in self._db.execute(
                    "SELECT id FROM sessions WHERE keep=0"
                ).fetchall()
            )
            deleted = tuple(sid for sid in candidates if sid not in pinned_set)
            if deleted:
                if not pinned_set:
                    # Set-based statements avoid SQLite spilling a per-row
                    # statement journal across large unkept archives.
                    if discard_audio:
                        self._db.execute(
                            "INSERT OR IGNORE INTO pending_audio_deletions "
                            "SELECT id FROM sessions WHERE keep=0"
                        )
                    self._db.execute("DELETE FROM sessions WHERE keep=0")
                else:
                    if discard_audio:
                        self._db.executemany(
                            "INSERT OR IGNORE INTO pending_audio_deletions VALUES (?)",
                            ((sid,) for sid in deleted),
                        )
                    self._db.executemany(
                        "DELETE FROM sessions WHERE id=? AND keep=0",
                        ((sid,) for sid in deleted),
                    )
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
