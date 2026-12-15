"""A setting changed on Learning, or a saved word note edited on Words, leaves the
page where it was: scrolled as it was, and the keyboard on the same control
(polyglotic-hq 480; the user, 2026-11-18: "pressing each setting resets the
page view to the center of the screen, really unusable").

Each change makes the language's card (or the saved word rows) again, and the
control that had the keyboard went with its old card. Qt hands the keyboard
of a widget that hides to the next control along, and a scroll area scrolls
that one into view - one card after another as each old one hid, so the
page ran down to about its middle. Offscreen, the window active, as the
learner's is when they click."""

from collections.abc import Callable, Iterator

import pytest
import shiboken6
from PySide6.QtCore import QPoint, Qt, QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QDialogButtonBox,
    QPlainTextEdit,
    QPushButton,
    QWidget,
)
from tests.ui.fakes import Built, MemorySettingsStore

from polyglotic_desktop import os_words
from polyglotic_desktop.core.learning.languages import LearningLanguages
from polyglotic_desktop.core.learning.levels import KnownLine
from polyglotic_desktop.core.learning.lookups import LookupContext
from polyglotic_desktop.core.shared import EntryId
from polyglotic_desktop.ui_next.home import Page
from polyglotic_desktop.ui_next.learning_page import LanguageCardView, LearningPage
from polyglotic_desktop.ui_next.views.learning import InstalledPackLine, cards
from polyglotic_desktop.ui_next.word_table import Column


def settle(qapp: QApplication) -> None:
    for _ in range(8):
        qapp.processEvents()


def shown(qapp: QApplication, built: Built, page: str, *, height: int = 700) -> None:
    window = built.hub.window
    window.resize(1000, height)
    window.go_to(page)
    window.show()
    window.activateWindow()
    settle(qapp)


def scrolled_to(qapp: QApplication, page: Page, control: QWidget) -> int:
    """`page` scrolled down to `control`, just inside the top of the view -
    or as far as it goes, for one at the bottom of the page; the scroll
    position, never the top of the page."""
    inner = page.widget()
    assert inner is not None
    top = control.mapTo(inner, QPoint(0, 0)).y()
    bar = page.verticalScrollBar()
    bar.setValue(min(top - 40, bar.maximum()))
    settle(qapp)
    assert bar.value() > 0
    return bar.value()


# -- Learning ---------------------------------------------------------------------------


@pytest.fixture
def learning(qapp: QApplication) -> Iterator[Built]:
    """A long Languages page with an active level and a number of other cards."""
    built = Built(
        MemorySettingsStore(
            {
                "learning": "zh",
                "also_learning": [
                    "vi",
                    "ja",
                    "en",
                    "fr",
                    "ko",
                    "es",
                    "de",
                    "ru",
                    "it",
                    "pt",
                    "yue",
                    "ar",
                    "nl",
                    "pl",
                    "tr",
                    "uk",
                    "hi",
                    "th",
                    "id",
                    "sv",
                    "el",
                    "ro",
                ],
            }
        ),
        tools=True,
    )
    tools = built.desktop.tools
    assert tools is not None
    tools.vocabulary.set_known_words(1000)
    # Keep several screenfuls of controls after the cards are compacted.
    shown(qapp, built, "learning", height=520)
    yield built
    built.close()


def card(built: Built, code: str) -> LanguageCardView:
    found = built.hub.learning.card(code)
    assert found is not None
    return found


def clicked(qapp: QApplication, control: Callable[[], QWidget]) -> None:
    QTest.mouseClick(control(), Qt.MouseButton.LeftButton)
    settle(qapp)


def test_the_page_was_long_enough_to_scroll(learning: Built) -> None:
    bar = learning.hub.learning.verticalScrollBar()
    assert bar.maximum() > 2 * learning.hub.learning.viewport().height()
    assert [c.code for c in learning.hub.learning.cards] == [
        "zh",
        "vi",
        "ja",
        "en",
        "fr",
        "ko",
        "es",
        "de",
        "ru",
        "it",
        "pt",
        "yue",
        "ar",
        "nl",
        "pl",
        "tr",
        "uk",
        "hi",
        "th",
        "id",
        "sv",
        "el",
        "ro",
    ]


def open_common_words(qapp: QApplication, built: Built) -> None:
    current = card(built, "zh")
    action = current.bulk
    assert action is not None and current.more.isVisible()
    assert current.bulk_panel is not None and current.bulk_panel.isHidden()
    clicked(qapp, lambda: current.more)
    assert current.menu.isVisible()
    QTest.mouseClick(
        current.menu,
        Qt.MouseButton.LeftButton,
        pos=current.menu.actionGeometry(action).center(),
    )
    settle(qapp)
    assert current.bulk_panel.isVisible()
    # Offscreen Qt on macOS can leave the main window inactive after a QMenu closes.
    if not built.hub.window.isActiveWindow():
        built.hub.window.activateWindow()
        settle(qapp)


def _assert_window_and_global_focus(
    qapp: QApplication, built: Built, widget: QWidget
) -> None:
    """Verify `widget` holds window focus and global focus, re-activating the
    window if offscreen Qt left it inactive after a popup closed."""
    assert built.hub.window.focusWidget() is widget
    if not built.hub.window.isActiveWindow():
        built.hub.window.activateWindow()
        settle(qapp)
    assert QApplication.focusWidget() is widget


def mark_known(built: Built) -> QWidget:
    button = card(built, "zh").mark_known
    assert button is not None and button.isEnabled() and button.isVisible()
    return button


def choose_mark_count(built: Built, count: int) -> None:
    current = card(built, "zh")
    assert current.first is not None and current.first_number is not None
    index = current.first.findData(count)
    if index < 0:
        index = current.first.findData(0)  # Another number
        current.first_number.setValue(count)
    assert index >= 0
    current.first.setCurrentIndex(index)
    current.first.activated.emit(index)


@pytest.mark.parametrize("count", [2000, 3000, 2500])
def test_a_click_on_learning_leaves_the_page_and_the_keyboard_where_they_were(
    qapp: QApplication, learning: Built, count: int
) -> None:
    page = learning.hub.learning
    open_common_words(qapp, learning)
    choose_mark_count(learning, count)
    settle(qapp)
    before = list(page.cards)
    button = mark_known(learning)
    takes_click_focus = bool(button.focusPolicy() & Qt.FocusPolicy.ClickFocus)
    if not os_words.on_a_mac():
        assert takes_click_focus
    at = scrolled_to(qapp, page, button)
    viewport = page.viewport()
    assert viewport.rect().contains(button.mapTo(viewport, button.rect().center()))
    clicked(qapp, lambda: button)
    assert page.verticalScrollBar().value() == at
    if takes_click_focus:
        assert QApplication.focusWidget() is mark_known(learning)
    assert page.cards != before  # made again: what the bug needed
    tools = learning.desktop.tools
    assert tools is not None and tools.vocabulary.line == KnownLine.words(count)


@pytest.mark.parametrize("count", [2000, 3000, 2500])
def test_focused_mark_known_keeps_page_and_keyboard_across_rebuild(
    qapp: QApplication, learning: Built, count: int
) -> None:
    """When Mark known holds keyboard focus on any platform (including macOS
    TabFocus buttons), activating it keeps scroll and focus across rebuild."""
    page = learning.hub.learning
    open_common_words(qapp, learning)
    choose_mark_count(learning, count)
    settle(qapp)
    before = list(page.cards)
    button = mark_known(learning)
    at = scrolled_to(qapp, page, button)
    button.setFocus()
    settle(qapp)
    assert QApplication.focusWidget() is button
    QTest.keyClick(button, Qt.Key.Key_Space)
    settle(qapp)
    assert page.verticalScrollBar().value() == at
    assert QApplication.focusWidget() is mark_known(learning)
    assert page.cards != before  # made again: what the bug needed
    tools = learning.desktop.tools
    assert tools is not None and tools.vocabulary.line == KnownLine.words(count)


def test_where_links_start_chosen_from_its_list_leaves_the_page_where_it_was(
    qapp: QApplication, learning: Built
) -> None:
    """Choosing from the remaining word-count menu keeps scroll and focus."""
    page = learning.hub.learning
    open_common_words(qapp, learning)
    combo = card(learning, "zh").first
    assert combo is not None and combo.isVisible()
    at = scrolled_to(qapp, page, combo)
    combo.setFocus()
    settle(qapp)
    assert QApplication.focusWidget() is combo
    QTest.keyClick(combo, Qt.Key.Key_Down)
    settle(qapp)
    if not os_words.on_a_mac():
        assert not combo.view().isVisible()
    if combo.view().isVisible():
        # On macOS (QMacStyle), Key_Down can open the combo popup instead of
        # stepping currentIndex directly; choose the next entry from the popup.
        QTest.keyClick(combo.view(), Qt.Key.Key_Down)
        settle(qapp)
        QTest.keyClick(combo.view(), Qt.Key.Key_Return)
        settle(qapp)
        assert not combo.view().isVisible()
    assert page.verticalScrollBar().value() == at
    _assert_window_and_global_focus(qapp, learning, combo)
    assert combo.currentData() == 3000
    before = list(page.cards)
    tools = learning.desktop.tools
    assert tools is not None
    tools.vocabulary.set_known_words(2000)
    settle(qapp)
    rebuilt = card(learning, "zh").first
    assert rebuilt is not None
    assert page.cards != before
    assert page.verticalScrollBar().value() == at
    _assert_window_and_global_focus(qapp, learning, rebuilt)


def test_where_links_start_chosen_from_popup_leaves_the_page_where_it_was(
    qapp: QApplication, learning: Built
) -> None:
    """Choosing from the open word-count popup via keyboard keeps scroll and focus."""
    page = learning.hub.learning
    open_common_words(qapp, learning)
    combo = card(learning, "zh").first
    assert combo is not None and combo.isVisible()
    at = scrolled_to(qapp, page, combo)
    combo.setFocus()
    settle(qapp)
    assert QApplication.focusWidget() is combo
    combo.showPopup()
    settle(qapp)
    assert combo.view().isVisible()
    QTest.keyClick(combo.view(), Qt.Key.Key_Down)
    settle(qapp)
    QTest.keyClick(combo.view(), Qt.Key.Key_Return)
    settle(qapp)
    assert not combo.view().isVisible()
    assert page.verticalScrollBar().value() == at
    _assert_window_and_global_focus(qapp, learning, combo)
    assert combo.currentData() == 3000


# -- Words ---------------------------------------------------------------------------------


@pytest.fixture
def words(qapp: QApplication) -> Iterator[Built]:
    """Words with a saved list long enough to scroll."""
    built = Built(MemorySettingsStore({"learning": "zh"}), tools=True)
    tools = built.desktop.tools
    assert tools is not None
    for n in range(30):
        tools.vocabulary.save(
            EntryId(f"cedict:example-{n}"),
            f"Example {n}",
            "",
            "",
            "Meaning",
            LookupContext(""),
        )
    shown(qapp, built, "words")
    assert built.hub.words is not None
    built.hub.words.tabs.setCurrentIndex(1)
    qapp.processEvents()
    yield built
    built.close()


def test_a_category_renamed_leaves_the_page_and_the_keyboard_where_they_were(
    qapp: QApplication, words: Built
) -> None:
    page = words.hub.words
    tools = words.desktop.tools
    assert page is not None and tools is not None
    page.words_all.click()
    settle(qapp)
    table = page.words
    assert table.words.rowCount() > 20
    index = table.words.index(20, table.words.columns.index(Column.MEANING))
    table.setCurrentIndex(index)
    table.setFocus()
    cell = table.visualRect(index)
    inner = page.widget()
    assert inner is not None
    top = table.viewport().mapTo(inner, cell.center()).y()
    page.verticalScrollBar().setValue(top - 200)
    settle(qapp)
    at = page.verticalScrollBar().value()
    assert at > 0
    entry = table.words.items[index.row()].entry_id

    def save_note() -> None:
        dialog = QApplication.activeModalWidget()
        if not isinstance(dialog, QDialog):
            return
        field = dialog.findChild(QPlainTextEdit, "words.note_editor.text")
        buttons = dialog.findChild(QDialogButtonBox)
        if field is None or buttons is None:
            dialog.reject()
            return
        field.setPlainText("Practice this")
        QTest.mouseClick(
            buttons.button(QDialogButtonBox.StandardButton.Save),
            Qt.MouseButton.LeftButton,
        )

    QTimer.singleShot(0, save_note)
    page._word_acted(Column.EDIT, str(entry), cell)
    settle(qapp)
    word = tools.vocabulary.saved_word(entry)
    assert word is not None and word.note == "Practice this"
    assert page.verticalScrollBar().value() == at
    # Offscreen Qt can leave the main window inactive after the modal closes.
    assert words.hub.window.focusWidget() is table
    words.hub.window.activateWindow()
    settle(qapp)
    assert QApplication.focusWidget() is table
    assert page.verticalScrollBar().value() == at


# -- the page stays put whatever it is given -------------------------------------------------


def test_learning_made_again_from_outside_leaves_the_keyboard_where_it_was(
    qapp: QApplication, learning: Built
) -> None:
    """Not only a click: anything that makes the cards again (a level set
    on Words, a dictionary arriving) while the keyboard is on one."""
    page: LearningPage = learning.hub.learning
    readings = card(learning, "ru").readings
    assert readings is not None
    at = scrolled_to(qapp, page, readings)
    readings.setFocus()
    settle(qapp)
    tools = learning.desktop.tools
    assert tools is not None
    tools.vocabulary.set_known_words(2000)  # the first card made again
    settle(qapp)
    assert page.verticalScrollBar().value() == at
    assert QApplication.focusWidget() is card(learning, "ru").readings


def test_cards_made_again_behind_another_window_keep_its_keyboard_for_its_return(
    qapp: QApplication, learning: Built
) -> None:
    """The window not active - a dialog over it (Change your level's), the
    learner in a game while a dictionary arrives: back in it, the keyboard
    is on the same control, not the window's first."""
    page = learning.hub.learning
    readings = card(learning, "ru").readings
    assert readings is not None
    at = scrolled_to(qapp, page, readings)
    readings.setFocus()
    settle(qapp)
    elsewhere = QWidget()
    try:
        elsewhere.show()
        elsewhere.activateWindow()
        settle(qapp)
        assert not learning.hub.window.isActiveWindow()
        tools = learning.desktop.tools
        assert tools is not None
        tools.vocabulary.set_known_words(2000)  # the cards made again
        settle(qapp)
        learning.hub.window.activateWindow()
        settle(qapp)
        assert QApplication.focusWidget() is card(learning, "ru").readings
        assert page.verticalScrollBar().value() == at
    finally:
        elsewhere.close()
        shiboken6.delete(elsewhere)  # now, not at the interpreter's exit


def test_a_dictionary_removed_leaves_learning_where_it_was(qapp: QApplication) -> None:
    """Dictionaries on this PC are made again when one is removed: its
    Remove's keyboard was handed on down the rows, and the page scrolled
    after it (729 to 803 here). The page keeps its place without moving
    keyboard focus to the Account shortcut."""
    page = LearningPage()
    try:
        languages = LearningLanguages("zh")
        page.show_learning(
            languages,
            cards(languages, ("zh",), lambda _: None),
        )
        here = [
            InstalledPackLine(c, "1", 20_000_000)
            for c in ("vi", "ru", "es", "fr", "de", "it", "pt", "ko", "th", "id")
        ]
        page.show_installed(here)
        page.resize(800, 320)
        page.show()
        page.activateWindow()
        settle(qapp)
        remove = page.findChild(QPushButton, "learning.es.pack_remove")
        assert remove is not None
        inner = page.widget()
        assert inner is not None
        bar = page.verticalScrollBar()
        bar.setValue(remove.mapTo(inner, QPoint(0, 0)).y() - 200)  # low in the view
        settle(qapp)
        at = bar.value()
        assert 0 < at < bar.maximum() - 100  # room for the page to get shorter
        remove.setFocus()
        settle(qapp)
        page.show_installed([p for p in here if p.code != "es"])
        settle(qapp)
        removes = page.findChildren(QPushButton, "learning.es.pack_remove")
        assert not [b for b in removes if b.isVisibleTo(page)]  # its row gone
        assert page.verticalScrollBar().value() == at
        account = page.findChild(QPushButton, "learning.account")
        assert account is not None
        assert QApplication.focusWidget() is not account
    finally:
        page.close()
        shiboken6.delete(page)
