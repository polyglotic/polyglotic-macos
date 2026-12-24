"""Show sign-in state, plan details and data sharing controls.

`main` connects the page's actions to account services and dialogs.
Sign-in and code redemption are separate actions. Signing out clears
the account details and disables learning data deletion.
"""

from PySide6.QtCore import Qt
from PySide6.QtGui import QAction
from PySide6.QtWidgets import QApplication, QHBoxLayout, QPushButton

from polyglotic_desktop.core.shared.open_beta import Account
from polyglotic_desktop.core.shared.papers import (
    CANCEL_SUBSCRIPTION,
    PLUS,
    PRIVACY_NOTICE,
    TESTER_AGREEMENT,
    WITHDRAW_PURCHASE,
)
from polyglotic_desktop.os_words import pc_or_mac
from polyglotic_desktop.ui_next.home import Page, sign_in_needed
from polyglotic_desktop.ui_next.kit.controls import label, page_button, right_row
from polyglotic_desktop.ui_next.kit.form import (
    action_view,
    card,
    fill,
    line,
    named,
    say,
)
from polyglotic_desktop.ui_next.plan import get_plus_text, plan_text
from polyglotic_desktop.ui_next.upgrade import billing_line
from polyglotic_desktop.ui_next.views.plan import PlanLine

SHORT_ID = 8
"""Characters of the account ID shown: plenty to tell testers apart."""


def _tr(text: str) -> str:
    return QApplication.translate("Account", text)


class AccountPage(Page):
    """Signing in and out, what's shared, deleting learning data, feedback."""

    def __init__(self, plus: str = PLUS) -> None:
        """`plus`: the site's Plus page that "Get Plus" opens (with the
        install's `?ref=`, once it has one: `views.plan.plus_page`)."""
        super().__init__(_tr("Account"))
        act = self._action
        self.sign_in = act("account.sign_in", _tr("Sign in"))
        self.sign_out = act("account.sign_out", _tr("Sign out"))
        self.have_code = act("account.have_code", _tr("Redeem a code"))
        self.add_email = act("account.add_email", _tr("Add email address"))
        self.upgrade = act("account.upgrade", _tr("Upgrade"))
        self.restore_purchase = act("account.restore_purchase", _tr("Restore purchase"))
        self.your_data = act("account.your_data", _tr("Choose shared data"))
        self.delete_learning = act(
            "account.delete_learning", _tr("Delete learning data…")
        )

        row = line(inset=False)
        self.state = named(label("", wrap=True), "account.state")
        row.add_widget(self.state, stretch=1)
        self.sign_in_button = action_view(self.sign_in, "primary")
        self.have_code_button = action_view(self.have_code, "secondary")
        self.add_email_button = action_view(self.add_email, "secondary")
        self.sign_out_button = action_view(self.sign_out, "secondary")
        for btn in (
            self.sign_in_button,
            self.have_code_button,
            self.add_email_button,
            self.sign_out_button,
        ):
            row.addWidget(btn)
        self.account_id = label("", "Dim", wrap=True)
        this_pc = card(
            pc_or_mac(_tr("This PC"), _tr("This Mac")),
            row,
            self.account_id,
            right_row(action_view(self.restore_purchase, "secondary")),
        )

        self.plan = named(label("", wrap=True), "account.plan")
        self.get_plus = named(
            page_button(get_plus_text(), plus, "account.get_plus"), kind="primary"
        )
        plan_row = fill(QHBoxLayout(), self.plan, self.get_plus)
        plan_row.setSpacing(8)
        plan_row.setStretch(0, 1)
        self.plan_card = card(_tr("Plus"), plan_row)
        self.plan_card.hide()  # until a session brings the plan

        self.beta_plan = label("", wrap=True)
        self.beta_card = card(
            _tr("Your plan"),
            self.beta_plan,
            right_row(action_view(self.upgrade, "primary")),
        )
        self.beta_card.hide()

        shared = card(
            _tr("Shared data"),
            right_row(action_view(self.your_data, "secondary")),
            subtitle=_tr(
                "Choose whether to send usage statistics, crash reports and how "
                "often you hear words."
            ),
        )
        learning = card(
            _tr("Your learning data"),
            right_row(action_view(self.delete_learning, "secondary")),
            subtitle=pc_or_mac(
                _tr(
                    "We keep the words you look up, save and mark, with their times, "
                    "on our server. This lets saved words and progress follow you to "
                    "another PC and shows us how people learn. You can delete this "
                    "data for every language from our server, and choose whether to "
                    "also delete it from this PC."
                ),
                _tr(
                    "We keep the words you look up, save and mark, with their times, "
                    "on our server. This lets saved words and progress follow you to "
                    "another computer and shows us how people learn. You can delete "
                    "this data for every language from our server, and choose whether "
                    "to also delete it from this Mac."
                ),
            ),
        )
        papers = card(
            _tr("Privacy and testing"),
            right_row(
                page_button(
                    _tr("Privacy notice"), PRIVACY_NOTICE, "account.privacy_notice"
                ),
                page_button(
                    _tr("Tester agreement"),
                    TESTER_AGREEMENT,
                    "account.tester_agreement",
                ),
            ),
            subtitle=_tr("Read what we keep and the terms you accepted as a tester."),
        )
        self.purchase_rights = card(
            _tr("Your purchase"),
            right_row(
                page_button(
                    _tr("Cancel your subscription"),
                    CANCEL_SUBSCRIPTION,
                    "account.cancel_subscription",
                ),
                page_button(
                    _tr("Withdraw from a purchase"),
                    WITHDRAW_PURCHASE,
                    "account.withdraw_purchase",
                ),
            ),
        )
        self.purchase_rights.hide()
        fill(
            self.content,
            this_pc,
            self.plan_card,
            self.beta_card,
            shared,
            learning,
            papers,
            self.purchase_rights,
            1,
        )
        self._email_sign_in = True
        self.set_signed_in(False)

    def set_market(self, country: str) -> None:
        """Show statutory purchase routes in markets where they apply."""
        self.purchase_rights.setVisible(country.upper() in WITHDRAWAL_MARKETS)

    def _action(self, name: str, text: str) -> QAction:
        action = QAction(text, self)
        action.setObjectName(name)
        self.addAction(action)
        return action

    def add_feedback(self, *actions: QAction) -> None:
        buttons = []
        for action in actions:
            button = QPushButton(action.text().replace("&", ""))
            button.setObjectName(action.objectName() or "account.feedback")
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.clicked.connect(action.trigger)
            buttons.append(button)
        feedback = card(
            _tr("Feedback"),
            right_row(*buttons),
            subtitle=_tr(
                "Tell us what went wrong or what would help - with the app's log "
                "if you like. You see everything before it's sent."
            ),
        )
        self.content.insertWidget(self.content.count() - 1, feedback)

    def use_email_sign_in(self, available: bool) -> None:
        self._email_sign_in = available
        self.restore_purchase.setVisible(available)
        if self.sign_in.isVisible():
            self.set_signed_in(False)

    def set_signed_in(self, signed_in: bool) -> None:
        self.state.setText(
            pc_or_mac(_tr("Signed in on this PC."), _tr("Signed in on this Mac."))
            if signed_in
            else _tr("Not signed in — {needed}.").format(
                needed=sign_in_needed(self._email_sign_in)
            )
        )
        self.sign_in.setVisible(not signed_in)
        self.sign_out.setVisible(signed_in)
        self.have_code.setVisible(signed_in)
        self.add_email.setVisible(False)
        self.delete_learning.setEnabled(signed_in)
        if not signed_in:
            say(self.account_id, "")
            self.show_plan(None)
            self.show_beta_account(None)

    def show_beta_account(self, account: Account | None) -> None:
        show_plan = (
            account is not None and account.registered and account.plan != "alpha"
        )
        self.beta_card.setVisible(show_plan)
        self.upgrade.setVisible(show_plan)
        if account is not None:
            self.plan_card.hide()
            if show_plan:
                self.beta_plan.setText(billing_line(account))
            if account.email is not None:
                self.state.setText(account.email)
            elif not account.registered:
                self.state.setText(_tr("Signed in with invite code"))
            self.add_email.setVisible(not account.registered)
            self.show_account(account.id)

    def show_plan(self, line: PlanLine | None) -> None:
        """The account's plan in one line, and "Get Plus" when it ends with
        nothing after it (None: no plan heard - signed out, say)."""
        self.plan_card.setVisible(line is not None)
        if line is None:
            return
        self.plan.setText(plan_text(line))
        self.get_plus.setVisible(line.get_plus)

    def show_account(self, account_id: str) -> None:
        """The account the server says this PC is signed in to (`welcome`),
        shortened: what the learner quotes to see, export or delete their
        data."""
        say(
            self.account_id,
            _tr(
                "Account ID: {id}. Include it when you contact us about your data."
            ).format(id=account_id[:SHORT_ID]),
        )


_WITHDRAWAL_CSV = (
    "AT,BE,BG,CH,CY,CZ,DE,DK,EE,ES,FI,FR,GB,GR,HR,HU,"
    "IE,IS,IT,LI,LT,LU,LV,MT,NL,NO,PL,PT,RO,SE,SI,SK"
)
WITHDRAWAL_MARKETS = frozenset(_WITHDRAWAL_CSV.split(","))
