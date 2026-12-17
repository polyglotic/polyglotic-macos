"""App, installer and tray icons drawn from SVG masters in `assets/icons`.

The tray uses pink dots for listening, grey dots for idle and a distinct
pause mark that remains legible at 16 px. Use a light square on dark
taskbars for contrast. macOS tints template images itself, so only alpha
distinguishes their states. Idle omits the dots.

Use masters aligned to the 16-pixel grid up to 32 px and the 64-unit
master for larger sizes.
"""

from enum import StrEnum
from functools import cache
from importlib.resources import files
from pathlib import Path

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QIcon, QImage, QPainter, QPixmap
from PySide6.QtSvg import QSvgRenderer

ICONS = Path(str(files("polyglotic_desktop.ui") / "assets" / "icons"))
ICO_SIZES = (16, 20, 24, 32, 48, 256)  # the .ico's: Windows' usual set
TRAY_SIZES = (16, 20, 24, 32)  # the tray at 100%, 125%, 150% and 200% scaling
MENU_BAR_SIZES = (16, 18, 32, 36)  # the menu bar's icon, and on a Retina screen
SMALL_UP_TO = 32  # the 16-pixel master up to this size, the 64-unit one above


class TrayState(StrEnum):
    LISTENING = "listening"  # captioning: the dots pink
    IDLE = "idle"  # nothing being captioned: the dots grey
    PAUSED = "paused"  # the learner paused captions: a pause mark


def render(master: str, size: int) -> QImage:
    """The master `assets/icons/<master>.svg` drawn at `size` x `size`
    pixels. Raises if the master is missing: `--check-install` then says so
    for a packed app with a part left out."""
    renderer = QSvgRenderer(str(ICONS / f"{master}.svg"))
    if not renderer.isValid():
        raise FileNotFoundError(f"no icon master {master}.svg in {ICONS}")
    image = QImage(size, size, QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(Qt.GlobalColor.transparent)
    painter = QPainter(image)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    renderer.render(painter, QRectF(0, 0, size, size))
    painter.end()
    return image


def app_image(size: int) -> QImage:
    """The app icon at one size, from the master that suits it."""
    return render("polyglotic-16" if size <= SMALL_UP_TO else "polyglotic", size)


@cache
def app_icon() -> QIcon:
    icon = QIcon()
    for size in ICO_SIZES:
        icon.addPixmap(QPixmap.fromImage(app_image(size)))
    return icon


def logo(size: int, dark: bool) -> QPixmap:
    """The logo inside the window: on its dark modes, paper for ink (the
    ink square would vanish on a dark sidebar), as the dark taskbar's tray
    icon. `size` in device pixels."""
    return QPixmap.fromImage(render("polyglotic-dark" if dark else "polyglotic", size))


@cache
def tray_icon(state: TrayState, light_taskbar: bool) -> QIcon:
    """The tray icon in `state`, for a light or a dark taskbar."""
    master = f"tray-{'light' if light_taskbar else 'dark'}-{state}"
    icon = QIcon()
    for size in TRAY_SIZES:
        icon.addPixmap(QPixmap.fromImage(render(master, size)))
    return icon


def menu_bar_icon(state: TrayState, _light_menu_bar: bool = True) -> QIcon:
    """The Mac's menu-bar icon in `state`: a template (`isMask`), which macOS
    draws for a light or a dark menu bar itself (the flag is ignored)."""
    return _template(state)


@cache
def _template(state: TrayState) -> QIcon:
    icon = QIcon()
    for size in MENU_BAR_SIZES:
        icon.addPixmap(QPixmap.fromImage(render(f"tray-template-{state}", size)))
    icon.setIsMask(True)
    return icon


IDLE_DOT_SHARE = 0.38
"""Fraction of the tray tile occupied by the idle dot (0–0.5), legible at 16 px."""
IDLE_RING_SHARE = 0.07
"""Clear margin around the dot as a fraction of the tile (0–0.1)."""


@cache
def with_idle_dot(base: QIcon, amber: str) -> QIcon:
    """Badge every native size. On a Mac the cutout separates the template dot."""
    icon = QIcon()
    for size in base.availableSizes():
        image = (
            base.pixmap(size)
            .toImage()
            .convertToFormat(QImage.Format.Format_ARGB32_Premultiplied)
        )
        side = image.width()
        dot = side * IDLE_DOT_SHARE
        ring = side * IDLE_RING_SHARE
        circle = QRectF(side - dot, side - dot, dot, dot)
        painter = QPainter(image)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(Qt.GlobalColor.black if base.isMask() else QColor(amber))
        painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_Clear)
        painter.drawEllipse(circle.adjusted(-ring, -ring, ring, ring))
        painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceOver)
        painter.drawEllipse(circle)
        painter.end()
        icon.addPixmap(QPixmap.fromImage(image))
    icon.setIsMask(base.isMask())
    return icon
