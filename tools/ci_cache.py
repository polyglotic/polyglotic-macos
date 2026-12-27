"""Job-local Linux caches. Keep setup and cleanup compatible with Server."""

from __future__ import annotations

import errno
import os
import re
import shutil
import signal
import stat
import subprocess
import sys
import time
from contextlib import suppress
from pathlib import Path
from tempfile import TemporaryDirectory

from tools import ci_workers

SHM = Path("/dev/shm")
MYPY = Path(".mypy_cache")
# Four simultaneous starts can see the same free space. Allow 1 GiB each
# for disposable caches in addition to the worker pool's shared reserve.
HEADROOM = 4 * ci_workers.GIB
STRAGGLER_WAIT_SECONDS = 5.0
REMOVE_RETRY_SECONDS = 5.0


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


def _read_proc_status(pid: int) -> tuple[str, int] | None:
    try:
        text = (ci_workers.PROC / str(pid) / "status").read_text(
            encoding="ascii", errors="replace"
        )
    except OSError:
        return None
    state = ""
    ppid = 0
    for line in text.splitlines():
        if line.startswith("State:"):
            parts = line.split()
            if len(parts) >= 2:
                state = parts[1]
        elif line.startswith("PPid:"):
            parts = line.split()
            if len(parts) >= 2 and parts[1].isdecimal():
                ppid = int(parts[1])
    return (state, ppid) if state else None


def _ancestor_pids(pid: int) -> set[int]:
    # GITHUB_ENV propagates PYTHONPYCACHEPREFIX to the cleanup step's own
    # shell, so killing every matching process would kill our parent shell.
    seen: set[int] = set()
    current = pid
    while current > 1 and current not in seen:
        seen.add(current)
        status = _read_proc_status(current)
        if status is None:
            break
        current = status[1]
    return seen


def _matches_cache_prefix(environ: bytes, root: Path) -> bool:
    key = b"PYTHONPYCACHEPREFIX="
    exact = key + os.fsencode(root)
    prefix = exact + b"/"
    return any(
        entry == exact or entry.startswith(prefix) for entry in environ.split(b"\0")
    )


def _find_stragglers(root: Path, uid: int, excluded: set[int]) -> list[int]:
    matches: list[int] = []
    try:
        with os.scandir(ci_workers.PROC) as entries:
            for entry in entries:
                if not entry.name.isdecimal():
                    continue
                pid = int(entry.name)
                if pid in excluded:
                    continue
                proc_dir = Path(entry.path)
                try:
                    if proc_dir.stat().st_uid != uid:
                        continue
                    environ = (proc_dir / "environ").read_bytes()
                except OSError:
                    continue
                if not _matches_cache_prefix(environ, root):
                    continue
                status = _read_proc_status(pid)
                if status is None or status[0] in ("Z", "X"):
                    continue
                matches.append(pid)
    except OSError:
        return []
    return matches


def _stop_stragglers(root: Path) -> None:
    if sys.platform != "linux":
        return
    uid = os.getuid()
    excluded = _ancestor_pids(os.getpid())
    deadline = time.monotonic() + STRAGGLER_WAIT_SECONDS
    while True:
        pids = _find_stragglers(root, uid, excluded)
        if not pids:
            return
        for pid in pids:
            with suppress(OSError):
                os.kill(pid, signal.SIGKILL)
        if time.monotonic() >= deadline:
            return
        time.sleep(0.05)


def _remove_tree(root: Path) -> None:
    deadline = time.monotonic() + REMOVE_RETRY_SECONDS
    chmod_attempted = False
    while True:
        if not root.exists() and not root.is_symlink():
            return
        try:
            shutil.rmtree(root)
            return
        except PermissionError:
            if sys.platform != "linux" or chmod_attempted:
                raise
            chmod_attempted = True
            # SIGKILL can strand read-only release trees. Unlink only needs
            # writable directories. Use their open descriptors so a symlink
            # cannot redirect chmod outside this job.
            for _, _, _, fd in os.fwalk(root, follow_symlinks=False):
                os.fchmod(fd, 0o700)
        except FileNotFoundError:
            return
        except OSError as error:
            if error.errno != errno.ENOTEMPTY or time.monotonic() >= deadline:
                raise
            time.sleep(0.05)


def cleanup(root: Path) -> None:
    # Never derive the deletion target from a workspace symlink or inherited
    # Python settings. Only accept a job directory from the setup step.
    if not _job_root(root):
        raise ValueError(f"Unexpected cache directory: {root}")
    if MYPY.is_symlink() and MYPY.readlink() == root / "mypy":
        MYPY.unlink()
    # Stop surviving job processes even if root is already gone so a late
    # import cannot recreate <root>/pycache with mode 0755.
    _stop_stragglers(root)
    if root.exists():
        _remove_tree(root)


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
