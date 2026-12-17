"""Lazy Upgrade page, checkout and subscription requests."""

from __future__ import annotations

from collections.abc import Callable
from functools import partial
from typing import TYPE_CHECKING

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QDesktopServices

from polyglotic_desktop.ports.open_beta import AccountError
from polyglotic_desktop.ui.open_beta import account_error
from polyglotic_desktop.ui.sign_in import AccountWork
from polyglotic_desktop.ui_next.upgrade import Billing, ChangeStatus, UpgradePage

if TYPE_CHECKING:
    from PySide6.QtWidgets import QApplication

    from polyglotic_desktop.core.shared.open_beta import (
        Account,
        ChangePreview,
        Offer,
        PriceList,
    )
    from polyglotic_desktop.main.account_sign_in import SignInFlow
    from polyglotic_desktop.main.account_status import AccountStatus
    from polyglotic_desktop.main.hub import Hub
    from polyglotic_desktop.ports.credentials import DeviceCredentials
    from polyglotic_desktop.ui_next.upgrade import ChangeResult


class BillingController:
    restore_purchase: Callable[[], None]

    def __init__(
        self,
        hub: Hub,
        flow: SignInFlow,
        status: AccountStatus,
        captions_reachable: Callable[[], bool],
    ) -> None:
        self._hub = hub
        self._flow = flow
        self._beta = flow.accounts
        self._status = status
        self._captions_reachable = captions_reachable
        over = hub.window
        self._checkout_work = AccountWork(over)
        self.page: UpgradePage | None = None

    def watch_window(
        self, app: QApplication, account_page_changed: Callable[[], None]
    ) -> None:
        def billing_window_returned(state: Qt.ApplicationState) -> None:
            if state == Qt.ApplicationState.ApplicationActive:
                account_page_changed()

        self._hub.window.stack.currentChanged.connect(account_page_changed)
        app.applicationStateChanged.connect(billing_window_returned)

    def billing_ask[T, R](
        self,
        call: Callable[[DeviceCredentials, Account], T],
        deliver: Callable[[R | str], None],
        shown: Callable[[T], R],
        refused: Callable[[AccountError], R | str] | None = None,
    ) -> None:
        """One of the Upgrade page's requests: `call` on a worker, its
        answer `shown` to the page - or the words for why not."""
        device, value = self._status.account_device(), self._status.current
        if device is None or value is None:
            deliver(account_error(AccountError("sign_in_required")))
            return
        if self._checkout_work.busy:
            deliver(account_error(AccountError("unavailable")))
            return

        def received(result: T | AccountError) -> None:
            if device != self._status.account_device():
                result = AccountError("sign_in_required")
            deliver(
                (refused or account_error)(result)
                if isinstance(result, AccountError)
                else shown(result)
            )

        self._checkout_work.run(partial(call, device, value), received)

    def checkout(
        self,
        offer: Offer,
        code: str | None,
        deliver: Callable[[QUrl | Offer | str], None],
    ) -> None:
        from polyglotic_desktop.connection.open_beta import QuoteChanged

        buyer = self._status.current

        def finished(result: QUrl | Offer | str) -> None:
            if (
                buyer is None
                or self._status.current is None
                or buyer.billing_state != self._status.current.billing_state
                or buyer.registered != self._status.current.registered
                or self.page is None
                or not self.page.isVisible()
            ):
                deliver("")
            else:
                deliver(result)

        def shown(link: str) -> QUrl | Offer:
            return QUrl(link)

        def refused(error: AccountError) -> QUrl | Offer | str:
            if isinstance(error, QuoteChanged):
                return error.replacement
            return account_error(error)

        self.billing_ask(
            lambda device, value: self._beta.checkout(device, value, offer, code),
            finished,
            shown,
            refused,
        )

    def check_code(self, code: str, deliver: Callable[[PriceList | str], None]) -> None:
        self.billing_ask(
            lambda device, _: self._beta.check_code(device, code),
            deliver,
            lambda prices: prices,
        )

    def preview_change(
        self, offer: Offer, deliver: Callable[[ChangePreview | str | None], None]
    ) -> None:
        self.billing_ask(
            lambda device, _: self._beta.preview_change(
                device, offer, allow_resume=True
            ),
            deliver,
            lambda preview: preview,
            # not a change the server previews: the page says what it is
            lambda error: (
                None if error.code == "change_not_available" else account_error(error)
            ),
        )

    def change_plan(
        self, preview: ChangePreview, deliver: Callable[[ChangeResult], None]
    ) -> None:
        def changed(link: str | None) -> QUrl | ChangeStatus | None:
            self._status.refresh_beta()  # the plan as the server now has it
            return QUrl(link) if link is not None else None

        def refused(error: AccountError) -> ChangeStatus | str:
            if error.code == "change_confirmation_pending":
                self._status.refresh_beta()
                return ChangeStatus.PENDING
            return account_error(error)

        self.billing_ask(
            lambda device, _: self._beta.change(device, preview),
            deliver,
            changed,
            refused,
        )

    def resume_renewal(self, deliver: Callable[[str | None], None]) -> None:
        def finished(reason: str | None) -> None:
            deliver(reason)
            if reason is None:
                self.refresh_upgrade()

        self.billing_ask(
            lambda device, _: self._beta.resume_renewal(device),
            finished,
            lambda _: None,
        )

    def refresh_upgrade(self) -> None:
        if self.page is not None and self._status.account_device() is not None:
            self.page.refreshing_account()
            self._status.refresh_beta(reload_upgrade=True)

    def open_upgrade(self) -> None:
        if self._flow.supported is not True:
            return
        if self.page is None:
            self.page = UpgradePage(
                Billing(
                    self.checkout,
                    self.check_code,
                    self.preview_change,
                    self.change_plan,
                    self.resume_renewal,
                    lambda deliver: self._checkout_work.run(
                        self._captions_reachable,
                        lambda answer: deliver(
                            answer if isinstance(answer, bool) else False
                        ),
                    ),
                )
            )
            self.page.back_wanted.connect(lambda: self._hub.window.go_to("account"))
            self.page.restore_wanted.connect(self.restore_purchase)
            self.page.manage_wanted.connect(self.manage_subscription)
            self._hub.window.add_page("upgrade", "", self.page, place=None)
        if self._hub.window.current == "upgrade":
            self.refresh_upgrade()
        else:
            self._hub.window.go_to("upgrade")

    def manage_subscription(self) -> None:
        device = self._status.account_device()
        if device is None or self.page is None or self._checkout_work.busy:
            return
        page = self.page

        def received(result: str | AccountError) -> None:
            if device != self._status.account_device():
                return
            if isinstance(result, AccountError):
                page.show_status(account_error(result))
            else:
                QDesktopServices.openUrl(QUrl(result))

        self._checkout_work.run(
            partial(self._beta.subscription_portal, device), received
        )

    def upgrade_from_tray(self) -> None:
        self.open_upgrade()
        self._hub.show(False)
