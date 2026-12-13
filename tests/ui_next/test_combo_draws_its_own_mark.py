"""A box of choices is marked as the chips are - the interface's own "▾"
in the text's colour - and Qt's bevelled arrow box, which poked past the
field's rounded border on every such box, is gone (polyglotic-hq 376, 403)."""

from collections.abc import Iterator
from dataclasses import asdict

import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QFont, QImage
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QStyle,
    QStyleOptionComboBox,
    QVBoxLayout,
    QWidget,
)

from polyglotic_desktop.ui import theme
from polyglotic_desktop.ui_next import style
from polyglotic_desktop.ui_next.controls import DROP, Combo


@pytest.fixture(params=("light", "dark"))
def boxes(
    qapp: QApplication, request: pytest.FixtureRequest
) -> Iterator[tuple[QWidget, Combo, style.Theme]]:
    dark = request.param == "dark"
    palette = theme.MARGIN.dark if dark else theme.MARGIN.light
    colours = style.Theme(asdict(palette), dark=dark)
    window = QWidget()
    window.setObjectName("ComboTest")
    # A contrasting backdrop makes an exposed corner measurable in either theme.
    window.setStyleSheet(
        style.stylesheet(colours) + "\n#ComboTest { background: #865c48; }"
    )
    column = QVBoxLayout(window)
    box = Combo()
    box.setFocusPolicy(Qt.FocusPolicy.NoFocus)
    box.addItems(["Like this PC", "English"])
    column.addWidget(box)
    window.resize(240, 80)
    window.show()
    QApplication.processEvents()
    yield window, box, colours
    window.close()
    window.deleteLater()
    QApplication.processEvents()


def _picture(box: QComboBox) -> QImage:
    return box.grab().toImage().convertToFormat(QImage.Format.Format_ARGB32)


def _channels(colour: QColor) -> tuple[int, int, int]:
    return colour.red(), colour.green(), colour.blue()


def _near(a: QColor, b: QColor, by: int = 24) -> bool:
    return all(
        abs(x - y) <= by for x, y in zip(_channels(a), _channels(b), strict=True)
    )


def _mix(pixel: QColor, field: QColor, ink: QColor) -> bool:
    """Antialiasing can mix the field and ink in either brightness order."""
    base, tip, value = map(_channels, (field, ink, pixel))
    delta = [b - a for a, b in zip(base, tip, strict=True)]
    length = sum(d * d for d in delta)
    mix = sum((v - a) * d for v, a, d in zip(value, base, delta, strict=True)) / length
    return all(
        abs(v - (a + d * min(1.0, max(0.0, mix)))) <= 6
        for v, a, d in zip(value, base, delta, strict=True)
    )


def _pixel(picture: QImage, x: int, y: int) -> QColor:
    scale = picture.devicePixelRatio()
    return picture.pixelColor(round(x * scale), round(y * scale))


def test_the_arrows_room_holds_only_the_mark(
    boxes: tuple[QWidget, Combo, style.Theme],
) -> None:
    """The field's own colour in the reserved room, with its one text-colour mark."""
    _, box, colours = boxes
    # The pixel oracle compares one coverage value across all three channels.
    # Use grayscale antialiasing here even on a desktop that uses RGB subpixels.
    font = box.font()
    font.setStyleStrategy(
        font.styleStrategy() | QFont.StyleStrategy.NoSubpixelAntialias
    )
    box.setFont(font)
    field, text = QColor(colours["SURFACE_2"]), QColor(colours["TEXT"])
    option = QStyleOptionComboBox()
    box.initStyleOption(option)
    edit = box.style().subControlRect(
        QStyle.ComplexControl.CC_ComboBox,
        option,
        QStyle.SubControl.SC_ComboBoxEditField,
        box,
    )
    mark = box.drop_rect()
    assert edit.right() < mark.left()
    metrics = box.fontMetrics()
    bounds = metrics.boundingRect(DROP)
    origin = round(mark.right()) - metrics.horizontalAdvance(DROP)
    first, last = origin + bounds.left() - 1, origin + bounds.right() + 1

    picture = _picture(box)
    marked = 0
    # The middle strip avoids the rounded border, tested separately below.
    for x in range(round(mark.left()), box.width() - 2):
        for y in range(8, box.height() - 8):
            pixel = _pixel(picture, x, y)
            if first <= x <= last:
                assert _mix(pixel, field, text), (x, y, pixel.name())
                if _near(pixel, text, 60):
                    marked += 1
            else:
                assert _near(pixel, field, 6), (x, y, pixel.name())
    assert marked > 0


def test_the_right_corners_stay_round(
    boxes: tuple[QWidget, Combo, style.Theme],
) -> None:
    """There is visible backdrop in all four corner cutouts."""
    window, box, colours = boxes
    picture = window.grab().toImage()
    backdrop = _pixel(picture, 0, 0)
    field = QColor(colours["SURFACE_2"])
    left, top = box.x(), box.y()
    right, bottom = left + box.width() - 1, top + box.height() - 1
    for x, inward_x in ((left, 1), (right, -1)):
        for y, inward_y in ((top, 1), (bottom, -1)):
            # Take samples on either side of the curve, away from its soft edge.
            assert _near(_pixel(picture, x, y), backdrop, 6)
            assert _near(_pixel(picture, x + inward_x, y + inward_y), backdrop, 6)
            assert _near(_pixel(picture, x + 5 * inward_x, y + 5 * inward_y), field, 6)


def test_every_box_of_choices_in_the_interface_is_a_combo() -> None:
    """No page makes Qt's own box: each would bring the arrow box back."""
    from pathlib import Path

    import polyglotic_desktop.ui_next as package

    for source in Path(package.__file__).parent.glob("*.py"):
        assert "QComboBox()" not in source.read_text(encoding="utf-8"), source.name
