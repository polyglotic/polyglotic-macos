"""Pure-Python view-model tests for Collections smart cards and breakdowns."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

from polyglotic_desktop.core.collections import (
    Collection,
    CollectionItem,
    CollectionKind,
)
from polyglotic_desktop.ui_next.views import collections as collections_view


def _item(
    collection_id: str, kind: CollectionKind, language: str, item_id: str
) -> CollectionItem:
    return CollectionItem(
        collection_id, kind, language, item_id, "2026-12-22T00:00:00Z"
    )


def test_single_language_hides_duplicate_language_smart_collection() -> None:
    col = Collection("c1", "Core", "t1", "t1")
    ja_items = (
        _item("c1", CollectionKind.WORD, "ja", "w1"),
        _item("c1", CollectionKind.SENTENCE, "ja", "s1"),
        _item("c1", CollectionKind.TRANSCRIPT, "ja", "sess-1"),
    )
    summaries = collections_view.build_collection_summaries(
        (col,),
        {"c1": ja_items},
        all_saved_items=ja_items,
        quick_save_default="c1",
    )
    assert [s.kind for s in summaries] == ["all_saved", "custom"]
    all_saved, custom = summaries
    assert all_saved.id == collections_view.ALL_SAVED_ID
    assert (all_saved.words, all_saved.sentences, all_saved.transcripts) == (1, 1, 1)
    assert all_saved.total == 3
    assert custom.is_quick_save_default is True
    assert custom.total == 3


def test_multiple_languages_show_smart_cards_and_detail_breakdown() -> None:
    c1 = Collection("c1", "Mixed", "t1", "t1")
    c2 = Collection("c2", "Empty", "t2", "t2")
    mixed = (
        _item("c1", CollectionKind.WORD, "ja", "w1"),
        _item("c1", CollectionKind.WORD, "ja", "w2"),
        _item("c1", CollectionKind.SENTENCE, "ko", "s1"),
        _item("c1", CollectionKind.TRANSCRIPT, "ko", "sess-1"),
    )
    summaries = collections_view.build_collection_summaries(
        (c1, c2),
        {"c1": mixed},
        all_saved_items=mixed,
        language_labels={"ja": "Japanese", "ko": "Korean"},
    )
    assert [s.kind for s in summaries] == [
        "all_saved",
        "language",
        "language",
        "custom",
        "custom",
    ]
    _, ja, ko, custom_mixed, custom_empty = summaries
    assert ja.name == "Japanese" and ja.language == "ja"
    assert (ja.words, ja.sentences, ja.transcripts) == (2, 0, 0)
    assert ko.name == "Korean" and ko.language == "ko"
    assert (ko.words, ko.sentences, ko.transcripts) == (0, 1, 1)
    assert [(lc.language, lc.total) for lc in custom_mixed.languages] == [
        ("ja", 2),
        ("ko", 2),
    ]
    assert custom_empty.total == 0


def test_blank_language_codes_never_create_smart_tile_or_chip() -> None:
    col = Collection("c1", "Mixed", "t1", "t1")
    items = (
        _item("c1", CollectionKind.WORD, "zh", "w1"),
        _item("c1", CollectionKind.TRANSCRIPT, "", "sess-blank"),
        _item("c1", CollectionKind.TRANSCRIPT, "   ", "sess-ws"),
    )
    summaries = collections_view.build_collection_summaries(
        (col,),
        {"c1": items},
        all_saved_items=items,
        language_labels={"zh": "Chinese"},
    )
    assert [s.id for s in summaries] == [collections_view.ALL_SAVED_ID, "c1"]
    all_saved, custom = summaries
    # Blank-language records still count toward totals, never as a nameless tile.
    assert (all_saved.words, all_saved.sentences, all_saved.transcripts) == (1, 0, 2)
    assert [lc.language for lc in all_saved.languages] == ["zh"]
    assert [lc.language for lc in custom.languages] == ["zh"]


def test_blank_language_excluded_even_when_multiple_real_languages_exist() -> None:
    items = (
        _item("all", CollectionKind.WORD, "zh", "w1"),
        _item("all", CollectionKind.WORD, "en", "w2"),
        _item("all", CollectionKind.TRANSCRIPT, "", "sess-blank"),
    )
    summaries = collections_view.build_collection_summaries(
        (),
        {},
        all_saved_items=items,
        language_labels={"zh": "Chinese", "en": "English"},
    )
    assert [s.id for s in summaries] == [
        collections_view.ALL_SAVED_ID,
        "smart:lang:en",
        "smart:lang:zh",
    ]


def test_filter_collection_summaries_matches_name_and_language_label() -> None:
    c1 = Collection("c1", "Travel Phrases", "t1", "t1")
    c2 = Collection("c2", "News Podcast", "t2", "t2")
    summaries = collections_view.build_collection_summaries(
        (c1, c2),
        {
            "c1": (_item("c1", CollectionKind.WORD, "ja", "w1"),),
            "c2": (_item("c2", CollectionKind.WORD, "ko", "w2"),),
        },
        all_saved_items=(
            _item("c1", CollectionKind.WORD, "ja", "w1"),
            _item("c2", CollectionKind.WORD, "ko", "w2"),
        ),
        language_labels={"ja": "Japanese", "ko": "Korean"},
    )
    assert [
        s.id for s in collections_view.filter_collection_summaries(summaries, "travel")
    ] == ["c1"]
    assert [
        s.id
        for s in collections_view.filter_collection_summaries(
            summaries, "korean", language_labels={"ja": "Japanese", "ko": "Korean"}
        )
    ] == ["smart:lang:ko", "c2"]
    assert len(collections_view.filter_collection_summaries(summaries, "  ")) == len(
        summaries
    )


def test_collections_view_and_core_import_no_qt() -> None:
    check = (
        "import sys;"
        " import polyglotic_desktop.core.collections;"
        " import polyglotic_desktop.ui_next.views.collections;"
        " assert not any(n.startswith('PySide6') for n in sys.modules), 'Qt'"
    )
    done = subprocess.run(
        [sys.executable, "-B", "-c", check],
        capture_output=True,
        text=True,
        check=False,
        cwd=Path(collections_view.__file__).parents[3],
    )
    assert done.returncode == 0, done.stderr
