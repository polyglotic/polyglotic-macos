"""Loopback servers for tests that need real HTTP requests."""

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from typing import Self


class QuietHandler(BaseHTTPRequestHandler):
    def log_message(self, *args: object) -> None:
        pass


class LocalHTTPServer(ThreadingHTTPServer):
    scheme = "http"

    def __init__(
        self,
        handler: type[BaseHTTPRequestHandler],
        *,
        poll_interval: float = 0.5,
        join_timeout: float = 5,
    ) -> None:
        super().__init__(("127.0.0.1", 0), handler)
        self.url = f"{self.scheme}://127.0.0.1:{self.server_port}"
        self._thread = Thread(
            target=self.serve_forever, args=(poll_interval,), daemon=True
        )
        self._join_timeout = join_timeout

    def __enter__(self) -> Self:
        try:
            self._thread.start()
        except BaseException:
            self.server_close()
            raise
        return self

    def __exit__(self, *_: object) -> None:
        # shutdown() stops the serving loop but leaves the listener bound.
        self.shutdown()
        self.server_close()
        self._thread.join(timeout=self._join_timeout)
