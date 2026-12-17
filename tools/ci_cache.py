"""Job-local Linux caches. Keep setup and cleanup compatible with Server."""

from __future__ import annotations

import os
import re
import shutil
import signal
import stat
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from tools import ci_workers

SHM = Path("/dev/shm")
MYPY = Path(".mypy_cache")
# Four simultaneous starts can see the same free space. Allow 1 GiB each
# for disposable caches in addition to the worker pool's shared reserve.
HEADROOM = 4 * ci_workers.GIB


def _job_root(root: Path) -> bool:
    return (
        root.parent == SHM
        and re.fullmatch(r"polyglotic\.[a-zA-Z0-9]{10}", root.name) is not None
    )


def private_directory(root: Path, uid: int) -> bool:
    info = root.lstat()
    return (
        stat.S_ISDIR(info.st_mode)
        and stat.S_IMODE(info.st_mode) == 0o700
        and info.st_uid == uid
        and os.access(root, os.W_OK | os.X_OK)
    )


def ram_directory(expected_bytes: int) -> TemporaryDirectory[str] | None:
    """Try a private job directory, budgeting expected_bytes per concurrent worker."""
    if expected_bytes < 0:
        raise ValueError("expected_bytes cannot be negative")
    if sys.platform != "linux" or os.environ.get("GITHUB_ACTIONS") != "true":
        return None
    # SIGKILL skips fixture teardown. Only the job root published by
    # ci_cache.setup is removed by the workflow's always() cleanup.
    prefix = os.environ.get("PYTHONPYCACHEPREFIX", "")
    root = Path(prefix).parent
    if not _job_root(root) or prefix != str(root / "pycache"):
        return None
    try:
        if not private_directory(root, os.getuid()) or Path(prefix).is_symlink():
            return None
        # Check the mount itself without spawning stat for every test. Reject
        # stacked mounts and shared parents where peers could rename our directory.
        target = os.fsencode(SHM).replace(b" ", b"\\040")
        with (ci_workers.PROC / "self/mounts").open("rb") as mounts:
            types = [
                kind for _, path, kind, *_ in map(bytes.split, mounts) if path == target
            ]
        info = SHM.lstat()
        if (
            root.stat().st_dev != info.st_dev
            or types != [b"tmpfs"]
            or not stat.S_ISDIR(info.st_mode)
            or not info.st_mode & stat.S_ISVTX
            or info.st_uid not in (0, os.getuid())
        ):
            return None
        # All workers can observe the same free bytes before any begins writing.
        # Preserve the job caches' headroom and the pool's cgroup-aware reserve.
        workers, available = ci_workers._resources()
        required = HEADROOM + workers * expected_bytes
        if (
            available < required + ci_workers.RESERVE
            or shutil.disk_usage(root).free < required
        ):
            return None
        return TemporaryDirectory(dir=root)
    except (OSError, ValueError, IndexError, StopIteration, ZeroDivisionError):
        return None


def cleanup(root: Path) -> None:
    # Never derive the deletion target from a workspace symlink or inherited
    # Python settings. Only accept a job directory from the setup step.
    if not _job_root(root):
        raise ValueError(f"Unexpected cache directory: {root}")
    if MYPY.is_symlink() and MYPY.readlink() == root / "mypy":
        MYPY.unlink()
    if root.exists():
        try:
            shutil.rmtree(root)
        except PermissionError:
            if sys.platform != "linux":
                raise
            # SIGKILL can strand read-only release trees. Unlink only needs
            # writable directories. Use their open descriptors so a symlink
            # cannot redirect chmod outside this job.
            for _, _, _, fd in os.fwalk(root, follow_symlinks=False):
                os.fchmod(fd, 0o700)
            shutil.rmtree(root)


def setup(*, types: bool) -> None:
    output_path = Path(os.environ["GITHUB_OUTPUT"])
    env_path = Path(os.environ["GITHUB_ENV"])
    root = None
    previous_mask = None
    try:
        filesystem = subprocess.check_output(["stat", "-fc", "%T", SHM], text=True)
        if filesystem.strip() != "tmpfs" or shutil.disk_usage(SHM).free < HEADROOM:
            print("Using disk caches: insufficient tmpfs space")
            return
        _, available = ci_workers._resources()
        if available < HEADROOM + ci_workers.RESERVE:
            print("Using disk caches: insufficient available RAM")
            return

        # mktemp inherits the mask. Cancellation must wait until the always()
        # step has a directory to clean up or setup has rolled it back.
        if sys.platform == "linux":
            previous_mask = signal.pthread_sigmask(
                signal.SIG_BLOCK, {signal.SIGINT, signal.SIGTERM}
            )
        root = Path(
            subprocess.check_output(
                ["mktemp", "-d", SHM / "polyglotic.XXXXXXXXXX"], text=True
            ).strip()
        )
        if types:
            # Both ordinary mypy and tools.mypy_platforms use this workspace
            # path. Never replace an existing cache, even a dangling link.
            (root / "mypy").mkdir()
            MYPY.symlink_to(root / "mypy")
        with output_path.open("a", encoding="utf-8") as output:
            print(f"root={root}", file=output)
        with env_path.open("a", encoding="utf-8") as env:
            print(f"PYTHONPYCACHEPREFIX={root}/pycache", file=env)
        print(f"Using job caches in {root}")
    except (
        OSError,
        subprocess.CalledProcessError,
        ValueError,
        IndexError,
        StopIteration,
        ZeroDivisionError,
    ) as error:
        if root is not None:
            cleanup(root)
        print(f"Using disk caches: {error!r}")
    finally:
        if sys.platform == "linux" and previous_mask is not None:
            signal.pthread_sigmask(signal.SIG_SETMASK, previous_mask)


if __name__ == "__main__":
    match sys.argv[1:]:
        case ["setup"] | ["setup", "--types"]:
            setup(types="--types" in sys.argv)
        case ["cleanup", directory]:
            cleanup(Path(directory))
        case _:
            sys.exit("Expected setup [--types] or cleanup DIRECTORY")
