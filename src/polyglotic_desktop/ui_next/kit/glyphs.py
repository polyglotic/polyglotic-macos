"""The caption windows' small icons - word links, lock, settings, close,
more and the mic - and Settings' sections' and cards' marks, drawn with QPainter, so
they're the same on every OS.

They were Windows' icon font, Segoe Fluent Icons, whose private-use
characters are empty boxes wherever the font isn't installed - macOS,
Linux, and any Windows without it. Drawn here in
that font's manner and at its size: outlines on a 16-unit square that is
the font's em box, a stroke one unit wide (at least a pixel), round ends,
so the band looks as it did on Windows.
"""

import atexit
import math
from collections import OrderedDict
from enum import StrEnum
from functools import cache

from PySide6.QtCore import QPointF, QRectF, QSize, Qt
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontInfo,
    QFontMetrics,
    QGuiApplication,
    QIcon,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QPixmapCache,
)

GRID = 16.0
"""The icons' design square: the icon font's em box."""
STROKE = 1.25
"""Units: the font's strokes as Windows draws them at this size, hinted a
little heavier than their outlines."""
SCALES = (1.0, 1.25, 1.5, 1.75, 2.0, 2.5, 3.0)
"""Display scales an icon carries a pixmap for: Windows' usual steps."""


WIDTH_FROM = ["Segoe Fluent Icons", "Segoe MDL2 Assets"]
"""Use Windows' icon fonts only for measurement, so
a button keeps the width it had - its glyph an em wide and a space either
side - and the band lays out as it did on Windows. Where they aren't
installed, their space is taken as a third of an em."""


class Glyph(StrEnum):
    HOME = "home"
    """The main window's Home: a house."""
    WORDS = "words"
    """The main window's Words: an open book."""
    LEARNING = "learning"
    """The main window's Learning: a sprout."""
    HISTORY = "history"
    """The main window's History: a clock with a counter-clockwise arrow."""
    ACCOUNT = "account"
    """The main window's Account: a person."""
    HELP = "help"
    """The main window's Help: a question mark in a circle."""
    SEARCH = "search"
    BACK = "back"
    """Return / Back navigation arrow: a left-pointing arrow."""
    EXPORT = "export"
    """Export / save transcript: an arrow up out of a tray."""
    CHEVRON_LEFT = "chevron_left"
    CHEVRON_RIGHT = "chevron_right"
    CHEVRON_UP = "chevron_up"
    CHEVRON_DOWN = "chevron_down"
    LOCK = "lock"
    SETTINGS = "settings"
    CLOSE = "close"
    MINIMISE = "minimise"
    MORE = "more"
    MIC = "mic"
    MIC_OFF = "mic_off"
    LINKS = "links"
    REPORT = "report"
    COPY = "copy"
    """A caption's Copy button: two overlapping pages."""
    SAVE = "save"
    """A caption's Save button: a bookmark ribbon."""
    SAVE_FILLED = "save_filled"
    """A caption already in Saved sentences: the filled bookmark ribbon."""
    CHECK = "check"
    """A word's Known toggle tick."""
    PLUS = "plus"
    """Save a word or add an item."""
    CALENDAR = "calendar"
    """Session date chip."""
    WAVE = "wave"
    """Audio kept chip."""
    SPARK = "spark"
    """New words heading and stat."""
    PLAY = "play"
    """Line action Listen: a right-pointing play triangle."""
    PAUSE = "pause"
    """Session player Pause: two vertical bars."""
    PREVIOUS = "previous"
    """Session player Previous caption: a bar and left-pointing triangle."""
    NEXT = "next"
    """Session player Next caption: a right-pointing triangle and bar."""
    STOP = "stop"
    """Line action Stop while speaking: a rounded square."""
    EDIT = "edit"
    """Line action Edit: a diagonal pencil."""
    SHOW_IN_TRANSCRIPT = "show_in_transcript"
    """Line action Show in transcript: an arrow out of a box."""
    SIDE_PANEL = "side_panel"
    """The caption bar's Side panel button: a window with a right-hand panel."""
    DELETE = "delete"
    """A History tile's Delete: a bin with a lid."""
    PIN = "pin"
    """A push pin marks Keep on a History tile."""
    SHIELD = "shield"
    """A shield marks a session pinned by collection membership."""
    SPEAKER = "speaker"
    """The lookup card's "say it": a speaker, one wave."""
    SPEAKING = "speaking"
    """...while it says the word: two waves."""
    NO_VOICE = "no_voice"
    """...with no voice for the word's language: a speaker and a cross."""
    FILL = "fill"
    """Lines as wide as the window, a pair of them over another - text
    justified (Settings > Presets)."""

    # Settings' sections and cards:
    # always beside their words, never alone (NN/g's icon usability)
    LOOK = "look"
    """Settings > Look: a caption's panel, two lines of text on it."""
    READINGS = "readings"
    """Settings > Readings: a short line over a letter - ruby, a reading."""
    TIMING = "timing"
    """Settings > Timing: a clock."""
    LANGUAGES = "languages"
    """The caption bar's language choices: a globe."""
    SPEECH = "speech"
    """Settings > Speech: a speech bubble."""
    APP = "app"
    """Settings > App: a window."""
    BEHAVIOUR = "behaviour"
    """Timing's Behaviour: lines arriving, an arrow down beside them."""
    RESET = "reset"
    """Look's Reset: an arrow going round."""
    FONTS = "fonts"
    """Look's Fonts: a capital A and a small a - a face."""
    TEXT_SIZE = "text_size"
    """App's Text size: a small A and a large one."""
    THEME = "theme"
    """App's Appearance: a circle, half filled - light and dark."""
    TRANSCRIPTS = "transcripts"
    """App's Transcripts: a page of lines."""
    KEYS = "keys"
    """App's Hotkeys: a keyboard."""
    UPDATES = "updates"
    """App's Updates: an arrow down into a tray."""
    START = "start"
    """App's Start at sign-in: a power symbol."""
    ABOUT = "about"
    """App's About: an i in a circle."""


def _gear() -> QPainterPath:
    """Six teeth around the centre, and the hole."""
    outer, inner = 7.4, 5.5
    path = QPainterPath()
    for tooth in range(6):
        middle = math.radians(tooth * 60 - 90)
        for offset, radius in ((-21, inner), (-11, outer), (11, outer), (21, inner)):
            angle = middle + math.radians(offset)
            point = QPointF(8 + radius * math.cos(angle), 8 + radius * math.sin(angle))
            if path.elementCount() == 0:
                path.moveTo(point)
            else:
                path.lineTo(point)
    path.closeSubpath()
    path.addEllipse(QPointF(8, 8), 2.4, 2.4)
    return path


def _poly(path: QPainterPath, coords: tuple[float, ...], closed: bool = False) -> None:
    path.moveTo(coords[0], coords[1])
    for i in range(2, len(coords), 2):
        path.lineTo(coords[i], coords[i + 1])
    if closed:
        path.closeSubpath()


_POLYLINES: dict[Glyph, tuple[tuple[float, ...], ...]] = {
    Glyph.HOME: (
        (1.5, 7.25, 8, 1.75, 14.5, 7.25),
        (3.25, 6, 3.25, 14.25, 12.75, 14.25, 12.75, 6),
        (6.25, 14.25, 6.25, 9.25, 9.75, 9.25, 9.75, 14.25),
    ),
    Glyph.BACK: ((13.25, 8.0, 3.0, 8.0), (7.5, 3.5, 3.0, 8.0, 7.5, 12.5)),
    Glyph.EXPORT: (
        (8.0, 10.25, 8.0, 2.0),
        (4.75, 5.25, 8.0, 2.0, 11.25, 5.25),
        (2.25, 10.75, 2.25, 14.0, 13.75, 14.0, 13.75, 10.75),
    ),
    Glyph.CHEVRON_LEFT: ((10, 3.5, 5.5, 8, 10, 12.5),),
    Glyph.CHEVRON_RIGHT: ((6, 3.5, 10.5, 8, 6, 12.5),),
    Glyph.CHEVRON_UP: ((3.5, 10, 8, 5.5, 12.5, 10),),
    Glyph.CHEVRON_DOWN: ((3.5, 6, 8, 10.5, 12.5, 6),),
    Glyph.CLOSE: ((3.25, 3.25, 12.75, 12.75), (12.75, 3.25, 3.25, 12.75)),
    Glyph.MINIMISE: ((3.25, 8, 12.75, 8),),
    Glyph.REPORT: ((3.5, 15, 3.5, 1.5, 12.75, 1.5, 10.5, 5, 12.75, 8.5, 3.5, 8.5),),
    Glyph.PAUSE: ((5.25, 2.75, 5.25, 13.25), (10.75, 2.75, 10.75, 13.25)),
    Glyph.PIN: (
        (5.0, 1.75, 11.0, 1.75),
        (6.25, 1.75, 6.25, 6.25, 3.75, 9.5, 12.25, 9.5, 9.75, 6.25, 9.75, 1.75),
        (8.0, 9.5, 8.0, 14.5),
    ),
    Glyph.FILL: tuple((1.75, y, 14.25, y) for y in (2.5, 6.0, 10.0, 13.5)),
    Glyph.READINGS: (
        (4.5, 2.5, 11.5, 2.5),
        (4, 13.75, 8, 5.5, 12, 13.75),
        (5.5, 10.75, 10.5, 10.75),
    ),
    Glyph.BEHAVIOUR: (
        (1.75, 3.5, 14.25, 3.5),
        (1.75, 8.0, 9.5, 8.0),
        (1.75, 12.5, 7.0, 12.5),
        (12.75, 7.25, 12.75, 13.25),
        (10.5, 11, 12.75, 13.25, 15, 11),
    ),
    Glyph.TEXT_SIZE: (
        (1.25, 13.5, 3.75, 7.5, 6.25, 13.5),
        (2.1, 11.5, 5.4, 11.5),
        (7.25, 13.5, 11, 2.75, 14.75, 13.5),
        (8.6, 9.75, 13.4, 9.75),
    ),
    Glyph.UPDATES: (
        (8, 1.75, 8, 10),
        (4.75, 6.75, 8, 10, 11.25, 6.75),
        (2.25, 10.75, 2.25, 14, 13.75, 14, 13.75, 10.75),
    ),
    Glyph.CHECK: ((3.0, 8.5, 6.6, 12.1, 13.2, 4.3),),
    Glyph.PLUS: ((8.0, 3.0, 8.0, 13.0), (3.0, 8.0, 13.0, 8.0)),
    Glyph.WAVE: (
        (2.5, 7.0, 2.5, 9.0),
        (5.25, 5.0, 5.25, 11.0),
        (8.0, 3.0, 8.0, 13.0),
        (10.75, 5.0, 10.75, 11.0),
        (13.5, 7.0, 13.5, 9.0),
    ),
}

_CLOSED_POLYS: dict[Glyph, tuple[float, ...]] = {
    Glyph.PLAY: (4.5, 2.75, 13.0, 8.0, 4.5, 13.25),
    Glyph.SPARK: (
        8.0,
        2.0,
        9.4,
        6.6,
        14.0,
        8.0,
        9.4,
        9.4,
        8.0,
        14.0,
        6.6,
        9.4,
        2.0,
        8.0,
        6.6,
        6.6,
    ),
}


def _draw_nav(glyph: Glyph, lines: QPainterPath, dots: QPainterPath) -> bool:
    if glyph is Glyph.WORDS:
        lines.moveTo(1.5, 3)
        lines.quadTo(5, 2, 8, 4.25)
        lines.quadTo(11, 2, 14.5, 3)
        lines.lineTo(14.5, 13.5)
        lines.quadTo(11, 12.5, 8, 14.5)
        lines.quadTo(5, 12.5, 1.5, 13.5)
        lines.closeSubpath()
        _poly(lines, (8, 4.25, 8, 14.5))
    elif glyph is Glyph.LEARNING:
        # Sprout stays legible at 13--15 px sidebar sizes.
        lines.moveTo(8, 14.5)
        lines.lineTo(8, 6)
        lines.cubicTo(5.5, 6, 3.25, 4.5, 2.5, 2)
        lines.cubicTo(5.75, 1.75, 7.75, 3.25, 8, 6)
        lines.cubicTo(8.25, 3.25, 10.25, 1.75, 13.5, 2)
        lines.cubicTo(12.75, 4.5, 10.5, 6, 8, 6)
    elif glyph is Glyph.HISTORY:
        ring = QRectF(2.25, 2.25, 11.5, 11.5)
        lines.arcMoveTo(ring, 150)
        lines.arcTo(ring, 150, -300)
        _poly(lines, (2.25, 2.5, 3.0, 5.15, 5.65, 4.6))
        _poly(lines, (8, 4.75, 8, 8, 10.5, 9.75))
    elif glyph is Glyph.ACCOUNT:
        lines.addEllipse(QPointF(8, 4.5), 3, 3)
        lines.moveTo(2.25, 14.5)
        lines.cubicTo(2.75, 9.5, 5, 8.5, 8, 8.5)
        lines.cubicTo(11, 8.5, 13.25, 9.5, 13.75, 14.5)
    elif glyph is Glyph.HELP:
        lines.addEllipse(QPointF(8, 8), 6.25, 6.25)
        lines.moveTo(5.75, 6)
        lines.cubicTo(6, 3.25, 10.5, 3.25, 10.5, 6)
        lines.cubicTo(10.5, 7.75, 8, 7.75, 8, 10)
        dots.addEllipse(QPointF(8, 12.25), 0.75, 0.75)
    elif glyph is Glyph.SEARCH:
        lines.addEllipse(QPointF(6.75, 6.75), 4.5, 4.5)
        _poly(lines, (10, 10, 14, 14))
    elif glyph is Glyph.LANGUAGES:
        lines.addEllipse(QRectF(1.5, 1.5, 13, 13))
        lines.addEllipse(QRectF(5, 1.5, 6, 13))
        _poly(lines, (1.5, 8, 14.5, 8))
    elif glyph is Glyph.LOCK:
        lines.addRoundedRect(QRectF(2.25, 6.5, 11.5, 8.75), 2, 2)
        _poly(lines, (4.5, 6.5, 4.5, 4.5))
        lines.arcTo(QRectF(4.5, 1, 7, 7), 180, -180)
        lines.lineTo(11.5, 6.5)
        dots.addEllipse(QPointF(8, 10.9), 0.9, 0.9)
    elif glyph is Glyph.MORE:
        for x in (2.5, 8.0, 13.5):
            dots.addEllipse(QPointF(x, 8), 1.25, 1.25)
    elif glyph is Glyph.LINKS:
        _poly(lines, (6.5, 4.5, 4.5, 4.5))
        lines.arcTo(QRectF(1, 4.5, 7, 7), 90, 180)
        lines.lineTo(6.5, 11.5)
        _poly(lines, (9.5, 4.5, 11.5, 4.5))
        lines.arcTo(QRectF(8, 4.5, 7, 7), 90, -180)
        lines.lineTo(9.5, 11.5)
        _poly(lines, (5.5, 8, 10.5, 8))
    else:
        return False
    return True


def _draw_media(glyph: Glyph, lines: QPainterPath, dots: QPainterPath) -> bool:
    if glyph is Glyph.COPY:
        lines.addRoundedRect(QRectF(5.5, 5.25, 8.25, 9.0), 1.5, 1.5)
        lines.moveTo(10.5, 5.25)
        lines.lineTo(10.5, 3.25)
        lines.quadTo(10.5, 2.0, 9.25, 2.0)
        lines.lineTo(3.5, 2.0)
        lines.quadTo(2.25, 2.0, 2.25, 3.25)
        lines.lineTo(2.25, 9.75)
        lines.quadTo(2.25, 11.0, 3.5, 11.0)
        lines.lineTo(5.5, 11.0)
    elif glyph is Glyph.PREVIOUS:
        _poly(lines, (3.25, 3.0, 3.25, 13.0))
        _poly(lines, (12.75, 3.25, 5.5, 8.0, 12.75, 12.75), closed=True)
    elif glyph is Glyph.NEXT:
        _poly(lines, (3.25, 3.25, 10.5, 8.0, 3.25, 12.75), closed=True)
        _poly(lines, (12.75, 3.0, 12.75, 13.0))
    elif glyph is Glyph.STOP:
        lines.addRoundedRect(QRectF(3.5, 3.5, 9.0, 9.0), 1.5, 1.5)
    elif glyph is Glyph.EDIT:
        _poly(
            lines,
            (2.25, 13.75, 3.25, 10.25, 10.75, 2.75, 13.25, 5.25, 5.75, 12.75),
            closed=True,
        )
        _poly(lines, (9.25, 4.25, 11.75, 6.75))
    elif glyph is Glyph.SHOW_IN_TRANSCRIPT:
        lines.moveTo(8.5, 3.0)
        lines.lineTo(3.5, 3.0)
        lines.quadTo(2.25, 3.0, 2.25, 4.25)
        lines.lineTo(2.25, 12.5)
        lines.quadTo(2.25, 13.75, 3.5, 13.75)
        lines.lineTo(11.75, 13.75)
        lines.quadTo(13.0, 13.75, 13.0, 12.5)
        lines.lineTo(13.0, 7.5)
        _poly(lines, (7.5, 8.5, 13.75, 2.25))
        _poly(lines, (10.0, 2.25, 13.75, 2.25, 13.75, 6.0))
    elif glyph is Glyph.DELETE:
        _poly(lines, (2.25, 4.0, 13.75, 4.0))
        _poly(lines, (6.0, 4.0, 6.0, 2.0, 10.0, 2.0, 10.0, 4.0))
        lines.moveTo(3.75, 4.0)
        lines.lineTo(4.5, 13.25)
        lines.quadTo(4.6, 14.25, 5.6, 14.25)
        lines.lineTo(10.4, 14.25)
        lines.quadTo(11.4, 14.25, 11.5, 13.25)
        lines.lineTo(12.25, 4.0)
        _poly(lines, (6.75, 6.75, 6.75, 11.5))
        _poly(lines, (9.25, 6.75, 9.25, 11.5))
    elif glyph is Glyph.SHIELD:
        _poly(lines, (8.0, 1.75, 13.25, 3.75, 13.25, 7.75))
        lines.cubicTo(13.25, 11.25, 10.8, 13.35, 8.0, 14.5)
        lines.cubicTo(5.2, 13.35, 2.75, 11.25, 2.75, 7.75)
        lines.lineTo(2.75, 3.75)
        lines.closeSubpath()
    elif glyph is Glyph.SIDE_PANEL:
        lines.addRoundedRect(QRectF(1.75, 2.75, 12.5, 10.5), 1.75, 1.75)
        _poly(lines, (10.25, 2.75, 10.25, 13.25))
    elif glyph in (Glyph.MIC, Glyph.MIC_OFF):
        lines.addRoundedRect(QRectF(5.5, 0.75, 5, 9.5), 2.5, 2.5)
        lines.moveTo(3, 7.25)
        lines.arcTo(QRectF(3, 2.25, 10, 10), 180, 180)
        _poly(lines, (8, 12.75, 8, 15.25))
        if glyph is Glyph.MIC_OFF:
            _poly(lines, (2.25, 2.25, 13.75, 13.75))
    elif glyph in (Glyph.SPEAKER, Glyph.SPEAKING, Glyph.NO_VOICE):
        _poly(
            lines,
            (1.5, 5.75, 4.25, 5.75, 7.75, 2.5, 7.75, 13.5, 4.25, 10.25, 1.5, 10.25),
            closed=True,
        )
        if glyph is Glyph.NO_VOICE:
            _poly(lines, (10.5, 5.75, 14.75, 10.25))
            _poly(lines, (14.75, 5.75, 10.5, 10.25))
        else:
            for r in (3.25, 6.0) if glyph is Glyph.SPEAKING else (3.25,):
                wave = QRectF(7.75 - r, 8 - r, 2 * r, 2 * r)
                lines.arcMoveTo(wave, -45)
                lines.arcTo(wave, -45, 90)
    else:
        return False
    return True


def _settings_outline(glyph: Glyph, lines: QPainterPath, dots: QPainterPath) -> None:
    """Draw Settings section and card icons on a 16-unit grid."""
    if glyph is Glyph.LOOK:
        lines.addRoundedRect(QRectF(1.75, 3.25, 12.5, 9.5), 2, 2)
        _poly(lines, (4.5, 6.5, 11.5, 6.5))
        _poly(lines, (6, 9.5, 10, 9.5))
    elif glyph is Glyph.TIMING:
        lines.addEllipse(QPointF(8, 8), 6, 6)
        _poly(lines, (8, 4.5, 8, 8, 10.5, 9.75))
    elif glyph is Glyph.SPEECH:
        _poly(lines, (4.5, 2.5, 11.5, 2.5))
        lines.arcTo(QRectF(10.5, 2.5, 4, 4), 90, -90)
        lines.lineTo(14.5, 9)
        lines.arcTo(QRectF(10.5, 7, 4, 4), 0, -90)
        lines.lineTo(7.5, 11)
        lines.lineTo(4.5, 13.75)
        lines.lineTo(4.5, 11)
        lines.arcTo(QRectF(1.5, 7, 4, 4), 270, -90)
        lines.lineTo(1.5, 4.5)
        lines.arcTo(QRectF(1.5, 2.5, 4, 4), 180, -90)
        lines.closeSubpath()
    elif glyph is Glyph.APP:
        lines.addRoundedRect(QRectF(1.75, 2.75, 12.5, 10.5), 1.75, 1.75)
        _poly(lines, (1.75, 5.75, 14.25, 5.75))
    elif glyph is Glyph.RESET:
        ring = QRectF(2.5, 2.5, 11, 11)
        lines.arcMoveTo(ring, 50)
        lines.arcTo(ring, 50, 280)
        _poly(lines, (12.25, 1.5, 11.75, 4.75, 8.5, 4.25))
    elif glyph is Glyph.FONTS:
        _poly(lines, (1.25, 13.5, 5, 2.75, 8.75, 13.5))
        _poly(lines, (2.55, 9.75, 7.45, 9.75))
        lines.addEllipse(QPointF(11.9, 11.1), 2.4, 2.4)
        _poly(lines, (14.3, 8.5, 14.3, 13.5))
    elif glyph is Glyph.THEME:
        lines.addEllipse(QPointF(8, 8), 6, 6)
        dots.moveTo(8, 2)
        dots.arcTo(QRectF(2, 2, 12, 12), 90, 180)
        dots.closeSubpath()
    elif glyph is Glyph.TRANSCRIPTS:
        lines.addRoundedRect(QRectF(3, 1.75, 10, 12.5), 1.75, 1.75)
        for y in (5.0, 8.0, 11.0):
            _poly(lines, (5.5, y, 10.5, y))
    elif glyph is Glyph.KEYS:
        lines.addRoundedRect(QRectF(1.25, 3.75, 13.5, 8.5), 1.75, 1.75)
        for x in (4.0, 6.65, 9.35, 12.0):
            dots.addEllipse(QPointF(x, 6.75), 0.75, 0.75)
        _poly(lines, (5, 9.5, 11, 9.5))
    elif glyph is Glyph.START:
        ring = QRectF(2.25, 2.75, 11.5, 11.5)
        lines.arcMoveTo(ring, 120)
        lines.arcTo(ring, 120, 300)
        _poly(lines, (8, 1.5, 8, 7.75))
    elif glyph is Glyph.ABOUT:
        lines.addEllipse(QPointF(8, 8), 6, 6)
        _poly(lines, (8, 7.25, 8, 11.25))
        dots.addEllipse(QPointF(8, 4.9), 0.85, 0.85)
    elif glyph is Glyph.CALENDAR:
        lines.addRoundedRect(QRectF(2.25, 3.5, 11.5, 10.25), 1.5, 1.5)
        _poly(lines, (2.25, 6.75, 13.75, 6.75))
        _poly(lines, (5.75, 2.0, 5.75, 4.5))
        _poly(lines, (10.25, 2.0, 10.25, 4.5))


@cache
def _outline(glyph: Glyph) -> tuple[QPainterPath, QPainterPath]:
    """`glyph`'s lines (stroked) and dots (filled), on the 16-unit grid."""
    lines, dots = QPainterPath(), QPainterPath()
    if (segs := _POLYLINES.get(glyph)) is not None:
        for seg in segs:
            _poly(lines, seg)
    elif (poly := _CLOSED_POLYS.get(glyph)) is not None:
        _poly(lines, poly, closed=True)
    elif glyph is Glyph.SETTINGS:
        lines = _gear()
    elif glyph in (Glyph.SAVE, Glyph.SAVE_FILLED):
        lines.moveTo(3.5, 14.0)
        lines.lineTo(3.5, 3.25)
        lines.quadTo(3.5, 2.0, 4.75, 2.0)
        lines.lineTo(11.25, 2.0)
        lines.quadTo(12.5, 2.0, 12.5, 3.25)
        lines.lineTo(12.5, 14.0)
        lines.lineTo(8.0, 10.75)
        lines.closeSubpath()
        if glyph is Glyph.SAVE_FILLED:
            dots.addPath(lines)
            lines = QPainterPath()
    elif not _draw_nav(glyph, lines, dots) and not _draw_media(glyph, lines, dots):
        _settings_outline(glyph, lines, dots)
    return lines, dots


def paint(painter: QPainter, glyph: Glyph, box: QRectF, color: QColor) -> None:
    """`glyph` in the square `box`, in `color`."""
    scale = box.width() / GRID
    lines, dots = _outline(glyph)
    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.translate(box.topLeft())
    painter.scale(scale, scale)
    pen = QPen(color, STROKE)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    painter.setPen(pen)
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.drawPath(lines)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(color)
    painter.drawPath(dots)
    painter.restore()


def text_width(px: int) -> int:
    """The room a glyph of Windows' icon font at `px` pixels took as a
    button's text: itself (an em) and a space either side."""
    font = QFont()
    font.setFamilies(WIDTH_FROM)
    font.setPixelSize(px)
    if QFontInfo(font).family() in WIDTH_FROM:
        space = QFontMetrics(font).horizontalAdvance(" ")
    else:  # not installed (macOS, Linux): their space, about a third of an em
        space = round(px / 3)
    return px + 2 * space


_ICON_CACHE_LIMIT = 512
_ICON_CACHE_APP: int | None = None
_ICON_CACHE: OrderedDict[tuple[Glyph, str, int, str | None, str | None], QIcon] = (
    OrderedDict()
)


def _clear_icon_cache() -> None:
    global _ICON_CACHE_APP
    _ICON_CACHE.clear()
    _ICON_CACHE_APP = None


atexit.register(_clear_icon_cache)


def icon(
    glyph: Glyph,
    color: str,
    size: int,
    disabled: str | None = None,
    on: str | None = None,
) -> QIcon:
    """`glyph` as an icon `size` pixels square, sharp at each display scale;
    in `disabled`'s colour while its button is off to clicks (Qt's own greying leaves
    a near-white glyph near white); in `on`'s while its
    button is checked (Settings' chosen section)."""
    global _ICON_CACHE_APP
    app = QGuiApplication.instance()
    app_id = id(app) if app is not None else None
    if app_id != _ICON_CACHE_APP:
        _clear_icon_cache()
        _ICON_CACHE_APP = app_id
        if app is not None:
            app.aboutToQuit.connect(_clear_icon_cache)
    key = (glyph, color, size, disabled, on)
    cached = _ICON_CACHE.get(key)
    if cached is not None:
        _ICON_CACHE.move_to_end(key)
        return QIcon(cached)
    found = QIcon()
    modes = [(QIcon.Mode.Normal, QIcon.State.Off, color)]
    if disabled is not None:
        modes.append((QIcon.Mode.Disabled, QIcon.State.Off, disabled))
    if on is not None:
        modes.append((QIcon.Mode.Normal, QIcon.State.On, on))
    for mode, state, ink in modes:
        for scale in SCALES:
            pixmap_key = f"polyglotic.glyph:{glyph.value}:{ink}:{size}:{scale}"
            pixmap = QPixmap()
            if not QPixmapCache.find(pixmap_key, pixmap):
                side = round(size * scale)
                pixmap = QPixmap(QSize(side, side))
                pixmap.setDevicePixelRatio(scale)
                pixmap.fill(Qt.GlobalColor.transparent)
                painter = QPainter(pixmap)
                paint(
                    painter,
                    glyph,
                    QRectF(0, 0, side / scale, side / scale),
                    QColor(ink),
                )
                painter.end()
                QPixmapCache.insert(pixmap_key, pixmap)
            found.addPixmap(pixmap, mode, state)
    if app_id is not None:
        _ICON_CACHE[key] = found
        if len(_ICON_CACHE) > _ICON_CACHE_LIMIT:
            _ICON_CACHE.popitem(last=False)
    return QIcon(found)
