"""Keep the displayed account in sync with polling and listening updates."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from http import HTTPStatus
from typing import TYPE_CHECKING, Protocol

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QApplication

from polyglotic_desktop.core.shared.open_beta import (
    Account,
    Allowance,
    PriceList,
    UsageWarnings,
)
from polyglotic_desktop.ports.open_beta import AccountError
from polyglotic_desktop.ui.app import ConnectionState
from polyglotic_desktop.ui.open_beta import account_error
from polyglotic_desktop.ui.sign_in import AccountWork
from polyglotic_desktop.ui_next.upgrade import account_line

if TYPE_CHECKING:
    from polyglotic_desktop.connection import protocol
    from polyglotic_desktop.main.account_sign_in import SignInFlow
    from polyglotic_desktop.main.hub import Hub
    from polyglotic_desktop.main.qt_listener import QtListener
    from polyglotic_desktop.ports.credentials import DeviceCredentials
    from polyglotic_desktop.ui.app import DesktopApp
    from polyglotic_desktop.ui.open_beta import CredentialAccess
    from polyglotic_desktop.ui_next.caption_windows import CaptionWindows
    from polyglotic_desktop.ui_next.upgrade import UpgradePage
    from polyglotic_desktop.ui_next.views.plan import PlanLine

BETA_ACCOUNT_REFRESH_MS = 30_000  # ms between account checks while signed in


def _show_upgrade_prices(
    page: UpgradePage,
    account: Account,
    prices: PriceList | AccountError | None,
) -> None:
    """Apply one account refresh's server-owned quote to the Upgrade page."""
    page.set_account(account)
    if isinstance(prices, AccountError):
        page.set_prices(PriceList(()))
        page.show_status(account_error(prices))
    elif prices is not None:
        page.set_prices(prices)
        page.show_status(
            ""
            if page.has_prices or account.subscribed
            else QApplication.translate("Upgrade", "Local prices are unavailable.")
        )


class _Upgrade(Protocol):
    @property
    def page(self) -> UpgradePage | None: ...
    def open_upgrade(self) -> None: ...


class AccountStatus:
    def __init__(
        self,
        hub: Hub,
        desktop: DesktopApp,
        windows: CaptionWindows,
        credentials: CredentialAccess,
        flow: SignInFlow,
        *,
        show_usage_meter: Callable[
            [Account | None, UsageWarnings, CaptionWindows, DesktopApp], int | None
        ],
        plus_is_back: Callable[[ConnectionState | None, PlanLine], bool],
    ) -> None:
        self._hub = hub
        self._desktop = desktop
        self._windows = windows
        self._credentials = credentials
        self._flow = flow
        self._beta = flow.accounts
        self._show_usage_meter = show_usage_meter
        self._plus_is_back = plus_is_back
        self.current = flow.first_account
        self._warnings = UsageWarnings()
        self._refresh_pending = False
        self._revision = 0
        over = hub.window
        self._account_work = AccountWork(over)

    def connect(
        self,
        listener: QtListener,
        upgrade: _Upgrade,
        *,
        signing_out: Callable[[], bool],
        listen_here: Callable[[], None],
    ) -> None:
        self._upgrade = upgrade
        self._signing_out = signing_out
        self._listen_here = listen_here
        self.show_sign_in_method()
        listener.allowance_seen.connect(
            self.live_allowance, Qt.ConnectionType.QueuedConnection
        )
        self._desktop.connection_changed.connect(self.clear_beta_on_sign_out)
        listener.plan_shown.connect(self.plan_from_session)

    def start_polling(self) -> None:
        over = self._hub.window
        account_refresh = QTimer(over, interval=BETA_ACCOUNT_REFRESH_MS)
        account_refresh.timeout.connect(self.refresh_beta)
        account_refresh.start()

    def account_device(self) -> DeviceCredentials | None:
        return None if self._signing_out() else self._credentials.load()

    def show_sign_in_method(self) -> None:
        self._hub.account.use_email_sign_in(self._flow.supported is True)
        self._hub.home.state.use_email_sign_in(self._flow.supported is True)

    def show_beta_account(self, value: Account | None) -> None:
        prior, self.current = self.current, value
        self._revision += 1
        level = self._show_usage_meter(
            value, self._warnings, self._windows, self._desktop
        )
        if value is not None:
            self._hub.account.show_beta_account(value)
            if value.registered and value.plan != "alpha":
                self._hub.home.state.set_plan(account_line(value))
        elif prior is not None:
            self._hub.account.show_beta_account(None)
            self._hub.home.state.set_plan(None)
        upgrade = self._upgrade.page
        if upgrade is not None and value is None:
            upgrade.set_account(None)
        if level == 0 and self._hub.window.current != "upgrade":
            # the Upgrade page is what the main window shows next; it isn't
            # raised over the game or call the captions were on
            self._upgrade.open_upgrade()
        if (
            prior is not None
            and value is not None
            and prior.plan == "beta_free"
            and value.plan not in ("alpha", "beta_free")
        ):
            # Only announce a known paid plan while the main window is visible.
            from polyglotic_desktop.ui_next.kit.toast import show_toast
            from polyglotic_desktop.ui_next.upgrade import plan_name

            name = plan_name(value.plan)
            seen = self._hub.window.isVisible() and not self._hub.window.isMinimized()
            if seen and name != plan_name(""):
                show_toast(
                    QApplication.translate("Upgrade", "{plan} is on.").format(
                        plan=name
                    ),
                    self._hub.window,
                )

    def refresh_beta(self, *, reload_upgrade: bool = False) -> None:
        device = self.account_device()
        if self._flow.supported is False or device is None:
            return
        self._refresh_pending |= reload_upgrade
        if self._account_work.busy:
            return
        reload_upgrade, self._refresh_pending = self._refresh_pending, False
        visible = self._hub.window.isVisible()
        page = (
            self._upgrade.page
            if self._hub.window.current == "upgrade" and (visible or reload_upgrade)
            else None
        )
        billing = page is not None or (
            visible and self._hub.window.current == "account"
        )
        prior, revision = self.current, self._revision
        missing_prices = page is not None and not page.has_prices

        def fetch() -> tuple[Account, PriceList | AccountError | None]:
            assert device is not None
            value = self._beta.current(device, billing=billing)
            prices = None
            subscription = value.subscription
            can_switch = subscription is not None and subscription.can_switch
            if page is not None and (
                reload_upgrade
                or prior is None
                or prior.billing_state != value.billing_state
                or (missing_prices and (can_switch or not value.subscribed))
            ):
                try:
                    prices = self._beta.prices(device, billing=True)
                except AccountError as error:
                    return value, error
            return value, prices

        def received(
            result: tuple[Account, PriceList | AccountError | None] | AccountError,
        ) -> None:
            if self._refresh_pending:
                self.refresh_beta()
                return
            if device != self.account_device():
                return
            latest = self.current if revision != self._revision else None
            if revision != self._revision and (
                latest is None
                or prior is None
                or replace(latest, allowance=prior.allowance) != prior
            ):
                self.refresh_beta(reload_upgrade=reload_upgrade)
                return
            if isinstance(result, AccountError):
                if (
                    result.status == HTTPStatus.NOT_FOUND
                    and self._flow.supported is None
                ):
                    self._flow.supported = False
                    self.show_sign_in_method()
                if page is not None:
                    page.account_unavailable(account_error(result))
                return
            value, prices = result
            if latest is not None and (latest.id, latest.plan, latest.registered) == (
                value.id,
                value.plan,
                value.registered,
            ):
                # A listening update reached the app while the account request was in flight.
                value = replace(value, allowance=latest.allowance)
            self._flow.supported = True
            self.show_sign_in_method()
            self.show_beta_account(value)
            if page is not None:
                _show_upgrade_prices(page, value, prices)
            if self._desktop.connection is ConnectionState.ALLOWANCE_EXHAUSTED and (
                value.allowance is None or value.allowance.percent > 0
            ):
                self._listen_here()

        self._account_work.run(fetch, received)

    def live_allowance(
        self,
        update: protocol.AllowanceUpdate | protocol.AllowanceExhausted,
    ) -> None:
        if (
            self._signing_out()
            or self._desktop.connection is ConnectionState.SIGN_IN_NEEDED
        ):
            return
        if self.current is None:
            self.refresh_beta()
        else:
            self.show_beta_account(
                replace(
                    self.current,
                    allowance=Allowance(update.left, update.resets_at),
                )
            )

    def clear_beta_on_sign_out(self, state: ConnectionState, _retry: object) -> None:
        if state is ConnectionState.SIGN_IN_NEEDED and self._credentials.load() is None:
            self.show_beta_account(None)

    def plan_from_session(self, line: PlanLine) -> None:
        if self.current is None or self.current.plan == "alpha":
            self._hub.show_plan(line)
        elif line.has_plus != (self.current.plan in ("plus", "premium")):
            # A plan change should not wait for the next poll.
            self.refresh_beta()

        if self._plus_is_back(self._desktop.connection, line):
            self._listen_here()
