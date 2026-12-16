"""Caption window hints, lock instructions and language labels."""

from collections.abc import Sequence
from enum import StrEnum

from PySide6.QtWidgets import QApplication

from polyglotic_desktop.core.listening.captions import Language
from polyglotic_desktop.core.shared.language_rules import ReadingLine, rules
from polyglotic_desktop.ui_next import style
from polyglotic_desktop.ui_next.languages import (
    language_name,
    spoken_name,
    spoken_names,
)
from polyglotic_desktop.ui_next.os_words import hotkeys_here, pc_mac_or_linux
from polyglotic_desktop.ui_next.views.placement import Preset


def _tr(text: str) -> str:
    return QApplication.translate("CaptionWindow", text)


def _trn(text: str, n: int) -> str:
    """A count's text in the language's form for `n` (decision 0034)."""
    return QApplication.translate("CaptionWindow", text, None, n)


def mic_button_tip(on: bool) -> str:
    return _tr("Show my speech here: on") if on else _tr("Show my speech here: off")


def spoken_in(heard: Sequence[str]) -> str:
    """What a caption's line says was spoken: "Mandarin + English" (`Labels.
    spoken`). One function, not a new lambda each time: labels made again
    from an unchanged look compare equal, and the view keeps its lines - a
    new lambda each time rebuilt every caption's line on each step of a
    look drag (polyglotic-hq 367)."""
    return spoken_names(str(language) for language in heard)


def reading_hint(language: str = "zh") -> str:
    """Said once, on a finished caption with Chinese or Japanese in it, to
    a learner with its dictionary and its reading line off (369, decision
    0155; 511) - under Readings, its own section since 470."""
    if rules(language).reading is ReadingLine.FURIGANA:
        return _tr("Furigana above Japanese: turn it on in Settings, under Readings")
    return _tr("Pinyin above Chinese: turn it on in Settings, under Readings")


HINTED_LINES = (ReadingLine.PINYIN, ReadingLine.FURIGANA)
"""The reading lines the one-time hint tells of (`reading_hint`)."""


READING_HINT_SEC = 10.0
"""How long the pinyin hint shows."""


def word_hint() -> str:
    """Said once, on the first finished caption a window shows, until the
    learner's first lookup (polyglotic-hq 160: people didn't find that the
    words are clickable; 176)."""
    return _tr("Click any word to look it up")


def panel_hint() -> str:
    return _tr("Saved. Open the side panel to see it.")


def locked_text(keys: str) -> str:
    """What a window says when it's locked: how to unlock it - with the
    hotkey as it is now, or where else to, if the hotkey doesn't work here
    (another app has it, or none was registered: the user's rehearsal
    feedback F10, 249; polyglotic-hq 398)."""
    if keys:
        return _tr("Locked - {keys} to unlock").format(keys=keys)
    return pc_mac_or_linux(
        _tr("Locked - unlock on Home or from the tray"),
        _tr("Locked - unlock on Home or from the menu bar"),
        _tr("Locked - unlock on Home"),  # Linux: Home is always there (571)
    )


def first_locked_text(keys: str) -> str:
    """What the first lock on Linux says (polyglotic-hq 546, 570): how to
    unlock again, at more length - the lock in the corner, where resting
    the mouse offers Unlock, and the hotkey where it works; or Home, which
    the app launcher always opens (some Linux desktops have no tray)."""
    if keys:
        return _tr(
            "Locked: clicks now pass through. To unlock, press {keys} or rest the"
            " mouse on the lock in this corner"
        ).format(keys=keys)
    return _tr(
        "Locked: clicks now pass through. To unlock, rest the mouse on the lock"
        " in this corner, or use Home"
    )


def lock_tip(keys: str) -> str:
    """The strip's lock button's tip (a caption window's and a joined
    window's): its hotkey, Ctrl+Alt+L, while that works; without it, how
    to unlock again - read before locking (polyglotic-hq 398)."""
    if keys:
        return _tr("Lock - clicks pass through to what's underneath, {keys}").format(
            keys=hotkeys_here(keys)
        )
    return pc_mac_or_linux(
        _tr(
            "Lock - clicks pass through to what's underneath. To unlock, rest the"
            " mouse on the lock in the corner, or use Home or the tray"
        ),
        _tr(
            "Lock - clicks pass through to what's underneath. To unlock, rest the mouse"
            " on the lock in the corner, or use Home or the menu bar"
        ),
        _tr(
            "Lock - clicks pass through to what's underneath. To unlock, rest the mouse"
            " on the lock in the corner, or use Home"
        ),
    )


def preset_name(preset: Preset) -> str:
    return {
        Preset.BOTTOM_LEFT: _tr("Bottom left"),
        Preset.BOTTOM_CENTRE: _tr("Bottom centre"),
        Preset.TOP_CENTRE: _tr("Top centre"),
        Preset.CUSTOM: _tr("Where I put it"),
    }[preset]


def language_chip_label(spoken: str | None, target: Language | None) -> str:
    """The bar's language chip (465): what its app speaks - Detect, or
    the language named - and what it's translated into."""
    #: Short, on a caption window's bar: the language heard (or "Detect")
    #: and the one its captions are translated into
    return _tr("{spoken} → {translation}").format(
        spoken=spoken_name(spoken) if spoken else _tr("Detect"),
        translation=language_name(str(target)) if target else _tr("Original only"),
    )


def chip_text(spoken: str | None, target: Language | None, open_: bool = False) -> str:
    return dropdown_label(language_chip_label(spoken, target) + " ", open_)


def dropdown_label(label: str, open_: bool) -> str:
    label = style.button_text(label)
    return f"{label} {'▴' if open_ else '▾'}"


class StripLabels(StrEnum):
    FULL = "full"
    SHORT = "short"
    ICONS = "icons"
