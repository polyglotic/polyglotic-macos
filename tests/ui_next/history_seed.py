"""Create isolated History stores and persist seeds for file-backed tests."""

import sqlite3
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

from polyglotic_desktop.adapters.sqlite_history import SqliteHistory
from polyglotic_desktop.core.history import KeepFor, Retention


def history_archive(path: Path = Path(":memory:")) -> SqliteHistory:
    return SqliteHistory(
        path,
        rules=Retention(KeepFor.FOREVER),
        now=datetime(2026, 11, 29, tzinfo=UTC),
    )


def save_history(seed: SqliteHistory, path: Path) -> None:
    """Persist the in-memory seed in one write transaction on a fresh file.

    Tests use the normal archive writes to populate the seed, then open their
    own on-disk databases. Never replace a file already open in a running app.
    """
    assert not path.exists()
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path)) as destination:
        seed._db.backup(destination)
