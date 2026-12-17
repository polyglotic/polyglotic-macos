"""Run real mktemp, bytecode writes and tar with simulated runner capacity."""

import os
import shutil
import signal
import subprocess
import sys
import tarfile
from pathlib import Path

import pytest

from tools import ci_cache, ci_workers

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="Linux CI only")


@pytest.fixture
def runner(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.chdir(tmp_path)
    shm = tmp_path / "shm"
    shm.mkdir()
    monkeypatch.setattr(ci_cache, "SHM", shm)
    monkeypatch.setenv("GITHUB_ENV", str(tmp_path / "env"))
    monkeypatch.setenv("GITHUB_OUTPUT", str(tmp_path / "output"))
    stat = tmp_path / "stat"
    stat.write_text("#!/bin/sh\necho tmpfs\n")
    stat.chmod(0o700)
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")
    usage = shutil.disk_usage(shm)
    monkeypatch.setattr(
        shutil, "disk_usage", lambda path: usage._replace(free=16 * ci_workers.GIB)
    )
    monkeypatch.setattr(ci_workers, "_resources", lambda: (16, 24 * ci_workers.GIB))
    return shm


@pytest.mark.parametrize("reason", ["disk", "space", "ram", "probe", "existing"])
def test_fallback_keeps_workspace_and_environment(
    runner: Path, monkeypatch: pytest.MonkeyPatch, reason: str
) -> None:
    if reason == "disk":
        Path("stat").write_text("#!/bin/sh\necho ext4\n")
    elif reason == "space":
        usage = shutil.disk_usage(runner)
        monkeypatch.setattr(
            shutil, "disk_usage", lambda path: usage._replace(free=64 * 1024**2)
        )
    elif reason == "ram":
        monkeypatch.setattr(ci_workers, "_resources", lambda: (16, 5 * ci_workers.GIB))
    elif reason == "probe":
        Path("stat").write_text("#!/bin/sh\nexit 1\n")
    else:
        Path(".mypy_cache").mkdir()
        Path(".mypy_cache/keep").touch()
    ci_cache.setup(types=True)
    assert not list(runner.iterdir())
    assert not Path("env").exists()
    assert not Path("output").exists()
    assert Path(".mypy_cache/keep").exists() == (reason == "existing")


def test_setup_rolls_back_if_it_cannot_publish_the_prefix(
    runner: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GITHUB_ENV", str(runner))  # A directory cannot be appended to.
    ci_cache.setup(types=True)
    assert not list(runner.iterdir())
    assert not Path(".mypy_cache").is_symlink()
    # Actions will still run the always() step with the published output.
    ci_cache.cleanup(Path(Path("output").read_text().strip().removeprefix("root=")))


@pytest.mark.parametrize("cancel", [signal.SIGINT, signal.SIGTERM])
def test_cancellation_waits_for_cleanup_output(
    runner: Path, cancel: signal.Signals
) -> None:
    # Cancel the whole isolated process group after allocation, while the
    # parent is still waiting for mktemp to return the directory name.
    mktemp = Path("mktemp")
    # Bash preserves the inherited signal mask like real mktemp. Ubuntu's
    # /bin/sh (dash) unblocks SIGINT and SIGTERM before the script runs.
    mktemp.write_text(
        f'#!/bin/bash\n/usr/bin/mktemp "$@" || exit 1\nkill -{cancel.value} 0\n'
    )
    mktemp.chmod(0o700)
    script = """
import os, signal, sys
from pathlib import Path
from tools import ci_cache, ci_workers

ci_cache.SHM = Path(sys.argv[1])
os.chdir(ci_cache.SHM.parent)
ci_cache.HEADROOM = 0
ci_workers._resources = lambda: (1, ci_workers.RESERVE)
# Report SIGINT as a signal exit even when the test runner ignores it.
signal.signal(signal.SIGINT, signal.SIG_DFL)
ci_cache.setup(types=True)
"""
    result = subprocess.run(
        [sys.executable, "-c", script, runner],
        cwd=Path(ci_cache.__file__).parents[1],
        start_new_session=True,
        check=False,
    )
    assert result.returncode == -cancel
    (root,) = runner.iterdir()
    assert Path("output").read_text() == f"root={root}\n"
    assert Path("env").read_text() == f"PYTHONPYCACHEPREFIX={root}/pycache\n"
    assert Path(".mypy_cache").samefile(root / "mypy")
    ci_cache.cleanup(root)
    assert not Path(".mypy_cache").is_symlink()
    assert not list(runner.iterdir())


def start(*, types: bool) -> Path:
    ci_cache.setup(types=types)
    root = Path(Path("output").read_text().splitlines()[-1].removeprefix("root="))
    assert root.parent == ci_cache.SHM
    assert root.stat().st_mode & 0o777 == 0o700
    assert (
        Path("env").read_text().splitlines()[-1]
        == f"PYTHONPYCACHEPREFIX={root}/pycache"
    )
    return root


def test_bytecode_is_private_and_cleanup_leaves_other_jobs(runner: Path) -> None:
    first = start(types=False)
    assert not Path(".mypy_cache").is_symlink()
    Path("example.py").write_text("value = 1\n")
    subprocess.run(
        [sys.executable, "-c", "import example"],
        env=dict(
            os.environ,
            PYTHONPYCACHEPREFIX=str(first / "pycache"),
            PYTHONDONTWRITEBYTECODE="",
        ),
        check=True,
    )
    assert list((first / "pycache").rglob("example.*.pyc"))
    assert not Path("__pycache__").exists()
    second = start(types=True)
    assert first != second
    ci_cache.cleanup(first)
    assert not first.exists()
    assert Path(".mypy_cache").samefile(second / "mypy")
    with pytest.raises(ValueError):
        ci_cache.cleanup(runner)
    ci_cache.cleanup(second)
    assert not Path(".mypy_cache").is_symlink()
    assert not list(runner.iterdir())


def test_archive_restores_through_a_fresh_job_link(runner: Path) -> None:
    first = start(types=True)
    files = [
        Path(".mypy_cache") / platform / "3.12/cache.db"
        for platform in ("", "platform-linux", "platform-darwin")
    ]
    for path in files:
        path.parent.mkdir(parents=True)
        path.write_text("warm")
    subprocess.run(
        ["tar", "-cf", "cache.tar", *Path().glob(".mypy_cache/*")], check=True
    )
    with tarfile.open("cache.tar") as archive:
        assert all(
            member.name.startswith(".mypy_cache/") and not member.issym()
            for member in archive
        )
    ci_cache.cleanup(first)
    second = start(types=True)
    # Match actions/cache so GNU tar restores through the workspace symlink.
    # Use -P only with the archive this test created above.
    subprocess.run(["tar", "-xf", "cache.tar", "-P", "-C", Path.cwd()], check=True)
    assert Path(".mypy_cache").samefile(second / "mypy")
    assert all(path.read_text() == "warm" for path in files)
    ci_cache.cleanup(second)
    assert not list(runner.iterdir())


def test_cleanup_after_sigkill_removes_readonly_trees_without_following_links(
    runner: Path,
) -> None:
    root = start(types=False)
    peer = start(types=False)
    outside = peer / "keep"
    outside.mkdir()
    (outside / "reader.py").touch()
    original = outside.stat().st_mode
    script = """
import os, signal, sys
from pathlib import Path
from tempfile import TemporaryDirectory

with TemporaryDirectory(dir=sys.argv[1]) as cache:
    entry = Path(cache) / "writer.tmp"
    package = entry / "src" / "pkg"
    package.mkdir(parents=True)
    (package / "reader.py").touch(mode=0o444)
    (package / "link").symlink_to(sys.argv[2])
    for directory in (package, package.parent, entry):
        directory.chmod(0o555)
    os.kill(os.getpid(), signal.SIGKILL)
"""
    result = subprocess.run(
        [sys.executable, "-B", "-c", script, root, outside], check=False
    )
    assert result.returncode < 0
    assert list(root.glob("*/writer.tmp/src/pkg/reader.py"))
    ci_cache.cleanup(root)
    assert not root.exists()
    assert outside.stat().st_mode == original
    assert (outside / "reader.py").is_file()
    ci_cache.cleanup(peer)
