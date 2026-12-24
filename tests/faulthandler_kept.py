"""Restore pytest's fault handler after tests that disabled it."""

from __future__ import annotations

import faulthandler
import sys
from collections.abc import Iterator
from functools import partial
from pathlib import Path
from typing import IO

import pytest

TRACE: IO[str] | None = None


def pytest_configure(config: pytest.Config) -> None:
    """Keep a native-crash trace even when pytest's stderr is lost."""
    global TRACE
    if TRACE is not None:
        # In-process pytester runs share this module. Restore the outer log
        # after pytest's own unconfigure hook has reset the handler to stderr.
        config.add_cleanup(partial(_enable_trace, TRACE))
        # Unconfigure also runs if opening the nested log fails.
        TRACE = None

    # Parallel Linux batches replay their own crash trace with their output.
    folder = config.getoption("ci_batch", default=None) or Path("build")
    trace_path = folder / "faulthandler.log"
    trace_path.parent.mkdir(parents=True, exist_ok=True)
    _enable_trace(trace_path.open("a", encoding="utf-8"))


def _enable_trace(trace: IO[str]) -> None:
    global TRACE
    TRACE = trace
    faulthandler.enable(trace, all_threads=True)


def pytest_unconfigure() -> None:
    global TRACE
    if TRACE is not None:
        faulthandler.disable()
        TRACE.close()
        TRACE = None


@pytest.fixture(autouse=True)
def pytests_faulthandler_kept() -> Iterator[None]:
    was = faulthandler.is_enabled()
    yield
    if TRACE is not None:
        # Always back to the session's file: the app's `CrashTrace.start`
        # leaves faulthandler on but pointed at a test's own crash.log, so a
        # later crash's stack went there or nowhere.
        faulthandler.enable(TRACE, all_threads=True)
    elif was and not faulthandler.is_enabled() and sys.__stderr__ is not None:
        faulthandler.enable(sys.__stderr__, all_threads=True)
