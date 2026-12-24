"""Run the Windows driver against a disposable suite in real pytest processes."""

import os
from collections import Counter
from pathlib import Path
from textwrap import dedent
from unittest.mock import patch

import pytest

ROOT = Path(__file__).resolve().parents[2]
EVENING = "tests/ui/test_memory_over_an_evening.py"
HOUR = f"{EVENING}::test_an_hour_of_captions_once_full_keeps_little"


def _write(root: Path, name: str, source: str) -> None:
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(dedent(source), encoding="utf-8")


def test_all_shards_cover_the_serial_collection_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from tools import windows_checks

    # Real files exercise pytest discovery, process isolation and a lost result.
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("RUNNER_NAME", raising=False)
    monkeypatch.setenv("PYTHONPATH", os.pathsep.join(map(str, [ROOT, ROOT / "src"])))
    monkeypatch.setenv("PYTEST_ADDOPTS", "")
    monkeypatch.setenv("PYTEST_DISABLE_PLUGIN_AUTOLOAD", "1")
    monkeypatch.setenv("RUNNER_TEMP", str(tmp_path))
    _write(
        tmp_path,
        "pytest.ini",
        "[pytest]\ntestpaths = tests\naddopts = --import-mode=importlib\nmarkers = timing\n",
    )
    _write(
        tmp_path,
        "conftest.py",
        """
        import os
        from pathlib import Path

        def pytest_collection_finish(session):
            if session.config.option.collectonly:
                assert "-q" in session.config.invocation_params.args
                Path("inventory").write_text("\\n".join(i.nodeid for i in session.items))
            elif os.getenv("FAULT") == "duplicate" and len(session.items) > 1:
                # Keep the count unchanged while losing one parametrization.
                session.items[-1] = session.items[0]

        def pytest_runtest_logstart(nodeid, location):
            with open(f"{os.getpid()}.nodes", "a") as log:
                print(nodeid, file=log)

        def pytest_sessionfinish(session):
            if not session.config.option.collectonly and os.getenv("FAULT") == "exit":
                session.exitstatus = 3
    """,
    )
    _write(
        tmp_path,
        "tests/test_mix.py",
        """
        import pytest
        @pytest.mark.parametrize("n", [
            1, 2, pytest.param(3, marks=pytest.mark.timing), 4, 5
        ], ids=["a::b", "has spaces", "timed", "x", "x"])
        def test_case(n): pass
        @pytest.mark.skip(reason="platform")
        def test_skip(): pass
    """,
    )
    _write(
        tmp_path,
        "tests/deep/other/test_tail.py",
        """
        import os
        def test_tail():
            if os.getenv("FAULT") == "missing":
                os._exit(0)
            assert os.getenv("FAULT") != "failure"
    """,
    )
    _write(
        tmp_path,
        EVENING,
        """
        def test_an_hour_of_captions_once_full_keeps_little(): assert False
        def test_other_evening(): pass
    """,
    )
    _write(
        tmp_path, "tests/ui/test_start_with_a_big_learner.py", "def test_start(): pass"
    )
    _write(tmp_path, "tests/test_memory.py", "def test_memory(): pass")
    _write(tmp_path, "tests/test_extra.py", "def test_extra(): pass")

    def run(lane: str, fault: str = "", *options: str) -> int:
        monkeypatch.setenv("FAULT", fault)
        with (
            patch("tools.ci_lock.free_gb", return_value=7.0),
            patch("os.cpu_count", return_value=8),
        ):
            return windows_checks.main([lane, "--deselect", HOUR, *options])

    assert run("parallel") == 0
    assert "6 passed, 0 failed, 1 skipped" in capsys.readouterr().out
    inventory = Counter(Path("inventory").read_text().splitlines())
    isolated = Counter(
        [
            "tests/test_mix.py::test_case[timed]",
            f"{EVENING}::test_other_evening",
            "tests/ui/test_start_with_a_big_learner.py::test_start",
            "tests/test_memory.py::test_memory",
        ]
    )
    assert HOUR not in inventory and sum(inventory.values()) == 11
    workers = set(tmp_path.glob("*.nodes"))
    assert len(workers) == 2
    actual = Counter(n for f in workers for n in f.read_text().splitlines())
    assert actual == inventory - isolated
    assert run("serial") == 0
    (serial,) = set(tmp_path.glob("*.nodes")) - workers
    assert Counter(serial.read_text().splitlines()) == isolated

    assert run("parallel", "failure") != 0
    assert "5 passed, 1 failed, 1 skipped" in capsys.readouterr().out
    assert run("parallel", "exit") != 0  # complete, green reports but pytest failed
    assert run("parallel", "missing") != 0  # even a zero exit needs a report
    assert "missing or invalid report" in capsys.readouterr().out
    assert run("parallel", "duplicate", "--workers", "1") != 0
    output = capsys.readouterr().out
    assert "results differ from collection" in output
    # The outer CI run's own shard can appear in tmp paths; match the started shard.
    assert "shard-1 exit 0" in output and "Starting pytest shard-2" not in output


def test_the_event_loop_watchdog_tests_run_alone() -> None:
    """Sharded four ways, test_perf's fast slots read as slow on Windows."""
    from tools import windows_checks

    assert "tests/test_perf.py" in windows_checks.SERIAL_FILES


def test_subtests_count_once_with_their_test(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """pytest reports each subtest as well as its test; the shard still matches."""
    from tools import windows_checks

    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("RUNNER_NAME", raising=False)
    monkeypatch.setenv("PYTHONPATH", os.pathsep.join(map(str, [ROOT, ROOT / "src"])))
    monkeypatch.setenv("PYTEST_ADDOPTS", "")
    monkeypatch.setenv("PYTEST_DISABLE_PLUGIN_AUTOLOAD", "1")
    monkeypatch.setenv("RUNNER_TEMP", str(tmp_path))
    _write(tmp_path, "pytest.ini", "[pytest]\ntestpaths = tests\n")
    _write(
        tmp_path,
        "tests/test_parts.py",
        """
        def test_parts(subtests):
            for part in ("one", "two"):
                with subtests.test(part):
                    pass
        def test_plain(): pass
    """,
    )
    with (
        patch("tools.ci_lock.free_gb", return_value=7.0),
        patch("os.cpu_count", return_value=8),
    ):
        status = windows_checks.main(
            [
                "parallel",
                "--deselect",
                "tests/test_none.py::test_none",
                "--workers",
                "1",
            ]
        )
    output = capsys.readouterr().out
    assert status == 0, output
    assert "parallel: 2 passed, 0 failed, 0 skipped" in output


def test_a_log_the_console_cannot_encode_is_still_replayed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A cp1252 console raised UnicodeEncodeError on a shard log's replacement character."""
    import io
    import sys

    from tools import windows_checks

    raw = io.BytesIO()
    console = io.TextIOWrapper(raw, encoding="cp1252")
    monkeypatch.setattr(sys, "stdout", console)
    (tmp_path / "output.log").write_bytes(
        "caption \ufffd \u5b57\u5e55\n".encode() + b"\xff\n"
    )
    windows_checks._replay(tmp_path)
    console.flush()
    assert raw.getvalue().startswith(b"caption ? ??")


def test_host_limits_keep_main_pc_conservative_and_raise_gpubox(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Main PC keeps MAX_WORKERS=4, RESERVE_GIB=4, and UI_LAB_PROCESS_GB=1.5;
    GPUbox scales workers to cpu_count-2 (min 6), uses 0.75 GiB per worker,
    leaves 2 GiB free, and splits into workers * 3 dynamic batches."""
    from tools import ci_lock, windows_checks

    monkeypatch.delenv("RUNNER_NAME", raising=False)
    assert windows_checks._host_limits() == (4, 4.0, ci_lock.UI_LAB_PROCESS_GB)
    with (
        patch("tools.ci_lock.free_gb", return_value=7.0),
        patch("os.cpu_count", return_value=8),
    ):
        assert windows_checks._capacity(windows_checks.MAX_WORKERS) == 2

    monkeypatch.setenv("RUNNER_NAME", "main-pc-runner")
    assert windows_checks._host_limits() == (4, 4.0, ci_lock.UI_LAB_PROCESS_GB)
    with pytest.raises(SystemExit):
        windows_checks.main(["parallel", "--deselect", HOUR, "--workers", "5"])

    monkeypatch.setenv("RUNNER_NAME", "GPUbox-runner-1")
    with patch("os.cpu_count", return_value=12):
        assert windows_checks._host_limits() == (10, 2.0, 0.75)
        with patch("tools.ci_lock.free_gb", return_value=9.05):
            assert windows_checks._capacity(10) == 9
        with patch("tools.ci_lock.free_gb", return_value=12.0):
            assert windows_checks._capacity(10) == 10
    with patch("os.cpu_count", return_value=4):
        assert windows_checks._host_limits() == (6, 2.0, 0.75)

    nodes = [f"tests/test_{i}.py::test_a" for i in range(40)]
    static_batches = windows_checks._plan_batches(nodes, 4, dynamic=False)
    dynamic_batches = windows_checks._plan_batches(nodes, 9, dynamic=True)
    assert len(static_batches) == 4
    assert len(dynamic_batches) == 27
    assert sorted(n for b in dynamic_batches for n in b) == sorted(nodes)


def test_cleanup_error_does_not_mask_passing_run(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A lingering Windows subprocess file handle during TemporaryDirectory
    cleanup must not turn a passing shard run into exit 1."""
    from tools import windows_checks

    seen: dict[str, object] = {}

    class _LockedTempDir:
        def __init__(
            self, prefix: str = "", ignore_cleanup_errors: bool = False
        ) -> None:
            seen["prefix"] = prefix
            seen["ignore_cleanup_errors"] = ignore_cleanup_errors

        def __enter__(self) -> str:
            return "unused"

        def __exit__(self, *_exc: object) -> None:
            if not seen["ignore_cleanup_errors"]:
                raise PermissionError(32, "file in use by another process")

    monkeypatch.setattr(windows_checks, "TemporaryDirectory", _LockedTempDir)
    monkeypatch.setattr(windows_checks, "_run", lambda _root, _args: 0)
    assert windows_checks.main(["parallel", "--deselect", HOUR]) == 0
    assert seen == {
        "prefix": "windows-checks-",
        "ignore_cleanup_errors": True,
    }
