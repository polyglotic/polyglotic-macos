"""Linux scheduling and calibration use real selections and fixed clock samples."""

from pathlib import Path

import pytest
from tests.linux_click import click_factor
from tests.tools.test_linux_ci import run_lane


def test_only_sola_linux_uses_the_reference_step() -> None:
    def unexpected() -> float:
        raise AssertionError("reference PC must not calibrate itself")

    assert click_factor("win32", "sola-lg-03", unexpected) == 1
    assert click_factor("linux", "gpubox", unexpected) == 1
    assert click_factor("linux", "", unexpected) == 1
    samples = iter([90.0, 0.1] + [3.435] * 9)
    assert click_factor("linux", "sola-lg-03", samples.__next__) == pytest.approx(1.5)
    assert click_factor("linux", "sola-lg-04", lambda: 1.0) == 1
    assert click_factor("linux", "sola-lg-01", lambda: 50.0) == 2


def test_stalled_scan_runs_once_in_serial_batch_and_still_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("CODEX_CI", "POLYGLOTIC_SHARED_RUNNER"):
        monkeypatch.delenv(name, raising=False)
    shell = tmp_path / "tests" / "shell"
    shell.mkdir(parents=True)
    hook = Path(__file__).parents[1] / "shell" / "conftest.py"
    (shell / "conftest.py").write_bytes(hook.read_bytes())
    (shell / "test_shell_net.py").write_text(
        "from pathlib import Path\n"
        "def test_other_quit(): Path('ordinary').touch()\n"
        "def test_tray_quit_with_a_stalled_scan_drains_capture_before_the_deadline():\n"
        "    with Path('runs').open('a') as out: out.write('once')\n"
        "    assert False, 'deadline exceeded'\n"
    )
    ordinary = run_lane(tmp_path, "functional")
    assert ordinary.returncode == 0, ordinary.stdout + ordinary.stderr
    assert (tmp_path / "ordinary").exists()
    assert not (tmp_path / "runs").exists()
    serial = run_lane(tmp_path, "timing")
    assert serial.returncode == 1, serial.stdout + serial.stderr
    assert "deadline exceeded" in serial.stdout
    assert (tmp_path / "runs").read_text() == "once"
