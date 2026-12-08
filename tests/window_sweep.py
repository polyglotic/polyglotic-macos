"""Shared per-test cleanup for the two Qt test roots."""

from collections.abc import Callable, Iterable, Iterator

import shiboken6
from PySide6.QtWidgets import QApplication, QWidget


def sweep_test_windows(
    retained_module_windows: list[Callable[[], Iterable[QWidget]]],
    finish_deferred_deletes: Callable[[QApplication], None],
) -> Iterator[None]:
    """Destroy windows made by one test without touching broader fixtures."""
    app = QApplication.instance()
    # Keep the wrappers themselves alive: allWidgets() can create a fresh wrapper
    # for a Qt-owned widget such as a combo box's popup frame.
    before = set(app.allWidgets()) if isinstance(app, QApplication) else set()
    yield
    app = QApplication.instance()
    if not isinstance(app, QApplication):
        return
    retained = {
        widget
        for windows in retained_module_windows
        for widget in windows()
        if shiboken6.isValid(widget)
    }
    for widget in app.topLevelWidgets():
        if (
            shiboken6.isValid(widget)
            and widget not in retained
            and widget not in before
        ):
            widget.close()
            widget.deleteLater()
    before.clear()
    finish_deferred_deletes(app)
