"""After paying, the learner is told Plus is on within seconds, and the QR shows when
the browser won't open. The plan-message and notice tests run the real app
(`main.main`, as `tests.shell.recorder` runs it) in a fresh offscreen Python, with a
made-up account server whose plan the test changes and the 30 s account poll pushed
out of reach: only what the change asks for reads the account. Nothing is paid and
nothing leaves the PC."""

import json
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from PySide6.QtCore import QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QApplication
from tests.shell.offscreen import OffscreenApp, run_journey
from tests.shell.probe import send_result
from tests.sqlite_files import disposable_directory
from tests.ui_next.test_open_beta import ACCOUNT, PLUS, billing

from polyglotic_desktop.core.shared.open_beta import Offer, PriceList
from polyglotic_desktop.ui_next.upgrade import UpgradePage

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


def drive(work_dir: str, case: str, dictionaries: str) -> None:
    """Run in the subprocess: start the app signed in to an open-beta account
    on `case`'s first plan, show the main window, then each step: the server's
    account plan set, and a `plan` message with those words said. Reports the
    account reads after start, the Account page's plan and every toast -
    and those shown while the main window was hidden or minimised (`WINDOW`:
    the window put so after it is first shown, before the steps)."""
    import io
    import urllib.error

    from PySide6.QtCore import QTimer
    from tests.shell import recorder as r

    import polyglotic_desktop.main.account_status as polling
    from polyglotic_desktop.app.history_rollout import HISTORY_UPGRADE_HOLD
    from polyglotic_desktop.connection import tls
    from polyglotic_desktop.ui_next.kit import toast
    from polyglotic_desktop.ui_next.views.plan import PlanLine, PlanWords

    plan_at_start, steps = CASES[case]
    polling.BETA_ACCOUNT_REFRESH_MS = 10**9  # the 30 s poll never comes

    def link_dictionaries(folder: Path) -> Path:
        r.link_sample_dictionaries(folder, Path(dictionaries))
        return folder

    # Start with History awaiting a choice. The account poll needs no archive.
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(r, "make_sample_dictionaries", link_dictionaries)
        journey = OffscreenApp(
            work_dir,
            {
                "learning": "zh",
                "whole_system": False,
                "apps": [],
                "first_run_step": "done",
                HISTORY_UPGRADE_HOLD: True,
            },
            updates_exist_ok=True,
        )
    state = journey.state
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

    # No later launch reads this profile. Keep the real startup settings read.
    with pytest.MonkeyPatch.context() as patch:
        r.recording_outputs(patch, persist_settings=False)
        journey.run(run, signed_in=True)
    send_result(seen)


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


@pytest.fixture(scope="module")
def dictionaries() -> Iterator[Path]:
    """The real app opens immutable built-ins from each child's private folder."""
    from tests.shell.recorder import make_sample_dictionaries

    # Use the same scratch volume as the children so hard links can succeed.
    with disposable_directory() as folder:
        yield make_sample_dictionaries(folder)


Journey = Callable[[str], dict[str, Any]]


@pytest.fixture
def run_app(disposable_store_dir: Path, dictionaries: Path) -> Journey:
    code = (
        "import sys; from tests.ui_next.test_plus_confirmed import drive; "
        "drive(*sys.argv[1:])"
    )
    return lambda case: run_journey(disposable_store_dir, code, case, str(dictionaries))


def test_paying_refreshes_the_account_and_announces_plus_once(run_app: Journey) -> None:
    seen = run_app("pays")
    assert "Plus" not in seen["plan_at_start"]
    assert seen["reads_after_start"] == 1  # the first push read it; the second didn't
    assert seen["plan_at_end"].startswith("Plus"), seen
    assert seen["toasts"] == ["Plus is on."]


def test_starting_on_plus_neither_refreshes_nor_announces_the_same_plan(
    run_app: Journey,
) -> None:
    seen = run_app("already_plus")
    assert seen["plan_at_start"].startswith("Plus"), seen
    assert seen["reads_after_start"] == 0
    assert seen["toasts"] == []


def test_a_refresh_with_the_same_plan_shows_nothing(run_app: Journey) -> None:
    seen = run_app("same_plan_refresh")
    assert seen["reads_after_start"] == 1  # it was read again
    assert seen["toasts"] == []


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
    run_app: Journey, case: str
) -> None:
    """The toast has its own window so it can appear while the main window is
    hidden."""
    seen = run_app(case)
    assert seen["plan_at_end"].startswith("Plus")
    assert seen["toasts_shown_while_hidden"] == []
    assert seen["toasts"] == []


def test_a_plan_the_app_cannot_name_is_not_announced(run_app: Journey) -> None:
    """A newer server's plan code this app can't name is read (the Account page says
    what it can) but not announced as on."""
    seen = run_app("unknown_plan")
    assert seen["reads_after_start"] == 1
    assert seen["toasts"] == []
