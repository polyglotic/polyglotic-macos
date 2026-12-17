"""Render and encode UI snapshots that have no file consumer."""

from PySide6.QtCore import QBuffer, QIODevice
from PySide6.QtWidgets import QWidget


def assert_png_capture(widget: QWidget) -> None:
    picture = widget.grab()
    assert not picture.isNull()
    buffer = QBuffer()
    assert buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    assert picture.save(buffer, "PNG")
    assert buffer.size() > 0
