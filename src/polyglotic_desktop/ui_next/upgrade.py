"""The desktop upgrade page. Prices, code offers, plan-change previews and
checkout links all come from the server: the page shows them and never works a price,
a discount or an end date out itself.

- **The cards:** what this account may buy, in its own currency. Lite has a
  card only when the server's prices include it.
- **"Use a code"** (v16): a typed code is checked by the server; a valid
  one shows its offer (a first-payment discount, or the community passes)
  and the prices under it, and checkout carries the code. No code is ever
  written in the app.
- **A plan change** (v18): where the server's price says an option changes
  the account's subscription, or the account holds a pass and picks another,
  "Review change" asks the server what it costs - today's charge, the next
  charge and its date, "from {date}" for a change that waits for the next
  period - before "Confirm change" or the payment buttons do anything. A
  pass the server won't upgrade to is a further pass: bought, starting when
  the current one ends, with the end date the server gives.
"""

from PySide6.QtCore import Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QGridLayout,
    QLineEdit,
    QPushButton,
    QRadioButton,
)

from polyglotic_desktop.core.shared.open_beta import (
    CHANGE_CONFIRMATION_HOLD,
    Account,
    ChangePreview,
    CodeOffer,
    Offer,
    PriceList,
)
from polyglotic_desktop.core.shared.papers import (
    AUTO_RENEWAL_TERMS,
    TERMS,
    WITHDRAW_PURCHASE,
)
from polyglotic_desktop.os_words import pc_or_mac
from polyglotic_desktop.ui_next.home import Page
from polyglotic_desktop.ui_next.kit.controls import Card, label, page_button, right_row
from polyglotic_desktop.ui_next.kit.form import Bound, card, fill, named, say
from polyglotic_desktop.ui_next.upgrade_parts import billing_flow
from polyglotic_desktop.ui_next.upgrade_parts.copy import (
    _PERIODS,
    CURRENCY_SIGNS,
    OFFER_COLUMNS,
    OFFER_GAP,
    PASSES,
    QR_MODULE_SCALE,
    QR_WIDTH_PX,
    SUBSCRIPTIONS,
    Billing,
    ChangeResult,
    ChangeStatus,
    _period,
    _price_line,
    _sellable,
    account_line,
    billing_line,
    code_offer_line,
    further_pass_lines,
    money,
    plan_name,
    preview_lines,
)

__all__ = [
    "CURRENCY_SIGNS",
    "OFFER_COLUMNS",
    "OFFER_GAP",
    "PASSES",
    "QR_MODULE_SCALE",
    "QR_WIDTH_PX",
    "SUBSCRIPTIONS",
    "_PERIODS",
    "Billing",
    "ChangeResult",
    "ChangeStatus",
    "UpgradePage",
    "account_line",
    "billing_line",
    "code_offer_line",
    "further_pass_lines",
    "money",
    "plan_name",
    "preview_lines",
]


def _tr(text: str) -> str:
    return QApplication.translate("Upgrade", text)


class UpgradePage(Page):
    """Select a server-priced offer and use its checkout on a PC or phone."""

    back_wanted = Signal()
    restore_wanted = Signal()
    manage_wanted = Signal()

    def __init__(self, billing: Billing) -> None:
        super().__init__(_tr("Upgrade"))
        self._billing = billing
        self._paying = False
        self._account: Account | None = None
        self._account_ready = False
        self._account_revision = 0
        self._choice: Offer | None = None
        self._url: QUrl | None = None
        self._offers: tuple[Offer, ...] = ()
        self._list_tax_note: str | None = None
        self._prices = PriceList(())
        """The account's own prices (and the offer saved on it), kept
        under a typed code's."""
        self._code: str | None = None
        """A typed code the server accepted: sent with checkout, never kept."""
        self._code_offer: CodeOffer | None = None
        self._asking_code = False
        self._preview: ChangePreview | None = None
        self._pending_change: tuple[ChangePreview, Account | None] | None = None
        self._change_hold = QTimer(self)
        self._change_hold.setSingleShot(True)
        self._change_hold.timeout.connect(self._buttons)
        self._further_pass = False
        """The chosen pass is a further one: bought, not a change."""
        self._group = QButtonGroup(self)
        self._group.setExclusive(True)

        def _btn(
            text: str, slot: object, name: str = "", kind: str = ""
        ) -> QPushButton:
            props = {"kind": kind} if kind else {}
            btn = named(QPushButton(text), name, **props)
            btn.clicked.connect(slot)
            return btn

        def _lbl(
            role: str = "", plain: bool = False, name: str = "", hidden: bool = False
        ):
            lbl = named(label("", role, wrap=True), name)
            if plain:
                lbl.setTextFormat(Qt.TextFormat.PlainText)
            lbl.setHidden(hidden)
            return lbl

        self.current_plan = label("", wrap=True)
        self.manage = _btn(_tr("Manage subscription"), self.manage_wanted)
        self.resume = _btn(
            _tr("Resume auto-renew"),
            lambda: billing_flow.resume_subscription(self),
            kind="primary",
        )
        self.code_offer, self.tax_note = _lbl(plain=True), _lbl("Dim", plain=True)
        self.renewal, self.benefits = _lbl("Dim"), _lbl()
        self.free_allowance = _lbl("Dim", plain=True)
        self.choices = QGridLayout()
        self.choices.setSpacing(OFFER_GAP)
        self.terms = page_button(_tr("Terms"), TERMS, "upgrade.terms")
        self.auto_renewal = page_button(
            _tr("Auto-renewal terms"), AUTO_RENEWAL_TERMS, "upgrade.auto_renewal"
        )
        self.connection_check = _btn(
            _tr("Check connection"),
            lambda: billing_flow.check_connection(self),
            "upgrade.connection_check",
        )
        self.connection_result = _lbl("Dim", hidden=True)
        self.have_code = _btn(
            _tr("Use a code"),
            lambda: billing_flow.ask_code(self),
            "upgrade.have_code",
            "quiet",
        )
        self.code = named(QLineEdit(), "upgrade.code", _tr("Code"))
        self.code.setPlaceholderText(_tr("Code"))
        self.code.returnPressed.connect(lambda: billing_flow.check_code(self))
        self.code.textChanged.connect(lambda _: self._buttons())
        self.apply_code = _btn(_tr("Apply"), lambda: billing_flow.check_code(self))
        self.remove_code = _btn(
            _tr("Remove code"), lambda: billing_flow.remove_code(self), kind="quiet"
        )
        self.code_message = _lbl("Dim", hidden=True)
        self.preview = _lbl(plain=True, name="upgrade.preview", hidden=True)
        terms_link = f'<a href="{AUTO_RENEWAL_TERMS}">{_tr("terms")}</a>'
        refund_link = f'<a href="{WITHDRAW_PURCHASE}">{_tr("refund policy")}</a>'
        notice_txt = _tr(
            "Plus renews automatically until you cancel. See our {terms} and {refund_policy}."
        ).format(terms=terms_link, refund_policy=refund_link)
        self.checkout_notice = named(
            label(notice_txt, "Dim", wrap=True), "upgrade.checkout_notice"
        )
        self.checkout_notice.setTextFormat(Qt.TextFormat.RichText)
        self.checkout_notice.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextBrowserInteraction
        )
        self.checkout_notice.setOpenExternalLinks(False)
        self.checkout_notice.linkActivated.connect(
            lambda url: QDesktopServices.openUrl(QUrl(url))
        )
        self.review = _btn(
            _tr("Review change"),
            lambda: billing_flow.review_change(self),
            kind="primary",
        )
        self.confirm = _btn(
            _tr("Confirm change"),
            lambda: billing_flow.confirm_change(self),
            kind="primary",
        )
        self.pay_here = _btn(
            pc_or_mac(_tr("Pay on this PC"), _tr("Pay on this Mac")),
            lambda: billing_flow.start_payment(self, on_pc=True),
            kind="primary",
        )
        self.pay_phone = _btn(
            _tr("Show payment QR code"),
            lambda: billing_flow.start_payment(self, on_pc=False),
        )
        self.qr = label("")
        self.qr.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        self.qr.setAccessibleName(_tr("QR code for payment"))
        self.qr.hide()
        self.message = _lbl(hidden=True)
        self.pay = card(
            _tr("Checkout"),
            self.preview,
            self.checkout_notice,
            right_row(self.pay_phone, self.pay_here, self.review, self.confirm),
            self.qr,
            self.message,
        )
        fill(
            self.content,
            card(
                _tr("Your plan"),
                self.current_plan,
                right_row(self.manage, self.resume),
            ),
            self.code_offer,
            self.choices,
            self.tax_note,
            self.renewal,
            self.benefits,
            self.free_allowance,
            right_row(self.terms, self.auto_renewal),
            right_row(self.connection_check),
            self.connection_result,
            right_row(self.have_code, self.code, self.apply_code, self.remove_code),
            self.code_message,
            self.pay,
            right_row(
                _btn(_tr("Back to Account"), self.back_wanted),
                _btn(_tr("Restore purchase"), self.restore_wanted),
            ),
            1,
        )
        self._bound = Bound[UpgradePage]().on(
            UpgradePage._ui_state, self._apply_ui_state
        )
        self.set_account(None)
        self._choose(None)

    def _ui_state(self) -> tuple[bool | str, ...]:
        ready, free = self._account_ready, self._account_ready and not self.paying
        choice = self._choice if ready else None
        changing = choice is not None and billing_flow.is_changing(self)
        acc, codes = self._account, ready and not self._subscribed
        typed = self._code is not None
        asking = self._asking_code and not typed
        offer = (None if not typed else self._code_offer) or self._prices.code_offer
        rtxt = (
            _tr("Switch to {period}").format(period=_period(choice.period))
            if self._subscribed and choice and acc and choice.plan == acc.billing_plan
            else _tr("Review change")
        )
        return (
            ready,
            free,
            choice is not None and free,
            changing,
            self._preview is not None,
            billing_flow.can_pay(self),
            choice is not None,
            rtxt,
            ready and acc is not None and acc.provider is not None,
            ready and self._ending and self._billing.resume is not None,
            choice is not None and bool(self.renewal.text()),
            choice is not None
            and not self._subscribed
            and choice.plan in SUBSCRIPTIONS,
            not self.message.isHidden(),
            codes and offer is not None,
            codes and not typed and not asking,
            codes and asking,
            codes and typed,
            free and bool(self.code.text().strip()),
        )

    def _apply_ui_state(self, s: tuple[bool | str, ...]) -> None:
        (
            ready,
            free,
            avail,
            chg,
            rev,
            pays,
            has_c,
            rtxt,
            mgr,
            res,
            ren,
            terms,
            msg,
            co,
            hc,
            ask,
            rm,
            can_app,
        ) = s
        title = self.pay.title
        assert title is not None
        title.setText(_tr("Checkout") if pays else _tr("Review change"))
        title.setVisible(bool(pays or chg))
        self.pay.setVisible(bool(pays or chg or msg))
        for ctl, vis, en in (
            (self.pay_here, pays, avail and pays),
            (self.pay_phone, pays, avail and pays),
            (self.review, chg and not rev, avail and chg and not rev),
            (
                self.confirm,
                chg and rev and not pays,
                avail and chg and rev and not pays,
            ),
            (self.manage, mgr, free),
            (self.resume, res, free),
            (self.code, ask, free),
            (self.apply_code, ask, can_app),
            (self.remove_code, rm, free),
        ):
            ctl.setVisible(bool(vis))
            ctl.setEnabled(bool(en))
        self.review.setText(str(rtxt))
        self.renewal.setVisible(bool(ren))
        self.benefits.setVisible(bool(has_c))
        for item_w in (self.auto_renewal, self.checkout_notice):
            item_w.setVisible(bool(terms))
        self.code_offer.setVisible(bool(co))
        self.have_code.setVisible(bool(hc))
        for idx in range(self.choices.count()):
            if (it := self.choices.itemAt(idx)) and (card_w := it.widget()):
                card_w.setVisible(bool(ready))
        for radio in self._group.buttons():
            radio.setEnabled(bool(free))

    @property
    def paying(self) -> bool:
        return self._paying or self._change_hold.isActive()

    @property
    def has_prices(self) -> bool:
        return bool(self._offers)

    @property
    def code_applied(self) -> bool:
        """A typed code is in use: `main` keeps its prices over a reload."""
        return self._code is not None

    @property
    def _subscribed(self) -> bool:
        return self._account is not None and self._account.subscribed

    @property
    def _ending(self) -> bool:
        account = self._account
        return (
            account is not None
            and account.subscription is not None
            and account.subscription.status == "ending"
        )

    def show_status(self, text: str) -> None:
        self._say(text)

    def _clear_qr(self) -> None:
        self._url = None
        self.qr.clear()
        self.qr.hide()

    def refreshing_account(self) -> None:
        self._account_ready = False
        self._account_revision += 1
        self._clear_qr()
        self._forget_review()
        self.current_plan.setText(_tr("Checking your plan…"))
        if self._code is None:
            self.set_prices(PriceList(()))
        self._say("")
        billing_flow.show_code_offer(self)

    def account_unavailable(self, reason: str) -> None:
        self.refreshing_account()
        self.current_plan.setText(_tr("Plan unavailable"))
        self._say(reason)

    def set_account(self, account: Account | None) -> None:
        was = self._account
        self._account = account
        self._account_ready = account is not None
        self.current_plan.setText(
            billing_line(account) if account else _tr("Sign in to see your plan.")
        )
        self.free_allowance.setText(
            _tr(
                "A daily free allowance: about 20 minutes of listening.*\n"
                "*Available while capacity allows. The amount can vary and may be "
                "less at busy times."
            )
            if account is not None and account.plan == "beta_free"
            else ""
        )
        if self._pending_change is not None:
            preview, before = self._pending_change
            if billing_flow.change_seen(self, preview, before):
                billing_flow.finish_pending_change(self)
                self._say(_tr("Done. Your plan is updating."))
            elif account is None or (
                before is not None
                and (account.id != before.id or account.plan != before.plan)
            ):
                billing_flow.finish_pending_change(self)
                self._say("")
        previous_billing = was.billing_state if was else None
        current_billing = account.billing_state if account else None
        if previous_billing != current_billing:
            self._account_revision += 1
            self._clear_qr()
            self._forget_review()
            if was and (
                account is None
                or (was.id, was.plan, was.provider)
                != (account.id, account.plan, account.provider)
            ):
                self.clear()
            elif self._code is None:
                self._show(self._prices.offers, self._prices.tax_note)
            billing_flow.offer_description(self)
        billing_flow.show_code_offer(self)

    def clear(self) -> None:
        """Another account or plan: no prices, no code, nothing reviewed."""
        self._code = self._code_offer = None
        self._asking_code = False
        self._prices = PriceList(())
        self.code.clear()
        self.code_message.hide()
        self._show((), None)
        billing_flow.show_code_offer(self)

    def set_prices(self, prices: PriceList) -> None:
        """The account's own prices, with the code offer saved on it (if
        any). A typed code's prices stay up until it's removed."""
        self._prices = prices
        if self._code is None:
            self._show(prices.offers, prices.tax_note)
            billing_flow.show_code_offer(self)

    def _show(
        self,
        offers: tuple[Offer, ...],
        tax_note: str | None,
        *,
        select: Offer | None = None,
    ) -> None:
        self._list_tax_note = tax_note
        available = (
            o for o in offers if _sellable(o) and billing_flow.can_offer(self, o)
        )
        valid = tuple(sorted(available, key=lambda offer: _PERIODS[offer.period]))
        selected = select if select is not None else self._choice
        if self._offers == valid:
            if selected is not None and selected in valid and selected != self._choice:
                self._choose(selected)
            else:
                billing_flow.offer_description(self)
            return
        self._offers = valid
        self._choose(None)
        while item := self.choices.takeAt(0):
            if card := item.widget():
                card.hide()
                card.deleteLater()
        for button in self._group.buttons():
            self._group.removeButton(button)
        plans = [
            plan
            for plan in (*SUBSCRIPTIONS, *PASSES)
            if any(offer.plan == plan for offer in valid)
        ]
        buttons: dict[Offer, QRadioButton] = {}
        groups: list[tuple[str, list[Offer]]] = (
            [(_period(o.period), [o]) for o in valid]
            if plans == ["plus"]
            else [(plan_name(p), [o for o in valid if o.plan == p]) for p in plans]
        )
        columns = OFFER_COLUMNS.value
        for idx, (heading, group_offers) in enumerate(groups):
            offer_card = Card(heading)
            for offer in group_offers:
                lbl = _tr("Select plan") if plans == ["plus"] else _period(offer.period)
                buttons[offer] = self._add_offer(offer_card, offer, lbl)
            offer_card.column.addStretch(1)
            self.choices.addWidget(offer_card, idx // columns, idx % columns)
        for col in range(min(len(groups), columns)):
            self.choices.setColumnStretch(col, 1)
        if buttons:
            recommended = next(
                (offer for offer in buttons if self._recommended(offer)),
                next(iter(buttons)),
            )
            buttons[selected if selected in buttons else recommended].setChecked(True)
        self._bound.show(self, force=True)

    def _add_offer(self, card: Card, offer: Offer, title: str) -> QRadioButton:
        button = QRadioButton(title)
        button.setAccessibleName(
            f"{plan_name(offer.plan)} {title} {money(offer.price)}"
        )
        self._group.addButton(button)
        button.toggled.connect(lambda checked: self._choose(offer) if checked else None)
        if self._recommended(offer):
            card.setProperty("recommendedOffer", True)
            card.add(label(_tr("Recommended"), wrap=True))
        card.add(button)
        price_label = label(_price_line(offer), "StateTitle", wrap=True)
        price_label.setTextFormat(Qt.TextFormat.PlainText)
        card.add(price_label)
        if (monthly := offer.monthly) is not None:
            text = _tr("= {price} a month").format(price=money(monthly))
            monthly_label = label(text, "Dim", wrap=True)
            monthly_label.setTextFormat(Qt.TextFormat.PlainText)
            card.add(monthly_label)
        return button

    @staticmethod
    def _recommended(offer: Offer) -> bool:
        return (offer.plan, offer.period) in (("plus", "year"), ("premium", "pass_12"))

    def _choose(self, offer: Offer | None) -> None:
        self._selection_token = object()  # Switching away and back cancels a reply.
        self._choice = offer
        self._clear_qr()
        if self._pending_change is None:
            self._say("")
        self._forget_review()
        billing_flow.offer_description(self)
        self.benefits.setText(
            _tr("◷ Listening allowance    ◈ Learning tools")
            if offer and offer.plan in ("standard", "lite")
            else _tr("∞ Unlimited listening    ◈ Learning tools    ⚡ Priority")
            if offer
            else ""
        )
        self._buttons()

    def _change_hold_ms(self) -> int:
        return CHANGE_CONFIRMATION_HOLD.value * 60 * 1000

    @staticmethod
    def _as_offer(value: object) -> Offer | None:
        return value if isinstance(value, Offer) else None

    def _say(self, words: str) -> None:
        say(self.message, words)
        self._buttons()

    def _forget_review(self) -> None:
        self._preview = None
        self._further_pass = False
        self.preview.clear()
        self.preview.hide()

    def _buttons(self) -> None:
        self._bound.show(self)
