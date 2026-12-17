"""A no-audio reachability check for the caption service.

urllib is imported when the check runs, not with the app: importing main must
leave the connection libraries for later (tests/test_start_imports.py), and
main imports this module so startup collects its tunable.
"""

from collections.abc import Callable
from types import TracebackType
from typing import Protocol, Self

from polyglotic_desktop.core.shared.client import HEADERS
from polyglotic_desktop.core.shared.tunables import tunable

CAPTION_CHECK_TIMEOUT = tunable(
    "connection.caption_check_timeout",
    4.0,
    "seconds",
    (1.0, 10.0),
    source="Enough for a distant TLS health request without holding checkout",
)


class HealthResponse(Protocol):
    status: int

    def __enter__(self) -> Self: ...

    def __exit__(
        self,
        exception: type[BaseException] | None,
        value: BaseException | None,
        traceback: TracebackType | None,
    ) -> None: ...


def captions_reach_server(
    server: str,
    *,
    open_url: Callable[..., HealthResponse] | None = None,
) -> bool:
    """Reach the caption server's health path; send no account data or audio."""
    import urllib.request

    opener: Callable[..., HealthResponse] = open_url or urllib.request.urlopen
    request = urllib.request.Request(server.rstrip("/") + "/health", headers=HEADERS)
    try:
        response = opener(request, timeout=CAPTION_CHECK_TIMEOUT.value)
        with response:
            return bool(response.status == 200)
    except (OSError, TimeoutError):
        return False
