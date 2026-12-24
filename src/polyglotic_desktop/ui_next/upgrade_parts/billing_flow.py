"""Promo-code, plan-change review, and checkout flow helpers for UpgradePage."""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QApplication

from polyglotic_desktop.ui_next.kit.form import say
from polyglotic_desktop.ui_next.upgrade_parts.copy import (
    PASSES,
    SUBSCRIPTIONS,
    ChangeResult,
    ChangeStatus,
    _date,
    _disclosure,
    _period,
    _price_line,
    _qr,
    _switch_disclosure,
    _tax_note,
    code_offer_line,
    further_pass_lines,
    plan_name,
    preview_lines,
)

if TYPE_CHECKING:
    from polyglotic_desktop.core.shared.open_beta import (
        Account,
        ChangePreview,
        Offer,
        PriceList,
    )
    from polyglotic_desktop.ui_next.upgrade import UpgradePage


def _tr(text: str) -> str:
    return QApplication.translate("Upgrade", text)


def check_connection(page: UpgradePage) -> None:
    """Check the caption service before the learner opens checkout."""
    check = page._billing.connection_check
    if check is None:
        return
    page.connection_check.setEnabled(False)
    page.connection_result.setText(_tr("Checking the caption connection…"))
    page.connection_result.show()

    def received(reached: bool) -> None:
        page.connection_check.setEnabled(True)
        page.connection_result.setText(
            _tr("Captions can reach our server from here.")
            if reached
            else _tr("Captions can’t reach our server from here.")
        )

    check(received)


def can_offer(page: UpgradePage, offer: Offer) -> bool:
    if not page._subscribed:
        return offer.change_mode is None
    account = page._account
    assert account is not None
    subscription = account.subscription
    return (
        offer.change_mode is not None
        and offer.plan in SUBSCRIPTIONS
        and (
            subscription is None
            or (
                subscription.can_switch
                and (offer.plan, offer.period)
                != (account.billing_plan, subscription.period)
            )
        )
    )


def offer_description(page: UpgradePage) -> None:
    offer = page._choice
    say(
        page.tax_note,
        _tax_note(offer.tax_note if offer and offer.tax_note else page._list_tax_note),
    )
    words = (
        (
            _switch_disclosure(offer, page._ending)
            if page._subscribed
            else _disclosure(offer)
        )
        if offer is not None
        else ""
    )
    page.renewal.setText(words)
    page.renewal.setTextFormat(Qt.TextFormat.PlainText)


def show_code_offer(page: UpgradePage) -> None:
    offer = (
        None if page._code is None else page._code_offer
    ) or page._prices.code_offer
    page.code_offer.setText(code_offer_line(offer) if offer else "")
    if not (page._account_ready and not page._subscribed):
        page.code_message.hide()
    page._buttons()


def ask_code(page: UpgradePage) -> None:
    page._asking_code = True
    show_code_offer(page)
    page.code.setFocus()


def check_code(page: UpgradePage) -> None:
    typed = page.code.text().strip()
    if page.paying or not page._account_ready or page._subscribed or not typed:
        return
    revision = page._account_revision

    def received(result: PriceList | str) -> None:
        page._paying = False
        if page._account_revision != revision:
            page._buttons()
            return
        if isinstance(result, str):
            page.code_message.setText(result)
            page.code_message.show()
        else:
            page._code, page._code_offer = typed, result.code_offer
            page._asking_code = False
            page.code.clear()
            page.code_message.hide()
            page._show(result.offers, result.tax_note)
        show_code_offer(page)

    page._paying = True
    page.code_message.setText(_tr("Checking the code…"))
    page.code_message.show()
    page._buttons()
    page._billing.check_code(typed, received)


def remove_code(page: UpgradePage) -> None:
    if page.paying:
        return
    page._code = None
    page._show(page._prices.offers, page._prices.tax_note)
    show_code_offer(page)


def is_changing(page: UpgradePage) -> bool:
    """The chosen offer is a change, reviewed first: the server's price
    says so (a subscription's), or the account holds a pass and picks
    another - unless the server then said it's a further pass, simply
    bought."""
    choice, account = page._choice, page._account
    if choice is None or page._further_pass:
        return False
    return choice.change_mode is not None or (
        account is not None and account.plan in PASSES and choice.plan in PASSES
    )


def can_pay(page: UpgradePage) -> bool:
    return (
        page._account_ready
        and not page._subscribed
        and page._choice is not None
        and (
            not is_changing(page)
            or (page._preview is not None and page._preview.needs_checkout)
        )
    )


def resume_subscription(page: UpgradePage) -> None:
    resume = page._billing.resume
    if resume is None or page.paying or not page._account_ready or not page._ending:
        return
    revision = page._account_revision

    def received(reason: str | None) -> None:
        page._paying = False
        if revision == page._account_revision:
            page._say(reason or "")
        page._buttons()

    page._paying = True
    page._say(_tr("Changing your plan…"))
    resume(received)


def review_change(page: UpgradePage) -> None:
    choice = page._choice
    if (
        page.paying
        or not page._account_ready
        or choice is None
        or not is_changing(page)
        or page._preview is not None
    ):
        return
    revision = page._account_revision
    finish_pending_change(page)

    def received(result: ChangePreview | str | None) -> None:
        page._paying = False
        if choice is page._choice and revision == page._account_revision:
            if isinstance(result, str):
                page._say(result)
            elif result is None and choice.plan in PASSES:
                page._further_pass = True
                page.preview.setText(further_pass_lines(choice))
                page.preview.show()
                page._say("")
            elif (
                result is None
                or page._subscribed
                and (
                    result.needs_checkout
                    or (page._ending and not result.resumes_renewal)
                )
            ):
                page._say(_tr("That change isn’t available for your plan."))
            else:
                page._preview = result
                page.preview.setText(preview_lines(result))
                page.preview.show()
                page._say("")
        page._buttons()

    page._paying = True
    page._say(_tr("Working out the change…"))
    page._buttons()
    page._billing.preview(choice, received)


def change_seen(
    page: UpgradePage, preview: ChangePreview, before: Account | None
) -> bool:
    account = page._account
    if account is None or before is None or account.id != before.id:
        return False
    subscription = account.subscription
    previous = before.subscription
    if subscription is not None:
        scheduled = subscription.scheduled
        if scheduled is not None and (
            scheduled.plan,
            scheduled.period,
            scheduled.effective_at,
        ) == (preview.plan, preview.period, preview.effective_at):
            return True
        if (
            account.billing_plan == preview.plan
            and subscription.period == preview.period
        ):
            return account.billing_plan != before.billing_plan or (
                previous is not None and previous.period != subscription.period
            )
    return account.plan == preview.plan and (
        account.plan != before.plan
        or (
            account.renews_at != before.renews_at
            and account.renews_at == preview.renewal_at
        )
    )


def finish_pending_change(page: UpgradePage) -> None:
    page._pending_change = None
    page._change_hold.stop()
    page._buttons()


def confirm_change(page: UpgradePage) -> None:
    preview = page._preview
    if page.paying or not page._account_ready or preview is None:
        return
    before = page._account

    def received(result: ChangeResult) -> None:
        page._paying = False
        if preview is page._preview:
            page._forget_review()
            if result is ChangeStatus.PENDING and not change_seen(
                page, preview, before
            ):
                page._pending_change = (preview, before)
                # A scheduled change may only show in the account once it takes effect.
                # Keep watching the account after the hold allows another review.
                page._change_hold.start(page._change_hold_ms())
                page._say(_tr("Your plan change is still being confirmed."))
            elif isinstance(result, str):
                page._say(result)
            elif (
                result is None
                and preview.scheduled
                and preview.effective_at is not None
            ):
                page._say(
                    _tr("Done. {plan} starts from {date}.").format(
                        plan=plan_name(preview.plan),
                        date=_date(preview.effective_at),
                    )
                )
            else:
                page._say(_tr("Done. Your plan is updating."))
        page._buttons()

    page._paying = True
    page._say(_tr("Changing your plan…"))
    page._buttons()
    page._billing.change(preview, received)


def start_payment(page: UpgradePage, *, on_pc: bool) -> None:
    choice, preview = page._choice, page._preview
    if page.paying or choice is None or not can_pay(page):
        return
    revision = page._account_revision
    selection = page._selection_token
    if page._url is not None:
        display_checkout(page, page._url, on_pc)
        return
    page.qr.clear()
    page.qr.hide()
    finish_pending_change(page)

    def received(result: ChangeResult | Offer) -> None:
        page._paying = False
        page._buttons()
        if (
            selection is page._selection_token
            and revision == page._account_revision
            and can_pay(page)
        ):
            if (updated := page._as_offer(result)) is not None:
                rows = page._offers if page._code else page._prices.offers
                offers = tuple(updated if row == choice else row for row in rows)
                if page._code is None:
                    page._prices = replace(page._prices, offers=offers)
                page._show(offers, page._list_tax_note, select=updated)
                if page._choice == updated:
                    page.preview.setText(
                        f"{_period(updated.period)} · {_price_line(updated)}\n{_disclosure(updated)}"
                    )
                    page.preview.show()
                    page._say(_tr("Review change"))
            elif result is ChangeStatus.PENDING:
                # Retry the same preview ID to recover the pass checkout link.
                page._say(_tr("Your plan change is still being confirmed."))
            elif isinstance(result, (QUrl, str)):
                display_checkout(page, result, on_pc)

    page._paying = True
    page._say(_tr("Preparing checkout…"))
    page._buttons()
    if preview is not None:
        page._billing.change(preview, received)
    else:
        page._billing.checkout(choice, page._code, received)


def display_checkout(page: UpgradePage, result: QUrl | str, on_pc: bool) -> None:
    if isinstance(result, str):
        page._say(result)
        if page._preview is not None:  # its price may have gone stale
            page._forget_review()
            page._buttons()
        return
    if page._choice is not None and page._choice.quote is None:
        page._url = result
    if on_pc and QDesktopServices.openUrl(result):
        page._say(_tr("Your plan updates when payment is confirmed."))
    else:  # phone, or no browser opened
        page.qr.setPixmap(
            _qr(result.toString(QUrl.ComponentFormattingOption.FullyEncoded))
        )
        page.qr.show()
        page._say(_tr("Scan the QR code to pay on your phone."))
