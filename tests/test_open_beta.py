"""The public account and checkout requests, with a fake HTTPS response."""

import json
import urllib.error
import urllib.request
from dataclasses import replace
from datetime import UTC, datetime
from decimal import Decimal
from email.message import Message
from io import BytesIO
from unittest.mock import MagicMock, patch
from uuid import UUID

import pytest
from tests.fakes import MemoryCredentialStore

from polyglotic_desktop.connection import open_beta, tls
from polyglotic_desktop.core.shared.open_beta import (
    Account,
    Allowance,
    CodeOffer,
    Money,
    Offer,
    PriceList,
)
from polyglotic_desktop.ports.credentials import DeviceCredentials
from polyglotic_desktop.ports.open_beta import AccountError, Region

VIEW = {
    "account_id": "beta-account",
    "cohort": "open_beta",
    "registered": True,
    "plan": "beta_free",
    "allowance_percent": 42,
    "resets_at": "2026-11-22T13:00:00Z",
}


class Reply(BytesIO):
    status = 200


@pytest.mark.parametrize("consent_required", [False, True])
def test_region_needs_no_token_or_country_field(
    monkeypatch: pytest.MonkeyPatch, consent_required: bool
) -> None:
    def send(request: urllib.request.Request, timeout: float, same_host: bool) -> Reply:
        assert request.full_url == "https://example.test/v1/accounts/marketing-default"
        assert request.get_method() == "GET"
        assert request.get_header("Authorization") is None
        assert same_host and timeout > 0
        return Reply(
            json.dumps({"pipl_cross_border_required": consent_required}).encode()
        )

    monkeypatch.setattr(tls, "urlopen", send)
    device = DeviceCredentials("test-install", "test-device")
    accounts = open_beta.Accounts("https://example.test", MemoryCredentialStore(device))
    assert accounts.region() == Region(pipl_cross_border_required=consent_required)


def test_registration_keeps_install_id_and_waits_to_save_the_device_token(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = MemoryCredentialStore(None)
    calls: list[tuple[urllib.request.Request, dict[str, object]]] = []

    def send(request: urllib.request.Request, timeout: float, same_host: bool) -> Reply:
        assert same_host and timeout > 0
        assert store.load() is None  # An install ID alone cannot start listening.
        assert store.install_id() is not None
        assert isinstance(request.data, bytes)
        calls.append((request, json.loads(request.data)))
        data = (
            {"challenge_id": "challenge"}
            if request.full_url.endswith("/start")
            else {**VIEW, "device_token": "test-device"}
        )
        return Reply(json.dumps(data).encode())

    monkeypatch.setattr(tls, "urlopen", send)
    accounts = open_beta.Accounts("https://example.test", store)
    for _ in range(2):
        challenge = accounts.start(
            "learner@example.test",
            marketing=False,
            cross_border=True,
            timezone="Australia/Melbourne",
        )
    assert len(calls) == 2
    assert calls[0][1] == calls[1][1]
    install = store.install_id()
    assert install is not None and UUID(install).version == 4
    assert calls[0][1]["pipl_cross_border"] is True
    assert calls[0][1]["pipl_cross_border_version"] == "pipl_cross_border_v1"
    assert calls[0][1]["time_zone"] == "Australia/Melbourne"
    for malformed in ("12345", "01 2345", "01.2345", "0123456"):
        with pytest.raises(AccountError, match="malformed_code"):
            accounts.verify(challenge, malformed)
    assert len(calls) == 2

    account = accounts.verify(challenge, "　０１２３４５　")
    assert store.load() == DeviceCredentials(install, "test-device")
    assert calls[-1][1] == {
        "install_id": install,
        "challenge_id": challenge,
        "code": "012345",
    }
    assert account.allowance == Allowance(42, datetime(2026, 11, 22, 13, tzinfo=UTC))


@pytest.mark.parametrize(
    ("url", "allowed"),
    [
        ("https://checkout.example.test/pay", True),
        ("http://checkout.example.test/pay", False),
        ("https://checkout.example.test/?x=test-device", False),
        ("https://name@checkout.example.test/pay", False),
    ],
)
def test_checkout_keeps_the_device_credential_inside_https_api(
    monkeypatch: pytest.MonkeyPatch,
    url: str,
    allowed: bool,
) -> None:
    device = DeviceCredentials("test-install", "test-device")
    account = Account("beta-account", "open_beta", True, "beta_free", Allowance(42))
    offer = Offer("premium", "pass_3", Money(Decimal("126.66"), "CNY"))

    def send(request: urllib.request.Request, timeout: float, same_host: bool) -> Reply:
        assert request.full_url == "https://example.test/v1/checkout"
        assert request.headers["Authorization"] == "Bearer test-device"
        assert same_host and timeout > 0
        assert isinstance(request.data, bytes)
        assert json.loads(request.data) == {
            "account_id": account.id,
            "plan": "premium",
            "period": "pass_3",
        }
        return Reply(json.dumps({"checkout_url": url}).encode())

    monkeypatch.setattr(tls, "urlopen", send)
    accounts = open_beta.Accounts("wss://example.test", MemoryCredentialStore(device))
    if allowed:
        assert accounts.checkout(device, account, offer) == url
    else:
        with pytest.raises(AccountError, match="checkout_unavailable"):
            accounts.checkout(device, account, offer)


def test_upgrade_displays_only_the_server_quote(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    device = DeviceCredentials("test-install", "test-device")

    def send(request: urllib.request.Request, timeout: float, same_host: bool) -> Reply:
        assert request.get_method() == "GET"
        assert request.full_url == "https://example.test/v1/checkout/prices"
        assert request.headers["Authorization"] == "Bearer test-device"
        return Reply(
            b'{"prices":[{"plan":"plus","period":"year","currency":"AUD",'
            b'"amount":"149.00","renewal_amount":"179.00",'
            b'"renewal_at":"2027-11-22T00:00:00Z"}],"offer":null,'
            b'"tax_note":"Includes GST."}'
        )

    monkeypatch.setattr(tls, "urlopen", send)
    accounts = open_beta.Accounts("https://example.test", MemoryCredentialStore(device))
    assert accounts.prices(device) == PriceList(
        (
            Offer(
                "plus",
                "year",
                Money(Decimal("149.00"), "AUD"),
                Money(Decimal("179.00"), "AUD"),
                datetime(2027, 11, 22, tzinfo=UTC),
            ),
        ),
        tax_note="Includes GST.",
    )


@patch.object(tls, "urlopen")
def test_code_prices_keep_the_legacy_disclosure(send_code: MagicMock) -> None:
    device = DeviceCredentials("test-install", "test-device")
    accounts = open_beta.Accounts("https://example.test", MemoryCredentialStore(device))
    legacy = {
        "prices": [AUD],
        "offer": {"kind": "percent_off_first_period", "percent_off": 10},
        "tax_note": "Taxes may be added at checkout.",
    }
    link = "https://checkout.example.test/pay"
    send_code.side_effect = [
        Reply(json.dumps(legacy).encode()),
        Reply(json.dumps({"checkout_url": link}).encode()),
        Reply(json.dumps(dict(legacy, tax_note="<b>provider</b>")).encode()),
    ]
    result = accounts.check_code(device, " code-01 ")
    request = send_code.call_args.args[0]
    assert request.full_url == "https://example.test/v1/codes/check"
    assert json.loads(request.data) == {"code": "code-01"}
    assert result.code_offer == CodeOffer("percent_off_first_period", 10)
    assert result.tax_note == "Taxes may be added at checkout."
    assert result.offers[0].tax_note is result.offers[0].tax_amount is None
    assert accounts.checkout(device, BUYER, result.offers[0], " code-01 ") == link
    assert json.loads(send_code.call_args.args[0].data) == {
        "account_id": BUYER.id,
        "plan": "plus",
        "period": "year",
        "code": "code-01",
    }
    assert accounts.prices(device).tax_note is None


INCLUDED = "Includes tax"
FALLBACK = "Any tax is shown at checkout"
YEAR = {"plan": "plus", "period": "year", "renewal_at": "2028-02-28"}
USD = dict(YEAR, amount="59.99", renewal_amount="59.99", currency="USD")
AUD = dict(YEAR, amount="89.99", renewal_amount="99.99", currency="AUD")
ANNUAL = dict(
    USD,
    quote="view-a",
    founding=True,
    expires_at="2027-02-28T13:13:59Z",
    tax_note=INCLUDED,
)
CHANGED = dict(
    AUD,
    quote="new",
    founding=False,
    expires_at="2027-02-28T13:14:00Z",
    tax_note=INCLUDED,
)
EXTENDED = dict(CHANGED, quote="extended", expires_at="2027-02-28T13:29:00Z")
DEVICE = DeviceCredentials("test-install", "test-device")
BUYER = Account("beta-account", "open_beta", True, "beta_free", Allowance(0))
API = "http://127.0.0.1/v1/checkout"
TAXED = dict(ANNUAL, tax_note=INCLUDED, tax_amount="5.36")
REPRICED = dict(TAXED, tax_amount="5.35", quote="component")
REWORDED = dict(REPRICED, tax_note=FALLBACK, quote="wording")


def prices(row: object) -> Reply:
    return Reply(json.dumps({"prices": [row]}).encode())


def conflict(row: object, status: int = 409) -> urllib.error.HTTPError:
    data = json.dumps({"error": "quote_changed", "price": row}).encode()
    return urllib.error.HTTPError(API, status, "refused", Message(), BytesIO(data))


@pytest.mark.parametrize("period", ["month", "quarter", "half", "year"])
@pytest.mark.parametrize("currency", ["USD", "AUD"])
@patch.object(tls, "urlopen")
def test_checkout_uses_the_displayed_quote(
    send: MagicMock, period: str, currency: str
) -> None:
    store = MemoryCredentialStore(DEVICE)
    client = open_beta.Accounts("http://127.0.0.1", store)
    client.sandbox_quotes = True
    a = dict(ANNUAL, period=period, currency=currency)
    b = dict(CHANGED, period=period, currency=currency, quote="view-b")
    legacy = dict(USD, period=period, currency=currency)
    send.side_effect = [prices(a), prices(b), prices(legacy)]
    views = [client.prices(DEVICE, billing=True).offers[0] for _ in range(3)]
    assert [str(v.price.amount) for v in views] == ["59.99", "89.99", "59.99"]
    link = "https://checkout.example.test/pay"
    answer = json.dumps({"checkout_url": link}).encode()
    send.side_effect = [Reply(answer) for _ in views]
    for offer in views:
        assert client.checkout(DEVICE, BUYER, offer, " code-01 ") == link
    calls = [call.args[0] for call in send.call_args_list]
    assert [r.full_url for r in calls] == [API + "/prices?billing=1"] * 3 + [API] * 3
    assert [r.method for r in calls] == ["GET"] * 3 + ["POST"] * 3
    body = {"account_id": BUYER.id, "period": period, "plan": "plus", "code": "code-01"}
    expected = [dict(body, quote="view-a"), dict(body, quote="view-b"), body]
    assert [json.loads(r.data) for r in calls[3:]] == expected
    assert vars(store) == vars(MemoryCredentialStore(DEVICE))
    assert "view-" not in repr((views, vars(client), vars(store)))

    # One list, four independently signed rows. The list note is a decoy.
    terms = {
        "month": ("9.71", "2027-03-28", INCLUDED, "0.72"),
        "quarter": ("20.99", "2027-05-28", FALLBACK, "0.00"),
        "half": ("35.99", "2027-08-28", FALLBACK, None),
        "year": ("59.99", "2028-02-28", INCLUDED, "5.36"),
    }
    rows = [
        dict(
            ANNUAL,
            period=cycle,
            currency=currency,
            amount=total,
            renewal_amount=total,
            renewal_at=due,
            quote=f"opaque.{cycle}.{currency}",
            tax_note=note,
            tax_amount=tax,
        )
        for cycle, (total, due, note, tax) in terms.items()
    ]
    send.reset_mock()
    catalog = {"prices": rows, "offer": None, "tax_note": "Includes GST."}
    send.side_effect = [Reply(json.dumps(catalog).encode()), Reply(answer)]
    listed = client.prices(DEVICE, billing=True)
    assert [row.period for row in listed.offers] == list(terms)
    chosen = next(row for row in listed.offers if row.period == period)
    gross, date, expected_note, part = terms[period]
    assert chosen.tax_note == expected_note, "selected row lost its tax note"
    assert chosen.tax_amount == (Money(Decimal(part), currency) if part else None)
    if part is not None:
        assert chosen.tax_amount is not None and str(chosen.tax_amount.amount) == part
    assert chosen.price == chosen.renewal_price == Money(Decimal(gross), currency)
    assert chosen.renewal_at == datetime.fromisoformat(date)
    assert chosen.founding is True
    assert chosen.expires_at == datetime(2027, 2, 28, 13, 13, 59, tzinfo=UTC)
    assert chosen.quote == f"opaque.{period}.{currency}"
    assert client.checkout(DEVICE, BUYER, chosen) == link
    get, post = (call.args[0] for call in send.call_args_list)
    assert (get.method, get.full_url) == ("GET", API + "/prices?billing=1")
    assert (post.method, post.full_url) == ("POST", API)
    assert json.loads(post.data) == {
        "account_id": BUYER.id,
        "period": period,
        "plan": "plus",
        "quote": f"opaque.{period}.{currency}",
    }
    assert vars(store) == vars(MemoryCredentialStore(DEVICE))
    assert "opaque." not in repr((listed, vars(client), vars(store)))
    send.reset_mock()
    for origin, enabled in (
        ("http://127.0.0.1", False),
        ("https://example.test", True),
    ):
        blocked = open_beta.Accounts(origin, store)
        if enabled:
            blocked.sandbox_quotes = True
        with pytest.raises(AccountError, match="checkout_unavailable"):
            blocked.checkout(DEVICE, BUYER, chosen)
    send.assert_not_called()


@patch.object(tls, "urlopen")
def test_changed_quote_reaches_upgrade(send: MagicMock) -> None:
    client = open_beta.Accounts("http://127.0.0.1", MemoryCredentialStore(DEVICE))
    client.sandbox_quotes = True
    send.return_value = prices(ANNUAL)
    offer = client.prices(DEVICE, billing=True).offers[0]

    def submit(selection: Offer, row: object, status: int = 409) -> Offer | None:
        send.reset_mock()
        send.side_effect = conflict(row, status)
        with pytest.raises(AccountError) as caught:
            client.checkout(DEVICE, BUYER, selection)
        send.assert_called_once()
        request = send.call_args.args[0]
        assert (request.method, request.full_url) == ("POST", API)
        assert json.loads(request.data) == {
            "account_id": BUYER.id,
            "period": "year",
            "plan": "plus",
            "quote": selection.quote,
        }
        assert caught.value.status == status
        return getattr(caught.value, "replacement", None)

    changed = submit(offer, CHANGED)
    assert isinstance(changed, Offer), "missing quote_changed replacement"
    assert changed.quote == "new" and changed.founding is False
    assert changed.price == Money(Decimal("89.99"), "AUD")
    assert changed.renewal_price == Money(Decimal("99.99"), "AUD")
    assert changed.renewal_at == datetime(2028, 2, 28)
    assert changed.expires_at == datetime(2027, 2, 28, 13, 14, tzinfo=UTC)
    expiry = datetime(2027, 2, 28, 13, 29, tzinfo=UTC)
    later = replace(changed, quote="extended", expires_at=expiry)
    assert submit(changed, EXTENDED) == later
    assert submit(changed, EXTENDED, 400) is None and submit(changed, None) is None
    for key in EXTENDED:
        assert submit(changed, {**EXTENDED, key: None}) is None
    for invalid in ({"period": "half"}, {"mode": "next_period"}, {"founding": 1}):
        assert submit(changed, {**EXTENDED, **invalid}) is None

    # A second open view on the same client must retain its original terms.
    other = dict(TAXED, quote="view-b", tax_note=FALLBACK, tax_amount=None)
    send.side_effect = [prices(TAXED), prices(other)]
    first, second = (client.prices(DEVICE, billing=True).offers[0] for _ in range(2))
    component = submit(first, REPRICED)
    assert isinstance(component, Offer), "missing tax replacement"
    assert component.tax_amount == Money(Decimal("5.35"), "USD")
    assert component == replace(
        first, quote="component", tax_amount=Money(Decimal("5.35"), "USD")
    )
    assert component.tax_note == INCLUDED
    wording = submit(component, REWORDED)
    assert isinstance(wording, Offer)
    assert wording == replace(component, quote="wording", tax_note=FALLBACK)
    assert wording.price == wording.renewal_price == Money(Decimal("59.99"), "USD")
    assert first.quote == "view-a" and first.tax_note == INCLUDED
    assert first.tax_amount == Money(Decimal("5.36"), "USD")
    assert second.quote == "view-b" and second.tax_note == FALLBACK
    assert second.tax_amount is None
    link = "https://checkout.example.test/pay"
    send.reset_mock()
    send.side_effect = [Reply(json.dumps({"checkout_url": link}).encode())]
    assert client.checkout(DEVICE, BUYER, wording) == link
    send.assert_called_once()
    assert json.loads(send.call_args.args[0].data) == {
        "account_id": BUYER.id,
        "period": "year",
        "plan": "plus",
        "quote": "wording",
    }

    zero = submit(first, dict(REWORDED, quote="zero", tax_amount="0.00"))
    assert isinstance(zero, Offer) and zero.tax_note == FALLBACK
    assert zero.tax_amount == Money(Decimal("0.00"), "USD")
    missing = submit(zero, dict(REWORDED, quote="absent", tax_amount=None))
    assert missing == replace(zero, quote="absent", tax_amount=None)
    for invalid_tax in (
        {"tax_note": "<b>Includes tax</b>"},
        {"tax_note": "Includes tax?"},
        {"tax_note": None},
        {"tax_amount": "60.00"},
        {"tax_amount": "-1.00"},
        {"tax_amount": 0},
        {"tax_amount": False},
        {"tax_amount": "NaN"},
    ):
        broken = {**REPRICED, **invalid_tax}
        assert submit(first, broken) is None
        send.side_effect = [prices(broken)]
        with pytest.raises(AccountError, match="unavailable"):
            client.prices(DEVICE, billing=True)
    no_note = {k: v for k, v in REPRICED.items() if k != "tax_note"}
    assert submit(first, no_note) is None
    send.side_effect = [prices(no_note)]
    with pytest.raises(AccountError, match="unavailable"):
        client.prices(DEVICE, billing=True)
    no_amount = {k: v for k, v in REPRICED.items() if k != "tax_amount"}
    omitted = submit(first, no_amount)
    assert omitted == replace(first, quote="component", tax_amount=None)
    downgraded = {k: v for k, v in EXTENDED.items() if k != "tax_note"}
    assert submit(first, downgraded) is None  # No downgrade to a list-only quote.


@pytest.mark.parametrize(
    "tax_note",
    [
        "Includes tax",
        "Includes GST",
        "Includes VAT",
        "Tax added at checkout",
        "Any tax is shown at checkout",
    ],
)
@patch.object(tls, "urlopen")
def test_signed_tax_notes_and_omitted_tax_amount(
    send: MagicMock, tax_note: str
) -> None:
    """Every approved server tax note parses with numeric, null, or omitted
    tax_amount, while a signed row missing tax_note is rejected."""
    client = open_beta.Accounts("http://127.0.0.1", MemoryCredentialStore(DEVICE))
    client.sandbox_quotes = True
    with_amount = dict(TAXED, tax_note=tax_note, tax_amount="5.36", quote="q-amt")
    with_null = dict(TAXED, tax_note=tax_note, tax_amount=None, quote="q-null")
    with_omitted = {
        k: v
        for k, v in dict(TAXED, tax_note=tax_note, quote="q-omit").items()
        if k != "tax_amount"
    }
    send.side_effect = [prices(with_amount), prices(with_null), prices(with_omitted)]
    parsed_amt = client.prices(DEVICE, billing=True).offers[0]
    parsed_null = client.prices(DEVICE, billing=True).offers[0]
    parsed_omit = client.prices(DEVICE, billing=True).offers[0]
    assert parsed_amt.tax_note == tax_note
    assert parsed_amt.tax_amount == Money(Decimal("5.36"), "USD")
    assert parsed_null.tax_note == tax_note and parsed_null.tax_amount is None
    assert parsed_omit.tax_note == tax_note and parsed_omit.tax_amount is None

    # A signed row with neither tax_note nor tax_amount, or tax_note omitted/null, fails.
    no_tax_fields = {
        k: v for k, v in TAXED.items() if k not in ("tax_note", "tax_amount")
    }
    missing_note_only = {k: v for k, v in TAXED.items() if k != "tax_note"}
    for broken in (no_tax_fields, missing_note_only):
        send.side_effect = [prices(broken)]
        with pytest.raises(AccountError, match="unavailable"):
            client.prices(DEVICE, billing=True)


@patch.object(tls, "urlopen")
def test_signed_lite_pass_rows_and_unsupported_row_isolation(send: MagicMock) -> None:
    """Signed Lite subscriptions and CN/community pass rows parse cleanly, and
    an unsupported/unrecognized row is isolated without breaking valid Plus offers."""
    client = open_beta.Accounts("http://127.0.0.1", MemoryCredentialStore(DEVICE))
    client.sandbox_quotes = True
    lite_row = dict(
        TAXED,
        plan="lite",
        period="month",
        amount="8.99",
        renewal_amount="8.99",
        renewal_at="2027-03-28",
        tax_note="Tax added at checkout",
        tax_amount="0.00",
        quote="q-lite",
    )
    pass_rows = [
        {
            "plan": "standard" if period != "pass_12" else "premium",
            "period": period,
            "currency": "CNY",
            "amount": amount,
            "renewal_amount": None,
            "renewal_at": None,
            "pass_ends_at": "2027-08-28T00:00:00Z",
            "quote": f"q-{period}",
            "founding": False,
            "expires_at": "2027-02-28T13:13:59Z",
            "tax_note": "Any tax is shown at checkout",
        }
        for period, amount in (
            ("pass_3", "59.66"),
            ("pass_6", "106.88"),
            ("pass_12", "348.88"),
        )
    ]
    unsupported_row = {
        "plan": "enterprise",
        "period": "biennial",
        "currency": "USD",
        "amount": "999.00",
        "quote": "q-unsupported",
        "founding": False,
        "expires_at": "2027-02-28T13:13:59Z",
        "tax_note": "Includes tax",
    }
    payload = {"prices": [TAXED, lite_row, *pass_rows, unsupported_row]}
    send.side_effect = [Reply(json.dumps(payload).encode())]
    listed = client.prices(DEVICE, billing=True)
    by_key = {(o.plan, o.period): o for o in listed.offers}
    assert ("plus", "year") in by_key
    assert ("lite", "month") in by_key
    assert by_key[("lite", "month")].tax_note == "Tax added at checkout"
    assert ("standard", "pass_3") in by_key
    assert ("standard", "pass_6") in by_key
    assert ("premium", "pass_12") in by_key
    for pass_key in (
        ("standard", "pass_3"),
        ("standard", "pass_6"),
        ("premium", "pass_12"),
    ):
        pass_offer = by_key[pass_key]
        assert pass_offer.renewal_price is None
        assert pass_offer.pass_ends_at == datetime(2027, 8, 28, tzinfo=UTC)
        assert pass_offer.tax_amount is None
    assert ("enterprise", "biennial") not in by_key


@patch.object(tls, "urlopen")
def test_signed_quote_expiry_and_later_full_price_renewal(send: MagicMock) -> None:
    """Offer.quote_expired uses exclusive now >= expires_at (900s is expired),
    and distinct full_price_renewal_amount/at parse cleanly while half-pairs fail."""
    client = open_beta.Accounts("http://127.0.0.1", MemoryCredentialStore(DEVICE))
    client.sandbox_quotes = True
    multi_cycle = dict(
        TAXED,
        amount="49.99",
        renewal_amount="49.99",
        renewal_at="2028-02-28",
        full_price_renewal_amount="99.99",
        full_price_renewal_at="2029-02-28",
        expires_at="2027-02-28T13:15:00Z",
        quote="q-multi",
    )
    send.side_effect = [prices(multi_cycle)]
    offer = client.prices(DEVICE, billing=True).offers[0]
    assert offer.price == Money(Decimal("49.99"), "USD")
    assert offer.renewal_price == Money(Decimal("49.99"), "USD")
    assert offer.full_price_renewal_amount == Money(Decimal("99.99"), "USD")
    assert offer.full_price_renewal_at == datetime(2029, 2, 28)

    # Exclusive boundary: 899s valid, exact 900s expired, 901s expired.
    assert not offer.quote_expired(datetime(2027, 2, 28, 13, 14, 59, tzinfo=UTC))
    assert offer.quote_expired(datetime(2027, 2, 28, 13, 15, 0, tzinfo=UTC))
    assert offer.quote_expired(datetime(2027, 2, 28, 13, 15, 1, tzinfo=UTC))

    # Half-pair later-renewal fields on a signed row are rejected.
    for key in ("full_price_renewal_amount", "full_price_renewal_at"):
        half = {k: v for k, v in multi_cycle.items() if k != key}
        send.side_effect = [prices(half)]
        with pytest.raises(AccountError, match="unavailable"):
            client.prices(DEVICE, billing=True)
