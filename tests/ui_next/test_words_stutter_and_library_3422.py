"""Tests for Track 2 (3422): Words tab stutter elimination and main section rename to Library."""

from __future__ import annotations

import time
from collections.abc import Iterator
from pathlib import Path

import pytest
from PySide6.QtCore import QEvent, QModelIndex
from PySide6.QtGui import QFont
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLabel, QPushButton
from tests.lexicon.sample import FakeDictionaryFile
from tests.ui.fakes import tools_for
from tests.ui_next.test_learning_page import Built
from tools.pytest_budgets_not_judged import budgets_not_judged

from polyglotic_desktop.core.learning.bands import Band
from polyglotic_desktop.core.learning.lookups import LookupContext
from polyglotic_desktop.core.lexicon.english import EnglishDictionary
from polyglotic_desktop.core.shared import EntryId, Level
from polyglotic_desktop.ports.dictionary import EntryRecord
from polyglotic_desktop.ui_next import style
from polyglotic_desktop.ui_next.views.words import MultiWordRows, WordRows, WordText
from polyglotic_desktop.ui_next.word_bands import BandRow
from polyglotic_desktop.ui_next.word_table import (
    HEADWORD_PX,
    Item,
    WordDelegate,
    WordTable,
)
from polyglotic_desktop.ui_next.words_page import TAB_SENTENCES, TAB_WORDS, WordsPage


@pytest.fixture(autouse=True)
def _cleanup_windows(qapp: QApplication) -> Iterator[None]:
    before = set(QApplication.topLevelWidgets())
    yield
    for widget in QApplication.topLevelWidgets():
        if widget not in before:
            widget.deleteLater()
    QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)


def _page_title(page: WordsPage) -> str:
    for lbl in page.findChildren(QLabel):
        if lbl.property("role") == "PageTitle":
            return lbl.text()
    return ""


def _word_name(i: int) -> str:
    return "".join(chr(ord("a") + ((i // (26**k)) % 26)) for k in range(4))


def _build_300_word_page(qapp: QApplication) -> WordsPage:
    n = 350
    words = [_word_name(i) for i in range(n)]
    recs = [
        EntryRecord(
            f"e{i}", words[i], "", f"read{i}", (f"meaning {i}",), frequency_rank=i + 1
        )
        for i in range(n)
    ]
    df = FakeDictionaryFile(recs, {words[i]: (f"e{i}",) for i in range(n)})
    learner = tools_for(EnglishDictionary(df), "en-frequency")
    learner.vocabulary.set_level(Level("en-frequency", 0))
    for i in range(n):
        learner.vocabulary.caption_finished(f"c{i}", learner.words_in(words[i]), False)
        if i < 40:
            learner.vocabulary.save(
                EntryId(f"e{i}"),
                words[i],
                "",
                "",
                f"meaning {i}",
                LookupContext(sentence=f"Sentence {i}"),
            )
    page = WordsPage(learner)
    page.use_sheet(style.stylesheet(style.current()))
    page.resize(960, 700)
    page.show()
    qapp.processEvents()
    page.select_tab(TAB_WORDS)
    qapp.processEvents()
    page.show_filter.buttons[-1].click()
    page.words_all.click()
    qapp.processEvents()
    return page


def _300_standalone_table(qapp: QApplication) -> WordTable:
    texts = {
        EntryId(f"e{i}"): WordText(f"word_{i}", "", f"read_{i}", f"meaning {i}")
        for i in range(300)
    }
    rows = MultiWordRows({"en": WordRows(texts.get)})
    table = WordTable(rows)
    items = [
        Item(
            EntryId(f"e{i}"),
            "3 times",
            "en",
            note="n" if i % 10 == 0 else "",
            saved=True,
            language_tag="EN",
        )
        for i in range(300)
    ]
    table.set_items(items)
    table.resize(800, table.height())
    table.show()
    qapp.processEvents()
    return table


def test_main_words_section_renamed_to_library_with_inner_tabs_kept(
    qapp: QApplication, tmp_path: Path
) -> None:
    built = Built(tools=True)
    try:
        window = built.hub.window
        window.show()
        qapp.processEvents()

        # Left sidebar button & Languages quiet link use "Library" while key stays "words".
        assert window.nav_buttons["words"].text() == "Library"
        assert "words" in window.pages
        assert built.hub.learning is not None
        link = built.hub.learning.findChild(QPushButton, "learning.words")
        assert link is not None and link.text() == "Library"

        # Page header is "Library", while inner tabs remain Sentences / Words / Progress.
        window.go_to("words")
        qapp.processEvents()
        words_page = built.hub.words
        assert words_page is not None
        assert _page_title(words_page) == "Library"
        assert words_page.tabs.accessibleName() == "Library sections"
        tab_texts = [words_page.tabs.tabText(i) for i in range(words_page.tabs.count())]
        assert tab_texts[0].startswith("Sentences")
        assert tab_texts[1].startswith("Words")
        assert tab_texts[2] == "Progress"

        words_page.select_tab(TAB_WORDS)
        qapp.processEvents()
        card_heading = next(
            lbl.text()
            for lbl in words_page.words_card.findChildren(QLabel)
            if lbl.property("role") == "CardTitle"
        )
        assert card_heading == "Words"
        assert words_page.words.accessibleName() == "Words"
    finally:
        built.close()


def test_word_table_selection_cache_avoids_per_cell_selected_rows_scans(
    qapp: QApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    table = _300_standalone_table(qapp)
    try:
        selected_calls = 0
        sel_model = table.selectionModel()
        orig_selected_rows = sel_model.selectedRows

        def counted_selected_rows(*args: object, **kwargs: object) -> list[QModelIndex]:
            nonlocal selected_calls
            selected_calls += 1
            return orig_selected_rows(*args, **kwargs)  # type: ignore[arg-type]

        monkeypatch.setattr(sel_model, "selectedRows", counted_selected_rows)

        table.selectAll()
        qapp.processEvents()
        for w in (780, 760, 740):
            table.resize(w, table.height())
            qapp.processEvents()

        # O(1) row_shaded must never call selectedRows() inside cell paint (1500+ times).
        assert selected_calls <= 5
    finally:
        table.close()


@pytest.mark.timing
def test_word_table_selection_and_resize_within_timing_budget(
    qapp: QApplication,
) -> None:
    table = _300_standalone_table(qapp)
    try:
        started = time.perf_counter()
        table.selectAll()
        qapp.processEvents()
        for w in (780, 760, 740):
            table.resize(w, table.height())
            qapp.processEvents()
        elapsed = time.perf_counter() - started
        if not budgets_not_judged():
            assert elapsed < 0.75
    finally:
        table.close()


def test_word_table_batched_sort_and_search_preserve_selection_with_one_scan(
    qapp: QApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    page = _build_300_word_page(qapp)
    try:
        table = page.words
        table.selectAll()
        qapp.processEvents()
        before_picked = set(table.picked_entries())
        assert len(before_picked) == 300

        sel_model = table.selectionModel()
        selected_calls = 0
        orig_selected_rows = sel_model.selectedRows

        def counted_selected_rows(*args: object, **kwargs: object) -> list[QModelIndex]:
            nonlocal selected_calls
            selected_calls += 1
            return orig_selected_rows(*args, **kwargs)  # type: ignore[arg-type]

        monkeypatch.setattr(sel_model, "selectedRows", counted_selected_rows)

        qt_selection_signals = 0

        def on_qt_selection(_new: object, _old: object) -> None:
            nonlocal qt_selection_signals
            qt_selection_signals += 1

        sel_model.selectionChanged.connect(on_qt_selection)

        picked_signals: list[int] = []
        table.picked_changed.connect(picked_signals.append)

        # Sorting 300 selected words restores all surviving rows in one batched selection.
        page.sort_filter.setCurrentIndex(2)  # A-Z
        qapp.processEvents()
        expected_selected = before_picked & {
            item.entry_id for item in table.words.items
        }
        assert selected_calls <= 2
        assert qt_selection_signals == 1
        assert len(picked_signals) == 1
        assert set(table.picked_entries()) == expected_selected
        assert picked_signals[0] == len(expected_selected) > 200

        # Filtering down to zero surviving selected rows clears selection cleanly in one pass.
        picked_signals.clear()
        selected_calls = 0
        qt_selection_signals = 0
        page.search.setText("zzzznomatch")
        page._refresh_words()
        qapp.processEvents()
        assert table.picked_entries() == []
        assert picked_signals == [0]
        assert qt_selection_signals <= 1
        assert selected_calls <= 2
    finally:
        page.close()


def test_word_delegate_refreshes_headword_font_on_small_text_scale_change(
    qapp: QApplication,
) -> None:
    original_font = QFont(qapp.font())
    original_windows_scale = style.windows_text_scale()
    original_app_size = style.app_text_size()
    original_app_key = next(
        (
            key
            for key, value in style.APP_TEXT_SIZES.items()
            if value == original_app_size
        ),
        "normal",
    )
    try:
        base_font = QFont(original_font)
        base_font.setPointSizeF(9.0)
        qapp.setFont(base_font)
        style.use_text_scale(style.text_scale_of(base_font))
        style.use_app_text_size("normal")  # 1.30 -> scale 1.300
        page = _build_300_word_page(qapp)
        try:
            delegate = page.words.itemDelegate()
            assert isinstance(delegate, WordDelegate)
            initial_px = delegate._resources()[1].pixelSize()
            assert initial_px == style.px(HEADWORD_PX)

            # Small Windows system font increase (9 -> 9.25 pt): scale 1.300 -> 1.339
            # leaves style.px(1) unchanged (1 px) yet grows headword size (22 -> 23 px).
            bumped = QFont(base_font)
            bumped.setPointSizeF(9.25)
            qapp.setFont(bumped)
            style.use_text_scale(style.text_scale_of(bumped))
            QTest.qWait(10)
            qapp.processEvents()

            fresh = WordTable(page.words.words.words)
            try:
                expected_px = style.px(HEADWORD_PX)
                assert expected_px != initial_px
                updated_px = delegate._resources()[1].pixelSize()
                assert updated_px == expected_px
            finally:
                fresh.close()
        finally:
            page.close()
    finally:
        qapp.setFont(original_font)
        style.use_text_scale(original_windows_scale)
        style.use_app_text_size(original_app_key)


def test_words_page_single_row_edit_repaints_only_one_row_and_narrows_diff(
    qapp: QApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    painted_rows: list[int] = []
    orig_paint = WordDelegate.paint

    def counted_paint(
        self: WordDelegate, painter: object, option: object, index: QModelIndex
    ) -> None:
        painted_rows.append(index.row())
        orig_paint(self, painter, option, index)  # type: ignore[arg-type]

    # Patch before constructing WordsPage so PySide binds the spy on the delegate.
    monkeypatch.setattr(WordDelegate, "paint", counted_paint)
    page = _build_300_word_page(qapp)
    try:
        assert page.words.words.rowCount() == 300
        initial_painted_rows = set(painted_rows)
        assert (
            len(initial_painted_rows) >= 4
        )  # control: delegate spy observed initial visible paint

        # Settle initial layout & prove an unchanged refresh triggers zero repaints
        # (whereas setUpdatesEnabled(False/True) repainted all visible rows even idle).
        qapp.sendPostedEvents()
        qapp.processEvents()
        QTest.qWait(10)
        qapp.processEvents()
        painted_rows.clear()
        page._run_refresh()
        qapp.processEvents()
        assert painted_rows == []

        changed_spans: list[tuple[int, int]] = []
        page.words.words.dataChanged.connect(
            lambda top_left, bottom_right, _roles=(): changed_spans.append(
                (top_left.row(), bottom_right.row())
            )
        )

        # Edit one saved note through the page and verify only the edited row
        # (and at most Qt's 1 px neighbor border clip) repaints, not all visible rows.
        painted_rows.clear()
        target_id = page.words.words.items[0].entry_id
        page.learners[0].vocabulary.edit_saved_word_note(target_id, "updated note")
        page.learning_changed("saved_words")
        page._run_refresh()
        qapp.processEvents()

        assert changed_spans == [(0, 0)]
        assert 0 in painted_rows
        assert set(painted_rows) <= {0, 1}
        assert set(painted_rows) < initial_painted_rows
        assert (
            len(painted_rows) <= 10
        )  # at most edited row + 1 px boundary clip, not full table

        # Switching tabs back and forth keeps counts consistent.
        page.select_tab(TAB_SENTENCES)
        qapp.processEvents()
        page.select_tab(TAB_WORDS)
        qapp.processEvents()
    finally:
        page.close()


@pytest.mark.timing
def test_words_page_exposures_refresh_and_scroll_within_timing_budget(
    qapp: QApplication,
) -> None:
    page = _build_300_word_page(qapp)
    try:
        t0 = time.perf_counter()
        page.learning_changed("exposures")
        page._run_refresh()
        qapp.processEvents()
        refresh_elapsed = time.perf_counter() - t0
        if not budgets_not_judged():
            assert refresh_elapsed < 0.15

        page.words.selectAll()
        qapp.processEvents()
        bar = page.verticalScrollBar()
        started = time.perf_counter()
        for step in range(10):
            bar.setValue(step * 400)
            qapp.processEvents()
        scroll_elapsed = time.perf_counter() - started
        if not budgets_not_judged():
            assert scroll_elapsed < 0.5
    finally:
        page.close()


def test_band_row_skips_identical_updates_and_word_rows_caches_none_lookups(
    qapp: QApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    row = BandRow()
    try:
        band = Band(known=10, new=5, size=100)
        row.set_band("Top 1,000", band)
        updates = 0
        orig_update = row.bar.update

        def counted_update() -> None:
            nonlocal updates
            updates += 1
            orig_update()

        monkeypatch.setattr(row.bar, "update", counted_update)
        row.set_band("Top 1,000", band)
        assert updates == 0
        row.set_band("Top 1,000", Band(known=12, new=5, size=100))
        assert updates == 1
    finally:
        row.close()

    calls = 0

    def lookup(eid: EntryId) -> WordText | None:
        nonlocal calls
        calls += 1
        return None

    wr = WordRows(lookup)
    assert wr.found([EntryId("missing")], "abc") == []
    assert wr.found([EntryId("missing")], "def") == []
    assert wr.text(EntryId("missing")) is None
    assert calls == 1
