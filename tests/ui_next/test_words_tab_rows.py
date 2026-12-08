"""Crosswalk rows 29 and 30, proven on release through the visible Words page
(1885): four counted tabs, each its own surface; newest or oldest first;
Remove keeps your place, and Undo puts the sentence back where it was.

Every step is a click or a key on what a learner sees; the counts compared
are the made-up learner's own saved sentences and words."""

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QComboBox, QTabBar, QWidget
from tests.ui_next.test_words import page, settle, tools, windows_deleted
from tests.ui_next.test_words_sentences import originals, rows, save

from polyglotic_desktop.core.learning.lookups import LookupContext
from polyglotic_desktop.ui.learning import LearningTools
from polyglotic_desktop.ui_next.words_page import WordsPage

__all__ = ["page", "tools", "windows_deleted"]  # the fixtures, shared

SURFACES = (
    ("words.sentence_search", "words.sentence_sort"),
    ("words.saved", "words.export_csv"),
    ("words.keep_hearing",),
    ("words.change_level", "words.search", "words.your_words"),
)
"""Each tab's own surface on a language section, in tab order."""


def save_words(tools: LearningTools, words: tuple[str, ...]) -> None:
    for word in words:
        found = tools.lookup(word)[0]
        tools.vocabulary.save(
            found.entry_id,
            found.headword,
            found.traditional,
            found.reading,
            "",
            "saved",
            LookupContext(word),
        )


def click_tab(page: WordsPage, index: int) -> None:
    QTest.mouseClick(
        page.tabs, Qt.MouseButton.LeftButton, pos=page.tabs.tabRect(index).center()
    )


@pytest.mark.row(29)
def test_row29_clicking_each_tab_shows_only_its_surface_and_counts_read_on_the_tab(
    page: WordsPage, tools: LearningTools
) -> None:
    save(tools, "第一句", "First")
    save(tools, "第二句", "Second")
    save_words(tools, ("电脑", "足球", "画蛇添足"))
    settle()
    assert len(tools.vocabulary.saved_words) == 3  # the made-up learner's three
    tabs = page.findChild(QTabBar, "words.tabs")
    assert tabs is page.tabs and tabs.isVisible()

    def shown(*names: str) -> set[str]:
        return {
            name
            for name in names
            if (widget := page.findChild(QWidget, name)) is not None
            and widget.isVisible()
        }

    controls = (*sum(SURFACES, ()), "words.reading")
    assert shown(*controls) == set(SURFACES[0])
    for index in (1, 2):
        click_tab(page, index)
        assert tabs.currentIndex() == index
        if index == 1:
            assert shown(*controls) == {"words.saved"}
        settle()
        assert shown(*controls) == set(SURFACES[index])

    click_tab(page, 3)
    assert tabs.currentIndex() == 3
    assert shown(*controls) == {"words.change_level"}
    click_tab(page, 0)
    settle()
    assert tabs.currentIndex() == 0
    assert shown(*controls) == set(SURFACES[0])
    click_tab(page, 3)
    settle()
    assert tabs.currentIndex() == 3
    assert shown(*controls) == set(SURFACES[3])
    click_tab(page, 0)
    settle()
    assert tabs.currentIndex() == 0
    assert shown(*controls) == set(SURFACES[0])
    texts = [page.tabs.tabText(i) for i in range(page.tabs.count())]
    assert texts[:2] == ["Sentences (2)", "Saved words (3)"]
    assert texts[2] == f"Repeated ({len(tools.vocabulary.keep_hearing())})"
    assert texts[3] == "Progress"


@pytest.mark.row(29)
def test_row29_a_save_updates_the_count_on_the_tab_without_reopening(
    page: WordsPage, tools: LearningTools
) -> None:
    save(tools, "第一句", "First")
    save(tools, "第二句", "Second")
    settle()
    assert page.tabs.tabText(0) == "Sentences (2)"
    save(tools, "第三句", "Third")  # while the page shows
    settle()
    assert page.isVisible()
    assert page.tabs.tabText(0) == "Sentences (3)"


@pytest.mark.row(30)
def test_row30_oldest_first_is_chosen_from_the_visible_box_by_keyboard(
    page: WordsPage, tools: LearningTools
) -> None:
    save(tools, "第一句", "First")
    save(tools, "第二句", "Second")
    save(tools, "第三句", "Third")
    settle()
    box = page.first.sentences.sort
    assert box.isVisible() and box.currentText() == "Newest first"
    box.setFocus()
    QTest.keyClick(box, Qt.Key.Key_Down)
    QTest.keyClick(box, Qt.Key.Key_Return)
    settle()
    assert box.currentText() == "Oldest first"
    assert originals(page) == ["第一句", "第二句", "第三句"]
    reopened = WordsPage(tools, None)
    reopened.resize(900, 700)
    reopened.show()
    settle()
    try:
        assert reopened.first.sentences.sort.currentText() == "Newest first"
        assert originals(reopened) == ["第三句", "第二句", "第一句"]
    finally:
        reopened.close()
        reopened.deleteLater()
        settle()


@pytest.mark.row(30)
def test_row30_remove_then_undo_puts_the_sentence_back_where_it_was(
    page: WordsPage, tools: LearningTools
) -> None:
    for n in range(30):
        save(tools, f"第{n}句", f"Sentence {n}")
    page.resize(760, 480)
    settle()
    card = page.first.sentences
    while card.more.isVisible():  # every sentence on the page, as a learner would
        card.more.click()
        settle()
    assert len(rows(page)) == 30
    bar = page.verticalScrollBar()
    bar.setValue(bar.maximum() // 2)
    settle()
    before_scroll = bar.value()
    before = originals(page)
    chosen = next(
        row
        for row in rows(page)
        if 100 <= row.mapTo(page.viewport(), row.rect().topLeft()).y() < 240
    )
    text = chosen.original.text()
    at = before.index(text)
    assert 0 < at < 29  # mid-list, not an end
    QTest.mouseClick(chosen.remove, Qt.MouseButton.LeftButton)
    settle()
    assert text not in originals(page)
    focused: QWidget = QApplication.focusWidget() or page
    QTest.keyClick(focused, Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier)
    settle()
    assert originals(page) == before
    assert originals(page).index(text) == at
    assert bar.value() == before_scroll


@pytest.mark.row(30)
@pytest.mark.xfail(
    strict=True,
    reason="1202/1561 spoken language and 1545 filter not on release/0.2.0",
)
def test_row30_the_language_filter_shows_one_spoken_language(
    page: WordsPage, tools: LearningTools
) -> None:
    save(tools, "これは日本語です", "This is Japanese", language="en")
    save(tools, "Đây là tiếng Việt", "This is Vietnamese", language="en")
    settle()
    card = page.first.sentences
    spoken = card.findChild(QComboBox, "words.sentences.spoken_language")
    assert spoken is not None and spoken.isVisible()
    spoken.setCurrentIndex(spoken.findData("ja"))
    settle()
    assert originals(page) == ["これは日本語です"]
