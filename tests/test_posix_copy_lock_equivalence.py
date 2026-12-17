"""Contract tests for both POSIX one-copy adapters."""

import os
import select
import subprocess
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from importlib import import_module
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

from polyglotic_desktop.platform.linux.one_copy import FileLock as LinuxFileLock
from polyglotic_desktop.platform.macos.one_copy import FileLock as MacFileLock

ROOT = Path(__file__).resolve().parents[1]
ADAPTERS = {
    "linux": "polyglotic_desktop.platform.linux.one_copy",
    "macos": "polyglotic_desktop.platform.macos.one_copy",
}
LOCK_TYPES = [LinuxFileLock, MacFileLock]
HANDSHAKE_TIMEOUT_SECONDS = 5
HOLDER = """
import sys
from importlib import import_module
from pathlib import Path
lock = import_module(sys.argv[1]).FileLock(sys.argv[2], Path(sys.argv[3]))
assert lock.take()
print("acquired", flush=True)
for command in sys.stdin:
    if command.strip() == "release":
        lock.release()
        print("released", flush=True)
    elif command.strip() == "exit":
        break
"""
CONTENDER = """
import fcntl
import sys
from importlib import import_module
from pathlib import Path

plant = sys.argv[4]
real_flock = fcntl.flock
if plant == "blocking":
    fcntl.flock = lambda fd, flags: real_flock(fd, flags & ~fcntl.LOCK_NB)
elif plant == "unlocked":
    fcntl.flock = lambda _fd, _flags: None

lock = import_module(sys.argv[1]).FileLock(sys.argv[2], Path(sys.argv[3]))
print(repr(lock.take()), flush=True)
"""


class ContentionTimeout(TimeoutError):
    """A contender exceeded the bound, after its process was cleaned up."""

    def __init__(self, contender: subprocess.Popen[str]) -> None:
        super().__init__("contender did not complete promptly")
        self.returncode = contender.returncode
        self.pipes_closed = all(
            pipe is None or pipe.closed
            for pipe in (contender.stdin, contender.stdout, contender.stderr)
        )


def _readline_bounded(holder: subprocess.Popen[str]) -> str:
    assert holder.stdout is not None
    ready, _, _ = select.select([holder.stdout], [], [], HANDSHAKE_TIMEOUT_SECONDS)
    if not ready:
        raise TimeoutError("holder did not complete its lock handshake")
    return holder.stdout.readline()


@contextmanager
def _holder(
    adapter: str, profile: str, folder: Path
) -> Iterator[subprocess.Popen[str]]:
    holder = subprocess.Popen(
        [sys.executable, "-c", HOLDER, adapter, profile, str(folder)],
        cwd=ROOT,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        assert _readline_bounded(holder) == "acquired\n"
        yield holder
    finally:
        if holder.stdin is not None and not holder.stdin.closed:
            holder.stdin.close()
        if holder.poll() is None:
            holder.terminate()
            try:
                holder.wait(timeout=HANDSHAKE_TIMEOUT_SECONDS)
            except subprocess.TimeoutExpired:
                holder.kill()
                holder.wait(timeout=HANDSHAKE_TIMEOUT_SECONDS)
        if holder.stdout is not None:
            holder.stdout.close()
        if holder.stderr is not None:
            holder.stderr.close()


def _adapter(adapter: str) -> ModuleType:
    return import_module(adapter)


def _independent_contender(
    adapter: str, profile: str, folder: Path, plant: str = "none"
) -> bool:
    contender = subprocess.Popen(
        [
            sys.executable,
            "-c",
            CONTENDER,
            adapter,
            profile,
            str(folder),
            plant,
        ],
        cwd=ROOT,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        try:
            stdout, stderr = contender.communicate(timeout=HANDSHAKE_TIMEOUT_SECONDS)
        except subprocess.TimeoutExpired:
            contender.terminate()
            try:
                contender.communicate(timeout=HANDSHAKE_TIMEOUT_SECONDS)
            except subprocess.TimeoutExpired:
                contender.kill()
                contender.communicate(timeout=HANDSHAKE_TIMEOUT_SECONDS)
            for pipe in (contender.stdin, contender.stdout, contender.stderr):
                if pipe is not None and not pipe.closed:
                    pipe.close()
            raise ContentionTimeout(contender) from None
        assert contender.returncode == 0, stderr
        assert stdout in {"True\n", "False\n"}
        return stdout == "True\n"
    finally:
        for pipe in (contender.stdin, contender.stdout, contender.stderr):
            if pipe is not None and not pipe.closed:
                pipe.close()


def _assert_independently_contended(
    adapter: str, folder: Path, plant: str = "none"
) -> None:
    assert _independent_contender(adapter, "profile", folder, plant) is False


@pytest.mark.skipif(sys.platform == "win32", reason="requires real POSIX flock")
@pytest.mark.parametrize("adapter", ADAPTERS.values(), ids=ADAPTERS)
@pytest.mark.parametrize("forced", [False, True], ids=["release", "forced-exit"])
def test_independent_holder_lifetime(
    adapter: str, forced: bool, tmp_path: Path
) -> None:
    module = _adapter(adapter)
    with _holder(adapter, "profile", tmp_path) as holder:
        _assert_independently_contended(adapter, tmp_path)
        different = module.FileLock("other-profile", tmp_path)
        assert different.take() is True
        different.release()
        if forced:
            holder.kill()
            assert holder.wait(timeout=HANDSHAKE_TIMEOUT_SECONDS) < 0
        else:
            assert holder.stdin is not None
            holder.stdin.write("release\n")
            holder.stdin.flush()
            assert _readline_bounded(holder) == "released\n"
        # Explicit release is checked while the holder remains alive; forced exit
        # is checked while this parent remains alive.
        contender = module.FileLock("profile", tmp_path)
        assert contender.take() is True
        contender.release()


@pytest.mark.skipif(sys.platform == "win32", reason="requires real POSIX flock")
@pytest.mark.parametrize("adapter", ADAPTERS.values(), ids=ADAPTERS)
def test_contention_guard_detects_dropped_exclusivity(
    adapter: str, tmp_path: Path
) -> None:
    with _holder(adapter, "profile", tmp_path):
        with pytest.raises(AssertionError):
            _assert_independently_contended(adapter, tmp_path, "unlocked")
        _assert_independently_contended(adapter, tmp_path)


@pytest.mark.skipif(sys.platform == "win32", reason="requires real POSIX flock")
@pytest.mark.parametrize("adapter", ADAPTERS.values(), ids=ADAPTERS)
def test_contention_guard_bounds_blocking_and_reaps_child(
    adapter: str, tmp_path: Path
) -> None:
    with _holder(adapter, "profile", tmp_path):
        with pytest.raises(ContentionTimeout) as caught:
            _assert_independently_contended(adapter, tmp_path, "blocking")
        assert caught.value.returncode is not None
        assert caught.value.pipes_closed is True
        _assert_independently_contended(adapter, tmp_path)


@pytest.mark.parametrize(
    ("lock_type", "message"),
    [
        (LinuxFileLock, "flock is Linux's and macOS's"),
        (MacFileLock, "flock is macOS's and Linux's"),
    ],
)
def test_windows_reports_each_adapters_literal_unsupported_error(
    lock_type: Any, message: str, test_profile: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sys, "platform", "win32")
    with pytest.raises(OSError, match=f"^{message}$"):
        lock_type("profile", test_profile).take()


@pytest.mark.skipif(sys.platform == "win32", reason="requires real POSIX flock")
@pytest.mark.parametrize("lock_type", LOCK_TYPES)
@pytest.mark.parametrize("attempts", [3, 6])
def test_operation_counts_scale_by_scenario(
    lock_type: Any, attempts: int, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import fcntl

    counts = {"open": 0, "flock": 0, "close": 0}
    real_open = os.open
    real_flock = vars(fcntl)["flock"]
    real_close = os.close

    def count_open(*args: Any, **kwargs: Any) -> int:
        counts["open"] += 1
        return real_open(*args, **kwargs)

    def count_flock(fd: int, operation: int) -> Any:
        counts["flock"] += 1
        return real_flock(fd, operation)

    def count_close(fd: int) -> None:
        counts["close"] += 1
        real_close(fd)

    monkeypatch.setattr(os, "open", count_open)
    monkeypatch.setattr(fcntl, "flock", count_flock)
    monkeypatch.setattr(os, "close", count_close)
    for number in range(attempts):
        holder = lock_type(f"profile-{number}", tmp_path)
        contender = lock_type(f"profile-{number}", tmp_path)
        restarted = lock_type(f"profile-{number}", tmp_path)
        assert holder.take() is True
        assert counts == {
            "open": 3 * number + 1,
            "flock": 3 * number + 1,
            "close": 3 * number,
        }
        assert contender.take() is False
        assert counts == {
            "open": 3 * number + 2,
            "flock": 3 * number + 2,
            "close": 3 * number + 1,
        }
        holder.release()
        assert counts == {
            "open": 3 * number + 2,
            "flock": 3 * number + 2,
            "close": 3 * number + 2,
        }
        assert restarted.take() is True
        assert counts == {
            "open": 3 * number + 3,
            "flock": 3 * number + 3,
            "close": 3 * number + 2,
        }
        restarted.release()
    assert counts == {
        "open": 3 * attempts,
        "flock": 3 * attempts,
        "close": 3 * attempts,
    }
