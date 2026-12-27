"""Window theme tokens and per-window stylesheets (never QApplication.setStyleSheet).

``main`` supplies colours from ``ui.theme`` as a ``Theme``; painted controls read
``current()`` at paint time. Text sizes scale through ``px()`` combining the OS
accessibility factor and the app's text-size setting; paddings, borders, gaps,
and caption sizes are unaffected.
"""

import sys
import tempfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import NamedTuple

from PySide6.QtGui import QColor, QFont, QFontDatabase, QGuiApplication
from PySide6.QtWidgets import QApplication, QMenu, QToolTip

from polyglotic_desktop.ui_next.kit import caption_faces, fonts
from polyglotic_desktop.ui_next.views.contrast import readable_on

_SETTINGS_LINK_PADDING = "8px 12px"
"""Vertical 6–10 px, horizontal 10–14 px, for readable multiline links."""
_SETTINGS_ROW_RADIUS = 8
"""Logical pixels (6–10) to match the rounded focus outline to the row."""


def button_text(text: str) -> str:
    """Show literal ampersands in a Qt button or menu action."""
    return text.replace("&", "&&")


def _chinese(traditional: bool) -> tuple[list[str], list[str]]:
    """The interface's Chinese faces: Windows' - Traditional's (JhengHei)
    first for a Traditional interface - and another OS's own (`fonts`)."""
    chinese = ["Microsoft YaHei UI", "Microsoft JhengHei UI"]
    others = [*fonts.also("zh"), *fonts.also("zh-hant")]
    if traditional:
        chinese.reverse()
        others = [*fonts.also("zh-hant"), *fonts.also("zh")]
    return chinese, others


SCRIPT_FACES = {
    "ja": ["Yu Gothic UI", "Meiryo UI"],
    "ko": ["Malgun Gothic"],
    "th": ["Leelawadee UI"],
    "hi": ["Nirmala UI"],
}
"""An interface language's own script's faces on Windows, put before the
Chinese ones: a Japanese interface's kanji in a
Japanese face, never YaHei's Chinese shapes; Hangul, Thai and Devanagari
in Windows' own interface faces for them."""

INTERFACE_SCRIPTS = {"ja": "ja", "ko": "ko", "th": "th", "hi": "deva"}
"""An interface language's script, for another OS's own faces for it
(`fonts.also`)."""


def script_faces(language: str, system: str = sys.platform) -> list[str]:
    """Return script-specific UI faces for `language` before Chinese fallbacks."""
    script = INTERFACE_SCRIPTS.get(language, "")
    return [*SCRIPT_FACES.get(language, []), *fonts.also(script, system)]


def _ui_families(traditional: bool, language: str = "") -> list[str]:
    """Return UI font stack: system Latin, script face, then Chinese fallbacks."""
    chinese, others = _chinese(traditional)
    return [
        "Segoe UI Variable Text",
        "Segoe UI",
        *fonts.also("latin"),
        *script_faces(language),
        *chinese,
        *others,
    ]


UI_FAMILIES = _ui_families(traditional=False)
_UI_FAMILY_CSS = ", ".join(f"'{f}'" for f in UI_FAMILIES)
SYMBOLS = "Segoe UI Symbol"
"""Where a symbol in the interface's text (▾ ▴ ▸ ⚙) comes from when the
text's own fonts lack it: in every Windows since 7."""
_WITH_SYMBOLS = (
    *UI_FAMILIES,
    "Segoe UI Variable Display",  # the lookup card's and captions' Latin
    "Microsoft YaHei",
    "Microsoft JhengHei",
)


def use_interface_language(language: str, listed: bool = True) -> None:
    """Configure UI font substitutions for `language` (set `listed=False` before font scan)."""
    global _UI_FAMILY_CSS
    traditional = language == "zh_TW"
    use_symbols()
    use_chinese_behind_every_font(traditional, script_faces(language), listed)
    if listed:
        caption_faces.log_missing_cjk_fonts()
    UI_FAMILIES[:] = _ui_families(traditional, language)
    _UI_FAMILY_CSS = ", ".join(f"'{f}'" for f in UI_FAMILIES)


CHINESE_FACES = frozenset(
    face.lower()
    for faces in (
        *(_chinese(False)),
        *(_chinese(True)),
        *(script_faces(language) for language in INTERFACE_SCRIPTS),
    )
    for face in faces
)
"""Every face `use_chinese_behind_every_font` may put behind a family, as
Qt keeps the faces behind one: in lower case."""


def use_chinese_behind_every_font(
    traditional: bool, own: Sequence[str] = (), listed: bool = True
) -> None:
    """Insert script and Chinese fallbacks after SYMBOLS in Qt font substitutions."""
    chinese, others = _chinese(traditional)
    named = {*_WITH_SYMBOLS, *QGuiApplication.font().families()}
    for family in {*QFontDatabase.families(), *named} if listed else named:
        kept = [f for f in QFont.substitutes(family) if f not in CHINESE_FACES]
        symbols = SYMBOLS.lower()  # Qt keeps them in lower case
        at = kept.index(symbols) + 1 if symbols in kept else 0
        QFont.removeSubstitutions(family)
        QFont.insertSubstitutions(
            family, [*kept[:at], *own, *chinese, *others, *kept[at:]]
        )


def ui_font() -> QFont:
    """Return a QFont carrying `UI_FAMILIES` for windows without a stylesheet."""
    font = QFont()
    font.setFamilies(list(UI_FAMILIES))
    return font


def use_symbols() -> None:
    """SYMBOLS behind every font the interface names
    (`QFont.insertSubstitution`). A symbol takes the script of the text
    before it, and the fonts tried for it are that script's: after
    Chinese text, Chinese fonts, which lack ▾ - so "收藏到 ▾" drew a box
    offscreen (the UI lab), and on Windows came from whatever font
    Windows found (MS UI Gothic, a Japanese one, on one Windows installation). Never
    twice: Qt keeps one of each."""
    for family in _WITH_SYMBOLS:
        QFont.insertSubstitution(family, SYMBOLS)


# Margin, dark: the default window theme (ui.theme.MARGIN.dark)
MARGIN_DARK = {
    "BG": "#11151d",
    "SIDEBAR": "#141922",
    "SURFACE": "#181d27",
    "SURFACE_2": "#1f2532",
    "SURFACE_3": "#232b3a",
    "BORDER": "#2a3140",
    "TEXT": "#e9ecf1",
    "TEXT_DIM": "#a3abb9",
    "TEXT_FAINT": "#8c95a5",
    "ACCENT": "#e9ecf1",
    "ACCENT_HOVER": "#ffffff",
    "ACCENT_TEXT": "#11151d",
    "SUCCESS": "#6fcf97",
    "WARNING": "#f2c14e",
    "DANGER": "#ff8a80",
    "FOCUS": "#ff8fbe",
    "MARKER": "#5c2440",
    "NAV_HOME": "#6fa3eb",
    "NAV_WORDS": "#e0a45c",
    "NAV_LEARNING": "#5ac896",
    "NAV_HISTORY": "#4dbcc7",
    "NAV_ACCOUNT": "#b28ee8",
}

SIDEBAR_SECTION_TOKENS: Mapping[str, str] = {
    "home": "NAV_HOME",
    "words": "NAV_WORDS",
    "progress": "NAV_HISTORY",
    "learning": "NAV_LEARNING",
    "account": "NAV_ACCOUNT",
}
"""Main sidebar sections and their theme hue tokens."""

SIDEBAR_PILL_ALPHA = 0.16
"""Alpha ratio (0–1, range 0.10–0.22) for the selected sidebar pill's tint of
its section hue: visible against SIDEBAR while keeping selected text >= 4.5:1
and selected icons >= 3:1 in both themes."""

SIDEBAR_ICON_REST_ALPHA = 0.80
"""Alpha ratio (0–1, range 0.65–0.90) for unselected main-section sidebar icons:
softens the hue at rest while holding WCAG 1.4.11 (>= 3:1) in both themes."""

SIDEBAR_ICON_HOVER_ALPHA = 0.92
"""Alpha ratio (0–1, range 0.80–1.00) for hovered main-section sidebar icons:
lifts the hue slightly between rest and selected full strength (1.0)."""

SIDEBAR_LIVE_FILL_ALPHA = 0.14
"""Alpha ratio (0–1, range 0.08–0.22) for the sidebar live strip's tint of
SUCCESS: quiet against SIDEBAR while keeping TEXT >= 4.5:1 in both themes."""

SIDEBAR_LIVE_HOVER_ALPHA = 0.22
"""Alpha ratio (0–1, range 0.14–0.30) for the sidebar live strip on hover."""


@dataclass(frozen=True)
class Theme:
    """A window theme's colours by token (`BG`, `TEXT`, `ACCENT`, ...: the
    names of `ui.theme.Palette`) and its heading face."""

    tokens: Mapping[str, str] = field(default_factory=lambda: dict(MARGIN_DARK))
    heading_family: str = "Literata"
    dark: bool = True

    def __getitem__(self, token: str) -> str:
        return self.tokens.get(token) or MARGIN_DARK[token]


_current = Theme()


def current() -> Theme:
    """The theme the new interface's windows are in now."""
    return _current


def use(theme: Theme) -> None:
    global _current
    _current = theme


DEFAULT_POINTS = 9.0
"""Windows' interface font at 100 % text size: Segoe UI, 9 pt (Qt 6 takes
the application's font from Windows' message font, which Text size makes
larger)."""
COCOA_DEFAULT_POINTS = 13.0
"""Standard Qt application font on Cocoa, in points (macOS 15).
Compare larger system fonts with the native default before applying the app's text size."""
TEXT_SCALES = (1.0, 2.25)
"""Windows' Text size runs from 100 % to 225 %; a smaller system font
doesn't shrink the interface (text never under 12 px: the UI lab)."""
APP_TEXT_SIZES = {"smaller": 1.0, "normal": 1.3, "larger": 1.45, "largest": 1.75}
"""Settings > App > Text size: each step's factor, on top of Windows'
(decision 0084), the base 13 px text at 13, 17, 19 and 23 px.
The scale follows decision 0244. The UI lab checks that pages still
fit at the minimum window size (`w4_pages_at_floor`)."""
SMALLEST_PX = 12
"""No text is drawn smaller, at any text size (the UI lab's `small_text`).
All size steps are at least 1.0 (decision 0244)."""

_text_scale = 1.0
_app_text_size = APP_TEXT_SIZES["normal"]


def text_scale() -> float:
    """How much larger the interface's text is than at 100 %: Windows' Text
    size times the app's own - at most Windows' largest (`TEXT_SCALES`),
    the range the interface is laid out for: at Windows' 200 % and Largest
    (2.9) a picker's text and a caption window's notices were cut off."""
    return min(_text_scale * _app_text_size, TEXT_SCALES[1])


def windows_text_scale() -> float:
    """Return the OS text scale factor alone."""
    return _text_scale


def use_text_scale(scale: float) -> None:
    """Set the OS text scale factor, clamped to `TEXT_SCALES`."""
    global _text_scale
    _text_scale = min(max(scale, TEXT_SCALES[0]), TEXT_SCALES[1])


def app_text_size() -> float:
    """Return the app's own text scale factor."""
    return _app_text_size


def use_app_text_size(size: str) -> None:
    """Set the app text scale from an `APP_TEXT_SIZES` key (defaults to normal)."""
    global _app_text_size
    _app_text_size = APP_TEXT_SIZES.get(size, APP_TEXT_SIZES["normal"])


def text_scale_of(font: QFont) -> float:
    """Scale the system font against the platform's standard point size."""
    points = font.pointSizeF()
    if points <= 0:  # set in pixels
        points = font.pixelSize() * 0.75
    normal = (
        COCOA_DEFAULT_POINTS
        if QGuiApplication.platformName() == "cocoa"
        else DEFAULT_POINTS
    )
    scale = round(points / normal, 2)
    return min(max(scale, TEXT_SCALES[0]), TEXT_SCALES[1])


def px(size: float) -> int:
    """Scale `size` by `text_scale()`, never below `SMALLEST_PX` (or smaller sizes)."""
    return max(round(size * text_scale()), min(round(size), SMALLEST_PX))


def at_app_text_size(font: QFont) -> QFont:
    """Apply the app's share of `text_scale()` to a native Qt menu/tooltip font."""
    font = QFont(font)
    share = text_scale() / _text_scale
    smallest = SMALLEST_PX * 0.75  # in points, at 96 dpi: Qt's logical
    points = font.pointSizeF()
    if points > 0:
        font.setPointSizeF(max(points * share, min(points, smallest)))
    elif font.pixelSize() > 0:  # set in pixels
        pixels = font.pixelSize()
        font.setPixelSize(max(round(pixels * share), min(pixels, SMALLEST_PX)))
    return font


def size_qt_parts(menu: QMenu) -> None:
    """Scale native Qt tray menus and tooltips by the app's text size."""
    menus = [menu, *(action.menu() for action in menu.actions())]
    for each in (m for m in menus if isinstance(m, QMenu)):
        each.setFont(at_app_text_size(QApplication.font(each)))
    QToolTip.setFont(at_app_text_size(QApplication.font()))


def rgba(hex_color: str, alpha: float) -> str:
    c = QColor(hex_color)
    return f"rgba({c.red()}, {c.green()}, {c.blue()}, {alpha:.3f})"


QUIET_ROLES = ("PageSubtitle", "Dim", "Faint", "Warning")
"""A label's roles (`controls.label`) the stylesheet also finds by the
label's `role` property: a note keeps its colour and size when it's given
an object name of its own."""


def _role(role: str) -> str:
    assert role in QUIET_ROLES
    return f'QLabel[role="{role}"]'


TICK_SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 16 16">'
    '<path d="M3.5 8.5l3 3 6-7" fill="none" stroke="{colour}" stroke-width="2" '
    'stroke-linecap="round" stroke-linejoin="round"/></svg>'
)
"""A check box's tick (`tick`), drawn in the indicator's 16 x 16."""
_ticks: tempfile.TemporaryDirectory[str] | None = None


def tick(colour: str) -> str:
    """Write and return a temp SVG tick file path in `colour`, or '' on OSError."""
    global _ticks
    try:
        if _ticks is None:
            _ticks = tempfile.TemporaryDirectory(prefix="polyglotic-")
        path = Path(_ticks.name) / f"tick-{QColor(colour).name()[1:]}.svg"
        if not path.exists():
            path.write_text(TICK_SVG.format(colour=colour), encoding="utf-8")
    except OSError:
        return ""
    return path.as_posix()


def _indicators(t: Theme, checked: str) -> str:
    """Check boxes' and radio buttons' boxes in the theme's colours, not
    Windows'. Their edge is TEXT_DIM and a checked one is
    filled with ACCENT, each at least 3:1 against the window and its cards
    (WCAG 2.2's 1.4.11; tests/ui/test_check_boxes.py). As big as Windows
    11's own: 20 px with the edge, at 100 %."""
    box = px(18)
    ring = (box + 2) // 2  # a radio button's round
    image = f' image: url("{checked}");' if checked else ""
    ACCENT, ACCENT_TEXT = t["ACCENT"], t["ACCENT_TEXT"]
    TEXT, TEXT_DIM, TEXT_FAINT = t["TEXT"], t["TEXT_DIM"], t["TEXT_FAINT"]
    dot = (
        "qradialgradient(cx:0.5, cy:0.5, radius:0.5, fx:0.5, fy:0.5, "
        f"stop:0 {ACCENT_TEXT}, stop:0.38 {ACCENT_TEXT}, stop:0.46 {ACCENT}, "
        f"stop:1 {ACCENT})"
    )
    return f"""
QCheckBox::indicator, QRadioButton::indicator {{
    width: {box}px; height: {box}px; border: 1px solid {TEXT_DIM}; background: transparent;
}}
QCheckBox::indicator {{ border-radius: 3px; }}
QRadioButton::indicator {{ border-radius: {ring}px; }}
QCheckBox::indicator:hover, QRadioButton::indicator:hover {{ border-color: {TEXT}; }}
QCheckBox::indicator:checked {{ background: {ACCENT}; border-color: {ACCENT};{image} }}
QRadioButton::indicator:checked {{ background: {dot}; border-color: {ACCENT}; }}
QCheckBox::indicator:disabled, QRadioButton::indicator:disabled {{ border-color: {TEXT_FAINT}; }}
QCheckBox::indicator:checked:disabled {{ background: {TEXT_FAINT}; border-color: {TEXT_FAINT}; }}
"""


CAPTION_BADGE_RADIUS = 6
CAPTION_BADGE_INSET = (3, 8)
"""Logical pixels, 0–12. Round the state badge and leave space around its words."""


def page_colour(t: Theme) -> str:
    """A page's background in theme `t` (`#Page`), and what's pinned over
    it: the pinned card's name, Look's pinned preview."""
    return t["BG"]


def button_faces(
    selectors: tuple[str, ...],
    fill: str,
    hover: str,
    pressed: str,
    focus: str,
    edge: str = "transparent",
) -> str:
    """Keep a button's face visible at rest and its box size stable across states."""
    rest = ", ".join(selectors)
    over = ", ".join(f"{s}:hover:enabled" for s in selectors)
    down = ", ".join(f"{s}:pressed:enabled" for s in selectors)
    focused = ", ".join(f"{s}:focus" for s in selectors)
    return (
        f"{rest} {{ background: {fill}; border: 1px solid {edge}; }}\n"
        f"{over} {{ background: {hover}; }}\n"
        f"{down} {{ background: {pressed}; }}\n"
        f"{focused} {{ border-color: {focus}; }}"
    )


def combo_view_qss(
    bg: str, text: str, border: str, sel: str, hover: str, disabled: str
) -> str:
    """Popup list rules for QComboBox with distinct hover and quiet disabled rows."""
    v = "QComboBox QAbstractItemView"
    return (
        f"{v} {{ background: {bg}; color: {text}; border: 1px solid {border};"
        f" selection-background-color: {sel}; selection-color: {text}; outline: 0; }}\n"
        f"{v}::item:hover:!selected {{ background: {hover}; color: {text}; }}\n"
        f"{v}::item:selected {{ background: {sel}; color: {text}; }}\n"
        f"{v}::item:disabled, {v}::item:disabled:hover {{ background: transparent; color: {disabled}; }}"
    )


def scrollbar_qss(
    handle: str,
    hover: str,
    axis: str = "vertical",
    size: int = 10,
    min_len: int = 30,
    hide_ends: bool = False,
    prefix: str = "",
) -> str:
    """Slim scrollbar track/handle rules shared by app pages and docked glass."""
    b = f"{prefix}QScrollBar"
    dim, span = (
        ("width", "min-height") if axis == "vertical" else ("height", "min-width")
    )
    ends = (
        f"\n{b}::add-line, {b}::sub-line, {b}::add-page, {b}::sub-page"
        " { background: none; height: 0; }"
        if hide_ends
        else ""
    )
    return (
        f"{b}:{axis} {{ background: transparent; {dim}: {size}px; margin: 2px; }}\n"
        f"{b}::handle:{axis} {{ background: {handle}; border-radius: 3px; {span}: {min_len}px; }}\n"
        f"{b}::handle:{axis}:hover {{ background: {hover}; }}{ends}"
    )


def slider_qss(
    track: str,
    fill: str,
    handle: str,
    size: int = 16,
    margin: int = -6,
    border: str = "",
    prefix: str = "",
    height: bool = True,
) -> str:
    """Horizontal slider groove, filled progress segment, and circular thumb."""
    edge = f" border: {border};" if border else ""
    h = f" height: {size}px;" if height else ""
    s = f"{prefix}QSlider"
    return (
        f"{s}::groove:horizontal {{ height: 4px; background: {track}; border-radius: 2px; }}\n"
        f"{s}::sub-page:horizontal {{ background: {fill}; border-radius: 2px; }}\n"
        f"{s}::handle:horizontal {{ width: {size}px;{h}"
        f" margin: {margin}px 0; border-radius: {size // 2}px; background: {handle};{edge} }}"
    )


_LISTENING_TINT = 0.10
"""Home hue fraction (0.08 to 0.14) marking the active source panel."""

_BUTTON_SHADE = 0.11
"""Ink fraction (0.08 to 0.14) at the top of each button, visible even at the scroll boundary."""


def _buttons(t: Theme) -> str:
    """A shallow top edge keeps actions visible down to the bottom of a viewport."""
    btns = ("QPushButton", "QToolButton")
    primary = tuple(f'{b}[kind="primary"]' for b in btns)
    return "\n".join(
        (
            button_faces(btns, t["SURFACE_2"], t["SURFACE_3"], t["BORDER"], t["FOCUS"]),
            f"QPushButton, QToolButton {{ border-top-color: {rgba(t['TEXT'], _BUTTON_SHADE)}; }}",
            button_faces(
                primary, t["ACCENT"], t["ACCENT_HOVER"], t["TEXT_DIM"], t["FOCUS"]
            ),
        )
    )


SHEET_CACHE_SIZE = 16  # Two themes, four text sizes, two panel modes per cache.


class SheetKey(NamedTuple):
    tokens: frozenset[tuple[str, str]]
    heading: str
    scale: float
    family: str
    checked: str


def sheet_key(t: Theme) -> SheetKey:
    tokens = frozenset(t.tokens.items())
    checked = tick(t["ACCENT_TEXT"])
    return SheetKey(tokens, t.heading_family, text_scale(), _UI_FAMILY_CSS, checked)


def stylesheet(t: Theme) -> str:
    """A window stylesheet using theme `t` and the current text scale."""
    return cached_stylesheet(sheet_key(t))


def _base_rules(t: Theme, key: SheetKey, content: str) -> str:
    SURFACE, SURFACE_2 = t["SURFACE"], t["SURFACE_2"]
    TEXT, TEXT_DIM, TEXT_FAINT = t["TEXT"], t["TEXT_DIM"], t["TEXT_FAINT"]
    WARNING = t["WARNING"]
    return f"""* {{ outline: none; }}
QWidget {{ color: {TEXT}; font-size: {px(13)}px; font-family: {key.family}; }}
QMainWindow, QDialog, QTabWidget {{ background: {t["BG"]}; }}
#Page, #Content {{ background: {content}; }}
QToolTip {{ background: {SURFACE_2}; color: {TEXT}; border: none; padding: 4px 6px; border-radius: 8px; }}
#Card {{ background: transparent; border: none; }}
#Card[homePanel="true"], QFrame[homePanel="true"], #Card[wordsPanel="true"] {{ background: {SURFACE}; border: none; border-radius: 12px; }}
#Card[homePanel="true"][listening="true"], QFrame[homePanel="true"][listening="true"] {{ background: {rgba(t["NAV_HOME"], _LISTENING_TINT)}; }}
#CaptionIdle {{ color: {TEXT_DIM}; background: {SURFACE_2}; border-radius: {CAPTION_BADGE_RADIUS}px; font-weight: 600; padding: {CAPTION_BADGE_INSET[0]}px {CAPTION_BADGE_INSET[1]}px; }}
#CaptionActive {{ color: {readable_on(t["SUCCESS"], SURFACE)}; font-weight: 600; }}
#PageTitle {{ font-size: {px(24)}px; font-weight: 600; font-family: '{t.heading_family}', {key.family}; }}
#PageSubtitle, #Dim, {_role("PageSubtitle")}, {_role("Dim")} {{ color: {TEXT_DIM}; }}
#Faint, #machine_made, {_role("Faint")} {{ color: {TEXT_FAINT}; font-size: {px(12)}px; }}
QLabel[sourceLink="true"] {{ color: {TEXT_FAINT}; font-size: {px(12)}px; text-decoration: underline; }}
QLabel[sourceLink="true"]:hover, QLabel[sourceLink="true"]:focus {{ color: {t["ACCENT"]}; }}
#Warning, {_role("Warning")} {{ color: {WARNING}; }}
#Banner {{ background: {rgba(WARNING, 0.14)}; border: 1px solid {rgba(WARNING, 0.5)}; border-radius: 8px; padding: 6px 10px; }}
#CardTitle, QLabel#collections\\.detail\\.title {{ font-size: {px(14)}px; font-weight: 600; }}
#CardTitle[heading="true"], QLabel#collections\\.detail\\.title {{ font-size: {px(16)}px; }}
#PinnedCard {{ background: {content}; border: none; }}
#settings\\.preset_line {{ background: transparent; border: none; }}
#Brand {{ font-size: {px(15)}px; font-weight: 600; }}
#RowTitle {{ font-weight: 600; }}
#ExposureHeadword {{ color: {t["NAV_HOME"]}; font-weight: 700; }}
#ExposureGloss {{ color: {TEXT_DIM}; font-weight: 400; }}
#StateTitle {{ font-size: {px(20)}px; font-weight: 600; }}
#Card[homePanel="true"] #StateTitle, QFrame[homePanel="true"] #StateTitle {{ font-size: {px(15)}px; }}
#Stat {{ font-size: {px(28)}px; font-weight: 600; }}
#SectionLabel {{ color: {TEXT_FAINT}; font-size: {px(12)}px; font-weight: 600; letter-spacing: 0.6px; }}"""


def _control_rules(t: Theme, key: SheetKey, item_hover: str) -> str:
    SURFACE, SURFACE_2, SURFACE_3, BORDER = (
        t["SURFACE"],
        t["SURFACE_2"],
        t["SURFACE_3"],
        t["BORDER"],
    )
    TEXT, TEXT_DIM, TEXT_FAINT = t["TEXT"], t["TEXT_DIM"], t["TEXT_FAINT"]
    ACCENT, ACCENT_TEXT = t["ACCENT"], t["ACCENT_TEXT"]
    FOCUS, MARKER, SUCCESS = t["FOCUS"], t["MARKER"], t["SUCCESS"]
    on_success = readable_on(TEXT, SUCCESS)
    ghost_sels = (
        'QPushButton[settingsLink="true"]',
        'QPushButton[settingsGroup="true"]',
        'QPushButton[kind="ghost"]',
        'QToolButton[kind="ghost"]',
        'QPushButton[kind="name"]',
        'QPushButton[kind="section"]',
    )
    ghost_faces = button_faces(ghost_sels, "transparent", SURFACE_2, SURFACE_3, FOCUS)
    inline_edit = button_faces(
        ('QToolButton[inlineEdit="true"]',), "transparent", SURFACE_3, BORDER, FOCUS
    )
    combo_view = combo_view_qss(SURFACE_2, TEXT, BORDER, MARKER, item_hover, TEXT_FAINT)
    file_scroll = scrollbar_qss(
        SURFACE_3, TEXT_FAINT, "horizontal", prefix="QFileDialog "
    )
    sel = f"selection-background-color: {MARKER}; selection-color: {TEXT};"
    return f"""QToolButton:checked {{ background: {rgba(ACCENT, 0.22)}; color: {ACCENT}; font-weight: 600; }}
{_buttons(t)}
QPushButton, QToolButton {{ border-radius: 8px; padding: 5px 11px; color: {TEXT}; }}
QPushButton[kind="primary"], QToolButton[kind="primary"] {{ color: {ACCENT_TEXT}; font-weight: 600; }}
QPushButton[kind="primary"]:pressed:enabled, QToolButton[kind="primary"]:pressed:enabled {{ color: {readable_on(ACCENT_TEXT, TEXT_DIM)}; }}
QPushButton[kind="primary"]:disabled, QToolButton[kind="primary"]:disabled {{ background: {SURFACE_2}; border-color: transparent; color: {TEXT_FAINT}; }}
QPushButton[kind="startCaptioning"] {{ background: {SUCCESS}; color: {on_success}; border: 1px solid {SUCCESS}; font-weight: 600; }}
QPushButton[kind="startCaptioning"]:hover:enabled {{ border-color: {on_success}; }}
QPushButton[kind="startCaptioning"]:pressed:enabled {{ background: {ACCENT}; color: {ACCENT_TEXT}; }}
QPushButton[kind="startCaptioning"]:focus:enabled {{ border-color: {FOCUS}; }}
{ghost_faces}
QPushButton[settingsLink="true"] {{ color: {TEXT}; text-align: left; padding: {_SETTINGS_LINK_PADDING}; }}
QFrame[settingsRow="true"] {{ border: 1px solid transparent; border-radius: {_SETTINGS_ROW_RADIUS}px; }}
QFrame[settingsRow="true"]:focus {{ border-color: {FOCUS}; }}
QToolButton[kind="icon"] {{ padding: 2px 5px; }}
QToolButton[kind="icon"]:checked {{ background: {SURFACE_3}; }}
QToolButton[kind="icon"]:checked:hover:enabled {{ background: {BORDER}; }}
QToolButton[kind="icon"]:checked:pressed:enabled {{ background: {SURFACE_2}; }}
{inline_edit}
QToolButton[inlineEdit="true"] {{ border-radius: 8px; padding: 2px; }}
QToolButton[kind="primary"]:checked {{ color: {ACCENT_TEXT}; }}
QPushButton[kind="quiet"], QToolButton[kind="quiet"] {{ color: {TEXT_DIM}; padding: 4px 8px; }}
QPushButton[kind="quiet"]:hover:enabled, QToolButton[kind="quiet"]:hover:enabled {{ color: {TEXT}; }}
QPushButton[kind="ghost"], QToolButton[kind="ghost"] {{ color: {TEXT_DIM}; padding: 4px 8px; }}
QPushButton[kind="ghost"]:hover:enabled, QToolButton[kind="ghost"]:hover:enabled,
QPushButton[kind="ghost"]:pressed:enabled, QToolButton[kind="ghost"]:pressed:enabled {{ color: {TEXT}; }}
QPushButton:disabled, QToolButton:disabled,
QPushButton[kind="quiet"]:disabled, QToolButton[kind="quiet"]:disabled,
QPushButton[kind="ghost"]:disabled, QToolButton[kind="ghost"]:disabled {{ color: {TEXT_FAINT}; }}
QPushButton[kind="small"] {{ padding: 2px 8px; }}
QPushButton[exposureAction="known"] {{ padding: 2px 8px; color: {TEXT_DIM}; background: {SURFACE_2}; border: 1px solid {BORDER}; }}
QPushButton[exposureAction="known"]:hover:enabled,
QPushButton[exposureAction="known"]:focus:enabled {{ color: {TEXT}; background: {rgba(SUCCESS, 0.16)}; border: 1px solid {SUCCESS}; }}
QPushButton[exposureAction="known"]:pressed:enabled {{ color: {TEXT}; background: {rgba(SUCCESS, 0.28)}; border: 1px solid {SUCCESS}; }}
QPushButton[exposureAction="save"] {{ padding: 2px 8px; color: {TEXT_DIM}; background: {SURFACE_2}; border: 1px solid {BORDER}; }}
QPushButton[exposureAction="save"]:hover:enabled,
QPushButton[exposureAction="save"]:focus:enabled {{ color: {TEXT}; background: {rgba(ACCENT, 0.14)}; border: 1px solid {ACCENT}; }}
QPushButton[exposureAction="save"]:pressed:enabled {{ color: {TEXT}; background: {rgba(ACCENT, 0.24)}; border: 1px solid {ACCENT}; }}
QPushButton[kind="name"] {{ text-align: left; padding: 1px 4px; font-weight: 600; }}
QPushButton[kind="section"] {{ text-align: left; padding: 3px 7px; font-size: {px(17)}px; font-weight: 600; }}
QLineEdit, QComboBox, QPlainTextEdit {{ background: {SURFACE_2}; border: 1px solid {BORDER}; border-radius: 8px; padding: 6px 10px; {sel} }}
QLineEdit {{ placeholder-text-color: {TEXT_DIM}; }}
QLabel {{ {sel} }}
QComboBox[kind="chip"] {{ padding: 2px 8px; }}
/* Menu mode polishes a temporary QMenu on every combo palette change. */
QComboBox[drop="own"] {{ combobox-popup: 0; }}
QComboBox[drop="own"]::drop-down {{ border: none; background: transparent; width: {px(22)}px; }}
QComboBox[drop="own"]::down-arrow {{ image: none; width: 0px; height: 0px; }}
QLineEdit:focus, QComboBox:focus, QPlainTextEdit:focus {{ border: 1px solid {FOCUS}; }}
{combo_view}
QTextBrowser {{ background: {SURFACE}; border: none; border-radius: 12px; padding: 8px; {sel} }}
QScrollArea, QTabBar {{ background: transparent; border: none; }}
QTabWidget::pane {{ border: none; }}
QTabBar::tab {{ background: transparent; border: none; border-bottom: 2px solid transparent; color: {TEXT_DIM}; padding: 8px 16px; }}
QTabBar::tab:selected {{ background: transparent; border: none; border-bottom: 2px solid {ACCENT}; color: {TEXT}; font-weight: 600; }}
QTabBar::tab:hover:!selected {{ color: {TEXT}; background: {item_hover}; border-top-left-radius: 8px; border-top-right-radius: 8px; }}
QTableWidget {{ background: {SURFACE}; border: none; border-radius: 12px; gridline-color: {BORDER}; }}
QHeaderView::section {{ background: {SURFACE_2}; color: {TEXT_DIM}; border: none; padding: 5px; }}
QFileDialog QTreeView, QFileDialog QListView {{ background: {SURFACE}; alternate-background-color: {SURFACE_2}; color: {TEXT}; border: 1px solid {BORDER}; }}
QFileDialog QTreeView::item:hover:!selected, QFileDialog QListView::item:hover:!selected {{ background: {item_hover}; }}
QFileDialog QTreeView::item:selected, QFileDialog QListView::item:selected {{ background: {rgba(ACCENT, 0.22)}; color: {TEXT}; }}
QFileDialog QHeaderView {{ background: {SURFACE_2}; }}
{file_scroll}
QCheckBox {{ spacing: 8px; }}
{_indicators(t, key.checked)}
/* First-run sign-in box and language list edges stay at least 3:1. */
#SignInDialog QLineEdit {{ border-color: {TEXT_FAINT}; }}
#SignInDialog QLineEdit:focus {{ border-color: {FOCUS}; }}
#LanguagePicker QListWidget {{ border: 1px solid {TEXT_FAINT}; }}
#LanguagePicker QListWidget:focus {{ border-color: {FOCUS}; }}"""


def _chrome_rules(t: Theme, item_hover: str) -> str:
    SURFACE, SURFACE_2, SURFACE_3, BORDER = (
        t["SURFACE"],
        t["SURFACE_2"],
        t["SURFACE_3"],
        t["BORDER"],
    )
    TEXT, TEXT_DIM, TEXT_FAINT = t["TEXT"], t["TEXT_DIM"], t["TEXT_FAINT"]
    ACCENT, FOCUS, MARKER, SUCCESS, DANGER = (
        t["ACCENT"],
        t["FOCUS"],
        t["MARKER"],
        t["SUCCESS"],
        t["DANGER"],
    )
    live_fill = rgba(SUCCESS, SIDEBAR_LIVE_FILL_ALPHA)
    live_hover = rgba(SUCCESS, SIDEBAR_LIVE_HOVER_ALPHA)
    live_edge = rgba(SUCCESS, 0.42)
    sidebar_live = button_faces(
        (r"#sidebar\.live_strip", 'QPushButton[liveStrip="true"]'),
        live_fill,
        live_hover,
        SURFACE_3,
        FOCUS,
        live_edge,
    )
    is_light = QColor(SURFACE).lightnessF() > 0.5
    seg_sels = ("#Segmented QPushButton", 'QFrame[segmented="true"] QPushButton')
    seg_hover = rgba(TEXT, 0.06)
    seg_pressed = rgba(TEXT, 0.12)
    seg_checked = SURFACE if is_light else rgba(TEXT, 0.16)
    seg_edge = BORDER if is_light else rgba(TEXT, 0.22)
    seg_faces = button_faces(seg_sels, "transparent", seg_hover, seg_pressed, FOCUS)
    section_pills = "\n".join(
        f'#NavButton[section="{section}"]:checked {{ background: {rgba(t[token], SIDEBAR_PILL_ALPHA)}; }}'
        for section, token in SIDEBAR_SECTION_TOKENS.items()
    )
    return f"""#Sidebar {{ background: {t["SIDEBAR"]}; }}
{sidebar_live}
#sidebar\\.live_strip, QPushButton[liveStrip="true"] {{ border-radius: 8px; text-align: left; padding: 7px {px(36)}px 7px {px(26)}px; margin-bottom: 8px; color: {TEXT}; font-size: {px(12)}px; font-weight: 600; }}
#sidebar\\.start_captions, QPushButton[startCaptions="true"] {{ background: {live_fill}; border: 1px solid {live_edge}; border-radius: 8px; text-align: left; padding: 8px {px(12)}px 8px {px(28)}px; margin-bottom: 8px; color: {TEXT}; font-size: {px(12)}px; font-weight: 600; }}
QPushButton[startCaptions="true"]:hover:enabled {{ background: {live_hover}; }}
QPushButton[startCaptions="true"]:pressed:enabled {{ background: {SURFACE_3}; }}
QPushButton[startCaptions="true"]:hover:enabled, QPushButton[liveStrip="true"]:hover:enabled {{ border-color: {SUCCESS}; }}
QToolButton[liveStop="true"] {{ background: transparent; border: 1px solid transparent; border-radius: 8px; padding: 0; }}
QToolButton[liveStop="true"]:hover {{ background: {rgba(DANGER, 0.16)}; border-color: {rgba(DANGER, 0.55)}; }}
QToolButton[liveStop="true"]:pressed {{ background: {rgba(DANGER, 0.26)}; }}
QToolButton[liveStop="true"]:focus {{ border-color: {FOCUS}; }}
QPushButton[liveBarStop="true"] {{ background: {SURFACE_2}; border: 1px solid {rgba(DANGER, 0.55)}; border-radius: 8px; padding: 3px {px(10)}px; color: {TEXT}; font-size: {px(12)}px; font-weight: 600; }}
QPushButton[liveBarStop="true"]:hover {{ background: {rgba(DANGER, 0.14)}; border-color: {rgba(DANGER, 0.60)}; }}
QPushButton[liveBarStop="true"]:pressed {{ background: {rgba(DANGER, 0.24)}; }}
QPushButton[liveBarStop="true"]:focus {{ border-color: {FOCUS}; }}
QPushButton[liveStrip="true"]:checked {{ background: {live_hover}; border-color: {SUCCESS}; }}
QPushButton[liveStrip="true"]:focus {{ border-color: {FOCUS}; }}
QPushButton[liveBar="true"] {{ background: {live_fill}; border: none; border-bottom: 1px solid {live_edge}; border-radius: 0; text-align: left; padding: 8px {px(30)}px 8px {px(30)}px; color: {TEXT}; font-size: {px(13)}px; font-weight: 600; }}
QPushButton[liveBar="true"]:hover {{ background: {live_hover}; border-bottom-color: {SUCCESS}; }}
QPushButton[liveBar="true"]:pressed {{ background: {rgba(SUCCESS, SIDEBAR_LIVE_HOVER_ALPHA + 0.08)}; }}
QPushButton[liveBar="true"]:focus {{ border: 1px solid {FOCUS}; }}
#study\\.header {{ background: {SURFACE}; border: none; }}
#study\\.title {{ font-size: {px(15)}px; font-weight: 600; }}
#study\\.live_badge {{ color: {readable_on(SUCCESS, SURFACE)}; font-weight: 600; font-size: {px(12)}px; }}
#study\\.live_badge[ended="true"] {{ color: {TEXT_DIM}; }}
QSplitter#study\\.divider::handle {{ background: {BORDER}; width: 3px; margin: 4px 2px; border-radius: 2px; }}
QSplitter#study\\.divider::handle:hover {{ background: {ACCENT}; }}
#NavButton {{ background: transparent; border: none; border-radius: 8px; text-align: left; padding: 9px 12px 9px {px(38)}px; color: {TEXT_DIM}; font-size: {px(13)}px; }}
#NavButton:hover, #FootButton:hover {{ background: {SURFACE_2}; color: {TEXT}; }}
#NavButton:checked, #FootButton:checked {{ background: {SURFACE_3}; color: {TEXT}; font-weight: 600; }}
{section_pills}
#FootButton {{ background: transparent; border: none; border-radius: 8px; text-align: left; padding: 5px 12px 5px {px(34)}px; color: {TEXT_FAINT}; font-size: {px(12)}px; }}
#SidebarQuitButton {{ padding-left: {px(34)}px; }}
#sidebar\\.toggle {{ background: transparent; border: none; border-radius: 6px; padding: 2px; }}
#sidebar\\.toggle:hover {{ background: {SURFACE_2}; }}
#Sidebar[collapsed="true"] #NavButton, #Sidebar[collapsed="true"] #FootButton, #Sidebar[collapsed="true"] #SidebarQuitButton {{ padding: 9px 0; text-align: center; }}
#Sidebar[collapsed="true"] QPushButton[startCaptions="true"], #Sidebar[collapsed="true"] QPushButton[liveStrip="true"] {{ padding: 8px 0; text-align: center; }}
{slider_qss(SURFACE_3, ACCENT, TEXT)}
QListWidget, ArchiveList {{ background: {SURFACE}; border: 1px solid transparent; border-radius: 12px; padding: 4px; }}
QListWidget:focus, ArchiveList:focus {{ border-color: {FOCUS}; }}
QListWidget::item, ArchiveList::item {{ padding: 6px 8px; border-radius: 8px; }}
QListWidget::item:hover:!selected, ArchiveList::item:hover:!selected {{ background: {item_hover}; }}
QListWidget::item:disabled:hover, ArchiveList::item:disabled:hover {{ background: transparent; }}
QListWidget::item:selected, ArchiveList::item:selected {{ background: {rgba(ACCENT, 0.22)}; color: {TEXT}; }}
QListWidget#HistoryList {{ border: none; padding: 0px; }}
QListWidget#HistoryList::item {{ padding: 0px; border-radius: 8px; }}
QListWidget#HistoryList::item:hover, QListWidget#HistoryList::item:selected {{ background: transparent; }}
QWidget#history\\.keep_question {{ background: {SURFACE}; border-radius: 12px; }}
{scrollbar_qss(SURFACE_3, TEXT_FAINT, hide_ends=True)}
QMenu {{ background: {SURFACE}; border: none; padding: 6px; border-radius: 12px; }}
QMenu::item {{ padding: 7px 22px 7px 12px; border-radius: 8px; }}
QMenu::item:selected {{ background: {item_hover}; }}
QMenu::separator {{ height: 1px; background: {BORDER}; margin: 5px 4px; }}
QFrame[banner="true"] {{ background: {SURFACE_2}; border: none; border-radius: 12px; }}
#Segmented, QFrame[segmented="true"] {{ background: {SURFACE_2}; border: none; border-radius: 8px; }}
{seg_faces}
#Segmented QPushButton {{ border-radius: 8px; padding: 5px 11px; color: {TEXT_DIM}; }}
QFrame[segmented="true"] QPushButton {{ border-radius: 8px; padding: 3px 5px; color: {TEXT_DIM}; }}
#Segmented QPushButton:hover:enabled, QFrame[segmented="true"] QPushButton:hover:enabled {{ color: {TEXT}; }}
#Segmented QPushButton:checked, QFrame[segmented="true"] QPushButton:checked {{ background: {seg_checked}; border-color: {seg_edge}; color: {TEXT}; }}
#Segmented QPushButton:checked:hover:enabled, QFrame[segmented="true"] QPushButton:checked:hover:enabled {{ background: {seg_checked}; border-color: {seg_edge}; color: {TEXT}; }}
#Segmented QPushButton:checked:focus, QFrame[segmented="true"] QPushButton:checked:focus {{ border-color: {FOCUS}; }}
#Segmented QPushButton:disabled, QFrame[segmented="true"] QPushButton:disabled {{ background: transparent; border-color: transparent; color: {TEXT_FAINT}; }}
QToolButton[chip="true"] {{ background: transparent; border: 1px solid transparent; padding: 2px 8px; }}
QToolButton[chip="true"]:hover:enabled {{ background: {SURFACE_2}; }}
QToolButton[chip="true"]:checked {{ background: {SURFACE_3}; color: {TEXT}; }}
QToolButton[chip="true"]:focus {{ border-color: {FOCUS}; }}
QToolButton[chip="true"]::menu-indicator {{ image: none; width: 0px; }}
QToolButton[mark="true"] {{ padding: 2px 5px; border-radius: 8px; color: {TEXT_FAINT}; }}
QPushButton[switch="true"] {{ background: transparent; border: 1px solid transparent; border-radius: 8px; text-align: left; padding: 3px 42px 3px 8px; font-weight: 600; }}
QPushButton[switch="true"]:hover {{ background: {SURFACE_2}; }}
#AppRow {{ background: transparent; border: none; }}
#AddRow {{ background: transparent; border-radius: 8px; }}
#AddRow:hover, QWidget#words\\.sentence:hover, QWidget#words\\.sentence[lit="true"] {{ background: {SURFACE_2}; }}
#AddRow:disabled QLabel {{ color: {TEXT_FAINT}; }}
#AddRow QPushButton[kind="primary"]:disabled {{ background: {SURFACE_2}; color: {TEXT_FAINT}; }}
QPushButton[lastSessionRow="true"] {{ background: {SURFACE_2}; border: 1px solid transparent; border-radius: 8px; padding: 0px; text-align: left; }}
QPushButton[lastSessionRow="true"]:hover {{ background: {SURFACE_3}; }}
QPushButton[lastSessionRow="true"]:focus {{ border-color: {FOCUS}; }}
QWidget#words\\.sentence {{ background: transparent; border: 1px solid transparent; border-radius: 8px; }}
QWidget#words\\.sentence[selected="true"] {{ background: {rgba(ACCENT, 0.18)}; border: 1px solid {rgba(ACCENT, 0.45)}; }}
QWidget#words\\.sentence:focus {{ border: 1px solid {FOCUS}; }}
QWidget#words\\.sentence_undo {{ background: {SURFACE}; border: none; border-radius: 12px; }}
QFrame[settingsRow="true"][lit="true"], QWidget[settingsRow="true"][lit="true"] {{ background: {rgba(MARKER, 0.25)}; border-radius: {_SETTINGS_ROW_RADIUS}px; }}"""


def _collection_rules(t: Theme) -> str:
    SURFACE, SURFACE_2, SURFACE_3 = t["SURFACE"], t["SURFACE_2"], t["SURFACE_3"]
    BORDER, TEXT, TEXT_DIM, ACCENT = t["BORDER"], t["TEXT"], t["TEXT_DIM"], t["ACCENT"]
    tile = '#Card[wordsPanel="true"][collectionRole="tile"]'
    ghost = '#Card[wordsPanel="true"][collectionRole="ghost"]'
    row = 'QFrame[collectionRole="itemRow"]'
    badge_base = f"border-radius: 8px; padding: 1px 7px; font-size: {px(12)}px; font-weight: 600;"
    return f"""{tile} {{ background: {SURFACE}; border: 1px solid {BORDER}; border-radius: 12px; }}
{tile}:hover {{ background: {SURFACE_2}; border: 1px solid {rgba(ACCENT, 0.55)}; }}
{tile} QLabel {{ color: {TEXT}; background: transparent; }}
{tile} QLabel#Dim {{ color: {TEXT_DIM}; background: transparent; }}
{tile} QPushButton[kind="name"] {{ background: transparent; border: none; padding: 0px; text-align: left; color: {TEXT}; font-size: {px(14)}px; font-weight: 600; }}
{tile} QPushButton[kind="name"]:hover {{ color: {ACCENT}; }}
{tile} QToolButton[collectionMenu="true"] {{ background: transparent; border: none; border-radius: 6px; color: {TEXT_DIM}; padding: 2px 6px; }}
{tile} QToolButton[collectionMenu="true"]:hover {{ background: {SURFACE_3}; color: {TEXT}; }}
{tile} QToolButton[collectionMenu="true"]::menu-indicator {{ image: none; width: 0px; }}
{ghost} {{ background: transparent; border: 1.5px dashed {BORDER}; border-radius: 12px; }}
{ghost}:hover {{ background: {rgba(ACCENT, 0.06)}; border: 1.5px dashed {rgba(ACCENT, 0.7)}; }}
{ghost} QPushButton[kind="ghost"] {{ background: transparent; border: none; padding: 6px 10px; color: {TEXT_DIM}; font-size: {px(13)}px; font-weight: 600; }}
{ghost} QPushButton[kind="ghost"]:hover {{ color: {ACCENT}; }}
{row} {{ background: {SURFACE}; border: 1px solid {BORDER}; border-radius: 10px; }}
{row}:hover {{ background: {SURFACE_2}; }}
{row} QLabel {{ color: {TEXT}; background: transparent; border: none; }}
{row} QLabel#Dim {{ color: {TEXT_DIM}; background: transparent; border: none; }}
QListWidget#collections\\.transcript_list {{ background: transparent; border: none; outline: none; color: {TEXT}; }}
QListWidget#collections\\.transcript_list::item, QListWidget#collections\\.transcript_list::item:selected {{ background: transparent; border: none; padding: 0px; }}
QLabel[collectionBadge="accent"], {tile} QLabel[collectionBadge="accent"] {{ background: {rgba(ACCENT, 0.16)}; color: {ACCENT}; border: 1px solid {rgba(ACCENT, 0.42)}; {badge_base} }}
QLabel[collectionBadge="lang"], {tile} QLabel[collectionBadge="lang"], {row} QLabel[collectionBadge="lang"] {{ background: {SURFACE_2}; color: {TEXT_DIM}; border: 1px solid {BORDER}; {badge_base} }}
QFrame#collections\\.detail\\.tab_rule {{ background: {BORDER}; border: none; }}
QPushButton[collectionChip="true"] {{ background: {SURFACE_2}; color: {TEXT_DIM}; border: 1px solid {BORDER}; {badge_base} padding: 3px 10px; }}
QPushButton[collectionChip="true"]:hover:!checked {{ background: {SURFACE_3}; color: {TEXT}; border-color: {t["TEXT_FAINT"]}; }}
QPushButton[collectionChip="true"]:checked {{ background: {rgba(ACCENT, 0.18)}; color: {TEXT}; border: 1px solid {rgba(ACCENT, 0.65)}; }}
QPushButton[collectionChip="true"]:focus {{ border-color: {t["FOCUS"]}; }}
#Card[learningCard="true"] {{ background: {SURFACE}; border: 1px solid {BORDER}; border-radius: 12px; }}
#Card[learningCard="true"]:hover {{ border: 1px solid {rgba(ACCENT, 0.35)}; }}"""


_NEUTRAL_DARK, _NEUTRAL_LIGHT = "#A8B3C5", "#4E5868"
GENDER_DARK: dict[str, str] = {
    "masculine": "#6EB5FF",
    "feminine": "#F48FB1",
    "neuter": _NEUTRAL_DARK,
    "common": _NEUTRAL_DARK,
    "plural_only": _NEUTRAL_DARK,
}
GENDER_LIGHT: dict[str, str] = {
    "masculine": "#1858A8",
    "feminine": "#AD1D5E",
    "neuter": _NEUTRAL_LIGHT,
    "common": _NEUTRAL_LIGHT,
    "plural_only": _NEUTRAL_LIGHT,
}


def _gender_rules(t: Theme) -> str:
    colors = GENDER_LIGHT if QColor(t["SURFACE"]).lightnessF() > 0.5 else GENDER_DARK
    base = f"border-radius: 8px; padding: 1px 7px; font-size: {px(12)}px; font-weight: 600;"
    return "\n".join(
        f'QLabel#gender_badge[gender="{name}"] {{ color: {fg}; background: {rgba(fg, 0.14)}; border: 1px solid {rgba(fg, 0.45)}; {base} }}'
        for name, fg in colors.items()
    )


@lru_cache(maxsize=SHEET_CACHE_SIZE)
def cached_stylesheet(key: SheetKey) -> str:
    t = Theme(dict(key.tokens), key.heading)
    item_hover = rgba(
        t["TEXT"], 0.10 if QColor(t["SURFACE"]).lightnessF() > 0.5 else 0.14
    )
    return "\n".join(
        (
            _base_rules(t, key, page_colour(t)),
            _control_rules(t, key, item_hover),
            _chrome_rules(t, item_hover),
            _collection_rules(t),
            _gender_rules(t),
        )
    )
