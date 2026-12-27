"""Languages, a page of the main window:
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
  each saying its dictionary tier and size where known (none pinned on top);
- **leftover dictionaries** folded into quiet one-line rows with Remove;
- **quiet links** to Settings, Words and Account.

The page shows language choices; the app connects them to settings, the
shared caption look (`LookView`), and the level picker. Holds no words or
caption text.
"""

from collections.abc import Callable, Sequence
from dataclasses import replace

from PySide6.QtCore import QEvent, QSignalBlocker, Qt, Signal, SignalInstance
from PySide6.QtGui import QShowEvent
from PySide6.QtWidgets import (
    QApplication,
    QHBoxLayout,
    QWidget,
)

from polyglotic_desktop.core.learning.languages import (
    LearningLanguages,
    Tier,
    tier_of,
)
from polyglotic_desktop.core.listening.display import (
    JapaneseReading,
)
from polyglotic_desktop.os_words import pc_or_mac
from polyglotic_desktop.ui_next.home import OneClick, Page
from polyglotic_desktop.ui_next.kit import style
from polyglotic_desktop.ui_next.kit.controls import (
    Card,
    Combo,
    Flow,
    focus_kept,
    label,
)
from polyglotic_desktop.ui_next.kit.form import column, follow, named, note
from polyglotic_desktop.ui_next.kit.languages import in_sentence, learned_name
from polyglotic_desktop.ui_next.kit.list_chrome import action_button
from polyglotic_desktop.ui_next.kit.toast import show_toast
from polyglotic_desktop.ui_next.learning_parts.helpers import (
    ACTIONS_CELL_WIDTH,
    DICTIONARY_CELL_WIDTH,
    READINGS_CELL_WIDTH,
    dictionary_status,
    learnable,
    level_text,
    reset_question,
    tier_name,
    what_it_gives,
)
from polyglotic_desktop.ui_next.learning_parts.language_card import (
    LanguageCardView,
)
from polyglotic_desktop.ui_next.pack_row import size_text
from polyglotic_desktop.ui_next.views.caption_window import CaptionLook
from polyglotic_desktop.ui_next.views.learning import (
    InstalledPackLine,
    LanguageCard,
    PackKnown,
    PackLine,
    next_japanese_reading,
    offered,
    pack_known,
    remembered_japanese_reading,
)
from polyglotic_desktop.ui_next.views.list_selection import UNDO_TOAST_SEC
from polyglotic_desktop.ui_next.views.panels import LookView

__all__ = [
    "LanguageCardView",
    "LearningPage",
    "dictionary_status",
    "learnable",
    "level_text",
    "reset_question",
    "tier_name",
    "what_it_gives",
]


def _tr(text: str) -> str:
    return QApplication.translate("Learning", text)


class LearningPage(Page):
    """What you're learning and how."""

    level_wanted = Signal(str, int)
    """A level chosen in an open language's level list: its code, and about
    how many of the most common words are known."""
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
    """A language's "Mark known": its code, and the first so many words."""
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
        follow(self, self.look.subscribe, self._refresh_readings)
        self.pack_line: Callable[[str], PackLine | None] = lambda _: None
        """A basic language's pack as `main` knows it, learned or not: what
        "Add a language" may say of it (None if unknown)."""
        intro = label(
            _tr("Captions and translation work in every language without adding it."),
            "PageSubtitle",
            wrap=True,
        )
        self.content.addWidget(intro)

        self.cards_column = named(QWidget(), "learning.languages")
        self.cards_layout = column(self.cards_column, spacing=10)
        self.content.addWidget(self.cards_column)
        self.cards: list[LanguageCardView] = []

        another = named(Card(), wordsPanel=True)
        another.column.setContentsMargins(16, 10, 16, 10)
        another.column.setSpacing(6)
        row = Flow()  # the button under the list where it's narrow
        self.choices = named(Combo(), "learning.another", _tr("Add a language"))
        # none chosen until the learner picks: the list is by name, and its
        # first language isn't a suggestion
        self.choices.setPlaceholderText(_tr("Choose a language"))
        self.choices.currentIndexChanged.connect(self._chosen)
        row.add_widget(self.choices, 1)
        self.add = action_button(_tr("Add a language"), "learning.add", wrap=True)
        # a double-click's second click is let go: after the first, the list
        # moves on to the next language, and the second added that one too
        self._add_once = OneClick()
        self._add_once.watch(self.add)
        self.add.clicked.connect(lambda: self._add_once(self._add))
        row.addWidget(self.add)
        another.add(row)
        self.chosen_gives = note(hidden=True)
        another.add(self.chosen_gives)
        self.another = another
        self.content.addWidget(another)

        # Leftover dictionaries on this device folded into quiet lines.
        self.installed = named(
            QWidget(),
            "learning.installed",
            pc_or_mac(_tr("Dictionaries on this PC"), _tr("Dictionaries on this Mac")),
        )
        self.installed_rows = column(self.installed, margins=(14, 0, 14, 0), spacing=4)
        self._installed_shown: tuple[InstalledPackLine, ...] = ()
        self.content.addWidget(self.installed)
        self.installed.hide()

        links = Flow(spacing=12, line_spacing=4)
        self.settings_link, self.words_link, self.account_link = (
            action_button(
                QApplication.translate("MainWindow", text),
                name,
                kind="ghost",
                wrap=True,
                clicked=sig,
            )
            for text, name, sig in (
                ("Settings", "learning.settings", self.settings_wanted),
                ("Library", "learning.words", self.words_wanted),
                ("Account", "learning.account", self.account_wanted),
            )
        )
        for link in (self.settings_link, self.words_link, self.account_link):
            links.addWidget(link)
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
        # down to its middle as each old card hid in turn
        self.cards_column.setUpdatesEnabled(False)
        try:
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
                    self._connect_card(view, card.code)
                    self.cards.append(view)
            self._align_cells()
            self._show_choices()
        finally:
            self.cards_column.setUpdatesEnabled(True)

    def _connect_card(self, view: LanguageCardView, code: str) -> None:
        pack, read, read_cfg = view.pack, view.readings, view.readings_settings
        sw, stop = view.switch, view.stop
        bindings: tuple[tuple[SignalInstance | None, Callable[..., object]], ...] = (
            (pack.wanted if pack else None, self.pack_wanted.emit),
            (view.level_chosen, lambda n: self.level_wanted.emit(code, n)),
            (
                read.toggled if read else None,
                lambda on: self._toggle_readings(code, on),
            ),
            (
                read_cfg.triggered if read_cfg else None,
                lambda _=False: self.readings_wanted.emit(code),
            ),
            (view.first_known_wanted, lambda n: self.first_known_wanted.emit(code, n)),
            (view.undo_known_wanted, lambda: self.undo_known_wanted.emit(code)),
            (view.reset_known_wanted, lambda: self.reset_known_wanted.emit(code)),
            (
                sw.triggered if sw else None,
                lambda _=False: self._wanted(self.languages.switched_to(code)),
            ),
            (
                stop.clicked if stop else None,
                lambda _=False: self._wanted(self.languages.stopped(code)),
            ),
        )
        for signal, slot in bindings:
            if signal is not None:
                signal.connect(slot)

    def _align_cells(self) -> None:
        """Align the five cells vertically across every language card."""
        if not self.cards:
            return
        read_w = style.px(READINGS_CELL_WIDTH)
        for card in self.cards:
            if card.readings is not None:
                read_w = card.cells[3].wanted_width()
                break
        act_w = style.px(ACTIONS_CELL_WIDTH)
        seen_stop = False
        for card in self.cards:
            if card.stop is not None:
                act_w = max(act_w, card.cells[4].wanted_width())
                seen_stop = True
                break
        if not seen_stop:
            act_w = max(act_w, self.cards[0].cells[4].wanted_width())
        widths = (
            max(card.cells[0].wanted_width() for card in self.cards),
            max(card.cells[1].wanted_width() for card in self.cards),
            style.px(DICTIONARY_CELL_WIDTH),
            read_w,
            act_w,
        )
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
        # a Remove's keyboard not handed on to Account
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
                remove = action_button(
                    _tr("Remove"),
                    f"learning.{pack.code}.pack_remove",
                    kind="quiet",
                    wrap=True,
                )
                remove.clicked.connect(
                    lambda _=False, c=pack.code: self.pack_wanted.emit(c, "remove")
                )
                remove.setParent(row)
                line.addWidget(remove)
                self.installed_rows.addWidget(row)

    def _known(self, code: str) -> PackKnown | None:
        """Whether a basic language's pack can be had, as `main` knows it."""
        if tier_of(code) is not Tier.BASIC:
            return None
        return pack_known(self.pack_line(code))

    def _show_choices(self) -> None:
        """Add a language: those not learned, by name, each named with its
        tier and any known size. "No dictionary yet" means no pack is offered. The
        open list stays in place while its items agree."""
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
            with QSignalBlocker(self.choices):
                wanted = self.choices.currentData()
                self.choices.clear()
                for text, code in items:
                    self.choices.addItem(text, code)
                self.choices.setCurrentIndex(self.choices.findData(wanted))  # -1: none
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
