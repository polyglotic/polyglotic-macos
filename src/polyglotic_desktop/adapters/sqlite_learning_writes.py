"""Write and delete operations mixed into SqliteLearningStore."""

from __future__ import annotations

import functools
import sqlite3
from collections.abc import Callable, Iterable, Mapping, Sequence
from datetime import date
from pathlib import Path
from typing import TYPE_CHECKING, Any, Concatenate

from polyglotic_desktop.adapters.sqlite_common import Transaction
from polyglotic_desktop.adapters.sqlite_learning_files import (
    _WAL_FILES,
    _set_aside_from,
    _write_level_file,
    is_damage,
    level_file,
)
from polyglotic_desktop.adapters.sqlite_learning_rows import (
    _parts_json,
    _text,
    _time,
)
from polyglotic_desktop.adapters.sqlite_learning_schema import _ANKI_TABLES, log
from polyglotic_desktop.ports.learning import (
    StatusBatch,
    StatusBatchResult,
    StoredAnkiExport,
    StoredCoverage,
    StoredCurriculumWord,
    StoredDeckWord,
    StoredExposures,
    StoredLevel,
    StoredLineChange,
    StoredListening,
    StoredLookups,
    StoredSavedWord,
    StoredSentence,
    StoredSetWord,
    StoredStatus,
    StoredStatusChange,
)


def _then_scrub[**Args, Result](
    write: Callable[Concatenate[Any, Args], Result],
) -> Callable[Concatenate[Any, Args], Result]:
    """Run a write, then retry a pending WAL scrub checkpoint if owed."""

    @functools.wraps(write)
    def written(store: Any, *args: Args.args, **kwargs: Args.kwargs) -> Result:
        result = write(store, *args, **kwargs)
        if store._scrub_owed:
            store._scrub()
        return result

    return written


class LearningWritesMixin:
    """Transactional write and deletion methods for SqliteLearningStore."""

    if TYPE_CHECKING:
        _db: sqlite3.Connection
        _path: Path | str
        _scrub_owed: bool
        _closed: bool
        _sentence_revision_column: bool

        def _scrub(self) -> None: ...
        def _close_as_found(self) -> None: ...
        def _has(self, table: str, entry_id: str) -> bool: ...
        def _has_sentence_revision_column(self) -> bool: ...
        def close(self) -> None: ...

    @_then_scrub
    def save_level(self, level: StoredLevel) -> None:
        self._insert_level(level)
        if isinstance(self._path, Path):
            _write_level_file(self._path, level)  # decision 0048

    @_then_scrub
    def clear_level(self) -> None:
        """The level gone from the store and from its copy beside it, so a
        store started again doesn't take the copy's (decision 0048)."""
        self._db.execute("DELETE FROM level")
        if isinstance(self._path, Path):
            try:
                level_file(self._path).unlink(missing_ok=True)
            except OSError as error:
                log.warning(
                    "the level's copy couldn't be removed (%s)", type(error).__name__
                )

    def _insert_level(self, level: StoredLevel) -> None:
        self._db.execute(
            "INSERT OR REPLACE INTO level (id, scheme, midpoint) VALUES (1, ?, ?)",
            (level.scheme, level.midpoint),
        )

    @_then_scrub
    def save_status(self, status: StoredStatus) -> None:
        self._insert_status(status)

    def _insert_status(self, status: StoredStatus) -> int:
        return self._db.execute(
            "INSERT OR REPLACE INTO statuses (entry_id, status, source, at) "
            "VALUES (?, ?, ?, ?)",
            (status.entry_id, status.status, status.source, status.at.isoformat()),
        ).rowcount

    @property
    def status_writer_open(self) -> bool:
        """True while the connection can accept another status batch attempt."""
        return not self._closed and not self._db.in_transaction

    def submit_status_batch(
        self,
        edits: StatusBatch,
        post: Callable[[Callable[[], None]], None],
        done: Callable[[StatusBatchResult], None],
    ) -> None:
        done(self.write_status_batch(edits, self._close_as_found))

    def write_status_batch(
        self, edits: StatusBatch, on_damaged: Callable[[], None]
    ) -> StatusBatchResult:
        """Run on the opening thread. A checkpoint cannot undo a commit."""
        result = StatusBatchResult.UNCERTAIN
        try:
            result = self._commit_status_batch(edits)
            if result is StatusBatchResult.COMMITTED and self._scrub_owed:
                self._scrub()
        except (sqlite3.Error, TypeError, ValueError) as error:
            log.warning("learning status batch: %s", type(error).__name__)
            if is_damage(error):
                on_damaged()
                if result is not StatusBatchResult.COMMITTED:
                    return StatusBatchResult.DAMAGED
            elif result is StatusBatchResult.UNCERTAIN:
                self._close_as_found()
        return result

    def _commit_status_batch(self, edits: StatusBatch) -> StatusBatchResult:
        db = self._db
        if self._closed or db.in_transaction:
            return StatusBatchResult.REJECTED
        started = committing = False
        try:
            db.execute("BEGIN IMMEDIATE")
            if not (started := db.in_transaction):
                return StatusBatchResult.REJECTED
            for edit in edits:
                if self._insert_status(edit.status) != 1:
                    raise sqlite3.IntegrityError("status skipped")
                if edit.reset is not None and self._insert_lookups(edit.reset) != 1:
                    raise sqlite3.IntegrityError("lookup reset skipped")
            if self._insert_status_changes(e.history for e in edits) != len(edits):
                raise sqlite3.IntegrityError("history skipped")
            committing = True
            db.execute("COMMIT")
            if db.in_transaction:
                raise sqlite3.OperationalError("COMMIT was ignored")
        except Exception as error:
            if db.in_transaction:
                db.execute("ROLLBACK")
            elif committing:
                raise  # COMMIT may already have taken effect
            # A trigger can have rolled back the transaction itself.
            if is_damage(error) or db.in_transaction:
                raise
            db.execute("SELECT 1 FROM statuses LIMIT 1").fetchone()
            return StatusBatchResult.FAILED if started else StatusBatchResult.REJECTED
        return StatusBatchResult.COMMITTED

    def _ensure_legacy_saved_category(self) -> None:
        """Supply the required foreign key for new rows in the original schema."""
        self._db.execute(
            "INSERT OR IGNORE INTO categories (id, name, color, position) "
            "VALUES ('saved', 'Saved', '#6fc3ff', 0)"
        )

    @_then_scrub
    def save_word(self, word: StoredSavedWord) -> None:
        self._ensure_legacy_saved_category()
        replacing = self._has("saved_words", word.entry_id)
        self._db.execute(
            "INSERT INTO saved_words "
            "(entry_id, headword, traditional, reading, meaning, category_id, "
            "source_sentence, source_translation, saved_at, note, note_edited_at) "
            "VALUES (?, ?, ?, ?, ?, 'saved', ?, ?, ?, ?, ?) "
            "ON CONFLICT(entry_id) DO UPDATE SET headword=excluded.headword, "
            "traditional=excluded.traditional, reading=excluded.reading, "
            "meaning=excluded.meaning, source_sentence=excluded.source_sentence, "
            "source_translation=excluded.source_translation, saved_at=excluded.saved_at, "
            "note=excluded.note, note_edited_at=excluded.note_edited_at",
            (
                word.entry_id,
                word.headword,
                word.traditional,
                word.reading,
                word.meaning,
                word.source_sentence,
                word.source_translation,
                word.saved_at.isoformat(),
                word.note,
                word.note_edited_at.isoformat() if word.note_edited_at else None,
            ),
        )
        if replacing:
            self._scrub()  # its old sentence goes

    @_then_scrub
    def delete_word(self, entry_id: str) -> None:
        if self._db.execute(
            "DELETE FROM saved_words WHERE entry_id = ?", (entry_id,)
        ).rowcount:
            self._scrub()

    @_then_scrub
    def save_sentence(
        self, sentence: StoredSentence, clear_export: str | None = None
    ) -> None:
        with Transaction(self._db):
            self._ensure_legacy_saved_category()
            # Another open handle may have added the optional field since we opened.
            has_revision = (
                self._sentence_revision_column or self._has_sentence_revision_column()
            )
            old = self._db.execute(
                "SELECT original, translation FROM saved_sentences WHERE id = ?",
                (sentence.id,),
            ).fetchone()
            text_changed = old != (sentence.original, sentence.translation)
            if sentence.export_revised_at is not None and not has_revision:
                self._db.execute(
                    "ALTER TABLE saved_sentences ADD COLUMN export_revised_at TEXT"
                )
                has_revision = True
            self._db.execute(
                "INSERT INTO saved_sentences "
                "(id, original, translation, parts, translation_language, "
                "category_id, saved_at, spoken_language) "
                "VALUES (?, ?, ?, ?, ?, 'saved', ?, ?) "
                "ON CONFLICT(id) DO UPDATE SET original=excluded.original, "
                "translation=excluded.translation, parts=excluded.parts, "
                "translation_language=excluded.translation_language, "
                "saved_at=excluded.saved_at, "
                "spoken_language=excluded.spoken_language",
                (
                    sentence.id,
                    sentence.original,
                    sentence.translation,
                    _parts_json(sentence.parts),
                    sentence.translation_language,
                    sentence.saved_at.isoformat(),
                    sentence.spoken_language,
                ),
            )
            if sentence.session_id is None or sentence.line_number is None:
                self._db.execute(
                    "DELETE FROM saved_sentence_lines WHERE sentence_id=?",
                    (sentence.id,),
                )
            else:
                self._db.execute(
                    "INSERT INTO saved_sentence_lines VALUES (?, ?, ?) "
                    "ON CONFLICT(sentence_id) DO UPDATE SET "
                    "session_id=excluded.session_id, line_number=excluded.line_number",
                    (sentence.id, sentence.session_id, sentence.line_number),
                )
            span_values = (
                sentence.start_line_id,
                sentence.start_word_index,
                sentence.end_line_id,
                sentence.end_word_index,
                sentence.clip_start_ms,
                sentence.clip_end_ms,
                sentence.edited_text,
            )
            if all(value is None for value in span_values):
                self._db.execute(
                    "DELETE FROM saved_sentence_spans WHERE sentence_id=?",
                    (sentence.id,),
                )
            else:
                self._db.execute(
                    "INSERT INTO saved_sentence_spans "
                    "(sentence_id, start_line_id, start_word_index, "
                    "end_line_id, end_word_index, clip_start_ms, clip_end_ms, "
                    "edited_text) VALUES (?, ?, ?, ?, ?, ?, ?, ?) "
                    "ON CONFLICT(sentence_id) DO UPDATE SET "
                    "start_line_id=excluded.start_line_id, "
                    "start_word_index=excluded.start_word_index, "
                    "end_line_id=excluded.end_line_id, "
                    "end_word_index=excluded.end_word_index, "
                    "clip_start_ms=excluded.clip_start_ms, "
                    "clip_end_ms=excluded.clip_end_ms, "
                    "edited_text=excluded.edited_text",
                    (sentence.id, *span_values),
                )
            if sentence.export_revised_at is not None and text_changed:
                revision = sentence.export_revised_at.isoformat()
                # A stale writer's clock must still advance the Anki timestamp.
                self._db.execute(
                    "UPDATE saved_sentences SET export_revised_at = CASE "
                    "WHEN unixepoch(export_revised_at) >= unixepoch(?) THEN "
                    "strftime('%Y-%m-%dT%H:%M:%SZ', unixepoch(export_revised_at) + 1, 'unixepoch') "
                    "ELSE ? END WHERE id = ?",
                    (revision, revision, sentence.id),
                )
            if clear_export is not None and text_changed:
                for table in _ANKI_TABLES.values():
                    self._db.execute(
                        f"DELETE FROM {table} WHERE entry_id = ?", (clear_export,)
                    )
        self._sentence_revision_column = has_revision
        if old is not None:
            self._scrub()  # its old text goes

    @_then_scrub
    def delete_sentence(self, sentence_id: str) -> None:
        with Transaction(self._db):
            self._db.execute(
                "DELETE FROM saved_sentence_spans WHERE sentence_id = ?", (sentence_id,)
            )
            self._db.execute(
                "DELETE FROM saved_sentence_lines WHERE sentence_id = ?", (sentence_id,)
            )
            deleted = self._db.execute(
                "DELETE FROM saved_sentences WHERE id = ?", (sentence_id,)
            ).rowcount
        if deleted:
            self._scrub()

    @_then_scrub
    def save_deck_word(self, word: StoredDeckWord) -> None:
        replacing = self._has("deck_words", word.entry_id)
        self._db.execute(
            "INSERT OR REPLACE INTO deck_words "
            "(entry_id, headword, traditional, reading, meaning, sentence, translation, "
            "learned_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                word.entry_id,
                word.headword,
                word.traditional,
                word.reading,
                word.meaning,
                word.sentence,
                word.translation,
                word.learned_at.isoformat(),
            ),
        )
        if replacing:
            self._scrub()  # its old line goes

    @_then_scrub
    def delete_deck_word(self, entry_id: str) -> None:
        if self._db.execute(
            "DELETE FROM deck_words WHERE entry_id = ?", (entry_id,)
        ).rowcount:
            self._scrub()

    @_then_scrub
    def save_anki_exports(self, exports: Iterable[StoredAnkiExport]) -> None:
        # each kind of file in its own table: the deck file's, the CSV's
        rows = [(_ANKI_TABLES.get(e.kind), e) for e in exports]
        with Transaction(self._db):
            for table in _ANKI_TABLES.values():
                self._db.executemany(
                    f"INSERT OR REPLACE INTO {table} (entry_id, exported_at) VALUES (?, ?)",
                    [
                        (e.entry_id, e.exported_at.isoformat())
                        for t, e in rows
                        if t == table
                    ],
                )

    @_then_scrub
    def save_curriculum_words(self, words: Sequence[StoredCurriculumWord]) -> None:
        with Transaction(self._db):
            self._db.executemany(
                "INSERT OR REPLACE INTO curriculum_words "
                "(entry_id, standing, came, entered_at, days_met, last_day, sittings, "
                "retired_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                [
                    (
                        w.entry_id,
                        w.standing,
                        w.came,
                        w.entered_at.isoformat(),
                        w.days_met,
                        w.last_day.isoformat() if w.last_day else None,
                        w.sittings,
                        w.retired_at.isoformat() if w.retired_at else None,
                    )
                    for w in words
                ],
            )

    @_then_scrub
    def delete_curriculum_words(self, entry_ids: Sequence[str]) -> None:
        with Transaction(self._db):
            self._db.executemany(
                "DELETE FROM curriculum_words WHERE entry_id = ?",
                [(entry_id,) for entry_id in entry_ids],
            )

    def add_status_changes(self, changes: Sequence[StoredStatusChange]) -> None:
        with Transaction(self._db):
            self._insert_status_changes(changes)

    def _insert_status_changes(self, rows: Iterable[StoredStatusChange]) -> int:
        return self._db.executemany(
            "INSERT INTO status_history (entry_id, before, after, source, at) "
            "VALUES (?, ?, ?, ?, ?)",
            [(c.entry_id, c.before, c.after, c.source, c.at.isoformat()) for c in rows],
        ).rowcount

    def add_line_change(self, change: StoredLineChange) -> None:
        self._db.execute(
            "INSERT INTO line_history (scheme, midpoint, source, at) VALUES (?, ?, ?, ?)",
            (change.scheme, change.midpoint, change.source, change.at.isoformat()),
        )

    def status_changes(self) -> Sequence[StoredStatusChange]:
        found: list[StoredStatusChange] = []
        for *fields, at in self._db.execute(
            "SELECT entry_id, before, after, source, at FROM status_history ORDER BY id"
        ):
            try:
                key, old, new, source = map(_text, fields)
                found.append(StoredStatusChange(key, old, new, source, _time(at)))
            except (ValueError, TypeError):
                continue  # left in the file, as at the start
        return found

    def line_changes(self) -> Sequence[StoredLineChange]:
        found: list[StoredLineChange] = []
        for scheme, midpoint, source, at in self._db.execute(
            "SELECT scheme, midpoint, source, at FROM line_history ORDER BY id"
        ):
            try:
                found.append(
                    StoredLineChange(
                        None if scheme is None else _text(scheme),
                        None if midpoint is None else float(midpoint),
                        _text(source),
                        _time(at),
                    )
                )
            except (ValueError, TypeError):
                continue
        return found

    @_then_scrub
    def save_set_words(self, words: Sequence[StoredSetWord]) -> None:
        with Transaction(self._db):
            self._db.executemany(
                "INSERT OR REPLACE INTO set_words (name, entry_id, sources, added_at) "
                "VALUES (?, ?, ?, ?)",
                [
                    (w.name, w.entry_id, ",".join(w.sources), w.added_at.isoformat())
                    for w in words
                ],
            )

    @_then_scrub
    def delete_set_words(self, name: str, entry_ids: Sequence[str]) -> None:
        with Transaction(self._db):
            self._db.executemany(
                "DELETE FROM set_words WHERE name = ? AND entry_id = ?",
                [(name, entry_id) for entry_id in entry_ids],
            )

    @_then_scrub
    def save_lookups(self, lookups: StoredLookups) -> None:
        self._insert_lookups(lookups)

    def _insert_lookups(self, row: StoredLookups) -> int:
        at = row.last_at.isoformat()
        return self._db.execute(
            "INSERT OR REPLACE INTO lookups "
            "(entry_id, pinned, hovered, last_at, pinned_since_known) "
            "VALUES (?, ?, ?, ?, ?)",
            (row.entry_id, row.pinned, row.hovered, at, row.pinned_since_known),
        ).rowcount

    @_then_scrub
    def forget_entry(self, entry_id: str) -> None:
        deleted = 0
        with Transaction(self._db):
            for table in (
                "statuses",
                "saved_words",
                "exposures",
                "deck_words",
                "anki_exports",
                "anki_csv_exports",
                "load_words",
                "lookups",
                "curriculum_words",
                "set_words",
            ):
                deleted += self._db.execute(
                    f"DELETE FROM {table} WHERE entry_id = ?", (entry_id,)
                ).rowcount
        if deleted:
            self._scrub()

    @_then_scrub
    def save_exposures(
        self, counts: Sequence[StoredExposures], daily: Mapping[date, Mapping[str, int]]
    ) -> None:
        with Transaction(self._db):
            self._db.executemany(
                "INSERT OR REPLACE INTO exposures "
                "(entry_id, heard, heard_by_you, heard_in_deck, first_heard, days_heard, "
                "last_heard) VALUES (?, ?, ?, ?, ?, ?, ?)",
                [
                    (
                        c.entry_id,
                        c.heard,
                        c.heard_by_you,
                        c.heard_in_deck,
                        c.first_heard.isoformat() if c.first_heard else None,
                        c.days_heard,
                        c.last_heard.isoformat() if c.last_heard else None,
                    )
                    for c in counts
                ],
            )
            self._db.executemany(
                "INSERT INTO daily_exposures (day, entry_id, count) VALUES (?, ?, ?) "
                "ON CONFLICT (day, entry_id) DO UPDATE SET count = count + excluded.count",
                [
                    (day.isoformat(), entry_id, delta)
                    for day, changes in daily.items()
                    for entry_id, delta in changes.items()
                ],
            )

    @_then_scrub
    def mark_handed_over(self, days: Iterable[date]) -> None:
        with Transaction(self._db):
            self._db.executemany(
                "INSERT OR IGNORE INTO handed_over_days (day) VALUES (?)",
                [(day.isoformat(),) for day in days],
            )

    @_then_scrub
    def forget_daily_exposures(self, days: Iterable[date]) -> None:
        kept = [(day.isoformat(),) for day in days]
        with Transaction(self._db):
            for table in ("daily_exposures", "handed_over_days"):
                self._db.executemany(f"DELETE FROM {table} WHERE day = ?", kept)

    @_then_scrub
    def add_coverage(self, changes: Iterable[StoredCoverage]) -> None:
        with Transaction(self._db):
            self._db.executemany(
                "INSERT INTO daily_coverage (day, known, deck, new) VALUES (?, ?, ?, ?) "
                "ON CONFLICT (day) DO UPDATE SET known = known + excluded.known, "
                "deck = deck + excluded.deck, new = new + excluded.new",
                [(c.day.isoformat(), c.known, c.deck, c.new) for c in changes],
            )

    @_then_scrub
    def add_listening(self, listened: Iterable[StoredListening]) -> None:
        with Transaction(self._db):
            self._db.executemany(
                "INSERT INTO daily_listening (day, category, seconds) VALUES (?, ?, ?) "
                "ON CONFLICT (day, category) DO UPDATE "
                "SET seconds = seconds + excluded.seconds",
                [(e.day.isoformat(), e.category, e.seconds) for e in listened],
            )

    def delete_learning_data(self) -> None:
        with Transaction(self._db):
            for table in (
                "statuses",
                "saved_words",
                "saved_sentence_spans",
                "saved_sentence_lines",
                "saved_sentences",
                "categories",  # erase custom names from legacy stores too
                "deck_words",
                "anki_exports",
                "anki_csv_exports",
                "exposures",
                "daily_exposures",
                "daily_coverage",
                "daily_listening",
                "handed_over_days",
                "load_words",
                "lookups",
                "curriculum_words",
                "status_history",
                "line_history",
                "set_words",
            ):
                self._db.execute(f"DELETE FROM {table}")
        self.delete_set_aside()
        # a deleted row's text stays in the file's free space, and in the
        # write-ahead log, until written over: the file is rewritten
        # without it and the log emptied, so none of it can be read back
        self._db.execute("VACUUM")
        self._scrub()

    # -- the files set aside from it ---------------------------

    def set_aside_copies(self) -> list[Path]:
        """The files set aside from this store, beside it, oldest first - not
        their WAL files, nor a folder set aside; none for a store in memory.
        Only listed, never opened; works once the store is out too."""
        if not isinstance(self._path, Path):
            return []
        return [
            each
            for each in _set_aside_from(self._path)
            if each.is_file() and not each.name.endswith(_WAL_FILES)
        ]

    def delete_set_aside(self) -> int:
        """Deletes the files set aside from this store, with their WAL files
        - the learner deleted their learning data on this PC, and each holds
        a copy of it. A folder set aside is kept: what's
        in it may not be the app's. Another language's store's files are
        its own. Returns how many were deleted; one that can't be (in use)
        is logged by its name and kept. Works once the store is out too."""
        if not isinstance(self._path, Path):
            return 0
        deleted = kept = 0
        for each in _set_aside_from(self._path):
            if not each.is_file():
                continue
            try:
                each.unlink()
            except OSError as error:
                kept += 1
                log.warning(
                    "a learning data file set aside couldn't be deleted (%s): %s",
                    type(error).__name__,
                    each.name,
                )
            else:
                deleted += not each.name.endswith(_WAL_FILES)
        if deleted or kept:
            log.info(
                "learning data deleted: %d file(s) set aside deleted, %d kept",
                deleted,
                kept,
            )
        return deleted
