"""Fresh-DB latest-schema initialization must match replaying every migration."""

from __future__ import annotations

import sqlite3

from polyglotic_desktop.adapters.sqlite_common import Transaction
from polyglotic_desktop.adapters.sqlite_learning import (
    _MIGRATIONS,
    VERSION,
    SqliteLearningStore,
)


def _schema_fingerprint(db: sqlite3.Connection) -> dict[str, object]:
    (version,) = db.execute("PRAGMA user_version").fetchone()
    objects = [
        (kind, name, tbl_name, sql)
        for kind, name, tbl_name, sql in db.execute(
            "SELECT type, name, tbl_name, sql FROM sqlite_master "
            "WHERE name NOT LIKE 'sqlite_%' ORDER BY type, name"
        ).fetchall()
    ]
    tables = [name for kind, name, _, _ in objects if kind == "table"]
    columns = {
        table: db.execute(f"PRAGMA table_info({table})").fetchall() for table in tables
    }
    foreign_keys = {
        table: sorted(db.execute(f"PRAGMA foreign_key_list({table})").fetchall())
        for table in tables
    }
    indexes = {
        table: {
            row[1]: (
                row[2],  # unique
                row[3],  # origin
                row[4],  # partial
                db.execute(f"PRAGMA index_info({row[1]})").fetchall(),
            )
            for row in db.execute(f"PRAGMA index_list({table})").fetchall()
        }
        for table in tables
    }
    without_rowid = {
        name: "WITHOUT ROWID" in (sql or "").upper()
        for name, sql in db.execute(
            "SELECT name, sql FROM sqlite_master "
            "WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
        ).fetchall()
    }
    return {
        "user_version": version,
        "objects": objects,
        "columns": columns,
        "foreign_keys": foreign_keys,
        "indexes": indexes,
        "without_rowid": without_rowid,
    }


def test_fresh_learning_store_schema_matches_full_migration_replay() -> None:
    fresh = SqliteLearningStore(":memory:")
    migrated = sqlite3.connect(":memory:", isolation_level=None)
    try:
        migrated.execute("PRAGMA foreign_keys = ON")
        with Transaction(migrated):
            for migration in _MIGRATIONS:
                for statement in migration:
                    migrated.execute(statement)
            migrated.execute(f"PRAGMA user_version = {VERSION}")

        assert _schema_fingerprint(fresh._db) == _schema_fingerprint(migrated)
    finally:
        fresh.close()
        migrated.close()
