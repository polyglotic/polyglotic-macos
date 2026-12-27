"""The learner's own learning data on this PC: one SQLite file (decision 0010)."""

from __future__ import annotations

import contextlib
import sqlite3
from collections.abc import Mapping, Sequence
from datetime import date
from pathlib import Path

from polyglotic_desktop.adapters.sqlite_common import (
    Transaction,
    close_no_checkpoint,
    has_table,
    is_memory_sqlite,
    open_sqlite,
    read_valid,
    try_truncate_wal,
)
from polyglotic_desktop.adapters.sqlite_learning_files import (
    _keep_newest,
    _newer,
    _set_aside,
    _write_level_file,
    is_damage,
    level_file,
    read_level_file,
    set_aside_in,
    unreadable_in,
)
from polyglotic_desktop.adapters.sqlite_learning_rows import (
    _day,
    _left_out,
    _level,
    _parts_json,
    _read,
    _sentence,
    _text,
    too_many_unreadable,
)
from polyglotic_desktop.adapters.sqlite_learning_schema import (
    _COLUMNS,
    _LATEST_SCHEMA,
    _MIGRATION_DIGEST_COLUMNS,
    _MIGRATIONS,
    _TABLES,
    KEEP_SET_ASIDE,
    VERSION,
    LearningStoreDamagedError,
    LearningStoreFormatError,
    LearningStoreMigrationError,
    LearningStoreUnreadableError,
    _migration_digest,
    log,
)
from polyglotic_desktop.adapters.sqlite_learning_writes import LearningWritesMixin
from polyglotic_desktop.ports.learning import (
    LearningDataProblem,
    LearningSnapshot,
    SetAsideLearningData,
    StoredSentence,
)

__all__ = [
    "KEEP_SET_ASIDE",
    "VERSION",
    "_MIGRATIONS",
    "_MIGRATION_DIGEST_COLUMNS",
    "_TABLES",
    "LearningStoreDamagedError",
    "LearningStoreFormatError",
    "LearningStoreMigrationError",
    "LearningStoreUnreadableError",
    "SqliteLearningStore",
    "_migration_digest",
    "_parts_json",
    "delete_learning_data_at",
    "is_damage",
    "level_file",
    "open_learning_store",
    "read_level_file",
    "set_aside_in",
    "too_many_unreadable",
    "unreadable_in",
]

_Transaction = Transaction


class SqliteLearningStore(LearningWritesMixin):
    """The learning store at `path`, created if missing (":memory:" for
    one that's never written to disk). Use it from the thread that
    opened it."""

    def __init__(self, path: Path | str) -> None:
        """Raises `LearningStoreFormatError` for a newer app's file,
        `LearningStoreDamagedError` for one that can't be read as a learning
        store - each left as it was found - and SQLite's own error for a
        file that's locked or out of reach (not the file's fault)."""
        self.set_aside: SetAsideLearningData | None = None
        """The file found here before, if it couldn't be read
        (`open_learning_store`)."""
        self.created = False
        """This open started the store: there was nothing in it."""
        self._scrub_owed = False
        """A checkpoint after the learner's text went (`_scrub`) couldn't
        finish: another program held the file."""
        self._closed = False
        self._path = path
        memory = is_memory_sqlite(path)
        if not memory and isinstance(path, Path):
            path.parent.mkdir(parents=True, exist_ok=True)
            if path.is_dir():
                raise LearningStoreDamagedError(LearningDataProblem.FOLDER)
        self._db = open_sqlite(path, connect=sqlite3.connect, isolation_level=None)
        try:
            version = self._check()
            self.created = version == 0
            self._db.execute("PRAGMA foreign_keys = ON")
            # what a delete or a replace frees is written over with zeros,
            # freed pages too (not FAST: it leaves those) - `_scrub`
            self._db.execute("PRAGMA secure_delete = ON")
            if not memory:
                self._db.execute("PRAGMA journal_mode = WAL")
                self._db.execute("PRAGMA synchronous = NORMAL")
            self._migrate(version)
            self._sentence_revision_column = self._has_sentence_revision_column()
            self._follow_level_file()
        except sqlite3.DatabaseError as e:
            self._close_as_found()
            if is_damage(e):
                raise LearningStoreDamagedError(LearningDataProblem.DAMAGED) from e
            raise  # locked, out of reach, a disk error: not the file's fault
        except BaseException:
            self._close_as_found()
            raise

    def _check(self) -> int:
        """The file's version, once it's known to be whole and a learning
        store - read only, before anything is written. The version first:
        it's read from the header alone, while SQLite's check reads the
        schema, which a newer SQLite may have written in a form this one
        calls damaged."""
        db = self._db
        (version,) = db.execute("PRAGMA user_version").fetchone()
        if version > VERSION:
            raise LearningStoreFormatError(_newer(version, supported=VERSION))
        if db.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
            raise LearningStoreDamagedError(LearningDataProblem.DAMAGED)
        tables = {
            name
            for (name,) in db.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )
        }
        wanted = frozenset().union(*_TABLES[: max(version, 0)])
        if version < 0 or not wanted <= tables or (version == 0 and tables):
            raise LearningStoreDamagedError(LearningDataProblem.NOT_LEARNING_DATA)
        for table, column in frozenset().union(*_COLUMNS[: max(version, 0)]):
            # a column a version added, missing: every load would fail on
            # it (a missing table is caught above)
            if column not in {
                name for _, name, *_ in db.execute(f"PRAGMA table_info({table})")
            }:
                raise LearningStoreDamagedError(LearningDataProblem.NOT_LEARNING_DATA)
        return int(version)

    def _close_as_found(self) -> None:
        """Closed without writing: a file that couldn't be opened is kept
        as it was, its write-ahead log too (not checkpointed into it)."""
        close_no_checkpoint(self._db)
        self._closed = True

    def _migrate(self, version: int) -> None:
        """Every migration the file lacks, in one transaction: a new store's
        nine are one write to the disk, not nine, and one that fails leaves
        the file as it was found. A pack language's learning data is made
        as its pack opens, the interface waiting for it: on a Ryzen 5 5600X
        a new store took 22 ms on a quiet PC (12 of them the commits) and
        45 ms beside other work; in one transaction, 13."""
        if version == VERSION:
            return
        if version == 0:
            with _Transaction(self._db):
                for statement in _LATEST_SCHEMA:
                    self._db.execute(statement)
                self._db.execute(f"PRAGMA user_version = {VERSION}")
            return
        try:
            with _Transaction(self._db):
                for number in range(version, VERSION):
                    columns = _MIGRATION_DIGEST_COLUMNS[number]
                    before = _migration_digest(self._db, columns)
                    for statement in _MIGRATIONS[number]:
                        # An earlier build briefly made this side
                        # table outside the ladder while leaving user_version
                        # at 12. Adopt that exact schema as v13 without trying
                        # to create it twice.
                        if number == 12 and has_table(self._db, "saved_sentence_lines"):
                            continue
                        self._db.execute(statement)
                    if _migration_digest(self._db, columns) != before:
                        raise LearningStoreMigrationError(
                            "The learning data upgrade was refused because it "
                            "changed existing data. Nothing was written."
                        )
                self._db.execute(f"PRAGMA user_version = {VERSION}")
        except LearningStoreMigrationError as error:
            # The type is enough to diagnose the refusal; never put learner
            # content or its digest in the log.
            log.error("the learning data upgrade was refused: %s", type(error).__name__)
            raise

    def _follow_level_file(self) -> None:
        """The level and its copy beside the store agree (decision 0048):
        a store with no level - new, or started again after one was set
        aside - takes the copy's; one whose level reads writes it to the
        copy when that's missing or different. A level row that can't be
        read is left for `load` to count, and the copy as it is."""
        if not isinstance(self._path, Path):
            return
        rows = self._db.execute("SELECT scheme, midpoint FROM level").fetchall()
        kept = read_level_file(self._path)
        if not rows:
            if kept is not None:
                self._insert_level(kept)
                log.info("the level was taken from the copy beside the learning data")
            return
        try:
            stored = _level(rows[0])
        except (TypeError, ValueError):
            return
        if stored != kept:
            _write_level_file(self._path, stored)

    def close(self) -> None:
        """A checkpoint still owed (`_scrub`) is tried once more first."""
        if not self._closed and self._scrub_owed:
            with contextlib.suppress(sqlite3.Error):
                self._scrub()
            if self._scrub_owed:
                log.warning(
                    "the learning data's log is still read by another program"
                    " at close: emptied once that program lets go of it"
                )
        self._db.close()
        self._closed = True

    def _scrub(self) -> None:
        """The learner's text was just deleted or written over. `secure_delete` has
        zeroed it in the page, but the file keeps
        the page as it was until a checkpoint, and the write-ahead log keeps
        earlier copies until written over: the log is copied into the file
        and emptied, so none of it stays readable in either while the app
        runs. Only after such a write - never a caption's counts.

        The checkpoint never waits. Another program reading the file - the
        app has this one connection to it, and `unreadable_in`'s immutable
        reader takes no locks - can hold an older snapshot, and the checkpoint can't finish until it
        lets go: SQLite answers `busy`.
        Then it's owed, and tried again after each write (`_then_scrub`)
        and at close, until it finishes."""
        owed = not try_truncate_wal(self._db)
        if owed and not self._scrub_owed:
            log.info(
                "the learning data's log couldn't be emptied yet: another"
                " program is reading the file; tried again after each write"
            )
        self._scrub_owed = owed

    def _has(self, table: str, entry_id: str) -> bool:
        query = f"SELECT 1 FROM {table} WHERE entry_id = ?"
        return self._db.execute(query, (entry_id,)).fetchone() is not None

    def set_aside_now(self) -> SetAsideLearningData | None:
        """Found damaged after the start (`is_damage`): closed as it is, and
        renamed aside with its WAL files as at a start; the next start
        begins a new one. None for a store in memory. Raises `OSError` if it
        can't be renamed - it's left where it is, closed."""
        self._close_as_found()
        if not isinstance(self._path, Path):
            return None
        aside = _set_aside(self._path)
        log.warning("the learning data was found damaged: set aside as %s", aside.name)
        _keep_newest(self._path)
        self.set_aside = SetAsideLearningData(aside, LearningDataProblem.DAMAGED)
        return self.set_aside

    # -- reading ----------------------------------------------------------------------

    def load(self) -> LearningSnapshot:
        """Everything stored that can be read. A row that can't be is left
        out, kept in the file, and logged by count;
        `LearningStoreUnreadableError` if a table has too many of them."""
        snapshot, tally = _read(self._db)
        for table, (unreadable, rows) in tally.items():
            if too_many_unreadable(unreadable, rows):
                log.error(
                    "the learning data is refused: %d of %d rows in %s can't be"
                    " read, more than garbled rows explain - a fault in how this"
                    " app reads them, or a newer app's values. Nothing is written;"
                    " the file is left as it is",
                    unreadable,
                    rows,
                    table,
                )
                raise LearningStoreUnreadableError(table, unreadable, rows)
        if left_out := _left_out(tally):
            log.warning(
                "the learning data: %d row(s) that can't be read left out, kept"
                " in the file (%s)",
                sum(unreadable for unreadable, _ in tally.values()),
                left_out,
            )
        return snapshot

    def daily_exposures(self, day: date) -> Mapping[str, int]:
        return dict(
            self._db.execute(
                "SELECT entry_id, count FROM daily_exposures "
                "WHERE day = ? AND count != 0 AND typeof(count) = 'integer'",
                (day.isoformat(),),
            )
        )

    def exposure_days(self) -> Sequence[date]:
        days, unreadable = read_valid(
            self._db.execute("SELECT DISTINCT day FROM daily_exposures ORDER BY day"),
            lambda row: date.fromisoformat(_text(row[0])),
        )
        if unreadable:
            log.warning(
                "daily counts: %d day(s) that can't be read left out", unreadable
            )
        return days

    def days_to_hand_over(self) -> Sequence[date]:
        days, unreadable = read_valid(
            self._db.execute(
                "SELECT DISTINCT day FROM daily_exposures WHERE day NOT IN "
                "(SELECT day FROM handed_over_days) ORDER BY day"
            ),
            lambda row: _day(row[0]),
        )
        if unreadable:
            log.warning(
                "daily counts to hand over: %d day(s) that can't be read left out",
                unreadable,
            )
        return days

    def _has_sentence_revision_column(self) -> bool:
        return (
            self._db.execute(
                "SELECT 1 FROM pragma_table_info('saved_sentences') WHERE name='export_revised_at'"
            ).fetchone()
            is not None
        )

    def _sentence_select(self, revision: str) -> str:
        return (
            "SELECT saved_sentences.id, original, translation, parts, "
            "translation_language, saved_at, saved_sentence_lines.session_id, "
            f"saved_sentence_lines.line_number, {revision}, spoken_language, "
            "saved_sentence_spans.start_line_id, "
            "saved_sentence_spans.start_word_index, "
            "saved_sentence_spans.end_line_id, "
            "saved_sentence_spans.end_word_index, "
            "saved_sentence_spans.clip_start_ms, "
            "saved_sentence_spans.clip_end_ms, "
            "saved_sentence_spans.edited_text "
        )

    def saved_sentences(self) -> Sequence[StoredSentence]:
        """Read apart from `load`, when first wanted: a
        row that can't be read is left out, kept in the file, and logged by
        count - however many, since nothing here is written back from what
        was read."""
        if not self._sentence_revision_column:
            self._sentence_revision_column = self._has_sentence_revision_column()
        revision = "export_revised_at" if self._sentence_revision_column else "NULL"
        kept, unreadable = read_valid(
            self._db.execute(
                self._sentence_select(revision) + "FROM saved_sentences "
                "LEFT JOIN saved_sentence_lines ON "
                "saved_sentence_lines.sentence_id=saved_sentences.id "
                "LEFT JOIN saved_sentence_spans ON "
                "saved_sentence_spans.sentence_id=saved_sentences.id "
                "ORDER BY saved_at DESC, saved_sentences.id DESC"
            ),
            _sentence,
        )
        if unreadable:
            log.warning(
                "saved sentences: %d of %d that can't be read left out, kept in"
                " the file",
                unreadable,
                unreadable + len(kept),
            )
        return kept

    def saved_sentence_lines(self, session_id: str) -> Sequence[int]:
        """Archived lines saved from one session, read once by its page."""
        return tuple(
            row[0]
            for row in self._db.execute(
                "SELECT DISTINCT line_number FROM saved_sentence_lines "
                "WHERE session_id=? ORDER BY line_number",
                (session_id,),
            )
        )

    def saved_sentence_at(
        self, session_id: str, line_number: int
    ) -> StoredSentence | None:
        """Read one saved occurrence without materialising the vocabulary."""
        revision = "export_revised_at" if self._sentence_revision_column else "NULL"
        row = self._db.execute(
            self._sentence_select(revision)
            + "FROM saved_sentence_lines JOIN saved_sentences ON "
            "saved_sentences.id=saved_sentence_lines.sentence_id "
            "LEFT JOIN saved_sentence_spans ON "
            "saved_sentence_spans.sentence_id=saved_sentences.id "
            "WHERE saved_sentence_lines.session_id=? AND "
            "saved_sentence_lines.line_number=? LIMIT 1",
            (session_id, line_number),
        ).fetchone()
        if row is None:
            return None
        try:
            return _sentence(row)
        except (ValueError, TypeError):
            return None

    # -- writing ----------------------------------------------------------------------


def delete_learning_data_at(path: Path) -> bool:
    """Empties the learning store at `path` - one no app has open - and
    deletes the copies set aside from it, as `delete_learning_data` does
    for an open one; the level
    stay. False, logged, when it couldn't be: from a newer app
    (`LearningStoreFormatError`), in use, out of reach."""
    try:
        store = open_learning_store(path)
    except (
        LearningStoreFormatError,
        LearningStoreDamagedError,
        OSError,
        sqlite3.Error,
    ) as error:
        log.warning(
            "the learning data in %s couldn't be deleted: %s",
            path.name,
            type(error).__name__,
        )
        return False
    try:
        store.delete_learning_data()  # and the copies set aside
    except (OSError, sqlite3.Error) as error:
        log.warning(
            "the learning data in %s couldn't be deleted: %s",
            path.name,
            type(error).__name__,
        )
        return False
    finally:
        store.close()
    return True


def open_learning_store(path: Path | str) -> SqliteLearningStore:
    """The learning store at `path`, created if missing. One that can't be
    read (`LearningStoreDamagedError`) is renamed aside with its WAL files,
    `learning.sqlite.damaged-<this PC's time and offset>` - never deleted or written over -
    and a new one started; the store's `set_aside` says where it went and
    why. Of the files set aside, the newest `KEEP_SET_ASIDE` are kept.

    A file from a newer app (`LearningStoreFormatError`) is raised as it
    is: setting it aside would hide the learner's words from the app they
    go back to. So is one that's locked or out of reach (not the file's
    fault), and a damaged one that can't be renamed - it's never replaced."""
    if not isinstance(path, Path):
        return SqliteLearningStore(path)
    try:
        return SqliteLearningStore(path)
    except LearningStoreDamagedError as damaged:
        problem = damaged.problem
        try:
            aside = _set_aside(path)
        except OSError as error:
            log.warning(
                "the learning data couldn't be read (%s), nor set aside (%s)",
                problem.value,
                type(error).__name__,
            )
            raise damaged from error
    log.warning(
        "the learning data couldn't be read (%s): set aside as %s, a new one started",
        problem.value,
        aside.name,
    )
    store = SqliteLearningStore(path)
    store.set_aside = SetAsideLearningData(aside, problem)
    _keep_newest(path)
    return store
