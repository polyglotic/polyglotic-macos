"""The per-test window sweep (`close_the_tests_windows`, this folder's
conftest: tests/ui's own copy, driven here as tests/ui_next's is by its own
test_window_sweep.py) closes only the windows the test made (polyglotic-hq
1784, from the 0.2.0 review 1850 L4). Its probe found a popup that existed before a
test destroyed as the test's own: Qt makes such a window itself, so Python
holds no wrapper of it and a weak reference to the one `allWidgets()` gave
died at once. Here it's a combo box's popup frame (PySide6 6.12 keeps a
completer's popup's wrapper alive through its completer, so that one
survived the old sweep). These run in file order: the sweep runs between
them, as it does between any two tests."""

from collections.abc import Iterator

import pytest
import shiboken6
from PySide6.QtWidgets import QApplication, QComboBox, QWidget

EXISTING = "made-before-the-test"
LEFT = "made-and-left-by-a-test"
LEFT_BEHIND: list[QWidget] = []
"""What the leaving test keeps hold of, as a test that leaks a window does."""


def _top_level(app: QApplication, name: str) -> list[QWidget]:
    return [w for w in app.topLevelWidgets() if w.objectName() == name]


@pytest.fixture(scope="module")
def made_before(qapp: QApplication) -> Iterator[QComboBox]:
    """A combo box: Qt makes its popup's frame, a top-level window no
    Python name holds - the review's case."""
    combo = QComboBox()
    combo.addItems(["one", "two"])
    combo.view().window().setObjectName(EXISTING)
    yield combo


def test_a_test_that_makes_and_leaves_a_window(
    qapp: QApplication, made_before: QComboBox
) -> None:
    assert _top_level(qapp, EXISTING)
    left = QWidget()
    left.setObjectName(LEFT)
    left.show()
    LEFT_BEHIND.append(left)


def test_a_window_that_existed_before_the_test_survives_the_sweep(
    qapp: QApplication, made_before: QComboBox
) -> None:
    assert LEFT_BEHIND, "runs after test_a_test_that_makes_and_leaves_a_window"
    assert _top_level(qapp, EXISTING)


def test_a_window_the_test_made_is_still_closed(qapp: QApplication) -> None:
    assert LEFT_BEHIND, "runs after test_a_test_that_makes_and_leaves_a_window"
    assert not shiboken6.isValid(LEFT_BEHIND[0])
    assert not _top_level(qapp, LEFT)
