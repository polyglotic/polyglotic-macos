"The level picker: about how many words do you know? - asked once when a\nlanguage is added on Learning, and by \"Change your level\" any time after\n(polyglotic-hq 323; before it, an HSK level or an English frequency band).\n\nOne question, a few choices in plain words with the number\n(the new interface's `views.known_words`, handed over by `main`: `ui`\ndoesn't import it): for Chinese each number is an HSK 3.0 level\ntoo, named beside it; \"Not sure\" takes a middle one. The most common\nwords up to the choice count as known (`Vocabulary.set_known_words`); the\nlearner's own statuses are kept. Cancel leaves the level as it was.\n\nOn a screen too short for it all - at Windows' 150 % text and the app's\nNormal (1.3 since decision 0244) on a 150 % laptop - the choices scroll\nand OK stays in view, as the first screen's do (`ConsentDialog`).\n"

from collections.abc import Sequence
from typing import Protocol

from PySide6.QtCore import QLocale, Qt, QTimer
from PySide6.QtGui import QResizeEvent, QShowEvent
from PySide6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QDialogButtonBox,
    QFrame,
    QLabel,
    QRadioButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from polyglotic_desktop.dialog_widgets import TextDialog
from polyglotic_desktop.ui_next.consent import WINDOW_FRAME
from polyglotic_desktop.ui_next.languages import in_sentence

LEAST_CHOICES = 120
"""The least the choices get on the tiniest screen: a few, scrolling."""


class Choice(Protocol):
    """ "About `known` words" (`views.known_words.Choice`)."""

    @property
    def known(self) -> int: ...

    @property
    def level(self) -> str:
        """The syllabus level that is the same line ("3": HSK 3), or ""."""
        ...

    @property
    def or_more(self) -> bool: ...


def _tr(text: str) -> str:
    return QApplication.translate("LevelPicker", text)


def choice_text(choice: Choice) -> str:
    """A choice in words, the same in the picker and in a language card's
    level list (polyglotic-hq 1032 §2)."""
    if choice.known == 0:
        return _tr("I'm just starting")
    count = QLocale().toString(choice.known)
    if choice.level:
        return _tr("About {count} - HSK {level}").format(
            count=count, level=choice.level
        )
    if choice.or_more:
        return _tr("{count} or more").format(count=count)
    return _tr("About {count}").format(count=count)


class LevelPicker(TextDialog):
    def __init__(
        self,
        language: str,
        offered: Sequence[Choice],
        not_sure: int,
        chosen: int | None = None,
        parent: QWidget | None = None,
    ) -> None:
        '`language`: the language learned, as the interface names it;\n        `offered`: its choices, fewest words first; `not_sure`: the number\n        "Not sure" takes; `chosen`: the index of the choice the picker\n        opens on - None, "Not sure" (no level set yet).'
        super().__init__(parent)
        self.setObjectName("LevelPicker")
        self.setWindowTitle(self.tr("Words you know"))
        self.set_least_width(580)  # the note in three lines at any text size
        self._not_sure = not_sure
        self._choices = tuple(offered)
        self._fitting = False
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 16, 24, 16)
        layout.setSpacing(8)
        title = QLabel(
            in_sentence(
                self.tr("About how many {language} words do you know?"),
                language=language,
            )
        )
        title.setObjectName("PageTitle")
        title.setWordWrap(True)
        layout.addWidget(title)
        intro = QLabel(
            self.tr(
                "The most common words up to your chosen level count as known. "
                "Nothing is tested. You can change your level at any time."
            )
        )
        intro.setObjectName("Dim")
        intro.setWordWrap(True)
        layout.addWidget(intro)

        holder = QWidget()
        holder.setObjectName("level.choices")
        column = QVBoxLayout(holder)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(2)
        self.choices = QScrollArea()
        self.choices.setObjectName("level.scroll")
        self.choices.setWidget(holder)
        self.choices.setWidgetResizable(True)
        self.choices.setFrameShape(QFrame.Shape.NoFrame)
        self.choices.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.choices.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.choices.viewport().setAutoFillBackground(False)
        holder.setAutoFillBackground(False)  # after `setWidget`, which turns it on
        layout.addWidget(self.choices)
        self._group = QButtonGroup(self)
        for n, choice in enumerate(self._choices):
            button = QRadioButton(choice_text(choice))
            button.setObjectName(f"level.{choice.known}")
            self._group.addButton(button, n)
            column.addWidget(button)
        self.not_sure = QRadioButton(
            self.tr("Not sure - start at about {count}").format(
                count=QLocale().toString(not_sure)
            )
        )
        self.not_sure.setObjectName("level.not_sure")
        self._group.addButton(self.not_sure, len(self._choices))
        column.addWidget(self.not_sure)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

        self.choose(chosen)

    def showEvent(self, event: QShowEvent) -> None:
        super().showEvent(event)
        QTimer.singleShot(0, self, self._fit)  # once styled: its fonts set its height

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        self._fit()

    def _fit(self) -> None:
        'The choices as tall as they need - or, on a screen too short for\n        the whole picker, as tall as its work area leaves room for,\n        scrolling, with OK below in view (polyglotic-hq 524: 709 px tall\n        with 632 px for it). A scroll bar only then: shown "as needed" it\n        flashed over the first screen\'s text (`ConsentDialog._fit`).'
        screen = self.screen()
        layout = self.layout()
        holder = self.choices.widget()
        if screen is None or layout is None or holder is None or self._fitting:
            return
        natural = holder.sizeHint().height()
        self._fitting = True
        try:
            self.choices.setFixedHeight(0)
            layout.invalidate()
            rest = layout.totalHeightForWidth(self.width())
            if rest < 0:
                rest = layout.totalSizeHint().height()
            room = screen.availableGeometry().height() - WINDOW_FRAME - rest
            fits = natural <= room
            self.choices.setVerticalScrollBarPolicy(
                Qt.ScrollBarPolicy.ScrollBarAlwaysOff
                if fits
                else Qt.ScrollBarPolicy.ScrollBarAsNeeded
            )
            self.choices.setFixedHeight(natural if fits else max(LEAST_CHOICES, room))
            layout.invalidate()
            total = layout.totalHeightForWidth(self.width())
            if total < 0:
                total = layout.totalSizeHint().height()
            self.setMinimumHeight(total)
            if self.height() != total:
                self.resize(self.width(), total)
        finally:
            self._fitting = False
        self.keep_on_screen()

    def choose(self, index: int | None) -> None:
        """Checks the choice at `index` (None: "Not sure")."""
        button = self._group.button(len(self._choices) if index is None else index)
        (button or self.not_sure).setChecked(True)

    def known(self) -> int:
        """The number of words chosen; "Not sure" is its middle one."""
        index = self._group.checkedId()
        if 0 <= index < len(self._choices):
            return self._choices[index].known
        return self._not_sure
