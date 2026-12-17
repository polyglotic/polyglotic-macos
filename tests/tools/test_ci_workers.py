"""Exercise Linux capacity discovery and actual interprocess slot lifetimes."""

import json
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path
from threading import Barrier
from unittest.mock import patch

import pytest

from tools import ci_workers

linux = pytest.mark.skipif(sys.platform != "linux", reason="Linux runner resources")


@pytest.fixture(autouse=True)
def worker_env(monkeypatch: pytest.MonkeyPatch) -> None:
    # Simulated pools must never append to the enclosing CI lane's metrics.
    monkeypatch.delenv("CI_METRICS_PATH", raising=False)
    monkeypatch.delenv("POLYGLOTIC_TEST_WORKERS", raising=False)


@dataclass
class Machine:
    cpus: int = 32
    available: int = 16 * ci_workers.GIB


@pytest.fixture
def capacity() -> Machine:
    return Machine()


@pytest.fixture
def machine(
    capacity: Machine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Machine:
    # Only tests of shared budgets and lock lifetimes need a real slot directory.
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(
        ci_workers, "_resources", lambda: (capacity.cpus, capacity.available)
    )
    return capacity


@pytest.fixture
def memory_pool(capacity: Machine) -> type[ci_workers.WorkerPool]:
    # In sequential polls a closed stream marks a returned slot. Keep the
    # pool's actual acquire/release accounting for job limits and wait time.
    slots: list[BytesIO] = []
    previous = 0

    class MemoryPool(ci_workers.WorkerPool):
        def _reserve(self, want: int) -> None:
            nonlocal previous
            allocation = ci_workers._allocate(
                capacity.cpus,
                capacity.available,
                previous=previous,
                occupied=sum(not slot.closed for slot in slots),
                want=want,
            )
            previous = allocation.memory_limit
            for _ in range(allocation.grant):
                slot = BytesIO()
                slots.append(slot)
                self._slots.append(slot)

    return MemoryPool


@pytest.fixture
def runner(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    # Keep the cgroup lookup valid even when meminfo alone is missing.
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(ci_workers, "PROC", tmp_path)
    monkeypatch.setattr(ci_workers, "CGROUP", tmp_path / "cgroup")
    group = ci_workers.CGROUP / "jobs/runner"
    if sys.platform == "linux":
        monkeypatch.setattr(os, "sched_getaffinity", lambda pid: set(range(32)))
        (tmp_path / "self").mkdir()
        (tmp_path / "self/cgroup").write_text("0::/jobs/runner\n")
        group.mkdir(parents=True)
    return group


@linux
def test_affinity_quota_and_parent_memory_bound_new_workers(
    runner: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (ci_workers.PROC / "meminfo").write_text(
        f"MemAvailable: {16 * ci_workers.GIB // 1024} kB\n"
    )
    (runner / "cpu.max").write_text("max 100000")
    (runner / "memory.max").write_text("max")

    def workers() -> int:
        return ci_workers._allocate(
            *ci_workers._resources(), previous=0, occupied=0, want=20
        ).grant

    assert workers() == 8
    (ci_workers.PROC / "meminfo").write_text(
        f"MemAvailable: {12 * ci_workers.GIB // 1024} kB\n"
    )
    assert workers() == 6
    (runner.parent / "cpu.max").write_text("550000 100000")
    assert workers() == 5
    (runner.parent / "memory.max").write_text(str(10 * ci_workers.GIB))
    (runner.parent / "memory.current").write_text(str(ci_workers.GIB))
    assert workers() == 4

    # Exercise the entire admission path when affinity is the tightest limit.
    monkeypatch.setattr(os, "sched_getaffinity", lambda pid: {5, 7})
    with ci_workers.WorkerPool(20) as pool:
        assert pool.acquire() == 2
    (runner / "cpu.max").write_text("50000 100000")
    assert workers() == 1


@linux
def test_concurrent_jobs_share_headroom_and_reuse_released_slots(
    capacity: Machine,
    memory_pool: type[ci_workers.WorkerPool],
) -> None:
    with memory_pool(20) as first, memory_pool(20) as second:
        assert first.acquire(3) == 3
        assert second.acquire() == 5
        assert first.acquire() == 0
        second.release(2)
        # Three active workers here and three in the other job have already
        # consumed memory. Subtracting them again would lose both free slots.
        capacity.available = 7 * ci_workers.GIB
        assert first.acquire() == 2
    with memory_pool(20) as next_job:
        assert next_job.acquire() == 2


@linux
def test_pressure_blocks_growth_but_an_idle_small_host_can_run_serially(
    capacity: Machine,
    memory_pool: type[ci_workers.WorkerPool],
) -> None:
    with memory_pool(8) as pool:
        assert pool.acquire(2) == 2
        capacity.available = 1_000_000 * 1024
        assert pool.acquire() == 0
        with memory_pool(8) as peer:
            assert peer.acquire() == 0
    with memory_pool(8) as pool:
        assert pool.acquire() == 1
        assert pool.acquire() == 0


@linux
def test_another_process_sees_the_same_slots_and_cannot_leak_them(
    machine: Machine,
) -> None:
    with ci_workers.WorkerPool(8) as pool:
        assert pool.acquire(6) == 6
        # Exit without unwinding the context, as on cancellation.
        subprocess.run(
            [
                sys.executable,
                "-B",
                "-c",
                """
import os
from tools import ci_workers
ci_workers._resources = lambda: (32, 16 * ci_workers.GIB)
with ci_workers.WorkerPool(8) as other:
    assert other.acquire() == 2
    os._exit(0)
""",
            ],
            check=True,
            timeout=15,
        )
        assert pool.acquire() == 2


@linux
def test_override_caps_workers_and_never_increases_machine_capacity(
    memory_pool: type[ci_workers.WorkerPool], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("POLYGLOTIC_TEST_WORKERS", "3")
    with memory_pool(10) as pool:
        assert pool.acquire() == 3
        assert pool.acquire() == 0
    monkeypatch.setenv("POLYGLOTIC_TEST_WORKERS", "100")
    with memory_pool(10) as pool:
        assert pool.acquire() == 8
    with memory_pool(2) as pool:
        assert pool.acquire() == 2
    monkeypatch.setenv("POLYGLOTIC_TEST_WORKERS", "0")
    with pytest.raises(ValueError, match="positive"):
        memory_pool(10)


def test_missing_resources_allow_only_one_worker_at_a_time(runner: Path) -> None:
    with ci_workers.WorkerPool(8) as pool:
        assert pool.acquire() == 1
        assert pool.acquire() == 0
        pool.release(1)
        assert pool.acquire() == 1


def test_nested_numeric_work_keeps_one_thread_and_the_parent_env(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("OPENBLAS_NUM_THREADS", "32")
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    env = ci_workers.worker_env()
    assert env["OPENBLAS_NUM_THREADS"] == env["OMP_NUM_THREADS"] == "1"
    assert env["QT_QPA_PLATFORM"] == "offscreen"
    assert os.environ["OPENBLAS_NUM_THREADS"] == "32"


@linux
def test_simultaneous_jobs_share_one_budget_from_the_first_poll(
    machine: Machine,
) -> None:
    start = Barrier(4, timeout=10)

    def reserve(pool: ci_workers.WorkerPool) -> int:
        start.wait()
        return pool.acquire(3)

    with ExitStack() as stack:
        pools = [stack.enter_context(ci_workers.WorkerPool(3)) for _ in range(4)]
        with ThreadPoolExecutor(max_workers=4) as workers:
            granted = sum(workers.map(reserve, pools))
        # A contender can lose the initial lock race and retry next poll.
        assert granted + sum(pool.acquire() for pool in pools) == 8


@linux
def test_persisted_budget_tracks_falling_and_recovering_headroom(
    machine: Machine,
) -> None:
    # Each pool must see the ceiling the other wrote, even when the next
    # poll sees the same free memory before a pending worker starts.
    with ci_workers.WorkerPool(8) as first, ci_workers.WorkerPool(8) as second:
        assert first.acquire(1) == 1
        machine.available = 5 * ci_workers.GIB
        assert second.acquire() == 1
        assert first.acquire() == 0
        machine.available = 16 * ci_workers.GIB
        assert first.acquire() == 6

        # The second pool can reuse both slots only if the first persisted
        # the higher ceiling. Under severe pressure even a free slot must wait.
        first.release(2)
        machine.available = 7 * ci_workers.GIB
        assert second.acquire() == 2
        first.release(2)
        machine.available = 1_000_000 * 1024
        assert first.acquire() == 0
        # A new job must still share the locks instead of starting privately.
        with ci_workers.WorkerPool(8) as peer:
            assert peer.acquire() == 0

    # A fresh job must discard the old ceiling once the last lock closes.
    machine.available = 7 * ci_workers.GIB
    with ci_workers.WorkerPool(20) as next_job:
        assert next_job.acquire() == 2
    machine.available = 1_000_000 * 1024
    with ci_workers.WorkerPool(8) as small:
        assert small.acquire() == 1
        assert small.acquire() == 0


@linux
def test_a_drop_to_one_free_worker_is_shared_across_pending_starts(
    capacity: Machine,
    memory_pool: type[ci_workers.WorkerPool],
) -> None:
    with ExitStack() as stack:
        jobs = [stack.enter_context(memory_pool(8)) for _ in range(4)]
        assert jobs[0].acquire(1) == 1
        capacity.available = 5 * ci_workers.GIB
        # Other workers are loading. Re-reading the same headroom gives no
        # evidence that the last worker's allocation is already reflected.
        assert sum(job.acquire() for job in jobs[1:]) == 1
        assert sum(job.acquire() for job in jobs) == 0
        capacity.available = 16 * ci_workers.GIB
        assert jobs[2].acquire() == 6


@linux
def test_pressure_cannot_reuse_slot_zero_while_another_slot_is_busy(
    machine: Machine,
) -> None:
    with ci_workers.WorkerPool(8) as first, ci_workers.WorkerPool(8) as second:
        assert first.acquire(1) == second.acquire(1) == 1
        first.release(1)
        machine.cpus = 1
        machine.available = 2_000_000 * 1024
        assert first.acquire() == 0
        second.release(1)
        assert first.acquire() == 1


@linux
def test_timing_waiters_get_the_next_slots_without_exceeding_capacity(
    machine: Machine,
) -> None:
    machine.cpus = 3
    with (
        ci_workers.WorkerPool(8) as batches,
        ci_workers.WorkerPool(2, timing=True) as first,
        ci_workers.WorkerPool(1, timing=True) as second,
    ):
        assert batches.acquire() == 3
        assert first.acquire() == second.acquire() == 0
        # Faster functional polling must not steal a released slot.
        batches.release(1)
        assert batches.acquire() == 0
        assert first.acquire() == 1
        assert second.acquire() == 0
        batches.release(2)
        assert batches.acquire() == 0
        assert second.acquire() == 1
        assert first.acquire() == 0
        # Only pending timing jobs have priority. Once both have started,
        # functional work can fill the last slot again.
        assert batches.acquire() == 1


@linux
def test_cancelled_timing_waiters_cannot_block_functional_jobs(
    machine: Machine,
) -> None:
    machine.cpus = 1
    with ci_workers.WorkerPool(8) as batches:
        assert batches.acquire() == 1
        with ci_workers.WorkerPool(1, timing=True) as waiting:
            assert waiting.acquire() == 0
            batches.release(1)
            assert batches.acquire() == 0
        assert batches.acquire() == 1
        subprocess.run(
            [
                sys.executable,
                "-B",
                "-c",
                """
import os
from tools import ci_workers
ci_workers._resources = lambda: (1, 16 * ci_workers.GIB)
with ci_workers.WorkerPool(1, timing=True) as waiting:
    assert waiting.acquire() == 0
    os._exit(0)
""",
            ],
            check=True,
            timeout=15,
        )
        batches.release(1)
        assert batches.acquire() == 1


@linux
def test_only_time_with_no_running_workers_counts_as_wait(
    memory_pool: type[ci_workers.WorkerPool],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    # Both lanes must append readable records to the same metrics file.
    path = tmp_path / "metrics"
    monkeypatch.setenv("CI_METRICS_PATH", str(path))
    now = 0
    monkeypatch.setattr(ci_workers, "monotonic", lambda: now)
    with memory_pool(8) as peer:
        assert peer.acquire() == 8
        with memory_pool(4) as batches:
            assert batches.acquire() == 0
            now = 3
            peer.release(2)
            assert batches.acquire() == 2
            now = 4
            batches.release(1)
            assert batches.acquire() == 1
            now = 8
            batches.release(2)
            assert peer.acquire() == 2
            assert batches.acquire() == 0
            now = 10
            peer.release(1)
            assert batches.acquire() == 1
            now = 12
        assert "functional wait=5.00s running=7.00s" in capsys.readouterr().out

    batches_row, peer_row = map(json.loads, path.read_text("utf-8").splitlines())
    assert batches_row["wait_s"] == 5 and batches_row["running_s"] == 7
    assert batches_row["peak_workers"] == 2 and peer_row["peak_workers"] == 8
    assert batches_row["peak_process_kib"] > 0


def test_metrics_write_failure_preserves_lane_failure(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("CI_METRICS_PATH", "metrics.jsonl")
    for error in (PermissionError, IsADirectoryError):
        with (
            patch.object(Path, "open", side_effect=error),
            pytest.raises(RuntimeError, match="lane failed"),
            ci_workers.WorkerPool(1),
        ):
            raise RuntimeError("lane failed")
        assert "could not append metrics" in capsys.readouterr().err
