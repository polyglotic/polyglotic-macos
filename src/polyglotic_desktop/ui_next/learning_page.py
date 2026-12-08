"""Learning, a page of the main window (polyglotic-hq 262; 248's IA.md,
sections 3 and 3.6; the user's F19, F29 and F30): what you're learning,
what each language's dictionary can do and your level - each said in words,
not left to guess.

Top to bottom, in the pages' column:
- **Learn another language** - every caption language, by name, each
  saying what it gets (none pinned on top: 293);
- **a card per language being learned** (`views.learning.cards`): its
  dictionary's tier - full, basic or none yet - and what that gives; a
  full dictionary's level, with "Change your level" for each one open
  (and what a level does: words at or below it count as known, nothing
  is tested) - every full language learned is open at once, each keeping
  its own words, one added here opening as it's added (DECISIONS #110,
  decision 0095); the card's menu has "Make X your main language" for
  another full dictionary (Words' first section, Home's; from the next
  start) and the common word controls. "Remove" keeps the words;
- **Words** - saved words, Anki exports and the site's help on importing;
- **Your learning data** - Account's "Delete learning data…", the same
  command.

The page only shows and asks: `main` hands over the cards and the choice,
and turns what's asked (`languages_wanted`, `change_level_wanted`,
`words_wanted`) into the settings and today's level picker. Holds no words
or caption text.
"""

from collections.abc import Callable, Sequence
from dataclasses import replace

from PySide6.QtCore import QEvent, QLocale, QSize, Qt, Signal
from PySide6.QtGui import QAction, QShowEvent
from PySide6.QtWidgets import (
    QApplication,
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
from polyglotic_desktop.core.listening.display import READING_LANGUAGES
from polyglotic_desktop.core.listening.spoken import SPOKEN_LANGUAGES
from polyglotic_desktop.core.shared.papers import HELP_ANKI
from polyglotic_desktop.ui_next import style
from polyglotic_desktop.ui_next.controls import (
    Card,
    Combo,
    Flow,
    WrapButton,
    focus_kept,
    label,
    page_button,
    right_row,
)
from polyglotic_desktop.ui_next.home import OneClick, Page
from polyglotic_desktop.ui_next.languages import in_sentence, learned_name
from polyglotic_desktop.ui_next.os_words import pc_or_mac
from polyglotic_desktop.ui_next.pack_row import PackRow, size_text
from polyglotic_desktop.ui_next.views.learning import (
    InstalledPackLine,
    LanguageCard,
    PackKnown,
    PackLine,
    QuickMarksLine,
    offered,
    pack_known,
)
from polyglotic_desktop.ui_next.views.words import LevelLine

DETAIL_COLUMN_WIDTH = 230
"""Base logical width (px at 1.0x text scale, range 220-320) for each
side-by-side summary column in a language card: fits two columns at default
and Largest widths while wrapping into one full-width column at the narrow
floor."""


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


def what_it_gives(
    code: str,
    tier: Tier,
    pack_here: bool = False,
    known: PackKnown | None = None,
    on_card: bool = True,
) -> str:
    """What learning `code` gives, by its dictionary's tier - the line under
    its name on its card, or under "Learn another language" (`on_card`
    False) (polyglotic-hq 248, sections 3.1 and 3.3). A basic language's
    says only what the app knows of its pack (`known`; None: nothing):
    one offered is "once it's downloaded"; none to be had, no dictionary
    yet and what works without one; not known, no promise either way - the
    release may come before any list is published (329's QA, 330). Word
    the retired introduction modes aren't listed (1036, 1098)."""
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
    if tier is Tier.BASIC and known is PackKnown.NONE_YET and on_card:
        # its tier says "No dictionary yet", its row "isn't ready" with Retry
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
            "About %Ln word(s) you marked known in bulk will count as new again, "
            "and your level goes back to: {level}. Words you marked yourself "
            "stay as you set them.",
            changes,
        ).format(level=_ended(level_text(back_to))),
    )


class _DetailColumn(QWidget):
    """One compact column inside a language card's adaptive summary row."""

    def __init__(
        self,
        *items: QWidget | QLayout | None,
        parent: QWidget | None = None,
        spacing: int = 4,
    ) -> None:
        super().__init__(parent)
        self.column = QVBoxLayout(self)
        self.column.setContentsMargins(0, 0, 0, 0)
        self.column.setSpacing(spacing)
        for item in items:
            if isinstance(item, QWidget):
                self.column.addWidget(item)
            elif item is not None:
                self.column.addLayout(item)

    def sizeHint(self) -> QSize:
        hint, least = super().sizeHint(), self.minimumSizeHint()
        width = max(least.width(), min(hint.width(), style.px(DETAIL_COLUMN_WIDTH)))
        height = self.heightForWidth(width) if self.hasHeightForWidth() else -1
        return QSize(
            width, max(height if height >= 0 else hint.height(), least.height())
        )


class LanguageCardView(Card):
    """One language's card (`views.learning.LanguageCard`)."""

    first_known_wanted = Signal(int)
    """"Mark known": the first so many words, known (342)."""
    undo_known_wanted = Signal()
    reset_known_wanted = Signal()
    """"Reset...": `main` asks first, saying how many words it changes."""

    def __init__(self, card: LanguageCard, running: str | None) -> None:
        name = learned_name(card.code)
        super().__init__(name)
        self.setObjectName("Card")
        self.code = card.code
        self.setAccessibleName(name)
        self.column.setContentsMargins(14, 10, 14, 10)
        self.column.setSpacing(8)
        assert self.title is not None
        heading = Flow(spacing=10, line_spacing=6)
        identity = QHBoxLayout()
        identity.setSpacing(10)
        self.column.removeWidget(self.title)
        identity.addWidget(self.title)
        if card.main:
            identity.addWidget(label(_tr("Main"), "Dim"))
        # no pack in the list held: "No dictionary yet", as it is (330)
        tier = label(tier_name(Tier.NONE if card.no_pack_yet else card.tier), "Dim")
        identity.addWidget(tier)
        heading.add_layout(identity)
        self.column.insertLayout(0, heading)
        said = what_it_gives(card.code, card.tier, card.pack_here, card.pack_known)
        self.gives = label(said, "Faint", wrap=True)  # "Faint": its style's name
        self.recorded: QLabel | None = None
        if card.recorded_size:  # a full dictionary's recorded words (0197)
            recorded_text = _tr("Its commonest words are recorded ({size}).").format(
                size=size_text(card.recorded_size)
            )
            self.recorded = label(recorded_text, "Faint", wrap=True)
            self.recorded.setObjectName(f"learning.{card.code}.recorded")
            self.recorded.setToolTip(card.recorded_credits)

        self.pack: PackRow | None = None
        # a basic language's pack (decision 0122) - with none to be had too:
        # "isn't ready yet", and Retry finds one published since (330)
        if card.pack is not None:
            self.pack = PackRow(card.code, self)
            self.pack.show_line(card.pack)

        self.change_level: QPushButton | None = None
        self.readings: QPushButton | None = None
        if card.code in READING_LANGUAGES:
            self.readings = _button(
                QApplication.translate("Panels", "Readings"),
                f"learning.{card.code}.readings",
            )
        if card.level is not None or self.pack is not None or self.readings is not None:
            details = Flow(spacing=16, line_spacing=8)
            if card.level is not None:
                level_head = Flow(spacing=8, line_spacing=4)
                level_head.addWidget(label(_tr("Your level"), "RowTitle"))
                if card.can_change_level:
                    self.change_level = _button(
                        _tr("Change your level"), f"learning.{card.code}.change_level"
                    )
                    level_head.addWidget(self.change_level)
                level = label(level_text(card.level), wrap=True)
                level.setObjectName(f"learning.{card.code}.level")
                note = None
                if not card.can_change_level and card.tier is Tier.FULL:
                    note = label(
                        in_sentence(
                            _tr("You can change it while {language} is in use."),
                            language=name,
                        ),
                        "Faint",
                        wrap=True,
                    )
                self._column(details, 1, level_head, level, note)
                self._column(details, 1, self.pack, self.gives, self.recorded)
            else:
                self._column(details, 2, self.gives, self.recorded)
                if self.pack is not None:
                    self._column(details, 3, self.pack)
            if self.readings is not None:
                details.addWidget(self.readings)
                details.setAlignment(self.readings, Qt.AlignmentFlag.AlignTop)
            self.add(details)
        else:
            self.add(self.gives)
            if self.recorded is not None:
                self.add(self.recorded)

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
        self.remove_dictionary: QAction | None = None
        self._recorded_credits = card.recorded_credits

        heading.add_stretch(1)
        if not card.main:
            self.stop = _button(_tr("Remove"), f"learning.{card.code}.stop")
            self.stop.setAccessibleName(
                in_sentence(_tr("Stop learning {language}"), language=name)
            )
            self.stop.setProperty("kind", "ghost")
            self.stop.setToolTip(_tr("Keeps its words; delete them on Account"))
            heading.addWidget(self.stop)

        self.more = _button("⋯", f"learning.{card.code}.more")
        self.more.setAccessibleName(
            in_sentence(_tr("More options for {language}"), language=name)
        )
        self.more.setProperty("kind", "ghost")
        heading.addWidget(self.more)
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
            layout = QVBoxLayout(panel)
            layout.setContentsMargins(0, 0, 0, 0)
            layout.setSpacing(8)
            self._quick_marks(card.quick, layout)
            panel.hide()
            self.add(panel)
            self.bulk.toggled.connect(panel.setVisible)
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

    def _credits(self) -> str:
        line = self.pack.line if self.pack is not None else None
        return line.credits if line is not None else self._recorded_credits

    def _show_credits(self) -> None:
        box = QMessageBox(self)
        box.setWindowTitle(self.about.text())
        box.setTextFormat(Qt.TextFormat.PlainText)
        box.setText(self._credits())
        box.exec()

    def _dictionary_actions(self) -> None:
        self.about.setVisible(bool(self._credits()))
        if self.remove_dictionary is not None and self.pack is not None:
            line = self.pack.line
            self.remove_dictionary.setVisible(line is not None and line.installed)
        self.more.setVisible(any(action.isVisible() for action in self.menu.actions()))

    def show_pack(self, line: PackLine) -> None:
        if self.pack is not None and line != self.pack.line:
            self.pack.show_line(line)
            self._dictionary_actions()
            self.invalidate_flows()

    def _column(
        self,
        flow: Flow,
        stretch: int,
        *items: QWidget | QLayout | None,
        spacing: int = 4,
    ) -> _DetailColumn:
        col = _DetailColumn(*items, parent=self, spacing=spacing)
        flow.add_widget(col, stretch)
        flow.setAlignment(col, Qt.AlignmentFlag.AlignTop)
        return col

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
            self.undo_known.setToolTip(
                _tr("Back to: {level}").format(level=_ended(level_text(quick.undo)))
            )
            self.undo_known.clicked.connect(self.undo_known_wanted)
            said = _trn("About %Ln more word(s) count as known now.", quick.marked)
            layout.addLayout(self._said_with(said, self.undo_known))
        if quick.reset is not None:
            self.reset_known = _button(_tr("Reset…"), f"learning.{code}.reset_known")
            self.reset_known.setProperty("kind", "ghost")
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
        self._column(
            line,
            1,
            label(title, "RowTitle", wrap=True),
            label(said, "Faint", wrap=True),
            spacing=2,
        )
        line.addWidget(control)
        line.setAlignment(control, Qt.AlignmentFlag.AlignTop)
        return line


class LearningPage(Page):
    """What you're learning and how (polyglotic-hq 262)."""

    change_level_wanted = Signal(str)
    """An open language's "Change your level" (its code): `main` opens the
    picker."""
    pack_wanted = Signal(str, str)
    """A language's pack: `download`, `cancel`, `retry`, `anyway`, `update`
    or `remove` (decision 0122)."""
    languages_wanted = Signal(object)
    """The languages being learned, changed (`LearningLanguages`)."""
    readings_wanted = Signal(str)
    words_wanted = Signal()
    """"Open Words"."""
    first_known_wanted = Signal(str, int)
    """A language's "Mark known": its code, and the first so many words
    (polyglotic-hq 342)."""
    undo_known_wanted = Signal(str)
    reset_known_wanted = Signal(str)
    shown = Signal()
    """The page came into view: what it shows only while in view (the
    learning load's card) is wanted now."""

    def __init__(self, delete_learning: QAction | None = None) -> None:
        """`delete_learning`: Account's "Delete learning data…" - the same
        command, on both pages."""
        super().__init__(QApplication.translate("MainWindow", "Languages"))
        self.content.setSpacing(20)
        self.languages = LearningLanguages()
        self.running: str | None = None
        self._shown: tuple[object, ...] | None = None
        """What `show_learning` was last given: the same again changes nothing."""
        self.pack_line: Callable[[str], PackLine | None] = lambda _: None
        """A basic language's pack as `main` knows it, learned or not: what
        "Learn another language" may say of it (330; None: nothing known)."""
        intro = label(
            _tr(
                "Choose what you're learning and set your level. Your level "
                "estimates the words you know. Captions and translation "
                "work in every language without these choices."
            ),
            "PageSubtitle",
            wrap=True,
        )
        self.content.addWidget(intro)

        self.cards_column = QWidget()
        self.cards_column.setObjectName("learning.languages")
        self.cards_layout = QVBoxLayout(self.cards_column)
        self.cards_layout.setContentsMargins(0, 0, 0, 0)
        self.cards_layout.setSpacing(12)
        self.content.addWidget(self.cards_column)
        self.cards: list[LanguageCardView] = []
        self.none_yet = Card(
            _tr("Languages you're learning"),
            _tr("None yet. Pick one above for lookups and your level."),
        )
        self.none_yet.hide()
        self.cards_layout.addWidget(self.none_yet)

        another = Card(_tr("Learn another language"))
        row = Flow()  # the button under the list where it's narrow (354)
        self.choices = Combo()
        self.choices.setObjectName("learning.another")
        self.choices.setAccessibleName(_tr("Learn another language"))
        # none chosen until the learner picks: the list is by name, and its
        # first language isn't a suggestion (293)
        self.choices.setPlaceholderText(_tr("Choose a language"))
        self.choices.currentIndexChanged.connect(self._chosen)
        row.add_widget(self.choices, 1)
        self.add = _button(_tr("Add language"), "learning.add")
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
        # "move this to the top of learning section" (the user, 2026-11-25, 960)
        self.content.insertWidget(self.content.indexOf(intro) + 1, another)

        words = Card(
            _tr("Words"),
            _tr(
                "Open Words to manage your deck, saved words and Repeated words. "
                "Each language has its own Anki export."
            ),
        )
        self.open_words = _button(_tr("Open Words"), "learning.open_words")
        self.open_words.clicked.connect(self.words_wanted)
        words.add(
            right_row(
                self.open_words,
                page_button(
                    _tr("How to import into Anki"), HELP_ANKI, "learning.anki_help"
                ),
            )
        )
        self.content.addWidget(words)

        # the packs on this PC (decision 0122): each one's version and size
        self.installed = Card(
            pc_or_mac(_tr("Dictionaries on this PC"), _tr("Dictionaries on this Mac")),
            _tr(
                "These dictionaries are stored on this device. Removing one frees "
                "space and disables its lookups until you download it again."
            ),
        )
        self.installed.setAccessibleName(
            pc_or_mac(_tr("Dictionaries on this PC"), _tr("Dictionaries on this Mac"))
        )
        self.installed_rows = QVBoxLayout()
        self.installed_rows.setSpacing(8)
        self.installed.add(self.installed_rows)
        self._installed_shown: tuple[InstalledPackLine, ...] = ()
        self.content.addWidget(self.installed)
        self.installed.hide()

        data = Card(
            _tr("Your learning data"),
            pc_or_mac(
                _tr(
                    "The words you look up, save and mark are kept on this PC, and on "
                    "our server as dictionary words and times. You can delete them, "
                    "in every language you learn - the same as on Account."
                ),
                _tr(
                    "The words you look up, save and mark are kept on this Mac, and on "
                    "our server as dictionary words and times. You can delete them, in "
                    "every language you learn - the same as on Account."
                ),
            ),
        )
        if delete_learning is not None:
            data.add(right_row(_action_button(delete_learning, data)))
        self.content.addWidget(data)
        self.content.addStretch(1)
        self._show_choices()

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
                    replace(card, pack=packs.get(card.code)), running
                )
                self.cards_layout.insertWidget(n, view)  # parented before it shows
                if view.bulk is not None and card.code in expanded:
                    view.bulk.setChecked(True)
                if view.pack is not None:
                    view.pack.wanted.connect(self.pack_wanted)
                if view.change_level is not None:
                    view.change_level.clicked.connect(
                        lambda _=False, c=card.code: self.change_level_wanted.emit(c)
                    )
                if view.readings is not None:
                    view.readings.clicked.connect(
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
        self.none_yet.setVisible(not cards)
        self._show_choices()

    def card(self, code: str) -> LanguageCardView | None:
        return next((c for c in self.cards if c.code == code), None)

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
        # a Remove's keyboard not handed on to Delete learning data (480)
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
                line.setSpacing(12)
                said = label(
                    in_sentence(
                        _tr("{language}: version {version}, {size}"),
                        language=learned_name(pack.code),
                        version=pack.version,
                        size=size_text(pack.size),
                    ),
                    wrap=True,
                )
                said.setParent(row)
                line.addWidget(said, 1)
                remove = _button(_tr("Remove"), f"learning.{pack.code}.pack_remove")
                remove.setParent(row)
                remove.setProperty("kind", "ghost")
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
        """Learn another language: those not learned, by name, each named
        with its tier and any known size. "No dictionary yet" means no pack
        is offered (330). The open list stays in place while its items agree."""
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


def _action_button(action: QAction, within: QWidget) -> QPushButton:
    """A button showing `action` (Account's): its text, and whether it
    shows and works - as Account's own button follows it.

    A child of `within` from the first: shown with no parent it would open
    as a window of its own until its page took it - 120 ms of the start
    with real windows (polyglotic-hq 314)."""
    button = _button(action.text(), f"learning.{action.objectName()}")
    button.setParent(within)

    def follow() -> None:
        button.setText(action.text())
        button.setVisible(action.isVisible())
        button.setEnabled(action.isEnabled())

    button.clicked.connect(action.trigger)
    action.changed.connect(follow)
    follow()
    return button
