"""Settings groups the available controls; a caption window's readings and links - its
own choices, no row - open from its "All caption settings..." under the rows' title,
with Back to Settings (decision 0306). Every old way in (`show_section`) lands
somewhere and never raises. The rows themselves:
tests/ui_next/test_settings_eight_rows.py; the journey from an old file:
tests/sandbox/test_settings_eight_rows_journey.py."""

import time
from pathlib import Path
from threading import Event

import pytest
from PySide6.QtCore import QRect, QTimer
from PySide6.QtGui import QAction
from PySide6.QtWidgets import (
    QApplication,
    QMenu,
    QMessageBox,
    QPushButton,
    QWidget,
)
from tests.ui_next.test_caption_window import window_of
from tests.window_sweep import kept_widgets

from polyglotic_desktop.core.learning.levels import LinkChoice
from polyglotic_desktop.platform.clip_recorder import ClipRecorder
from polyglotic_desktop.platform.clip_store import ClipStore
from polyglotic_desktop.ports.clips import ClipMode, Recording
from polyglotic_desktop.ui_next import panels
from polyglotic_desktop.ui_next.main_window import MainWindow, roomy_size
from polyglotic_desktop.ui_next.panels import ReadingLinesPanel, WordLinksPanel
from polyglotic_desktop.ui_next.settings_page import DETAILS, ROW_ORDER, SettingsPage
from polyglotic_desktop.ui_next.settings_popover import ROWS, WINDOW_ROWS
from polyglotic_desktop.ui_next.views.caption_window import CaptionLook
from polyglotic_desktop.ui_next.views.panels import LookView


def page_with(
    look: LookView | None = None, languages: tuple[tuple[str, str], ...] = ()
) -> SettingsPage:
    page = SettingsPage(languages, look=look or LookView(CaptionLook()))
    page.resize(1100, 700)
    kept_widgets.append(page)
    return page


def test_saved_audio_stays_deletable_while_recording_is_hidden(
    qapp: QApplication, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        QMessageBox,
        "question",
        lambda *_: QMessageBox.StandardButton.Yes,
    )
    store = ClipStore(tmp_path / "clips.sqlite")
    store.append(
        Recording("one", "first", 1, ClipMode.SESSION, "Public fixture", 0),
        [(0, b"synthetic audio one")],
    )
    store.append(
        Recording("two", "second", 2, ClipMode.SENTENCE, "Public fixture", 0),
        [(0, b"synthetic audio two")],
    )
    recorder = ClipRecorder(store)
    page = page_with()
    page.audio_clips.install_recordings(store.recordings, recorder.delete)
    page.show()
    page.show_section("recording_mode")
    qapp.processEvents()

    assert page.audio_clips.isVisible()
    assert page.audio_clips.manage.isVisible()
    assert page.audio_clips.clipping.isHidden()
    page.audio_clips._fill()
    first_session = page.audio_clips.menu.actions()[1].menu()
    assert isinstance(first_session, QMenu)
    first_session.actions()[0].trigger()
    recorder.drain()
    qapp.processEvents()
    assert [clip.key for clip in store.recordings()] == ["two"]
    assert page.audio_clips.isVisible() and page.audio_clips.manage.isVisible()
    page.audio_clips._fill()
    assert isinstance(page.audio_clips.menu.actions()[0].menu(), QMenu)

    page.audio_clips.menu.actions()[-1].trigger()
    recorder.drain()
    qapp.processEvents()
    assert store.recordings() == []
    assert page.audio_clips.isHidden()
    recorder.close()


def test_no_audio_card_without_saved_audio_while_recording_is_hidden(
    qapp: QApplication, tmp_path: Path
) -> None:
    store = ClipStore(tmp_path / "clips.sqlite")
    page = page_with()
    page.audio_clips.recordings = store.recordings
    page.audio_clips.refresh_visibility()
    page.show()
    page.show_section("recording_mode")
    qapp.processEvents()

    assert page.audio_clips.isHidden()
    assert page.audio_clips.clipping.isHidden()


def test_slow_audio_deletion_keeps_settings_responsive(
    qapp: QApplication, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        QMessageBox, "question", lambda *_: QMessageBox.StandardButton.Yes
    )
    store = ClipStore(tmp_path / "slow-clips.sqlite")
    for key, session in (("one", "first"), ("two", "second")):
        store.append(
            Recording(key, session, 1, ClipMode.SESSION, "Public fixture", 0),
            [(0, b"synthetic audio")],
        )
    deleting = Event()
    release = Event()
    real_delete = store.delete

    def slow_delete(*, session: str | None = None, sentence: str | None = None) -> None:
        deleting.set()
        assert release.wait(2)
        real_delete(session=session, sentence=sentence)

    monkeypatch.setattr(store, "delete", slow_delete)
    recorder = ClipRecorder(store)
    page = page_with()
    page.audio_clips.install_recordings(store.recordings, recorder.delete)
    page.show()
    page.show_section("recording_mode")
    qapp.processEvents()
    page.audio_clips._fill()
    session_menu = page.audio_clips.menu.actions()[0].menu()
    assert isinstance(session_menu, QMenu)
    ticked: list[bool] = []
    try:
        session_menu.actions()[0].trigger()
        assert deleting.wait(1)
        QTimer.singleShot(0, lambda: ticked.append(True))
        deadline = time.monotonic() + 1
        while not ticked and time.monotonic() < deadline:
            qapp.processEvents()
        assert ticked == [True]
    finally:
        release.set()
        recorder.drain()
    qapp.processEvents()
    assert [clip.key for clip in store.recordings()] == ["two"]
    assert page.audio_clips.isVisible() and page.audio_clips.manage.isVisible()

    page.audio_clips._fill()
    page.audio_clips.menu.actions()[-1].trigger()
    recorder.drain()
    qapp.processEvents()
    assert store.recordings() == []
    assert page.audio_clips.isHidden()
    recorder.close()


def test_the_hub_opens_at_960_by_680_at_least(qapp: QApplication) -> None:
    """A bigger Settings - a section fits without scrolling at the common sizes -
    where it opens; its minimum is the floor, so the learner can make it smaller
    (decision 0276)."""
    window = MainWindow(QAction("Quit"))
    assert roomy_size() == (960, 680)
    window.fit_to(QRect(0, 0, 2560, 1392))
    assert (window.width(), window.height()) == (1000, 740)  # SIZE, above it
    assert (window.minimumWidth(), window.minimumHeight()) == (760, 520)
    window.keep_in_tray = False
    window.close()


def test_all_caption_settings_ends_every_windows_popover(qapp: QApplication) -> None:
    """All caption settings appears last in both popovers."""
    assert "look" not in ROWS and ROWS[-1] == "all_settings"
    assert "look" not in WINDOW_ROWS and WINDOW_ROWS[-1] == "all_settings"
    window = window_of(qapp)
    asked: list[bool] = []
    window.all_settings_wanted.connect(lambda: asked.append(True))
    window.hovered = True
    window._show_band(True)
    window.buttons["settings"].click()
    popover = window.popover
    assert popover is not None
    row = popover.rows["all_settings"]
    assert isinstance(row, QPushButton) and row.text() == "All caption settings…"
    row.click()
    assert asked == [True]
    assert "look" not in window.controls
    window.close()


def test_the_respelling_description_says_how_many_words_are_covered(
    qapp: QApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(panels, "RESPELLED_WORD_LIMIT", 42)
    page = page_with()
    page.show_section("readings")
    switch = page.findChild(QWidget, "look.reading_en")
    assert switch is not None
    assert "42 commonest words" in switch.accessibleDescription()


def test_readings_and_links_open_from_all_caption_settings_and_back(
    qapp: QApplication,
) -> None:
    """Word links opens under Words in captions; Readings opens nested under Languages."""
    page = page_with()
    page.show()
    qapp.processEvents()
    assert not page.findChildren(ReadingLinesPanel)
    page.show_section("captions")
    qapp.processEvents()
    assert page.rows_box.isVisible() and page.is_section_expanded("words")
    (links,) = page.findChildren(WordLinksPanel)
    assert links.isVisible()
    page.show_section("readings")
    qapp.processEvents()
    (readings,) = page.findChildren(ReadingLinesPanel)
    assert page.is_section_expanded("languages") and page.readings_sub.is_expanded()
    assert readings.isVisible() and not links.isVisible()
    page.show_rows()
    qapp.processEvents()
    assert page.rows_box.isVisible() and page.expanded_section() == ""
    assert not readings.isVisible()
    assert page.verticalScrollBar().value() == 0


def test_every_old_way_in_lands_and_none_raises(qapp: QApplication) -> None:
    """Every current and legacy section key lands in the single-page accordion and never raises."""
    page = page_with()
    page.show()
    qapp.processEvents()
    for key in DETAILS:
        page.show_section(key)
        assert page.is_section_expanded("languages"), key
        assert page.reading is not None and page.reading.isVisible(), key
    for key in (
        *ROW_ORDER,
        "hotkeys",
        "dictation",
        "app",
        "look",
        "words",
        "links",
        "captions",
        "learning",
        "languages",
        "mandarin_script",
        "listening",
        "speech",
        "keys",
        "sessions",
    ):
        page.show_section(key)
        assert page.rows_box.isVisible() and page.expanded_section() != "", key
    for gone in ("timing", "lab", "presets", "nowhere"):
        page.show_section(gone)  # never raises: returns to collapsed overview
        assert page.rows_box.isVisible() and page.expanded_section() == "", gone


def test_settings_points_to_the_learning_page_and_holds_nothing_of_it(
    qapp: QApplication,
) -> None:
    """Coverage is selected next to Style in the ordinary Settings list."""
    page = page_with()
    page.show()
    page.show_section("links")
    qapp.processEvents()
    links = page.word_links
    assert links.isVisible()
    assert [button.text() for button in links.coverage.buttons] == [
        "Every word",
        "Words beyond your level",
        "Off",
    ]
    choice = links.coverage.button_for(LinkChoice.OFF)
    assert choice is not None
    choice.click()
    assert links.coverage.value() is LinkChoice.OFF
    assert page.findChild(QWidget, "look.to_learning") is None
    assert page.findChild(QWidget, "look.common_words_only") is None


def test_the_word_links_say_what_they_do_under_their_name(qapp: QApplication) -> None:
    """Each setting has an explanation."""
    page = page_with()
    page.show_section("links")
    assert page.word_links is not None
    assert page.word_links.word_links.toolTip() == ""
    assert page.word_links.word_links.accessibleDescription() == (
        "Word links connect matching words in the original and translation. "
        "They appear on hover, with underlines or with arrows."
    )


def test_a_machine_drafted_language_says_so_and_asks(qapp: QApplication) -> None:
    """Unreviewed translations identify themselves as machine drafts (decision
    0087)."""
    page = page_with(languages=(("de", "Deutsch"), ("en", "English")))
    page.show()
    page.show_section("app_language")
    qapp.processEvents()
    assert not page.language_draft.isVisible()  # English: not a draft
    page.show_draft(True)
    asked: list[bool] = []
    page.translation_feedback_wanted.connect(lambda: asked.append(True))
    assert page.language_draft.isVisible() and page.language_wrong.isVisible()
    assert page.rows["app_language"].isAncestorOf(page.language_draft)
    assert page.language_draft.text() == "Machine draft"
    # on a line of its own under the picker: beside it, a long language's words ran
    # past the page at the Largest text size
    picker = page.language_picker.mapTo(page, page.language_picker.rect().bottomLeft())
    note = page.language_wrong.mapTo(page, page.language_wrong.rect().topLeft())
    assert note.y() >= picker.y()
    page.language_wrong.click()
    assert asked == [True]


def test_all_settings_wanted_opens_top_level_settings_root(
    qapp: QApplication,
) -> None:
    """Clicking All caption settings in a CaptionWindow opens top-level Settings
    even after visiting a subpage, while deep links still open their section."""
    from PySide6.QtCore import QEvent
    from tests.ui.fakes import FakeAppList, MemorySettingsStore

    from polyglotic_desktop.core.listening.sources import WHOLE_SYSTEM
    from polyglotic_desktop.main import new_interface, wire_caption_windows
    from polyglotic_desktop.ui.app import DesktopApp

    store = MemorySettingsStore(
        {
            "whole_system": True,
            "history_enabled": False,
        }
    )
    desktop = DesktopApp(store, None, FakeAppList())
    built = new_interface(desktop, store, None, per_app=True)
    try:
        wire_caption_windows(built.windows, desktop, lambda: None)
        built.windows.set_captioned([("system", WHOLE_SYSTEM)])
        caption = built.windows.windows["system"]
        caption.hovered = True
        caption._show_band(True)

        # Visit a Settings subpage first, then hide the main window.
        built.hub.open_caption_settings("word_links")
        qapp.processEvents()
        assert built.hub.window.current == "settings"
        assert built.hub.settings._current != ""
        built.hub.window.hide()
        qapp.processEvents()
        assert not built.hub.window.isVisible()

        # Clicking "All caption settings…" in CaptionWindow brings up top-level Settings.
        caption.buttons["settings"].click()
        popover = caption.popover
        assert popover is not None
        row = popover.rows["all_settings"]
        assert isinstance(row, QPushButton)
        row.click()
        qapp.processEvents()
        assert built.hub.window.isVisible()
        assert built.hub.window.current == "settings"
        assert built.hub.settings._current == ""
        assert built.hub.settings.rows_box.isVisible()
        assert not built.hub.settings.is_section_expanded("words")

        # Targeted deep links still expand their owning section cleanly.
        built.hub.open_caption_settings("readings", language="zh")
        qapp.processEvents()
        assert built.hub.settings._current == "languages"
        assert built.hub.settings.readings_sub.is_expanded()
        assert built.hub.settings.reading is not None
        assert built.hub.settings.reading.isVisible()

        # Emitting all_settings_wanted again collapses Readings and returns to Settings root.
        caption.buttons["settings"].click()
        popover = caption.popover
        assert popover is not None
        row = popover.rows["all_settings"]
        assert isinstance(row, QPushButton)
        row.click()
        qapp.processEvents()
        assert built.hub.window.current == "settings"
        assert built.hub.settings._current == ""
        assert built.hub.settings.rows_box.isVisible()
        assert not built.hub.settings.is_section_expanded("languages")
    finally:
        desktop.close()
        built.close()
        QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)


def test_open_settings_keeps_maximised_main_window_maximised(
    qapp: QApplication,
) -> None:
    """Opening Settings from Languages or a caption window keeps a maximised
    main window maximised instead of calling showNormal()."""
    from PySide6.QtCore import QEvent
    from tests.ui.fakes import FakeAppList, MemorySettingsStore

    from polyglotic_desktop.core.listening.sources import WHOLE_SYSTEM
    from polyglotic_desktop.main import new_interface, wire_caption_windows
    from polyglotic_desktop.ui.app import DesktopApp

    store = MemorySettingsStore(
        {
            "whole_system": True,
            "history_enabled": False,
        }
    )
    desktop = DesktopApp(store, None, FakeAppList())
    built = new_interface(desktop, store, None, per_app=True)
    try:
        wire_caption_windows(built.windows, desktop, lambda: None)
        built.windows.set_captioned([("system", WHOLE_SYSTEM)])
        caption = built.windows.windows["system"]
        caption.hovered = True
        caption._show_band(True)

        hub = built.hub
        hub.window.showMaximized()
        qapp.processEvents()
        assert hub.window.isVisible()
        assert hub.window.isMaximized()

        # Clicking Settings from the Languages page keeps the window maximised.
        hub.window.go_to("learning")
        qapp.processEvents()
        hub.learning.settings_link.click()
        qapp.processEvents()
        assert hub.window.isVisible()
        assert hub.window.isMaximized()
        assert hub.window.current == "settings"
        assert hub.settings._current == ""
        assert hub.settings.rows_box.isVisible()

        # Opening Settings from a caption window's "All caption settings…"
        # while maximised also keeps the window maximised and returns to root.
        hub.settings.show_section("word_links")
        hub.window.go_to("home")
        qapp.processEvents()
        assert hub.window.isMaximized()

        caption.buttons["settings"].click()
        popover = caption.popover
        assert popover is not None
        row = popover.rows["all_settings"]
        assert isinstance(row, QPushButton)
        row.click()
        qapp.processEvents()
        assert hub.window.isVisible()
        assert hub.window.isMaximized()
        assert hub.window.current == "settings"
        assert hub.settings._current == ""
        assert hub.settings.rows_box.isVisible()
        assert not hub.settings.is_section_expanded("words")
    finally:
        desktop.close()
        built.close()
        QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
