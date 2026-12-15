"""The window lifetime regression exercised in both Qt test roots."""

from collections.abc import Callable, Iterator

import pytest
import shiboken6
from PySide6.QtGui import QCloseEvent
from PySide6.QtWidgets import QApplication, QComboBox, QWidget
from tests.window_sweep import kept_widgets


@pytest.fixture(scope="module")
def window_sweep_probe(qapp: QApplication) -> Iterator[Callable[[], None]]:
    # A combo box's popup frame has no Python owner. Its wrapper can disappear
    # between the sweep's snapshots unless it keeps a strong reference (1784).
    combo = QComboBox()
    combo.addItems(["one", "two"])
    existing = "made-before-the-test"
    combo.view().window().setObjectName(existing)

    created = "made-and-left-by-the-test"
    left_behind: list[QWidget] = []

    events: list[str] = []

    class KeptWindow(QWidget):
        def closeEvent(self, event: QCloseEvent) -> None:
            events.append("closed")
            super().closeEvent(event)

    def leave_window() -> None:
        assert any(window.objectName() == existing for window in qapp.topLevelWidgets())
        window = QWidget()
        window.setObjectName(created)
        window.show()
        left_behind.append(window)
        # With no other owner, dropping the wrapper before the sweep would
        # destroy this widget without delivering its close event.
        kept = KeptWindow()
        kept.destroyed.connect(lambda: events.append("destroyed"))
        kept_widgets.append(kept)

    # Module teardown observes the test's real autouse sweep after it runs.
    yield leave_window

    assert events == ["closed", "destroyed"]
    assert not kept_widgets
    (window,) = left_behind
    assert not shiboken6.isValid(window)
    names = {widget.objectName() for widget in qapp.topLevelWidgets()}
    assert created not in names
    assert existing in names
