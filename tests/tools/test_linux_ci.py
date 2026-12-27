"""Run the Linux entrypoint against small suites with real pytest and JUnit."""

import itertools
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, Self

import pytest

from tools import ci_cache, ci_workers, linux_ci


def run_lane(
    root: Path,
    lane: str,
    *,
    with_time: bool = True,
    with_cache: bool = False,
    options: str = "",
    quiet: bool = False,
) -> subprocess.CompletedProcess[str]:
    project = Path(__file__).resolve().parents[2]
    config = root / "pytest.ini"
    if not config.exists():
        config.write_text("[pytest]\nmarkers = timing: wall clock\n")
    # Each batch gets a fresh cache which the lane immediately deletes.
    # Only the scratch cleanup probe needs pytest to populate it.
    if not with_cache:
        options = f"-p no:cacheprovider {options}"
    env = root / "env"
    handoff = (
        dict(line.split("=", 1) for line in env.read_text().splitlines())
        if env.exists()
        else {}
    )
    return subprocess.run(
        [sys.executable, "-m", "tools.linux_ci", lane, *(["--quiet"] if quiet else [])],
        cwd=root,
        check=False,
        env={
            **os.environ,
            # A nested lane must never wait for a slot held by its parent.
            "HOME": str(root),
            linux_ci.TIMING_FILES: handoff.get(linux_ci.TIMING_FILES, ""),
            "GITHUB_ENV": str(root / "env"),
            "PATH": os.environ["PATH"] if with_time else str(root),
            "CI_METRICS_PATH": str(root / "metrics"),
            "GITHUB_STEP_SUMMARY": str(root / "summary"),
            "PYTHONPATH": os.pathsep.join(map(str, (project / "src", project))),
            # Expose the judge's warning on a passing test.
            "PYTEST_ADDOPTS": f"-s --tb=short {options}",
            "GITHUB_ACTIONS": "true",
            "RUNNER_ENVIRONMENT": "self-hosted",
            "GITHUB_EVENT_NAME": "pull_request",
            "POLYGLOTIC_BUDGETS_NOT_JUDGED": "0",
        },
        timeout=30,
        capture_output=True,
        encoding="utf-8",
        errors="replace",
    )


@pytest.mark.skipif(sys.platform != "linux", reason="Linux PR frame notice")
@pytest.mark.parametrize("fails", [False, True])
def test_both_lanes_keep_the_budget_judges_verdict(tmp_path: Path, fails: bool) -> None:
    tests = tmp_path / "tests"
    tests.mkdir()
    (tests / "test_frames.py").write_text(
        f"""
from pathlib import Path

import pytest

from tests.budget_judge import Sampled, within
from polyglotic_desktop.perf.budgets import FRAME, SLOT


@pytest.mark.parametrize("lane", ["functional", pytest.param("timing", marks=pytest.mark.timing)])
def test_frame(lane):
    import os
    assert "CI_METRICS_PATH" not in os.environ
    with Path("runs").open("a") as log:
        print(lane, file=log)
    # A median miss is advisory on Linux PRs only while every run fits the slot.
    duration = {"SLOT.ms" if fails else "FRAME.ms"} + 1
    within(FRAME, lambda: Sampled((duration,), busy=0.0))
"""
    )
    for lane in ("functional", "timing"):
        result = run_lane(tmp_path, lane, quiet=lane == "timing")
        output = result.stdout + result.stderr
        assert result.returncode == int(fails), output
        assert f"ci_workers: {lane} wait=" in output and "running=" in output
        if fails:
            assert "ms (any one run" in output
            assert "1 failed, 0 passed" in output
            assert "::warning" not in output
        else:
            assert "::warning title=Timing notice" in output
    assert (tmp_path / "runs").read_text().splitlines() == ["functional", "timing"]
    rows = (tmp_path / "metrics").read_text("utf-8").splitlines()
    output = json.loads(rows.pop(0))
    assert output["lane"] == "functional" and output["output_blocks"] >= 0
    assert output["complete"] is True
    assert "[functional]" not in str(output)
    for lane, batch, pool in zip(
        ("functional", "timing"), rows[::2], rows[1::2], strict=True
    ):
        record = json.loads(batch)
        assert record["lane"] == json.loads(pool)["lane"] == lane
        assert record["batch"] == 1 and record["seconds"] > 0
        assert json.loads(pool).get("expected_output_rows") == (
            1 if lane == "functional" else None
        )


@pytest.mark.skipif(sys.platform != "linux", reason="Linux batch output metrics")
def test_functional_output_counts_empty_and_serial_batches(tmp_path: Path) -> None:
    # Exercise the real planner, worker hooks and final lane record together.
    tests = tmp_path / "tests"
    (tests / "shell").mkdir(parents=True)
    (tests / "test_timing.py").write_text(
        "import pytest\n@pytest.mark.timing\ndef test_timing(): pass\n"
    )
    (tests / "test_example.py").write_text("def test_example(): pass\n")
    (tests / "shell/test_stalled_scan.py").write_text(
        "from tools import pytest_empty_ok\n"
        "def test_quit():\n"
        "    pytest_empty_ok.output_blocks = lambda: None\n"
    )
    result = run_lane(tmp_path, "functional")
    assert result.returncode == 0, result.stdout + result.stderr
    rows = [
        json.loads(line) for line in (tmp_path / "metrics").read_text().splitlines()
    ]
    assert rows[-1]["expected_output_rows"] == 3
    reports = [row for row in rows if "output_blocks" in row]
    assert [row["complete"] for row in reports] == [True, True, False]
    assert any(row["output_blocks"] == 0 for row in reports[:2])


def test_standalone_timing_keeps_one_complete_report_even_on_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tests = tmp_path / "tests"
    tests.mkdir()
    reports = tmp_path / "reports"
    reports.mkdir()
    monkeypatch.setenv("CI_TIMING_REPORTS", str(reports))
    for name in ("pass", "fail"):
        (tests / f"test_{name}.py").write_text(
            "import os, pytest\n"
            "from pathlib import Path\n"
            "@pytest.mark.timing\n"
            f"def test_{name}():\n"
            "    assert 'CI_TIMING_REPORTS' not in os.environ\n"
            "    with Path(os.environ['GITHUB_STEP_SUMMARY']).open('a') as out:\n"
            f"        print('{name}', file=out)\n"
            f"    assert {name == 'pass'}\n"
        )
    result = run_lane(tmp_path, "timing", quiet=True)
    assert result.returncode == 1, result.stdout + result.stderr
    assert "1 failed, 1 passed" in result.stdout
    assert (reports / "1-summary.md").read_text().splitlines() == ["fail", "pass"]
    xml = (reports / "1-report.xml").read_text()
    assert 'test_fail"' in xml and 'test_pass"' in xml
    assert len((tmp_path / "metrics").read_text().splitlines()) == 2


@pytest.mark.parametrize(("lane", "code"), [("timing", 1), ("functional", 3)])
def test_session_failure_survives_a_report_with_no_failures(
    tmp_path: Path, lane: str, code: int
) -> None:
    tests = tmp_path / "tests"
    tests.mkdir()
    (tests / "test_example.py").write_text("def test_example(): pass\n")
    (tests / "conftest.py").write_text(
        "import pytest\n@pytest.hookimpl(trylast=True)\n"
        f"def pytest_sessionfinish(session):\n    session.exitstatus = {code}\n"
    )
    result = run_lane(tmp_path, lane)
    assert result.returncode == code, result.stdout + result.stderr
    assert result.stdout.strip().endswith(
        "0 passed" if lane == "timing" else "1 passed"
    )


def test_empty_functional_batch_keeps_a_session_failure_and_skips_handoff(
    tmp_path: Path,
) -> None:
    tests = tmp_path / "tests"
    tests.mkdir()
    (tests / "test_timed.py").write_text(
        "import pytest\n@pytest.mark.timing\ndef test_timed(): pass\n"
    )
    # The real profile guard uses the default hook order and can fail after
    # pytest has handed NO_TESTS_COLLECTED to every session-finish hook.
    (tests / "conftest.py").write_text(
        "import pytest\ndef pytest_sessionfinish(session, exitstatus):\n"
        "    session.exitstatus = pytest.ExitCode.TESTS_FAILED\n"
    )
    result = run_lane(tmp_path, "functional")
    assert result.returncode == 1, result.stdout + result.stderr
    assert "functional batch 1 exited 1" in result.stdout
    assert not (tmp_path / "env").exists()


def test_failed_assertion_keeps_complete_timing_selection_but_not_durations(
    tmp_path: Path,
) -> None:
    tests = tmp_path / "tests"
    tests.mkdir()
    (tests / "test_failed.py").write_text(
        "from pathlib import Path\nPath('collected').touch()\ndef test_bad(): assert False\n"
    )
    (tests / "test_timed.py").write_text(
        "import pytest\n@pytest.mark.timing\ndef test_timed(): pass\n"
    )
    history = tmp_path / ".polyglotic-ci" / "desktop-functional.json"
    history.parent.mkdir()
    previous = '{"tests/test_timed.py": 100}'
    history.write_text(previous)

    ordinary = run_lane(tmp_path, "functional")
    assert ordinary.returncode == 1, ordinary.stdout + ordinary.stderr
    assert "1 failed, 0 passed" in ordinary.stdout
    assert history.read_text() == previous
    collected = tmp_path / "collected"
    collected.unlink()
    timing = run_lane(tmp_path, "timing", quiet=True)
    assert timing.returncode == 0, timing.stdout + timing.stderr
    assert timing.stdout.strip().endswith("1 passed")
    assert not collected.exists()


@pytest.mark.parametrize(
    ("cause", "code", "source", "options"),
    [
        ("collection", 2, "raise RuntimeError('collection failed')", ""),
        ("setup", 1, "def setup_module(): assert False\ndef test_case(): pass", ""),
        ("stop", 1, "def test_fail(): assert False\ndef test_next(): pass", "-x"),
        ("partial", 0, "def test_case(): pass", "-k test_timed"),
    ],
    ids=["collection", "setup", "fail-fast", "partial"],
)
def test_incomplete_or_erroneous_batches_never_narrow_timing(
    tmp_path: Path, cause: str, code: int, source: str, options: str
) -> None:
    tests = tmp_path / "tests"
    tests.mkdir()
    (tests / "test_timed.py").write_text(
        "import pytest\n@pytest.mark.timing\ndef test_timed(): pass\n"
    )
    (tests / f"test_{cause}.py").write_text(source)
    ordinary = run_lane(tmp_path, "functional", options=options)
    assert ordinary.returncode == code, ordinary.stdout + ordinary.stderr
    assert not (tmp_path / "env").exists()


def test_functional_batches_share_pack_inputs_without_moving_unrelated_tests() -> None:
    journey = "tests/sandbox/test_cli_app_journey.py"
    fonts = "tests/test_font_packs.py"
    meanings = "tests/ui/test_meanings_in_learners_language.py"
    downloads = "tests/test_pack_downloads.py"
    riders = "tests/test_pack_riders.py"
    publisher = "tests/tools/test_publish_packs.py"
    delivery = "tests/ui/test_pack_delivery.py"
    serial = "tests/shell/test_stalled_scan.py"
    plan = [
        [journey, "tests/sandbox/test_startup_update_factory.py"],
        [
            fonts,
            "tests/test_meanings_riders.py",
            downloads,
            "tests/test_pack_list.py",
            riders,
        ],
        ["tests/tools/test_packs.py", publisher],
        [meanings, delivery],
        [serial],
    ]
    assert linux_ci._functional_batches(plan) == [
        [
            *plan[0],
            fonts,
            "tests/test_meanings_riders.py",
            downloads,
            riders,
            publisher,
            meanings,
            delivery,
        ],
        ["tests/test_pack_list.py"],
        ["tests/tools/test_packs.py"],
        [serial],
    ]
    assert plan[2] == ["tests/tools/test_packs.py", publisher]


def test_timing_handoff_rejects_incomplete_or_cross_batch_lists(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = tmp_path / "env"
    monkeypatch.setenv("GITHUB_ENV", str(env))
    monkeypatch.chdir(tmp_path)
    for name in ("a.py", "b.py"):
        Path(name).touch()
    batches = [["a.py"], ["b.py"]]
    (tmp_path / "1").mkdir()
    (tmp_path / "1/timing.json").write_text('["a.py"]')
    (tmp_path / "2").mkdir()
    second = tmp_path / "2/timing.json"
    for invalid in (None, "[", "{}", '["a.py"]'):
        if invalid is not None:
            second.write_text(invalid)
        linux_ci._handoff(batches, tmp_path, batches)
        assert not env.exists()


def test_timing_handoff_handles_mixed_marks_and_recollects_changed_files(
    tmp_path: Path,
) -> None:
    tests = tmp_path / "tests"
    # Size balancing splits the two pack consumers around an unrelated file.
    # Functional collection shares their build. Timing must still validate
    # the manifest against the original file order and leave out the plain test.
    (tests / "tools").mkdir(parents=True)
    (tests / "ui").mkdir()
    plain = tests / "tools/test_plain.py"
    plain.write_text(
        "from pathlib import Path\nPath('collected').touch()\ndef test_plain(): pass\n"
    )
    (tests / "tools/test_packs.py").write_text(
        "import pytest\n"
        "@pytest.mark.parametrize('x', [1, pytest.param(2, marks=pytest.mark.timing)])\n"
        "def test_mixed(x): assert x > 0\n"
    )
    (tests / "ui/test_basic_dictionaries.py").write_text(
        "import pytest\npytestmark = pytest.mark.timing\ndef test_timed(): pass\n"
    )
    ordinary = run_lane(tmp_path, "functional")
    assert ordinary.returncode == 0, ordinary.stdout + ordinary.stderr
    assert ordinary.stdout.strip().endswith("2 passed")
    assert "functional batch 1/2 (2 files)" in ordinary.stdout
    collected = tmp_path / "collected"
    collected.unlink()
    timing = run_lane(tmp_path, "timing", quiet=True)
    assert timing.returncode == 0, timing.stdout + timing.stderr
    assert timing.stdout.strip().endswith("2 passed")
    assert not collected.exists()

    plain.write_text("import pytest\n@pytest.mark.timing\ndef test_new(): pass\n")
    changed = run_lane(tmp_path, "timing", quiet=True)
    assert changed.returncode == 0, changed.stdout + changed.stderr
    assert changed.stdout.strip().endswith("3 passed")


@pytest.mark.skipif(sys.platform != "linux", reason="Linux worker leases")
def test_longest_batches_can_overlap_and_a_crash_keeps_the_other_verdicts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    root = Path(__file__).resolve().parents[2]
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("PYTHONPATH", str(root))
    monkeypatch.setenv("POLYGLOTIC_TEST_WORKERS", "2")
    monkeypatch.setenv("GITHUB_ENV", str(tmp_path / "env"))
    monkeypatch.setattr(ci_workers, "_resources", lambda: (2, 16 * ci_workers.GIB))
    tests = tmp_path / "tests"
    tests.mkdir()
    names = [f"tests/test_{name}.py" for name in ("crash", "first", "second")]
    Path(names[0]).write_text("import os\ndef test_crash(): os._exit(3)\n")
    for name, other in (("first", "second"), ("second", "first")):
        (tests / f"test_{name}.py").write_text(
            f"""
from pathlib import Path
import time

def test_share(tmp_path, pytestconfig):
    # The two workers must run together to reach this barrier.
    Path("{name}").write_text(str(tmp_path) + " " + str(pytestconfig.cache.makedir("here")))
    deadline = time.monotonic() + 10
    while not Path("{other}").exists():
        assert time.monotonic() < deadline
        time.sleep(0.02)
    assert "{name}" != "second", "expected failure from second batch"
"""
        )
    history = tmp_path / "history"
    history.write_text(json.dumps({names[1]: 10, names[2]: 20}))
    code = linux_ci._run("functional", [[n] for n in names], tmp_path, history)
    output = capsys.readouterr().out
    assert code == 3, output
    assert (
        output.index("batch 3/3")
        < output.index("batch 2/3")
        < output.index("batch 1/3")
    )
    assert "NO REPORT functional batch 1 (exit 3)" in output
    assert "expected failure from second batch" in output
    assert "1 failed, 1 passed, 1 reports missing" in output
    first, second = (Path(name).read_text().split() for name in ("first", "second"))
    assert first[0] != second[0] and first[1] != second[1]
    assert not (tmp_path / "env").exists()


@pytest.mark.skipif(sys.platform != "linux", reason="Linux process groups")
@pytest.mark.parametrize("args", [["functional"], ["timing", "--quiet"]])
def test_cancelling_the_lane_reaps_the_batch(
    tmp_path: Path, args: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    import time

    root = Path(__file__).resolve().parents[2]
    tests = tmp_path / "tests"
    tests.mkdir()
    (tests / "test_wait.py").write_text(
        "import pytest, time\nfrom pathlib import Path\n"
        + ("@pytest.mark.timing\n" if "timing" in args else "")
        + "def test_wait():\n"
        "    Path('ready').touch()\n"
        "    time.sleep(30)\n"
    )
    with subprocess.Popen(
        [sys.executable, "-m", "tools.linux_ci", *args],
        cwd=tmp_path,
        env={
            **os.environ,
            # Make pytest the direct child even when GNU time is installed.
            "PATH": str(tmp_path),
            "HOME": str(tmp_path),
            "PYTHONPATH": str(root),
            "GITHUB_ENV": str(tmp_path / "env"),
        },
    ) as process:
        try:
            deadline = time.monotonic() + 10
            while not (tmp_path / "ready").exists():
                assert process.poll() is None and time.monotonic() < deadline
                time.sleep(0.02)
            children = Path(f"/proc/{process.pid}/task/{process.pid}/children")
            child = int(children.read_text().strip())
            process.terminate()
            assert process.wait(timeout=10) != 0
            assert not Path(f"/proc/{child}").exists()
            monkeypatch.setenv("HOME", str(tmp_path))
            with ci_workers.WorkerPool(1) as peer:
                assert peer.acquire() == 1
        finally:
            if process.poll() is None:
                process.kill()


@pytest.mark.skipif(sys.platform != "linux", reason="Linux process groups")
def test_stop_active_batches_broadcasts_sigkill_before_waiting(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import signal

    if sys.platform != "linux":
        pytest.skip("Linux only")
    events: list[tuple[Any, ...]] = []

    def fake_killpg(pid: int, sig: int) -> None:
        events.append(("killpg", pid, sig))

    class FakeProcess:
        def __init__(self, pid: int, *, hang: bool = False) -> None:
            self.pid = pid
            self._hang = hang

        def wait(self, timeout: float | None = None) -> int:
            events.append(("wait", self.pid))
            if self._hang:
                raise subprocess.TimeoutExpired("pytest", timeout or 0)
            return -signal.SIGKILL

    monkeypatch.setattr(linux_ci.os, "killpg", fake_killpg)
    active: dict[int, Any] = {
        1: FakeProcess(101, hang=True),
        2: FakeProcess(102),
    }
    linux_ci._stop_active_batches(active)
    assert events == [
        ("killpg", 101, signal.SIGKILL),
        ("killpg", 102, signal.SIGKILL),
        ("wait", 101),
        ("wait", 102),
    ]
    assert (
        "Timed out waiting for cancelled batch 1 (pid 101)" in capsys.readouterr().err
    )


@pytest.mark.skipif(sys.platform != "linux", reason="Linux process groups")
def test_main_skips_lane_cleanup_on_cancellation_and_cleans_on_normal_exit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import time

    root = Path(__file__).resolve().parents[2]
    scratch_cancel = tmp_path / "scratch-cancel"
    scratch_cancel.mkdir()
    tests = tmp_path / "tests"
    tests.mkdir()
    (tests / "test_wait.py").write_text(
        "import time\nfrom pathlib import Path\n"
        "def test_wait():\n"
        "    Path('ready').touch()\n"
        "    time.sleep(30)\n"
    )
    with subprocess.Popen(
        [sys.executable, "-m", "tools.linux_ci", "functional"],
        cwd=tmp_path,
        env={
            **os.environ,
            "PATH": str(tmp_path),
            "HOME": str(tmp_path),
            "PYTHONPATH": str(root),
            "GITHUB_ENV": str(tmp_path / "env"),
            "POLYGLOTIC_CI_SCRATCH": str(scratch_cancel),
        },
        stderr=subprocess.PIPE,
        text=True,
    ) as process:
        try:
            deadline = time.monotonic() + 10
            while not (tmp_path / "ready").exists():
                assert process.poll() is None and time.monotonic() < deadline
                time.sleep(0.02)
            process.terminate()
            _, stderr = process.communicate(timeout=10)
            assert process.returncode != 0
            assert "Cancelled: leaving" in stderr
            leftover = list(scratch_cancel.glob("desktop-functional-*"))
            assert len(leftover) == 1
        finally:
            if process.poll() is None:
                process.kill()

    scratch_ok = tmp_path / "scratch-ok"
    scratch_ok.mkdir()
    (tests / "test_wait.py").write_text("def test_ok(): pass\n")
    monkeypatch.setenv("POLYGLOTIC_CI_SCRATCH", str(scratch_ok))
    result = run_lane(tmp_path, "functional")
    assert result.returncode == 0, result.stdout + result.stderr
    assert list(scratch_ok.iterdir()) == []


@pytest.mark.skipif(
    sys.platform != "linux" or not os.access("/var/tmp", os.W_OK | os.X_OK),
    reason="runner with writable /var/tmp",
)
def test_completed_batch_releases_scratch_before_next_batch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("POLYGLOTIC_CI_SCRATCH", raising=False)
    monkeypatch.setenv("POLYGLOTIC_TEST_WORKERS", "1")
    monkeypatch.setenv("TMPDIR", str(tmp_path))
    tests = tmp_path / "tests"
    tests.mkdir()
    (tests / "test_a.py").write_text(
        """
import tempfile
from pathlib import Path

def test_first(tmp_path, pytestconfig):
    locations = [tmp_path, pytestconfig.cache.makedir("data"), tempfile.gettempdir()]
    Path("locations").write_text("\\n".join(map(str, locations)))
"""
    )
    (tests / "test_b.py").write_text(
        """
from pathlib import Path

def test_second():
    for path in Path("locations").read_text().splitlines():
        assert not Path(path).exists(), path
"""
    )
    result = run_lane(tmp_path, "functional", with_cache=True)
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout.strip().endswith("2 passed")
    for path in (tmp_path / "locations").read_text().splitlines():
        assert Path(path).is_relative_to("/var/tmp")


@pytest.mark.skipif(sys.platform != "linux", reason="Linux scratch fallback")
def test_lane_uses_system_temp_when_var_tmp_is_read_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import tempfile

    monkeypatch.delenv("POLYGLOTIC_CI_SCRATCH", raising=False)

    def create(
        *, prefix: str, dir: str | None = None
    ) -> tempfile.TemporaryDirectory[str]:
        if dir == "/var/tmp":
            raise PermissionError(dir)
        return tempfile.TemporaryDirectory(prefix=prefix, dir=dir)

    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    monkeypatch.setattr(linux_ci, "TemporaryDirectory", create)
    with linux_ci._lane_directory("timing") as directory:
        assert Path(directory).parent == tmp_path
    assert not Path(directory).exists()


def test_passing_tmp_path_is_deleted_at_teardown_while_failed_is_kept(
    tmp_path: Path,
) -> None:
    tests = tmp_path / "tests"
    tests.mkdir()
    (tests / "test_retention.py").write_text(
        """
from pathlib import Path


def test_pass(tmp_path):
    (tmp_path / "ok.txt").write_text("ok")
    Path("pass_dir").write_text(str(tmp_path))


def test_fail(tmp_path):
    (tmp_path / "bad.txt").write_text("bad")
    Path("fail_dir").write_text(str(tmp_path))
    assert False, "keep failed tmp_path"


def test_verify_retention():
    pass_dir = Path(Path("pass_dir").read_text())
    fail_dir = Path(Path("fail_dir").read_text())
    assert not pass_dir.exists(), f"passing tmp_path survived teardown: {pass_dir}"
    assert (fail_dir / "bad.txt").read_text() == "bad"
"""
    )
    result = run_lane(tmp_path, "functional")
    output = result.stdout + result.stderr
    assert result.returncode == 1, output
    assert "1 failed, 2 passed" in result.stdout, output


@pytest.mark.skipif(sys.platform == "win32", reason="uses POSIX signal.pthread_sigmask")
def test_lane_measures_fs_out_and_peak_scratch_and_reports_top_10_writers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from types import TracebackType

    class FakePool:
        def __init__(self, max_workers: int, *, timing: bool = False) -> None:
            self._used = False

        def __enter__(self) -> Self:
            return self

        def __exit__(
            self,
            exc_type: type[BaseException] | None,
            exc: BaseException | None,
            tb: TracebackType | None,
        ) -> None:
            return None

        def acquire(self, limit: int | None = None) -> int:
            if self._used:
                return 0
            self._used = True
            return min(limit or 1, 1)

        def release(self, count: int) -> None:
            self._used = False

    # 12 batches: batch 1 has missing fs_out, batch 2 has multiple fs_out lines
    # (last line is the outer GNU time total), batches 3-12 have distinct counts.
    stderr_by_batch: dict[int, bytes] = {
        1: b"warning without metrics\n",
        2: (
            b"nested wall=0.10 peak_process_KiB=100 fs_out=9999 exit=0\n"
            b"wall=0.45 peak_process_KiB=51200 fs_out=150 exit=0\n"
        ),
        3: b"wall=0.20 peak_process_KiB=40000 fs_out=100 exit=0\n",
        4: b"wall=0.30 peak_process_KiB=40000 fs_out=400 exit=0\n",
        5: b"wall=0.10 peak_process_KiB=40000 fs_out=50 exit=0\n",
        6: b"wall=0.80 peak_process_KiB=40000 fs_out=1200 exit=0\n",
        7: b"wall=0.25 peak_process_KiB=40000 fs_out=300 exit=0\n",
        8: b"wall=0.55 peak_process_KiB=40000 fs_out=800 exit=0\n",
        9: b"wall=0.15 peak_process_KiB=40000 fs_out=200 exit=0\n",
        10: b"wall=0.40 peak_process_KiB=40000 fs_out=600 exit=0\n",
        11: b"wall=0.70 peak_process_KiB=40000 fs_out=900 exit=0\n",
        12: b"wall=0.50 peak_process_KiB=40000 fs_out=700 exit=0\n",
    }
    scratch_bytes_by_batch = {i: i * 1024 for i in range(1, 13)}
    scratch_bytes_by_batch[6] = 2 * 1024 * 1024  # 2.00 MiB peak
    commands: list[list[str]] = []

    # The real lane below covers traversal. Here each simulated child leaves
    # a logical size for its own work directory until the lane measures it.
    pending_sizes: dict[Path, int] = {}

    def measure_scratch(path: Path) -> int:
        assert path.is_dir()
        return pending_sizes.pop(path)

    class FakePopen:
        def __init__(
            self,
            command: list[str],
            *,
            env: dict[str, str],
            stdout: Any,
            stderr: Any,
            start_new_session: bool,
        ) -> None:
            commands.append(command)
            batch_dir = Path(command[command.index("--ci-batch") + 1])
            index = int(batch_dir.name)
            scratch = batch_dir / "work"
            assert not pending_sizes  # The pool runs one batch at a time.
            assert scratch.is_dir() and scratch == Path(env["TMPDIR"])
            pending_sizes[scratch] = scratch_bytes_by_batch[index]
            stderr.write(stderr_by_batch[index])
            stderr.flush()
            (batch_dir / "report.xml").write_text(
                '<testsuite tests="1">'
                f'<testcase classname="tests.test_b{index:02d}" '
                f'file="tests/test_b{index:02d}.py" name="test_ok" time="0.01"/>'
                "</testsuite>",
                encoding="utf-8",
            )

        def poll(self) -> int:
            return 0

        def kill(self) -> None:
            return None

        def wait(self) -> int:
            return 0

    batches = [
        [f"tests/test_b{i:02d}.py", f"tests/test_extra_{i:02d}.py"]
        for i in range(1, 13)
    ]
    monkeypatch.setattr(linux_ci.sys, "platform", "linux")
    monkeypatch.setattr(
        linux_ci, "which", lambda name: "/usr/bin/time" if name == "time" else None
    )
    monkeypatch.setattr(linux_ci, "WorkerPool", FakePool)
    monkeypatch.setattr(linux_ci, "_directory_size", measure_scratch)
    monkeypatch.setattr(linux_ci.subprocess, "Popen", FakePopen)

    code = linux_ci._run(
        "functional", batches, tmp_path / "lane", tmp_path / "hist.json"
    )
    captured = capsys.readouterr()
    assert code == 0, captured.out + captured.err

    # Every batch invokes GNU time with fs_out=%O and pytest retention policy.
    assert len(commands) == 12
    for command in commands:
        assert command[:3] == [
            "/usr/bin/time",
            "-f",
            "wall=%e peak_process_KiB=%M fs_out=%O exit=%x",
        ]
        assert ("-o", "tmp_path_retention_policy=failed") in itertools.pairwise(command)

    # Every batch's work directory was cleaned up after measuring scratch size.
    assert not pending_sizes
    for index in range(1, 13):
        assert not (tmp_path / "lane" / str(index) / "work").exists()

    # Lane total fs_out (150+100+400+50+1200+300+800+200+600+900+700 = 5400)
    # and peak scratch (2.00 MiB / 2097152 bytes) are printed in the summary.
    assert "total fs_out=5400 blocks" in captured.out, captured.out
    assert "peak scratch=2.00 MiB (2097152 bytes)" in captured.out, captured.out

    # Top 10 writers are ordered descending by fs_out, with batch 5 (50) and
    # batch 1 (missing) omitted from the top 10.
    top_header = "functional top 10 writers by fs_out:"
    assert top_header in captured.out, captured.out
    after_header = captured.out.split(top_header, 1)[1].splitlines()
    writer_lines = [line for line in after_header if line.startswith("  batch ")]
    assert len(writer_lines) == 10, writer_lines
    expected_order = [6, 11, 8, 12, 10, 4, 7, 9, 2, 3]
    for line, expected_batch in zip(writer_lines, expected_order, strict=True):
        assert line.startswith(f"  batch {expected_batch}:"), line
        assert f"({scratch_bytes_by_batch[expected_batch]} bytes)" in line
        assert f"tests/test_b{expected_batch:02d}.py" in line
        assert f"tests/test_extra_{expected_batch:02d}.py" in line
    assert "fs_out=1200 blocks" in writer_lines[0]
    assert "2.00 MiB (2097152 bytes)" in writer_lines[0]
    assert "fs_out=150 blocks" in writer_lines[8]
    assert not any("batch 5:" in line or "batch 1:" in line for line in writer_lines)
    assert captured.out.strip().endswith("12 passed")


def test_only_ci_batches_report_the_largest_test_writers(tmp_path: Path) -> None:
    if sys.platform != "linux":
        pytest.skip("Linux filesystem accounting")
    import resource

    # tmpfs doesn't charge output blocks, even for real writes.
    before = resource.getrusage(resource.RUSAGE_SELF).ru_oublock
    (tmp_path / "probe").write_bytes(bytes(4096))
    if resource.getrusage(resource.RUSAGE_SELF).ru_oublock == before:
        pytest.skip("test directory does not account filesystem output")

    tests = tmp_path / "tests"
    tests.mkdir()
    (tests / "test_output.py").write_text(
        """
import subprocess
import sys
from pathlib import Path

import pytest


@pytest.fixture
def data():
    Path("setup").write_bytes(bytes(131072))
    yield
    write = "from pathlib import Path; Path('teardown').write_bytes(bytes(131072))"
    subprocess.run([sys.executable, "-c", write], check=True)


def test_fixture(data):
    pass


@pytest.mark.parametrize("size", range(1, 7))
def test_write(size):
    Path(str(size)).write_bytes(bytes(size * 16384))
"""
    )
    result = run_lane(tmp_path, "functional")
    assert result.returncode == 0, result.stdout + result.stderr
    rows = re.findall(r"(\d+) blocks  tests/test_output.py::(\S+)", result.stdout)
    assert len(rows) == 5, result.stdout
    # Filesystem allocation can tie adjacent sizes. Check the measured order.
    blocks = [int(count) for count, _ in rows]
    assert blocks == sorted(blocks, reverse=True)
    assert rows[0][1] == "test_fixture"
    assert blocks[0] >= 512  # Setup plus the child waited for in teardown.

    metrics = (tmp_path / "metrics").read_text().splitlines()
    output = json.loads(metrics[0])
    assert output["output_blocks"] > sum(blocks)
    assert output["writers"] == [
        [f"tests/test_output.py::{name}", int(count)] for count, name in rows
    ]
    assert "test_write[" not in metrics[0] and "test_write[" not in result.stdout

    command = [
        sys.executable,
        "-m",
        "pytest",
        "-q",
        "-p",
        "no:cacheprovider",
        "-p",
        "tools.pytest_empty_ok",
    ]
    ordinary = subprocess.run(
        [*command, "tests/test_output.py::test_write[1]"],
        cwd=tmp_path,
        env={**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[2])},
        capture_output=True,
        text=True,
        check=True,
    )
    assert "filesystem writers" in result.stdout
    assert "filesystem writers" not in ordinary.stdout


def test_real_lane_measures_scratch_size_before_cleanup(tmp_path: Path) -> None:
    tests = tmp_path / "tests"
    tests.mkdir()
    (tests / "test_scratch.py").write_text(
        """
import os
from pathlib import Path


def test_writes_to_tmpdir():
    # Real directory entries exercise recursive stat and summation without
    # writing payloads. Both files must still exist when the batch exits.
    scratch = Path(os.environ["TMPDIR"])
    with (scratch / "blob.bin").open("wb") as blob:
        blob.truncate(65536)
    nested = scratch / "nested"
    nested.mkdir()
    with (nested / "part.bin").open("wb") as part:
        part.truncate(1)
"""
    )
    # Exclude pytest's cache so measuring the enclosing batch also fails.
    result = run_lane(tmp_path, "functional")
    output = result.stdout + result.stderr
    assert result.returncode == 0, output
    assert "functional disk summary:" in result.stdout, output
    assert "peak scratch=0.06 MiB (65537 bytes)" in result.stdout, output
    assert "functional top 10 writers by fs_out:" in result.stdout, output
    assert "tests/test_scratch.py" in result.stdout, output
    assert result.stdout.strip().endswith("1 passed")


def test_lane_directory_honors_polyglotic_ci_scratch_and_falls_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import tempfile

    custom = tmp_path / "ramdisk"
    custom.mkdir()
    monkeypatch.setenv("POLYGLOTIC_CI_SCRATCH", str(custom))
    with linux_ci._lane_directory("functional") as directory:
        assert Path(directory).parent == custom
        assert Path(directory).name.startswith("desktop-functional-")
    assert not Path(directory).exists()
    assert capsys.readouterr().out == ""

    # Whitespace-only env var is treated as unset without printing a fallback note.
    fallback_tmp = tmp_path / "sys_tmp"
    fallback_tmp.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(fallback_tmp))
    monkeypatch.setenv("POLYGLOTIC_CI_SCRATCH", "   ")
    if sys.platform != "linux":
        with linux_ci._lane_directory("timing") as directory:
            assert Path(directory).parent == fallback_tmp
        assert capsys.readouterr().out == ""

    # Unusable POLYGLOTIC_CI_SCRATCH logs a clear note and falls back safely.
    missing = tmp_path / "unmounted-ramdisk"
    monkeypatch.setenv("POLYGLOTIC_CI_SCRATCH", str(missing))
    var_tmp = tmp_path / "var_tmp"
    var_tmp.mkdir()

    def create_with_var_tmp(
        *, prefix: str, dir: str | None = None
    ) -> tempfile.TemporaryDirectory[str]:
        if dir == "/var/tmp":
            return tempfile.TemporaryDirectory(prefix=prefix, dir=str(var_tmp))
        return tempfile.TemporaryDirectory(prefix=prefix, dir=dir)

    monkeypatch.setattr(linux_ci.sys, "platform", "linux")
    monkeypatch.setattr(linux_ci, "TemporaryDirectory", create_with_var_tmp)
    with linux_ci._lane_directory("functional") as directory:
        assert Path(directory).parent == var_tmp
    note = capsys.readouterr().out
    assert "POLYGLOTIC_CI_SCRATCH" in note and str(missing) in note

    # If both POLYGLOTIC_CI_SCRATCH and /var/tmp fail, falls back to system temp.
    def create_failing_var_tmp(
        *, prefix: str, dir: str | None = None
    ) -> tempfile.TemporaryDirectory[str]:
        if dir == "/var/tmp":
            raise PermissionError(dir)
        return tempfile.TemporaryDirectory(prefix=prefix, dir=dir)

    monkeypatch.setattr(linux_ci, "TemporaryDirectory", create_failing_var_tmp)
    with linux_ci._lane_directory("timing") as directory:
        assert Path(directory).parent == fallback_tmp
    note = capsys.readouterr().out
    assert "POLYGLOTIC_CI_SCRATCH" in note and "/var/tmp" in note


def test_run_lane_places_scratch_inside_polyglotic_ci_scratch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    scratch_root = tmp_path / "custom_scratch"
    scratch_root.mkdir()
    monkeypatch.setenv("POLYGLOTIC_CI_SCRATCH", str(scratch_root))
    tests = tmp_path / "tests"
    tests.mkdir()
    (tests / "test_location.py").write_text(
        """
import os
from pathlib import Path


def test_tmp_location(tmp_path):
    Path("where").write_text(f"{tmp_path}\\n{os.environ['TMPDIR']}")
"""
    )
    result = run_lane(tmp_path, "functional")
    assert result.returncode == 0, result.stdout + result.stderr
    for raw in (tmp_path / "where").read_text().splitlines():
        assert Path(raw).resolve().is_relative_to(scratch_root.resolve())


@pytest.mark.parametrize(("condition", "exit_code"), [("True", 0), ("False", 1)])
def test_batched_linux_checks_run_without_gnu_time(
    tmp_path: Path, condition: str, exit_code: int
) -> None:
    tests = tmp_path / "tests"
    tests.mkdir()
    (tests / "test_example.py").write_text(
        f"def test_example():\n    assert {condition}\n", encoding="utf-8"
    )
    result = run_lane(tmp_path, "functional", with_time=False)
    assert result.returncode == exit_code, result.stdout + result.stderr
    assert "GNU time unavailable" in result.stdout
    assert "NO REPORT" not in result.stdout
    expected = "1 failed, 0 passed" if exit_code else "1 passed"
    assert result.stdout.rstrip().endswith(expected)


@pytest.mark.skipif(sys.platform != "linux", reason="Linux signals and core limits")
@pytest.mark.parametrize("with_time", [False, True])
def test_linux_crash_names_the_test(tmp_path: Path, with_time: bool) -> None:
    if with_time and not shutil.which("time"):
        pytest.skip("GNU time unavailable")
    tests = tmp_path / "tests"
    tests.mkdir()
    # Keep a 280 kB prelude, with real text beyond the 64 KiB tail limit.
    # The earlier 210 kB only need to put the tail far from the start.
    (tests / "test_native_failure.py").write_text(
        "import os, resource, sys\n"
        "def test_abort_during_lookup(capsys):\n"
        "    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))\n"
        "    with capsys.disabled():\n"
        "        if sys.stderr.buffer.seekable():\n"
        "            sys.stderr.buffer.seek(210_000, os.SEEK_CUR)\n"
        "        else:\n"
        "            sys.stderr.buffer.write(b'prelude' * 30_000)\n"
        "        sys.stderr.buffer.write(b'prelude' * 10_000 + b'\\xff lookup started\\n')\n"
        "        sys.stderr.flush()\n"
        "    os.abort()\n",
        encoding="utf-8",
    )
    (tests / "test_next.py").write_text("def test_next(): pass\n", encoding="utf-8")
    result = run_lane(tmp_path, "functional", with_time=with_time)
    assert result.returncode == 1
    code = 134 if with_time else -6
    before, missing, tail = result.stdout.partition(
        f"NO REPORT functional batch 1 (exit {code})"
    )
    assert missing
    assert before.index("functional batch 1/2") < before.index("functional batch 2/2")
    assert "prelude" not in before
    assert tail.endswith("1 passed, 1 reports missing\n")
    assert "prelude" in tail
    assert "Fatal Python error: Aborted" in tail
    assert re.search(
        r'test_native_failure\.py", line \d+ in test_abort_during_lookup', tail
    )
    assert "\ufffd lookup started" in tail
    assert len(tail) + len(result.stderr) < 70_000
    if with_time:
        assert "peak_process_KiB=" in tail
        assert "peak_process_KiB=" in result.stderr
    else:
        assert "GNU time unavailable" in before


def test_linux_missing_xml_even_on_zero_exit(tmp_path: Path) -> None:
    tests = tmp_path / "tests"
    tests.mkdir()
    (tests / "test_no_xml.py").write_text(
        "import os, pytest\n@pytest.mark.timing\ndef test_no_xml(): os._exit(0)\n",
        encoding="utf-8",
    )
    result = run_lane(tmp_path, "timing", with_time=False)
    assert result.returncode == 1
    assert "NO REPORT timing batch 1 (exit 0)" in result.stdout
    assert result.stdout.endswith("0 passed, 1 reports missing\n")


@pytest.fixture(scope="module", params=[False, True])
def redirected_batches(
    tmp_path_factory: pytest.TempPathFactory, request: pytest.FixtureRequest
) -> tuple[str, str]:
    if sys.platform != "linux":
        pytest.skip("Linux signals and core limits")
    if request.param and not shutil.which("time"):
        pytest.skip("GNU time unavailable")
    root = tmp_path_factory.mktemp("redirected")
    tests = root / "tests"
    tests.mkdir()
    log = root / "build/faulthandler.log"
    log.parent.mkdir()
    log.write_bytes(b"stale-3011\n")
    (tests / "conftest.py").write_text(
        "pytest_plugins = ('tests.faulthandler_kept',)\n", encoding="utf-8"
    )
    (tests / "test_first.py").write_text(
        "import os, resource, sys\n"
        "def test_before_redirect(pytestconfig):\n"
        "    path = pytestconfig.getoption('ci_batch') / 'faulthandler.log'\n"
        "    with path.open('ab') as log:\n"
        # Append mode ignores seeks. Extend the file for the same sparse prefix.
        "        log.truncate(log.tell() + 210_000)\n"
        "        log.write(b'prelude' * 10_000 + b'\\xff ready\\n')\n"
        "def test_abort_after_redirect(capsys):\n"
        "    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))\n"
        "    with capsys.disabled():\n"
        "        print('redirected-3011', file=sys.stderr, flush=True)\n"
        "    os.abort()\n",
        encoding="utf-8",
    )
    # The planner balances by file size. Give each file its own batch.
    size = (tests / "test_first.py").stat().st_size
    (tests / "test_second.py").write_bytes(
        b"import os\ndef test_no_report(): os._exit(0)\n".ljust(size)
    )
    (tests / "test_third.py").write_bytes(b"def test_next(): pass\n".ljust(size))
    result = run_lane(root, "functional", with_time=request.param)
    assert result.returncode == 1
    # Parallel workers write private traces. The old shared file stays intact.
    assert log.read_bytes() == b"stale-3011\n"
    code = 134 if request.param else -6
    before, first, second = result.stdout.split("NO REPORT ")
    assert "prelude" not in before + result.stderr
    assert "prelude" in first
    assert "Fatal Python error: Aborted" in first
    assert "test_abort_after_redirect" in first
    assert first.startswith(f"functional batch 1 (exit {code})")
    assert second.startswith("functional batch 2 (exit 0)")
    assert second.endswith("1 passed, 2 reports missing\n")
    return first, second


def test_linux_crash_after_plugin_redirect_names_the_test(
    redirected_batches: tuple[str, str],
) -> None:
    first, _ = redirected_batches
    assert "redirected-3011" in first
    assert "Fatal Python error: Aborted" in first
    assert re.search(r'test_first\.py", line \d+ in test_abort_after_redirect', first)
    assert "\ufffd ready" in first
    assert "stale-3011" not in first
    assert len(first) < 70_000


def test_missing_report_without_new_fault_omits_old_trace(
    redirected_batches: tuple[str, str],
) -> None:
    _, second = redirected_batches
    assert "test_abort_after_redirect" not in second
    assert "Fatal Python error" not in second
    assert "stale-3011" not in second
    assert "redirected-3011" not in second


@pytest.mark.skipif(sys.platform != "linux", reason="Linux CI tmpfs")
def test_release_cache_is_private_to_each_lane_and_falls_back_under_pressure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    shm = tmp_path / "shm"
    shm.mkdir(mode=0o1777)
    job = shm / "polyglotic.aB12345678"
    job.mkdir(mode=0o700)
    monkeypatch.setattr(ci_cache, "SHM", shm)
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setenv("PYTHONPYCACHEPREFIX", str(job / "pycache"))
    monkeypatch.setattr(ci_workers, "PROC", tmp_path / "proc")
    mounts = ci_workers.PROC / "self/mounts"
    mounts.parent.mkdir(parents=True)
    target = os.fsencode(shm).replace(b" ", b"\\040")
    mounts.write_bytes(b"shm " + target + b" tmpfs rw 0 0\n")
    usage = shutil.disk_usage(job)
    monkeypatch.setattr(
        shutil, "disk_usage", lambda path: usage._replace(free=5 * ci_workers.GIB)
    )
    monkeypatch.setattr(ci_workers, "_resources", lambda: (4, 8 * ci_workers.GIB))

    with linux_ci._release_src_cache(tmp_path) as first:
        assert first.parent == job
        marker = first / ".ready"
        marker.touch()
        with (
            pytest.raises(OSError, match="batch failed"),
            linux_ci._release_src_cache(tmp_path) as second,
        ):
            assert second.parent == job and second != first
            package = second / "writer" / "src"
            package.mkdir(parents=True)
            (package / "reader.py").touch(mode=0o444)
            package.chmod(0o555)
            raise OSError("batch failed")
        assert not second.exists()
        assert marker.exists()
    assert not first.exists()

    monkeypatch.setattr(
        ci_workers, "_resources", lambda: (4, ci_workers.RESERVE + ci_cache.HEADROOM)
    )
    with linux_ci._release_src_cache(tmp_path) as disk:
        assert disk == tmp_path / "release-src-cache"
        assert disk.is_dir()
    assert not disk.exists()


def test_lane_shares_release_src_cache_across_batches_and_cleans_readonly_entries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("POLYGLOTIC_TEST_WORKERS", "1")
    tests = tmp_path / "tests"
    tests.mkdir()
    first = tests / "test_batch_one.py"
    first.write_text(
        """
import os
from pathlib import Path


def test_populate_cache():
    cache = Path(os.environ["POLYGLOTIC_RELEASE_SRC_CACHE"])
    assert cache.is_dir()
    assert not cache.is_relative_to(Path(os.environ["TMPDIR"]))
    pkg = cache / "deadbeef" / "src" / "pkg"
    pkg.mkdir(parents=True)
    mod = pkg / "__init__.py"
    mod.write_text("OK = True\\n", encoding="utf-8")
    mod.chmod(0o444)
    pkg.chmod(0o555)
    (cache / "deadbeef" / "src").chmod(0o555)
    (cache / "deadbeef").chmod(0o555)
    Path("cache_path.txt").write_text(str(cache), encoding="utf-8")
""",
        encoding="utf-8",
    )
    second = tests / "test_batch_two.py"
    body = """
import os
from pathlib import Path


def test_reuse_cache():
    cache = Path(os.environ["POLYGLOTIC_RELEASE_SRC_CACHE"])
    assert str(cache) == Path("cache_path.txt").read_text(encoding="utf-8")
    assert (cache / "deadbeef" / "src" / "pkg" / "__init__.py").is_file()
"""
    second.write_text(body.ljust(first.stat().st_size), encoding="utf-8")

    result = run_lane(tmp_path, "functional")
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout.strip().endswith("2 passed")
    cache_path = Path((tmp_path / "cache_path.txt").read_text(encoding="utf-8"))
    assert not cache_path.exists()
