"""Read and write the shared UI preferences profile."""

from collections.abc import Callable, Mapping

from polyglotic_desktop.ports.settings import SettingsStore, SettingsStoreWithReadStatus

HISTORY_ASK_ENABLED = "history_ask_enabled"
SETTINGS_VERSION_KEY = "settings_version"
SETTINGS_VERSION = 1
"""Written by 0.2.0 and later (add-only, RULES #8): a file with it was
saved after the presets went, so the timing migration that the presets'
`built_ins` (7) used to mark done is done (`_before_built_ins_7`)."""


def rollback_history_availability(stored: Mapping[str, object]) -> bool | None:
    """The modern History flag preserved beside the older disabled flag."""
    available = stored.get(HISTORY_ASK_ENABLED)
    if isinstance(available, bool) and stored.get("history_enabled") is False:
        return available
    return None


class SettingsSection:
    """The shared profile's latest document, with a save path for each section.

    A plain store read may find nothing when the file is gone or unreadable
    for a moment. Keep the section's last document as the base in that case
    (polyglotic-hq 121, 127), as these UI sections have always done.
    """

    def __init__(self, store: SettingsStore | None) -> None:
        self._store = store
        self.values: Mapping[str, object] = store.load() if store else {}
        """The last profile read or saved by this section."""

    def save(self, choices: Callable[[], Mapping[str, object]]) -> None:
        """Replace this section's keys, preserving everything beside them."""
        self.save_document(lambda current: {**current, **choices()})

    def save_document(
        self,
        encode: Callable[[Mapping[str, object]], Mapping[str, object]],
        *,
        honor_empty: bool = False,
    ) -> None:
        """Encode from the latest profile, using the last document on a failed read."""
        store = self._store
        if store is None:
            return
        # Older stores use an empty document for failure. The JSON store
        # can distinguish that fallback from an intentionally empty file.
        current = (
            store.load_for_save()
            if honor_empty and isinstance(store, SettingsStoreWithReadStatus)
            else store.load() or None
        )
        self.values = encode(self.values if current is None else current)
        store.save(self.values)
