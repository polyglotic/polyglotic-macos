"""Skip timing and internet tests on shared cloud runners."""

from __future__ import annotations

import os
from collections.abc import Mapping, Sequence

import pytest

SHARED_RUNNER = "POLYGLOTIC_SHARED_RUNNER"
"""Set to 1 on shared cloud runners."""

CODEX_CI = "CODEX_CI"
"""Codex Cloud's own: offline and shared, so the same skips."""


def shared_runner(environ: Mapping[str, str] = os.environ) -> str | None:
    """The variable that names this machine a shared runner, or None."""
    if environ.get(SHARED_RUNNER) == "1":
        return SHARED_RUNNER
    if environ.get(CODEX_CI):
        return CODEX_CI
    return None


def skip_where_shared(
    items: Sequence[pytest.Item], environ: Mapping[str, str] = os.environ
) -> None:
    """On a shared runner: each `internet` and `timing` test skipped, with
    the variable that said so in its reason."""
    named = shared_runner(environ)
    if named is None:
        return
    offline = pytest.mark.skip(reason=f"needs the Internet; {named} is set (offline)")
    shared = pytest.mark.skip(
        reason=f"wall-clock timing runs on the performance lanes; {named} is set"
    )
    for item in items:
        if item.get_closest_marker("internet"):
            item.add_marker(offline)
        if item.get_closest_marker("timing"):
            item.add_marker(shared)
