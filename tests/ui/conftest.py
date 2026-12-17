"""Qt for the view tests: one application, offscreen, so no window
appears (locally or in CI)."""

import os
from collections.abc import Callable, Iterable, Iterator
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QCoreApplication, QEvent
from PySide6.QtWidgets import QApplication, QWidget
from tests.ui.fakes import MemorySettingsStore
from tests.ui.learning_fixtures import cantonese_pack, memory_learning_data  # noqa: F401 - shared fixtures
from tests.window_sweep import sweep_test_windows

from polyglotic_desktop.ui.interface_language import install


@pytest.fixture(scope="session")
def bundled_dictionaries(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Tests that damage or replace dictionaries must build their own copies."""
    from tests.ui.test_check_install import sample_dictionaries

    return sample_dictionaries(tmp_path_factory.mktemp("bundled") / "dictionaries")


@pytest.fixture
def profile_store() -> MemorySettingsStore:
    return MemorySettingsStore()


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
    yield from sweep_test_windows(
        retained_module_windows,
        lambda _app: QCoreApplication.sendPostedEvents(
            None, QEvent.Type.DeferredDelete
        ),
    )


@pytest.fixture(scope="module")
def retained_module_windows() -> list[Callable[[], Iterable[QWidget]]]:
    """Providers for windows created lazily but owned by module fixtures."""
    return []


@pytest.fixture(scope="module", autouse=True)
def close_the_files_windows() -> Iterator[None]:
    """A UI test file owns every top-level window it adds to the shared app."""
    app = QApplication.instance()
    before = (
        {id(widget) for widget in app.topLevelWidgets()}
        if isinstance(app, QApplication)
        else set()
    )
    yield
    app = QApplication.instance()
    if not isinstance(app, QApplication):
        return
    for widget in app.topLevelWidgets():
        if id(widget) not in before:
            widget.close()
            widget.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
