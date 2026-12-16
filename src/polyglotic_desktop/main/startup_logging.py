"""Start the app and caption logs, preserve run evidence and report crashes."""

from __future__ import annotations

import json
import logging
import logging.handlers
import os
import sys
import threading
import traceback
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from types import TracebackType

from PySide6.QtWidgets import QApplication

from polyglotic_desktop.adapters.app_log import RUN_LOG
from polyglotic_desktop.adapters.run_health import PreviousRun, RunningNote, new_run_id
from polyglotic_desktop.adapters.sqlite_learning import LearningStoreMigrationError
from polyglotic_desktop.core.listening.delays import CAPTION_LOG
from polyglotic_desktop.main.host import stop_qt_startup
from polyglotic_desktop.perf import trace
from polyglotic_desktop.ports.system import ErrorBox

log = logging.getLogger("polyglotic_desktop.main")

LOG_BYTES, LOG_FILES = 1_000_000, 3  # installed: the log file, rotated
CAPTION_LOG_FILE = "captions.log"
CAPTION_LOG_BYTES, CAPTION_LOG_FILES = 2_000_000, 4
"""The caption log: 10 MB at most - about 100,000 lines, some hours of
busy listening (ids, sizes and times; never caption text)."""
TRACE_FILE = "trace.jsonl"
TRACE_BYTES, TRACE_FILES = 8_000_000, 4
"""The caption timelines' file (perf.trace), on a PC that asked for their
detail: 40 MB at most - about 140,000 updates, some 10 hours of busy
listening at 0.5 s live updates (times, counts and fixed words only)."""
TRACE_DETAIL = "trace-detail"
"""A file of this name in the data folder - or POLYGLOTIC_TRACE_DETAIL=1 -
asks for the caption timelines' detail on this PC: every update written to
`TRACE_FILE` (polyglotic-hq 543: the owner's PC; nothing in the app makes
it, so a tester's install never has it)."""


def start_logging(data: Path, run: str | None = None) -> None:
    """To a rotating file in the data folder - the log the feedback form
    shows and attaches, where an exception is written as its type and
    place only (`ContentFreeLog`) - and, from source, to the console as
    well (installed, the app has none: sys.stderr is None). From source
    too, so a report sent while trying the app carries its log
    (polyglotic-hq project 062). `run`: this run's id, as its first line
    (`app_log.RUN_LOG`), so the next start can find this run's lines if
    it ends improperly (polyglotic-hq 1009)."""
    form = "%(asctime)s %(levelname)s %(name)s: %(message)s"
    folder = data / "logs"
    folder.mkdir(parents=True, exist_ok=True)
    file = logging.handlers.RotatingFileHandler(
        folder / "polyglotic.log",
        maxBytes=LOG_BYTES,
        backupCount=LOG_FILES,
        encoding="utf-8",
    )
    file.setFormatter(ContentFreeLog(form))
    handlers: list[logging.Handler] = [file]
    if sys.stderr is not None:
        console = logging.StreamHandler()
        console.setFormatter(logging.Formatter(form))
        handlers.append(console)
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    for handler in handlers:
        root.addHandler(handler)
    if run is not None:
        logging.getLogger(RUN_LOG).info("run %s", run)
    # The caption log (core.listening.delays; polyglotic-hq 271): a line per
    # caption event, several a second while someone talks - in a file of
    # its own, so it never pushes the app's own lines out of theirs.
    captions = logging.handlers.RotatingFileHandler(
        folder / CAPTION_LOG_FILE,
        maxBytes=CAPTION_LOG_BYTES,
        backupCount=CAPTION_LOG_FILES,
        encoding="utf-8",
    )
    captions.setFormatter(ContentFreeLog("%(asctime)s %(message)s"))
    caption_log = logging.getLogger(CAPTION_LOG)
    caption_log.addHandler(captions)
    caption_log.propagate = False
    start_trace(data, folder)


def _start_run_evidence(
    data: Path,
    settings_data: Path,
    version: str,
    os_version: str,
    *,
    migrate: bool,
) -> tuple[str, RunningNote, PreviousRun | None, str | None]:
    """Move old evidence, start its log, then claim the previous run."""
    migration_warnings: list[str] = []
    if migrate:
        from polyglotic_desktop.platform.windows.content import (
            log_warnings,
            move_content,
        )

        # Before logging and the previous run's evidence: an older build's
        # note and polyglotic.log are still in roaming until moved (1145).
        migration_warnings = move_content(settings_data, data)
    # This run's id is the note, first log line and trace's first line (1009).
    run_id = new_run_id()
    start_logging(data, run_id)
    if migrate:
        log_warnings(migration_warnings)
    run_note = RunningNote(data, version, run_id=run_id)
    previous_run = run_note.previous()
    # Read the previous run's evidence before CrashTrace.start() rotates it.
    previous_crash_report = None
    if previous_run is not None and previous_run.version == version:
        from polyglotic_desktop.adapters.crash_report import crash_report_text

        previous_crash_report = crash_report_text(
            data / "logs",
            run=previous_run.run_id,
            app_version=previous_run.version,
            os_version=os_version,
        )
    return run_id, run_note, previous_run, previous_crash_report


def start_trace(data: Path, folder: Path) -> bool:
    """The caption timelines (perf.trace): always kept in memory for the
    last 5 minutes; on a PC that asks for their detail (`TRACE_DETAIL`),
    every update is written to a rotating file of its own too. True if it
    asked."""
    asked = (data / TRACE_DETAIL).exists() or os.environ.get(
        "POLYGLOTIC_TRACE_DETAIL"
    ) == "1"
    trace_log = logging.getLogger(trace.TRACE_LOG)
    trace_log.propagate = False
    if not asked:
        return False
    file = logging.handlers.RotatingFileHandler(
        folder / TRACE_FILE,
        maxBytes=TRACE_BYTES,
        backupCount=TRACE_FILES,
        encoding="utf-8",
    )
    file.setFormatter(
        logging.Formatter("%(asctime)s %(message)s")
    )  # tools.trace: the time
    trace_log.addHandler(file)
    trace_log.setLevel(logging.INFO)
    trace.tracer().detail = True
    log.info("caption timelines: every update to %s", TRACE_FILE)
    return True


class ContentFreeLog(logging.Formatter):
    """The log file's lines, with an exception (`log.exception`, ours or a
    library's) as its type and where it was raised, as the crash hook
    writes it - never its traceback, whose file paths hold the user's
    Windows name, nor its message, which may hold a caption, a path or a
    token (polyglotic-hq project 053; 061)."""

    def format(self, record: logging.LogRecord) -> str:
        cached, record.exc_text = record.exc_text, None  # another handler's
        try:
            return super().format(record)
        finally:
            record.exc_text = cached

    def formatException(
        self,
        ei: tuple[type[BaseException], BaseException, TracebackType | None]
        | tuple[None, None, None],
    ) -> str:
        kind, _, tb = ei
        if kind is None:
            return ""
        return f"{type_name(kind)} at {where(tb)}"


def where(tb: TracebackType | None) -> str:
    """Where an exception was raised, as `file.py:line in function` - the
    innermost frame, and the innermost of the app's own when that's
    another. File names only: a full path holds the user's name."""
    frames = traceback.extract_tb(tb)
    if not frames:
        return "an unknown place"

    def place(frame: traceback.FrameSummary) -> str:
        return f"{Path(frame.filename).name}:{frame.lineno} in {frame.name}"

    ours = [f for f in frames if "polyglotic_desktop" in Path(f.filename).parts]
    if ours and ours[-1] is not frames[-1]:
        return f"{place(frames[-1])}, from {place(ours[-1])}"
    return place(frames[-1])


def type_name(kind: type[BaseException]) -> str:
    module = kind.__module__
    return (
        kind.__qualname__ if module == "builtins" else f"{module}.{kind.__qualname__}"
    )


class CrashLog:
    """Exceptions nothing caught, logged by their type and where they were
    raised - never their message, which may hold a caption, a path or a
    token. Installed, the app has no console, so without this a failure at
    start ends it without a trace (polyglotic-hq project 042, Medium 4).

    Before the interface runs (`running` False), `show_failure`, when given
    (installed), stops queued start-up work, tells the user about the error,
    and exits. Qt can report a callback here and carry on. While it runs,
    those callbacks and errors that end only a worker thread are logged
    without a dialog.

    Each is also noted in `marker` (when given) - when, its type and place,
    whether at start, and the listening session then (`session`) - so the
    next start can offer to send a report with the log (project 053)."""

    def __init__(
        self,
        show_failure: Callable[[BaseException], None] | None = None,
        marker: Path | None = None,
        *,
        run_id: str | None = None,
        on_start_failure: Callable[[], None] | None = None,
        exit_process: Callable[[int], None] | None = None,
    ) -> None:
        self.show_failure = show_failure
        self.marker = marker
        self.run_id = run_id
        self.session: Callable[[], str | None] = lambda: None
        self.running = False
        self._on_start_failure = on_start_failure
        self._exit_process = exit_process
        self._start_failed = False

    def install(self) -> None:
        sys.excepthook = self.uncaught
        threading.excepthook = self.uncaught_in_thread

    def uncaught(
        self,
        kind: type[BaseException],
        value: BaseException,
        tb: TracebackType | None,
    ) -> None:
        if issubclass(kind, KeyboardInterrupt):
            return
        stage = "while running" if self.running else "at start"
        log.error("uncaught %s %s, at %s", type_name(kind), stage, where(tb))
        if not self.running and self._start_failed:
            return
        self._note(type_name(kind), where(tb), at_start=not self.running)
        if not self.running and self.show_failure is not None:
            self._start_failed = True
            blocker = stop_qt_startup()
            try:
                if self._on_start_failure is not None:
                    self._on_start_failure()
                self.show_failure(value)
                if self._exit_process is not None:
                    self._exit_process(1)
            finally:
                if blocker is not None:
                    blocker.release()

    def uncaught_in_thread(self, args: threading.ExceptHookArgs) -> None:
        if args.exc_type is SystemExit:
            return
        log.error(
            "uncaught %s on thread %s, at %s",
            type_name(args.exc_type),
            args.thread.name if args.thread is not None else "?",
            where(args.exc_traceback),
        )
        self._note(type_name(args.exc_type), where(args.exc_traceback), False)

    def _note(self, what: str, place: str, at_start: bool) -> None:
        """The latest such error, for the next start (`last_crash`)."""
        if self.marker is None:
            return
        noted = {
            "at": datetime.now(UTC).isoformat(timespec="seconds"),
            "what": what,
            "where": place,
            "at_start": at_start,
            "session_id": self.session(),
        }
        if self.run_id is not None:
            noted["run_id"] = self.run_id
        try:
            self.marker.parent.mkdir(parents=True, exist_ok=True)
            self.marker.write_text(json.dumps(noted), encoding="utf-8")
        except OSError:
            pass  # the log has it; only the offer is lost


@dataclass(frozen=True)
class LastCrash:
    """An error nothing caught, the last time the app ran."""

    at_start: bool  # it occurred before the app's main event loop
    session_id: str | None
    run_id: str | None = None

    def offer_at_start(self, previous: PreviousRun | None, version: str) -> bool:
        """New markers need a matching unclean run from this app version.

        Qt can report a callback error during startup and carry on. A clean
        Quit removes the running note even if a marker was written.
        """
        if not self.at_start:
            return False
        if self.run_id is None:  # older builds wrote no run identity
            return previous is None or previous.version == version
        return (
            previous is not None
            and previous.run_id == self.run_id
            and previous.version == version
        )


def last_crash(marker: Path) -> LastCrash | None:
    """What `CrashLog` noted last time, read once: the note is deleted, so
    Home offers a report for it only once."""
    try:
        noted = json.loads(marker.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    finally:
        marker.unlink(missing_ok=True)
    if not isinstance(noted, dict):
        return None
    session = noted.get("session_id")
    run_id = noted.get("run_id")
    return LastCrash(
        noted.get("at_start") is True,
        session if isinstance(session, str) else None,
        run_id if isinstance(run_id, str) else None,
    )


def show_start_failure(
    data: Path, show_error: ErrorBox, failure: BaseException | None = None
) -> None:
    """The box an installed app shows when it can't start."""
    if isinstance(failure, LearningStoreMigrationError):
        show_error(
            "Polyglotic",
            QApplication.translate(
                "main",
                "Polyglotic couldn't start because upgrading your learning data "
                "would have changed information already saved there. Nothing was "
                "written. Please contact us before trying again.",
            ),
        )
        return
    show_error(
        "Polyglotic",
        "Polyglotic couldn't start, and has closed.\n\n"
        "What went wrong is in its log, which never holds anything you heard,"
        f" said or saw:\n{data / 'logs' / 'polyglotic.log'}\n\n"
        "Try starting it again. If it still won't start, please send us that file.",
    )
