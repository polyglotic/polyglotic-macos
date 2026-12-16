"""This process's local time zone, set for a test (polyglotic-hq 1108).

CI's Linux machines and GitHub's run in UTC, where a local time and UTC read
the same. GPUbox runs Windows checks in Melbourne time. A test
of what a learner sees in local time sets a zone ahead of UTC and one behind
it, so it holds wherever it runs.
"""

import ctypes
import os
import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager


@contextmanager
def local_zone(zone: str) -> Iterator[None]:
    """`zone`, a POSIX TZ ("AET-11": 11 hours ahead of UTC; "EST+5": 5
    behind), as local time until the block ends: through `time.tzset`, or on
    Windows the C runtime's `_tzset`, which reads the same TZ variable;
    `datetime.astimezone()` and `time.localtime` follow either."""
    before = os.environ.get("TZ")
    os.environ["TZ"] = zone
    _read_zone()
    try:
        yield
    finally:
        if before is None:
            del os.environ["TZ"]
        else:
            os.environ["TZ"] = before
        _read_zone()


def _read_zone() -> None:
    if sys.platform == "win32":
        ctypes.cdll.ucrtbase._tzset()
    else:
        time.tzset()
