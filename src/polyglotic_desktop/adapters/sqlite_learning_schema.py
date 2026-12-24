"""Schema migrations, latest-version DDL, errors, and digests for learning SQLite."""

from __future__ import annotations

import hashlib
import logging
import re
import sqlite3
from collections.abc import Mapping, Sequence

from polyglotic_desktop.ports.learning import LearningDataProblem

_MIGRATIONS: tuple[tuple[str, ...], ...] = (
    (  # version 1
        """CREATE TABLE level (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            scheme TEXT NOT NULL,
            midpoint REAL NOT NULL
        )""",
        """CREATE TABLE statuses (
            entry_id TEXT PRIMARY KEY,
            status TEXT NOT NULL,
            source TEXT NOT NULL,
            at TEXT NOT NULL
        ) WITHOUT ROWID""",
        """CREATE TABLE categories (
            id TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            color TEXT NOT NULL,
            position INTEGER NOT NULL
        ) WITHOUT ROWID""",
        """CREATE TABLE saved_words (
            entry_id TEXT PRIMARY KEY,
            headword TEXT NOT NULL,
            traditional TEXT NOT NULL,
            reading TEXT NOT NULL,
            meaning TEXT NOT NULL,
            category_id TEXT NOT NULL REFERENCES categories (id) ON DELETE CASCADE,
            source_sentence TEXT NOT NULL,
            source_translation TEXT NOT NULL,
            saved_at TEXT NOT NULL
        ) WITHOUT ROWID""",
        """CREATE TABLE exposures (
            entry_id TEXT PRIMARY KEY,
            heard INTEGER NOT NULL,
            heard_by_you INTEGER NOT NULL,
            heard_in_deck INTEGER NOT NULL
        ) WITHOUT ROWID""",
        """CREATE TABLE daily_exposures (
            day TEXT NOT NULL,
            entry_id TEXT NOT NULL,
            count INTEGER NOT NULL,
            PRIMARY KEY (day, entry_id)
        ) WITHOUT ROWID""",
    ),
    (  # version 2: the line a word went into the deck with; Anki exports
        """CREATE TABLE deck_words (
            entry_id TEXT PRIMARY KEY,
            headword TEXT NOT NULL,
            traditional TEXT NOT NULL,
            reading TEXT NOT NULL,
            meaning TEXT NOT NULL,
            sentence TEXT NOT NULL,
            translation TEXT NOT NULL,
            learned_at TEXT NOT NULL
        ) WITHOUT ROWID""",
        """CREATE TABLE anki_exports (
            entry_id TEXT PRIMARY KEY,
            exported_at TEXT NOT NULL
        ) WITHOUT ROWID""",
    ),
    (  # version 3: each day's coverage
        """CREATE TABLE daily_coverage (
            day TEXT PRIMARY KEY,
            known INTEGER NOT NULL,
            deck INTEGER NOT NULL,
            new INTEGER NOT NULL
        ) WITHOUT ROWID""",
    ),
    (  # version 4: each day's listening, by source category
        """CREATE TABLE daily_listening (
            day TEXT NOT NULL,
            category TEXT NOT NULL,
            seconds REAL NOT NULL,
            PRIMARY KEY (day, category)
        ) WITHOUT ROWID""",
    ),
    (  # version 5: first heard; daily counts kept once handed over (0041)
        "ALTER TABLE exposures ADD COLUMN first_heard TEXT",
        """CREATE TABLE handed_over_days (
            day TEXT PRIMARY KEY
        ) WITHOUT ROWID""",
    ),
    (  # version 6: the learning load's words
        """CREATE TABLE load_words (
            entry_id TEXT PRIMARY KEY,
            standing TEXT NOT NULL,
            stage INTEGER NOT NULL,
            meetings INTEGER NOT NULL,
            by_hand INTEGER NOT NULL,
            place INTEGER,
            entered_at TEXT NOT NULL,
            last_met TEXT,
            graduated_at TEXT
        ) WITHOUT ROWID""",
    ),
    (  # version 7: a CSV's exports apart from a deck file's
        """CREATE TABLE anki_csv_exports (
            entry_id TEXT PRIMARY KEY,
            exported_at TEXT NOT NULL
        ) WITHOUT ROWID""",
        (
            "INSERT INTO anki_csv_exports (entry_id, exported_at) "
            "SELECT entry_id, exported_at FROM anki_exports"
        ),
    ),
    (  # version 8: lookups kept, with counts and the last time
        """CREATE TABLE lookups (
            entry_id TEXT PRIMARY KEY,
            pinned INTEGER NOT NULL,
            hovered INTEGER NOT NULL,
            last_at TEXT NOT NULL,
            pinned_since_known INTEGER NOT NULL
        ) WITHOUT ROWID""",
        (
            "INSERT INTO lookups "
            "(entry_id, pinned, hovered, last_at, pinned_since_known) "
            "SELECT entry_id, 1, 0, at, 0 FROM statuses"
            " WHERE source = 'estimated' AND status = 'new'"
        ),
    ),
    (  # version 9: saved sentences (decision 0216)
        """CREATE TABLE saved_sentences (
            id TEXT PRIMARY KEY,
            original TEXT NOT NULL,
            translation TEXT NOT NULL,
            parts TEXT NOT NULL,
            translation_language TEXT NOT NULL,
            category_id TEXT NOT NULL REFERENCES categories (id) ON DELETE CASCADE,
            saved_at TEXT NOT NULL
        ) WITHOUT ROWID""",
    ),
    (  # version 10: our curriculum, the histories, word sets
        """CREATE TABLE curriculum_words (
            entry_id TEXT PRIMARY KEY,
            standing TEXT NOT NULL,
            came TEXT NOT NULL,
            entered_at TEXT NOT NULL,
            days_met INTEGER NOT NULL,
            last_day TEXT,
            sittings INTEGER NOT NULL,
            retired_at TEXT
        ) WITHOUT ROWID""",
        """CREATE TABLE status_history (
            id INTEGER PRIMARY KEY,
            entry_id TEXT NOT NULL,
            before TEXT NOT NULL,
            after TEXT NOT NULL,
            source TEXT NOT NULL,
            at TEXT NOT NULL
        )""",
        """CREATE TABLE line_history (
            id INTEGER PRIMARY KEY,
            scheme TEXT,
            midpoint REAL,
            source TEXT NOT NULL,
            at TEXT NOT NULL
        )""",
        """CREATE TABLE set_words (
            name TEXT NOT NULL,
            entry_id TEXT NOT NULL,
            sources TEXT NOT NULL,
            added_at TEXT NOT NULL,
            PRIMARY KEY (name, entry_id)
        ) WITHOUT ROWID""",
    ),
    (  # version 11: the days a word was heard on
        "ALTER TABLE exposures ADD COLUMN days_heard INTEGER NOT NULL DEFAULT 0",
        "ALTER TABLE exposures ADD COLUMN last_heard TEXT",
        (
            "UPDATE exposures SET"
            " days_heard = MAX(heard > 0, (SELECT COUNT(*) FROM daily_exposures d"
            " WHERE d.entry_id = exposures.entry_id AND d.count > 0)),"
            " last_heard = (SELECT MAX(day) FROM daily_exposures d"
            " WHERE d.entry_id = exposures.entry_id AND d.count > 0)"
        ),
        "UPDATE exposures SET last_heard = first_heard WHERE last_heard IS NULL",
    ),
    (  # version 12: the learner's own note on a saved word
        "ALTER TABLE saved_words ADD COLUMN note TEXT NOT NULL DEFAULT ''",
        "ALTER TABLE saved_words ADD COLUMN note_edited_at TEXT",
    ),
    (  # version 13: a saved sentence's durable History line
        (
            "CREATE TABLE saved_sentence_lines (sentence_id TEXT PRIMARY KEY, "
            "session_id TEXT NOT NULL, line_number INTEGER NOT NULL)"
        ),
    ),
    (  # version 14: find a saved occurrence from a caption bookmark
        (
            "CREATE INDEX saved_sentence_location ON saved_sentence_lines "
            "(session_id, line_number)"
        ),
    ),
    (  # version 15: a saved sentence's spoken language
        "ALTER TABLE saved_sentences ADD COLUMN spoken_language TEXT NOT NULL DEFAULT ''",
    ),
    (  # version 16: save-strip span, clip bounds and edited text
        """CREATE TABLE saved_sentence_spans (
            sentence_id TEXT PRIMARY KEY,
            start_line_id TEXT,
            start_word_index INTEGER,
            end_line_id TEXT,
            end_word_index INTEGER,
            clip_start_ms INTEGER,
            clip_end_ms INTEGER,
            edited_text TEXT
        ) WITHOUT ROWID""",
    ),
)
VERSION = len(_MIGRATIONS)
_TABLES = tuple(
    frozenset(re.findall(r"CREATE TABLE (\w+)", " ".join(migration)))
    for migration in _MIGRATIONS
)
"""The tables each version adds."""
_COLUMNS = tuple(
    frozenset(re.findall(r"ALTER TABLE (\w+) ADD COLUMN (\w+)", " ".join(migration)))
    for migration in _MIGRATIONS
)
"""The columns each version adds to a table it didn't create, as (table,
column): version 5's `exposures.first_heard`."""
_MIGRATION_DIGEST_COLUMNS: tuple[Mapping[str, Sequence[str]], ...] = (
    {},  # versions 1-6 only create tables or add an unfilled column
    {},
    {},
    {},
    {},
    {},
    {"anki_exports": ("entry_id", "exported_at")},
    {"statuses": ("entry_id", "status", "source", "at")},
    {},
    {},
    {
        "daily_exposures": ("day", "entry_id", "count"),
        "exposures": ("entry_id", "heard", "first_heard"),
    },
    {},
    {},
    {},
    {},
    {},
)
"""Old columns each migration reads or rewrites, declared beside the ladder.

The before/after SQL digest protects those inputs once per rung. Columns a
rung neither reads nor writes cannot be changed by its checked-in SQL; keeping
them out makes the check proportional to that rung's work rather than to the
learner's whole store. Newly created columns are proved by the recorded rung.
"""
_DAMAGED = frozenset({"SQLITE_NOTADB", "SQLITE_CORRUPT"})
"""SQLite's answers for a file that isn't a database, or is damaged."""
KEEP_SET_ASIDE = 3
"""Files set aside kept per learning store, the newest: an older one goes
when a newer is set aside, so a file damaged at every start can't fill the
disk."""
_ANKI_TABLES = {"deck": "anki_exports", "csv": "anki_csv_exports"}
"""Where each kind of Anki file's exports are kept (`StoredAnkiExport.kind`)."""
UNREADABLE_AT_MOST = 2
UNREADABLE_SHARE = 0.05
"""Rows of a table that can't be read, left out at the start: up to
`UNREADABLE_AT_MOST`, or up to `UNREADABLE_SHARE` of the table's rows if
that's more. Beyond it the store is refused (`too_many_unreadable`)."""

log = logging.getLogger(__name__)


class LearningStoreFormatError(Exception):
    """The file was written by a newer version of the app: refused, and
    left as it is (RELEASING.md)."""


class LearningStoreMigrationError(Exception):
    """A migration changed data it was not meant to change: refused whole."""


class LearningStoreDamagedError(Exception):
    """The file can't be read as a learning store - `problem` says why."""

    def __init__(self, problem: LearningDataProblem) -> None:
        super().__init__(problem.value)
        self.problem = problem


class LearningStoreUnreadableError(Exception):
    """More of a table's rows can't be read than a few garbled ones explain
    (`too_many_unreadable`): refused, nothing written, and left as it is. Says how
    many, never what they hold."""

    def __init__(self, table: str, unreadable: int, rows: int) -> None:
        super().__init__(f"{unreadable} of {rows} rows in {table} can't be read")
        self.table = table
        self.unreadable = unreadable
        self.rows = rows


_CREATE_TABLE_RE = re.compile(
    r"CREATE TABLE (\w+)\s*\((.*)\)(\s+WITHOUT ROWID)?$", re.DOTALL
)
_ADD_COLUMN_RE = re.compile(r"ALTER TABLE (\w+) ADD COLUMN (.+)$")


def _build_latest_schema(migrations: tuple[tuple[str, ...], ...]) -> tuple[str, ...]:
    """Derive fresh-database DDL by folding migrations into their base tables."""
    statements: list[str] = []
    tables: dict[str, int] = {}
    for migration in migrations:
        for statement in migration:
            text = statement.strip()
            if match := _CREATE_TABLE_RE.match(text):
                tables[match.group(1)] = len(statements)
                statements.append(statement)
            elif match := _ADD_COLUMN_RE.match(text):
                idx = tables[match.group(1)]
                body = _CREATE_TABLE_RE.match(statements[idx].strip())
                assert body is not None
                name, cols, suffix = body.groups()
                statements[idx] = (
                    f"CREATE TABLE {name} ({cols}, {match.group(2)}){suffix or ''}"
                )
            elif text.upper().startswith("CREATE "):
                statements.append(statement)
    return tuple(statements)


_LATEST_SCHEMA: tuple[str, ...] = _build_latest_schema(_MIGRATIONS)


def _migration_digest(
    db: sqlite3.Connection, columns_by_table: Mapping[str, Sequence[str]]
) -> str:
    """SHA-256 of old columns, with all row serialization done by SQL.

    Each table returns one aggregate rather than rows to Python. `quote`
    preserves SQLite storage classes (including NULL and blobs); primary-key
    ordering avoids a query-plan sort.
    """
    digest = hashlib.sha256()
    for table, columns in sorted(columns_by_table.items()):
        quoted = [f'quote("{column}")' for column in columns]
        row = " || char(30) || ".join(quoted)
        table_info = db.execute(f'PRAGMA table_info("{table}")').fetchall()
        primary_key = [
            f'"{item[1]}"'
            for item in sorted(table_info, key=lambda item: item[5])
            if item[5]
        ]
        # Every learning table has an explicit primary key. Keeping the
        # fallback makes the helper safe for a malformed/planted migration.
        order = ", ".join(primary_key or quoted)
        (serialized,) = db.execute(
            f"SELECT group_concat(row_value, char(31)) FROM "
            f'(SELECT {row} AS row_value FROM "{table}" ORDER BY {order})'
        ).fetchone()
        digest.update(table.encode())
        digest.update(b"\0")
        digest.update((serialized or "").encode())
        digest.update(b"\0")
    return digest.hexdigest()
