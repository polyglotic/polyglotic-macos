"""Connection notices shared by caption and transcript windows."""

from collections.abc import Callable

from PySide6.QtWidgets import QApplication

from polyglotic_desktop.ui_next import maintenance as maintenance_words
from polyglotic_desktop.ui_next.os_words import pc_mac_or_linux, pc_or_mac
from polyglotic_desktop.ui_next.views.caption_window import Notice


def _tr(text: str) -> str:
    return QApplication.translate("CaptionWindow", text)


def notice_text(notice: Notice, retry_in: int | None) -> str:
    """The notice line's wording (087 section 5.5) - the same words on
    every caption window, the joined window, a transcript and Home's
    banner. A busy time: the server slows live updates (`pace`), so
    "slowed" where 087 drew "paused", and "busy time" for any hour.
    Stopped says what to do, in Home's words (polyglotic-hq 235); so do
    Not signed in (Home has Sign in) and Update needed (Home says which
    step, as the update goes - polyglotic-hq 237)."""
    if notice is Notice.RECONNECTING and retry_in:
        return _tr("Reconnecting - trying again in {n} s").format(n=retry_in)
    if notice in _COUNTED and retry_in:
        return _COUNTED[notice]().format(n=retry_in)
    if notice is Notice.MAINTENANCE:  # until when, as Home's title (563)
        until = maintenance_words.notice_until()
        if until is not None:
            return until
    return {
        Notice.PAUSED: _tr("Paused"),
        Notice.RECONNECTING: _tr("Reconnecting"),
        Notice.SERVER_BUSY: _tr("Polyglotic is busy - trying again soon"),
        Notice.NOT_SIGNED_IN: _tr("Not signed in - sign in on Home"),
        Notice.UPDATE_NEEDED: _tr("Update needed - captions paused; see Home"),
        Notice.STOPPED: pc_mac_or_linux(
            _tr("Stopped - quit from the tray and start again"),
            _tr("Stopped - quit from the menu bar and start again"),
            # Linux: GNOME has no tray without an extension (571)
            _tr("Stopped - quit Polyglotic and start it again"),
        ),
        Notice.PLUS_ENDED: _tr("Plus has ended - captions stopped; see Home"),
        Notice.ALLOWANCE_EXHAUSTED: _tr("You’ve used your listening allowance"),
        Notice.CROSS_BORDER_CONSENT_REQUIRED: _tr(
            "Consent is needed to start listening"
        ),
        Notice.MINUTES_USED: _tr("Today's free minutes are used - more at midnight"),
        Notice.FAILING: _tr("Some captions failed - still trying"),
        Notice.UNSTABLE: _tr("Connection unstable - captions may come late"),
        Notice.BUSY: _tr("Busy time - live updates slowed; captions continue"),
        Notice.OFFLINE: _tr("Offline - trying to reconnect"),
        Notice.CANT_REACH: _tr("Can't connect to Polyglotic"),
        Notice.SERVER_RESTARTING: _tr("Polyglotic's server is restarting"),
        Notice.SERVER_PROBLEM: _tr("Polyglotic's server reported an error"),
        Notice.BLOCKED: _tr("Connection blocked by this network - see Home"),
        Notice.NOT_SECURE: _tr("Can't connect securely - see Home"),
        Notice.CLOCK: pc_or_mac(
            _tr("Check this PC's date and time - see Home"),
            _tr("Check this Mac's date and time - see Home"),
        ),
        Notice.TOO_MANY_SESSIONS: pc_or_mac(
            _tr("Open on too many of your PCs - see Home"),
            _tr("Open on too many of your computers - see Home"),
        ),
        Notice.TOO_MANY_TRIES: _tr("Too many sign-in tries"),
        Notice.MAINTENANCE: _tr(
            "Planned maintenance - captions come back by themselves"
        ),
    }[notice]


_COUNTED: dict[Notice, Callable[[], str]] = {
    Notice.OFFLINE: lambda: _tr("Offline - trying again in {n} s"),
    Notice.CANT_REACH: lambda: _tr(
        "Can't connect to Polyglotic - trying again in {n} s"
    ),
    Notice.SERVER_RESTARTING: lambda: _tr(
        "Polyglotic's server is restarting - trying again in {n} s"
    ),
    Notice.SERVER_PROBLEM: lambda: _tr(
        "Polyglotic's server reported an error - trying again in {n} s"
    ),
    Notice.TOO_MANY_TRIES: lambda: _tr(
        "Too many sign-in tries - trying again in {n} s"
    ),
}
"""Why the server can't be reached, counting down to the next try
(polyglotic-hq 251)."""
