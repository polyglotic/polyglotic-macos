"""The main window: a sidebar and one page at a time.

Shows live sources above `SIDEBAR_ORDER`, with Settings, Help, and Quit below.
Pages sit in centred columns (720 px, 960 px for Words) and receive theme
stylesheets per part (`style_ahead` / `InParts`) rather than app-wide.
Closing hides to the tray (`hidden_to_tray`) or emits `closed_without_tray`.
"""

import math
from collections.abc import Callable, Sequence
from functools import partial
from itertools import pairwise
from typing import Protocol, runtime_checkable

from PySide6.QtCore import (
    QChildEvent,
    QEvent,
    QObject,
    QRect,
    QRectF,
    Qt,
    QTimer,
    Signal,
)
from PySide6.QtGui import (
    QAction,
    QCloseEvent,
    QColor,
    QKeyEvent,
    QKeySequence,
    QPainter,
    QPaintEvent,
    QPixmap,
    QResizeEvent,
    QShortcut,
)
from PySide6.QtWidgets import (
    QAbstractButton,
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QStackedWidget,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from polyglotic_desktop.perf import spans
from polyglotic_desktop.ui_next.home import COLUMN
from polyglotic_desktop.ui_next.kit import style
from polyglotic_desktop.ui_next.kit.controls import GlyphButton, label
from polyglotic_desktop.ui_next.kit.glyphs import Glyph
from polyglotic_desktop.ui_next.kit.glyphs import paint as paint_glyph
from polyglotic_desktop.ui_next.kit.line_actions import key_tooltip
from polyglotic_desktop.ui_next.kit.resize_handle import CURSORS, ResizeHandle
from polyglotic_desktop.ui_next.live_strip import (
    LiveSessionBar,
    SidebarLiveStrip,
    SidebarStartCaptionsButton,
)

ROOMY = (960, 680)
"""The least it opens at, at 100 % text size (`roomy_size`), where the
screen has room, so a Settings section fits without scrolling."""
FLOOR = (760, 520)
"""Its minimum (`minimum_size`) up to `FLOOR_SCALE`, and the least it is
kept to on a small screen (`fit_to`) - every page still fits it without a
horizontal scrollbar: a 1920 x 1080 laptop at 150 % has 1280 x 672 for
it, too short for ROOMY with the title bar."""
MAC_FLOOR = (560, 360)
FLOOR_SCALE = 1.8
"""The largest text size (Windows' times the app's) every page fits FLOOR
at, the UI lab's `w4_pages_at_floor` checks: Windows' 150 % with the
app's Larger, 125 % with its Largest. Larger still - Windows' 200 % - the
Words tables and the caption preview are wider than the floor's page: the minimum
grows with the text there."""
SIZE = (1000, 740)
"""Its size at first, if the screen has room (`fit_to`)."""
FRAME = 40
"""Room for Windows' title bar and borders around it (about 31 px at 100 %)."""
SIDEBAR = 200
SIDEBAR_AT_MINIMUM = 184
SIDEBAR_COLLAPSED = 56
NARROW = 820
"""Below this window width the sidebar is at its narrower width."""
WORDS_COLUMN = 960

SIDEBAR_GLYPHS = {
    "home": Glyph.HOME,
    "words": Glyph.WORDS,
    "progress": Glyph.SPARK,
    "learning": Glyph.LEARNING,
    "history": Glyph.HISTORY,
    "account": Glyph.ACCOUNT,
    "settings": Glyph.SETTINGS,
    "help": Glyph.HELP,
}
SIDEBAR_ORDER = ("home", "words", "progress", "learning", "account")


def _sidebar_rank(key: str) -> int:
    """Where `key`'s button goes in the top group (`SIDEBAR_ORDER`)."""
    return SIDEBAR_ORDER.index(key) if key in SIDEBAR_ORDER else len(SIDEBAR_ORDER)


_SIDEBAR_PIXMAPS: dict[tuple[Glyph, int, int, float], QPixmap] = {}
"""Rendered sidebar marks, keyed by glyph, logical side, RGBA and DPR."""


def _sidebar_pixmap(
    glyph: Glyph, side: int, colour: QColor, device_pixel_ratio: float
) -> QPixmap:
    """Return one already-rasterised mark for this display and text state."""
    key = (glyph, side, colour.rgba(), device_pixel_ratio)
    if cached := _SIDEBAR_PIXMAPS.get(key):
        return cached
    physical_side = math.ceil(side * device_pixel_ratio)
    pixmap = QPixmap(physical_side, physical_side)
    pixmap.setDevicePixelRatio(device_pixel_ratio)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    paint_glyph(painter, glyph, QRectF(0, 0, side, side), colour)
    painter.end()
    _SIDEBAR_PIXMAPS[key] = pixmap
    return pixmap


def _paint_sidebar_glyph(
    widget: QWidget,
    painter: QPainter,
    glyph: Glyph,
    side: int,
    colour: QColor,
    *,
    centered: bool = False,
) -> None:
    top = round((widget.height() - side) / 2)
    left = round((widget.width() - side) / 2) if centered else style.px(12)
    pixmap = _sidebar_pixmap(glyph, side, colour, widget.devicePixelRatioF())
    painter.drawPixmap(left, top, pixmap)


def sidebar_icon_colour(
    theme: style.Theme,
    section: str | None,
    *,
    foot: bool = False,
    enabled: bool = True,
    checked: bool = False,
    hovered: bool = False,
) -> QColor:
    """Return theme icon ink for a sidebar item based on section and state."""
    if not enabled:
        return QColor(theme["TEXT_FAINT"])
    token = (
        None if foot or section is None else style.SIDEBAR_SECTION_TOKENS.get(section)
    )
    if token is not None:
        colour = QColor(theme[token])
        if not checked:
            colour.setAlphaF(
                style.SIDEBAR_ICON_HOVER_ALPHA
                if hovered
                else style.SIDEBAR_ICON_REST_ALPHA
            )
        return colour
    return QColor(theme["TEXT" if hovered or checked else "TEXT_DIM"])


def _paint_button_glyph(
    button: QAbstractButton,
    glyph: Glyph,
    *,
    section: str | None = None,
    foot: bool = False,
    checked: bool = False,
    centered: bool = False,
) -> None:
    colour = sidebar_icon_colour(
        style.current(),
        section,
        foot=foot,
        enabled=button.isEnabled(),
        checked=checked,
        hovered=button.underMouse(),
    )
    painter = QPainter(button)
    _paint_sidebar_glyph(
        button, painter, glyph, style.px(13 if foot else 15), colour, centered=centered
    )
    painter.end()


class SidebarButton(QPushButton):
    """A sidebar label with a decorative glyph that follows its section and state."""

    def __init__(
        self,
        title: str,
        glyph: Glyph,
        *,
        foot: bool = False,
        section: str | None = None,
    ) -> None:
        super().__init__(title)
        self.glyph = glyph
        self.foot = foot
        self.section = section
        self.compact = False

    def paintEvent(self, event: QPaintEvent) -> None:
        super().paintEvent(event)
        _paint_button_glyph(
            self,
            self.glyph,
            section=self.section,
            foot=self.foot,
            checked=self.isChecked(),
            centered=self.compact,
        )


class SidebarQuitButton(QToolButton):
    """Quit keeps QAction behaviour while sharing the footer's glyph treatment."""

    def __init__(self) -> None:
        super().__init__()
        self.compact = False

    def paintEvent(self, event: QPaintEvent) -> None:
        super().paintEvent(event)
        _paint_button_glyph(self, Glyph.START, foot=True, centered=self.compact)


@runtime_checkable
class InParts(Protocol):
    """A page that takes the window's stylesheet on its parts, not on
    itself: Settings shows one section in six, and a stylesheet on the page
    restyled all 481 of its widgets (decision 0152)."""

    def use_sheet(self, sheet: str) -> None:
        """Apply `sheet` to visible parts and defer the rest until shown."""


@runtime_checkable
class PreparedAhead(Protocol):
    """A hidden page with light work to finish after it has been styled."""

    def prepare_ahead(self) -> None:
        """Prepare the page for its first show, without showing it."""


def minimum_size() -> tuple[int, int]:
    """Return minimum window size scaled past `FLOOR_SCALE` (never taller)."""
    if QApplication.platformName() == "cocoa":
        return MAC_FLOOR
    grown = max(1.0, style.text_scale() / FLOOR_SCALE)
    return round(FLOOR[0] * grown), FLOOR[1]


def roomy_size() -> tuple[int, int]:
    """Return scaled `ROOMY` initial window size."""
    return style.px(ROOMY[0]), style.px(ROOMY[1])


def _tr(text: str) -> str:
    return QApplication.translate("MainWindow", text)


class Centred(QWidget):
    """Keep a scrollable page centred at `width` px plus margins."""

    def __init__(self, page: QWidget, width: int) -> None:
        super().__init__()
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(0)
        row.addStretch(1)
        self._width = width
        self._fit(page)
        page.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        row.addWidget(page, 1000)
        row.addStretch(1)
        self.page = page

    def _fit(self, page: QWidget) -> None:
        page.setMaximumWidth(style.px(self._width) + 72)  # its own 36 px margins

    def use_sheet(self, sheet: str) -> None:
        if isinstance(self.page, InParts):
            self.page.use_sheet(sheet)
        elif self.styleSheet() != sheet:
            self.setStyleSheet(sheet)

    def changeEvent(self, event: QEvent) -> None:
        super().changeEvent(event)
        if event.type() == QEvent.Type.StyleChange:  # perhaps another text size
            self._fit(self.page)


class EnterClicks(QObject):
    """Click focused enabled buttons on Enter/Return (Qt only does so in dialogs)."""

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if (
            event.type() == QEvent.Type.KeyPress
            and isinstance(event, QKeyEvent)
            and event.key() in (Qt.Key.Key_Enter, Qt.Key.Key_Return)
            and not event.isAutoRepeat()
            and isinstance(watched, QAbstractButton)
            and watched.isEnabled()
        ):
            watched.click()
            return True
        return False


class MainWindow(QMainWindow):
    """The hub window hosting `SIDEBAR_ORDER` pages, Settings, and Help."""

    hidden_to_tray = Signal()
    closed_without_tray = Signal()
    text_size_changed = Signal()
    live_source_wanted = Signal(str)
    stop_live_wanted = Signal(str)
    start_captions_wanted = Signal()
    sidebar_collapsed_changed = Signal(bool)

    def __init__(self, quit_action: QAction) -> None:
        super().__init__()
        self.keep_in_tray = False  # closing hides it (the tray sets this)
        self.no_tray = False  # closing is `main`'s to answer
        self.follows_text_size = False  # `main`: Windows' changes followed
        self.setWindowTitle("Polyglotic")
        self.setObjectName("main_window")
        self.setMinimumSize(*minimum_size())
        self.resize(*SIZE)
        root = QWidget()
        layout = QHBoxLayout(root)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        self.setCentralWidget(root)

        self._enter_clicks = EnterClicks(self)
        self._sidebar_collapsed = False
        self._nav_titles: dict[str, str] = {}
        self._build_sidebar(quit_action)
        self._sidebar_shortcut = QShortcut(
            QKeySequence("Ctrl+B"),
            self,
            lambda: self.set_sidebar_collapsed(not self._sidebar_collapsed),
        )

        content_col = QVBoxLayout()
        content_col.setContentsMargins(0, 0, 0, 0)
        content_col.setSpacing(0)
        self.live_bar = LiveSessionBar(root)
        self.live_bar.source_chosen.connect(self._choose_live_source)
        self.live_bar.stop_wanted.connect(lambda: self.stop_live_wanted.emit(""))
        self._install_enter(self.live_bar, self.live_bar.stop_button)
        content_col.addWidget(self.live_bar)
        self.stack = QStackedWidget()
        self.stack.setObjectName("Content")
        content_col.addWidget(self.stack, 1)
        self.resize_handles: list[ResizeHandle] = []
        if QApplication.platformName() == "cocoa":
            self.stack.setSizePolicy(
                QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored
            )
            self.resize_handles = [ResizeHandle(root, edge) for edge in CURSORS]
        layout.addWidget(self.sidebar)
        layout.addLayout(content_col, 1)
        # Not a QButtonGroup: exclusive groups behave like radios for Tab.
        self.nav_buttons: dict[str, QPushButton] = {}
        self.top_buttons: list[QPushButton] = []
        self._top_keys: list[str] = []
        self.foot_buttons: list[QPushButton] = []
        self.pages: dict[str, QWidget] = {}
        self._nav_aliases: dict[str, Callable[[], None]] = {}
        self.current = ""
        self.theme = style.current()
        self.sheet = style.stylesheet(self.theme)
        self.sidebar.setStyleSheet(self.sheet)
        self.live_bar.setStyleSheet(self.sheet)
        self._ahead: list[str] = []
        self._prepared_ahead: set[QWidget] = set()

    def _install_enter(self, *widgets: QWidget) -> None:
        for w in widgets:
            w.installEventFilter(self._enter_clicks)

    def _build_sidebar(self, quit_action: QAction) -> None:
        self.sidebar = QFrame()
        self.sidebar.setObjectName("Sidebar")
        self.sidebar.setFixedWidth(style.px(SIDEBAR))
        self.side_column = QWidget()
        self.side_column.setObjectName("SidebarColumn")
        self.side_scroll = QScrollArea()
        self.side_scroll.setObjectName("SidebarScroll")
        self.side_scroll.setWidget(self.side_column)
        self.side_scroll.setWidgetResizable(True)
        self.side_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.side_scroll.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        self.side_scroll.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.side_scroll.viewport().setAutoFillBackground(False)
        self.side_column.setAutoFillBackground(False)  # after setWidget enables it
        holder = QVBoxLayout(self.sidebar)
        holder.setContentsMargins(0, 0, 0, 0)
        holder.addWidget(self.side_scroll)
        side = QVBoxLayout(self.side_column)
        side.setContentsMargins(14, 18, 14, 14)
        side.setSpacing(2)
        self._side_layout = side
        self._brand_layout = brand = QHBoxLayout()
        brand.setSpacing(6)
        self.logo = QLabel()
        self.logo.setObjectName("logo")
        brand.addWidget(self.logo)
        self.brand_label = label("Polyglotic", "Brand")
        brand.addWidget(self.brand_label)
        brand.addStretch(1)
        self.sidebar_toggle = GlyphButton(Glyph.CHEVRON_LEFT, self.side_column)
        self.sidebar_toggle.setObjectName("sidebar.toggle")
        self.sidebar_toggle.setCursor(Qt.CursorShape.PointingHandCursor)
        self.sidebar_toggle.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self.sidebar_toggle.clicked.connect(
            lambda: self.set_sidebar_collapsed(not self._sidebar_collapsed)
        )
        self._sync_sidebar_toggle()
        brand.addWidget(self.sidebar_toggle)
        side.addLayout(brand)
        side.addSpacing(18)
        self._live_box = QVBoxLayout()
        self._live_box.setContentsMargins(0, 0, 0, 0)
        self._live_box.setSpacing(0)
        self.start_captions_button = SidebarStartCaptionsButton()
        self.start_captions_button.clicked.connect(self.start_captions_wanted.emit)
        self._install_enter(self.start_captions_button)
        self._live_box.addWidget(self.start_captions_button)
        self.live_strips = [self._add_live_strip("sidebar.live_strip")]
        self._active_live_key: str | None = None
        side.addLayout(self._live_box)
        self.top = QVBoxLayout()
        self.top.setSpacing(2)
        side.addLayout(self.top)
        side.addStretch(1)
        self.foot = QVBoxLayout()
        self.foot.setSpacing(2)
        side.addLayout(self.foot)
        side.addSpacing(12)
        self.machine_made_label = label(
            _tr("Captions and translations are made by machine and can be wrong."),
            "machine_made",
            wrap=True,
        )
        side.addWidget(self.machine_made_label)
        side.addSpacing(12)
        self.quit_button = SidebarQuitButton()
        self.quit_button.setObjectName("SidebarQuitButton")
        self.quit_button.setDefaultAction(quit_action)
        self.quit_button.setProperty("kind", "ghost")
        self.quit_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self._quit_action = quit_action
        side.addWidget(self.quit_button)
        self._install_enter(self.quit_button)

    # -- pages ---------------------------------------------------------------------------

    def add_history_page(self, page: QWidget, *, history_kept: bool) -> None:
        """Attach History inside Library when present, else as a hidden route."""
        if not history_kept:
            return
        words = self.pages.get("words")
        inner = words.page if isinstance(words, Centred) else words
        attach = getattr(inner, "attach_history_page", None)
        if inner is not None and callable(attach):
            attach(page)

            def open_history_section() -> None:
                self.go_to("words")
                show = getattr(inner, "show_history_section", None)
                if callable(show):
                    show()

            self._nav_aliases["history"] = open_history_section
            return
        self.add_page("history", _tr("History"), page, place=None)

    def add_page(
        self,
        key: str,
        title: str,
        page: QWidget,
        place: str | None = "top",
        width: int | None = None,
    ) -> None:
        """Register `page` under `key` with optional sidebar placement and column width."""
        shown = Centred(page, width) if width else page
        if not self.stack.count():
            self._give(shown)  # not yet polished: nothing restyled
        # each other page gets it when `go_to` first shows it (`_styled`):
        # every page with a sheet of its own, polished when the window is
        # first shown, cost the start about 30 ms
        self.pages[key] = shown
        self.stack.addWidget(shown)
        if place is None:
            return
        glyph = SIDEBAR_GLYPHS.get(key)
        button = (
            SidebarButton(title, glyph, foot=place == "foot", section=key)
            if glyph is not None
            else QPushButton(title)
        )
        button.setObjectName("FootButton" if place == "foot" else "NavButton")
        if place != "foot" and key in style.SIDEBAR_SECTION_TOKENS:
            button.setProperty("section", key)
        button.setCheckable(True)
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        button.clicked.connect(lambda _=False, k=key: self.go_to(k))
        button.installEventFilter(self._enter_clicks)  # Enter, as Space
        self.nav_buttons[key] = button
        self._nav_titles[key] = title
        self._apply_nav_button_collapsed(button, title, self._sidebar_collapsed)
        if place == "foot":
            self.foot.addWidget(button)
            self.foot_buttons.append(button)
        else:
            rank = _sidebar_rank(key)
            at = next(
                (i for i, k in enumerate(self._top_keys) if _sidebar_rank(k) > rank),
                len(self._top_keys),
            )
            self.top.insertWidget(at, button)
            self.top_buttons.insert(at, button)
            self._top_keys.insert(at, key)
        self._chain_sidebar()

    def _chain_sidebar(self) -> None:
        """Tab walks the sidebar first - the pages' buttons top to bottom,
        then Quit - and the page after it. Qt's chain is a cycle in the
        order widgets were made, walked from the window's first child:
        it put Quit first and the buttons after."""
        buttons: list[QAbstractButton] = [
            self.sidebar_toggle,
            self.start_captions_button,
            *(w for s in self.live_strips for w in (s, s.stop_button)),
            *self.top_buttons,
            *self.foot_buttons,
        ]
        QWidget.setTabOrder(self.quit_button, buttons[0])
        for before, after in pairwise(buttons):
            QWidget.setTabOrder(before, after)
        last = self.previousInFocusChain()
        while (
            last is not None
            and last is not self
            and not last.focusPolicy() & Qt.FocusPolicy.TabFocus  # a label's
        ):
            last = last.previousInFocusChain()
        if last is not None:
            QWidget.setTabOrder(last, self.quit_button)
        QWidget.setTabOrder(buttons[-1], self.quit_button)

    def _add_live_strip(self, name: str) -> SidebarLiveStrip:
        strip = SidebarLiveStrip(name)
        strip.set_compact(self._sidebar_collapsed)
        strip.clicked.connect(lambda: self._choose_live_source(strip.source_key))
        strip.stop_wanted.connect(self.stop_live_wanted.emit)
        self._install_enter(strip, strip.stop_button)
        self._live_box.addWidget(strip)
        return strip

    def _choose_live_source(self, key: str) -> None:
        self._sync_live_checked()
        self.live_source_wanted.emit(key)

    def _format_live_strip(self, name: str, app: str) -> str:
        if name and app and name != app:
            return _tr("Live · {name} · {app}").format(name=name, app=app)
        return _tr("Live · {name}").format(name=name or app)

    def _sync_live_checked(self) -> None:
        on_study = self.current == "study"
        visible = [strip for strip in self.live_strips if not strip.isHidden()]
        for index, strip in enumerate(self.live_strips):
            if not on_study or strip.isHidden():
                strip.setChecked(False)
            elif len(visible) == 1:
                strip.setChecked(True)
            elif self._active_live_key:
                strip.setChecked(strip.source_key == self._active_live_key)
            else:
                strip.setChecked(index == 0)

    def set_active_live_source(self, key: str | None) -> None:
        self._active_live_key = key
        self._sync_live_checked()

    def set_live_sessions(
        self,
        items: Sequence[tuple[str, str, str]],
        *,
        joined: bool = False,
    ) -> None:
        """Show one strip per separate live source, or one combined joined strip."""
        clean = [
            (key, name.strip(), app.strip())
            for key, name, app in items
            if name.strip() or app.strip()
        ]
        joined_strip = joined and len(clean) > 1
        if joined_strip:
            names = [name or app for _, name, app in clean]
            text = _tr("Live · {name}").format(name=" · ".join(names))
            entries = [(clean[0][0], text)]
        else:
            entries = [
                (key, self._format_live_strip(name, app)) for key, name, app in clean
            ]
        self.start_captions_button.setVisible(not entries)
        if len(entries) > len(self.live_strips):
            for index in range(len(self.live_strips), len(entries)):
                self.live_strips.append(
                    self._add_live_strip(f"sidebar.live_strip_{index}")
                )
            self._chain_sidebar()
        for index, strip in enumerate(self.live_strips):
            active = index < len(entries)
            key, text = entries[index] if active else ("", "")
            strip.source_key = key
            strip.stop_key = "" if (joined_strip or not active) else key
            strip.setVisible(active)
            if not active:
                strip.setChecked(False)
            strip.setText(style.button_text(text) if active else "")
            strip.setAccessibleName(text)
            strip.setToolTip(
                _tr("Return to {name}").format(name=text) if active else ""
            )
            if active:
                strip.updateGeometry()
        self.live_bar.set_entries(entries)
        self._sync_live_checked()
        self.live_bar.sync_visibility(self.current)

    def go_to(self, key: str) -> None:
        """Shows page `key` (each keeps where it was scrolled to)."""
        if key in self._nav_aliases:
            self._nav_aliases[key]()
            return
        if key not in self.pages:
            return
        for each, button in self.nav_buttons.items():  # a click toggled it
            button.setChecked(each == key)  # (a page with no button: none)
        if key == self.current:
            self._sync_live_checked()
            self.live_bar.sync_visibility(self.current)
            return
        with spans.span("main_window.page"):
            self.current = key
            self._sync_live_checked()
            self.live_bar.sync_visibility(self.current)
            self._styled(self.pages[key])
            self.stack.setCurrentWidget(self.pages[key])

    # -- theme ---------------------------------------------------------------------------

    def set_theme(self, theme: style.Theme, logo: QPixmap | None = None) -> None:
        """Apply `theme` (and optional `logo`) to this window only."""
        if logo is not None:
            self.logo.setPixmap(logo)
        if theme == self.theme:
            return
        with spans.span("main_window.theme"):
            self.theme = theme
            style.use(theme)
            self._restyle_shown()
            self.update()

    def _restyle_shown(self) -> None:
        """Apply current stylesheet to sidebar, current page, and visible dialogs."""
        before, self.sheet = self.sheet, style.stylesheet(self.theme)
        self.sidebar.setStyleSheet(self.sheet)
        self.live_bar.setStyleSheet(self.sheet)
        shown = self.stack.currentWidget()
        if shown is not None:
            self._styled(shown)
        for child in self.children():
            if (
                isinstance(child, QWidget)
                and child.isWindow()
                and child.styleSheet() == before
            ):
                if child.isVisible():
                    child.setStyleSheet(self.sheet)
                else:
                    child.setProperty("pendingSheet", before)
                    child.installEventFilter(self)

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if event.type() == QEvent.Type.Show and isinstance(watched, QWidget):
            previous = watched.property("pendingSheet")
            if previous is not None:
                watched.removeEventFilter(self)
                watched.setProperty("pendingSheet", None)
                if watched.parent() is self and watched.styleSheet() == previous:
                    self._styled(watched)
        return super().eventFilter(watched, event)

    def _styled(self, part: QWidget) -> None:
        """`part` with the stylesheet now, if it has another (a page not
        shown since the theme or text size changed)."""
        if isinstance(part, InParts) or part.styleSheet() != self.sheet:
            with spans.span("main_window.page_restyle"):
                self._give(part)

    def style_ahead(self) -> None:
        """Each page not on show with the stylesheet now, one page per turn
        of the event loop, so no turn waits for them all: `main` calls it a
        second after the start (decision 0158). Its first show then restyles
        nothing - Words' took 20 ms more with it at 10,000 words met."""
        self._ahead = list(self.pages)
        self._style_next()

    def _style_next(self) -> None:
        while self._ahead:
            page = self.pages[self._ahead.pop(0)]
            stale = isinstance(page, InParts) or page.styleSheet() != self.sheet
            if stale and page is not self.stack.currentWidget():
                self._styled(page)
            if page is not self.stack.currentWidget():
                # Preparation gets a slot of its own after this page's restyle
                # slot.  In particular, it can never lengthen the synchronous
                # `style_ahead` call or the page's first visible switch.
                prepared = page.page if isinstance(page, Centred) else page
                slot = (
                    partial(self._prepare, page)
                    if isinstance(prepared, PreparedAhead)
                    else self._style_next
                )
                QTimer.singleShot(0, self, slot)
                return

    def _prepare(self, shown: QWidget) -> None:
        page = shown.page if isinstance(shown, Centred) else shown
        if (
            shown is not self.stack.currentWidget()
            and page not in self._prepared_ahead
            and isinstance(page, PreparedAhead)
        ):
            page.prepare_ahead()
            self._prepared_ahead.add(page)
        if self._ahead:
            QTimer.singleShot(0, self, self._style_next)

    def _give(self, part: QWidget) -> None:
        if isinstance(part, InParts):
            part.use_sheet(self.sheet)
        else:
            part.setStyleSheet(self.sheet)

    def childEvent(self, event: QChildEvent) -> None:
        """Style newly polished child dialogs with the window sheet."""
        super().childEvent(event)
        child = event.child()
        if (
            event.type() == QEvent.Type.ChildPolished
            and isinstance(child, QWidget)
            and child.isWindow()
            and not child.styleSheet()
        ):
            child.setStyleSheet(self.sheet)

    def paintEvent(self, event: QPaintEvent) -> None:
        """Fill window background behind page margins."""
        QPainter(self).fillRect(event.rect(), QColor(self.theme["BG"]))

    # -- text size -----------------------------------------------------------------------

    def event(self, event: QEvent) -> bool:
        if self.follows_text_size and event.type() in (
            QEvent.Type.ApplicationFontChange,
            QEvent.Type.ThemeChange,
        ):
            self.follow_text_size()
        return super().event(event)

    def follow_text_size(self) -> None:
        """Follow OS text scale changes and emit `text_size_changed`."""
        scale = style.text_scale_of(QApplication.font())
        if scale == style.windows_text_scale():
            return
        with spans.span("main_window.text_size"):
            style.use_text_scale(scale)
            self.restyle()
        self.text_size_changed.emit()

    def set_app_text_size(self, size: str) -> None:
        """Apply an app text size key and emit `text_size_changed` if changed."""
        before = style.text_scale()
        style.use_app_text_size(size)
        if style.text_scale() == before:
            return
        with spans.span("main_window.text_size"):
            self.restyle()
        self.text_size_changed.emit()

    def restyle(self) -> None:
        """Reapply stylesheet, screen-clamped minimum size, and sidebar width."""
        self._restyle_shown()
        self._sync_sidebar_toggle()
        if (screen := self.screen()) is not None:
            self._keep_minimum_to(screen.availableGeometry())
        self._fit_sidebar(self.width())

    # -- the window ----------------------------------------------------------------------

    def fit_to(self, area: QRect, kept: tuple[int, int] | None = None) -> None:
        """Size and centre within work `area`, respecting `kept` or `roomy_size`."""
        least = self._keep_minimum_to(area)
        room = area.width() - FRAME, area.height() - FRAME
        roomy = roomy_size()
        wanted = kept or (max(SIZE[0], roomy[0]), max(SIZE[1], roomy[1]))
        width = max(least[0], min(wanted[0], room[0]))
        height = max(least[1], min(wanted[1], room[1]))
        self.resize(width, height)
        self.move(
            area.x() + max(0, (area.width() - width) // 2),
            area.y() + max(0, (area.height() - height - FRAME) // 2),
        )

    def _keep_minimum_to(self, area: QRect) -> tuple[int, int]:
        """Clamp minimum size to `area`, never below `FLOOR` (or `MAC_FLOOR`)."""
        room = area.width() - FRAME, area.height() - FRAME
        wanted = minimum_size()
        floor = MAC_FLOOR if QApplication.platformName() == "cocoa" else FLOOR
        width = max(floor[0], min(wanted[0], room[0]))
        height = max(floor[1], min(wanted[1], room[1]))
        self.setMinimumSize(width, height)
        return width, height

    def resizeEvent(self, event: QResizeEvent) -> None:
        self._fit_sidebar(event.size().width())
        super().resizeEvent(event)
        for handle in self.resize_handles:
            handle.fit()

    @property
    def sidebar_collapsed(self) -> bool:
        return self._sidebar_collapsed

    def _sync_sidebar_toggle(self) -> None:
        collapsed = self._sidebar_collapsed
        label_text = _tr("Expand sidebar") if collapsed else _tr("Collapse sidebar")
        # Cap the toggle button width so it does not push the sidebar past
        # the narrow floor budget at 200 % text size (GlyphButton's default
        # sizeHint scales to ~68 px there).
        side = min(36, max(24, style.px(24)))
        self.sidebar_toggle.setFixedSize(side, side)
        self.sidebar_toggle.glyph = (
            Glyph.CHEVRON_RIGHT if collapsed else Glyph.CHEVRON_LEFT
        )
        self.sidebar_toggle.setAccessibleName(label_text)
        self.sidebar_toggle.setToolTip(key_tooltip(label_text, "Ctrl+B"))
        self.sidebar_toggle.update()

    @staticmethod
    def _apply_nav_button_collapsed(
        button: QPushButton, title: str, collapsed: bool
    ) -> None:
        if isinstance(button, SidebarButton):
            button.compact = collapsed
        button.setText("" if collapsed else title)
        button.setAccessibleName(title)
        button.setToolTip(title if collapsed else "")
        button.update()

    def set_sidebar_collapsed(self, collapsed: bool) -> None:
        """Collapse the sidebar to an icon-only rail or restore its full width."""
        collapsed = bool(collapsed)
        if collapsed == self._sidebar_collapsed:
            return
        self._sidebar_collapsed = collapsed
        self.sidebar.setProperty("collapsed", collapsed)
        self._side_layout.setContentsMargins(
            6 if collapsed else 14, 18, 6 if collapsed else 14, 14
        )
        self._brand_layout.setSpacing(0 if collapsed else 6)
        self._brand_layout.setStretch(2, 0 if collapsed else 1)
        self.brand_label.setVisible(not collapsed)
        self.machine_made_label.setVisible(not collapsed)
        self.logo.setVisible(not collapsed)
        self._brand_layout.setAlignment(
            self.sidebar_toggle,
            Qt.AlignmentFlag.AlignCenter
            if collapsed
            else Qt.AlignmentFlag.AlignVCenter,
        )
        self.start_captions_button.set_compact(collapsed)
        for strip in self.live_strips:
            strip.set_compact(collapsed)
        for key, button in self.nav_buttons.items():
            self._apply_nav_button_collapsed(button, self._nav_titles[key], collapsed)
        quit_text = self._quit_action.text().replace("&&", "&")
        self.quit_button.compact = collapsed
        self.quit_button.setToolButtonStyle(
            Qt.ToolButtonStyle.ToolButtonIconOnly
            if collapsed
            else Qt.ToolButtonStyle.ToolButtonTextOnly
        )
        self.quit_button.setAccessibleName(quit_text)
        self.quit_button.setToolTip(quit_text if collapsed else "")
        self.quit_button.update()
        self._sync_sidebar_toggle()
        self.sidebar.style().unpolish(self.sidebar)
        self.sidebar.style().polish(self.sidebar)
        for widget in (
            *self.nav_buttons.values(),
            self.quit_button,
            self.start_captions_button,
            *self.live_strips,
        ):
            widget.style().unpolish(widget)
            widget.style().polish(widget)
            widget.update()
        self._fit_sidebar(self.width())
        self.sidebar_collapsed_changed.emit(collapsed)

    def _fit_sidebar(self, width: int) -> None:
        """Size the sidebar for `width`, keeping narrow windows scrollable."""
        if self._sidebar_collapsed:
            self.logo.setVisible(False)
            self.sidebar.setFixedWidth(style.px(SIDEBAR_COLLAPSED))
            return
        compact = QApplication.platformName() == "cocoa" and width < FLOOR[0]
        self.logo.setVisible(not compact)
        if compact:
            self.sidebar.setFixedWidth(
                min(SIDEBAR_AT_MINIMUM, max(128, self.sidebar_needs()))
            )
            return
        if width >= style.px(NARROW):
            self.sidebar.setFixedWidth(style.px(SIDEBAR))
            return
        narrow = style.px(SIDEBAR_AT_MINIMUM)
        if width < SIZE[0]:
            narrow = min(narrow, max(SIDEBAR_AT_MINIMUM, self.sidebar_needs()))
        self.sidebar.setFixedWidth(narrow)

    def sidebar_needs(self) -> int:
        """Return sidebar width needed for its column plus any scrollbar."""
        needs = self.side_column.minimumSizeHint().width()
        if self.side_column.sizeHint().height() > self.side_scroll.viewport().height():
            needs += self.side_scroll.verticalScrollBar().sizeHint().width()
        return needs

    def closeEvent(self, event: QCloseEvent) -> None:
        # captions are the point, not this window: it keeps running in the tray
        if self.keep_in_tray:
            event.ignore()
            self.hide()
            self.hidden_to_tray.emit()
        elif self.no_tray:  # nowhere to run on in: `main` says
            event.ignore()
            self.closed_without_tray.emit()
        else:
            event.accept()


__all__ = ["COLUMN", "WORDS_COLUMN", "MainWindow", "minimum_size"]
