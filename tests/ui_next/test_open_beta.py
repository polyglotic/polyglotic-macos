"""Open-beta controls with in-memory account, price, code and checkout
responses. The code typed here is made up: real ones live only on the server."""

import json
import os
import subprocess
import sys
from collections.abc import Callable, Iterator
from dataclasses import asdict, replace
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from threading import Event, get_ident

import pytest
from PySide6.QtCore import QDate, QEvent, QLocale, Qt, QTimer, QTranslator, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLabel
from tests.fake_server import wait_until
from tests.fakes import MemoryCredentialStore
from tests.shell.test_shell_net import record_in_subprocess
from tests.ui.test_first_run_fit import WORK_AREA, LaptopScreen
from tools.i18n import __main__ as i18n
from tools.i18n import ts

from polyglotic_desktop.connection import open_beta, tls
from polyglotic_desktop.core.shared.open_beta import (
    Account,
    Allowance,
    ChangePreview,
    CodeOffer,
    Money,
    Offer,
    PriceList,
    ScheduledSwitch,
    Subscription,
)
from polyglotic_desktop.core.shared.papers import CONTACT_EMAIL
from polyglotic_desktop.ports.credentials import DeviceCredentials
from polyglotic_desktop.ports.open_beta import AccountError, Region
from polyglotic_desktop.ui import theme
from polyglotic_desktop.ui.interface_language import ENGLISH, OFFERED, install
from polyglotic_desktop.ui.open_beta import (
    PIPL_CONSENT,
    PIPL_NOTICE,
    AccountWork,
    EmailSignIn,
    account_error,
    request_sign_in_region,
    sign_in_region,
)
from polyglotic_desktop.ui_next import style
from polyglotic_desktop.ui_next.controls import Card
from polyglotic_desktop.ui_next.upgrade import (
    Billing,
    ChangeResult,
    ChangeStatus,
    UpgradePage,
    money,
)

ACCOUNT = Account("account", "open_beta", True, "beta_free", Allowance(10))
PAYING = Account("account", "open_beta", True, "plus", None, None, "paddle")
RENEWAL = datetime(2027, 11, 22, 13, tzinfo=UTC)
NEXT_MONTH = datetime(2026, 12, 22, 13, tzinfo=UTC)
TODAY = datetime(2026, 11, 22, 13, tzinfo=UTC)
TEST_CODE = "fixture-code"


def usd(amount: str) -> Money:
    return Money(Decimal(amount), "USD")


def cny(amount: str) -> Money:
    return Money(Decimal(amount), "CNY")


PLUS = (
    Offer("plus", "month", usd("13.99"), usd("13.99"), NEXT_MONTH),
    Offer("plus", "year", usd("99.00"), usd("119.00"), RENEWAL),
)
LITE = (
    Offer("lite", "month", usd("8.99"), usd("8.99"), NEXT_MONTH),
    Offer("lite", "year", usd("79.00"), usd("79.00"), RENEWAL),
)
PASSES = tuple(
    Offer(plan, period, cny(price))
    for plan, prices in (
        ("standard", ("59.66", "106.88", "178.88")),
        ("premium", ("113.66", "205.88", "348.88")),
    )
    for period, price in zip(("pass_3", "pass_6", "pass_12"), prices, strict=True)
)


STACK_ENDS = datetime(2027, 8, 22, 13, tzinfo=UTC)
# what a subscriber is offered: each option a change, as the server marks it
CHANGES = (
    *(replace(offer, change_mode="next_period") for offer in LITE),
    *(replace(offer, change_mode="prorated_immediately") for offer in PLUS),
)


def unexpected(*_: object) -> None:
    raise AssertionError("not asked for in this test")


def billing(
    checkout: Callable[..., None] = unexpected,
    check_code: Callable[..., None] = unexpected,
    preview: Callable[..., None] = unexpected,
    change: Callable[..., None] = unexpected,
    connection_check: Callable[..., None] | None = None,
) -> Billing:
    return Billing(
        checkout,
        check_code,
        preview,
        change,
        connection_check=connection_check,
    )


def short_date(moment: datetime) -> str:
    return QLocale().toString(
        QDate(moment.astimezone().date()), QLocale.FormatType.ShortFormat
    )


def cards(page: UpgradePage) -> list[str]:
    titles = []
    for index in range(page.choices.count()):
        item = page.choices.itemAt(index)
        card = item.widget() if item is not None else None
        assert isinstance(card, Card) and card.title is not None
        titles.append(card.title.text())
    return titles


def choose(page: UpgradePage, name: str) -> None:
    next(
        button
        for button in page._group.buttons()
        if button.accessibleName().startswith(name)
    ).setChecked(True)


@pytest.fixture(autouse=True)
def windows_deleted(qapp: QApplication) -> Iterator[None]:
    before = set(qapp.topLevelWidgets())
    yield
    for widget in qapp.topLevelWidgets():
        if widget not in before:
            widget.deleteLater()
    qapp.sendPostedEvents(None, QEvent.Type.DeferredDelete)


def _pumping(test: bool) -> bool:
    QTest.qWait(1)
    return test


def test_sign_in_region_request_leaves_the_gui_event_loop_available(
    qapp: QApplication,
) -> None:
    release = Event()
    gui_thread = get_ident()
    work = AccountWork(qapp)
    turns: list[int] = []
    results: list[tuple[Region | AccountError | None, int]] = []

    def read() -> Region:
        release.wait(2)
        return Region("AU")

    def receive(result: Region | AccountError | None) -> None:
        results.append((result, get_ident()))

    QTimer.singleShot(0, lambda: turns.append(get_ident()))
    try:
        request_sign_in_region(read, work, receive)
        assert work.busy and not turns
        wait_until(lambda: _pumping(bool(turns)))
        assert turns == [gui_thread]
        assert work.busy and not results
    finally:
        release.set()

    wait_until(lambda: _pumping(bool(results)))
    assert results == [(Region("AU"), gui_thread)]
    assert not work.busy
    work.deleteLater()


@pytest.mark.parametrize(
    ("status", "beta_confirmed", "invite_only"),
    [(404, False, True), (404, True, False), (502, False, False), (None, False, False)],
)
def test_email_sign_in_only_falls_back_for_an_unconfirmed_servers_missing_route(
    qapp: QApplication,
    caplog: pytest.LogCaptureFixture,
    status: int | None,
    beta_confirmed: bool,
    invite_only: bool,
) -> None:
    failure = AccountError("untrusted error text", status=status)

    def read() -> Region:
        raise failure

    with caplog.at_level("INFO"):
        result = sign_in_region(read, qapp, beta_confirmed=beta_confirmed)
    assert result is (None if invite_only else failure)
    assert ("using invite-code sign-in" in caplog.text) is invite_only
    assert ("keeping email sign-in" in caplog.text) is not invite_only
    assert "untrusted error text" not in caplog.text


def test_mainland_sign_in_asks_for_separate_consent_before_requesting_code(
    qapp: QApplication,
) -> None:
    started: list[tuple[bool, bool]] = []

    def start(email: str, marketing: bool, cross_border: bool, zone: str) -> str:
        assert email == "learner@example.test" and zone
        started.append((marketing, cross_border))
        return "challenge"

    def verify(challenge: str, code: str) -> Account:
        assert (challenge, code) == ("challenge", "012345")
        return ACCOUNT

    dialog = EmailSignIn(lambda: Region("CN"), start, verify, lambda _: None)
    dialog.show()
    wait_until(lambda: _pumping(dialog.consent.isVisible()))
    notice = dialog.notice.findChild(QLabel)
    assert notice is not None
    assert "Polyglotic" in notice.text()
    assert notice.text() == PIPL_NOTICE
    # PIPL art. 39: the overseas recipient and its contact, the purposes and
    # kinds of data, retention, and how to exercise rights or withdraw.
    for part in (
        "澳大利亚的 Polyglotic",
        CONTACT_EMAIL,
        "实时字幕、翻译和账户服务",
        "音频和账户数据",
        "处理后不保存",
        "行使查阅、更正、删除",
        "撤回本同意",
    ):
        assert part in PIPL_NOTICE, part
    assert dialog.consent.text() == PIPL_CONSENT
    for required in (
        "澳大利亚的 Polyglotic",
        "hello@polyglotic.io",
        "实时字幕、翻译和账户服务",
        "音频和账户数据",
        "处理后不保存",
        "查阅、更正、删除",
        "撤回本同意",
    ):
        assert required in notice.text()
    assert not dialog.consent.isChecked()
    assert not dialog.marketing.isVisible()
    assert dialog.invite.isVisible()
    dialog.email.setText("learner@example.test")
    assert not dialog.ok.isEnabled() and not started
    dialog.age.setChecked(True)
    dialog.consent.setChecked(True)
    dialog.ok.click()
    wait_until(lambda: _pumping(dialog.code.isVisible()))
    assert started == [(False, True)]
    dialog.code.setText("012345")
    dialog.ok.click()
    wait_until(lambda: _pumping(dialog.account is ACCOUNT))


def test_email_sign_in_presents_invite_codes_as_the_alternative(
    qapp: QApplication,
) -> None:
    def start(_: str, _marketing: bool, _cross_border: bool, _zone: str) -> str:
        raise AssertionError("not started")

    def verify(_: str, _code: str) -> Account:
        raise AssertionError("not verified")

    dialog = EmailSignIn(lambda: Region("AU"), start, verify, lambda _: None)
    dialog.show()
    wait_until(lambda: _pumping(dialog._region_ready))
    assert dialog.invite.text() == "Use an invite code instead"


def test_email_sign_in_step_is_only_part_of_first_run(qapp: QApplication) -> None:
    args = (
        lambda: Region("AU"),
        lambda *_: "challenge",
        lambda *_: ACCOUNT,
        lambda _: None,
    )
    standalone = EmailSignIn(*args)
    first_run = EmailSignIn(*args, first_run=True)

    assert standalone.step.isHidden()
    assert not first_run.step.isHidden()


@pytest.mark.parametrize(
    ("country", "age", "shown"),
    [
        ("BR", 18, True),
        ("CA", 14, True),
        ("DE", 16, True),
        ("AU", 13, False),
        ("US", 13, False),
    ],
)
@pytest.mark.parametrize("size", ["normal", "largest"])
def test_sign_in_requires_the_markets_minimum_age(
    qapp: QApplication,
    monkeypatch: pytest.MonkeyPatch,
    country: str,
    age: int,
    shown: bool,
    size: str,
) -> None:
    started: list[tuple[str, bool, bool]] = []

    def start(email: str, marketing: bool, cross_border: bool, _zone: str) -> str:
        started.append((email, marketing, cross_border))
        return "challenge"

    def verify(challenge: str, code: str) -> Account:
        assert (challenge, code) == ("challenge", "012345")
        return ACCOUNT

    style.use_app_text_size(size)
    dialog = EmailSignIn(
        lambda: Region(country),
        start,
        verify,
        None,
        first_run=True,
    )
    dialog.setStyleSheet(
        style.stylesheet(style.Theme(asdict(theme.palette("light")), dark=False))
    )
    monkeypatch.setattr(dialog, "screen", lambda: LaptopScreen())
    dialog.show()
    wait_until(lambda: _pumping(dialog._region_ready))
    assert dialog.age.isVisible() is shown
    assert WORK_AREA.contains(dialog.frameGeometry())
    dialog.email.setText("learner@example.test")
    if shown:
        assert str(age) in dialog.age.text() and not dialog.ok.isEnabled()
        QTest.keyClick(dialog.email, Qt.Key.Key_Return)
        assert dialog.email.isEnabled()
        assert not started
        dialog.age.click()
    assert dialog.ok.isEnabled()
    QTest.keyClick(dialog.email, Qt.Key.Key_Return)
    wait_until(lambda: _pumping(dialog.code.isVisible()))
    assert WORK_AREA.contains(dialog.frameGeometry())
    assert started == [("learner@example.test", False, False)]
    dialog.code.setText("012345")
    QTest.keyClick(dialog.code, Qt.Key.Key_Return)
    wait_until(lambda: _pumping(dialog.account is ACCOUNT))


@pytest.mark.parametrize("reached", [True, False])
def test_connection_can_be_checked_before_payment(
    qapp: QApplication, reached: bool
) -> None:
    page = UpgradePage(billing(connection_check=lambda receive: receive(reached)))
    page.connection_check.click()
    expected = "can reach" if reached else "can’t reach"
    assert expected in page.connection_result.text()


def test_the_connection_result_takes_no_room_until_there_is_one(
    qapp: QApplication,
) -> None:
    """1098: the check's result, empty, kept a gap under Check connection on
    every Upgrade page. It shows only once there are words: Checking, then
    the answer."""
    answers: list[Callable[[bool], None]] = []
    page = UpgradePage(billing(connection_check=answers.append))
    assert page.connection_result.isHidden()
    page.connection_check.click()
    assert not page.connection_result.isHidden()
    assert "Checking" in page.connection_result.text()
    (answer,) = answers
    answer(False)
    assert not page.connection_result.isHidden()
    assert "can’t reach" in page.connection_result.text()


def test_desktop_and_phone_share_the_selected_checkout(
    qapp: QApplication,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    url = "https://checkout.example.test/pay"
    requests: list[tuple[Offer, str | None]] = []
    opened: list[str] = []

    def checkout(
        offer: Offer, code: str | None, receive: Callable[[QUrl | str], None]
    ) -> None:
        requests.append((offer, code))
        receive(QUrl(url))

    def open_url(location: QUrl) -> bool:
        opened.append(location.toString())
        return True

    monkeypatch.setattr(QDesktopServices, "openUrl", open_url)
    page = UpgradePage(billing(checkout=checkout))
    page.set_account(ACCOUNT)
    page.set_prices(PriceList(PLUS))
    page.show()
    assert "US$119.00" in page.renewal.text()
    # a free account buys: nothing to review
    assert not page.review.isVisible() and not page.confirm.isVisible()
    assert page.pay_phone.text() == "Show payment QR code"
    page.pay_phone.click()
    wait_until(lambda: _pumping(page.qr.isVisible()))
    assert page.qr.pixmap() is not None and not page.qr.pixmap().isNull()
    assert page.message.text() == "Scan the QR code to pay on your phone."
    page.pay_here.click()
    assert requests == [(PLUS[1], None)]
    assert opened == [url]
    assert "% of today" in page.current_plan.text()


@pytest.mark.parametrize(
    ("country", "currency", "tax_note", "price"),
    [
        ("NO", "USD", "Taxes may be added at checkout.", "US$99.00"),
        ("DE", "USD", "Taxes may be added at checkout.", "US$99.00"),
        ("AU", "AUD", "Includes GST.", "A$149.00"),
    ],
)
def test_launch_catalogue_shows_the_servers_currency_and_tax_note(
    qapp: QApplication,
    monkeypatch: pytest.MonkeyPatch,
    country: str,
    currency: str,
    tax_note: str,
    price: str,
) -> None:
    """1364: exercise v0.1.16's decoded quote through the real Upgrade widget."""
    device = DeviceCredentials(f"install-{country}", f"device-{country}")
    wire = {
        "prices": [
            {
                "plan": "plus",
                "period": "year",
                "currency": currency,
                "amount": "99.00" if currency == "USD" else "149.00",
                "renewal_amount": "119.00" if currency == "USD" else "179.00",
                "renewal_at": "2027-12-01T00:00:00Z",
            }
        ],
        "offer": None,
        "tax_note": tax_note,
    }

    def send(*_: object, **__: object) -> object:
        from tests.test_open_beta import Reply

        return Reply(json.dumps(wire).encode())

    monkeypatch.setattr(tls, "urlopen", send)
    decoded = open_beta.Accounts(
        "https://example.test", MemoryCredentialStore(device)
    ).prices(device)
    page = UpgradePage(billing())
    page.set_account(ACCOUNT)
    page.set_prices(decoded)

    assert country not in page.tax_note.text()
    assert page.tax_note.text() == tax_note
    assert page.tax_note.isVisibleTo(page)
    assert price in " ".join(label.text() for label in page.findChildren(QLabel))
    renewal = "179.00" if currency == "AUD" else "119.00"
    assert renewal in page.renewal.text()


@pytest.mark.parametrize(
    ("country", "country_name"), [("TR", "Türkiye"), ("CN", "China")]
)
def test_refresh_beta_shows_market_refusal_and_clears_quote(
    tmp_path: Path,
    country: str,
    country_name: str,
) -> None:
    """1364: the production refresh delivers the refusal to the real widget."""
    result = record_in_subprocess("upgrade_market_refusal", tmp_path / country)
    refusal = result["notes"]["upgrade_refusal"]
    words = refusal["message"]
    assert words == "Polyglotic isn’t available for purchase in your region."
    assert country not in words and country_name not in words
    assert refusal == {
        "message": words,
        "choices": 0,
        "renewal_visible": False,
        "tax_visible": False,
    }


def test_money_keeps_the_servers_decimals_and_an_unmistakable_sign(
    qapp: QApplication,
) -> None:
    assert money(usd("13.99")) == "US$13.99"
    assert money(usd("99.00")) == "US$99.00"
    yen = QLocale().toString(1250.0, "f", 0)
    assert money(Money(Decimal(1250), "JPY")) == f"JP¥{yen}"
    assert money(Money(Decimal("39.99"), "PLN")) == "PLN 39.99"


def test_lite_has_a_card_only_when_the_servers_prices_include_it(
    qapp: QApplication,
) -> None:
    page = UpgradePage(billing())
    page.set_account(ACCOUNT)
    page.set_prices(PriceList(PLUS))
    assert cards(page) == ["Monthly", "Yearly"]  # Lite is off: Plus alone
    page.set_prices(PriceList((*PLUS, *LITE)))
    assert cards(page) == ["Lite", "Plus"]
    assert page._choice == PLUS[1]  # yearly Plus stays the recommended one
    choose(page, "Lite Monthly")
    assert "US$8.99" in page.renewal.text()
    assert "Listening allowance" in page.benefits.text()
    assert page.auto_renewal.isVisibleTo(page)
    # a Lite price without its renewal terms can't be shown honestly
    page.set_prices(PriceList((*PLUS, Offer("lite", "month", usd("8.99")))))
    assert cards(page) == ["Monthly", "Yearly"]
    page.deleteLater()


def test_regional_renewing_terms_keep_the_server_offer_and_pass_separate(
    qapp: QApplication,
) -> None:
    bought: list[Offer] = []

    def checkout(
        offer: Offer, _code: str | None, receive: Callable[[QUrl | str], None]
    ) -> None:
        bought.append(offer)
        receive(QUrl("https://checkout.example.test/pay"))

    renewing = (
        PLUS[0],
        Offer("plus", "quarter", usd("37.00"), usd("37.00"), NEXT_MONTH),
        Offer("plus", "half", usd("70.00"), usd("70.00"), NEXT_MONTH),
        PLUS[1],
    )
    one_off = Offer("premium", "pass_3", usd("45.00"))
    page = UpgradePage(billing(checkout=checkout))
    page.set_account(ACCOUNT)
    page.set_prices(PriceList((*renewing, one_off)))
    page.show()

    for offer, name in zip(
        renewing,
        ("Plus Monthly", "Plus Every 3 months", "Plus Every 6 months", "Plus Yearly"),
        strict=True,
    ):
        choose(page, name)
        page.pay_here.click()
        assert bought[-1] is offer

    choose(page, "Premium 3-month pass")
    assert "ends automatically" in page.renewal.text()
    page.pay_here.click()
    assert bought[-1] is one_off
    assert one_off.period == "pass_3"

    page.set_prices(PriceList((renewing[0], renewing[1], renewing[3])))
    assert "Every 6 months" not in cards(page)
    assert all(button.text() != "Every 6 months" for button in page._group.buttons())


def test_daily_free_allowance_is_qualified_and_not_shown_as_a_paid_guarantee(
    qapp: QApplication,
) -> None:
    page = UpgradePage(billing())
    page.set_account(ACCOUNT)
    words = page.free_allowance.text()
    assert "A daily free allowance: about 20 minutes of listening.*" in words
    assert "Available while capacity allows" in words
    assert "can vary" in words and "less at busy times" in words
    assert "guarante" not in words.casefold()
    assert "10% of today’s allowance left" in page.current_plan.text()

    page.set_account(PAYING)
    assert page.free_allowance.text() == ""


def test_new_upgrade_copy_is_drafted_in_each_language(
    qapp: QApplication,
) -> None:
    """Every offered compiled catalog renders the new buyer-facing copy.

    Using the page (rather than translating isolated strings) also proves that
    amounts and the server's renewal date survive translated placeholders.
    """
    i18n.build()
    source_allowance = (
        "A daily free allowance: about 20 minutes of listening.*\n"
        "*Available while capacity allows. The amount can vary and may be "
        "less at busy times."
    )
    independent_sources = tuple(
        (source, form)
        for source in (
            "Every {months} months",
            "{price} for the first {months} months",
            "{price} every {months} months",
        )
        for form in ("three-month term", "six-month term")
    )
    shared_sources = (
        "Renews at {price} on {date}. Cancel any time.",
        source_allowance,
    )

    for language in (code for code in OFFERED if code != ENGLISH):
        catalog = ts.read(i18n.ts_path(language))
        expected = {
            key: catalog.translations[("Upgrade", *key)].forms[0]
            for key in independent_sources
        }
        expected.update(
            {
                (source, ""): catalog.translations[("Upgrade", source, "")].forms[0]
                for source in shared_sources
            }
        )
        assert all(expected.values())
        installed: list[QTranslator] = install(qapp, language)
        try:
            quarter = Offer("plus", "quarter", usd("31.25"), usd("40.75"), NEXT_MONTH)
            half = Offer("plus", "half", usd("61.50"), usd("75.25"), RENEWAL)
            page = UpgradePage(billing())
            page.set_account(ACCOUNT)
            page.set_prices(PriceList((quarter, half)))

            assert (
                expected[("Every {months} months", "three-month term")].format(months=3)
                in cards(page)[0]
            )
            assert (
                expected[("Every {months} months", "six-month term")].format(months=6)
                in cards(page)[1]
            )
            # The real card labels contain the exact introductory amounts.
            labels = [label.text() for label in page.findChildren(QLabel)]
            assert (
                expected[
                    ("{price} for the first {months} months", "three-month term")
                ].format(price=money(quarter.price), months=3)
                in labels
            )
            assert (
                expected[
                    ("{price} for the first {months} months", "six-month term")
                ].format(price=money(half.price), months=6)
                in labels
            )
            for button, offer in zip(
                page._group.buttons(), (quarter, half), strict=True
            ):
                button.setChecked(True)
                assert offer.renewal_price is not None
                assert offer.renewal_at is not None
                assert page.renewal.text() == expected[
                    ("Renews at {price} on {date}. Cancel any time.", "")
                ].format(
                    price=money(offer.renewal_price),
                    date=short_date(offer.renewal_at),
                )
            assert page.free_allowance.text() == expected[(source_allowance, "")]
        finally:
            for translator in installed:
                qapp.removeTranslator(translator)
            page.deleteLater()
            QLocale.setDefault(QLocale("en"))


@pytest.mark.parametrize(
    ("language", "three", "six"),
    (
        (
            "ru",
            (
                "Каждые 3 месяца",
                "{price} за первые 3 месяца",
                "{price} каждые 3 месяца",
            ),
            (
                "Каждые 6 месяцев",
                "{price} за первые 6 месяцев",
                "{price} каждые 6 месяцев",
            ),
        ),
        (
            "pl",
            (
                "Co 3 miesiące",
                "{price} za pierwsze 3 miesiące",
                "{price} co 3 miesiące",
            ),
            (
                "Co 6 miesięcy",
                "{price} za pierwsze 6 miesięcy",
                "{price} co 6 miesięcy",
            ),
        ),
        (
            "cs",
            ("Každé 3 měsíce", "{price} za první 3 měsíce", "{price} každé 3 měsíce"),
            (
                "Každých 6 měsíců",
                "{price} za prvních 6 měsíců",
                "{price} každých 6 měsíců",
            ),
        ),
        (
            "uk",
            ("Кожні 3 місяці", "{price} за перші 3 місяці", "{price} кожні 3 місяці"),
            (
                "Кожні 6 місяців",
                "{price} за перші 6 місяців",
                "{price} кожні 6 місяців",
            ),
        ),
    ),
)
def test_three_and_six_month_terms_use_independent_grammatical_forms(
    qapp: QApplication,
    language: str,
    three: tuple[str, str, str],
    six: tuple[str, str, str],
) -> None:
    """The real page uses each term's noun form in all three buyer messages."""
    i18n.build()
    installed = install(qapp, language)
    try:
        quarter = Offer(
            "plus",
            "quarter",
            usd("31.25"),
            usd("40.75"),
            NEXT_MONTH,
            change_mode="next_period",
        )
        half = Offer(
            "plus",
            "half",
            usd("61.50"),
            usd("75.25"),
            RENEWAL,
            change_mode="next_period",
        )
        page = UpgradePage(billing())
        page.set_account(PAYING)
        page.set_prices(PriceList((quarter, half)))

        for index, (button, offer, expected) in enumerate(
            zip(page._group.buttons(), (quarter, half), (three, six), strict=True)
        ):
            cadence, introductory, renewal = expected
            assert cadence in cards(page)[index]
            intro = [
                item.text()
                for item in page.findChildren(QLabel)
                if money(offer.price) in item.text()
            ]
            assert introductory.format(price=money(offer.price)) in intro
            button.setChecked(True)
            assert renewal.format(price=money(offer.price)) in page.renewal.text()
    finally:
        for translator in installed:
            qapp.removeTranslator(translator)
        page.deleteLater()
        QLocale.setDefault(QLocale("en"))


def test_a_valid_code_shows_its_offer_and_checkout_uses_it(
    qapp: QApplication,
) -> None:
    checked: list[str] = []
    bought: list[tuple[Offer, str | None]] = []
    answers: list[PriceList | str] = [
        "That code isn’t available. Check it and try again.",
        PriceList(PASSES, CodeOffer("community_pass_prices")),
    ]

    def check_code(typed: str, receive: Callable[[PriceList | str], None]) -> None:
        checked.append(typed)
        receive(answers.pop(0))

    def checkout(
        offer: Offer, code: str | None, receive: Callable[[QUrl | str], None]
    ) -> None:
        bought.append((offer, code))
        receive("stop here")

    page = UpgradePage(billing(checkout=checkout, check_code=check_code))
    page.set_account(ACCOUNT)
    page.set_prices(PriceList(PLUS))
    page.show()
    assert page.have_code.isVisible() and not page.code.isVisible()
    assert not page.code_offer.isVisible()
    page.have_code.click()
    assert page.code.isVisible() and not page.apply_code.isEnabled()
    page.code.setText("wrong")
    page.apply_code.click()
    assert "isn’t available" in page.code_message.text()
    assert cards(page) == ["Monthly", "Yearly"] and not page.code_applied
    page.code.setText(f" {TEST_CODE} ")
    page.apply_code.click()
    assert checked == ["wrong", TEST_CODE]
    assert page.code_applied
    assert page.code_offer.isVisible()
    assert page.code_offer.text() == "Code applied: community pass prices."
    assert cards(page) == ["Standard", "Premium"]
    assert not page.code.isVisible() and page.remove_code.isVisible()
    assert page.code.text() == ""  # the code isn't left on the page
    # the account's own prices arriving again don't take the code's away
    page.set_prices(PriceList(PLUS))
    assert cards(page) == ["Standard", "Premium"]
    choose(page, "Standard 6-month pass")
    page.pay_here.click()
    assert bought == [(PASSES[1], TEST_CODE)]
    page.remove_code.click()
    assert cards(page) == ["Monthly", "Yearly"] and not page.code_applied
    assert not page.code_offer.isVisible() and page.have_code.isVisible()
    page.pay_here.click()
    assert bought[-1] == (PLUS[1], None)
    page.deleteLater()


def test_a_percent_code_and_an_offer_saved_on_the_account_are_said(
    qapp: QApplication,
) -> None:
    discounted = (
        Offer("plus", "month", usd("10.49"), usd("13.99"), NEXT_MONTH),
        Offer("plus", "year", usd("74.25"), usd("119.00"), RENEWAL),
    )
    page = UpgradePage(billing())
    page.set_account(ACCOUNT)
    # saved on the account already (Account's "Redeem a code"): no typing
    page.set_prices(PriceList(discounted, CodeOffer("percent_off_first_period", 25)))
    page.show()
    assert page.code_offer.text() == "Code applied: 25% off your first payment."
    assert not page.code_applied and not page.remove_code.isVisible()
    prices = [
        label.text()
        for label in page.findChildren(type(page.renewal))
        if "for the first" in label.text()
    ]
    assert prices == ["US$10.49 for the first month", "US$74.25 for the first year"]
    assert "US$119.00" in page.renewal.text()  # what it renews at
    page.clear()  # another account
    assert not page.code_offer.isVisible() and not page.has_prices
    page.deleteLater()


def test_a_plan_change_shows_todays_and_the_next_charge_before_confirming(
    qapp: QApplication,
) -> None:
    preview = ChangePreview(
        "preview-1",
        "plus",
        "year",
        "prorated_immediately",
        usd("92.47"),
        usd("119.00"),
        RENEWAL,
        TODAY,
    )
    asked: list[Offer] = []
    confirmed: list[ChangePreview] = []

    def preview_of(
        offer: Offer, receive: Callable[[ChangePreview | str | None], None]
    ) -> None:
        asked.append(offer)
        receive(preview)

    def change(
        reviewed: ChangePreview, receive: Callable[[QUrl | str | None], None]
    ) -> None:
        confirmed.append(reviewed)
        receive(None)

    page = UpgradePage(billing(preview=preview_of, change=change))
    page.set_account(PAYING)
    page.set_prices(PriceList(CHANGES))
    page.show()
    # nothing can be paid or confirmed before the review
    assert page.review.isVisible() and page.review.isEnabled()
    assert not page.pay_here.isVisible() and not page.pay_phone.isVisible()
    assert not page.confirm.isVisible() and not page.preview.isVisible()
    page.review.click()
    assert asked == [CHANGES[3]] and not confirmed
    assert page.preview.text().split("\n") == [
        "Today: US$92.47",
        f"Next payment: US$119.00 on {short_date(RENEWAL)}",
    ]
    assert page.confirm.isVisible() and not page.review.isVisible()
    # the review's card has the room its lines need: no empty message line
    # counted in (it squeezed the card by a line in the UI lab)
    qapp.processEvents()
    assert not page.message.isVisible()
    assert page.pay.height() >= page.pay.minimumSizeHint().height()
    # the allowance ticking over while it's read doesn't lose the review
    page.set_account(PAYING)
    assert page.confirm.isVisible()
    page.confirm.click()
    assert confirmed == [preview]
    assert page.message.text() == "Done. Your plan is updating."
    assert page.review.isVisible() and not page.confirm.isVisible()
    # choosing another offer always starts from a fresh review
    page.review.click()
    choose(page, "Lite Monthly")
    assert page.review.isVisible() and not page.preview.isVisible()
    page.deleteLater()


def test_a_confirmation_timeout_waits_for_the_account_poll(qapp: QApplication) -> None:
    preview = ChangePreview(
        "preview-1",
        "plus",
        "year",
        "prorated_immediately",
        usd("92.47"),
        usd("119.00"),
        RENEWAL,
        TODAY,
    )
    callbacks: list[Callable[[ChangeResult], None]] = []
    page = UpgradePage(
        billing(
            preview=lambda _offer, receive: receive(preview),
            change=lambda _preview, receive: callbacks.append(receive),
        )
    )
    try:
        before = replace(PAYING, renews_at=NEXT_MONTH)
        page.set_account(before)
        page.set_prices(PriceList(CHANGES))
        page.show()
        page.review.click()
        page.confirm.click()
        callbacks[0](ChangeStatus.PENDING)
        page.set_account(before)
        assert page.message.text() == "Your plan change is still being confirmed."
        assert page.paying and not page.review.isEnabled()
        page.set_account(replace(before, renews_at=RENEWAL))
        assert page.message.text() == "Done. Your plan is updating."
        assert not page.paying and page.review.isEnabled()
    finally:
        page.deleteLater()


@pytest.mark.parametrize(
    ("code", "retry_after", "expected"),
    [
        ("malformed_code", None, "That code isn't valid. Check it and try again."),
        ("too_many_attempts", 79200, "Too many attempts. Try again in 22 hours."),
        (
            "too_many_attempts",
            75,
            "Too many attempts. Try again in 1 minute and 15 seconds.",
        ),
        (
            "plan_offer_not_available",
            None,
            "This plan is unavailable for your account.",
        ),
        (
            "offer_checkout_pending",
            None,
            "Finish paying in the open checkout, or try again in about 30 minutes.",
        ),
        (
            "change_pending",
            None,
            "Finish paying in the open checkout, or try again in about 30 minutes.",
        ),
    ],
)
def test_open_beta_refusals_give_the_next_step(
    qapp: QApplication, code: str, retry_after: int | None, expected: str
) -> None:
    assert expected in account_error(AccountError(code, retry_after))


def test_a_downgrade_says_from_when_and_charges_nothing_today(
    qapp: QApplication,
) -> None:
    preview = ChangePreview(
        "preview-2",
        "lite",
        "month",
        "next_period",
        usd("0.00"),
        usd("8.99"),
        NEXT_MONTH,
        NEXT_MONTH,
    )
    page = UpgradePage(
        billing(
            preview=lambda _offer, receive: receive(preview),
            change=lambda _preview, receive: receive(None),
        )
    )
    page.set_account(PAYING)
    page.set_prices(PriceList(CHANGES))
    page.show()
    choose(page, "Lite Monthly")
    page.review.click()
    date = short_date(NEXT_MONTH)
    assert page.preview.text().split("\n") == [
        "Today: US$0.00",
        f"Next payment: US$8.99 on {date}",
        f"Switches to Lite, monthly, on {date}.",
    ]
    page.confirm.click()
    assert page.message.text() == f"Done. Lite starts from {date}."
    page.deleteLater()


def test_a_pass_upgrade_is_reviewed_then_paid_and_a_further_pass_stacks(
    qapp: QApplication,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ends = datetime(2027, 2, 22, 13, tzinfo=UTC)
    upgrade = ChangePreview(
        "preview-3", "premium", "pass_3", "pass_upgrade", cny("36.00")
    )
    answers: list[ChangePreview | str | None] = [
        upgrade,
        None,  # change_not_available: a further pass of the plan it holds
        ChangePreview(
            "preview-4",
            "premium",
            "pass_6",
            "pass_upgrade",
            cny("80.00"),
            pass_ends_at=ends,
        ),
        "The price has changed. Review the change again.",
    ]
    changed: list[ChangePreview] = []
    bought: list[tuple[Offer, str | None]] = []
    opened: list[str] = []

    def open_url(location: QUrl) -> bool:
        opened.append(location.toString())
        return True

    monkeypatch.setattr(QDesktopServices, "openUrl", open_url)

    def change(
        reviewed: ChangePreview, receive: Callable[[QUrl | str | None], None]
    ) -> None:
        changed.append(reviewed)
        receive(QUrl("https://checkout.example.test/upgrade"))

    def checkout(
        offer: Offer, code: str | None, receive: Callable[[QUrl | str], None]
    ) -> None:
        bought.append((offer, code))
        receive(QUrl("https://checkout.example.test/pass"))

    page = UpgradePage(
        billing(
            checkout=checkout,
            preview=lambda _offer, receive: receive(answers.pop(0)),
            change=change,
        )
    )
    page.set_account(Account("account", "open_beta", True, "standard", Allowance(80)))
    stack = replace(PASSES[1], pass_ends_at=STACK_ENDS)  # the server's date
    page.set_prices(PriceList((PASSES[0], stack, *PASSES[2:])))
    page.show()
    choose(page, "Premium 3-month pass")
    assert not page.pay_here.isVisible()
    page.review.click()
    assert page.preview.text().split("\n") == [
        "Today: CN¥36.00",
        "Your pass keeps its end date.",
    ]
    assert page.pay_here.isVisible() and page.pay_phone.isVisible()
    assert not page.confirm.isVisible()
    page.pay_here.click()
    assert changed == [upgrade] and not bought
    assert opened == ["https://checkout.example.test/upgrade"]
    # a further Standard pass isn't a change: it's bought, and starts later
    choose(page, "Standard 6-month pass")
    page.review.click()
    assert page.preview.text().split("\n") == [
        "Today: CN¥106.88",
        "This pass starts when your current pass ends.",
        f"Your pass then runs until {short_date(STACK_ENDS)}.",
    ]
    page.pay_here.click()
    assert bought == [(stack, None)]
    # when the server says the pass's end date, it's shown
    choose(page, "Premium 6-month pass")
    page.review.click()
    assert f"Your pass then runs until {short_date(ends)}." in page.preview.text()
    # a refusal leaves nothing to pay
    choose(page, "Premium 12-month pass")
    page.review.click()
    assert page.message.text() == "The price has changed. Review the change again."
    assert page.review.isVisible() and not page.pay_here.isVisible()
    page.deleteLater()


def test_a_change_the_server_wont_preview_is_never_confirmed(
    qapp: QApplication,
) -> None:
    page = UpgradePage(billing(preview=lambda _offer, receive: receive(None)))
    page.set_account(PAYING)
    page.set_prices(PriceList(CHANGES))
    page.show()
    page.review.click()
    assert page.message.text() == "That change isn’t available for your plan."
    assert not page.confirm.isVisible() and not page.pay_here.isVisible()
    page.deleteLater()


@pytest.mark.parametrize(
    ("status", "message"),
    [
        ("active", "Renews at A$179.00 on"),
        ("ending", "and won’t renew."),
        ("past_due", "Payment overdue."),
        ("trial", "Trial ends on"),
        ("paused", "Subscription paused."),
    ],
)
def test_current_subscription_state_and_checkout_visibility(
    qapp: QApplication, status: str, message: str
) -> None:
    total = Money(Decimal("179.00"), "AUD")
    end = RENEWAL.replace(minute=30)  # 23 November in Melbourne; 22 November UTC
    renewing = status in ("active", "trial")
    subscription = Subscription(
        status, "year", end, end if renewing else None, total if renewing else None
    )
    account = replace(PAYING, subscription=subscription)
    monthly = Offer(
        "plus",
        "month",
        Money(Decimal("20.99"), "AUD"),
        Money(Decimal("20.99"), "AUD"),
        end,
        change_mode="next_period",
    )
    resumed = []

    def resume(done: Callable[[str | None], None]) -> None:
        resumed.append(True)
        done(None)

    page = UpgradePage(replace(billing(), resume=resume))
    try:
        page.set_account(account)
        page.set_prices(PriceList((*PLUS, monthly)))
        page.show()
        assert page.current_plan.text().startswith("Plus, yearly.")
        assert message in page.current_plan.text()
        if status not in ("past_due", "paused"):
            assert short_date(end) in page.current_plan.text()
        assert page.manage.isVisible()
        assert not page.pay_here.isVisible() and not page.pay_phone.isVisible()
        assert not page.qr.isVisible()
        assert page.review.isVisible() is (status in ("active", "ending"))
        if status in ("active", "ending"):
            assert page.review.text() == "Switch to Monthly"
            assert f"A$20.99 a month from {short_date(end)}." in page.renewal.text()
        assert page.resume.isVisible() is (status == "ending")
        if status == "ending":
            assert "Renews at" not in page.current_plan.text()
            assert "also resumes auto-renew" in page.renewal.text()
            page.resume.click()
            assert resumed == [True]
    finally:
        page.deleteLater()


def test_scheduled_switch_shows_both_cadences_without_another_checkout(
    qapp: QApplication,
) -> None:
    scheduled = ScheduledSwitch("plus", "month", RENEWAL)
    subscription = Subscription(
        "active", "year", RENEWAL, RENEWAL, usd("13.99"), scheduled
    )
    page = UpgradePage(billing())
    try:
        page.set_account(replace(PAYING, subscription=subscription))
        page.set_prices(PriceList(CHANGES))
        page.show()
        assert page.current_plan.text() == (
            f"Plus, yearly. Switches to Plus, monthly, on {short_date(RENEWAL)}."
            f" Next payment: US$13.99 on {short_date(RENEWAL)}"
        )
        assert not page.pay.isVisible()
    finally:
        page.deleteLater()


def test_refresh_discards_a_checkout_answer_from_before_the_payment(
    qapp: QApplication,
) -> None:
    replies: list[Callable[[QUrl | str], None]] = []
    page = UpgradePage(
        billing(checkout=lambda _offer, _code, deliver: replies.append(deliver))
    )
    try:
        page.set_account(ACCOUNT)
        page.set_prices(PriceList(PLUS))
        page.show()
        page.pay_phone.click()
        page.refreshing_account()
        assert not page.pay_phone.isVisible()
        page.set_account(
            replace(PAYING, subscription=Subscription("ending", "year", RENEWAL))
        )
        page.set_prices(PriceList(PLUS))
        replies[0](QUrl("https://checkout.example.test/obsolete"))
        assert not page.qr.isVisible() and not page.pay_phone.isVisible()
        assert not page.pay.isVisible()
    finally:
        page.deleteLater()


def test_ending_switch_review_discloses_that_confirmation_resumes_renewal(
    qapp: QApplication,
) -> None:
    offer = replace(PLUS[0], renewal_at=RENEWAL, change_mode="next_period")
    preview = ChangePreview(
        "preview-732",
        "plus",
        "month",
        "next_period",
        usd("0.00"),
        usd("13.99"),
        RENEWAL,
        RENEWAL,
        resumes_renewal=True,
    )
    page = UpgradePage(billing(preview=lambda _offer, receive: receive(preview)))
    try:
        page.set_account(
            replace(PAYING, subscription=Subscription("ending", "year", RENEWAL))
        )
        page.set_prices(PriceList((offer,)))
        page.show()
        page.review.click()
        assert page.confirm.isVisible()
        assert "This switch also resumes auto-renew." in page.preview.text()
        assert not page.pay_here.isVisible()
    finally:
        page.deleteLater()


RACE = """
import os, random, sys, threading, time
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
import shiboken6
from PySide6.QtCore import QCoreApplication, QEvent, QObject
from PySide6.QtWidgets import QApplication
from polyglotic_desktop.ui.open_beta import AccountWork

app = QApplication([])
answers = []
for turn in range(int(sys.argv[1])):
    page = QObject()  # the page that owns the request, closed mid-answer
    work = AccountWork(page)
    ready = threading.Event()
    work.run(lambda: ready.wait(2) and "signed in", answers.append)
    how = turn % 3
    if how == 0:  # deleted at once, as a test's teardown does
        ready.set()
        until = time.perf_counter() + random.random() * 40e-6
        while time.perf_counter() < until:
            pass
        shiboken6.delete(page)
    else:  # closed by Qt in its event loop, as the app closes a page
        page.deleteLater()
        ready.set()
        if how == 1:
            QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        for _ in range(random.randint(0, 2)):
            QCoreApplication.processEvents()
    if turn % 50 == 0:
        QCoreApplication.processEvents()
time.sleep(0.3)
QCoreApplication.processEvents()
print("answers to closed pages:", len(answers))
"""


def test_a_page_closed_while_its_answer_comes_never_crashes_the_app() -> None:
    """polyglotic-hq 999 (#1262's segmentation fault, 994): the request's
    worker emitted on the `AccountWork` its page owns, and a page closed
    mid-request - a test's teardown, the app closing the sign-in - deleted
    it under the emit. In its own process, as a crash would end pytest's:
    thousands of pages closed as their answers come. Each answer goes
    through the app's one relay, and a closed page's is dropped."""
    done = subprocess.run(
        [sys.executable, "-c", RACE, "6000"],
        cwd=Path(__file__).resolve().parents[2],
        env=dict(os.environ, QT_QPA_PLATFORM="offscreen"),
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert done.returncode == 0, (done.returncode, done.stderr[-2000:])
    assert "answers to closed pages:" in done.stdout  # it ran to its end


def test_an_answer_to_an_older_request_is_dropped(qapp: QApplication) -> None:
    """The relay's token: only the request a work waits for is answered."""
    work = AccountWork(qapp)
    results: list[object] = []
    work.run(lambda: "first", results.append)
    wait_until(lambda: _pumping(bool(results)))
    assert results == ["first"] and not work.busy
    work._done(1_000_000, "stale")  # a token it never had
    assert results == ["first"]
    work.deleteLater()


def test_review_button_cannot_restart_preview_after_review_is_shown(
    qapp: QApplication,
) -> None:
    """Once a change preview is on screen, the hidden Review button is disabled
    and ignored so a late click cannot start a second preview and disable the
    plan choice controls."""
    preview = ChangePreview(
        "preview-1",
        "plus",
        "year",
        "prorated_immediately",
        usd("92.47"),
        usd("119.00"),
        RENEWAL,
        TODAY,
    )
    pending: list[Callable[[ChangePreview | str | None], None]] = []

    def preview_of(
        _offer: Offer, receive: Callable[[ChangePreview | str | None], None]
    ) -> None:
        pending.append(receive)

    page = UpgradePage(billing(preview=preview_of))
    page.set_account(PAYING)
    page.set_prices(PriceList(CHANGES))
    page.show()
    page.review.click()
    assert len(pending) == 1
    assert page.paying
    assert all(not button.isEnabled() for button in page._group.buttons())

    pending[0](preview)
    assert page.confirm.isVisible()
    assert not page.review.isVisible()
    assert not page.review.isEnabled()
    assert all(button.isEnabled() for button in page._group.buttons())

    # Clicking the hidden Review button again must be a no-op.
    page.review.click()
    assert len(pending) == 1
    assert not page.paying
    assert all(button.isEnabled() for button in page._group.buttons())
    page.deleteLater()
