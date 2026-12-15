"""Project 2944 (2908 Unit 7): Settings completeness across PARITY rows
42, 44, 46, 47, 55, 61, 63 and 64.

Each parity row has a dedicated test that fails on the base commit (`a1561b44d`).
"""

from __future__ import annotations

import gc
from collections.abc import Iterator
from functools import partial

import pytest
import shiboken6
from PySide6.QtCore import Qt, QTranslator
from PySide6.QtGui import QAction
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (
    QAbstractButton,
    QApplication,
    QLabel,
    QLineEdit,
    QWidget,
)
from tests.budget_judge import Sampled, timed, within
from tests.ui.fakes import MemorySettingsStore

from polyglotic_desktop.core.learning.levels import LINKS_FROM, LinkChoice
from polyglotic_desktop.core.listening.display import JapaneseReading, WordLinks
from polyglotic_desktop.perf.budgets import Budget
from polyglotic_desktop.ui.settings import AppSettings, Settings
from polyglotic_desktop.ui_next.explain import DescribedCombo, InfoButton
from polyglotic_desktop.ui_next.home import Page
from polyglotic_desktop.ui_next.main_window import MainWindow
from polyglotic_desktop.ui_next.settings_page import GROUPS, SettingsPage
from polyglotic_desktop.ui_next.sound_card import SoundCard
from polyglotic_desktop.ui_next.views.caption_window import CaptionLook
from polyglotic_desktop.ui_next.views.panels import (
    LanguagesView,
    LookView,
    SessionLanguages,
)
from polyglotic_desktop.ui_next.views.sound import Sound, SoundView

WARM_RESULT_OPENED = Budget(
    "settings_result_opened_warm",
    16.0,
    "A warm Settings result opened: landed and lit",
)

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


def _window(
    qapp: QApplication,
    *,
    look: LookView | None = None,
) -> tuple[MainWindow, SettingsPage, SoundCard]:
    home = Page("Home")
    sound = SoundCard(SoundView(Sound(), _FakeSoundCommands()))
    home.content.addWidget(sound)
    page = SettingsPage(
        [("en", "English"), ("de", "Deutsch"), ("ja", "日本語")],
        look=look or LookView(CaptionLook()),
        session_languages=LanguagesView(SessionLanguages()),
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


def _search(page: SettingsPage, text: str) -> QLineEdit:
    field = page.findChild(QLineEdit, "settings.search")
    assert field is not None
    field.setFocus()
    field.clear()
    QTest.keyClicks(field, text)
    return field


def _group_summary(page: SettingsPage, group: str) -> str:
    button = page.findChild(QAbstractButton, f"settings.group.{group}")
    assert button is not None
    summary = button.findChild(QLabel, "settings.group.summary")
    assert summary is not None
    return summary.text()


@pytest.mark.row(42)
def test_row_42_everyday_landing_has_contrast_info_and_defaults(
    qapp: QApplication,
) -> None:
    """Row 42 (#settings:everyday): contrast row carries its ⓘ with default and
    range; Japanese readings default to Both and use clear choice names."""
    _win, page, _sound = _window(qapp)
    info = page.findChild(InfoButton, "settings.contrast_info")
    assert info is not None and info.isVisible()
    assert "-100" in info.accessibleDescription()
    assert "100" in info.accessibleDescription()
    assert "Standard" in info.accessibleDescription()

    defaults = AppSettings()
    assert defaults.caption_contrast == 0
    assert defaults.japanese_reading == JapaneseReading.BOTH.value
    assert defaults.word_links == WordLinks.ARROWS.value
    assert defaults.word_link_coverage == LinkChoice.EVERY.value
    assert defaults.side_panel_tab == "saved"
    assert defaults.second_language_of("ja") == "en"
    assert defaults.second_language_of("en") is None


@pytest.mark.row(44)
def test_row_44_everyday_app_language_menu_uses_described_combo(
    qapp: QApplication,
) -> None:
    """Row 44 (#settings:everyday:menu): Everyday's App language picker is a
    DescribedCombo explaining each highlighted choice beside the open menu."""
    from polyglotic_desktop.ui_next.settings_groups import interface_language_note

    _win, page, _sound = _window(qapp)
    combo = page.language_picker
    assert isinstance(combo, DescribedCombo)
    assert combo.isVisible()
    assert combo.toolTip() == ""

    combo.setCurrentIndex(0)
    combo.showPopup()
    view = combo.view()
    assert view.isVisible() and combo.note.isVisible()
    assert interface_language_note("") in combo.note.text()
    assert not combo.note.frameGeometry().intersects(view.window().frameGeometry())

    QTest.keyClick(view, Qt.Key.Key_Down)
    assert combo.note.isVisible()
    assert interface_language_note("en") in combo.note.text()
    assert not combo.note.frameGeometry().intersects(view.window().frameGeometry())

    combo.hidePopup()
    assert not combo.note.isVisible()


def test_row_46_more_list_reconciles_groups_and_live_summaries(
    qapp: QApplication,
) -> None:
    """Row 46 (The More list): retired #325 groups stay absent; Readings and
    Words summaries track japanese_reading and word_link_coverage live."""
    assert GROUPS == (
        "app",
        "look",
        "words",
        "listening",
        "keys",
        "sessions",
        "readings",
    )
    for retired in ("presets", "timing", "video", "lab"):
        assert retired not in GROUPS

    look = LookView(
        CaptionLook(
            reading_lines=(),
            japanese_reading=JapaneseReading.BOTH,
            word_links=WordLinks.ARROWS,
            word_link_coverage=LinkChoice.EVERY,
        )
    )
    _win, page, _sound = _window(qapp, look=look)

    # Readings must report on when Japanese readings are active even if reading_lines is empty.
    assert _group_summary(page, "readings") == "Readings on"
    look.set_japanese_reading(JapaneseReading.OFF)
    assert _group_summary(page, "readings") == "Readings off"

    # Words summary must follow coverage as well as style.
    assert _group_summary(page, "words") == "Word links · Arrows"
    look.set_word_link_coverage(LinkChoice.PAST_KNOWN)
    assert _group_summary(page, "words") == "Word links · Arrows · Beyond your level"
    look.set_word_link_coverage(LinkChoice.OFF)
    assert _group_summary(page, "words") == "Word links · Off"


@pytest.mark.row(47)
def test_row_47_sessions_has_side_panel_tab_and_truthful_own_speech_without_call_copy(
    qapp: QApplication,
) -> None:
    """Row 47 (#settings:sessions): Side panel default tab (DescribedCombo + ⓘ)
    and truthful Your own speech explanation routing to Home Sound, no call copy."""
    from polyglotic_desktop.ui.settings import SIDE_PANEL_TABS
    from polyglotic_desktop.ui_next.settings_groups import (
        side_panel_tab_note,
        side_panel_tab_words,
    )

    window, page, sound = _window(qapp)
    page.show_section("sessions")
    qapp.processEvents()

    combo = page.sessions_extras.side_panel_tab
    assert isinstance(combo, DescribedCombo) and combo.isVisible()
    assert [combo.itemData(i) for i in range(combo.count())] == list(SIDE_PANEL_TABS)
    assert [combo.itemText(i) for i in range(combo.count())] == [
        side_panel_tab_words(t) for t in SIDE_PANEL_TABS
    ]

    # Verify DescribedCombo beside-list explanation and persistence codec.
    combo.showPopup()
    view = combo.view()
    assert view.isVisible() and combo.note.isVisible()
    assert side_panel_tab_note("saved") in combo.note.text()
    assert not combo.note.frameGeometry().intersects(view.window().frameGeometry())
    combo.hidePopup()

    chosen: list[str] = []
    page.side_panel_tab_chosen.connect(chosen.append)
    words_idx = combo.findData("words")
    combo.setCurrentIndex(words_idx)
    combo.activated.emit(words_idx)
    assert chosen == ["words"]

    store = MemorySettingsStore({})
    settings = Settings(store)
    settings.update(side_panel_tab=chosen[0])
    assert Settings(store).value.side_panel_tab == "words"

    # Verify InfoButtons and truthful own-speech copy with zero call references.
    panel_info = page.sessions_extras.side_panel_info
    own_info = page.sessions_extras.own_speech_info
    assert panel_info.isVisible() and own_info.isVisible()
    sessions_text = " ".join(
        lbl.text() for lbl in page.sessions_extras.findChildren(QLabel)
    )
    combined = (
        sessions_text
        + " "
        + panel_info.accessibleDescription()
        + " "
        + own_info.accessibleDescription()
    ).lower()
    assert "call" not in combined
    assert "keep sessions" in combined

    # Clicking Open Sound on Home lands directly on Home's Show my speech control.
    window.activateWindow()
    QTest.mouseClick(page.sessions_extras.open_sound, Qt.MouseButton.LeftButton)
    qapp.processEvents()
    assert window.current == "home"
    assert sound.my_speech.switch.hasFocus()


@pytest.mark.row(55)
def test_row_55_words_groups_link_limits_readings_and_new_words_together(
    qapp: QApplication,
) -> None:
    """Row 55: Word links, per-language limits and the live Readings summary
    stay together without a separate New words explanation."""
    look = LookView(
        CaptionLook(
            reading_lines=("zh",),
            japanese_reading=JapaneseReading.BOTH,
        )
    )
    _win, page, _sound = _window(qapp, look=look)
    page.show_language_link_limits([("zh", 2000), ("ja", None)])
    page.show_section("words")
    qapp.processEvents()

    wl = page.word_links
    assert wl.coverage_info.isVisible()
    assert wl.link_limits_row.isVisible() and wl.link_limits_info.isVisible()
    assert wl.readings_row.isVisible() and wl.readings_info.isVisible()
    assert wl.coverage.isVisible() and wl.word_links.isVisible()
    assert wl.findChild(QWidget, "look.new_words") is None
    assert wl.findChild(QWidget, "look.new_words_info") is None
    assert "2" in wl.readings_summary.text()

    # Per-language DescribedCombo offers Your level + LINKS_FROM choices and emits changes.
    zh_combo = wl.link_limit_combos["zh"]
    assert isinstance(zh_combo, DescribedCombo) and zh_combo.isVisible()
    assert zh_combo.currentData() == 2000
    assert [zh_combo.itemData(i) for i in range(zh_combo.count())] == [
        None,
        *LINKS_FROM,
    ]
    emitted: list[tuple[str, object]] = []
    page.language_link_limit_chosen.connect(
        lambda code, lim: emitted.append((code, lim))
    )
    idx_5000 = zh_combo.findData(5000)
    zh_combo.setCurrentIndex(idx_5000)
    zh_combo.activated.emit(idx_5000)
    assert emitted == [("zh", 5000)]

    # Reading options button inside Words opens Readings directly.
    QTest.mouseClick(wl.open_readings, Qt.MouseButton.LeftButton)
    qapp.processEvents()
    assert page.reading is not None and page.reading.isVisible()


class _PaceAndNewWordsTranslator(QTranslator):
    def __init__(self, pace_source: str, new_words_source: str) -> None:
        super().__init__()
        self._pace_source = pace_source
        self._new_words_source = new_words_source

    def translate(
        self,
        context: str,
        source: str,
        disambiguation: str | None = None,
        n: int = -1,
    ) -> str:
        if context == "Settings" and source == self._pace_source:
            return "sprechtempo-test"
        if context == "Settings" and source == self._new_words_source:
            return "neuewoerter-test"
        return source


@pytest.mark.row(61)
def test_row_61_search_finds_pace_wpm_and_new_words_by_english_and_translated_synonyms(
    qapp: QApplication,
) -> None:
    """Row 61 (Search: found by another word): Pace/wpm and New words are
    indexed with translated synonyms and open their real destinations."""
    from polyglotic_desktop.ui_next.settings_finder import SEARCH_WORDS

    translator = _PaceAndNewWordsTranslator(
        str(SEARCH_WORDS["pace"]), str(SEARCH_WORDS["new_words"])
    )
    QApplication.installTranslator(translator)
    try:
        window, page, _sound = _window(qapp)
    finally:
        QApplication.removeTranslator(translator)

    for query, key in (
        ("wpm", "pace"),
        ("sprechtempo-test", "pace"),
        ("unfamiliar", "word_links"),
        ("neuewoerter-test", "word_links"),
        ("link limit", "link_limits"),
        ("side panel tab", "side_panel_tab"),
        ("own speech", "sessions_own_speech"),
    ):
        _search(page, query)
        btn = page.findChild(QAbstractButton, f"settings.result.{key}")
        assert btn is not None and btn.isVisible(), (query, key)

    field = _search(page, "neuewoerter-test")
    QTest.keyClick(field, Qt.Key.Key_Return)
    qapp.processEvents()
    assert page.word_links.isVisible() and page.word_links.property("lit")
    assert page.findChild(QWidget, "settings.listening.pace") is None
    field = _search(page, "wpm")
    QTest.keyClick(field, Qt.Key.Key_Return)
    qapp.processEvents()
    assert window.current == "home" and not field.text()


@pytest.mark.row(63)
def test_row_63_search_nothing_found_offers_help_and_return_to_more_settings(
    qapp: QApplication,
) -> None:
    """Row 63 (Search: nothing found): empty search state shows the query,
    Search Help, and Browse all settings returning cleanly to More."""
    _win, page, _sound = _window(qapp)
    # Start inside a group so returning to More is actually tested.
    page.show_section("sessions")
    qapp.processEvents()
    assert page.back_to_rows.isVisible()

    field = _search(page, "completely-unknown-xyz")
    empty = page.findChild(QLabel, "settings.search_empty")
    help_btn = page.findChild(QAbstractButton, "settings.search_help")
    more_btn = page.findChild(QAbstractButton, "settings.search_more")
    assert empty is not None and empty.isVisible()
    assert "completely-unknown-xyz" in empty.text()
    assert help_btn is not None and help_btn.isVisible()
    assert more_btn is not None and more_btn.isVisible()

    QTest.mouseClick(more_btn, Qt.MouseButton.LeftButton)
    qapp.processEvents()
    assert not field.text()
    assert not page.back_to_rows.isVisible()
    sessions_group = page.findChild(QAbstractButton, "settings.group.sessions")
    assert sessions_group is not None and sessions_group.isVisible()


@pytest.mark.row(64)
def test_row_64_readings_listening_and_subrows_light_on_search_and_change_routes(
    qapp: QApplication,
) -> None:
    """Row 64 (A result opened: the row lit): Readings (from Search and from
    Languages' Reading options route), Listening, and all new sub-rows flash lit."""
    _win, page, _sound = _window(qapp)

    # Search -> Readings lights ReadingLinesPanel.
    field = _search(page, "romaji")
    QTest.keyClick(field, Qt.Key.Key_Return)
    qapp.processEvents()
    assert page.reading is not None and page.reading.isVisible()
    assert bool(page.reading.property("lit"))

    # Languages' shared Change route (`focus_reading`) also lands and lights Readings.
    page.show_rows()
    page.show_section("readings")
    page.focus_reading("ja")
    qapp.processEvents()
    assert bool(page.reading.property("lit"))

    # Speech / Listening route lights ListeningCard.
    page.show_section("speech")
    qapp.processEvents()
    assert page.listening_card.isVisible()
    assert bool(page.listening_card.property("lit"))
    assert not bool(page.reading.property("lit"))

    # Word links and each remaining sub-row light on arrival.
    for key, target in (
        ("word_links", page.word_links),
        ("link_limits", page.word_links.link_limits_row),
        ("side_panel_tab", page.sessions_extras.side_panel_row),
        ("sessions_own_speech", page.sessions_extras.own_speech_row),
    ):
        page.show_section(key)
        qapp.processEvents()
        assert target.isVisible(), key
        assert bool(target.property("lit")), key


@pytest.mark.row(64)
@pytest.mark.timing
def test_row_64_warm_result_opened_within_30_ms(qapp: QApplication) -> None:
    """Row 64 warm arrival budget: opening a pre-staged search result after
    warm-up stays <= 16 ms (PARITY.md row 64)."""
    _win, page, _sound = _window(qapp)
    field = page.findChild(QLineEdit, "settings.search")
    assert field is not None
    click_return = partial(QTest.keyClick, field, Qt.Key.Key_Return)

    def stage_and_open() -> float:
        page.show_rows()
        field.setFocus()
        field.setText("side panel tab")
        qapp.processEvents()
        elapsed = timed(qapp, click_return)
        assert page.sessions_extras.side_panel_row.isVisible()
        assert bool(page.sessions_extras.side_panel_row.property("lit"))
        return elapsed

    def take() -> Sampled:
        collecting = gc.isenabled()
        gc.disable()
        try:
            warm_up = (stage_and_open(),)
            runs = tuple(stage_and_open() for _ in range(5))
        finally:
            if collecting:
                gc.enable()
        return Sampled(runs, warm_up)

    within(WARM_RESULT_OPENED, take)
