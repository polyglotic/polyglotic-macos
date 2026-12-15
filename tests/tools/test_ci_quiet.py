"""Exercise standalone timing against the real cross-job Linux locks."""

import sys
from pathlib import Path

import pytest
from tests.tools.test_linux_ci import run_lane
from tools.ci_quiet import quiet_timing_pool
from tools.ci_workers import WorkerPool

from tools import ci_quiet, ci_workers, linux_ci


def test_timing_collects_other_measurements_despite_a_broken_module(
    tmp_path: Path,
) -> None:
    tests = tmp_path / "tests"
    tests.mkdir()
    (tests / "test_error.py").write_text("raise RuntimeError('broken module')")
    (tests / "test_timed.py").write_text(
        "import pytest\n@pytest.mark.timing\ndef test_timed(): pass"
    )
    result = run_lane(tmp_path, "timing")
    assert result.returncode == 1, result.stdout + result.stderr
    assert "broken module" in result.stdout
    assert "1 failed, 1 passed" in result.stdout


@pytest.fixture
def locks(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    if sys.platform != "linux":
        pytest.skip("Linux runner leases")
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("POLYGLOTIC_TEST_WORKERS", raising=False)
    monkeypatch.setattr(ci_workers, "_resources", lambda: (4, 16 * ci_workers.GIB))
    folder = tmp_path / ".cache/ci-polyglotic-workers"
    folder.mkdir(parents=True)
    return folder


def test_standalone_workflow_requires_a_timing_selection(
    locks: Path, tmp_path: Path
) -> None:
    tests = tmp_path / "tests"
    tests.mkdir()
    empty = run_lane(tmp_path, "timing", quiet=True)
    assert empty.returncode == 2 and "No test batches found" in empty.stderr
    (tests / "test_plain.py").write_text("def test_plain(): pass")
    result = run_lane(tmp_path, "timing", quiet=True)
    assert result.returncode == pytest.ExitCode.NO_TESTS_COLLECTED, (
        result.stdout + result.stderr
    )
    ordinary = run_lane(tmp_path, "timing")
    assert ordinary.returncode == 0, ordinary.stdout + ordinary.stderr


def test_busy_pool_keeps_admitting_work_until_the_grace_period_ends(
    locks: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with WorkerPool(4) as peer, quiet_timing_pool() as quiet:
        assert peer.acquire(1) == 1
        assert quiet.acquire() == 0
        assert peer.acquire(1) == 1
        monkeypatch.setattr(ci_quiet, "GRACE_SECONDS", 0)
        assert quiet.acquire() == 0
        assert peer.acquire() == 0
        peer.release(2)
        assert peer.acquire() == 0
        assert quiet.acquire() == 1
        assert peer.acquire() == 0
        with WorkerPool(1, timing=True) as release, quiet_timing_pool() as other:
            assert release.acquire() == other.acquire() == 0
    with WorkerPool(4) as next_job:
        assert next_job.acquire() == 4


def test_quiet_admission_waits_for_in_flight_admission_and_out_of_range_slots(
    locks: Path,
) -> None:
    with quiet_timing_pool() as quiet, (locks / "99").open("wb") as slot:
        with (locks / "budget").open("wb") as budget:
            assert ci_workers._lock(budget)
            assert quiet.acquire() == 0
            assert ci_workers._lock(slot)
        assert quiet.acquire() == 0
        slot.close()
        assert quiet.acquire() == 1
        with (locks / "budget").open("ab") as budget:
            assert ci_workers._lock(budget)


def test_wait_timeout_reopens_admission_without_taking_a_slot(
    locks: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(ci_quiet, "GRACE_SECONDS", 0)
    with WorkerPool(4) as peer:
        assert peer.acquire(1) == 1
        with pytest.raises(SystemExit, match="Timed out"), quiet_timing_pool() as quiet:
            assert quiet.acquire() == peer.acquire() == 0
            monkeypatch.setattr(ci_quiet, "WAIT_SECONDS", 0)
            quiet.acquire()
        assert peer.acquire() == 3


def test_broken_accounting_cannot_trigger_unlocked_serial_timing(locks: Path) -> None:
    (locks / "budget").write_text("invalid")
    with (
        pytest.raises(SystemExit, match="Cannot reserve"),
        quiet_timing_pool() as quiet,
    ):
        quiet.acquire()


def test_stalled_measurement_stops_and_returns_capacity(
    locks: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(linux_ci, "QUIET_RUN_SECONDS", 0)
    monkeypatch.chdir(tmp_path)
    test = tmp_path / "test_stuck.py"
    test.write_text("import time\ndef test_stuck(): time.sleep(60)")
    with pytest.raises(SystemExit, match="measurement deadline"):
        linux_ci._run(
            "timing", [[str(test)]], tmp_path, tmp_path / "history", quiet=True
        )
    with WorkerPool(4) as peer:
        assert peer.acquire() == 4
