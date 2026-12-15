"""Linux pytest capacity shared by Desktop and Server on the same runner account.

Both repositories ship this module so that a checkout runs on its own.
Keep the slot names and memory units in sync across the two copies.
"""

from __future__ import annotations

import json
import os
import sys
from contextlib import AbstractContextManager
from pathlib import Path
from time import monotonic
from types import TracebackType
from typing import BinaryIO

PROC = Path("/proc")
CGROUP = Path("/sys/fs/cgroup")
GIB = 1024**3
# Desktop batches peaked around 1.1 GiB. Leave room for their children,
# then reserve memory once across all runners for Docker and other jobs.
PER_WORKER = 3 * GIB // 2
RESERVE = 3 * GIB


def worker_env() -> dict[str, str]:
    """Keep each worker's numeric libraries inside its single CPU slot."""
    return dict(
        os.environ,
        OMP_NUM_THREADS="1",
        OPENBLAS_NUM_THREADS="1",
        MKL_NUM_THREADS="1",
        NUMEXPR_NUM_THREADS="1",
        BLIS_NUM_THREADS="1",
    )


def _resources() -> tuple[int, int]:
    """Usable CPUs and available bytes, including inherited cgroup v2 limits."""
    if sys.platform != "linux":
        raise OSError("Linux resource information unavailable")
    cpus = len(os.sched_getaffinity(0))
    meminfo = (PROC / "meminfo").read_text().splitlines()
    available = next(
        int(line.split()[1]) * 1024
        for line in meminfo
        if line.startswith("MemAvailable:")
    )
    groups = (PROC / "self/cgroup").read_text().splitlines()
    group = next(line[3:] for line in groups if line.startswith("0::/"))
    folder = CGROUP / Path(group).relative_to("/")
    if ".." in folder.parts or not folder.is_dir():
        raise OSError("Cannot locate process cgroup")
    while True:
        # The root can omit either controller. A systemd service's parent
        # slice can enforce a tighter limit than the service itself.
        cpu = folder / "cpu.max"
        if cpu.exists():
            quota, period = cpu.read_text().split()
            if quota != "max":
                cpus = min(cpus, int(quota) // int(period))
        memory = folder / "memory.max"
        if memory.exists() and (cap := memory.read_text().strip()) != "max":
            used = int((folder / "memory.current").read_text())
            available = min(available, int(cap) - used)
        if folder == CGROUP:
            return max(1, cpus), max(0, available)
        folder = folder.parent


def _lock(file: BinaryIO, *, shared: bool = False) -> bool:
    if sys.platform != "linux":
        raise OSError("Linux slot locks unavailable")
    import fcntl

    try:
        mode = fcntl.LOCK_SH if shared else fcntl.LOCK_EX
        fcntl.flock(file, mode | fcntl.LOCK_NB)
    except BlockingIOError:
        return False
    return True


def _peak_process_kib() -> int | None:
    if sys.platform != "linux":
        return None
    try:
        import resource

        # Serial pytest runs here, while xdist workers are child processes.
        return max(
            resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
            resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss,
        )
    except (ImportError, OSError, ValueError):
        return None


class WorkerPool(AbstractContextManager["WorkerPool"]):
    """Hold one lock per running worker. Closing a descriptor returns its slot."""

    def __init__(self, max_workers: int, *, timing: bool = False):
        override = int(os.environ.get("POLYGLOTIC_TEST_WORKERS", max_workers))
        if override < 1:
            raise ValueError("POLYGLOTIC_TEST_WORKERS must be positive")
        self._limit = 1 if timing else min(max_workers, override)
        self._timing = timing
        self._waiter: BinaryIO | None = None
        self._start = monotonic()
        self._running_since: float | None = None
        self._running = 0.0
        self._peak_workers = 0
        self._slots: list[BinaryIO] = []
        self._serial = sys.platform != "linux"
        self._busy = False
        self._logged = False

    def acquire(self, limit: int | None = None) -> int:
        """Try to reserve additional workers without waiting. Zero means retry."""
        want = self._limit - len(self._slots)
        if limit is not None:
            want = min(want, limit)
        if want <= 0:
            return 0
        before = len(self._slots)
        if not self._serial:
            try:
                self._reserve(want)
            except (OSError, ValueError, RuntimeError) as error:
                print(f"ci_workers: {error!r}, falling back to serial", flush=True)
                self._serial = True
        gained = len(self._slots) - before
        if gained:
            print(
                f"ci_workers: reserved {gained}, now holding {len(self._slots)}",
                flush=True,
            )
        elif self._serial and not self._slots and not self._busy:
            self._busy = True
            gained = 1
        self._peak_workers = max(self._peak_workers, before + gained)
        if gained and not before:
            self._stop_waiting()
            self._running_since = monotonic()
        return gained

    def _stop_waiting(self) -> None:
        if self._waiter is not None:
            self._waiter.close()
            self._waiter = None

    def _reserve(self, want: int) -> None:
        folder = Path.home() / ".cache/ci-polyglotic-workers"
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        # Timing jobs share a lock across retries so that faster functional
        # polls cannot reclaim the next slot. A cancelled process releases
        # its claim automatically, even when killed between polls.
        waiting = folder / "timing"
        if self._timing and self._waiter is None:
            self._waiter = waiting.open("ab")
            if not _lock(self._waiter, shared=True):
                self._stop_waiting()
                return
        # Serialize only admission. Keep each worker's separate slot locked
        # until it finishes, so cancellation returns capacity automatically.
        with (folder / "budget").open("a+b") as budget:
            if not _lock(budget):
                return
            if not self._timing:
                with waiting.open("ab") as probe:
                    if not _lock(probe):
                        return
            self._admit(want, folder, budget)

    def _admit(self, want: int, folder: Path, budget: BinaryIO) -> None:
        try:
            cpus, available = _resources()
        except (
            OSError,
            ValueError,
            IndexError,
            StopIteration,
            ZeroDivisionError,
        ) as error:
            # Keep coordinating through slot zero if only the probes failed.
            if not self._logged:
                print(f"ci_workers: {error!r}, using one worker", flush=True)
            cpus, available = 1, 0
        # Count all live slots, even those outside this job's CPU affinity.
        # Probe their locks because a cancelled job leaves files behind.
        occupied = 0
        for path in folder.iterdir():
            if path.name.isdecimal():
                with path.open("ab") as slot:
                    occupied += not _lock(slot)

        free = max(0, (available - RESERVE) // PER_WORKER)
        budget.seek(0)
        previous = int(budget.read() or b"0")
        # A worker can be loading (already reserved) or resident (already
        # reflected in free memory). Clamp the previous ceiling to this range
        # so polling cannot repeatedly spend a single new reading. Recover
        # conservatively as headroom returns. An idle pool starts fresh.
        ceiling = max(1, free, min(previous, occupied + free))
        if ceiling != previous:
            budget.truncate(0)
            budget.write(str(ceiling).encode())
            budget.flush()
        ceiling = min(cpus, ceiling)
        if not self._logged:
            print(
                f"ci_workers: {cpus} CPUs, {available / GIB:.2f} GiB available, "
                f"{ceiling} shared slots, job limit {self._limit}",
                flush=True,
            )
            self._logged = True
        remaining = min(want, ceiling - occupied)
        if remaining <= 0:
            return
        for index in range(ceiling):
            slot = (folder / str(index)).open("ab")
            if not _lock(slot):
                slot.close()
                continue
            self._slots.append(slot)
            remaining -= 1
            if not remaining:
                break

    def release(self, count: int) -> None:
        """Return finished workers' slots before asking for more work."""
        if self._busy and count:
            self._busy = False
            count -= 1
        for _ in range(count):
            self._slots.pop().close()
        # Measure wall time with at least one running worker. Desktop can
        # lose all slots and queue again between batches.
        if not self._slots and not self._busy and self._running_since is not None:
            self._running += monotonic() - self._running_since
            self._running_since = None

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self._stop_waiting()
        self.release(len(self._slots) + self._busy)
        wait = monotonic() - self._start - self._running
        lane = "timing" if self._timing else "functional"
        print(
            f"ci_workers: {lane} wait={wait:.2f}s running={self._running:.2f}s",
            flush=True,
        )
        if path := os.getenv("CI_METRICS_PATH"):
            row = {
                "lane": lane,
                "wait_s": wait,
                "running_s": self._running,
                "peak_workers": self._peak_workers,
                "peak_process_kib": _peak_process_kib(),
            }
            try:
                with Path(path).open("a", encoding="utf-8") as stream:
                    stream.write(json.dumps(row) + "\n")
            except (OSError, ValueError):
                # Reporting must preserve the pytest result, including failures.
                print("ci_workers: could not append metrics", file=sys.stderr)
