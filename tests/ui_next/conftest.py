"""Qt for the new interface's tests: one offscreen application, a neutral
cursor at the start of each test, and each test's own windows closed after it."""

import gc
import os
import weakref
from collections.abc import Callable, Iterable, Iterator

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import shiboken6
from PySide6.QtCore import QCoreApplication, QEvent, QPoint
from PySide6.QtGui import QCursor
from PySide6.QtWidgets import QApplication, QWidget
from tests.window_sweep import sweep_test_windows

from polyglotic_desktop.ui.interface_language import install


@pytest.fixture(scope="session")
def qapp() -> Iterator[QApplication]:
    app = QApplication.instance() or QApplication([])
    assert isinstance(app, QApplication)
    if not app.property("interface_language"):  # as the app starts (decision 0034):
        app.setProperty("interface_language", "en")  # English's counts, numbers
        install(app, "en")
    yield app


@pytest.fixture(autouse=True)
def close_the_tests_windows(
    retained_module_windows: list[Callable[[], Iterable[QWidget]]],
) -> Iterator[None]:
    """Destroy windows made by one test without touching broader fixtures."""
    yield from sweep_test_windows(retained_module_windows, _finish_deferred_deletes)


@pytest.fixture(scope="module")
def retained_module_windows() -> list[Callable[[], Iterable[QWidget]]]:
    """Providers for windows created lazily but owned by module fixtures."""
    return []


@pytest.fixture
def neutral_cursor_position(qapp: QApplication) -> QPoint:
    """The primary screen's top-right pixel, away from the caption windows."""
    screen = qapp.primaryScreen()
    assert screen is not None
    return screen.geometry().topRight()


@pytest.fixture(autouse=True)
def park_cursor(neutral_cursor_position: QPoint) -> None:
    """Start each test away from any pointer position left by its predecessor."""
    QCursor.setPos(neutral_cursor_position)


@pytest.fixture(scope="module", autouse=True)
def close_the_files_windows() -> Iterator[None]:
    """A UI test file destroys its widgets before another file pumps events."""
    app = QApplication.instance()
    before = (
        {id(widget) for widget in app.allWidgets()}
        if isinstance(app, QApplication)
        else set()
    )
    yield
    app = QApplication.instance()
    if not isinstance(app, QApplication):
        return
    _destroy_module_widgets(app, before)


def _destroy_module_widgets(app: QApplication, before: set[int]) -> None:
    """Destroy and prove gone the caption widgets made after ``before``."""
    made = [widget for widget in app.allWidgets() if id(widget) not in before]
    watched = [
        weakref.ref(widget)
        for widget in made
        if type(widget).__name__ in {"CaptionWindow", "LookupCard"}
    ]
    owned_top_levels = [
        widget for widget in app.topLevelWidgets() if id(widget) not in before
    ]
    for widget in owned_top_levels:
        widget.close()
        widget.deleteLater()
    owned_top_levels.clear()
    _finish_deferred_deletes(app)
    made.clear()
    gc.collect()
    alive = [ref() for ref in watched]
    assert not [widget for widget in alive if widget and shiboken6.isValid(widget)]


def _finish_deferred_deletes(app: QApplication) -> None:
    """Deliver deletion and callbacks while the module that made them owns them."""
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    app.processEvents()
    # A callback delivered above may itself have requested deletion.
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
