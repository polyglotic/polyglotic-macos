"""Inspect a private learning file after the last connection has closed."""

import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from pathlib import Path


@contextmanager
def read_closed_store(path: Path) -> Iterator[sqlite3.Connection]:
    # A normal reader recreates the WAL index just to check the result.
    # An immutable reader ignores journals, so require a clean close first.
    assert not Path(f"{path}-wal").exists()
    assert not Path(f"{path}-journal").exists()
    with closing(
        sqlite3.connect(f"{path.as_uri()}?mode=ro&immutable=1", uri=True)
    ) as db:
        yield db
