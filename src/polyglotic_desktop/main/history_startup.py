"""History's release decision before startup can save projected settings."""

from pathlib import Path

from polyglotic_desktop.adapters.json_settings import JsonSettingsStore
from polyglotic_desktop.adapters.sqlite_history import history_path
from polyglotic_desktop.app.history_rollout import (
    HISTORY_UPGRADE_HOLD,
    HistoryHold,
    history_at_startup,
    is_supported_profile,
)
from polyglotic_desktop.core.history import KeepFor
from polyglotic_desktop.core.releases.identity import HISTORY_NOTICE_REVISION
from polyglotic_desktop.ports.settings import SettingsFileState, SettingsRead


def _prior_data(data: Path, archive: Path) -> bool:
    """Evidence made by a preceding launch, never today's run note or logs."""
    for path in (
        archive,
        archive.with_name(f"{archive.name}-wal"),
        archive.with_name(f"{archive.name}-shm"),
        data / "session-recordings",
        data / "audio-clips.sqlite",
        data / "outbox.sqlite",
        data / "learning.sqlite",
    ):
        try:
            path.stat()
        except FileNotFoundError:
            continue
        except OSError:
            return True
        else:
            return True
    return any(data.glob("learning-*.sqlite"))


def prepare_history(
    store: JsonSettingsStore,
    first: SettingsRead,
    data: Path,
    archive_path: Path | None,
    notice_revision: str | None,
) -> KeepFor | HistoryHold:
    """Resolve the startup decision and preserve unresolved profiles across relaunch."""
    if notice_revision != HISTORY_NOTICE_REVISION:
        return HistoryHold.RELEASE_OFF

    raw = first.values or {}
    unreadable_copy = any(
        store.path.parent.glob(f"{store.path.stem}.unreadable-*.json")
    )
    missing = first.state is SettingsFileState.MISSING
    if unreadable_copy and not missing:
        first = SettingsRead(first.state, {**raw, HISTORY_UPGRADE_HOLD: True})
    planned = history_at_startup(
        notice_revision,
        first,
        prior_local_data=missing
        and (unreadable_copy or _prior_data(data, archive_path or history_path())),
    )
    if planned is HistoryHold.NEEDS_CHOICE:
        latest = (
            store.load_for_save() if first.state is SettingsFileState.READABLE else None
        )
        existing = raw if latest is None else latest
        if not is_supported_profile(existing) or (
            first.state is SettingsFileState.UNREADABLE and store.set_aside is None
        ):
            store.preserve_file()
        elif existing.get(HISTORY_UPGRADE_HOLD) is not True:
            store.save({**existing, HISTORY_UPGRADE_HOLD: True})
    return planned
