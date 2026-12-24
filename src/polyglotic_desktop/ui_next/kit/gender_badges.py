"""Accessible color-coded gender pills and tooltips shared across dictionary UI."""

from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QApplication, QLabel

from polyglotic_desktop.core.shared.genders import gender_badges
from polyglotic_desktop.ports.dictionary import Gender
from polyglotic_desktop.ui_next.kit import style

if TYPE_CHECKING:
    from PySide6.QtWidgets import QHBoxLayout, QWidget

    from polyglotic_desktop.core.shared.genders import GenderBadge

# All foreground inks maintain >= 4.5:1 WCAG AA contrast on card surfaces AND on
# their 14% alpha-tinted pill fills in both dark and light themes.
DARK_GENDER_COLORS: dict[Gender, str] = {
    Gender(name): color for name, color in style.GENDER_DARK.items()
}
LIGHT_GENDER_COLORS: dict[Gender, str] = {
    Gender(name): color for name, color in style.GENDER_LIGHT.items()
}


def _tr(text: str) -> str:
    return QApplication.translate("GenderBadges", text)


def gender_badge_color(badge: GenderBadge, *, dark: bool) -> str:
    """Return the WCAG-AA foreground color for ``badge`` in dark or light mode."""
    palette = DARK_GENDER_COLORS if dark else LIGHT_GENDER_COLORS
    return palette[badge.gender]


def gender_badge_colors(badge: GenderBadge, *, dark: bool) -> tuple[QColor, QColor]:
    """Return ``(fill, border)`` translucent pill colors matching ``badge``."""
    color = gender_badge_color(badge, dark=dark)
    fill = QColor(color)
    fill.setAlphaF(0.14)
    border = QColor(color)
    border.setAlphaF(0.45)
    return fill, border


def gender_badge_tooltip(badge: GenderBadge) -> str:
    """Return a clean translated hover tooltip for ``badge``."""
    if badge.gender is Gender.PLURAL_ONLY:
        return _tr("Plural only")
    if badge.plural:
        return {
            Gender.MASCULINE: _tr("Masculine plural"),
            Gender.FEMININE: _tr("Feminine plural"),
            Gender.NEUTER: _tr("Neuter plural"),
            Gender.COMMON: _tr("Common gender plural"),
        }[badge.gender]
    return {
        Gender.MASCULINE: _tr("Masculine"),
        Gender.FEMININE: _tr("Feminine"),
        Gender.NEUTER: _tr("Neuter"),
        Gender.COMMON: _tr("Common gender"),
    }[badge.gender]


class GenderBadgePill(QLabel):
    """Compact color-coded grammatical gender pill with a translated tooltip."""

    def __init__(self, badge: GenderBadge, parent: QWidget | None = None) -> None:
        super().__init__(badge.label, parent)
        self.badge = badge
        self.setObjectName("gender_badge")
        self.setProperty("gender", badge.gender.value)
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        tip = gender_badge_tooltip(badge)
        self.setToolTip(tip)
        self.setAccessibleName(f"{badge.label} — {tip}")


def set_gender_pills(
    box: QHBoxLayout,
    pills: list[GenderBadgePill],
    language: str,
    genders: Sequence[Gender],
    parent: QWidget,
) -> None:
    """Replace pills inside ``box`` with separate badges for ``genders``."""
    for pill in pills:
        box.removeWidget(pill)
        pill.deleteLater()
    pills.clear()
    for badge in gender_badges(language, genders):
        pill = GenderBadgePill(badge, parent)
        box.addWidget(pill)
        pills.append(pill)
