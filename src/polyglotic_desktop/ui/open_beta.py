"""Email sign-in and the worker used by the open-beta account screens."""

import itertools
import logging
import sys
import threading
from collections.abc import Callable
from contextlib import suppress
from datetime import UTC, datetime, timedelta, tzinfo
from functools import partial
from http import HTTPStatus
from typing import cast

import shiboken6
from PySide6.QtCore import (
    QDateTime,
    QEventLoop,
    QLocale,
    QObject,
    Qt,
    QTimer,
    QTimeZone,
    Signal,
    Slot,
)
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QDialogButtonBox,
    QLabel,
    QLineEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from polyglotic_desktop.core.shared.open_beta import CHANGE_CONFIRMATION_HOLD, Account
from polyglotic_desktop.core.shared.papers import (
    CONTACT_EMAIL,
    MAINLAND_PRIVACY_NOTICE,
    MINIMUM_AGE,
    minimum_age,
)
from polyglotic_desktop.dialog_widgets import (
    TextDialog,
    add_back,
    add_step,
    page_button,
)
from polyglotic_desktop.ports.credentials import (
    CredentialStore,
    DeviceCredentials,
    InteractiveCredentialStore,
)
from polyglotic_desktop.ports.open_beta import AccountError, Region
from polyglotic_desktop.ui.sign_in import AccountWork as AccountWork  # noqa: PLC0414
from polyglotic_desktop.ui.sign_in import Redeem, SignInDialog

SIGN_IN_WIDTH = 460  # logical px; room for consent text at default text size
EMAIL_LENGTH = 254  # SMTP mailbox limit, in bytes at the server
RETRY_AFTER_LIMIT = 2_147_483_647
"""The longest `retry_after` the account errors name a time for, in s:
Qt's signed int (about 68 years). Beyond it a reply says "try again later"
- a proxy's or a future server's absurd value never overflows the date
sums (polyglotic-hq 2061)."""
log = logging.getLogger(__name__)

PIPL_NOTICE = (
    f"境外接收方为澳大利亚的 Polyglotic，联系方式为 {CONTACT_EMAIL}。"
    "我们通过安全网络传输并处理音频和账户数据，以提供实时字幕、翻译和账户服务。"
    "音频仅用于生成字幕和翻译，处理后不保存；账户信息在提供服务所需期间保存。"
    f"您可发送电子邮件至 {CONTACT_EMAIL}，向 Polyglotic 行使查阅、更正、删除等个人信息权利，"
    "或撤回本同意。"
)
PIPL_CONSENT = "我单独同意上述跨境处理。"


def _tr(text: str) -> str:
    return QApplication.translate("OpenBeta", text)


def _trn(text: str, n: int) -> str:
    return QApplication.translate("OpenBeta", text, None, n)


def system_time_zone() -> str:
    return bytes(QTimeZone.systemTimeZoneId().data()).decode("ascii") or "UTC"


def account_error(
    error: AccountError,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    local_zone: tzinfo | None = None,
) -> str:
    if error.code == "malformed_code":
        return _tr("That code isn't valid. Check it and try again.")
    if error.code == "code_not_valid":
        return _tr("Check the code in your email or request a new one.")
    if error.code == "email_not_allowed":
        return _tr("Use a permanent email address.")
    if error.code == "email_unavailable":
        if (
            error.retry_after is not None
            and 0 <= error.retry_after <= RETRY_AFTER_LIMIT
        ):
            retry_at = clock() + timedelta(seconds=error.retry_after)
            local_retry_at = retry_at.astimezone(local_zone)
            local_time = QLocale().toString(
                QDateTime(local_retry_at), QLocale.FormatType.ShortFormat
            )
            return _tr(
                "Email sign-in is temporarily unavailable. Try again after {time}, "
                "or use an invite code."
            ).format(time=local_time)
        return _tr(
            "Email sign-in is temporarily unavailable. Try again later, or use an "
            "invite code."
        )
    if error.code == "country_closed":
        return _tr(
            "Email sign-in isn’t available in your region yet. Use an invite code "
            "instead."
        )
    if error.code == "request_timed_out":
        return _tr("The request timed out. Check your connection and try again.")
    if error.code in {"too_many_attempts", "rate_limited"}:
        seconds = error.retry_after
        if seconds is not None and 0 <= seconds <= RETRY_AFTER_LIMIT:
            hours, remainder = divmod(seconds, 3600)
            minutes, seconds = divmod(remainder, 60)
            parts = []
            if hours:
                parts.append(_trn("%n hour(s)", hours))
            if minutes:
                parts.append(_trn("%n minute(s)", minutes))
            if seconds or not parts:
                parts.append(_trn("%n second(s)", seconds))
            return _tr("Too many attempts. Try again in {time}.").format(
                time=QLocale().createSeparatedList(parts)
            )
        return _tr("Too many attempts. Try again later.")
    if error.code in {"token_not_valid", "sign_in_required", "registration_required"}:
        return _tr("Sign in with your email to continue.")
    if error.code == "offer_not_available":
        return _tr("That code isn’t available. Check it and try again.")
    if error.code == "plan_offer_not_available":
        return _tr("This plan is unavailable for your account.")
    if error.code == "offer_already_redeemed":
        return _tr("This account already has an offer from another code.")
    if error.code == "change_preview_required":
        return _tr("The price has changed. Review the change again.")
    if error.code in {"offer_checkout_pending", "change_pending"}:
        return _trn(
            "A payment on this account is still being confirmed. Finish paying in the "
            "open checkout, or try again in about %n minute(s).",
            CHANGE_CONFIRMATION_HOLD.value,
        )
    if error.code == "market_not_available":
        return _tr("Polyglotic isn’t available for purchase in your region.")
    return _tr("Polyglotic couldn’t complete that request. Please try again.")


def _cross_border_fields(layout: QVBoxLayout) -> tuple[QWidget, QCheckBox]:
    notice = QWidget()
    column = QVBoxLayout(notice)
    column.setContentsMargins(0, 0, 0, 0)
    text = QLabel(PIPL_NOTICE)
    text.setWordWrap(True)
    column.addWidget(text)
    column.addWidget(
        page_button(
            "简体中文隐私声明", MAINLAND_PRIVACY_NOTICE, "mainland.privacy_notice"
        ),
        alignment=Qt.AlignmentFlag.AlignLeft,
    )
    layout.addWidget(notice)
    consent = QCheckBox(PIPL_CONSENT)
    consent.setObjectName("pipl_cross_border")
    layout.addWidget(consent)
    return notice, consent


def request_sign_in_region(
    read: Callable[[], Region],
    work: AccountWork,
    receive: Callable[[Region | AccountError | None], None],
    *,
    beta_confirmed: bool = False,
) -> None:
    """Read the sign-in region on a worker. None means invite-code sign-in."""

    def received(result: Region | AccountError) -> None:
        if isinstance(result, AccountError):
            if result.status == HTTPStatus.NOT_FOUND and not beta_confirmed:
                log.info(
                    "email sign-in region probe returned HTTP 404, using invite-code sign-in"
                )
                receive(None)
                return
            if result.status is not None:
                reason = f"HTTP {result.status}"
            elif result.code == "request_timed_out":
                reason = "request_timed_out"
            else:
                reason = result.diagnostic or "unavailable"
            log.warning(
                "email sign-in region probe failed, keeping email sign-in (%s)", reason
            )
        receive(result)

    work.run(read, received)


def sign_in_region(
    read: Callable[[], Region], parent: QObject, *, beta_confirmed: bool = False
) -> Region | AccountError | None:
    """Choose the first-run sign-in screen before the main window exists."""
    loop = QEventLoop()
    work = AccountWork(parent)
    result: Region | AccountError | None = AccountError("unavailable")

    def received(answer: Region | AccountError | None) -> None:
        nonlocal result
        result = answer
        loop.quit()

    request_sign_in_region(read, work, received, beta_confirmed=beta_confirmed)
    loop.exec(QEventLoop.ProcessEventsFlag.ExcludeUserInputEvents)
    work.deleteLater()
    return result


class EmailSignIn(TextDialog):
    """A single dialog for email registration, sign-in and purchase restore."""

    def __init__(
        self,
        region: Callable[[], Region],
        start: Callable[[str, bool, bool, str], str],
        verify: Callable[[str, str], Account],
        redeem: Redeem | None,
        parent: QWidget | None = None,
        *,
        restoring: bool = False,
        again: bool = False,
        first_run: bool = False,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        local_zone: tzinfo | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("EmailSignIn")
        self.set_least_width(SIGN_IN_WIDTH)
        self.setWindowTitle(_tr("Restore purchase") if restoring else _tr("Sign in"))
        self._region = region
        self._region_ready = False
        self._needs_consent = False
        self._start = start
        self._verify = verify
        self._redeem = redeem
        self._again = again
        self._clock = clock
        self._local_zone = local_zone
        self.account: Account | None = None
        self._challenge: str | None = None
        self._work = AccountWork(self)

        layout = QVBoxLayout(self)
        self.step = add_step(layout, 3)
        self.step.setVisible(first_run)
        title = QLabel(self.windowTitle())
        title.setObjectName("PageTitle")
        layout.addWidget(title)
        self.intro = QLabel(
            _tr("Use the email address you bought Polyglotic with.")
            if restoring
            else _tr("Enter your email to create an account or sign in.")
        )
        self.intro.setWordWrap(True)
        layout.addWidget(self.intro)
        self.email = QLineEdit()
        self.email.setObjectName("email_sign_in.email")
        self.email.setAccessibleName(_tr("Email address"))
        self.email.setPlaceholderText(_tr("Email address"))
        self.email.setMaxLength(EMAIL_LENGTH)
        self.email.returnPressed.connect(self._submit)
        layout.addWidget(self.email)

        self.code = QLineEdit()
        self.code.setObjectName("email_sign_in.code")
        self.code.setAccessibleName(_tr("Six-digit code from your email"))
        self.code.setPlaceholderText(_tr("Six-digit code"))
        self.code.returnPressed.connect(self._submit)
        self.code.hide()
        layout.addWidget(self.code)

        self.marketing = QCheckBox(
            _tr("Send me learning tips and Polyglotic news. Unsubscribe any time.")
        )
        self.marketing.setVisible(not restoring)
        layout.addWidget(self.marketing)
        self.age = QCheckBox()
        self.age.setObjectName("email_sign_in.age")
        self.age.hide()
        self.age.toggled.connect(self._buttons)
        layout.addWidget(self.age)
        self.notice, self.consent = _cross_border_fields(layout)
        self.notice.hide()
        self.consent.hide()
        self.consent.toggled.connect(self._buttons)

        self.invite = QPushButton(_tr("Use an invite code instead"))
        self.invite.setObjectName("email_sign_in.invite")
        self.invite.setProperty("kind", "quiet")
        self.invite.setAutoDefault(False)
        self.invite.setVisible(redeem is not None)
        self.invite.clicked.connect(self._use_invite)
        layout.addWidget(self.invite)
        self.change_email = QPushButton(_tr("Change email or send a new code"))
        self.change_email.setAutoDefault(False)
        self.change_email.setProperty("kind", "quiet")
        self.change_email.clicked.connect(self._reset_code)
        self.change_email.hide()
        layout.addWidget(self.change_email)

        self.message = QLabel()
        self.message.setObjectName("email_sign_in.message")
        self.message.setWordWrap(True)
        layout.addWidget(self.message)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        self.ok = buttons.button(QDialogButtonBox.StandardButton.Ok)
        self.ok.setText(_tr("Send code"))
        self.back = add_back(self, buttons)
        self.cancel = buttons.button(QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self._submit)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self._restoring = restoring
        self._buttons()
        QTimer.singleShot(0, self, self._read_region)

    def reject(self) -> None:
        if not self._work.busy:
            super().reject()

    def _buttons(self) -> None:
        idle = not self._work.busy
        self.ok.setEnabled(
            idle
            and (not self._region_ready or self.age.isChecked())
            and (not self._needs_consent or self.consent.isChecked())
        )
        self.invite.setEnabled(idle)
        self.back.setEnabled(idle)
        self.cancel.setEnabled(idle)
        self.email.setEnabled(idle and self._challenge is None)
        self.code.setEnabled(idle)
        self.change_email.setEnabled(idle)
        self.consent.setEnabled(idle)
        self.marketing.setEnabled(idle)

    def _read_region(self) -> None:
        self._work.run(self._region, self._region_received)
        self._buttons()

    def _region_received(self, result: Region | AccountError) -> None:
        if isinstance(result, AccountError):
            self.message.setText(account_error(result))
        else:
            self._region_ready = True
            age = minimum_age(result.country)
            if age > MINIMUM_AGE:
                self.age.setText(
                    _tr("I confirm that I am at least {age} years old.").format(
                        age=QLocale().toString(age)
                    )
                )
                self.age.show()
            else:
                self.age.setChecked(True)
                self.age.hide()
            self._consent_needed(result.needs_consent)
        self._buttons()

    def _consent_needed(self, needed: bool) -> None:
        self._needs_consent = needed
        self.marketing.setVisible(not needed and not self._restoring)
        if needed:
            self.marketing.setChecked(False)
        self.notice.setVisible(needed)
        self.consent.setVisible(needed)

    def _submit(self) -> None:
        # Return in either field follows the same checks as the submit button.
        if not self.ok.isEnabled():
            return
        self.message.clear()
        if self._challenge is not None:
            code = self.code.text().strip()
            self._work.run(partial(self._verify, self._challenge, code), self._verified)
        elif not self._region_ready:
            self._read_region()
            return
        else:
            email = self.email.text().strip()
            if "@" not in email:
                self.message.setText(_tr("Enter your email address."))
                return
            self._work.run(
                partial(
                    self._start,
                    email,
                    self.marketing.isChecked(),
                    self.consent.isChecked(),
                    system_time_zone(),
                ),
                self._code_sent,
            )
        self._buttons()

    def _code_sent(self, result: str | AccountError) -> None:
        if isinstance(result, AccountError):
            if result.code in {
                "pipl_cross_border_required",
                "cross_border_consent_required",
            }:
                self._consent_needed(True)
            else:
                self.message.setText(
                    account_error(result, self._clock, self._local_zone)
                )
        else:
            self._challenge = result
            self.code.show()
            self.change_email.show()
            self.invite.hide()
            self.ok.setText(_tr("Verify email"))
            self.message.setText(_tr("Enter the six-digit code from your email."))
        self._buttons()
        if self._challenge is not None:
            self.code.setFocus()

    def _reset_code(self) -> None:
        self._challenge = None
        self.code.clear()
        self.code.hide()
        self.change_email.hide()
        self.invite.setVisible(self._redeem is not None)
        self.ok.setText(_tr("Send code"))
        self.message.clear()
        self._buttons()
        self.email.setFocus()

    def _verified(self, result: Account | AccountError) -> None:
        self._buttons()
        if isinstance(result, AccountError):
            if result.code == "cross_border_consent_required":
                self._reset_code()
                self._consent_needed(True)
                self._buttons()
                return
            self.message.setText(account_error(result))
            self.code.selectAll()
            self.code.setFocus()
        else:
            self.account = result
            self.code.clear()
            self.accept()

    def _use_invite(self) -> None:
        if self._redeem is None:
            return
        dialog = SignInDialog(self._redeem, self, again=self._again)
        if dialog.exec():
            self.accept()
        dialog.deleteLater()


class CrossBorderConsent(TextDialog):
    """Review the same mainland notice when the server needs consent again."""

    def __init__(
        self,
        allow: Callable[[], Account],
        parent: QWidget,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("跨境处理同意")
        self.set_least_width(SIGN_IN_WIDTH)
        self.account: Account | None = None
        self._work = AccountWork(self)
        layout = QVBoxLayout(self)
        _, self.consent = _cross_border_fields(layout)
        self.message = QLabel()
        self.message.setWordWrap(True)
        layout.addWidget(self.message)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        self.ok = buttons.button(QDialogButtonBox.StandardButton.Ok)
        self.ok.setText("继续")
        self.ok.setEnabled(False)
        self.consent.toggled.connect(self.ok.setEnabled)
        buttons.rejected.connect(self.reject)
        self._allow = allow
        buttons.accepted.connect(self._submit)
        layout.addWidget(buttons)

    def reject(self) -> None:
        if not self._work.busy:
            super().reject()

    def _submit(self) -> None:
        if self._work.busy or not self.consent.isChecked():
            return
        self.ok.setEnabled(False)
        self.consent.setEnabled(False)
        self._work.run(self._allow, self._received)

    def _received(self, result: Account | AccountError) -> None:
        if isinstance(result, AccountError):
            self.message.setText(account_error(result))
            self.ok.setEnabled(True)
            self.consent.setEnabled(True)
        else:
            self.account = result
            self.accept()


def keychain_refused_notice() -> str:
    """Shown once on Home when macOS refuses to read the saved sign-in
    from the Keychain (polyglotic-hq 2840)."""
    #: In-app notice shown once when macOS refuses keychain access.
    #: "Sign in" is the app's button; "Always Allow" is macOS's keychain dialog button.
    return _tr(
        "Polyglotic couldn't read your sign-in from the Mac keychain."
        " Select Sign in and choose Always Allow when macOS asks."
    )


class _CredentialRelay(QObject):
    """Carries Keychain read results to the Qt interface thread: one
    module-level object for the app's whole life, matching `AccountRelay`
    (polyglotic-hq 999, 2840, 2843)."""

    finished = Signal(int, object, object)

    def __init__(self) -> None:
        super().__init__()  # no parent: kept by `_credential_relay`, never deleted
        self._lock = threading.Lock()
        self._tokens = itertools.count(1)
        self._callbacks: dict[
            int, Callable[[DeviceCredentials | None, BaseException | None], None]
        ] = {}
        self.finished.connect(self._deliver, Qt.ConnectionType.QueuedConnection)

    def register(
        self,
        callback: Callable[[DeviceCredentials | None, BaseException | None], None],
    ) -> int:
        with self._lock:
            token = next(self._tokens)
            self._callbacks[token] = callback
            return token

    def cancel(self, token: int) -> None:
        """Drop a pending callback and its strong references on shutdown."""
        with self._lock:
            self._callbacks.pop(token, None)

    def send(
        self, token: int, device: DeviceCredentials | None, error: BaseException | None
    ) -> None:
        with self._lock:
            if token not in self._callbacks:
                return
        if QApplication.instance() is None or not shiboken6.isValid(self):
            return
        with suppress(RuntimeError):  # the app ended while it ran
            self.finished.emit(token, device, error)

    @Slot(int, object, object)
    def _deliver(self, token: int, device: object, error: object) -> None:
        with self._lock:
            callback = self._callbacks.pop(token, None)
        if callback is None:
            return
        callback(
            cast(DeviceCredentials | None, device),
            cast(BaseException | None, error),
        )


_credentials_relay: _CredentialRelay | None = None


def _credential_relay() -> _CredentialRelay:
    """The app's one `_CredentialRelay`, created on the interface thread so
    queued results are delivered there."""
    global _credentials_relay
    if _credentials_relay is None or not shiboken6.isValid(_credentials_relay):
        _credentials_relay = _CredentialRelay()
    return _credentials_relay


class CredentialAccess:
    """Wraps a `CredentialStore` to keep blocking Keychain reads off the
    interface thread, show the Always Allow notice once after a refusal,
    and retry only on explicit Sign in (polyglotic-hq 2840)."""

    def __init__(self, store: CredentialStore) -> None:
        self._store = store
        self._interactive = (
            store if isinstance(store, InteractiveCredentialStore) else None
        )
        self._lock = threading.Lock()
        self._loading = False
        self._closed = False
        self._ready = (
            self._interactive is None
            or self._interactive.loaded
            or self._interactive.access_refused
        )
        self._pending_tokens: set[int] = set()
        self._relay: _CredentialRelay | None = None
        self._notice: Callable[[str], None] | None = None
        self._notified = False

    def attach_notice(self, emit: Callable[[str], None]) -> None:
        """Wire the Home banner notice emitter; emit now if already refused."""
        with self._lock:
            if self._closed:
                return
            self._notice = emit
        self._maybe_notify()

    def close(self) -> None:
        """Cancel pending background delivery and drop references on quit."""
        with self._lock:
            self._closed = True
            self._loading = False
            tokens = list(self._pending_tokens)
            self._pending_tokens.clear()
            relay_obj = self._relay
            self._relay = None
            self._notice = None
        if relay_obj is not None:
            for token in tokens:
                relay_obj.cancel(token)

    @property
    def access_refused(self) -> bool:
        with self._lock:
            if self._loading:
                return False
        return self._interactive is not None and self._interactive.access_refused

    @property
    def loading(self) -> bool:
        with self._lock:
            return self._loading

    @property
    def needs_async_load(self) -> bool:
        with self._lock:
            return self._interactive is not None and not self._ready

    def _maybe_notify(self) -> None:
        if not self.access_refused:
            return
        with self._lock:
            if self._closed or self._notified or self._notice is None:
                return
            self._notified = True
            emit = self._notice
        emit(keychain_refused_notice())

    def first_run_sign_in_needed(self) -> bool:
        """Check credentials before opening the window.

        An unread interactive store defers sign-in until its background
        read completes (polyglotic-hq 2840, 2843).
        """
        return (
            not self.needs_async_load
            and self.load() is None
            and not self.access_refused
        )

    def load(self) -> DeviceCredentials | None:
        if self._interactive is None:
            return self._store.load()
        with self._lock:
            if self._loading or not self._ready:
                return None
            return self._interactive.load()

    def install_id(self) -> str | None:
        if self._interactive is None:
            return self._store.install_id()
        with self._lock:
            if self._loading or not self._ready:
                return None
            return self._interactive.install_id()

    def save(self, credentials: DeviceCredentials) -> None:
        self._store.save(credentials)
        with self._lock:
            self._ready = True

    def forget(self) -> None:
        self._store.forget()
        if self._interactive is None or self._interactive.loaded:
            with self._lock:
                self._ready = True
        self._maybe_notify()

    def _spawn_background_load(
        self, on_done: Callable[[DeviceCredentials | None], None]
    ) -> None:
        """Start the worker thread; caller must already hold `self._loading = True`."""
        relay_obj = _credential_relay()
        token_box: list[int] = []

        def delivered(
            device: DeviceCredentials | None, error: BaseException | None
        ) -> None:
            with self._lock:
                if token_box:
                    self._pending_tokens.discard(token_box[0])
                if self._closed:
                    return
                self._loading = False
                if error is None:
                    self._ready = True
            self._maybe_notify()
            if error is not None:
                sys.excepthook(type(error), error, error.__traceback__)
                on_done(None)
                return
            on_done(device)

        token = relay_obj.register(delivered)
        token_box.append(token)
        with self._lock:
            if self._closed:
                self._loading = False
                cancel = True
            else:
                self._relay = relay_obj
                self._pending_tokens.add(token)
                cancel = False
        if cancel:
            relay_obj.cancel(token)
            return

        store = self._store

        def work() -> None:
            device: DeviceCredentials | None = None
            error: BaseException | None = None
            try:
                device = store.load()
            except BaseException as exc:  # noqa: BLE001
                error = exc
            relay_obj.send(token, device, error)

        threading.Thread(target=work, name="keychain-read", daemon=True).start()

    def start_load(self, on_done: Callable[[DeviceCredentials | None], None]) -> bool:
        """Run the initial interactive Keychain read off the interface thread.

        Returns True when a background read was started (or is already running);
        False for non-interactive, closed, or already-loaded stores.
        """
        with self._lock:
            if self._closed:
                return False
            if self._loading:
                return True
            if self._interactive is None or self._ready:
                return False
            self._loading = True
        self._spawn_background_load(on_done)
        return True

    def retry_for_sign_in(
        self,
        *,
        on_recovered: Callable[[], None],
        on_open_dialog: Callable[[], None],
    ) -> bool:
        """Allow one fresh Keychain read when the learner presses Sign in.

        Returns True when this call handled the Sign in action (recovery,
        async retry, or a repeated refusal); False when Sign in should open
        its normal dialog right away.
        """
        async_mode = QApplication.instance() is not None
        with self._lock:
            if self._closed:
                return False
            if self._loading:
                return True
            if self._interactive is None or (
                self._ready and not self._interactive.access_refused
            ):
                return False
            self._ready = False
            self._loading = True
            interactive = self._interactive

        def finish(device: DeviceCredentials | None) -> None:
            if device is not None:
                on_recovered()
            elif not self.access_refused and not self.needs_async_load:
                on_open_dialog()

        try:
            interactive.allow_retry()
            if async_mode:
                self._spawn_background_load(finish)
                return True
            device = self._store.load()
        except BaseException:
            with self._lock:
                self._loading = False
            raise

        with self._lock:
            self._ready = True
            self._loading = False
        self._maybe_notify()
        finish(device)
        return True
