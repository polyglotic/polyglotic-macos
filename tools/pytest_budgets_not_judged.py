"""Optional pytest plugin to exercise timed actions without enforcing budgets.

The judge and manual measurements share `budgets_not_judged()`. Run the
action either way and guard only its latency, CPU or measured ratio check.
Correctness deadlines, memory and storage limits remain functional so they
also run on shared hosts that skip timing tests entirely.
"""

from __future__ import annotations

import os
from collections.abc import Generator

import pytest

BUDGETS_NOT_JUDGED = "POLYGLOTIC_BUDGETS_NOT_JUDGED"
"""Boolean environment switch: 1 disables enforcement, unset or other values
enforce budgets. Load with `-p tools.pytest_budgets_not_judged` to set it for timing cases."""
_ENABLED = "1"


def budgets_not_judged() -> bool:
    return os.environ.get(BUDGETS_NOT_JUDGED) == _ENABLED


@pytest.hookimpl(wrapper=True)
def pytest_runtest_protocol(item: pytest.Item) -> Generator[None, object, object]:
    """Scope the switch to each timed case so tests of the judge still judge."""
    with pytest.MonkeyPatch.context() as env:
        if item.get_closest_marker("timing"):
            env.setenv(BUDGETS_NOT_JUDGED, _ENABLED)
        return (yield)
