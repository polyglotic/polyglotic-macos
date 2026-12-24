"""Private SQLite clips for UI tests that never reopen a recording profile."""

from contextlib import closing
from unittest.mock import Mock

import pytest
from tests.sqlite_files import MemoryDatabase

from polyglotic_desktop.platform import clip_store as clip_store_module
from polyglotic_desktop.platform.clip_store import ClipStore


@pytest.fixture(name="clip_store")
def memory_clips(
    monkeypatch: pytest.MonkeyPatch, memory_database: MemoryDatabase
) -> ClipStore:
    """Keep one database alive across ClipStore's per-operation connections."""
    # The keeper already exists. Route only this store to its database, including
    # connections opened by the clip worker, until the recorder has closed.
    path = Mock(spec_set=["exists"])
    path.exists.return_value = True

    monkeypatch.setattr(clip_store_module, "sqlite3", memory_database.sqlite_for(path))
    store = ClipStore(path)
    with closing(store._open()) as db:
        assert db.execute("PRAGMA database_list").fetchone()[2] == ""
        assert db.execute("SELECT id FROM recordings").fetchall() == []
    return store
