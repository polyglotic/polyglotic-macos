"""Unit tests for list_chrome.clear_layout avoiding detached orphan windows."""

from __future__ import annotations

import shiboken6
from PySide6.QtWidgets import QApplication, QHBoxLayout, QLabel, QVBoxLayout, QWidget

from polyglotic_desktop.ui_next.kit.list_chrome import clear_layout


def test_clear_layout_hides_widgets_without_orphan_top_level_windows(
    qapp: QApplication,
) -> None:
    host = QWidget()
    root = QVBoxLayout(host)
    top_child = QLabel("top")
    nested = QHBoxLayout()
    nested_child = QLabel("nested")
    nested.addWidget(nested_child)
    root.addWidget(top_child)
    root.addLayout(nested)
    host.resize(240, 120)
    host.show()
    qapp.processEvents()
    try:
        clear_layout(root)
        assert root.count() == 0
        for widget in (top_child, nested_child):
            assert widget.parent() is host
            assert not widget.isVisible()
        orphans = [
            w
            for w in QApplication.topLevelWidgets()
            if w is not host and w.isVisible() and not w.isHidden()
        ]
        assert orphans == []
        qapp.processEvents()
        for widget in (top_child, nested_child):
            assert not shiboken6.isValid(widget) or (
                widget.parent() is host and not widget.isVisible()
            )
    finally:
        host.close()
        qapp.processEvents()
