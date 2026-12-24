"""Check that first-run controls fit above the taskbar on a 1920 × 1080 display at 150%
scaling."""

from collections.abc import Callable, Iterator

import pytest
from PySide6.QtCore import QEvent, QObject, QRect
from PySide6.QtGui import QFont
from PySide6.QtWidgets import QApplication, QDialog, QPushButton, QWidget

from polyglotic_desktop.main import window_theme
from polyglotic_desktop.ui import interface_language
from polyglotic_desktop.ui.sign_in import SignInDialog
from polyglotic_desktop.ui_next.consent import WINDOW_FRAME, ConsentDialog
from polyglotic_desktop.ui_next.kit import style
from polyglotic_desktop.ui_next.language_picker import LanguagePicker
from polyglotic_desktop.ui_next.level_picker import LevelPicker
from polyglotic_desktop.ui_next.views import known_words

WORK_AREA = QRect(0, 0, 1280, 672)


class LaptopScreen:
    """1920 x 1080 at 150 %, the taskbar left out."""

    def availableGeometry(self) -> QRect:
        return QRect(WORK_AREA)


FIRST_RUN: dict[str, Callable[[], QDialog]] = {
    "your language": lambda: LanguagePicker(interface_language.picker(), "de"),
    "the level, learning Chinese": lambda: LevelPicker(
        "Chinese", known_words.choices("zh"), known_words.not_sure("zh")
    ),
    "the level, learning English": lambda: LevelPicker(
        "English", known_words.choices("en"), known_words.not_sure("en")
    ),
    "the first screen": ConsentDialog,
    "the code": lambda: SignInDialog(lambda typed: None),
}
"""First-run screens and the level picker share the same size constraints."""


@pytest.fixture
def text_size(qapp: QApplication) -> Iterator[Callable[[int], None]]:
    """Windows' Text size simulated, as the UI lab does (`use_text_size`),
    and put back after."""
    before = QFont(qapp.font())

    def use(percent: int) -> None:
        font = QFont(before)
        font.setPointSizeF(style.DEFAULT_POINTS * percent / 100)
        qapp.setFont(font)
        style.use_text_scale(style.text_scale_of(qapp.font()))

    yield use
    qapp.setFont(before)
    style.use_text_scale(1.0)


@pytest.mark.parametrize("size", ["smaller", "normal"])
@pytest.mark.parametrize("percent", [100, 125, 150])
@pytest.mark.parametrize("screen", list(FIRST_RUN))
def test_every_first_run_screen_fits_a_150_percent_laptop(
    qapp: QApplication,
    monkeypatch: pytest.MonkeyPatch,
    text_size: Callable[[int], None],
    screen: str,
    percent: int,
    size: str,
) -> None:
    """Windows text scaling compounds with the app's text size."""
    style.use_app_text_size(size)
    text_size(percent)
    dialog = FIRST_RUN[screen]()
    dialog.setStyleSheet(style.stylesheet(window_theme()))
    monkeypatch.setattr(dialog, "screen", lambda: LaptopScreen())
    dialog.move(300, 200)  # Qt placed it for a smaller size: it then grew
    dialog.show()
    for _ in range(3):
        qapp.processEvents()
    frame = dialog.frameGeometry()
    assert dialog.height() + WINDOW_FRAME <= WORK_AREA.height(), (
        f"{screen} at {percent} %: {dialog.height()} px tall"
    )
    assert WORK_AREA.contains(frame), f"{screen} at {percent} %: {frame}"
    ok = next(
        b
        for b in dialog.findChildren(QPushButton)
        if b.isVisible() and b.text() in ("OK", "Continue", "Sign in")
    )
    bottom = ok.mapToGlobal(ok.rect().bottomLeft()).y()
    assert bottom <= WORK_AREA.bottom(), f"{screen} at {percent} %: OK at y={bottom}"
    dialog.close()


@pytest.mark.parametrize("percent", [100, 125, 150, 200])
@pytest.mark.parametrize("screen", list(FIRST_RUN))
def test_nothing_on_a_first_run_screen_is_squeezed(
    qapp: QApplication,
    text_size: Callable[[int], None],
    screen: str,
    percent: int,
) -> None:
    """Keep the entire scheme name visible at larger text sizes."""
    text_size(percent)
    dialog = FIRST_RUN[screen]()
    dialog.setStyleSheet(style.stylesheet(window_theme()))
    dialog.show()
    for _ in range(3):
        qapp.processEvents()
    squeezed = [
        f"{type(each).__name__} {each.objectName()!r}:"
        f" {each.width()} of {each.minimumSizeHint().width()} px"
        for each in dialog.findChildren(QWidget)
        if each.isVisible() and each.width() < each.minimumSizeHint().width()
    ]
    assert not squeezed, f"{screen} at {percent} %: {squeezed}"
    dialog.close()


class WindowsShown(QObject):
    """Every widget shown as a window of its own while it watches."""

    def __init__(self) -> None:
        super().__init__()
        self.shown: list[str] = []

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if (
            event.type() == QEvent.Type.Show
            and isinstance(watched, QWidget)
            and watched.isWindow()
        ):
            self.shown.append(type(watched).__name__)
        return False


@pytest.mark.parametrize("screen", list(FIRST_RUN))
def test_no_part_of_a_first_run_screen_shows_as_a_window_while_its_made(
    qapp: QApplication, screen: str
) -> None:
    """Parent the drop-down before showing it so it never appears as a separate
    window."""
    watching = WindowsShown()
    qapp.installEventFilter(watching)
    try:
        dialog = FIRST_RUN[screen]()
    finally:
        qapp.removeEventFilter(watching)
    assert watching.shown == [], f"{screen}: {watching.shown}"
    dialog.deleteLater()
