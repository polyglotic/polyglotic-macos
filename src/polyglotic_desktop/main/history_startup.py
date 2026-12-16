"""History's release decision before startup can save projected settings."""

import contextlib
import logging
import os
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import Literal

from polyglotic_desktop.adapters.json_settings import JsonSettingsStore
from polyglotic_desktop.adapters.sqlite_history import (
    history_path,
    legacy_windows_history_path,
)
from polyglotic_desktop.app.history_rollout import (
    HISTORY_UPGRADE_HOLD,
    HistoryHold,
    history_at_startup,
    is_supported_profile,
)
from polyglotic_desktop.core.history import KeepFor
from polyglotic_desktop.core.releases.identity import HISTORY_NOTICE_REVISION
from polyglotic_desktop.main.host import history_relocation_lock
from polyglotic_desktop.ports.settings import SettingsFileState, SettingsRead

log = logging.getLogger(__name__)

_RELOCATING_MARKER = ".relocating-history"


def _sidecars(path: Path) -> tuple[Path, Path]:
    return (
        path.with_name(f"{path.name}-wal"),
        path.with_name(f"{path.name}-shm"),
    )


def _legacy_archive_for(
    archive: Path,
    *,
    platform: str | None = None,
    environ: Mapping[str, str] | None = None,
) -> Path | None:
    """Return the legacy Windows archive only for the default Windows release path."""
    legacy = legacy_windows_history_path(platform=platform, environ=environ)
    if legacy is None:
        return None
    default = history_path(platform=platform, environ=environ)
    if archive == default or os.path.normcase(str(archive)) == os.path.normcase(
        str(default)
    ):
        return legacy
    return None


def relocate_legacy_windows_history(
    *,
    platform: str | None = None,
    environ: Mapping[str, str] | None = None,
) -> bool:
    """Move a pre-0.2.0 Windows archive out of Velopack's install folder once.

    Relocates `%LOCALAPPDATA%\\Polyglotic\\history.db` (plus `-wal` and `-shm`
    sidecars if present) into `%LOCALAPPDATA%\\Polyglotic Data\\history.db`
    only when the target does not already exist. Uses a zero-byte marker
    (`.relocating-history`) so pre-existing orphan target sidecars are removed
    before relocation while sidecars from an interrupted move are preserved.
    Never touches other files in `Polyglotic\\`, never overwrites an existing
    target, and logs and returns False on any OS error instead of failing
    startup.
    """
    legacy = legacy_windows_history_path(platform=platform, environ=environ)
    if legacy is None:
        return False
    target = history_path(platform=platform, environ=environ)
    if target == legacy:
        return False
    with history_relocation_lock(target) as owned:
        return owned and _relocate(legacy, target)


def _relocate(legacy: Path, target: Path) -> bool:
    """Move or roll back the archive while holding the destination mutex."""
    marker = target.with_name(_RELOCATING_MARKER)
    try:
        if target.exists():
            with contextlib.suppress(OSError):
                marker.unlink(missing_ok=True)
            return False
        legacy_wal, legacy_shm = _sidecars(legacy)
        target_wal, target_shm = _sidecars(target)
        if not legacy.is_file():
            if not target_wal.exists():
                with contextlib.suppress(OSError):
                    marker.unlink(missing_ok=True)
            return False
        resumed = marker.exists()
        if not resumed:
            target_wal.unlink(missing_ok=True)
            target_shm.unlink(missing_ok=True)
            target.parent.mkdir(parents=True, exist_ok=True)
            marker.write_bytes(b"")
        elif legacy_wal.is_file() and target_wal.exists():
            log.warning(
                "Skipped legacy Windows history relocation: target WAL already exists"
            )
            return False
        else:
            target.parent.mkdir(parents=True, exist_ok=True)
        moves: list[tuple[Path, Path]] = []
        if legacy_shm.is_file() and not target_shm.exists():
            moves.append((legacy_shm, target_shm))
        if legacy_wal.is_file():
            moves.append((legacy_wal, target_wal))
        moves.append((legacy, target))
        moved: list[tuple[Path, Path]] = []
        try:
            for src, dst in moves:
                src.rename(dst)
                moved.append((src, dst))
        except OSError:
            rollback_complete = True
            for src, dst in reversed(moved):
                try:
                    dst.rename(src)
                except OSError:
                    rollback_complete = False
            if resumed:
                if target_wal.exists() and not legacy_wal.is_file():
                    try:
                        target_wal.rename(legacy_wal)
                    except OSError:
                        rollback_complete = False
                if (
                    not target_wal.exists()
                    and target_shm.exists()
                    and not legacy_shm.is_file()
                ):
                    try:
                        target_shm.rename(legacy_shm)
                    except OSError:
                        rollback_complete = False
            if rollback_complete:
                with contextlib.suppress(OSError):
                    if not target_wal.exists() and not target_shm.exists():
                        marker.unlink(missing_ok=True)
            raise
        if legacy_shm.is_file():
            with contextlib.suppress(OSError):
                legacy_shm.unlink(missing_ok=True)
        with contextlib.suppress(OSError):
            marker.unlink(missing_ok=True)
    except OSError as error:
        log.warning(
            "Could not relocate legacy Windows history archive (%s)",
            type(error).__name__,
        )
        return False
    return True


def has_split_legacy_relocation(
    archive: Path | None = None,
    *,
    platform: str | None = None,
    environ: Mapping[str, str] | None = None,
) -> bool:
    """Treat a split archive or an unavailable relocation lock as unsafe to open."""
    legacy = legacy_windows_history_path(platform=platform, environ=environ)
    if legacy is None:
        return False
    target = history_path(platform=platform, environ=environ)
    if target == legacy or (archive is not None and archive not in (legacy, target)):
        return False
    with history_relocation_lock(target) as owned:
        return not owned or _split(target)


def _split(target: Path) -> bool:
    marker = target.with_name(_RELOCATING_MARKER)
    target_wal, _target_shm = _sidecars(target)
    try:
        return not target.exists() and marker.exists() and target_wal.exists()
    except OSError:
        return True


@contextlib.contextmanager
def archive_for_open(
    archive: Path | Literal["default"] | None = "default",
    *,
    platform: str | None = None,
    environ: Mapping[str, str] | None = None,
) -> Iterator[Path | None]:
    """Keep the selection valid through SQLite open, including a legacy fallback.

    An omitted path requests relocation. None is an earlier failed resolution
    and stays unavailable for this launch. Private paths bypass relocation.
    """
    if archive is None:
        yield None
        return
    legacy = legacy_windows_history_path(platform=platform, environ=environ)
    if legacy is None and isinstance(archive, Path):
        yield archive
        return
    target = history_path(platform=platform, environ=environ)
    selected: Path | None = target if archive == "default" else archive
    if legacy is None or legacy == target or selected not in (target, legacy):
        yield selected
        return
    with history_relocation_lock(target) as owned:
        if not owned:
            yield None
            return
        if archive == "default":
            _relocate(legacy, target)
        if _split(target):
            yield None
            return
        try:
            if archive == "default" and legacy.is_file() and not target.exists():
                selected = legacy
            elif selected == legacy and not legacy.is_file():
                # Another channel moved our fallback after prepare_history.
                selected = None
        except OSError:
            selected = None
        yield selected


def resolve_default_archive_path(
    *,
    platform: str | None = None,
    environ: Mapping[str, str] | None = None,
) -> Path | None:
    """Choose the release archive under the same lock as relocation and rollback."""
    with archive_for_open(platform=platform, environ=environ) as path:
        return path


def release_archive_path(
    data: Path,
    *,
    private_profile: bool,
    platform: str | None = None,
    environ: Mapping[str, str] | None = None,
) -> Path | None:
    """Resolve the launch archive path, relocating a legacy Windows release DB once."""
    if private_profile:
        return data / "history.db"
    return resolve_default_archive_path(platform=platform, environ=environ)


def _prior_data(
    data: Path,
    archive: Path,
    *,
    platform: str | None = None,
    environ: Mapping[str, str] | None = None,
) -> bool:
    """Evidence made by a preceding launch, never today's run note or logs."""
    legacy = _legacy_archive_for(archive, platform=platform, environ=environ)
    candidates: list[Path] = [archive, *_sidecars(archive)]
    if legacy is not None:
        candidates.extend((legacy, *_sidecars(legacy)))
    candidates.extend(
        (
            data / "session-recordings",
            data / "audio-clips.sqlite",
            data / "outbox.sqlite",
            data / "learning.sqlite",
        )
    )
    for path in candidates:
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
    *,
    platform: str | None = None,
    environ: Mapping[str, str] | None = None,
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
    resolved = archive_path or history_path(platform=platform, environ=environ)
    planned = history_at_startup(
        notice_revision,
        first,
        prior_local_data=missing
        and (
            unreadable_copy
            or _prior_data(data, resolved, platform=platform, environ=environ)
        ),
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
