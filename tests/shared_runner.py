"""Tests a shared cloud machine can't judge are skipped there (polyglotic-hq
1784): wall-clock `timing` budgets, and `internet` tests.

A shared machine's clock is shared too: Claude's cloud sessions reported
about 28 budget failures on every whole-suite run, each also red at the
base, and every builder and desk spent calls proving they weren't its own.
Codex Cloud set `CODEX_CI` and skipped them; nothing else did.
`tests/conftest.py` calls `skip_where_shared` from its collection hook."""

from __future__ import annotations

import os
from collections.abc import Mapping, Sequence

import pytest

SHARED_RUNNER = "POLYGLOTIC_SHARED_RUNNER"
"""Set to `1` on a shared cloud machine (a Claude cloud session): its
`timing` and `internet` tests are skipped, as on Codex Cloud. The train,
the UI lab, main's runs and the public copy never set it, so they judge
budgets as before. Any other value, or none, changes nothing."""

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
