"""Exercise Linux capacity discovery and actual interprocess slot lifetimes."""

import json
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from pathlib import Path
from threading import Barrier

import pytest

from tools import ci_workers

linux = pytest.mark.skipif(sys.platform != "linux", reason="Linux runner resources")


@pytest.fixture
def machine(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("POLYGLOTIC_TEST_WORKERS", raising=False)
    monkeypatch.setattr(
        os, "sched_getaffinity", lambda pid: set(range(32)), raising=False
    )
    monkeypatch.setattr(ci_workers, "PROC", tmp_path)
    root = tmp_path / "cgroup"
    monkeypatch.setattr(ci_workers, "CGROUP", root)
    (tmp_path / "self").mkdir()
    (tmp_path / "self/cgroup").write_text("0::/jobs/runner\n")
    (tmp_path / "meminfo").write_text(
        f"MemAvailable: {16 * ci_workers.GIB // 1024} kB\n"
    )
    runner = root / "jobs/runner"
    runner.mkdir(parents=True)
    (runner / "cpu.max").write_text("max 100000")
    (runner / "memory.max").write_text("max")
    return runner


@linux
def test_affinity_quota_and_parent_memory_bound_new_workers(
    machine: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with ci_workers.WorkerPool(20) as pool:
        assert pool.acquire() == 8
    (machine.parent / "cpu.max").write_text("550000 100000")
    with ci_workers.WorkerPool(20) as pool:
        assert pool.acquire() == 5
    (machine.parent / "memory.max").write_text(str(10 * ci_workers.GIB))
    (machine.parent / "memory.current").write_text(str(ci_workers.GIB))
    with ci_workers.WorkerPool(20) as pool:
        assert pool.acquire() == 4
    monkeypatch.setattr(os, "sched_getaffinity", lambda pid: {5, 7})
    with ci_workers.WorkerPool(20) as pool:
        assert pool.acquire() == 2
    (machine / "cpu.max").write_text("50000 100000")
    with ci_workers.WorkerPool(20) as pool:
        assert pool.acquire() == 1


@linux
def test_concurrent_jobs_share_headroom_and_reuse_released_slots(machine: Path) -> None:
    with ci_workers.WorkerPool(20) as first, ci_workers.WorkerPool(20) as second:
        assert first.acquire(3) == 3
        assert second.acquire() == 5
        assert first.acquire() == 0
        second.release(2)
        # Three active workers here and three in the other job have already
        # consumed memory. Subtracting them again would lose both free slots.
        (ci_workers.PROC / "meminfo").write_text(
            f"MemAvailable: {7 * ci_workers.GIB // 1024} kB"
        )
        assert first.acquire() == 2
    with ci_workers.WorkerPool(20) as next_job:
        assert next_job.acquire() == 2


@linux
def test_pressure_blocks_growth_but_an_idle_small_host_can_run_serially(
    machine: Path,
) -> None:
    with ci_workers.WorkerPool(8) as pool:
        assert pool.acquire(2) == 2
        (ci_workers.PROC / "meminfo").write_text("MemAvailable: 1000000 kB")
        assert pool.acquire() == 0
        with ci_workers.WorkerPool(8) as peer:
            assert peer.acquire() == 0
    with ci_workers.WorkerPool(8) as pool:
        assert pool.acquire() == 1
        assert pool.acquire() == 0


@linux
def test_another_process_sees_the_same_slots_and_cannot_leak_them(
    machine: Path,
) -> None:
    with ci_workers.WorkerPool(8) as pool:
        assert pool.acquire(6) == 6
        # Exit without unwinding the context, as on cancellation.
        subprocess.run(
            [
                sys.executable,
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
    machine: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("POLYGLOTIC_TEST_WORKERS", "3")
    with ci_workers.WorkerPool(10) as pool:
        assert pool.acquire() == 3
        assert pool.acquire() == 0
    monkeypatch.setenv("POLYGLOTIC_TEST_WORKERS", "100")
    with ci_workers.WorkerPool(10) as pool:
        assert pool.acquire() == 8
    with ci_workers.WorkerPool(2) as pool:
        assert pool.acquire() == 2
    monkeypatch.setenv("POLYGLOTIC_TEST_WORKERS", "0")
    with pytest.raises(ValueError, match="positive"):
        ci_workers.WorkerPool(10)


def test_missing_resources_allow_only_one_worker_at_a_time(machine: Path) -> None:
    (ci_workers.PROC / "meminfo").unlink()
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
def test_simultaneous_jobs_share_one_budget_from_the_first_poll(machine: Path) -> None:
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
def test_a_drop_to_one_free_worker_is_shared_across_pending_starts(
    machine: Path,
) -> None:
    def available(gib: int) -> None:
        (ci_workers.PROC / "meminfo").write_text(
            f"MemAvailable: {gib * ci_workers.GIB // 1024} kB"
        )

    with ExitStack() as stack:
        jobs = [stack.enter_context(ci_workers.WorkerPool(8)) for _ in range(4)]
        assert jobs[0].acquire(1) == 1
        available(5)
        # Other workers are loading. Re-reading the same headroom gives no
        # evidence that the last worker's allocation is already reflected.
        assert sum(job.acquire() for job in jobs[1:]) == 1
        assert sum(job.acquire() for job in jobs) == 0
        available(16)
        assert jobs[2].acquire() == 6


@linux
def test_pressure_cannot_reuse_slot_zero_while_another_slot_is_busy(
    machine: Path,
) -> None:
    with ci_workers.WorkerPool(8) as first, ci_workers.WorkerPool(8) as second:
        assert first.acquire(1) == second.acquire(1) == 1
        first.release(1)
        (machine / "cpu.max").write_text("100000 100000")
        (ci_workers.PROC / "meminfo").write_text("MemAvailable: 2000000 kB")
        assert first.acquire() == 0
        second.release(1)
        assert first.acquire() == 1


@linux
def test_timing_waiters_get_the_next_slots_without_exceeding_capacity(
    machine: Path,
) -> None:
    (machine / "cpu.max").write_text("300000 100000")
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
def test_cancelled_timing_waiters_cannot_block_functional_jobs(machine: Path) -> None:
    (machine / "cpu.max").write_text("100000 100000")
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
    machine: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    path = machine / "metrics"
    monkeypatch.setenv("CI_METRICS_PATH", str(path))
    now = 0
    monkeypatch.setattr(ci_workers, "monotonic", lambda: now)
    with ci_workers.WorkerPool(8) as peer:
        assert peer.acquire() == 8
        with ci_workers.WorkerPool(4) as batches:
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
    machine: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CI_METRICS_PATH", str(machine))
    with pytest.raises(RuntimeError, match="lane failed"), ci_workers.WorkerPool(1):
        raise RuntimeError("lane failed")
