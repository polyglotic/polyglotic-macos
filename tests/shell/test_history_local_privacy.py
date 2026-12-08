"""Check that local History stays out of the ordinary reporting paths."""

import os
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

import pytest
from PySide6.QtWidgets import QCheckBox
from tests.shell import recorder

from polyglotic_desktop.adapters.feedback_files import FeedbackFolder
from polyglotic_desktop.adapters.problem_report_files import ProblemReportFolder
from polyglotic_desktop.adapters.sqlite_history import SqliteHistory
from polyglotic_desktop.connection.feedback import FeedbackSender
from polyglotic_desktop.connection.problem_reports import ProblemReportSender
from polyglotic_desktop.core.history import Retention
from polyglotic_desktop.ports.history import SessionHeader, SessionLine
from polyglotic_desktop.ui.problem_report import ProblemReportDialog


def probe(work: Path) -> None:
    marker = "SYNTHETIC-LOCAL-ARCHIVE-3167"
    now = datetime.now(UTC)
    at = now.isoformat()
    header = SessionHeader("old", at, at, "video", "app", "en", marker, marker, True)
    line = SessionLine(
        header.id,
        1,
        at,
        f"Hola {marker}",
        "Hello",
        spoken_language="es",
        links_json='[{"original":[0,4],"translation":[0,5],"key":true,"confidence":0.9}]',
    )
    seed = recorder.seed_data_folder
    wrap = recorder._install_main_wrappers
    visited: list[str] = []
    errors: list[Exception] = []

    def seed_history(data, *, settings=None, **kwargs) -> None:
        seed(
            data,
            settings={**(settings or {}), "history_enabled": True, "cohort": "alpha"},
            **kwargs,
        )
        archive = SqliteHistory(data / "history.db", rules=Retention(), now=now)
        try:
            archive.add_lines(header, [line])
        finally:
            archive.close()

    def install(main_mod, log, state, *, on_exec, **kwargs) -> None:
        def open_and_report(app) -> None:
            try:
                desktop = state["desktop"]
                history = state["interface"].history_page
                assert history is not None and history.open_session(header.id)
                assert history.session is not None
                assert marker in history.session.transcript.item(0).text()
                presentation = history.session._presentation
                assert presentation is not None
                displayed = presentation.line(line, "", False)
                assert displayed is not None and presentation.marks(displayed, 0)
                history.session.back.click()
                for mode, action in (
                    ("problem", desktop.report_problem),
                    ("suggestion", desktop.suggest),
                ):
                    action.trigger()
                    app.processEvents()
                    (dialog,) = [
                        w
                        for w in app.topLevelWidgets()
                        if isinstance(w, ProblemReportDialog) and w.isVisible()
                    ]
                    assert dialog.chosen_mode() == mode
                    for tick in dialog.findChildren(QCheckBox):
                        if tick.isVisible() and tick.isEnabled():
                            tick.setChecked(True)
                    dialog.text.setPlainText(f"Synthetic {mode} during History QA.")
                    dialog.send.click()
                    visited.append(mode)
            except Exception as error:  # noqa: BLE001 - re-raise after Qt has quit
                errors.append(error)
            finally:
                on_exec(app)

        wrap(main_mod, log, state, on_exec=open_and_report, **kwargs)

    with pytest.MonkeyPatch.context() as patches:
        patches.setattr(recorder, "seed_data_folder", seed_history)
        patches.setattr(recorder, "_install_main_wrappers", install)
        patches.setattr(FeedbackSender, "_send_all", lambda self: None)
        patches.setattr(ProblemReportSender, "_send_all", lambda self: None)
        receipt = recorder.run_scenario("normal_tray_quit", work)
    if errors:
        raise errors[0]
    assert receipt["exit_code"] == 0 and visited == ["problem", "suggestion"]
    data = work / "data"
    (feedback,) = FeedbackFolder(data / "feedback").waiting()
    ((_, problem),) = ProblemReportFolder(data / "problem-reports").waiting()
    assert feedback.text == "Synthetic suggestion during History QA."
    assert b"Synthetic problem during History QA." in problem
    assert marker not in repr(feedback) and marker.encode() not in problem
    assert marker.encode() in (data / "history.db").read_bytes()
    for folder, pattern in ((data, "outbox.sqlite*"), (data / "logs", "*.log*")):
        files = list(folder.glob(pattern))
        assert files and all(marker.encode() not in path.read_bytes() for path in files)


def test_history_text_stays_out_of_reports_logs_and_outbox(tmp_path: Path) -> None:
    result = subprocess.run(
        [sys.executable, "-m", "tests.shell.test_history_local_privacy", str(tmp_path)],
        env=dict(os.environ, QT_QPA_PLATFORM="offscreen"),
        capture_output=True,
        text=True,
        timeout=70,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr


if __name__ == "__main__":
    probe(Path(sys.argv[1]))
