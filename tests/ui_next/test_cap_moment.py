"""The cap moment: Get Plus on a low or used-up allowance's notice opens the Upgrade
page, and unrelated links on the same notice line never request Upgrade.
`test_get_plus_opens_the_upgrade_page` runs the whole signed-in beta app in a
subprocess of its own, started as `tests.shell.recorder` starts it for
`test_open_beta.py`: this module is that subprocess too (`python -m
tests.ui_next.test_cap_moment WORK OUT`), the recorder's plain start
(`normal_tray_quit`) with this module's account answers and steps in place of its
quit."""

import json
import os
import subprocess
import sys
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from PySide6.QtCore import Qt, QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLabel
from tests.shell import recorder
from tests.ui.fakes import WindowStore
from tests.ui_next.test_caption_window import (
    MIC,
    areas,
    link_point,
    shown_words,
)
from tools.recorded_captions import APP

from polyglotic_desktop.connection import tls
from polyglotic_desktop.ui_next.caption_windows import CaptionWindows

LEFT_BEFORE = 30
"""Percent of today's free captions the account has before the refresh that
spends them: above both warning levels, so the cap's is the only notice (an
allowance already at 0 when first seen is Home's to say, not a moment)."""
STEP_MS = 10
"""How often the run looks again for what it waits on."""
STEPS = 1000
"""How many looks before the run gives up on it and ends (10 s)."""


def run_the_app(work_dir: Path) -> dict[str, Any]:
    """This module's run of the app, in a fresh offscreen Python: what its
    steps saw (`get_plus` in the recorder's notes)."""
    out = work_dir / "cap_moment.json"
    done = subprocess.run(
        [
            sys.executable,
            "-m",
            "tests.ui_next.test_cap_moment",
            str(work_dir / "run"),
            str(out),
        ],
        env=dict(os.environ, QT_QPA_PLATFORM="offscreen"),
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert done.returncode == 0, (
        f"the app's run failed (exit {done.returncode}):\n"
        f"STDOUT:\n{done.stdout[-2000:]}\nSTDERR:\n{done.stderr[-2000:]}"
    )
    recorded = json.loads(out.read_text(encoding="utf-8"))
    return dict(recorded.get("notes", {}).get("get_plus", {}))


def test_get_plus_opens_the_upgrade_page(tmp_path: Path) -> None:
    """`main`'s own wiring, in the signed-in beta app captioning the PC: the
    account's 30-second check finds today's free captions gone (30 % to 0),
    the caption window says when they're back with Get Plus, and - Home
    chosen and the main window hidden - a mouse click where Get Plus is
    drawn shows the main window on Upgrade."""
    got = run_the_app(tmp_path)
    assert "error" not in got and "never" not in got, got
    assert got["words"].startswith("Today’s free captions are used up. They’re back at")
    assert got["words"].endswith(" Get Plus")
    assert got["inside"] is True
    assert got["before"] == {"page": "home", "visible": False}
    assert got["clicked"] is True
    assert got["after"] == {"page": "upgrade", "visible": True}


@pytest.fixture
def windows(qapp: QApplication) -> Iterator[CaptionWindows]:
    found = CaptionWindows(WindowStore({"targets": ["en"]}), MIC, areas)
    found.set_captioned([("Discord.exe", APP)])
    window = found.windows["Discord.exe"]
    window.show()
    qapp.processEvents()
    yield found
    found.close()


def test_other_notice_links_do_not_request_upgrade(windows: CaptionWindows) -> None:
    """Only `href="upgrade"` on the notice line emits `upgrade_wanted`."""
    wanted: list[bool] = []
    windows.upgrade_wanted.connect(lambda: wanted.append(True))
    notice = windows.windows["Discord.exe"].findChild(QLabel, "caption_window.notice")
    assert notice is not None
    windows.offer_upgrade("Free captions are running low.")
    notice.linkActivated.emit("other")
    assert wanted == []
    notice.linkActivated.emit("upgrade")
    assert wanted == [True]


# -- the app's run (in its own process) --------------------------------------------


class Account:
    """The account server's answers: a free plan with `left` percent of
    today's captions, back in 30 hours (another day here, whatever the
    hour), and one price for the Upgrade page."""

    def __init__(self) -> None:
        self.left = LEFT_BEFORE
        self.resets = datetime.now(UTC).replace(microsecond=0) + timedelta(hours=30)

    def __call__(self, request: Any, *_args: object, **_kwargs: object) -> Any:
        answer = recorder._HttpAnswer
        url = request.full_url
        if "/v1/account" in url:
            plan = {
                "account_id": "test-account",
                "cohort": "open_beta",
                "registered": True,
                "plan": "beta_free",
                "allowance_percent": self.left,
                "resets_at": self.resets.isoformat().replace("+00:00", "Z"),
            }
            return answer(200, json.dumps(plan).encode())
        if "/v1/checkout/prices" in url:
            return answer(
                200,
                b'{"prices":[{"plan":"plus","period":"year",'
                b'"currency":"USD","amount":"99.00"}],'
                b'"offer":null,"tax_note":null}',
            )
        raise AssertionError(f"unexpected account URL: {url}")


def get_plus(state: dict[str, Any], got: dict[str, Any], account: Account) -> None:
    """The steps, once the app runs: wait for the account and the caption
    window; spend the allowance and let the account's check run now; once
    the used-up notice shows, choose Home, hide the main window, click Get
    Plus where it's drawn, and see where the main window is. `got` keeps
    what each step saw; the app then quits."""
    from polyglotic_desktop.main.account_status import BETA_ACCOUNT_REFRESH_MS

    interface = state["interface"]
    hub, windows = interface.hub, interface.windows
    shown: dict[str, Any] = {}

    def end() -> None:
        state["desktop"].quit.trigger()

    def when(ready: Callable[[], object], then: Callable[[], None], what: str) -> None:
        def look(left: int) -> None:
            try:
                if ready():
                    then()
                    return
            except Exception as error:  # noqa: BLE001 - any fault ends the run, said
                got["error"] = f"{what}: {error!r}"
                end()
                return
            if left <= 0:
                got["never"] = what
                end()
                return
            QTimer.singleShot(STEP_MS, lambda: look(left - 1))

        look(STEPS)

    def window_up() -> bool:
        window = next((w for w in windows.windows.values() if w.isVisible()), None)
        shown["window"] = window
        return bool(hub.account.beta_plan.text()) and window is not None

    def spend() -> None:
        checks = [
            timer
            for timer in hub.window.findChildren(QTimer)
            if timer.parent() is hub.window  # not Home's maintenance check
            and timer.interval() == BETA_ACCOUNT_REFRESH_MS
        ]
        assert len(checks) == 1, f"{len(checks)} account checks"
        shown["check"] = checks[0]
        account.left = 0
        checks[0].start(1)  # its next look now, not in 30 s
        when(notice_up, click, "the used-up notice")

    def notice_up() -> bool:
        notice = shown["window"].findChild(QLabel, "caption_window.notice")
        shown["notice"] = notice
        return (
            notice is not None
            and notice.isVisible()
            and "used up" in shown_words(notice)
            and "Get Plus" in shown_words(notice)
        )

    def click() -> None:
        shown["check"].start(BETA_ACCOUNT_REFRESH_MS)
        window, notice = shown["window"], shown["notice"]
        got["words"] = shown_words(notice)
        hub.window.go_to("home")
        hub.window.hide()
        QApplication.processEvents()
        got["before"] = {"page": hub.window.current, "visible": hub.window.isVisible()}
        got["inside"] = window.rect().contains(notice.geometry())
        at = link_point(notice, "upgrade")
        got["clicked"] = at is not None
        if at is not None:
            QTest.mouseClick(
                notice, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, at
            )
        settle(100)

    def settle(left: int) -> None:
        """The main window as it is once it shows Upgrade, or after 1 s."""
        after = {"page": hub.window.current, "visible": hub.window.isVisible()}
        if after == {"page": "upgrade", "visible": True} or left <= 0:
            got["after"] = after
            end()
        else:
            QTimer.singleShot(STEP_MS, lambda: settle(left - 1))

    when(window_up, spend, "the signed-in app with a caption window shown")


def record(work_dir: Path, out: Path) -> None:
    """The app's run: the recorder's plain start, captioning everything the
    PC plays, with `Account`'s answers and `get_plus` as what it does."""
    account = Account()
    shell: Any = recorder  # its start, with these steps in it
    started = shell._install_main_wrappers
    connection: Any = tls

    def install(main: Any, log: Any, state: dict[str, Any], **kwargs: Any) -> None:
        settings = work_dir / "data" / "settings.json"
        seeded = json.loads(settings.read_text(encoding="utf-8"))
        settings.write_text(
            json.dumps({**seeded, "whole_system": True}), encoding="utf-8"
        )
        connection.urlopen = account
        got: dict[str, Any] = {}
        log.notes["get_plus"] = got
        kwargs["on_exec"] = lambda _app: get_plus(state, got, account)
        started(main, log, state, **kwargs)

    shell._install_main_wrappers = install
    result = shell.run_scenario("normal_tray_quit", work_dir)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(result, indent=2, default=str) + "\n", encoding="utf-8")


if __name__ == "__main__":
    record(Path(sys.argv[1]), Path(sys.argv[2]))
