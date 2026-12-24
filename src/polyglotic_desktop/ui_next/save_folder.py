"""Where a save dialog opens: last saved folder or Documents, never install."""

import sys
from pathlib import Path

from PySide6.QtCore import QStandardPaths

from polyglotic_desktop.app.settings import SettingsSection
from polyglotic_desktop.ports.settings import SettingsStore

STORED_KEY = "save_folder"
MAX_STORED = 1_000


def install_folder() -> Path | None:
    """Install root replaced by updates (`.app` bundle on macOS), or None from source."""
    if not getattr(sys, "frozen", False):
        return None
    folder = Path(sys.executable).resolve().parent
    bundle = next(
        (f for f in (folder, *folder.parents) if f.suffix.lower() == ".app"), None
    )
    if bundle is not None:
        return bundle
    return folder.parent if folder.name.lower() == "current" else folder


def documents_folder() -> Path | None:
    """The user's Documents directory, if reported by Qt."""
    found = QStandardPaths.writableLocation(
        QStandardPaths.StandardLocation.DocumentsLocation
    )
    return Path(found) if found else None


class SaveFolder:
    """Start folder (`start`) and last saved folder (`saved`), shared across exports."""

    def __init__(
        self,
        store: SettingsStore | None = None,
        *,
        documents: Path | None = None,
        home: Path | None = None,
        install: Path | None = None,
    ) -> None:
        self._settings = SettingsSection(store)
        self.documents = documents if documents is not None else documents_folder()
        self.home = home if home is not None else Path.home()
        self.install = install if install is not None else install_folder()
        self.last = _folder(self._settings.values.get(STORED_KEY))

    def folder(self) -> Path:
        for found in (self.last, self.documents, self.home):
            if found is not None and self._usable(found):
                return found
        return self.home

    def start(self, name: str) -> str:
        return str(self.folder() / name)

    def saved(self, path: Path) -> None:
        folder = path.parent
        if not folder.is_absolute() or self._in_install(folder) or folder == self.last:
            return
        self.last = folder
        self._settings.save(lambda: {STORED_KEY: str(folder)})

    def _usable(self, folder: Path) -> bool:
        return folder.is_absolute() and folder.is_dir() and not self._in_install(folder)

    def _in_install(self, folder: Path) -> bool:
        if self.install is None:
            return False
        try:
            return folder.resolve().is_relative_to(self.install.resolve())
        except OSError:
            return True


def _folder(stored: object) -> Path | None:
    if not isinstance(stored, str) or not 0 < len(stored) <= MAX_STORED:
        return None
    found = Path(stored)
    return found if found.is_absolute() else None
