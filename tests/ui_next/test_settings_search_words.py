"""Settings' search by other words, in the app's language, and settings that
live elsewhere said where (2890; PARITY rows 61 and 62)."""

from collections.abc import Iterator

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

from polyglotic_desktop.ui_next.main_window import MainWindow
from polyglotic_desktop.ui_next.settings_page import SettingsPage, search_words
from polyglotic_desktop.ui_next.views.caption_window import CaptionLook
from polyglotic_desktop.ui_next.views.panels import (
    LanguagesView,
    LookView,
    SessionLanguages,
)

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


def test_every_setting_s_other_words_find_it(qapp: QApplication) -> None:
    """Each line of the table finds its setting by its last word."""
    _window, page = window_with(qapp)
    missed = []
    for key, words in search_words().items():
        if key in SHOWN_WHEN:
            continue
        search(page, words.split()[-1])
        if not result(page, key).isVisible():
            missed.append((key, words))
    assert not missed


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


def test_your_level_opens_languages(qapp: QApplication) -> None:
    window, page = window_with(qapp)
    search(page, "dictionary")
    found = result(page, "level")
    assert isinstance(found, QAbstractButton)
    QTest.mouseClick(found, Qt.MouseButton.LeftButton)
    assert window.current == "learning"
