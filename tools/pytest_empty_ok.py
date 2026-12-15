"""Allow marker-filtered empty batches and record the timing lane's files."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

_TIMING = pytest.StashKey[set[str]]()


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption(
        "--empty-selection-ok",
        action="store_true",
        help="return success when collection selected no tests",
    )
    parser.addoption(
        "--ci-batch", type=Path, help="Linux batch's private output folder"
    )


def pytest_deselected(items: list[pytest.Item]) -> None:
    # A single parametrized test can have both timing and functional cases.
    # Let pytest evaluate the marks again, including parameter marks, in its file.
    for item in items:
        if item.get_closest_marker("timing"):
            files = item.config.stash.setdefault(_TIMING, set())
            files.add(item.nodeid.split("::", 1)[0])


def pytest_collection_finish(session: pytest.Session) -> None:
    batch = session.config.getoption("ci_batch")
    if batch:
        files = session.config.stash.get(_TIMING, set[str]())
        (batch / "timing.json").write_text(json.dumps(sorted(files)), encoding="utf-8")


def pytest_sessionfinish(session: pytest.Session, exitstatus: int) -> None:
    """An earlier hook can fail the session after pytest captured exitstatus."""
    if (
        exitstatus == pytest.ExitCode.NO_TESTS_COLLECTED
        and session.exitstatus == pytest.ExitCode.NO_TESTS_COLLECTED
        and session.config.getoption("--empty-selection-ok")
    ):
        session.exitstatus = pytest.ExitCode.OK
