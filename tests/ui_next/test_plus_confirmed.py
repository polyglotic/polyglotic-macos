"""After paying, the learner is told Plus is on within seconds, and the QR
shows when the browser won't open (polyglotic-hq 1905; 1725 FINDINGS #7).

The plan-message and notice tests run the real app (`main.main`, as
`tests.shell.recorder` runs it) in a fresh offscreen Python, with a made-up
account server whose plan the test changes and the 30 s account poll pushed
out of reach: only what the change asks for reads the account. Nothing is
paid and nothing leaves the PC.
"""

import contextlib
import json
import os
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from PySide6.QtCore import QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QApplication
from tests.ui_next.test_open_beta import ACCOUNT, PLUS, billing

from polyglotic_desktop.core.shared.open_beta import Offer, PriceList
from polyglotic_desktop.ui_next.upgrade import UpgradePage

ROOT = Path(__file__).resolve().parents[2]
SCAN = "Scan the QR code to pay on your phone."


# -- the real app, in its own process ---------------------------------------------------


def _account(plan: str) -> dict[str, object]:
    found: dict[str, object] = {
        "account_id": "made-up-account",
        "cohort": "open_beta",
        "registered": True,
        "plan": plan,
    }
    if plan == "beta_free":
        found |= {"allowance_percent": 42, "resets_at": "2027-01-01T00:00:00Z"}
    return found


def drive(work_dir: str, out: str, case: str) -> None:
    """Run in the subprocess: start the app signed in to an open-beta account
    on `case`'s first plan, show the main window, then each step: the server's
    account plan set, and a `plan` message with those words said. Writes the
    account reads after start, the Account page's plan and every toast -
    and those shown while the main window was hidden or minimised (`WINDOW`:
    the window put so after it is first shown, before the steps)."""
    import io
    import urllib.error

    from PySide6.QtCore import QTimer
    from tests.shell import recorder as r

    from polyglotic_desktop.connection import tls
    from polyglotic_desktop.ui_next import toast
    from polyglotic_desktop.ui_next.views.plan import PlanLine, PlanWords

    plan_at_start, steps = CASES[case]
    work = Path(work_dir)
    main_mod = r.load_main_module(None, work)
    main_mod.BETA_ACCOUNT_REFRESH_MS = 10**9  # the 30 s poll never comes
    log = r.EventLog()
    state: dict[str, Any] = {}
    data = work / "data"
    dicts = r.make_sample_dictionaries(work / "dictionaries")
    updates = work / "updates"
    updates.mkdir(parents=True, exist_ok=True)
    r.seed_data_folder(
        data,
        settings={
            "learning": "zh",
            "whole_system": False,
            "apps": [],
            "first_run_step": "done",
        },
    )
    server_plan = [plan_at_start]
    reads: list[str] = []
    toasts: list[str] = []
    seen: dict[str, object] = {}

    def answer(request: Any, *_args: object, **_kwargs: object) -> object:
        url = request.full_url
        if "/v1/account" in url:
            reads.append(server_plan[0])
            return r._HttpAnswer(200, json.dumps(_account(server_plan[0])).encode())
        raise urllib.error.HTTPError(url, 404, "Not Found", {}, io.BytesIO(b"{}"))  # type: ignore[arg-type]

    tls.urlopen = answer  # type: ignore[assignment]
    real_toast = toast.show_toast

    hidden_toasts: list[str] = []

    def recorded_toast(text: str, *args: Any, **kwargs: Any) -> Any:
        toasts.append(text)
        window = state["interface"].hub.window
        if not window.isVisible() or window.isMinimized():
            hidden_toasts.append(text)
        return real_toast(text, *args, **kwargs)

    toast.show_toast = recorded_toast

    def plan_shown() -> str:
        return str(state["interface"].hub.account.beta_plan.text())

    def run(_app: QApplication) -> None:
        def ready() -> None:
            if not plan_shown():
                QTimer.singleShot(10, ready)
                return
            window = state["interface"].hub.window
            window.show()
            if WINDOW.get(case) == "hidden":
                window.hide()  # in the tray
            elif WINDOW.get(case) == "minimised":
                window.showMinimized()
            seen["reads_at_start"] = len(reads)
            seen["plan_at_start"] = plan_shown()
            QTimer.singleShot(50, lambda: step(0))

        def step(n: int) -> None:
            if n == len(steps):
                QTimer.singleShot(1500, finish)  # time for any read to come back
                return
            plan, words = steps[n]
            server_plan[0] = plan
            state["listener"].plan_shown.emit(
                PlanLine(PlanWords(words), has_plus=words == PlanWords.PLUS.value)
            )
            QTimer.singleShot(1500, lambda: step(n + 1))

        def finish() -> None:
            seen["reads_after_start"] = len(reads) - int(seen["reads_at_start"])  # type: ignore[call-overload]
            seen["plan_at_end"] = plan_shown()
            seen["toasts"] = toasts
            seen["toasts_shown_while_hidden"] = hidden_toasts
            state["desktop"].quit.trigger()

        ready()

    server = r.FakeServer()
    try:
        fake_os = r._make_os_adapters(
            main_mod, log, data, os_name="linux-6", lock_held=False,
            signed_in=True, with_translocation=False, dictation=True,
            list_voices_at_start=False,
        )  # fmt: skip
        main_mod.os_adapters = lambda system=sys.platform: fake_os
        r._install_main_wrappers(
            main_mod, log, state,
            fake_updater=r._FakeUpdater(log, available=None, installed=False),
            on_linux_override=False, tray_available=True, on_exec=run, hang=None,
            work_dir=work,
        )  # fmt: skip
        r._install_run_health_wrappers(
            main_mod, log, state, work, short_freeze=False, crash_before_paint=False
        )
        argv = [
            "--data", str(data), "--dictionaries", str(dicts),
            "--server", server.url, "--updates", str(updates),
        ]  # fmt: skip
        with contextlib.suppress(SystemExit):
            main_mod.main(argv)
    finally:
        server.stop()
    Path(out).write_text(json.dumps(seen), encoding="utf-8")


CASES: dict[str, tuple[str, list[tuple[str, str]]]] = {
    # a free account pays: the server's push says Plus; then says it again
    "pays": ("beta_free", [("plus", "plus"), ("plus", "plus")]),
    # already on Plus at start, and the server says Plus
    "already_plus": ("plus", [("plus", "plus")]),
    # already on Plus; a push that says otherwise reads the account, which
    # is still Plus: a refresh with the same plan
    "same_plan_refresh": ("plus", [("plus", "no_plus")]),
    # a free account pays while the main window is in the tray, or minimised
    "pays_while_hidden": ("beta_free", [("plus", "plus")]),
    "pays_while_minimised": ("beta_free", [("plus", "plus")]),
    # the server's account plan becomes one this app has no name for
    "unknown_plan": ("beta_free", [("made_up_new_plan", "plus")]),
}

WINDOW: dict[str, str] = {
    "pays_while_hidden": "hidden",
    "pays_while_minimised": "minimised",
}
"""How a case leaves the main window before its steps (else shown)."""


def run_app(case: str, tmp_path: Path) -> dict[str, Any]:
    out = tmp_path / f"{case}.json"
    code = (
        "import sys; from tests.ui_next.test_plus_confirmed import drive; "
        "drive(sys.argv[1], sys.argv[2], sys.argv[3])"
    )
    done = subprocess.run(
        [sys.executable, "-c", code, str(tmp_path / "run"), str(out), case],
        cwd=ROOT,
        env={**os.environ, "QT_QPA_PLATFORM": "offscreen"},
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert done.returncode == 0 and out.is_file(), done.stderr[-3000:]
    found: dict[str, Any] = json.loads(out.read_text(encoding="utf-8"))
    return found


# -- 1. a plan message reads the account at once ----------------------------------------


def test_a_plan_message_reads_the_account_now(tmp_path: Path) -> None:
    seen = run_app("pays", tmp_path)
    assert "Plus" not in seen["plan_at_start"]
    assert seen["reads_after_start"] == 1  # the first push read it; the second didn't
    assert seen["plan_at_end"].startswith("Plus"), seen


def test_the_same_plan_again_asks_nothing(tmp_path: Path) -> None:
    seen = run_app("already_plus", tmp_path)
    assert seen["plan_at_start"].startswith("Plus"), seen
    assert seen["reads_after_start"] == 0


# -- 2. one notice when the plan becomes paid -------------------------------------------


def test_paying_shows_plus_is_on_once(tmp_path: Path) -> None:
    seen = run_app("pays", tmp_path)
    assert seen["toasts"] == ["Plus is on."]


def test_starting_already_on_plus_shows_nothing(tmp_path: Path) -> None:
    seen = run_app("already_plus", tmp_path)
    assert seen["toasts"] == []


def test_a_refresh_with_the_same_plan_shows_nothing(tmp_path: Path) -> None:
    seen = run_app("same_plan_refresh", tmp_path)
    assert seen["reads_after_start"] == 1  # it was read again
    assert seen["toasts"] == []


# -- 3. the QR shows when the browser won't open ----------------------------------------


@pytest.fixture
def page(qapp: QApplication) -> Iterator[UpgradePage]:
    def checkout(_offer: Offer, _code: str | None, receive: Any) -> None:
        receive(QUrl("https://checkout.example.test/pay"))

    shown = UpgradePage(billing(checkout=checkout))
    shown.set_account(ACCOUNT)
    shown.set_prices(PriceList(PLUS))
    shown.show()
    yield shown
    shown.close()
    shown.deleteLater()


def _pay_here(page: UpgradePage, monkeypatch: pytest.MonkeyPatch, opens: bool) -> None:
    monkeypatch.setattr(QDesktopServices, "openUrl", lambda _url: opens)
    assert page.pay_here.isVisible()
    page.pay_here.click()
    QApplication.processEvents()


def test_a_browser_that_wont_open_shows_the_qr(
    page: UpgradePage, monkeypatch: pytest.MonkeyPatch
) -> None:
    _pay_here(page, monkeypatch, opens=False)
    assert page.qr.isVisible()
    assert page.qr.pixmap() is not None and not page.qr.pixmap().isNull()
    assert page.message.text() == SCAN


def test_an_opened_browser_shows_no_qr(
    page: UpgradePage, monkeypatch: pytest.MonkeyPatch
) -> None:
    _pay_here(page, monkeypatch, opens=True)
    assert not page.qr.isVisible()
    assert page.message.text() == "Your plan updates when payment is confirmed."


# -- the notice is never said over other apps, nor for a plan without a name ----------


@pytest.mark.parametrize("case", ["pays_while_hidden", "pays_while_minimised"])
def test_a_hidden_or_minimised_main_window_gets_no_notice_over_other_apps(
    tmp_path: Path, case: str
) -> None:
    """Desk FIX 1 (2026-12-04): the toast is a top-level window of its own,
    so with the main window in the tray or minimised it would show over the
    game or call. It is dropped; the account is still read, and the plan is
    on the Account page when the window is next opened."""
    seen = run_app(case, tmp_path)
    assert seen["plan_at_end"].startswith("Plus")
    assert seen["toasts_shown_while_hidden"] == []
    assert seen["toasts"] == []


def test_a_plan_the_app_cannot_name_is_not_announced(tmp_path: Path) -> None:
    """Desk FIX 2: a newer server's plan code this app can't name is read
    (the Account page says what it can) but not announced as on."""
    seen = run_app("unknown_plan", tmp_path)
    assert seen["reads_after_start"] == 1
    assert seen["toasts"] == []
