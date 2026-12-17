"""Account actions, consent and the handoff from sign-in to listening."""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from dataclasses import dataclass
from functools import partial
from typing import TYPE_CHECKING, Literal

from PySide6.QtWidgets import QApplication, QDialog

from polyglotic_desktop.main.feedback_reports import is_tester
from polyglotic_desktop.ports.open_beta import AccountError
from polyglotic_desktop.ui.app import ConnectionState
from polyglotic_desktop.ui.open_beta import (
    CrossBorderConsent,
    EmailSignIn,
    account_error,
    request_sign_in_region,
)
from polyglotic_desktop.ui.sign_in import AccountWork, SignInDialog, confirm_sign_out
from polyglotic_desktop.ui_next.alpha_notice import wire_alpha_notice
from polyglotic_desktop.ui_next.consent import ConsentDialog

if TYPE_CHECKING:
    from polyglotic_desktop.connection.client import Connection
    from polyglotic_desktop.connection.exchange import DataExchange
    from polyglotic_desktop.connection.open_beta import Accounts
    from polyglotic_desktop.core.shared.open_beta import Account
    from polyglotic_desktop.main.account_sign_in import SignInFlow
    from polyglotic_desktop.main.account_status import AccountStatus
    from polyglotic_desktop.main.billing import BillingController
    from polyglotic_desktop.main.hub import Hub
    from polyglotic_desktop.main.qt_exchange import QtExchange
    from polyglotic_desktop.main.qt_listener import QtListener
    from polyglotic_desktop.main.reports import Reports
    from polyglotic_desktop.ports.credentials import DeviceCredentials
    from polyglotic_desktop.ports.open_beta import Region
    from polyglotic_desktop.ui.app import DesktopApp
    from polyglotic_desktop.ui.open_beta import CredentialAccess
    from polyglotic_desktop.ui_next.caption_windows import CaptionWindows


log = logging.getLogger(__package__)


@dataclass(frozen=True)
class Auth:
    async_credentials: bool
    initially_signed_in: bool
    signing_out: Callable[[], bool]
    start: Callable[[], None]


def wire_auth(
    app: QApplication,
    desktop: DesktopApp,
    hub: Hub,
    windows: CaptionWindows,
    *,
    credentials: CredentialAccess,
    account_sign_in: SignInFlow,
    beta: Accounts,
    status: AccountStatus,
    billing: BillingController,
    listener: QtListener,
    connection: Connection,
    reports: Reports,
    exchange: DataExchange,
    exchanged: QtExchange,
    history_enabled: Callable[[], bool],
    set_aside_copies: Callable[[], int],
    forget_recent: Callable[[], None],
    transition: Callable[[Literal["start", "restart"]], None],
    once_running: Callable[[Callable[[], None]], None],
    code_asked: bool,
) -> Auth:
    account = hub.account
    over = hub.window
    signing_out = False
    sign_in_work = AccountWork(over)
    sign_in_dialog: EmailSignIn | SignInDialog | None = None

    def is_signing_out() -> bool:
        return signing_out

    def account_dialog(
        make: Callable[[DeviceCredentials], CrossBorderConsent | EmailSignIn],
        accepted: Callable[[], None],
    ) -> None:
        device = status.account_device()
        if device is None:
            return
        dialog = make(device)
        if dialog.exec() and dialog.account is not None:
            status.show_beta_account(dialog.account)
            accepted()
        dialog.deleteLater()

    def review_consent() -> None:
        account_dialog(
            lambda device: CrossBorderConsent(
                partial(beta.allow_cross_border, device), over
            ),
            listen_here,
        )

    def complete_sign_in(kind: Literal["start", "restart"]) -> None:
        reports.send_waiting()  # reports kept until now
        transition(kind)
        status.refresh_beta()

    def sign_in_finished(code: int) -> None:
        nonlocal sign_in_dialog
        dialog, sign_in_dialog = sign_in_dialog, None
        if dialog is None:
            return
        if code == QDialog.DialogCode.Accepted.value:
            account.set_signed_in(True)
            value = dialog.account if isinstance(dialog, EmailSignIn) else None
            if value is not None:
                account_sign_in.supported = True
                status.show_sign_in_method()
            status.show_beta_account(value)
            reports.cohort_seen(
                value.cohort if value is not None else account_sign_in.cohort.take()
            )
            complete_sign_in("restart")  # replace the tokenless session
        dialog.deleteLater()

    def sign_in_recovered() -> None:
        desktop.home_notice.emit("")
        account.set_signed_in(True)
        if exchange.account is not None:
            account.show_account(exchange.account)
        complete_sign_in("restart")

    def sign_in(*, restoring: bool = False) -> None:
        if (
            signing_out
            or sign_in_work.busy
            or sign_in_dialog is not None
            or credentials.loading
        ):
            return
        if credentials.retry_for_sign_in(
            on_recovered=sign_in_recovered,
            on_open_dialog=lambda: sign_in(restoring=restoring),
        ):
            return
        device = credentials.load()
        read = beta.region

        def verify(challenge: str, code: str) -> Account:
            return beta.verify(
                challenge, code, lambda _: connection.disconnect_account()
            )

        def probed(result: Region | AccountError | None) -> None:
            nonlocal sign_in_dialog
            if signing_out or credentials.load() != device:
                return
            region = account_sign_in.use_region(read, result)
            hub.account.set_market(account_sign_in.market)
            status.show_sign_in_method()
            if region is None and restoring:
                hub.home.state.set_notice(account_error(AccountError("unavailable")))
                return
            sign_in_dialog = account_sign_in.dialog(
                region,
                verify,
                again=credentials.install_id() is not None,
                parent=over,
                restoring=restoring,
            )
            sign_in_dialog.finished.connect(sign_in_finished)
            sign_in_dialog.setModal(True)
            sign_in_dialog.show()

        request_sign_in_region(
            read, sign_in_work, probed, beta_confirmed=account_sign_in.supported is True
        )

    def restore_purchase() -> None:
        if credentials.load() is None:
            sign_in(restoring=True)
        else:
            status.refresh_beta()
            hub.home.state.set_notice(
                QApplication.translate(
                    "OpenBeta",
                    "To restore a purchase made with another email, sign out and verify that email.",
                )
            )
            hub.window.go_to("home")

    def add_email() -> None:
        """Attach email verification to an account created by an invite code."""
        account_dialog(
            lambda _: EmailSignIn(
                beta.region, account_sign_in.start_email, beta.verify, None, over
            ),
            status.refresh_beta,
        )

    def listen_here() -> None:
        """Home's "Listen here" after listening moved to another device: the
        stopped session goes, and a new one takes listening back (the other
        device is then the one told)."""
        transition("restart")

    def have_code() -> None:
        """Redeem a Plus code on the current account and renew its session."""
        if SignInDialog(partial(account_sign_in.redeem, signed_in=True), over).exec():
            reports.cohort_seen(account_sign_in.cohort.take())
            listen_here()
            status.refresh_beta()

    def sign_out() -> None:
        nonlocal signing_out
        if signing_out:
            return
        if confirm_sign_out(over, unsent=exchange.has_waiting()):
            signing_out = True
            device = credentials.load()
            status.show_beta_account(None)
            account.set_signed_in(False)
            dropped = reports.clear_for_sign_out()
            if dropped:
                log.info("signed out: %d waiting report(s) dropped", dropped)
            desktop.set_connection(ConnectionState.SIGN_IN_NEEDED)

            def signed_out(result: object) -> None:
                nonlocal signing_out
                signing_out = False
                if isinstance(result, AccountError):
                    account.set_signed_in(credentials.load() is not None)
                    hub.home.state.set_notice(account_error(result))
                    return
                desktop.set_connection(ConnectionState.SIGN_IN_NEEDED)
                if device is not None and account_sign_in.supported is True:

                    def revoke() -> None:
                        try:
                            beta.revoke(device)
                        except AccountError:
                            log.info(
                                "couldn't revoke the signed-out device at the server"
                            )

                    threading.Thread(
                        target=revoke, name="revoke-device", daemon=True
                    ).start()

            sign_out_work.run(connection.sign_out, signed_out)

    def choose_what_to_share() -> None:
        dialog = ConsentDialog(
            exchange.consent,
            over,
            tester=is_tester(desktop.settings.value),
            history_enabled=history_enabled(),
        )
        if dialog.exec():  # the yes given at start goes with it
            exchange.choose_consent(*dialog.choices(), agreement=dialog.agreement())

    def delete_learning() -> None:
        from polyglotic_desktop.ui.delete_learning import DeleteLearningDialog

        set_aside = set_aside_copies()
        dialog = DeleteLearningDialog(over, set_aside)
        if dialog.exec():
            forget_recent()
            reports.clear_problems()  # a waiting report's captions and audio too
            exchanged.delete_here = dialog.delete_on_this_pc()
            exchange.delete_learning()

    billing.restore_purchase = restore_purchase
    status.connect(
        listener, billing, signing_out=is_signing_out, listen_here=listen_here
    )
    hub.home.listen_here_wanted.connect(listen_here)
    account.have_code.triggered.connect(have_code)
    account.sign_in.triggered.connect(lambda: sign_in())
    account.add_email.triggered.connect(add_email)
    account.sign_out.triggered.connect(sign_out)
    account.your_data.triggered.connect(choose_what_to_share)
    account.delete_learning.triggered.connect(delete_learning)
    account.upgrade.triggered.connect(billing.open_upgrade)

    desktop.usage.triggered.connect(billing.upgrade_from_tray)  # the tray's usage line
    account.restore_purchase.triggered.connect(restore_purchase)
    hub.home.upgrade_wanted.connect(billing.open_upgrade)
    windows.upgrade_wanted.connect(billing.upgrade_from_tray)
    from polyglotic_desktop.connection.protocol import parse_at

    wire_alpha_notice(listener._plan, hub.home.alpha_notice, desktop.settings, parse_at)
    hub.home.review_consent_wanted.connect(review_consent)
    sign_out_work = AccountWork(over)
    status.start_polling()

    def account_page_changed() -> None:
        if hub.window.current == "upgrade":
            billing.refresh_upgrade()
        elif hub.window.current == "account":
            status.refresh_beta()

    billing.watch_window(app, account_page_changed)
    async_credentials = credentials.needs_async_load
    signed_in = False if async_credentials else credentials.load() is not None
    if not async_credentials:
        once_running(status.refresh_beta)
    account.set_signed_in(signed_in)
    if account_sign_in.first_account is not None:
        status.show_beta_account(account_sign_in.first_account)
        reports.cohort_seen(account_sign_in.first_account.cohort)
    if signed_in and exchange.account is not None:
        account.show_account(exchange.account)

    def finish_async_sign_in(device: DeviceCredentials | None) -> None:
        ready = device is not None
        account.set_signed_in(ready)
        if ready and exchange.account is not None:
            account.show_account(exchange.account)
        if (
            not ready
            and not code_asked
            and not credentials.access_refused
            and not credentials.needs_async_load
        ):
            once_running(sign_in)
        complete_sign_in("restart" if ready else "start")

    def start() -> None:
        if async_credentials:
            credentials.start_load(finish_async_sign_in)
        else:
            if not signed_in and not code_asked and not credentials.access_refused:
                once_running(sign_in)
            transition("start")

    return Auth(async_credentials, signed_in, is_signing_out, start)
