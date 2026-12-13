"""Run the Desktop Linux suite in processes that release memory between batches."""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path
from shutil import copyfileobj, which
from tempfile import TemporaryDirectory, TemporaryFile
from typing import IO

from tools.public_copy_checks import make_plan, read_reports, report

# A single pytest accumulated 1.4 GiB by the middle of the suite on gpubox.
# Balance contiguous groups by file size, preserving each file's test order.
BATCHES = 20
# Keep room for pytest's fault traceback, capped at 64 KiB per diagnostic stream.
TAIL_BYTES = 64 * 1024
FAULT_LOG = Path("build/faulthandler.log")


def _tail(stream: IO[bytes], start: int = 0) -> str:
    end = stream.seek(0, os.SEEK_END)
    stream.seek(max(start, end - TAIL_BYTES))
    return stream.read(TAIL_BYTES).decode("utf-8", errors="replace").rstrip()


def _fault_offset() -> int | None:
    # tests.faulthandler_kept appends to one file across pytest processes.
    try:
        return FAULT_LOG.stat().st_size
    except FileNotFoundError:
        return 0
    except OSError:
        return None  # Unknown boundary. Don't attribute old faults to this batch.


def _new_faults(start: int | None) -> str:
    if start is None:
        return ""
    try:
        with FAULT_LOG.open("rb") as log:
            return _tail(log, start)
    except OSError:
        return ""  # The plugin may never have started.


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mark", choices=("functional", "timing"))
    options = parser.parse_args()
    mark = "timing" if options.mark == "timing" else "not timing"
    timer = which("time") if sys.platform == "linux" else None
    metrics = [timer, "-f", "wall=%e peak_process_KiB=%M exit=%x"] if timer else []
    if not metrics:
        print(
            "GNU time unavailable. Running tests without process metrics.", flush=True
        )
    batches = [
        files
        for shard in make_plan(Path.cwd(), BATCHES, {}, 1, {}).shards
        for files in shard
    ]
    missing = []
    with TemporaryDirectory(prefix=f"desktop-{options.mark}-") as directory:
        reports = []
        for index, files in enumerate(batches, start=1):
            xml = Path(directory) / f"batch-{index}.xml"
            print(
                f"{options.mark} batch {index}/{len(batches)} ({len(files)} files)",
                flush=True,
            )
            command = [
                sys.executable,
                "-m",
                "pytest",
                "-q",
                "-m",
                mark,
                "-p",
                "tools.pytest_empty_ok",
                "--empty-selection-ok",
                "--basetemp",
                str(Path(directory) / f"tmp-{index}"),
                "--junitxml",
                str(xml),
                "-o",
                "junit_family=xunit1",
                *files,
            ]
            # A file lets pytest and GNU time write freely, even during a fault.
            # Replay normal stderr, but keep only the tail with a missing report.
            with TemporaryFile() as stderr:
                fault_start = _fault_offset()
                completed = subprocess.run(
                    [*metrics, *command],
                    env={
                        **os.environ,
                        "PYTHONUNBUFFERED": "1",
                        "PYTHONFAULTHANDLER": "1",
                    },
                    stderr=stderr,
                    check=False,
                )
                if completed.returncode in (0, 1) and xml.is_file():
                    reports.append(xml)
                    stderr.seek(0)
                    copyfileobj(stderr, sys.stderr.buffer)
                    sys.stderr.buffer.flush()
                    continue
                name = f"{options.mark} batch {index} (exit {completed.returncode})"
                tail = _tail(stderr)
                if tail:
                    name += f"\nstderr tail:\n{tail}"
                faults = _new_faults(fault_start)
                if faults:
                    name += f"\n{FAULT_LOG} tail:\n{faults}"
                missing.append(name)
        results = read_reports(reports)
        if options.mark == "functional":
            results.failed.extend(results.over_budget)
            results.over_budget.clear()
        return report(results, missing)


if __name__ == "__main__":
    raise SystemExit(main())
