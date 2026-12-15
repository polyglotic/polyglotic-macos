"""The tools' tests. The UI lab's fonts are set up before any test draws
text (polyglotic-hq 198): Qt doesn't take Windows' fonts registered late in
a long run, after many other tests have drawn (`pytest tests/ui_next
tests/tools`), and the lab sets them up first, as it starts.

Main's timing records are each test's own (polyglotic-hq 367)."""

from collections.abc import Iterator
from pathlib import Path

import pytest

_WINDOW_MAKING_UI_LAB_FILES = {
    "test_ui_lab_open_beta.py",
    "test_ui_lab_sidebar.py",
}


@pytest.fixture(scope="module", autouse=True)
def close_the_files_windows(request: pytest.FixtureRequest) -> Iterator[None]:
    """Make each window-making UI-lab file clean up the windows it adds."""
    if request.path.name not in _WINDOW_MAKING_UI_LAB_FILES:
        yield
        return

    from PySide6.QtCore import QCoreApplication, QEvent
    from PySide6.QtWidgets import QApplication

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


@pytest.fixture
def lab_load(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """Use a quiet PC unless the test requests a busy one. A functional lab
    run must not wait for the other test workers to leave the CPU idle."""
    from tools import busy_pc

    readings = [0.1]
    monkeypatch.setattr(busy_pc, "busy_share", lambda seconds=0.2: readings[0])
    monkeypatch.setattr(busy_pc, "wait_for_calm", lambda *args, **kwargs: readings[0])
    return readings


@pytest.fixture(autouse=True)
def _records_of_the_tests_own(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Main's timing records (decision 0136) in the test's own folder, never
    this PC's: the lab's gate, run in a test on CI's run of main, kept its
    made-up timings as main's record, and every pull request after it was
    judged against an empty one (polyglotic-hq 367, 2026-11-15). A test
    that keeps or reads a record points it at its own folder too."""
    monkeypatch.setenv("POLYGLOTIC_TIMING_RECORD", str(tmp_path / "timing-records"))


def pytest_collection_modifyitems(
    session: pytest.Session, config: pytest.Config, items: list[pytest.Item]
) -> None:
    if any("test_ui_lab" in item.nodeid for item in items):
        from tools.ui_lab import lab

        lab.application()
