"""What a buyer reads about a plan's terms on the Upgrade page
(`ui_next/upgrade_terms.py`): every period the page can sell has its title, and every
subscription period its rate and first-period price, so a period in `upgrade._PERIODS`
without its words can't raise on the money page; and the three- and six-month terms
reach a catalogue apart, by their disambiguation, so a language whose plural depends
on the number can say them differently."""

import re
from collections.abc import Iterator
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from xml.etree import ElementTree as ET

import pytest
from PySide6.QtCore import QTranslator, QUrl
from PySide6.QtGui import QDesktopServices, QTextDocument
from PySide6.QtWidgets import QApplication

from polyglotic_desktop.core.shared.open_beta import (
    Account,
    Allowance,
    Money,
    Offer,
    PriceList,
)
from polyglotic_desktop.core.shared.papers import AUTO_RENEWAL_TERMS, WITHDRAW_PURCHASE
from polyglotic_desktop.ui_next import upgrade
from polyglotic_desktop.ui_next.upgrade_terms import (
    cadence,
    introductory_price,
    period_label,
    recurring_rate,
)

TITLES = {
    "month": "Monthly",
    "quarter": "Every 3 months",
    "half": "Every 6 months",
    "year": "Yearly",
    "pass_1": "1-month pass",
    "pass_3": "3-month pass",
    "pass_6": "6-month pass",
    "pass_12": "12-month pass",
}
"""Each period's title in English: the words the plan cards show (the
reason: a period the page sells without its words raises `KeyError`)."""
SUBSCRIPTION_PERIODS = ("month", "quarter", "half", "year")
"""The periods `upgrade._sellable` lets a subscription have."""
TERMS = {
    "month": ("A$5 a month", "A$5 for the first month", "monthly"),
    "quarter": ("A$5 every 3 months", "A$5 for the first 3 months", "every 3 months"),
    "half": ("A$5 every 6 months", "A$5 for the first 6 months", "every 6 months"),
    "year": ("A$5 a year", "A$5 for the first year", "yearly"),
}
"""Each subscription period's rate, first-period price and cadence for A$5
in English (the reason: a wrong month count tells a buyer the wrong term)."""
SHARED = {
    "Every {months} months",
    "every {months} months",
    "{price} every {months} months",
    "{price} for the first {months} months",
}
"""The source strings the three- and six-month terms share."""


def test_every_period_the_page_can_sell_has_a_title(qapp: QApplication) -> None:
    assert set(upgrade._PERIODS) == set(TITLES)
    assert {period: period_label(period) for period in upgrade._PERIODS} == TITLES


def test_every_subscription_period_has_a_rate_and_a_first_period_price(
    qapp: QApplication,
) -> None:
    for period in SUBSCRIPTION_PERIODS:
        rate, first, every = TERMS[period]
        assert recurring_rate(period, "A$5") == rate, period
        assert introductory_price(period, "A$5") == first, period
        assert cadence(period) == every, period
    assert cadence(None) == ""
    assert cadence("fortnight") == ""


class Disambiguations(QTranslator):
    """A catalogue that says each shared term by its disambiguation."""

    def translate(
        self,
        context: str,
        source: str,
        disambiguation: str | None = None,
        n: int = -1,
    ) -> str:
        if context == "Upgrade" and source in SHARED:
            return f"<{disambiguation}>"
        return ""  # untranslated: the source text


@pytest.fixture
def catalogue(qapp: QApplication) -> Iterator[None]:
    translator = Disambiguations()
    assert QApplication.installTranslator(translator)
    try:
        yield
    finally:
        QApplication.removeTranslator(translator)


def test_the_three_and_six_month_terms_translate_apart(catalogue: None) -> None:
    assert period_label("quarter") == "<three-month term>"
    assert period_label("quarter") != period_label("half")
    assert cadence("quarter") != cadence("half")
    assert recurring_rate("quarter", "A$5") != recurring_rate("half", "A$5")
    assert introductory_price("quarter", "A$5") != introductory_price("half", "A$5")


CHECKOUT_NOTICE_SOURCE = (
    "Plus renews automatically until you cancel. See our {terms} and {refund_policy}."
)


def _unexpected(*_args: object) -> None:
    raise AssertionError("unexpected billing call")


def test_auto_renewal_and_refund_policy_urls_use_real_site_anchors() -> None:
    assert AUTO_RENEWAL_TERMS == "https://polyglotic.io/terms/#plus"
    assert WITHDRAW_PURCHASE == "https://polyglotic.io/refunds/"
    src_root = Path(__file__).resolve().parents[2] / "src"
    stale = [
        path.as_posix()
        for path in src_root.rglob("*.py")
        if "#auto-renewal" in path.read_text("utf-8")
    ]
    assert stale == []


def test_upgrade_checkout_notice_and_links(
    qapp: QApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    opened: list[str] = []

    def _open_url(url: QUrl) -> bool:
        opened.append(url.toString())
        return True

    monkeypatch.setattr(QDesktopServices, "openUrl", _open_url)
    billing = upgrade.Billing(_unexpected, _unexpected, _unexpected, _unexpected)
    page = upgrade.UpgradePage(billing)
    try:
        account = Account("account", "open_beta", True, "beta_free", Allowance(10))
        plus_month = Offer(
            "plus",
            "month",
            Money(Decimal("13.99"), "USD"),
            Money(Decimal("13.99"), "USD"),
            datetime(2027, 1, 15, tzinfo=UTC),
        )
        pass_month = Offer("standard", "pass_1", Money(Decimal("9.99"), "USD"))
        page.set_account(account)
        page.set_prices(PriceList((plus_month, pass_month)))

        notice = page.checkout_notice
        assert notice.objectName() == "upgrade.checkout_notice"
        assert page.auto_renewal.isVisibleTo(page)
        assert notice.isVisibleTo(page)

        html = notice.text()
        links = re.findall(r'<a\b[^>]*\bhref="([^"]+)"[^>]*>([^<]+)</a>', html)
        assert links == [
            (AUTO_RENEWAL_TERMS, "terms"),
            (WITHDRAW_PURCHASE, "refund policy"),
        ]
        document = QTextDocument()
        document.setHtml(html)
        assert (
            document.toPlainText()
            == "Plus renews automatically until you cancel. See our terms and refund policy."
        )

        page.auto_renewal.click()
        notice.linkActivated.emit(QUrl(AUTO_RENEWAL_TERMS).toString())
        notice.linkActivated.emit(QUrl(WITHDRAW_PURCHASE).toString())
        assert opened == [
            "https://polyglotic.io/terms/#plus",
            "https://polyglotic.io/terms/#plus",
            "https://polyglotic.io/refunds/",
        ]

        pass_button = next(
            button
            for button in page._group.buttons()
            if button.accessibleName().startswith("Standard ")
        )
        pass_button.setChecked(True)
        assert not page.auto_renewal.isVisibleTo(page)
        assert not notice.isVisibleTo(page)
    finally:
        page.deleteLater()


def test_all_shipped_locales_translate_checkout_notice_with_placeholders() -> None:
    root = Path(__file__).resolve().parents[2] / "translations"
    files = sorted(
        path for path in root.glob("polyglotic_*.ts") if path.name != "polyglotic_en.ts"
    )
    assert len(files) == 21
    for path in files:
        tree = ET.parse(path)
        upgrade_ctx = next(
            ctx for ctx in tree.findall("context") if ctx.findtext("name") == "Upgrade"
        )
        messages = {
            (msg.findtext("source") or ""): (msg.findtext("translation") or "").strip()
            for msg in upgrade_ctx.findall("message")
        }
        for key in ("terms", "refund policy", CHECKOUT_NOTICE_SOURCE):
            assert messages.get(key), f"{path.name}: missing {key!r}"
        translated = messages[CHECKOUT_NOTICE_SOURCE]
        assert "{terms}" in translated, f"{path.name}: missing {{terms}}"
        assert "{refund_policy}" in translated, (
            f"{path.name}: missing {{refund_policy}}"
        )
