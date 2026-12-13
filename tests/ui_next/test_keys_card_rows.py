"""Settings > Hotkeys' window keys and line keys (1801, U17): each row's
name, key, scope and Clear; the Line keys switch; a clash named with a free
key offered and Use it here instead (rows 51-54, 59).

Driven by clicks and keys on the shown card; the card's own outgoing
signals say what it asks `main` for."""

from collections.abc import Iterator

import pytest
import shiboken6
from PySide6.QtCore import QEvent, QPoint, Qt
from PySide6.QtGui import QKeyEvent
from PySide6.QtWidgets import (
    QAbstractButton,
    QApplication,
    QLabel,
    QPushButton,
    QWidget,
)

from polyglotic_desktop.core.listening.dictation_keys import DictationKey
from polyglotic_desktop.ui_next import style
from polyglotic_desktop.ui_next.controls import WrapButton
from polyglotic_desktop.ui_next.hotkeys_card import HotkeysCard
from polyglotic_desktop.ui_next.settings_page import SettingsPage
from polyglotic_desktop.ui_next.views.caption_window import CaptionLook
from polyglotic_desktop.ui_next.views.panels import LookView

WINDOW_ROWS = {
    "find": "Find",
    "back": "Back",
    "rename": "Rename",
    "side_panel": "Side panel",
    "open": "Open in Polyglotic",
}
LINE_ROWS = {
    "save": "Save",
    "listen": "Listen",
    "copy": "Copy",
    "edit": "Edit",
    "show_in_transcript": "Show in transcript",
    "previous_saved": "Previous saved line",
    "next_saved": "Next saved line",
}
ROWS = {
    **{f"window.{n}": t for n, t in WINDOW_ROWS.items()},
    **{f"line.{n}": t for n, t in LINE_ROWS.items()},
}
SCOPE = "In Polyglotic's windows"
CLASH = "Open in Polyglotic has that key: clear it there, or choose another."
DEFAULT_KEYS = {"ctrl+f", "alt+left", "f2", "p", "o", "s", "l", "c", "e", "t"}
"""The window and line keys' defaults, written out: a free key is none."""


def press(box: QWidget, key: Qt.Key, vk: int, modifiers: Qt.KeyboardModifier) -> None:
    """A key down and up in a box that listens, as Windows hands Qt one."""
    for kind in (QEvent.Type.KeyPress, QEvent.Type.KeyRelease):
        QApplication.sendEvent(box, QKeyEvent(kind, key, modifiers, 0, vk, 0))


def shown_card(qapp: QApplication) -> HotkeysCard:
    card = HotkeysCard()
    card.setStyleSheet(style.stylesheet(style.current()))
    card.show()
    qapp.processEvents()
    return card


@pytest.fixture
def card(qapp: QApplication) -> Iterator[HotkeysCard]:
    made = shown_card(qapp)
    yield made
    shiboken6.delete(made)


def part(card: HotkeysCard, row: str, what: str) -> QWidget:
    found = card.findChild(QWidget, f"hotkeys.{row}.{what}")
    assert found is not None, (row, what)
    return found


def button(card: HotkeysCard, row: str, what: str) -> QPushButton:
    found = part(card, row, what)
    assert isinstance(found, QPushButton)
    return found


def visible_texts(widget: QWidget) -> list[str]:
    return [
        child.text()
        for child in widget.findChildren(QWidget)
        if isinstance(child, (QLabel, QAbstractButton)) and child.isVisible()
    ]


def test_keyboard_shortcuts_lists_in_a_window_once(qapp: QApplication) -> None:
    page = SettingsPage(look=LookView(CaptionLook()))
    try:
        page.show_section("hotkeys")
        page.show()
        qapp.processEvents()
        assert visible_texts(page).count("In a window") == 1
    finally:
        shiboken6.delete(page)


def heard(card: HotkeysCard) -> list[tuple[str, str, str]]:
    asked: list[tuple[str, str, str]] = []
    card.window_key_wanted.connect(lambda n, k: asked.append(("window", n, k)))
    card.line_key_wanted.connect(lambda n, k: asked.append(("line", n, k)))
    card.hotkey_wanted.connect(lambda n, k: asked.append(("hotkey", n, k)))
    return asked


@pytest.mark.row(51)
def test_row51_each_row_shows_name_key_scope_and_clear(card: HotkeysCard) -> None:
    keys = {"window.side_panel": "P", "window.open": "O", "window.rename": "F2"}
    keys |= {"line.save": "S", "line.listen": "L", "line.edit": "E"}
    for row, title in ROWS.items():
        line = part(card, row, "key").parentWidget()
        assert line is not None and line.objectName() == f"hotkeys.{row}"
        texts = visible_texts(line)
        assert title in texts, row
        box = button(card, row, "key")
        assert box.isVisible() and box.text() not in ("", "No key"), row
        if row in keys:
            assert box.text() == keys[row]
        scope = part(card, row, "scope")
        assert scope.isVisible() and SCOPE in texts, row
        clear = button(card, row, "clear")
        assert clear.isVisible() and clear.isEnabled() and clear.text() == "Clear"
    asked = heard(card)
    button(card, "window.side_panel", "clear").click()
    button(card, "window.open", "clear").click()
    button(card, "line.save", "clear").click()
    assert asked == [
        ("window", "side_panel", ""),
        ("window", "open", ""),
        ("line", "save", ""),
    ]


@pytest.mark.row(52)
def test_row52_a_clash_offers_a_free_key_and_use_it_here_moves_it(
    card: HotkeysCard,
) -> None:
    asked = heard(card)
    side = button(card, "window.side_panel", "key")
    side.click()
    press(side, Qt.Key.Key_O, 0x4F, Qt.KeyboardModifier.NoModifier)  # Open's
    note = part(card, "window.side_panel", "note")
    assert isinstance(note, QLabel) and note.isVisible() and note.text() == CLASH
    assert asked == []  # nothing taken until a choice is made
    free = button(card, "window.side_panel", "alt_0")
    instead = button(card, "window.side_panel", "instead")
    assert free.isVisible() and free.text().startswith("Use ")
    assert instead.isVisible() and instead.text() == "Use it here instead"
    free.click()
    assert len(asked) == 1 and asked[0][:2] == ("window", "side_panel")
    offered = DictationKey.parse(asked[0][2])
    assert offered is not None and asked[0][2] not in DEFAULT_KEYS
    asked.clear()

    side.click()
    press(side, Qt.Key.Key_O, 0x4F, Qt.KeyboardModifier.NoModifier)
    button(card, "window.side_panel", "instead").click()
    assert asked == [("window", "open", ""), ("window", "side_panel", "o")]
    asked.clear()

    save = button(card, "line.save", "key")  # across the groups too
    save.click()
    press(save, Qt.Key.Key_P, 0x50, Qt.KeyboardModifier.NoModifier)  # P's
    assert part(card, "line.save", "note").isVisible()
    button(card, "line.save", "instead").click()
    assert asked == [("window", "side_panel", ""), ("line", "save", "p")]


@pytest.mark.row(53)
def test_row53_line_keys_switch_greys_the_seven_and_scope_is_fixed(
    card: HotkeysCard,
) -> None:
    switch = card.findChild(QAbstractButton, "hotkeys.line_keys")
    assert switch is not None and switch.isVisible() and switch.text() == "Line keys"
    assert switch.isChecked()
    for name in LINE_ROWS:
        scope = part(card, f"line.{name}", "scope")
        assert isinstance(scope, QLabel) and scope.text() == SCOPE
        line = scope.parentWidget()
        assert line is not None
        assert not any("Everywhere" in t for t in visible_texts(line)), name
        assert button(card, f"line.{name}", "key").isEnabled()
    turned: list[bool] = []
    card.line_keys_on_wanted.connect(turned.append)
    switch.click()
    assert turned == [False]
    for name in LINE_ROWS:
        assert not button(card, f"line.{name}", "key").isEnabled(), name
        assert not button(card, f"line.{name}", "clear").isEnabled(), name
    for name in WINDOW_ROWS:  # only the seven
        assert button(card, f"window.{name}", "key").isEnabled(), name
    switch.click()
    assert turned == [False, True]
    assert all(button(card, f"line.{n}", "key").isEnabled() for n in LINE_ROWS)


@pytest.mark.row(54)
def test_row54_window_keys_offer_no_everywhere_scope(card: HotkeysCard) -> None:
    for name in WINDOW_ROWS:
        line = part(card, f"window.{name}", "key").parentWidget()
        assert line is not None
        texts = [
            child.text()
            for child in line.findChildren(QWidget)
            if isinstance(child, (QLabel, QAbstractButton))
        ]
        assert not any("Everywhere" in t for t in texts), name
        assert SCOPE in visible_texts(line), name
    asked = heard(card)
    find = button(card, "window.find", "key")
    find.click()
    press(find, Qt.Key.Key_F3, 0x72, Qt.KeyboardModifier.NoModifier)
    rename = button(card, "window.rename", "key")
    rename.click()
    press(rename, Qt.Key.Key_F4, 0x73, Qt.KeyboardModifier.NoModifier)
    assert asked == [("window", "find", "f3"), ("window", "rename", "f4")]


def cut_off(card: HotkeysCard, row: str) -> list[str]:
    """What in a row is narrower or shorter than its words need, or outside
    the card."""
    found = []
    line = part(card, row, "key").parentWidget()
    assert line is not None
    for child in line.findChildren(QWidget):
        if not isinstance(child, (QLabel, QPushButton)) or not child.isVisible():
            continue
        name = f"{child.objectName()} {child.text()!r}"
        if isinstance(child, QLabel):
            if child.width() < child.minimumSizeHint().width():
                found.append(f"{name}: narrower than its longest word")
            if child.wordWrap() and child.height() < child.heightForWidth(
                child.width()
            ):
                found.append(f"{name}: shorter than its lines")
        else:
            need = (
                child.minimumSizeHint()
                if isinstance(child, WrapButton)
                else child.sizeHint()
            )
            if child.width() < need.width():
                found.append(f"{name}: {child.width()} < {need.width()} px")
        left = child.mapTo(card, QPoint(0, 0)).x()
        if left < 0 or left + child.width() > card.width():
            found.append(f"{name}: outside the card")
    return found


@pytest.mark.row(59)
@pytest.mark.parametrize("app_size", ["smaller", "largest"])
@pytest.mark.parametrize("text_scale", [1.0, 2.0], ids=["100%", "200%"])
def test_row59_least_width_and_text_sizes_cut_nothing_off(
    qapp: QApplication, text_scale: float, app_size: str
) -> None:
    style.use_text_scale(text_scale)
    style.use_app_text_size(app_size)
    card = shown_card(qapp)
    try:
        side = button(card, "window.side_panel", "key")
        side.click()
        press(side, Qt.Key.Key_O, 0x4F, Qt.KeyboardModifier.NoModifier)  # a clash
        wide = card.sizeHint().width() * 2
        card.resize(wide, card.heightForWidth(wide))
        qapp.processEvents()
        longest = [
            label
            for label in card.findChildren(QLabel, "RowTitle")
            if label.text() == "Previous saved line"
        ]
        assert len(longest) == 1
        one_line = longest[0].height()
        least = card.minimumSizeHint().width()
        card.resize(least, max(card.heightForWidth(least), card.minimumHeight()))
        qapp.processEvents()
        assert part(card, "window.side_panel", "instead").isVisible()
        found = [problem for row in ROWS for problem in cut_off(card, row)]
        assert not found, "\n".join(found)
        # its name wraps; its key box keeps the width its key needs
        assert longest[0].height() > one_line
        box = button(card, "line.previous_saved", "key")
        assert box.width() >= box.sizeHint().width()
    finally:
        shiboken6.delete(card)
        style.use_text_scale(1.0)
        style.use_app_text_size("normal")
