"""Window colours and heading face for the main window, transcripts and dialogs.

Margin uses the heading face only for page titles. Buttons use ink and
pink marks focus and selection. Captions default to near-black glass
and can follow the app theme or stay light.

`use` selects the palette and `apply` also loads the heading face.
Each window owns its stylesheet.
"""

from collections.abc import Callable
from dataclasses import dataclass
from importlib.resources import files
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QFontDatabase, QGuiApplication
from PySide6.QtWidgets import QApplication


@dataclass(frozen=True)
class Palette:
    BG: str  # window
    SIDEBAR: str
    SURFACE: str  # cards, popups
    SURFACE_2: str  # inputs, buttons, hover
    SURFACE_3: str  # pressed, selected, tracks
    BORDER: str
    TEXT: str
    TEXT_DIM: str
    TEXT_FAINT: str
    ACCENT: str  # primary buttons, switches, sliders - and text on surfaces
    ACCENT_HOVER: str
    ACCENT_TEXT: str  # on ACCENT
    SUCCESS: str  # ok
    WARNING: str  # warn
    DANGER: str  # bad
    FOCUS: str  # the focus ring: a mark, at least 3:1 on the surfaces
    MARKER: str  # a highlighter's fill behind TEXT: a text selection
    NAV_HOME: str  # sidebar Home hue (blue; >=3:1 on SIDEBAR)
    NAV_WORDS: str  # sidebar Words hue (amber; >=3:1 on SIDEBAR)
    NAV_LEARNING: str  # sidebar Learning hue (green; >=3:1 on SIDEBAR)
    NAV_HISTORY: str  # sidebar History hue (teal; >=3:1 on SIDEBAR)
    NAV_ACCOUNT: str  # sidebar Account hue (violet; >=3:1 on SIDEBAR)


# Sidebar icons must contrast with SIDEBAR by at least 3:1 (WCAG 1.4.11)
# at rest (alpha 0.80), hover (0.92) and selected (1.0), and 4.5:1 at full.
# Contrast against Margin's SIDEBAR (#eceef2 light / #141922 dark):
#   light (full / rest): Home 5.56 / 3.75, Words 4.93 / 3.44,
#                        Learning 5.30 / 3.63, History 5.36 / 3.67,
#                        Account 6.41 / 4.21
#   dark  (full / rest): Home 6.81 / 4.80, Words 8.08 / 5.58,
#                        Learning 8.50 / 5.87, History 7.83 / 5.43,
#                        Account 6.65 / 4.72
NAV_HUES_LIGHT: dict[str, str] = {
    "NAV_HOME": "#265dad",
    "NAV_WORDS": "#965710",
    "NAV_LEARNING": "#196f4a",
    "NAV_HISTORY": "#0e6b74",
    "NAV_ACCOUNT": "#663ab3",
}
NAV_HUES_DARK: dict[str, str] = {
    "NAV_HOME": "#6fa3eb",
    "NAV_WORDS": "#e0a45c",
    "NAV_LEARNING": "#5ac896",
    "NAV_HISTORY": "#4dbcc7",
    "NAV_ACCOUNT": "#b28ee8",
}


@dataclass(frozen=True)
class Theme:
    """A look for the window: its colours, light and dark, and the face its
    page titles are set in (one static weight cut to Latin, bundled with its
    OFL text in `assets/fonts`)."""

    name: str  # as the learner sees it
    light: Palette
    dark: Palette
    heading_family: str  # the family inside `heading_file`
    heading_file: str


# Every text pair is at least 4.5:1 (tests/ui/test_window_theme.py).
MARGIN = Theme(
    "Margin",  # ink on paper and a pink marker: the learner's notebook
    light=Palette(
        BG="#f5f6f7",
        SIDEBAR="#eceef2",
        SURFACE="#ffffff",
        SURFACE_2="#eef0f4",
        SURFACE_3="#e1e5ee",
        BORDER="#d8dce3",
        TEXT="#172033",
        TEXT_DIM="#4b5568",
        TEXT_FAINT="#5d6678",
        ACCENT="#172033",  # buttons are ink
        ACCENT_HOVER="#2b3753",
        ACCENT_TEXT="#f5f6f7",
        SUCCESS="#1d6b45",
        WARNING="#8a5a00",
        DANGER="#b42318",
        FOCUS="#b0185a",  # marker ink
        MARKER="#ffa8cc",
        **NAV_HUES_LIGHT,
    ),
    dark=Palette(
        BG="#11151d",
        SIDEBAR="#141922",
        SURFACE="#181d27",
        SURFACE_2="#1f2532",
        SURFACE_3="#232b3a",
        BORDER="#2a3140",
        TEXT="#e9ecf1",
        TEXT_DIM="#a3abb9",
        TEXT_FAINT="#8c95a5",
        ACCENT="#e9ecf1",  # buttons are paper
        ACCENT_HOVER="#ffffff",
        ACCENT_TEXT="#11151d",
        SUCCESS="#6fcf97",
        WARNING="#f2c14e",
        DANGER="#ff8a80",
        FOCUS="#ff8fbe",
        MARKER="#5c2440",
        **NAV_HUES_DARK,
    ),
    heading_family="Literata",
    heading_file="Literata-SemiBold.ttf",
)
THEMES = {"margin": MARGIN, "glaze": MARGIN, "signal": MARGIN}
"""Accept retired theme names so older settings retain their values."""
DEFAULT_THEME = "margin"
WINDOW_THEMES = ("system", "light", "dark")  # the learner's choice of mode

FONTS = Path(str(files("polyglotic_desktop.ui") / "assets" / "fonts"))

HEADING_FAMILY = MARGIN.heading_family
current = "dark"  # "light" or "dark"; the default is dark until `use`
current_theme = DEFAULT_THEME

# A source's colour on its captions' label row (the learner picks one per
# source): bright enough on the caption windows' near-black panel - every
# one at least 7:1 against it (tests/ui/test_source_labels.py) - and none
# white or the translation's yellow, which mean something already.
SOURCE_COLORS = (
    "#7c9cff",  # blue - the mic's ("You") by default, as before
    "#4dd0e1",  # cyan
    "#a5d66f",  # green
    "#ff9f43",  # orange
    "#ff6e9c",  # pink
    "#b388ff",  # purple
    "#3ddc97",  # mint
    "#f4a8ff",  # lilac
)


os_mode: Callable[[], str | None] | None = None
"""Optional system preference supplied by `main`. The Linux portal can
report dark mode when Qt reports light. Fall back to Qt if unspecified."""


def system_theme() -> str:
    """The OS's own app mode: "light" or "dark" (dark if it doesn't say) -
    `os_mode`'s where it says one, else Qt's (Windows', a Mac's)."""
    if os_mode is not None:
        found = os_mode()
        if found in ("light", "dark"):
            return found
    hints = QGuiApplication.styleHints()
    return "light" if hints.colorScheme() is Qt.ColorScheme.Light else "dark"


def palette(mode: str, name: str = DEFAULT_THEME) -> Palette:
    """Theme `name`'s colours in `mode` ("light" or "dark")."""
    look = THEMES[name]
    return look.light if mode == "light" else look.dark


def current_palette() -> Palette:
    """The colours selected for the current window mode."""
    return palette(current, current_theme)


def use(mode: str, name: str = DEFAULT_THEME) -> None:
    """The window's colours become theme `name`'s in `mode` ("dark" or
    "light")."""
    global current, current_theme, HEADING_FAMILY
    current, current_theme = mode, name
    HEADING_FAMILY = THEMES[name].heading_family


_loaded_fonts: dict[str, list[str]] = {}


def load_heading_face(name: str) -> list[str]:
    """Theme `name`'s heading face, added to the app's fonts once: the
    families it holds (none if its file is missing - page titles then fall
    back to Windows' own font). Needs the QGuiApplication."""
    file = THEMES[name].heading_file
    if file not in _loaded_fonts:
        found = QFontDatabase.addApplicationFont(str(FONTS / file))
        _loaded_fonts[file] = (
            QFontDatabase.applicationFontFamilies(found) if found >= 0 else []
        )
    return _loaded_fonts[file]


def apply(choice: str, name: str = DEFAULT_THEME) -> None:
    """The learner's choice - theme `name` ("margin", "glaze" or "signal")
    and mode `choice` ("system", "light" or "dark") - applied: its colours
    and heading face. Each window takes them into a stylesheet of its own
    (`DesktopApp.themed`)."""
    mode = system_theme() if choice == "system" else choice
    if mode not in ("light", "dark"):
        mode = "dark"
    if name not in THEMES:
        name = DEFAULT_THEME
    use(mode, name)
    if isinstance(QApplication.instance(), QApplication):
        load_heading_face(name)
