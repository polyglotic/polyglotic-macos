"""Layout cells, formatting helpers, and dictionary copy for the Learning page."""

from __future__ import annotations

from typing import TYPE_CHECKING

from PySide6.QtCore import QLocale, QSize
from PySide6.QtWidgets import QApplication, QHBoxLayout, QVBoxLayout, QWidget

from polyglotic_desktop.core.learning.languages import Tier, learnable_languages
from polyglotic_desktop.core.listening.display import JapaneseReading, ReadingSystem
from polyglotic_desktop.core.listening.spoken import SPOKEN_LANGUAGES
from polyglotic_desktop.os_words import pc_or_mac
from polyglotic_desktop.ui_next.kit import form, style
from polyglotic_desktop.ui_next.kit.languages import in_sentence, learned_name
from polyglotic_desktop.ui_next.views.caption_window import CaptionLook
from polyglotic_desktop.ui_next.views.learning import PackKnown
from polyglotic_desktop.ui_next.views.words import LevelLine

if TYPE_CHECKING:
    from PySide6.QtWidgets import QBoxLayout, QLayout

# Base logical widths (px at 1.0x text scale) keeping columns aligned across cards.
LANGUAGE_CELL_WIDTH = 88
LEVEL_CELL_WIDTH = 124
DICTIONARY_CELL_WIDTH = 140
READINGS_CELL_WIDTH = 88
ACTIONS_CELL_WIDTH = 76


def _tr(text: str) -> str:
    return QApplication.translate("Learning", text)


def _trn(text: str, n: int) -> str:
    """A count's text in the language's form for `n` (decision 0034)."""
    return QApplication.translate("Learning", text, None, n)


def learnable() -> list[str]:
    """Every spoken or dictionary language, sorted by its translated name."""
    return sorted(learnable_languages(SPOKEN_LANGUAGES), key=learned_name)


def tier_name(tier: Tier) -> str:
    return {
        Tier.FULL: _tr("Full dictionary"),
        Tier.BASIC: _tr("Basic dictionary"),
        Tier.NONE: _tr("No dictionary yet"),
    }[tier]


def _reading_tip(code: str, look: CaptionLook) -> str:
    """Short tooltip naming the configured reading mode for `code`."""
    panels = QApplication.translate
    if code == "zh":
        return panels(
            "Panels",
            "Zhuyin" if look.reading_system is ReadingSystem.ZHUYIN else "Pinyin",
        )
    if code == "ja":
        return {
            JapaneseReading.KANA: panels("Panels", "Kana"),
            JapaneseReading.ROMAJI: panels("Panels", "Romaji"),
            JapaneseReading.BOTH: panels("Panels", "Both"),
            JapaneseReading.OFF: panels("Panels", "Off"),
        }[look.japanese_reading]
    return ""


def dictionary_status(code: str, tier: Tier, no_pack_yet: bool = False) -> str:
    """One-line dictionary status shown in a language card's Dictionary cell."""
    if code == "zh":
        return _tr("Full dictionary · CC-CEDICT")
    if code == "en":
        return _tr("Full dictionary · ECDICT")
    return tier_name(Tier.NONE if no_pack_yet else tier)


def what_it_gives(
    code: str,
    tier: Tier,
    pack_here: bool = False,
    known: PackKnown | None = None,
    on_card: bool = True,
) -> str:
    """Copy describing what learning `code` offers by dictionary tier and pack state."""
    if code == "zh":
        return _tr(
            "CC-CEDICT, with pinyin. Lookups, your level, the words you hear "
            "and save, and an Anki deck."
        )
    if code == "en":
        return _tr(
            "ECDICT, with meanings in Chinese. Lookups, your level, the words "
            "you hear and save, and an Anki deck."
        )
    name = learned_name(code)
    if tier is Tier.BASIC:
        if pack_here:
            return _tr(
                "From open data, meanings not checked by a person. Lookups, your "
                "level, the words you hear and save, and an Anki deck."
            )
        if known is PackKnown.UNAVAILABLE or (known is PackKnown.NONE_YET and on_card):
            return _tr(
                "Captions and translation work without one, and a word you look up "
                "says what it is in that line's translation."
            )
        if known is PackKnown.NONE_YET:
            return in_sentence(
                _tr(
                    "There's no {language} dictionary to download yet. Captions and "
                    "translation work, and a word you look up says what it is in that "
                    "line's translation."
                ),
                language=name,
            )
        if known is PackKnown.CHECKING and not on_card:
            return _tr("Checking the list of dictionaries.")
        if known is not PackKnown.OFFERED:
            msg = (
                pc_or_mac(
                    _tr(
                        "A basic dictionary from open data (meanings not checked by a "
                        "person), if one is ready: lookups in {language} captions once it's "
                        "on this PC. Captions and translation work either way."
                    ),
                    _tr(
                        "A basic dictionary from open data (meanings not checked by a person), "
                        "if one is ready: lookups in {language} captions once it's on this "
                        "Mac. Captions and translation work either way."
                    ),
                )
                if on_card
                else _tr(
                    "A basic dictionary from open data (meanings not checked by a "
                    "person), if one is ready: its card offers it once you add "
                    "{language}. Captions and translation work either way."
                )
            )
            return in_sentence(msg, language=name)
        return in_sentence(
            _tr(
                "A basic dictionary from open data, meanings not checked by a person: "
                "lookups in {language} captions once it's downloaded. Until then "
                "captions and translation work, without lookups."
            ),
            language=name,
        )
    return _tr(
        "Captions and translation work; there are no lookups yet. We'll add a "
        "dictionary when one passes our check."
    )


def level_text(line: LevelLine) -> str:
    """A language's level, in Words' words (the same translations)."""
    tr = QApplication.translate
    if not line.picked:
        return tr("Words", "Not set yet - words count as known up to a middle level.")
    if line.words is not None and line.words <= 0:
        return tr("Words", "Just starting - no words known yet")
    if line.words is not None:
        return tr("Words", "About {count} of the most common words").format(
            count=QLocale().toString(line.words)
        )
    scheme = tr("Words", line.scheme)  # the schemes' names are Words'
    if not line.level:
        return tr("Words", "{scheme}: just starting").format(scheme=scheme)
    return tr("Words", "{scheme}: {level}").format(scheme=scheme, level=line.level)


def reset_question(language: str, back_to: LevelLine, changes: int) -> tuple[str, str]:
    """Return the title and body copy for resetting bulk-marked known words."""
    return (
        in_sentence(_tr("Reset {language}'s known words?"), language=language),
        _trn(
            "About %Ln word(s) you marked known in bulk will count as unknown again, "
            "and your level goes back to: {level}. Words you marked yourself "
            "stay as you set them.",
            changes,
        ).format(level=_ended(level_text(back_to))),
    )


class _CardCell(QWidget):
    """One aligned cell inside a language card's five-cell row."""

    def __init__(
        self,
        base_width: int,
        *items: QWidget | QLayout | None,
        parent: QWidget | None = None,
        spacing: int = 4,
        horizontal: bool = False,
        right: bool = False,
        fit_contents: bool = False,
    ) -> None:
        super().__init__(parent)
        self._base_width, self._aligned_width = base_width, 0
        self._fit_contents = fit_contents
        self._has_items = any(item is not None for item in items)
        self.box: QBoxLayout = QHBoxLayout(self) if horizontal else QVBoxLayout(self)
        self.box.setContentsMargins(0, 0, 0, 0)
        self.box.setSpacing(spacing)
        form.fill(
            self.box,
            1 if horizontal and right else None,
            *items,
            1 if horizontal and not right else None,
        )

    def wanted_width(self) -> int:
        if not self._has_items:
            return style.px(self._base_width)
        natural = (
            super().sizeHint().width()
            if self._fit_contents
            else self.minimumSizeHint().width()
        )
        return max(natural, style.px(self._base_width))

    def set_aligned_width(self, width: int) -> None:
        if width != self._aligned_width:
            self._aligned_width = width
            self.updateGeometry()

    def sizeHint(self) -> QSize:
        hint, least = super().sizeHint(), self.minimumSizeHint()
        width = max(least.width(), self._aligned_width or style.px(self._base_width))
        height = self.heightForWidth(width) if self.hasHeightForWidth() else -1
        return QSize(
            width, max(height if height >= 0 else hint.height(), least.height())
        )


def _ended(level: str) -> str:
    """Strip a trailing period so a level string fits inside a sentence."""
    return level.rstrip(".。")


def _count(n: int) -> str:
    return QLocale().toString(n)
