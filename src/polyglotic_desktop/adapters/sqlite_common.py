"""Small SQLite utilities shared by the learning and history adapters."""

from __future__ import annotations

import contextlib
import sqlite3
from collections.abc import Callable, Collection, Iterable, Iterator
from contextlib import contextmanager
from pathlib import Path
from types import TracebackType
from typing import Any
from urllib.parse import unquote


def is_sqlite_uri(target: Path | str) -> bool:
    """Return True when `target` is a SQLite `file:` URI string."""
    return isinstance(target, str) and target.startswith("file:")


def _uri_params(target: str) -> dict[str, str]:
    _, sep, tail = target.partition("?")
    if not sep:
        return {}
    # SQLite applies duplicate URI query parameters last-value-wins and
    # percent-decodes keys/values without treating '+' as a space.
    params: dict[str, str] = {}
    for part in tail.split("#", 1)[0].split("&"):
        if "=" in part:
            key, value = part.split("=", 1)
            params[unquote(key)] = unquote(value)
    return params


def is_memory_sqlite(target: Path | str) -> bool:
    """Return True when `target` addresses an in-memory SQLite database."""
    if str(target) == ":memory:":
        return True
    if not is_sqlite_uri(target):
        return False
    assert isinstance(target, str)
    # SQLite applies duplicate URI query parameters last-value-wins.
    params = _uri_params(target)
    return params.get("vfs") == "memdb" or params.get("mode") == "memory"


def open_sqlite(
    target: Path | str,
    *,
    connect: Callable[..., sqlite3.Connection] = sqlite3.connect,
    **kwargs: Any,
) -> sqlite3.Connection:
    """Open `target`, enabling URI parsing automatically for `file:` URIs."""
    if is_sqlite_uri(target):
        return connect(target, uri=True, **kwargs)
    return connect(target, **kwargs)


class Transaction:
    """BEGIN ... COMMIT, or ROLLBACK on error (for autocommit connections)."""

    def __init__(self, db: sqlite3.Connection) -> None:
        self._db = db

    def __enter__(self) -> None:
        self._db.execute("BEGIN")

    def __exit__(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        trace: TracebackType | None,
    ) -> None:
        self._db.execute("ROLLBACK" if kind else "COMMIT")


@contextmanager
def zero_busy_timeout(db: sqlite3.Connection) -> Iterator[None]:
    """Run with `busy_timeout = 0` so non-blocking work yields immediately."""
    (waited,) = db.execute("PRAGMA busy_timeout").fetchone()
    db.execute("PRAGMA busy_timeout = 0")
    try:
        yield
    finally:
        db.execute(f"PRAGMA busy_timeout = {int(waited)}")


def read_valid[Row](
    rows: Iterable[tuple[object, ...]],
    parse: Callable[[tuple[object, ...]], Row],
) -> tuple[list[Row], int]:
    """Parse rows, skipping entries that raise ValueError or TypeError."""
    kept: list[Row] = []
    unreadable = 0
    for row in rows:
        try:
            kept.append(parse(row))
        except (ValueError, TypeError):
            unreadable += 1
    return kept, unreadable


def try_truncate_wal(db: sqlite3.Connection) -> bool:
    """Attempt a non-blocking WAL truncate checkpoint; return True when complete."""
    with zero_busy_timeout(db):
        try:
            busy, frames, copied = db.execute(
                "PRAGMA wal_checkpoint(TRUNCATE)"
            ).fetchone()
        except sqlite3.OperationalError:
            return False
    return not bool(busy) and frames == copied


def close_no_checkpoint(db: sqlite3.Connection) -> None:
    """Close without checkpointing the WAL so an unreadable file stays as found."""
    with contextlib.suppress(sqlite3.Error):
        db.setconfig(sqlite3.SQLITE_DBCONFIG_NO_CKPT_ON_CLOSE, True)
    db.close()


def has_table(db: sqlite3.Connection, name: str) -> bool:
    """Return True when a table with `name` exists in `sqlite_master`."""
    return (
        db.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (name,)
        ).fetchone()
        is not None
    )


def existing_tables(db: sqlite3.Connection, names: Collection[str]) -> set[str]:
    """Return the subset of `names` that exist as tables in `sqlite_master`."""
    wanted = tuple(names)
    if not wanted:
        return set()
    placeholders = ", ".join("?" for _ in wanted)
    return {
        str(row[0])
        for row in db.execute(
            f"SELECT name FROM sqlite_master WHERE type = 'table' AND name IN ({placeholders})",
            wanted,
        ).fetchall()
    }
