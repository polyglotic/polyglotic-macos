"""A hard quit deadline checked after the parallel Linux batches drain."""

import json
from pathlib import Path

import PySide6.QtWidgets  # noqa: F401  (Qt requirement for tests/conftest.py)
from tests.shell.recorder import HANG_STARTED, QUIT_STARTED
from tests.shell.test_shell_net import LIMIT_SLACK_SECONDS, run_recorder

from polyglotic_desktop.adapters.run_health import QUIT_DEADLINE_SECONDS


def test_tray_quit_with_a_stalled_scan_drains_capture_before_the_deadline(
    tmp_path: Path,
) -> None:
    done, ended = run_recorder(
        "normal_tray_quit", tmp_path, hang="app_scan.stop", timeout=30
    )
    run = tmp_path / "run"
    assert done.returncode == 1, done.stderr[-2000:]
    began = float((run / QUIT_STARTED).read_text("utf-8"))
    stalled = float((run / HANG_STARTED).read_text("utf-8"))
    assert began <= stalled <= ended
    assert ended - began < QUIT_DEADLINE_SECONDS + LIMIT_SLACK_SECONDS, (
        f"scan reached after {stalled - began:.3f} s, "
        f"exit observed {ended - stalled:.3f} s later"
    )
    assert not (run / "data" / "running.json").exists()
    stop = json.loads((run / "app_scan_stop_order.json").read_text("utf-8"))
    assert stop.count("desktop.close") == 1
    assert (
        stop.index("app.exit(0)")
        < stop.index("pipeline.stop")
        < stop.index("connection.close")
        < stop.index("interface.close")
        < stop.index("desktop.close")
    )
