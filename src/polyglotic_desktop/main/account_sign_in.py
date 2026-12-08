"""Shared sign-in flow for first run and the Account and Home actions."""

from __future__ import annotations

from collections.abc import Callable
from functools import cached_property
from typing import TYPE_CHECKING

from PySide6.QtWidgets import QApplication, QWidget

from polyglotic_desktop.core.shared.open_beta import Account
from polyglotic_desktop.ports.credentials import CredentialStore
from polyglotic_desktop.ports.open_beta import AccountError, Region
from polyglotic_desktop.ui.open_beta import EmailSignIn, sign_in_region
from polyglotic_desktop.ui.sign_in import SignInDialog, SignInFailed, SignInProblem

if TYPE_CHECKING:
    from polyglotic_desktop.connection.app import AppInfo
    from polyglotic_desktop.connection.open_beta import Accounts
    from polyglotic_desktop.connection.sign_in import RedeemResult


def sign_in_problem(result: RedeemResult) -> SignInFailed | None:
    """The connection's answer to an invite code, as the sign-in dialog
    shows it; None once signed in."""
    from polyglotic_desktop.connection.sign_in import (
        InviteNotValid,
        NotACode,
        PlusAlready,
        SignedIn,
        SignInAgain,
        SignOutFirst,
        SubscriptionEnded,
        TooManyAttempts,
    )

    if isinstance(result, SignedIn):
        return None
    if isinstance(result, NotACode):
        return SignInFailed(SignInProblem.NOT_A_CODE)
    if isinstance(result, InviteNotValid):
        return SignInFailed(SignInProblem.NOT_VALID)
    if isinstance(result, SubscriptionEnded):
        return SignInFailed(SignInProblem.SUBSCRIPTION_ENDED)
    if isinstance(result, TooManyAttempts):
        return SignInFailed(SignInProblem.TOO_MANY_ATTEMPTS, result.retry_after)
    if isinstance(result, PlusAlready):
        return SignInFailed(SignInProblem.PLUS_ALREADY)
    if isinstance(result, SignInAgain):
        return SignInFailed(SignInProblem.SIGN_IN_AGAIN)
    if isinstance(result, SignOutFirst):
        return SignInFailed(SignInProblem.SIGN_OUT_FIRST)
    return SignInFailed(SignInProblem.UNREACHABLE, unreachable=result.unreachable)


class SignedInCohort:
    """The cohort a code signed in with - the redeem answer's - handed from
    the sign-in thread to the interface's: the account's test group is known
    from the first minute, so an alpha tester's "Report a problem" and
    diagnostics don't wait for the first session's `welcome` (polyglotic-hq
    279). `answered` runs on the sign-in thread; the dialog's own answer
    reaches the interface's thread after it, and `take` is read there."""

    def __init__(self) -> None:
        self._cohort: str | None = None

    def answered(self, result: RedeemResult) -> SignInFailed | None:
        """`result` as the sign-in dialog shows it (`sign_in_problem`), its
        cohort kept when it signed in."""
        from polyglotic_desktop.connection.sign_in import SignedIn

        if isinstance(result, SignedIn):
            self._cohort = result.cohort
        return sign_in_problem(result)

    def take(self) -> str | None:
        """The cohort the last code signed in with, once: None if no code
        has signed in since the last take."""
        cohort, self._cohort = self._cohort, None
        return cohort


class SignInFlow:
    """One account capability and region state, shared by both entry points."""

    def __init__(self, server: str, credentials: CredentialStore, app: AppInfo) -> None:
        self.server = server
        self.credentials = credentials
        self.app = app
        self.supported: bool | None = None
        self.market = "XX"
        self.first_account: Account | None = None
        # The cohort each code signs in with is applied once its dialog
        # closes, after the first-run window is built (polyglotic-hq 279).
        self.cohort = SignedInCohort()

    @cached_property
    def accounts(self) -> Accounts:
        # A signed-in start keeps the network imports after the first paint.
        from polyglotic_desktop.connection.open_beta import Accounts

        return Accounts(self.server, self.credentials)

    def use_region(
        self, read: Callable[[], Region], result: Region | AccountError | None
    ) -> Callable[[], Region] | None:
        if result is None:
            self.supported = False
            return None
        if isinstance(result, AccountError):
            if self.supported is False:
                self.supported = None
            return read
        self.supported = True
        self.market = result.country
        return lambda: result

    def redeem(self, typed: str, signed_in: bool = False) -> SignInFailed | None:
        # First-run invite codes can arrive before other network imports.
        from polyglotic_desktop.connection.sign_in import redeem

        try:
            return self.cohort.answered(
                redeem(
                    self.server, typed, self.credentials, self.app, signed_in=signed_in
                )
            )
        except ValueError:  # the server's address isn't one the token may go to
            return SignInFailed(SignInProblem.UNREACHABLE)

    def start_email(
        self, email: str, marketing: bool, cross_border: bool, zone: str
    ) -> str:
        return self.accounts.start(
            email, marketing=marketing, cross_border=cross_border, timezone=zone
        )

    def _verify_first_email(self, challenge: str, code: str) -> Account:
        self.first_account = self.accounts.verify(challenge, code)
        return self.first_account

    def dialog(
        self,
        region: Callable[[], Region] | None,
        verify: Callable[[str, str], Account],
        *,
        again: bool,
        parent: QWidget | None = None,
        first_run: bool = False,
        restoring: bool = False,
    ) -> EmailSignIn | SignInDialog:
        if region is None:
            return SignInDialog(self.redeem, parent, again=again, first_run=first_run)
        return EmailSignIn(
            region,
            self.start_email,
            verify,
            None if restoring else self.redeem,
            parent,
            again=again,
            first_run=first_run,
            restoring=restoring,
        )

    def first_dialog(self, app: QApplication) -> EmailSignIn | SignInDialog:
        again = self.credentials.install_id() is not None
        read = self.accounts.region
        result = sign_in_region(read, app, beta_confirmed=self.supported is True)
        return self.dialog(
            self.use_region(read, result),
            self._verify_first_email,
            again=again,
            first_run=True,
        )
