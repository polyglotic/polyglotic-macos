"""The normally wired Account action reaches Upgrade's cancellable review."""

from __future__ import annotations

import contextlib
import io
import json
import os
import subprocess
import sys
import urllib.error
from pathlib import Path
from typing import Any

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication
from tests.shell import recorder


def _drive(work_dir: str, out: str) -> None:
    """Start the real app with synthetic account and checkout responses."""
    from polyglotic_desktop.connection import tls

    work = Path(work_dir)
    main_mod = recorder.load_main_module(None, work)
    main_mod.BETA_ACCOUNT_REFRESH_MS = 10**9
    log = recorder.EventLog()
    state: dict[str, Any] = {}
    data = work / "data"
    dictionaries = recorder.make_sample_dictionaries(work / "dictionaries")
    updates = work / "updates"
    updates.mkdir(parents=True)
    recorder.seed_data_folder(
        data,
        settings={
            "learning": "zh",
            "whole_system": False,
            "apps": [],
            "first_run_step": "done",
        },
    )
    checkout_calls: list[str] = []
    seen: dict[str, object] = {}
    account_requests = 0
    run_request = main_mod.AccountWork.run

    def record_request(worker: object, work: Any, receive: Any) -> None:
        nonlocal account_requests
        account_requests += 1
        run_request(worker, work, receive)

    main_mod.AccountWork.run = record_request

    def answer(request: Any, *_args: object, **_kwargs: object) -> object:
        url = request.full_url
        if "/v1/accounts/me" in url:
            body = {
                "account_id": "synthetic-account",
                "cohort": "open_beta",
                "registered": True,
                "plan": "plus",
                "provider": "paddle",
                "subscription": {
                    "status": "active",
                    "period": "month",
                    "plan": "plus",
                    "renews_at": "2027-01-01T00:00:00Z",
                },
            }
        elif "/v1/checkout/prices" in url:
            body = {
                "prices": [
                    {
                        "plan": "lite",
                        "period": period,
                        "currency": "USD",
                        "amount": amount,
                        "renewal_amount": amount,
                        "renewal_at": "2027-01-01T00:00:00Z",
                        "mode": "next_period",
                    }
                    for period, amount in (("month", "8.99"), ("year", "79.00"))
                ],
                "offer": None,
            }
        elif "/v1/checkout/change/preview" in url:
            body = {
                "preview_id": "synthetic-preview",
                "plan": "lite",
                "period": "year",
                "mode": "next_period",
                "currency": "USD",
                "amount": "0.00",
                "renewal_amount": "79.00",
                "renewal_at": "2027-01-01T00:00:00Z",
                "effective_at": "2027-01-01T00:00:00Z",
            }
        elif "/v1/checkout" in url:
            checkout_calls.append(url)
            raise AssertionError("cancelled review must not reach checkout")
        else:
            raise urllib.error.HTTPError(url, 404, "Not Found", {}, io.BytesIO(b"{}"))  # type: ignore[arg-type]
        return recorder._HttpAnswer(200, json.dumps(body).encode())

    tls.urlopen = answer  # type: ignore[assignment]

    def run(app: QApplication) -> None:
        def account_ready() -> None:
            hub = state["interface"].hub
            if not hub.account.beta_plan.text():
                QTimer.singleShot(10, account_ready)
                return
            hub.window.show()
            before_words = account_requests
            hub.window.nav_buttons["words"].click()
            seen["words_page"] = hub.window.current
            seen["words_enqueued_account"] = account_requests != before_words
            hub.window.nav_buttons["account"].click()
            hub.account.upgrade.trigger()
            QTimer.singleShot(10, upgrade_ready)

        def upgrade_ready() -> None:
            hub = state["interface"].hub
            page = hub.window.pages.get("upgrade")
            if page is None or not page.has_prices:
                QTimer.singleShot(10, upgrade_ready)
                return
            shown = hub.window.current
            original = next(
                button for button in page._group.buttons() if button.isChecked()
            )
            original_name = original.accessibleName()
            page.review.click()

            def review_ready() -> None:
                if not page.confirm.isVisible():
                    QTimer.singleShot(10, review_ready)
                    return
                reviewed = page.preview.isVisible()
                other = next(
                    button for button in page._group.buttons() if button is not original
                )
                other.setChecked(True)
                app.processEvents()
                seen.update(
                    page=shown,
                    review_was_visible=reviewed,
                    review_is_visible=page.preview.isVisible(),
                    confirm_is_visible=page.confirm.isVisible(),
                    original_choice=original_name,
                    choice_controls_returned=all(
                        button.isEnabled() for button in page._group.buttons()
                    ),
                    checkout_calls=len(checkout_calls),
                )
                state["desktop"].quit.trigger()

            review_ready()

        account_ready()

    server = recorder.FakeServer()
    try:
        fake_os = recorder._make_os_adapters(
            main_mod, log, data, os_name="linux-6", lock_held=False, signed_in=True
        )
        main_mod.os_adapters = lambda system=sys.platform: fake_os
        recorder._install_main_wrappers(
            main_mod,
            log,
            state,
            fake_updater=recorder._FakeUpdater(log, available=None, installed=False),
            on_linux_override=False,
            tray_available=True,
            on_exec=run,
            hang=None,
            work_dir=work,
        )
        recorder._install_run_health_wrappers(
            main_mod, log, state, work, short_freeze=False, crash_before_paint=False
        )
        argv = [
            "--data",
            str(data),
            "--dictionaries",
            str(dictionaries),
            "--server",
            server.url,
            "--updates",
            str(updates),
        ]
        with contextlib.suppress(SystemExit):
            main_mod.main(argv)
    finally:
        server.stop()
    Path(out).write_text(json.dumps(seen), encoding="utf-8")


def test_accounts_upgrade_action_enters_and_cancels_confirmation(
    tmp_path: Path,
) -> None:
    out = tmp_path / "account-upgrade.json"
    code = (
        "import sys; from tests.sandbox.test_account_upgrade_journey import _drive; "
        "_drive(sys.argv[1], sys.argv[2])"
    )
    done = subprocess.run(
        [sys.executable, "-c", code, str(tmp_path / "run"), str(out)],
        cwd=Path(__file__).resolve().parents[2],
        env={**os.environ, "QT_QPA_PLATFORM": "offscreen"},
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert done.returncode == 0 and out.is_file(), done.stderr[-3000:]
    seen = json.loads(out.read_text(encoding="utf-8"))
    assert seen == {
        "page": "upgrade",
        "words_page": "words",
        "words_enqueued_account": False,
        "review_was_visible": True,
        "review_is_visible": False,
        "confirm_is_visible": False,
        "original_choice": seen["original_choice"],
        "choice_controls_returned": True,
        "checkout_calls": 0,
    }
