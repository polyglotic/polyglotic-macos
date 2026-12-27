"""Run Desktop's Linux suite in fresh pytest processes with a shared worker limit.

Markers only select tests. Both lanes enforce pytest's verdict, including
budget assertions. The budget judge decides which misses warrant a warning.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import signal
import subprocess
import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from pathlib import Path
from shutil import copyfile, copyfileobj, rmtree, which
from tempfile import TemporaryDirectory
from types import TracebackType

from tools import ci_cache
from tools.ci_batches import SERIAL_QUIT, load, make_plan, read_reports, report
from tools.ci_output import append_metric
from tools.ci_quiet import quiet_timing_pool
from tools.ci_workers import WorkerPool, worker_env
from tools.release_src_cache import RELEASE_SRC_CACHE_ENV, rmtree_writable

# A single pytest accumulated 1.4 GiB by the middle of the suite on gpubox.
# Keep the file-size cuts stable and use prior durations only to order them.
BATCHES = 32
# Bound the time a stalled pytest can keep other jobs out of a quiet run.
QUIET_RUN_SECONDS = 360
# Keep cancellation wait inside GitHub Actions' 7.5s SIGINT grace period.
KILL_WAIT_SECONDS = 5.0
TIMING_FILES = "POLYGLOTIC_TIMING_FILES"
SCRATCH_ENV = "POLYGLOTIC_CI_SCRATCH"
# Keep room for pytest's fault traceback, capped at 64 KiB per diagnostic stream.
TAIL_BYTES = 64 * 1024
MIB = 1024 * 1024
METRICS_FORMAT = "wall=%e peak_process_KiB=%M fs_out=%O exit=%x"
# Limit the per-lane summary to the heaviest writers.
TOP_WRITERS = 10
_FS_OUT = re.compile(r"\bfs_out=(\d+)\b")


@dataclass(frozen=True)
class _BatchOutcome:
    diagnostics: str | None
    fs_out: int | None
    scratch_bytes: int


@dataclass(frozen=True)
class _BatchDiskUsage:
    index: int
    files: tuple[str, ...]
    fs_out: int | None
    scratch_bytes: int


def _parse_fs_out(path: Path) -> int | None:
    """Return the last fs_out=<N> block count from a batch's stderr log."""
    value: int | None = None
    try:
        with path.open("r", encoding="utf-8", errors="replace") as stream:
            for line in stream:
                for match in _FS_OUT.finditer(line):
                    value = int(match.group(1))
    except OSError:
        return None
    return value


def _directory_size(path: Path) -> int:
    """Return total file bytes under path, ignoring symlinks and OS errors."""
    total = 0
    stack = [path]
    while stack:
        current = stack.pop()
        try:
            with os.scandir(current) as entries:
                for entry in entries:
                    try:
                        if entry.is_symlink():
                            continue
                        if entry.is_dir(follow_symlinks=False):
                            stack.append(Path(entry.path))
                        elif entry.is_file(follow_symlinks=False):
                            total += entry.stat(follow_symlinks=False).st_size
                    except OSError:
                        continue
        except OSError:
            continue
    return total


def _format_bytes(size: int) -> str:
    return f"{size / MIB:.2f} MiB ({size} bytes)"


def _report_disk_usage(lane: str, usage: list[_BatchDiskUsage]) -> None:
    total_fs_out = sum(item.fs_out for item in usage if item.fs_out is not None)
    peak_scratch = max((item.scratch_bytes for item in usage), default=0)
    print(
        f"{lane} disk summary: total fs_out={total_fs_out} blocks, "
        f"peak scratch={_format_bytes(peak_scratch)}",
        flush=True,
    )
    if not usage:
        return
    ranked = sorted(
        usage,
        key=lambda item: (
            item.fs_out is None,
            -(item.fs_out or 0),
            -item.scratch_bytes,
            item.index,
        ),
    )[:TOP_WRITERS]
    print(f"{lane} top {TOP_WRITERS} writers by fs_out:", flush=True)
    for item in ranked:
        fs_out_text = f"{item.fs_out} blocks" if item.fs_out is not None else "n/a"
        files_text = ", ".join(item.files)
        print(
            f"  batch {item.index}: fs_out={fs_out_text}, "
            f"peak_scratch={_format_bytes(item.scratch_bytes)}, "
            f"files=[{files_text}]",
            flush=True,
        )


def _tail(path: Path) -> str:
    try:
        with path.open("rb") as stream:
            end = stream.seek(0, os.SEEK_END)
            stream.seek(max(0, end - TAIL_BYTES))
            return stream.read(TAIL_BYTES).decode("utf-8", errors="replace").rstrip()
    except OSError:
        return ""  # The fault handler may never have started.


def _manifest(files: list[str], selected: set[str]) -> str:
    """Bind the selection to the files pytest collected in this Actions job."""
    names = json.dumps([name for name in files if name in selected])
    digest = hashlib.sha256(names.encode())
    for key in ("GITHUB_SHA", "GITHUB_RUN_ID", "GITHUB_RUN_ATTEMPT", "GITHUB_JOB"):
        digest.update(os.environ.get(key, "").encode())
    for name in files:
        digest.update(name.encode())
        digest.update(Path(name).read_bytes())
    return f"{digest.hexdigest()}:{names}"


def _timing_files(batches: list[list[str]]) -> list[str]:
    # A standalone run or incomplete collection still discovers every file.
    # Never use a previous checkout's timings to *select* tests.
    files = [name for batch in batches for name in batch]
    manifest = os.environ.get(TIMING_FILES, "")
    if manifest:
        with suppress(ValueError, TypeError):
            selected = set(json.loads(manifest.partition(":")[2]))
            if selected and manifest == _manifest(files, selected):
                return [name for name in files if name in selected]
        print("Stale timing selection. Collecting all files.", flush=True)
    return files


def _remember(history: Path, times: dict[str, float]) -> None:
    # All runners for this account can use the last successful file durations.
    # Atomically replace the complete snapshot, even on concurrent main pushes.
    try:
        history.parent.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(dir=history.parent) as temp:
            snapshot = Path(temp) / history.name
            snapshot.write_text(json.dumps(times), encoding="utf-8")
            snapshot.replace(history)
    except OSError as exc:
        print(f"Could not save functional durations: {exc}", flush=True)


def _functional_batches(plan: list[list[str]]) -> list[list[str]]:
    # Session fixtures share closed pack files only within one pytest process.
    # Move just their consumers to the first such batch, in collection order.
    owners = {name: i for i, batch in enumerate(plan) for name in batch}
    for group in (
        {"tests/tools/test_packs.py", "tests/ui/test_basic_dictionaries.py"},
        {
            "tests/sandbox/test_cli_app_journey.py",
            "tests/test_font_packs.py",
            "tests/test_meanings_riders.py",
            "tests/test_pack_downloads.py",
            "tests/test_pack_riders.py",
            "tests/tools/test_publish_packs.py",
            "tests/ui/test_meanings_in_learners_language.py",
            "tests/ui/test_pack_delivery.py",
        },
    ):
        shared = group.intersection(owners)
        if shared:
            first = min(owners[name] for name in shared)
            for name in shared:
                owners[name] = first
    batches: list[list[str]] = [[] for _ in plan]
    for name, index in owners.items():
        batches[index].append(name)
    return [batch for batch in batches if batch]


def _handoff(batches: list[list[str]], root: Path, plan: list[list[str]]) -> None:
    env = os.environ.get("GITHUB_ENV")
    if not env:
        return
    selected: set[str] = set()
    for index, batch in enumerate(batches, 1):
        path = root / str(index) / "timing.json"
        try:
            names = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if not isinstance(names, list) or any(name not in batch for name in names):
            return
        selected.update(names)
    if selected:
        # JSON escapes newlines in paths. GITHUB_ENV limits the handoff
        # to subsequent steps of this job, including on shared runners.
        # Validate each report against its actual batch, but sign the original
        # collection order that the timing lane will discover independently.
        files = [name for batch in plan for name in batch]
        with open(env, "a", encoding="utf-8") as out:
            print(f"{TIMING_FILES}={_manifest(files, selected)}", file=out)


def _start(
    lane: str,
    directory: Path,
    files: list[str],
    metrics: list[str],
    *,
    cache_dir: Path,
    quiet: bool,
) -> subprocess.Popen[bytes]:
    scratch = directory / "work"
    scratch.mkdir(parents=True)
    command = [
        *metrics,
        sys.executable,
        "-m",
        "pytest",
        "-q",
        "-m",
        "timing" if lane == "timing" else "not timing",
        "-p",
        "tools.pytest_empty_ok",
        # Quiet runs must collect a measurement even after a functional handoff.
        *([] if quiet else ["--empty-selection-ok"]),
        # A broken module must fail the lane without hiding all other samples.
        *(["--continue-on-collection-errors"] if lane == "timing" else []),
        "--ci-batch",
        str(directory),
        "--basetemp",
        str(scratch / "tmp"),
        "--junitxml",
        str(directory / "report.xml"),
        "-o",
        "junit_family=xunit1",
        "-o",
        f"cache_dir={scratch / 'cache'}",
        "-o",
        "tmp_path_retention_policy=failed",
        *files,
    ]
    env = worker_env()
    env["TMPDIR"] = str(scratch)
    env["PYTHONUNBUFFERED"] = "1"
    env["PYTHONFAULTHANDLER"] = "1"
    env[RELEASE_SRC_CACHE_ENV] = str(cache_dir)
    env.pop("GITHUB_ENV", None)
    # Pass the destination only to this pytest, never to nested worker pools.
    path = env.pop("CI_METRICS_PATH", None)
    if path and lane == "functional":
        command.append(f"--ci-output={path}")
    env.pop("CI_TIMING_REPORTS", None)
    if "GITHUB_STEP_SUMMARY" in env:
        env["GITHUB_STEP_SUMMARY"] = str(directory / "summary.md")
    with (
        (directory / "output.log").open("wb") as log,
        (directory / "stderr.log").open("wb") as stderr,
    ):
        return subprocess.Popen(
            command,
            env=env,
            stdout=log,
            stderr=stderr,
            start_new_session=True,
        )


def _finish(directory: Path) -> _BatchOutcome:
    """Replay ordinary output. Return diagnostics only for a missing report."""
    # Measure scratch before cleanup; only reports and timing selection survive.
    scratch = directory / "work"
    scratch_bytes = _directory_size(scratch)
    try:
        rmtree(scratch)
    except OSError as exc:
        # The lane's TemporaryDirectory can retry after resetting permissions.
        print(f"Deferring batch cleanup to lane exit: {exc}", flush=True)
    output = directory / "output.log"
    print(output.read_text(encoding="utf-8", errors="replace"), end="", flush=True)
    summary = directory / "summary.md"
    if summary.is_file():
        with open(os.environ["GITHUB_STEP_SUMMARY"], "ab") as out:
            out.write(summary.read_bytes())
    # --ci-batch gives every process its own trace, even when batches overlap.
    stderr = directory / "stderr.log"
    fs_out = _parse_fs_out(stderr)
    faults = directory / "faulthandler.log"
    xml = directory / "report.xml"
    if not xml.is_file() or not xml.stat().st_size:
        diagnostics = "".join(
            f"\n{label} tail:\n{tail}"
            for label, path in (("stderr", stderr), (faults.name, faults))
            if (tail := _tail(path))
        )
        return _BatchOutcome(diagnostics, fs_out, scratch_bytes)
    with stderr.open("rb") as stream:
        copyfileobj(stream, sys.stderr.buffer)
        sys.stderr.buffer.flush()
    if faults.is_file():
        print(faults.read_text(encoding="utf-8", errors="replace"), end="", flush=True)
    return _BatchOutcome(None, fs_out, scratch_bytes)


def _record_batch(lane: str, index: int, started: float) -> None:
    if path := os.getenv("CI_METRICS_PATH"):
        row = {"lane": lane, "batch": index, "seconds": time.monotonic() - started}
        try:
            append_metric(Path(path), row)
        except (OSError, ValueError):
            print("Could not append batch metrics", file=sys.stderr)


@contextmanager
def _release_src_cache(root: Path) -> Iterator[Path]:
    # The historical Python trees occupy about 35 MiB in 4 KiB pages.
    # Allow for growth and concurrent workers staging the same tree.
    ram = ci_cache.ram_directory(64 * MIB)
    if ram is not None:
        with ram as directory:
            yield Path(directory)
        return

    cache_dir = root / "release-src-cache"
    cache_dir.mkdir(parents=True, exist_ok=True)
    try:
        yield cache_dir
    finally:
        rmtree_writable(cache_dir)


@contextmanager
def _mask_cancel_signals() -> Iterator[None]:
    """Defer SIGINT/SIGTERM while killing active batches and releasing locks."""
    if sys.platform != "linux":
        yield
        return
    previous = signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGINT, signal.SIGTERM})
    try:
        yield
    finally:
        signal.pthread_sigmask(signal.SIG_SETMASK, previous)


def _stop_active_batches(active: dict[int, subprocess.Popen[bytes]]) -> None:
    """Broadcast SIGKILL to every active batch process group, then wait boundedly."""
    if not active:
        return
    for process in active.values():
        if sys.platform == "linux":
            with suppress(ProcessLookupError):
                os.killpg(process.pid, signal.SIGKILL)
        else:
            process.kill()
    deadline = time.monotonic() + KILL_WAIT_SECONDS
    for index, process in active.items():
        remaining = max(0.0, deadline - time.monotonic())
        try:
            process.wait(timeout=remaining)
        except subprocess.TimeoutExpired:
            print(
                f"Timed out waiting for cancelled batch {index} (pid {process.pid})",
                file=sys.stderr,
                flush=True,
            )


def _run(
    lane: str,
    plan: list[list[str]],
    root: Path,
    history: Path,
    *,
    quiet: bool = False,
) -> int:
    timer = which("time") if sys.platform == "linux" else None
    metrics = [timer, "-f", METRICS_FORMAT] if timer else []
    if not metrics:
        print(
            "GNU time unavailable. Running tests without process metrics.", flush=True
        )

    batches = _functional_batches(plan) if lane == "functional" else plan
    pending = list(range(1, len(batches) + 1))
    serial = None
    if lane == "functional":
        # Keep the stalled quit deadline on every PR, without competing with
        # the other pytest processes or waiting for an optional timing run.
        if batches[-1] == [SERIAL_QUIT]:
            serial = pending.pop()
        times = {k: v for k, v in load(history).items() if isinstance(v, int | float)}
        pending.sort(
            key=lambda i: sum(times.get(name, 0) for name in batches[i - 1]),
            reverse=True,
        )

    with _release_src_cache(root) as cache_dir:
        active: dict[int, subprocess.Popen[bytes]] = {}
        started: dict[int, float] = {}
        exits: dict[int, tuple[int, _BatchOutcome]] = {}
        pool_cm = (
            quiet_timing_pool()
            if quiet
            else WorkerPool(len(batches), timing=lane == "timing")
        )
        exc_info: tuple[
            type[BaseException] | None, BaseException | None, TracebackType | None
        ] = (None, None, None)
        pool = pool_cm.__enter__()
        try:
            if lane == "functional":
                pool.expected_output_rows = len(batches)
            while pending or active or serial:
                if not pending and not active and serial:
                    pending.append(serial)
                    serial = None
                if pending:
                    for _ in range(pool.acquire(len(pending))):
                        index = pending.pop(0)
                        files = batches[index - 1]
                        print(
                            f"{lane} batch {index}/{len(batches)} ({len(files)} files)",
                            flush=True,
                        )
                        started[index] = time.monotonic()
                        active[index] = _start(
                            lane,
                            root / str(index),
                            files,
                            metrics,
                            cache_dir=cache_dir,
                            quiet=quiet,
                        )
                for index, process in list(active.items()):
                    if (code := process.poll()) is not None:
                        del active[index]
                        _record_batch(lane, index, started.pop(index))
                        print(f"{lane} batch {index} exited {code}", flush=True)
                        exits[index] = code, _finish(root / str(index))
                        pool.release(1)
                    elif (
                        quiet and time.monotonic() - started[index] >= QUIET_RUN_SECONDS
                    ):
                        raise SystemExit(
                            "Quiet timing exceeded the measurement deadline"
                        )
                if pending or active:
                    time.sleep(0.2)
        except BaseException as exc:
            exc_info = (type(exc), exc, exc.__traceback__)
            raise
        finally:
            # On cancellation stop every batch (GNU time, pytest and any
            # grandchildren) before giving worker slots to another job.
            with _mask_cancel_signals():
                _stop_active_batches(active)
                pool_cm.__exit__(*exc_info)

    reports, missing = [], []
    disk_usage: list[_BatchDiskUsage] = []
    exit_code = 0
    for index, (code, outcome) in sorted(exits.items()):
        # Preserve pytest's first failure even with valid JUnit. Signals arrive
        # as a negative status directly, or 128 + signal through GNU time.
        if code:
            exit_code = exit_code or (code if 0 < code < 128 else 1)
        disk_usage.append(
            _BatchDiskUsage(
                index=index,
                files=tuple(batches[index - 1]),
                fs_out=outcome.fs_out,
                scratch_bytes=outcome.scratch_bytes,
            )
        )
        if outcome.diagnostics is not None:
            missing.append(f"{lane} batch {index} (exit {code}){outcome.diagnostics}")
        else:
            reports.append(root / str(index) / "report.xml")
    if lane == "timing" and (destination := os.environ.get("CI_TIMING_REPORTS")):
        # The standalone artifact keeps pytest durations and the judge's actual
        # budget samples separate. Both would be deleted with the scratch tree.
        for path in reports:
            for name in ("report.xml", "summary.md"):
                source = path.with_name(name)
                if source.is_file():
                    copyfile(source, Path(destination) / f"{path.parent.name}-{name}")
    results = read_reports(reports)
    _report_disk_usage(lane, disk_usage)
    report_code = report(results, missing)
    if lane == "functional":
        # An assertion failure still tells us which files had timing cases.
        # A missing report or a session failure without a test verdict cannot.
        if all(
            code == results.verdicts.get(root / str(index) / "report.xml")
            for index, (code, _) in exits.items()
        ):
            _handoff(batches, root, plan)
        if not (exit_code or report_code):
            _remember(history, results.file_times)
    return exit_code or report_code


def _lane_directory(lane: str) -> TemporaryDirectory[str]:
    prefix = f"desktop-{lane}-"
    configured = os.environ.get(SCRATCH_ENV, "").strip()
    if configured:
        try:
            return TemporaryDirectory(prefix=prefix, dir=configured)
        except OSError as exc:
            print(
                f"Cannot use {SCRATCH_ENV}={configured} ({exc}), falling back",
                flush=True,
            )
    if sys.platform == "linux":
        # The shared VM mounts /tmp in RAM. A full tmpfs prevented even the
        # JUnit reports from being written. Other runners can lack /var/tmp.
        try:
            return TemporaryDirectory(prefix=prefix, dir="/var/tmp")
        except OSError as exc:
            print(f"Cannot use /var/tmp ({exc}), using system temp", flush=True)
    return TemporaryDirectory(prefix=prefix)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mark", choices=("functional", "timing"))
    parser.add_argument(
        "--quiet", action="store_true", help="wait for exclusive Linux timing"
    )
    args = parser.parse_args()
    lane = args.mark
    if args.quiet and lane != "timing":
        parser.error("--quiet requires the timing lane")
    batches = make_plan(Path.cwd(), BATCHES)
    if not batches:
        parser.error("No test batches found")
    if lane == "timing":
        # Only a small fraction runs. Collect once even without a functional handoff.
        batches = [_timing_files(batches)]
    history = Path.home() / ".polyglotic-ci" / "desktop-functional.json"
    lane_dir = _lane_directory(lane)
    cancelled = False
    try:
        return _run(lane, batches, Path(lane_dir.name), history, quiet=args.quiet)
    except KeyboardInterrupt:
        cancelled = True
        raise
    finally:
        if cancelled:
            # Skip slow recursive deletion so cancellation exits inside the
            # runner grace period; the guest expires /var/tmp via tmpfiles.d.
            finalizer = getattr(lane_dir, "_finalizer", None)
            if finalizer is not None:
                finalizer.detach()
            print(
                f"Cancelled: leaving {lane_dir.name} for temporary-file expiry.",
                file=sys.stderr,
                flush=True,
            )
        else:
            lane_dir.cleanup()


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, signal.default_int_handler)
    raise SystemExit(main())
