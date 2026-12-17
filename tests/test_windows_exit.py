"""A pytest run on Windows ends with its own status, whatever the process'
teardown would have said (`tests/windows_exit.py`).

Each child run's teardown ends the process with 9, as Qt's native teardown
crashed the checks' run after every test had passed: the run's own status -
passed, failed, or an interrupted run's code - must be what it ends with."""

import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]

CHILD = """\
import atexit
import os

import pytest

atexit.register(os._exit, 9)  # the process' own end says something else


def test_the_child():
    {body}
"""


def child_run(tmp_path: Path, body: str) -> subprocess.CompletedProcess[str]:
    (tmp_path / "pytest.ini").write_text("[pytest]\n", "utf-8")
    test = tmp_path / "test_child.py"
    test.write_text(CHILD.format(body=body), "utf-8")
    paths = [str(REPO), str(REPO / "src"), os.environ.get("PYTHONPATH", "")]
    return subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-q",
            "-p",
            "no:cacheprovider",
            "-p",
            "tests.windows_exit",
            "-c",
            str(tmp_path / "pytest.ini"),
            "--rootdir",
            str(tmp_path),
            str(test),
        ],
        cwd=tmp_path,
        env=dict(os.environ, PYTHONPATH=os.pathsep.join(p for p in paths if p)),
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )


@pytest.mark.windows_only
@pytest.mark.parametrize(
    ("body", "code"),
    [
        ("pass", 0),
        ("assert False", 1),
        ("pytest.exit('stopped', returncode=7)", 7),
    ],
    ids=["passed", "failed", "interrupted"],
)
def test_a_runs_status_is_its_exit_code_whatever_the_teardown_says(
    tmp_path: Path, body: str, code: int
) -> None:
    done = child_run(tmp_path, body)
    assert done.returncode == code, (done.stdout + done.stderr)[-3000:]
