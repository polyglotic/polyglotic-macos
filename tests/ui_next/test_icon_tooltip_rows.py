"""Row 40: the saved-sentence action tips stay beside their buttons."""

import pytest
from PySide6.QtCore import QEvent, QPoint, QRect, Qt
from PySide6.QtGui import QHelpEvent, QKeySequence
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLabel, QToolButton, QToolTip, QWidget
from tests.ui_next.test_words_sentences import page, save, settle, tools

from polyglotic_desktop.ui.learning import LearningTools
from polyglotic_desktop.ui_next.words_page import WordsPage

__all__ = ["page", "tools"]


@pytest.fixture
def copy_button(page: WordsPage, tools: LearningTools) -> QToolButton:
    save(tools, "A paper boat floats past.", "")
    settle()
    button = page.findChild(QToolButton, "words.sentence.copy")
    assert button is not None and button.isVisible()
    work = button.screen().availableGeometry()
    page.move(page.pos() + work.center() - _frame(button).center())
    page.activateWindow()
    QApplication.processEvents()
    return button


def _frame(widget: QWidget) -> QRect:
    return QRect(widget.mapToGlobal(QPoint()), widget.size())


def _tip_frame(button: QToolButton) -> QRect:
    assert QToolTip.isVisible()
    assert QToolTip.text() == button.toolTip()
    (tip,) = (
        w
        for w in QApplication.topLevelWidgets()
        if w.isVisible() and w.inherits("QTipLabel")
    )
    return tip.frameGeometry()


def _tab_to_copy(page: WordsPage, button: QToolButton) -> None:
    page.tabs.setFocus()
    for _ in page.findChildren(QWidget):
        QTest.keyClick(QApplication.focusWidget() or page, Qt.Key.Key_Tab)
        if button.hasFocus():
            QApplication.processEvents()
            return
    pytest.fail("Tab did not reach the saved sentence's Copy button")


def _hover(button: QToolButton) -> None:
    point = button.rect().center()
    QTest.mouseMove(button, point)
    QApplication.sendEvent(
        button, QHelpEvent(QEvent.Type.ToolTip, point, button.mapToGlobal(point))
    )


@pytest.mark.row(40)
def test_row40_the_tooltip_names_the_action_and_its_key(
    copy_button: QToolButton,
) -> None:
    shortcut = QKeySequence(QKeySequence.StandardKey.Copy).toString(
        QKeySequence.SequenceFormat.NativeText
    )
    assert "Copy" in copy_button.toolTip()
    assert shortcut and shortcut in copy_button.toolTip()


@pytest.mark.row(40)
def test_row40_keyboard_focus_shows_the_tip_beside_the_button(
    page: WordsPage, copy_button: QToolButton
) -> None:
    _tab_to_copy(page, copy_button)
    tip, button = _tip_frame(copy_button), _frame(copy_button)
    assert tip.left() > button.right() or tip.right() < button.left()
    assert tip.top() <= button.bottom() and tip.bottom() >= button.top()


@pytest.mark.row(40)
def test_row40_hover_shows_the_tip_beside_and_never_over_the_sentence(
    page: WordsPage, copy_button: QToolButton
) -> None:
    sentence = page.findChild(QLabel, "words.sentence_original")
    assert sentence is not None and sentence.isVisible()
    _hover(copy_button)
    tip, button = _tip_frame(copy_button), _frame(copy_button)
    assert not tip.intersects(_frame(sentence))
    assert tip.left() > button.right()
    assert tip.top() <= button.bottom() and tip.bottom() >= button.top()


@pytest.mark.row(40)
def test_row40_the_tip_flips_left_at_the_screens_right_edge(
    page: WordsPage, copy_button: QToolButton
) -> None:
    work = copy_button.screen().availableGeometry()
    page.move(page.pos() + QPoint(work.right() - 12 - _frame(copy_button).right(), 0))
    QApplication.processEvents()
    button = _frame(copy_button)
    assert 0 <= work.right() - button.right() <= 20
    _hover(copy_button)
    tip = _tip_frame(copy_button)
    assert tip.right() < button.left()
    assert work.contains(tip)


@pytest.mark.row(40)
def test_row40_the_tip_goes_when_focus_or_the_pointer_leaves(
    page: WordsPage, copy_button: QToolButton
) -> None:
    _tab_to_copy(page, copy_button)
    assert QToolTip.isVisible()
    page.tabs.setFocus()
    assert not copy_button.hasFocus()
    assert not QToolTip.isVisible()

    _hover(copy_button)
    assert QToolTip.isVisible()
    QTest.mouseMove(copy_button, QPoint(-2, copy_button.rect().center().y()))
    assert not QToolTip.isVisible()


@pytest.mark.row(40)
@pytest.mark.parametrize("name", ["save", "copy"])
@pytest.mark.parametrize("trigger", ["hover", "tab"])
def test_row40_edge_tip_clears_the_sentence(
    page: WordsPage, tools: LearningTools, name: str, trigger: str
) -> None:
    """At the screen's right edge the tip flips left of its button (Unsave
    or Copy), by hover or Tab, and never covers the sentence (desk
    codex-d2221, 2026-12-05)."""
    save(tools, "A paper boat floats past the garden and under the bridge. " * 4, "")
    settle()
    button = page.findChild(QToolButton, f"words.sentence.{name}")
    sentence = page.findChild(QLabel, "words.sentence_original")
    assert button is not None and button.isVisible()
    assert sentence is not None and sentence.isVisible()
    work = button.screen().availableGeometry()
    page.move(page.pos() + work.center() - _frame(button).center())
    page.move(page.pos() + QPoint(work.right() - 12 - _frame(button).right(), 0))
    page.activateWindow()
    QApplication.processEvents()
    assert 0 <= work.right() - _frame(button).right() <= 20
    if trigger == "hover":
        _hover(button)
    else:
        page.tabs.setFocus()
        for _ in page.findChildren(QWidget):
            QTest.keyClick(QApplication.focusWidget() or page, Qt.Key.Key_Tab)
            if button.hasFocus():
                break
        assert button.hasFocus()
        QApplication.processEvents()
    tip = _tip_frame(button)
    assert tip.right() < _frame(button).left()
    assert work.contains(tip)
    assert not tip.intersects(_frame(sentence))
