"""The Mac's parity checks: where a caption window is
against a full-screen app, judged from the window list's order; the plan;
and the macOS job running them and keeping what they found."""

from collections.abc import Callable, Iterator
from itertools import count
from pathlib import Path
from unittest.mock import Mock

import pytest
import yaml
from PySide6.QtCore import QPoint, QRect
from PySide6.QtGui import QCursor
from PySide6.QtWidgets import QApplication
from tests.ui_next.test_caption_window import window_of
from tools.macos_full_screen_checks import (
    FAIL,
    PASS,
    UNKNOWN,
    Result,
    Run,
    above,
    exit_code,
    full_screen_verdict,
    plan,
)

from polyglotic_desktop.platform.macos import keys, objc, on_top, window_list
from polyglotic_desktop.platform.macos.window_list import Listed
from tools import macos_full_screen_checks

OURS, TEXTEDIT = 1, 2
BOX = (0.0, 0.0, 10.0, 10.0)


def test_a_caption_window_listed_before_the_full_screen_app_is_above_it() -> None:
    listed = [
        Listed(5, 1000, OURS, BOX),
        Listed(7, 0, TEXTEDIT, BOX),
        Listed(8, 25, 3, BOX),
    ]
    assert above(listed, 5, TEXTEDIT) == (True, True)


def test_listed_after_it_is_below() -> None:
    listed = [Listed(7, 0, TEXTEDIT, BOX), Listed(5, 8, OURS, BOX)]
    assert above(listed, 5, TEXTEDIT) == (True, False)


def test_not_listed_is_not_on_this_space() -> None:
    assert above([Listed(7, 0, TEXTEDIT, BOX)], 5, TEXTEDIT) == (False, False)
    assert above([Listed(5, 1000, OURS, BOX)], 5, TEXTEDIT) == (
        True,
        False,
    )  # no TextEdit


def test_the_verdicts() -> None:
    assert full_screen_verdict(True, True, True, True)[0] == PASS
    assert full_screen_verdict(False, False, True, True)[0] == FAIL
    assert full_screen_verdict(True, True, False, True)[0] == FAIL  # it took the front
    assert full_screen_verdict(True, True, True, False)[0] == UNKNOWN


def test_only_a_fail_fails_the_run() -> None:
    assert exit_code([Result("a", PASS, ""), Result("b", UNKNOWN, "")]) == 0
    assert exit_code([Result("a", FAIL, "")]) == 1


def test_the_plan_names_each_check() -> None:
    names = " ".join(plan())
    for check in (
        "full_screen_qt_only",
        "locked",
        "sign",
        "click",
        "shown_after_full_screen",
        "typed",
        "key_combination",
        "key_alone",
        "escape_cancels",
        "click_elsewhere",
        "accessibility_settings",
    ):
        assert check in names


class _ExternalClick:
    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.run = Run(Path("full-screen.json"))
        self.window = Mock()
        self.popover = self.window.popover
        self.popover.isVisible.return_value = True
        self.popover.frameGeometry.return_value = QRect(0, 0, 20, 20)
        self.popover.close.side_effect = self.close
        self.window.toggle_settings.side_effect = lambda: self.window.keys("mouse")
        self.mac = Mock()
        self.mac.button_held.return_value = False
        mac_keys = keys.MacKeys(self.mac, clock=lambda: 0.0)
        self.adapter = keys._AppKit.__new__(keys._AppKit)
        self.app = Mock()
        clock = Mock()
        clock.monotonic.side_effect = count(0.0, 0.1)
        monkeypatch.setattr(macos_full_screen_checks, "time", clock)
        monkeypatch.setattr(keys, "MacKeys", lambda: mac_keys)
        monkeypatch.setattr(keys.objc, "send", lambda event, *_a, **_kw: event)
        monkeypatch.setattr(QCursor, "pos", lambda: QPoint(175, 175))
        monkeypatch.setattr(macos_full_screen_checks, "_cliclick", lambda: "cliclick")
        monkeypatch.setattr(self.run, "window", self.window, raising=False)
        monkeypatch.setattr(self.run, "qapp", self.app, raising=False)
        monkeypatch.setattr(self.run, "full_screen", Mock())
        monkeypatch.setattr(self.run, "to_front", Mock())
        self.script = Mock(return_value=(True, "100,100,100,100"))
        monkeypatch.setattr(self.run, "script", self.script)
        self.command = Mock()
        monkeypatch.setattr(self.run, "run_quietly", self.command)
        self.until = Mock(wraps=self.run.until)
        monkeypatch.setattr(self.run, "until", self.until)

    def close(self) -> None:
        self.popover.isVisible.return_value = False

    def deliver(self, kind: int = keys.LEFT_DOWN) -> None:
        self.adapter._heard = self.mac.add.call_args.args[0]
        self.adapter._event(kind)

    def poll(self) -> None:
        if self.window.keys("mouse"):
            self.popover.close()

    def held(self) -> None:
        self.mac.button_held.return_value = True
        self.poll()
        self.mac.button_held.return_value = False

    def check(
        self,
        click: Callable[[], None],
        *ticks: Callable[[], None],
        clicked: bool = True,
    ) -> Result:
        def invoke(_args: list[str]) -> tuple[bool, str]:
            click()
            events = iter(ticks)
            self.app.processEvents.side_effect = lambda: next(events, lambda: None)()
            return clicked, ""

        self.command.side_effect = invoke
        self.run.click_elsewhere()
        self.command.assert_called_once_with(["cliclick", "c:175,175"])
        assert [call.args[1] for call in self.until.call_args_list] == [2, 2]
        (result,) = self.run.results
        return result


@pytest.mark.parametrize("monitored", [True, False])
def test_click_elsewhere_requires_the_appkit_mouse_down(
    monkeypatch: pytest.MonkeyPatch, monitored: bool
) -> None:
    attempt = _ExternalClick(monkeypatch)

    def click() -> None:
        if monitored:
            attempt.deliver()
            attempt.poll()
        else:
            attempt.held()

    result = attempt.check(click)
    assert result.facts["monitor_heard_types"] == (
        [keys.LEFT_DOWN] if monitored else []
    )
    assert result.facts["asked_and_true"] == ["mouse"]
    assert result.outcome == (PASS if monitored else FAIL)


def test_dismissal_before_monitor_delivery_still_requires_the_original_click(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    attempt = _ExternalClick(monkeypatch)
    result = attempt.check(attempt.held, lambda: None, attempt.deliver)
    assert result.outcome == PASS
    assert result.facts["monitor_heard_types"] == [keys.LEFT_DOWN]
    assert result.facts["asked_and_true"] == ["mouse"]


def test_monitor_delivery_without_dismissal_still_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    attempt = _ExternalClick(monkeypatch)
    result = attempt.check(attempt.deliver)
    assert result.outcome == FAIL
    assert result.said == "the popover stayed open"
    assert result.facts["monitor_heard_types"] == [keys.LEFT_DOWN]
    attempt.popover.close.assert_called_once_with()


def test_monitor_delivery_before_dismissal_waits_for_both(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    attempt = _ExternalClick(monkeypatch)
    result = attempt.check(attempt.deliver, lambda: None, attempt.poll)
    assert result.outcome == PASS
    assert result.facts["asked_and_true"] == ["mouse"]


def test_prior_left_down_and_unrelated_click_do_not_count(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    attempt = _ExternalClick(monkeypatch)

    def locate_window(*_args: str) -> tuple[bool, str]:
        attempt.deliver()
        return True, "100,100,100,100"

    attempt.script.side_effect = locate_window
    result = attempt.check(lambda: attempt.deliver(keys.RIGHT_DOWN), attempt.poll)
    assert result.outcome == FAIL
    assert result.said == "the global monitor missed the left mouse-down"
    assert result.facts["monitor_heard_types"] == [keys.RIGHT_DOWN]


@pytest.mark.parametrize("clicked", [False, True])
def test_failed_click_or_target_in_popover_is_inconclusive(
    monkeypatch: pytest.MonkeyPatch, clicked: bool
) -> None:
    attempt = _ExternalClick(monkeypatch)
    if clicked:
        attempt.popover.frameGeometry.return_value = QRect(100, 100, 100, 100)
    result = attempt.check(attempt.deliver, attempt.poll, clicked=clicked)
    assert result.outcome == UNKNOWN
    assert result.facts["target_in_popover"] is clicked
    assert result.facts["monitor_heard_types"] == [keys.LEFT_DOWN]


def test_the_macos_job_runs_them_by_default_and_keeps_what_they_found() -> None:
    workflow = yaml.safe_load(
        Path(".github/workflows/macos.yml").read_text(encoding="utf-8")
    )
    assert workflow[True]["workflow_dispatch"]["inputs"]["parity"]["default"] is True
    (job,) = workflow["jobs"].values()
    step = next(
        s for s in job["steps"] if "tools.macos_full_screen_checks" in s.get("run", "")
    )
    assert "inputs.parity" in step["if"]
    upload = next(
        s
        for s in job["steps"]
        if s.get("with", {}).get("name") == "macos-${{ github.run_id }}"
    )
    assert "parity/" in upload["with"]["path"]


@pytest.fixture(scope="module")
def qapp() -> Iterator[QApplication]:
    app = QApplication.instance() or QApplication(["test"])
    assert isinstance(app, QApplication)
    yield app


def test_popover_in_front_teardown_resets_caption_window_popover_and_restores_full_screen(
    qapp: QApplication, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """CaptionWindow.popover is read-only; teardown must reset it and restore full-screen."""
    window = window_of(qapp, captions=0)
    try:
        run = Run(tmp_path / "full-screen.json")
        full_screen_calls: list[bool] = []
        win_id = int(window.winId())
        monkeypatch.setattr(run, "window", window, raising=False)
        monkeypatch.setattr(run, "on_top", Mock(), raising=False)
        monkeypatch.setattr(run, "full_screen", lambda on: full_screen_calls.append(on))
        monkeypatch.setattr(run, "wait", lambda _seconds: qapp.processEvents())
        monkeypatch.setattr(
            run, "until", lambda done, _seconds: (qapp.processEvents(), done())[1]
        )
        monkeypatch.setattr(on_top, "window_of", lambda wid: wid)
        monkeypatch.setattr(
            objc,
            "send",
            lambda ns, sel, **_kw: (
                (10 if ns == win_id else 20)
                if sel == "windowNumber"
                else (1000 if sel == "level" else 0)
            ),
        )
        monkeypatch.setattr(
            window_list,
            "on_screen",
            lambda: [
                Listed(20, 1001, OURS, BOX),
                Listed(10, 1000, OURS, BOX),
            ],
        )

        run.popover_in_front()

        assert [(r.check, r.outcome) for r in run.results] == [
            ("popover_in_front", PASS)
        ]
        assert window.popover is None
        assert full_screen_calls == [False, True]

        # A later check replacing window.keys must get a freshly constructed popover.
        asked: list[str] = []

        def record_key(name: str) -> bool:
            asked.append(name)
            return False

        window.keys = record_key
        window.toggle_settings()
        qapp.processEvents()
        assert window.popover is not None and window.popover.isVisible()
        assert "mouse" in asked
        window._popovers.reset_popover()
        qapp.processEvents()
        assert window.popover is None
    finally:
        window._popovers.reset_popover()
        window.close()
        window.deleteLater()
        qapp.processEvents()


def test_popover_in_front_restores_full_screen_when_popover_does_not_open(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    run = Run(tmp_path / "full-screen.json")
    window = Mock()
    window.winId.return_value = 1
    window.popover = None
    full_screen_calls: list[bool] = []
    monkeypatch.setattr(run, "window", window, raising=False)
    monkeypatch.setattr(run, "on_top", Mock(), raising=False)
    monkeypatch.setattr(run, "full_screen", lambda on: full_screen_calls.append(on))
    monkeypatch.setattr(run, "wait", Mock())
    monkeypatch.setattr(run, "until", lambda done, _seconds: done())

    run.popover_in_front()

    assert [(r.check, r.outcome) for r in run.results] == [
        ("popover_in_front", UNKNOWN)
    ]
    window._popovers.reset_popover.assert_called_once_with()
    assert full_screen_calls == [False, True]
