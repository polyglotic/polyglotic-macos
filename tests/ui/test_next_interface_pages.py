"""Exercise Words, Account, Settings and Help through the main window's commands."""

import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest
import shiboken6
from PySide6.QtCore import QEvent, QRect, Qt, QTranslator
from PySide6.QtGui import QDesktopServices
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLabel, QPushButton, QWidget
from tests.lexicon.sample import chinese_sample
from tests.ui.fakes import FakeAppList, MemorySettingsStore, chinese_tools, tools_for
from tests.ui.test_cantonese_cards import tools_with

from polyglotic_desktop.connection.session import SessionState, Status
from polyglotic_desktop.core.learning.levels import LinkChoice
from polyglotic_desktop.core.lexicon.chinese import ChineseDictionary
from polyglotic_desktop.core.lexicon.pack_download import PackProgress, Problem, Step
from polyglotic_desktop.core.listening.display import ReadingSystem
from polyglotic_desktop.core.listening.line_keys import LineKey
from polyglotic_desktop.core.listening.sources import MIC
from polyglotic_desktop.core.shared import Level
from polyglotic_desktop.main import Hub, PackDelivery, Panels, pack_reader
from polyglotic_desktop.main.qt_listener import QtListener
from polyglotic_desktop.ui.app import DesktopApp
from polyglotic_desktop.ui.learning import LearningTools
from polyglotic_desktop.ui_next.account_page import AccountPage
from polyglotic_desktop.ui_next.caption_windows import CaptionWindows
from polyglotic_desktop.ui_next.help_page import HelpPage
from polyglotic_desktop.ui_next.kit import style
from polyglotic_desktop.ui_next.learning_page import LearningPage
from polyglotic_desktop.ui_next.settings_page import SettingsPage
from polyglotic_desktop.ui_next.views.placement import Rect
from polyglotic_desktop.ui_next.words_page import WordsPage


@pytest.fixture
def hub(qapp: QApplication) -> Iterator[tuple[DesktopApp, Hub]]:
    tools = tools_for(ChineseDictionary(chinese_sample()), "hsk-2025")
    store = MemorySettingsStore({"apps": ["Web Browser"], "targets": ["en"]})
    with _build_hub(tools, store) as built:
        yield built


@contextmanager
def _build_hub(
    tools: LearningTools, store: MemorySettingsStore
) -> Iterator[tuple[DesktopApp, Hub]]:
    desktop = DesktopApp(store, tools, FakeAppList())
    windows = CaptionWindows(
        store, MIC, lambda: [Rect(0, 0, 1920, 1040)], learner=tools
    )
    assert desktop.apps is not None
    built = Hub(desktop, windows, Panels(desktop.settings, windows), desktop.apps, True)
    try:
        yield desktop, built
    finally:
        built.window.keep_in_tray = False
        built.window.close()
        built.window.deleteLater()  # not left to outlive the application
        windows.close()
        desktop.close()
        QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)


@contextmanager
def _no_slot_errors() -> Iterator[None]:
    errors: list[BaseException] = []
    previous = sys.excepthook
    try:
        sys.excepthook = lambda _type, error, _tb: errors.append(error)
        yield
    finally:
        sys.excepthook = previous
    assert errors == []


def test_settings_source_can_close_before_the_shortcuts_card(
    qapp: QApplication,
) -> None:
    qapp.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    with _no_slot_errors():
        with _build_hub(chinese_tools(), MemorySettingsStore()) as (desktop, built):
            settings = desktop.settings
            card = built.settings.hotkeys_card
            settings.deleteLater()
            qapp.sendPostedEvents(settings, QEvent.Type.DeferredDelete)
            assert not shiboken6.isValid(settings)
            assert shiboken6.isValid(card)
        assert not shiboken6.isValid(built.window)
        assert not shiboken6.isValid(card)


def test_shortcuts_card_detaches_while_settings_remain_live(
    qapp: QApplication, hub: tuple[DesktopApp, Hub]
) -> None:
    desktop, built = hub
    settings = desktop.settings
    card = built.settings.hotkeys_card
    keys = built.windows.local_keys
    with _no_slot_errors():
        assert card.line_switch.switch.isChecked()
        assert keys.line_key_label(LineKey.SAVE)
        settings.update(line_keys_on=False)
        assert not card.line_switch.switch.isChecked()
        assert keys.line_key_label(LineKey.SAVE) == ""

        card.deleteLater()
        qapp.sendPostedEvents(card, QEvent.Type.DeferredDelete)
        assert not shiboken6.isValid(card)
        assert shiboken6.isValid(settings)
        settings.update(line_keys_on=True)
        assert settings.value.line_keys_on
    # A stale subscriber would refresh the bindings before touching the dead card.
    assert keys.line_key_label(LineKey.SAVE) == ""


class LanguagesTranslator(QTranslator):
    def translate(
        self,
        context: str,
        sourceText: str,
        disambiguation: str | None = None,
        n: int = -1,
    ) -> str:
        if (context, sourceText) == ("MainWindow", "Languages"):
            return "Sprachen"
        return sourceText


def _rect_in(widget: QWidget, ancestor: QWidget) -> QRect:
    return widget.rect().translated(widget.mapTo(ancestor, widget.rect().topLeft()))


def test_tray_hotkey_settings_shows_conflicts_below_open_word_links(
    qapp: QApplication, hub: tuple[DesktopApp, Hub]
) -> None:
    _, built = hub
    built.show(picker=False)
    built.window.resize(1300, 962)
    built.window.nav_buttons["settings"].click()
    page = built.settings
    words = page.findChild(QPushButton, "settings.group.words")
    assert words is not None
    words.click()
    page.ensureWidgetVisible(page.word_links)
    assert page.word_links.word_links.isVisible()
    page.show_hotkeys({}, {"pause"}, alternatives={"pause": ("ctrl+alt+shift+p", "f9")})
    qapp.processEvents()

    built.open_hotkeys_settings()
    qapp.processEvents()

    pause_key = page.hotkeys_card.lines["pause"].box
    assert not pause_key.visibleRegion().isEmpty()


def test_languages_sidebar_and_visible_page_share_a_heading(qapp: QApplication) -> None:
    translator = LanguagesTranslator()
    qapp.installTranslator(translator)
    try:
        tools = tools_for(ChineseDictionary(chinese_sample()), "hsk-2025")
        with _build_hub(tools, MemorySettingsStore({})) as (_, built):
            window = built.window
            window.show()
            sidebar = window.nav_buttons["learning"]
            sidebar.click()
            qapp.processEvents()

            page = built.learning
            heading = page.findChild(QLabel, "PageTitle")
            assert window.current == "learning" and page.isVisible()
            assert sidebar.isVisible() and sidebar.text() == "Sprachen"
            assert heading is not None and not heading.visibleRegion().isEmpty()
            grab = window.grab()
            assert (
                not grab.isNull()
                and grab.deviceIndependentSize().toSize() == window.size()
            )
            assert heading.text() == sidebar.text()
    finally:
        qapp.removeTranslator(translator)


@pytest.mark.row(65)
def test_languages_readings_opens_caption_settings_and_keeps_the_choice(
    qapp: QApplication,
) -> None:
    store = MemorySettingsStore({"learning": "zh"})
    tools = tools_for(ChineseDictionary(chinese_sample()), "hsk-2025")

    def open_zhuyin_button(built: Hub) -> QPushButton:
        built.window.show()
        built.window.nav_buttons["learning"].click()
        chinese = built.learning.card("zh")
        assert chinese is not None and chinese.readings is not None
        assert chinese.readings.text() == "Readings"
        assert chinese.readings_settings is not None
        built.learning.ensureWidgetVisible(chinese.more)
        qapp.processEvents()
        assert not chinese.more.visibleRegion().isEmpty()
        QTest.mouseClick(chinese.more, Qt.MouseButton.LeftButton)
        qapp.processEvents()
        assert chinese.menu.isVisible()
        rect = chinese.menu.actionGeometry(chinese.readings_settings)
        assert rect.isValid()
        QTest.mouseClick(chinese.menu, Qt.MouseButton.LeftButton, pos=rect.center())
        qapp.processEvents()
        assert built.window.current == "settings"
        assert built.settings.is_section_expanded("languages")
        assert built.settings.readings_sub.is_expanded()
        assert built.settings.reading is not None and built.settings.reading.isVisible()
        assert not built.settings.word_links.isVisible()
        zhuyin = built.settings.reading.reading_system.button_for(ReadingSystem.ZHUYIN)
        assert zhuyin is not None
        built.settings.ensureWidgetVisible(zhuyin)
        qapp.processEvents()
        assert not zhuyin.visibleRegion().isEmpty()
        return zhuyin

    with _build_hub(tools, store) as (_, built):
        zhuyin = open_zhuyin_button(built)
        assert not zhuyin.isChecked()
        zhuyin.click()
        assert zhuyin.isChecked()
        QTest.qWait(600)
        assert store.load()["reading_system"] == "zhuyin"

        built.window.nav_buttons["settings"].click()
        words = built.settings.findChild(QPushButton, "settings.group.words")
        assert words is not None
        words.click()
        links = built.settings.word_links
        built.settings.ensureWidgetVisible(links)
        qapp.processEvents()
        assert links.isVisible() and not built.settings.is_section_expanded("languages")
        choice = links.coverage.button_for(LinkChoice.PAST_KNOWN)
        assert choice is not None
        built.settings.ensureWidgetVisible(choice)
        qapp.processEvents()
        assert not choice.visibleRegion().isEmpty()
        choice.click()
        QTest.qWait(600)
        assert store.load()["word_link_coverage"] == LinkChoice.PAST_KNOWN.value

    with _build_hub(tools, store) as (_, reopened):
        assert open_zhuyin_button(reopened).isChecked()
        reopened.window.nav_buttons["settings"].click()
        assert reopened.settings.word_links.coverage.value() is LinkChoice.PAST_KNOWN


@pytest.fixture
def open_pack_learner(
    cantonese_pack: Path, memory_learning_data: Path
) -> Iterator[LearningTools]:
    yield from tools_with(cantonese_pack, memory_learning_data, ("yue",))


@pytest.mark.row(65)
@pytest.mark.row(66)
def test_the_visible_languages_card_aligns_level_and_dictionary_when_roomy(
    qapp: QApplication, tmp_path: Path, open_pack_learner: LearningTools
) -> None:
    store = MemorySettingsStore({"learning": "en"})
    try:
        with _build_hub(open_pack_learner, store) as (desktop, built):
            packs = PackDelivery(
                tmp_path / "packs", open_pack_learner.basic, "en", pack_reader("0.2.0")
            )
            packs.progress["yue"] = PackProgress(
                "yue",
                Step.DOWNLOADING,
                4_500_000,
                13_131_253,
                tries=1,
                seconds_left=140.0,
            )
            built.use_packs(packs)
            desktop.settings.update(also_learning=("yue",))
            window = built.window
            window.resize(1440, 1000)
            window.show()
            window.nav_buttons["learning"].click()
            page = built.learning
            english = page.card("en")
            card = page.card("yue")
            assert (
                english is not None
                and card is not None
                and card.title is not None
                and card.pack is not None
                and card.change_level is not None
                and card.stop is not None
            )
            english_level = english.findChild(QLabel, "learning.en.level")
            level = card.findChild(QLabel, "learning.yue.level")
            assert english_level is not None and level is not None
            readings = card.findChild(QPushButton, "learning.yue.readings")
            assert readings is not None
            title, pack, change_level, stop = (
                card.title,
                card.pack,
                card.change_level,
                card.stop,
            )
            controls = (level, change_level, pack.said, pack.buttons["cancel"], stop)

            def settle() -> None:
                qapp.processEvents()
                qapp.processEvents()

            page.ensureWidgetVisible(change_level)
            settle()
            assert page.horizontalScrollBar().maximum() == 0
            for widget in controls:
                assert not widget.visibleRegion().isEmpty()

            def assert_compact_rows() -> None:
                title_rect = _rect_in(title, card)
                stop_rect = _rect_in(stop, card)
                assert title_rect.right() < stop_rect.left()
                assert stop_rect.top() <= title_rect.bottom()

                level_button = _rect_in(change_level, card)
                level_text = _rect_in(level, card)
                pack_rect = _rect_in(pack, card)
                gives_rect = _rect_in(card.gives, card)
                assert level_button.right() < pack_rect.left()
                assert level_text.right() < pack_rect.left()
                assert level_text.right() < gives_rect.left()
                assert level_button.top() <= pack_rect.bottom()
                assert pack_rect.top() <= level_button.bottom()
                readings_rect = _rect_in(readings, card)
                assert pack_rect.right() < readings_rect.left()
                assert readings_rect.top() <= pack_rect.bottom()
                assert pack_rect.top() <= readings_rect.bottom()

                en_level_rect = _rect_in(english_level, english)
                en_gives_rect = _rect_in(english.gives, english)
                assert en_level_rect.right() < en_gives_rect.left()
                assert en_gives_rect.top() <= en_level_rect.bottom()

            assert_compact_rows()

            built.settings.text_size.choose("largest")
            settle()
            assert page.horizontalScrollBar().maximum() == 0
            assert_compact_rows()

            window.resize(window.minimumWidth(), window.height())
            settle()
            assert page.horizontalScrollBar().maximum() == 0
            assert _rect_in(pack, card).top() > _rect_in(level, card).bottom()
            assert (
                _rect_in(english.gives, english).top()
                > _rect_in(english_level, english).bottom()
            )

            packs.progress["yue"] = PackProgress(
                "yue", Step.DOWNLOADING, problem=Problem.OFFLINE
            )
            packs.line_changed.emit("yue")
            built.settings.text_size.choose("normal")
            window.resize(window.minimumWidth(), window.height())
            settle()
            assert page.horizontalScrollBar().maximum() == 0
            assert _rect_in(pack, card).top() > _rect_in(change_level, card).bottom()
            retry = pack.buttons["retry"]
            assert not retry.isHidden() and not pack.buttons["cancel"].isHidden()
            for item in (*controls, retry, readings):
                left = item.mapTo(page.viewport(), item.rect().topLeft()).x()
                assert 0 <= left < left + item.width() <= page.viewport().width()
    finally:
        style.use_app_text_size("normal")


def test_the_new_pages_stand_in_for_todays(hub: tuple[DesktopApp, Hub]) -> None:
    from polyglotic_desktop.ui_next.progress import ProgressPage

    _desktop, built = hub
    pages = built.window.pages
    assert isinstance(pages["words"], WordsPage)
    assert isinstance(pages["progress"], ProgressPage)
    assert isinstance(pages["learning"], LearningPage)
    assert isinstance(pages["account"], AccountPage)
    assert isinstance(pages["settings"], SettingsPage)
    assert isinstance(pages["help"], HelpPage)
    assert "transcript" not in pages  # the transcripts are windows of their own
    key_of = {b: k for k, b in built.window.nav_buttons.items()}
    assert [key_of[b] for b in built.window.top_buttons] == [
        "home",
        "words",
        "progress",
        "learning",
        "account",
    ]  # as shown (row 41); `learning` is named Languages, History is off
    assert pages["words"] is built.words
    assert pages["progress"] is built.progress


def test_the_theme_is_todays_setting_both_ways(hub: tuple[DesktopApp, Hub]) -> None:
    """Light or dark is the one theme row (decision 0306): Margin draws for
    every theme name, and a file's Glaze or Signal is kept as it was."""
    desktop, built = hub
    desktop.settings.update(theme="glaze")  # an older build's choice
    built.settings.window_theme.choose("light")
    value = desktop.settings.value
    assert (value.theme, value.window_theme) == ("glaze", "light")
    desktop.settings.update(window_theme="dark")
    assert built.settings.window_theme.value() == "dark"
    assert built.settings.findChild(QWidget, "settings.theme") is None


def test_help_reports_with_the_checks_result(hub: tuple[DesktopApp, Hub]) -> None:
    desktop, built = hub
    reports: list[str] = []
    desktop.check_report_wanted.connect(reports.append)
    built.help.report.click()
    assert len(reports) == 1


def test_help_opens_the_public_help_index(
    hub: tuple[DesktopApp, Hub], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The normal Help route offers the website's complete Help index."""
    _desktop, built = hub
    opened: list[str] = []
    monkeypatch.setattr(
        QDesktopServices, "openUrl", lambda url: opened.append(url.toString())
    )

    built.window.nav_buttons["help"].click()
    built.help.full_help.click()

    assert built.window.current == "help"
    assert opened == ["https://polyglotic.io/help/"]


def test_the_sessions_sign_in_state_reaches_the_new_account_page(
    hub: tuple[DesktopApp, Hub],
) -> None:
    desktop, built = hub
    listener = QtListener(desktop, None, None, built.account)
    built.account.set_signed_in(True)
    listener.status_changed(
        Status(SessionState.LISTENING, account_id="3f9c2a7e-made-up")
    )
    QApplication.processEvents()
    assert "3f9c2a7e" in built.account.account_id.text()


def test_words_follows_learning(hub: tuple[DesktopApp, Hub]) -> None:
    desktop, built = hub
    assert desktop.tools is not None and built.words is not None
    built.window.show()
    built.window.go_to("words")
    built.words.select_tab(1)
    built.words.show_filter.buttons[1].click()  # Unknown
    QApplication.processEvents()
    assert not built.words.words.words.items
    tools = desktop.tools
    tools.vocabulary.set_level(Level("hsk-2025", 6))
    for n in range(3):
        tools.vocabulary.caption_finished(f"c{n}", tools.words_in("我的电脑"), False)
    QApplication.processEvents()
    assert built.words.words.words.items


def test_the_app_text_size_is_the_settings_both_ways_and_applies_at_once(
    hub: tuple[DesktopApp, Hub],
) -> None:
    """Apply a saved text size immediately to open windows."""
    desktop, built = hub
    sizes: list[float] = []
    built.window.text_size_changed.connect(lambda: sizes.append(style.text_scale()))
    try:
        style.use_app_text_size("larger")  # as `main` applies it at start
        desktop.settings.update(window_theme="light")  # another setting changed
        assert style.app_text_size() == 1.45 and sizes == []
        built.settings.text_size.choose("largest")
        assert desktop.settings.value.interface_text_size == "largest"
        assert sizes == [1.75]
        assert "font-size: 23px" in built.window.sidebar.styleSheet()  # 13 px text
        desktop.settings.update(interface_text_size="normal")  # e.g. a settings reset
        assert built.settings.text_size.value() == "normal"
        assert sizes == [1.75, 1.3]
    finally:
        style.use_app_text_size("normal")


def test_words_says_whose_words_until_the_chosen_language_starts(
    hub: tuple[DesktopApp, Hub],
) -> None:
    """Identify the active dictionary when it differs from the selected learning
    language."""
    desktop, built = hub
    assert built.words is not None
    assert built.words.in_use.isHidden()
    desktop.settings.update(learning="en")
    assert not built.words.in_use.isHidden()
    assert built.words.in_use.text() == (
        "These are your Chinese words. English is used from the next time "
        "Polyglotic starts, and keeps its own words."
    )
    desktop.settings.update(learning="zh")
    assert built.words.in_use.isHidden()
