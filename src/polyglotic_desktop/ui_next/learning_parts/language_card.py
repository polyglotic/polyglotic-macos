"""Compact five-cell LanguageCardView widget for the Learning page."""

from __future__ import annotations

from typing import TYPE_CHECKING

from PySide6.QtCore import QEvent, Qt, Signal
from PySide6.QtGui import QAction, QActionGroup
from PySide6.QtWidgets import (
    QApplication,
    QHBoxLayout,
    QMenu,
    QMessageBox,
    QSpinBox,
    QWidget,
)

from polyglotic_desktop.core.learning.first_known import MOST_KNOWN
from polyglotic_desktop.core.learning.languages import Tier
from polyglotic_desktop.core.listening.display import READING_LANGUAGES
from polyglotic_desktop.ui_next.explain import InfoButton, tip_control
from polyglotic_desktop.ui_next.kit.controls import (
    Card,
    Combo,
    Flow,
    SwitchButton,
    label,
)
from polyglotic_desktop.ui_next.kit.form import column, fill, named, note
from polyglotic_desktop.ui_next.kit.languages import in_sentence, learned_name
from polyglotic_desktop.ui_next.kit.list_chrome import action_button
from polyglotic_desktop.ui_next.learning_parts.helpers import (
    ACTIONS_CELL_WIDTH,
    DICTIONARY_CELL_WIDTH,
    LANGUAGE_CELL_WIDTH,
    LEVEL_CELL_WIDTH,
    READINGS_CELL_WIDTH,
    _CardCell,
    _count,
    _ended,
    _reading_tip,
    dictionary_status,
    level_text,
    what_it_gives,
)
from polyglotic_desktop.ui_next.level_picker import choice_text
from polyglotic_desktop.ui_next.pack_row import PackRow, size_text
from polyglotic_desktop.ui_next.views.caption_window import CaptionLook
from polyglotic_desktop.ui_next.views.learning import (
    LanguageCard,
    PackLine,
    QuickMarksLine,
    readings_on,
)

if TYPE_CHECKING:
    from PySide6.QtWidgets import QComboBox, QLabel, QLayout, QPushButton, QVBoxLayout


def _tr(text: str) -> str:
    return QApplication.translate("Learning", text)


def _trn(text: str, n: int) -> str:
    return QApplication.translate("Learning", text, None, n)


class LanguageCardView(Card):
    """One language's compact five-cell card (`views.learning.LanguageCard`)."""

    first_known_wanted = Signal(int)
    level_chosen = Signal(int)
    undo_known_wanted = Signal()
    reset_known_wanted = Signal()

    def __init__(
        self,
        card: LanguageCard,
        running: str | None,
        look: CaptionLook | None = None,
    ) -> None:
        name = learned_name(card.code)
        super().__init__(name)
        named(self, "Card", name, wordsPanel=True, learningCard=True)
        self.code = card.code
        self.column.setContentsMargins(14, 12, 14, 12)
        self.column.setSpacing(10)
        assert self.title is not None
        self.column.removeWidget(self.title)

        # Cell 1: language title and Main pill badge
        identity = Flow(spacing=6, line_spacing=2)
        identity.addWidget(self.title)
        if card.main:
            badge = named(label(_tr("Main"), copyable=False), collectionBadge="accent")
            badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
            badge.setToolTip(
                _tr(
                    "Your primary learning language — shown first in Home and "
                    "Library. Switch it from another language's menu."
                )
            )
            identity.addWidget(badge)
            identity.setAlignment(badge, Qt.AlignmentFlag.AlignVCenter)
        self.language_cell = _CardCell(LANGUAGE_CELL_WIDTH, identity, parent=self)

        # Cell 2: level, Change/Set it, and unparented ⓘ (lazy level menu)
        self.change_level: QPushButton | None = None
        self.level_info: InfoButton | None = None
        self.levels: QMenu | None = None
        self._level_choices, self._level_at = card.levels, card.level_at
        self.level_cell = self._build_level_cell(card, name)

        # Cell 3: dictionary title + recorded/pack status
        self.gives = label(
            dictionary_status(card.code, card.tier, card.no_pack_yet),
            "RowTitle",
            wrap=True,
        )
        tip_control(
            self.gives,
            what_it_gives(card.code, card.tier, card.pack_here, card.pack_known),
        )
        self.recorded: QLabel | None = None
        if card.recorded_size:
            self.recorded = note(
                _tr("Its commonest words are recorded ({size}).").format(
                    size=size_text(card.recorded_size)
                ),
                f"learning.{card.code}.recorded",
            )
            tip_control(self.recorded, card.recorded_credits)
        self.pack: PackRow | None = None
        if card.pack is not None:
            self.pack = PackRow(card.code, self)
            self.pack.show_line(card.pack)
        self.dictionary_cell = _CardCell(
            DICTIONARY_CELL_WIDTH, self.gives, self.recorded, self.pack, parent=self
        )

        # Cell 4: inline Readings switch (right-aligned next to actions)
        self.readings: SwitchButton | None = None
        if card.code in READING_LANGUAGES:
            self.readings = named(
                SwitchButton(self),
                f"learning.{card.code}.readings",
                in_sentence(_tr("Readings for {language}"), language=name),
            )
            self.readings.setText(QApplication.translate("Panels", "Readings"))
            self.show_readings(look or CaptionLook())
        self.readings_cell = _CardCell(
            READINGS_CELL_WIDTH,
            self.readings,
            parent=self,
            horizontal=True,
            right=True,
            fit_contents=True,
        )

        # Cell 5: actions (Remove + ⋯ menu)
        self.quick, self._recorded_credits = card.quick, card.recorded_credits
        self.first: QComboBox | None = None
        self.first_number: QSpinBox | None = None
        self.mark_known: QPushButton | None = None
        self.undo_known: QPushButton | None = None
        self.reset_known: QPushButton | None = None
        self.switch: QAction | None = None
        self.stop: QPushButton | None = None
        self.bulk: QAction | None = None
        self.bulk_panel: QWidget | None = None
        self.readings_settings: QAction | None = None
        self.remove_dictionary: QAction | None = None
        self.actions_cell = self._build_actions_cell(card, name)

        self.cells = (
            self.language_cell, self.level_cell, self.dictionary_cell,
            self.readings_cell, self.actions_cell,
        )  # fmt: skip
        self.row = Flow(spacing=8, line_spacing=6)
        for cell in self.cells:
            self.row.add_widget(cell, 1 if cell is self.dictionary_cell else 0)
            self.row.setAlignment(cell, Qt.AlignmentFlag.AlignTop)
        self.add(self.row)
        self._build_menu(card, name)

    def _build_actions_cell(self, card: LanguageCard, name: str) -> _CardCell:
        if not card.main:
            self.stop = named(
                action_button(
                    _tr("Remove"), f"learning.{card.code}.stop", kind="quiet", wrap=True
                ),
                spoken=in_sentence(_tr("Stop learning {language}"), language=name),
            )
            tip_control(self.stop, _tr("Keeps its words; delete them on Account"))
        self.more = named(
            action_button("⋯", f"learning.{card.code}.more", kind="quiet", wrap=True),
            spoken=in_sentence(_tr("More options for {language}"), language=name),
        )
        return _CardCell(
            ACTIONS_CELL_WIDTH, self.stop, self.more,
            parent=self, spacing=2, horizontal=True, right=True, fit_contents=True,
        )  # fmt: skip

    def _build_level_cell(self, card: LanguageCard, name: str) -> _CardCell:
        items: list[QWidget | QLayout | None] = []
        if card.level is not None:
            items.append(
                named(
                    label(level_text(card.level), wrap=True),
                    f"learning.{card.code}.level",
                )
            )
            if card.can_change_level:
                self.change_level = named(
                    action_button(
                        _tr("Change") if card.level.picked else _tr("Set it"),
                        f"learning.{card.code}.change_level",
                        kind="small",
                        wrap=True,
                        clicked=self._show_levels,
                    ),
                    spoken=_tr("Change your level"),
                )
                # No parent so Tab follows Change, then info inside the cell.
                self.level_info = InfoButton(
                    _tr(
                        "Words at or below your level count as known, and the "
                        "next ones are pointed out. Nothing is tested: you can "
                        "mark any word yourself."
                    ),
                    f"learning.{card.code}.level_info",
                    accessible_name=_tr("More about this"),
                )
                row = fill(QHBoxLayout(), self.change_level, self.level_info, 1)
                row.setContentsMargins(0, 0, 0, 0)
                row.setSpacing(4)
                items.append(row)
            elif card.tier is Tier.FULL:
                items.append(
                    note(
                        in_sentence(
                            _tr("You can change it while {language} is in use."),
                            language=name,
                        )
                    )
                )
        elif card.tier is Tier.BASIC and not card.pack_here and not card.no_pack_yet:
            items.append(note(_tr("Download dictionary first")))
        return _CardCell(LEVEL_CELL_WIDTH, *items, parent=self)

    def _build_menu(self, card: LanguageCard, name: str) -> None:
        self._menu: QMenu | None = None
        self._menu_actions: list[QAction] = []
        self.more.clicked.connect(
            lambda: self.menu.popup(
                self.more.mapToGlobal(self.more.rect().bottomLeft())
            )
        )

        def add_action(text: str, suffix: str) -> QAction:
            action = QAction(text, self)
            action.setObjectName(f"learning.{card.code}.{suffix}")
            self._menu_actions.append(action)
            return action

        if card.can_switch:
            self.switch = add_action(
                in_sentence(_tr("Make {language} your main language"), language=name),
                "switch",
            )
            self.switch.setToolTip(_tr("Takes effect when Polyglotic next starts"))
        if card.quick is not None and card.can_change_level:
            self.bulk = add_action(_tr("Mark common words as known"), "common_words")
            self.bulk.setCheckable(True)
            panel = named(QWidget(self), f"learning.{card.code}.common_words_panel")
            self.bulk_panel = panel
            panel.hide()
            self.add(panel)
            self.bulk.toggled.connect(self._toggle_quick_marks)
        if card.code in READING_LANGUAGES:
            self.readings_settings = add_action(
                _tr("Reading options…"), "readings_settings"
            )
        self.about = add_action(_tr("About this dictionary"), "dictionary_credits")
        self.about.triggered.connect(self._show_credits)
        pack = self.pack
        if pack is not None:
            self.remove_dictionary = add_action(
                _tr("Remove only its dictionary"), "pack_remove"
            )
            self.remove_dictionary.triggered.connect(
                lambda: pack.wanted.emit(self.code, "remove")
            )
        self._dictionary_actions()

    @property
    def menu(self) -> QMenu:
        """Lazy overflow menu built on first open so twelve cards stay fast."""
        if self._menu is None:
            menu = QMenu(self.more)
            menu.setToolTipsVisible(True)
            for action in self._menu_actions:
                menu.addAction(action)
            self._menu = menu
        return self._menu

    def level_list(self) -> QMenu:
        """Lazy level menu built on first open so twelve cards stay fast."""
        if self.levels is not None:
            return self.levels
        menu = QMenu(self.change_level or self)
        menu.setObjectName(f"learning.{self.code}.levels")
        group = QActionGroup(menu)
        for n, choice in enumerate(self._level_choices):
            action = menu.addAction(choice_text(choice))
            action.setObjectName(f"learning.{self.code}.level.{choice.known}")
            action.setCheckable(True)
            action.setChecked(n == self._level_at)
            group.addAction(action)
            action.triggered.connect(
                lambda _=False, known=choice.known: self.level_chosen.emit(known)
            )
        if self.bulk is not None:
            menu.addSeparator()
            first = menu.addAction(_tr("Mark the first … words as known"))
            first.setObjectName(f"learning.{self.code}.level.first_known")
            first.triggered.connect(self._open_quick_marks)
        self.levels = menu
        return menu

    def _show_levels(self) -> None:
        if self.change_level is not None:
            at = self.change_level.mapToGlobal(self.change_level.rect().bottomLeft())
            self.level_list().popup(at)

    def _open_quick_marks(self) -> None:
        if self.bulk is None:
            return
        self.bulk.setChecked(True)
        if self.first is not None:
            self.first.setFocus(Qt.FocusReason.OtherFocusReason)

    def _toggle_quick_marks(self, opened: bool) -> None:
        panel, quick = self.bulk_panel, self.quick
        assert panel is not None and quick is not None
        if opened and panel.layout() is None:
            self._quick_marks(quick, column(panel, spacing=8))
        panel.setVisible(opened)

    def show_readings(self, look: CaptionLook) -> None:
        if self.readings is None:
            return
        self.readings.set_quietly(readings_on(look, self.code))
        if tip := _reading_tip(self.code, look):
            tip_control(self.readings, tip)

    def _dictionary_details(self) -> str:
        line = self.pack.line if self.pack is not None else None
        if line is None:
            return self._recorded_credits
        if not line.installed:
            return line.credits
        ver = _tr("Version {version}").format(version=line.installed_version)
        return "\n\n".join(filter(None, (ver, line.credits)))

    def _show_credits(self) -> None:
        box = QMessageBox(self)
        box.setWindowTitle(self.about.text())
        box.setTextFormat(Qt.TextFormat.PlainText)
        box.setText(self._dictionary_details())
        box.exec()

    def _dictionary_actions(self) -> None:
        self.about.setVisible(bool(self._dictionary_details()))
        if self.remove_dictionary is not None and self.pack is not None:
            line = self.pack.line
            self.remove_dictionary.setVisible(line is not None and line.installed)
        self.more.setVisible(any(action.isVisible() for action in self._menu_actions))

    def show_pack(self, line: PackLine) -> None:
        if self.pack is not None and line != self.pack.line:
            self.pack.show_line(line)
            self._dictionary_actions()
            self.invalidate_flows()

    def changeEvent(self, event: QEvent) -> None:
        super().changeEvent(event)
        if event.type() in (QEvent.Type.StyleChange, QEvent.Type.FontChange):
            self.invalidate_flows()

    def invalidate_flows(self) -> None:
        for flow in self.findChildren(Flow):
            flow.invalidate()

    def _quick_marks(self, quick: QuickMarksLine, layout: QVBoxLayout) -> None:
        """Lazy bulk 'Mark common words as known' panel."""
        code = self.code
        first = named(
            Combo(),
            f"learning.{code}.first_known",
            _tr("How many of the most common words"),
        )
        for n in quick.choices:
            first.addItem(_tr("The first {count}").format(count=_count(n)), n)
        first.addItem(_tr("Another number…"), 0)
        first.activated.connect(lambda _: self._first_chosen())
        number = named(
            QSpinBox(),
            f"learning.{code}.first_number",
            _tr("How many of the most common words"),
        )
        number.setRange(1, MOST_KNOWN)
        number.setSingleStep(500)
        number.setGroupSeparatorShown(True)
        number.setValue(min(MOST_KNOWN, max(1000, (quick.known or 0) + 1000)))
        number.valueChanged.connect(lambda _: self._first_chosen())
        mark = action_button(
            _tr("Mark known"),
            f"learning.{code}.mark_known",
            wrap=True,
            clicked=self._mark_known,
        )
        controls = QWidget()
        line = Flow(controls, spacing=8)
        for widget in (first, number, mark):
            line.addWidget(widget)
        number.hide()
        self.first, self.first_number, self.mark_known = first, number, mark
        layout.addLayout(
            self._row(
                _tr("Mark common words as known"),
                _tr(
                    "Every word up to the number you choose counts as known - your "
                    "level moves there. Words you marked yourself stay as you set them."
                ),
                controls,
            )
        )
        self._first_chosen()
        self.undo_known = self.reset_known = None
        if quick.undo is not None:
            btn = action_button(
                _tr("Undo"),
                f"learning.{code}.undo_known",
                wrap=True,
                clicked=self.undo_known_wanted,
            )
            tip_control(
                btn,
                _tr("Back to: {level}").format(level=_ended(level_text(quick.undo))),
            )
            msg = _trn("About %Ln more word(s) count as known now.", quick.marked)
            layout.addLayout(self._said_with(msg, btn))
            self.undo_known = btn
        if quick.reset is not None:
            btn = action_button(
                _tr("Reset…"),
                f"learning.{code}.reset_known",
                kind="quiet",
                wrap=True,
                clicked=self.reset_known_wanted,
            )
            msg = _tr(
                "Marked in bulk. Reset takes your level back to: {level}."
            ).format(level=_ended(level_text(quick.reset)))
            layout.addLayout(self._said_with(msg, btn))
            self.reset_known = btn

    def _said_with(self, said: str, button: QPushButton) -> Flow:
        line = Flow(spacing=12)
        line.add_widget(label(said, "Faint", wrap=True), 1)
        line.addWidget(button)
        line.setAlignment(button, Qt.AlignmentFlag.AlignTop)
        return line

    def first_known(self) -> int:
        if self.first is None or self.first_number is None:
            return 0
        chosen = self.first.currentData()
        if chosen == 0:
            return self.first_number.value()
        return chosen if isinstance(chosen, int) else 0

    def _first_chosen(self) -> None:
        if self.first is None or self.first_number is None or self.quick is None:
            return
        self.first_number.setVisible(self.first.currentData() == 0)
        if self.mark_known is not None:
            self.mark_known.setEnabled(self.quick.offered(self.first_known()))
        self.invalidate_flows()

    def _mark_known(self) -> None:
        n = self.first_known()
        if self.quick is not None and self.quick.offered(n):
            self.first_known_wanted.emit(n)

    def _row(self, title: str, said: str, control: QWidget) -> Flow:
        line = Flow(spacing=12)
        text = _CardCell(
            DICTIONARY_CELL_WIDTH,
            label(title, "RowTitle", wrap=True),
            label(said, "Faint", wrap=True),
            parent=self,
            spacing=2,
        )
        for widget, stretch in ((text, 1), (control, 0)):
            line.add_widget(widget, stretch)
            line.setAlignment(widget, Qt.AlignmentFlag.AlignTop)
        return line
