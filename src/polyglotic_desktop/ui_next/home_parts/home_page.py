"""HomePage widget orchestrating state, picker, recent sessions, and notices."""

from __future__ import annotations

import weakref
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from PySide6.QtCore import (
    QChildEvent,
    QDateTime,
    QLocale,
    Qt,
    QTimer,
    QTimeZone,
    Signal,
)
from PySide6.QtGui import QAction, QHideEvent, QShowEvent
from PySide6.QtWidgets import QApplication, QFrame, QLabel, QToolButton, QWidget
from shiboken6 import isValid

from polyglotic_desktop.os_words import hotkeys_here, on_linux, pc_mac_or_linux
from polyglotic_desktop.ui_next.alpha_notice import AlphaNotice
from polyglotic_desktop.ui_next.exposure.home_exposure_card import HomeExposureCard
from polyglotic_desktop.ui_next.home_parts.state_card import (
    StateCard,
    not_writable_notice,
    open_folder_label,
    quit_now_label,
)
from polyglotic_desktop.ui_next.home_parts.widgets import (
    PANEL_GAP,
    REFRESH_MS,
    Page,
    _RecentSessionRow,
    bind_action_button,
    hbox,
    make_button,
    make_wrap_button,
    notice_card,
    own_hotkey,
    panel_card,
)
from polyglotic_desktop.ui_next.kit import form
from polyglotic_desktop.ui_next.kit.controls import Flow, SwitchRow, label
from polyglotic_desktop.ui_next.kit.form import Lazy, SheetParts
from polyglotic_desktop.ui_next.kit.languages import duration as format_duration
from polyglotic_desktop.ui_next.pack_row import megabytes
from polyglotic_desktop.ui_next.views.exposure import HomeExposurePulse
from polyglotic_desktop.ui_next.views.home import (
    LIVE_CONTEXT_TICK_MS,
    HomeState,
    JustEndedSession,
    ListeningState,
    PickerView,
    recent_session_rows,
    session_duration_minutes,
)
from polyglotic_desktop.ui_next.views.sound import SoundView

if TYPE_CHECKING:
    from polyglotic_desktop.ports.history import SessionHeader
    from polyglotic_desktop.ui_next.home import PickerCard


def _tr(text: str) -> str:
    return QApplication.translate("Home", text)


def _trn(text: str, n: int) -> str:
    return QApplication.translate("Home", text, None, n)


def update_ready_linux() -> str:
    """Update-ready message on Linux, where AppImage updates apply on quit."""
    return _tr(
        "Version {version} is ready. Quit and start Polyglotic again to finish updating."
    )


class HomePage(Page):
    """Home: status, caption picker, recent sessions, notices, and window controls."""

    _make_picker_card: Callable[[PickerView, Sequence[str], QWidget | None], PickerCard]
    _on_linux_fn: Callable[[], bool] = staticmethod(on_linux)

    listen_here_wanted = Signal()
    crash_report_wanted = Signal()
    start_with_windows_answered = Signal(bool)
    sign_in_wanted = Signal()
    get_plus_wanted = Signal()
    upgrade_wanted = Signal()
    review_consent_wanted = Signal()
    reset_positions_wanted = Signal()
    level_wanted = Signal()
    add_language_wanted = Signal()
    level_dismissed = Signal()
    join_wanted = Signal()
    restart_wanted = Signal()
    update_later = Signal()
    download_anyway_wanted = Signal()
    open_app_folder_wanted = Signal()
    open_recent_session = Signal(str)
    review_just_ended = Signal(str)
    open_history_wanted = Signal()
    open_progress_wanted = Signal()
    live_context_tick = Signal()

    def __init__(
        self,
        picker: PickerView,
        pause: QAction,
        lock: QAction,
        hide: QAction,
        colours: Sequence[str],
        sound: SoundView | None = None,
    ) -> None:
        super().__init__(_tr("Home"))
        self.content.setSpacing(PANEL_GAP)
        self.picker = picker
        self.state = StateCard(pause)
        self.state.sign_in.clicked.connect(self.sign_in_wanted)
        self.state.get_plus.clicked.connect(self.get_plus_wanted)
        self.state.upgrade.clicked.connect(self.upgrade_wanted)
        self.state.review_consent.clicked.connect(self.review_consent_wanted)
        self.sound = None
        speech_control: SwitchRow | None = None
        if sound is not None:
            speech_control = SwitchRow(
                QApplication.translate("SoundCard", "Show my speech in every window"),
                QApplication.translate(
                    "SoundCard",
                    "Your mic is sent for your captions only while this is on.",
                ),
                "sound.my_speech",
            )
            speech_control.switch.set_quietly(sound.value.my_speech)
            speech_control.switch.clicked.connect(
                lambda on: sound.set_my_speech(bool(on))
            )
            stop_sound = sound.subscribe(
                lambda: speech_control.switch.set_quietly(sound.value.my_speech)
            )
            self.destroyed.connect(lambda *_: stop_sound())
        self.my_speech = speech_control
        self.picker_card = type(self)._make_picker_card(picker, colours, speech_control)
        self.picker_card.captioning.column.insertWidget(1, self.state)
        self.content.addWidget(self.picker_card)
        self.exposure_card = HomeExposureCard()
        self.exposure_card.open_progress.connect(self.open_progress_wanted)
        self.exposure_card.hide()
        self.content.addWidget(self.exposure_card)
        self.alpha_notice = AlphaNotice(
            before_show=lambda: self._parts.reveal(self.alpha_notice)
        )
        self.alpha_notice.sign_in_wanted.connect(self.sign_in_wanted)
        self.alpha_notice.upgrade_wanted.connect(self.upgrade_wanted)
        self.content.addWidget(self.alpha_notice)

        self._build_recent_card()
        self._build_level_line()
        self._build_update_cards()
        self._build_windows_card(pause, lock, hide)

        self.feedback = Flow(spacing=4)
        self.content.addLayout(self.feedback)
        self.content.addStretch(1)

        lazy = (
            self.exposure_card,
            self.alpha_notice,
            self.level_line,
            self.update_card,
            self.not_writable_card,
            self.moved,
        )
        lazy_set = frozenset(lazy)

        def _always() -> list[QWidget]:
            return [
                child
                for child in self._column.children()
                if isinstance(child, QWidget) and child not in lazy_set
            ]

        def _shown(part: QWidget) -> Callable[[], bool]:
            return lambda: not part.isHidden()

        self._parts = SheetParts(
            self,
            _always,
            tuple(Lazy(part, _shown(part)) for part in lazy),
        )

        self._state = HomeState()
        self._looking = QTimer(self, interval=REFRESH_MS)
        self._looking.timeout.connect(picker.refresh)
        self._live_timer = QTimer(self, interval=LIVE_CONTEXT_TICK_MS.value)
        self._live_timer.timeout.connect(self.live_context_tick)
        # Keep HomePage free of strong listener cycles so destroyed fires.
        page_ref = weakref.ref(self)

        def _on_picker_changed() -> None:
            if (page := page_ref()) is not None and isValid(page):
                page._sync_live_timer()

        stop_live_watch = picker.subscribe(_on_picker_changed)
        self.destroyed.connect(lambda *_: stop_live_watch())
        self.show_state(self._state)

    def _build_recent_card(self) -> None:
        self._just_ended: JustEndedSession | None = None
        self.recent_sessions = form.named(panel_card(), "home.last_session")
        self.recent_title = label(_tr("Recent"), "CardTitle")
        self.all_history = make_wrap_button(
            _tr("All of History"), "ghost", "home.recent.all_history"
        )
        self.all_history.clicked.connect(self.open_history_wanted)
        recent_head = hbox(self.recent_title, 1, self.all_history, spacing=8)
        self.recent_sessions.add(recent_head)

        self.just_ended = form.named(QFrame(), "home.just_ended", banner=True)
        self.just_ended_summary = form.named(
            label("", "RowTitle", wrap=True, copyable=False), "home.just_ended.summary"
        )
        self.just_ended_review = make_wrap_button(
            _tr("Review"), name="home.just_ended.review"
        )
        self.just_ended_review.clicked.connect(self._open_just_ended_review)
        just_ended_row = hbox(
            self.just_ended_summary,
            1,
            self.just_ended_review,
            spacing=8,
            margins=(12, 8, 12, 8),
        )
        self.just_ended.setLayout(just_ended_row)
        self.just_ended.hide()
        self.recent_sessions.add(self.just_ended)

        first = _RecentSessionRow(
            "home.last_session.open", self.open_recent_session.emit
        )
        first.hide()
        self._recent_list = form.fill(form.column(spacing=6), first)
        self.recent_rows = [first]
        self.recent_sessions.add(self._recent_list)
        self.recent_sessions.hide()
        self.picker_card.column.insertWidget(1, self.recent_sessions)
        QWidget.setTabOrder(self.picker_card.apps_again, self.all_history)
        QWidget.setTabOrder(self.all_history, self.just_ended_review)
        QWidget.setTabOrder(self.just_ended_review, first)

    def _build_level_line(self) -> None:
        self.level_line = form.named(QWidget(), "home.level")
        level = Flow(self.level_line, spacing=8)
        level.setContentsMargins(4, 0, 0, 0)
        self.level_note = label(
            _tr("Set your level so we know which words to explain"), "Dim", wrap=True
        )
        self.set_level = make_wrap_button(_tr("Set your level"), name="home.level.set")
        self.set_level.clicked.connect(self.level_wanted)
        self.add_language = make_wrap_button(
            _tr("Add a language"), name="home.add_language"
        )
        self.add_language.clicked.connect(self.add_language_wanted)
        not_now = make_wrap_button(_tr("Not now"), "quiet", "home.level.not_now")
        not_now.clicked.connect(self.level_line.hide)
        not_now.clicked.connect(self.level_dismissed)
        for widget in (self.level_note, self.set_level, self.add_language, not_now):
            level.addWidget(widget)
        self.level_line.hide()
        self.content.addWidget(self.level_line)

    def _build_update_cards(self) -> None:
        self.update_restart = make_button(
            _tr("Restart now"), name="home.update.restart"
        )
        self.update_restart.clicked.connect(self.restart_wanted)
        self.download_anyway = make_button(
            _tr("Download anyway"), name="home.update.download_anyway"
        )
        self.download_anyway.clicked.connect(self._downloading)
        self.download_anyway.clicked.connect(self.download_anyway_wanted)
        later = make_button(_tr("Later"), "quiet", name="home.update.later")
        self.update_card, self.update_title = notice_card(
            "", (self.update_restart, self.download_anyway, later), role="RowTitle"
        )
        later.clicked.connect(self.update_card.hide)
        later.clicked.connect(self.update_later)
        self.whats_new: list[QLabel] = [label("", "Dim", wrap=True) for _ in range(2)]
        self.update_then = label("", "Faint", wrap=True)
        for line in (*self.whats_new, self.update_then):
            self.update_card.add(line)
        self.update_card.hide()

        self.open_app_folder = make_button(
            open_folder_label(), name="home.update.open_folder"
        )
        self.open_app_folder.clicked.connect(self.open_app_folder_wanted)
        self.not_writable_card, self.not_writable_notice = notice_card(
            not_writable_notice(), (self.open_app_folder,), object_name="Card"
        )
        self.not_writable_notice.setObjectName("home.update.not_writable_notice")
        self.not_writable_card.hide()

        listen_here = make_button(_tr("Listen here"), name="home.listen_here")
        listen_here.clicked.connect(self.listen_here_wanted)
        self.moved, _ = notice_card(
            _tr("Listening moved to another device."),
            (listen_here,),
            object_name="Card",
        )
        self.moved.hide()
        form.fill(self.content, self.update_card, self.not_writable_card, self.moved)

    def _build_windows_card(self, pause: QAction, lock: QAction, hide: QAction) -> None:
        windows = panel_card()
        windows.column.insertWidget(0, label(_tr("Caption windows"), "CardTitle"))
        buttons = Flow()
        self.lock = form.named(
            bind_action_button(_tr("Lock all"), lock), "home.lock_all"
        )
        self.hide_all = form.named(
            bind_action_button(_tr("Hide all"), hide), "home.hide_all"
        )
        self._hotkeys = (pause, lock, hide)
        for action in self._hotkeys:
            action.changed.connect(self._show_hotkeys)
        self._show_hotkeys()
        self.join = make_button(_tr("Join windows"), name="home.join")
        self.join.clicked.connect(self.join_wanted)
        self.show_joined(False, 0)
        reset = make_button(_tr("Reset positions"), name="home.reset_positions")
        reset.clicked.connect(self.reset_positions_wanted)
        for each in (self.lock, self.hide_all, reset):
            buttons.addWidget(each)
        windows.add(buttons)
        windows.column.addStretch(1)
        toggle_setup = make_wrap_button(
            _tr("More setup (Caption windows, Audio in Settings) ▸"),
            "ghost",
            name="home.more_setup",
        )
        toggle_setup.setCheckable(True)
        windows.hide()

        def _toggle_more_setup(checked: bool) -> None:
            windows.setVisible(checked)
            toggle_setup.setText(
                _tr("More setup (Caption windows, Audio in Settings) ▾")
                if checked
                else _tr("More setup (Caption windows, Audio in Settings) ▸")
            )

        toggle_setup.toggled.connect(_toggle_more_setup)
        self.more_setup_button = toggle_setup
        self.more_setup_panel = windows
        self.content.addWidget(toggle_setup)
        self.content.addLayout(hbox(self.join, 1))
        self.content.addWidget(windows)

    def _show_hotkeys(self) -> None:
        pause, lock, hide = (
            own_hotkey(action, letter)
            for action, letter in zip(self._hotkeys, "PLH", strict=True)
        )
        self.lock.setToolTip(hotkeys_here(_tr("Ctrl+Alt+L")) if lock else "")
        self.hide_all.setToolTip(hotkeys_here(_tr("Ctrl+Alt+H")) if hide else "")
        self.state.show_pause_key(pause)
        self.picker_card.show_hide_key(hide)

    def show_joined(self, joined: bool, windows: int) -> None:
        self.join.setText(_tr("Separate windows") if joined else _tr("Join windows"))
        self.join.setEnabled(joined or windows >= 2)
        self.join.setToolTip(
            _tr("Each caption window back at its own place")
            if joined
            else _tr("The caption windows as one, a column each")
            if windows >= 2
            else _tr("With two apps or more")
        )

    def use_sheet(self, sheet: str) -> None:
        self._parts.use(sheet)

    def childEvent(self, event: QChildEvent) -> None:
        super().childEvent(event)
        if (parts := getattr(self, "_parts", None)) is not None:
            parts.adopt(event)

    def show_level_line(self, shown: bool, *, add_language: bool = False) -> None:
        self.level_note.setText(
            _tr("Add a language for lookups and unknown-word marks.")
            if add_language
            else _tr("Set your level so we know which words to explain")
        )
        self.set_level.setVisible(not add_language)
        self.add_language.setVisible(add_language)
        if shown or add_language:
            self._parts.reveal(self.level_line)
        self.level_line.setVisible(shown or add_language)

    def show_update(
        self,
        version: str | None,
        whats_new: Sequence[str] = (),
        metered_size: int | None = None,
    ) -> None:
        if version is not None:
            self._parts.reveal(self.update_card)
        self.update_card.setVisible(version is not None)
        if version is None:
            return
        held = metered_size is not None
        if not held:
            if type(self)._on_linux_fn():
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
            form.say(line, f"• {text}" if text else "")

    def show_update_not_writable(self, shown: bool) -> None:
        if shown:
            self.not_writable_notice.setText(not_writable_notice())
            self.open_app_folder.setText(open_folder_label())
            self._parts.reveal(self.not_writable_card)
        self.not_writable_card.setVisible(shown)

    def _downloading(self) -> None:
        self.download_anyway.setEnabled(False)
        self.update_then.setText(_tr("Downloading. This can take a few minutes."))

    def show_state(self, state: HomeState) -> None:
        self._state = state
        self.state.show_state(state)
        if state.connection is ListeningState.MOVED:
            self._parts.reveal(self.moved)
        self.moved.setVisible(state.connection is ListeningState.MOVED)
        if (
            state.connection is ListeningState.LISTENING
            and self._just_ended is not None
        ):
            self.show_just_ended(None)

    def offer_crash_report(self, at_start: bool) -> None:
        send = make_button(_tr("Send a report…"), name="home.crash.send")
        no = make_button(_tr("No thanks"), "quiet", name="home.crash.dismiss")
        card, _ = notice_card(
            _tr("Polyglotic couldn't start last time.")
            if at_start
            else _tr("Polyglotic ran into an error last time."),
            (send, no),
            detail=_tr(
                "The report can include the app's log, which records what went "
                "wrong - never what you heard or said. You see it before it's sent."
            ),
            object_name="Card",
        )
        send.clicked.connect(card.hide)
        send.clicked.connect(self.crash_report_wanted)
        no.clicked.connect(card.hide)
        self.content.insertWidget(2, card)
        self._parts.reveal(card)

    def _open_just_ended_review(self) -> None:
        if self._just_ended is not None:
            self.review_just_ended.emit(self._just_ended.session_id)

    @property
    def just_ended_session_id(self) -> str | None:
        return self._just_ended.session_id if self._just_ended is not None else None

    def show_just_ended(self, summary: JustEndedSession | None) -> None:
        self._just_ended = summary
        if summary is None:
            self.just_ended.hide()
            self._sync_recent_visibility()
            return
        self.just_ended_summary.setText(
            _tr("Just ended · {saved} · {new_words}").format(
                saved=_trn("%n saved", summary.saved_count),
                new_words=_trn("%n new word(s)", summary.new_word_count),
            )
        )
        self.just_ended.show()
        self._sync_recent_visibility()

    @property
    def has_recent_sessions(self) -> bool:
        return (
            self._just_ended is not None or self.recent_rows[0].session_id is not None
        )

    def _sync_recent_visibility(self) -> None:
        visible = self.has_recent_sessions
        self.recent_sessions.setVisible(visible)
        self.picker_card.set_has_recent_sessions(visible)

    def set_exposure_pulse(
        self, pulse: HomeExposurePulse | None, *, language_name: str = ""
    ) -> None:
        if pulse is None:
            self.exposure_card.hide()
            return
        self.exposure_card.set_pulse(pulse, language_name=language_name)
        self._parts.reveal(self.exposure_card)
        self.exposure_card.show()

    def show_recent_sessions(
        self,
        headers: Sequence[SessionHeader],
        *,
        now: datetime | None = None,
        zone: QTimeZone | None = None,
    ) -> None:
        rows = recent_session_rows(headers)
        for index in range(len(self.recent_rows), len(rows)):
            slot = _RecentSessionRow(
                f"home.recent.open.{index}", self.open_recent_session.emit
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
            counts = tuple(
                part
                for part in (
                    _trn("%n saved", row.saved_count) if row.saved_count else "",
                    #: Words saved during the session. Each grouped session counts separately.
                    _trn("%n saved word(s)", row.new_word_count)
                    if row.new_word_count
                    else "",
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
        self._sync_recent_visibility()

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
        yes = make_button(
            pc_mac_or_linux(
                _tr("Start with Windows"), _tr("Open at login"), _tr("Start at sign-in")
            ),
            name="home.startup.yes",
        )
        no = make_button(_tr("Not now"), "quiet", name="home.startup.no")
        card, _ = notice_card(
            pc_mac_or_linux(
                _tr("Start Polyglotic with Windows?"),
                _tr("Open Polyglotic when you log in?"),
                _tr("Start Polyglotic when you sign in?"),
            ),
            (yes, no),
            role="RowTitle",
            detail=pc_mac_or_linux(
                _tr(
                    "It waits in the tray, so captions are a click away when "
                    "you play or watch. Windows' Startup apps can turn it off."
                ),
                _tr(
                    "It opens when you log in, so captions are a click away "
                    "when you play or watch. Login Items in System Settings "
                    "can turn it off."
                ),
                _tr(
                    "It starts when you sign in, so captions are a click away "
                    "when you play or watch. You can turn it off in Settings."
                ),
            ),
            object_name="Card",
        )
        for button, answer in ((yes, True), (no, False)):
            button.clicked.connect(card.hide)
            button.clicked.connect(
                lambda _=False, a=answer: self.start_with_windows_answered.emit(a)
            )
        self.content.insertWidget(2, card)
        self._parts.reveal(card)
        self.startup_card = card

    def add_feedback(self, *actions: QAction) -> None:
        note = label(_tr("Something wrong, or an idea?"), "Faint")
        self.feedback.addWidget(note)
        self._parts.reveal(note)
        for action in actions:
            button = QToolButton()
            button.setDefaultAction(action)
            button.setProperty("kind", "ghost")
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            self.feedback.addWidget(button)
            self._parts.reveal(button)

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
