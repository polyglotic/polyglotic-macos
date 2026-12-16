"""Feedback, problem reports and tester consent."""

from __future__ import annotations

import json
import logging
import sys
import uuid
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING

from PySide6.QtCore import QLocale, QObject, Qt, Signal, Slot, qVersion
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QApplication, QWidget

from polyglotic_desktop.adapters.app_log import LIMIT as LOG_LIMIT
from polyglotic_desktop.adapters.app_log import read_log
from polyglotic_desktop.connection.app import AppInfo
from polyglotic_desktop.core.learning.vocabulary import Vocabulary
from polyglotic_desktop.ports.capture import SoundDevices, SourceCategory
from polyglotic_desktop.ui.app import DesktopApp
from polyglotic_desktop.ui.settings import AppSettings, Settings

if TYPE_CHECKING:
    from polyglotic_desktop.connection.exchange import DataExchange
    from polyglotic_desktop.connection.feedback import Outcome
    from polyglotic_desktop.core.listening.problem_report import SpeechPart
    from polyglotic_desktop.ports.feedback import Report, ReportKind, WaitingReports
    from polyglotic_desktop.ports.problem_reports import ProblemReport
    from polyglotic_desktop.ui.problem_report import Part, ReportMode

log = logging.getLogger("polyglotic_desktop.main")


def _tr_app(text: str) -> str:
    """Keep feedback and report text in the DesktopApp translation context."""
    return QApplication.translate("DesktopApp", text)


def installed() -> bool:
    """Running as the packed app (PyInstaller), not from source."""
    return bool(getattr(sys, "frozen", False))


class QtFeedback(QObject):
    """The feedback sender's outcomes: they come on its thread and show on
    Home on the Qt thread. `just_sent`: the report the user sent this time."""

    _outcome = Signal(str, str)
    _suggestion_sent = Signal()

    def __init__(
        self,
        desktop: DesktopApp,
        suggestion_sent: Callable[[], object] | None = None,
    ) -> None:
        super().__init__(desktop)
        self.desktop = desktop
        self.just_sent: str | None = None
        self._counted_suggestions: set[str] = set()
        self._outcome.connect(self._show, Qt.ConnectionType.QueuedConnection)
        if suggestion_sent is not None:
            self._suggestion_sent.connect(
                suggestion_sent, Qt.ConnectionType.QueuedConnection
            )

    def outcome(self, report: Report, outcome: Outcome) -> None:
        if (
            report.kind == "suggestion"
            and outcome.value == "sent"
            and report.id not in self._counted_suggestions
        ):
            self._counted_suggestions.add(report.id)
            self._suggestion_sent.emit()
        self._outcome.emit(report.id, outcome.value)

    def outcome_of(self, report_id: str, outcome: Outcome) -> None:
        """A problem report's outcome (polyglotic-hq 275), from its sender's thread."""
        self._outcome.emit(report_id, outcome.value)

    @Slot(str, str)
    def _show(self, report_id: str, outcome: str) -> None:
        self.desktop.show_feedback(outcome, report_id == self.just_sent)


def new_report(
    kind: ReportKind,
    text: str,
    reply_to: str | None,
    attached: str | None,
    app: AppInfo,
    session_id: str | None,
) -> Report:
    """A report as the user sent it now, with what goes with every one."""
    from polyglotic_desktop.connection import protocol
    from polyglotic_desktop.ports.feedback import Report

    return Report(
        id=str(uuid.uuid4()),
        at=protocol.at(datetime.now(UTC)),
        kind=kind,
        text=text,
        reply_to=reply_to,
        log=attached,
        app_version=app.app_version,
        os=app.os,
        os_version=app.os_version,
        session_id=session_id,
    )


def feedback_versions(app: AppInfo) -> str:
    """This copy's versions, as the feedback form says they're sent - in
    the interface language's punctuation (polyglotic-hq 235: 223 saw an
    ASCII comma among the Chinese form's own)."""
    #: The feedback form's "Also sent: ...": the app's version, Windows' name
    #: (windows-11) and its version number (10.0.26200) - keep them as they are
    return _tr_app("Polyglotic {version}, {os} ({os_version})").format(
        version=app.app_version, os=app.os, os_version=app.os_version
    )


TESTER_COHORTS = frozenset({"alpha"})
"""Cohorts whose testers get "Report a problem" with everything attached,
and diagnostics always on (polyglotic-hq 275; decision 0067). The server
refuses captions and audio from anyone else (its decision 0055)."""


def is_tester(settings: AppSettings) -> bool:
    """Whether the account signed in is an alpha tester's, as last said."""
    return settings.cohort in TESTER_COHORTS


def diagnostics_on_for_testers(exchange: DataExchange) -> bool:
    """An alpha tester's crash reports and usage statistics, on (the user,
    2026-11-11: content-free diagnostics always on for alpha testers; the
    consent screen says so). Word counts stay as chosen. Nothing before the
    first run's choice. True if it changed anything."""
    current = exchange.consent
    if current is None or (current.usage and current.crashes):
        return False
    exchange.choose_consent(True, True, current.exposures, current.word_gaps)
    log.info("an alpha tester: crash reports and usage statistics on")
    return True


def cohort_known(
    cohort: str,
    settings: Settings,
    exchange: DataExchange,
    reporting: Callable[[bool], None],
) -> None:
    """The account's test group, from a code's redeem answer or a session's
    `welcome`: kept for the next start (the menu's "Report a problem" works
    before a session opens), the caption windows' "Report a problem" shown
    to a tester (`reporting`), and an alpha tester's diagnostics on
    (polyglotic-hq 275, 279)."""
    if settings.value.cohort != cohort:
        settings.update(cohort=cohort)
    tester = is_tester(settings.value)
    reporting(tester)
    if tester:
        diagnostics_on_for_testers(exchange)


def report_facts(
    app: AppInfo,
    channel: str,
    speech: Sequence[SpeechPart],
    apps_one_by_one: str | None = None,
    devices: Callable[[], SoundDevices] | None = None,
) -> dict[str, object]:
    """The app, the OS and the audio devices, for a problem report: no
    caption text, no app's name - each source by its id and category.
    `apps_one_by_one`: the log's line on capturing apps one by one - the
    build, whether it was tried, how it went (decision 0076); `devices`:
    the OS's own list of speakers and mics (`OsAdapters.sound_devices`).
    The OS's part keeps its "windows" key on a Mac too (the reports read
    so far). A call app's category goes as `other` (DECISIONS.md #279)."""
    # imported only now, as `listening` is at start (pydantic: project 136)
    from polyglotic_desktop.connection.listening import sent_category

    screens = [
        {
            "scale": screen.devicePixelRatio(),
            "width": screen.geometry().width(),
            "height": screen.geometry().height(),
        }
        for screen in QGuiApplication.screens()
    ]
    facts: dict[str, object] = {
        "app": {
            "version": app.app_version,
            "channel": channel,
            "installed": installed(),
            "interface_language": QLocale().name(),
            "qt": qVersion(),
        },
        "windows": {
            "os": app.os,
            "version": app.os_version,
            **({"platform_kind": app.platform_kind} if app.platform_kind else {}),
            "screens": screens,
            **({"apps_one_by_one": apps_one_by_one} if apps_one_by_one else {}),
        },
        "sources": [
            {"id": part.source_id, "category": sent_category(part.category)}
            for part in speech
        ],
    }
    facts["audio_devices"] = device_facts(devices)
    return facts


def device_facts(devices: Callable[[], SoundDevices] | None) -> dict[str, object]:
    """The speakers and mics, and the OS's defaults, by name - from the OS's
    own adapter, so a Mac's come from Core Audio. Main imported Windows'
    own devices here, which on a Mac fails while the module loads
    (AttributeError: ctypes has no WinDLL): a tester's Report a problem
    never opened (GitHub's Mac, polyglotic-hq 515). Nothing listed stops
    no report."""
    if devices is None:
        return {"unavailable": "not asked"}
    try:
        found = devices()
    except Exception as problem:  # noqa: BLE001 - a report goes without them
        return {"unavailable": type(problem).__name__}
    names = {d.id: d.name for d in (*found.speakers, *found.mics)}
    return {
        "output": {
            "default": names.get(found.default_speaker or ""),
            "active": [d.name for d in found.speakers],
        },
        "input": {
            "default": names.get(found.default_mic or ""),
            "active": [d.name for d in found.mics],
        },
    }


def log_with_timelines(
    folder: Path, records: Sequence[dict[str, object]]
) -> str | None:
    """The app's log for "Report a problem", with the last 5 minutes of the
    caption timelines after it (perf.trace; polyglotic-hq 543: a tester's
    "it hung" comes with its cause): times and counts only, in the log's
    own part. The timelines take at most half of it. Each record's source
    goes as it leaves the app (`sent_category`: a call app as `other`,
    polyglotic-hq DECISIONS.md #279); the local trace keeps its own."""
    from polyglotic_desktop.connection.listening import sent_category
    from polyglotic_desktop.core.report_text import LOG_TEXT_LIMIT, limited_clean_text
    from polyglotic_desktop.perf.trace_summary import report_text

    if not records:
        return read_log(folder)
    sent: list[dict[str, object]] = []
    for record in records:
        try:
            category = SourceCategory(str(record.get("src")))
        except ValueError:
            sent.append(record)
        else:
            sent.append({**record, "src": sent_category(category)})
    timelines = report_text(sent, LOG_LIMIT // 2)
    log_text = read_log(folder, limit=LOG_LIMIT - len(timelines))
    return limited_clean_text((log_text or "") + timelines, LOG_TEXT_LIMIT)


def _json_size(value: object) -> int:
    return len(json.dumps(value, ensure_ascii=False).encode("utf-8"))


def problem_report_parts(
    log_text: str | None,
    settings: dict[str, object],
    facts: dict[str, object],
    captions: list[dict[str, object]],
    speech: Sequence[SpeechPart],
    names: dict[str, str],
    check_result: str | None,
) -> list[Part]:
    """What "Report a problem" offers, each part with its size and what
    Look shows: exactly what goes. A part with nothing in it isn't offered."""
    from polyglotic_desktop.core.report_text import LOG_TEXT_LIMIT, limited_clean_text
    from polyglotic_desktop.ui import problem_report as pr

    log_text = (
        limited_clean_text(log_text, LOG_TEXT_LIMIT) if log_text is not None else None
    )
    check_result = (
        limited_clean_text(check_result, LOG_TEXT_LIMIT)
        if check_result is not None
        else None
    )
    labels = pr.part_labels()
    parts = []
    if check_result:
        parts.append(
            pr.Part("check", labels["check"], len(check_result), lambda: check_result)
        )
    if log_text is not None:
        parts.append(
            pr.Part(
                "log", labels["log"], len(log_text.encode("utf-8")), lambda: log_text
            )
        )
    pretty = partial(json.dumps, ensure_ascii=False, indent=2)
    parts.append(
        pr.Part(
            "settings",
            labels["settings"],
            _json_size(settings),
            lambda: pretty(settings),
        )
    )
    parts.append(
        pr.Part("facts", labels["facts"], _json_size(facts), lambda: pretty(facts))
    )
    if captions:
        parts.append(
            pr.Part(
                "captions",
                labels["captions"],
                _json_size(captions),
                lambda: pr.captions_look(captions),
                pr.captions_detail(len(captions)),
            )
        )
    said = {str(c["caption_id"]): str(c["original"]) for c in captions}
    for part in speech:
        clips = [(str(c.caption_id), c.end - c.start) for c in part.clips]
        parts.append(
            pr.Part(
                f"speech:{part.source_id}",
                pr.speech_label(names.get(part.source_id, part.category.value)),
                part.size,
                partial(pr.speech_look, clips, said),
                pr.speech_detail(part.seconds),
                others_voices=part.others_voices,
            )
        )
    return parts


def non_tester_problem_parts(
    log_text: str | None,
    check_result: str | None,
) -> list[Part]:
    """Parts offered to a non-alpha user if they switch to problem mode:
    only Help's check (if given) and the app's log (if present), matching
    what `/v1/feedback` already accepts (no settings, facts, captions or audio)."""
    from polyglotic_desktop.core.report_text import LOG_TEXT_LIMIT, limited_clean_text
    from polyglotic_desktop.ui.problem_report import Part, part_labels

    log_text = (
        limited_clean_text(log_text, LOG_TEXT_LIMIT) if log_text is not None else None
    )
    check_result = (
        limited_clean_text(check_result, LOG_TEXT_LIMIT)
        if check_result is not None
        else None
    )
    labels = part_labels()
    parts: list[Part] = []
    if check_result:
        parts.append(
            Part("check", labels["check"], len(check_result), lambda: check_result)
        )
    if log_text is not None:
        parts.append(
            Part("log", labels["log"], len(log_text.encode("utf-8")), lambda: log_text)
        )
    return parts


def submit_report_dialog(
    mode: ReportMode,
    text: str,
    ticked: frozenset[str],
    app: AppInfo,
    session_id: str | None,
    *,
    tester: bool,
    waiting_reports: WaitingReports,
    send_feedback: Callable[[], object],
    send_problem: Callable[[ProblemReport], object],
    log_text: str | None = None,
    settings: dict[str, object] | None = None,
    facts: dict[str, object] | None = None,
    captions: list[dict[str, object]] | None = None,
    speech: Sequence[SpeechPart] = (),
    check_result: str | None = None,
    suggestion_reply_to: str | None = None,
    suggestion_log: str | None = None,
) -> str:
    """Routes the unified Report a problem / Make a suggestion dialog's send:
    Suggestions go to the feedback queue with the optional reply and log.
    Problem mode sends a full `ProblemReport` for alpha testers (`POST /v1/problem-reports`) or a
    `kind="problem"` feedback report with at most the log for everyone else."""
    from polyglotic_desktop.connection import protocol
    from polyglotic_desktop.connection.listening import sent_category
    from polyglotic_desktop.core import report_text as rt
    from polyglotic_desktop.ports.problem_reports import ProblemReport, ReportedSpeech

    if mode == "suggestion":
        clean = rt.limited_clean_text(text, rt.SUGGESTION_TEXT_LIMIT)
        report = new_report(
            "suggestion",
            clean,
            rt.limited_clean_text(suggestion_reply_to or "", rt.REPLY_TO_LIMIT) or None,
            rt.limited_clean_text(suggestion_log or "", rt.LOG_TEXT_LIMIT) or None,
            app,
            session_id,
        )
        waiting_reports.add(report)
        log.info("a suggestion report kept to send")
        send_feedback()
        return report.id
    if check_result and "check" in ticked:
        text = f"{text}\n\n--- no-captions check ---\n{check_result}"
    clean = rt.limited_clean_text(text, rt.PROBLEM_TEXT_LIMIT)
    if not tester:
        report = new_report(
            "problem",
            clean,
            None,
            log_text if "log" in ticked else None,
            app,
            session_id,
        )
        waiting_reports.add(report)
        log.info("a problem report kept to send")
        send_feedback()
        return report.id
    problem = ProblemReport(
        id=str(uuid.uuid4()),
        at=protocol.at(datetime.now(UTC)),
        text=clean,
        app_version=app.app_version,
        os=app.os,
        os_version=app.os_version,
        session_id=session_id,
        log=log_text if "log" in ticked else None,
        settings=settings if "settings" in ticked else None,
        facts=facts if "facts" in ticked else None,
        captions=captions if "captions" in ticked else None,
        speech=tuple(
            ReportedSpeech(
                str(clip.caption_id),
                str(clip.source_id),
                sent_category(clip.category),  # a call app as other (#279)
                clip.start,
                clip.end,
                clip.audio,
            )
            for part in speech
            if f"speech:{part.source_id}" in ticked
            for clip in part.clips
        ),
    )
    send_problem(problem)
    return problem.id


def ask_for_feedback(
    kind: ReportKind,
    logs: Path,
    app: AppInfo,
    session_id: str | None,
    waiting: WaitingReports,
    parent: QWidget | None = None,
    check_result: str | None = None,
) -> Report | None:
    """The feedback form; the report kept to send if the user sent it.
    `check_result` is Help's "no captions?" check, added to the text."""
    from polyglotic_desktop.ui.feedback import FeedbackDialog

    dialog = FeedbackDialog(
        kind,
        lambda: read_log(logs),
        feedback_versions(app),
        session_id is not None,
        parent,
        check_result,
    )
    if not dialog.exec():
        return None
    report = new_report(*dialog.report(), app, session_id)
    waiting.add(report)
    log.info("a %s report kept to send", report.kind)
    return report


def share_finished_days(vocabulary: Vocabulary, exchange: DataExchange) -> None:
    """Finished UTC days' exposure counts, handed over once: kept to send
    only with the learner's opt-in, dropped otherwise."""
    days = vocabulary.take_finished_exposure_days(datetime.now(UTC).date())
    if days:
        exchange.exposures(days)
