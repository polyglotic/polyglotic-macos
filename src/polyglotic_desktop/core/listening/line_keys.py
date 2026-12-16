"""Caption line shortcuts act only in Polyglotic windows and share one switch."""

from collections.abc import Mapping
from enum import StrEnum

from polyglotic_desktop.core.listening.dictation_keys import DictationKey


class LineKey(StrEnum):
    """A command operating on the current caption line."""

    SAVE = "save"
    LISTEN = "listen"
    COPY = "copy"
    EDIT = "edit"
    SHOW_IN_TRANSCRIPT = "show_in_transcript"
    PREVIOUS_SAVED = "previous_saved"
    NEXT_SAVED = "next_saved"


_LINE_DEFAULTS = {
    LineKey.SAVE: "s",
    LineKey.LISTEN: "l",
    LineKey.COPY: "c",
    LineKey.EDIT: "e",
    LineKey.SHOW_IN_TRANSCRIPT: "t",
    LineKey.PREVIOUS_SAVED: "bracket_left",
    LineKey.NEXT_SAVED: "bracket_right",
}


def line_keys(
    chosen: Mapping[str, str], *, enabled: bool = True
) -> dict[LineKey, DictationKey | None]:
    """Resolve all seven line keys; the one switch disables the whole set."""
    if not enabled:
        return dict.fromkeys(LineKey)
    found: dict[LineKey, DictationKey | None] = {}
    for name in LineKey:
        text = chosen.get(name.value, _LINE_DEFAULTS[name])
        found[name] = None if text == "" else DictationKey.parse(text)
    return found
