"""Step 1 of first run: choosing the interface language.

Every offered language is listed by its own name and the OS display language
is preselected, falling back to English. Continuing with the displayed
language advances without restarting; choosing another saves and relaunches.
"""

from collections.abc import Sequence

from PySide6.QtCore import QEvent, QObject, Qt
from PySide6.QtGui import QKeyEvent, QResizeEvent, QShowEvent
from PySide6.QtWidgets import (
    QAbstractItemView,
    QDialogButtonBox,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QWidget,
)

from polyglotic_desktop.dialog_widgets import TextDialog, single_shot_weak
from polyglotic_desktop.ui_next.consent import WINDOW_FRAME
from polyglotic_desktop.ui_next.first_run import add_back, add_step
from polyglotic_desktop.ui_next.kit import form
from polyglotic_desktop.ui_next.kit.controls import enable_dropdown_hover

LEAST_WIDTH_PX = 460
DIALOG_MARGIN_X_PX = 24
DIALOG_MARGIN_Y_PX = 20
DIALOG_SPACING_PX = 12
LIST_IDEAL_HEIGHT_PX = 280


def _wrapped(text: str, name: str, role: str = "") -> QLabel:
    lbl = form.named(QLabel(text), name, **({"role": role} if role else {}))
    lbl.setWordWrap(True)
    return lbl


class LanguagePicker(TextDialog):
    """First-run step 1: pick the app's interface language."""

    def __init__(
        self,
        languages: Sequence[tuple[str, str]],
        chosen: str,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("LanguagePicker")
        self.setWindowTitle(self.tr("Your language"))
        self.set_least_width(LEAST_WIDTH_PX)
        self._languages = tuple(languages)
        self._fitting = False

        layout = form.column(
            self,
            margins=(
                DIALOG_MARGIN_X_PX,
                DIALOG_MARGIN_Y_PX,
                DIALOG_MARGIN_X_PX,
                DIALOG_MARGIN_Y_PX,
            ),
            spacing=DIALOG_SPACING_PX,
        )
        self.step = add_step(layout, 1)
        title = _wrapped(self.tr("Your language"), "PageTitle")
        self.intro = _wrapped(
            self.tr("Polyglotic will restart in this language."), "Dim"
        )
        self.languages = form.named(
            QListWidget(self), "language.list", self.tr("Your language")
        )
        self.languages.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.languages.setVerticalScrollMode(
            QAbstractItemView.ScrollMode.ScrollPerPixel
        )
        enable_dropdown_hover(self.languages)
        self.languages.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        self.languages.setAccessibleDescription(self.intro.text())
        for code, own_name in self._languages:
            item = QListWidgetItem(own_name)
            item.setData(Qt.ItemDataRole.UserRole, code)
            self.languages.addItem(item)
        self.languages.currentRowChanged.connect(self._selection_changed)
        self.languages.itemDoubleClicked.connect(lambda _: self.accept())
        self.languages.installEventFilter(self)

        self.translation_note = _wrapped("", "language.translation_note", "Faint")
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok)
        self.ok = buttons.button(QDialogButtonBox.StandardButton.Ok)
        self.ok.setText(self.tr("Continue"))
        self.ok.setProperty("kind", "primary")
        self.ok.setDefault(True)
        buttons.accepted.connect(self.accept)
        self.back = add_back(self, buttons)

        form.fill(layout, title, self.intro)
        layout.addWidget(self.languages, 1)
        form.fill(layout, self.translation_note, buttons)
        self.choose(chosen)

    def choose(self, code: str) -> None:
        row = next(
            (i for i, (c, _) in enumerate(self._languages) if c == code),
            0,
        )
        if self.languages.count() > 0:
            self.languages.setCurrentRow(row)
            if (item := self.languages.item(row)) is not None:
                self.languages.scrollToItem(
                    item, QAbstractItemView.ScrollHint.PositionAtCenter
                )
        self._selection_changed(row)

    def chosen(self) -> str:
        if (item := self.languages.currentItem()) is not None:
            data = item.data(Qt.ItemDataRole.UserRole)
            if isinstance(data, str) and data:
                return data
        return self._languages[0][0] if self._languages else "en"

    def _selection_changed(self, row: int) -> None:
        text = ""
        if 0 <= row < len(self._languages):
            _, own_name = self._languages[row]
            #: {name}: the chosen language's own name, e.g. "Deutsch" or "日本語"
            text = self.tr(
                "Translations into {name} - change any time in Settings"
            ).format(name=own_name)
        form.say(self.translation_note, text)

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if (
            watched is self.languages
            and event.type() == QEvent.Type.KeyPress
            and isinstance(event, QKeyEvent)
            and event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter)
        ):
            self.accept()
            return True
        return super().eventFilter(watched, event)

    def showEvent(self, event: QShowEvent) -> None:
        super().showEvent(event)
        self.languages.setFocus(Qt.FocusReason.ActiveWindowFocusReason)
        if (item := self.languages.currentItem()) is not None:
            self.languages.scrollToItem(
                item, QAbstractItemView.ScrollHint.PositionAtCenter
            )
        single_shot_weak(0, self, LanguagePicker._fit)

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        self._fit()

    def _fit(self) -> None:
        if self._fitting:
            return
        self._fitting = True
        try:
            ideal = self.at_text_size(LIST_IDEAL_HEIGHT_PX)
            fitted = form.fit_body_to_screen(
                self,
                self.languages,
                WINDOW_FRAME,
                lambda room: max(1, min(ideal, room)),
            )
        finally:
            self._fitting = False
        if fitted:
            self.keep_on_screen()
