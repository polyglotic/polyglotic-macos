"""No test reaches the learner's real Polyglotic folders: `tests/conftest.py` points
every profile variable into a folder of the run's own before anything is
imported, and `install_real_profile_guard` blocks in-process writes to real
`Polyglotic*` profile folders via an audit hook before touching disk.
These drive the product's own path functions, not the conftest's."""

import os
import shutil
import sqlite3
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from polyglotic_desktop.adapters.sqlite_history import history_path
from polyglotic_desktop.platform.linux import system as linux
from polyglotic_desktop.platform.macos import system as macos
from polyglotic_desktop.platform.windows import system as windows
from tools import pytest_fs_guard

ROOT = Path(__file__).resolve().parents[1]
CHILD = "POLYGLOTIC_PROFILE_ISOLATION_CHILD"
"""Set, to a stand-in for the learner's real home, only in the child run of
`test_real_profile_writes_are_blocked_before_touching_disk`."""


def _child_env(real_home: Path, tmp_path: Path, **extra: str) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith("XDG_")}
    env.update(
        HOME=str(real_home),
        USERPROFILE=str(real_home),
        APPDATA=str(real_home / "AppData" / "Roaming"),
        LOCALAPPDATA=str(real_home / "AppData" / "Local"),
        POLYGLOTIC_TIMING_RECORD=str(tmp_path / "timings"),
        **extra,
    )
    env.pop("PYTEST_ADDOPTS", None)
    return env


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
    reason="the child run of test_real_profile_writes_are_blocked_before_touching_disk",
)
@pytest.mark.real_fs(
    reason="attempts writes under simulated real home to prove preventive blocking"
)
def test_child_attempts_writes_under_the_real_home() -> None:
    """Every mutating operation against a real Polyglotic profile folder raises
    `PermissionError` before reaching disk, even under `@pytest.mark.real_fs`
    and `POLYGLOTIC_FS_GUARD=0`."""
    real_home = Path(os.environ[CHILD])
    target_dir = real_home / ".local" / "share" / "Polyglotic"
    existing_file = real_home / ".local" / "share" / "Polyglotic-Existing" / "keep.txt"
    db_file = target_dir / "history.db"
    match = "Blocked write to real learner Polyglotic folder"

    with pytest.raises(PermissionError, match=match):
        target_dir.mkdir(parents=True, exist_ok=True)
    with pytest.raises(PermissionError, match=match):
        (target_dir / "settings.json").open("w", encoding="utf-8")
    with pytest.raises(PermissionError, match=match):
        sqlite3.connect(db_file)
    with pytest.raises(PermissionError, match=match):
        sqlite3.connect(db_file.as_uri(), uri=True)
    for fragment in ("#?mode=ro", "#?mode=memory", "#?vfs=memdb"):
        with pytest.raises(PermissionError, match=match):
            sqlite3.connect(db_file.as_uri() + fragment, uri=True)
    with pytest.raises(PermissionError, match=match):
        os.rename(existing_file, target_dir / "moved.txt")
    with pytest.raises(PermissionError, match=match):
        shutil.copyfile(existing_file, target_dir / "copied.txt")
    with pytest.raises(PermissionError, match=match):
        st = existing_file.stat()
        os.utime(existing_file, ns=(st.st_atime_ns, st.st_mtime_ns + 60_000_000_000))


@pytest.mark.parametrize("fs_guard", ["1", "0"])
@pytest.mark.real_fs(
    reason="runs isolated pytest subprocess testing preventive real-folder blocking"
)
def test_real_profile_writes_are_blocked_before_touching_disk(
    tmp_path: Path, fs_guard: str
) -> None:
    real_home = tmp_path / "learner"
    share = real_home / ".local" / "share"
    existing_dir = share / "Polyglotic-Existing"
    existing_dir.mkdir(parents=True)
    existing_file = existing_dir / "keep.txt"
    existing_file.write_text("keep", encoding="utf-8")
    mtime_before = existing_file.stat().st_mtime_ns

    env = _child_env(
        real_home,
        tmp_path,
        POLYGLOTIC_FS_GUARD=fs_guard,
        **{CHILD: str(real_home)},
    )
    run = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-q",
            "-p",
            "no:cacheprovider",
            f"{Path(__file__).relative_to(ROOT).as_posix()}::test_child_attempts_writes_under_the_real_home",
        ],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )
    said = run.stdout + run.stderr
    assert run.returncode == 0, said
    assert "1 passed" in said, said
    assert not (share / "Polyglotic").exists()
    assert existing_file.stat().st_mtime_ns == mtime_before


@pytest.mark.real_fs(
    reason="runs isolated pytest subprocess verifying external cache writes do not fail"
)
def test_external_write_under_real_cache_does_not_fail_session(
    tmp_path: Path,
) -> None:
    real_home = tmp_path / "learner"
    cache_dir = real_home / ".cache" / "polyglotic-external"
    cache_dir.mkdir(parents=True)
    marker = cache_dir / "marker.txt"
    marker.write_text("before", encoding="utf-8")
    mtime_before = marker.stat().st_mtime_ns

    plugin_dir = tmp_path / "plugins"
    plugin_dir.mkdir()
    # Run the mutation in a separate child process to simulate an external CI
    # runner or running app rather than an in-process write.
    (plugin_dir / "external_touch_plugin.py").write_text(
        textwrap.dedent(
            """
            import os
            import subprocess
            import sys

            def pytest_collection_finish(session):
                target = os.environ["POLYGLOTIC_EXTERNAL_MARKER"]
                subprocess.run(
                    [
                        sys.executable,
                        "-c",
                        (
                            "import os, sys; p = sys.argv[1]; st = os.stat(p); "
                            "os.utime(p, ns=(st.st_atime_ns, st.st_mtime_ns + 60_000_000_000))"
                        ),
                        target,
                    ],
                    check=True,
                )
            """
        ),
        encoding="utf-8",
    )

    existing_pythonpath = os.environ.get("PYTHONPATH")
    env = _child_env(
        real_home,
        tmp_path,
        POLYGLOTIC_EXTERNAL_MARKER=str(marker),
        PYTHONPATH=(
            f"{plugin_dir}{os.pathsep}{existing_pythonpath}"
            if existing_pythonpath
            else str(plugin_dir)
        ),
    )
    run = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-q",
            "-p",
            "no:cacheprovider",
            "-p",
            "external_touch_plugin",
            f"{Path(__file__).relative_to(ROOT).as_posix()}::test_history_path_lands_in_the_session_temp_folder",
        ],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )
    said = run.stdout + run.stderr
    assert marker.stat().st_mtime_ns > mtime_before, said
    assert run.returncode == 0, said
    assert "1 passed" in said, said


def test_real_profile_matcher_scopes_to_direct_polyglotic_children(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    real_home = tmp_path / "learner"
    bases = pytest_fs_guard._profile_base_prefixes(
        {
            "HOME": str(real_home),
            "USERPROFILE": str(real_home),
            "APPDATA": str(real_home / "AppData" / "Roaming"),
            "LOCALAPPDATA": str(real_home / "AppData" / "Local"),
        }
    )
    monkeypatch.setattr(pytest_fs_guard, "_real_profile_bases", bases)

    assert not pytest_fs_guard._is_real_profile_polyglotic_path(
        str(
            real_home
            / "AppData"
            / "Local"
            / "Temp"
            / "polyglotic-test-profile-xyz"
            / "data.db"
        )
    )
    assert not pytest_fs_guard._is_real_profile_polyglotic_path(
        str(real_home / ".polyglotic-ci" / "timings.json")
    )
    assert not pytest_fs_guard._is_real_profile_polyglotic_path(
        str(real_home / "workspace" / "polyglotic" / "qt.lock")
    )
    assert pytest_fs_guard._is_real_profile_polyglotic_path(
        str(real_home / ".local" / "share" / "Polyglotic" / "settings.json")
    )
    assert pytest_fs_guard._is_real_profile_polyglotic_path(
        str(real_home / ".cache" / "polyglotic-npm" / "pkg")
    )
