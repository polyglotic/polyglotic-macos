"""The level picker: about how many words do you know?"""

from collections.abc import Sequence
from typing import Protocol

from PySide6.QtCore import QLocale, Qt
from PySide6.QtGui import QResizeEvent, QShowEvent
from PySide6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QDialogButtonBox,
    QFrame,
    QLabel,
    QRadioButton,
    QScrollArea,
    QWidget,
)

from polyglotic_desktop.dialog_widgets import TextDialog, single_shot_weak
from polyglotic_desktop.ui_next.consent import WINDOW_FRAME
from polyglotic_desktop.ui_next.kit import form
from polyglotic_desktop.ui_next.kit.languages import in_sentence

LEAST_CHOICES = 120


class Choice(Protocol):
    @property
    def known(self) -> int: ...
    @property
    def level(self) -> str: ...
    @property
    def or_more(self) -> bool: ...


def _tr(text: str) -> str:
    return QApplication.translate("LevelPicker", text)


def choice_text(choice: Choice) -> str:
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


def _wrapped(text: str, name: str) -> QLabel:
    lbl = form.named(QLabel(text), name)
    lbl.setWordWrap(True)
    return lbl


class LevelPicker(TextDialog):
    def __init__(
        self,
        language: str,
        offered: Sequence[Choice],
        not_sure: int,
        chosen: int | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("LevelPicker")
        self.setWindowTitle(self.tr("Words you know"))
        self.set_least_width(580)
        self._not_sure = not_sure
        self._choices = tuple(offered)
        self._fitting = False
        layout = form.column(self, margins=(24, 16, 24, 16), spacing=8)
        title = _wrapped(
            in_sentence(
                self.tr("About how many {language} words do you know?"),
                language=language,
            ),
            "PageTitle",
        )
        intro = _wrapped(
            self.tr(
                "The most common words up to your chosen level count as known. "
                "Nothing is tested. You can change your level at any time."
            ),
            "Dim",
        )
        holder = form.named(QWidget(), "level.choices")
        column = form.column(holder, spacing=2)
        self.choices = form.named(QScrollArea(), "level.scroll")
        self.choices.setWidget(holder)
        self.choices.setWidgetResizable(True)
        self.choices.setFrameShape(QFrame.Shape.NoFrame)
        self.choices.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.choices.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.choices.viewport().setAutoFillBackground(False)
        holder.setAutoFillBackground(False)

        self._group = QButtonGroup(self)
        for n, choice in enumerate(self._choices):
            button = form.named(
                QRadioButton(choice_text(choice)), f"level.{choice.known}"
            )
            self._group.addButton(button, n)
            column.addWidget(button)
        self.not_sure = form.named(
            QRadioButton(
                self.tr("Not sure - start at about {count}").format(
                    count=QLocale().toString(not_sure)
                )
            ),
            "level.not_sure",
        )
        self._group.addButton(self.not_sure, len(self._choices))
        column.addWidget(self.not_sure)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        form.fill(layout, title, intro, self.choices, buttons)
        self.choose(chosen)

    def showEvent(self, event: QShowEvent) -> None:
        super().showEvent(event)
        single_shot_weak(0, self, LevelPicker._fit)

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        self._fit()

    def _fit(self) -> None:
        holder = self.choices.widget()
        if holder is None or self._fitting:
            return
        natural = holder.sizeHint().height()

        def size_body(room: int) -> int:
            fits = natural <= room
            self.choices.setVerticalScrollBarPolicy(
                Qt.ScrollBarPolicy.ScrollBarAlwaysOff
                if fits
                else Qt.ScrollBarPolicy.ScrollBarAsNeeded
            )
            return natural if fits else max(LEAST_CHOICES, room)

        self._fitting = True
        try:
            fitted = form.fit_body_to_screen(
                self, self.choices, WINDOW_FRAME, size_body
            )
        finally:
            self._fitting = False
        if fitted:
            self.keep_on_screen()

    def choose(self, index: int | None) -> None:
        button = self._group.button(len(self._choices) if index is None else index)
        (button or self.not_sure).setChecked(True)

    def known(self) -> int:
        index = self._group.checkedId()
        return (
            self._choices[index].known
            if 0 <= index < len(self._choices)
            else self._not_sure
        )
