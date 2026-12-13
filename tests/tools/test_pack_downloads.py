"""Cold dictionary sources, through the same command that builds the packs."""

from __future__ import annotations

import hashlib
import io
import time
import urllib.request
from collections.abc import Iterator
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from typing import ClassVar
from unittest.mock import patch

import pytest
from tests.tools.test_packs import sources as fixtures
from tools.dictionaries import packs, sources


class Italian:
    def __init__(self, root: Path, url: str, monkeypatch: pytest.MonkeyPatch):
        upstream = fixtures(root / "fixtures")
        self.body = upstream["kaikki-it"].read_bytes()
        self.cache = root / "sources"
        self.cache.mkdir()
        self.path = self.cache / "it.gz"
        self.args = ["it", "--sources", str(self.cache), "--out", str(root / "out")]
        pack = packs.PACKS["it"]
        pin = replace(
            pack.sources[0],
            url=url + "?private=query",
            sha256=hashlib.sha256(self.body).hexdigest(),
            filename=self.path.name,
        )
        wheel = upstream["wordfreq"].read_bytes()
        freq = replace(pack.sources[1], sha256=hashlib.sha256(wheel).hexdigest())
        (self.cache / freq.filename).write_bytes(wheel)
        monkeypatch.setitem(packs.PACKS, "it", replace(pack, sources=(pin, freq)))
        registry = root / "registry"
        registry.mkdir()
        monkeypatch.setattr(packs, "REGISTRY", registry)
        self.timeouts: list[float | None] = []
        self.requests: list[str | None] = []
        self.before: list[str] = []
        self.replies = ["stall", "stall"]
        self.sent: list[int] = []
        self.ranges: list[str | None] = []
        self.cut = len(self.body) // 2
        self.bytes_per_second = 0
        self.received = 0

    def pace(self, seconds: int, rate: int = 4096) -> None:
        # Gzip permits trailing zero padding. Keep a valid, pinned pack input.
        self.body = self.body.ljust(seconds * rate, b"\0")
        pack = packs.PACKS["it"]
        pin = replace(pack.sources[0], sha256=hashlib.sha256(self.body).hexdigest())
        packs.PACKS["it"] = replace(pack, sources=(pin, pack.sources[1]))
        self.bytes_per_second = rate

    def clock(self) -> float:
        return self.received / self.bytes_per_second


@pytest.fixture
def italian(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str]
) -> Iterator[Italian]:
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args: object) -> None:
            pass

        def do_GET(self) -> None:
            n = len(job.requests)
            job.requests.append(self.headers.get("User-Agent"))
            job.ranges.append(self.headers.get("Range"))
            reply = job.replies[n] if n < len(job.replies) else "unexpected"
            if reply in ("404", "503", "unexpected"):
                self.send_error(503 if reply == "503" else 404, "private=message")
                return
            if reply in ("cut", "resume", "wrong-offset", "corrupt"):
                total = len(job.body)
                offset = job.cut if job.ranges[-1] else 0
                self.send_response(206 if offset else 200)
                self.send_header("Accept-Ranges", "bytes")
                self.send_header("Content-Length", str(total - offset))
                if offset:
                    start = offset + int(reply == "wrong-offset")
                    self.send_header(
                        "Content-Range", f"bytes {start}-{total - 1}/{total}"
                    )
                self.end_headers()
                data = job.body[offset:]
                if reply == "cut":
                    data = data[: job.cut]
                elif reply == "corrupt":
                    data = data[:-1] + b"!"
                self.wfile.write(data)
                return
            self.send_response(200)
            self.end_headers()
            if reply == "ok":
                self.wfile.write(job.body)
            elif reply == "bad":
                self.wfile.write(b"wrong")
            elif reply == "stall":
                self.wfile.write(b"partial" * 1024)
                job.before.append(capfd.readouterr().out)
                # Wait for the client to give up. Even unbounded clients see EOF.
                self.connection.settimeout(3)
                self.connection.recv(1)
            else:
                job.sent.append(0)
                for _ in range(100):
                    try:
                        self.wfile.write(b"x")
                    except OSError:
                        break
                    job.sent[n] += 1
                    time.sleep(0.02)

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        url = f"http://127.0.0.1:{server.server_port}/source"
        job = Italian(tmp_path, url, monkeypatch)
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

        def local(request: urllib.request.Request, *, timeout: float | None = None):
            assert request.full_url == url + "?private=query"
            job.timeouts.append(timeout)
            assert len(job.timeouts) <= 2
            response = opener.open(request, timeout=0.4)
            if job.bytes_per_second:
                read = response.read1

                def paced(size: int) -> bytes:
                    # Advance only on real loopback bytes. Limit each read to
                    # four simulated seconds so one read cannot span a window.
                    data = read(min(size, 4 * job.bytes_per_second))
                    job.received += len(data)
                    return data

                response.read1 = paced
            return response

        monkeypatch.setattr(urllib.request, "urlopen", local)
        thread = Thread(target=server.serve_forever, args=(0.02,), daemon=True)
        thread.start()
        try:
            yield job
        finally:
            server.shutdown()
            thread.join(timeout=3)


def test_slow_steady_download_finishes(italian: Italian) -> None:
    italian.pace(480)
    italian.replies = ["ok"]
    with patch.object(sources, "monotonic", italian.clock):
        packs.main(italian.args)
    assert italian.received == 480 * 4096
    assert italian.path.read_bytes() == italian.body
    assert italian.requests == ["polyglotic-build"]


def test_download_stall_names_reason(
    italian: Italian, capfd: pytest.CaptureFixture[str]
) -> None:
    italian.pace(180, rate=16)
    italian.replies = ["ok", "ok"]
    with (
        patch.object(sources, "monotonic", italian.clock),
        pytest.raises(TimeoutError) as failure,
    ):
        packs.main(italian.args)
    log = capfd.readouterr().out + str(failure.value)
    assert "stall" in str(failure.value).lower()
    assert "private" not in log and "http://" not in log
    assert len(italian.requests) == 2
    assert 120 <= italian.clock() <= 144
    assert not list(italian.cache.glob("it.gz*"))


def test_cut_download_resumes_verified_bytes(italian: Italian) -> None:
    italian.path.with_suffix(".gz.part").write_bytes(b"stale")
    italian.replies = ["cut", "resume"]
    packs.main(italian.args)
    assert italian.ranges == [None, f"bytes={italian.cut}-"]
    assert italian.path.read_bytes() == italian.body
    assert not italian.path.with_suffix(".gz.part").exists()
    packs.main(italian.args)
    assert len(italian.requests) == 2


def test_ignored_range_restarts_cleanly(italian: Italian) -> None:
    italian.replies = ["cut", "ok"]
    packs.main(italian.args)
    assert italian.ranges == [None, f"bytes={italian.cut}-"]
    assert italian.path.read_bytes() == italian.body
    assert not italian.path.with_suffix(".gz.part").exists()


def test_source_budget_spans_retries(italian: Italian) -> None:
    italian.pace(1280)
    italian.cut = 1180 * 4096
    italian.replies = ["cut", "resume"]
    with (
        patch.object(sources, "monotonic", italian.clock),
        pytest.raises(TimeoutError, match="budget"),
    ):
        packs.main(italian.args)
    assert italian.ranges == [None, f"bytes={italian.cut}-"]
    assert 1200 <= italian.clock() <= 1212
    assert not list(italian.cache.glob("it.gz*"))


def test_wrong_resume_offset_is_rejected(italian: Italian) -> None:
    italian.replies = ["cut", "wrong-offset"]
    with pytest.raises(OSError, match="kaikki-it"):
        packs.main(italian.args)
    assert italian.ranges == [None, f"bytes={italian.cut}-"]
    assert not list(italian.cache.glob("it.gz*"))


def test_corrupt_resume_quarantines_the_whole_file(italian: Italian) -> None:
    italian.replies = ["cut", "corrupt"]
    with pytest.raises(sources.ChecksumError):
        packs.main(italian.args)
    assert italian.ranges == [None, f"bytes={italian.cut}-"]
    assert italian.path.with_suffix(".gz.bad").read_bytes() == italian.body[:-1] + b"!"
    assert not italian.path.exists()
    assert not italian.path.with_suffix(".gz.part").exists()


def test_stalled_source_stops_after_bounded_attempts(
    italian: Italian, capfd: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(TimeoutError) as failure:
        packs.main(italian.args)
    assert italian.timeouts == [30, 30]
    assert italian.requests == ["polyglotic-build"] * 2
    assert "kaikki-it attempt 1/2" in italian.before[0]
    assert "kaikki-it attempt 2/2" in italian.before[1]
    log = "".join(italian.before) + capfd.readouterr().out
    assert log.count("failed after ") == 2
    assert "private" not in log + str(failure.value)
    assert "kaikki-it" in str(failure.value) and "2" in str(failure.value)
    assert not list(italian.cache.glob("it.gz*"))


def test_trickling_source_cannot_hold_a_read_forever(italian: Italian) -> None:
    now = 0
    reads: list[int] = []

    class Drip(io.BytesIO):
        status = 200
        headers: ClassVar[dict[str, str]] = {}

        def read(self, size: int | None = -1, /) -> bytes:
            nonlocal now
            assert size is not None and 0 < size <= 1 << 20
            reads[-1] += 1
            assert reads[-1] <= 3, "elapsed deadline missed"
            now += 21  # inside the idle timeout, still only one byte per read
            return b"x"

        read1 = read

    def drip(*args: object, **kwargs: object) -> Drip:
        reads.append(0)
        assert len(reads) <= 2
        return Drip()

    with (
        patch.object(sources, "monotonic", lambda: now, create=True),
        patch.object(urllib.request, "urlopen", drip),
        pytest.raises(TimeoutError, match="kaikki-it"),
    ):
        packs.main(italian.args)
    assert reads == [3, 3]
    assert not list(italian.cache.glob("it.gz*"))

    # On a real socket a filling read never returns before this server's EOF.
    italian.replies = ["drip", "drip"]
    with (
        patch.object(sources, "monotonic", lambda: time.monotonic() * 200),
        pytest.raises(TimeoutError, match="kaikki-it"),
    ):
        packs.main(italian.args)
    assert len(italian.sent) == 2
    assert all(1 < count < 100 for count in italian.sent)
    assert not list(italian.cache.glob("it.gz*"))


def test_retry_restarts_the_source_cleanly(
    italian: Italian, capfd: pytest.CaptureFixture[str]
) -> None:
    italian.replies = ["stall", "ok"]
    packs.main(italian.args)
    assert italian.path.read_bytes() == italian.body
    assert not italian.path.with_suffix(".gz.part").exists()
    assert "completed after " in capfd.readouterr().out
    packs.main(italian.args)
    assert len(italian.requests) == 2
    italian.path.write_bytes(b"corrupt")
    with pytest.raises(sources.ChecksumError):
        packs.main(italian.args)
    assert italian.path.with_suffix(".gz.bad").read_bytes() == b"corrupt"
    assert len(italian.timeouts) == 2


def test_only_transient_failures_are_retried(italian: Italian) -> None:
    italian.replies = ["503", "bad"]
    with pytest.raises(sources.ChecksumError):
        packs.main(italian.args)
    assert italian.path.with_suffix(".gz.bad").read_bytes() == b"wrong"
    assert len(italian.timeouts) == 2
    italian.timeouts.clear()
    italian.requests.clear()
    italian.replies = ["bad", "ok"]
    with pytest.raises(sources.ChecksumError):
        packs.main(italian.args)
    assert len(italian.timeouts) == 1


def test_permanent_failure_stops_immediately(
    italian: Italian, capfd: pytest.CaptureFixture[str]
) -> None:
    italian.replies = ["404"]
    with pytest.raises(OSError, match="kaikki-it.*404") as failure:
        packs.main(italian.args)
    assert len(italian.timeouts) == 1
    assert "private" not in capfd.readouterr().out + str(failure.value)
