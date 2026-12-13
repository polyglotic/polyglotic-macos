"""The window lifetime regression exercised in both Qt test roots."""

from collections.abc import Callable, Iterator

import pytest
import shiboken6
from PySide6.QtWidgets import QApplication, QComboBox, QWidget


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

    def leave_window() -> None:
        assert any(window.objectName() == existing for window in qapp.topLevelWidgets())
        window = QWidget()
        window.setObjectName(created)
        window.show()
        left_behind.append(window)

    # Module teardown observes the test's real autouse sweep after it runs.
    yield leave_window

    (window,) = left_behind
    assert not shiboken6.isValid(window)
    names = {widget.objectName() for widget in qapp.topLevelWidgets()}
    assert created not in names
    assert existing in names
