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
    monkeypatch.setenv("POLYGLOTIC_TEST_WORKERS", "2")
    shell = tmp_path / "tests" / "shell"
    shell.mkdir(parents=True)
    (shell / "test_shell_net.py").write_text(
        "from pathlib import Path\ndef test_other_quit(): Path('ordinary').touch()\n"
    )
    (shell / "test_stalled_scan.py").write_text(
        "from pathlib import Path\n"
        "def test_deadline():\n"
        "    with Path('runs').open('a') as out: out.write('once')\n"
        "    assert False, 'deadline exceeded'\n"
    )
    ordinary = run_lane(tmp_path, "functional")
    assert ordinary.returncode == 1, ordinary.stdout + ordinary.stderr
    assert "deadline exceeded" in ordinary.stdout
    assert (tmp_path / "ordinary").exists()
    assert ordinary.stdout.index("functional batch 1 exited") < ordinary.stdout.index(
        "functional batch 2/2"
    )
    timing = run_lane(tmp_path, "timing")
    assert timing.returncode == 0, timing.stdout + timing.stderr
    assert (tmp_path / "runs").read_text() == "once"
