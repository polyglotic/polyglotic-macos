"""A problem report's facts on any OS (polyglotic-hq 515): main took the
audio devices from Windows' own module, which on a Mac fails while it
loads (AttributeError: ctypes has no WinDLL) - uncaught, so a tester's
Report a problem from a caption window's strip never opened on GitHub's
Mac. The devices now come from the OS's own adapter."""

import importlib.abc
import json
import sys
import tempfile
from pathlib import Path
from typing import Any

import pytest

from polyglotic_desktop.connection.app import AppInfo
from polyglotic_desktop.connection.problem_reports import request_body
from polyglotic_desktop.core.listening.problem_report import SpeechPart
from polyglotic_desktop.core.listening.recent_speech import HeldSpeech
from polyglotic_desktop.core.listening.sources import SourceId
from polyglotic_desktop.core.listening.timing import CaptionId
from polyglotic_desktop.main import (
    device_facts,
    log_with_timelines,
    report_facts,
    submit_report_dialog,
)
from polyglotic_desktop.perf.trace import Tracer, Unheard, speech_key
from polyglotic_desktop.ports.capture import SoundDevice, SoundDevices, SourceCategory
from polyglotic_desktop.ports.problem_reports import ProblemReport

WINDOWS_DEVICES = "polyglotic_desktop.platform.windows.devices"


class LoadsAsOnAMac(importlib.abc.MetaPathFinder):
    """Windows' devices module failing as it does on a Mac."""

    def find_spec(self, name: str, path: object, target: object = None) -> None:
        if name == WINDOWS_DEVICES:
            raise AttributeError("module 'ctypes' has no attribute 'WinDLL'")


def test_the_facts_never_load_windows_own_devices(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delitem(sys.modules, WINDOWS_DEVICES, raising=False)
    monkeypatch.setattr(sys, "meta_path", [LoadsAsOnAMac(), *sys.meta_path])
    app = AppInfo.this_app("macOS", "26.0")
    mac = SoundDevices(
        (SoundDevice("AVIODevice 2", "MacBook Pro Speakers"),),
        (SoundDevice("AVIODevice", "MacBook Pro Microphone"),),
        "AVIODevice 2",
        "AVIODevice",
    )
    facts = report_facts(app, "macos-arm64-alpha", [], None, lambda: mac)
    assert facts["audio_devices"] == {
        "output": {
            "default": "MacBook Pro Speakers",
            "active": ["MacBook Pro Speakers"],
        },
        "input": {
            "default": "MacBook Pro Microphone",
            "active": ["MacBook Pro Microphone"],
        },
    }


def test_devices_that_cant_be_listed_never_stop_a_report() -> None:
    def fails() -> SoundDevices:
        raise AttributeError("no Core Audio")

    assert device_facts(fails) == {"unavailable": "AttributeError"}
    assert device_facts(None) == {"unavailable": "not asked"}
    assert device_facts(SoundDevices)["output"] == {"default": None, "active": []}


def test_crostini_kind_is_available_in_app_and_report_facts() -> None:
    app = AppInfo.this_app("linux-6", "13", platform_kind="crostini")
    assert app.platform_kind == "crostini"
    os_facts = report_facts(app, app.channel, [])["windows"]
    assert isinstance(os_facts, dict) and os_facts["platform_kind"] == "crostini"


def test_a_reports_sources_name_a_call_app_as_other() -> None:
    """A problem report's facts send a call app's category as `other`, as
    every message does (polyglotic-hq DECISIONS.md #279): the app doesn't
    know about calls."""
    app = AppInfo.this_app("linux-6", "13")
    speech = [
        SpeechPart(SourceId("app-1"), SourceCategory.CALL, ()),
        SpeechPart(SourceId("app-2"), SourceCategory.VIDEO, ()),
    ]
    assert report_facts(app, app.channel, speech)["sources"] == [
        {"id": "app-1", "category": "other"},
        {"id": "app-2", "category": "video"},
    ]


def held(source: str, category: SourceCategory) -> SpeechPart:
    clip = HeldSpeech(
        CaptionId("0a1b2c3d-4e5f-4a6b-8c7d-000000000001"),
        SourceId(source),
        category,
        10.0,
        12.5,
        b"OggS" + bytes(64),
    )
    return SpeechPart(SourceId(source), category, (clip,))


def sent_report_body(speech: list[SpeechPart]) -> dict[str, Any]:
    """A tester's problem report with every source's speech ticked, through
    the dialog's Send (`main.submit_report_dialog`), as the request body
    `connection.problem_reports.request_body` makes of it."""
    sent: list[ProblemReport] = []
    app = AppInfo.this_app("linux-6", "13")
    submit_report_dialog(
        "problem",
        "Captions are wrong.",
        frozenset(f"speech:{part.source_id}" for part in speech),
        app,
        "sess-1",
        tester=True,
        waiting_reports=None,  # type: ignore[arg-type]  # a tester's report skips it
        send_feedback=lambda: None,
        send_problem=sent.append,
        speech=speech,
    )
    (report,) = sent
    body: dict[str, Any] = json.loads(request_body(report))
    return body


def test_a_reports_speech_names_a_call_app_as_other() -> None:
    """A report with a call app's speech ticked sends each clip's category
    as `other`, as the report's facts do (polyglotic-hq DECISIONS.md #279):
    `call` is nowhere in the request body."""
    body = sent_report_body(
        [held("app-1", SourceCategory.CALL), held("app-2", SourceCategory.VIDEO)]
    )
    assert [(s["source_id"], s["category"]) for s in body["speech"]] == [
        ("app-1", "other"),
        ("app-2", "video"),
    ]
    assert '"call"' not in json.dumps(body)


def reported_timelines_with_a_call(folder: Path) -> list[list[Any]]:
    """A tester's report's log part, as `main` builds it (`log_with_timelines`
    over `trace.tracer().recent()`), after a call app's sent speech that
    went unanswered and a stretch of its sound without speech, recorded on
    a real Tracer as `connection.session` and the speech pipeline record
    them: the timeline rows it sends."""
    now = 10.0
    tracer = Tracer(clock=lambda: now)
    call = SourceCategory.CALL.value
    seq = tracer.sending(
        speech_key("0a1b2c3d-0000", "finished", None, 2.0), call, 2.0, now
    )
    tracer.dropped(seq, "error")
    tracer.unheard(1, Unheard(call, 4.0, 8.0, (-40, -30, -20), 0, None, "quiet"))
    log = log_with_timelines(folder, tracer.recent()) or ""
    return [json.loads(line) for line in log.splitlines() if line.startswith("[")]


def test_a_reports_timelines_name_a_call_app_as_other() -> None:
    """The caption timelines in a tester's report's log part carry each
    record's source as it leaves the app: a call app's as `other`, `call`
    nowhere (polyglotic-hq DECISIONS.md #279). The local trace keeps `call`."""
    with tempfile.TemporaryDirectory() as folder:
        rows = reported_timelines_with_a_call(Path(folder))
    assert len(rows) == 2  # the dropped speech and the sound without speech
    assert all("other" in row for row in rows)
    assert not any("call" in row for row in rows)
