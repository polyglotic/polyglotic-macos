"""SettingsStore: the user's settings, remembered between launches.

The settings themselves - what they are, their defaults, which values
are allowed - belong to whoever uses them (the interface's `AppSettings`);
the store only keeps them: a flat mapping of names to plain JSON values
(strings, numbers, booleans, None, lists and mappings of those). Like
`CredentialStore`, it's needed by a plug (the UI) rather than by core,
and lives here because two plugs can't import each other (decision 0008).
"""

from collections.abc import Mapping
from dataclasses import dataclass
from enum import Enum, auto
from typing import Protocol, runtime_checkable


class SettingsFileState(Enum):
    MISSING = auto()
    READABLE = auto()
    UNREADABLE = auto()


@dataclass(frozen=True, slots=True)
class SettingsRead:
    """The outcome before settings defaults or a subsequent save can hide it."""

    state: SettingsFileState
    values: dict[str, object] | None


class SettingsStore(Protocol):
    def load(self) -> dict[str, object]:
        """The settings saved last - empty if none were, or they can't be
        read (the user then gets the defaults, not an error)."""
        ...

    def save(self, values: Mapping[str, object]) -> None:
        """Keeps `values` in place of what was saved, all or nothing."""
        ...


@runtime_checkable
class SettingsStoreWithReadStatus(SettingsStore, Protocol):
    def load_for_save(self) -> dict[str, object] | None:
        """The current or last valid document, including a valid empty one."""
        ...
