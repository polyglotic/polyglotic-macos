"""Pure-Python tests for Collections core, SQLite store, and History pinning."""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime
from pathlib import Path

import pytest

from polyglotic_desktop.adapters.sqlite_collections import (
    COLLECTIONS_FILENAME,
    SqliteCollections,
)
from polyglotic_desktop.adapters.sqlite_history import SessionHeader, SqliteHistory
from polyglotic_desktop.core.collections import (
    CollectionItem,
    CollectionKind,
    CollectionStore,
)
from polyglotic_desktop.core.history import KeepFor, Retention

NOW = datetime(2026, 12, 22, tzinfo=UTC)


def _header(session_id: str, *, keep: bool = False) -> SessionHeader:
    return SessionHeader(
        session_id,
        NOW.isoformat(),
        None,
        "video",
        "local-source",
        "ja,en",
        f"Session {session_id}",
        "",
        keep,
    )


def test_sqlite_collections_crud_and_validation(tmp_path: Path) -> None:
    db_path = tmp_path / COLLECTIONS_FILENAME
    with SqliteCollections(db_path) as store:
        store_port: CollectionStore = store
        assert store_port.list_collections() == ()

        with pytest.raises(ValueError, match="empty"):
            store.create_collection("   ")

        created = store.create_collection(
            "  Travel  ", collection_id="col-1", now="2026-12-22T00:00:00Z"
        )
        assert created.name == "Travel"
        assert store.list_collections() == (created,)

        # WAL mode, NORMAL synchronous, & foreign keys are enabled.
        mode = store._db.execute("PRAGMA journal_mode").fetchone()
        sync = store._db.execute("PRAGMA synchronous").fetchone()
        fk = store._db.execute("PRAGMA foreign_keys").fetchone()[0]
        assert mode == ("wal",)
        assert sync == (1,)
        assert fk == 1

        renamed = store.rename_collection(
            "col-1", "  Japan Trip ", now="2026-12-22T00:01:00Z"
        )
        assert renamed is not None
        assert renamed.name == "Japan Trip"
        assert renamed.updated_at == "2026-12-22T00:01:00Z"
        assert store.rename_collection("missing", "Other") is None


def test_items_idempotent_lookup_orphan_cleanup_and_cascade_delete(
    tmp_path: Path,
) -> None:
    with SqliteCollections(tmp_path / COLLECTIONS_FILENAME) as store:
        c1 = store.create_collection("Core", collection_id="c1", now="t1")
        c2 = store.create_collection("Drama", collection_id="c2", now="t2")

        assert store.add_item("missing", CollectionKind.WORD, "ja", "w1") is None

        first = store.add_item(c1.id, CollectionKind.WORD, "ja", "w1", now="t3")
        dup = store.add_item(c1.id, CollectionKind.WORD, "ja", "w1", now="t4")
        assert first is not None and dup == first
        assert len(store.items_in_collection(c1.id)) == 1

        store.add_item(c2.id, CollectionKind.WORD, "ja", "w1", now="t5")
        store.add_item(c1.id, CollectionKind.SENTENCE, "ja", "s1", now="t6")
        store.add_item(c1.id, CollectionKind.TRANSCRIPT, "ja", "sess-1", now="t7")
        store.add_item(c2.id, CollectionKind.TRANSCRIPT, "ko", "sess-2", now="t8")

        assert store.collections_for_item(CollectionKind.WORD, "ja", "w1") == (
            "c1",
            "c2",
        )
        assert len(store.items_in_collection(c1.id, kind=CollectionKind.WORD)) == 1
        assert len(store.items_in_collection(c1.id, language="ja")) == 3
        assert store.has_transcript("sess-1")
        assert store.has_transcript("sess-1", language="ja")
        assert not store.has_transcript("sess-1", language="ko")
        assert store.pinned_session_ids() == frozenset({"sess-1", "sess-2"})

        assert store.remove_item_from_collection(
            c1.id, CollectionKind.SENTENCE, "ja", "s1"
        )
        assert not store.remove_item_from_collection(
            c1.id, CollectionKind.SENTENCE, "ja", "s1"
        )

        # Orphan cleanup removes the item across every collection.
        assert store.remove_item(CollectionKind.WORD, "ja", "w1") == 2
        assert store.collections_for_item(CollectionKind.WORD, "ja", "w1") == ()

        # Deleting a collection cascades only its memberships and keeps other collections.
        assert store.delete_collection(c1.id)
        assert not store.delete_collection(c1.id)
        assert store.pinned_session_ids() == frozenset({"sess-2"})
        assert isinstance(
            store.items_in_collection(c2.id)[0],
            CollectionItem,
        )


def test_quick_save_default_resets_when_collection_is_deleted(tmp_path: Path) -> None:
    with SqliteCollections(tmp_path / COLLECTIONS_FILENAME) as store:
        assert store.quick_save_default() is None
        with pytest.raises(KeyError):
            store.set_quick_save_default("does-not-exist")

        c1 = store.create_collection("Inbox", collection_id="inbox")
        store.set_quick_save_default(c1.id)
        assert store.quick_save_default() == c1.id

        assert store.delete_collection(c1.id)
        assert store.quick_save_default() is None

        c2 = store.create_collection("Saved", collection_id="saved")
        store.set_quick_save_default(c2.id)
        store.set_quick_save_default(None)
        assert store.quick_save_default() is None


def test_delete_unkept_sessions_skips_collection_pinned_sessions(
    tmp_path: Path,
) -> None:
    with SqliteCollections(tmp_path / COLLECTIONS_FILENAME) as store:
        col = store.create_collection("Favorites", collection_id="fav")
        store.add_item(col.id, CollectionKind.TRANSCRIPT, "ja", "pinned-unkept")
        pinned = store.pinned_session_ids()

    archive = SqliteHistory(tmp_path / "history.db", rules=Retention(KeepFor.FOREVER))
    try:
        archive.add_session(_header("pinned-unkept", keep=False))
        archive.add_session(_header("plain-unkept", keep=False))
        archive.add_session(_header("explicit-kept", keep=True))

        deleted = archive.delete_unkept_sessions(pinned=pinned)
        assert deleted == ("plain-unkept",)
        assert archive.pending_audio_deletions() == ("plain-unkept",)
        assert {row.id for row in archive.list_sessions()} == {
            "pinned-unkept",
            "explicit-kept",
        }
    finally:
        archive.close()

    # Check lookup index exists on disk without leaking connections.
    raw = sqlite3.connect(tmp_path / COLLECTIONS_FILENAME)
    try:
        names = {
            row[0]
            for row in raw.execute(
                "SELECT name FROM sqlite_master WHERE type='index'"
            ).fetchall()
        }
        assert "idx_collection_items_lookup" in names
    finally:
        raw.close()
