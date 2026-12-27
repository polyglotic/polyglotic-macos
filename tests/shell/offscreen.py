"""Offscreen app journeys that return their observations as JSON."""

from __future__ import annotations

import os
import subprocess
import sys
from collections.abc import Callable, Mapping
from contextlib import suppress
from pathlib import Path
from typing import TYPE_CHECKING, Any

from tests.shell.probe import read_result

if TYPE_CHECKING:
    from PySide6.QtWidgets import QApplication


def run_journey(tmp_path: Path, code: str, *args: str) -> dict[str, Any]:
    done = subprocess.run(
        [sys.executable, "-c", code, str(tmp_path / "run"), *args],
        cwd=Path(__file__).resolve().parents[2],
        env={**os.environ, "QT_QPA_PLATFORM": "offscreen"},
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert done.returncode == 0, done.stderr[-3000:]
    return read_result(done.stdout)


class OffscreenApp:
    """Use only in the child process. The recorder patches Qt and main in place."""

    def __init__(
        self,
        work_dir: str,
        settings: Mapping[str, object],
        *,
        updates_exist_ok: bool = False,
    ) -> None:
        from tests.shell import recorder

        self.work = Path(work_dir)
        self.main = recorder.load_main_module(None, self.work)
        self.state: dict[str, Any] = {}
        self.data = self.work / "data"
        self.dictionaries = recorder.make_sample_dictionaries(
            self.work / "dictionaries"
        )
        self.updates = self.work / "updates"
        self.updates.mkdir(parents=True, exist_ok=updates_exist_ok)
        self._cleanup_stores = recorder.use_memory_stores(self.main)
        recorder.seed_data_folder(self.data, settings=settings, with_consent=False)

    def run(self, on_exec: Callable[[QApplication], None], *, signed_in: bool) -> None:
        from tests.shell import recorder

        log = recorder.EventLog()
        self.server = recorder.FakeServer()
        try:
            fake_os = recorder._make_os_adapters(
                self.main, log, self.data, signed_in=signed_in
            )
            self.main.boot.os_adapters = lambda system=sys.platform: fake_os
            recorder._install_main_wrappers(
                self.main,
                log,
                self.state,
                fake_updater=recorder._FakeUpdater(
                    log, available=None, installed=False
                ),
                on_linux_override=False,
                tray_available=True,
                on_exec=on_exec,
                work_dir=self.work,
            )
            recorder._install_run_health_wrappers(
                self.main,
                log,
                self.state,
                self.work,
                short_freeze=False,
                crash_before_paint=False,
            )
            with suppress(SystemExit):
                self.main.main(
                    [
                        "--data",
                        str(self.data),
                        "--dictionaries",
                        str(self.dictionaries),
                        "--server",
                        self.server.url,
                        "--updates",
                        str(self.updates),
                    ]
                )
        finally:
            self._cleanup_stores()
            self.server.stop()
