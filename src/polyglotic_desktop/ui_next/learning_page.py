"""Languages, a page of the main window (polyglotic-hq 262, 1032 §2, 2867):
what you're learning, your level, each language's dictionary status, and
inline Readings switches in aligned compact cards.

Top to bottom, in the pages' column:
- **One-line introduction**: captions and translation work in every language
  without adding it;
- **a compact card per language being learned** (`views.learning.cards`):
  five aligned cells — language and Main, level (Change opens the level
  list: the levels, then "Mark the first … words as known"; an ⓘ says
  nothing is tested), one-line dictionary status
  (with pack controls), inline Readings switch, and actions (Remove + ⋯
  menu for Make main, Mark common words as known, Reading options, About
  this dictionary, Remove only its dictionary);
- **Add a language** below the cards — every caption language, by name,
  each saying its dictionary tier and size where known (none pinned on top:
  293);
- **leftover dictionaries** folded into quiet one-line rows with Remove;
- **quiet links** to Settings, Words and Account.

The page shows language choices; the app connects them to settings, the
shared caption look (`LookView`), and the level picker. Holds no words or
caption text.
"""

from collections.abc import Callable, Sequence
from dataclasses import replace

from PySide6.QtCore import QEvent, QLocale, QSize, Qt, Signal
from PySide6.QtGui import QAction, QActionGroup, QShowEvent
from PySide6.QtWidgets import (
    QApplication,
    QBoxLayout,
    QComboBox,
    QHBoxLayout,
    QLabel,
    QLayout,
    QMenu,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from polyglotic_desktop.core.learning.first_known import MOST_KNOWN
from polyglotic_desktop.core.learning.languages import (
    LearningLanguages,
    Tier,
    learnable_languages,
    tier_of,
)
from polyglotic_desktop.core.listening.display import (
    READING_LANGUAGES,
    JapaneseReading,
    ReadingSystem,
)
from polyglotic_desktop.core.listening.spoken import SPOKEN_LANGUAGES
from polyglotic_desktop.ui_next import style
from polyglotic_desktop.ui_next.controls import (
    Card,
    Combo,
    Flow,
    SwitchButton,
    WrapButton,
    focus_kept,
    label,
)
from polyglotic_desktop.ui_next.explain import InfoButton, tip_control
from polyglotic_desktop.ui_next.home import OneClick, Page
from polyglotic_desktop.ui_next.languages import in_sentence, learned_name
from polyglotic_desktop.ui_next.level_picker import choice_text
from polyglotic_desktop.ui_next.os_words import pc_or_mac
from polyglotic_desktop.ui_next.pack_row import PackRow, size_text
from polyglotic_desktop.ui_next.toast import show_toast
from polyglotic_desktop.ui_next.views.caption_window import CaptionLook
from polyglotic_desktop.ui_next.views.learning import (
    InstalledPackLine,
    LanguageCard,
    PackKnown,
    PackLine,
    QuickMarksLine,
    next_japanese_reading,
    offered,
    pack_known,
    readings_on,
    remembered_japanese_reading,
)
from polyglotic_desktop.ui_next.views.list_selection import UNDO_TOAST_SEC
from polyglotic_desktop.ui_next.views.panels import LookView
from polyglotic_desktop.ui_next.views.words import LevelLine

LANGUAGE_CELL_WIDTH = 88
"""Base logical width (px at 1.0x text scale, range 84-140) for the language
name and Main cell so every card's columns align vertically."""
LEVEL_CELL_WIDTH = 124
"""Base logical width (px at 1.0x text scale, range 120-190) for the level
cell across language cards."""
DICTIONARY_CELL_WIDTH = 140
"""Base logical width (px at 1.0x text scale, range 120-240) for the
dictionary status cell before expanding with stretch to fill spare row room."""
READINGS_CELL_WIDTH = 88
"""Base logical width (px at 1.0x text scale, range 84-130) for the labelled
Readings switch cell."""
ACTIONS_CELL_WIDTH = 76
"""Base logical width (px at 1.0x text scale, range 72-120) for the Remove
and ⋯ actions cell."""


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
    """What learning `code` gives, by its dictionary's tier - shown under
    "Add a language" (`on_card` False) and as the dictionary cell's tooltip
    (`on_card` True) (polyglotic-hq 248, sections 3.1 and 3.3). A basic
    language's says only what the app knows of its pack (`known`; None:
    nothing): one offered is "once it's downloaded"; none to be had, no
    dictionary yet and what works without one; not known, no promise either
    way - the release may come before any list is published (329's QA, 330)."""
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
    if tier is Tier.BASIC and pack_here:
        # learned with its pack here, it keeps learning data (decision 0175)
        return _tr(
            "From open data, meanings not checked by a person. Lookups, your "
            "level, the words you hear and save, and an Anki deck."
        )
    if tier is Tier.BASIC and (
        known is PackKnown.UNAVAILABLE or (known is PackKnown.NONE_YET and on_card)
    ):
        return _tr(
            "Captions and translation work without one, and a word you look up "
            "says what it is in that line's translation."
        )
    if tier is Tier.BASIC and known is PackKnown.NONE_YET:  # "Here: ..." works
        return in_sentence(
            _tr(
                "There's no {language} dictionary to download yet. Captions and "
                "translation work, and a word you look up says what it is in that "
                "line's translation."
            ),
            language=name,
        )
    if tier is Tier.BASIC and known is PackKnown.CHECKING and not on_card:
        # the list held is old and being checked: not a no from it (425)
        return _tr("Checking the list of dictionaries.")
    if tier is Tier.BASIC and known is not PackKnown.OFFERED and on_card:
        return in_sentence(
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
            ),
            language=name,
        )
    if tier is Tier.BASIC and known is not PackKnown.OFFERED:
        return in_sentence(
            _tr(
                "A basic dictionary from open data (meanings not checked by a "
                "person), if one is ready: its card offers it once you add "
                "{language}. Captions and translation work either way."
            ),
            language=name,
        )
    if tier is Tier.BASIC:  # its pack's row says what it's doing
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
    """Reset's question for quick marks (polyglotic-hq 342): its title,
    and what it changes - how many words, and to what level."""
    return (
        in_sentence(_tr("Reset {language}'s known words?"), language=language),
        _trn(
            "About %Ln word(s) you marked known in bulk will count as unknown again, "
            "and your level goes back to: {level}. Words you marked yourself "
            "stay as you set them.",
            changes,
        ).format(level=_ended(level_text(back_to))),
    )


def _reading_tip(code: str, look: CaptionLook) -> str:
    """Short tooltip naming the configured reading mode for `code`."""
    panels = QApplication.translate
    if code == "zh":
        if look.reading_system is ReadingSystem.ZHUYIN:
            return panels("Panels", "Zhuyin")
        return panels("Panels", "Pinyin")
    if code == "ja":
        return {
            JapaneseReading.KANA: panels("Panels", "Kana"),
            JapaneseReading.ROMAJI: panels("Panels", "Romaji"),
            JapaneseReading.BOTH: panels("Panels", "Both"),
            JapaneseReading.OFF: panels("Panels", "Off"),
        }[look.japanese_reading]
    return ""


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
        self._base_width = base_width
        self._aligned_width = 0
        self._fit_contents = fit_contents
        self._has_items = any(item is not None for item in items)
        self.box: QBoxLayout = QHBoxLayout(self) if horizontal else QVBoxLayout(self)
        self.box.setContentsMargins(0, 0, 0, 0)
        self.box.setSpacing(spacing)
        if horizontal and right:
            self.box.addStretch(1)
        for item in items:
            if isinstance(item, QWidget):
                self.box.addWidget(item)
            elif item is not None:
                self.box.addLayout(item)
        if horizontal and not right:
            self.box.addStretch(1)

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
        target = self._aligned_width or style.px(self._base_width)
        width = max(least.width(), target)
        height = self.heightForWidth(width) if self.hasHeightForWidth() else -1
        return QSize(
            width, max(height if height >= 0 else hint.height(), least.height())
        )


class LanguageCardView(Card):
    """One language's compact five-cell card (`views.learning.LanguageCard`)."""

    first_known_wanted = Signal(int)
    """"Mark known": the first so many words, known (342)."""
    level_chosen = Signal(int)
    """A level in the level list: about so many words known (1032 §2)."""
    undo_known_wanted = Signal()
    reset_known_wanted = Signal()
    """"Reset...": `main` asks first, saying how many words it changes."""

    def __init__(
        self,
        card: LanguageCard,
        running: str | None,
        look: CaptionLook | None = None,
    ) -> None:
        name = learned_name(card.code)
        super().__init__(name)
        self.setObjectName("Card")
        self.code = card.code
        self.setAccessibleName(name)
        self.column.setContentsMargins(14, 10, 14, 10)
        self.column.setSpacing(8)
        assert self.title is not None
        self.column.removeWidget(self.title)

        # Cell 1: language and Main
        identity = Flow(spacing=6, line_spacing=2)
        identity.addWidget(self.title)
        if card.main:
            identity.addWidget(label(_tr("Main"), "Dim"))
        self.language_cell = _CardCell(LANGUAGE_CELL_WIDTH, identity, parent=self)

        # Cell 2: level, Change for its list, and an ⓘ
        self.change_level: QPushButton | None = None
        self.level_info: InfoButton | None = None
        self.levels: QMenu | None = None
        """The level list, made when Change first opens it."""
        self._level_choices, self._level_at = card.levels, card.level_at
        level_items: list[QWidget | QLayout | None] = []
        if card.level is not None:
            level = label(level_text(card.level), wrap=True)
            level.setObjectName(f"learning.{card.code}.level")
            level_items.append(level)
            if card.can_change_level:
                self.change_level = _button(
                    _tr("Change") if card.level.picked else _tr("Set it"),
                    f"learning.{card.code}.change_level",
                )
                self.change_level.setAccessibleName(_tr("Change your level"))
                self.change_level.setProperty("kind", "small")
                self.change_level.clicked.connect(self._show_levels)
                self.level_info = InfoButton(
                    _tr(
                        "Words at or below your level count as known, and the "
                        "next ones are pointed out. Nothing is tested: you can "
                        "mark any word yourself."
                    ),
                    f"learning.{card.code}.level_info",
                    accessible_name=_tr("More about this"),
                )  # no parent: the cell takes it after Change, so Tab goes
                # Change, then ⓘ (the focus chain follows the cell's children)
                btn_row = QHBoxLayout()
                btn_row.setContentsMargins(0, 0, 0, 0)
                btn_row.setSpacing(4)
                btn_row.addWidget(self.change_level)
                btn_row.addWidget(self.level_info)
                btn_row.addStretch(1)
                level_items.append(btn_row)
            elif card.tier is Tier.FULL:
                level_items.append(
                    label(
                        in_sentence(
                            _tr("You can change it while {language} is in use."),
                            language=name,
                        ),
                        "Faint",
                        wrap=True,
                    )
                )
        self.level_cell = _CardCell(LEVEL_CELL_WIDTH, *level_items, parent=self)

        # Cell 3: one-line dictionary status + pack controls
        self.gives = label(
            dictionary_status(card.code, card.tier, card.no_pack_yet),
            "Faint",
            wrap=True,
        )
        tip_control(
            self.gives,
            what_it_gives(card.code, card.tier, card.pack_here, card.pack_known),
        )
        self.recorded: QLabel | None = None
        if card.recorded_size:  # a full dictionary's recorded words (0197)
            recorded_text = _tr("Its commonest words are recorded ({size}).").format(
                size=size_text(card.recorded_size)
            )
            self.recorded = label(recorded_text, "Faint", wrap=True)
            self.recorded.setObjectName(f"learning.{card.code}.recorded")
            tip_control(self.recorded, card.recorded_credits)
        self.pack: PackRow | None = None
        if card.pack is not None:
            self.pack = PackRow(card.code, self)
            self.pack.show_line(card.pack)
        self.dictionary_cell = _CardCell(
            DICTIONARY_CELL_WIDTH, self.gives, self.recorded, self.pack, parent=self
        )

        # Cell 4: inline Readings switch
        self.readings: SwitchButton | None = None
        if card.code in READING_LANGUAGES:
            self.readings = SwitchButton(self)
            self.readings.setObjectName(f"learning.{card.code}.readings")
            self.readings.setText(QApplication.translate("Panels", "Readings"))
            self.readings.setAccessibleName(
                in_sentence(_tr("Readings for {language}"), language=name)
            )
            self.show_readings(look or CaptionLook())
        self.readings_cell = _CardCell(
            READINGS_CELL_WIDTH,
            self.readings,
            parent=self,
            horizontal=True,
            fit_contents=True,
        )

        # Cell 5: actions (Remove + ⋯ menu)
        self.first: QComboBox | None = None
        self.first_number: QSpinBox | None = None
        self.mark_known: QPushButton | None = None
        self.undo_known: QPushButton | None = None
        self.reset_known: QPushButton | None = None
        self.quick = card.quick
        self.switch: QAction | None = None
        self.stop: QPushButton | None = None
        self.bulk: QAction | None = None
        self.bulk_panel: QWidget | None = None
        self.readings_settings: QAction | None = None
        self.remove_dictionary: QAction | None = None
        self._recorded_credits = card.recorded_credits

        if not card.main:
            self.stop = _button(_tr("Remove"), f"learning.{card.code}.stop")
            self.stop.setAccessibleName(
                in_sentence(_tr("Stop learning {language}"), language=name)
            )
            self.stop.setProperty("kind", "quiet")
            tip_control(self.stop, _tr("Keeps its words; delete them on Account"))

        self.more = _button("⋯", f"learning.{card.code}.more")
        self.more.setAccessibleName(
            in_sentence(_tr("More options for {language}"), language=name)
        )
        self.more.setProperty("kind", "quiet")
        self.actions_cell = _CardCell(
            ACTIONS_CELL_WIDTH,
            self.stop,
            self.more,
            parent=self,
            spacing=2,
            horizontal=True,
            right=True,
            fit_contents=True,
        )

        self.cells = (
            self.language_cell,
            self.level_cell,
            self.dictionary_cell,
            self.readings_cell,
            self.actions_cell,
        )
        self.row = Flow(spacing=8, line_spacing=6)
        self.row.add_widget(self.language_cell)
        self.row.add_widget(self.level_cell)
        self.row.add_widget(self.dictionary_cell, 1)
        self.row.add_widget(self.readings_cell)
        self.row.add_widget(self.actions_cell)
        for cell in self.cells:
            self.row.setAlignment(cell, Qt.AlignmentFlag.AlignTop)
        self.add(self.row)

        self.menu = QMenu(self.more)
        self.menu.setToolTipsVisible(True)
        self.more.clicked.connect(
            lambda: self.menu.popup(
                self.more.mapToGlobal(self.more.rect().bottomLeft())
            )
        )
        if card.can_switch:
            self.switch = self.menu.addAction(
                in_sentence(_tr("Make {language} your main language"), language=name)
            )
            self.switch.setObjectName(f"learning.{card.code}.switch")
            self.switch.setToolTip(_tr("Takes effect when Polyglotic next starts"))
        if card.quick is not None and card.can_change_level:
            self.bulk = self.menu.addAction(_tr("Mark common words as known"))
            self.bulk.setObjectName(f"learning.{card.code}.common_words")
            self.bulk.setCheckable(True)
            panel = QWidget(self)
            panel.setObjectName(f"learning.{card.code}.common_words_panel")
            self.bulk_panel = panel
            panel.hide()
            self.add(panel)
            self.bulk.toggled.connect(self._toggle_quick_marks)
        if card.code in READING_LANGUAGES:
            self.readings_settings = self.menu.addAction(_tr("Reading options…"))
            self.readings_settings.setObjectName(
                f"learning.{card.code}.readings_settings"
            )
        self.about = self.menu.addAction(
            _tr("About this dictionary"), self._show_credits
        )
        self.about.setObjectName(f"learning.{card.code}.dictionary_credits")
        pack = self.pack
        if pack is not None:
            self.remove_dictionary = self.menu.addAction(
                _tr("Remove only its dictionary")
            )
            self.remove_dictionary.setObjectName(f"learning.{card.code}.pack_remove")
            self.remove_dictionary.triggered.connect(
                lambda: pack.wanted.emit(self.code, "remove")
            )
        self._dictionary_actions()

    def level_list(self) -> QMenu:
        """The level list (1032 §2): the levels, the one now ticked, then
        "Mark the first … words as known" where quick marks are offered.
        Made on its first open: twelve cards' first show stays in budget."""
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
        button = self.change_level
        if button is not None:
            self.level_list().popup(button.mapToGlobal(button.rect().bottomLeft()))

    def _open_quick_marks(self) -> None:
        """The level list's last line: the card's quick marks, open, the
        number to choose focused."""
        if self.bulk is None:
            return
        self.bulk.setChecked(True)
        if self.first is not None:
            self.first.setFocus(Qt.FocusReason.OtherFocusReason)

    def _toggle_quick_marks(self, opened: bool) -> None:
        panel, quick = self.bulk_panel, self.quick
        assert panel is not None and quick is not None
        if opened and panel.layout() is None:
            layout = QVBoxLayout(panel)
            layout.setContentsMargins(0, 0, 0, 0)
            layout.setSpacing(8)
            self._quick_marks(quick, layout)
        panel.setVisible(opened)

    def show_readings(self, look: CaptionLook) -> None:
        """Update the inline Readings switch in place from `look`."""
        if self.readings is None:
            return
        self.readings.set_quietly(readings_on(look, self.code))
        tip = _reading_tip(self.code, look)
        if tip:
            tip_control(self.readings, tip)

    def _dictionary_details(self) -> str:
        line = self.pack.line if self.pack is not None else None
        if line is None:
            return self._recorded_credits
        if not line.installed:
            return line.credits
        version = _tr("Version {version}").format(version=line.installed_version)
        return "\n\n".join(filter(None, (version, line.credits)))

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
        self.more.setVisible(any(action.isVisible() for action in self.menu.actions()))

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
        """ "Mark the most common words known": the first 1,000 to 10,000,
        or a number typed - each moves the known line, so only those past
        it are offered; Undo right after, and Reset back to before the
        first (polyglotic-hq 342)."""
        code = self.code
        first = Combo()
        first.setObjectName(f"learning.{code}.first_known")
        first.setAccessibleName(_tr("How many of the most common words"))
        for n in quick.choices:
            first.addItem(_tr("The first {count}").format(count=_count(n)), n)
        first.addItem(_tr("Another number…"), 0)
        first.activated.connect(lambda _: self._first_chosen())
        number = QSpinBox()
        number.setObjectName(f"learning.{code}.first_number")
        number.setAccessibleName(_tr("How many of the most common words"))
        number.setRange(1, MOST_KNOWN)
        number.setSingleStep(500)
        number.setGroupSeparatorShown(True)
        number.setValue(min(MOST_KNOWN, max(1000, (quick.known or 0) + 1000)))
        number.valueChanged.connect(lambda _: self._first_chosen())
        mark = _button(_tr("Mark known"), f"learning.{code}.mark_known")
        mark.clicked.connect(self._mark_known)
        controls = QWidget()
        line = Flow(controls, spacing=8)
        for widget in (first, number, mark):
            widget.setParent(controls)
            line.addWidget(widget)
        number.hide()  # until "Another number…"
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
        if quick.undo is not None:
            self.undo_known = _button(_tr("Undo"), f"learning.{code}.undo_known")
            tip_control(
                self.undo_known,
                _tr("Back to: {level}").format(level=_ended(level_text(quick.undo))),
            )
            self.undo_known.clicked.connect(self.undo_known_wanted)
            said = _trn("About %Ln more word(s) count as known now.", quick.marked)
            layout.addLayout(self._said_with(said, self.undo_known))
        if quick.reset is not None:
            self.reset_known = _button(_tr("Reset…"), f"learning.{code}.reset_known")
            self.reset_known.setProperty("kind", "quiet")
            self.reset_known.clicked.connect(self.reset_known_wanted)
            said = _tr("Marked in bulk. Reset takes your level back to: {level}.")
            layout.addLayout(
                self._said_with(
                    said.format(level=_ended(level_text(quick.reset))), self.reset_known
                )
            )

    def _said_with(self, said: str, button: QPushButton) -> Flow:
        line = Flow(spacing=12)
        line.add_widget(label(said, "Faint", wrap=True), 1)
        line.addWidget(button)
        line.setAlignment(button, Qt.AlignmentFlag.AlignTop)
        return line

    def first_known(self) -> int:
        """The number chosen to mark known: a quick choice, or the one typed."""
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
        """A titled row: what it is and what it does, its control beside -
        or under them, where there's no room beside (354)."""
        line = Flow(spacing=12)
        text = _CardCell(
            DICTIONARY_CELL_WIDTH,
            label(title, "RowTitle", wrap=True),
            label(said, "Faint", wrap=True),
            parent=self,
            spacing=2,
        )
        line.add_widget(text, 1)
        line.setAlignment(text, Qt.AlignmentFlag.AlignTop)
        line.addWidget(control)
        line.setAlignment(control, Qt.AlignmentFlag.AlignTop)
        return line


class LearningPage(Page):
    """What you're learning and how (polyglotic-hq 262, 1032 §2, 2867)."""

    level_wanted = Signal(str, int)
    """A level chosen in an open language's level list: its code, and about
    how many of the most common words are known (1032 §2)."""
    pack_wanted = Signal(str, str)
    """A language's pack: `download`, `cancel`, `retry`, `anyway`, `update`
    or `remove` (decision 0122)."""
    languages_wanted = Signal(object)
    """The languages being learned, changed (`LearningLanguages`)."""
    readings_wanted = Signal(str)
    settings_wanted = Signal()
    words_wanted = Signal()
    account_wanted = Signal()
    first_known_wanted = Signal(str, int)
    """A language's "Mark known": its code, and the first so many words
    (polyglotic-hq 342)."""
    undo_known_wanted = Signal(str)
    reset_known_wanted = Signal(str)
    shown = Signal()
    """The page came into view."""

    def __init__(self, look: LookView | None = None) -> None:
        super().__init__(QApplication.translate("MainWindow", "Languages"))
        self.content.setSpacing(16)
        self.languages = LearningLanguages()
        self.running: str | None = None
        self._shown: tuple[object, ...] | None = None
        """What `show_learning` was last given: the same again changes nothing."""
        self.look = look if look is not None else LookView(CaptionLook())
        self._japanese_when_on = remembered_japanese_reading(
            self.look.value.japanese_reading, JapaneseReading.BOTH
        )
        stop = self.look.subscribe(self._refresh_readings)
        self.destroyed.connect(lambda *_: stop())
        self.pack_line: Callable[[str], PackLine | None] = lambda _: None
        """A basic language's pack as `main` knows it, learned or not: what
        "Add a language" may say of it (330; None: nothing known)."""
        intro = label(
            _tr("Captions and translation work in every language without adding it."),
            "PageSubtitle",
            wrap=True,
        )
        self.content.addWidget(intro)

        self.cards_column = QWidget()
        self.cards_column.setObjectName("learning.languages")
        self.cards_layout = QVBoxLayout(self.cards_column)
        self.cards_layout.setContentsMargins(0, 0, 0, 0)
        self.cards_layout.setSpacing(8)
        self.content.addWidget(self.cards_column)
        self.cards: list[LanguageCardView] = []

        another = Card()
        another.column.setContentsMargins(14, 8, 14, 8)
        another.column.setSpacing(6)
        row = Flow()  # the button under the list where it's narrow (354)
        self.choices = Combo()
        self.choices.setObjectName("learning.another")
        self.choices.setAccessibleName(_tr("Add a language"))
        # none chosen until the learner picks: the list is by name, and its
        # first language isn't a suggestion (293)
        self.choices.setPlaceholderText(_tr("Choose a language"))
        self.choices.currentIndexChanged.connect(self._chosen)
        row.add_widget(self.choices, 1)
        self.add = _button(_tr("Add a language"), "learning.add")
        # a double-click's second click is let go: after the first, the list
        # moves on to the next language, and the second added that one too
        # (269: Japanese after English)
        self._add_once = OneClick()
        self._add_once.watch(self.add)
        self.add.clicked.connect(lambda: self._add_once(self._add))
        row.addWidget(self.add)
        another.add(row)
        self.chosen_gives = label("", "Faint", wrap=True)
        self.chosen_gives.hide()
        another.add(self.chosen_gives)
        self.another = another
        self.content.addWidget(another)

        # Leftover dictionaries on this device folded into quiet lines (1032 §2).
        self.installed = QWidget()
        self.installed.setObjectName("learning.installed")
        self.installed.setAccessibleName(
            pc_or_mac(_tr("Dictionaries on this PC"), _tr("Dictionaries on this Mac"))
        )
        self.installed_rows = QVBoxLayout(self.installed)
        self.installed_rows.setContentsMargins(14, 0, 14, 0)
        self.installed_rows.setSpacing(4)
        self._installed_shown: tuple[InstalledPackLine, ...] = ()
        self.content.addWidget(self.installed)
        self.installed.hide()

        links = Flow(spacing=12, line_spacing=4)
        self.settings_link = _quiet_link(
            QApplication.translate("MainWindow", "Settings"), "learning.settings"
        )
        self.settings_link.clicked.connect(self.settings_wanted)
        self.words_link = _quiet_link(
            QApplication.translate("MainWindow", "Library"), "learning.words"
        )
        self.words_link.clicked.connect(self.words_wanted)
        self.account_link = _quiet_link(
            QApplication.translate("MainWindow", "Account"), "learning.account"
        )
        self.account_link.clicked.connect(self.account_wanted)
        links.addWidget(self.settings_link)
        links.addWidget(self.words_link)
        links.addWidget(self.account_link)
        self.content.addLayout(links)
        self.content.addStretch(1)
        self._show_choices()

    def set_words_available(self, available: bool) -> None:
        self.words_link.setVisible(available)

    def open_level_list(self, code: str) -> bool:
        for card in self.cards:
            if card.code == code and card.change_level is not None:
                self.ensureWidgetVisible(card)
                card.change_level.setFocus(Qt.FocusReason.OtherFocusReason)
                card._show_levels()
                return True
        return False

    def showEvent(self, event: QShowEvent) -> None:
        super().showEvent(event)
        self.shown.emit()

    # -- what it shows -------------------------------------------------------------------

    def show_learning(
        self,
        languages: LearningLanguages,
        cards: Sequence[LanguageCard],
        running: str | None = None,
    ) -> None:
        """The languages being learned (`cards`, from `views.learning`) and
        the language in use now (`running`). Asked again with the same (any
        setting changed): nothing is rebuilt."""
        packs = {c.code: c.pack for c in cards if c.pack is not None}
        cards = [replace(c, pack=None) for c in cards]  # a pack's line changes in place
        shown = (languages, tuple(cards), running)
        if shown == self._shown:
            for code, line in packs.items():
                self.show_pack(code, line)
            self._show_choices()  # the list may have come: what each offers
            return
        self._shown = shown
        self.languages, self.running = languages, running
        expanded = {
            view.code for view in self.cards if view.bulk and view.bulk.isChecked()
        }
        look = self.look.value
        # the keyboard on the same control, and the page where it was: not run
        # down to its middle as each old card hid in turn (480)
        with focus_kept(self.cards_column):
            for old in self.cards:
                old.hide()
                self.cards_layout.removeWidget(old)
                old.deleteLater()
            self.cards = []
            for n, card in enumerate(cards):
                view = LanguageCardView(
                    replace(card, pack=packs.get(card.code)), running, look
                )
                self.cards_layout.insertWidget(n, view)  # parented before it shows
                if view.bulk is not None and card.code in expanded:
                    view.bulk.setChecked(True)
                if view.pack is not None:
                    view.pack.wanted.connect(self.pack_wanted)
                view.level_chosen.connect(
                    lambda n, c=card.code: self.level_wanted.emit(c, n)
                )
                if view.readings is not None:
                    view.readings.toggled.connect(
                        lambda on, c=card.code: self._toggle_readings(c, on)
                    )
                if view.readings_settings is not None:
                    view.readings_settings.triggered.connect(
                        lambda _=False, c=card.code: self.readings_wanted.emit(c)
                    )
                view.first_known_wanted.connect(
                    lambda n, c=card.code: self.first_known_wanted.emit(c, n)
                )
                view.undo_known_wanted.connect(
                    lambda c=card.code: self.undo_known_wanted.emit(c)
                )
                view.reset_known_wanted.connect(
                    lambda c=card.code: self.reset_known_wanted.emit(c)
                )
                if view.switch is not None:
                    view.switch.triggered.connect(
                        lambda _=False, c=card.code: self._wanted(
                            self.languages.switched_to(c)
                        )
                    )
                if view.stop is not None:
                    view.stop.clicked.connect(
                        lambda _=False, c=card.code: self._wanted(
                            self.languages.stopped(c)
                        )
                    )
                self.cards.append(view)
        self._align_cells()
        self._show_choices()

    def _align_cells(self) -> None:
        """Align the five cells vertically across every language card."""
        if not self.cards:
            return
        widths = [
            max(card.cells[i].wanted_width() for card in self.cards) for i in range(5)
        ]
        widths[2] = style.px(DICTIONARY_CELL_WIDTH)  # Dictionary stretches to fill
        for card in self.cards:
            for cell, width in zip(card.cells, widths, strict=True):
                cell.set_aligned_width(width)
            card.invalidate_flows()

    def changeEvent(self, event: QEvent) -> None:
        super().changeEvent(event)
        if event.type() in (QEvent.Type.StyleChange, QEvent.Type.FontChange):
            self._align_cells()

    def _toggle_readings(self, code: str, on: bool) -> None:
        if code == "ja":
            self._japanese_when_on = remembered_japanese_reading(
                self.look.value.japanese_reading, self._japanese_when_on
            )
            self.look.set_japanese_reading(
                next_japanese_reading(on, self._japanese_when_on)
            )
        else:
            self.look.set_reading_line(code, on)

    def _refresh_readings(self) -> None:
        look = self.look.value
        self._japanese_when_on = remembered_japanese_reading(
            look.japanese_reading, self._japanese_when_on
        )
        for card in self.cards:
            card.show_readings(look)

    def card(self, code: str) -> LanguageCardView | None:
        return next((c for c in self.cards if c.code == code), None)

    def show_removed(self, code: str, undo: Callable[[], None]) -> None:
        show_toast(
            in_sentence(
                _tr("{language} removed. Its words are kept. · Undo"),
                language=learned_name(code),
            ),
            self,
            duration=UNDO_TOAST_SEC.value,
            action=undo,
        )

    def show_pack(self, code: str, line: PackLine) -> None:
        """A language's pack as it is now - its card's row only, nothing
        rebuilt (a download says how far along a few times a second)."""
        card = self.card(code)
        if card is not None:
            card.show_pack(line)

    def show_installed(self, packs: Sequence[InstalledPackLine]) -> None:
        """Installed dictionaries that have no Remove action on their language card."""
        on_cards = {
            card.code
            for card in self.cards
            if card.remove_dictionary is not None and card.remove_dictionary.isVisible()
        }
        packs = tuple(pack for pack in packs if pack.code not in on_cards)
        self.installed.setVisible(bool(packs))
        if packs == self._installed_shown:
            return
        self._installed_shown = packs
        # a Remove's keyboard not handed on to Account (480)
        with focus_kept(self.installed):
            while self.installed_rows.count():
                item = self.installed_rows.takeAt(0)
                widget = item.widget() if item is not None else None
                if widget is not None:
                    widget.hide()
                    widget.deleteLater()
            for pack in packs:
                row = QWidget(self.installed)
                line = QHBoxLayout(row)
                line.setContentsMargins(0, 0, 0, 0)
                line.setSpacing(8)
                said = label(
                    in_sentence(
                        pc_or_mac(
                            _tr("{language} dictionary left on this PC ({size})"),
                            _tr("{language} dictionary left on this Mac ({size})"),
                        ),
                        language=learned_name(pack.code),
                        size=size_text(pack.size),
                    ),
                    "Faint",
                    wrap=True,
                )
                said.setParent(row)
                line.addWidget(said, 1)
                remove = _button(_tr("Remove"), f"learning.{pack.code}.pack_remove")
                remove.setParent(row)
                remove.setProperty("kind", "quiet")
                remove.clicked.connect(
                    lambda _=False, c=pack.code: self.pack_wanted.emit(c, "remove")
                )
                line.addWidget(remove)
                self.installed_rows.addWidget(row)

    def _known(self, code: str) -> PackKnown | None:
        """Whether a basic language's pack can be had, as `main` knows it."""
        if tier_of(code) is not Tier.BASIC:
            return None
        return pack_known(self.pack_line(code))

    def _show_choices(self) -> None:
        """Add a language: those not learned, by name, each named with its
        tier and any known size. "No dictionary yet" means no pack is offered
        (330). The open list stays in place while its items agree."""
        items = []
        for code in offered(self.languages, learnable()):
            tier = tier_of(code)
            pack = self.pack_line(code) if tier is Tier.BASIC else None
            known = pack_known(pack)
            description = tier_name(Tier.NONE if known is PackKnown.NONE_YET else tier)
            if pack is not None and known is PackKnown.OFFERED and not pack.newer_app:
                size = pack.installed_size if pack.installed else pack.size
                if size:
                    description = f"{description} · {size_text(size)}"
            items.append(
                (
                    in_sentence(
                        _tr("{language} - {tier}"),
                        language=learned_name(code),
                        tier=description,
                    ),
                    code,
                )
            )
        there = [
            (self.choices.itemText(n), self.choices.itemData(n))
            for n in range(self.choices.count())
        ]
        if items != there:
            blocked = self.choices.blockSignals(True)
            wanted = self.choices.currentData()
            self.choices.clear()
            for text, code in items:
                self.choices.addItem(text, code)
            self.choices.setCurrentIndex(self.choices.findData(wanted))  # -1: none
            self.choices.blockSignals(blocked)
        self.another.setVisible(self.choices.count() > 0)
        self._chosen()

    def _chosen(self, _index: int = 0) -> None:
        code = self.choices.currentData()
        said = (
            what_it_gives(code, tier_of(code), known=self._known(code), on_card=False)
            if isinstance(code, str)
            else ""
        )
        self.chosen_gives.setText(said)
        self.chosen_gives.setVisible(bool(said))
        self.add.setEnabled(isinstance(code, str))  # nothing to learn yet

    # -- what it asks --------------------------------------------------------------------

    def _add(self) -> None:
        code = self.choices.currentData()
        if isinstance(code, str):
            self._wanted(self.languages.added(code))

    def _wanted(self, languages: LearningLanguages) -> None:
        if languages != self.languages:
            self.languages_wanted.emit(languages)


def _ended(level: str) -> str:
    """A level's line inside a sentence of ours, which ends it itself:
    "Not set yet - ... level." loses its full stop (342)."""
    return level.rstrip(".。")


def _count(n: int) -> str:
    return QLocale().toString(n)


def _button(text: str, name: str) -> QPushButton:
    button = WrapButton(text)
    button.setObjectName(name)
    button.setCursor(Qt.CursorShape.PointingHandCursor)
    return button


def _quiet_link(text: str, name: str) -> QPushButton:
    button = _button(text, name)
    button.setProperty("kind", "ghost")
    return button
