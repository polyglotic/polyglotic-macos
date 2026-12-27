"""Profile-local SQLite store for learner Collections (``collections.sqlite``)."""

from __future__ import annotations

import sqlite3
import uuid
from datetime import UTC, datetime
from pathlib import Path
from types import TracebackType
from typing import Self

from polyglotic_desktop.adapters.sqlite_common import is_memory_sqlite, open_sqlite
from polyglotic_desktop.core.collections.models import (
    Collection,
    CollectionItem,
    CollectionKind,
)

COLLECTIONS_FILENAME = "collections.sqlite"
_PREF_QUICK_SAVE = "quick_save_collection_id"

_SCHEMA = """
CREATE TABLE IF NOT EXISTS collections (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS collection_items (
    collection_id TEXT NOT NULL REFERENCES collections(id) ON DELETE CASCADE,
    kind TEXT NOT NULL CHECK (kind IN ('word', 'sentence', 'transcript')),
    language TEXT NOT NULL,
    item_id TEXT NOT NULL,
    added_at TEXT NOT NULL,
    PRIMARY KEY (collection_id, kind, language, item_id)
);
CREATE INDEX IF NOT EXISTS idx_collection_items_lookup
    ON collection_items (kind, language, item_id);
CREATE TABLE IF NOT EXISTS collection_prefs (
    key TEXT PRIMARY KEY,
    value TEXT
);
"""


def _utc_now() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def _clean_name(name: str) -> str:
    cleaned = name.strip()
    if not cleaned:
        raise ValueError("Collection name cannot be empty")
    return cleaned


class SqliteCollections:
    """Local SQLite implementation of :class:`CollectionStore`.

    Deleting a collection cascades only its membership rows and clears the
    quick-save preference when it pointed at that collection; underlying saved
    words, sentences, and History sessions are never modified.
    """

    def __init__(self, path: Path | str) -> None:
        self.path: Path | str = path
        memory = is_memory_sqlite(path)
        if not memory and isinstance(path, Path):
            path.parent.mkdir(parents=True, exist_ok=True)
        self._db = open_sqlite(path, connect=sqlite3.connect)
        try:
            if not memory:
                self._db.execute("PRAGMA journal_mode = WAL")
                self._db.execute("PRAGMA synchronous = NORMAL")
            self._db.execute("PRAGMA foreign_keys = ON")
            self._db.executescript(_SCHEMA)
            self._db.commit()
        except BaseException:
            self._db.close()
            raise

    def close(self) -> None:
        self._db.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.close()

    def create_collection(
        self,
        name: str,
        *,
        collection_id: str | None = None,
        now: str | None = None,
    ) -> Collection:
        cleaned = _clean_name(name)
        cid = collection_id or uuid.uuid4().hex
        stamp = now or _utc_now()
        with self._db:
            self._db.execute(
                "INSERT INTO collections (id, name, created_at, updated_at) "
                "VALUES (?, ?, ?, ?)",
                (cid, cleaned, stamp, stamp),
            )
        return Collection(id=cid, name=cleaned, created_at=stamp, updated_at=stamp)

    def rename_collection(
        self, collection_id: str, name: str, *, now: str | None = None
    ) -> Collection | None:
        cleaned, stamp = _clean_name(name), now or _utc_now()
        with self._db:
            cursor = self._db.execute(
                "UPDATE collections SET name = ?, updated_at = ? WHERE id = ?",
                (cleaned, stamp, collection_id),
            )
            if cursor.rowcount == 0:
                return None
            row = self._db.execute(
                "SELECT id, name, created_at, updated_at FROM collections WHERE id = ?",
                (collection_id,),
            ).fetchone()
        return Collection(*row) if row is not None else None

    def delete_collection(self, collection_id: str) -> bool:
        with self._db:
            cursor = self._db.execute(
                "DELETE FROM collections WHERE id = ?", (collection_id,)
            )
            if cursor.rowcount == 0:
                return False
            self._db.execute(
                "UPDATE collection_prefs SET value = NULL WHERE key = ? AND value = ?",
                (_PREF_QUICK_SAVE, collection_id),
            )
            return True

    def list_collections(self) -> tuple[Collection, ...]:
        rows = self._db.execute(
            "SELECT id, name, created_at, updated_at FROM collections "
            "ORDER BY created_at ASC, name ASC, id ASC"
        ).fetchall()
        return tuple(Collection(*row) for row in rows)

    def add_item(
        self,
        collection_id: str,
        kind: CollectionKind,
        language: str,
        item_id: str,
        *,
        now: str | None = None,
    ) -> CollectionItem | None:
        kind_value = CollectionKind(kind)
        stamp = now or _utc_now()
        with self._db:
            exists = self._db.execute(
                "SELECT 1 FROM collections WHERE id = ?", (collection_id,)
            ).fetchone()
            if exists is None:
                return None
            inserted = self._db.execute(
                "INSERT OR IGNORE INTO collection_items "
                "(collection_id, kind, language, item_id, added_at) "
                "VALUES (?, ?, ?, ?, ?)",
                (collection_id, kind_value.value, language, item_id, stamp),
            )
            if inserted.rowcount > 0:
                self._db.execute(
                    "UPDATE collections SET updated_at = ? WHERE id = ?",
                    (stamp, collection_id),
                )
            row = self._db.execute(
                "SELECT collection_id, kind, language, item_id, added_at "
                "FROM collection_items "
                "WHERE collection_id = ? AND kind = ? AND language = ? AND item_id = ?",
                (collection_id, kind_value.value, language, item_id),
            ).fetchone()
        return (
            CollectionItem(
                collection_id=row[0],
                kind=CollectionKind(row[1]),
                language=row[2],
                item_id=row[3],
                added_at=row[4],
            )
            if row is not None
            else None
        )

    def remove_item_from_collection(
        self,
        collection_id: str,
        kind: CollectionKind,
        language: str,
        item_id: str,
    ) -> bool:
        kind_value = CollectionKind(kind)
        with self._db:
            cursor = self._db.execute(
                "DELETE FROM collection_items "
                "WHERE collection_id = ? AND kind = ? AND language = ? AND item_id = ?",
                (collection_id, kind_value.value, language, item_id),
            )
            return cursor.rowcount > 0

    def remove_item(self, kind: CollectionKind, language: str, item_id: str) -> int:
        """Remove an item from every collection (orphan cleanup on delete)."""
        kind_value = CollectionKind(kind)
        with self._db:
            cursor = self._db.execute(
                "DELETE FROM collection_items "
                "WHERE kind = ? AND language = ? AND item_id = ?",
                (kind_value.value, language, item_id),
            )
            return cursor.rowcount

    def collections_for_item(
        self, kind: CollectionKind, language: str, item_id: str
    ) -> tuple[str, ...]:
        kind_value = CollectionKind(kind)
        rows = self._db.execute(
            "SELECT collection_id FROM collection_items "
            "WHERE kind = ? AND language = ? AND item_id = ? "
            "ORDER BY added_at ASC, collection_id ASC",
            (kind_value.value, language, item_id),
        ).fetchall()
        return tuple(str(row[0]) for row in rows)

    def items_in_collection(
        self,
        collection_id: str,
        *,
        kind: CollectionKind | None = None,
        language: str | None = None,
    ) -> tuple[CollectionItem, ...]:
        clauses = ["collection_id = ?"]
        params: list[str] = [collection_id]
        if kind is not None:
            clauses.append("kind = ?")
            params.append(CollectionKind(kind).value)
        if language is not None:
            clauses.append("language = ?")
            params.append(language)
        where = " AND ".join(clauses)
        rows = self._db.execute(
            f"SELECT collection_id, kind, language, item_id, added_at "
            f"FROM collection_items WHERE {where} "
            f"ORDER BY added_at ASC, kind ASC, language ASC, item_id ASC",
            params,
        ).fetchall()
        return tuple(
            CollectionItem(
                collection_id=row[0],
                kind=CollectionKind(row[1]),
                language=row[2],
                item_id=row[3],
                added_at=row[4],
            )
            for row in rows
        )

    def has_transcript(self, session_id: str, *, language: str | None = None) -> bool:
        if language is None:
            row = self._db.execute(
                "SELECT 1 FROM collection_items WHERE kind = ? AND item_id = ? LIMIT 1",
                (CollectionKind.TRANSCRIPT.value, session_id),
            ).fetchone()
        else:
            row = self._db.execute(
                "SELECT 1 FROM collection_items "
                "WHERE kind = ? AND language = ? AND item_id = ? LIMIT 1",
                (CollectionKind.TRANSCRIPT.value, language, session_id),
            ).fetchone()
        return row is not None

    def pinned_session_ids(self) -> frozenset[str]:
        rows = self._db.execute(
            "SELECT DISTINCT item_id FROM collection_items WHERE kind = ?",
            (CollectionKind.TRANSCRIPT.value,),
        ).fetchall()
        return frozenset(str(row[0]) for row in rows)

    def quick_save_default(self) -> str | None:
        row = self._db.execute(
            "SELECT value FROM collection_prefs WHERE key = ?", (_PREF_QUICK_SAVE,)
        ).fetchone()
        return str(row[0]) if row is not None and row[0] is not None else None

    def set_quick_save_default(self, collection_id: str | None) -> None:
        with self._db:
            if collection_id is not None:
                exists = self._db.execute(
                    "SELECT 1 FROM collections WHERE id = ?", (collection_id,)
                ).fetchone()
                if exists is None:
                    raise KeyError(f"Unknown collection: {collection_id}")
            self._db.execute(
                "INSERT INTO collection_prefs (key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (_PREF_QUICK_SAVE, collection_id),
            )
