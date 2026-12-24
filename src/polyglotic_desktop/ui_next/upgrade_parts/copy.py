"""Pricing copy, disclosures, QR rastering, and billing contract for Upgrade."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from enum import Enum
from io import BytesIO
from typing import TYPE_CHECKING

from PySide6.QtCore import QDate, QLocale, QUrl
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import QApplication

from polyglotic_desktop.core.shared.tunables import tunable

if TYPE_CHECKING:
    from polyglotic_desktop.core.shared.open_beta import (
        Account,
        ChangePreview,
        CodeOffer,
        Money,
        Offer,
        PriceList,
    )

QR_MODULE_SCALE = 4  # px per module; keeps the raster sharp when scanned
QR_WIDTH_PX = 320  # maximum raster width within the checkout card
OFFER_GAP = 10  # logical px between plan cards
OFFER_COLUMNS = tunable(
    "upgrade.offer_columns",
    3,
    "cards in a row",
    (1, 4),
    source="684: plan cards beside each other before they wrap; three read"
    " at the main window's least width",
)


SUBSCRIPTIONS = ("lite", "plus")
"""Plans that renew, in the order their cards show."""
PASSES = ("standard", "premium")
"""Plans bought as passes that end by themselves."""
_PERIODS = {
    "month": 0,
    "quarter": 1,
    "half": 2,
    "year": 3,
    "pass_1": 4,
    "pass_3": 5,
    "pass_6": 6,
    "pass_12": 7,
}
CURRENCY_SIGNS = {
    "AUD": "A$",
    "BRL": "R$",
    "CAD": "CA$",
    "CNY": "CN¥",
    "EUR": "€",
    "GBP": "£",
    "HKD": "HK$",
    "INR": "₹",
    "JPY": "JP¥",
    "KRW": "₩",
    "MXN": "MX$",
    "NZD": "NZ$",
    "SGD": "S$",
    "TWD": "NT$",
    "USD": "US$",
}
"""Signs that can't be read as another currency's (CLDR's English ones); a
currency not here is written with its code, "PLN 39.99"."""


def _tr(text: str) -> str:
    return QApplication.translate("Upgrade", text)


def money(value: Money) -> str:
    """An amount as this PC's region writes numbers, with the decimals the
    server sent and a sign no other currency shares."""
    exponent = value.amount.as_tuple().exponent
    places = -exponent if isinstance(exponent, int) and exponent < 0 else 0
    number = QLocale().toString(float(value.amount), "f", places)
    sign = CURRENCY_SIGNS.get(value.currency)
    return f"{sign}{number}" if sign else f"{value.currency}\xa0{number}"


def plan_name(plan: str) -> str:
    return {
        "alpha": lambda: _tr("Alpha"),
        "beta_free": lambda: _tr("Free beta"),
        "lite": lambda: _tr("Lite"),
        "plus": lambda: _tr("Plus"),
        "standard": lambda: _tr("Standard"),
        "premium": lambda: _tr("Premium"),
    }.get(plan, lambda: _tr("Plan unavailable"))()


def account_line(account: Account) -> str:
    name = plan_name(account.plan)
    if account.allowance is None:
        return name
    if account.plan == "beta_free":
        return _tr("{plan} · {percent}% of today’s allowance left").format(
            plan=name,
            percent=account.allowance.percent,
        )
    return _tr("{plan} · {percent}% of allowance left").format(
        plan=name,
        percent=account.allowance.percent,
    )


def _date(moment: datetime) -> str:
    local = moment.astimezone().date()
    return QLocale().toString(QDate(local), QLocale.FormatType.ShortFormat)


def _period(period: str) -> str:
    from polyglotic_desktop.ui_next.upgrade_terms import period_label

    return period_label(period)


def _cadence(period: str | None) -> str:
    from polyglotic_desktop.ui_next.upgrade_terms import cadence

    return cadence(period)


def _recurring_rate(period: str, price: str) -> str:
    from polyglotic_desktop.ui_next.upgrade_terms import recurring_rate

    return recurring_rate(period, price)


def _introductory_price(period: str, price: str) -> str:
    from polyglotic_desktop.ui_next.upgrade_terms import introductory_price

    return introductory_price(period, price)


def billing_line(account: Account) -> str:
    """The account's current cadence and next event, separate from offers."""
    subscription = account.subscription
    if subscription is None:
        return account_line(account)
    cadence = _cadence(subscription.period)
    name = plan_name(account.billing_plan)
    title = (
        _tr("{plan}, {cadence}.").format(plan=name, cadence=cadence)
        if cadence
        else name
    )
    status = subscription.status
    end = subscription.period_end
    price, at = subscription.next_price, subscription.renews_at
    scheduled = subscription.scheduled
    if status == "ending":
        event = (
            _tr("Ends on {date} and won’t renew.").format(date=_date(end))
            if end
            else _tr("Auto-renew is off.")
        )
    elif status == "past_due":
        event = _tr("Payment overdue. Update your payment details.")
    elif status == "pausing":
        event = _tr("Auto-renew is off.")
    elif status == "paused":
        event = _tr("Subscription paused.")
    elif status == "ended":
        return account_line(account)
    elif status == "trial":
        event = (
            _tr("Trial ends on {date}.").format(date=_date(end))
            if end
            else _tr("Trial")
        )
        if price and at:
            event += " " + _next_charge(price, at)
    elif scheduled is not None and scheduled.period in (
        "month",
        "quarter",
        "half",
        "year",
    ):
        event = _scheduled_switch_line(
            scheduled.plan, scheduled.period, scheduled.effective_at
        )
        if price and at:
            event += " " + _next_charge(price, at)
    elif status == "active" and at:
        event = (
            _tr("Renews at {price} on {date}.").format(
                price=money(price), date=_date(at)
            )
            if price
            else _tr("Renews on {date}.").format(date=_date(at))
        )
    else:
        return title
    return f"{title} {event}"


def _scheduled_switch_line(plan: str, period: str, at: datetime) -> str:
    return _tr("Switches to {plan}, {cadence}, on {date}.").format(
        plan=plan_name(plan), cadence=_cadence(period), date=_date(at)
    )


def _next_charge(price: Money, at: datetime) -> str:
    return _tr("Next payment: {amount} on {date}").format(
        amount=money(price), date=_date(at)
    )


def _switch_disclosure(offer: Offer, ending: bool) -> str:
    if offer.change_mode == "next_period" and offer.renewal_at is not None:
        cadence = _recurring_rate(offer.period, money(offer.price))
        text = _tr("{rate} from {date}.").format(
            rate=cadence, date=_date(offer.renewal_at)
        )
    else:
        text = _tr("Review the price and start date.")
    if ending:
        text += " " + _tr("This switch also resumes auto-renew.")
    return text


def _disclosure(offer: Offer) -> str:
    if offer.plan in PASSES:
        return _tr("One payment. The pass ends automatically.")
    if offer.renewal_price and offer.renewal_at:
        if (
            offer.full_price_renewal_amount is not None
            and offer.full_price_renewal_at is not None
            and (offer.full_price_renewal_amount, offer.full_price_renewal_at)
            != (offer.renewal_price, offer.renewal_at)
        ):
            return _tr(
                "Renews at {price} on {date}, then {full_price} from {full_date}. Cancel any time."
            ).format(
                price=money(offer.renewal_price),
                date=_date(offer.renewal_at),
                full_price=money(offer.full_price_renewal_amount),
                full_date=_date(offer.full_price_renewal_at),
            )
        return _tr("Renews at {price} on {date}. Cancel any time.").format(
            price=money(offer.renewal_price),
            date=_date(offer.renewal_at),
        )
    return ""


def _tax_note(note: str | None) -> str:
    labels = {
        "Includes tax": _tr("Includes tax"),
        "Includes GST": _tr("Includes GST"),
        "Includes VAT": _tr("Includes VAT"),
        "Tax added at checkout": _tr("Tax added at checkout"),
        "Any tax is shown at checkout": _tr("Any tax is shown at checkout"),
    }
    return labels.get(note or "", note or "")


def _sellable(offer: Offer) -> bool:
    """An option the page can show honestly: a subscription only with its
    renewal terms, a pass only for a period it can name."""
    if offer.quote is not None and offer.tax_note is None:
        return False
    if (offer.full_price_renewal_amount is None) != (
        offer.full_price_renewal_at is None
    ):
        return False
    if offer.plan in SUBSCRIPTIONS:
        return offer.period in ("month", "quarter", "half", "year") and bool(
            _disclosure(offer)
        )
    return (
        offer.plan in PASSES
        and offer.period.startswith("pass_")
        and offer.period in _PERIODS
        and (offer.quote is None or offer.pass_ends_at is not None)
    )


def _price_line(offer: Offer) -> str:
    price = money(offer.price)
    if offer.plan in SUBSCRIPTIONS and offer.first_period_differs:
        return _introductory_price(offer.period, price)
    return price


def code_offer_line(offer: CodeOffer) -> str:
    """What a code gives, as the server states it."""
    if offer.kind == "percent_off_first_period" and offer.percent_off:
        return _tr("Code applied: {percent}% off your first payment.").format(
            percent=offer.percent_off
        )
    if offer.kind == "community_pass_prices":
        return _tr("Code applied: community pass prices.")
    return _tr("Code applied.")


def preview_lines(preview: ChangePreview) -> str:
    """A plan change before it's confirmed: today's charge, the next charge
    and its date, and when it starts or ends (v18)."""
    lines = [_tr("Today: {amount}").format(amount=money(preview.due_now))]
    if preview.renewal_price is not None and preview.renewal_at is not None:
        lines.append(_next_charge(preview.renewal_price, preview.renewal_at))
    if preview.scheduled and preview.effective_at is not None:
        lines.append(
            _scheduled_switch_line(preview.plan, preview.period, preview.effective_at)
        )
    if preview.resumes_renewal:
        lines.append(_tr("This switch also resumes auto-renew."))
    if preview.pass_ends_at is not None:
        lines.append(_runs_until(preview.pass_ends_at))
    elif preview.needs_checkout:
        lines.append(_tr("Your pass keeps its end date."))
    return "\n".join(lines)


def _runs_until(end: datetime) -> str:
    return _tr("Your pass then runs until {date}.").format(date=_date(end))


def further_pass_lines(offer: Offer) -> str:
    """A pass bought while another runs: it starts when that one ends, and
    runs until the date the server gives (v18: passes stack)."""
    lines = [
        _tr("Today: {amount}").format(amount=money(offer.price)),
        _tr("This pass starts when your current pass ends."),
    ]
    if offer.pass_ends_at is not None:
        lines.append(_runs_until(offer.pass_ends_at))
    return "\n".join(lines)


def _qr(url: str) -> QPixmap:
    import segno

    output = BytesIO()
    code = segno.make(url, micro=False)
    width, _ = code.symbol_size()
    scale = max(1, min(QR_MODULE_SCALE, QR_WIDTH_PX // width))
    code.save(output, kind="png", scale=scale)
    pixmap = QPixmap()
    pixmap.loadFromData(output.getvalue())
    return pixmap


class ChangeStatus(Enum):
    PENDING = "pending"


type ChangeResult = QUrl | str | ChangeStatus | None


@dataclass(frozen=True, slots=True)
class Billing:
    """What the page asks `main` for. Each answers later, on the Qt thread,
    with its result - or with words to show when it couldn't."""

    checkout: Callable[[Offer, str | None, Callable[[QUrl | Offer | str], None]], None]
    """A link, unconfirmed replacement terms or a message for this purchase."""
    check_code: Callable[[str, Callable[[PriceList | str], None]], None]
    """A typed code's offer and the prices under it."""
    preview: Callable[[Offer, Callable[[ChangePreview | str | None], None]], None]
    """What changing to an offer costs; None when the server doesn't treat
    it as a change (a further pass: it's bought, and starts after this one)."""
    change: Callable[[ChangePreview, Callable[[ChangeResult], None]], None]
    """Confirm a previewed change: a checkout link to pay a pass upgrade
    on, pending when confirmation is uncertain, or None on subscription success."""
    resume: Callable[[Callable[[str | None], None]], None] | None = None
    connection_check: Callable[[Callable[[bool], None]], None] | None = None
