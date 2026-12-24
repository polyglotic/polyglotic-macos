"""Sending problem reports: `POST /v1/problem-reports` (protocol.md, Problem reports).

"Report a problem" for alpha testers. Like feedback (`connection.feedback`),
plain HTTP from the standard library on a thread of its own, so it works
when no listening session can open - and so nothing here ever runs on the
interface's thread: `ProblemReportSender.keep_and_send` builds the request
(base64 of the audio, a few hundred KB a source), keeps it on disk, then
sends what waits, one at a time.

What the server answers decides what happens to a report:
- **kept** (`202`): forgotten here;
- **refused for good** (`400`, `403` - captions or audio from outside the
  alpha -, `413`): forgotten, and the tester told;
- **anything else** - unreachable, busy (`429`), an older server without
  the endpoint (`404`), the token refused (`401`), a server error: kept,
  and tried again later. Sending stops at the first such answer.

Nothing a report holds is ever logged or put in an error.
"""

import base64
import logging
from concurrent.futures import Future

from polyglotic_desktop.connection import protocol
from polyglotic_desktop.connection.feedback import (
    TIMEOUT_SEC,
    Outcome,
    _json_request,
    _post_report,
    _ReportSender,
)
from polyglotic_desktop.ports.problem_reports import ProblemReport

REFUSED_FOR_GOOD = (400, 403, 413)
log = logging.getLogger(__name__)


def request_body(report: ProblemReport) -> bytes:
    """The report as protocol.md's request body. ProtocolError for one the
    protocol can't carry (e.g. text over the limit): never sendable."""
    message = protocol.validate(
        protocol.ProblemReportRequest,
        {
            "id": report.id,
            "at": report.at,
            "text": report.text,
            "app_version": report.app_version,
            "os": report.os,
            "os_version": report.os_version,
            "session_id": report.session_id,
            "log": report.log,
            "settings": report.settings,
            "facts": report.facts,
            "captions": report.captions,
            "speech": [
                {
                    "caption_id": s.caption_id,
                    "source_id": s.source_id,
                    "category": s.category,
                    "speech_start": round(s.speech_start, 3),
                    "speech_end": round(s.speech_end, 3),
                    "codec": "ogg_opus",
                    "data": base64.b64encode(s.audio).decode("ascii"),
                }
                for s in report.speech
            ]
            or None,
        },
    )
    return protocol.encode(message).encode("utf-8")


def send_problem_report(
    server: str, token: str, body: bytes, timeout: float = TIMEOUT_SEC * 4
) -> Outcome:
    """Sends one report's body to `server`. ValueError for a plain
    `http://` address to another machine (connection/addresses.py)."""
    return _post_report(
        _json_request(server, "/v1/problem-reports", token, body),
        protocol.ProblemReportResponse,
        REFUSED_FOR_GOOD,
        timeout,
        "problem report",
        log,
    )


class ProblemReportSender(_ReportSender[tuple[str, bytes], str, bytes]):
    """Keeps and sends problem reports on a thread of its own, one call at a
    time. `on_outcome(report_id, outcome)` is called on that thread for
    each report tried (and `REFUSED` for one that can't be built)."""

    THREAD_NAME = "problem-reports"
    DEFAULT_SEND = staticmethod(send_problem_report)

    def _unpack(self, item: tuple[str, bytes]) -> tuple[str, str, bytes]:
        return item[0], item[0], item[1]

    def keep_and_send(self, report: ProblemReport) -> "Future[None]":
        """Builds the report's request and keeps it, then sends what waits -
        all off the caller's thread."""
        return self._worker.submit(self._keep_and_send, report)

    def _keep_and_send(self, report: ProblemReport) -> None:
        try:
            body = request_body(report)
        except protocol.ProtocolError:
            self._tell(report.id, Outcome.REFUSED)
            return
        self.waiting.add(report.id, body)
        log.info("a problem report kept to send (%d KiB)", len(body) // 1024)
        self._send_all()
