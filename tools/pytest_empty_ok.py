"""Handle empty selections, timing discovery and Linux batch diagnostics."""

from __future__ import annotations

import json
import sys
from collections.abc import Generator
from pathlib import Path

import pytest

from tools.ci_output import TOP_WRITERS, output_blocks, record_output

_TIMING = pytest.StashKey[set[str]]()
_PARTIAL = pytest.StashKey[bool]()


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption(
        "--empty-selection-ok",
        action="store_true",
        help="return success when collection selected no tests",
    )
    parser.addoption(
        "--ci-batch", type=Path, help="Linux batch's private output folder"
    )
    parser.addoption("--ci-output", type=Path, help="Functional test metrics file")


def pytest_configure(config: pytest.Config) -> None:
    if sys.platform == "linux" and config.getoption("ci_batch"):
        config.pluginmanager.register(_BatchWriters())


class _BatchWriters:
    def __init__(self) -> None:
        self.samples: list[tuple[str, int]] = []
        self.complete = True

    @pytest.hookimpl(wrapper=True)
    def pytest_runtest_protocol(
        self, item: pytest.Item
    ) -> Generator[None, object, object]:
        # Include setup and teardown. Parameter IDs can contain private values.
        before = output_blocks()
        result = yield
        after = output_blocks()
        if before is not None and after is not None and after >= before:
            self.samples.append((item.nodeid.partition("[")[0], after - before))
        else:
            self.complete = False
        return result

    def pytest_sessionfinish(self, session: pytest.Session) -> None:
        # Even a batch containing only deselected timing tests must check in.
        if path := session.config.getoption("ci_output"):
            record_output(path, self.samples, complete=self.complete)

    def pytest_terminal_summary(
        self, terminalreporter: pytest.TerminalReporter
    ) -> None:
        ranked = sorted(self.samples, key=lambda sample: sample[1], reverse=True)
        if ranked and ranked[0][1]:
            terminalreporter.section("top filesystem writers in this batch")
            terminalreporter.write_line(
                "Estimated output in 512-byte blocks, including waited children. "
                "Shared fixtures count where they run."
            )
            for name, blocks in ranked[:TOP_WRITERS]:
                if blocks:
                    terminalreporter.write_line(f"  {blocks} blocks  {name}")


def pytest_deselected(items: list[pytest.Item]) -> None:
    # A single parametrized test can have both timing and functional cases.
    # Let pytest evaluate the marks again, including parameter marks, in its file.
    for item in items:
        if item.get_closest_marker("timing"):
            files = item.config.stash.setdefault(_TIMING, set())
            files.add(item.nodeid.split("::", 1)[0])
        else:
            item.config.stash[_PARTIAL] = True


@pytest.hookimpl(wrapper=True)
def pytest_runtestloop(session: pytest.Session) -> Generator[None, object, object]:
    # Collection-finish also fires on collection errors. Wait until the normal
    # loop returns so interrupted and fail-fast runs cannot publish a selection.
    config = session.config
    complete = not session.testsfailed and not config.stash.get(_PARTIAL, False)
    result = yield
    batch = config.getoption("ci_batch")
    if batch and complete and not config.option.collectonly:
        files = config.stash.get(_TIMING, set[str]())
        (batch / "timing.json").write_text(json.dumps(sorted(files)), encoding="utf-8")
    return result


def pytest_sessionfinish(session: pytest.Session, exitstatus: int) -> None:
    """An earlier hook can fail the session after pytest captured exitstatus."""
    if (
        exitstatus == pytest.ExitCode.NO_TESTS_COLLECTED
        and session.exitstatus == pytest.ExitCode.NO_TESTS_COLLECTED
        and session.config.getoption("--empty-selection-ok")
    ):
        session.exitstatus = pytest.ExitCode.OK
