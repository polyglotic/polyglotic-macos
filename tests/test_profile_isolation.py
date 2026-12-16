"""No test reaches the learner's real Polyglotic folders (polyglotic-hq
1784, from 1722's unit 3; RULES #30): `tests/conftest.py` points every
profile variable into a folder of the run's own before anything is
imported, and fails a run that changed a real Polyglotic folder anyway.
These drive the product's own path functions, not the conftest's."""

import os
import subprocess
import sys
from pathlib import Path

import pytest

from polyglotic_desktop.adapters.sqlite_history import history_path
from polyglotic_desktop.platform.linux import system as linux
from polyglotic_desktop.platform.macos import system as macos
from polyglotic_desktop.platform.windows import system as windows

ROOT = Path(__file__).resolve().parents[1]
CHILD = "POLYGLOTIC_PROFILE_ISOLATION_CHILD"
"""Set, to a stand-in for the learner's real home, only in the child run of
`test_a_write_to_a_real_folder_fails_the_session`."""


def test_history_path_lands_in_the_session_temp_folder(test_profile: Path) -> None:
    assert history_path(platform="win32").is_relative_to(test_profile / "LOCALAPPDATA")
    assert history_path(platform="win32") == windows.data_folder() / "history.db"
    assert history_path(platform="linux").is_relative_to(test_profile / "XDG_DATA_HOME")
    assert history_path(platform="darwin").is_relative_to(test_profile)


def test_settings_path_lands_in_the_session_temp_folder(test_profile: Path) -> None:
    assert windows.settings_folder().parent == test_profile / "APPDATA"
    assert windows.data_folder().parent == test_profile / "LOCALAPPDATA"
    assert linux.data_folder().parent == test_profile / "XDG_DATA_HOME"
    assert linux.cache_folder().parent == test_profile / "XDG_CACHE_HOME"
    assert macos.data_folder().is_relative_to(test_profile)
    assert Path.home().is_relative_to(test_profile)


@pytest.mark.skipif(
    not os.environ.get(CHILD),
    reason="the child run of test_a_write_to_a_real_folder_fails_the_session",
)
def test_child_writes_under_the_real_home() -> None:
    """The careless test: it writes straight into the learner's real data
    folder, as a test that skipped the redirection could."""
    folder = Path(os.environ[CHILD]) / ".local" / "share" / "Polyglotic"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "settings.json").write_text("{}", encoding="utf-8")


def test_a_write_to_a_real_folder_fails_the_session(tmp_path: Path) -> None:
    real_home = tmp_path / "learner"  # a stand-in: never the PC's own home
    (real_home / ".local" / "share").mkdir(parents=True)
    env = {k: v for k, v in os.environ.items() if not k.startswith("XDG_")}
    env.update(
        HOME=str(real_home),
        USERPROFILE=str(real_home),
        APPDATA=str(real_home / "AppData" / "Roaming"),
        LOCALAPPDATA=str(real_home / "AppData" / "Local"),
        POLYGLOTIC_TIMING_RECORD=str(tmp_path / "timings"),
        **{CHILD: str(real_home)},
    )
    env.pop("PYTEST_ADDOPTS", None)
    run = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-q",
            "-p",
            "no:cacheprovider",
            f"{Path(__file__).relative_to(ROOT).as_posix()}::test_child_writes_under_the_real_home",
        ],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )
    said = run.stdout + run.stderr
    assert "1 passed" in said, said  # the careless test itself passed
    assert run.returncode == pytest.ExitCode.TESTS_FAILED, said
    assert str(real_home / ".local" / "share" / "Polyglotic") in said
