"""Reusable UI components and Library views for learner Collections."""

from importlib import import_module
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from polyglotic_desktop.ui_next.collections.controller import CollectionsController
    from polyglotic_desktop.ui_next.collections.page import (
        CollectionDetailView,
        CollectionsOverview,
        CollectionsPage,
        TranscriptEntry,
    )
    from polyglotic_desktop.ui_next.collections.picker import (
        CollectionPickerRow,
        PromptCollectionName,
        build_collection_menu,
        create_collection_and_optionally_add,
    )
    from polyglotic_desktop.ui_next.collections.tiles import (
        CollectionTile,
        NewCollectionGhostTile,
        ResponsiveTileGrid,
    )

_EXPORTS = {
    "CollectionsController": "controller",
    "CollectionDetailView": "page",
    "CollectionsOverview": "page",
    "CollectionsPage": "page",
    "TranscriptEntry": "page",
    "CollectionPickerRow": "picker",
    "PromptCollectionName": "picker",
    "build_collection_menu": "picker",
    "create_collection_and_optionally_add": "picker",
    "CollectionTile": "tiles",
    "NewCollectionGhostTile": "tiles",
    "ResponsiveTileGrid": "tiles",
}

__all__ = [
    "CollectionDetailView",
    "CollectionPickerRow",
    "CollectionTile",
    "CollectionsController",
    "CollectionsOverview",
    "CollectionsPage",
    "NewCollectionGhostTile",
    "PromptCollectionName",
    "ResponsiveTileGrid",
    "TranscriptEntry",
    "build_collection_menu",
    "create_collection_and_optionally_add",
]


def __getattr__(name: str) -> object:
    module_name = _EXPORTS.get(name)
    if module_name is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    value = getattr(import_module(f"{__name__}.{module_name}"), name)
    globals()[name] = value
    return value
