"""Resolve a profile's retention before an authorized History rollout."""

from enum import Enum, auto

from polyglotic_desktop.app.settings import (
    SETTINGS_VERSION,
    SETTINGS_VERSION_KEY,
    rollback_history_availability,
)
from polyglotic_desktop.core.history.retention import DEFAULT_KEEP_FOR, KeepFor
from polyglotic_desktop.core.releases.identity import HISTORY_NOTICE_REVISION
from polyglotic_desktop.ports.settings import SettingsFileState, SettingsRead

HISTORY_UPGRADE_HOLD = "history_upgrade_hold"
HISTORY_CHOICE_NOTICE = "history_choice_notice"


class HistoryHold(Enum):
    RELEASE_OFF = auto()
    NEEDS_CHOICE = auto()


def is_supported_profile(raw: dict[str, object]) -> bool:
    version = raw.get(SETTINGS_VERSION_KEY, SETTINGS_VERSION)
    return type(version) is int and version == SETTINGS_VERSION


def confirm_history_choice(stored: dict[str, object]) -> dict[str, object]:
    """Record a deliberate Settings choice, including a click on the current value."""
    stored.pop(HISTORY_UPGRADE_HOLD, None)
    stored[HISTORY_CHOICE_NOTICE] = HISTORY_NOTICE_REVISION
    return stored


def history_at_startup(
    notice_revision: str | None,
    settings: SettingsRead,
    *,
    prior_local_data: bool,
) -> KeepFor | HistoryHold:
    """Resolve the raw profile before opening a potentially writable archive.

    The build must explicitly supply its validated notice revision. A retention
    result may be used only after the owning archive is available.
    """
    if notice_revision != HISTORY_NOTICE_REVISION:
        return HistoryHold.RELEASE_OFF
    if settings.state is SettingsFileState.MISSING and not prior_local_data:
        return DEFAULT_KEEP_FOR
    raw = settings.values
    if settings.state is not SettingsFileState.READABLE or raw is None:
        return HistoryHold.NEEDS_CHOICE
    if not is_supported_profile(raw):
        return HistoryHold.NEEDS_CHOICE

    stored_choice = raw.get("history_keep_for", DEFAULT_KEEP_FOR.value)
    if type(stored_choice) is not int:
        return HistoryHold.NEEDS_CHOICE
    try:
        keep_for = KeepFor(stored_choice)
    except ValueError:
        return HistoryHold.NEEDS_CHOICE
    ask_enabled = rollback_history_availability(raw)
    if keep_for is KeepFor.NEVER and ask_enabled is not None:
        keep_for = KeepFor.ASK

    if raw.get(HISTORY_CHOICE_NOTICE) == HISTORY_NOTICE_REVISION:
        if keep_for not in (KeepFor.FOREVER, KeepFor.ASK, KeepFor.NEVER):
            return HistoryHold.NEEDS_CHOICE
        return keep_for
    if raw.get(HISTORY_UPGRADE_HOLD) is True:
        return HistoryHold.NEEDS_CHOICE

    available = (
        ask_enabled
        if ask_enabled is not None and "history_keep_for" in raw
        else raw.get("history_enabled")
    )
    if available is False:
        changed = raw.get("changed")
        if (
            not isinstance(changed, list)
            or not all(isinstance(name, str) for name in changed)
            or "history_enabled" in changed
            or "history_keep_for" not in raw
        ):
            return HistoryHold.NEEDS_CHOICE
    elif available is not True and "history_enabled" in raw:
        return HistoryHold.NEEDS_CHOICE
    return keep_for
