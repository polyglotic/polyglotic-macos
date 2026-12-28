"""Home page facade, PickerCard, and locale/platform status text."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from datetime import UTC, datetime

from PySide6.QtCore import QDate, QDateTime, QLocale, Qt
from PySide6.QtGui import QAccessible, QAccessibleAnnouncementEvent, QShowEvent
from PySide6.QtWidgets import QApplication, QWidget

from polyglotic_desktop.core.listening.hidden import Sight
from polyglotic_desktop.core.listening.hotkeys import OWN_MODIFIERS
from polyglotic_desktop.core.listening.unreachable import Unreachable
from polyglotic_desktop.core.shared.papers import STATUS_PAGE
from polyglotic_desktop.os_words import on_linux, pc_mac_or_linux, pc_or_mac, platform
from polyglotic_desktop.perf import spans
from polyglotic_desktop.ui_next.home_parts import (
    picker_rows as _picker_rows,
)
from polyglotic_desktop.ui_next.home_parts import (
    widgets as _home_widgets,
)
from polyglotic_desktop.ui_next.home_parts.home_page import (
    HomePage,
    update_ready_linux,
)
from polyglotic_desktop.ui_next.home_parts.picker_rows import (
    AddRow,
    AppRowWidget,
    live_context_text,
    row_status,
)
from polyglotic_desktop.ui_next.home_parts.state_card import (
    UPDATE_DETAILS as _UPDATE_DETAILS,
)
from polyglotic_desktop.ui_next.home_parts.state_card import (
    StateCard,
    format_detail,
    learning_set_aside_notice,
    learning_unsaved_notice,
    make_unreachable_details,
    not_writable_notice,
    open_folder_label,
    quit_now_label,
    server_status_text,
    sign_in_needed,
)
from polyglotic_desktop.ui_next.home_parts.widgets import (
    COLUMN,
    HOME_PAIR_WIDTH,
    MARGIN,
    MAX_LABEL,
    NAME_LEAST,
    PANEL_GAP,
    START_HEIGHT,
    HomePanelPair,
    OneClick,
    Page,
    PlayingWave,
    hbox,
    hotkey_works,
    make_button,
    make_wrap_button,
    own_hotkey,
    panel_card,
    set_button_kind,
    tile_icon,
)
from polyglotic_desktop.ui_next.kit import form, maintenance, style
from polyglotic_desktop.ui_next.kit.controls import SwitchRow, WrapButton, label
from polyglotic_desktop.ui_next.kit.glyphs import Glyph
from polyglotic_desktop.ui_next.kit.languages import name_list
from polyglotic_desktop.ui_next.views.home import (
    AddableApp,
    Detail,
    Picker,
    PickerView,
    Sample,
    Title,
    unreachable_line,
)

__all__ = [
    "COLUMN",
    "HOME_PAIR_WIDTH",
    "MARGIN",
    "MAX_LABEL",
    "NAME_LEAST",
    "PANEL_GAP",
    "_TITLES",
    "_UNREACHABLE_DETAILS",
    "_UPDATE_DETAILS",
    "AddRow",
    "AppRowWidget",
    "HomePage",
    "HomePanelPair",
    "OneClick",
    "Page",
    "PickerCard",
    "PlayingWave",
    "StateCard",
    "_detail",
    "clock_looks_wrong_notice",
    "hotkey_works",
    "learning_set_aside_notice",
    "learning_unsaved_notice",
    "live_context_text",
    "not_writable_notice",
    "open_folder_label",
    "own_hotkey",
    "quit_now_label",
    "row_status",
    "server_status_text",
    "sign_in_needed",
    "this_pcs_date",
    "unreachable_words",
    "update_ready_linux",
]


def _tr(text: str) -> str:
    return QApplication.translate("Home", text)


_TITLES: dict[Title, Callable[[], str]] = {
    Title.PAUSED: lambda: _tr("Paused"),
    Title.PICK: lambda: _tr("Pick what to caption"),
    Title.NOT_CONNECTED: lambda: _tr("Not connected"),
    Title.CONNECTING: lambda: _tr("Connecting"),
    Title.LISTENING: lambda: _tr("Listening"),
    Title.RECONNECTING: lambda: _tr("Reconnecting"),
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
    Title.MAINTENANCE: lambda: maintenance.state_title(None, datetime.now(UTC)),
}


def unreachable_words(why: Unreachable) -> tuple[str, str]:
    """Return ``(title, sentence_detail)`` for an unreachable server state."""
    title, detail = unreachable_line(why)
    text = _UNREACHABLE_DETAILS[detail]()
    return _TITLES[title](), _tr("{line}.").format(line=text[:1].upper() + text[1:])


def this_pcs_date() -> str:
    """Return the local clock's date formatted in the user's regional format."""
    return QLocale().toString(QDate.currentDate(), QLocale.FormatType.LongFormat)


def clock_looks_wrong_notice() -> str:
    """Banner warning when TLS accepted a connection despite a skewed local clock."""
    now = QDateTime.currentDateTime()
    return pc_mac_or_linux(
        _tr(
            "This PC's date or time looks wrong: it says {date}, {time}. Captions "
            "work; to set it, turn on Set time automatically in Windows' Settings, "
            "Time & language, Date & time, then choose Sync now."
        ),
        _tr(
            "This Mac's date or time looks wrong: it says {date}, {time}. Captions "
            "work; to set it, turn on Set time and date automatically in System "
            "Settings, General, Date & Time."
        ),
        _tr(
            "This PC's date or time looks wrong: it says {date}, {time}. Captions "
            "work; to set it, turn on automatic date and time in your desktop's "
            "settings, under Date & Time."
        ),
    ).format(
        date=QLocale().toString(now.date(), QLocale.FormatType.LongFormat),
        time=QLocale().toString(now.time(), QLocale.FormatType.ShortFormat),
    )


def _detail(
    detail: Detail, arg: object, pause_key: bool = True, *, email_sign_in: bool = True
) -> str:
    return format_detail(
        detail, arg, _UNREACHABLE_DETAILS, pause_key, email_sign_in=email_sign_in
    )


_UNREACHABLE_DETAILS = make_unreachable_details(this_pcs_date)


class PickerCard(QWidget):
    """Home's 'What to caption' app picker, add list, and own-speech card."""

    def __init__(
        self,
        view: PickerView,
        colours: Sequence[str],
        speech_control: QWidget | None = None,
    ) -> None:
        super().__init__()
        self.column = form.column(self, spacing=PANEL_GAP)
        self.view = view
        self.colours = tuple(colours)
        self.speech_control = speech_control
        self._hide_key = True
        self._has_recent_sessions = False
        self._state_text = ""
        self.add_once = OneClick()
        self.stop_once = OneClick()

        self._build_captioning(view)
        self._build_adding(view)
        self._build_own_speech(view, speech_control)
        self.column.addWidget(HomePanelPair(self.adding, self.own_speech))
        form.follow(self, view.subscribe, self._changed)
        self.refresh()

    def _build_captioning(self, view: PickerView) -> None:
        self.captioning = panel_card()
        self.column.addWidget(self.captioning)
        self.nothing = label(_tr("Not captioning yet"), "CaptionIdle")
        self.active = label("", "CaptionActive", wrap=True)
        self.count = form.note("", "picker.count", "Dim", wrap=False)
        head = form.fill(
            hbox(),
            tile_icon(Glyph.LOOK, "NAV_HOME"),
            label(_tr("What to caption"), "CardTitle"),
            self.nothing,
            self.active,
            1,
            self.count,
        )
        self.captioning.add(head)

        self.start = form.named(
            WrapButton(parent=self), "picker.start", kind="startCaptioning"
        )
        self.start.setCursor(Qt.CursorShape.PointingHandCursor)
        self.start.setMinimumHeight(style.px(START_HEIGHT))
        self.add_once.watch(self.start)
        self.start.clicked.connect(lambda: self.add_once(view.start))

        self.everything_said = form.note("", "picker.everything_said", "Dim")
        self.rows_box = form.column(spacing=0)
        self.pool = [
            AppRowWidget(n, view, self.colours, self.stop_once)
            for n in range(view.value.limit)
        ]
        for widget in self.pool:
            widget.hide()
            self.rows_box.addWidget(widget)
        self.rows: dict[str, AppRowWidget] = {}

        self.everything_else = SwitchRow(
            _tr("Also caption everything else"),
            _tr("With one app only"),
            "picker.everything_else",
        )
        self.everything_else.switch.clicked.connect(
            lambda on: view.set_everything_else(bool(on))
        )
        self.everything_note = label("", "Faint", wrap=True)
        self.apps_again = make_button(
            _tr("Try apps one by one again"), "small", name="picker.apps_again"
        )
        self.apps_again.clicked.connect(view.try_apps_again)
        everything = hbox(self.everything_note, 1, self.apps_again)
        form.fill(
            self.captioning.column,
            self.start,
            self.everything_said,
            self.rows_box,
            self.everything_else,
            everything,
        )

    def _build_adding(self, view: PickerView) -> None:
        self.adding = panel_card()
        adding = self.adding.column
        adding.setSpacing(4)
        self.add_title = label(_tr("Add an app"), "CardTitle", wrap=True)
        self.add_title.setToolTip(_tr("apps that can play sound, those playing first"))
        refresh = make_wrap_button(_tr("Refresh"), "quiet", "picker.refresh")
        refresh.clicked.connect(view.refresh)
        add_head = hbox(tile_icon(Glyph.APP, "NAV_ACCOUNT"), self.add_title, 1, refresh)

        self.full = form.note("", "picker.full", "Warning")
        self.add_box = form.column(spacing=0)
        self.none_found = label(
            _tr("No app has sound open. Play something, then Refresh."),
            "Faint",
            wrap=True,
        )
        self.sample = form.named(QWidget(), "picker.sample")
        self.sample_button = make_button(
            _tr("Try it on a sample"), name="picker.sample_button"
        )
        self.sample_button.clicked.connect(
            lambda: view.try_sample(view.value.sample is not Sample.PLAYING)
        )
        self.sample_note = label(
            _tr(
                "a short recording, played and captioned like any app (FLEURS, CC BY "
                "4.0)"
            ),
            "Faint",
            wrap=True,
        )
        sample = hbox(self.sample_button, self.sample_note, 1, margins=(0, 2, 0, 0))
        self.sample.setLayout(sample)
        self.sample_next = form.note(
            _tr("Now pick one of your apps to caption"), "picker.sample_next", ""
        )
        self.sample_next.setContentsMargins(0, 6, 0, 0)
        form.fill(
            adding,
            add_head,
            self.full,
            self.add_box,
            self.none_found,
            self.sample_next,
            self.sample,
        )
        self._add_pool: list[AddRow] = []
        self.add_rows: dict[str, AddRow] = {}
        self._available: tuple[AddableApp, ...] | None = None

    def _build_own_speech(
        self, view: PickerView, speech_control: QWidget | None
    ) -> None:
        self.own_speech = panel_card()
        speech_title = label(
            QApplication.translate("SoundCard", "What you say"), "CardTitle"
        )
        self.own_speech.add(hbox(tile_icon(Glyph.MIC, "NAV_LEARNING"), speech_title, 1))
        if speech_control is not None:
            self.own_speech.add(speech_control)
        self.you_label = label(_tr("Your speech is shown as"), "Dim", wrap=True)
        y = self.you = form.named(AppRowWidget("you", view, self.colours), "AddRow")
        for part in (y.status, y.chip, y.mic, y.captions, y.transcript, y.stop):
            part.hide()
        you = hbox(self.you_label, self.you, 1, spacing=6)
        self.own_speech.add(you)
        self.speech = form.note("", "picker.my_speech", "Dim")
        self.own_speech.add(self.speech)
        self.own_speech.column.addStretch(1)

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
        self.count.setText(
            ""
            if value.whole_system
            else _tr("1 app + everything else")
            if value.everything_else
            else _tr("{n} of {limit}").format(n=len(value.apps), limit=value.limit)
        )
        self._everything_else(value)
        self._show_caption_state(value)
        self._everything_said(value)
        self.adding.setVisible(value.per_app)
        self.add_title.setText(
            _tr("Caption one app instead") if value.whole_system else _tr("Add an app")
        )
        self._addable(value)
        has_you = bool(value.captioned) and value.you is not None
        if value.you is not None:
            self.you.show_row(value.you, hidden=False)
            self.you.stop.hide()
        self.you.setVisible(has_you)
        self.you_label.setVisible(has_you)
        self.speech.setVisible(bool(value.captioned))
        self.own_speech.setVisible(
            self.speech_control is not None or bool(value.captioned)
        )
        if value.speech_shown_in:
            self.speech.setText(
                _tr(
                    "My speech: shown in {windows}. Your mic is sent for your "
                    "captions only while it's shown"
                ).format(windows=name_list(value.speech_shown_in))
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
        set_button_kind(self.start, "" if sample_primary else "startCaptioning")
        set_button_kind(self.sample_button, "startCaptioning" if sample_primary else "")

    def _focus_after_hiding_start(self) -> None:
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
            names = (
                _tr("Sample")
                if sample
                else name_list([row.label for row in value.listening_rows])
            )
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
        self.everything_said.setVisible(value.whole_system)
        if not value.whole_system:
            return
        self.everything_said.setText(
            pc_or_mac(
                _tr(
                    "Everything the PC plays is captioned. "
                    "To caption one app instead, choose it below."
                ),
                _tr(
                    "Everything the Mac plays is captioned. "
                    "To caption one app instead, choose it below."
                ),
            )
            if value.per_app
            else pc_or_mac(
                _tr("Everything the PC plays is captioned."),
                _tr("Everything the Mac plays is captioned."),
            )
        )

    def _note(self, value: Picker) -> None:
        if value.fell_back:
            note = pc_mac_or_linux(
                _tr(
                    "instead of apps: Windows on this PC couldn't caption one app alone"
                ),
                _tr("instead of apps: this Mac couldn't caption one app alone"),
                _tr("instead of apps: this PC couldn't caption one app alone"),
            )
        elif not value.per_app and on_linux():
            note = _tr("instead of apps (the only choice on this Linux system)")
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
        if works != self._hide_key:
            self._hide_key = works
            self._rows(self.view.value)

    @property
    def has_live_rows(self) -> bool:
        return any(row.live is not None for row in self.view.value.captioned)

    def _rows(self, value: Picker) -> None:
        shown = value.captioned[: len(self.pool)]
        self.rows = {}
        for widget, row in zip(self.pool, shown, strict=False):
            widget.show_row(row, value.hidden, self._hide_key)
            self.rows[row.key] = widget
        for index, widget in enumerate(self.pool):
            widget.setVisible(index < len(shown))

    def _everything_else(self, value: Picker) -> None:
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


_QT_MODS = {"ctrl": "Ctrl", "alt": "Alt", "shift": "Shift", "win": "Meta"}
_picker_rows._sight_flags_fn = lambda row: (
    row.sight is Sight.CAPTIONING,
    row.sight is Sight.PAUSED,
)
_home_widgets._own_modifiers_fn = lambda: [
    _QT_MODS[m.value] for m in OWN_MODIFIERS[platform()]
]
StateCard._title_fn = staticmethod(lambda title: _TITLES[title]())
StateCard._detail_fn = staticmethod(
    lambda detail, arg, pause_key, email_sign_in: _detail(
        detail, arg, pause_key, email_sign_in=email_sign_in
    )
)
StateCard._clock_wrong_fn = staticmethod(clock_looks_wrong_notice)
StateCard._status_page_url = STATUS_PAGE
StateCard._is_maintenance_fn = staticmethod(lambda why: why is Unreachable.MAINTENANCE)
StateCard._now_fn = staticmethod(lambda: datetime.now(UTC))
HomePage._make_picker_card = staticmethod(PickerCard)
HomePage._on_linux_fn = staticmethod(lambda: on_linux())
