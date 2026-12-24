"""Release information, update setup and caption window notices."""

from __future__ import annotations

import logging
import sys
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from PySide6.QtCore import QObject, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QApplication, QWidget

from polyglotic_desktop.adapters.velopack_updates import (
    AppImage,
    VelopackUpdater,
    cache_folder,
    this_appimage,
)
from polyglotic_desktop.connection.app import (
    FIRST_CHANNEL,
    LINUX_FIRST_CHANNEL,
    MAC_FIRST_CHANNEL,
    Release,
    this_release,
)
from polyglotic_desktop.core.listening.maintenance import SOON, Maintenance, soon
from polyglotic_desktop.core.listening.maintenance import (
    from_stored as maintenance_from_stored,
)
from polyglotic_desktop.core.listening.maintenance import stored as maintenance_stored
from polyglotic_desktop.core.listening.unreachable import Unreachable
from polyglotic_desktop.core.releases.notes import (
    plain,
    sections,
    seen_at_start,
    version_order,
)
from polyglotic_desktop.main.cli import _BUILD_IDENTITY, SERVER, UPDATES, beside_the_app
from polyglotic_desktop.main.feedback_reports import installed
from polyglotic_desktop.main.host import mac_translocation, macos_update_writable
from polyglotic_desktop.main.hub import Hub
from polyglotic_desktop.main.pack_delivery import PACKS
from polyglotic_desktop.main.qt_listener import QtListener
from polyglotic_desktop.os_words import on_a_mac
from polyglotic_desktop.ports.system import MicPermission, Translocation
from polyglotic_desktop.ui.app import ConnectionState, DesktopApp
from polyglotic_desktop.ui.settings import Settings
from polyglotic_desktop.ui_next.caption_windows import CaptionWindows
from polyglotic_desktop.ui_next.kit import maintenance as maintenance_words
from polyglotic_desktop.ui_next.views.caption_window import Notice

if TYPE_CHECKING:
    from polyglotic_desktop.connection.client import Connection

log = logging.getLogger("polyglotic_desktop.main")


CRASH_NOTE = "crashed.json"  # an error nothing caught, for the next start


def moved_to_applications(
    place: Translocation | None,
    settings: Settings,
    offer: Callable[[Translocation], Path | None] | None = None,
) -> bool:
    """On a Mac run from macOS's temporary copy (App Translocation), where
    Velopack can't update it: "Move Polyglotic to Applications?", asked once
    whatever the answer (decision 0205). True when it moved and opens again
    from there once this copy ends - `main` ends it."""
    if place is None or settings.value.applications_offered or not place.translocated():
        return False
    if offer is None:
        from polyglotic_desktop.ui import move_to_applications

        offer = move_to_applications.offer
    log.info("run from macOS's temporary copy: offering to move to Applications")
    settings.update(applications_offered=True)
    moved = offer(place)
    if moved is None:
        return False
    place.reopen(moved)
    log.info("moved to Applications: opening it there")
    return True


def third_party_notices() -> str | None:
    """THIRD_PARTY_NOTICES.md, beside the packed app's `Polyglotic.exe`
    (tools/package/build.py puts it there); None from source or if it's
    missing."""
    if not installed():
        return None
    try:
        return (beside_the_app() / "THIRD_PARTY_NOTICES.md").read_text(encoding="utf-8")
    except OSError:
        return None


def release_notes() -> str:
    """Read bundled or source release notes, returning an empty string if absent."""
    folder = beside_the_app() if installed() else Path(__file__).parents[3]
    try:
        return (folder / "RELEASE-NOTES.md").read_text(encoding="utf-8")
    except OSError:
        return ""


def show_whats_new(
    hub: Hub, settings: Settings, version: str, fresh: bool, english: bool
) -> None:
    """Show release notes in Help (decision 0306). Preserve the last seen
    version for compatibility with older builds."""
    seen = seen_at_start(settings.value.whats_new_seen, version, fresh)
    if seen != version:
        settings.update(whats_new_seen=version)
    notes = sections(release_notes())
    now = version_order(version)
    hub.help.show_whats_new(
        [
            (each.version, plain(each.markdown))
            for each in notes
            if now is None or (version_order(each.version) or now) <= now
        ],
        in_english=not english,
    )


TASKBAR_ID = "Polyglotic.Desktop"
"""Keep the source AppUserModelID stable to preserve taskbar pins.
Installed copies use the installer's ID (decision 0051)."""


CREDENTIALS_ELSEWHERE = f"{_BUILD_IDENTITY.credential}@{{server}}"
"""Use a separate credential entry per alternate server so development
sign-ins cannot replace the installed app's device token."""


def credentials_entry(server: str, named: str | None) -> str | None:
    """The device token's entry: `named` (`--credentials`) if given; None -
    the app's own - for `SERVER`; else `CREDENTIALS_ELSEWHERE` for this
    server's host and port."""
    if named:
        return named
    if server.rstrip("/") == SERVER:
        return None
    return CREDENTIALS_ELSEWHERE.format(server=urlsplit(server).netloc or server)


RFC8032_TEST_1 = (  # key, signature of the empty message (RFC 8032, 7.1)
    "11qYAYKxCrfVS/7TyWQHOg7hcvPapiMlrwIaaPcHURo=",
    (
        b"5VZDAMNgrHKQhuLMgG6CioSHfx645dl02HPgZSJJAVVfuIIVkKM7rMYeOXAc+bRr0lv18Fl"
        b"bviRlUUFDjnoQCw=="
    ),
)

FEED_KEYS = _BUILD_IDENTITY.feed_keys
"""Ed25519 public keys for signed feeds and packages (decision 0019).
Allow two keys during rotation. Previews and rehearsals use local feeds
without signature verification."""


PACKS_KEYS = _BUILD_IDENTITY.packs_keys
"""The keys the packs' list must be signed with: the update feed's own
(`FEED_KEYS`) in every flavour, though a preview's feed is unsigned."""


def this_copys_release(system: str = sys.platform) -> Release:
    """Read the packaged release stamp or use the platform's first channel
    with version 0.0.0 when running from source."""
    first = FIRST_CHANNEL
    if system == "darwin":
        first = MAC_FIRST_CHANNEL
    elif system.startswith("linux"):
        first = LINUX_FIRST_CHANNEL
    return this_release(first=first)


def updater(feed: str) -> VelopackUpdater:
    """Verify built-in updates when feed keys are configured. Pass the
    platform's pre-download writability check on Linux and macOS."""
    release = this_copys_release()
    signed = feed == UPDATES and bool(FEED_KEYS)
    return VelopackUpdater(
        feed,
        FEED_KEYS if signed else (),
        release.channel,
        release.version,
        verified_feed_folder(),
        open_url=_open_url,
        appimage=this_appimage(),
        can_write=macos_update_writable() if on_a_mac() else None,
    )


def recover_not_writable(
    *,
    desktop: DesktopApp | None = None,
    parent: QWidget | None = None,
    appimage: AppImage | None = None,
    place: Translocation | None = None,
    tell: Callable[[QWidget | None], None] | None = None,
    open_folder: Callable[[Path], None] | None = None,
) -> bool:
    """Recover from a non-writable app location.

    On non-macOS systems, open the app folder so the learner can move the
    AppImage. On macOS, move a translocated bundle into Applications, reopen
    it there, and quit cleanly; if not translocated or the move fails, show
    manual move instructions and open the bundle's parent folder in Finder.
    Returns True when a move-and-reopen quit was initiated.
    """
    show_folder = open_folder or (
        lambda folder: QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder)))
    )
    if not on_a_mac():
        here = appimage if appimage is not None else this_appimage()
        folder = (
            here.file.parent
            if here is not None
            else Path(sys.executable).resolve().parent
        )
        show_folder(folder)
        return False

    mac_place = place if place is not None else mac_translocation()
    bundle = getattr(mac_place, "bundle", None)
    folder = (
        bundle.parent
        if isinstance(bundle, Path)
        else Path(sys.executable).resolve().parent
    )
    if mac_place is not None and mac_place.translocated():
        try:
            moved = mac_place.move()
        except OSError as problem:
            log.warning("couldn't move the app to Applications: %s", problem)
        else:

            def reopen_and_quit() -> None:
                mac_place.reopen(moved)
                log.info("moved to Applications: opening it there")

            if desktop is not None:
                desktop.request_quit(reopen_and_quit)
            else:
                reopen_and_quit()
            return True

    if tell is None:
        from polyglotic_desktop.ui import move_to_applications

        tell = move_to_applications.tell
    tell(parent)
    show_folder(folder)
    return False


def verified_feed_folder(
    executable: str | Path | None = None,
    home: Path | None = None,
    system: str = sys.platform,
    environ: Mapping[str, str] | None = None,
) -> Path:
    """Stage verified updates beside Velopack's `current` folder on Windows
    (decision 0019). Use the user cache on macOS and Linux to preserve the
    Mac bundle signature (decision 0196) and support read-only AppImages."""
    if system.startswith("linux"):
        return (
            cache_folder(environ, home) / _BUILD_IDENTITY.data_folder / "verified-feed"
        )
    path = Path(executable if executable is not None else sys.executable)
    if path.parent.name == "MacOS" and path.parent.parent.name == "Contents":
        return (
            (home or Path.home())
            / "Library"
            / "Caches"
            / _BUILD_IDENTITY.data_folder
            / "verified-feed"
        )
    return path.parent.parent / "verified-feed"


def pack_storage(
    packs_from: str, packs_keys: Sequence[str], packed: bool
) -> tuple[str, tuple[str, ...]]:
    """Where the dictionary packs come from, and the keys their list may be
    signed with (decision 0122): `PACKS` and `PACKS_KEYS` - and from source,
    a developer's stand-in (`--packs-from`) and keys (`--packs-key`) too. An
    installed copy (`packed`) ignores both switches and says so: a shortcut
    can't send it to another host or make it trust another key."""
    if packed:
        if packs_from != PACKS or packs_keys:
            log.warning("--packs-from and --packs-key are ignored in an installed copy")
        return PACKS, PACKS_KEYS
    return packs_from, (*PACKS_KEYS, *packs_keys)


def _open_url(request: Any, timeout: float, *, same_host: bool = False) -> Any:
    """Defer importing the TLS adapter until after startup (decision 0104)."""
    from polyglotic_desktop.connection import tls

    return tls.urlopen(request, timeout, same_host=same_host)


# Pack downloads stay on the storage host and refuse redirects off https
# before following them (decision 0122).
_open_pack_url = partial(_open_url, same_host=True)


WINDOW_NOTICES = {
    ConnectionState.WAITING: Notice.RECONNECTING,
    ConnectionState.SERVER_BUSY: Notice.SERVER_BUSY,
    ConnectionState.SIGN_IN_NEEDED: Notice.NOT_SIGNED_IN,
    ConnectionState.UPDATE_NEEDED: Notice.UPDATE_NEEDED,
    ConnectionState.PLUS_ENDED: Notice.PLUS_ENDED,
    ConnectionState.ALLOWANCE_EXHAUSTED: Notice.ALLOWANCE_EXHAUSTED,
    ConnectionState.CROSS_BORDER_CONSENT_REQUIRED: Notice.CROSS_BORDER_CONSENT_REQUIRED,
    ConnectionState.STOPPED: Notice.STOPPED,
}
"""The session's states a caption window says on its notice line."""

UNREACHABLE_NOTICES = {
    Unreachable.OFFLINE: Notice.OFFLINE,
    Unreachable.NO_ANSWER: Notice.CANT_REACH,
    # Only show a restart notice when the server confirms it.
    Unreachable.DOWN: Notice.CANT_REACH,
    Unreachable.RESTARTING: Notice.SERVER_RESTARTING,
    Unreachable.SERVER_ERROR: Notice.SERVER_PROBLEM,
    Unreachable.BLOCKED: Notice.BLOCKED,
    Unreachable.NOT_SECURE: Notice.NOT_SECURE,
    Unreachable.CLOCK: Notice.CLOCK,
    Unreachable.OUT_OF_DATE: Notice.NOT_SECURE,
    Unreachable.TOO_MANY_SESSIONS: Notice.TOO_MANY_SESSIONS,
    Unreachable.TOO_MANY_TRIES: Notice.TOO_MANY_TRIES,
    Unreachable.MAINTENANCE: Notice.MAINTENANCE,
}
"""Show the specific connection failure while waiting to retry."""


def window_notice(
    state: ConnectionState, unreachable: Unreachable | None
) -> Notice | None:
    """What a caption window (or a transcript) says of the session's state."""
    if state is ConnectionState.WAITING and unreachable is not None:
        return UNREACHABLE_NOTICES[unreachable]
    return WINDOW_NOTICES.get(state)


class MaintenanceSoon(QObject):
    """Warn once before maintenance in case Home is hidden behind another app."""

    def __init__(
        self,
        show: Callable[[str], None],
        wall_clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        super().__init__()
        self._show = show
        self._wall_clock = wall_clock
        self._window: Maintenance | None = None
        self._said: set[datetime] = set()  # the starts said
        self._timer = QTimer(self, singleShot=True)
        self._timer.timeout.connect(self.say)

    def follow(self, window: Maintenance | None) -> None:
        """The window held now: its line is due at its start less `SOON`."""
        self._window = window
        self._timer.stop()
        if window is None or window.starts_at in self._said:
            return
        now = self._wall_clock()
        due = (window.starts_at - SOON - window.server_now(now)).total_seconds()
        if due <= 0:
            self.say()
        elif due < SOON_TIMER_MAX_SEC:  # a later `welcome` sets one further off
            self._timer.start(int(due * 1000))

    def say(self) -> None:
        window = self._window
        if window is None or window.starts_at in self._said:
            return
        if soon(window, self._wall_clock()):
            self._said.add(window.starts_at)
            self._show(maintenance_words.soon_line(window))


SOON_TIMER_MAX_SEC = 2 * 24 * 3600
"""The line's timer is set at most this far ahead (a Qt timer's limit is
about 24 days)."""


def wire_maintenance(
    connection: Connection,
    listener: QtListener,
    desktop: DesktopApp,
    hub: Hub,
    windows: CaptionWindows,
) -> MaintenanceSoon:
    """Restore unexpired maintenance windows and propagate changes to sessions,
    Home and caption windows."""
    held = maintenance_from_stored(
        desktop.settings.value.maintenance, datetime.now(UTC)
    )
    connection.maintenance = held
    soon_line = MaintenanceSoon(windows.show_notice)
    soon_line.setParent(desktop)

    def seen(window: Maintenance | None) -> None:
        desktop.settings.update(maintenance=maintenance_stored(window))
        hub.set_maintenance(window)
        soon_line.follow(window)

    listener.maintenance_seen.connect(seen)
    hub.set_maintenance(held)
    soon_line.follow(held)
    return soon_line


class MicAsked(QObject):
    """Wait for OS permission before enabling microphone capture. On refusal,
    clear the switch in every window and explain why on Home and in captions."""

    answered = Signal(bool)
    """The OS's answer, from any thread - handled on the interface's."""

    def __init__(
        self,
        windows: CaptionWindows,
        desktop: DesktopApp,
        permission: MicPermission | None,
    ) -> None:
        super().__init__(windows)
        self.windows, self.desktop, self.permission = windows, desktop, permission
        self.asking = False
        self.answered.connect(self._answered)

    def wanted(self, on: bool) -> None:
        """A caption window shows my speech now (`on`), or none does."""
        allowed = (
            True if not on or self.permission is None else self.permission.allowed()
        )
        if allowed:
            self.desktop.caption_mic.setChecked(on)
        elif allowed is False:
            self._refused()
        elif not self.asking:
            self.asking = True
            assert self.permission is not None
            self.permission.ask(self.answered.emit)

    def _answered(self, yes: bool) -> None:
        self.asking = False
        if yes:
            self.desktop.caption_mic.setChecked(self.windows.show_mic_anywhere)
        elif self.windows.show_mic_anywhere:
            self._refused()

    def _refused(self) -> None:
        self.windows.set_show_mic_everywhere(False)
        self.desktop.caption_mic.setChecked(False)
        self.desktop.home_notice.emit(mic_refused_text())
        self.desktop.caption_notice.emit(mic_refused_text())


def _tr_app(text: str) -> str:
    """Translate a notice in the desktop application's context."""
    return QApplication.translate("DesktopApp", text)


def mic_refused_text() -> str:
    """Explain how to grant microphone access."""
    return _tr_app(
        "Your Mac didn't allow Polyglotic to use the microphone, so your own"
        " speech isn't captioned. To caption it, allow Polyglotic in System"
        " Settings > Privacy & Security > Microphone, then turn on Show my"
        " speech here."
    )


def follow_unlock_spot(windows: CaptionWindows, desktop: DesktopApp) -> None:
    """Keep the unlock corner interactive where required by the OS and enabled."""

    def follow() -> None:
        on = desktop.settings.value.unlock_spot
        if on != windows.unlock_spot:
            windows.set_unlock_spot(on)

    follow()
    desktop.settings.changed.connect(follow)


def tell_how_to_unlock(windows: CaptionWindows, desktop: DesktopApp) -> None:
    """Explain unlocking once because some desktops lack a tray or global hotkeys."""
    windows.tell_how_to_unlock = not desktop.settings.value.unlock_told
    windows.unlock_told.connect(lambda: desktop.settings.update(unlock_told=True))
