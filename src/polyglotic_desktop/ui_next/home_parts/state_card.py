"""StateCard widget and listening/unreachable status text for Home."""

from __future__ import annotations

import time
from collections.abc import Callable, Sequence
from dataclasses import replace
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QAction
from PySide6.QtWidgets import QApplication, QPushButton, QToolButton, QWidget

from polyglotic_desktop.os_words import hotkeys_here, pc_mac_or_linux, pc_or_mac
from polyglotic_desktop.ui_next.home_parts.widgets import (
    MAINTENANCE_CHECK_MS,
    NOTICE_ON_HOME_MS,
    TICK_MS,
    make_button,
)
from polyglotic_desktop.ui_next.kit import form, maintenance, style
from polyglotic_desktop.ui_next.kit.controls import Flow, StatusDot, label, page_button
from polyglotic_desktop.ui_next.kit.languages import in_sentence, shown_name
from polyglotic_desktop.ui_next.lookup_card import dictionary_out
from polyglotic_desktop.ui_next.plan import get_plus_text
from polyglotic_desktop.ui_next.views.caption_window import Notice, minutes_used_up
from polyglotic_desktop.ui_next.views.home import (
    Action,
    Detail,
    HomeState,
    StateLine,
    Title,
    state_line,
)

if TYPE_CHECKING:
    from polyglotic_desktop.core.listening.maintenance import Maintenance
    from polyglotic_desktop.ports.dictionary import DictionaryProblem
    from polyglotic_desktop.ports.learning import SetAsideLearningData


def _tr(text: str) -> str:
    return QApplication.translate("Home", text)


def _trn(text: str, n: int) -> str:
    return QApplication.translate("Home", text, None, n)


def learning_set_aside_notice(aside: SetAsideLearningData) -> str:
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


def not_writable_notice() -> str:
    return pc_or_mac(
        _tr(
            "Polyglotic can't update itself in this folder. Move it to your "
            "Applications folder (~/Applications) and start it from there."
        ),
        _tr(
            "Polyglotic can't update itself here. Move it to Applications "
            "and open it from there."
        ),
    )


def open_folder_label() -> str:
    return pc_or_mac(_tr("Open folder"), _tr("Move to Applications and update"))


def quit_now_label() -> str:
    return _tr("Quit now")


def server_status_text() -> str:
    return _tr("Server status")


def sign_in_needed(email: bool = True) -> str:
    return (
        _tr("sign in with your email to listen")
        if email
        else _tr("you need a code from us: an invite, or the one in your Plus email")
    )


UPDATE_DETAILS: dict[Detail, Callable[[], str]] = {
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
    Detail.UPDATE_FROM_STORE: lambda: _tr(
        "the Microsoft Store updates this copy - open the Store, go to Library "
        "and choose Get updates"
    ),
}


def make_unreachable_details(
    date_fn: Callable[[], str],
) -> dict[Detail, Callable[[], str]]:
    return {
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
        Detail.SET_THE_CLOCK: lambda: pc_mac_or_linux(
            _tr(
                "this PC says it's {date}, which can't be right. Turn on Set time "
                "automatically in Windows' Settings, Time & language, Date & time, "
                "then choose Sync now"
            ),
            _tr(
                "this Mac says it's {date}, which can't be right. Turn on Set time and "
                "date automatically in System Settings, General, Date & Time"
            ),
            _tr(
                "this PC says it's {date}, which can't be right. Turn on automatic date "
                "and time in your desktop's settings, under Date & Time"
            ),
        ).format(date=date_fn()),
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


def format_detail(
    detail: Detail,
    arg: object,
    unreachable_details: dict[Detail, Callable[[], str]],
    pause_key: bool = True,
    *,
    email_sign_in: bool = True,
) -> str:
    if detail is Detail.RESUME:
        if not pause_key:
            return pc_mac_or_linux(
                _tr("resume here or from the tray"),
                _tr("resume here or from the menu bar"),
                _tr("resume here"),
            )
        return hotkeys_here(
            pc_mac_or_linux(
                _tr("resume with Ctrl+Alt+P, or from the tray"),
                _tr("resume with Ctrl+Alt+P, or from the menu bar"),
                _tr("resume with Ctrl+Alt+P, or here"),
            )
        )
    if detail is Detail.WINDOWS_PAUSED:
        return _trn(
            "every caption window hidden over %n minute(s) - show them to carry on",
            arg if isinstance(arg, int) else 0,
        )
    if detail is Detail.SIGN_IN:
        return sign_in_needed(email_sign_in)
    if detail is Detail.NOTHING_CHOSEN:
        return _tr("nothing is captioned yet")
    if detail is Detail.HELP_CHECKS:
        return _tr("Help can check what's wrong")
    if detail is Detail.START_AGAIN:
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
        return _tr("trying again in {seconds} s").format(seconds=arg)
    if detail is Detail.CAPTIONS_IN:
        codes = (
            arg
            if isinstance(arg, Sequence) and not isinstance(arg, str | bytes)
            else ()
        )
        return in_sentence(
            _tr("captions in {languages}"),
            languages=[shown_name(str(code)) for code in codes],
        )
    if detail is Detail.ORIGINAL_ONLY:
        return _tr("captions without translation")
    if detail in UPDATE_DETAILS:
        return UPDATE_DETAILS[detail]()
    if detail in unreachable_details:
        return unreachable_details[detail]()
    if detail is Detail.WORDS_STAY:
        return (
            _tr(
                "captions have stopped. Your words, lookups and transcripts stay - "
                "get Plus to listen again"
            )
            if bool(arg)
            else _tr(
                "captions have stopped. Your words and lookups stay - get Plus to "
                "listen again"
            )
        )
    return _tr("your speech not captioned")


def _primary_action(
    text: str, object_name: str | None = None, *, min_width: int | None = None
) -> QPushButton:
    button = make_button(text, "primary", name=object_name or "")
    if min_width is not None:
        button.setMinimumWidth(style.px(min_width))
    button.hide()
    return button


class StateCard(QWidget):
    """Home's status row: banner, listening state dot/details, and primary action."""

    _title_fn: Callable[[Title], str]
    _detail_fn: Callable[[Detail, object, bool, bool], str]
    _clock_wrong_fn: Callable[[], str]
    _status_page_url: str
    _is_maintenance_fn: Callable[[object], bool]
    _now_fn: Callable[[], datetime] = staticmethod(lambda: datetime.now(UTC))

    def __init__(
        self,
        pause: QAction,
        clock: Callable[[], float] = time.monotonic,
        wall_clock: Callable[[], datetime] | None = None,
    ) -> None:
        super().__init__()
        column = form.column(self, spacing=10)
        self._clock = clock
        self._wall_clock = wall_clock or type(self)._now_fn
        self._state = HomeState()

        self.notice = form.note("", role="Banner", hidden=True)
        self.capture_problem = form.note("", role="Banner", hidden=True)
        settings_label = QApplication.translate("Settings", "Open System Settings")
        self.capture_settings = page_button(
            settings_label,
            "x-apple.systempreferences:com.apple.preference.security?Privacy_ScreenCapture",
            "home.system_audio_settings",
        )
        self.capture_settings.setToolTip(settings_label)
        self.capture_settings.hide()
        form.fill(column, self.notice, self.capture_problem, self.capture_settings)

        self._brief: str | None = None
        self._minutes_used = self._failing = self._unstable = False
        self._clock_off: str | None = None
        self._email_sign_in = self._transcripts_kept = self._pause_key = True
        self._dictionary: str | None = None
        self._learning: str | None = None
        self._maintenance: Maintenance | None = None
        self._maintenance_check = QTimer(self, interval=MAINTENANCE_CHECK_MS)
        self._maintenance_check.timeout.connect(self._show_banner)

        row = Flow(spacing=14)
        self.dot = StatusDot(size=14)
        row.addWidget(self.dot)
        self.title_label = form.note("", "StateTitle", "StateTitle")
        self.detail = label("", "Dim", wrap=True)
        self.minutes = form.note("", role="Faint", hidden=True)
        self.plan = form.note("", "home.plan", "Faint", hidden=True)
        self._plus_ended = False
        row.add_layout(
            form.fill(
                form.column(spacing=2),
                self.title_label,
                self.detail,
                self.minutes,
                self.plan,
            ),
            1,
        )

        self.pause = form.named(QToolButton(), kind="quiet")
        self.pause.setDefaultAction(pause)
        self.pause.setCursor(Qt.CursorShape.PointingHandCursor)
        self.pause.setMinimumWidth(style.px(110))
        self.pause.hide()
        self.sign_in = _primary_action(_tr("Sign in"), "home.sign_in", min_width=110)
        self.get_plus = _primary_action(get_plus_text(), "home.get_plus", min_width=110)
        self.upgrade = _primary_action(_tr("Upgrade"), "home.upgrade")
        self.review_consent = _primary_action(_tr("Review consent"))
        self.status_page = form.named(
            page_button(
                server_status_text(), type(self)._status_page_url, "home.status_page"
            ),
            kind="ghost",
        )
        self.status_page.hide()
        self._action_buttons = (
            (self.pause, Action.PAUSE),
            (self.sign_in, Action.SIGN_IN),
            (self.get_plus, Action.GET_PLUS),
            (self.upgrade, Action.UPGRADE),
            (self.review_consent, Action.REVIEW_CONSENT),
        )
        for button, _ in self._action_buttons:
            row.addWidget(button)
        row.addWidget(self.status_page)
        column.addLayout(row)

        self._notice_timer = QTimer(self, singleShot=True, interval=NOTICE_ON_HOME_MS)
        self._notice_timer.timeout.connect(lambda: self.set_notice(None))
        self._tick = QTimer(self, interval=TICK_MS)
        self._tick.timeout.connect(self.tick)
        self._bound = (
            form.Bound[tuple[StateLine, str, str]]()
            .on(lambda v: v[0].tone.value, self.dot.set_token)
            .on(lambda v: v[0].pulse, self.dot.set_pulsing)
            .on(lambda v: v[1], self.title_label.setText)
            .on(lambda v: v[2], self.detail.setText)
            .on(lambda v: v[0].action, self._set_action)
            .on(lambda v: v[0].status_page, self.status_page.setVisible)
            .on(
                lambda v: any(d is Detail.RETRY_IN for d, _ in v[0].details),
                lambda on: self._tick.start() if on else self._tick.stop(),
            )
        )

    def _set_action(self, action: Action | None) -> None:
        for button, wanted in self._action_buttons:
            button.setVisible(action is wanted)

    def _sync_plan(self) -> None:
        self.plan.setVisible(bool(self.plan.text()) and not self._plus_ended)

    def show_state(self, state: HomeState) -> None:
        said, self._state = self._state.unreachable, state
        self.tick()
        if state.unreachable != said:
            self._show_banner()

    def show_pause_key(self, works: bool) -> None:
        if works != self._pause_key:
            self._pause_key = works
            self.tick()

    def use_email_sign_in(self, available: bool) -> None:
        self._email_sign_in = available
        self.tick()

    def set_transcripts_kept(self, kept: bool) -> None:
        self._transcripts_kept = kept
        self.tick()

    def tick(self) -> None:
        line = state_line(replace(self._state, failing=self._failing), self._clock())
        title = (
            maintenance.state_title(self._maintenance, self._wall_clock())
            if line.title is Title.MAINTENANCE
            else type(self)._title_fn(line.title)
        )
        detail = " · ".join(
            type(self)._detail_fn(
                d,
                self._transcripts_kept if d is Detail.WORDS_STAY else arg,
                self._pause_key,
                self._email_sign_in,
            )
            for d, arg in line.details
        )
        self._bound.show((line, title, detail))
        self._plus_ended = line.title is Title.PLUS_ENDED
        self._sync_plan()

    def show_capture_problem(self, text: str) -> None:
        form.say(self.capture_problem, text)
        self.capture_settings.setVisible(bool(text))

    def set_notice(self, text: str | None) -> None:
        self._brief = text or None
        if text:
            self._notice_timer.start()
        self._show_banner()

    def _show_banner(self) -> None:
        text = self._brief
        unstable = self._unstable and self._state.unreachable is None
        if self._failing or (text is None and (self._minutes_used or unstable)):
            from polyglotic_desktop.ui_next.caption_window import notice_text

            notice = (
                Notice.FAILING
                if self._failing
                else Notice.MINUTES_USED
                if self._minutes_used
                else Notice.UNSTABLE
            )
            text = notice_text(notice, None)
        if text is None and not type(self)._is_maintenance_fn(self._state.unreachable):
            text = maintenance.banner(self._maintenance, self._wall_clock())
        text = text or self._clock_off or self._dictionary or self._learning
        form.say(self.notice, text or "")

    def set_maintenance(self, window: Maintenance | None) -> None:
        self._maintenance = window
        if window is None:
            self._maintenance_check.stop()
        elif not self._maintenance_check.isActive():
            self._maintenance_check.start()
        self._show_banner()
        self.tick()

    def set_failing(self, failing: bool) -> None:
        self._failing = failing
        self._show_banner()
        self.tick()

    def set_unstable(self, unstable: bool) -> None:
        self._unstable = unstable
        self._show_banner()

    def set_plan(self, text: str | None) -> None:
        self.plan.setText(text or "")
        self._sync_plan()

    def set_minutes(self, used: float, left: float | None) -> None:
        self.minutes.setText(
            _tr("Minutes captioned this month: {used}").format(used=int(used))
            if left is None
            else _tr("Minutes this month: {used} of {total}").format(
                used=int(used), total=int(used + left)
            )
        )
        self.minutes.show()
        if (used_up := minutes_used_up(left)) != self._minutes_used:
            self._minutes_used = used_up
            self._show_banner()

    def set_dictionary_out(
        self, problem: DictionaryProblem | None, chinese: bool
    ) -> None:
        if problem is None:
            self._dictionary = None
        else:
            what, fix = dictionary_out(problem, chinese)
            self._dictionary = _tr("{problem}. {fix}").format(problem=what, fix=fix)
        self._show_banner()

    def set_clock_looks_wrong(self, wrong: bool) -> None:
        self._clock_off = type(self)._clock_wrong_fn() if wrong else None
        self._show_banner()

    def set_learning_set_aside(
        self, aside: SetAsideLearningData | None, unsaved: bool = False
    ) -> None:
        self._learning = (
            learning_unsaved_notice()
            if unsaved
            else learning_set_aside_notice(aside)
            if aside
            else None
        )
        self._show_banner()
