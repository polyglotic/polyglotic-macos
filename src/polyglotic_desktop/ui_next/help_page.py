"""Help: live caption check, support links, release notes, and problem reports."""

from __future__ import annotations

from collections.abc import Callable, Collection, Sequence
from typing import TYPE_CHECKING

from PySide6.QtCore import QLocale, Qt, QTimer, Signal
from PySide6.QtWidgets import QApplication, QGridLayout, QHBoxLayout, QWidget

from polyglotic_desktop.core.listening.check import (
    SOUND_WINDOW,
    Problem,
    Status,
    Step,
    run_check,
    summary,
)
from polyglotic_desktop.core.listening.unreachable import Unreachable
from polyglotic_desktop.core.shared.papers import (
    PRIVACY_NOTICE,
    STATUS_PAGE,
    TESTER_AGREEMENT,
)
from polyglotic_desktop.os_words import hotkeys_here, pc_mac_or_linux, pc_or_mac
from polyglotic_desktop.ports.dictionary import DictionaryProblem
from polyglotic_desktop.ports.learning import SetAsideLearningData
from polyglotic_desktop.ui_next.home import Page, server_status_text, unreachable_words
from polyglotic_desktop.ui_next.kit import style
from polyglotic_desktop.ui_next.kit.controls import WrapButton, label, page_button
from polyglotic_desktop.ui_next.kit.form import (
    Bound,
    card,
    column,
    fill,
    line,
    named,
    note,
    say,
)
from polyglotic_desktop.ui_next.kit.list_chrome import action_button
from polyglotic_desktop.ui_next.lookup_card import dictionary_out
from polyglotic_desktop.ui_next.views.caption_window import LIMIT

if TYPE_CHECKING:
    from PySide6.QtGui import QHideEvent, QShowEvent
    from PySide6.QtWidgets import QLabel

    from polyglotic_desktop.core.listening.check import Facts, Link

CHECK_EVERY_MS = 2000
MARKS = {Status.OK: "✓", Status.BROKEN: "✗", Status.WAITING: "–"}
MARK_INDENT = 18
"""Base width of the mark column (scaled with text size)."""
CLOSED, OPEN = "▸", "▾"
HOTKEYS = frozenset("LHP")
"""Ctrl+Alt+ hotkeys referenced in remedies when available."""

type _StepView = tuple[Status, str, str]
type _HelpState = tuple[
    dict[Step, _StepView], DictionaryProblem | None, SetAsideLearningData | None, bool
]


def _tr(text: str) -> str:
    return QApplication.translate("Help", text)


def _trn(text: str, n: int) -> str:
    return QApplication.translate("Help", text, None, n)


class Topic(QWidget):
    """A help topic: its title, and its text when opened."""

    def __init__(self, title: str, text: str) -> None:
        super().__init__()
        self.name = title
        self.title = named(
            WrapButton(f"{CLOSED}  {title}"), "help.topic", title, kind="name"
        )
        self.title.setCheckable(True)
        self.title.setCursor(Qt.CursorShape.PointingHandCursor)
        self.text = note(text, role="Dim", hidden=True)
        self.text.setContentsMargins(MARK_INDENT, 0, 0, 6)
        fill(column(self, spacing=4), self.title, self.text)
        self.title.toggled.connect(self._open)

    def _open(self, on: bool) -> None:
        self.title.setText(f"{OPEN if on else CLOSED}  {self.name}")
        self.text.setHidden(not on)


class HelpPage(Page):
    """Local troubleshooting, full website Help, release notes and feedback."""

    report_wanted = Signal(str)
    suggestion_wanted = Signal()

    def __init__(
        self,
        facts: Callable[[], Facts],
        dictionary_problem: Callable[[], DictionaryProblem | None] = lambda: None,
        chinese: bool = True,
        learning_set_aside: Callable[[], SetAsideLearningData | None] = lambda: None,
        learning_unsaved: Callable[[], bool] = lambda: False,
        transcripts_kept: Callable[[], bool] = lambda: False,
    ) -> None:
        super().__init__(_tr("Help"))
        self._facts, self._dictionary_problem, self._chinese = (
            facts,
            dictionary_problem,
            chinese,
        )
        self._learning_set_aside, self._learning_unsaved = (
            learning_set_aside,
            learning_unsaved,
        )
        self._transcripts_kept = transcripts_kept
        self.links: tuple[Link, ...] = ()
        self.problem: DictionaryProblem | None = None
        self.set_aside: SetAsideLearningData | None = None
        self.unsaved = False
        self._hotkeys: frozenset[str] = HOTKEYS
        self._versions: list[Topic] = []
        self._versions_given: list[tuple[str, str]] = []
        self._versions_built = True
        self._build_check_card()
        self._build_support_cards()
        self._bind_refresh()
        self.content.addStretch(1)
        self._timer = QTimer(self, interval=CHECK_EVERY_MS)
        self._timer.timeout.connect(self.refresh)

    def _build_check_card(self) -> None:
        self._mark_columns: list[tuple[QGridLayout, QLabel]] = []
        self.marks, self.rows, self.fixes = {}, {}, {}
        check_rows: list[QGridLayout] = []
        for step in Step:
            row, mark, line, fix = self._checked(f"help.{step.value}")
            check_rows.append(row)
            self.marks[step], self.rows[step], self.fixes[step] = mark, line, fix
        row, self.dictionary_mark, self.dictionary, self.dictionary_fix = self._checked(
            "help.dictionary", hidden=True
        )
        check_rows.append(row)
        row, self.learning_mark, self.learning, self.learning_then = self._checked(
            "help.learning_data", hidden=True
        )
        check_rows.append(row)
        self.check_again = action_button(
            _tr("Check again"), "help.check_again", clicked=self.refresh
        )
        self.status_page = named(
            page_button(server_status_text(), STATUS_PAGE, "help.status_page"),
            kind="ghost",
        )
        buttons = fill(QHBoxLayout(), self.check_again, self.status_page, 1)
        self.content.addWidget(
            card(
                _tr("No captions?"),
                *check_rows,
                buttons,
                subtitle=_tr("Checks each step now and stops at the first problem."),
            )
        )

    def _build_support_cards(self) -> None:
        self.full_help = page_button(
            _tr("Full Help"), "https://polyglotic.io/help/", "help.full_help"
        )
        privacy = page_button(
            _tr("Privacy notice"), PRIVACY_NOTICE, "help.privacy_notice"
        )
        agree = page_button(
            _tr("Tester agreement"), TESTER_AGREEMENT, "help.tester_agreement"
        )
        help_links = line(self.full_help, privacy, agree, inset=False)
        self.whats_new_language = note(_tr("The release notes are in English."))
        self.whats_new = card(_tr("What's new"), self.whats_new_language)
        self.whats_new.column.setSpacing(2)
        self.whats_new.hide()
        self.report = action_button(
            _tr("Report a problem"), "help.report", clicked=self._report
        )
        self.suggest = action_button(
            _tr("Suggest a feature"), "help.suggest", clicked=self.suggestion_wanted
        )
        msg = _tr("Your report includes these results, but nothing you heard or read.")
        stuck = fill(
            column(spacing=12), note(msg), line(self.report, self.suggest, inset=False)
        )
        fill(
            self.content,
            card(_tr("Help and support"), help_links),
            self.whats_new,
            card(_tr("Still stuck?"), stuck),
        )

    def _bind_refresh(self) -> None:
        bound = Bound[_HelpState]()
        for step in Step:

            def _pick(state: _HelpState, s: Step = step) -> _StepView:
                return state[0][s]

            def _apply_step(val: _StepView, s: Step = step) -> None:
                self._say(self.marks[s], self.rows[s], val[0], val[1])
                say(self.fixes[s], val[2])

            bound.on(_pick, _apply_step)

        def _toggle(
            widgets: tuple[QLabel, QLabel, QLabel], text: tuple[str, str] | None
        ) -> None:
            if text is not None:
                self._say(widgets[0], widgets[1], Status.BROKEN, text[0])
                widgets[2].setText(text[1])
            for each in widgets:
                each.setVisible(text is not None)

        dict_row = (self.dictionary_mark, self.dictionary, self.dictionary_fix)
        learn_row = (self.learning_mark, self.learning, self.learning_then)
        self._bound = bound.on(
            lambda s: s[1],
            lambda p: _toggle(
                dict_row, None if p is None else dictionary_out(p, self._chinese)
            ),
        ).on(
            lambda s: (s[2], s[3]),
            lambda pair: _toggle(
                learn_row,
                None if pair[0] is None else learning_set_aside(pair[0], pair[1]),
            ),
        )

    def _checked(
        self, name: str, *, hidden: bool = False
    ) -> tuple[QGridLayout, QLabel, QLabel, QLabel]:
        row = QGridLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.setHorizontalSpacing(0)
        row.setVerticalSpacing(1)
        row.setColumnStretch(1, 1)
        mark = named(label(""), f"{name}.mark")
        self._mark_columns.append((row, mark))
        line, fix = named(label("", wrap=True), name), label("", "Faint", wrap=True)
        if hidden:
            for each in (mark, line, fix):
                each.hide()
        row.addWidget(mark, 0, 0, Qt.AlignmentFlag.AlignTop)
        row.addWidget(line, 0, 1)
        row.addWidget(fix, 1, 1)
        return row, mark, line, fix

    @staticmethod
    def _say(mark: QLabel, line: QLabel, status: Status, words_text: str) -> None:
        mark.setText(MARKS[status])
        line.setText(words_text)
        line.setAccessibleName(f"{MARKS[status]}  {words_text}")

    def show_whats_new(
        self, versions: Sequence[tuple[str, str]], in_english: bool = False
    ) -> None:
        for topic in self._versions:
            topic.deleteLater()
        self._versions, self._versions_given, self._versions_built = (
            [],
            list(versions),
            False,
        )
        self.whats_new_language.setVisible(in_english)
        self.whats_new.setVisible(bool(self._versions_given))
        if self.isVisible():
            self._build_versions()

    @property
    def versions(self) -> list[Topic]:
        self._build_versions()
        return self._versions

    def _build_versions(self) -> None:
        if self._versions_built:
            return
        self._versions_built = True
        for version, text in self._versions_given:
            topic = named(
                Topic(_tr("Version {version}").format(version=version), text),
                "help.version",
            )
            self.whats_new.add(topic)
            self._versions.append(topic)
        if self._versions:
            self._versions[0].title.setChecked(True)

    def show_hotkeys(self, working: Collection[str]) -> None:
        self._hotkeys = frozenset(working)
        if self.isVisible():
            self.refresh()

    def showEvent(self, event: QShowEvent) -> None:
        self._build_versions()
        self.refresh()
        self._timer.start()
        super().showEvent(event)

    def hideEvent(self, event: QHideEvent) -> None:
        self._timer.stop()
        super().hideEvent(event)

    def refresh(self) -> None:
        """Runs the check on the facts as they are now."""
        self.links = run_check(self._facts())
        for row, mark in self._mark_columns:
            widest = max(
                mark.fontMetrics().horizontalAdvance(each) for each in MARKS.values()
            )
            row.setColumnMinimumWidth(0, max(style.px(MARK_INDENT), widest + 6))
        step_state: dict[Step, _StepView] = {}
        broken_before, kept = False, self._transcripts_kept()
        for link in self.links:
            title, fix = words(link, broken_before, self._hotkeys, kept)
            step_state[link.step] = (link.status, title, fix)
            broken_before = broken_before or link.status is not Status.OK
        self.problem, self.set_aside, self.unsaved = (
            self._dictionary_problem(),
            self._learning_set_aside(),
            self._learning_unsaved(),
        )
        self._bound.show((step_state, self.problem, self.set_aside, self.unsaved))

    def _report(self) -> None:
        self.refresh()
        found = summary(self.links)
        if self.problem is not None:
            found += f"\ndictionary: {self.problem.value}"
        if self.set_aside is not None:
            found += f"\nlearning data: set aside ({self.set_aside.problem.value})" + (
                ", after the start" if self.unsaved else ""
            )
        self.report_wanted.emit(found)


def learning_set_aside(
    aside: SetAsideLearningData, unsaved: bool = False
) -> tuple[str, str]:
    then = (
        pc_or_mac(
            _tr(
                "Changes aren't kept on this PC until you restart Polyglotic; your saved words then come back from your account. The old file is kept as {path}, in case we ask for it in a report."
            ),
            _tr(
                "Changes aren't kept on this Mac until you restart Polyglotic; your saved words then come back from your account. The old file is kept as {path}, in case we ask for it in a report."
            ),
        )
        if unsaved
        else _tr(
            "Your saved words are coming back from your account. The old file is kept as {path}, in case we ask for it in a report."
        )
    )
    return pc_or_mac(
        _tr("Your learning data on this PC was damaged and has been set aside"),
        _tr("Your learning data on this Mac was damaged and has been set aside"),
    ), then.format(path=aside.path)


def words(
    link: Link,
    after_trouble: bool,
    hotkeys: Collection[str] = HOTKEYS,
    transcripts_kept: bool = False,
) -> tuple[str, str]:
    """A link's line and its fix or waiting text."""
    name = link.source or ""
    if link.status is Status.BROKEN and link.cause is not None:
        return unreachable_words(link.cause)
    if link.status is Status.BROKEN and link.problem is not None:
        return problem(link.problem, name, hotkeys, transcripts_kept)
    if link.status is Status.OK:
        return {
            Step.CONNECTED: _tr("Signed in and connected to the server"),
            Step.TICKED: _tr("{name} is added on Home").format(name=name),
            Step.SOUND: _trn(
                "Sound from {name} in the last %Ln second(s)", SOUND_WINDOW
            ).format(name=name),
            Step.SPEECH: _tr("Speech heard"),
            Step.CAPTIONS: _tr("Captions shown"),
        }[link.step], ""
    titles = {
        Step.CONNECTED: _tr("Signed in and connected to the server"),
        Step.TICKED: _tr("Something is added on Home"),
        Step.SOUND: _trn("Sound from it in the last %Ln second(s)", SOUND_WINDOW),
        Step.SPEECH: _tr("Speech heard"),
        Step.CAPTIONS: _tr("Captions shown"),
    }
    waits = {
        Step.CONNECTED: _tr("Connecting to the server…"),
        Step.SOUND: _tr("Listening for sound…"),
        Step.SPEECH: _tr("Listening for speech…"),
        Step.CAPTIONS: _tr("Waiting for the first caption…"),
    }
    return titles[link.step], "" if after_trouble else waits.get(link.step, "")


def _restart_fix() -> str:
    # Keep the first use here to preserve the order in every .ts catalog.
    return pc_mac_or_linux(
        _tr(
            "Quit from the tray and start Polyglotic again. If it keeps happening, report a problem."
        ),
        _tr(
            "Quit from the menu bar and start Polyglotic again. If it keeps happening, report a problem."
        ),
        _tr(
            "Quit Polyglotic and start it again. If it keeps happening, report a problem."
        ),
    )


def _account_problem(found: Problem, kept: bool) -> tuple[str, str] | None:
    if found is Problem.SIGN_IN_NEEDED:
        return _tr("Not signed in"), _tr("Sign in with your email to continue.")
    if found is Problem.PLUS_ENDED:
        return _tr("Plus has ended"), (
            _tr(
                "Get Plus on Account, and captions start again by themselves. Your words, lookups and sessions stay until you delete them, except sessions you mark Don't keep."
            )
            if kept
            else _tr(
                "Get Plus on Account, and captions start again by themselves. Your words and lookups stay; a transcript is gone when you quit, unless you save it."
            )
        )
    if found is Problem.UPDATE_NEEDED:
        return _tr("Polyglotic needs an update"), pc_mac_or_linux(
            _tr(
                "It downloads the update and restarts by itself. If it doesn't, quit from the tray and start it again."
            ),
            _tr(
                "It downloads the update and restarts by itself. If it doesn't, quit from the menu bar and start it again."
            ),
            # Linux: GNOME has no tray without an extension
            _tr(
                "It downloads the update and restarts by itself. If it doesn't, quit Polyglotic and start it again."
            ),
        )
    if found is Problem.SERVER_BUSY:
        return _tr("The server is busy"), _tr(
            "The server is at capacity. Polyglotic will keep trying."
        )
    if found is Problem.NOT_CONNECTED:
        return _tr("Not connected to the server"), _restart_fix()
    return None


def _capture_problem(found: Problem, name: str) -> tuple[str, str] | None:
    if found is Problem.NOTHING_TICKED:
        return _tr("Nothing to caption"), pc_or_mac(
            _tr(
                "On Home, add an app (up to {limit}), or choose Everything the PC plays."
            ),
            _tr(
                "On Home, add an app (up to {limit}), or choose Everything the Mac plays."
            ),
        ).format(limit=QLocale().toString(LIMIT))
    if found is Problem.APP_NOT_OPEN:
        return _tr("{name} isn't open").format(name=name), _tr(
            "Open it to start captions."
        )
    if found is Problem.CAPTURE_STOPPED:
        return _tr(
            "Polyglotic stopped hearing {name} - it's starting again by itself"
        ).format(name=name), _restart_fix()
    if found is Problem.MIC_STOPPED:
        return _tr(
            "Polyglotic stopped hearing your microphone - it's starting again by itself"
        ), _restart_fix()
    if found is Problem.APP_QUIET:
        return _trn(
            "{name} is quiet: no sound from it in the last %Ln second(s)", SOUND_WINDOW
        ).format(name=name), pc_or_mac(
            _tr(
                "Play something, then check that it uses this PC's speakers or headset and isn't muted."
            ),
            _tr(
                "Play something, then check that it uses this Mac's speakers or headset and isn't muted."
            ),
        )
    if found is Problem.SYSTEM_QUIET:
        return pc_or_mac(
            _trn(
                "The PC is quiet: nothing it plays has made sound in %Ln second(s)",
                SOUND_WINDOW,
            ),
            _trn(
                "The Mac is quiet: nothing it plays has made sound in %Ln second(s)",
                SOUND_WINDOW,
            ),
        ), pc_or_mac(
            _tr(
                "Play something. If you hear it on a headset that isn't the PC's default device, make that the default, or add the app instead."
            ),
            _tr(
                "Play something. If you hear it on a headset that isn't the Mac's default device, make that the default, or add the app instead."
            ),
        )
    if found is Problem.MIC_QUIET:
        return _trn(
            "Your microphone is quiet: no sound from it in %Ln second(s)", SOUND_WINDOW
        ), pc_or_mac(
            _tr(
                "Check that it isn't muted and is selected in this PC's sound settings."
            ),
            _tr(
                "Check that it isn't muted and is selected in this Mac's sound settings."
            ),
        )
    return None


def _display_problem(found: Problem, hotkeys: Collection[str]) -> tuple[str, str]:
    if found is Problem.SOUND_NOT_ALLOWED:
        #: macOS System Settings' own names (macOS 15 and later): keep them
        #: as the Mac shows them in the language
        return _tr("Polyglotic isn't allowed to hear what the Mac plays"), _tr(
            "In System Settings, open Privacy & Security, then Screen & System Audio Recording, and turn on Polyglotic under System Audio Recording Only. Then quit Polyglotic and open it again."
        )
    if found is Problem.MIC_NOT_ALLOWED:
        #: macOS System Settings' own names: keep them as the Mac shows them
        return _tr("Polyglotic isn't allowed to use the microphone"), _tr(
            "In System Settings, open Privacy & Security, then Microphone, and turn on Polyglotic. Then quit Polyglotic and open it again."
        )
    if found is Problem.NO_SPEECH:
        return _tr("Sound heard, but no speech"), _tr(
            "Music and sound effects aren't captioned. Play clear speech louder than any background sound."
        )
    if found is Problem.PAUSED:
        return _tr("Captions are paused"), (
            pc_mac_or_linux(
                _tr("Choose Resume on Home or in the tray menu, or press Ctrl+Alt+P."),
                _tr(
                    "Choose Resume on Home or in the menu bar's menu, or press Ctrl+Alt+P."
                ),
                _tr("Choose Resume on Home, or press Ctrl+Alt+P."),
            )
            if "P" in hotkeys
            else pc_mac_or_linux(
                _tr("Choose Resume on Home or in the tray menu."),
                _tr("Choose Resume on Home or in the menu bar's menu."),
                _tr("Choose Resume on Home."),
            )
        )
    if found is Problem.OVERLAYS_HIDDEN:
        return _tr("The caption windows are hidden"), (
            pc_mac_or_linux(
                _tr(
                    "Press Ctrl+Alt+H, or use Hide all on Home or the tray menu. An app's transcript shows whether captions are arriving."
                ),
                _tr(
                    "Press Ctrl+Alt+H, or use Hide all on Home or the menu bar's menu. An app's transcript shows whether captions are arriving."
                ),
                _tr(
                    "Press Ctrl+Alt+H, or use Hide all on Home. An app's transcript shows whether captions are arriving."
                ),
            )
            if "H" in hotkeys
            else pc_mac_or_linux(
                _tr(
                    "Use Hide all on Home or the tray menu. An app's transcript shows whether captions are arriving."
                ),
                _tr(
                    "Use Hide all on Home or the menu bar's menu. An app's transcript shows whether captions are arriving."
                ),
                _tr(
                    "Use Hide all on Home. An app's transcript shows whether captions are arriving."
                ),
            )
        )
    if found is Problem.SERVER_FAILING:
        return _tr("Captions are failing on the server"), pc_or_mac(
            _tr(
                "It keeps trying by itself - nothing on this PC needs changing. If it goes on for more than a few minutes, report a problem."
            ),
            _tr(
                "It keeps trying by itself - nothing on this Mac needs changing. If it goes on for more than a few minutes, report a problem."
            ),
        )
    return _tr("Speech heard, but no captions shown"), _tr(
        "If the app's transcript shows captions, its caption window may be off-screen: Reset positions on Home puts every window back."
    )


def problem(
    found: Problem,
    name: str,
    hotkeys: Collection[str] = HOTKEYS,
    transcripts_kept: bool = False,
) -> tuple[str, str]:
    """A broken link's line and its likely fix."""
    if found is Problem.SERVER_UNREACHABLE:
        return unreachable_words(Unreachable.NO_ANSWER)
    line, fix = (
        _account_problem(found, transcripts_kept)
        or _capture_problem(found, name)
        or _display_problem(found, hotkeys)
    )
    return line, hotkeys_here(fix)
