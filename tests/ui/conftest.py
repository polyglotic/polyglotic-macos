"""Qt for the view tests: one application, offscreen, so no window
appears (locally or in CI)."""

import json
import os
from collections.abc import Callable, Iterable, Iterator
from io import StringIO
from pathlib import Path
from unittest.mock import Mock

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QCoreApplication, QEvent
from PySide6.QtWidgets import QApplication, QWidget
from tests.ui.fakes import MemorySettingsStore
from tests.ui.learning_fixtures import cantonese_pack, memory_learning_data  # noqa: F401 - shared fixtures
from tests.window_sweep import sweep_test_windows
from tools.pytest_fs_guard import real_fs_session

from polyglotic_desktop.adapters import json_settings
from polyglotic_desktop.ui.interface_language import install


@pytest.fixture(scope="session")
@real_fs_session(
    reason="builds immutable session-shared sample SQLite dictionaries read by UI tests"
)
def bundled_dictionaries(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Tests that damage or replace dictionaries must build their own copies."""
    from tests.ui.test_check_install import sample_dictionaries

    return sample_dictionaries(tmp_path_factory.mktemp("bundled") / "dictionaries")


@pytest.fixture
def profile_store() -> MemorySettingsStore:
    return MemorySettingsStore()


@pytest.fixture
def memory_json_settings(
    monkeypatch: pytest.MonkeyPatch,
) -> json_settings.JsonSettingsStore:
    """Exercise JSON reads and last-known settings without racing Qt construction."""
    document = "{}"
    path = Mock(spec=Path)

    def replace(text: str, *, encoding: str) -> int:
        nonlocal document
        document = text
        return len(text)

    path.write_text.side_effect = replace
    path.open.side_effect = lambda *, encoding: StringIO(document)
    # Each replacement changes the stamp, including overwrites of equal size.
    stamp = json_settings._stamp

    def current_stamp(target: Path) -> tuple[int, int]:
        if target is path:
            return path.write_text.call_count, len(document)
        return stamp(target)

    monkeypatch.setattr(json_settings, "_stamp", current_stamp)
    store = json_settings.JsonSettingsStore(path)
    # After close(), save flushes inline. A pending write would bypass the
    # reader even when another writer has replaced the JSON with invalid text.
    store.close()

    def write(values: dict[str, object]) -> None:
        path.write_text(json.dumps(values), encoding="utf-8")

    monkeypatch.setattr(store, "_write", write)
    return store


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
