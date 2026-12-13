"""Learner-facing recovery from typed email sign-in failures."""

from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta, timezone
from typing import cast

import pytest
from PySide6.QtCore import QEvent, QLocale, QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication
from tests.fake_server import wait_until

from polyglotic_desktop.core.shared.open_beta import Account
from polyglotic_desktop.ports.open_beta import AccountError, Region
from polyglotic_desktop.ui import open_beta
from polyglotic_desktop.ui.open_beta import EmailSignIn, account_error
from polyglotic_desktop.ui.sign_in import SignInDialog


@pytest.fixture(autouse=True)
def windows_deleted(qapp: QApplication) -> Iterator[None]:
    before = set(qapp.topLevelWidgets())
    yield
    for widget in qapp.topLevelWidgets():
        if widget not in before:
            widget.deleteLater()
    qapp.sendPostedEvents(None, QEvent.Type.DeferredDelete)


def pumping(test: bool) -> bool:
    QTest.qWait(1)
    return test


def shown_dialog(
    start: Callable[[str, bool, bool, str], str],
    *,
    redeem: Callable[[str], None] | None = lambda _: None,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    local_zone: timezone | None = None,
) -> EmailSignIn:
    def verify(_challenge: str, _code: str) -> Account:
        raise AssertionError("verification is not expected")

    dialog = EmailSignIn(
        lambda: Region("AU"),
        start,
        verify,
        redeem,
        clock=clock,
        local_zone=local_zone,
    )
    dialog.show()
    wait_until(lambda: pumping(dialog._region_ready and dialog.ok.isEnabled()))
    dialog.email.setText("learner@example.test")
    return dialog


def test_mail_unavailable_shows_local_retry_and_invite(
    qapp: QApplication, request: pytest.FixtureRequest
) -> None:
    old_locale = QLocale()
    request.addfinalizer(lambda: QLocale.setDefault(old_locale))
    QLocale.setDefault(QLocale("en_AU"))
    replies: list[object] = [AccountError("email_unavailable", 5400), "challenge"]
    attempts: list[str] = []
    redeemed: list[str] = []

    def start(email: str, _marketing: bool, _consent: bool, _zone: str) -> str:
        attempts.append(email)
        reply = replies.pop(0)
        if isinstance(reply, AccountError):
            raise reply
        return cast(str, reply)

    dialog = shown_dialog(
        start,
        redeem=lambda code: redeemed.append(code),
        clock=lambda: datetime(2026, 12, 4, 22, 30, tzinfo=UTC),
        local_zone=timezone(timedelta(hours=10, minutes=30)),
    )
    dialog.ok.click()
    wait_until(lambda: pumping("10:30" in dialog.message.text()))
    assert "5/12/26" in dialog.message.text()
    assert "invite code" in dialog.message.text()
    assert dialog.invite.isVisible() and dialog.invite.isEnabled()
    assert dialog.ok.isEnabled()

    def complete_invite() -> None:
        invite = next(
            widget
            for widget in qapp.topLevelWidgets()
            if isinstance(widget, SignInDialog)
        )
        invite.code.setText("ABCD-EFGH-IJKL-MNOP")
        invite.ok.click()

    QTimer.singleShot(0, complete_invite)
    dialog.invite.click()
    wait_until(lambda: pumping(bool(redeemed)))
    assert redeemed == ["ABCD-EFGH-IJKL-MNOP"]

    retry_dialog = shown_dialog(start, redeem=None)
    retry_dialog.ok.click()
    wait_until(lambda: pumping(retry_dialog.code.isVisible()))
    assert attempts == ["learner@example.test", "learner@example.test"]


def test_untimed_mail_unavailability_gives_no_reset_promise(
    qapp: QApplication,
) -> None:
    message = failure_then_retry("email_unavailable", "temporarily unavailable")
    assert "temporarily unavailable" in message
    assert "tomorrow" not in message and "full for today" not in message


def failure_then_retry(code: str, expected: str) -> str:
    replies: list[object] = [AccountError(code), "challenge"]

    def start(_email: str, _marketing: bool, _consent: bool, _zone: str) -> str:
        reply = replies.pop(0)
        if isinstance(reply, AccountError):
            raise reply
        return cast(str, reply)

    dialog = shown_dialog(start)
    dialog.ok.click()
    wait_until(lambda: pumping(expected in dialog.message.text()))
    message = dialog.message.text()
    assert dialog.ok.isEnabled() and dialog.invite.isEnabled()
    dialog.ok.click()
    wait_until(lambda: pumping(dialog.code.isVisible()))
    assert not replies
    return message


def test_country_closed_has_a_specific_localized_message(qapp: QApplication) -> None:
    failure_then_retry("country_closed", "isn’t available in your region yet")


def test_sign_in_timeout_offers_retry_after_the_worker_finishes(
    qapp: QApplication,
) -> None:
    failure_then_retry(
        "request_timed_out", "timed out. Check your connection and try again"
    )


def test_unrelated_sign_in_failure_keeps_the_generic_message(
    qapp: QApplication,
) -> None:
    failure_then_retry("unrelated", "couldn’t complete that request")


# -- retry_after's bound (polyglotic-hq 2061) -------------------------------------------

AT = datetime(2026, 12, 4, 22, 30, tzinfo=UTC)
ADELAIDE = timezone(timedelta(hours=10, minutes=30))


@pytest.mark.parametrize("retry_after", [2**40, 10**15])
def test_an_absurd_retry_after_on_email_unavailable_keeps_the_dialog_responsive(
    qapp: QApplication, retry_after: int
) -> None:
    # Plant (open_beta.py): the email_unavailable branch without the bound.
    replies: list[object] = [AccountError("email_unavailable", retry_after)]

    def start(_email: str, _marketing: bool, _consent: bool, _zone: str) -> str:
        raise cast(AccountError, replies.pop(0))

    dialog = shown_dialog(start, clock=lambda: AT, local_zone=ADELAIDE)
    dialog.ok.click()
    wait_until(lambda: pumping("Try again later" in dialog.message.text()))
    assert "temporarily unavailable" in dialog.message.text()
    assert dialog.email.isEnabled() and dialog.ok.isEnabled()
    assert dialog.invite.isEnabled()


def test_email_unavailable_retry_after_of_30_still_names_its_time(
    request: pytest.FixtureRequest,
) -> None:
    old_locale = QLocale()
    request.addfinalizer(lambda: QLocale.setDefault(old_locale))
    QLocale.setDefault(QLocale("en_AU"))
    message = account_error(
        AccountError("email_unavailable", 30), clock=lambda: AT, local_zone=ADELAIDE
    )
    assert "Try again after" in message
    assert "9:00" in message and "5/12/26" in message  # 30 s after 09:00 there


def test_both_branches_share_the_named_bound() -> None:
    # Plant (open_beta.py): one branch keeps a bound of its own.
    limit = open_beta.RETRY_AFTER_LIMIT
    for code in ("email_unavailable", "too_many_attempts"):
        within = account_error(
            AccountError(code, limit), clock=lambda: AT, local_zone=UTC
        )
        beyond = account_error(
            AccountError(code, limit + 1), clock=lambda: AT, local_zone=UTC
        )
        assert "later" not in within, (code, within)
        assert "later" in beyond, (code, beyond)
