"""Palette, stylesheet, geometry, and helper controls for SettingsPopover."""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from typing import TYPE_CHECKING

from PySide6.QtCore import QObject, QPoint, QRect, QSignalBlocker, Qt
from PySide6.QtWidgets import QApplication, QSlider

from polyglotic_desktop.ui_next.kit import style
from polyglotic_desktop.ui_next.kit.above_all import ABOVE_ALL
from polyglotic_desktop.ui_next.kit.controls import INSET, SWITCH, TICK
from polyglotic_desktop.ui_next.kit.languages import in_sentence, language_name
from polyglotic_desktop.ui_next.views.app_choices import AppChoice, AppState
from polyglotic_desktop.ui_next.views.caption_window import (
    LIGHT_ICON,
    LIGHT_PANEL,
    LIGHT_TEXT,
    TEXT_STEP,
)
from polyglotic_desktop.ui_next.views.contrast import contrast
from polyglotic_desktop.ui_next.views.placement import Rect

if TYPE_CHECKING:
    from PySide6.QtGui import QAction, QWheelEvent
    from PySide6.QtWidgets import QPushButton, QWidget

POLL_MS = 40
"""How often an open popover looks at Esc and the mouse buttons."""
WIDTH = 280
"""At 100 % text size: it grows with the text (`style.px`), and is wider
if its rows need it (`_fit`)."""
GAP = 6
"""Pixels between the settings button and the popover."""
LIST_HEIGHT = 180
TEXT, DIM, SURFACE, LINE, ACCENT = "#e9ecf2", "#a0a8b6", "#191d24", "#2a303b", "#7c9cff"
INK = (ACCENT, DIM, SURFACE)
"""The row buttons' tick and switch: the accent, dimmed, and the knob on it."""


@dataclass(frozen=True, slots=True)
class _PopoverPalette:
    """Colour tokens for the caption settings popover in dark or light panel mode."""

    text: str
    dim: str
    surface: str
    list_bg: str
    line: str
    accent: str
    accent_text: str
    disabled: str
    hover: str
    pressed: str
    checked: str
    segment_track: str
    segment_checked: str
    scroll: str
    scroll_hover: str
    sub_page: str

    @property
    def ink(self) -> tuple[str, str, str]:
        return (self.accent, self.dim, self.surface)


DARK_PALETTE = _PopoverPalette(
    text=TEXT,
    dim=DIM,
    surface=SURFACE,
    list_bg="#20252e",
    line=LINE,
    accent=ACCENT,
    accent_text="#0b0e14",
    disabled="#6c7484",
    hover="rgba(255,255,255,0.16)",
    pressed="rgba(124,156,255,0.28)",
    checked="rgba(124,156,255,0.28)",
    segment_track="#20252e",
    segment_checked="#2f3b52",
    scroll="rgba(255,255,255,0.30)",
    scroll_hover="rgba(255,255,255,0.50)",
    sub_page="rgba(124,156,255,0.55)",
)
LIGHT_PALETTE = _PopoverPalette(
    text=LIGHT_TEXT,
    dim=LIGHT_ICON,
    surface=LIGHT_PANEL,
    list_bg="#ffffff",
    line="#c5cbd6",
    accent="#265dad",
    accent_text="#ffffff",
    disabled="#6b7280",
    hover="rgba(21,23,28,0.11)",
    pressed="rgba(38,93,173,0.16)",
    checked="rgba(38,93,173,0.14)",
    segment_track="#dde1e8",
    segment_checked="#ffffff",
    scroll="rgba(21,23,28,0.24)",
    scroll_hover="rgba(21,23,28,0.42)",
    sub_page="rgba(38,93,173,0.55)",
)


def _is_light_panel(background: str) -> bool:
    return contrast("#000000", background) > contrast("#ffffff", background)


BAR_ROWS = ("bar_languages",)
"""The bar's chip, here when it's folded away. The keyboard shortcut also
shows the mic toggle."""
KEYBOARD_BAR_ROWS = (*BAR_ROWS, "bar_mic")
"""Every control on the caption bar, reached through the keyboard shortcut."""
ROWS = (
    "app",
    *BAR_ROWS,
    "text_size",
    "translation_size",
    "panel",
    "opacity",
    "on_top",
    "transcript",
    "join",
    "stop",
    "all_settings",
)
"""The popover's rows, top to bottom: its app,
the bar's languages chip when it's folded away at narrow widths
(`BAR_ROWS` - shown only when overflowed or reached by keyboard), independent
Caption size and Translation size (with Match), panel opacity, and its
actions. Join windows shows only with two or more windows."""
COLUMN_ROWS = (
    "app",
    *BAR_ROWS,
    "text_size",
    "translation_size",
    "panel",
    "opacity",
    "transcript",
    "stop",
)
"""A joined window's column's popover: what is that app's own."""
WINDOW_ROWS = ("panel", "opacity", "on_top", "separate", "all_settings")
"""The joined window's own popover: what is the whole window's."""
ACTION_ROWS = frozenset({"transcript", "join", "stop", "separate", "all_settings"})
"""Action rows separated from the settings rows above by a horizontal rule."""
LANGUAGE_ROWS = (
    "spoken",
    "lyrics",
    "language",
    "second",
    "start_like_this",
    "ask_set_up",
)
"""What the bar's language chip opens: the window's three language
choices, whether new windows start like it, and whether a window that
opens asks them - and, under They
speak, a music player's Lyrics switch."""


def _style(palette: _PopoverPalette = DARK_PALETTE) -> str:
    return _cached_style(palette, style.text_scale(), style._UI_FAMILY_CSS)


@lru_cache(maxsize=style.SHEET_CACHE_SIZE)
def _cached_style(palette: _PopoverPalette, scale: float, family: str) -> str:
    """The popover's look, its text at the text size now.

    Scope by type so setup and language popovers can have their own object
    names without losing the panel colours or text scale. App-wide Dark/Light
    stylesheet rules (such as ``QFrame[segmented="true"]`` and its buttons)
    never bleed into a caption popover of the opposite polarity.
    """
    p, seg = palette, 'SettingsPopover QFrame[segmented="true"] QPushButton'
    seg_sels = (seg, f'{seg}[segment="true"]')
    seg_faces = style.button_faces(
        seg_sels, "transparent", p.hover, p.pressed, p.accent
    )
    scroll = style.scrollbar_qss(
        p.scroll, p.scroll_hover, min_len=24, hide_ends=True, prefix="SettingsPopover "
    )
    slider = style.slider_qss(
        p.line, p.sub_page, p.accent, 12, -5, "", "SettingsPopover ", height=False
    )
    return f"""
SettingsPopover, SettingsPopover QWidget {{ color: {p.text}; font-size: {style.px(12)}px; font-family: {family}; }}
SettingsPopover QLabel {{ color: {p.text}; padding-left: {INSET}px; background: transparent; }}
SettingsPopover QLabel[note="true"] {{ color: {p.dim}; font-size: {style.px(12)}px; }}
SettingsPopover QPushButton {{ background: transparent; color: {p.text}; border: 1px solid transparent; border-radius: 6px; padding: 4px 8px; text-align: left; }}
SettingsPopover QPushButton[tick="true"] {{ padding-left: {INSET - 1 + style.px(TICK)}px; }}
SettingsPopover QPushButton[switch="true"] {{ padding-right: {SWITCH[0] + 14}px; }}
SettingsPopover QPushButton:hover:enabled, SettingsPopover QPushButton[switch="true"]:hover:enabled {{ background: {p.hover}; color: {p.text}; }}
SettingsPopover QPushButton:pressed:enabled {{ background: {p.pressed}; color: {p.text}; }}
SettingsPopover QPushButton:focus {{ border-color: {p.accent}; }}
SettingsPopover QPushButton:disabled {{ color: {p.disabled}; }}
SettingsPopover QPushButton[segment="true"] {{ background: transparent; color: {p.text}; border: 1px solid {p.line}; border-radius: 6px; padding: 3px 10px; text-align: center; }}
SettingsPopover QPushButton[segment="true"]:hover:enabled {{ background: {p.hover}; color: {p.text}; }}
SettingsPopover QPushButton[segment="true"]:checked {{ background: {p.checked}; color: {p.text}; border-color: {p.accent}; }}
SettingsPopover QFrame[segmented="true"] {{ background: {p.segment_track}; border: 1px solid {p.line}; border-radius: 8px; }}
{seg_faces}
{seg}, {seg}[segment="true"] {{ color: {p.dim}; border-radius: 6px; padding: 3px 10px; text-align: center; }}
{seg}:hover:enabled, {seg}[segment="true"]:hover:enabled,
{seg}:pressed:enabled, {seg}[segment="true"]:pressed:enabled {{ color: {p.text}; }}
{seg}:checked, {seg}[segment="true"]:checked {{ background: {p.segment_checked}; color: {p.text}; border: 1px solid {p.accent}; }}
{seg}:disabled, {seg}[segment="true"]:disabled {{ color: {p.disabled}; }}
SettingsPopover QListWidget {{ background: {p.list_bg}; color: {p.text}; border: 1px solid {p.line}; border-radius: 6px; }}
SettingsPopover QListWidget::item {{ padding: 3px 6px; color: {p.text}; }}
SettingsPopover QListWidget::item:hover:!selected {{ background: {p.hover}; color: {p.text}; }}
SettingsPopover QListWidget::item:selected, SettingsPopover QListWidget::item:selected:hover {{ background: {p.checked}; color: {p.text}; }}
SettingsPopover QListWidget::item:disabled, SettingsPopover QListWidget::item:disabled:hover {{ background: transparent; color: {p.dim}; }}
{scroll}
{slider}
"""


def _tr(text: str) -> str:
    return QApplication.translate("SettingsPopover", text)


def _chip_text(value: str, open_: bool) -> str:
    """A value chip's words: the choice made, and an arrow - down to open
    its choices, up while they're open."""
    return f"{style.button_text(value)} {'▴' if open_ else '▾'}"


def size_badge(size: float) -> str:
    return _tr("{percent}%").format(percent=round(size * 100))


def second_title(language: str) -> str:
    """The second language's row, named by the window's language."""
    #: A caption window's row: what to do with lines already spoken in
    #: {language}, the language this window translates into
    return in_sentence(_tr("Lines already in {language}"), language=language)


def second_tip(language: str) -> str:
    """What the second language's row does, for its tooltip."""
    return in_sentence(
        _tr(
            "{language} is this window's language, so those lines aren't "
            "translated. Translate them into a second language, or leave them as "
            "they are."
        ),
        language=language,
    )


def second_text(code: str | None) -> str:
    """The second language chosen, as its chip says it."""
    if not code:
        return _tr("Leave as they are")
    return in_sentence(
        _tr("Also translate into {language}"), language=language_name(code)
    )


def app_choice_text(choice: AppChoice) -> str:
    """An app as the Captioning list shows it: its name, and whether it's
    playing - or, for one not playing yet, that it's captioned when it
    does."""
    if choice.state is AppState.PLAYING:
        return _tr("{app} - playing").format(app=choice.title)
    if choice.state is AppState.NOT_PLAYING_YET:
        return _tr("{app} - starts when it plays").format(app=choice.title)
    return choice.title


def app_choice_tip(choice: AppChoice) -> str:
    if choice.state is AppState.NOT_PLAYING_YET:
        return _tr(
            "Captioning starts when {app} plays sound - its first seconds can be missed"
        ).format(app=choice.title)
    return ""


def beside(
    anchor: QRect,
    size: tuple[int, int],
    area: Rect,
    from_left: bool = False,
    clear_of: QRect | None = None,
) -> QPoint:
    """Where a popover of `size` goes beside the button at `anchor`: under
    it, its right edge with the button's (`from_left`: its left edge with the button's
    - the language chip's) - or above it when there's no
    room below; moved in to stay on the work area. `clear_of`: a window it
    mustn't cover where there's room elsewhere - its own caption window, on
    Linux, which is drawn above it there - so below or above that
    window, else beside it."""
    width, height = size
    x = anchor.left() if from_left else anchor.right() + 1 - width
    y = anchor.bottom() + 1 + GAP
    if y + height > area.bottom:
        y = anchor.top() - GAP - height
    x = max(area.x, min(x, area.right - width))
    y = max(area.y, min(y, area.bottom - height))
    if clear_of is None or not QRect(x, y, width, height).intersects(clear_of):
        return QPoint(x, y)
    side_y = max(area.y, min(anchor.top(), area.bottom - height))
    for at in (
        QPoint(x, clear_of.bottom() + 1 + GAP),  # below the window
        QPoint(x, clear_of.top() - GAP - height),  # above it
        QPoint(clear_of.right() + 1 + GAP, side_y),  # right of it
        QPoint(clear_of.left() - GAP - width, side_y),  # left of it
    ):
        inside = (
            area.x <= at.x() <= area.right - width
            and area.y <= at.y() <= area.bottom - height
        )
        if inside:
            return at
    return QPoint(x, y)  # no room clear of it: over it, as before


class _Follows(QObject):
    """Keeps a row's button showing its action - its words, tip, check and
    whether it can be used - and goes with the button. The popover is
    deleted, and made again, when its window joins or separates; a plain
    function connected to the action outlived it, and every later change
    of the action (A+, Panel or Strip) raised an error on the
    deleted button."""

    def __init__(self, button: QPushButton, action: QAction) -> None:
        super().__init__(button)
        self.button, self.action = button, action
        action.changed.connect(self.follow)  # a method of this: let go with it
        self.follow()

    def follow(self) -> None:
        button, action = self.button, self.action
        button.setText(action.text())
        button.setToolTip(action.toolTip())
        button.setEnabled(action.isEnabled())
        button.setCheckable(action.isCheckable())
        button.setChecked(action.isChecked())


class WheelFreeSlider(QSlider):
    def wheelEvent(self, event: QWheelEvent) -> None:
        event.ignore()


class SizeSlider(WheelFreeSlider):
    """A text size's slider: moved by a drag, a click on its track, or its
    A- and A+ - never by the wheel, which passes over it."""

    def __init__(self, low: float, high: float, step: float, parent: QWidget) -> None:
        super().__init__(Qt.Orientation.Horizontal, parent)
        self.low, self.step = low, step
        self.setRange(0, round((high - low) / step))
        self.setPageStep(round(TEXT_STEP / step))
        self.setMinimumWidth(style.px(110))
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def chosen(self) -> float:
        """The size where it is now."""
        return round(self.low + self.value() * self.step, 2)

    def show_size(self, size: float) -> None:
        """Shows `size` without saying it changed."""
        with QSignalBlocker(self):
            self.setValue(round((size - self.low) / self.step))


FLAGS = (
    Qt.WindowType.Tool
    | Qt.WindowType.FramelessWindowHint
    | Qt.WindowType.WindowStaysOnTopHint
    | Qt.WindowType.WindowDoesNotAcceptFocus
    | ABOVE_ALL
)
"""A popover that never takes the keyboard (Windows, a Mac)."""
REGULAR_FLAGS = (
    Qt.WindowType.Tool
    | Qt.WindowType.FramelessWindowHint
    | Qt.WindowType.WindowDoesNotAcceptFocus
)
"""A passive popover when captions are regular (non-topmost) windows."""
KEYBOARD_FLAGS = (
    Qt.WindowType.Dialog
    | Qt.WindowType.FramelessWindowHint
    | Qt.WindowType.WindowStaysOnTopHint
)
"""A popover that takes the keyboard while it's open (Linux): a window
the window manager manages, so it can be given the keyboard."""
REGULAR_KEYBOARD_FLAGS = Qt.WindowType.Dialog | Qt.WindowType.FramelessWindowHint
"""A focusable popover when captions are regular (non-topmost) windows."""
