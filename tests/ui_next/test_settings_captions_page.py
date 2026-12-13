"""Settings' eight rows hold what the page still offers; a caption window's
readings and links - its own choices, no row - open from its "All caption
settings..." under the rows' title, with Back to Settings (decision 0306;
REMOVALS.md: "The window keeps ... readings, links"). Every old way in
(`show_section`) lands somewhere and never raises. The rows themselves:
tests/ui_next/test_settings_eight_rows.py; the journey from an old file:
tests/sandbox/test_settings_eight_rows_journey.py."""

import time
from collections.abc import Iterator
from pathlib import Path
from threading import Event

import pytest
import shiboken6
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

MADE: list[SettingsPage] = []
"""The pages a test made, deleted after it (`deleted`)."""


@pytest.fixture(autouse=True)
def deleted() -> Iterator[None]:
    """Each page deleted at the end of its test, its panels with it - not
    left to the interpreter's exit, where a page's panels, still bound to
    their views, crashed Linux's run now and then (exit code 134,
    "malloc_consolidate()": #416's first CI run)."""
    yield
    while MADE:
        page = MADE.pop()
        if shiboken6.isValid(page):
            page.close()
            shiboken6.delete(page)


def page_with(
    look: LookView | None = None, languages: tuple[tuple[str, str], ...] = ()
) -> SettingsPage:
    page = SettingsPage(languages, look=look or LookView(CaptionLook()))
    page.resize(1100, 700)
    MADE.append(page)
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
    """248's section 2.1: a bigger Settings (F11) - a section fits without
    scrolling at the common sizes - where it opens; its minimum is the
    floor, so the learner can make it smaller (polyglotic-hq 586, decision
    0276)."""
    window = MainWindow(QAction("Quit"))
    assert roomy_size() == (960, 680)
    window.fit_to(QRect(0, 0, 2560, 1392))
    assert (window.width(), window.height()) == (1000, 740)  # SIZE, above it
    assert (window.minimumWidth(), window.minimumHeight()) == (760, 520)
    window.keep_in_tray = False
    window.close()


def test_all_caption_settings_ends_every_windows_popover(qapp: QApplication) -> None:
    """ "Look..." is gone (F11); "All caption settings..." takes its place,
    last, in a window's popover and a joined window's own."""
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
    """Word links opens in ordinary Settings. Readings has its own return route."""
    page = page_with()
    page.show()
    qapp.processEvents()
    assert not page.findChildren(ReadingLinesPanel)
    page.show_section("captions")
    qapp.processEvents()
    assert page.rows_box.isVisible() and not page.details.isVisible()
    (links,) = page.findChildren(WordLinksPanel)
    assert links.isVisible()
    page.show_section("readings")
    qapp.processEvents()
    (readings,) = page.findChildren(ReadingLinesPanel)
    assert readings.isVisible() and not links.isVisible()
    page.back_to_rows.click()
    qapp.processEvents()
    assert page.rows_box.isVisible() and not page.details.isVisible()
    assert page.verticalScrollBar().value() == 0


def test_every_old_way_in_lands_and_none_raises(qapp: QApplication) -> None:
    """The old sections' names (a caption window, the tray, Help, the load
    card): readings and links for the window's own choices, the row that
    holds the rest (Hotkeys and Dictation: Keyboard shortcuts; App: App
    language), and the rows for a section that went."""
    page = page_with()
    page.show()
    qapp.processEvents()
    for key in DETAILS:
        page.show_section(key)
        assert page.details.isVisible(), key
    for key in (
        *ROW_ORDER,
        "hotkeys",
        "dictation",
        "app",
        "links",
        "captions",
        "learning",
    ):
        page.show_section(key)
        assert page.rows_box.isVisible() and not page.details.isVisible(), key
    for gone in ("timing", "speech", "lab", "presets", "nowhere"):
        page.show_section(gone)  # never raises: the rows
        assert page.rows_box.isVisible(), gone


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
    """F18: a line under every setting that isn't obvious, read to a screen
    reader too, not repeated on hover (1013; 2890) - 248's section 2.4's
    copy."""
    page = page_with()
    page.show_section("links")
    assert page.word_links is not None
    assert page.word_links.word_links.toolTip() == ""
    assert page.word_links.word_links.accessibleDescription() == (
        "Word links connect matching words in the original and translation. "
        "They appear on hover, with underlines or with arrows."
    )


def test_a_machine_drafted_language_says_so_and_asks(qapp: QApplication) -> None:
    """polyglotic-hq 294 (decision 0087): the app's text in a language no
    native speaker has checked says it's a machine draft, in App language's
    row, with "Tell us what reads wrong" - the feedback form."""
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
    # on a line of its own under the picker: beside it, a long language's
    # words ran past the page at the Largest text size (294's walk)
    picker = page.language_picker.mapTo(page, page.language_picker.rect().bottomLeft())
    note = page.language_wrong.mapTo(page, page.language_wrong.rect().topLeft())
    assert note.y() >= picker.y()
    page.language_wrong.click()
    assert asked == [True]
