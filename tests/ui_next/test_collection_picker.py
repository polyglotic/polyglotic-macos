"""Tests for reusable CollectionPicker, LookupCard split Save, and SaveStrip row."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from unittest.mock import patch

import pytest

from polyglotic_desktop.adapters.sqlite_collections import (
    COLLECTIONS_FILENAME,
    SqliteCollections,
)
from polyglotic_desktop.core.collections import CollectionKind


def test_sqlite_collections_closes_connection_on_init_failure(tmp_path: Path) -> None:
    closed = False

    class _FailingConn:
        def execute(self, sql: str) -> object:
            raise sqlite3.OperationalError("boom")

        def executescript(self, sql: str) -> object:
            raise AssertionError("should not reach executescript")

        def commit(self) -> None:
            raise AssertionError("should not reach commit")

        def close(self) -> None:
            nonlocal closed
            closed = True

    with (
        patch(
            "polyglotic_desktop.adapters.sqlite_collections.sqlite3.connect",
            return_value=_FailingConn(),
        ),
        pytest.raises(sqlite3.OperationalError, match="boom"),
    ):
        SqliteCollections(tmp_path / COLLECTIONS_FILENAME)
    assert closed is True


def test_collection_menu_multi_membership_inline_create_and_reset(
    qapp: object, tmp_path: Path
) -> None:
    from polyglotic_desktop.ui_next.collections.picker import build_collection_menu

    with SqliteCollections(tmp_path / COLLECTIONS_FILENAME) as store:
        c1 = store.create_collection("Business Mandarin", collection_id="biz")
        c2 = store.create_collection("Arcane S2", collection_id="arcane")
        store.add_item(c1.id, CollectionKind.WORD, "zh", "w1")
        store.set_quick_save_default(c1.id)

        changes = 0

        def bumped() -> None:
            nonlocal changes
            changes += 1

        menu = build_collection_menu(
            store,
            kind=CollectionKind.WORD,
            language="zh",
            item_id="w1",
            on_changed=bumped,
            prompt_name=lambda _parent: "Podcast Ep 4",
        )
        actions = {a.text(): a for a in menu.actions() if not a.isSeparator()}
        all_saved = actions["All Saved"]
        assert all_saved.isCheckable() and all_saved.isChecked()
        assert not all_saved.isEnabled()

        assert actions["Business Mandarin"].isChecked()
        assert not actions["Arcane S2"].isChecked()

        # Multi-membership toggle adds and removes cleanly.
        actions["Arcane S2"].setChecked(True)
        assert set(store.collections_for_item(CollectionKind.WORD, "zh", "w1")) == {
            c1.id,
            c2.id,
        }
        actions["Business Mandarin"].setChecked(False)
        assert store.collections_for_item(CollectionKind.WORD, "zh", "w1") == (c2.id,)

        # Inline create adds the new collection and attaches the item immediately.
        actions["+ New collection…"].trigger()
        created = [c for c in store.list_collections() if c.name == "Podcast Ep 4"]
        assert len(created) == 1
        assert created[0].id in store.collections_for_item(
            CollectionKind.WORD, "zh", "w1"
        )

        # 1-click Reset default clears quick_save_default to None.
        reset_action = actions["Reset default to All Saved"]
        assert reset_action.isEnabled()
        reset_action.trigger()
        assert store.quick_save_default() is None
        assert changes >= 4


def test_collection_picker_row_default_create_and_reset(
    qapp: object, tmp_path: Path
) -> None:
    from polyglotic_desktop.ui_next.collections.picker import CollectionPickerRow

    with SqliteCollections(tmp_path / COLLECTIONS_FILENAME) as store:
        row = CollectionPickerRow(
            store,
            language="ja",
            prompt_name=lambda _parent: "Anime",
        )
        assert row.selected_collection_id() is None
        assert not row.keep_default_checkbox.isEnabled()
        assert row.reset_default_button.isHidden()

        # Select "+ New collection…" to create inline.
        row.combo.setCurrentIndex(row.combo.count() - 1)
        anime_id = row.selected_collection_id()
        assert anime_id is not None
        assert row.keep_default_checkbox.isEnabled()

        # Persist quick-save default and attach a sentence.
        row.keep_default_checkbox.setChecked(True)
        assert row.keep_as_default()
        store.set_quick_save_default(anime_id)
        store.add_item(anime_id, CollectionKind.SENTENCE, "ja", "sent-42")
        row.refresh(select_id=anime_id)
        assert store.quick_save_default() == anime_id
        assert store.collections_for_item(CollectionKind.SENTENCE, "ja", "sent-42") == (
            anime_id,
        )
        assert not row.reset_default_button.isHidden()

        # 1-click reset clears default back to All Saved.
        row.reset_default_button.click()
        assert store.quick_save_default() is None
        assert row.selected_collection_id() is None
        assert row.reset_default_button.isHidden()


def test_save_strip_embeds_picker_and_persists_default(
    qapp: object, tmp_path: Path
) -> None:
    from polyglotic_desktop.ui_next.save_strip import SaveStripWidget
    from polyglotic_desktop.ui_next.views.save_strip import (
        SaveStripState,
        StripLine,
        StripWord,
    )

    state = SaveStripState(
        [
            StripLine(
                line_index=0,
                line_id="l1",
                line_key=1,
                caption_id="c1",
                source_id="src",
                speaker="Speaker",
                language="es",
                translation="hello world",
                translation_language="en",
                heard_original="hola mundo",
                original="hola mundo",
                words=(
                    StripWord(0, 0, 0, "l1", 1, "hola", 0, 4),
                    StripWord(1, 0, 1, "l1", 1, "mundo", 5, 10),
                ),
                session_id="sess-1",
                line_number=1,
            )
        ],
        0,
        1,
    )
    plain_strip = SaveStripWidget(state)
    assert plain_strip.collection_picker is None
    plain_strip.close_strip()

    with SqliteCollections(tmp_path / COLLECTIONS_FILENAME) as store:
        col = store.create_collection("Spanish Clips", collection_id="es-clips")
        strip = SaveStripWidget(state, collections=store)
        assert strip.collection_picker is not None
        strip.collection_picker.select_collection(col.id)
        strip.collection_picker.keep_default_checkbox.setChecked(True)

        apply_saved = strip.capture_collection_save(language="es")
        strip.confirm_save()
        assert store.quick_save_default() == col.id
        assert apply_saved is not None
        apply_saved("sent-99")
        assert store.collections_for_item(CollectionKind.SENTENCE, "es", "sent-99") == (
            col.id,
        )


def test_lookup_card_split_save_and_default_collection(
    qapp: object, tmp_path: Path
) -> None:
    from types import SimpleNamespace

    from polyglotic_desktop.ui_next.lookup_card import LookupCard, _Painted

    card_data = SimpleNamespace(
        saved=False,
        status=None,
        known=False,
        language="zh",
    )
    entry = SimpleNamespace(entry_id="entry-1")
    learner = SimpleNamespace(ready=False)

    with SqliteCollections(tmp_path / COLLECTIONS_FILENAME) as store:
        col = store.create_collection("Core ZH", collection_id="core-zh")
        store.set_quick_save_default(col.id)

        card_without = LookupCard(learner)
        painted_without = _Painted(320)
        card_without.card_layout.actions(
            painted_without,
            card_data,  # type: ignore[arg-type]
            has_collections=card_without.interaction.collections is not None,
        )
        assert "collections" not in [b.hit for b in painted_without.boxes if b.hit]

        card_with = LookupCard(learner, collections=store)
        painted_with = _Painted(320)
        card_with.card_layout.actions(
            painted_with,
            card_data,  # type: ignore[arg-type]
            has_collections=card_with.interaction.collections is not None,
        )
        assert "collections" in [b.hit for b in painted_with.boxes if b.hit]

        fake_model = SimpleNamespace(
            entry=lambda: entry,
            card=lambda: card_data,
        )
        card_with.model = fake_model  # type: ignore[assignment]
        card_with.interaction._model = fake_model  # type: ignore[assignment]
        card_with.interaction.add_to_default_collection()
        assert store.collections_for_item(CollectionKind.WORD, "zh", "entry-1") == (
            col.id,
        )
