"""Qt for the new interface's tests: one offscreen application, a neutral
cursor at the start of each test, and each test's own windows closed after it."""

import gc
import os
import weakref
from collections.abc import Callable, Iterable, Iterator
from contextlib import closing
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import shiboken6
from PySide6.QtCore import QCoreApplication, QEvent, QPoint
from PySide6.QtGui import QCursor
from PySide6.QtWidgets import QApplication, QWidget
from tests.ui.learning_fixtures import cantonese_pack, memory_learning_data  # noqa: F401 - shared fixtures
from tests.window_sweep import sweep_test_windows
from tools.pytest_fs_guard import real_fs_session

from polyglotic_desktop.ui.interface_language import install

if TYPE_CHECKING:
    from polyglotic_desktop.platform.clip_store import ClipStore


@pytest.fixture(scope="session")
@real_fs_session(
    reason="builds immutable session-shared compact ClipStore schema bytes once"
)
def _clip_schema(tmp_path_factory: pytest.TempPathFactory) -> bytes:
    from polyglotic_desktop.platform.clip_store import ClipStore

    path = tmp_path_factory.mktemp("clip-schema") / "clips.sqlite"
    # Let ClipStore establish FULL auto-vacuum first. Compact pages then
    # reduce the journal and index writes for tiny synthetic recordings.
    with closing(ClipStore(path)._open()) as db:
        db.execute("PRAGMA page_size=512")
        db.execute("VACUUM")
    return path.read_bytes()


@pytest.fixture
def clip_store(_store_dir: Path, _clip_schema: bytes) -> "ClipStore":
    """Each operation reopens the file, so a private copy must outlive the worker."""
    from polyglotic_desktop.platform.clip_store import ClipStore

    path = _store_dir / "clips.sqlite"
    path.write_bytes(_clip_schema)
    return ClipStore(path)


@pytest.fixture(scope="session")
def qapp() -> Iterator[QApplication]:
    app = QApplication.instance() or QApplication([])
    assert isinstance(app, QApplication)
    if not app.property("interface_language"):  # as the app starts (decision 0034):
        app.setProperty("interface_language", "en")  # English's counts, numbers
        install(app, "en")
    yield app


@pytest.fixture(scope="session")
@real_fs_session(
    reason="stages immutable session-shared Japanese pack and Sudachi dictionary once"
)
def japanese_reading_pack(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Share the immutable sample pack and its 110 MiB Sudachi dictionary.
    Each test opens its own readers and keeps learning data in its own profile.
    """
    from tests.lexicon.sample import FakeDictionaryFile
    from tests.sudachi import stage_sudachi_for_reading
    from tests.ui.test_dictionary_fallbacks import pack

    from polyglotic_desktop.main.pack_start import JAPANESE_DICTIONARY
    from polyglotic_desktop.ports.dictionary import EntryRecord

    folder = tmp_path_factory.mktemp("japanese-readings")
    stage_sudachi_for_reading(folder / JAPANESE_DICTIONARY)
    entries = FakeDictionaryFile(
        [
            EntryRecord("jmdict:1", "友達", "", "ともだち", ("friend",), 300),
            EntryRecord("jmdict:2", "飲む", "", "のむ", ("to drink",), 400),
            EntryRecord("jmdict:3", "東京", "", "とうきょう", ("Tokyo",), 200),
        ],
        {"友達": ["jmdict:1"], "飲む": ["jmdict:2"], "東京": ["jmdict:3"]},
    )
    return pack(folder, "jmdict-en", "ja", entries)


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
