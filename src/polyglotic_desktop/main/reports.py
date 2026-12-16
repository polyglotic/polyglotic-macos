"""Report eligibility, dialogs and delivery after the first window is shown."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Protocol, cast

from PySide6.QtCore import QTimer

from polyglotic_desktop.adapters.app_log import read_log
from polyglotic_desktop.adapters.feedback_files import FeedbackFolder
from polyglotic_desktop.adapters.problem_report_files import ProblemReportFolder
from polyglotic_desktop.connection.feedback import RETRY_EVERY_SEC, FeedbackSender
from polyglotic_desktop.connection.problem_reports import ProblemReportSender
from polyglotic_desktop.main.feedback_reports import (
    QtFeedback,
    ask_for_feedback,
    cohort_known,
    feedback_versions,
    is_tester,
    log_with_timelines,
    non_tester_problem_parts,
    problem_report_parts,
)
from polyglotic_desktop.perf import trace

if TYPE_CHECKING:
    from PySide6.QtWidgets import QWidget

    from polyglotic_desktop.connection.app import AppInfo
    from polyglotic_desktop.connection.exchange import DataExchange
    from polyglotic_desktop.core.listening.problem_report import SpeechPart
    from polyglotic_desktop.core.listening.recent_speech import HeldSpeech
    from polyglotic_desktop.core.listening.sources import SourceId
    from polyglotic_desktop.main.qt_listener import QtListener
    from polyglotic_desktop.ports.credentials import CredentialStore
    from polyglotic_desktop.ports.feedback import ReportKind, WaitingReports
    from polyglotic_desktop.ports.problem_reports import ProblemReport
    from polyglotic_desktop.ui.app import DesktopApp
    from polyglotic_desktop.ui.problem_report import ReportMode
    from polyglotic_desktop.ui_next.caption_windows import CaptionWindows


class _SubmitReport(Protocol):
    def __call__(
        self,
        mode: ReportMode,
        text: str,
        ticked: frozenset[str],
        app: AppInfo,
        session_id: str | None,
        /,
        *,
        tester: bool,
        waiting_reports: WaitingReports,
        send_feedback: Callable[[], object],
        send_problem: Callable[[ProblemReport], object],
        log_text: str | None,
        settings: dict[str, object] | None,
        facts: dict[str, object] | None,
        captions: list[dict[str, object]] | None,
        speech: Sequence[SpeechPart],
        check_result: str | None,
        suggestion_reply_to: str | None,
        suggestion_log: str | None,
    ) -> str: ...


class Reports:
    """One report window and two independent queues for the lifetime of the app."""

    def __init__(
        self,
        desktop: DesktopApp,
        windows: CaptionWindows,
        over: QWidget,
        *,
        data: Path,
        server: str,
        credentials: CredentialStore,
        app_info: AppInfo,
        exchange: DataExchange,
        held_speech: Callable[[], Sequence[HeldSpeech]],
        shown: Callable[[], dict[SourceId, tuple[str, str]]],
        facts: Callable[[Sequence[SpeechPart]], dict[str, object]],
        submit: _SubmitReport,
    ) -> None:
        self._desktop = desktop
        self._windows = windows
        self._over = over
        self._logs = data / "logs"
        self._credentials = credentials
        self._app_info = app_info
        self._exchange = exchange
        self._held_speech = held_speech
        self._shown = shown
        self._facts = facts
        self._submit = submit
        self._waiting = FeedbackFolder(data / "feedback")
        self._feedback = QtFeedback(
            desktop,
            lambda: exchange.usage("feature_suggested", {}, datetime.now(UTC)),
        )
        self.sender = FeedbackSender(
            server, credentials, self._waiting, self._feedback.outcome
        )
        self._problems = ProblemReportFolder(data / "problem-reports")
        self.problem_sender = ProblemReportSender(
            server, credentials, self._problems, self._feedback.outcome_of
        )

    def connect(
        self, listener: QtListener, first_cohort: Callable[[], str | None]
    ) -> None:
        self._listener = listener
        listener.cohort_seen.connect(self.cohort_seen)
        self._windows.set_reporting(is_tester(self._desktop.settings.value))
        self.cohort_seen(first_cohort())  # the first run's code, if it signed in
        self._windows.report_wanted.connect(lambda: self.open_feedback("problem"))
        from polyglotic_desktop.ui.problem_report import OneReportWindow

        self._window = OneReportWindow()
        self._desktop.feedback_wanted.connect(self.open_feedback)
        self._desktop.check_report_wanted.connect(
            lambda result: self.open_feedback("problem", check_result=result)
        )

    def cohort_seen(self, cohort: str | None) -> None:
        """The account's test group from a welcome or a redeemed code."""
        if cohort is not None:
            cohort_known(
                cohort,
                self._desktop.settings,
                self._exchange,
                self._windows.set_reporting,
            )

    def open_report_dialog(
        self,
        mode: ReportMode,
        session_id: str | None,
        check_result: str | None = None,
        crash_details: str | None = None,
    ) -> None:
        """Unified "Report a problem" / "Make a suggestion" dialog, not modal.
        One at a time: asked again, the open one comes to the front in `mode`
        (278, 955). Suggestions can include a reply and the plain app log."""
        from polyglotic_desktop.ui.problem_report import ProblemReportDialog, mic_name

        if self._window.front(mode):
            return
        desktop = self._desktop
        tester = is_tester(desktop.settings.value)
        captions: list[dict[str, object]] | None = None
        speech: list[SpeechPart] = []
        values: dict[str, object] | None = None
        facts: dict[str, object] | None = None
        log_text: str | None
        if crash_details is not None:
            log_text = crash_details
            parts = non_tester_problem_parts(log_text, check_result)
        elif tester:
            from polyglotic_desktop.core.listening.problem_report import (
                captions_as_shown,
                speech_by_source,
            )

            captions = captions_as_shown(
                desktop.feed.history.captions, datetime.now(UTC)
            )
            speech = speech_by_source(self._held_speech())
            names = {str(sid): title for sid, (_, title) in self._shown().items()}
            for part in speech:
                if desktop.feed.history.is_yours(part.source_id):
                    names[str(part.source_id)] = mic_name()
            log_text = log_with_timelines(self._logs, trace.tracer().recent())
            values = desktop.settings.value.to_stored()
            facts = self._facts(speech)
            parts = problem_report_parts(
                log_text, values, facts, captions, speech, names, check_result
            )
        else:
            log_text = read_log(self._logs)
            parts = non_tester_problem_parts(log_text, check_result)
        dialog = ProblemReportDialog(
            parts,
            feedback_versions(self._app_info),
            self._over,
            mode=mode,
            with_session=session_id is not None,
            problem_requires_text=not tester,
            read_suggestion_log=lambda: read_log(self._logs) if tester else log_text,
        )

        def send() -> None:
            text, ticked = dialog.chosen()
            chosen_mode = dialog.chosen_mode()
            reply_to, suggestion_log = dialog.suggestion_details()
            report_id = self._submit(
                chosen_mode,
                text,
                ticked,
                self._app_info,
                session_id,
                tester=tester,
                waiting_reports=self._waiting,
                send_feedback=self.sender.send_waiting,
                send_problem=self.problem_sender.keep_and_send,
                log_text=log_text,
                settings=values,
                facts=facts,
                captions=captions,
                speech=speech,
                check_result=check_result,
                suggestion_reply_to=reply_to,
                suggestion_log=suggestion_log,
            )
            self._just_sent(report_id)

        dialog.sent.connect(send)
        self._window.opened(dialog)
        dialog.show()
        dialog.raise_()

    def open_feedback(
        self, kind: str, session_id: str | None = None, check_result: str | None = None
    ) -> None:
        desktop = self._desktop
        if kind == "suggestion" or (
            kind == "problem" and is_tester(desktop.settings.value)
        ):
            self.open_report_dialog(
                cast("ReportMode", kind),
                session_id or self._listener.session_id,
                check_result,
            )
            return
        report = ask_for_feedback(
            cast("ReportKind", kind),
            self._logs,
            self._app_info,
            session_id or self._listener.session_id,
            self._waiting,
            self._over,
            check_result,
        )
        if report is None:
            return
        self._just_sent(report.id)
        self.sender.send_waiting()

    def _just_sent(self, report_id: str) -> None:
        self._feedback.just_sent = report_id
        if self._credentials.load() is None:
            self._desktop.show_feedback("sign_in", True)

    def send_waiting(self) -> None:
        self.sender.send_waiting()
        self.problem_sender.send_waiting()

    def start_resending(self) -> QTimer:
        resending = QTimer(self._desktop, interval=RETRY_EVERY_SEC * 1000)
        resending.timeout.connect(self.sender.send_waiting)
        resending.timeout.connect(self.problem_sender.send_waiting)
        resending.start()
        return resending

    def clear_for_sign_out(self) -> int:
        """Nothing from this account reaches the next."""
        dropped = self._waiting.clear() + self.clear_problems()
        self._desktop.settings.update(cohort=None)
        self._windows.set_reporting(False)
        return dropped

    def clear_problems(self) -> int:
        return self._problems.clear()
