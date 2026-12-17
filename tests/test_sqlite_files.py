"""Isolation and optional scratch routing for per-test SQLite stores."""

import os
import shutil
import signal
import sqlite3
import stat
import subprocess
import sys
import tempfile
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path

import pytest
from tests import sqlite_files

from tools import ci_cache, ci_workers


def test_schema_copy_refuses_a_leftover_wal(tmp_path: Path) -> None:
    store = tmp_path / "history.db"
    store.touch()
    (tmp_path / "history.db-wal").touch()
    with pytest.raises(AssertionError):
        sqlite_files._closed_schema(store)


@pytest.fixture
def mount(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    mount = tmp_path / "scratch"
    mount.mkdir()
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setattr(sqlite_files, "_SCRATCH", mount)
    monkeypatch.setattr(ci_cache, "SHM", tmp_path / "shared memory")
    monkeypatch.setattr(ci_workers, "PROC", tmp_path / "proc")
    monkeypatch.setattr(Path, "is_mount", lambda path: path == mount)
    return mount


@pytest.fixture
def private_dir(mount: Path) -> Iterator[Path]:
    root = mount / "tests"
    root.mkdir(mode=0o700)
    yield root
    assert list(root.iterdir()) == []


@pytest.mark.skipif(sys.platform != "linux", reason="Linux CI scratch volume")
def test_copies_leave_scratch_at_teardown(
    private_dir: Path,
    learning_file: Path,
    history_file: Path,
    _learning_schema: bytes,
    _history_schema: bytes,
) -> None:
    for path, schema in (
        (learning_file, _learning_schema),
        (history_file, _history_schema),
    ):
        assert path.parent.parent == private_dir
        assert path.read_bytes() == schema
        path.write_bytes(b"changed")
        assert schema.startswith(b"SQLite format 3")


@pytest.mark.skipif(sys.platform != "linux", reason="Linux CI scratch volume")
def test_scratch_requires_a_private_runner_directory_on_a_mounted_disk(
    private_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    private_dir.chmod(0o755)
    assert sqlite_files._scratch_root() is None
    private_dir.chmod(0o700)
    with monkeypatch.context() as patch:
        patch.setattr(os, "getuid", lambda: private_dir.stat().st_uid + 1)
        assert sqlite_files._scratch_root() is None
    with monkeypatch.context() as patch:
        patch.setattr(os, "access", lambda *args: False)
        assert sqlite_files._scratch_root() is None
    with monkeypatch.context() as patch:
        patch.delenv("GITHUB_ACTIONS")
        assert sqlite_files._scratch_root() is None
    monkeypatch.setattr(Path, "is_mount", lambda path: False)
    assert sqlite_files._scratch_root() is None


@pytest.mark.skipif(sys.platform != "linux", reason="Linux CI scratch volume")
def test_missing_or_symlinked_runner_folder_uses_ordinary_storage(
    tmp_path: Path, mount: Path, request: pytest.FixtureRequest
) -> None:
    assert sqlite_files._scratch_root() is None
    target = tmp_path / "outside"
    target.mkdir(mode=0o700)
    (mount / "tests").symlink_to(target, target_is_directory=True)
    assert request.getfixturevalue("history_file").parent == tmp_path
    assert list(target.iterdir()) == []


@pytest.fixture
def job_root(private_dir: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    ci_cache.SHM.mkdir(mode=0o1777)
    root = ci_cache.SHM / "polyglotic.aB12345678"
    root.mkdir(mode=0o700)
    monkeypatch.setenv("PYTHONPYCACHEPREFIX", str(root / "pycache"))
    mounts = ci_workers.PROC / "self/mounts"
    mounts.parent.mkdir(parents=True)
    # Linux escapes whitespace in the mount table, including in --basetemp.
    target = os.fsencode(ci_cache.SHM).replace(b" ", b"\\040")
    mounts.write_bytes(b"shm " + target + b" tmpfs rw 0 0\n")
    usage = shutil.disk_usage(root)
    monkeypatch.setattr(
        shutil, "disk_usage", lambda path: usage._replace(free=5 * ci_workers.GIB)
    )
    monkeypatch.setattr(ci_workers, "_resources", lambda: (4, 8 * ci_workers.GIB))
    yield root
    if root.exists():
        assert list(root.iterdir()) == []
        root.rmdir()
    assert list(ci_cache.SHM.iterdir()) == []


@pytest.mark.skipif(sys.platform != "linux", reason="Linux CI tmpfs")
def test_private_profiles_and_real_wal_copies_prefer_ram(
    job_root: Path, disposable_store_dir: Path, history_file: Path, learning_file: Path
) -> None:
    assert history_file.parent == learning_file.parent != disposable_store_dir
    for folder in (history_file.parent, disposable_store_dir):
        assert folder.parent == job_root
        assert stat.S_IMODE(folder.stat().st_mode) == 0o700
    with (
        closing(sqlite3.connect(history_file)) as writer,
        closing(sqlite3.connect(history_file)) as reader,
    ):
        assert writer.execute("PRAGMA journal_mode").fetchone() == ("wal",)
        writer.execute("CREATE TABLE probe(value)")
        writer.execute("INSERT INTO probe VALUES(42)")
        writer.commit()
        assert (history_file.parent / "history.db-wal").is_file()
        assert reader.execute("SELECT value FROM probe").fetchone() == (42,)


def test_negative_file_budget_is_rejected() -> None:
    with (
        pytest.raises(ValueError, match="expected_bytes"),
        sqlite_files.disposable_directory(expected_bytes=-1),
    ):
        pytest.fail("a negative budget would spend the shared reserve")


@pytest.mark.skipif(sys.platform != "linux", reason="Linux CI tmpfs")
def test_directory_cleanup_propagates_failures_and_accounts_for_parallel_workers(
    job_root: Path,
) -> None:
    # Four simultaneous allocations share 1 GiB beyond both reserves.
    share = ci_workers.GIB // 4
    with (
        pytest.raises(OSError, match="test failure"),
        sqlite_files.disposable_directory(expected_bytes=share) as folder,
    ):
        assert folder.parent == job_root
        (folder / "partial").touch()
        raise OSError("test failure")
    assert not folder.exists()
    with sqlite_files.disposable_directory(expected_bytes=share + 1) as fallback:
        assert fallback.parent == Path(tempfile.gettempdir())
    assert not fallback.exists()


@pytest.mark.skipif(sys.platform != "linux", reason="Linux CI tmpfs")
@pytest.mark.parametrize(
    "reason",
    ["local", "other-fs", "unsafe", "space", "memory", "probe", "mkdir", "both-full"],
)
def test_unsuitable_ram_preserves_storage_fallbacks(
    job_root: Path,
    private_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    request: pytest.FixtureRequest,
    reason: str,
) -> None:
    if reason == "local":
        monkeypatch.delenv("GITHUB_ACTIONS")
    elif reason == "other-fs":
        mounts = ci_workers.PROC / "self/mounts"
        mounts.write_bytes(mounts.read_bytes().replace(b" tmpfs ", b" ext4 "))
    elif reason == "unsafe":
        ci_cache.SHM.chmod(0o777)
    elif reason == "space":
        usage = shutil.disk_usage(job_root)
        monkeypatch.setattr(
            shutil, "disk_usage", lambda path: usage._replace(free=ci_cache.HEADROOM)
        )
    elif reason == "memory":
        monkeypatch.setattr(
            ci_workers,
            "_resources",
            lambda: (4, ci_workers.RESERVE + ci_cache.HEADROOM),
        )
    elif reason == "probe":
        (ci_workers.PROC / "self/mounts").unlink()
    else:
        mkdir = os.mkdir

        def refuse_ram(path, mode=0o777, **kwargs):
            parent = Path(path).parent
            if parent == job_root or (reason == "both-full" and parent == private_dir):
                raise PermissionError
            mkdir(path, mode, **kwargs)

        monkeypatch.setattr(os, "mkdir", refuse_ram)
    folder = request.getfixturevalue("disposable_store_dir")
    assert folder.parent == Path(tempfile.gettempdir())
    history = request.getfixturevalue("history_file")
    if reason in ("local", "both-full"):
        assert history.parent == request.getfixturevalue("tmp_path")
    else:
        assert history.parent.parent == private_dir


@pytest.mark.skipif(sys.platform != "linux", reason="Linux CI tmpfs")
@pytest.mark.parametrize(
    "reason",
    ["unset", "outside", "name", "suffix", "missing", "link", "prefix-link", "public"],
)
def test_requires_the_private_job_cache(
    job_root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, reason: str
) -> None:
    prefix = "PYTHONPYCACHEPREFIX"
    if reason == "unset":
        monkeypatch.delenv(prefix)
    elif reason in ("outside", "name"):
        other = (
            tmp_path / job_root.name
            if reason == "outside"
            else ci_cache.SHM / "polyglotic.wrong"
        )
        other.mkdir(mode=0o700)
        monkeypatch.setenv(prefix, str(other / "pycache"))
    elif reason == "suffix":
        monkeypatch.setenv(prefix, str(job_root / "other"))
    elif reason == "missing":
        job_root.rmdir()
    elif reason == "link":
        other = tmp_path / "other"
        job_root.rename(other)
        job_root.symlink_to(other)
    elif reason == "prefix-link":
        (job_root / "pycache").symlink_to(tmp_path)
    else:
        job_root.chmod(0o755)
    with sqlite_files.disposable_directory() as directory:
        assert directory.parent == Path(tempfile.gettempdir())
    if reason == "name":
        other.rmdir()
    elif reason == "link":
        job_root.unlink()
    elif reason == "prefix-link":
        (job_root / "pycache").unlink()


def test_job_cleanup_removes_files_after_worker_cancellation(job_root: Path) -> None:
    if sys.platform != "linux":
        pytest.skip("Linux CI tmpfs")
    script = """
import os, signal, sys
from pathlib import Path
from tests.sqlite_files import disposable_directory
from tools import ci_cache, ci_workers

ci_cache.SHM, ci_workers.PROC = map(Path, sys.argv[1:])
ci_cache.HEADROOM = 0
ci_workers._resources = lambda: (1, 8 * ci_workers.GIB)
with disposable_directory() as folder:
    assert folder.parent == Path(os.environ["PYTHONPYCACHEPREFIX"]).parent
    (folder / "partial").touch()
    os.kill(os.getpid(), signal.SIGKILL)
"""
    result = subprocess.run(
        [sys.executable, "-B", "-c", script, ci_cache.SHM, ci_workers.PROC],
        cwd=Path(__file__).parents[1],
        check=False,
    )
    assert result.returncode == -signal.SIGKILL
    (partial,) = job_root.glob("*/partial")
    ci_cache.cleanup(job_root)
    assert not partial.exists()
    assert not job_root.exists()
