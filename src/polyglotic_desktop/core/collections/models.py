"""Immutable data types for learner-curated Collections."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum


class CollectionKind(StrEnum):
    """Kinds of saved learner items that can belong to a collection."""

    WORD = "word"
    SENTENCE = "sentence"
    TRANSCRIPT = "transcript"


@dataclass(frozen=True, slots=True)
class Collection:
    """A learner-named collection persisted locally in the profile."""

    id: str
    name: str
    created_at: str
    updated_at: str


@dataclass(frozen=True, slots=True)
class CollectionItem:
    """Membership linking one saved item or session to a collection."""

    collection_id: str
    kind: CollectionKind
    language: str
    item_id: str
    added_at: str
