"""The retired introduction sample no longer adds its own font surface."""

from collections.abc import Iterator

import pytest
import shiboken6
from PySide6.QtWidgets import QApplication, QWidget

from polyglotic_desktop.ui_next import learning_page

MADE: list[QWidget] = []


@pytest.fixture(autouse=True)
def deleted(qapp: QApplication) -> Iterator[None]:
    yield
    while MADE:
        made = MADE.pop()
        if shiboken6.isValid(made):
            made.close()
            shiboken6.delete(made)


@pytest.fixture
def qapp() -> QApplication:
    app = QApplication.instance() or QApplication(["test"])
    assert isinstance(app, QApplication)
    return app


def test_the_sample_names_chinese_fonts() -> None:
    assert not hasattr(learning_page, "IntroductionSample")
