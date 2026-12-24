"""Tests for Library Collections Overview and Collection Detail UI."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtGui import QColor, QImage
from PySide6.QtWidgets import QApplication, QLabel, QMessageBox, QPushButton, QWidget
from tests.lexicon.sample import chinese_sample, english_sample
from tests.ui.fakes import tools_for

from polyglotic_desktop.adapters.sqlite_collections import SqliteCollections
from polyglotic_desktop.core.collections.models import (
    CollectionItem,
    CollectionKind,
)
from polyglotic_desktop.core.learning.lookups import LookupContext
from polyglotic_desktop.core.learning.sentences import SentencePart
from polyglotic_desktop.core.lexicon.chinese import ChineseDictionary
from polyglotic_desktop.core.lexicon.english import EnglishDictionary
from polyglotic_desktop.core.shared import Level
from polyglotic_desktop.ui_next.collections.page import (
    TAB_SENTENCES,
    TAB_TRANSCRIPTS,
    TAB_WORDS,
    CollectionsPage,
    TranscriptEntry,
)
from polyglotic_desktop.ui_next.kit import style
from polyglotic_desktop.ui_next.views.collections import ALL_SAVED_ID
from polyglotic_desktop.ui_next.words_page import (
    OUTER_DETAIL,
    OUTER_OVERVIEW,
    WordsPage,
)


def _make_store(tmp_path: Path) -> SqliteCollections:
    return SqliteCollections(tmp_path / "collections.sqlite")


def _all_saved(
    *,
    zh_words: int = 0,
    en_words: int = 0,
    zh_sentences: int = 0,
    transcripts: tuple[TranscriptEntry, ...] = (),
) -> tuple[CollectionItem, ...]:
    items: list[CollectionItem] = []
    for i in range(zh_words):
        items.append(
            CollectionItem(ALL_SAVED_ID, CollectionKind.WORD, "zh", f"zw{i}", "")
        )
    for i in range(en_words):
        items.append(
            CollectionItem(ALL_SAVED_ID, CollectionKind.WORD, "en", f"ew{i}", "")
        )
    for i in range(zh_sentences):
        items.append(
            CollectionItem(ALL_SAVED_ID, CollectionKind.SENTENCE, "zh", f"zs{i}", "")
        )
    for entry in transcripts:
        items.append(
            CollectionItem(
                ALL_SAVED_ID,
                CollectionKind.TRANSCRIPT,
                entry.language,
                entry.session_id,
                "",
            )
        )
    return tuple(items)


def _mean_luminance(image: QImage) -> float:
    scaled = image.convertToFormat(QImage.Format.Format_ARGB32)
    step_x = max(1, scaled.width() // 24)
    step_y = max(1, scaled.height() // 24)
    total = 0.0
    count = 0
    for y in range(0, scaled.height(), step_y):
        for x in range(0, scaled.width(), step_x):
            c = QColor(scaled.pixel(x, y))
            total += 0.2126 * c.red() + 0.7152 * c.green() + 0.0722 * c.blue()
            count += 1
    return total / max(1, count)


def test_overview_hides_language_smart_card_for_single_language_and_blank(
    qapp: QApplication, tmp_path: Path
) -> None:
    store = _make_store(tmp_path)
    try:
        page = CollectionsPage(
            store,
            all_saved_items_provider=lambda: (
                *_all_saved(zh_words=2, zh_sentences=1),
                CollectionItem(
                    ALL_SAVED_ID, CollectionKind.TRANSCRIPT, "", "blank", ""
                ),
            ),
            language_labels={"zh": "Mandarin"},
        )
        page.show()
        qapp.processEvents()
        try:
            assert list(page.overview.cards) == [ALL_SAVED_ID]
            assert page.overview.empty_hint.isVisible()
            assert page.overview.ghost_tile is not None
            assert page.overview.ghost_tile.isVisible()
            assert page.overview.cards[ALL_SAVED_ID].objectName() == "Card"
            assert page.overview.cards[ALL_SAVED_ID].property("wordsPanel") is True
            assert (
                page.overview.cards[ALL_SAVED_ID].counts.text()
            ) == "2 words · 1 sentences · 1 transcripts"
            assert page.overview.export_button.isVisible()
        finally:
            page.close()
    finally:
        store.close()


def test_overview_shows_per_language_smart_cards_and_quick_save_default(
    qapp: QApplication, tmp_path: Path
) -> None:
    store = _make_store(tmp_path)
    try:
        col = store.create_collection("Arcane S2")
        store.add_item(col.id, CollectionKind.WORD, "zh", "w1")
        store.add_item(col.id, CollectionKind.WORD, "en", "w2")
        store.add_item(col.id, CollectionKind.SENTENCE, "zh", "s1")
        store.add_item(col.id, CollectionKind.TRANSCRIPT, "zh", "t1")

        page = CollectionsPage(
            store,
            all_saved_items_provider=lambda: _all_saved(zh_words=2, en_words=1),
            transcripts_provider=lambda: (
                TranscriptEntry("t1", "zh", "Episode 1", pinned=True),
            ),
            language_labels={"zh": "Mandarin", "en": "English"},
        )
        page.show()
        qapp.processEvents()
        try:
            assert set(page.overview.cards) == {
                ALL_SAVED_ID,
                "smart:lang:zh",
                "smart:lang:en",
                col.id,
            }
            assert not page.overview.empty_hint.isVisible()
            assert page.overview.ghost_tile is not None
            assert page.overview.ghost_tile.isVisible()
            custom_card = page.overview.cards[col.id]
            assert custom_card.counts.text() == (
                "2 words · 1 sentences · 1 transcripts"
            )
            assert custom_card.menu_button is not None
            assert custom_card.default_badge is None

            # Search filters tiles live.
            page.overview.search.setText("arcane")
            qapp.processEvents()
            assert list(page.overview.cards) == [col.id]
            assert page.overview.ghost_tile is None
            page.overview.search.clear()
            qapp.processEvents()
            assert page.overview.ghost_tile is not None

            # Quick-save default action updates tile badge.
            page.set_quick_save_default(col.id, True)
            qapp.processEvents()
            assert page.overview.cards[col.id].default_badge is not None
            assert (
                "Quick-save default" in page.overview.cards[col.id].default_badge.text()
            )
            page.set_quick_save_default(col.id, False)
            qapp.processEvents()
            assert page.overview.cards[col.id].default_badge is None
        finally:
            page.close()
    finally:
        store.close()


def test_detail_tabs_language_filter_and_no_anki_export(
    qapp: QApplication, tmp_path: Path
) -> None:
    store = _make_store(tmp_path)
    try:
        col = store.create_collection("Business")
        store.add_item(col.id, CollectionKind.WORD, "zh", "w1")
        store.add_item(col.id, CollectionKind.WORD, "en", "w2")
        store.add_item(col.id, CollectionKind.SENTENCE, "zh", "s1")
        store.add_item(col.id, CollectionKind.TRANSCRIPT, "zh", "sess-1")

        opened_sessions: list[str] = []
        page = CollectionsPage(
            store,
            transcripts_provider=lambda: (
                TranscriptEntry("sess-1", "zh", "Standup Meeting", pinned=True),
            ),
            word_label_provider=lambda item: f"word:{item.item_id}",
            sentence_label_provider=lambda item: f"sent:{item.item_id}",
        )
        page.open_transcript_wanted.connect(opened_sessions.append)
        page.show()
        page.open_collection(col.id)
        qapp.processEvents()
        try:
            detail = page.detail
            assert detail.back_button.text() == "← Library"
            assert detail.title.text() == "Business"
            assert detail.tabs.tabText(TAB_SENTENCES) == "Sentences (1)"
            assert detail.tabs.tabText(TAB_WORDS) == "Words (2)"
            assert detail.tabs.tabText(TAB_TRANSCRIPTS) == "Transcripts (1)"
            assert set(detail.language_chips) == {"__all__", "zh", "en"}

            # No Anki export button on Collection Detail.
            buttons = [b.text() for b in detail.findChildren(QPushButton)]
            assert not any("Anki" in text for text in buttons)

            # Toggle quick-save default from Collection Detail.
            assert detail.default_toggle.isVisible()
            detail.default_toggle.click()
            qapp.processEvents()
            assert store.quick_save_default() == col.id
            assert detail.default_badge.isVisible()

            # Language chip filters every tab.
            detail.select_language("en")
            assert detail.tabs.tabText(TAB_SENTENCES) == "Sentences (0)"
            assert detail.tabs.tabText(TAB_WORDS) == "Words (1)"
            assert detail.tabs.tabText(TAB_TRANSCRIPTS) == "Transcripts (0)"

            detail.select_language(None)
            detail.tabs.setCurrentIndex(TAB_TRANSCRIPTS)
            qapp.processEvents()
            row = detail.transcript_list.find_row("sess-1")
            assert row >= 0
            detail.transcript_list.setCurrentRow(row)
            detail.transcript_list.itemClicked.emit(detail.transcript_list.item(row))
            assert opened_sessions == ["sess-1"]

            # Removing an item only removes membership.
            detail.tabs.setCurrentIndex(TAB_WORDS)
            qapp.processEvents()
            remove_btn = detail.findChild(QPushButton, "collections.item.remove.w2")
            assert remove_btn is not None
            remove_btn.click()
            qapp.processEvents()
            assert detail.tabs.tabText(TAB_WORDS) == "Words (1)"
            assert not detail.language_chips
        finally:
            page.close()
    finally:
        store.close()


def test_library_lands_on_overview_with_top_level_export_and_real_all_saved(
    qapp: QApplication, tmp_path: Path, monkeypatch
) -> None:
    store = _make_store(tmp_path)
    try:
        zh = tools_for(ChineseDictionary(chinese_sample()), "hsk-2025")
        zh.vocabulary.set_level(Level("hsk-2025", 0))
        word = zh.lookup("电脑")[0]
        zh.vocabulary.save(
            word.entry_id,
            word.headword,
            word.traditional,
            word.reading,
            "computer",
            LookupContext("我的电脑"),
        )
        zh.vocabulary.save_sentence(
            (SentencePart("我的电脑", "My computer", (), "Video"),),
            "My computer",
            "",
            "zh",
        )
        en = tools_for(EnglishDictionary(english_sample()), "en-frequency")
        en.vocabulary.set_level(Level("en-frequency", 0))

        col = store.create_collection("Old Name")
        store.add_item(col.id, CollectionKind.WORD, "zh", str(word.entry_id))

        library = WordsPage([zh, en], collection_store=store)
        library.resize(960, 720)
        library.show()
        qapp.processEvents()
        try:
            # Lands directly on Collections Overview with top-level Export to Anki…
            assert library._outer.currentIndex() == OUTER_OVERVIEW
            assert library.export_anki.isVisible()
            assert not library.tabs.isVisible()

            # Opening a custom collection shows Detail with no Anki export inside.
            library.collections.open_collection(col.id)
            qapp.processEvents()
            assert library._outer.currentIndex() == OUTER_DETAIL
            assert not library.export_anki.isVisible()
            assert library.collections.rename_collection(col.id, "Renamed Topic")
            assert library.collections_detail.title.text() == "Renamed Topic"
            assert not library.sentence_recall.isVisible()

            monkeypatch.setattr(
                QMessageBox,
                "question",
                lambda *args, **kwargs: QMessageBox.StandardButton.Yes,
            )
            library.collections._prompt_delete(col.id)
            qapp.processEvents()
            assert library._outer.currentIndex() == OUTER_OVERVIEW
            assert col.id not in library.collections_overview.cards
            # Underlying Library items remain untouched.
            assert len(zh.vocabulary.saved_words) == 1
            assert len(zh.vocabulary.sentences) == 1

            # Clicking All Saved opens real Sentences / Words / Transcripts tabs.
            library.collections.open_collection(ALL_SAVED_ID)
            qapp.processEvents()
            assert library._outer.currentIndex() == OUTER_DETAIL
            assert library.collections_detail.using_embedded_panes
            assert library.tabs.isVisible()
            assert library.tabs.tabText(TAB_SENTENCES) == "Sentences (1)"
            assert library.tabs.tabText(TAB_WORDS) == "Words (1)"
            assert library.tabs.tabText(TAB_TRANSCRIPTS) == "Transcripts (0)"
            assert library.sentence_recall.isVisible()
            assert not library.export_anki.isVisible()

            # Back button returns to Collections Overview with Export to Anki… visible.
            library.collections_detail.back_button.click()
            qapp.processEvents()
            assert library._outer.currentIndex() == OUTER_OVERVIEW
            assert library.export_anki.isVisible()

            # Calling select_tab(TAB_WORDS) from Overview syncs the detail stack too.
            library.select_tab(TAB_WORDS)
            qapp.processEvents()
            assert library._outer.currentIndex() == OUTER_DETAIL
            assert library.tabs.currentIndex() == TAB_WORDS
            assert library.collections_detail._stack.currentIndex() == TAB_WORDS
            assert library._words_pane.isVisible()
            assert not library._sentences_pane.isVisible()
        finally:
            library.close()
    finally:
        store.close()


def test_dark_theme_overview_and_detail_have_no_white_box(
    qapp: QApplication, tmp_path: Path
) -> None:
    store = _make_store(tmp_path)
    prev = style.current()
    dark = style.Theme()
    style.use(dark)
    try:
        col = store.create_collection("Evening Show")
        store.add_item(col.id, CollectionKind.TRANSCRIPT, "zh", "s1")
        page = CollectionsPage(
            store,
            all_saved_items_provider=lambda: _all_saved(
                zh_words=1,
                en_words=1,
                transcripts=(TranscriptEntry("s1", "zh", "Episode 1", pinned=True),),
            ),
            transcripts_provider=lambda: (
                TranscriptEntry("s1", "zh", "Episode 1", pinned=True),
            ),
            language_labels={"zh": "Mandarin", "en": "English"},
        )
        page.setStyleSheet(style.stylesheet(dark))
        page.resize(900, 680)
        page.show()
        qapp.processEvents()
        try:
            assert not page.viewport().autoFillBackground()
            body = page.widget()
            assert body is not None and not body.autoFillBackground()
            assert not page.overview.autoFillBackground()
            assert not page.detail.autoFillBackground()

            overview_lum = _mean_luminance(page.grab().toImage())
            assert overview_lum < 120.0, f"Overview looked too bright: {overview_lum}"

            page.open_collection(col.id)
            page.detail.tabs.setCurrentIndex(TAB_TRANSCRIPTS)
            qapp.processEvents()
            detail_lum = _mean_luminance(page.grab().toImage())
            assert detail_lum < 120.0, f"Detail looked too bright: {detail_lum}"
        finally:
            page.close()
    finally:
        style.use(prev)
        store.close()


def test_collections_page_works_without_store(qapp: QApplication) -> None:
    page = CollectionsPage(None)
    page.show()
    qapp.processEvents()
    try:
        assert list(page.overview.cards) == [ALL_SAVED_ID]
        assert page.overview.empty_hint.isVisible()
        assert page.overview.ghost_tile is not None
        assert page.create_collection("Ignored") is None
    finally:
        page.close()


def test_detail_dark_theme_contrast_and_styled_item_rows(
    qapp: QApplication, tmp_path: Path
) -> None:
    from PySide6.QtWidgets import QFrame

    from polyglotic_desktop.ui_next.views.contrast import contrast

    store = _make_store(tmp_path)
    prev = style.current()
    dark = style.Theme()
    style.use(dark)
    try:
        col = store.create_collection("Night Study")
        store.add_item(col.id, CollectionKind.WORD, "zh", "w1")
        store.add_item(col.id, CollectionKind.SENTENCE, "zh", "s1")
        store.add_item(col.id, CollectionKind.TRANSCRIPT, "zh", "t1")
        page = CollectionsPage(
            store,
            transcripts_provider=lambda: (
                TranscriptEntry("t1", "zh", "Episode 1", pinned=True, has_audio=True),
            ),
            word_label_provider=lambda item: f"word:{item.item_id}",
            sentence_label_provider=lambda item: f"sent:{item.item_id}",
        )
        page.setStyleSheet(style.stylesheet(dark))
        page.resize(900, 680)
        page.show()
        page.open_collection(col.id)
        qapp.processEvents()
        try:
            assert contrast(dark["TEXT"], dark["SURFACE"]) >= 4.5
            for tab_idx in (TAB_SENTENCES, TAB_WORDS, TAB_TRANSCRIPTS):
                page.detail.tabs.setCurrentIndex(tab_idx)
                qapp.processEvents()
                lum = _mean_luminance(page.grab().toImage())
                assert lum < 120.0, f"Tab {tab_idx} looked too bright: {lum}"

            page.detail.tabs.setCurrentIndex(TAB_WORDS)
            qapp.processEvents()
            word_row = page.detail.findChild(QFrame, "collections.item.word.w1")
            assert word_row is not None
            assert word_row.property("collectionRole") == "itemRow"
            remove_btn = page.detail.findChild(
                QPushButton, "collections.item.remove.w1"
            )
            assert remove_btn is not None
            assert remove_btn.property("kind") == "quiet"
            assert dark["TEXT"] in page.styleSheet()
            assert dark["SURFACE"] in page.styleSheet()
            assert page.detail._words_box.styleSheet() == ""
            assert not page.detail.transcript_list.viewport().autoFillBackground()
        finally:
            page.close()
    finally:
        style.use(prev)
        store.close()


def test_detail_no_tall_void_and_lazy_tabs_with_125_transcripts(
    qapp: QApplication, tmp_path: Path, monkeypatch
) -> None:
    store = _make_store(tmp_path)
    try:
        col = store.create_collection("Big Archive")
        for i in range(3):
            store.add_item(col.id, CollectionKind.WORD, "zh", f"w{i}")
        entries: list[TranscriptEntry] = []
        for i in range(125):
            sid = f"s{i:03d}"
            store.add_item(col.id, CollectionKind.TRANSCRIPT, "zh", sid)
            entries.append(
                TranscriptEntry(
                    sid,
                    "zh",
                    f"Session {i:03d}",
                    date_label=f"2026-12-{(i % 28) + 1:02d}",
                    started_at=f"2026-12-{(i % 28) + 1:02d}T12:00:00Z",
                    pinned=True,
                )
            )
        page = CollectionsPage(
            store,
            transcripts_provider=lambda: tuple(entries),
            word_label_provider=lambda item: f"word:{item.item_id}",
            sentence_label_provider=lambda item: f"sent:{item.item_id}",
        )
        page.resize(960, 720)
        page.show()
        page.open_collection(col.id)
        qapp.processEvents()
        try:
            detail = page.detail
            # Only the active tab (Sentences) was populated on open.
            assert detail.built_tabs == frozenset({TAB_SENTENCES})
            assert detail.transcript_list.count() == 0

            # Switching to Words builds Words only, never Transcripts, with no huge gap.
            detail.tabs.setCurrentIndex(TAB_WORDS)
            qapp.processEvents()
            assert detail.built_tabs == frozenset({TAB_SENTENCES, TAB_WORDS})
            assert detail.transcript_list.count() == 0
            words_stack_h = detail._stack.sizeHint().height()
            assert words_stack_h < 350, f"Words tab expanded too tall: {words_stack_h}"

            # Now visit Transcripts: bounded virtualized list height (never 7,000 px).
            detail.tabs.setCurrentIndex(TAB_TRANSCRIPTS)
            qapp.processEvents()
            assert detail.built_tabs == frozenset(
                {TAB_SENTENCES, TAB_WORDS, TAB_TRANSCRIPTS}
            )
            assert detail.transcript_list.count() == 125
            list_hint_h = detail.transcript_list.sizeHint().height()
            assert list_hint_h <= style.px(540), f"List blew up: {list_hint_h}"

            # Switching back to Words snaps stack height down and does not rebuild.
            fill_calls = 0
            orig_fill = detail._fill_simple_rows

            def counting_fill(*args, **kwargs):
                nonlocal fill_calls
                fill_calls += 1
                return orig_fill(*args, **kwargs)

            monkeypatch.setattr(detail, "_fill_simple_rows", counting_fill)
            detail.tabs.setCurrentIndex(TAB_WORDS)
            qapp.processEvents()
            assert fill_calls == 0
            assert detail._stack.sizeHint().height() < 350
        finally:
            page.close()
    finally:
        store.close()


def test_transcript_list_enter_opens_and_context_menu_offers_remove(
    qapp: QApplication, tmp_path: Path
) -> None:
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QKeyEvent

    store = _make_store(tmp_path)
    try:
        col = store.create_collection("Podcasts")
        store.add_item(col.id, CollectionKind.TRANSCRIPT, "zh", "ep-1")
        opened: list[str] = []
        page = CollectionsPage(
            store,
            transcripts_provider=lambda: (
                TranscriptEntry("ep-1", "zh", "Episode One", pinned=True),
            ),
        )
        page.open_transcript_wanted.connect(opened.append)
        page.show()
        page.open_collection(col.id)
        page.detail.tabs.setCurrentIndex(TAB_TRANSCRIPTS)
        qapp.processEvents()
        try:
            listing = page.detail.transcript_list
            row = listing.find_row("ep-1")
            assert row >= 0
            listing.setCurrentRow(row)
            key_event = QKeyEvent(
                QKeyEvent.Type.KeyPress,
                Qt.Key.Key_Return,
                Qt.KeyboardModifier.NoModifier,
            )
            listing.keyPressEvent(key_event)
            assert opened == ["ep-1"]

            menu = page.detail._build_transcript_menu("ep-1")
            assert menu is not None
            try:
                assert [a.text() for a in menu.actions() if a.text()] == [
                    "Open",
                    "Remove from collection",
                ]
            finally:
                menu.deleteLater()
        finally:
            page.close()
    finally:
        store.close()


def test_set_tiles_hides_replaced_tiles_without_orphan_windows(
    qapp: QApplication,
) -> None:
    import shiboken6

    from polyglotic_desktop.ui_next.collections.tiles import (
        CollectionTile,
        NewCollectionGhostTile,
        ResponsiveTileGrid,
    )
    from polyglotic_desktop.ui_next.views.collections import CollectionSummary

    grid = ResponsiveTileGrid()
    summary = CollectionSummary(
        id="smart:all-saved",
        name="All Saved",
        kind="all_saved",
        words=1,
        sentences=0,
        transcripts=0,
        languages=(),
        is_quick_save_default=False,
    )
    grid.set_tiles([CollectionTile(summary), NewCollectionGhostTile()])
    grid.resize(640, 240)
    grid.show()
    qapp.processEvents()
    try:
        replaced = list(grid._tiles)
        grid.hide()
        grid.set_tiles([CollectionTile(summary), NewCollectionGhostTile()])
        for widget in replaced:
            assert widget.parent() is grid
            assert not widget.isVisible()
        qapp.processEvents()
        grid.set_tiles([CollectionTile(summary), NewCollectionGhostTile()])
        orphans = [
            w
            for w in QApplication.topLevelWidgets()
            if w is not grid and w.isVisible() and not w.isHidden()
        ]
        assert orphans == []
        for widget in replaced:
            assert not shiboken6.isValid(widget) or (
                widget.parent() is grid and not widget.isVisible()
            )
    finally:
        grid.close()
        qapp.processEvents()


def test_collections_resolve_full_language_names_and_search_by_name(
    qapp: QApplication, tmp_path: Path
) -> None:
    from polyglotic_desktop.ui_next.collections.tiles import resolve_language_label

    assert resolve_language_label("es", {"zh": "Chinese"}) == "Spanish"
    assert resolve_language_label("pt", {"zh": "Chinese"}) == "Portuguese"
    assert resolve_language_label("th", {"zh": "Chinese"}) == "Thai"
    assert resolve_language_label("ja", {"zh": "Chinese"}) == "Japanese"
    assert resolve_language_label("yue", {"zh": "Chinese"}) == "Cantonese"
    assert resolve_language_label("zh", {"zh": "Mandarin"}) == "Mandarin"
    assert resolve_language_label("zz", {"zh": "Chinese"}) == "zz"

    store = SqliteCollections(tmp_path / "collections.sqlite")
    try:
        col = store.create_collection("Travel")
        store.add_item(col.id, CollectionKind.WORD, "es", "hola")
        store.add_item(col.id, CollectionKind.WORD, "yue", "mgoi")
        items = tuple(
            CollectionItem(ALL_SAVED_ID, CollectionKind.WORD, lang, word, "")
            for lang, word in (
                ("zh", "你好"),
                ("en", "hello"),
                ("es", "hola"),
                ("pt", "obrigado"),
                ("th", "สวัสดี"),
                ("ja", "こんにちは"),
                ("yue", "mgoi"),
            )
        )
        page = CollectionsPage(
            store,
            all_saved_items_provider=lambda: items,
            language_labels={"zh": "Chinese", "en": "English"},
        )
        page.show()
        qapp.processEvents()
        try:
            overview = page.overview
            assert overview.cards["smart:lang:es"].title_button.text() == "Spanish"
            assert overview.cards["smart:lang:pt"].title_button.text() == "Portuguese"
            assert overview.cards["smart:lang:th"].title_button.text() == "Thai"
            assert overview.cards["smart:lang:ja"].title_button.text() == "Japanese"
            assert overview.cards["smart:lang:yue"].title_button.text() == "Cantonese"
            assert overview.cards["smart:lang:zh"].title_button.text() == "Chinese"
            assert overview.cards["smart:lang:en"].title_button.text() == "English"

            custom_badges = [
                b.text()
                for b in overview.cards[col.id].findChildren(QLabel)
                if b.property("collectionBadge") == "lang"
            ]
            assert custom_badges == ["Spanish 1", "Cantonese 1"]

            overview.search.setText("spanish")
            qapp.processEvents()
            assert set(overview.cards) == {"smart:lang:es", col.id}
            overview.search.setText("es")
            qapp.processEvents()
            assert "smart:lang:es" in overview.cards and col.id in overview.cards
            overview.search.setText("")
            qapp.processEvents()

            page.open_collection(col.id)
            qapp.processEvents()
            detail = page.detail
            assert set(detail.language_chips) == {"__all__", "es", "yue"}
            assert detail.language_chips["es"].text() == "Spanish 1"
            assert detail.language_chips["yue"].text() == "Cantonese 1"
            detail.tabs.setCurrentIndex(TAB_WORDS)
            qapp.processEvents()
            es_badge = detail.findChild(QLabel, "collections.item.lang.hola")
            yue_badge = detail.findChild(QLabel, "collections.item.lang.mgoi")
            assert es_badge is not None and es_badge.text() == "Spanish"
            assert yue_badge is not None and yue_badge.text() == "Cantonese"
        finally:
            page.close()
    finally:
        store.close()


def test_overview_uses_single_unified_grid_and_history_slot(
    qapp: QApplication, tmp_path: Path
) -> None:
    store = SqliteCollections(tmp_path / "collections.sqlite")
    try:
        col = store.create_collection("Podcasts")
        page = CollectionsPage(
            store,
            all_saved_items_provider=lambda: (
                CollectionItem(ALL_SAVED_ID, CollectionKind.WORD, "zh", "你好", ""),
                CollectionItem(ALL_SAVED_ID, CollectionKind.WORD, "en", "hello", ""),
            ),
            language_labels={"zh": "Chinese", "en": "English"},
        )
        page.show()
        qapp.processEvents()
        try:
            overview = page.overview
            assert not hasattr(overview, "smart_heading")
            assert not hasattr(overview, "_smart_grid")
            assert not hasattr(overview, "_custom_grid")
            assert overview.custom_heading.isVisible()
            assert overview._grid.isVisible()
            assert overview.ghost_tile is not None
            assert list(overview.cards) == [
                "smart:all-saved",
                "smart:lang:en",
                "smart:lang:zh",
                col.id,
            ]
            assert overview._grid._tiles == [
                overview.cards["smart:all-saved"],
                overview.cards["smart:lang:en"],
                overview.cards["smart:lang:zh"],
                overview.cards[col.id],
                overview.ghost_tile,
            ]

            assert not overview.history_container.isVisible()
            stub = QWidget()
            overview.mount_history_widget(stub)
            overview.mount_history_widget(stub)
            assert overview.history_container.isVisible()
            assert overview.history_slot.count() == 1
            assert overview.history_slot.indexOf(stub) == 0
        finally:
            page.close()
    finally:
        store.close()


def test_detail_polish_wrapping_chips_tab_hover_and_flush_sentences(
    qapp: QApplication, tmp_path: Path
) -> None:
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QComboBox, QFrame
    from tests.learning.fakes import Clock, MemoryLearningStore

    from polyglotic_desktop.core.learning.vocabulary import Vocabulary
    from polyglotic_desktop.ui_next.saved_sentences import SavedSentences

    sheet = style.stylesheet(style.Theme())
    assert "QTabBar::tab:hover:!selected" in sheet
    assert "border-top-left-radius: 8px" in sheet
    assert '#Card[learningCard="true"]' in sheet
    assert 'QPushButton[collectionChip="true"]' in sheet
    assert r"QLabel#collections\.detail\.title" in sheet

    store = _make_store(tmp_path)
    try:
        col = store.create_collection("Polyglot Mix")
        for lang, count in (
            ("zh", 4),
            ("yue", 3),
            ("ja", 5),
            ("ko", 2),
            ("fr", 4),
            ("es", 6),
            ("de", 3),
        ):
            for i in range(count):
                store.add_item(col.id, CollectionKind.WORD, lang, f"{lang}-{i}")
        page = CollectionsPage(store)
        page.setStyleSheet(sheet)
        vocab = Vocabulary(MemoryLearningStore(), lambda *_: None, "hsk-2025", Clock())
        sentences = SavedSentences(lambda: vocab, language="zh")
        page.resize(420, 620)
        page.show()
        page.open_collection(col.id)
        for _ in range(3):
            qapp.processEvents()
        try:
            detail = page.detail
            assert detail.tabs.cursor().shape() == Qt.CursorShape.PointingHandCursor
            rule = detail.findChild(QFrame, "collections.detail.tab_rule")
            assert rule is not None and rule.height() == 1
            cant = detail.language_chips["yue"]
            assert cant.text() == "Cantonese 3"
            assert cant.cursor().shape() == Qt.CursorShape.PointingHandCursor
            assert cant.property("collectionChip") is True
            assert all(
                chip.width() >= chip.sizeHint().width()
                for chip in detail.language_chips.values()
            )
            assert (
                len({chip.geometry().top() for chip in detail.language_chips.values()})
                >= 2
            )
            assert sentences.column.contentsMargins().left() == 0
            assert (
                sentences.spoken.sizeAdjustPolicy()
                == QComboBox.SizeAdjustPolicy.AdjustToContents
            )
        finally:
            sentences.close()
            page.close()
    finally:
        store.close()


def test_collection_detail_tabs_never_jump_and_open_has_no_top_level_flash(
    qapp: QApplication, tmp_path: Path
) -> None:
    """Practise saved lines sits inside _sentences_pane and opening never flashes a popup."""
    from PySide6.QtCore import QPoint

    store = _make_store(tmp_path)
    try:
        zh = tools_for(ChineseDictionary(chinese_sample()), "hsk-2025")
        zh.vocabulary.set_level(Level("hsk-2025", 0))
        word = zh.lookup("电脑")[0]
        zh.vocabulary.save(
            word.entry_id,
            word.headword,
            word.traditional,
            word.reading,
            "computer",
            LookupContext("我的电脑"),
        )
        zh.vocabulary.save_sentence(
            (SentencePart("我的电脑", "My computer", (), "Video"),),
            "My computer",
            "",
            "zh",
        )
        col = store.create_collection("Travel")
        library = WordsPage(zh, collection_store=store)
        library.resize(960, 720)
        library.show()
        qapp.processEvents()
        baseline_windows = {w for w in qapp.topLevelWidgets() if w.isVisible()}
        try:
            detail = library.collections_detail
            assert not hasattr(detail, "recall_slot")

            # Check no extra top-level window appears while opening All Saved or custom.
            library.collections.open_collection(ALL_SAVED_ID)
            qapp.processEvents()
            assert {
                w for w in qapp.topLevelWidgets() if w.isVisible()
            } == baseline_windows

            recall = library.sentence_recall
            assert library._sentences_pane.isAncestorOf(recall)
            assert not detail.header.isAncestorOf(recall)
            assert recall.parent() is library._sentences_pane
            assert library.sentences.parent() is library._sentences_pane

            # Record tabs y position across Sentences, Words, and Transcripts.
            def tabs_y() -> int:
                return library.tabs.mapTo(detail, QPoint()).y()

            assert recall.isVisible()
            y_sentences = tabs_y()
            assert recall.mapTo(detail, QPoint()).y() >= (
                y_sentences + library.tabs.height()
            )

            library.select_tab(TAB_WORDS)
            qapp.processEvents()
            assert library.words.parent() is library.words_card
            assert not recall.isVisible()
            assert tabs_y() == y_sentences

            library.select_tab(TAB_TRANSCRIPTS)
            qapp.processEvents()
            assert not recall.isVisible()
            assert tabs_y() == y_sentences

            library.select_tab(TAB_SENTENCES)
            qapp.processEvents()
            assert recall.isVisible()
            assert tabs_y() == y_sentences

            # Switching to custom collection and back to Overview keeps no stray windows.
            library.collections.open_collection(col.id)
            qapp.processEvents()
            assert {
                w for w in qapp.topLevelWidgets() if w.isVisible()
            } == baseline_windows
            library.collections.show_overview()
            qapp.processEvents()
            assert {
                w for w in qapp.topLevelWidgets() if w.isVisible()
            } == baseline_windows
        finally:
            library.close()
            library.deleteLater()
            qapp.processEvents()
    finally:
        store.close()


def test_overview_reuses_unchanged_tiles_and_builds_menu_lazily(
    qapp: QApplication, tmp_path: Path
) -> None:
    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import QMenu

    store = _make_store(tmp_path)
    try:
        col = store.create_collection("Travel")
        page = CollectionsPage(store, language_labels={"zh": "Mandarin"})
        try:
            first_card = page.overview.cards[col.id]
            page.refresh()
            assert page.overview.cards[col.id] is first_card
            assert page.overview._grid.findChildren(QMenu) == []

            btn = first_card.menu_button
            assert btn is not None
            assert btn.menu() is None

            action_names: list[str] = []

            def _capture_and_close() -> None:
                menu = btn.menu()
                assert menu is not None
                action_names.extend(
                    act.objectName() for act in menu.actions() if act.objectName()
                )
                menu.close()

            QTimer.singleShot(0, _capture_and_close)
            btn.click()
            menu = btn.menu()
            assert menu is not None
            assert action_names == [
                f"collections.action.default.{col.id}",
                f"collections.action.rename.{col.id}",
                f"collections.action.delete.{col.id}",
            ]

            renamed: list[str] = []
            page.overview.rename_wanted.disconnect()
            page.overview.rename_wanted.connect(renamed.append)
            rename_action = next(
                act
                for act in menu.actions()
                if act.objectName() == f"collections.action.rename.{col.id}"
            )
            rename_action.trigger()
            assert renamed == [col.id]
        finally:
            page.close()
    finally:
        store.close()
