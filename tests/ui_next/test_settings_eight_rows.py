"""Settings' grouped rows, search, and ways in through the main window.

Clipping follows the open History archive. Existing audio keeps the
management action available.
"""

from pathlib import Path

import pytest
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
from tests.window_sweep import kept_widgets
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
    LanguagesView,
    LookView,
    SessionLanguages,
)

FIRST_SHOW = Budget("settings_first_show", 37.5, "Settings' first show: its rows")
"""First show takes at most 37.5 ms."""

ROWS = (
    ("settings.row.app_language", "App language"),
    ("settings.row.light_dark", "Light or dark"),
    ("settings.row.text_size", "App text size"),
    ("settings.row.caption_contrast", "Caption contrast"),
    ("settings.row.language_label", "Its language"),
    ("settings.row.word_links", "Word links"),
    ("settings.row.keep_sessions", "Keep sessions"),
    ("settings.row.recording_mode", "Audio clips"),
    ("settings.row.keyboard_shortcuts", "Keyboard shortcuts"),
)
"""The ordinary settings, in order with recording available."""


def page_with(look: LookView | None = None) -> SettingsPage:
    page = SettingsPage([("de", "Deutsch")], look=look or LookView(CaptionLook()))
    page.resize(900, 700)  # the main window's room for a page
    kept_widgets.append(page)
    return page


def shown(qapp: QApplication, page: SettingsPage) -> SettingsPage:
    """`page` in a real main window, as `main` holds it (beside Home, its
    entry at the sidebar's foot), opened by a click on that entry."""
    window = MainWindow(QAction("Quit"))
    kept_widgets.append(window)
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
    """Settings shows its five accordion sections in order and each section's controls."""
    page = page_with()
    page.audio_clips.recording_available = True
    page.audio_clips.refresh_visibility()
    page = shown(qapp, page)
    assert visible_rows(page) == []
    assert page.findChild(QWidget, "settings.back_to_rows") is None
    assert page.findChild(QWidget, "settings.details") is None
    group_buttons = [
        page.findChild(QAbstractButton, f"settings.group.{group}") for group in GROUPS
    ]
    assert GROUPS == ("languages", "look", "words", "sessions", "keys")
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
        page.keep_for,
        page.audio_clips.manage,
        page.hotkeys_card,
    )
    for group, span in (
        ("languages", slice(0, 1)),
        ("look", slice(1, 5)),
        ("words", slice(5, 6)),
        ("sessions", slice(6, 8)),
        ("keys", slice(8, 9)),
    ):
        button = page.findChild(QAbstractButton, f"settings.group.{group}")
        assert button is not None and button.isVisible()
        page.ensureWidgetVisible(button)
        QTest.mouseClick(button, Qt.MouseButton.LeftButton)
        qapp.processEvents()
        assert page.is_section_expanded(group)
        assert [g for g in GROUPS if page.is_section_expanded(g)] == [group]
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
            if card.isVisible() and card.objectName() not in (
                "settings.app_details",
                "settings.listening_card",
                "settings.mandarin_card",
            ):
                assert any(row is card or row.isAncestorOf(card) for row in rows)
        QTest.mouseClick(button, Qt.MouseButton.LeftButton)
        qapp.processEvents()
        assert not page.is_section_expanded(group)
        assert visible_rows(page) == []


@pytest.mark.row(42)
def test_row_42_release_checks_match_live_settings_page_structure(
    qapp: QApplication,
) -> None:
    """Guard against silent drift between parity_evidence.ROW_42_CHECKS and SettingsPage."""
    from tools import parity_evidence

    assert parity_evidence.ROW_42_STATE == "w4_settings"
    assert parity_evidence.TIMING_POLICY[42] == {"37.5": (37.5, "reference")}
    expected_checks = {
        "five_accordion_sections_in_order",
        "working_search_field",
        "no_preset_band",
        "no_more_list",
    }
    assert expected_checks == parity_evidence.ROW_42_CHECKS
    assert "eight_collapsible_rows_in_order" not in parity_evidence.ROW_42_CHECKS
    assert "no_search_field" not in parity_evidence.ROW_42_CHECKS

    page = shown(qapp, page_with())
    # five_accordion_sections_in_order
    assert len(GROUPS) == 5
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
    for retired_group in (
        "app",
        "listening",
        "readings",
        "presets",
        "timing",
        "video",
        "lab",
    ):
        assert retired_group not in GROUPS
        assert page.findChild(QWidget, f"settings.group.{retired_group}") is None
    for retired_widget in (
        "settings.presets",
        "settings.unsaved",
        "settings.more",
        "settings.details",
        "settings.back_to_rows",
    ):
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
    look = page.findChild(QAbstractButton, "settings.group.look")
    sessions = page.findChild(QAbstractButton, "settings.group.sessions")
    assert look is not None and sessions is not None
    look_summary = look.findChild(QLabel, "settings.group.summary")
    sessions_summary = sessions.findChild(QLabel, "settings.group.summary")
    assert look_summary is not None and sessions_summary is not None
    assert look_summary.x() == sessions_summary.x() and look_summary.x() > 0
    icons = [
        label
        for label in look.findChildren(QLabel)
        if (pixmap := label.pixmap()) is not None and not pixmap.isNull()
    ]
    assert len(icons) == 2 and icons[-1].x() > look_summary.x()
    QTest.mouseClick(look, Qt.MouseButton.LeftButton)
    qapp.processEvents()
    dark = page.window_theme.button_for("dark")
    assert dark is not None
    QTest.mouseClick(dark, Qt.MouseButton.LeftButton)
    assert look_summary.text().startswith("Dark · ")
    assert "Clipping on" in sessions.accessibleDescription()
    page.ensureWidgetVisible(sessions)
    QTest.mouseClick(
        sessions,
        Qt.MouseButton.LeftButton,
        pos=QPoint(sessions.width() - 2, sessions.height() // 2),
    )
    assert page.is_section_expanded("sessions") and not page.is_section_expanded("look")
    assert page.audio_clips.clipping.isVisible() and page.keep_for.isVisible()
    QTest.mouseClick(page.audio_clips.clipping.switch, Qt.MouseButton.LeftButton)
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
    """The accordion overview and expanded sections share search, including keyboard navigation."""
    page = shown(qapp, page_with())
    field = page.findChild(QLineEdit, "settings.search")
    assert field is not None and field.isVisible()
    languages_btn = page.findChild(QAbstractButton, "settings.group.languages")
    assert languages_btn is not None and languages_btn.isVisible()
    languages_btn.setFocus()
    QTest.keyClick(languages_btn, Qt.Key.Key_F, Qt.KeyboardModifier.ControlModifier)
    assert field.hasFocus()
    QTest.keyClicks(field, "KEEP sessions")
    result = page.findChild(QAbstractButton, "settings.result.keep_sessions")
    assert result is not None and result.isVisible()
    title = result.findChild(QLabel, "settings.result.title")
    assert title is not None and "<span style=" in title.text()
    assert "Keep sessions" in result.text()
    assert "Settings › Sessions & Recording" in result.text()
    assert "Until you delete them" in result.text()
    assert not page.keep_for.isVisible()
    QTest.keyClick(field, Qt.Key.Key_Return)
    assert page.keep_for.isVisible() and page.is_section_expanded("sessions")
    assert field.isVisible() and not field.text()

    # Ctrl+F also focuses search from a child control inside an expanded section.
    page.keep_for.setFocus()
    QTest.keyClick(page.keep_for, Qt.Key.Key_F, Qt.KeyboardModifier.ControlModifier)
    assert field.hasFocus()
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
    assert page.is_section_expanded("languages") and page.readings_sub.is_expanded()
    assert page.reading is not None and page.reading.isVisible()


@pytest.mark.row(61)
def test_search_finds_settings_by_aliases(qapp: QApplication) -> None:
    """Alias search covers wpm, new words, romaji, delete."""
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
    page.show_rows()

    field.setFocus()
    QTest.keyClicks(field, "romaji")
    readings = page.findChild(QAbstractButton, "settings.result.readings")
    assert readings is not None and readings.isVisible()
    QTest.keyClick(field, Qt.Key.Key_Return)
    assert page.reading is not None and page.reading.isVisible() and not field.text()
    page.show_rows()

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
    """The slider's middle (0, today's look) reads "Standard contrast"."""
    page = shown(qapp, page_with())
    assert page.caption_contrast.value() == 0
    assert (
        group_summary(page, "look")
        == "Normal text · Standard contrast · Language label on a change"
    )
    for value, words in ((40, "Crisper contrast"), (-40, "Softer contrast")):
        page.caption_contrast.setValue(value)
        qapp.processEvents()
        assert (
            group_summary(page, "look")
            == f"Normal text · {words} · Language label on a change"
        )


def test_app_summary_names_the_theme_text_size_and_language(
    qapp: QApplication,
) -> None:
    """Appearance names theme and text size; Languages names app language and script."""
    session_languages = LanguagesView(SessionLanguages())
    page = SettingsPage(
        [("de", "Deutsch")],
        look=LookView(CaptionLook()),
        session_languages=session_languages,
    )
    page.resize(900, 700)
    kept_widgets.append(page)
    shown(qapp, page)
    page.show_window_theme("system")
    page.show_text_size("normal")
    page.show_interface_language("")
    assert group_summary(page, "look") == pc_or_mac(
        "Theme like this PC · Normal text · Standard contrast · Language label on a change",
        "Theme like this Mac · Normal text · Standard contrast · Language label on a change",
    )
    assert group_summary(page, "languages") == pc_or_mac(
        "Language like this PC · Chinese: Simplified · Readings on",
        "Language like this Mac · Chinese: Simplified · Readings on",
    )
    session_languages.set_traditional(True)
    page.show_window_theme("light")
    page.show_text_size("largest")
    page.show_interface_language("de")
    assert (
        group_summary(page, "look")
        == "Light · Largest text · Standard contrast · Language label on a change"
    )
    assert (
        group_summary(page, "languages")
        == "Deutsch · Chinese: Traditional · Readings on"
    )


def test_start_at_sign_in_and_notices_sit_in_app_language(
    qapp: QApplication,
) -> None:
    """Start at sign-in, third-party notices, and About sit under Appearance."""
    page = page_with()
    page.offer_start_at_sign_in(False)  # the OS can, for this copy
    page.set_notices("Some notices.")
    page.set_version("1.2.3", "test")
    shown(qapp, page)
    start = page.findChild(QAbstractButton, "settings.start_at_sign_in")
    notices = page.findChild(QAbstractButton, "settings.notices")
    assert start is not None and notices is not None
    assert not start.isVisible() and not notices.isVisible()
    page.show_section("look")
    qapp.processEvents()
    about = page.findChild(QWidget, "settings.about")
    assert about is not None and about.isVisible()
    assert start.isVisible() and notices.isVisible() and about.isAncestorOf(notices)
    version = about.findChild(QLabel, "settings.version")
    assert version is not None and version.isVisible() and "1.2.3" in version.text()
    assert about.mapTo(page, QPoint()).y() > start.mapTo(page, QPoint()).y()
    # the machine note sits in About, under the version, not under the sign-in switch
    notes = [
        found
        for found in page.findChildren(QLabel)
        if found.text().startswith("Captions and translations are made by machine")
    ]
    assert len(notes) == 1 and notes[0].isVisible()
    assert about.isAncestorOf(notes[0])
    assert notes[0].mapTo(page, QPoint()).y() > version.mapTo(page, QPoint()).y()
    light_title = page.rows["light_dark"].title
    assert light_title is not None
    assert light_title.mapTo(page, QPoint()).x() == version.mapTo(page, QPoint()).x()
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
    """The tray's hotkey-conflict item."""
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
    """Opening Hotkeys from the tray must navigate before showing the hidden
    window."""
    page = page_with()
    window = MainWindow(QAction("Quit"))
    kept_widgets.append(window)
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


def test_single_open_top_level_accordion_invariant(qapp: QApplication) -> None:
    """Opening section B collapses section A; clicking open A collapses A."""
    page = shown(qapp, page_with())
    headers: dict[str, QAbstractButton] = {}
    for group in GROUPS:
        btn = page.findChild(QAbstractButton, f"settings.group.{group}")
        assert btn is not None
        headers[group] = btn
    assert [g for g in GROUPS if page.is_section_expanded(g)] == []

    # Click Languages -> only Languages expands.
    QTest.mouseClick(headers["languages"], Qt.MouseButton.LeftButton)
    qapp.processEvents()
    assert [g for g in GROUPS if page.is_section_expanded(g)] == ["languages"]
    assert page.rows["app_language"].isVisible()
    assert not page.rows["light_dark"].isVisible()

    # Click Appearance -> Appearance expands and Languages collapses automatically.
    QTest.mouseClick(headers["look"], Qt.MouseButton.LeftButton)
    qapp.processEvents()
    assert [g for g in GROUPS if page.is_section_expanded(g)] == ["look"]
    assert page.rows["light_dark"].isVisible()
    assert not page.rows["app_language"].isVisible()

    # Click already-open Appearance -> Appearance collapses leaving none expanded.
    QTest.mouseClick(headers["look"], Qt.MouseButton.LeftButton)
    qapp.processEvents()
    assert [g for g in GROUPS if page.is_section_expanded(g)] == []
    assert not page.rows["light_dark"].isVisible()


def test_nested_collapsibles_in_words_and_languages_keep_single_open_top_level(
    qapp: QApplication,
) -> None:
    """Nested collapsibles inside Words in captions and Languages expand/collapse
    cleanly without ever opening multiple top-level sections."""
    page = shown(qapp, page_with())
    page.show_language_link_limits([("zh", 2000)])
    words_btn = page.findChild(QAbstractButton, "settings.group.words")
    assert words_btn is not None
    QTest.mouseClick(words_btn, Qt.MouseButton.LeftButton)
    qapp.processEvents()
    assert [g for g in GROUPS if page.is_section_expanded(g)] == ["words"]

    wl = page.word_links
    assert wl.style_sub is not None and wl.limits_sub is not None
    assert wl.style_sub.is_expanded() and not wl.limits_sub.is_expanded()
    assert wl.word_links.isVisible() and not wl.link_limits_row.isVisible()

    # Expand Per-language link limits -> collapses Word links & colours.
    QTest.mouseClick(wl.limits_sub.header, Qt.MouseButton.LeftButton)
    qapp.processEvents()
    assert wl.limits_sub.is_expanded() and not wl.style_sub.is_expanded()
    assert wl.link_limits_row.isVisible() and not wl.word_links.isVisible()
    assert [g for g in GROUPS if page.is_section_expanded(g)] == ["words"]

    # Clicking already-open Per-language link limits collapses it cleanly.
    QTest.mouseClick(wl.limits_sub.header, Qt.MouseButton.LeftButton)
    qapp.processEvents()
    assert not wl.limits_sub.is_expanded() and not wl.style_sub.is_expanded()

    # Clicking nested Readings under Languages expands Readings lazily while keeping only Languages open.
    lang_btn = page.findChild(QAbstractButton, "settings.group.languages")
    assert lang_btn is not None
    QTest.mouseClick(lang_btn, Qt.MouseButton.LeftButton)
    qapp.processEvents()
    assert [g for g in GROUPS if page.is_section_expanded(g)] == ["languages"]
    assert not page.readings_sub.is_expanded()
    QTest.mouseClick(page.readings_sub.header, Qt.MouseButton.LeftButton)
    qapp.processEvents()
    assert page.readings_sub.is_expanded()
    assert page.reading is not None and page.reading.isVisible()
    assert [g for g in GROUPS if page.is_section_expanded(g)] == ["languages"]


def test_collapsing_shortcuts_section_stops_hotkey_and_dictation_listening(
    qapp: QApplication,
) -> None:
    """Collapsing Shortcuts & Dictation by header click, section switch, or show_rows
    immediately stops active dictation and hotkey capture."""
    page = shown(qapp, page_with())
    keys_btn = page.findChild(QAbstractButton, "settings.group.keys")
    look_btn = page.findChild(QAbstractButton, "settings.group.look")
    assert keys_btn is not None and look_btn is not None

    dictation_events: list[bool] = []
    hotkey_events: list[bool] = []
    page.dictation_key_listening.connect(dictation_events.append)
    page.hotkey_listening.connect(hotkey_events.append)

    # 1. Collapsing Shortcuts via its own header stops dictation key capture.
    QTest.mouseClick(keys_btn, Qt.MouseButton.LeftButton)
    qapp.processEvents()
    page.dictation_key.click()
    assert page.dictation_key.listening and dictation_events == [True]
    QTest.mouseClick(keys_btn, Qt.MouseButton.LeftButton)
    qapp.processEvents()
    assert not page.is_section_expanded("keys")
    assert not page.dictation_key.listening and dictation_events == [True, False]

    # 2. Switching to another section stops global hotkey capture.
    QTest.mouseClick(keys_btn, Qt.MouseButton.LeftButton)
    qapp.processEvents()
    pause_box = page.hotkeys_card.lines["pause"].box
    pause_box.click()
    assert pause_box.listening and hotkey_events == [True]
    QTest.mouseClick(look_btn, Qt.MouseButton.LeftButton)
    qapp.processEvents()
    assert page.is_section_expanded("look") and not page.is_section_expanded("keys")
    assert not pause_box.listening and hotkey_events == [True, False]

    # 3. Calling show_rows() also stops hotkey capture immediately.
    page.show_section("keys")
    qapp.processEvents()
    pause_box.click()
    assert pause_box.listening and hotkey_events == [True, False, True]
    page.show_rows()
    qapp.processEvents()
    assert not pause_box.listening and hotkey_events == [True, False, True, False]


def test_expanding_lower_section_after_collapsing_taller_section_keeps_header_visible(
    qapp: QApplication,
) -> None:
    """Collapsing a tall upper section while expanding a lower section must leave
    the newly opened header visible in the viewport instead of scrolled off-screen."""
    page = shown(qapp, page_with())
    page.window().resize(900, 500)
    qapp.processEvents()
    look_btn = page.findChild(QAbstractButton, "settings.group.look")
    keys_btn = page.findChild(QAbstractButton, "settings.group.keys")
    assert look_btn is not None and keys_btn is not None

    # Expand Appearance (tall) and scroll down to reach Shortcuts & Dictation at the foot.
    QTest.mouseClick(look_btn, Qt.MouseButton.LeftButton)
    qapp.processEvents()
    page.ensureWidgetVisible(keys_btn)
    qapp.processEvents()
    assert page.verticalScrollBar().value() > 0

    # Click Shortcuts & Dictation: Appearance collapses above it; Shortcuts header must stay visible.
    QTest.mouseClick(keys_btn, Qt.MouseButton.LeftButton)
    qapp.processEvents()
    assert page.is_section_expanded("keys") and not page.is_section_expanded("look")
    top = keys_btn.mapTo(page.viewport(), QPoint(0, 0)).y()
    assert 0 <= top < page.viewport().height(), top
