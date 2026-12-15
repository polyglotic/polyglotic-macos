"""Settings' explanations off the page until asked for (2890; 1013's rules,
PARITY rows 44, 45 and 48): an ⓘ shows its words on hover or the keyboard,
an open choice menu has the highlighted choice explained beside it, and no
tooltip repeats words already on the screen."""

from collections.abc import Iterator

import pytest
import shiboken6
from PySide6.QtCore import QEvent, QPointF, QRect, Qt
from PySide6.QtGui import QEnterEvent, QFocusEvent, QFontMetricsF
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (
    QAbstractButton,
    QApplication,
    QLabel,
    QToolButton,
    QWidget,
)

from polyglotic_desktop.core.history import KeepFor
from polyglotic_desktop.ui_next import explain
from polyglotic_desktop.ui_next.explain import DescribedCombo, InfoButton
from polyglotic_desktop.ui_next.glyphs import Glyph
from polyglotic_desktop.ui_next.os_words import pc_or_mac
from polyglotic_desktop.ui_next.settings_groups import SettingsGroupButton
from polyglotic_desktop.ui_next.settings_page import (
    KEEP_FOR,
    ROW_ORDER,
    SettingsPage,
    keep_for_note,
    keep_for_words,
)
from polyglotic_desktop.ui_next.views.caption_window import CaptionLook
from polyglotic_desktop.ui_next.views.panels import LookView

MADE: list[QWidget] = []


@pytest.fixture(autouse=True)
def deleted() -> Iterator[None]:
    yield
    while MADE:
        made = MADE.pop()
        if shiboken6.isValid(made):
            made.close()
            shiboken6.delete(made)


def shown_page() -> SettingsPage:
    page = SettingsPage([("de", "Deutsch")], look=LookView(CaptionLook()))
    page.resize(900, 700)
    MADE.append(page)
    page.show()
    QApplication.processEvents()
    return page


def hover(widget: QWidget) -> None:
    at = QPointF(4, 4)
    QApplication.sendEvent(widget, QEnterEvent(at, at, widget.mapToGlobal(at)))


def leave(widget: QWidget) -> None:
    QApplication.sendEvent(widget, QEvent(QEvent.Type.Leave))


def focus(widget: QWidget, how: QEvent.Type) -> None:
    QApplication.sendEvent(widget, QFocusEvent(how, Qt.FocusReason.TabFocusReason))


@pytest.mark.row(48)
def test_keep_sessions_explains_the_highlighted_choice_beside_the_open_list(
    qapp: QApplication,
) -> None:
    """Rows 44 and 48: short names in the list; the lit one explained in a
    box beside it, never over it, following the keys; gone with the list."""
    page = shown_page()
    page.show_section("keep_sessions")
    combo = page.keep_for
    assert isinstance(combo, DescribedCombo)
    assert [combo.itemText(i) for i in range(combo.count())] == [
        keep_for_words(choice) for choice in KEEP_FOR
    ]
    combo.setCurrentIndex(0)
    combo.showPopup()
    view = combo.view()
    assert view.isVisible()
    note = combo.note
    assert note.isVisible()
    assert keep_for_note(KEEP_FOR[0]) in note.text()
    assert keep_for_words(KEEP_FOR[0]) in note.text()
    menu = view.window().frameGeometry()
    assert not note.frameGeometry().intersects(menu)

    QTest.keyClick(view, Qt.Key.Key_Down)
    assert note.isVisible()
    assert keep_for_note(KEEP_FOR[1]) in note.text()
    assert not note.frameGeometry().intersects(view.window().frameGeometry())

    combo.hidePopup()
    assert not note.isVisible()


@pytest.mark.row(48)
def test_every_keep_choice_says_what_it_does_and_the_closed_box_reads_it(
    qapp: QApplication,
) -> None:
    page = shown_page()
    combo = page.keep_for
    assert isinstance(combo, DescribedCombo)
    notes = [combo.note_for(i) for i in range(combo.count())]
    assert all(notes) and len(set(notes)) == len(notes)
    for index, choice in enumerate(KEEP_FOR):
        combo.setCurrentIndex(index)
        assert combo.currentData() is choice
        assert combo.accessibleDescription() == keep_for_note(choice)
        assert "audio" in keep_for_note(choice)
    assert keep_for_note(KeepFor.DAYS_7) == ""  # not offered here


@pytest.mark.row(48)
def test_the_box_goes_left_of_the_list_else_right_else_under(
    qapp: QApplication,
) -> None:
    combo = DescribedCombo()
    MADE.append(combo)
    combo.add_choice("One", 1, "What one does, in a sentence or so.")
    combo.note.say(combo.note_for(0), "One")
    room = (combo.screen() or QApplication.primaryScreen()).availableGeometry()
    width = combo.note.width()
    gap = explain.NOTE_GAP

    middle = QRect(room.center().x(), room.top() + 50, 120, 90)
    assert combo.beside(middle).x() == middle.left() - gap - width

    at_left = QRect(room.left() + 2, room.top() + 50, 120, 90)
    assert combo.beside(at_left).x() == at_left.right() + 1 + gap

    whole = QRect(room.left(), room.top() + 50, room.width(), 90)
    under = combo.beside(whole)
    assert under.y() == whole.bottom() + 1 + gap
    assert room.left() <= under.x() <= room.right() + 1 - width


@pytest.mark.row(45)
def test_an_info_shows_on_hover_and_the_keyboard_and_is_no_tooltip(
    qapp: QApplication,
) -> None:
    """Row 45: the ⓘ's words show while it's hovered or has the keyboard,
    at about 40 characters a line, go at Escape and when it has neither;
    a screen reader reads them; the row has no tooltip."""
    page = shown_page()
    page.show_section("keep_sessions")
    info = page.keep_info
    assert isinstance(info, InfoButton)
    words = pc_or_mac(
        "Kept sessions and their audio stay on this PC only. Nothing in History is sent to us or anyone else.",
        "Kept sessions and their audio stay on this Mac only. Nothing in History is sent to us or anyone else.",
    )
    assert info.accessibleDescription() == words
    assert info.accessibleName() == "More about this"
    assert info.focusPolicy() & Qt.FocusPolicy.TabFocus
    assert info.toolTip() == "" and page.rows["keep_sessions"].toolTip() == ""
    assert info.isVisible()

    hover(info)
    assert info.note.isVisible() and words in info.note.text()
    metrics = QFontMetricsF(info.note.font())
    margins = info.note.contentsMargins()
    room = metrics.averageCharWidth() * explain.NOTE_MEASURE
    assert info.note.width() <= room + margins.left() + margins.right() + 4
    assert info.note.height() >= info.note.heightForWidth(info.note.width())
    assert not info.note.geometry().intersects(
        QRect(info.mapToGlobal(info.rect().topLeft()), info.size())
    )
    leave(info)
    assert not info.note.isVisible()

    focus(info, QEvent.Type.FocusIn)
    assert info.note.isVisible()
    QTest.keyClick(info, Qt.Key.Key_Escape)
    assert not info.note.isVisible()
    focus(info, QEvent.Type.FocusIn)
    focus(info, QEvent.Type.FocusOut)
    assert not info.note.isVisible()


@pytest.mark.row(45)
def test_the_app_language_and_a_machine_draft_explain_by_info_not_tooltip(
    qapp: QApplication,
) -> None:
    page = shown_page()
    page.show_section("app_language")
    assert page.language_picker.toolTip() == ""
    assert page.language_draft.toolTip() == ""
    assert "not your captions" in page.language_info.accessibleDescription()
    assert page.language_info.isVisible()
    assert not page.language_draft_info.isVisible()
    page.show_draft(True)
    assert page.language_draft_info.isVisible()
    assert "native speaker" in page.language_draft_info.accessibleDescription()
    page.show_draft(False)
    assert not page.language_draft_info.isVisible()


def _shown_words(page: QWidget, but: QWidget) -> set[str]:
    """The words on the screen, but `but`'s own: an icon-only button's
    tooltip is its name, never shown beside it."""
    return {
        text
        for each in page.findChildren(QWidget)
        if each is not but
        and each.isVisible()
        and isinstance(each, QLabel | QAbstractButton)
        and not (
            isinstance(each, QToolButton)
            and each.toolButtonStyle() == Qt.ToolButtonStyle.ToolButtonIconOnly
        )
        and (text := each.text().strip())
    }


@pytest.mark.row(45)
def test_no_tooltip_in_settings_repeats_words_on_the_screen(
    qapp: QApplication,
) -> None:
    """1013: a tooltip may say more, never the same again - a line under
    a setting's name is read to a screen reader instead."""
    page = shown_page()
    repeats = []
    for place in ("", *ROW_ORDER, "readings"):
        if place:
            page.show_section(place)
        else:
            page.show_rows()
        QApplication.processEvents()
        repeats += [
            f"{place or 'overview'}: {each.objectName() or type(each).__name__}"
            for each in page.findChildren(QWidget)
            if each.isVisible()
            and each.toolTip()
            and each.toolTip() in _shown_words(page, each)
        ]
    assert not repeats


@pytest.mark.row(45)
def test_a_group_s_summary_has_a_tooltip_only_when_cut_off(
    qapp: QApplication,
) -> None:
    button = SettingsGroupButton("app", "App", Glyph.CHEVRON_RIGHT)
    MADE.append(button)
    button.resize(600, 40)
    button.show()
    button.set_summary("Short")
    QApplication.processEvents()
    assert button.toolTip() == ""
    assert button.accessibleDescription() == "Short"
    long = " · ".join(["A summary far longer than its room"] * 12)
    button.set_summary(long)
    QApplication.processEvents()
    assert button.toolTip() == long
    assert button.accessibleDescription() == long
