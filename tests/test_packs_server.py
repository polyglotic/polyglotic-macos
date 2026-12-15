"""The packs' stand-in server (`tests/packs_server.py`) stops at once: every
download test that uses it pays its teardown (1785)."""

from __future__ import annotations

import time
import urllib.request
from pathlib import Path

import pytest
from tests.packs_server import StandIn
from tools.pytest_budgets_not_judged import budgets_not_judged

STOPS_WITHIN_MS = 100
"""What one stand-in's teardown may take, in milliseconds: one poll of
`POLL_SECONDS` and the join, with room for a loaded runner; the library's
default poll made it about 500."""


@pytest.mark.timing
def test_a_stand_in_stops_within_100_ms(tmp_path: Path) -> None:
    (tmp_path / "packs" / "files").mkdir(parents=True)
    (tmp_path / "packs" / "files" / "ja.sqlite").write_bytes(b"pack" * 1000)
    for _ in range(3):
        with StandIn(tmp_path) as server:
            with urllib.request.urlopen(f"{server.base}packs/files/ja.sqlite") as got:
                assert got.read() == b"pack" * 1000
            # Right after a request, the serving thread has just begun a poll.
            leaving = time.perf_counter()
        stopped_ms = (time.perf_counter() - leaving) * 1000
        assert server.requests == [("packs/files/ja.sqlite", "", 200)]
        if not budgets_not_judged():
            assert stopped_ms < STOPS_WITHIN_MS, f"teardown took {stopped_ms:.0f} ms"
