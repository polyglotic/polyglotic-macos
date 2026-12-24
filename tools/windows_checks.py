"""Collect once, run functional files together, then run budgets under the exclusive lock."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest

from tools import ci_lock
from tools.ci_batches import SERIAL_QUIT, SHELL_WEIGHT

# One to four processes on the main PC, leaving 4 GiB for the live server and
# concurrent jobs. GPUbox runs no live server, scales workers to available
# threads minus two, estimates 0.75 GiB per pytest worker, and leaves 2 GiB
# free. Fall back to one under pressure.
MAX_WORKERS = 4
RESERVE_GIB = 4
GPUBOX_RESERVE_GIB = 2.0
GPUBOX_PYTEST_PROCESS_GB = 0.75
GPUBOX_BATCH_MULTIPLIER = 3


def _is_gpubox() -> bool:
    return "gpubox" in os.environ.get("RUNNER_NAME", "").lower()


def _gpubox_max_workers() -> int:
    return max(6, (os.cpu_count() or 6) - 2)


def _host_limits() -> tuple[int, float, float]:
    if _is_gpubox():
        return _gpubox_max_workers(), GPUBOX_RESERVE_GIB, GPUBOX_PYTEST_PROCESS_GB
    return MAX_WORKERS, float(RESERVE_GIB), ci_lock.UI_LAB_PROCESS_GB


SERIAL_FILES = {
    SERIAL_QUIT,
    "tests/test_memory.py",
    "tests/ui/test_memory_over_an_evening.py",
    "tests/ui/test_start_with_a_big_learner.py",
    "tests/ui/test_start_with_real_windows.py",
    # Allocation budgets using tracemalloc.
    "tests/test_audio_clips.py",
    "tests/test_transcript_player.py",
    "tests/dictionaries/test_tatoeba.py",
    # The event-loop watchdog's timing: other shards' load reads as slow stretches.
    "tests/test_perf.py",
}


def _serial(item: pytest.Item) -> bool:
    return (
        item.nodeid.partition("::")[0] in SERIAL_FILES
        or item.get_closest_marker("timing") is not None
        or item.get_closest_marker("slow_budget") is not None
    )


def pytest_addoption(parser: pytest.Parser) -> None:
    # tests.faulthandler_kept also uses ci_batch for a private crash trace.
    parser.addoption("--windows-batch", type=Path, dest="ci_batch")


def pytest_configure(config: pytest.Config) -> None:
    config.pluginmanager.register(_Batch(config.getoption("ci_batch")))


class _Batch:
    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self.results: list[tuple[str, str]] = []

    @pytest.hookimpl(trylast=True)
    def pytest_collection_modifyitems(self, items: list[pytest.Item]) -> None:
        if self.folder.name != "collect":
            serial = self.folder.name == "serial"
            items[:] = [item for item in items if _serial(item) == serial]

    def pytest_collection_finish(self, session: pytest.Session) -> None:
        if self.folder.name == "collect":
            inventory = [(i.nodeid, _serial(i)) for i in session.items]
            (self.folder / "inventory.json").write_text(
                json.dumps(inventory), encoding="utf-8"
            )

    def pytest_runtest_logreport(self, report: pytest.TestReport) -> None:
        if isinstance(report, pytest.SubtestReport):
            return  # its test reports too; a failed subtest fails the run's exit status
        if report.when == "call" or (report.when == "setup" and not report.passed):
            self.results.append((report.nodeid, report.outcome))
        elif report.when == "teardown" and report.failed:
            self.results[-1] = (report.nodeid, "failed")

    def pytest_sessionfinish(self) -> None:
        (self.folder / "results.json").write_text(
            json.dumps(self.results), encoding="utf-8"
        )


def _pytest(folder: Path, deselect: str, nodes: list[str] | None = None) -> int:
    folder.mkdir()
    command = [
        sys.executable,
        "-m",
        "pytest",
        "-p",
        "tools.windows_checks",
        f"--windows-batch={folder}",
        f"--basetemp={folder / 'tmp'}",
        "-p",
        "no:cacheprovider",
        "--deselect",
        deselect,
    ]
    if nodes is None:
        command.extend(["--collect-only", "-q"])
    else:
        # Stay below Windows' command-line limit and avoid parsing parameter IDs.
        files = dict.fromkeys(n.partition("::")[0] for n in nodes)
        args = folder / "files.txt"
        args.write_text("\n".join(files), encoding="utf-8")
        command.append(f"@{args}")
    print(f"Starting pytest {folder.name}", flush=True)
    with (folder / "output.log").open("wb") as log:
        return subprocess.run(
            command, check=False, stdout=log, stderr=subprocess.STDOUT
        ).returncode


def _replay(folder: Path) -> None:
    for name in ("output.log", "faulthandler.log"):
        path = folder / name
        if path.is_file():
            text = path.read_text(encoding="utf-8", errors="replace")
            # The Windows console's code page can't print every character a log holds.
            encoding = getattr(sys.stdout, "encoding", None) or "utf-8"
            print(text.encode(encoding, errors="replace").decode(encoding), flush=True)


def _shards(nodes: list[str], workers: int) -> list[list[str]]:
    """Balance by test count, keeping file fixtures together and shell journeys weighted."""
    files: dict[str, list[str]] = {}
    for node in nodes:
        files.setdefault(node.partition("::")[0], []).append(node)

    def weight(path: str) -> int:
        return len(files[path]) * (
            SHELL_WEIGHT if path.startswith("tests/shell/") else 1
        )

    batches: list[list[str]] = [[] for _ in range(min(workers, len(files)))]
    loads = [0] * len(batches)
    for path in sorted(files, key=weight, reverse=True):
        index = loads.index(min(loads))
        batches[index].extend(files[path])
        loads[index] += weight(path)
    return batches


def _capacity(
    limit: int,
    *,
    reserve_gib: float | None = None,
    process_gb: float | None = None,
) -> int:
    _, default_reserve, default_process_gb = _host_limits()
    reserve = default_reserve if reserve_gib is None else reserve_gib
    per_worker = default_process_gb if process_gb is None else process_gb
    memory = ci_lock.wait_for_memory(reserve + per_worker)
    if not memory.ok or memory.free_gb is None:
        raise ValueError(f"Cannot size Windows workers: {memory.message}")
    room = int((memory.free_gb - reserve) / per_worker)
    workers = min(limit, os.cpu_count() or 1, room)
    print(f"{memory.free_gb:.2f} GiB free, worker limit {workers}")
    return workers


def _plan_batches(
    nodes: list[str], workers: int, *, dynamic: bool = False
) -> list[list[str]]:
    """Return balanced batches; on GPUbox use smaller batches for work-stealing."""
    count = workers * GPUBOX_BATCH_MULTIPLIER if dynamic else workers
    return _shards(nodes, count)


def _run(root: Path, args: argparse.Namespace) -> int:
    # Both steps use the same job-local collection, even after a worker fails.
    plan = Path(os.environ["RUNNER_TEMP"]) / "windows-collection.json"
    if args.lane == "parallel":
        plan.unlink(missing_ok=True)
        collect = root / "collect"
        if _pytest(collect, args.deselect):
            _replay(collect)
            return 1
        plan.write_bytes((collect / "inventory.json").read_bytes())
    inventory = json.loads(plan.read_text(encoding="utf-8"))
    serial = args.lane == "serial"
    nodes = [node for node, alone in inventory if alone == serial]
    if serial:
        workers = 1
        batches = [nodes]
    else:
        workers = _capacity(args.workers)
        batches = _plan_batches(nodes, workers, dynamic=_is_gpubox())

    if not nodes or Counter(n for batch in batches for n in batch) != Counter(nodes):
        print(f"Incomplete {args.lane} plan")
        return 1
    return _run_batches(root, args, batches, max_workers=workers)


def _results(folder: Path, expected: list[str]) -> Counter[str]:
    results = json.loads((folder / "results.json").read_text(encoding="utf-8"))
    actual = Counter(node for node, _ in results)
    counts = Counter(outcome for _, outcome in results)
    if actual != Counter(expected) or counts.keys() - {"passed", "failed", "skipped"}:
        extra = list((actual - Counter(expected)).elements())[:3]
        missing = list((Counter(expected) - actual).elements())[:3]
        raise ValueError(
            f"results differ from collection (extra {extra}, missing {missing},"
            f" outcomes {sorted(counts)})"
        )
    return counts


def _run_batches(
    root: Path,
    args: argparse.Namespace,
    batches: list[list[str]],
    *,
    max_workers: int | None = None,
) -> int:
    totals: Counter[str] = Counter()
    failed = False
    pool_size = len(batches) if max_workers is None else max(1, max_workers)
    with ThreadPoolExecutor(max_workers=pool_size) as pool:
        jobs = []
        for index, batch in enumerate(batches):
            folder = root / (
                "serial" if args.lane == "serial" else f"shard-{index + 1}"
            )
            jobs.append(
                (folder, batch, pool.submit(_pytest, folder, args.deselect, batch))
            )
        for folder, expected, job in jobs:
            status = job.result()
            _replay(folder)
            print(f"{folder.name} exit {status}")
            if status != 0:
                failed = True
            try:
                totals.update(_results(folder, expected))
            except (OSError, ValueError, TypeError) as error:
                print(f"{folder.name} missing or invalid report: {error}")
                failed = True
    print(
        f"{args.lane}: {totals['passed']} passed, {totals['failed']} failed, {totals['skipped']} skipped"
    )
    return int(failed or totals["failed"] > 0)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("lane", choices=("parallel", "serial"))
    parser.add_argument("--deselect", required=True)
    max_workers, _, _ = _host_limits()
    parser.add_argument(
        "--workers",
        type=int,
        choices=range(1, max_workers + 1),
        default=max_workers,
    )
    args = parser.parse_args(argv)
    try:
        # Subprocesses started by shell tests can briefly hold a log handle after exit on Windows.
        with TemporaryDirectory(
            prefix="windows-checks-", ignore_cleanup_errors=True
        ) as root:
            return _run(Path(root), args)
    except (OSError, ValueError) as error:
        print(f"Windows checks failed: {error}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
