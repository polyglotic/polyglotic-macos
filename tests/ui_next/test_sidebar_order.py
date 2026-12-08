"""The sidebar's order and names (0.2.0 crosswalk row 41, signed): Home,
Words, Languages, History, Account at the top; Settings and Help at its
foot - whatever order `main` adds the pages in (History comes last, from
`new_interface`). Built through `main.new_interface`, as the app's start
builds it; read as shown, top to bottom. Made-up settings; offscreen."""

from collections.abc import Iterator
from pathlib import Path

import pytest
from PySide6.QtCore import QEvent, QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QPushButton
from tests.lexicon.sample import chinese_sample
from tests.ui.fakes import MemorySettingsStore, tools_for
from tests.ui.test_main_wiring import ChangingAppList

from polyglotic_desktop.adapters.sqlite_history import history_path
from polyglotic_desktop.core.history import KeepFor
from polyglotic_desktop.core.lexicon.chinese import ChineseDictionary
from polyglotic_desktop.main import Interface, new_interface
from polyglotic_desktop.ui.app import DesktopApp
from polyglotic_desktop.ui_next.main_window import MainWindow


@pytest.fixture
def local_data(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """`history_path()` on every OS, pointed into the test's folder."""
    for name in ("LOCALAPPDATA", "XDG_DATA_HOME", "HOME", "USERPROFILE"):
        monkeypatch.setenv(name, str(tmp_path))
    path = history_path()
    assert tmp_path in path.parents
    return path


def started(history_enabled: bool) -> Iterator[Interface]:
    store = MemorySettingsStore(
        {
            "learning": "zh",
            "history_enabled": history_enabled,
            "history_keep_for": KeepFor.FOREVER.value,
        }
    )
    tools = tools_for(ChineseDictionary(chinese_sample()), "hsk-2025")  # Words
    desktop = DesktopApp(store, tools, ChangingAppList())
    built = new_interface(desktop, store, tools, per_app=True)
    window = built.hub.window
    window.show()
    QApplication.processEvents()
    yield built
    window.keep_in_tray = False
    built.close()
    desktop.close()
    QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)


@pytest.fixture
def with_history(qapp: QApplication, local_data: Path) -> Iterator[Interface]:
    yield from started(history_enabled=True)


@pytest.fixture
def without_history(qapp: QApplication, local_data: Path) -> Iterator[Interface]:
    yield from started(history_enabled=False)


def shown_top_to_bottom(
    window: MainWindow, buttons: list[QPushButton]
) -> list[QPushButton]:
    """The buttons as the learner sees them: by where each is drawn."""
    return sorted(
        (b for b in buttons if b.isVisible()),
        key=lambda b: b.mapTo(window, QPoint(0, 0)).y(),
    )


def names(buttons: list[QPushButton]) -> list[str]:
    return [b.text() for b in buttons]


@pytest.mark.row(41)
def test_sidebar_reads_home_words_languages_history_account_then_settings_and_help(
    with_history: Interface,
) -> None:
    window = with_history.hub.window
    top = shown_top_to_bottom(window, window.top_buttons)
    foot = shown_top_to_bottom(window, window.foot_buttons)
    assert names(top) == ["Home", "Words", "Languages", "History", "Account"]
    assert names(foot) == ["Settings", "Help"]
    assert top[-1].mapTo(window, QPoint(0, 0)).y() < (
        foot[0].mapTo(window, QPoint(0, 0)).y()
    )  # Settings and Help below


@pytest.mark.row(41)
def test_tab_walks_the_sidebar_in_its_visible_order(with_history: Interface) -> None:
    window = with_history.hub.window
    top = shown_top_to_bottom(window, window.top_buttons)
    window.activateWindow()
    top[0].setFocus(Qt.FocusReason.OtherFocusReason)
    QApplication.processEvents()
    walked = [QApplication.focusWidget()]
    for _ in top[1:]:
        focused = QApplication.focusWidget()
        assert focused is not None
        QTest.keyClick(focused, Qt.Key.Key_Tab)
        walked.append(QApplication.focusWidget())
    assert walked == top
    assert names(top) == ["Home", "Words", "Languages", "History", "Account"]


@pytest.mark.row(41)
def test_with_history_off_the_sidebar_reads_home_words_languages_account(
    without_history: Interface,
) -> None:
    window = without_history.hub.window
    assert "history" not in window.nav_buttons
    top = shown_top_to_bottom(window, window.top_buttons)
    assert names(top) == ["Home", "Words", "Languages", "Account"]
    assert names(shown_top_to_bottom(window, window.foot_buttons)) == [
        "Settings",
        "Help",
    ]


def test_languages_opens_the_same_page_learning_did(
    without_history: Interface,
) -> None:
    window = without_history.hub.window
    (languages,) = [b for b in window.top_buttons if b.text() == "Languages"]
    QTest.mouseClick(languages, Qt.MouseButton.LeftButton)
    QApplication.processEvents()
    assert window.current == "learning"
    assert window.stack.currentWidget() is window.pages["learning"]
    assert languages.isChecked()
