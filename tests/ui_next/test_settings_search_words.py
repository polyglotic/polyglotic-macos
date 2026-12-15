"""Settings' search by other words, in the app's language, and settings that
live elsewhere said where (2890; PARITY rows 61 and 62)."""

import os
import subprocess
import sys
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
import shiboken6
from PySide6.QtCore import QLocale, Qt, QTranslator
from PySide6.QtGui import QAction
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (
    QAbstractButton,
    QApplication,
    QLabel,
    QLineEdit,
    QWidget,
)

from polyglotic_desktop.ui import interface_language
from polyglotic_desktop.ui_next.main_window import MainWindow
from polyglotic_desktop.ui_next.settings_page import SettingsPage, search_words
from polyglotic_desktop.ui_next.views.caption_window import CaptionLook
from polyglotic_desktop.ui_next.views.panels import (
    LanguagesView,
    LookView,
    SessionLanguages,
)

if TYPE_CHECKING:
    from polyglotic_desktop.main import Interface

MADE: list[QWidget] = []
READINGS = (
    "kana romaji furigana pinyin zhuyin bopomofo jyutping "
    "romanization pronunciation respelling"
)
"""The readings' search words' source text, as the code has it."""


@pytest.fixture(autouse=True)
def deleted() -> Iterator[None]:
    yield
    while MADE:
        made = MADE.pop()
        if shiboken6.isValid(made):
            made.close()
            shiboken6.delete(made)


class _Readings(QTranslator):
    """A language whose learners type their own word for readings."""

    def translate(
        self,
        context: str,
        source: str,
        disambiguation: str | None = None,
        n: int = -1,
    ) -> str:
        if context == "Settings" and source == READINGS:
            return "yomigana-test"
        return source  # Python's "" would be an empty translation, not none


def window_with(qapp: QApplication) -> tuple[MainWindow, SettingsPage]:
    page = SettingsPage(
        [("de", "Deutsch")],
        look=LookView(CaptionLook()),
        session_languages=LanguagesView(SessionLanguages()),
    )
    window = MainWindow(QAction("Quit"))
    MADE.append(window)
    window.add_page("home", "Home", QWidget())
    window.add_page("learning", "Languages", QWidget())
    window.add_page("settings", "Settings", page, "foot")
    window.resize(1100, 740)
    window.show()
    window.go_to("settings")
    qapp.processEvents()
    return window, page


def search(page: SettingsPage, text: str) -> QLineEdit:
    field = page.findChild(QLineEdit, "settings.search")
    assert field is not None
    field.setFocus()
    field.clear()
    QTest.keyClicks(field, text)
    return field


def result(page: SettingsPage, key: str) -> QWidget:
    found = page.findChild(QWidget, f"settings.result.{key}")
    assert found is not None, key
    return found


SHOWN_WHEN = {"delete_history", "recording_mode", "start_at_sign_in", "notices"}
"""Found only once offered (history kept, recording, the sign-in switch,
the notices): not on a bare page."""


@pytest.mark.row(61)
def test_every_setting_s_other_words_find_it(qapp: QApplication) -> None:
    """Each line of the table finds its setting by its last word."""
    _window, page = window_with(qapp)
    missed = []
    for key, words in search_words().items():
        if key in SHOWN_WHEN:
            continue
        search(page, words.split()[-1])
        destination = "word_links" if key == "new_words" else key
        if not result(page, destination).isVisible():
            missed.append((key, words))
    assert not missed


@pytest.mark.row(61)
def test_the_other_words_are_the_app_language_s(qapp: QApplication) -> None:
    """Row 61: a language's own word for readings finds them - the words go
    through the translation, as every string does."""
    translator = _Readings()
    QApplication.installTranslator(translator)
    try:
        _window, page = window_with(qapp)
    finally:
        QApplication.removeTranslator(translator)
    search(page, "yomigana-test")
    assert result(page, "readings").isVisible()
    search(page, "romaji")  # and the English words still
    assert result(page, "readings").isVisible()


@pytest.mark.row(62)
@pytest.mark.parametrize(
    ("typed", "key", "where"),
    [
        ("jlpt", "level", "Languages"),
        ("opacity", "panel_solid", "On each caption window's settings menu"),
        ("lyrics", "lyrics", "On each caption window's language chip"),
        ("detect", "spoken_language", "On each caption window's language chip"),
        ("Translate into", "translate_into", "On each caption window's language chip"),
        (
            "side panel",
            "side_panel_position",
            "Drag it: each caption window keeps its own",
        ),
    ],
)
def test_a_setting_kept_elsewhere_says_where(
    qapp: QApplication, typed: str, key: str, where: str
) -> None:
    """Row 62: the caption bar's chip and Languages, found here."""
    _window, page = window_with(qapp)
    search(page, typed)
    found = result(page, key)
    assert found.isVisible()
    text = found.text() if isinstance(found, QAbstractButton | QLabel) else ""
    assert where in text


@pytest.mark.row(62)
def test_your_level_opens_languages(qapp: QApplication) -> None:
    window, page = window_with(qapp)
    search(page, "dictionary")
    found = result(page, "level")
    assert isinstance(found, QAbstractButton)
    QTest.mouseClick(found, Qt.MouseButton.LeftButton)
    assert window.current == "learning"


def _in_view(control: QWidget) -> bool:
    return control.isVisible() and control.visibleRegion().contains(
        control.rect().center()
    )


@pytest.mark.row(61, 64)
def test_old_new_words_queries_open_word_links(qapp: QApplication) -> None:
    previous = QLocale()
    translators = interface_language.install(qapp, "de")
    try:
        window, page = window_with(qapp)
        field = page.findChild(QLineEdit, "settings.search")
        assert field is not None
        for query in ("new words", "unfamiliar", "unbekannt"):
            QTest.mouseClick(field, Qt.MouseButton.LeftButton)
            QTest.keyClicks(field, query)
            qapp.processEvents()
            matches = [
                button
                for button in page.findChildren(QAbstractButton)
                if button.objectName().startswith("settings.result.")
                and button.isVisible()
            ]
            assert [button.objectName() for button in matches] == [
                "settings.result.word_links"
            ], query
            assert _in_view(matches[0])
            QTest.mouseClick(matches[0], Qt.MouseButton.LeftButton)
            qapp.processEvents()
            links = page.word_links
            assert not field.text() and links.property("lit")
            assert window.focusWidget() is links
            assert page.findChild(QWidget, "look.new_words") is None
            beyond = links.coverage.buttons[1]
            assert _in_view(beyond) and beyond.isEnabled()
            QTest.mouseClick(beyond, Qt.MouseButton.LeftButton)
            assert beyond.isChecked()
            QTest.mouseClick(page.back_to_rows, Qt.MouseButton.LeftButton)
            qapp.processEvents()
            assert _in_view(field) and not links.isVisible()
    finally:
        for translator in reversed(translators):
            qapp.removeTranslator(translator)
        QLocale.setDefault(previous)


def _pace_journey(built: "Interface") -> None:
    from tests.ui.test_pack_delivery import until
    from tests.ui_next.test_end_of_session_review import _caption

    from polyglotic_desktop.ui.app import ConnectionState

    hub = built.hub
    home, window, page = hub.home, hub.window, hub.settings
    left = Qt.MouseButton.LeftButton
    hub.desktop.show_window()
    window.resize(1000, 600)
    start = home.picker_card.start
    until(start.isVisible, seconds=5)

    def follow(query: str) -> None:
        QTest.mouseClick(window.nav_buttons["settings"], left)
        QApplication.processEvents()
        field = page.findChild(QLineEdit, "settings.search")
        assert field is not None and _in_view(field) and not field.text()
        QTest.mouseClick(field, left)
        QTest.keyClicks(field, query)
        QApplication.processEvents()
        assert result(page, "pace").isVisible(), query
        QTest.keyClick(field, Qt.Key.Key_Return)
        QApplication.processEvents()
        assert window.current == "home" and not field.text(), query

    follow("wpm")
    assert not home.recent_sessions.isVisible() and not home.just_ended_summary.text()
    assert _in_view(start) and window.focusWidget() is start
    QTest.mouseClick(start, left)
    until(lambda: hub.desktop.connection is ConnectionState.LISTENING, seconds=5)
    (caption,) = built.windows.windows.values()
    update = replace(_caption("one", "电脑"), source_id=caption.source)
    hub.desktop.feed.worker_ingress(update)
    (row,) = home.picker_card.rows.values()
    until(
        lambda: row.live_meta is not None and "1 neues Wort" in row.live_meta.text(),
        seconds=5,
    )
    QTest.mouseClick(row.stop, left)
    until(home.just_ended.isVisible, seconds=5)
    for query in ("pace", "wpm", "geschwindigkeit"):
        QTest.keyClick(home.verticalScrollBar(), Qt.Key.Key_End)
        QApplication.processEvents()
        summary = home.just_ended_summary
        assert not _in_view(summary)
        follow(query)
        assert summary.text() == "Gerade beendet · 0 gespeichert · 1 neues Wort"
        assert summary.visibleRegion().boundingRect().contains(summary.rect()), query
        assert _in_view(home.just_ended_review)
        assert window.focusWidget() is home.just_ended_review


def _run_shell(work: Path) -> None:
    # Only shell startup wires Stop to Home. Use the recorder's disposable
    # profile, loopback connection, fake audio and sample dictionaries.
    from tests.shell import recorder

    seed, install = recorder.seed_data_folder, recorder._install_main_wrappers
    errors: list[Exception] = []
    completed = False

    def profile(path, *, settings, **kwargs):
        seed(
            path,
            settings={
                **settings,
                "interface_language": "de",
                "history_enabled": True,
                "kept_session_notice_shown": True,
                "open_transcript_on_close": False,
            },
            **kwargs,
        )

    def drive(main_mod, log, state, *, on_exec, **kwargs):
        def journey(app):
            nonlocal completed
            try:
                _pace_journey(state["interface"])
                completed = True
            except Exception as error:  # noqa: BLE001 - re-raise outside the Qt callback
                errors.append(error)
            finally:
                on_exec(app)

        install(main_mod, log, state, on_exec=journey, **kwargs)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(recorder, "seed_data_folder", profile)
        patch.setattr(recorder, "_install_main_wrappers", drive)
        receipt = recorder.run_scenario("normal_tray_quit", work)
    if errors:
        raise errors[0]
    assert completed and receipt["exit_code"] == 0


@pytest.mark.row(61)
def test_pace_search_lands_on_session_summary(tmp_path: Path) -> None:
    run = subprocess.run(
        [sys.executable, "-m", __name__, str(tmp_path)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
        check=False,
        env=dict(os.environ, QT_QPA_PLATFORM="offscreen", PYTHONUTF8="1"),
    )
    assert run.returncode == 0, run.stdout + run.stderr


if __name__ == "__main__":
    _run_shell(Path(sys.argv[1]))
