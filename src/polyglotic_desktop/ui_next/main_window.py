"""W4, the new main window: a sidebar and one page at a time (polyglotic-hq
project 109's structure, sections 7 and 10.5; wireframes 6 and 6.1).

- **The sidebar** (200 px; 184 when narrow - and under SIZE's width at a
  large text size, only as wide as its words need, 354): the logo; Home,
  Words, Account; Settings and Help at its foot; the line saying captions
  and translations are made by machine; Quit.
- **The pages** sit in one column at most 720 px wide, centred - the
  extra width is margin (Words' table may use up to 960). It opens at
  1000 x 740, at least 960 x 680 times the text size (`roomy_size`, 248's
  section 2.1: a Settings section fits without scrolling at the common
  sizes), kept to the screen - or at the size the learner left it
  (`fit_to`'s `kept`). Its minimum, what an edge can make it, is 760 x 520
  (`minimum_size`), where every page still fits without a horizontal
  scrollbar up to `FLOOR_SCALE` - wider with the text above that, and
  kept to a small screen: a minimum of 960 x 680 times the text size was
  the size it opened at from the Normal text size up, so the arrows
  showed on every edge and none made it smaller (polyglotic-hq 586).
  Switching pages keeps each page's scroll position.
- **Text size** is Windows' times the app's own (`style.text_scale`):
  the text, the sidebar (when wide), the columns and the size it opens at
  all grow with it. While `main` lets it follow Windows (`follows_text_size`),
  a change Qt reports restyles the window and is announced
  (`text_size_changed`); so does the app's own, chosen in Settings
  (`set_app_text_size`) - at once, no restart.
- **The theme** is a stylesheet from the theme's tokens (`style`), on
  this window's parts, not on the window: on the sidebar, on each page
  from when it's first shown (decision 0149: the first page added has it
  at once), and on each dialog the window opens - no app-wide stylesheet
  repolishing every widget in the app. A theme or text size change
  restyles the sidebar and the page on show at once, and each other page
  as it's next shown (`go_to`): Qt restyles every widget under a changed
  stylesheet, shown or not, and Home is 128 of the window's 857 widgets
  (decision 0148, polyglotic-hq 355). The window paints its own
  background; painted parts read the tokens when they paint. A page that
  shows one part of itself at a time (Settings' sections) can take the
  stylesheet on its parts instead (`InParts`, decision 0152). After the
  start (`main` waits a second), each page not on show gets the stylesheet
  ahead, one page per turn of the event loop (`style_ahead`), so a first
  click on it doesn't wait for it (decision 0158, polyglotic-hq 367).

`add_page` takes any widget: Home is the new interface's; until Words,
Account, Settings and Help move over (109's step 6), `main` hands today's
pages over. Closing the window keeps the app in the tray, as today, and
says so (`hidden_to_tray`: `main` has the tray say it, once). Where the
desktop has no tray (`no_tray`: GNOME without its extension), closing it
is `main`'s to answer (`closed_without_tray`, polyglotic-hq 571).
"""

import math
from collections.abc import Sequence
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
    QPainter,
    QPaintEvent,
    QPixmap,
    QResizeEvent,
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
from polyglotic_desktop.ui_next import style
from polyglotic_desktop.ui_next.controls import label
from polyglotic_desktop.ui_next.glyphs import Glyph
from polyglotic_desktop.ui_next.glyphs import paint as paint_glyph
from polyglotic_desktop.ui_next.home import COLUMN
from polyglotic_desktop.ui_next.live_strip import (
    LiveSessionBar,
    SidebarLiveStrip,
)
from polyglotic_desktop.ui_next.resize_handle import CURSORS, ResizeHandle

ROOMY = (960, 680)
"""The least it opens at, at 100 % text size (`roomy_size`), where the
screen has room: 248's, so a Settings section fits (F11). Not its minimum
(polyglotic-hq 586)."""
FLOOR = (760, 520)
"""Its minimum (`minimum_size`) up to `FLOOR_SCALE`, and the least it is
kept to on a small screen (`fit_to`) - every page still fits it without a
horizontal scrollbar: a 1920 x 1080 laptop at 150 % has 1280 x 672 for
it, too short for ROOMY with the title bar (polyglotic-hq 133: its foot
went under the taskbar)."""
MAC_FLOOR = (560, 360)
FLOOR_SCALE = 1.8
"""The largest text size (Windows' times the app's) every page fits FLOOR
at, the UI lab's `w4_pages_at_floor` checks: Windows' 150 % with the
app's Larger, 125 % with its Largest. Larger still - Windows' 200 % - the
Words tables and the caption preview are wider than the floor's page
(polyglotic-hq 354's report): the minimum grows with the text there."""
SIZE = (1000, 740)
"""Its size at first, if the screen has room (`fit_to`)."""
FRAME = 40
"""Room for Windows' title bar and borders around it (about 31 px at 100 %)."""
SIDEBAR = 200
SIDEBAR_AT_MINIMUM = 184
NARROW = 820
"""Below this window width the sidebar is at its narrower width."""
WORDS_COLUMN = 960

SIDEBAR_GLYPHS = {
    "home": Glyph.HOME,
    "words": Glyph.WORDS,
    "learning": Glyph.LEARNING,
    "history": Glyph.HISTORY,
    "account": Glyph.ACCOUNT,
    "settings": Glyph.SETTINGS,
    "help": Glyph.HELP,
}
"""Decorative marks for every named sidebar destination."""

SIDEBAR_ORDER = ("home", "words", "learning", "history", "account")
"""The sidebar's top group, top to bottom, in page keys (`learning` is named
Languages): crosswalk row 41, signed 2026-12-04 - whatever order `main`
adds the pages in (History comes last, from `new_interface`). A key not
listed goes after them, in the order it was added."""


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
    widget: QWidget, painter: QPainter, glyph: Glyph, side: int, colour: QColor
) -> None:
    top = round((widget.height() - side) / 2)
    pixmap = _sidebar_pixmap(glyph, side, colour, widget.devicePixelRatioF())
    painter.drawPixmap(style.px(12), top, pixmap)


def sidebar_icon_colour(
    theme: style.Theme,
    section: str | None,
    *,
    foot: bool = False,
    enabled: bool = True,
    checked: bool = False,
    hovered: bool = False,
) -> QColor:
    """Icon ink for a sidebar item (polyglotic-hq 964).

    Main sections take their theme hue token (soft at rest, lifted slightly on
    hover, full strength when selected). Footer actions keep a brighter neutral
    icon at rest and step up to TEXT on hover or selection.
    """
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

    def paintEvent(self, event: QPaintEvent) -> None:
        super().paintEvent(event)
        colour = sidebar_icon_colour(
            style.current(),
            self.section,
            foot=self.foot,
            enabled=self.isEnabled(),
            checked=self.isChecked(),
            hovered=self.underMouse(),
        )
        side = style.px(13 if self.foot else 15)
        painter = QPainter(self)
        _paint_sidebar_glyph(self, painter, self.glyph, side, colour)
        painter.end()


class SidebarQuitButton(QToolButton):
    """Quit keeps QAction behaviour while sharing the footer's glyph treatment."""

    def paintEvent(self, event: QPaintEvent) -> None:
        super().paintEvent(event)
        colour = sidebar_icon_colour(
            style.current(),
            None,
            foot=True,
            enabled=self.isEnabled(),
            checked=False,
            hovered=self.underMouse(),
        )
        side = style.px(13)
        painter = QPainter(self)
        _paint_sidebar_glyph(self, painter, Glyph.START, side, colour)
        painter.end()


@runtime_checkable
class InParts(Protocol):
    """A page that takes the window's stylesheet on its parts, not on
    itself: Settings shows one section in six, and a stylesheet on the page
    restyled all 481 of its widgets (polyglotic-hq 355, decision 0152)."""

    def use_sheet(self, sheet: str) -> None:
        """`sheet` on what it shows now; on any other part when it's shown."""


@runtime_checkable
class PreparedAhead(Protocol):
    """A hidden page with light work to finish after it has been styled."""

    def prepare_ahead(self) -> None:
        """Prepare the page for its first show, without showing it."""


def minimum_size() -> tuple[int, int]:
    """The window's minimum at the text size now - what its edges can make
    it - before it's kept to the screen: FLOOR, every page fitting it
    without a horizontal scrollbar, up to FLOOR_SCALE; above it FLOOR's
    width grown as the text grows past it. Never taller: every page and
    the sidebar scroll down (polyglotic-hq 524)."""
    if QApplication.platformName() == "cocoa":
        return MAC_FLOOR
    grown = max(1.0, style.text_scale() / FLOOR_SCALE)
    return round(FLOOR[0] * grown), FLOOR[1]


def roomy_size() -> tuple[int, int]:
    """The least it opens at, at the text size now (`fit_to`): ROOMY times
    the text size, a Settings section fitting it without scrolling."""
    return style.px(ROOMY[0]), style.px(ROOMY[1])


def _tr(text: str) -> str:
    return QApplication.translate("MainWindow", text)


class Centred(QWidget):
    """A page that scrolls by itself (today's), kept to a centred column of
    at most `width` px plus its own margins - at the text size now, again
    after a restyle."""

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

    def changeEvent(self, event: QEvent) -> None:
        super().changeEvent(event)
        if event.type() == QEvent.Type.StyleChange:  # perhaps another text size
            self._fit(self.page)


class EnterClicks(QObject):
    """Enter (or Return) on a button clicks it, as Space does: Qt's buttons
    take Enter only in a dialog, so on the sidebar it did nothing
    (polyglotic-hq 133)."""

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
    """The hub: Home, Words, Languages, History, Account (`SIDEBAR_ORDER`);
    Settings and Help at the sidebar's foot."""

    hidden_to_tray = Signal()
    """Closed, not quit: it was hidden and the app runs on in the tray."""
    closed_without_tray = Signal()
    """Closed where the desktop has no tray (`no_tray`): still shown - `main`
    asks the first time, then hides it or quits (polyglotic-hq 571)."""
    text_size_changed = Signal()
    """The text size changed while it ran - Windows' (`follows_text_size`)
    or the app's own (`set_app_text_size`): the window is restyled; `main`
    restyles the others."""
    live_session_wanted = Signal()
    """The sidebar live strip was clicked: open the live session."""
    live_source_wanted = Signal(str)
    """A sidebar live strip was clicked with its source key."""

    def __init__(self, quit_action: QAction) -> None:
        super().__init__()
        self.keep_in_tray = False  # closing hides it (the tray sets this)
        self.no_tray = False  # closing is `main`'s to answer (571)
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

        self.sidebar = QFrame()
        self.sidebar.setObjectName("Sidebar")
        self.sidebar.setFixedWidth(style.px(SIDEBAR))
        # its column scrolls in a window shorter than it - the floor at the
        # Largest text size (polyglotic-hq 524: the pages' buttons were
        # squashed, their words cut) - and fills a taller one, the foot at
        # the bottom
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
        self.side_column.setAutoFillBackground(
            False
        )  # after `setWidget`, which turns it on
        holder = QVBoxLayout(self.sidebar)
        holder.setContentsMargins(0, 0, 0, 0)
        holder.addWidget(self.side_scroll)
        side = QVBoxLayout(self.side_column)
        side.setContentsMargins(14, 18, 14, 14)
        side.setSpacing(2)
        brand = QHBoxLayout()
        brand.setSpacing(10)
        self.logo = QLabel()
        self.logo.setObjectName("logo")
        brand.addWidget(self.logo)
        brand.addWidget(label("Polyglotic", "Brand"))
        brand.addStretch(1)
        side.addLayout(brand)
        side.addSpacing(18)
        self._enter_clicks = EnterClicks(self)
        self._live_box = QVBoxLayout()
        self._live_box.setContentsMargins(0, 0, 0, 0)
        self._live_box.setSpacing(0)
        self.live_strip = SidebarLiveStrip()
        self.live_strip.clicked.connect(
            partial(self._live_strip_clicked, self.live_strip)
        )
        self.live_strip.installEventFilter(self._enter_clicks)
        self._live_box.addWidget(self.live_strip)
        self.live_strips: list[SidebarLiveStrip] = [self.live_strip]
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
        # faint and small (the stylesheet's #machine_made): the quietest line
        # in the sidebar, under the pages' buttons, not among them
        machine_made = label(
            _tr("Captions and translations are made by machine and can be wrong."),
            "machine_made",
            wrap=True,
        )
        side.addWidget(machine_made)
        side.addSpacing(12)
        self.quit_button = SidebarQuitButton()
        self.quit_button.setObjectName("SidebarQuitButton")
        self.quit_button.setDefaultAction(quit_action)
        self.quit_button.setProperty("kind", "ghost")
        self.quit_button.setCursor(Qt.CursorShape.PointingHandCursor)
        side.addWidget(self.quit_button)
        self.quit_button.installEventFilter(self._enter_clicks)

        content_col = QVBoxLayout()
        content_col.setContentsMargins(0, 0, 0, 0)
        content_col.setSpacing(0)
        self.live_bar = LiveSessionBar(root)
        self.live_bar.source_chosen.connect(self._live_bar_chosen)
        self.live_bar.installEventFilter(self._enter_clicks)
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
        # not a QButtonGroup: an exclusive group of buttons is radio-like in
        # Qt - once one has had the focus, Tab stops only on the checked one
        # - and the lab's keyboard check wants every page button a Tab stop
        self.nav_buttons: dict[str, QPushButton] = {}
        self.top_buttons: list[QPushButton] = []
        """The top group's buttons as shown, top to bottom (`SIDEBAR_ORDER`)."""
        self._top_keys: list[str] = []
        """Their pages' keys, in the same order."""
        self.foot_buttons: list[QPushButton] = []
        self.pages: dict[str, QWidget] = {}
        self.current = ""
        self.theme = style.current()
        self.sheet = style.stylesheet(self.theme)
        """The stylesheet its parts have, or have when next shown."""
        self.sidebar.setStyleSheet(self.sheet)
        self.live_bar.setStyleSheet(self.sheet)
        self._live_entries: tuple[tuple[str, str], ...] = ()
        self._ahead: list[str] = []
        """The pages `style_ahead` has still to look at, next first."""
        self._prepared_ahead: set[QWidget] = set()
        """Pages whose one post-start preparation turn has run."""

    # -- pages ---------------------------------------------------------------------------

    def add_history_page(self, page: QWidget, *, history_kept: bool) -> None:
        """Add History, between Languages and Account (`SIDEBAR_ORDER`), only
        while the archive release gate is on."""
        if history_kept:
            self.add_page("history", _tr("History"), page)

    def add_page(
        self,
        key: str,
        title: str,
        page: QWidget,
        place: str | None = "top",
        width: int | None = None,
    ) -> None:
        """`page` under `key`, with a sidebar button at the `place` ("top",
        "foot", or None: reached only through `go_to`). `width`: kept to a
        centred column this wide (a page that scrolls by itself)."""
        shown = Centred(page, width) if width else page
        if not self.stack.count():  # the page on show until `go_to`
            self._give(shown)  # not yet polished: nothing restyled
        # each other page gets it when `go_to` first shows it (`_styled`):
        # every page with a sheet of its own, polished when the window is
        # first shown, cost the start about 30 ms (polyglotic-hq 357)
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
        it put Quit first and the buttons (made here, after their page)
        last. Only a focusable widget can anchor a move, so Quit is the
        anchor: the buttons go after it, Quit goes to the cycle's end
        (after the pages' last control), then back after the last button
        - a move Qt would skip while the last button's next was Quit."""
        buttons: list[QAbstractButton] = [
            *self.live_strips,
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

    def _live_strip_clicked(self, strip: SidebarLiveStrip) -> None:
        self._sync_live_checked()
        self.live_source_wanted.emit(strip.source_key)
        self.live_session_wanted.emit()

    def _live_bar_chosen(self, key: str) -> None:
        self._sync_live_checked()
        self.live_source_wanted.emit(key)
        self.live_session_wanted.emit()

    def _sync_live_bar(self) -> None:
        show_bar = bool(self._live_entries) and self.current != "study"
        self.live_bar.setVisible(show_bar)

    def _ensure_live_strips(self, count: int) -> None:
        added = False
        while len(self.live_strips) < count:
            strip = SidebarLiveStrip(f"sidebar.live_strip_{len(self.live_strips)}")
            strip.clicked.connect(partial(self._live_strip_clicked, strip))
            strip.installEventFilter(self._enter_clicks)
            self._live_box.addWidget(strip)
            self.live_strips.append(strip)
            added = True
        if added:
            self._chain_sidebar()

    def _format_live_strip(self, name: str, app: str) -> str:
        clean_name = name.strip()
        clean_app = app.strip()
        if clean_name and clean_app and clean_name != clean_app:
            return _tr("Live · {name} · {app}").format(name=clean_name, app=clean_app)
        return _tr("Live · {name}").format(name=clean_name or clean_app)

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

    def set_live_session(self, name: str | None, app: str | None = None) -> None:
        """Show or hide the sidebar live strip above Home (1017 §3)."""
        clean_name = (name or "").strip()
        clean_app = (app or "").strip()
        if not clean_name and not clean_app:
            self.set_live_sessions(())
            return
        self.set_live_sessions((("", clean_name, clean_app),))

    def set_live_sessions(
        self,
        items: Sequence[tuple[str, str, str]],
        *,
        joined: bool = False,
        active_key: str | None = None,
    ) -> None:
        """Show one strip per separate live source, or one combined joined strip."""
        clean = [
            (key, name.strip(), app.strip())
            for key, name, app in items
            if name.strip() or app.strip()
        ]
        if active_key is not None:
            self._active_live_key = active_key
        if not clean:
            self._live_entries = ()
            for strip in self.live_strips:
                strip.source_key = ""
                strip.setChecked(False)
                strip.hide()
                strip.setText("")
                strip.setAccessibleName("")
                strip.setToolTip("")
            self.live_bar.set_entries(())
            self._sync_live_bar()
            return
        if joined and len(clean) > 1:
            names = [name or app for _, name, app in clean]
            text = _tr("Live · {name}").format(name=" · ".join(names))
            entries = [(clean[0][0], text)]
        else:
            entries = [
                (key, self._format_live_strip(name, app)) for key, name, app in clean
            ]
        self._live_entries = tuple(entries)
        self._ensure_live_strips(len(entries))
        for index, strip in enumerate(self.live_strips):
            if index < len(entries):
                key, text = entries[index]
                strip.source_key = key
                strip.setText(style.button_text(text))
                strip.setAccessibleName(text)
                strip.setToolTip(_tr("Return to {name}").format(name=text))
                strip.show()
            else:
                strip.source_key = ""
                strip.setChecked(False)
                strip.hide()
                strip.setText("")
                strip.setAccessibleName("")
                strip.setToolTip("")
        self.live_bar.set_entries(entries)
        self._sync_live_checked()
        self._sync_live_bar()

    def go_to(self, key: str) -> None:
        """Shows page `key` (each keeps where it was scrolled to)."""
        if key not in self.pages:
            return
        for each, button in self.nav_buttons.items():  # a click toggled it
            button.setChecked(each == key)  # (a page with no button: none)
        if key == self.current:
            self._sync_live_checked()
            self._sync_live_bar()
            return
        with spans.span("main_window.page"):
            self.current = key
            self._sync_live_checked()
            self._sync_live_bar()
            self._styled(self.pages[key])
            self.stack.setCurrentWidget(self.pages[key])

    # -- theme ---------------------------------------------------------------------------

    def set_theme(self, theme: style.Theme, logo: QPixmap | None = None) -> None:
        """The window's theme (and its logo for it): this window restyled,
        and the painted parts repainted - nothing outside it."""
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
        """The stylesheet now (theme and text size) on the parts shown: the
        sidebar, the page on show and the dialogs it has; each other page
        gets it when next shown (`go_to`)."""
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
                child.setStyleSheet(self.sheet)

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
        nothing - Words' took 20 ms more with it at 10,000 words met
        (polyglotic-hq 367). A page shown first got it then (`go_to`); one
        added later, or restyled by a theme change later, gets it as before."""
        self._ahead = list(self.pages)
        self._style_next()

    def _style_next(self) -> None:
        while self._ahead:
            page = self.pages[self._ahead.pop(0)]
            # a page in parts says itself whether it has it (`use_sheet`)
            stale = isinstance(page, InParts) or page.styleSheet() != self.sheet
            if stale and page is not self.stack.currentWidget():
                self._styled(page)
            if page is not self.stack.currentWidget():
                # Preparation gets a slot of its own after this page's restyle
                # slot.  In particular, it can never lengthen the synchronous
                # `style_ahead` call or the page's first visible switch.
                prepared = page.page if isinstance(page, Centred) else page
                if isinstance(prepared, PreparedAhead):
                    QTimer.singleShot(0, self, partial(self._prepare, page))
                else:
                    QTimer.singleShot(0, self, self._style_next)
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
        """A dialog over this window (a question, the level picker) in its
        stylesheet, as the window's parts are: given it when Qt has
        polished it, before it's sized and shown."""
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
        """Its background, in the theme's (no stylesheet on the window
        itself to paint it): behind the pages' margins."""
        QPainter(self).fillRect(event.rect(), QColor(self.theme["BG"]))

    # -- text size -----------------------------------------------------------------------

    def event(self, event: QEvent) -> bool:
        if self.follows_text_size and event.type() in (
            QEvent.Type.ApplicationFontChange,  # the system font changed
            QEvent.Type.ThemeChange,  # Windows' settings changed
        ):
            self.follow_text_size()
        return super().event(event)

    def follow_text_size(self) -> None:
        """Windows' text size, as Qt reads it now: if it changed, the
        window restyled at it, and `text_size_changed`."""
        scale = style.text_scale_of(QApplication.font())
        if scale == style.windows_text_scale():
            return
        with spans.span("main_window.text_size"):
            style.use_text_scale(scale)
            self.restyle()
        self.text_size_changed.emit()

    def set_app_text_size(self, size: str) -> None:
        """The app's own text size (Settings > App: a `style.APP_TEXT_SIZES`
        key): if it changed, the window restyled at it, and
        `text_size_changed` - at once, as for Windows'."""
        before = style.text_scale()
        style.use_app_text_size(size)
        if style.text_scale() == before:
            return
        with spans.span("main_window.text_size"):
            self.restyle()
        self.text_size_changed.emit()

    def restyle(self) -> None:
        """The window at the text size now: its stylesheet (its pages follow
        it: Home's column, Words' rows - each as it's next shown), its
        sidebar and minimum."""
        self._restyle_shown()
        screen = self.screen()
        if screen is not None:
            self._keep_minimum_to(screen.availableGeometry())
        self._fit_sidebar(self.width())

    # -- the window ----------------------------------------------------------------------

    def fit_to(self, area: QRect, kept: tuple[int, int] | None = None) -> None:
        """Its first size and place: `kept` - the size the learner left it
        at (polyglotic-hq 586) - or else `SIZE` (`roomy_size` at a large
        text size), or less on a small screen - never under its minimum
        kept to the screen (`FLOOR` at least) - in the middle of `area` (a
        screen's work area, the taskbar left out). At 150 %, a 1920 x 1080
        laptop has 1280 x 672 for it, and 1,000 x 740 put its foot - Help,
        Quit - under the taskbar (polyglotic-hq 133)."""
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
        """The minimum at the text size now, kept to `area` (a screen's
        work area) and never under `FLOOR`: at a large text size on a
        small screen the pages scroll down - and may scroll sideways."""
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

    def _fit_sidebar(self, width: int) -> None:
        """The sidebar's width for a window `width` wide: SIDEBAR, at the
        text size; narrower than NARROW, SIDEBAR_AT_MINIMUM. And on a small
        screen - narrower than the usual first size (`SIZE`) - at a large
        text size only as wide as its words need, at least 184, so the page
        keeps the room to fit without scrolling sideways (polyglotic-hq
        354: at the Largest text size it took 267 of the 760 px floor).
        Wider, the page's column keeps its lines to a readable length."""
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
            needs = max(SIDEBAR_AT_MINIMUM, self.sidebar_needs())
            narrow = min(narrow, needs)
        self.sidebar.setFixedWidth(narrow)

    def sidebar_needs(self) -> int:
        """How wide the sidebar's words need it: its column's, and a scroll
        bar's beside them in a window shorter than the column."""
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
        elif self.no_tray:  # nowhere to run on in: `main` says (571)
            event.ignore()
            self.closed_without_tray.emit()
        else:
            event.accept()


__all__ = ["COLUMN", "WORDS_COLUMN", "MainWindow", "minimum_size"]
