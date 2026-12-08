"""Settings is one column of eight rows a learner reads at a glance
(crosswalk row 42; DECISIONS #301, the founder, 2026-12-03: "the settings
can be just about completely flattened"; REMOVALS.md's eight; desktop
decision 0306): App language, Light or dark, App text size, Caption
contrast, Keyboard shortcuts, Keep sessions, Recording mode. No search field, no preset band, no tabs, no More list.
Recording mode follows the open History archive. Existing audio keeps the
management action available.

Each test drives the real page: clicks and keys on what's shown."""

from collections.abc import Iterator

import pytest
import shiboken6
from PySide6.QtCore import QPoint, Qt, QTimer
from PySide6.QtGui import QAction
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (
    QAbstractButton,
    QApplication,
    QLineEdit,
    QSlider,
    QToolButton,
    QWidget,
)
from tests.budget_judge import Sampled, sampled, within
from tests.ui.fakes import MemorySettingsStore

from polyglotic_desktop.core.listening.sources import SourceId
from polyglotic_desktop.main import Panels
from polyglotic_desktop.perf.budgets import Budget
from polyglotic_desktop.ui.recorded_captions import MIC
from polyglotic_desktop.ui.settings import Settings
from polyglotic_desktop.ui_next.caption_windows import CaptionWindows
from polyglotic_desktop.ui_next.controls import Card
from polyglotic_desktop.ui_next.main_window import MainWindow
from polyglotic_desktop.ui_next.settings_page import ROW_ORDER, SettingsPage
from polyglotic_desktop.ui_next.views.caption_window import CaptionLook
from polyglotic_desktop.ui_next.views.panels import (
    LookView,
)

FIRST_SHOW = Budget("settings_first_show", 37.5, "Settings' first show: its rows")
"""Crosswalk row 42: "First show within 37.5 ms"."""

ROWS = (
    ("settings.row.app_language", "App language"),
    ("settings.row.light_dark", "Light or dark"),
    ("settings.row.text_size", "App text size"),
    ("settings.row.caption_contrast", "Caption contrast"),
    ("settings.row.word_links", "Word links"),
    ("settings.row.keyboard_shortcuts", "Keyboard shortcuts"),
    ("settings.row.keep_sessions", "Keep sessions"),
    ("settings.row.recording_mode", "Recording mode"),
)
"""The ordinary settings, in order with recording available."""

MADE: list[QWidget] = []


@pytest.fixture(autouse=True)
def deleted() -> Iterator[None]:
    """Each page deleted at the end of its test, its panels with it."""
    yield
    while MADE:
        made = MADE.pop()
        if shiboken6.isValid(made):
            made.close()
            shiboken6.delete(made)


def page_with(look: LookView | None = None) -> SettingsPage:
    page = SettingsPage([("de", "Deutsch")], look=look or LookView(CaptionLook()))
    page.resize(900, 700)  # the main window's room for a page
    MADE.append(page)
    return page


def shown(qapp: QApplication, page: SettingsPage) -> SettingsPage:
    """`page` in a real main window, as `main` holds it (beside Home, its
    entry at the sidebar's foot), opened by a click on that entry."""
    window = MainWindow(QAction("Quit"))
    MADE.append(window)
    window.add_page("home", "Home", QWidget())
    window.add_page("settings", "Settings", page, "foot")
    window.resize(1100, 740)
    window.show()
    qapp.processEvents()
    QTest.mouseClick(window.nav_buttons["settings"], Qt.MouseButton.LeftButton)
    qapp.processEvents()
    assert window.current == "settings" and page.isVisible()
    return page


def visible_rows(page: SettingsPage) -> list[QWidget]:
    found = [
        w
        for w in page.findChildren(QWidget)
        if w.objectName().startswith("settings.row.") and w.isVisible()
    ]
    return sorted(found, key=lambda w: w.mapTo(page, QPoint(0, 0)).y())


@pytest.mark.row(42)
def test_settings_shows_the_seven_rows_in_order_and_nothing_else(
    qapp: QApplication,
) -> None:
    page = page_with()
    page.audio_clips.recording_available = True
    page.audio_clips.refresh_visibility()
    page = shown(qapp, page)
    rows = visible_rows(page)
    assert [(r.objectName(), r.title.text()) for r in rows] == list(ROWS)  # type: ignore[attr-defined]
    assert [r.objectName() for r in rows] == [f"settings.row.{k}" for k in ROW_ORDER]
    # nothing else: every card shown is a row or in one
    for card in page.findChildren(Card):
        if card.isVisible():
            assert any(r is card or r.isAncestorOf(card) for r in rows), (
                card.objectName()
            )
    # the head is the title alone: no sections' tabs, no dropdown of them
    assert page.findChild(QWidget, "settings.sections") is None
    assert page.findChild(QWidget, "settings.section_picker") is None
    assert page.findChild(QWidget, "settings.all_settings") is None
    for key, (row_name, title) in zip(ROW_ORDER, ROWS, strict=True):
        row = page.rows[key]
        assert row.objectName() == row_name
        header = row.findChild(QToolButton, f"settings.section_toggle.{key}")
        body = row.findChild(QWidget, f"settings.section_body.{key}")
        assert header is not None and body is not None
        assert header.accessibleName() == title
        assert header.focusPolicy() == Qt.FocusPolicy.StrongFocus
        assert header.isChecked() and body.isVisible()

        page.ensureWidgetVisible(header, 0, 0)
        QTest.mouseClick(header, Qt.MouseButton.LeftButton)
        assert not header.isChecked() and not body.isVisible()
        assert header.isVisible() and header.arrowType() == Qt.ArrowType.RightArrow

        header.setFocus(Qt.FocusReason.TabFocusReason)
        QTest.keyClick(header, Qt.Key.Key_Space)
        assert header.isChecked() and body.isVisible()
        assert header.arrowType() == Qt.ArrowType.DownArrow

        QTest.keyClick(header, Qt.Key.Key_Tab)
        focus = qapp.focusWidget()
        assert focus is not None and body.isAncestorOf(focus), key


def test_recording_mode_hides_while_recording_is_hidden(qapp: QApplication) -> None:
    """Without recording or legacy audio, the row stays hidden."""
    page = shown(qapp, page_with())
    names = [r.objectName() for r in visible_rows(page)]
    assert names == [n for n, _ in ROWS if n != "settings.row.recording_mode"]


@pytest.mark.row(42)
def test_no_search_field_and_no_more_list(qapp: QApplication) -> None:
    page = shown(qapp, page_with())
    rows = page.findChild(QWidget, "settings.rows")
    assert rows is not None and rows.isVisible()
    assert not [e for e in rows.findChildren(QLineEdit) if e.isVisible()]
    for edit in page.findChildren(QLineEdit):
        if edit.isVisible():
            words = f"{edit.placeholderText()} {edit.accessibleName()}".lower()
            assert "search" not in words and "find" not in words
    for widget in page.findChildren(QWidget):
        if widget.isVisible():
            name = widget.objectName().lower()
            assert "search" not in name and ".more" not in name, name
    for button in page.findChildren(QAbstractButton):
        if button.isVisible():
            assert not button.text().startswith("More"), button.text()


def test_start_at_sign_in_and_notices_sit_in_app_language(
    qapp: QApplication,
) -> None:
    page = page_with()
    page.offer_start_at_sign_in(False)  # the OS can, for this copy
    page.set_notices("Some notices.")
    shown(qapp, page)
    row = page.findChild(QWidget, "settings.row.app_language")
    assert row is not None and row.isVisible()
    start = page.findChild(QAbstractButton, "settings.start_at_sign_in")
    notices = page.findChild(QAbstractButton, "settings.notices")
    assert start is not None and notices is not None
    assert start.isVisible() and row.isAncestorOf(start)
    assert notices.isVisible() and row.isAncestorOf(notices)
    chosen: list[bool] = []
    page.start_at_sign_in_chosen.connect(chosen.append)
    QTest.mouseClick(start, Qt.MouseButton.LeftButton)
    assert chosen == [True]
    titles: list[str] = []

    def read_and_close() -> None:
        dialog = QApplication.activeModalWidget()
        assert dialog is not None
        titles.append(dialog.windowTitle())
        dialog.close()

    QTimer.singleShot(0, read_and_close)
    QTest.mouseClick(notices, Qt.MouseButton.LeftButton)
    assert titles == ["Third-party notices"]


def test_caption_contrast_row_moves_every_caption_window(
    qapp: QApplication,
) -> None:
    settings = Settings(MemorySettingsStore({}))
    windows = CaptionWindows(None, MIC)
    try:
        windows.set_captioned([("one", SourceId("one")), ("two", SourceId("two"))])
        panels = Panels(settings, windows)
        page = shown(qapp, page_with(panels.look))
        row = page.findChild(QWidget, "settings.row.caption_contrast")
        sliders = [s for s in row.findChildren(QSlider) if s.isVisible()] if row else []
        assert len(sliders) == 1  # one slider
        slider = sliders[0]
        slider.setFocus()
        QTest.keyClick(slider, Qt.Key.Key_End)  # crisp: as far as it goes
        assert sorted(windows.windows) == ["one", "two"]
        assert [w.look.contrast for w in windows.windows.values()] == [100, 100]
        QTest.keyClick(slider, Qt.Key.Key_Home)  # soft
        assert [w.look.contrast for w in windows.windows.values()] == [-100, -100]
        panels.save_look()  # as once it settles
        assert settings.value.caption_contrast == -100
    finally:
        windows.close()


@pytest.mark.timing
@pytest.mark.row(42)
def test_first_show_within_37_5_ms(qapp: QApplication) -> None:
    def take() -> Sampled:
        pages = [page_with() for _ in range(5)]  # made unseen, as at the start
        return sampled(qapp, [page.show for page in pages], warm=False)

    within(FIRST_SHOW, take)


@pytest.mark.parametrize("size", [(1100, 740), (900, 600)])
def test_a_way_in_to_hotkeys_lands_on_the_keyboard_shortcuts_row(
    qapp: QApplication, size: tuple[int, int]
) -> None:
    """The tray's hotkey-conflict item (`main.open_hotkeys_settings`, 966)."""
    page = shown(qapp, page_with())
    page.window().resize(*size)
    qapp.processEvents()
    row = page.rows["keyboard_shortcuts"]
    header = row.findChild(QToolButton, "settings.section_toggle.keyboard_shortcuts")
    assert header is not None
    page.ensureWidgetVisible(header, 0, 0)
    QTest.mouseClick(header, Qt.MouseButton.LeftButton)
    assert not header.isChecked() and not page.dictation_card.isVisible()
    page.show_section("look")  # somewhere else first
    page.show_section("hotkeys")  # what the opener calls
    qapp.processEvents()
    assert header.isChecked() and page.dictation_card.isVisible()
    view = page.viewport()
    top = row.mapTo(view, QPoint(0, 0)).y()
    assert row.isVisible() and 0 <= top <= view.height() // 4, top
    first = page.dictation_card.mapTo(view, QPoint(0, 0)).y()
    assert first < view.height() // 2, first  # a card of it, not only the title


def test_a_way_in_to_hotkeys_lands_there_when_the_window_was_hidden(
    qapp: QApplication,
) -> None:
    """From the tray the main window is hidden: the opener calls `go_to`,
    `show_section("hotkeys")`, then shows the window (`main.py:4393-4395`)."""
    page = page_with()
    window = MainWindow(QAction("Quit"))
    MADE.append(window)
    window.add_page("home", "Home", QWidget())
    window.add_page("settings", "Settings", page, "foot")
    window.resize(900, 600)
    window.go_to("settings")
    page.show_section("hotkeys")
    window.show()
    qapp.processEvents()
    top = page.rows["keyboard_shortcuts"].mapTo(page.viewport(), QPoint(0, 0)).y()
    assert 0 <= top <= page.viewport().height() // 4, top
