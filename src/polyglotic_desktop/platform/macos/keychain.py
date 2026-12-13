"""The device token in the macOS Keychain (`CredentialStore`): Windows'
Credential Manager's counterpart (`adapters/windows_credentials.py`).

One generic password, service `Polyglotic/device` by default, in the
user's login keychain: its account is the install id, its password the
device token. macOS encrypts it for that user; it's visible in Keychain
Access under "Polyglotic/device". Called through Security.framework's
`SecItem` calls by ctypes (`cf.py`) - **never the `security` command**,
which would put the token in the process list for any process to read
(polyglotic-hq 408).

As on Windows, **signing out keeps the item with an empty password**
(polyglotic-hq 288, decision 0080): the install id stays, so the same
invite code signs this Mac in again. Deleting the item in Keychain
Access, or the macOS user, clears it; then the Mac is a new install to
the server.

The Keychain's own access list trusts the app that made the item. A
build signed differently - each ad-hoc-signed build, until the app has a
stable signature - may make macOS ask the learner to allow it the first
time it reads the item (polyglotic-hq 409's report: to check on a Mac).

The token never appears in an error or a log.
"""

import ctypes
import logging
import threading
from typing import Protocol

from polyglotic_desktop.core.releases.identity import current
from polyglotic_desktop.platform.macos import cf
from polyglotic_desktop.ports.credentials import DeviceCredentials

log = logging.getLogger(__name__)

SERVICE = current().credential

_NOT_FOUND = -25300  # errSecItemNotFound
_USER_CANCELED = -128  # errSecUserCanceled
_AUTH_FAILED = -25293  # errSecAuthFailed
_INTERACTION_NOT_ALLOWED = -25308  # errSecInteractionNotAllowed
REFUSED_STATUSES = frozenset({_USER_CANCELED, _AUTH_FAILED, _INTERACTION_NOT_ALLOWED})


class Keychain(Protocol):
    """A generic password per service: the Keychain itself
    (`SecurityKeychain`), or a test's fake."""

    def read(self, service: str) -> tuple[str, bytes] | None:
        """The item's account and password; None if there's no item."""
        ...

    def write(self, service: str, account: str, secret: bytes) -> None:
        """Makes the item, or changes the one there. A change to no bytes
        may leave the old password: macOS' login keychain does (`forget`)."""
        ...

    def delete(self, service: str) -> None:
        """Removes the item, if there is one."""
        ...


class KeychainStore:
    """`CredentialStore` in the Keychain, under `service`.

    Caches the item in memory after the first successful read so repeated
    `load()` and `install_id()` calls do not prompt the Keychain again
    (polyglotic-hq 2840). `save()`, `forget()` and `delete()` update that
    in-memory copy; the secret stays in memory only and is never logged.
    """

    def __init__(
        self, service: str = SERVICE, keychain: Keychain | None = None
    ) -> None:
        self._service = service
        self._keychain = keychain if keychain is not None else SecurityKeychain()
        self._lock = threading.Lock()
        self._write_lock = threading.Lock()
        self._loaded = False
        self._refused = False
        self._reading = 0
        self._generation = 0
        self._cached: tuple[str, bytes] | None = None

    @property
    def loaded(self) -> bool:
        """True once the Keychain item has been read or written in this launch."""
        with self._lock:
            return self._loaded

    @property
    def access_refused(self) -> bool:
        """True when macOS refused, cancelled or disallowed a Keychain read."""
        with self._lock:
            return self._refused

    def allow_retry(self) -> None:
        """Allow the next read to ask the Keychain again after a refusal."""
        with self._lock:
            if self._refused:
                self._refused = False
                self._generation += 1

    def _read(self) -> tuple[str, bytes] | None:
        with self._lock:
            if self._loaded or self._refused:
                return self._cached
            generation = self._generation
            self._reading += 1
        try:
            try:
                found = self._keychain.read(self._service)
            except OSError as error:
                if error.errno not in REFUSED_STATUSES:
                    raise
                log.info(
                    "Keychain read refused (status %s); treating device as signed out until sign-in",
                    error.errno,
                )
                with self._lock:
                    if self._generation != generation:
                        return self._cached
                    self._refused = True
                    self._cached = None
                    return None
            with self._lock:
                if self._generation != generation:
                    return self._cached
                self._cached = found
                self._loaded = True
                self._refused = False
                return self._cached
        finally:
            with self._lock:
                self._reading -= 1

    def load(self) -> DeviceCredentials | None:
        found = self._read()
        if found is None:
            return None
        install_id, secret = found
        if not install_id or not secret:
            return None
        return DeviceCredentials(install_id, secret.decode("utf-8"))

    def install_id(self) -> str | None:
        found = self._read()
        if found is None:
            return None
        return found[0] or None

    def save(self, credentials: DeviceCredentials) -> None:
        secret = credentials.device_token.encode("utf-8")
        with self._write_lock:
            self._keychain.write(self._service, credentials.install_id, secret)
            with self._lock:
                self._generation += 1
                self._cached = (credentials.install_id, secret)
                self._loaded = True
                self._refused = False

    def forget(self) -> None:
        """The token goes; the item stays with the install id and an empty
        password. Made again, not changed: macOS' login keychain takes an
        update to an empty password as no change to it, and the token
        stayed (polyglotic-hq 419's run 2 on GitHub's Mac, 420)."""
        with self._write_lock:
            with self._lock:
                if self._refused:
                    return
                need_read = not self._loaded and self._reading == 0
                cached = self._cached
            if need_read:
                cached = self._read()
                with self._lock:
                    if self._refused:
                        return
            install_id = cached[0] or None if cached is not None else None
            self._keychain.delete(self._service)
            if install_id is not None:  # else nothing kept, or nothing worth keeping
                self._keychain.write(self._service, install_id, b"")
                updated: tuple[str, bytes] | None = (install_id, b"")
            else:
                updated = None
            with self._lock:
                self._generation += 1
                self._cached = updated
                self._loaded = True
                self._refused = False

    def delete(self) -> None:
        """The whole item, install id and all: for tests and trials under a
        service of their own, which leave nothing behind. The app never
        calls it."""
        with self._write_lock:
            self._keychain.delete(self._service)
            with self._lock:
                self._generation += 1
                self._cached = None
                self._loaded = True
                self._refused = False


class SecurityKeychain:
    """`Keychain` through Security.framework's `SecItem` calls."""

    def read(self, service: str) -> tuple[str, bytes] | None:
        libs = cf.libraries()
        true = libs.constant("kCFBooleanTrue", "cf")
        query = self._query(
            service,
            {
                libs.constant("kSecMatchLimit"): libs.constant("kSecMatchLimitOne"),
                libs.constant("kSecReturnAttributes"): true,
                libs.constant("kSecReturnData"): true,
            },
        )
        found = ctypes.c_void_p()
        with cf.owned(query):
            status = libs.security.SecItemCopyMatching(query, ctypes.byref(found))
        if status == _NOT_FOUND:
            return None
        if status != 0:
            raise _failed("reading the device token", status)
        with cf.owned(found.value):
            item = int(found.value or 0)
            account = cf.text(cf.value(item, libs.constant("kSecAttrAccount")))
            secret = cf.data(cf.value(item, libs.constant("kSecValueData")))
        return account or "", secret or b""

    def write(self, service: str, account: str, secret: bytes) -> None:
        libs = cf.libraries()
        account_ref, secret_ref = cf.create_string(account), cf.create_data(secret)
        with cf.owned(account_ref, secret_ref):
            changes = cf.create_dictionary(
                {
                    libs.constant("kSecAttrAccount"): account_ref,
                    libs.constant("kSecValueData"): secret_ref,
                }
            )
            query = self._query(service)
            with cf.owned(changes, query):
                status = libs.security.SecItemUpdate(query, changes)
            if status == _NOT_FOUND:
                label = cf.create_string("Polyglotic's device token for its server")
                with cf.owned(label):
                    item = self._query(
                        service,
                        {
                            libs.constant("kSecAttrAccount"): account_ref,
                            libs.constant("kSecValueData"): secret_ref,
                            libs.constant("kSecAttrDescription"): label,
                        },
                    )
                    with cf.owned(item):
                        status = libs.security.SecItemAdd(item, None)
        if status != 0:
            raise _failed("saving the device token", status)

    def delete(self, service: str) -> None:
        query = self._query(service)
        with cf.owned(query):
            status = cf.libraries().security.SecItemDelete(query)
        if status not in (0, _NOT_FOUND):
            raise _failed("deleting the device token", status)

    @staticmethod
    def _query(service: str, more: dict[int, int] | None = None) -> int:
        """A dictionary naming the generic password for `service`, with
        `more` in it (the caller owns the result)."""
        libs = cf.libraries()
        name = cf.create_string(service)
        with cf.owned(name):
            return cf.create_dictionary(
                {
                    libs.constant("kSecClass"): libs.constant(
                        "kSecClassGenericPassword"
                    ),
                    libs.constant("kSecAttrService"): name,
                    **(more or {}),
                }
            )


def _failed(call: str, status: int) -> OSError:
    """The Keychain's own words for `status` - never the token."""
    message = cf.libraries().security.SecCopyErrorMessageString(status, None)
    with cf.owned(message):
        why = cf.text(message) or "unknown"
    return OSError(status, f"Keychain: {call} failed ({why}, {status})")
