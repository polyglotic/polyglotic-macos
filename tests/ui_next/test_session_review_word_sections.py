"""Qt tests for SessionReviewPanel New words vs Unknown words preview/expand."""

from __future__ import annotations

from PySide6.QtWidgets import QApplication

from polyglotic_desktop.ui_next.session_review_panel import (
    PREVIEW_COUNT,
    SessionReviewPanel,
)


def _visible_rows(listing) -> int:
    return sum(
        1
        for idx in range(listing.count())
        if (item := listing.item(idx)) is not None and not item.isHidden()
    )


def test_new_and_unknown_sections_preview_five_expand_collapse_and_hide_empty(
    qapp: QApplication,
) -> None:
    sorts: list[str] = []
    panel = SessionReviewPanel(
        recall_loader=lambda: iter(()),
        initial_notes="",
        initial_key_words="",
        on_notes_changed=lambda _t: None,
        on_key_words_changed=lambda _k: None,
        on_sort_new_words=sorts.append,
    )
    try:
        panel.resize(360, 640)
        panel.show()
        # Both empty sections stay hidden cleanly.
        panel.sync_new_words_visibility()
        assert not panel.new_words_box.isVisible()
        assert not panel.unknown_words_box.isVisible()
        assert not panel.new_words_more.isVisible()
        assert not panel.unknown_words_more.isVisible()

        panel.new_words.addItems([f"new-{i}" for i in range(7)])
        panel.unknown_words.addItems([f"unk-{i}" for i in range(3)])
        panel.set_stats(saved=0, new_words=7, unknown_words=3, lines=12)
        panel.sync_new_words_visibility()
        qapp.processEvents()

        # New words (> 5): preview 5 rows + "Show all 7" button.
        assert panel.new_words_box.isVisible()
        assert _visible_rows(panel.new_words) == PREVIEW_COUNT
        assert panel.new_words_more.isVisible()
        assert panel.new_words_more.text() == "Show all 7"
        assert panel.new_words_count_badge is not None
        assert panel.new_words_count_badge.text() == "7"

        # Unknown words (<= 5): all 3 visible, no expand button.
        assert panel.unknown_words_box.isVisible()
        assert _visible_rows(panel.unknown_words) == 3
        assert not panel.unknown_words_more.isVisible()
        assert panel.unknown_words_count_badge is not None
        assert panel.unknown_words_count_badge.text() == "3"

        # Expand then collapse New words.
        panel.new_words_more.click()
        qapp.processEvents()
        assert _visible_rows(panel.new_words) == 7
        assert panel.new_words_more.text() == "Show fewer"

        panel.new_words_more.click()
        qapp.processEvents()
        assert _visible_rows(panel.new_words) == PREVIEW_COUNT
        assert panel.new_words_more.text() == "Show all 7"

        # Shared sort toggle updates both buttons.
        panel.unknown_words_sort.click()
        assert sorts == ["order"]
        assert panel.new_words_sort.text() == "Order heard"
        assert panel.unknown_words_sort.text() == "Order heard"
    finally:
        panel.close()
