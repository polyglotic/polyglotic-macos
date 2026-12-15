"""The incoming session dispatch's observable contract, independent of its shape."""

import asyncio
import dataclasses
import json
from collections.abc import Callable, Coroutine
from typing import Any, cast

import pytest
from tests.fake_server import FakeServer, caption_for, wait_until
from tests.fakes import MemoryCredentialStore
from tests.test_protocol import example
from tests.test_session import (
    SETTINGS,
    SIGNED_IN,
    Harness,
    Listener,
    Speech,
    finished,
)
from websockets.asyncio.client import ClientConnection
from websockets.asyncio.server import ServerConnection
from websockets.exceptions import ConnectionClosedError
from websockets.frames import Close

from polyglotic_desktop.connection import protocol
from polyglotic_desktop.connection.app import AppInfo
from polyglotic_desktop.connection.session import ListeningSession
from polyglotic_desktop.core.listening.captions import CaptionUpdate
from polyglotic_desktop.core.listening.recheck import RecheckResult
from polyglotic_desktop.core.listening.timing import CaptionId


class TraceListener(Listener):
    def __init__(self) -> None:
        super().__init__()
        self.trace: list[tuple[Any, ...]] = []

    def caption_updated(self, update: CaptionUpdate) -> None:
        clauses = tuple(
            (
                clause.original,
                tuple(sorted(clause.translations.items())),
                tuple(sorted(clause.written_in.items())),
            )
            for clause in update.clauses
        )
        self.trace.append(
            ("caption_updated", update.caption_id, update.kind.value, clauses)
        )

    def pace_changed(self, interval: float | None) -> None:
        self.trace.append(("pace_changed", interval))

    def minutes_changed(self, used: float, left: float | None) -> None:
        self.trace.append(("minutes_changed", used, left))

    def allowance_changed(
        self, allowance: protocol.AllowanceUpdate | protocol.AllowanceExhausted
    ) -> None:
        self.trace.append(("allowance_changed", allowance.allowance_percent))

    def notice(self, code: str) -> None:
        self.trace.append(("notice", code))

    def plan_changed(self, plan: protocol.PlanState) -> None:
        self.trace.append(("plan_changed", plan.status))

    def maintenance_changed(self, window: object | None) -> None:
        self.trace.append(("maintenance_changed", window is not None))

    def rechecked(self, result: RecheckResult) -> None:
        self.trace.append(("rechecked", result.caption_id, result.outcome.value))

    def caption_failed(self) -> None:
        self.trace.append(("caption_failed",))

    def caption_dropped(self, caption_id: CaptionId) -> None:
        self.trace.append(("caption_dropped", caption_id))


class Peer:
    def __init__(self, messages: list[str], *, disconnect: bool = False) -> None:
        self.messages = messages
        self.disconnect = disconnect
        self.reads = 0

    async def recv(self) -> str:
        if not self.messages:
            assert self.disconnect
            raise ConnectionClosedError(Close(1011, "synthetic"), None)
        self.reads += 1
        return self.messages.pop(0)


def make_session(listener: TraceListener) -> ListeningSession:
    settings = dataclasses.replace(SETTINGS, live_translation=True)
    session = ListeningSession(
        "http://localhost",
        MemoryCredentialStore(SIGNED_IN),
        AppInfo("0.1.0", "windows-11"),
        settings,
        Speech().take,
        listener,
    )
    session._live_translation = True
    return session


def wire(name: str) -> str:
    return json.dumps(example(name))


async def receive_without_queued_work(session: ListeningSession, peer: Peer) -> None:
    current = asyncio.current_task()
    before = {task for task in asyncio.all_tasks() if task is not current}
    await session._receive(cast(ClientConnection, peer))
    assert {task for task in asyncio.all_tasks() if task is not current} == before


@pytest.mark.parametrize("copies", [1, 2])
def test_mixed_stream_has_exact_callbacks_and_linear_work(
    monkeypatch: pytest.MonkeyPatch, copies: int
) -> None:
    listener = TraceListener()
    session = make_session(listener)
    exchange = TraceExchange(listener.trace)
    session._exchange = cast(Any, exchange)
    session._wake = asyncio.Event()
    pace = example("pace")
    batch = [
        wire("caption_update.live.trace"),
        wire("live_translation"),
        wire("caption_update.finished"),
        json.dumps(pace),
        wire("minutes"),
        wire("allowance_update"),
        wire("notice"),
        wire("plan.ending"),
        wire("maintenance.cleared"),
        wire("limit_reached"),
        wire("recheck_result"),
        wire("received"),
        wire("learning_state"),
        wire("learning_deleted"),
        wire("error"),
        '{"type":"future_message","safe":true}',
        "not json",
    ]
    terminal = wire("allowance_exhausted")
    peer = Peer(batch * copies + [terminal, wire("notice.server_restarting")])
    decoded = 0
    tasks_created = 0
    real_decode: Callable[[str | bytes], protocol.Message | None] = protocol.decode
    real_create_task = asyncio.create_task

    def counted(data: str | bytes) -> protocol.Message | None:
        nonlocal decoded
        decoded += 1
        return real_decode(data)

    monkeypatch.setattr(protocol, "decode", counted)

    def counted_create_task(
        coroutine: Coroutine[Any, Any, Any], *, name: str | None = None
    ) -> asyncio.Task[Any]:
        nonlocal tasks_created
        tasks_created += 1
        return real_create_task(coroutine, name=name)

    monkeypatch.setattr(asyncio, "create_task", counted_create_task)
    asyncio.run(receive_without_queued_work(session, peer))
    caption_id = "6f1d2c3b-4a5e-4f60-8b7c-9d0e1f2a3b4c"
    expected_batch = [
        (
            "caption_updated",
            caption_id,
            "live",
            (("你好，今天天气", (("en", "Hello, today's weather"),), ()),),
        ),
        (
            "caption_updated",
            caption_id,
            "live",
            (
                (
                    "你好，今天天气",
                    (("en", "Hello, today's weather"),),
                    (("en", "en"),),
                ),
            ),
        ),
        (
            "caption_updated",
            caption_id,
            "finished",
            (
                (
                    "你好，今天天气很好。",
                    (("en", "Hello, the weather is nice today."),),
                    (),
                ),
            ),
        ),
        ("pace_changed", pace["live_interval_min"]),
        ("minutes_changed", 42.5, None),
        ("allowance_changed", 72),
        ("notice", "translator_warming_up"),
        ("plan_changed", "ending"),
        ("plan_changed", "ended"),
        ("rechecked", caption_id, "checked"),
        ("exchange", "received"),
        ("exchange", "learning_state"),
        ("exchange", "learning_deleted"),
        ("caption_dropped", caption_id),
        ("exchange", "error"),
    ]
    assert listener.trace == expected_batch * copies + [("allowance_changed", 0)]
    assert (decoded, peer.reads, tasks_created) == (
        len(batch) * copies + 1,
        len(batch) * copies + 1,
        0,
    )
    assert len(peer.messages) == 1  # nothing after the terminal message leaks through


def test_disconnect_keeps_unanswered_speech_for_recovery() -> None:
    listener = TraceListener()
    session = make_session(listener)
    session.unanswered.sending("waiting", (), b"safe synthetic speech")
    peer = Peer([], disconnect=True)

    asyncio.run(receive_without_queued_work(session, peer))

    assert session._closed_with == 1011
    assert session.unanswered.to_send_again() == [b"safe synthetic speech"]
    assert listener.trace == []


class TraceExchange:
    def __init__(self, trace: list[tuple[Any, ...]]) -> None:
        self.trace = trace

    def heard(self, message: protocol.Message) -> None:
        self.trace.append(("exchange", cast(Any, message).type))


def test_translation_callback_cannot_be_replaced_by_duplicate_original() -> None:
    listener = TraceListener()
    session = make_session(listener)
    peer = Peer(
        [
            wire("caption_update.live.trace"),
            wire("live_translation"),
            wire("allowance_exhausted"),
        ]
    )
    original_callback = listener.caption_updated
    first_update: CaptionUpdate | None = None

    def duplicate_original(update: CaptionUpdate) -> None:
        nonlocal first_update
        if first_update is None:
            first_update = update
        original_callback(first_update)

    listener.caption_updated = duplicate_original  # type: ignore[method-assign]
    asyncio.run(receive_without_queued_work(session, peer))

    assert len(listener.trace) == 3
    expected_translation = (
        "caption_updated",
        "6f1d2c3b-4a5e-4f60-8b7c-9d0e1f2a3b4c",
        "live",
        (
            (
                "你好，今天天气",
                (("en", "Hello, today's weather"),),
                (("en", "en"),),
            ),
        ),
    )
    assert listener.trace[1] != expected_translation
    assert listener.trace[1] == listener.trace[0]


@pytest.mark.parametrize(
    "terminal_name",
    ["allowance_exhausted", "registration_required", "cross_border_consent_required"],
)
def test_every_terminal_family_stops_before_the_next_message(
    terminal_name: str,
) -> None:
    listener = TraceListener()
    session = make_session(listener)
    peer = Peer([wire(terminal_name), wire("notice.server_restarting")])

    asyncio.run(receive_without_queued_work(session, peer))

    assert session._terminal is not None and session._terminal.type == terminal_name
    assert peer.reads == 1 and len(peer.messages) == 1
    assert not any(event[0] == "notice" for event in listener.trace)


async def recover_then_stop(server: FakeServer, websocket: ServerConnection) -> None:
    await websocket.send(json.dumps(server.welcome))
    async for data in websocket:
        message = server.record(data)
        if isinstance(message, protocol.SpeechHeader):
            await websocket.send(json.dumps(caption_for(message)))
            await websocket.send(json.dumps(example("allowance_exhausted")))
            await websocket.send(json.dumps(example("notice.server_restarting")))
            return
        for answer in server.answers(message):
            await websocket.send(json.dumps(answer))


async def drop_after_speech(server: FakeServer, websocket: ServerConnection) -> None:
    await websocket.send(json.dumps(server.welcome))
    async for data in websocket:
        if isinstance(server.record(data), protocol.SpeechHeader):
            await websocket.close(1011)
            return


@pytest.mark.parametrize("live_translation", [False, True])
def test_public_server_recovery_resends_once_and_honours_terminal_boundary(
    live_translation: bool,
) -> None:
    server = FakeServer()
    server.script = [drop_after_speech, recover_then_stop]
    try:
        harness = Harness(server)
        harness.session.change_settings(
            dataclasses.replace(SETTINGS, live_translation=live_translation)
        )
        with harness as app:
            wait_until(app.listener.listening)
            app.speech.put(finished("c1"), b"OggS synthetic finished")
            app.session.speech_ready()
            wait_until(lambda: app.listener.allowances == [(0, 1)], timeout=5)
        assert len(server.speech) == 2
        (original_header, original_audio), (resent_header, resent_audio) = server.speech
        # A reconnect numbers the repeated frame again when live translation is
        # enabled. Every other header field, and the complete payload, must be
        # identical: source and speech timing are part of the resend contract.
        assert original_header.seq is not None and resent_header.seq is not None
        if live_translation:
            assert resent_header.seq > original_header.seq
        else:
            assert resent_header.seq == original_header.seq
        assert (
            resent_header.model_copy(update={"seq": original_header.seq})
            == original_header
        )
        assert resent_audio == original_audio == b"OggS synthetic finished"
        assert server.types().count("speech") == 2
        assert [caption.caption_id for caption in app.listener.captions] == ["c1"]
        assert app.listener.notices == []
        assert app.session._terminal is not None
        assert app.session._terminal.type == "allowance_exhausted"
    finally:
        server.stop()
