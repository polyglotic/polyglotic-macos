"""Sending feedback: `POST /v1/feedback` (protocol.md, Feedback), and sending again what waits.

A report the user sends is kept (`WaitingReports`) before anything is
tried, then `FeedbackSender` sends what waits, one at a time, on a thread
of its own - plain HTTP from the standard library, like signing in, so it
works when no listening session can open (that may be the problem being
reported). With the device token as `Authorization: Bearer ...`; with no
token yet, reports wait until the user signs in.

What the server answers decides what happens to a report:
- **stored** (`202`): forgotten here;
- **refused for good** (`400`, `413`: it would be refused every time):
  forgotten, and the user told;
- **anything else** - unreachable, busy (`429`), the token refused (`401`,
  sign in again), a server error: kept, and tried again later (`main`
  asks every `RETRY_EVERY_SEC`, and at start). Sending stops at the first
  such answer: the rest would get the same.

Nothing a report holds - its text, reply address or log - is ever logged
or put in an error.
"""

import json
import logging
import urllib.error
import urllib.request
from collections.abc import Callable, Sequence
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import asdict
from enum import StrEnum
from typing import Any, ClassVar

from polyglotic_desktop.connection import protocol, tls
from polyglotic_desktop.connection.addresses import server_address
from polyglotic_desktop.core.shared.client import USER_AGENT
from polyglotic_desktop.ports.credentials import CredentialStore
from polyglotic_desktop.ports.feedback import Report

TIMEOUT_SEC = 30.0
RETRY_EVERY_SEC = 600
log = logging.getLogger(__name__)


class Outcome(StrEnum):
    SENT = "sent"
    REFUSED = "refused"  # never accepted as it is: forgotten
    WAITING = "waiting"  # kept, to try again later


def _json_request(
    server: str, path: str, token: str, body: bytes
) -> urllib.request.Request:
    return urllib.request.Request(
        f"{server_address(server)}{path}",
        data=body,
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {token}",
            "User-Agent": USER_AGENT,
        },
        method="POST",
    )


def _post_report(
    request: urllib.request.Request,
    response_model: type[protocol.Message],
    refused: tuple[int, ...],
    timeout: float,
    label: str,
    logger: logging.Logger,
) -> Outcome:
    try:
        with tls.urlopen(request, timeout) as response:
            protocol.validate(response_model, json.load(response))
    except urllib.error.HTTPError as error:
        if error.code in refused:
            logger.warning("a %s was refused by the server (%d)", label, error.code)
            return Outcome.REFUSED
        logger.info("a %s waits: the server answered %d", label, error.code)
        return Outcome.WAITING
    except (urllib.error.URLError, OSError) as error:
        logger.info(
            "a %s waits: the server couldn't be reached (%s)",
            label,
            type(error).__name__,
        )
        return Outcome.WAITING
    except (ValueError, protocol.ProtocolError):
        logger.info("a %s waits: the server's answer couldn't be read", label)
        return Outcome.WAITING
    return Outcome.SENT


def send_report(
    server: str, token: str, report: Report, timeout: float = TIMEOUT_SEC
) -> Outcome:
    """Sends one report to `server` (`https://<host>`, or a local test
    server). ValueError for a plain `http://` address to another machine:
    the token would travel in the clear (connection/addresses.py); also
    ProtocolError for a report the protocol can't carry - caught by
    `FeedbackSender`, which forgets it."""
    return _post_report(
        report_request(server, token, report),
        protocol.FeedbackResponse,
        (400, 413),
        timeout,
        "report",
        log,
    )


def report_request(server: str, token: str, report: Report) -> urllib.request.Request:
    """The request that sends `report` (`send_report`'s; and the release
    check's, with a token that's no one's)."""
    body = protocol.encode(protocol.validate(protocol.FeedbackRequest, asdict(report)))
    return _json_request(server, "/v1/feedback", token, body.encode("utf-8"))


class _ReportSender[Item, Target, Payload]:
    """Shared single-worker sender loop for waiting feedback and problem reports."""

    THREAD_NAME: ClassVar[str]
    DEFAULT_SEND: ClassVar[Callable[..., Outcome]]

    def __init__(
        self,
        server: str,
        credentials: CredentialStore,
        waiting: Any,
        on_outcome: Callable[[Target, Outcome], None] | None = None,
        send: Callable[[str, str, Payload], Outcome] | None = None,
    ) -> None:
        self.server, self.credentials, self.waiting = server, credentials, waiting
        self.on_outcome = on_outcome
        self._send = self.DEFAULT_SEND if send is None else send
        self._worker = ThreadPoolExecutor(1, thread_name_prefix=self.THREAD_NAME)

    def send_waiting(self) -> "Future[None]":
        """Tries every waiting report, oldest first, off the caller's thread."""
        return self._worker.submit(self._send_all)

    def _unpack(self, item: Item) -> tuple[str, Target, Payload]:
        raise NotImplementedError

    def _send_all(self) -> None:
        saved = self.credentials.load()
        if saved is None:
            return  # sent once the user signs in
        items: Sequence[Item] = self.waiting.waiting()
        for item in items:
            report_id, target, payload = self._unpack(item)
            try:
                outcome = self._send(self.server, saved.device_token, payload)
            except protocol.ProtocolError:  # e.g. text over the limit: never sendable
                outcome = Outcome.REFUSED
            except ValueError:  # an address the token mustn't go to
                outcome = Outcome.WAITING
            if outcome is not Outcome.WAITING:
                self.waiting.remove(report_id)
            self._tell(target, outcome)
            if outcome is Outcome.WAITING:
                return

    def _tell(self, target: Target, outcome: Outcome) -> None:
        if self.on_outcome is not None:
            self.on_outcome(target, outcome)

    def close(self) -> None:
        self._worker.shutdown(wait=False, cancel_futures=True)


class FeedbackSender(_ReportSender[Report, Report, Report]):
    """Sends the waiting reports on a thread of its own, one call at a
    time. `on_outcome(report, outcome)` is called on that thread for each
    report tried."""

    THREAD_NAME = "feedback"
    DEFAULT_SEND = staticmethod(send_report)

    def _unpack(self, item: Report) -> tuple[str, Report, Report]:
        return item.id, item, item
