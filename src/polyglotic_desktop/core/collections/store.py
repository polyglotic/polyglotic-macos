"""Port protocol for local Collections persistence."""

from __future__ import annotations

from typing import Protocol

from polyglotic_desktop.core.collections.models import (
    Collection,
    CollectionItem,
    CollectionKind,
)


class CollectionStore(Protocol):
    """CRUD and membership queries for profile-local Collections."""

    def create_collection(
        self,
        name: str,
        *,
        collection_id: str | None = None,
        now: str | None = None,
    ) -> Collection: ...

    def rename_collection(
        self, collection_id: str, name: str, *, now: str | None = None
    ) -> Collection | None: ...

    def delete_collection(self, collection_id: str) -> bool: ...

    def list_collections(self) -> tuple[Collection, ...]: ...

    def add_item(
        self,
        collection_id: str,
        kind: CollectionKind,
        language: str,
        item_id: str,
        *,
        now: str | None = None,
    ) -> CollectionItem | None: ...

    def remove_item_from_collection(
        self,
        collection_id: str,
        kind: CollectionKind,
        language: str,
        item_id: str,
    ) -> bool: ...

    def remove_item(self, kind: CollectionKind, language: str, item_id: str) -> int: ...

    def collections_for_item(
        self, kind: CollectionKind, language: str, item_id: str
    ) -> tuple[str, ...]: ...

    def items_in_collection(
        self,
        collection_id: str,
        *,
        kind: CollectionKind | None = None,
        language: str | None = None,
    ) -> tuple[CollectionItem, ...]: ...

    def has_transcript(
        self, session_id: str, *, language: str | None = None
    ) -> bool: ...

    def pinned_session_ids(self) -> frozenset[str]: ...

    def quick_save_default(self) -> str | None: ...

    def set_quick_save_default(self, collection_id: str | None) -> None: ...
