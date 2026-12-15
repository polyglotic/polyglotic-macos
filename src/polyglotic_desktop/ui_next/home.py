"""Home, in the new main window (polyglotic-hq project 109's structure,
sections 5 and 7; wireframes 3 and 6).

Top to bottom, with supporting panels paired where there is room:
1. **The state line** (today's hero card): the banner - the notice the
   caption windows show on their notice line, in the same words (a server
   notice, a busy time, today's free minutes used; 087 section 5.5), or
   the learner's dictionary being out, with how to fix it, or their
   learning data set aside at the start (polyglotic-hq 206) - then
   the dot and the state, its details, this month's minutes, and Pause
   captions / Resume, or Sign in while signed out; "Listening moved to
   another device" with Listen here; the "ran into an error last time"
   offer; until the learner sets their level or says Not now, one
   quiet line asking for it - the first run doesn't (polyglotic-hq 293);
   and, once an update has downloaded, a quiet card saying so - "Version X
   is ready", what's new in two lines, Restart now and Later
   (`show_update`; polyglotic-hq 299) - on a metered connection, "Version
   X is available", its size and Download anyway instead (345): never a
   window over what the learner is doing. What's new after an update is in
   Help (Home's card went with the flattened Settings, decision 0306).
2. **Caption** - the app picker (`PickerCard`): a row per captioned app
   (at most 3) with its colour and name (click either to change it), what
   it's doing, its window's language (or Original only), the my-speech
   mark, Captions, Transcript and x; once an app is added, "Also caption
   everything else the PC plays" (a row of its own when on; off, saying
   why, with 2 or 3 apps - DECISIONS.md #59); the apps with sound that
   could be added - greyed at 3 of 3, or beside everything else, with the
   reason; Everything the PC plays instead; and the "My speech" line.
   The active rows and connection status share the main card. Available apps
   and own speech sit below it, followed by **Sound** (`sound_card`,
   polyglotic-hq 372) for speakers, microphone and level.
3. **Caption windows**: Lock all, Hide all, Join windows / Separate
   windows (with 2 apps or more), Reset positions.
4. The feedback line.

The Languages and Timing panels moved to Settings > Captions (248's
section 2.1; 261): Timing keeps its one-line shortcut on each caption
window. What it shows comes from its views (`views.home`); what the
learner does goes back to them. Apps' names stay on this PC.
"""

import time
from collections.abc import Callable, Sequence
from dataclasses import replace
from datetime import UTC, datetime

from PySide6.QtCore import (
    QDate,
    QDateTime,
    QEvent,
    QLocale,
    QObject,
    QPoint,
    QRectF,
    QSize,
    Qt,
    QTimer,
    QTimeZone,
    Signal,
)
from PySide6.QtGui import (
    QAccessible,
    QAccessibleAnnouncementEvent,
    QAction,
    QColor,
    QCursor,
    QGuiApplication,
    QHideEvent,
    QKeyEvent,
    QKeySequence,
    QMouseEvent,
    QPainter,
    QPaintEvent,
    QResizeEvent,
    QShowEvent,
)
from PySide6.QtWidgets import (
    QApplication,
    QBoxLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLayout,
    QLineEdit,
    QMenu,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QStyle,
    QToolButton,
    QVBoxLayout,
    QWidget,
    QWidgetAction,
)

from polyglotic_desktop.core.listening.hidden import Sight
from polyglotic_desktop.core.listening.hotkeys import OWN_MODIFIERS
from polyglotic_desktop.core.listening.maintenance import Maintenance
from polyglotic_desktop.core.listening.unreachable import Unreachable
from polyglotic_desktop.core.shared.papers import STATUS_PAGE
from polyglotic_desktop.perf import spans
from polyglotic_desktop.ports.dictionary import DictionaryProblem
from polyglotic_desktop.ports.history import SessionHeader
from polyglotic_desktop.ports.learning import SetAsideLearningData
from polyglotic_desktop.ui_next import maintenance, style, wheel
from polyglotic_desktop.ui_next.alpha_notice import AlphaNotice
from polyglotic_desktop.ui_next.controls import (
    Card,
    Flow,
    GlyphButton,
    StatusDot,
    SwitchRow,
    WrapButton,
    label,
    page_button,
    swatch,
)
from polyglotic_desktop.ui_next.glyphs import Glyph, icon, paint
from polyglotic_desktop.ui_next.heard_card import duration as format_duration
from polyglotic_desktop.ui_next.languages import (
    in_sentence,
    language_name,
    name_list,
    not_offered_note,
    shown_name,
    target_languages,
)
from polyglotic_desktop.ui_next.lookup_card import dictionary_out
from polyglotic_desktop.ui_next.os_words import (
    hotkeys_here,
    on_linux,
    pc_mac_or_linux,
    pc_or_mac,
    platform,
)
from polyglotic_desktop.ui_next.pack_row import megabytes
from polyglotic_desktop.ui_next.plan import get_plus_text
from polyglotic_desktop.ui_next.sound_card import SoundCard
from polyglotic_desktop.ui_next.views.caption_window import (
    ORIGINAL_ONLY,
    Notice,
    minutes_used_up,
)
from polyglotic_desktop.ui_next.views.home import (
    LIVE_CONTEXT_TICK_MS,
    Action,
    AddableApp,
    AppRow,
    AppStatus,
    Detail,
    HomeState,
    JustEndedSession,
    ListeningState,
    LiveSessionStats,
    Picker,
    PickerView,
    Sample,
    Title,
    recent_session_rows,
    session_duration_minutes,
    state_line,
    unreachable_line,
)
from polyglotic_desktop.ui_next.views.sound import SoundView

COLUMN = 720
"""The content column's width at most (109's 10.5)."""
MARGIN = 24
"""Around a page's column."""
PANEL_GAP = 12
"""Gap in logical px between the Home panels, matching design 1032."""
HOME_PAIR_WIDTH = 610
"""Min logical px for two Home panels, scaled with the app's text size."""
REFRESH_MS = 3000
"""The apps with sound are looked for again this often while Home shows
(off the interface thread)."""
NOTICE_ON_HOME_MS = 120_000
"""A brief notice (a server's, a busy time) stays on Home this long (today's)."""
TICK_MS = 1000
"""While reconnecting, the seconds to the next try count down this often."""
MAINTENANCE_CHECK_MS = 30_000
"""While a planned maintenance window is held, its line is looked at again
this often: it comes a day ahead, changes at the start, and goes at the end."""
MAX_LABEL = 40
"""Characters in an app's label (today's `MAX_SOURCE_NAME`)."""
NAME_LEAST = 96
"""An app's name on its row is never narrower (at 100 % text size): its
buttons go under it first (polyglotic-hq 354)."""


def _tr(text: str) -> str:
    return QApplication.translate("Home", text)


def not_writable_notice() -> str:
    """Home's and Settings > Updates' notice when an AppImage sits in a folder
    the learner can't change: one string, so both say the same (polyglotic-hq 640)."""
    return _tr(
        "Polyglotic can't update itself in this folder. Move it to your "
        "Applications folder (~/Applications) and start it from there."
    )


def open_folder_label() -> str:
    """Button beside the not-writable notice on Home and in Settings > Updates."""
    return _tr("Open folder")


def update_ready_linux() -> str:
    """Home's and Settings > Updates' "update ready" line on Linux, where an
    AppImage update applies when the app quits (polyglotic-hq 640)."""
    return _tr(
        "Version {version} is ready. Quit and start Polyglotic again to finish updating."
    )


def quit_now_label() -> str:
    """Button beside the update-ready line on Linux (polyglotic-hq 640)."""
    return _tr("Quit now")


def learning_set_aside_notice(aside: SetAsideLearningData) -> str:
    """Home's words for learning data set aside at the start
    (polyglotic-hq 206): what happened, the file's name - for a report -
    and that the words come back."""
    return pc_or_mac(
        _tr(
            "Your learning data on this PC was damaged, so it's been set aside as"
            " {name}. Your saved words are coming back from your account."
        ),
        _tr(
            "Your learning data on this Mac was damaged, so it's been set aside as "
            "{name}. Your saved words are coming back from your account."
        ),
    ).format(name=aside.path.name)


def learning_unsaved_notice() -> str:
    """Home's words for learning data found damaged since the start
    (polyglotic-hq 206): nothing more is kept until a restart, which brings
    the words back."""
    return pc_or_mac(
        _tr(
            "Your learning data on this PC was damaged, so changes aren't kept on"
            " this PC until you restart Polyglotic. Your saved words then come back"
            " from your account."
        ),
        _tr(
            "Your learning data on this Mac was damaged, so changes aren't kept on "
            "this Mac until you restart Polyglotic. Your saved words then come back "
            "from your account."
        ),
    )


KEYS_THAT_CLICK = frozenset(
    {Qt.Key.Key_Space, Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Select}
)
"""Keys that press a focused button."""


class OneClick(QObject):
    """The picker's + (or its x): the second click of a double-click is let
    go - one within the double-click time and distance of the last. Adding
    or stopping an app moves the rows, and a double-click's second click
    landed on the next app's - two captioned, or two stopped (polyglotic-hq
    133). A quick click somewhere else is the learner's next choice, and
    counts (141: a second app's + clicked half a second after the first did
    nothing). A press by the keyboard always counts: a keyboard has no
    double-click, and the mouse hasn't moved between two presses (158) -
    for the buttons it `watch`es."""

    def __init__(
        self,
        clock: Callable[[], float] = time.monotonic,
        where: Callable[[], QPoint] = QCursor.pos,
    ) -> None:
        super().__init__()
        self.clock = clock
        self.where = where
        self._last: tuple[float, QPoint] | None = None
        self._by_keyboard = False

    def watch(self, button: QWidget) -> None:
        """`button`'s presses by the keyboard are told from the mouse's."""
        button.installEventFilter(self)

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if isinstance(event, QKeyEvent) and event.key() in KEYS_THAT_CLICK:
            self._by_keyboard = True
        elif event.type() in (
            QEvent.Type.MouseButtonPress,
            QEvent.Type.MouseButtonDblClick,
        ):
            self._by_keyboard = False
        return False

    def __call__(self, then: Callable[[], None]) -> None:
        by_keyboard, self._by_keyboard = self._by_keyboard, False
        if by_keyboard:
            self._last = None  # nor is a click after it a double-click's second
            then()
            return
        now, at = self.clock(), self.where()
        hints = QGuiApplication.styleHints()
        if self._last is not None:
            then_, there = self._last
            soon = now - then_ < hints.mouseDoubleClickInterval() / 1000
            near = (at - there).manhattanLength() <= hints.mouseDoubleClickDistance()
            if soon and near:
                return
        self._last = (now, at)
        then()


class Page(QScrollArea):
    """A page of the main window: a scrolling column of cards, at most
    `width` px wide and centred - the extra width is margin, not stretched
    cards. `content` is the column's layout."""

    def __init__(self, title: str, width: int = COLUMN) -> None:
        super().__init__()
        self.setObjectName("Page")
        self.setWidgetResizable(True)
        self.setFrameShape(QFrame.Shape.NoFrame)
        inner = QWidget()
        inner.setObjectName("Page")
        row = QHBoxLayout(inner)
        row.setContentsMargins(MARGIN, MARGIN, MARGIN, MARGIN)
        self._row = row
        row.addStretch(1)
        column = QWidget()
        column.setMaximumWidth(style.px(width))  # grows with the text size
        self._column, self._width = column, width
        # Translated controls wrap inside the viewport instead of making the
        # page's scroll area wider than the window at its supported floor.
        column.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        row.addWidget(column, 1000)
        row.addStretch(1)
        self.content = QVBoxLayout(column)
        self.content.setContentsMargins(0, 0, 0, 0)
        self.content.setSpacing(32)
        self.content.addWidget(label(title, "PageTitle"))
        self.setWidget(inner)
        # the wheel scrolls the page, never a list or slider it passes over
        # (polyglotic-hq 304, decision 0092)
        wheel.guard(self)
        self.verticalScrollBar().rangeChanged.connect(self._keep_gutter)
        self._keep_gutter()

    def _keep_gutter(self) -> None:
        """The scroll bar's room kept at the right while there's no bar: a
        page short enough to need none had its column 5 px further right
        than a long one's, so the title and Settings' sections stepped
        sideways under the mouse from one section to the next (polyglotic-hq
        376; 109's "nothing moves")."""
        bar = self.verticalScrollBar()
        spare = 0 if bar.maximum() > bar.minimum() else bar.sizeHint().width()
        margins = self._row.contentsMargins()
        if margins.right() != MARGIN + spare:
            margins.setRight(MARGIN + spare)
            self._row.setContentsMargins(margins)

    def changeEvent(self, event: QEvent) -> None:
        super().changeEvent(event)
        if event.type() == QEvent.Type.StyleChange:  # perhaps another text size
            self.fit_column()
            self._keep_gutter()

    def fit_column(self) -> None:
        """The column's width at the text size now."""
        self._column.setMaximumWidth(style.px(self._width))


def _button(text: str, kind: str | None = None, tip: str = "") -> QPushButton:
    button = QPushButton(text)
    button.setCursor(Qt.CursorShape.PointingHandCursor)
    if kind:
        button.setProperty("kind", kind)
    if tip:
        button.setToolTip(tip)
    return button


def _wrap_button(text: str, kind: str | None = None, tip: str = "") -> WrapButton:
    """A standard Home button whose translated label may take two lines."""
    button = WrapButton(text)
    button.setCursor(Qt.CursorShape.PointingHandCursor)
    if kind:
        button.setProperty("kind", kind)
    if tip:
        button.setToolTip(tip)
    return button


def hotkey_works(action: QAction) -> bool:
    """`action`'s hotkey (Ctrl+Alt+ a letter) works on this PC: one another
    app has, or that was never registered, is cleared from it
    (`DesktopApp.hotkeys_not_working`, polyglotic-hq 398) - and then
    nothing on Home or Help names it (400)."""
    return not action.shortcut().isEmpty()


def own_hotkey(action: QAction, letter: str) -> bool:
    """`action`'s hotkey works and is still the app's own Ctrl+Alt+`letter`
    (the platform's: ⌃⌘ on a Mac): the words that name it say that one, so a key the
    learner chose instead leaves them unsaid (polyglotic-hq 567)."""
    qt = {"ctrl": "Ctrl", "alt": "Alt", "shift": "Shift", "win": "Meta"}
    held = [qt[m.value] for m in OWN_MODIFIERS[platform()]]
    own = QKeySequence("+".join([*held, letter]))  # Qt reads them in any order
    return hotkey_works(action) and action.shortcut() == own


def _bound(text: str, action: QAction) -> QPushButton:
    """A checkable button showing a checkable action - either changes it."""
    button = _button(text)
    button.setCheckable(True)
    button.setChecked(action.isChecked())
    button.toggled.connect(action.setChecked)
    action.toggled.connect(button.setChecked)
    return button


# -- the state line --------------------------------------------------------------------


class StateCard(Card):
    """Home's first card: the banner, what's happening, and Pause captions /
    Resume - or Sign in; and Server status while the server can't be
    reached and the problem may be ours."""

    def __init__(
        self,
        pause: QAction,
        clock: Callable[[], float] = time.monotonic,
        wall_clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        """`clock`: what the countdown to the next try reads (the
        connection's `retry_at` is on it); `wall_clock`: this PC's time, a
        planned maintenance window is placed against (319)."""
        super().__init__()
        self.setObjectName("Card")
        self._clock = clock
        self._wall_clock = wall_clock
        self._state = HomeState()
        self.notice = label("", "Banner", wrap=True)
        """The banner: captions failing on the server, else the newest
        brief notice for a while, else today's free minutes used, else an
        unstable connection - in the caption windows' words - else the
        learner's dictionary being out, else their learning data set aside
        (`_show_banner`)."""
        self.notice.hide()
        self.add(self.notice)
        self.capture_problem = label("", "Banner", wrap=True)
        self.capture_settings = page_button(
            QApplication.translate("Settings", "Open System Settings"),
            "x-apple.systempreferences:com.apple.preference.security?Privacy_ScreenCapture",
            "home.system_audio_settings",
        )
        self.capture_settings.setToolTip(
            QApplication.translate("Settings", "Open System Settings")
        )
        self.add(self.capture_problem)
        self.add(self.capture_settings)
        self.capture_problem.hide()
        self.capture_settings.hide()
        self._brief: str | None = None
        self._minutes_used = False
        self._failing = False
        self._unstable = False
        self._clock_off: str | None = None
        """This PC's clock looks wrong (313): on the banner, captions working."""
        self._email_sign_in = True
        self._transcripts_kept = True
        self._pause_key = True
        """Ctrl+Alt+P works here (`show_pause_key`)."""
        self._dictionary: str | None = None
        self._learning: str | None = None
        self._maintenance: Maintenance | None = None
        self._maintenance_check = QTimer(self, interval=MAINTENANCE_CHECK_MS)
        self._maintenance_check.timeout.connect(self._show_banner)
        # its button under its words where they don't fit beside (354)
        row = Flow(spacing=14)
        self.dot = StatusDot(size=14)
        row.addWidget(self.dot)
        words = QVBoxLayout()
        words.setSpacing(2)
        self.title_label = label("", "StateTitle", wrap=True)  # never wider (354)
        self.title_label.setObjectName("StateTitle")
        self.detail = label("", "Dim", wrap=True)
        self.minutes = label("", "Faint", wrap=True)
        self.minutes.hide()
        self.plan = label("", "Faint", wrap=True)
        """The account's plan in one line (`views.plan`; polyglotic-hq 185)."""
        self.plan.setObjectName("home.plan")
        self.plan.hide()
        self._plus_ended = False  # the title says it: the plan line would repeat it
        for each in (self.title_label, self.detail, self.minutes, self.plan):
            words.addWidget(each)
        self.status_page = page_button(
            server_status_text(), STATUS_PAGE, "home.status_page"
        )
        """While the server can't be reached and the problem may be ours:
        the site's status page (polyglotic-hq 540, 563)."""
        self.status_page.setProperty("kind", "ghost")
        self.status_page.hide()
        row.add_layout(words, 1)
        self.pause = QToolButton()
        self.pause.setDefaultAction(pause)
        self.pause.setProperty("kind", "primary")
        self.pause.setCursor(Qt.CursorShape.PointingHandCursor)
        self.pause.setMinimumWidth(style.px(110))
        self.pause.hide()
        row.addWidget(self.pause)
        self.sign_in = _button(_tr("Sign in"), "primary")
        self.sign_in.setObjectName("home.sign_in")
        self.sign_in.setMinimumWidth(style.px(110))
        self.sign_in.hide()
        row.addWidget(self.sign_in)
        self.get_plus = _button(get_plus_text(), "primary")
        """Plus ended: the site's Plus page (Account's "Get Plus" - one address)."""
        self.get_plus.setObjectName("home.get_plus")
        self.get_plus.setMinimumWidth(style.px(110))
        self.get_plus.hide()
        row.addWidget(self.get_plus)
        self.upgrade = _button(_tr("Upgrade"), "primary")
        self.upgrade.setObjectName("home.upgrade")
        self.upgrade.hide()
        row.addWidget(self.upgrade)
        self.review_consent = _button(_tr("Review consent"), "primary")
        self.review_consent.hide()
        row.addWidget(self.review_consent)
        # after the state's own button: where they don't fit, it goes under
        row.addWidget(self.status_page)
        self.add(row)
        self._notice_timer = QTimer(self, singleShot=True, interval=NOTICE_ON_HOME_MS)
        self._notice_timer.timeout.connect(lambda: self.set_notice(None))
        self._tick = QTimer(self, interval=TICK_MS)
        """While reconnecting: the seconds to the next try, counting down."""
        self._tick.timeout.connect(self.tick)

    def show_state(self, state: HomeState) -> None:
        said = self._state.unreachable
        self._state = state
        self.tick()
        if state.unreachable != said:  # the unstable connection's notice
            self._show_banner()

    def show_pause_key(self, works: bool) -> None:
        """Ctrl+Alt+P works here: the paused line names it; else it says
        to resume here or from the tray (polyglotic-hq 400)."""
        if works != self._pause_key:
            self._pause_key = works
            self.tick()

    def use_email_sign_in(self, available: bool) -> None:
        self._email_sign_in = available
        self.tick()

    def set_transcripts_kept(self, kept: bool) -> None:
        """Say whether the current session will remain in History."""
        self._transcripts_kept = kept
        self.tick()

    def tick(self) -> None:
        """The line as it is now - the countdown a second on."""
        line = state_line(replace(self._state, failing=self._failing), self._clock())
        self.dot.set_token(line.tone.value)
        self.dot.set_pulsing(line.pulse)
        if line.title is Title.MAINTENANCE:  # until when (319)
            title = maintenance.state_title(self._maintenance, self._wall_clock())
        else:
            title = _TITLES[line.title]()
        self.title_label.setText(title)
        self.detail.setText(
            " · ".join(
                _detail(
                    d,
                    self._transcripts_kept if d is Detail.WORDS_STAY else arg,
                    self._pause_key,
                    email_sign_in=self._email_sign_in,
                )
                for d, arg in line.details
            )
        )
        self.sign_in.setVisible(line.action is Action.SIGN_IN)
        self.get_plus.setVisible(line.action is Action.GET_PLUS)
        self.upgrade.setVisible(line.action is Action.UPGRADE)
        self.review_consent.setVisible(line.action is Action.REVIEW_CONSENT)
        self.status_page.setVisible(line.status_page)
        self.pause.setVisible(line.action is Action.PAUSE)
        self._plus_ended = line.title is Title.PLUS_ENDED
        self.plan.setVisible(bool(self.plan.text()) and not self._plus_ended)
        counting = any(detail is Detail.RETRY_IN for detail, _ in line.details)
        if counting and not self._tick.isActive():
            self._tick.start()
        elif not counting:
            self._tick.stop()

    def show_capture_problem(self, text: str) -> None:
        """Keep the recovery action visible while the selected source is unavailable."""
        self.capture_problem.setText(text)
        self.capture_problem.setVisible(bool(text))
        self.capture_settings.setVisible(bool(text))

    def set_notice(self, text: str | None) -> None:
        """A brief notice on the banner for a while (None: gone)."""
        self._brief = text or None
        if text:
            self._notice_timer.start()
        self._show_banner()

    def _show_banner(self) -> None:
        """Captions failing first - it's what is happening now, and a brief
        notice lasts two minutes here: the server's warm-up said "starting"
        while every window said failing (184's QA, 176) - then a brief
        notice, then today's minutes used, then an unstable connection, then
        this PC's clock looking wrong (313: captions work - set it), then
        the learner's dictionary being out: it's for lookups only, and it
        stays until it's repaired (polyglotic-hq 199) - then the learning
        data set aside at the start: nothing to do, so last; it stays while
        the app runs (polyglotic-hq 206). The unstable connection isn't said
        while the state line says why the server can't be reached: "Connection
        unstable" beside "the problem is ours" left it unclear whose it was
        (polyglotic-hq 251) - the caption windows don't say it beside a state
        either. A planned maintenance window comes after the unstable
        connection: a day ahead, and during it while the state line doesn't
        say it (polyglotic-hq 319)."""
        text = self._brief
        if self._failing:
            from polyglotic_desktop.ui_next.caption_window import notice_text

            text = notice_text(Notice.FAILING, None)
        if text is None and self._minutes_used:
            from polyglotic_desktop.ui_next.caption_window import notice_text

            text = notice_text(Notice.MINUTES_USED, None)
        if text is None and self._unstable and self._state.unreachable is None:
            from polyglotic_desktop.ui_next.caption_window import notice_text

            text = notice_text(Notice.UNSTABLE, None)
        if text is None and self._state.unreachable is not Unreachable.MAINTENANCE:
            text = maintenance.banner(self._maintenance, self._wall_clock())
        if text is None:
            text = self._clock_off
        if text is None:
            text = self._dictionary
        if text is None:
            text = self._learning
        self.notice.setText(text or "")
        self.notice.setVisible(text is not None)

    def set_maintenance(self, window: Maintenance | None) -> None:
        """The planned maintenance window the app holds (None: none): a
        quiet line on the banner from a day before, and until when while
        it's on - unless the state line says it (polyglotic-hq 319)."""
        self._maintenance = window
        if window is None:
            self._maintenance_check.stop()
        elif not self._maintenance_check.isActive():
            self._maintenance_check.start()
        self._show_banner()
        self.tick()

    def set_failing(self, failing: bool) -> None:
        """Captions failing on the server: on the banner until a caption
        arrives again, in the caption windows' words."""
        self._failing = failing
        self._show_banner()
        self.tick()  # the state's colour with it

    def set_unstable(self, unstable: bool) -> None:
        """The connection keeps dropping: on the banner until it has held
        again, in the caption windows' words."""
        self._unstable = unstable
        self._show_banner()

    def set_plan(self, text: str | None) -> None:
        """The plan line (`ui_next.plan.plan_text`); None: none heard."""
        self.plan.setText(text or "")
        self.plan.setVisible(bool(text) and not self._plus_ended)

    def set_minutes(self, used: float, left: float | None) -> None:
        if left is None:
            text = _tr("Minutes captioned this month: {used}").format(used=int(used))
        else:
            text = _tr("Minutes this month: {used} of {total}").format(
                used=int(used), total=int(used + left)
            )
        self.minutes.setText(text)
        self.minutes.show()
        used_up = minutes_used_up(left)
        if used_up != self._minutes_used:
            self._minutes_used = used_up
            self._show_banner()

    def set_dictionary_out(
        self, problem: DictionaryProblem | None, chinese: bool
    ) -> None:
        """The learner's dictionary is out (None: it isn't): what's wrong
        and how to fix it, in the lookup card's words, on the banner until
        it's repaired (polyglotic-hq 199)."""
        if problem is None:
            self._dictionary = None
        else:
            what, fix = dictionary_out(problem, chinese)
            #: a problem, then how to fix it: two sentences of their own
            self._dictionary = _tr("{problem}. {fix}").format(problem=what, fix=fix)
        self._show_banner()

    def set_clock_looks_wrong(self, wrong: bool) -> None:
        """A session opened with its certificate let through on this PC's
        clock (connection.tls; 313): on the banner while it stays so, with
        what the clock said then - captions work, nothing stops."""
        self._clock_off = clock_looks_wrong_notice() if wrong else None
        self._show_banner()

    def set_learning_set_aside(
        self, aside: SetAsideLearningData | None, unsaved: bool = False
    ) -> None:
        """The learner's learning data was set aside at the start (None: it
        wasn't), or `unsaved` - found damaged since, so nothing is kept until
        a restart: on the banner, last, while the app runs (polyglotic-hq
        206)."""
        if unsaved:
            self._learning = learning_unsaved_notice()
        else:
            self._learning = learning_set_aside_notice(aside) if aside else None
        self._show_banner()


_TITLES: dict[Title, Callable[[], str]] = {
    Title.PAUSED: lambda: _tr("Paused"),
    Title.PICK: lambda: _tr("Pick what to caption"),
    Title.NOT_CONNECTED: lambda: _tr("Not connected"),
    Title.CONNECTING: lambda: _tr("Connecting"),
    Title.LISTENING: lambda: _tr("Listening"),
    Title.RECONNECTING: lambda: _tr("Reconnecting"),
    # full, not the learner's connection (208): "trying again in 24 s" after it
    Title.SERVER_BUSY: lambda: _tr("Polyglotic is busy - trying again soon"),
    Title.NOT_SIGNED_IN: lambda: _tr("Not signed in"),
    Title.UPDATE_NEEDED: lambda: _tr("Update needed"),
    Title.MOVED: lambda: _tr("Listening moved"),
    Title.PLUS_ENDED: lambda: _tr("Plus has ended"),
    Title.ALLOWANCE_EXHAUSTED: lambda: _tr("You’ve used your listening allowance"),
    Title.CROSS_BORDER_CONSENT_REQUIRED: lambda: _tr(
        "Consent is needed to start listening"
    ),
    Title.STOPPED: lambda: _tr("Stopped"),
    # waiting to try again: why the server can't be reached (251)
    Title.CANT_REACH: lambda: _tr("Can't connect to Polyglotic"),
    Title.SERVER_RESTARTING: lambda: _tr("Polyglotic's server is restarting"),
    Title.SERVER_PROBLEM: lambda: _tr("Polyglotic's server reported an error"),
    Title.BLOCKED: lambda: _tr("This network is blocking Polyglotic"),
    Title.NOT_SECURE: lambda: _tr("Can't connect securely"),
    Title.CLOCK: lambda: pc_or_mac(
        _tr("Check this PC's date and time"), _tr("Check this Mac's date and time")
    ),
    Title.TOO_MANY_SESSIONS: lambda: pc_or_mac(
        _tr("Polyglotic is open on too many of your PCs"),
        _tr("Polyglotic is open on too many of your computers"),
    ),
    Title.TOO_MANY_TRIES: lambda: _tr("Too many sign-in tries"),
    # with the window held, "until 15:30" (`ui_next.maintenance.state_title`)
    Title.MAINTENANCE: lambda: maintenance.state_title(None, datetime.now(UTC)),
}


def server_status_text() -> str:
    """The site's status page, as Home and Help name it: one string."""
    return _tr("Server status")


def unreachable_words(why: Unreachable) -> tuple[str, str]:
    """What's wrong and what to do when the server can't be reached, in
    Home's words, as Help's check says them: the title, and the detail as
    a sentence (polyglotic-hq 251)."""
    title, detail = unreachable_line(why)
    text = _UNREACHABLE_DETAILS[detail]()
    #: Home's line on why the server can't be reached, as a sentence in Help
    return _TITLES[title](), _tr("{line}.").format(line=text[:1].upper() + text[1:])


def this_pcs_date() -> str:
    """The date this PC's clock says, as its regional format writes it."""
    return QLocale().toString(QDate.currentDate(), QLocale.FormatType.LongFormat)


def clock_looks_wrong_notice() -> str:
    """Home's banner while the connection was let through with this PC's
    time outside its certificate's dates (connection.tls, decision 0104;
    polyglotic-hq 313): captions work; what the clock says, and where to
    set it."""
    now = QDateTime.currentDateTime()
    return pc_mac_or_linux(
        #: {date}, {time}: what this PC's clock says, in its regional format
        _tr(
            "This PC's date or time looks wrong: it says {date}, {time}. Captions "
            "work; to set it, turn on Set time automatically in Windows' Settings, "
            "Time & language, Date & time, then choose Sync now."
        ),
        #: {date}, {time}: what this Mac's clock says, in its regional format
        _tr(
            "This Mac's date or time looks wrong: it says {date}, {time}. Captions "
            "work; to set it, turn on Set time and date automatically in System "
            "Settings, General, Date & Time."
        ),
        #: {date}, {time}: what this PC's clock says, in its regional format.
        #: Linux: GNOME's, KDE's and Xfce's settings each have a Date & Time page
        _tr(
            "This PC's date or time looks wrong: it says {date}, {time}. Captions "
            "work; to set it, turn on automatic date and time in your desktop's "
            "settings, under Date & Time."
        ),
    ).format(
        date=QLocale().toString(now.date(), QLocale.FormatType.LongFormat),
        time=QLocale().toString(now.time(), QLocale.FormatType.ShortFormat),
    )


def sign_in_needed(email: bool = True) -> str:
    """What signing in needs - Home's line after "Not signed in", and
    Account's: one string, so the two say the same (polyglotic-hq 228)."""
    return (
        _tr("sign in with your email to listen")
        if email
        else _tr("you need a code from us: an invite, or the one in your Plus email")
    )


def _detail(
    detail: Detail, arg: object, pause_key: bool = True, *, email_sign_in: bool = True
) -> str:
    """`pause_key`: Ctrl+Alt+P works here, so the paused line names it."""
    if detail is Detail.RESUME:
        if not pause_key:
            return pc_mac_or_linux(
                _tr("resume here or from the tray"),
                _tr("resume here or from the menu bar"),
                _tr("resume here"),  # Linux: GNOME has no tray of its own (571)
            )
        return hotkeys_here(
            pc_mac_or_linux(
                _tr("resume with Ctrl+Alt+P, or from the tray"),
                _tr("resume with Ctrl+Alt+P, or from the menu bar"),
                _tr("resume with Ctrl+Alt+P, or here"),
            )
        )
    if detail is Detail.WINDOWS_PAUSED:  # after "Paused": why, and what to do
        return _trn(
            "every caption window hidden over %n minute(s) - show them to carry on",
            int(arg),  # type: ignore[call-overload]
        )
    if detail is Detail.SIGN_IN:
        return sign_in_needed(email_sign_in)
    if detail is Detail.NOTHING_CHOSEN:
        # the Caption card under it says how (once: 109's rule 3)
        return _tr("nothing is captioned yet")
    if detail is Detail.HELP_CHECKS:
        return _tr("Help can check what's wrong")
    if detail is Detail.START_AGAIN:  # Help's check says the same (228)
        return pc_mac_or_linux(
            _tr(
                "quit from the tray and start Polyglotic again - if it keeps "
                "stopping, Help can check what's wrong"
            ),
            _tr(
                "quit from the menu bar and start Polyglotic again - if it keeps "
                "stopping, Help can check what's wrong"
            ),
            _tr(
                "quit Polyglotic and start it again - if it keeps stopping, Help can "
                "check what's wrong"
            ),
        )
    if detail is Detail.RETRY_IN:
        # the caption windows' words: "Reconnecting - trying again in 8 s"
        return _tr("trying again in {seconds} s").format(seconds=arg)
    if detail is Detail.CAPTIONS_IN:
        names = [shown_name(str(code)) for code in arg]  # type: ignore[attr-defined]
        return in_sentence(_tr("captions in {languages}"), languages=names)
    if detail is Detail.ORIGINAL_ONLY:
        return _tr("captions without translation")
    if detail in _UPDATE_DETAILS:
        return _UPDATE_DETAILS[detail]()
    if detail in _UNREACHABLE_DETAILS:
        return _UNREACHABLE_DETAILS[detail]()
    if detail is Detail.WORDS_STAY:  # a transcript is this session's only (235)
        if bool(arg):
            return _tr(
                "captions have stopped. Your words, lookups and transcripts stay - "
                "get Plus to listen again"
            )
        return _tr(
            "captions have stopped. Your words and lookups stay - get Plus to "
            "listen again"
        )
    return _tr("your speech not captioned")


_UPDATE_DETAILS: dict[Detail, Callable[[], str]] = {
    Detail.UPDATING: lambda: _tr(
        "getting the update - Polyglotic restarts by itself when it's ready"
    ),
    Detail.RESTART_TO_INSTALL: lambda: pc_mac_or_linux(
        _tr(
            "the update is downloaded - quit from the tray and start Polyglotic "
            "again to install it"
        ),
        _tr(
            "the update is downloaded - quit from the menu bar and start Polyglotic "
            "again to install it"
        ),
        _tr(
            "the update is downloaded - quit Polyglotic and start it again to "
            "install it"
        ),
    ),
    Detail.NO_UPDATE_YET: lambda: _tr(
        "no update is ready yet - Polyglotic looks again every few minutes, "
        "or ask us for the newest installer"
    ),
    Detail.INSTALL_BY_HAND: lambda: _tr(
        "this copy can't update itself - install the newest Polyglotic (ask us for it)"
    ),
    #: "Library" and "Get updates" are the Microsoft Store app's own words
    Detail.UPDATE_FROM_STORE: lambda: _tr(
        "the Microsoft Store updates this copy - open the Store, go to Library "
        "and choose Get updates"
    ),
}
"""Update needed: what to do (polyglotic-hq 137)."""


_UNREACHABLE_DETAILS: dict[Detail, Callable[[], str]] = {
    Detail.CHECK_INTERNET: lambda: pc_or_mac(
        _tr(
            "this PC appears to be offline. Check its internet connection. If it "
            "works, Polyglotic may be down"
        ),
        _tr(
            "this Mac appears to be offline. Check its internet connection. If it "
            "works, Polyglotic may be down"
        ),
    ),
    Detail.INTERNET_OR_US: lambda: _tr(
        "check your internet connection. If it works, Polyglotic may be down"
    ),
    Detail.OURS: lambda: _tr(
        "the problem is with Polyglotic. Captions resume automatically"
    ),
    Detail.BACK_IN_A_MOMENT: lambda: _tr("captions resume automatically shortly"),
    Detail.NETWORK_BLOCKS: lambda: _tr(
        "a firewall or proxy on this network won't let it reach its server. "
        "Try another network, or ask whoever runs this one"
    ),
    Detail.NETWORK_IN_THE_WAY: lambda: _tr(
        "something on this network is in the way - a Wi-Fi sign-in page, a "
        "firewall or an antivirus. Sign in to the Wi-Fi, or try another network"
    ),
    # only when the clock is certainly wrong - before this copy of the app
    # was built (connection.tls, decision 0104; polyglotic-hq 313)
    Detail.SET_THE_CLOCK: lambda: pc_mac_or_linux(
        #: {date}: the date this PC's clock says, in its regional format
        _tr(
            "this PC says it's {date}, which can't be right. Turn on Set time "
            "automatically in Windows' Settings, Time & language, Date & time, "
            "then choose Sync now"
        ),
        #: {date}: the date this Mac's clock says, in its regional format
        _tr(
            "this Mac says it's {date}, which can't be right. Turn on Set time and "
            "date automatically in System Settings, General, Date & Time"
        ),
        #: {date}: the date this PC's clock says, in its regional format
        _tr(
            "this PC says it's {date}, which can't be right. Turn on automatic date "
            "and time in your desktop's settings, under Date & Time"
        ),
    ).format(date=this_pcs_date()),
    #: a certificate out of date, and this PC's clock looks right (313)
    Detail.CERT_IN_THE_WAY: lambda: _tr(
        "something on this network is in the way with an out-of-date "
        "certificate - most often an antivirus's HTTPS scanning, or a VPN. "
        "Turn it off for Polyglotic, or try another network"
    ),
    Detail.QUIT_ON_ANOTHER_PC: lambda: _tr(
        "your account has as many open as it can. Quit it on one of them, and "
        "captions start here by themselves"
    ),
    Detail.TRIES_SOON: lambda: pc_or_mac(
        _tr(
            "too many failed sign-ins came from this network, so the server waits "
            "before it lets this PC in"
        ),
        _tr(
            "too many failed sign-ins came from this network, so the server waits "
            "before it lets this Mac in"
        ),
    ),
    Detail.MAINTENANCE: maintenance.state_detail,
}
"""Waiting to try again: whose side it's on and what to do (polyglotic-hq 251)."""


# -- the app picker --------------------------------------------------------------------


def _status(status: AppStatus) -> str:
    return {
        AppStatus.PLAYING: _tr("playing"),
        AppStatus.QUIET: _tr("not playing"),
        AppStatus.NOT_OPEN: _tr("not open - captioned when it opens"),
        # its name says "Everything the PC plays" since 484 (it was "This PC")
        AppStatus.EVERYTHING: _tr("every app's sound"),
        AppStatus.EVERYTHING_ELSE: pc_or_mac(
            _tr("everything else the PC plays"), _tr("everything else the Mac plays")
        ),
    }[status]


def _trn(text: str, n: int) -> str:
    return QApplication.translate("Home", text, None, n)


def row_status(row: AppRow) -> str:
    """A captioned app's line under its name: its window captioning while
    hidden, or paused after a time hidden (polyglotic-hq 335) - else
    whether it's playing."""
    if row.sight is Sight.CAPTIONING:
        return _tr("captioning while hidden")
    if row.sight is Sight.PAUSED and row.paused_after is not None:
        return _trn(
            "paused after %n minute(s) hidden - show it to carry on", row.paused_after
        )
    return _status(row.status)


def live_context_text(live: LiveSessionStats) -> str:
    """Live session duration, saved count, and new-word count for one row."""
    return " · ".join(
        (
            format_duration(live.elapsed_seconds),
            _trn("%n saved", live.saved_count),
            _trn("%n new word(s)", live.new_word_count),
        )
    )


def _chip_text(code: str) -> str:
    return (_tr("Original only") if code == ORIGINAL_ONLY else code.upper()) + " ▾"


def _fit_note(menu: QMenu, note: QWidgetAction) -> None:
    """The note at the end of a menu wrapped to the menu's width as its
    items make it, in the font it has now, rather than widening it."""
    words = note.defaultWidget()
    note.setVisible(False)
    metric = menu.style().pixelMetric
    frame = metric(QStyle.PixelMetric.PM_MenuPanelWidth, None, menu)
    margin = metric(QStyle.PixelMetric.PM_MenuHMargin, None, menu)
    width = menu.sizeHint().width() - 2 * (frame + margin)
    note.setVisible(True)
    words.setFixedWidth(width)
    words.setFixedHeight(words.heightForWidth(width))


class AppRowWidget(QFrame):
    """One captioned app: colour, name, status, language chip, my-speech
    mark, Captions, Transcript, x."""

    def __init__(
        self,
        index: int | str,
        view: PickerView,
        colours: Sequence[str],
        stopping: OneClick | None = None,
    ) -> None:
        """The `index`-th row (made once; `show_row` gives it its app);
        `stopping`: what its x goes through (one for every row)."""
        super().__init__()
        self.setObjectName("AppRow")
        self._index = index
        self.key = ""
        self.view = view
        self._show_keep: Callable[[str, str], None] | None = None
        # its buttons under its name where the room runs out (354): a long
        # language or a large text size at the main window's narrowest
        line = Flow(self, spacing=6)
        line.setContentsMargins(0, 6, 0, 6)

        self.colour = QToolButton()
        self.colour.setObjectName(f"picker.colour.{index}")
        self.colour.setToolTip(_tr("Colour"))
        self.colour.setProperty("kind", "ghost")
        self.colour.setProperty("chip", True)
        self.colour.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.colour.setCursor(Qt.CursorShape.PointingHandCursor)
        menu = QMenu(self.colour)
        for colour in colours:
            action = menu.addAction(swatch(colour), "")
            action.triggered.connect(
                lambda _=False, c=colour: view.recolour(self.key, c)
            )
        self.colour.setMenu(menu)
        line.addWidget(self.colour)

        words = self._words = QVBoxLayout()
        words.setSpacing(0)
        self.name = WrapButton()
        self.name.setCursor(Qt.CursorShape.PointingHandCursor)
        self.name.setProperty("kind", "name")
        self.name.setToolTip(_tr("Rename"))
        self.name.setObjectName(f"picker.name.{index}")
        self.name.clicked.connect(self._rename)
        name_size = QSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred
        )
        name_size.setHeightForWidth(True)
        self.name.setSizePolicy(name_size)
        self.name.setMinimumWidth(style.px(NAME_LEAST))
        self.edit = QLineEdit()
        self.edit.setObjectName(f"picker.rename.{index}")
        self.edit.setMaxLength(MAX_LABEL)
        self.edit.hide()
        self.edit.editingFinished.connect(self._renamed)
        # wrapped, not cut: a hidden window's line ("paused after 15 minutes
        # hidden - show it to carry on", 335) runs under the row's buttons
        # in German at the usual 1,000 px, and in English at the smallest
        # (polyglotic-hq 336); a short status still takes one line
        self.status = label("", "Faint", wrap=True)
        self.status.setContentsMargins(5, 0, 0, 0)
        status_size = QSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred
        )
        status_size.setHeightForWidth(True)
        self.status.setSizePolicy(status_size)
        self.live_meta: QLabel | None = None
        words.addWidget(self.name)
        words.addWidget(self.edit)
        words.addWidget(self.status)
        line.add_layout(words, 1)

        self.chip = QToolButton()
        self.chip.setObjectName(f"picker.language.{index}")
        self.chip.setToolTip(_tr("Translate into"))
        self.chip.setProperty("kind", "ghost")
        self.chip.setProperty("chip", True)
        self.chip.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.chip.setCursor(Qt.CursorShape.PointingHandCursor)
        languages = QMenu(self.chip)
        choices = [(ORIGINAL_ONLY, _tr("Original only (no translation)"))]
        choices += [(str(c), language_name(str(c))) for c in target_languages()]
        for code, name in choices:
            action = languages.addAction(name)
            action.triggered.connect(
                lambda _=False, c=code: view.set_translate_into(self.key, c)
            )
        # at the list's end, as the rail says it (DECISIONS.md #40)
        languages.addSeparator()
        note = QWidgetAction(languages)
        why = label(not_offered_note(), "Faint", wrap=True)
        why.setParent(languages)  # before it's ever shown
        why.setContentsMargins(12, 4, 12, 4)  # in line with the items' words
        note.setDefaultWidget(why)
        languages.addAction(note)
        languages.aboutToShow.connect(lambda: _fit_note(languages, note))
        self.chip.setMenu(languages)
        line.addWidget(self.chip)

        self.mic = GlyphButton(Glyph.MIC)
        self.mic.setObjectName(f"picker.mic.{index}")
        self.mic.setProperty("mark", True)
        self.mic.setCheckable(True)
        self.mic.setCursor(Qt.CursorShape.PointingHandCursor)
        self.mic.clicked.connect(lambda on: view.set_show_mic(self.key, on))
        line.addWidget(self.mic)

        self.captions = _wrap_button(_tr("Captions"), "quiet")
        self.captions.setObjectName(f"picker.captions.{index}")
        self.captions.clicked.connect(lambda: view.show_window(self.key))
        line.addWidget(self.captions)
        self.transcript = _wrap_button(_tr("Open session"), "quiet")
        self.transcript.setObjectName(f"picker.transcript.{index}")
        self.transcript.clicked.connect(lambda: view.open_transcript(self.key))
        line.addWidget(self.transcript)
        self.stop = _wrap_button(_tr("Stop"), "quiet")
        self.stop.setObjectName(f"picker.stop.{index}")
        once = stopping or OneClick()
        once.watch(self.stop)
        self.stop.clicked.connect(lambda: once(lambda: view.remove(self.key)))
        line.addWidget(self.stop)
        self._live_actions = line

    def use_live_keep(
        self, button: QToolButton, show_source: Callable[[str, str], None]
    ) -> None:
        self._show_keep = show_source
        button.hide()
        self._live_actions.addWidget(button)

    def show_row(self, row: AppRow, hidden: bool, hide_key: bool = True) -> None:
        """This row shows `row`'s app (a row is reused for another app);
        `hide_key`: Ctrl+Alt+H works here, so a hidden window's tip names
        it (polyglotic-hq 400)."""
        if row.key != self.key:
            self.key = row.key
            self.edit.hide()
            self.name.show()
        self.row = row
        if self._show_keep is not None:
            self._show_keep(row.key, row.label)
        self.colour.setIcon(swatch(row.colour, 14))
        self.name.setText(style.button_text(row.label))
        self.status.setText(row_status(row))
        if row.live is None:
            if self.live_meta is not None:
                self.live_meta.clear()
                self.live_meta.hide()
        else:
            if self.live_meta is None:
                self.live_meta = label("", "Dim", wrap=True)
                self.live_meta.setObjectName(f"picker.live_meta.{self._index}")
                self.live_meta.setContentsMargins(5, 0, 0, 0)
                self.live_meta.setSizePolicy(self.status.sizePolicy())
                self._words.addWidget(self.live_meta)
            self.live_meta.setText(live_context_text(row.live))
            self.live_meta.show()
        self.chip.setText(_chip_text(row.translate_into))
        self.mic.setChecked(row.show_mic)
        self.mic.setToolTip(
            _tr("Your speech shows in this window - click to stop")
            if row.show_mic
            else _tr("Show my speech in this window")
        )
        if not hidden:
            self.captions.setToolTip(_tr("Show its caption window"))
        elif hide_key:
            self.captions.setToolTip(hotkeys_here(_tr("Hidden - Ctrl+Alt+H")))
        else:
            self.captions.setToolTip(_tr("Hidden - turn off Hide all to show it"))
        stop = _tr("Stop captioning {app}").format(app=row.label)
        self.stop.setToolTip(stop)
        self.stop.setAccessibleName(stop)
        self.colour.setAccessibleName(
            _tr("Colour of {app}'s label").format(app=row.label)
        )
        self.name.setAccessibleName(_tr("Rename {app}").format(app=row.label))
        self.edit.setAccessibleName(_tr("New name for {app}").format(app=row.label))
        self.chip.setAccessibleName(
            _tr("{app}'s window: translate into").format(app=row.label)
        )
        self.mic.setAccessibleName(
            _tr("Show my speech in {app}'s window").format(app=row.label)
        )
        self.captions.setAccessibleName(
            _tr("Show {app}'s caption window").format(app=row.label)
        )
        self.transcript.setAccessibleName(
            _tr("Open {app}'s session").format(app=row.label)
        )

    def _rename(self) -> None:
        self.edit.setText(self.row.label)
        self.name.hide()
        self.edit.show()
        self.edit.setFocus()
        self.edit.selectAll()

    def _renamed(self) -> None:
        if self.edit.isHidden():
            return
        self.edit.hide()
        self.name.show()
        if self.edit.text().strip() != self.row.label:
            self.view.rename(self.key, self.edit.text())


WAVE_SIDE = 16
"""Logical pixels at base text size (12–24). Match the small status glyphs."""
WAVE_FRAME_MS = 450
"""Milliseconds per sound-wave frame (250–750). Slow enough to read beside text."""
START_HEIGHT = 40
"""Minimum primary button height in logical pixels at base size (32–48)."""


class PlayingWave(QWidget):
    """A playing source. Use the static speaker when reduced motion is on."""

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.setFixedSize(style.px(WAVE_SIDE), style.px(WAVE_SIDE))
        self.frame = Glyph.SPEAKER
        self.timer = QTimer(self, interval=WAVE_FRAME_MS)
        self.timer.timeout.connect(self.advance)

    def advance(self) -> None:
        self.frame = Glyph.SPEAKING if self.frame is Glyph.SPEAKER else Glyph.SPEAKER
        self.update()

    def showEvent(self, event: QShowEvent) -> None:
        super().showEvent(event)
        hints = QGuiApplication.styleHints()  # held: its accessibility() is its child
        preference = hints.accessibility().motionPreference()
        if preference is not Qt.MotionPreference.ReducedMotion:
            self.timer.start()

    def hideEvent(self, event: QHideEvent) -> None:
        self.timer.stop()
        super().hideEvent(event)

    def paintEvent(self, event: QPaintEvent) -> None:
        painter = QPainter(self)
        paint(
            painter, self.frame, QRectF(self.rect()), QColor(style.current()["ACCENT"])
        )
        painter.end()


class AddRow(QFrame):
    """An app with sound that could be added: its name, then playing or
    quiet in the same dim place for both (the captioned rows say their
    status the same way), and a "Caption" chip. The whole row is the
    target - a click anywhere on it captions the app (151's W5, 176: a new
    learner's first click was a 24 px "+")."""

    def __init__(
        self, app: AddableApp, view: PickerView, adding: OneClick | None = None
    ) -> None:
        super().__init__()
        self.setObjectName("AddRow")
        self.name = app.name
        self._app: AddableApp | None = None
        line = QHBoxLayout(self)
        self._line = line
        line.setContentsMargins(0, 2, 0, 2)
        # a click anywhere on the row captions the app: its words don't take it
        self.title = label(app.title, copyable=False)
        self.title.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        line.addWidget(self.title, 1)
        self._wave: PlayingWave | None = None
        playing = _tr("playing") if app.playing else _tr("not playing")
        self.status = label(playing, "Faint", copyable=False)
        line.addWidget(self.status)
        self.suggestion = label(_tr("Suggested"), "RowTitle", copyable=False)
        line.addWidget(self.suggestion)
        caption = _tr("Caption {app}").format(app=app.title)
        self.add = _button(
            _tr("Caption"), "primary" if app.playing else "small", caption
        )
        once = adding or OneClick()
        once.watch(self.add)
        self._add = lambda: once(lambda: view.add(self.name))
        self.add.clicked.connect(self._add)
        line.addWidget(self.add)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self._show_app(app)

    def _show_app(self, app: AddableApp) -> None:
        """Reuse this row in place for `app` instead of rebuilding widgets."""
        if app == self._app:
            return
        self._app = app
        self.name = app.name
        if self.title.text() != app.title:
            self.title.setText(app.title)
        playing = _tr("playing") if app.playing else _tr("not playing")
        if self.status.text() != playing:
            self.status.setText(playing)
        if app.playing:
            if self._wave is None:
                self._wave = PlayingWave(self)
                self._line.insertWidget(1, self._wave)
            self._wave.show()
        elif self._wave is not None:
            self._wave.hide()
        kind = "primary" if app.playing else "small"
        if self.add.property("kind") != kind:
            self.add.setProperty("kind", kind)
            self.add.style().unpolish(self.add)
            self.add.style().polish(self.add)
        caption = _tr("Caption {app}").format(app=app.title)
        self.add.setToolTip(caption)
        self.add.setAccessibleName(caption)
        self.add.setObjectName(f"picker.add.{app.name}")
        self.setToolTip(caption)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        """A click anywhere on the row: the app captioned, as its chip."""
        if (
            event.button() is Qt.MouseButton.LeftButton
            and self.isEnabled()
            and self.rect().contains(event.position().toPoint())
        ):
            self._add()
        super().mouseReleaseEvent(event)


class HomePanelPair(QWidget):
    """Pair supporting cards when their controls have room, otherwise stack."""

    def __init__(self, first: QWidget, second: QWidget) -> None:
        super().__init__()
        self.panels = QBoxLayout(QBoxLayout.Direction.TopToBottom, self)
        self.panels.setSizeConstraint(QLayout.SizeConstraint.SetNoConstraint)
        self.panels.setContentsMargins(0, 0, 0, 0)
        self.panels.setSpacing(PANEL_GAP)
        self.panels.addWidget(first, 1)
        self.panels.addWidget(second, 1)

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        direction = (
            QBoxLayout.Direction.LeftToRight
            if event.size().width() >= style.px(HOME_PAIR_WIDTH)
            else QBoxLayout.Direction.TopToBottom
        )
        if direction != self.panels.direction():
            self.panels.setDirection(direction)


def _set_button_kind(button: QPushButton, kind: str) -> None:
    if button.property("kind") == kind:
        return
    button.setProperty("kind", kind)
    widget_style = button.style()
    widget_style.unpolish(button)
    widget_style.polish(button)
    button.update()


def _tile_icon(glyph: Glyph, token: str) -> QLabel:
    shown = QLabel()
    side = style.px(16)
    shown.setPixmap(icon(glyph, style.current()[token], side).pixmap(side, side))
    return shown


class PickerCard(Card):
    """Home's "Caption" card: the app picker (109's section 5)."""

    def __init__(
        self,
        view: PickerView,
        colours: Sequence[str],
        speech_control: QWidget | None = None,
    ) -> None:
        super().__init__()
        self.column.setContentsMargins(0, 0, 0, 0)
        self.column.setSpacing(PANEL_GAP)
        self.view = view
        self.colours = tuple(colours)
        self.speech_control = speech_control
        self.captioning = Card()
        self.captioning.setProperty("homePanel", True)
        self.add(self.captioning)
        self._hide_key = True
        """Ctrl+Alt+H works here (`show_hide_key`)."""
        self._has_recent_sessions = False
        self.add_once = OneClick()
        """The + buttons' (a double-click captions one app)."""
        self.stop_once = OneClick()
        """The rows' x (a double-click stops one app)."""
        head = QHBoxLayout()
        head.addWidget(_tile_icon(Glyph.LOOK, "NAV_HOME"))
        head.addWidget(label(_tr("What to caption"), "CardTitle"))
        self.nothing = label(_tr("Not captioning yet"), "CaptionIdle")
        head.addWidget(self.nothing)
        self.active = label("", "CaptionActive", wrap=True)
        head.addWidget(self.active)
        self._state_text = ""
        head.addStretch(1)
        self.count = label("", "Dim")
        self.count.setObjectName("picker.count")
        head.addWidget(self.count)
        self.captioning.add(head)
        self.start = WrapButton(parent=self)
        self.start.setProperty("kind", "startCaptioning")
        self.start.setCursor(Qt.CursorShape.PointingHandCursor)
        self.start.setObjectName("picker.start")
        self.start.setMinimumHeight(style.px(START_HEIGHT))
        self.add_once.watch(self.start)
        self.start.clicked.connect(lambda: self.add_once(view.start))
        self.captioning.add(self.start)
        # everything the PC plays - a new learner's from the first launch: what
        # that takes in, said plainly once, and the one click to an app instead
        # (polyglotic-hq 484)
        self.everything_said = label("", "Dim", wrap=True)
        self.everything_said.setObjectName("picker.everything_said")
        self.captioning.add(self.everything_said)
        self.rows_box = QVBoxLayout()
        self.rows_box.setSpacing(0)
        self.captioning.add(self.rows_box)
        self.pool = [
            AppRowWidget(n, view, self.colours, self.stop_once)
            for n in range(view.value.limit)
        ]
        for widget in self.pool:
            widget.hide()
            self.rows_box.addWidget(widget)
        self.rows: dict[str, AppRowWidget] = {}
        """The rows showing now, by their app's key."""
        self.everything_else = SwitchRow(
            # what "everything else" is, and where, is the line under it
            _tr("Also caption everything else"),
            _tr("With one app only"),  # `refresh` says what applies
            "picker.everything_else",
        )
        self.everything_else.switch.clicked.connect(
            lambda on: view.set_everything_else(bool(on))
        )
        self.captioning.add(self.everything_else)

        self.adding = Card()
        self.adding.setProperty("homePanel", True)
        adding = self.adding.column
        adding.setSpacing(4)
        add_head = QHBoxLayout()
        # the list's order on hover, not beside it (151's P2, 176)
        self.add_title = label(_tr("Add an app"), "CardTitle", wrap=True)
        self.add_title.setToolTip(_tr("apps that can play sound, those playing first"))
        add_head.addWidget(_tile_icon(Glyph.APP, "NAV_ACCOUNT"))
        add_head.addWidget(self.add_title, 1)
        refresh = _wrap_button(_tr("Refresh"), "quiet")
        refresh.setObjectName("picker.refresh")
        refresh.clicked.connect(view.refresh)
        add_head.addWidget(refresh)
        adding.addLayout(add_head)
        self.full = label("", "Warning", wrap=True)
        self.full.setObjectName("picker.full")
        adding.addWidget(self.full)
        self.add_box = QVBoxLayout()
        self.add_box.setSpacing(0)
        adding.addLayout(self.add_box)
        self.none_found = label(
            _tr("No app has sound open. Play something, then Refresh."),
            "Faint",
            wrap=True,
        )
        adding.addWidget(self.none_found)
        # nothing playing: a sample of the language learned, played and
        # captioned by the app (polyglotic-hq 176)
        self.sample = QWidget()
        self.sample.setObjectName("picker.sample")
        sample = QHBoxLayout(self.sample)
        sample.setContentsMargins(0, 2, 0, 0)
        self.sample_button = _button(_tr("Try it on a sample"))
        self.sample_button.setObjectName("picker.sample_button")
        self.sample_button.clicked.connect(
            lambda: view.try_sample(view.value.sample is not Sample.PLAYING)
        )
        sample.addWidget(self.sample_button)
        self.sample_note = label(
            _tr(
                "a short recording, played and captioned like any app (FLEURS, CC BY "
                "4.0)"
            ),
            "Faint",
            wrap=True,
        )
        sample.addWidget(self.sample_note, 1)
        # played to its end: the next step (208, 203's option B)
        self.sample_next = label(_tr("Now pick one of your apps to caption"), wrap=True)
        self.sample_next.setObjectName("picker.sample_next")
        self.sample_next.setContentsMargins(0, 6, 0, 0)  # apart from the apps
        adding.addWidget(self.sample_next)
        adding.addWidget(self.sample)
        self._add_pool: list[AddRow] = []
        self.add_rows: dict[str, AddRow] = {}
        self._available: tuple[AddableApp, ...] | None = None

        everything = QHBoxLayout()
        self.everything_note = label("", "Faint", wrap=True)
        everything.addWidget(self.everything_note, 1)
        # capturing apps one by one failed here: tried again (decision 0076)
        self.apps_again = _button(_tr("Try apps one by one again"), "small")
        self.apps_again.setObjectName("picker.apps_again")
        self.apps_again.clicked.connect(view.try_apps_again)
        everything.addWidget(self.apps_again)
        self.captioning.add(everything)

        self.own_speech = Card()
        self.own_speech.setProperty("homePanel", True)
        speech_head = QHBoxLayout()
        speech_head.addWidget(_tile_icon(Glyph.MIC, "NAV_LEARNING"))
        speech_head.addWidget(
            label(QApplication.translate("SoundCard", "What you say"), "CardTitle"),
            1,
        )
        self.own_speech.add(speech_head)
        if speech_control is not None:
            self.own_speech.add(speech_control)
        you = QHBoxLayout()
        you.setSpacing(6)
        self.you_label = label(_tr("Your speech is shown as"), "Dim", wrap=True)
        you.addWidget(self.you_label)
        self.you = AppRowWidget("you", view, self.colours)  # its colour and name
        parts: tuple[QWidget, ...] = (
            self.you.status,
            self.you.chip,
            self.you.mic,
            self.you.captions,
            self.you.transcript,
            self.you.stop,
        )
        for part in parts:  # only its colour and name
            part.hide()
        self.you.setObjectName("AddRow")  # no line under it
        you.addWidget(self.you, 1)
        self.own_speech.add(you)
        self.speech = label("", "Dim", wrap=True)
        self.speech.setObjectName("picker.my_speech")
        self.own_speech.add(self.speech)
        self.own_speech.column.addStretch(1)
        self.add(HomePanelPair(self.adding, self.own_speech))
        stop = view.subscribe(self._changed)
        self.destroyed.connect(lambda *_: stop())
        self.refresh()

    def showEvent(self, event: QShowEvent) -> None:
        super().showEvent(event)
        if self._state_text:
            QAccessible.updateAccessibility(
                QAccessibleAnnouncementEvent(self, self._state_text)
            )

    def _changed(self) -> None:
        with spans.span("home.picker"):
            self.refresh()

    def refresh(self) -> None:
        value = self.view.value
        self._rows(value)
        self._note(value)
        if value.whole_system:  # its row says it: no count of apps
            self.count.setText("")
        elif value.everything_else:
            self.count.setText(_tr("1 app + everything else"))
        else:
            self.count.setText(
                _tr("{n} of {limit}").format(n=len(value.apps), limit=value.limit)
            )
        self._everything_else(value)
        self._show_caption_state(value)
        self._everything_said(value)
        # with everything the PC plays too: one click captions an app instead
        self.adding.setVisible(value.per_app)
        self.add_title.setText(
            _tr("Caption one app instead") if value.whole_system else _tr("Add an app")
        )
        self._addable(value)
        if value.you is not None:
            self.you.show_row(value.you, hidden=False)
            self.you.stop.hide()
        self.you.setVisible(bool(value.captioned) and value.you is not None)
        self.you_label.setVisible(bool(value.captioned) and value.you is not None)
        self.speech.setVisible(bool(value.captioned))
        self.own_speech.setVisible(
            self.speech_control is not None or bool(value.captioned)
        )
        shown = value.speech_shown_in
        if shown:
            self.speech.setText(
                _tr(
                    "My speech: shown in {windows}. Your mic is sent for your "
                    "captions only while it's shown"
                ).format(windows=name_list(shown))
            )
        elif value.captioned:
            self.speech.setText(
                _tr(
                    "My speech: not shown in any window - turn it on with a row's "
                    "mic, or in a window's settings"
                )
            )

    def set_has_recent_sessions(self, has_recent: bool) -> None:
        if has_recent != self._has_recent_sessions:
            self._has_recent_sessions = has_recent
            self._sync_primary(self.view.value)

    def _sync_primary(self, value: Picker) -> None:
        sample_primary = value.sample_is_primary and not self._has_recent_sessions
        _set_button_kind(self.start, "" if sample_primary else "startCaptioning")
        _set_button_kind(
            self.sample_button, "startCaptioning" if sample_primary else ""
        )

    def _focus_after_hiding_start(self) -> None:
        """Keep keyboard focus on a visible Home control when `self.start` hides."""
        for candidate in (
            *(row.name for row in self.rows.values()),
            self.sample_button,
        ):
            if candidate.isVisibleTo(self) and candidate.isEnabled():
                candidate.setFocus(Qt.FocusReason.OtherFocusReason)
                return
        self.focusNextChild()

    def _show_caption_state(self, value: Picker) -> None:
        self._sync_primary(value)
        sample = value.sample is Sample.PLAYING
        idle = not value.captioned and not sample
        if self.property("captionIdle") != idle:
            self.setProperty("captionIdle", idle)
        self.nothing.setVisible(idle)
        show_start = value.show_start_button
        had_start_focus = not show_start and self.start.hasFocus()
        self.start.setVisible(show_start)
        if had_start_focus:
            self._focus_after_hiding_start()
        target = pc_or_mac(
            _tr("Caption everything the PC plays"),
            _tr("Caption everything the Mac plays"),
        )
        self.start.setText("▶ " + style.button_text(target))
        self.start.setAccessibleName(target)
        self.start.setAccessibleDescription(
            _tr("All apps' sound together, in one window.")
        )
        listening_to = [row.label for row in value.listening_rows]
        live = value.actively_listening
        if self.captioning.property("listening") != live:
            self.captioning.setProperty("listening", live)
            panel_style = self.captioning.style()
            panel_style.unpolish(self.captioning)
            panel_style.polish(self.captioning)
            self.captioning.update()
        self.active.setVisible(live)
        words = ""
        if idle:
            words = self.nothing.text()
            self.nothing.setAccessibleName(words)
        elif live:
            names = _tr("Sample") if sample else name_list(listening_to)
            words = _tr("Captioning {app}").format(app=names)
            self.active.setText("● " + words)
            self.active.setAccessibleName(words)
        if words != self._state_text:
            self._state_text = words
            if words and self.isVisible():
                QAccessible.updateAccessibility(
                    QAccessibleAnnouncementEvent(self, words)
                )

    def _everything_said(self, value: Picker) -> None:
        """While everything the PC plays is captioned, say so plainly once
        where it's chosen (polyglotic-hq 484: a new learner's first launch
        captions it) and, where apps
        can be captioned one by one, that one click on an app below
        captions it instead."""
        self.everything_said.setVisible(value.whole_system)
        if not value.whole_system:
            return
        if value.per_app:
            said = pc_or_mac(
                _tr(
                    "Everything the PC plays is captioned. "
                    "To caption one app instead, choose it below."
                ),
                _tr(
                    "Everything the Mac plays is captioned. "
                    "To caption one app instead, choose it below."
                ),
            )
        else:
            said = pc_or_mac(
                _tr("Everything the PC plays is captioned."),
                _tr("Everything the Mac plays is captioned."),
            )
        self.everything_said.setText(said)

    def _note(self, value: Picker) -> None:
        """What "Everything the PC plays" is: on hover where apps can be
        captioned one by one (151's P2, 176); said under it where it's why
        Apps is off - an older Windows 10, or trying apps failed here, with
        "Try apps again" (decision 0076)."""
        if value.fell_back:
            note = pc_mac_or_linux(
                _tr(
                    "instead of apps: Windows on this PC couldn't caption one app alone"
                ),
                _tr("instead of apps: this Mac couldn't caption one app alone"),
                _tr("instead of apps: this PC couldn't caption one app alone"),
            )
        elif not value.per_app and on_linux():  # one app alone: slice 2 (550)
            note = _tr("instead of apps (the only choice on Linux for now)")
        elif not value.per_app:
            note = pc_or_mac(
                _tr("instead of apps (the only choice on this version of Windows)"),
                _tr("instead of apps (the only choice on this version of macOS)"),
            )
        else:
            note = _tr("instead of apps")
        self.everything_note.setText(note)
        self.everything_note.setVisible(not value.per_app)
        self.apps_again.setVisible(value.fell_back)

    def show_hide_key(self, works: bool) -> None:
        """Ctrl+Alt+H works here: a hidden window's tip names it
        (polyglotic-hq 400)."""
        if works != self._hide_key:
            self._hide_key = works
            self._rows(self.view.value)

    @property
    def has_live_rows(self) -> bool:
        """Whether any active row currently displays live session context."""
        return any(row.live is not None for row in self.view.value.captioned)

    def _rows(self, value: Picker) -> None:
        """A row per captioned app. The rows (at most LIMIT) are made once
        and reused - a row is a dozen widgets to style, too slow to make
        on a click."""
        shown = value.captioned[: len(self.pool)]
        self.rows = {}
        for widget, row in zip(self.pool, shown, strict=False):
            widget.show_row(row, value.hidden, self._hide_key)
            self.rows[row.key] = widget
        for index, widget in enumerate(self.pool):
            widget.setVisible(index < len(shown))

    def _everything_else(self, value: Picker) -> None:
        """The switch: there once an app is added (not with everything the
        PC plays, nor where apps can't be captioned one by one); on with one
        app only - off with 2 or 3, saying why."""
        row = self.everything_else
        row.setVisible(value.per_app and not value.whole_system and bool(value.apps))
        row.switch.set_quietly(value.everything_else)
        row.switch.setEnabled(value.everything_else or value.everything_else_allowed)
        if value.everything_else or value.everything_else_allowed:
            app = value.apps[0].label if value.apps else ""
            detail = pc_or_mac(
                _tr("Everything the PC plays except {app}, in a window of its own"),
                _tr("Everything the Mac plays except {app}, in a window of its own"),
            ).format(app=app)
        else:
            detail = pc_mac_or_linux(
                _tr("With one app only - Windows can leave just one app out"),
                _tr("With one app only"),
                _tr("With one app only"),
            )
        row.detail.setText(detail)
        row.switch.setAccessibleDescription(detail)

    def _addable(self, value: Picker) -> None:
        self.full.setText(
            _tr(
                "One app plus everything else - turn off Also caption everything "
                "else to add another"
            )
            if value.everything_else
            else _tr("{used} of {limit} - stop one to add another").format(
                used=QLocale().toString(len(value.apps)),
                limit=QLocale().toString(value.limit),
            )
        )
        self.full.setVisible(value.full)
        self.none_found.setVisible(not value.available)
        self.sample.setVisible(value.sample is not Sample.NONE)
        self.sample_next.setVisible(value.sample is Sample.ENDED)
        self.sample_button.setText(
            _tr("Stop the sample")
            if value.sample is Sample.PLAYING
            else _tr("Try it on a sample")
        )
        if value.available != self._available:
            self._available = value.available
            while len(self._add_pool) < len(value.available):
                widget = AddRow(
                    value.available[len(self._add_pool)], self.view, self.add_once
                )
                self.add_box.addWidget(widget)
                self._add_pool.append(widget)
            self.add_rows = {}
            for widget, app in zip(self._add_pool, value.available, strict=False):
                widget._show_app(app)
                widget.show()
                self.add_rows[app.name] = widget
            for widget in self._add_pool[len(value.available) :]:
                widget.hide()
        suggested = self.view.suggested
        for widget in self.add_rows.values():
            widget.suggestion.setVisible(
                not value.captioned
                and suggested is not None
                and widget.name == suggested.name
            )
            widget.setEnabled(not value.full)


class _LastSessionButton(QPushButton):
    """Clickable Last session row sized to its wrapped title and metadata."""

    def __init__(self) -> None:
        super().__init__()
        policy = self.sizePolicy()
        policy.setHeightForWidth(True)
        self.setSizePolicy(policy)

    def _content_height(self, width: int) -> int:
        layout = self.layout()
        if layout is None:
            return super().sizeHint().height()
        if layout.hasHeightForWidth():
            return layout.heightForWidth(max(1, width))
        return layout.sizeHint().height()

    def sizeHint(self) -> QSize:
        layout = self.layout()
        if layout is None:
            return super().sizeHint()
        width = (
            self.width()
            if self.isVisible() and self.width() > 0
            else layout.sizeHint().width()
        )
        return QSize(layout.sizeHint().width(), self._content_height(width))

    def minimumSizeHint(self) -> QSize:
        layout = self.layout()
        if layout is None:
            return super().minimumSizeHint()
        width = (
            self.width()
            if self.isVisible() and self.width() > 0
            else layout.sizeHint().width()
        )
        return QSize(layout.minimumSize().width(), self._content_height(width))

    def hasHeightForWidth(self) -> bool:
        layout = self.layout()
        return layout.hasHeightForWidth() if layout is not None else False

    def heightForWidth(self, width: int) -> int:
        layout = self.layout()
        if layout is not None and layout.hasHeightForWidth():
            return layout.heightForWidth(width)
        return super().heightForWidth(width)


class _RecentSessionRow(_LastSessionButton):
    """Reusable clickable Recent session row with stable two-line geometry."""

    def __init__(self, name: str, on_open: Callable[[str], None]) -> None:
        super().__init__()
        self.session_id: str | None = None
        self._languages: tuple[str, ...] = ()
        self.language_tags: list[QLabel] = []
        self.setObjectName(name)
        self.setProperty("lastSessionRow", True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.clicked.connect(
            lambda: on_open(self.session_id) if self.session_id else None
        )
        box = QVBoxLayout(self)
        box.setContentsMargins(12, 8, 12, 8)
        box.setSpacing(2)
        self._head_row = QHBoxLayout()
        self._head_row.setContentsMargins(0, 0, 0, 0)
        self._head_row.setSpacing(6)
        self.title_label = label("", "RowTitle", wrap=True, copyable=False)
        self.title_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self._head_row.addWidget(self.title_label, 1)
        box.addLayout(self._head_row)
        self.meta_label = label("", "Dim", wrap=True, copyable=False)
        self.meta_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        box.addWidget(self.meta_label)

    def _set_languages(self, languages: tuple[str, ...]) -> None:
        if languages == self._languages:
            return
        self._languages = languages
        while self.language_tags:
            tag = self.language_tags.pop()
            self._head_row.removeWidget(tag)
            tag.hide()
            tag.deleteLater()
        if not languages:
            return
        from polyglotic_desktop.ui_next.language_tags import (
            LanguageTag,
            spoken_tag_text,
        )

        for code in languages:
            text = spoken_tag_text(code) or language_name(code)
            if not text:
                continue
            tag = LanguageTag(code, text, self)
            tag.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
            self._head_row.addWidget(tag, 0, Qt.AlignmentFlag.AlignVCenter)
            self.language_tags.append(tag)

    def show_row(
        self,
        session_id: str,
        title: str,
        meta: str,
        accessible: str,
        *,
        languages: tuple[str, ...] = (),
    ) -> None:
        self.session_id = session_id
        self.title_label.setText(title)
        self._set_languages(languages)
        self.meta_label.setText(meta or " ")
        self.setAccessibleName(accessible)
        self.show()

    def clear_row(self) -> None:
        self.session_id = None
        self._set_languages(())
        self.hide()


# -- Home ------------------------------------------------------------------------------


class HomePage(Page):
    """Home: the state, what's captioned, the caption windows' commands,
    and feedback."""

    listen_here_wanted = Signal()
    crash_report_wanted = Signal()
    start_with_windows_answered = Signal(bool)
    """The learner's answer to "Start Polyglotic with Windows?"."""
    sign_in_wanted = Signal()
    get_plus_wanted = Signal()
    upgrade_wanted = Signal()
    review_consent_wanted = Signal()
    """Plus ended: "Get Plus" (`main` opens Account's address)."""
    reset_positions_wanted = Signal()
    level_wanted = Signal()
    """The level line's Set your level."""
    add_language_wanted = Signal()
    level_dismissed = Signal()
    """The level line's Not now: never shown again."""
    join_wanted = Signal()
    """Join windows, or Separate windows while they're joined."""
    restart_wanted = Signal()
    """The update card's Restart now: `main` quits and installs it (299)."""
    update_later = Signal()
    """The update card's Later: not asked again until the next start."""
    download_anyway_wanted = Signal()
    """The update card's Download anyway, on a metered connection (345)."""
    open_app_folder_wanted = Signal()
    """The not-writable card's Open folder: `main` opens the folder holding
    this copy so the learner can move it to ~/Applications (640)."""
    open_last_session = Signal(str)
    """A History-backed Recent session row was clicked: open that session ID."""
    review_just_ended = Signal(str)
    """Review was clicked on the Just ended summary at the top of Recent."""
    open_history_wanted = Signal()
    """All of History was clicked: open the History page."""
    live_context_tick = Signal()
    """Elapsed-duration refresh tick while Home is visible with a live session."""

    def __init__(
        self,
        picker: PickerView,
        pause: QAction,
        lock: QAction,
        hide: QAction,
        colours: Sequence[str],
        sound: SoundView | None = None,
    ) -> None:
        """`pause`, `lock` and `hide`: today's commands (the tray's and the
        hotkeys' too); `colours`: the colours an app's label can have."""
        super().__init__(_tr("Home"))
        self.content.setSpacing(PANEL_GAP)
        self.picker = picker
        self.state = StateCard(pause)
        self.state.sign_in.clicked.connect(self.sign_in_wanted)
        self.state.get_plus.clicked.connect(self.get_plus_wanted)
        self.state.upgrade.clicked.connect(self.upgrade_wanted)
        self.state.review_consent.clicked.connect(self.review_consent_wanted)
        self.state.column.setContentsMargins(0, 0, 0, 0)
        self.sound = SoundCard(sound) if sound is not None else None
        speech_control = self.sound.my_speech if self.sound is not None else None
        self.picker_card = PickerCard(picker, colours, speech_control)
        self.picker_card.captioning.column.insertWidget(1, self.state)
        self.content.addWidget(self.picker_card)
        self._add_alpha_notice()

        self._last_session_id: str | None = None
        self._just_ended: JustEndedSession | None = None
        self.last_session = Card()
        self.last_session.setObjectName("home.last_session")
        self.last_session.setProperty("homePanel", True)
        self.recent_sessions = self.last_session
        recent_head = QHBoxLayout()
        recent_head.setContentsMargins(0, 0, 0, 0)
        recent_head.setSpacing(8)
        self.recent_title = label(_tr("Recent"), "CardTitle")
        recent_head.addWidget(self.recent_title, 1)
        self.all_history = _wrap_button(_tr("All of History"), "ghost")
        self.all_history.setObjectName("home.recent.all_history")
        self.all_history.clicked.connect(self.open_history_wanted)
        recent_head.addWidget(self.all_history)
        self.last_session.add(recent_head)
        self.just_ended = QFrame()
        self.just_ended.setObjectName("home.just_ended")
        self.just_ended.setProperty("banner", True)
        just_ended_row = QHBoxLayout(self.just_ended)
        just_ended_row.setContentsMargins(12, 8, 12, 8)
        just_ended_row.setSpacing(8)
        self.just_ended_summary = label("", "RowTitle", wrap=True, copyable=False)
        self.just_ended_summary.setObjectName("home.just_ended.summary")
        just_ended_row.addWidget(self.just_ended_summary, 1)
        self.just_ended_review = _wrap_button(_tr("Review"))
        self.just_ended_review.setObjectName("home.just_ended.review")
        self.just_ended_review.clicked.connect(self._open_just_ended_review)
        just_ended_row.addWidget(self.just_ended_review)
        self.just_ended.hide()
        self.last_session.add(self.just_ended)
        recent_list = self._recent_list = QVBoxLayout()
        recent_list.setContentsMargins(0, 0, 0, 0)
        recent_list.setSpacing(6)
        first = _RecentSessionRow("home.last_session.open", self.open_last_session.emit)
        first.hide()
        recent_list.addWidget(first)
        self.recent_rows = [first]
        self.last_session_button = first
        self.last_session_title = first.title_label
        self.last_session_meta = first.meta_label
        self.last_session.add(recent_list)
        self.last_session.hide()
        self.picker_card.column.insertWidget(1, self.last_session)
        QWidget.setTabOrder(self.picker_card.apps_again, self.all_history)
        QWidget.setTabOrder(self.all_history, self.just_ended_review)
        QWidget.setTabOrder(self.just_ended_review, first)

        # the level, which the first run doesn't ask (polyglotic-hq 293):
        # one quiet line under the state until it's set or put off
        self.level_line = QWidget()
        self.level_line.setObjectName("home.level")
        level = Flow(self.level_line, spacing=8)
        level.setContentsMargins(4, 0, 0, 0)
        self.level_note = label(
            _tr("Set your level so we know which words to explain"), "Dim", wrap=True
        )
        level.addWidget(self.level_note)
        self.set_level = _wrap_button(_tr("Set your level"))
        self.set_level.setObjectName("home.level.set")
        self.set_level.clicked.connect(self.level_wanted)
        self.add_language = _wrap_button(_tr("Add a language"))
        self.add_language.setObjectName("home.add_language")
        self.add_language.clicked.connect(self.add_language_wanted)
        not_now = _wrap_button(_tr("Not now"), "quiet")
        not_now.setObjectName("home.level.not_now")
        not_now.clicked.connect(self.level_line.hide)
        not_now.clicked.connect(self.level_dismissed)
        level.addWidget(self.set_level)
        level.addWidget(self.add_language)
        level.addWidget(not_now)
        self.level_line.hide()
        self.content.addWidget(self.level_line)

        # an update downloaded (polyglotic-hq 299): a quiet card under the
        # state, never a window of its own over a game or a call - framed as
        # a card: the stylesheet draws one by its object name, `Card`, so
        # it keeps it (361: named "home.update" it lost its frame beside
        # What's new's)
        self.update_card = Card()
        row = QHBoxLayout()
        row.setSpacing(8)
        self.update_title = label("", "RowTitle", wrap=True)
        row.addWidget(self.update_title, 1)
        restart = _button(_tr("Restart now"))
        restart.setObjectName("home.update.restart")
        restart.clicked.connect(self.restart_wanted)
        self.update_restart = restart
        # on a metered connection, nothing downloads by itself (345)
        self.download_anyway = _button(_tr("Download anyway"))
        self.download_anyway.setObjectName("home.update.download_anyway")
        self.download_anyway.clicked.connect(self._downloading)
        self.download_anyway.clicked.connect(self.download_anyway_wanted)
        later = _button(_tr("Later"), "quiet")
        later.setObjectName("home.update.later")
        later.clicked.connect(self.update_card.hide)
        later.clicked.connect(self.update_later)
        row.addWidget(restart)
        row.addWidget(self.download_anyway)
        row.addWidget(later)
        self.update_card.add(row)
        self.whats_new: list[QLabel] = []
        for _ in range(2):  # what's new: the release notes' first two lines
            line = label("", "Dim", wrap=True)
            self.update_card.add(line)
            self.whats_new.append(line)
        self.update_then = label("", "Faint", wrap=True)
        self.update_card.add(self.update_then)
        self.update_card.hide()
        self.content.addWidget(self.update_card)

        # an AppImage in a folder the learner can't change (polyglotic-hq 640):
        # shown instead of failing silently in the log, with Open folder
        self.not_writable_card = Card()
        self.not_writable_card.setObjectName("Card")
        not_writable_row = QHBoxLayout()
        not_writable_row.setSpacing(8)
        self.not_writable_notice = label(not_writable_notice(), wrap=True)
        self.not_writable_notice.setObjectName("home.update.not_writable_notice")
        not_writable_row.addWidget(self.not_writable_notice, 1)
        self.open_app_folder = _button(open_folder_label())
        self.open_app_folder.setObjectName("home.update.open_folder")
        self.open_app_folder.clicked.connect(self.open_app_folder_wanted)
        not_writable_row.addWidget(self.open_app_folder)
        self.not_writable_card.add(not_writable_row)
        self.not_writable_card.hide()
        self.content.addWidget(self.not_writable_card)

        self.moved = Card()
        self.moved.setObjectName("Card")
        moved = QHBoxLayout()
        moved.addWidget(label(_tr("Listening moved to another device."), wrap=True), 1)
        listen_here = _button(_tr("Listen here"))
        listen_here.setObjectName("home.listen_here")
        listen_here.clicked.connect(self.listen_here_wanted)
        moved.addWidget(listen_here)
        self.moved.add(moved)
        self.moved.hide()
        self.content.addWidget(self.moved)

        windows = Card(_tr("Caption windows"))
        windows.setProperty("homePanel", True)
        buttons = Flow()  # onto two lines where the room runs out (354)
        self.lock = _bound(_tr("Lock all"), lock)
        self.lock.setObjectName("home.lock_all")
        self.hide_all = _bound(_tr("Hide all"), hide)
        self.hide_all.setObjectName("home.hide_all")
        self._hotkeys = (pause, lock, hide)
        for action in self._hotkeys:  # one that doesn't work goes unnamed (400)
            action.changed.connect(self._show_hotkeys)
        self._show_hotkeys()
        self.join = _button(_tr("Join windows"))
        self.join.setObjectName("home.join")
        self.join.clicked.connect(self.join_wanted)
        self.show_joined(False, 0)
        reset = _button(_tr("Reset positions"))
        reset.setObjectName("home.reset_positions")
        reset.clicked.connect(self.reset_positions_wanted)
        for each in (self.lock, self.hide_all, self.join, reset):
            buttons.addWidget(each)
        windows.add(buttons)
        windows.column.addStretch(1)
        if self.sound is not None:
            self.sound.setProperty("homePanel", True)
            self.content.addWidget(HomePanelPair(self.sound, windows))
        else:
            self.content.addWidget(windows)
        self.feedback = Flow(spacing=4)
        self.content.addLayout(self.feedback)
        self.content.addStretch(1)

        self._state = HomeState()
        self._looking = QTimer(self, interval=REFRESH_MS)
        self._looking.timeout.connect(picker.refresh)
        self._live_timer = QTimer(self, interval=LIVE_CONTEXT_TICK_MS.value)
        self._live_timer.timeout.connect(self.live_context_tick)
        stop_live_watch = picker.subscribe(self._sync_live_timer)
        self.destroyed.connect(lambda *_: stop_live_watch())
        self.show_state(self._state)

    def _add_alpha_notice(self) -> None:
        """The alpha's end, under the state (polyglotic-hq 1353, 2064): its
        Sign in and Upgrade are Home's own."""
        self.alpha_notice = AlphaNotice()
        self.alpha_notice.sign_in_wanted.connect(self.sign_in_wanted)
        self.alpha_notice.upgrade_wanted.connect(self.upgrade_wanted)
        self.content.addWidget(self.alpha_notice)

    def _show_hotkeys(self) -> None:
        """Lock all's and Hide all's tips, the paused line and a hidden
        window's tip name a hotkey only while it works (polyglotic-hq 400:
        398's preview build registers none, and they said "Ctrl+Alt+L")."""
        pause, lock, hide = (
            own_hotkey(action, letter)
            for action, letter in zip(self._hotkeys, "PLH", strict=True)
        )
        self.lock.setToolTip(hotkeys_here(_tr("Ctrl+Alt+L")) if lock else "")
        self.hide_all.setToolTip(hotkeys_here(_tr("Ctrl+Alt+H")) if hide else "")
        self.state.show_pause_key(pause)
        self.picker_card.show_hide_key(hide)

    def show_joined(self, joined: bool, windows: int) -> None:
        """Join windows - with 2 caption windows or more - or, while
        they're joined, Separate windows (109's 2a)."""
        self.join.setText(_tr("Separate windows") if joined else _tr("Join windows"))
        self.join.setEnabled(joined or windows >= 2)
        self.join.setToolTip(
            _tr("Each caption window back at its own place")
            if joined
            else _tr("The caption windows as one, a column each")
            if windows >= 2
            else _tr("With two apps or more")
        )

    def show_level_line(self, shown: bool, *, add_language: bool = False) -> None:
        """The quiet line asking for the learner's level - words are
        estimated at a middle one until it's set (polyglotic-hq 293)."""
        self.level_note.setText(
            _tr("Add a language for lookups and unknown-word marks.")
            if add_language
            else _tr("Set your level so we know which words to explain")
        )
        self.set_level.setVisible(not add_language)
        self.add_language.setVisible(add_language)
        self.level_line.setVisible(shown or add_language)

    def show_update(
        self,
        version: str | None,
        whats_new: Sequence[str] = (),
        metered_size: int | None = None,
    ) -> None:
        """The update card: `version` downloaded and ready to restart into,
        with what's new in its notes' words (up to two lines; English, as
        the notes are) - or, None, no card (polyglotic-hq 299). With
        `metered_size` (its bytes, 0 if not known), it's found but not
        downloaded, the connection being metered: how big it is, and
        Download anyway instead of Restart now (polyglotic-hq 345)."""
        self.update_card.setVisible(version is not None)
        if version is None:
            return
        held = metered_size is not None
        if not held:
            if on_linux():
                title = update_ready_linux()
                then = _tr("Or later: it applies when you quit Polyglotic.")
                self.update_restart.setText(quit_now_label())
            else:
                title = _tr("Version {version} is ready. Restart to install it.")
                then = _tr("Or later: it installs the next time Polyglotic starts.")
                self.update_restart.setText(_tr("Restart now"))
        else:
            title = (
                _tr("Version {version} is available: {size} MB to download.")
                if metered_size
                else _tr("Version {version} is available.")
            )
            then = _tr(
                "Your connection is metered, so it isn't downloaded by itself. "
                "It is once you're on a connection that isn't."
            )
        self.update_title.setText(
            title.format(version=version, size=megabytes(metered_size or 0))
        )
        self.update_then.setText(then)
        self.update_restart.setVisible(not held)
        self.download_anyway.setVisible(held)
        self.download_anyway.setEnabled(True)
        for line, text in zip(
            self.whats_new, [*whats_new, "", ""][: len(self.whats_new)], strict=True
        ):
            line.setText(f"• {text}" if text else "")
            line.setVisible(bool(text))

    def show_update_not_writable(self, shown: bool) -> None:
        """Home's quiet card when the app's folder can't be written to
        (e.g. a Linux AppImage in /opt): tells the learner to move it to
        ~/Applications and offers Open folder (polyglotic-hq 640)."""
        self.not_writable_card.setVisible(shown)

    def _downloading(self) -> None:
        """Download anyway, clicked: it says so until the download ends -
        the card then offers Restart now, or Download anyway again."""
        self.download_anyway.setEnabled(False)
        self.update_then.setText(_tr("Downloading. This can take a few minutes."))

    def show_state(self, state: HomeState) -> None:
        self._state = state
        self.state.show_state(state)
        self.moved.setVisible(state.connection is ListeningState.MOVED)
        if (
            state.connection is ListeningState.LISTENING
            and self._just_ended is not None
        ):
            self.show_just_ended(None)

    def offer_crash_report(self, at_start: bool) -> None:
        """Polyglotic hit an error nothing caught last time: a quiet card
        under the state, offering once to send a report (today's)."""
        card = Card()
        card.setObjectName("Card")
        text = label(
            _tr("Polyglotic couldn't start last time.")
            if at_start
            else _tr("Polyglotic ran into an error last time."),
            wrap=True,
        )
        row = QHBoxLayout()
        row.addWidget(text, 1)
        send = _button(_tr("Send a report…"))
        send.setObjectName("home.crash.send")
        no = _button(_tr("No thanks"), "quiet")
        no.setObjectName("home.crash.dismiss")
        row.addWidget(send)
        row.addWidget(no)
        card.add(row)
        card.add(
            label(
                _tr(
                    "The report can include the app's log, which records what went "
                    "wrong - never what you heard or said. You see it before it's sent."
                ),
                "Faint",
                wrap=True,
            )
        )
        send.clicked.connect(card.hide)
        send.clicked.connect(self.crash_report_wanted)
        no.clicked.connect(card.hide)
        self.content.insertWidget(2, card)  # under the state

    def _open_just_ended_review(self) -> None:
        if self._just_ended is not None:
            self.review_just_ended.emit(self._just_ended.session_id)

    @property
    def just_ended_session_id(self) -> str | None:
        return self._just_ended.session_id if self._just_ended is not None else None

    def show_just_ended(self, summary: JustEndedSession | None) -> None:
        """Show or clear the just-ended session summary at the top of Recent."""
        self._just_ended = summary
        if summary is None:
            self.just_ended.hide()
            if not any(slot.session_id for slot in self.recent_rows):
                self.last_session.hide()
            self.picker_card.set_has_recent_sessions(self._last_session_id is not None)
            return
        #: Summary at the top of Home's Recent after a session ends on window close or Stop.
        text = _tr("Just ended · {saved} · {new_words}").format(
            saved=_trn("%n saved", summary.saved_count),
            new_words=_trn("%n new word(s)", summary.new_word_count),
        )
        self.just_ended_summary.setText(text)
        self.just_ended.show()
        self.last_session.show()
        self.picker_card.set_has_recent_sessions(True)

    def show_last_session(
        self,
        header: SessionHeader | None,
        *,
        now: datetime | None = None,
        zone: QTimeZone | None = None,
    ) -> None:
        """Show one History-backed session row, or hide Recent when absent."""
        self.show_recent_sessions(
            (header,) if header is not None else (), now=now, zone=zone
        )

    @property
    def has_recent_sessions(self) -> bool:
        """Whether Recent currently displays at least one History session."""
        return self._last_session_id is not None or self._just_ended is not None

    def show_recent_sessions(
        self,
        headers: Sequence[SessionHeader],
        *,
        now: datetime | None = None,
        zone: QTimeZone | None = None,
    ) -> None:
        """Show up to the newest three History sessions in reusable slots."""
        rows = recent_session_rows(headers)
        if not rows:
            self._last_session_id = None
            for slot in self.recent_rows:
                slot.clear_row()
            self.last_session.setVisible(self._just_ended is not None)
            self.picker_card.set_has_recent_sessions(self._just_ended is not None)
            return
        self._last_session_id = rows[0].session_id
        self.picker_card.set_has_recent_sessions(True)
        for index in range(len(self.recent_rows), len(rows)):
            slot = _RecentSessionRow(
                f"home.recent.open.{index}", self.open_last_session.emit
            )
            self._recent_list.addWidget(slot)
            QWidget.setTabOrder(self.recent_rows[-1], slot)
            self.recent_rows.append(slot)
        active_zone = zone or QTimeZone.systemTimeZone()
        ref_now = now or datetime.now(UTC)
        for index, slot in enumerate(self.recent_rows):
            if index >= len(rows):
                slot.clear_row()
                continue
            row = rows[index]
            title = row.title or _tr("Untitled")
            time_text = self._format_session_time(row.started_at, ref_now, active_zone)
            minutes = session_duration_minutes(row)
            length = format_duration(minutes * 60) if minutes > 0 else ""
            word_count = row.new_word_count
            counts = tuple(
                part
                for part in (
                    _trn("%n saved", row.saved_count) if row.saved_count else "",
                    #: Words saved during the session. Each grouped session counts separately.
                    _trn("%n saved word(s)", word_count) if word_count else "",
                )
                if part
            )
            meta = " · ".join(
                part for part in (time_text, length, row.app, *counts) if part
            )
            slot.show_row(
                row.session_id,
                title,
                meta,
                _tr("Open recent session: {title}").format(title=title),
                languages=row.languages,
            )
        self.last_session.show()

    @staticmethod
    def _format_session_time(started_at: str, now: datetime, zone: QTimeZone) -> str:
        try:
            started = datetime.fromisoformat(started_at)
        except ValueError:
            return ""
        locale = QLocale()
        local = QDateTime.fromSecsSinceEpoch(
            int(started.astimezone(UTC).timestamp()), zone
        )
        today = QDateTime.fromSecsSinceEpoch(
            int(now.astimezone(UTC).timestamp()), zone
        ).date()
        clock = locale.toString(local.time(), QLocale.FormatType.ShortFormat)
        if local.date() == today:
            return _tr("Today · {time}").format(time=clock)
        if local.date() == today.addDays(-1):
            return _tr("Yesterday · {time}").format(time=clock)
        date = locale.toString(local.date(), QLocale.FormatType.ShortFormat)
        return f"{date} · {clock}"

    def offer_start_with_windows(self) -> None:
        """After a good session, once: a quiet card under the state asking
        whether to start with Windows - off unless they say yes
        (polyglotic-hq 176). On a Mac, whether to open at login (428)."""
        card = Card()
        card.setObjectName("Card")
        row = QHBoxLayout()
        row.addWidget(
            label(
                pc_mac_or_linux(
                    _tr("Start Polyglotic with Windows?"),
                    _tr("Open Polyglotic when you log in?"),
                    _tr("Start Polyglotic when you sign in?"),  # Linux (571)
                ),
                "RowTitle",
                wrap=True,
            ),
            1,
        )
        yes = _button(
            pc_mac_or_linux(
                _tr("Start with Windows"), _tr("Open at login"), _tr("Start at sign-in")
            )
        )
        yes.setObjectName("home.startup.yes")
        no = _button(_tr("Not now"), "quiet")
        no.setObjectName("home.startup.no")
        row.addWidget(yes)
        row.addWidget(no)
        card.add(row)
        card.add(
            label(
                pc_mac_or_linux(
                    _tr(
                        "It waits in the tray, so captions are a click away when "
                        "you play or watch. Windows' Startup apps can turn it off."
                    ),
                    # a Mac opens a login item with its window: not "waits" (428)
                    _tr(
                        "It opens when you log in, so captions are a click away "
                        "when you play or watch. Login Items in System Settings "
                        "can turn it off."
                    ),
                    # Linux: an autostart entry; not every desktop lists them
                    # (GNOME needs Tweaks), so Polyglotic's own Settings (571)
                    _tr(
                        "It starts when you sign in, so captions are a click away "
                        "when you play or watch. You can turn it off in Settings."
                    ),
                ),
                "Faint",
                wrap=True,
            )
        )
        for button, answer in ((yes, True), (no, False)):
            button.clicked.connect(card.hide)
            button.clicked.connect(
                lambda _=False, a=answer: self.start_with_windows_answered.emit(a)
            )
        self.content.insertWidget(2, card)  # under the state
        self.startup_card = card

    def add_feedback(self, *actions: QAction) -> None:
        """The quiet line at the bottom: something wrong, or an idea?"""
        self.feedback.addWidget(label(_tr("Something wrong, or an idea?"), "Faint"))
        for action in actions:
            button = QToolButton()
            button.setDefaultAction(action)
            button.setProperty("kind", "ghost")
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            self.feedback.addWidget(button)

    def _sync_live_timer(self) -> None:
        should_run = self.isVisible() and self.picker_card.has_live_rows
        if should_run and not self._live_timer.isActive():
            self._live_timer.start()
        elif not should_run and self._live_timer.isActive():
            self._live_timer.stop()

    def showEvent(self, event: QShowEvent) -> None:
        super().showEvent(event)
        self.picker.refresh()
        self._looking.start()
        self._sync_live_timer()
        if self.picker_card.has_live_rows:
            self.live_context_tick.emit()

    def hideEvent(self, event: QHideEvent) -> None:
        self._looking.stop()
        self._live_timer.stop()
        super().hideEvent(event)
