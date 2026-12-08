"""The colour dialog (`pick_colour`), for the Words page's category colours.

The look's colour editors that lived here - the recommended looks, the
colour preset tiles, exact colours and the caption text sliders - went with
the flattened Settings (desktop decision 0306): the caption colours are
fixed, and Caption contrast is a Settings row of its own.
"""

from PySide6.QtGui import QColor
from PySide6.QtWidgets import QColorDialog, QWidget


def pick_colour(colour: str, parent: QWidget, title: str) -> str | None:
    """The colour dialog, from `colour`: the one picked ("#rrggbb"), or None
    if it was cancelled.

    Without Qt's eyedropper ("Pick Screen Color"): it reads the pixel under
    the mouse anywhere on the screen while it picks, and Polyglotic never
    reads the user's screen - the privacy notice says nothing of it (261's
    decision 1, taken as 1b, 2026-11-09)."""
    picked = QColorDialog.getColor(
        QColor(colour),
        parent,
        title,
        QColorDialog.ColorDialogOption.NoEyeDropperButton,
    )
    return picked.name() if picked.isValid() else None
