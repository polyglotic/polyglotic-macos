"""Settings' grouped rows, search, and ways in through the main window.

Clipping follows the open History archive. Existing audio keeps the
management action available.
"""

from collections.abc import Iterator
from pathlib import Path

import pytest
import shiboken6
from PySide6.QtCore import QObject, QPoint, Qt, QTimer, QUrl, Slot
from PySide6.QtGui import QAction, QDesktopServices
from PySide6.QtTest import QSignalSpy, QTest
from PySide6.QtWidgets import (
    QAbstractButton,
    QApplication,
    QLabel,
    QLineEdit,
    QSlider,
    QWidget,
)
from tests.budget_judge import Sampled, sampled, within
from tests.ui.fakes import MemorySettingsStore
from tools.recorded_captions import MIC

from polyglotic_desktop.adapters.json_settings import JsonSettingsStore
from polyglotic_desktop.core.listening.sources import SourceId
from polyglotic_desktop.main import Panels
from polyglotic_desktop.perf.budgets import Budget
from polyglotic_desktop.ui.settings import Settings
from polyglotic_desktop.ui_next.caption_windows import CaptionWindows
from polyglotic_desktop.ui_next.controls import Card
from polyglotic_desktop.ui_next.main_window import MainWindow
from polyglotic_desktop.ui_next.os_words import pc_or_mac
from polyglotic_desktop.ui_next.settings_page import GROUPS, ROW_ORDER, SettingsPage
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
    ("settings.row.language_label", "Its language"),
    ("settings.row.word_links", "Word links"),
    ("settings.row.keyboard_shortcuts", "Keyboard shortcuts"),
    ("settings.row.keep_sessions", "Keep sessions"),
    ("settings.row.recording_mode", "Audio clips"),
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
    """Row 42: Settings shows its seven groups in order and each group's controls."""
    page = page_with()
    page.audio_clips.recording_available = True
    page.audio_clips.refresh_visibility()
    page = shown(qapp, page)
    assert [row.objectName() for row in visible_rows(page)] == [n for n, _ in ROWS[:4]]
    assert not page.back_to_rows.isVisible()
    group_buttons = [
        page.findChild(QAbstractButton, f"settings.group.{group}") for group in GROUPS
    ]
    assert len(GROUPS) == 7
    assert all(btn is not None and btn.isVisible() for btn in group_buttons)
    button_ys = [
        btn.mapTo(page, QPoint(0, 0)).y() for btn in group_buttons if btn is not None
    ]
    assert button_ys == sorted(button_ys)
    controls: tuple[QWidget, ...] = (
        page.language_picker,
        page.window_theme,
        page.text_size,
        page.caption_contrast,
        page.language_label,
        page.word_links.word_links,
        page.hotkeys_card,
        page.keep_for,
        page.audio_clips.manage,
    )
    for group, span in (
        ("app", slice(0, 3)),
        ("look", slice(3, 5)),
        ("words", slice(5, 6)),
        ("keys", slice(6, 7)),
        ("sessions", slice(7, 9)),
    ):
        button = page.findChild(QAbstractButton, f"settings.group.{group}")
        assert button is not None and button.isVisible()
        page.ensureWidgetVisible(button)
        QTest.mouseClick(button, Qt.MouseButton.LeftButton)
        qapp.processEvents()
        rows = visible_rows(page)
        assert [(row.objectName(), row.accessibleName()) for row in rows] == list(
            ROWS[span]
        )
        assert [row.objectName() for row in rows] == [
            f"settings.row.{key}" for key in ROW_ORDER[span]
        ]
        for row, control in zip(rows, controls[span], strict=True):
            assert row.isAncestorOf(control) and control.isVisible()
        for card in page.findChildren(Card):
            if card.isVisible() and card.objectName() != "settings.app_details":
                assert any(row is card or row.isAncestorOf(card) for row in rows)
        assert page.back_to_rows.isVisible()
        QTest.keyClick(page.back_to_rows, Qt.Key.Key_Space)
        qapp.processEvents()
        assert not page.back_to_rows.isVisible()
    for group in ("listening", "readings"):
        button = page.findChild(QAbstractButton, f"settings.group.{group}")
        assert button is not None and button.isVisible()
        page.ensureWidgetVisible(button)
        QTest.mouseClick(button, Qt.MouseButton.LeftButton)
        qapp.processEvents()
        assert page.back_to_rows.isVisible()
        if group == "listening":
            assert page.listening_card.isVisible()
        else:
            assert page.reading is not None and page.reading.isVisible()
        QTest.keyClick(page.back_to_rows, Qt.Key.Key_Space)
        qapp.processEvents()
        assert not page.back_to_rows.isVisible()


@pytest.mark.row(42)
def test_row_42_release_checks_match_live_settings_page_structure(
    qapp: QApplication,
) -> None:
    """Guard against silent drift between parity_evidence.ROW_42_CHECKS and SettingsPage."""
    from tools import parity_evidence

    assert parity_evidence.ROW_42_STATE == "w4_settings"
    assert parity_evidence.TIMING_POLICY[42] == {"37.5": (37.5, "reference")}
    expected_checks = {
        "seven_groups_in_order",
        "working_search_field",
        "no_preset_band",
        "no_more_list",
    }
    assert expected_checks == parity_evidence.ROW_42_CHECKS
    assert "eight_collapsible_rows_in_order" not in parity_evidence.ROW_42_CHECKS
    assert "no_search_field" not in parity_evidence.ROW_42_CHECKS

    page = shown(qapp, page_with())
    # seven_groups_in_order
    assert len(GROUPS) == 7
    buttons = [
        page.findChild(QAbstractButton, f"settings.group.{group}") for group in GROUPS
    ]
    assert all(btn is not None and btn.isVisible() for btn in buttons)
    ys = [btn.mapTo(page, QPoint(0, 0)).y() for btn in buttons if btn is not None]
    assert ys == sorted(ys)
    # working_search_field
    field = page.findChild(QLineEdit, "settings.search")
    assert field is not None and field.isVisible() and field.isEnabled()
    QTest.keyClicks(field, "keep sessions")
    found = page.findChild(QAbstractButton, "settings.result.keep_sessions")
    assert found is not None and found.isVisible()
    field.clear()
    # no_preset_band & no_more_list (retired groups and separate More page stay absent)
    for retired_group in ("presets", "timing", "video", "lab"):
        assert retired_group not in GROUPS
        assert page.findChild(QWidget, f"settings.group.{retired_group}") is None
    for retired_widget in ("settings.presets", "settings.unsaved", "settings.more"):
        assert page.findChild(QWidget, retired_widget) is None


def test_recording_mode_hides_while_recording_is_hidden(qapp: QApplication) -> None:
    """Without recording or legacy audio, the row stays hidden."""
    page = shown(qapp, page_with())
    sessions = page.findChild(QAbstractButton, "settings.group.sessions")
    assert sessions is not None
    sessions.click()
    assert [row.objectName() for row in visible_rows(page)] == [
        "settings.row.keep_sessions"
    ]


def test_more_settings_rows_align_and_show_current_values(qapp: QApplication) -> None:
    page = page_with()
    page.audio_clips.recording_available = True
    page.audio_clips.refresh_visibility()
    page.audio_clips.clipping.switch.set_quietly(True)
    shown(qapp, page)
    app = page.findChild(QAbstractButton, "settings.group.app")
    sessions = page.findChild(QAbstractButton, "settings.group.sessions")
    assert app is not None and sessions is not None
    app_summary = app.findChild(QLabel, "settings.group.summary")
    sessions_summary = sessions.findChild(QLabel, "settings.group.summary")
    assert app_summary is not None and sessions_summary is not None
    assert app_summary.x() == sessions_summary.x() and app_summary.x() > 0
    assert (
        len(
            [
                label
                for label in page.findChildren(QLabel)
                if label.isVisible() and label.text() == "App"
            ]
        )
        == 1
    )
    icons = [
        label
        for label in app.findChildren(QLabel)
        if (pixmap := label.pixmap()) is not None and not pixmap.isNull()
    ]
    assert len(icons) == 2 and icons[-1].x() > app_summary.x()
    dark = page.window_theme.button_for("dark")
    assert dark is not None
    QTest.mouseClick(dark, Qt.MouseButton.LeftButton)
    assert app_summary.text().startswith("Dark · ")
    assert "Clipping on" in sessions.accessibleDescription()
    page.ensureWidgetVisible(sessions)
    QTest.mouseClick(
        sessions,
        Qt.MouseButton.LeftButton,
        pos=QPoint(sessions.width() - 2, sessions.height() // 2),
    )
    assert page.audio_clips.clipping.isVisible() and page.keep_for.isVisible()
    QTest.mouseClick(page.audio_clips.clipping.switch, Qt.MouseButton.LeftButton)
    page.back_to_rows.click()
    assert "Clipping off" in sessions.accessibleDescription()
    field = page.findChild(QLineEdit, "settings.search")
    assert field is not None
    field.setFocus()
    QTest.keyClicks(field, "Clipping")
    QTest.keyClick(field, Qt.Key.Key_Return)
    assert page.audio_clips.clipping.isVisible()


@pytest.mark.row(42)
@pytest.mark.row(60)
def test_search_navigates_settings_from_overview_and_group(qapp: QApplication) -> None:
    """The overview and group share search, including keyboard navigation."""
    page = shown(qapp, page_with())
    field = page.findChild(QLineEdit, "settings.search")
    assert field is not None and field.isVisible()
    page.language_picker.setFocus()
    QTest.keyClick(
        page.language_picker, Qt.Key.Key_F, Qt.KeyboardModifier.ControlModifier
    )
    assert field.hasFocus()
    QTest.keyClicks(field, "KEEP sessions")
    result = page.findChild(QAbstractButton, "settings.result.keep_sessions")
    assert result is not None and result.isVisible()
    title = result.findChild(QLabel, "settings.result.title")
    assert title is not None and "<span style=" in title.text()
    assert "Keep sessions" in result.text()
    assert "Settings › Sessions" in result.text()
    assert "Until you delete them" in result.text()
    assert not page.keep_for.isVisible()
    QTest.keyClick(field, Qt.Key.Key_Return)
    assert page.keep_for.isVisible() and page.back_to_rows.isVisible()
    assert field.isVisible() and not field.text()

    field.setFocus()
    QTest.keyClicks(field, "absent setting")
    results = page.findChild(QWidget, "settings.results")
    assert results is not None and results.isVisible()
    assert not result.isVisible() and not page.keep_for.isVisible()
    QTest.keyClick(field, Qt.Key.Key_Escape)
    assert page.keep_for.isVisible() and not field.text()
    QTest.keyClicks(field, "romaji")
    readings = page.findChild(QAbstractButton, "settings.result.readings")
    assert readings is not None and readings.isVisible()
    QTest.mouseClick(readings, Qt.MouseButton.LeftButton)
    assert page.reading is not None and page.reading.isVisible()


@pytest.mark.row(61)
def test_search_finds_settings_by_aliases(qapp: QApplication) -> None:
    """Row 61 (DECISIONS #353): alias search covers wpm, new words, romaji, delete."""
    page = page_with()
    page.use_history_storage(lambda: (2, 4096, False))
    shown(qapp, page)
    window = page.window()
    assert isinstance(window, MainWindow)
    field = page.findChild(QLineEdit, "settings.search")
    assert field is not None

    field.setFocus()
    QTest.keyClicks(field, "wpm")
    pace = page.findChild(QAbstractButton, "settings.result.pace")
    assert pace is not None and pace.isVisible()
    QTest.keyClick(field, Qt.Key.Key_Return)
    assert window.current == "home" and not field.text()

    window.go_to("settings")
    qapp.processEvents()
    field.setFocus()
    QTest.keyClicks(field, "new words")
    word_links = page.findChild(QAbstractButton, "settings.result.word_links")
    assert word_links is not None and word_links.isVisible()
    QTest.keyClick(field, Qt.Key.Key_Return)
    assert page.word_links.isVisible() and not field.text()
    page.back_to_rows.click()

    field.setFocus()
    QTest.keyClicks(field, "romaji")
    readings = page.findChild(QAbstractButton, "settings.result.readings")
    assert readings is not None and readings.isVisible()
    QTest.keyClick(field, Qt.Key.Key_Return)
    assert page.reading is not None and page.reading.isVisible() and not field.text()
    page.back_to_rows.click()

    field.setFocus()
    QTest.keyClicks(field, "delete")
    delete_history = page.findChild(QAbstractButton, "settings.result.delete_history")
    assert delete_history is not None and delete_history.isVisible()
    QTest.mouseClick(delete_history, Qt.MouseButton.LeftButton)
    assert page.delete_history.isVisible() and not field.text()


@pytest.mark.row(63)
def test_search_shows_affordance_count_and_query_specific_help(
    qapp: QApplication,
) -> None:
    page = shown(qapp, page_with())
    field = page.findChild(QLineEdit, "settings.search")
    assert field is not None
    icon = field.findChild(QAction, "settings.search_icon")
    hint = page.findChild(QLabel, "settings.search_hint")
    assert icon is not None and not icon.icon().isNull()
    assert hint is not None and hint.isVisible() and "F" in hint.text()
    field.setText("keep sessions")
    count = page.findChild(QLabel, "settings.search_count")
    assert count is not None and count.isVisible() and count.text() == "1 found"
    result = page.findChild(QAbstractButton, "settings.result.keep_sessions")
    assert result is not None and result.isVisible()
    result.setFocus()
    QTest.keyClick(result, Qt.Key.Key_Escape)
    assert field.hasFocus() and not field.text()
    field.setText("absent setting")
    empty = page.findChild(QLabel, "settings.search_empty")
    help_button = page.findChild(QAbstractButton, "settings.search_help")
    more_button = page.findChild(QAbstractButton, "settings.search_more")
    assert empty is not None and empty.isVisible() and "absent setting" in empty.text()
    assert help_button is not None and help_button.isVisible()
    assert more_button is not None and more_button.isVisible()
    assert help_button.text() == "Search Help for it" and not count.isVisible()
    opened: list[QUrl] = []

    class HelpHandler(QObject):
        @Slot(QUrl)
        def open(self, url: QUrl) -> None:
            opened.append(url)

    handler = HelpHandler()
    # PySide accepts a string for the slot name, although its stubs say bytes.
    QDesktopServices.setUrlHandler("https", handler, "open")  # type: ignore[arg-type]
    try:
        QTest.mouseClick(help_button, Qt.MouseButton.LeftButton)
    finally:
        QDesktopServices.unsetUrlHandler("https")
    assert opened == [QUrl("https://polyglotic.io/help/#:~:text=absent%20setting")]
    help_button.setFocus()
    QTest.keyClick(help_button, Qt.Key.Key_Escape)
    assert field.hasFocus() and not field.text() and not empty.isVisible()


@pytest.mark.row(62)
def test_settings_search_links_to_speakers_on_home(qapp: QApplication) -> None:
    page = shown(qapp, page_with())
    field = page.findChild(QLineEdit, "settings.search")
    assert field is not None
    QTest.keyClicks(field, "opacity")
    panel_solid = page.findChild(QLabel, "settings.result.panel_solid")
    assert panel_solid is not None and panel_solid.isVisible()
    assert "On each caption window's settings menu" in panel_solid.text()
    assert page.findChild(QWidget, "settings_popover.opacity_slider") is None

    field.clear()
    QTest.keyClicks(field, "speakers")
    result = page.findChild(QAbstractButton, "settings.result.speakers")
    assert result is not None and result.isVisible()
    assert "Home › Sound" in result.text()
    assert page.findChild(QWidget, "sound.speakers") is None
    QTest.mouseClick(result, Qt.MouseButton.LeftButton)
    window = page.window()
    assert isinstance(window, MainWindow) and window.current == "home"


def group_summary(page: SettingsPage, group: str) -> str:
    button = page.findChild(QAbstractButton, f"settings.group.{group}")
    found = button.findChild(QLabel, "settings.group.summary") if button else None
    assert found is not None
    return found.text()


def test_captions_summary_says_the_contrast_in_words(qapp: QApplication) -> None:
    """2887: the slider's middle (0, today's look) read "Contrast 0"."""
    page = shown(qapp, page_with())
    assert page.caption_contrast.value() == 0
    assert (
        group_summary(page, "look") == "Standard contrast · Language label on a change"
    )
    for value, words in ((40, "Crisper contrast"), (-40, "Softer contrast")):
        page.caption_contrast.setValue(value)
        qapp.processEvents()
        assert group_summary(page, "look") == f"{words} · Language label on a change"


def test_app_summary_names_the_theme_text_size_and_language(
    qapp: QApplication,
) -> None:
    """2887: "Like this PC · Normal · Like this PC" left the learner to
    guess which part was the theme and which the language."""
    page = shown(qapp, page_with())
    page.show_window_theme("system")
    page.show_text_size("normal")
    page.show_interface_language("")
    assert group_summary(page, "app") == pc_or_mac(
        "Theme like this PC · Normal text · Language like this PC",
        "Theme like this Mac · Normal text · Language like this Mac",
    )
    page.show_window_theme("light")
    page.show_text_size("largest")
    page.show_interface_language("de")
    assert group_summary(page, "app") == "Light · Largest text · Deutsch"


def test_start_at_sign_in_and_notices_sit_in_app_language(
    qapp: QApplication,
) -> None:
    page = page_with()
    page.offer_start_at_sign_in(False)  # the OS can, for this copy
    page.set_notices("Some notices.")
    page.set_version("1.2.3", "test")
    shown(qapp, page)
    row = page.findChild(QWidget, "settings.row.app_language")
    assert row is not None and row.isVisible()
    start = page.findChild(QAbstractButton, "settings.start_at_sign_in")
    notices = page.findChild(QAbstractButton, "settings.notices")
    assert start is not None and notices is not None
    assert not start.isVisible() and not notices.isVisible()
    page.show_section("app_language")
    qapp.processEvents()
    about = page.findChild(QWidget, "settings.about")
    assert about is not None and about.isVisible()
    assert start.isVisible() and notices.isVisible() and about.isAncestorOf(notices)
    version = about.findChild(QLabel, "settings.version")
    assert version is not None and version.isVisible() and "1.2.3" in version.text()
    assert about.mapTo(page, QPoint()).y() > start.mapTo(page, QPoint()).y()
    # 2887: the machine note sits in About, under the version, not under
    # the sign-in switch
    notes = [
        found
        for found in page.findChildren(QLabel)
        if found.text().startswith("Captions and translations are made by machine")
    ]
    assert len(notes) == 1 and notes[0].isVisible()
    assert about.isAncestorOf(notes[0])
    assert notes[0].mapTo(page, QPoint()).y() > version.mapTo(page, QPoint()).y()
    language_title = page.rows["app_language"].title
    assert language_title is not None
    assert language_title.mapTo(page, QPoint()).x() == version.mapTo(page, QPoint()).x()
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
        page.show_section("caption_contrast")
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


def test_global_link_colours_apply_independently_and_are_saved(
    qapp: QApplication,
) -> None:
    store = MemorySettingsStore({})
    settings = Settings(store)
    windows = CaptionWindows(None, MIC)
    try:
        windows.set_captioned([("one", SourceId("one"))])
        panels = Panels(settings, windows)
        page = shown(qapp, page_with(panels.look))
        page.show_section("word_links")
        original = page.word_links.colour_original
        translation = page.word_links.colour_translation
        style = panels.look.value.word_links
        assert original.isChecked() and translation.isChecked()
        QTest.keyClick(original, Qt.Key.Key_Space)
        look = windows.windows["one"].look
        assert not look.said_in_link_colours and look.translation_in_link_colours
        QTest.keyClick(translation, Qt.Key.Key_Space)
        QTest.keyClick(original, Qt.Key.Key_Space)
        look = windows.windows["one"].look
        assert look.said_in_link_colours and not look.translation_in_link_colours
        assert look.word_links == style
        panels.save_look()
        reopened = Settings(store)
        assert reopened.value.colour_original_links
        assert not reopened.value.colour_translation_links
    finally:
        windows.close()


def test_colour_readings_starts_checked(qapp: QApplication) -> None:
    page = shown(qapp, page_with())
    page.show_section("word_links")
    panel = page.word_links
    assert panel.colour_readings.isVisible() and panel.colour_readings.isChecked()
    assert panel.colour_translation.y() < panel.colour_readings.y()


def test_a_settings_file_without_colour_readings_opens_checked(
    qapp: QApplication, tmp_path: Path
) -> None:
    path = tmp_path / "settings.json"
    path.write_text('{"colour_original_links": false}', encoding="utf-8")
    windows = CaptionWindows(None, MIC)
    try:
        panels = Panels(Settings(JsonSettingsStore(path)), windows)
        page = shown(qapp, page_with(panels.look))
        page.show_section("word_links")
        assert not page.word_links.colour_original.isChecked()
        assert page.word_links.colour_readings.isChecked()
    finally:
        windows.close()


def test_unchecking_colour_readings_is_saved_and_reopened(
    qapp: QApplication, tmp_path: Path
) -> None:
    path = tmp_path / "settings.json"
    store = JsonSettingsStore(path)
    settings = Settings(store)
    windows = CaptionWindows(None, MIC)
    try:
        windows.set_captioned([("one", SourceId("one"))])
        panels = Panels(settings, windows)
        page = shown(qapp, page_with(panels.look))
        page.show_section("word_links")
        changed = QSignalSpy(settings.changed)
        QTest.keyClick(page.word_links.colour_readings, Qt.Key.Key_Space)
        look = windows.windows["one"].look
        assert not look.readings_in_link_colours
        assert look.said_in_link_colours and look.translation_in_link_colours
        assert changed.count() or changed.wait(2500)
        store.close()
        reopened = Panels(Settings(JsonSettingsStore(path)), windows)
        reopened_page = shown(qapp, page_with(reopened.look))
        reopened_page.show_section("word_links")
        assert not reopened_page.word_links.colour_readings.isChecked()
    finally:
        windows.close()


@pytest.mark.timing
@pytest.mark.row(42)
def test_first_show_within_37_5_ms(qapp: QApplication) -> None:
    def make_exclusions() -> QWidget:
        raise AssertionError("The Sessions editor was built on cold Settings")

    def take() -> Sampled:
        pages = [page_with() for _ in range(5)]  # made unseen, as at the start
        for page in pages:
            page.use_never_keep_editor(make_exclusions)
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
    assert not page.dictation_card.isVisible()
    page.show_section("look")  # somewhere else first
    page.show_section("hotkeys")  # what the opener calls
    qapp.processEvents()
    assert page.dictation_card.isVisible()
    view = page.viewport()
    top = row.mapTo(view, QPoint(0, 0)).y()
    assert row.hasFocus() and 0 <= top < view.height(), top
    first = page.dictation_card.mapTo(view, QPoint(0, 0)).y()
    assert 0 <= first < view.height(), first  # a card of it, not only the title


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
    assert 0 <= top < page.viewport().height(), top
    assert page.rows["keyboard_shortcuts"].hasFocus()
