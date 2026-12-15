"""Project 2911: Settings' Look destination (row 57), Listening and Sound-card
route (row 58), Search match highlighting and keystroke budget (row 60), and
History's DescribedCombo menus."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from functools import partial
from pathlib import Path

import numpy as np
import pytest
import shiboken6
from PySide6.QtCore import Qt
from PySide6.QtGui import QAction
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (
    QAbstractButton,
    QApplication,
    QLabel,
    QLineEdit,
    QWidget,
)
from tests.budget_judge import Sampled, sampled, within
from tests.ui.fakes import MemorySettingsStore
from tools.recorded_captions import APP, MIC, clause, finished

from polyglotic_desktop.adapters.sqlite_history import SqliteHistory
from polyglotic_desktop.app.transcript_player import (
    PLAYBACK_SPEEDS,
    RecordedSession,
    Stretch,
)
from polyglotic_desktop.core.history import KeepFor, Retention
from polyglotic_desktop.core.listening.captions import Language
from polyglotic_desktop.core.listening.display import LanguageLabel
from polyglotic_desktop.main import Panels
from polyglotic_desktop.perf.budgets import Budget
from polyglotic_desktop.ports.history import SessionHeader
from polyglotic_desktop.ui.settings import AppSettings, Settings
from polyglotic_desktop.ui_next.caption_windows import CaptionWindows
from polyglotic_desktop.ui_next.explain import DescribedCombo
from polyglotic_desktop.ui_next.history_page import HistoryPage
from polyglotic_desktop.ui_next.home import Page
from polyglotic_desktop.ui_next.main_window import MainWindow
from polyglotic_desktop.ui_next.session_playback import SessionPlayback
from polyglotic_desktop.ui_next.settings_groups import (
    LANGUAGE_LABELS,
    language_label_note,
    language_label_words,
)
from polyglotic_desktop.ui_next.settings_page import SettingsPage
from polyglotic_desktop.ui_next.sound_card import SoundCard
from polyglotic_desktop.ui_next.views.caption_window import CaptionLook
from polyglotic_desktop.ui_next.views.panels import (
    LanguagesView,
    LookView,
    SessionLanguages,
)
from polyglotic_desktop.ui_next.views.sound import Sound, SoundView

SEARCH_KEYSTROKE = Budget(
    "settings_search_keystroke", 30.0, "Settings search keystroke to results"
)
"""PARITY row 60: a keystroke to results within 30 ms."""

MADE: list[QWidget] = []


@pytest.fixture(autouse=True)
def deleted() -> Iterator[None]:
    yield
    while MADE:
        made = MADE.pop()
        if shiboken6.isValid(made):
            made.close()
            shiboken6.delete(made)


class _FakeSoundCommands:
    def set_speaker_device(self, device: str | None) -> None:
        return None

    def set_mic_device(self, device: str | None) -> None:
        return None

    def set_my_speech(self, on: bool) -> None:
        return None

    def look_for_devices(self, found: object) -> None:
        return None

    def mic_peak(self) -> float | None:
        return None


def _home_with_sound() -> tuple[Page, SoundCard]:
    home = Page("Home")
    # Put tall filler above Sound so scrolling is exercised too.
    filler = QWidget()
    filler.setMinimumHeight(900)
    home.content.addWidget(filler)
    sound = SoundCard(SoundView(Sound(), _FakeSoundCommands()))
    home.content.addWidget(sound)
    return home, sound


def _window(
    qapp: QApplication,
    *,
    look: LookView | None = None,
    session_languages: LanguagesView | None = None,
) -> tuple[MainWindow, SettingsPage, SoundCard]:
    home, sound = _home_with_sound()
    page = SettingsPage(
        [("de", "Deutsch")],
        look=look or LookView(CaptionLook()),
        session_languages=session_languages or LanguagesView(SessionLanguages()),
    )
    window = MainWindow(QAction("Quit"))
    MADE.append(window)
    window.add_page("home", "Home", home)
    window.add_page("learning", "Languages", QWidget())
    window.add_page("settings", "Settings", page, "foot")
    window.resize(1100, 740)
    window.show()
    window.go_to("settings")
    qapp.processEvents()
    return window, page, sound


@pytest.mark.row(57)
def test_look_destination_offers_three_language_label_choices_with_descriptions(
    qapp: QApplication,
) -> None:
    """Row 57: Look is a named destination with On a change, Always, Never."""
    _window_ref, page, _sound = _window(qapp)
    look_button = page.findChild(QAbstractButton, "settings.group.look")
    assert look_button is not None and look_button.isVisible()
    QTest.mouseClick(look_button, Qt.MouseButton.LeftButton)
    qapp.processEvents()

    assert page.rows["caption_contrast"].isVisible()
    assert page.rows["language_label"].isVisible()
    combo = page.language_label
    assert isinstance(combo, DescribedCombo)
    assert [combo.itemText(i) for i in range(combo.count())] == [
        language_label_words(choice) for choice in LANGUAGE_LABELS
    ]
    assert [combo.itemData(i) for i in range(combo.count())] == list(LANGUAGE_LABELS)
    combo.showPopup()
    view = combo.view()
    assert view.isVisible() and combo.note.isVisible()
    assert language_label_note(LanguageLabel.ON_CHANGE) in combo.note.text()
    assert not combo.note.frameGeometry().intersects(view.window().frameGeometry())

    QTest.keyClick(view, Qt.Key.Key_Down)
    assert language_label_note(LanguageLabel.ALWAYS) in combo.note.text()
    QTest.keyClick(view, Qt.Key.Key_Down)
    assert language_label_note(LanguageLabel.NEVER) in combo.note.text()
    combo.hidePopup()
    assert not combo.note.isVisible()


@pytest.mark.row(57)
def test_caption_window_follows_all_three_language_label_choices(
    qapp: QApplication,
) -> None:
    """Row 57 production path: choosing in Look updates CaptionWindow labels and saves."""
    store = MemorySettingsStore({})
    settings = Settings(store)
    windows = CaptionWindows(None, MIC)
    try:
        windows.set_captioned([("Video Player", APP)])
        panels = Panels(settings, windows)
        _win, page, _sound = _window(qapp, look=panels.look)
        page.show_section("look")
        qapp.processEvents()
        shown = windows.windows["Video Player"]

        for n, code in enumerate(("zh", "zh", "en", "en")):
            shown.view.apply(
                finished(
                    f"l{n}",
                    clause(f"line {n}", f"line {n}"),
                    language=Language(code),
                )
            )
        shown.apply_changed(new_caption=True)

        def labels() -> list[bool]:
            return [bool(line.label) for line in shown.view.lines]

        # Default: On a change
        assert labels() == [True, False, True, False]

        # Always
        always_idx = page.language_label.findData(LanguageLabel.ALWAYS)
        page.language_label.setCurrentIndex(always_idx)
        page.language_label.activated.emit(always_idx)
        assert labels() == [True, True, True, True]

        # Never
        never_idx = page.language_label.findData(LanguageLabel.NEVER)
        page.language_label.setCurrentIndex(never_idx)
        page.language_label.activated.emit(never_idx)
        assert labels() == [False, False, False, False]

        panels.save_look()
        assert Settings(store).value.language_label == LanguageLabel.NEVER.value
    finally:
        windows.close()


@pytest.mark.row(57)
def test_stored_show_language_false_migrates_without_losing_old_key() -> None:
    """RULES #8 add-only schema: old show_language=False reads as Never and stays on disk."""
    store = MemorySettingsStore({"show_language": False})
    settings = Settings(store)
    assert settings.value.language_label == LanguageLabel.NEVER.value
    assert settings.value.show_language is False

    settings.update(language_label=LanguageLabel.ALWAYS.value)
    assert store.values["language_label"] == "always"
    assert store.values["show_language"] is False
    assert AppSettings.from_stored(store.values).language_label == "always"


def test_listening_page_routes_to_home_sound_card_and_sets_mandarin_script(
    qapp: QApplication,
) -> None:
    """Row 58: Listening links to Home's Sound card and holds Show Mandarin in."""
    languages = LanguagesView(SessionLanguages())
    window, page, sound = _window(qapp, session_languages=languages)
    listening = page.findChild(QAbstractButton, "settings.group.listening")
    assert listening is not None and listening.isVisible()
    QTest.mouseClick(listening, Qt.MouseButton.LeftButton)
    qapp.processEvents()

    assert page.listening_card.isVisible()
    assert page.listening_card.mandarin_script is not None
    trad = page.listening_card.mandarin_script.button_for(True)
    assert trad is not None
    QTest.mouseClick(trad, Qt.MouseButton.LeftButton)
    assert languages.value.traditional is True

    QTest.mouseClick(page.listening_card.open_sound, Qt.MouseButton.LeftButton)
    qapp.processEvents()
    assert window.current == "home"
    assert sound.speakers.hasFocus()


@pytest.mark.row(62)
@pytest.mark.parametrize(
    ("query", "result_key", "target_name"),
    [
        ("speakers", "speakers", "sound.speakers"),
        ("microphone", "microphone", "sound.mics"),
        ("my speech", "own_speech", "sound.my_speech"),
    ],
)
def test_search_routes_directly_to_home_sound_card_controls(
    qapp: QApplication, query: str, result_key: str, target_name: str
) -> None:
    """Row 58: Search results for Speakers, Microphone and What you say land on Home's Sound card."""
    window, page, sound = _window(qapp)
    field = page.findChild(QLineEdit, "settings.search")
    assert field is not None
    field.setFocus()
    QTest.keyClicks(field, query)
    result = page.findChild(QAbstractButton, f"settings.result.{result_key}")
    assert result is not None and result.isVisible()
    QTest.mouseClick(result, Qt.MouseButton.LeftButton)
    qapp.processEvents()
    assert window.current == "home"
    target = sound.findChild(QWidget, target_name)
    assert target is not None and target.hasFocus()


def test_app_holds_no_transcript_rows_and_lab_stays_retired(
    qapp: QApplication,
) -> None:
    """Row 58: App has no transcript controls, Sessions owns history/audio, Lab stays retired."""
    _win, page, _sound = _window(qapp)
    page.show_section("app_language")
    qapp.processEvents()
    app_texts = " ".join(
        lbl.text() for lbl in page.findChildren(QLabel) if lbl.isVisible()
    )
    assert "Ask to save a transcript" not in app_texts
    assert "A transcript shows" not in app_texts

    page.show_section("lab")
    qapp.processEvents()
    assert not page.back_to_rows.isVisible()
    assert page.findChild(QAbstractButton, "settings.group.lab") is None


@pytest.mark.row(60)
def test_search_highlights_matches_and_shows_location_and_value(
    qapp: QApplication,
) -> None:
    """Row 60: Search marks the match in the name and shows where it lives and its value."""
    _win, page, _sound = _window(qapp)
    field = page.findChild(QLineEdit, "settings.search")
    assert field is not None
    field.setFocus()
    QTest.keyClicks(field, "keep")
    result = page.findChild(QAbstractButton, "settings.result.keep_sessions")
    assert result is not None and result.isVisible()
    title = result.findChild(QLabel, "settings.result.title")
    where = result.findChild(QLabel, "settings.result.where")
    value = result.findChild(QLabel, "settings.result.value")
    assert title is not None and where is not None and value is not None
    assert "background-color:" in title.text() and ">Keep</span>" in title.text()
    assert where.text() == "Settings › Sessions"
    assert value.text() == "Until you delete them"

    # Outside non-clickable setting also marks matches and shows location
    field.clear()
    QTest.keyClicks(field, "side panel")
    outside = page.findChild(QLabel, "settings.result.side_panel_position")
    assert outside is not None and outside.isVisible()
    assert "background-color:" in outside.text()
    assert "Drag it: each caption window keeps its own" in outside.text()


@pytest.mark.row(60)
@pytest.mark.timing
def test_search_keystrokes_within_30_ms(qapp: QApplication) -> None:
    """Row 60: each keystroke filters and highlights results within 30 ms."""
    _win, page, _sound = _window(qapp)
    field = page.findChild(QLineEdit, "settings.search")
    assert field is not None
    field.setFocus()

    def take() -> Sampled:
        field.clear()
        qapp.processEvents()
        steps = [
            partial(QTest.keyClick, field, key)
            for key in (
                Qt.Key.Key_K,
                Qt.Key.Key_E,
                Qt.Key.Key_E,
                Qt.Key.Key_P,
                Qt.Key.Key_Space,
                Qt.Key.Key_S,
            )
        ]
        return sampled(qapp, steps, warm=False)

    within(SEARCH_KEYSTROKE, take)


@pytest.mark.row(48)
def test_history_keep_for_menu_explains_each_choice_beside_the_open_list(
    qapp: QApplication, tmp_path: Path
) -> None:
    """History's Keep sessions menu uses DescribedCombo, as Settings' does."""
    now = datetime(2026, 12, 11, 9, 0, tzinfo=UTC)
    archive = SqliteHistory(tmp_path / "history.db", rules=Retention(), now=now)
    archive.add_session(
        SessionHeader(
            id="s1",
            started_at=now.isoformat(),
            ended_at=now.isoformat(),
            app_category="video",
            source_id="player",
            languages="ja,en",
            title="Lesson",
            notes="",
            keep=False,
        )
    )
    page = HistoryPage(archive, retention=Retention(KeepFor.FOREVER), now=now)
    MADE.append(page)
    page.resize(900, 700)
    page.show()
    qapp.processEvents()
    try:
        QTest.mouseClick(page.change, Qt.MouseButton.LeftButton)
        combo = page.keep_for
        assert isinstance(combo, DescribedCombo)
        assert combo.isVisible()
        notes = [combo.note_for(i) for i in range(combo.count())]
        assert len(notes) == 3 and all(notes) and len(set(notes)) == 3
        assert combo.accessibleDescription() == notes[0]

        combo.showPopup()
        view = combo.view()
        assert view.isVisible() and combo.note.isVisible()
        assert notes[0] in combo.note.text()
        assert not combo.note.frameGeometry().intersects(view.window().frameGeometry())

        QTest.keyClick(view, Qt.Key.Key_Down)
        assert notes[1] in combo.note.text()
        assert not combo.note.frameGeometry().intersects(view.window().frameGeometry())

        QTest.keyClick(view, Qt.Key.Key_Down)
        assert notes[2] in combo.note.text()
        combo.hidePopup()
        assert not combo.note.isVisible()
    finally:
        archive.close()


def test_session_playback_speed_menu_explains_each_choice_beside_the_open_list(
    qapp: QApplication,
) -> None:
    """History's SessionPlayback speed menu uses DescribedCombo."""
    audio = RecordedSession(
        stretches=(
            Stretch(
                "player",
                0.0,
                16_000,
                16_000 * 60,
                lambda _offset, count: np.zeros(count, dtype=np.float32),
            ),
        ),
        output_rate=16_000,
        encoded_bytes=1024,
    )

    class _Speaker:
        def play_clip(
            self,
            load: object,
            sounding: object,
            ended: object,
            fallback: object = None,
        ) -> None:
            return None

        def stop(self) -> None:
            return None

    playback = SessionPlayback(audio, _Speaker(), lambda *_: None)
    MADE.append(playback)
    playback.resize(700, 120)
    playback.show()
    qapp.processEvents()

    combo = playback.speed
    assert isinstance(combo, DescribedCombo)
    notes = [combo.note_for(i) for i in range(combo.count())]
    assert (
        len(notes) == len(PLAYBACK_SPEEDS)
        and all(notes)
        and len(set(notes)) == len(notes)
    )
    normal_idx = combo.findData(1.0)
    assert combo.accessibleDescription() == notes[normal_idx]

    combo.showPopup()
    view = combo.view()
    assert view.isVisible() and combo.note.isVisible()
    assert notes[normal_idx] in combo.note.text()
    assert not combo.note.frameGeometry().intersects(view.window().frameGeometry())

    QTest.keyClick(view, Qt.Key.Key_Down)
    assert notes[normal_idx + 1] in combo.note.text()
    combo.hidePopup()
    assert not combo.note.isVisible()
