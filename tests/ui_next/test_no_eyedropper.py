"""Saved words no longer have a category colour picker (2884)."""

from collections.abc import Iterator

import pytest
import shiboken6
from PySide6.QtWidgets import QApplication, QColorDialog, QWidget
from tests.lexicon.sample import chinese_sample
from tests.ui.fakes import tools_for

from polyglotic_desktop.core.lexicon.chinese import ChineseDictionary
from polyglotic_desktop.ui_next import words_page

MADE: list[QWidget] = []
"""Widgets a test made, deleted at its end, not at the interpreter's exit
(261)."""


@pytest.fixture(autouse=True)
def deleted() -> Iterator[None]:
    yield
    while MADE:
        made = MADE.pop()
        if shiboken6.isValid(made):
            shiboken6.delete(made)


def test_a_categorys_colour_on_words_has_no_eyedropper(qapp: QApplication) -> None:
    tools = tools_for(ChineseDictionary(chinese_sample()), "hsk-2025")
    page = words_page.WordsPage(tools, None)
    MADE.append(page)
    page.resize(900, 700)
    page.show()
    QApplication.processEvents()
    page.select_tab(1)
    assert not page.findChildren(QColorDialog)
    assert not any("category" in w.objectName() for w in page.findChildren(QWidget))
