"""Use consistent fonts for Qt tests regardless of which tests run first."""

import pytest
from PySide6.QtGui import QFontDatabase
from PySide6.QtWidgets import QApplication


@pytest.mark.windows_only
def test_the_tests_draw_in_windows_fonts(qapp: QApplication) -> None:
    assert "Segoe UI" in QFontDatabase.families(), len(QFontDatabase.families())
    chinese = QFontDatabase.families(QFontDatabase.WritingSystem.SimplifiedChinese)
    assert chinese  # a face to draw the Chinese captions' text in
