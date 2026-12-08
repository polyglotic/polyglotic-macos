"""A started app keeps both legacy dialog families on the available screen.

The picture is emitted in the test log so the remote run's JUnit report carries
the actual offscreen application grab without retaining learner data.
"""

import base64
import contextlib
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]


def drive(work_dir: str, out: str) -> None:
    """Start the real app, use its Report action, fit both dialogs, and quit."""
    from PySide6.QtCore import QBuffer, QByteArray, QIODevice, QTimer
    from PySide6.QtWidgets import QApplication
    from tests.shell import recorder as r
    from tests.ui.fakes import MemorySettingsStore
    from tests.ui.first_run_script import Built

    from polyglotic_desktop.ui.problem_report import ProblemReportDialog
    from polyglotic_desktop.ui_next.language_picker import LanguagePicker

    work = Path(work_dir)
    main_mod = r.load_main_module(None, work)
    data = work / "data"
    dictionaries = r.make_sample_dictionaries(work / "dictionaries")
    updates = work / "updates"
    updates.mkdir(parents=True)
    r.seed_data_folder(
        data,
        settings={"first_run_step": "done", "cohort": "alpha", "apps": []},
    )
    state: dict[str, Any] = {}
    seen: dict[str, Any] = {"errors": []}
    server = r.FakeServer()

    def inside(window: Any) -> bool:
        area = window.screen().availableGeometry()
        frame = window.frameGeometry()
        return area.contains(frame.topLeft()) and area.contains(frame.bottomRight())

    def run(_app: QApplication) -> None:
        def ready() -> None:
            if "interface" not in state:
                QTimer.singleShot(20, ready)
                return
            try:
                # This QAction is the tray/home command a learner uses; main has
                # already connected it to the production dialog construction.
                state["desktop"].report_problem.trigger()
                QApplication.processEvents()
                report = next(
                    w
                    for w in QApplication.topLevelWidgets()
                    if isinstance(w, ProblemReportDialog)
                )
                area = report.screen().availableGeometry()
                report.move(area.right() - 4, area.bottom() - 4)
                report.resize(report.width() + 20, report.height() + 20)
                QApplication.processEvents()
                seen["report_inside"] = inside(report)
                seen["report_frame"] = report.frameGeometry().getRect()
                seen["available"] = area.getRect()

                image = QByteArray()
                buffer = QBuffer(image)
                assert buffer.open(QIODevice.OpenModeFlag.WriteOnly)
                assert report.grab().save(buffer, "PNG")
                seen["grab"] = base64.b64encode(bytes(image.data())).decode("ascii")
                report.reject()  # cancel: never send

                # A fresh settings store takes main.first_run through the real
                # first screen.  Drive that modal from its nested event loop,
                # then close it so no learner choice can be persisted.
                first_run_store = MemorySettingsStore()

                def fit_and_cancel_picker() -> None:
                    picker = next(
                        (
                            w
                            for w in QApplication.topLevelWidgets()
                            if isinstance(w, LanguagePicker) and w.isVisible()
                        ),
                        None,
                    )
                    if picker is None:
                        QTimer.singleShot(10, fit_and_cancel_picker)
                        return
                    picker.move(area.right() - 2, area.bottom() - 2)
                    picker.resize(picker.width() + 10, picker.height() + 10)
                    QApplication.processEvents()
                    seen["picker_inside"] = inside(picker)
                    seen["picker_frame"] = picker.frameGeometry().getRect()
                    picker.reject()

                QTimer.singleShot(0, fit_and_cancel_picker)
                try:
                    main_mod.first_run(
                        first_run_store,
                        Built(),
                        None,
                        None,
                        windows_languages=["en-US"],
                        running_language="en",
                    )
                except main_mod.NotAgreed:
                    seen["picker_cancelled"] = True
                seen["first_run_settings"] = first_run_store.values
            except Exception as error:  # noqa: BLE001 - returned to the parent test
                seen["errors"].append(repr(error))
            finally:
                state["desktop"].quit.trigger()

        QTimer.singleShot(0, ready)

    try:
        fake_os = r._make_os_adapters(
            main_mod,
            r.EventLog(),
            data,
            os_name="linux-6",
            lock_held=False,
            signed_in=False,
            with_translocation=False,
            dictation=True,
            list_voices_at_start=False,
        )
        main_mod.os_adapters = lambda system=sys.platform: fake_os
        r._install_main_wrappers(
            main_mod,
            r.EventLog(),
            state,
            fake_updater=r._FakeUpdater(r.EventLog(), available=None, installed=False),
            on_linux_override=False,
            tray_available=True,
            on_exec=run,
            hang=None,
            work_dir=work,
        )
        r._install_run_health_wrappers(
            main_mod,
            r.EventLog(),
            state,
            work,
            short_freeze=False,
            crash_before_paint=False,
        )
        argv = [
            "--data",
            str(data),
            "--dictionaries",
            str(dictionaries),
            "--server",
            server.url,
            "--updates",
            str(updates),
        ]
        with contextlib.suppress(SystemExit):
            main_mod.main(argv)
    finally:
        server.stop()
    Path(out).write_text(json.dumps(seen), encoding="utf-8")


def test_started_app_report_and_picker_return_inside_the_available_screen(
    tmp_path: Path,
) -> None:
    out = tmp_path / "placement.json"
    code = (
        "import sys; "
        "from tests.sandbox.test_legacy_dialog_placement_journey import drive; "
        "drive(sys.argv[1], sys.argv[2])"
    )
    done = subprocess.run(
        [sys.executable, "-c", code, str(tmp_path / "run"), str(out)],
        cwd=ROOT,
        env={**os.environ, "QT_QPA_PLATFORM": "offscreen"},
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert done.returncode == 0 and out.is_file(), done.stderr[-3000:]
    seen = json.loads(out.read_text(encoding="utf-8"))
    assert seen["errors"] == []
    assert seen["report_inside"], seen
    assert seen["picker_inside"], seen
    assert seen["picker_cancelled"], seen
    assert seen["first_run_settings"] == {}, seen
    print(f"LEGACY_DIALOG_PLACEMENT_PNG={seen['grab']}")
