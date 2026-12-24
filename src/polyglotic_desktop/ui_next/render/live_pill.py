"""Back to live control shared by captions, transcripts and the side panel."""

from __future__ import annotations

from typing import TYPE_CHECKING

from PySide6.QtCore import QRect, QSize, Qt
from PySide6.QtWidgets import QApplication, QHBoxLayout, QLabel, QPushButton

if TYPE_CHECKING:
    from PySide6.QtWidgets import QWidget


def _tr(text: str) -> str:
    return QApplication.translate("CaptionWindow", text)


def live_tip(keys: str) -> str:
    """Back to live's tip, with its binding when one is configured."""
    text = _tr("Back to the newest captions")
    return f"{text} ({keys})" if keys else text


class LivePill(QPushButton):
    """Back to live's words and its quieter, optional keycap.

    The labels are laid out once rather than assembled during paint. Keeping
    the key separate lets it lose the pill's accent weight and disappear
    independently when room is tight. The pill is as
    wide as what it shows, measured in its styled fonts: where the window is
    too narrow it says less in steps - the key goes first, then the count,
    and only then are the words cut with "…" - and never clips. Its full
    words and key stay its accessible name, and are in its tip whenever it
    says less.
    """

    KEY_INK_ALPHA = 220
    """The keycap's ink opacity, as an alpha from 0 to 255 (useful range
    220-255). Quieter than the words' full ink, but 220 keeps the key at
    least 4.5:1 on the accent, the UI lab's contrast floor."""
    KEY_TEXT_PX = 12
    """The keycap's text size, in px at 100 % (`style.px`): the type scale's
    smallest step (`tools.ui_lab.design.TYPE_SCALE`, 12-28), as the words'
    own. 11 drew 14 px at Normal, off the scale; the
    key stays quieter by its weight (400 to the words' 600) and its ink
    (`KEY_INK_ALPHA`), not by size."""
    KEY_RADIUS_PX = 3
    """Keycap corner radius in pixels.

    Use a smaller radius than the enclosing pill (9 px here, 10 in the
    transcript). Both sizes come from `tools.ui_lab.design.RADII`.
    """

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self._text = ""
        self._short = ""
        self._key = ""
        self._tip = ""
        self._available = 1 << 20
        row = QHBoxLayout(self)
        self._row = row
        row.setContentsMargins(14, 3, 14, 3)
        row.setSpacing(7)
        self.words = QLabel(self)
        self.words.setObjectName("live_pill.words")
        self.keycap = QLabel(self)
        self.keycap.setObjectName("live_pill.keycap")
        for label in (self.words, self.keycap):
            label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
            row.addWidget(label)
        self.keycap.hide()

    def setText(self, text: str, short: str = "") -> None:
        """The pill's words, and the shorter ones without the count that it
        says where the window is too narrow for `text`."""
        self._text = text
        self._short = short or text
        self._refit()

    def text(self) -> str:
        return self._text

    def set_key(self, key: str) -> None:
        """Cache the OS-written key when the binding changes, never at paint."""
        self._key = key
        self.keycap.setText(key)
        self._refit()

    def setToolTip(self, tip: str) -> None:
        self._tip = tip
        self._refit()

    def name(self) -> str:
        """What a screen reader says: the full words, and the key if any."""
        return f"{self._text} ({self._key})" if self._key else self._text

    def sizeHint(self) -> QSize:
        """As wide as what it shows (QPushButton's own hint is for its text,
        which is always empty here); as tall as `_height`, whatever shows, so
        the room the captions leave it never changes with the key."""
        return QSize(self.minimumWidth(), self._height())

    def _height(self) -> int:
        """Room for the words and, while a key is bound, its keycap - shown
        or dropped - inside the row's margins; never less than the button's
        own hint. That hint is for its empty text in the button's own font
        (17 px in the caption window, whose style sheet sizes only the
        labels), and with its width fixed its minimum height stays 0: the
        pill was a strip, its words and key cut and its corners
        square. The words'
        line height, not their hint: they
        are empty until the pill first shows, and the captions are held to
        this room before then."""
        self.ensurePolished()
        margins = self._row.contentsMargins()
        tallest = self.words.fontMetrics().height()
        if self._key:
            tallest = max(tallest, self.keycap.sizeHint().height())
        needs = margins.top() + tallest + margins.bottom()
        return max(super().sizeHint().height(), needs)

    def fit(self, available_width: int) -> None:
        """Say what fits in `available_width`: drop the keycap before the
        useful words, then the count, and cut the words only at the last."""
        self._available = max(0, available_width)
        self._refit()

    def _refit(self) -> None:
        self.ensurePolished()  # measured in the style sheet's fonts, not the default
        margins = self._row.contentsMargins()
        edges = margins.left() + margins.right()
        spacing = self._row.spacing()
        key_width = self.keycap.sizeHint().width() if self._key else 0
        room = self._available - edges

        metrics = self.words.fontMetrics()

        def needs(words: str) -> int:  # at least the label's own size hint
            drawn = metrics.boundingRect(QRect(0, 0, 4000, 4000), 0, words).width()
            return max(metrics.horizontalAdvance(words), drawn) + 2

        steps = ([(self._text, True)] if self._key else []) + [
            (self._text, False),
            (self._short, False),
        ]
        shown, with_key = self._short, False
        for words, keyed in steps:
            if needs(words) + (spacing + key_width if keyed else 0) <= room:
                shown, with_key = words, keyed
                break
        else:
            budget = max(0, room - 2)
            shown = metrics.elidedText(self._short, Qt.TextElideMode.ElideRight, budget)
            while shown and needs(shown) > room:
                budget = max(0, budget - 2)
                nxt = metrics.elidedText(
                    self._short, Qt.TextElideMode.ElideRight, budget
                )
                shown = "" if nxt == shown else nxt
        self.words.setText(shown)
        self.words.setFixedWidth(needs(shown))
        self.keycap.setVisible(with_key)
        width = edges + needs(shown) + (spacing + key_width if with_key else 0)
        self.setFixedSize(width, self._height())
        self._row.invalidate()
        name = self.name()
        if self.accessibleName() != name:
            self.setAccessibleName(name)
        said_less = shown != self._text or (bool(self._key) and not with_key)
        tip = (
            (f"{name}\n{self._tip}" if self._tip else name) if said_less else self._tip
        )
        if self.toolTip() != tip:
            super().setToolTip(tip)
