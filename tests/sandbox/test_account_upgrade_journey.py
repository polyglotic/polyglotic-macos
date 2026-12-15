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
from threading import Event
from typing import Any
from unittest.mock import patch

import pytest
from PySide6.QtCore import QDate, QLocale, Qt, QTimer
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QApplication, QLabel
from tests.shell import recorder
from tests.test_open_beta import (
    ANNUAL,
    CHANGED,
    EXTENDED,
    FALLBACK,
    INCLUDED,
    REPRICED,
    REWORDED,
    TAXED,
    VIEW,
    conflict,
)
from tests.ui.test_main_updates import wait_for


def _drive(
    work_dir: str, out: str, purchase: bool = False, row_tax: bool = False
) -> None:
    """Start the real app with synthetic account and checkout responses."""
    from polyglotic_desktop.connection import open_beta, tls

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
            **({"interface_language": "en"} if purchase else {}),
        },
    )
    checkout_calls: list[str] = []
    seen: dict[str, object] = {}
    account_requests = 0
    buyer = "first"
    posts: list[dict[str, str]] = []
    accepted: list[str] = []
    resume = Event()
    run_request = main_mod.AccountWork.run

    def record_request(worker: object, work: Any, receive: Any) -> None:
        nonlocal account_requests
        account_requests += 1
        run_request(worker, work, receive)

    main_mod.AccountWork.run = record_request

    def answer(request: Any, *_args: object, **_kwargs: object) -> object:
        url = request.full_url
        if purchase and "/v1/accounts/me" in url:
            body = dict(VIEW, account_id=buyer, allowance_percent=0)
        elif purchase and "/v1/checkout/prices?billing=1" in url:
            month = dict(ANNUAL, period="month", quote="monthly")
            year = ANNUAL if buyer == "first" else dict(ANNUAL, quote="view-b")
            if row_tax:
                month = dict(
                    month,
                    amount="9.71",
                    renewal_amount="9.71",
                    renewal_at="2027-03-28",
                    tax_note=FALLBACK,
                    tax_amount="0.00",
                )
                year = dict(TAXED, quote=year["quote"])
            body = {"prices": [month, year], "tax_note": "Includes GST."}
            if row_tax:
                body["offer"] = None
        elif purchase and url.endswith("/v1/checkout"):
            posts.append(json.loads(request.data))
            if len(posts) <= 2:
                if row_tax:
                    if len(posts) == 1:
                        raise conflict(dict(REPRICED, quote="new"))
                    raise conflict(dict(REWORDED, quote="extended"))
                raise conflict(CHANGED if len(posts) == 1 else EXTENDED)
            if len(posts) == 5:
                assert resume.wait(10)
            accepted.append(posts[-1]["quote"])
            body = {"checkout_url": "https://pay.example.test/pay/sandbox/demo"}
        elif "/v1/accounts/me" in url:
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
    open_beta.Accounts.sandbox_quotes = purchase

    def buy(hub: Any) -> None:
        nonlocal buyer
        locale = QLocale("en_US")
        QLocale.setDefault(locale)
        local = locale.toString(QDate(2028, 2, 28), QLocale.FormatType.ShortFormat)
        upgrade = hub.home.state.upgrade
        hub.window.nav_buttons["home"].click()
        state["desktop"].set_connection(main_mod.ConnectionState.ALLOWANCE_EXHAUSTED)
        wait_for(upgrade.isVisible)
        upgrade.click()
        page = hub.window.pages["upgrade"]
        wait_for(lambda: page.has_prices and page.pay_here.isEnabled())

        def terms(note: str, *, monthly: bool = False) -> None:
            title, gross, due = "Yearly", "US$59.99", local
            if monthly:
                title, gross = "Monthly", "US$9.71"
                due = locale.toString(
                    QDate(2027, 3, 28), QLocale.FormatType.ShortFormat
                )
            card = page._group.checkedButton().parentWidget()
            labels = [w.text() for w in card.findChildren(QLabel) if w.isVisible()]
            assert title in labels and gross in labels
            assert page.renewal.isVisible() and page.renewal.text() == (
                f"Renews at {gross} on {due}. Cancel any time."
            )
            index = page.content.indexOf(page.tax_note)
            assert index > 0 and page.content.itemAt(index - 1).layout() == page.choices
            assert page.content.indexOf(page.renewal) == index + 1
            assert page.tax_note.textFormat() == Qt.TextFormat.PlainText
            assert page.tax_note.isVisible() and page.tax_note.text() == note
            assert page._choice is not None and page._choice in page._offers
            assert page._choice.tax_note == note
            assert (
                page._choice.period == ("month" if monthly else "year")
                and str(page._choice.price.amount) in gross
            )
            visible = "\n".join(
                w.text() for w in page.findChildren(QLabel) if w.isVisible()
            )
            for text in (INCLUDED, FALLBACK, "Includes GST."):
                assert visible.count(text) == int(text == note)
            assert page._url is None and not page.qr.isVisible()
            assert page.pay_here.isEnabled() and page.pay_phone.isEnabled()

        month, annual = page._group.buttons()
        if row_tax:
            annual.click()
            terms(INCLUDED)
        month.click()
        if row_tax:
            terms(FALLBACK, monthly=True)
        annual.click()
        assert annual.isChecked() and "US$59.99" in annual.accessibleName()
        if row_tax:
            terms(INCLUDED)
        assert not posts and not accepted
        with patch.object(QDesktopServices, "openUrl", return_value=True) as opened:
            for count, token in enumerate(("view-a", "new"), 1):
                page.pay_here.click()
                wait_for(lambda: not page.paying)
                assert len(posts) == count and not page.qr.isVisible()
                assert posts[-1]["quote"] == token and page._url is None
                opened.assert_not_called()
                assert not accepted
                assert page.preview.isVisible()
                if row_tax:
                    terms(INCLUDED if count == 1 else FALLBACK)
                    assert page.preview.text() == (
                        "Yearly · US$59.99\n"
                        f"Renews at US$59.99 on {local}. Cancel any time."
                    )
                else:
                    assert page.tax_note.text() == INCLUDED
                    assert page._choice is not None and page._choice in page._offers
                    assert page._choice.tax_note == INCLUDED
                    assert page.preview.text() == (
                        "Yearly · A$89.99 for the first year\n"
                        f"Renews at A$99.99 on {local}. Cancel any time."
                    )
            page.pay_phone.click()
            wait_for(page.qr.isVisible)
            assert accepted == ["extended"]
            page.pay_phone.click()
            assert page.paying and not page.qr.isVisible()
            month, annual = page._group.buttons()
            month.setChecked(True)
            annual.setChecked(True)
            wait_for(lambda: not page.paying)
            assert not page.qr.isVisible()
            if row_tax:
                terms(FALLBACK)
            page.pay_here.click()
            wait_for(lambda: len(posts) == 5)
            buyer = "second"
            hub.window.nav_buttons["home"].click()
            upgrade.click()
            wait_for(
                lambda: (
                    page.has_prices
                    and page._account is not None
                    and page._account.id == buyer
                )
            )
            if row_tax:
                assert page.tax_note.isVisible() and page.tax_note.text() == INCLUDED
            resume.set()
            wait_for(lambda: not page.paying)
            opened.assert_not_called()
            assert not page.qr.isVisible() and not page.preview.isVisible()
            if row_tax:
                terms(INCLUDED)
            page.pay_phone.click()
            wait_for(page.qr.isVisible)
        assert [p["quote"] for p in posts[2:]] == ["extended"] * 3 + ["view-b"]
        assert [p["account_id"] for p in posts] == ["first"] * 5 + ["second"]
        assert all(p["period"] == "year" and p["plan"] == "plus" for p in posts)
        seen["confirmed"] = True

    def run(app: QApplication) -> None:
        def account_ready() -> None:
            hub = state["interface"].hub
            if not hub.account.beta_plan.text():
                QTimer.singleShot(10, account_ready)
                return
            hub.window.show()
            if purchase:
                try:
                    buy(hub)
                finally:
                    resume.set()
                    state["desktop"].quit.trigger()
                return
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


def _journey(tmp_path: Path, purchase: bool, row_tax: bool = False) -> dict[str, Any]:
    out = tmp_path / "account-upgrade.json"
    code = (
        "import sys; from tests.sandbox.test_account_upgrade_journey import _drive; "
        f"_drive(sys.argv[1], sys.argv[2], {purchase}, {row_tax})"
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
    return json.loads(out.read_text(encoding="utf-8"))


@pytest.mark.parametrize("row_tax", [False, True], ids=["legacy", "signed-tax"])
def test_upgrade_requires_new_confirmation(tmp_path: Path, row_tax: bool) -> None:
    assert _journey(tmp_path, True, row_tax) == {"confirmed": True}


def _drive_later_renewal(work_dir: str, out: str) -> None:
    """Drive the real app with a multi-cycle finite discount + tax variants +
    unsupported row isolation and verify full disclosure & choice atomicity."""
    from polyglotic_desktop.connection import open_beta, tls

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
            "interface_language": "en",
        },
    )
    seen: dict[str, object] = {}
    posts: list[dict[str, str]] = []

    initial_year = dict(
        TAXED,
        amount="49.99",
        renewal_amount="49.99",
        renewal_at="2028-02-28",
        full_price_renewal_amount="99.99",
        full_price_renewal_at="2029-02-28",
        tax_note="Includes VAT",
        tax_amount="8.33",
        quote="multi-1",
    )
    replaced_year = dict(
        initial_year,
        amount="54.99",
        renewal_amount="54.99",
        full_price_renewal_amount="109.99",
        full_price_renewal_at="2029-03-01",
        tax_note="Tax added at checkout",
        quote="multi-2",
    )
    replaced_year.pop("tax_amount")
    month_row = dict(
        TAXED,
        period="month",
        amount="9.71",
        renewal_amount="9.71",
        renewal_at="2027-03-28",
        tax_note="Includes GST",
        tax_amount="0.88",
        quote="month-gst",
    )
    unsupported_row = {
        "plan": "enterprise",
        "period": "biennial",
        "currency": "USD",
        "amount": "999.00",
        "quote": "bad-ent",
        "founding": False,
        "expires_at": "2027-02-28T13:13:59Z",
        "tax_note": "Includes tax",
    }

    def answer(request: Any, *_args: object, **_kwargs: object) -> object:
        url = request.full_url
        if "/v1/accounts/me" in url:
            body: dict[str, object] = dict(
                VIEW, account_id="multi-buyer", allowance_percent=0
            )
        elif "/v1/checkout/prices" in url:
            body = {"prices": [month_row, initial_year, unsupported_row], "offer": None}
        elif url.endswith("/v1/checkout"):
            posts.append(json.loads(request.data))
            if len(posts) == 1:
                raise conflict(replaced_year)
            body = {"checkout_url": "https://pay.example.test/pay/sandbox/multi"}
        else:
            raise urllib.error.HTTPError(url, 404, "Not Found", {}, io.BytesIO(b"{}"))  # type: ignore[arg-type]
        return recorder._HttpAnswer(200, json.dumps(body).encode())

    tls.urlopen = answer  # type: ignore[assignment]
    open_beta.Accounts.sandbox_quotes = True

    def run(app: QApplication) -> None:
        def ready() -> None:
            hub = state["interface"].hub
            if not hub.account.beta_plan.text():
                QTimer.singleShot(10, ready)
                return
            hub.window.show()
            try:
                locale = QLocale("en_US")
                QLocale.setDefault(locale)
                d1 = locale.toString(QDate(2028, 2, 28), QLocale.FormatType.ShortFormat)
                d2 = locale.toString(QDate(2029, 2, 28), QLocale.FormatType.ShortFormat)
                d3 = locale.toString(QDate(2029, 3, 1), QLocale.FormatType.ShortFormat)
                upgrade = hub.home.state.upgrade
                hub.window.nav_buttons["home"].click()
                state["desktop"].set_connection(
                    main_mod.ConnectionState.ALLOWANCE_EXHAUSTED
                )
                wait_for(upgrade.isVisible)
                upgrade.click()
                page = hub.window.pages["upgrade"]
                wait_for(lambda: page.has_prices and page.pay_here.isEnabled())

                # Unsupported row must not appear; only month and year cards exist.
                assert len(page._offers) == 2
                assert page._choice is not None and page._choice.quote == "multi-1"
                assert page._choice in page._offers
                assert page.tax_note.text() == "Includes VAT"
                assert page._choice.tax_note == page.tax_note.text()
                assert page.renewal.text() == (
                    f"Renews at US$49.99 on {d1}, then US$99.99 from {d2}. Cancel any time."
                )

                # Switch to monthly (Includes GST) and back to yearly.
                month_btn, year_btn = page._group.buttons()
                month_btn.click()
                assert page._choice is not None and page._choice.quote == "month-gst"
                assert page.tax_note.text() == "Includes GST"
                assert page._choice.tax_note == page.tax_note.text()
                year_btn.click()
                assert page._choice is not None and page._choice.quote == "multi-1"

                # First checkout hits 409 replacement with new later-renewal & Tax added at checkout.
                with patch.object(QDesktopServices, "openUrl", return_value=True):
                    page.pay_here.click()
                    wait_for(lambda: not page.paying)
                    assert len(posts) == 1 and posts[0]["quote"] == "multi-1"
                    assert page._choice is not None and page._choice.quote == "multi-2"
                    assert page._choice in page._offers
                    assert page.tax_note.text() == "Tax added at checkout"
                    assert page._choice.tax_note == page.tax_note.text()
                    expected_disclosure = f"Renews at US$54.99 on {d1}, then US$109.99 from {d3}. Cancel any time."
                    assert page.renewal.text() == expected_disclosure
                    assert page.preview.isVisible()
                    assert page.preview.text() == (
                        f"Yearly · US$54.99\n{expected_disclosure}"
                    )

                    # Reconfirm sends the replaced quote cleanly.
                    page.pay_phone.click()
                    wait_for(page.qr.isVisible)
                    assert len(posts) == 2 and posts[1]["quote"] == "multi-2"
                seen["ok"] = True
            finally:
                state["desktop"].quit.trigger()

        ready()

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


def test_upgrade_discloses_later_full_price_renewal_and_tax_variants(
    tmp_path: Path,
) -> None:
    out = tmp_path / "later-renewal.json"
    code = (
        "import sys; from tests.sandbox.test_account_upgrade_journey import "
        "_drive_later_renewal; _drive_later_renewal(sys.argv[1], sys.argv[2])"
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
    assert json.loads(out.read_text(encoding="utf-8")) == {"ok": True}


def test_accounts_upgrade_action_enters_and_cancels_confirmation(
    tmp_path: Path,
) -> None:
    seen = _journey(tmp_path, False)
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
