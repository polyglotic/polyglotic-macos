"""The shared panels' states (polyglotic-hq project 109's structure,
section 4), held to their budgets: Languages as Settings > Captions'
Speech and in a transcript's rail ("This window") - and a word-links
change made in one panel reaching every panel and three caption windows
(a click: 30 ms).

Each panel is photographed at a width it gets: half of a 720 px column,
or the 320 px rail (both grow with the text size: `--text-size`). The
theme is today's default (Margin, dark), from today's theme module, as
`main` hands it over.
"""

from dataclasses import asdict

from PySide6.QtWidgets import QHBoxLayout, QVBoxLayout, QWidget

from polyglotic_desktop.core.listening.display import WordLinks
from polyglotic_desktop.core.listening.sources import SourceId
from polyglotic_desktop.perf import budgets
from polyglotic_desktop.ui import theme as todays_theme
from polyglotic_desktop.ui.recorded_captions import APP, MIC
from polyglotic_desktop.ui_next import style
from polyglotic_desktop.ui_next.caption_windows import CaptionWindows
from polyglotic_desktop.ui_next.panels import (
    LanguagesPanel,
    WordLinksPanel,
)
from polyglotic_desktop.ui_next.views.panels import (
    LanguagesView,
    LookView,
    SessionLanguages,
    WindowLanguage,
    WindowLanguageView,
)
from tools.ui_lab.caption_window import LABELS, _areas
from tools.ui_lab.lab import Lab, State
from tools.ui_lab.new_parts import finished

HALF = 352
"""A panel's width beside another in Home's 720 px column."""
RAIL = 320


def margin_dark() -> style.Theme:
    """Today's default window theme, as `main` hands it to the new interface."""
    palette = todays_theme.palette("dark", todays_theme.DEFAULT_THEME)
    family = todays_theme.THEMES[todays_theme.DEFAULT_THEME].heading_family
    return style.Theme(asdict(palette), family, dark=True)


def page(lab: Lab, width: int, *panels: QWidget) -> QWidget:
    """`panels` side by side in a window dressed in the theme."""
    theme = margin_dark()
    style.use(theme)
    shown = QWidget()
    shown.setObjectName("Content")
    shown.setStyleSheet(style.stylesheet(theme))
    row = QHBoxLayout(shown)
    row.setContentsMargins(16, 16, 16, 16)
    row.setSpacing(16)
    for panel in panels:
        column = QVBoxLayout()
        column.addWidget(panel)
        column.addStretch(1)
        row.addLayout(column)
        panel.setFixedWidth(width)
    shown.show()
    lab.pump()
    fits(shown)
    lab.pump()
    return shown


def fits(shown: QWidget) -> None:
    """`shown` as tall as its wrapped words need at its width (a window
    sizes itself from its layout's height, not its height for a width)."""
    layout = shown.layout()
    shown.adjustSize()
    if layout is not None and layout.hasHeightForWidth():
        shown.resize(shown.width(), layout.totalHeightForWidth(shown.width()))


SESSION = SessionLanguages(
    second_languages={"en": "zh"},
    in_use=("en", "ja"),
)


def speech(lab: Lab) -> QWidget:
    """Settings > Captions' Speech: the session's languages, without
    what's learned or live translation (261)."""
    view = LanguagesView(SESSION)
    panel = LanguagesPanel(view, speech=True)
    shown = page(lab, style.px(HALF), panel)
    lab.time(
        "spoken_language",
        lambda: panel.spoken.choose("zh" if view.value.spoken != "zh" else None),
        repeat=6,
        budget=budgets.CLICK,
    )
    panel.spoken.choose(None)
    lab.pump()
    return shown


def languages_this_window(lab: Lab) -> QWidget:
    view = LanguagesView(SESSION)
    own = WindowLanguageView(WindowLanguage("Discord", "en", show_mic=True))
    panel = LanguagesPanel(view, own)
    shown = page(lab, style.px(RAIL), panel)
    lab.time(
        "show_my_speech",
        lambda: panel.show_mic.click() if panel.show_mic else None,
        repeat=6,
        budget=budgets.CLICK,
    )
    return shown


def change_everywhere(lab: Lab) -> QWidget:
    """Settings' word links and a second panel bound to one view that three
    caption windows follow: a change in one panel, timed until the other
    panel and every window have it. The look's other editors went with the
    flattened Settings (decision 0306)."""
    windows = CaptionWindows(None, MIC, _areas)
    windows.set_labels(LABELS, "You")
    sources = [APP, SourceId("app-2"), SourceId("app-3")]
    windows.set_captioned([(f"app{n}", s) for n, s in enumerate(sources)])
    for source in sources:
        for update in finished(150, source):
            windows.apply(update)
    lab.closing.append(windows.close)
    view = LookView(windows.look, on_change=windows.set_look)
    home_links, rail_links = WordLinksPanel(view, notes=True), WordLinksPanel(view)
    shown = page(lab, style.px(HALF), home_links, rail_links)
    links = [WordLinks.OFF, WordLinks.HOVER]
    lab.time(
        "word_links",
        lambda: home_links.word_links.choose(
            links[view.value.word_links is WordLinks.OFF]
        ),
        repeat=6,
        budget=budgets.CLICK,
    )
    assert rail_links.word_links.value() == view.value.word_links
    # 766: a look reaches every open window.
    for window in windows.windows.values():
        assert window.look == view.value
    return shown


STATES = [
    State(f"ui_next.panel_{name}", run, gated=True)
    for name, run in (
        ("speech", speech),
        ("languages_this_window", languages_this_window),
        ("change_everywhere", change_everywhere),
    )
]
