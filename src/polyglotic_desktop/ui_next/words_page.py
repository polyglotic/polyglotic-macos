"""Words, in the new main window - today's Vocabulary, renamed, everything
kept (polyglotic-hq project 109's structure, section 7; 049).

Four tabs replace the former long column: saved sentences, saved words,
repeated words and progress.  A tab applies to every open language.
- **Your level** and Change, plus the summary: words met, coverage, listening;
- **What you've heard** (`heard_card`) - words met, coverage of the last
  7 days, listening time, and the bands (`word_bands`);
- **Repeated words** - unfamiliar words, most heard first, each a
  click from the deck (or known): a few, then Show more in steps
  (polyglotic-hq 250);
- **Your words** - every word met, by status, searchable; a status
  corrected by hand. A few rows (`YOUR_WORDS_ROWS`), then Show all - the
  search finds the rest (polyglotic-hq 250);
- **Saved words** - the categories (rename, recolour, add, delete), the
  words in them (move, remove, "Heard in"; a few rows, `SAVED_WORDS_ROWS`,
  then Show all, polyglotic-hq 258), and **Export to Anki** (a
  CSV, or a deck file; only the words not exported yet, if ticked),
  written on a thread of its own with the buttons busy (polyglotic-hq
  273) - and under it what was written (how many words, and the file's
  full path), or why it couldn't be (`export_said`: the file open in
  another program, the folder read-only; polyglotic-hq project 145); and
  Anki import help, the site's help, in the browser (polyglotic-hq
  250).
- **Saved sentences** (polyglotic-hq 459, `saved_sentences`): what was
  selected in captions and saved, searched in either language, filtered
  by category or saved word; moved or removed.

Every full language learned is open at once, each its own section with
its own level, words, categories and Anki export (DECISIONS #110,
decision 0095). When the main language was changed this run to a full
dictionary not open yet, the page says whose words it shows until the
next start, when it opens (`show_in_use`; polyglotic-hq 299: a learner who
chose English saw Chinese words, unnamed, and "Words don't work for
English").

Clicking a word pins the card every caption window shares (`lookup_card`).
The `word_table` rows look up text only when shown, so a long list costs no
more to open than a short one (109's 10.5; the click and page budgets). They
refresh when Learning changes, immediately while shown and otherwise when
next shown. `main` hands over the learning tools and the card, and opens
today's level picker when asked.
"""

import contextlib
import logging
import threading
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import (
    QT_TRANSLATE_NOOP,
    QDir,
    QEvent,
    QLocale,
    QPoint,
    QRect,
    QSize,
    Qt,
    QTimer,
    Signal,
    Slot,
)
from PySide6.QtGui import (
    QCloseEvent,
    QColor,
    QGuiApplication,
    QHideEvent,
    QKeyEvent,
    QKeySequence,
    QPalette,
    QShortcut,
    QShowEvent,
)
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QHBoxLayout,
    QLineEdit,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QStackedLayout,
    QTabBar,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from polyglotic_desktop.app.settings import SettingsSection
from polyglotic_desktop.core.learning.exposures import ExposureCount
from polyglotic_desktop.core.learning.languages import Tier, tier_of
from polyglotic_desktop.core.learning.lookups import LookupContext
from polyglotic_desktop.core.learning.saved_words import Category, CategoryId
from polyglotic_desktop.core.learning.sentences import SentenceId
from polyglotic_desktop.core.learning.vocabulary import (
    AnkiFormat,
    AnkiWords,
    words_and_sentences,
)
from polyglotic_desktop.core.shared import EntryId, WordStatus
from polyglotic_desktop.core.shared.papers import HELP_ANKI
from polyglotic_desktop.perf import spans
from polyglotic_desktop.ports.history import SessionIndex
from polyglotic_desktop.ports.settings import SettingsStore
from polyglotic_desktop.ui_next import style
from polyglotic_desktop.ui_next.caption_window import to_rect, work_areas
from polyglotic_desktop.ui_next.colour_controls import pick_colour
from polyglotic_desktop.ui_next.controls import (
    Card,
    Combo,
    Flow,
    WrapCheckBox,
    focus_kept,
    label,
    page_button,
    swatch,
)
from polyglotic_desktop.ui_next.heard_card import HeardCard
from polyglotic_desktop.ui_next.home import Page
from polyglotic_desktop.ui_next.languages import in_sentence, learned_name
from polyglotic_desktop.ui_next.line_actions import LineSpeaker
from polyglotic_desktop.ui_next.list_keys import (
    UndoStack,
    handle_words_page_key,
    remove_saved_words_with_undo,
    show_owner_tab,
)
from polyglotic_desktop.ui_next.lookup_card import LookupCard
from polyglotic_desktop.ui_next.main_window import WORDS_COLUMN
from polyglotic_desktop.ui_next.save_folder import SaveFolder
from polyglotic_desktop.ui_next.saved_sentences import SavedSentences
from polyglotic_desktop.ui_next.selection_reading import SelectionReading
from polyglotic_desktop.ui_next.views.lookup import WordAt
from polyglotic_desktop.ui_next.views.placement import area_for
from polyglotic_desktop.ui_next.views.words import (
    KEEP_HEARING_FIRST,
    KEEP_HEARING_STEP,
    MAX_ROWS,
    SAVED_WORDS_ROWS,
    YOUR_WORDS_ROWS,
    LanguageGroup,
    WordRows,
    WordsLearner,
    WordText,
    language_groups,
    level_line,
    word_text,
)
from polyglotic_desktop.ui_next.word_speech import WordSpeech
from polyglotic_desktop.ui_next.word_table import (
    Column,
    Item,
    SelectionBar,
    WordTable,
    status_name,
)

log = logging.getLogger(__name__)
Refresh = Callable[[], None]
Button = QPushButton

KNOWN, DECK, NEW, IGNORE, MOVE, REMOVE = (
    "known", "deck", "new", "ignore", "move", "remove"
)  # fmt: skip
"""What can be done to several words picked at once (342): the keys of the
lists' `SelectionBar`s."""
PICKED_STATUSES = {
    KNOWN: WordStatus.KNOWN,
    DECK: WordStatus.LEARNING,
    NEW: WordStatus.NEW,
    IGNORE: WordStatus.IGNORED,
}

HEARD_EVERY_MS = 1000
"""While captions come in, Words shows the counts again at most this often."""
ANCHOR_LAYOUT_MS = 10  # Let Qt finish a shortened table's layout before anchor repair.

BELOW_FOLD_DELAY_MS = 16
"""Delay before painting a newly opened tab's below-fold cards.

One 60 Hz frame puts their first layout after the tab's first paint without a
perceptible delay.  Lab captures and a learner scrolling the page see the same
content.
"""


def _tr(text: str) -> str:
    return QApplication.translate("Words", text)


def word_note_editor(parent: QWidget, note: str) -> tuple[QDialog, QPlainTextEdit]:
    """Build the note editor shared by Words and its UI-lab state."""
    dialog = QDialog(parent)
    dialog.setObjectName("words.note_editor")
    dialog.setWindowTitle(_tr("Your note"))
    layout = QVBoxLayout(dialog)
    editor = QPlainTextEdit(note, dialog)
    editor.setObjectName("words.note_editor.text")
    editor.setAccessibleName(_tr("Your note"))
    editor.setLineWrapMode(QPlainTextEdit.LineWrapMode.WidgetWidth)
    editor.setMinimumSize(style.px(440), style.px(96))
    layout.addWidget(editor)
    buttons = QDialogButtonBox(
        QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel,
        parent=dialog,
    )
    buttons.accepted.connect(dialog.accept)
    buttons.rejected.connect(dialog.reject)
    layout.addWidget(buttons)
    # Save is Ctrl+Enter, either Enter key; Esc cancels (1903, row 104).
    # Enter alone types a new line in the note.
    for keys in ("Ctrl+Return", "Ctrl+Enter"):
        save = QShortcut(QKeySequence(keys), dialog)
        save.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        save.activated.connect(dialog.accept)
    dialog.setMinimumWidth(style.px(480))
    return dialog, editor


# the level schemes' names (core.lexicon.entries.SCHEMES), translated as
# the page shows them (polyglotic-hq 156)
SCHEME_NAMES = (
    QT_TRANSLATE_NOOP("Words", "HSK 3.0 (2025 exam syllabus)"),
    QT_TRANSLATE_NOOP("Words", "HSK 3.0 (2021 standard)"),
    QT_TRANSLATE_NOOP("Words", "The most common English words"),
)


def _trn(text: str, n: int) -> str:
    """A count's text in the language's form for `n` (decision 0034)."""
    return QApplication.translate("Words", text, None, n)


def export_said(
    count: int | None, name: str, only_new: bool, sentences: int = 0
) -> str:
    """What Export to Anki says once it's done: how many words (`count`)
    and saved sentences went into `name`, or (`count` None) that the file
    couldn't be written."""
    if count is None:
        return _tr(
            "Could not save {name}. Close it if it is open, or choose a folder "
            "you can write to, then try again."
        ).format(name=name)
    if count == 0 and sentences:
        return _trn("%Ln saved sentence(s) written to {name}.", sentences).format(
            name=name
        )
    if count == 0:
        if only_new:
            return _tr(
                "Every word available to export was already exported in this format. "
                "{name} is empty."
            ).format(name=name)
        return _tr(
            "No words to export. Save a word or add one to your deck first. "
            "{name} is empty."
        ).format(name=name)
    said = _trn("%Ln word(s) written to {name}.", count).format(name=name)
    if sentences:
        #: after "12 words written to polyglotic-words.apkg."
        said += " " + _trn("And %Ln saved sentence(s).", sentences)
    return said


def heard_times(count: int) -> str:
    """How often a word was heard, in words: "heard once", "heard 12 times"
    (English's forms are in its translation file)."""
    return _trn("heard %Ln time(s)", count)


def heard_line(heard: ExposureCount) -> str:
    """A saved word's row, in words: how often it was heard, how often
    since it went in the deck, how often the learner said it - each only
    when it happened ("heard 12 times · 3 since it went in your deck · you
    said it once"; "not heard yet"). It said "heard 0 · by you 0 · in deck
    0" (polyglotic-hq 133)."""
    parts = [heard_times(heard.heard) if heard.heard else _tr("not heard yet")]
    if heard.heard_in_deck:
        parts.append(_tr("{n} since added to your deck").format(n=heard.heard_in_deck))
    if heard.heard_by_you:
        parts.append(_trn("you said it %Ln time(s)", heard.heard_by_you))
    return " · ".join(parts)


def words_count(count: int) -> str:
    """A category's words: "1 word", "3 words"."""
    return _trn("%Ln word(s)", count)


def words_level_text(words: int) -> str:
    """A level said in words (polyglotic-hq 323), for Words and Learning."""
    if words <= 0:
        return _tr("No known words yet")
    return _tr("About {count} of the most common words").format(
        count=QLocale().toString(words)
    )


class Field(QLineEdit):
    """A text field whose hint (its placeholder) is in the theme's dim
    colour, which reads on a field: the window's stylesheet would give it
    a fainter one. Set again after every restyle (a theme change)."""

    def __init__(self, name: str, hint: str) -> None:
        super().__init__()
        self.setObjectName(name)
        self.setPlaceholderText(hint)
        self.setAccessibleName(hint)

    def _hint_colour(self) -> None:
        palette = self.palette()
        palette.setColor(
            QPalette.ColorRole.PlaceholderText, QColor(style.current()["TEXT_DIM"])
        )
        self.setPalette(palette)

    def showEvent(self, event: QShowEvent) -> None:
        self._hint_colour()
        super().showEvent(event)

    def changeEvent(self, event: QEvent) -> None:
        super().changeEvent(event)
        if event.type() == QEvent.Type.StyleChange:
            self._hint_colour()


class CategoryRow(QWidget):
    """A category: its colour (click to change), its name (edit to rename),
    how many words, and Delete (while there's another)."""

    def __init__(self, category: Category, count: int, deletable: bool) -> None:
        super().__init__()
        self.category = category
        row = Flow(self, spacing=10)  # Delete under the name where it's narrow
        self.colour = QToolButton()
        self.colour.setObjectName(f"category.color.{category.id}")
        self.colour.setIcon(swatch(category.color, 18))
        self.colour.setToolTip(_tr("Choose colour"))
        self.colour.setAccessibleName(
            _tr("Colour for {name}").format(name=category.name)
        )
        self.colour.setCursor(Qt.CursorShape.PointingHandCursor)
        row.addWidget(self.colour)
        self.name = QLineEdit(category.name)
        self.name.setObjectName(f"category.name.{category.id}")
        self.name.setAccessibleName(_tr("Category name"))
        self.name.setMinimumWidth(style.px(140))
        self.name.setMaximumWidth(style.px(260))
        row.add_widget(self.name, 1)
        row.addWidget(label(words_count(count), "Dim"))
        row.add_stretch(1)
        self.delete = QPushButton(_tr("Delete"))
        self.delete.setObjectName(f"category.delete.{category.id}")
        self.delete.setProperty("kind", "ghost")
        self.delete.setToolTip(_tr("Delete this category and remove its saved words"))
        self.delete.setCursor(Qt.CursorShape.PointingHandCursor)
        row.addWidget(self.delete)
        self.delete.setHidden(not deletable)  # once it has a parent: never a window


class _TabStack(QStackedLayout):
    """Size the scroll column from the active surface, including wrapped text."""

    def sizeHint(self) -> QSize:
        item = self.itemAt(self.currentIndex())
        return item.sizeHint() if item is not None else QSize(0, 0)

    def minimumSize(self) -> QSize:
        item = self.itemAt(self.currentIndex())
        return item.minimumSize() if item is not None else QSize(0, 0)

    def heightForWidth(self, width: int) -> int:
        item = self.itemAt(self.currentIndex())
        return item.heightForWidth(width) if item is not None else -1


class LanguageWords(QWidget):
    """One language's words: the level, what you've heard, words you keep
    hearing, your words, saved words and the export - a column of cards,
    in its section of the page (`WordsPage`)."""

    change_level_wanted = Signal()
    """Change: `main` opens the level picker (today's dialog)."""
    counted = Signal(int)
    """How many words met, at each refresh: the section's heading."""
    export_done = Signal()
    """An export's file is written - or couldn't be - and said."""
    _written = Signal(object)  # an `_Exported`, from the export's own thread

    def __init__(
        self,
        learner: WordsLearner,
        card: LookupCard | None,
        save_folder: SaveFolder | None = None,
        speech: WordSpeech | None = None,
        undo: UndoStack | None = None,
    ) -> None:
        """`save_folder`: where the exports' save dialogs open (none:
        Documents, the last export's folder remembered while it's open)."""
        super().__init__()
        self.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        self._tabs = _TabStack(self)
        self._tabs.setContentsMargins(0, 0, 0, 0)
        for _ in range(4):  # constant: one slot for each Words tab
            self._tabs.addWidget(QWidget())
        self.learner = learner
        self.card = card
        self.speech = speech
        self._undo = undo if undo is not None else UndoStack()
        if speech is not None:
            speech.changed.connect(self._speech_changed)
        self.save_folder = save_folder or SaveFolder()
        self.rows = WordRows(self._text, learner.search_lines)
        self._dirty = True
        self._categories_dirty = True
        self._sentences_dirty = True
        self.count_dirty = True
        # Saved words is independently lazy: its removal action must not rely
        # on Progress having built first.
        self.ask_remove: Callable[[int], bool] = self._ask_remove
        self._later = QTimer(self, singleShot=True)
        self._later.timeout.connect(self.refresh)
        self.build_tab(0)

    def tab_built(self, tab: int) -> bool:
        pane = self._tabs.widget(tab)
        return pane is not None and pane.layout() is not None

    def build_tab(self, tab: int) -> bool:
        """Build ``tab`` once; counts never need its widget tree."""
        pane = self._tabs.widget(tab)
        assert pane is not None
        if pane.layout() is not None:
            return False
        content = QVBoxLayout(pane)
        content.setContentsMargins(0, 0, 0, 0)
        content.setSpacing(16)  # constant: the Words card spacing
        builders = (
            self._build_sentences,
            self._build_saved,
            self._build_repeated,
            self._build_progress,
        )
        builders[tab](content)
        return True

    def _build_progress(self, content: QVBoxLayout) -> None:
        chinese = self.learner.is_chinese
        level = Card(_tr("Your level"))
        self.level_card = level
        line = QHBoxLayout()
        self.level = label("", wrap=True)
        self.level.setObjectName("words.level")
        line.addWidget(self.level, 1)
        self.change_level = _button(_tr("Change your level"), "words.change_level")
        self.change_level.clicked.connect(self.change_level_wanted)
        line.addWidget(self.change_level)
        level.add(line)
        content.addWidget(level)
        # opened as the app starts, while what it shows is still being read
        # (`WordsLearner.reading_ahead`): said, in place of the rest
        self.reading = label(_tr("Loading your words…"), "Dim", wrap=True)
        self.reading.setObjectName("words.reading")
        content.addWidget(self.reading)
        self.heard = HeardCard()
        content.addWidget(self.heard)
        # the summary line, under the page's title (155's mock 6) - or the
        # language's heading, with several
        self.summary = label("", "PageSubtitle", wrap=True)
        self.summary.setObjectName("words.summary")
        content.insertWidget(0, self.summary)
        words = Card(
            _tr("Your words"),
            _tr("Every word you have heard, saved or given a status."),
        )
        self.words_card = words
        filters = Flow()
        self.status = Combo()
        self.status.setObjectName("words.filter")
        self.status.setAccessibleName(_tr("Filter by status"))
        self.status.addItem(_tr("Any status"), None)
        for status in WordStatus:
            self.status.addItem(status_name(status), status.value)
        # Populate before listening: the first add changes the combo's index
        # and must not synchronously read every word while this lazy tab is
        # only being constructed during dictionary read-ahead.
        self.status.currentIndexChanged.connect(lambda _: self._refresh_words())
        self.search = Field("words.search", _tr("Search words, readings or meanings"))
        self.search.setAccessibleName(_tr("Search words"))
        self.search.setClearButtonEnabled(True)
        clear = self.search.findChild(QToolButton)
        if clear is not None:  # the field's own x: named, and reached by Tab
            clear.setAccessibleName(_tr("Clear search"))
            clear.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self._searching = QTimer(self, singleShot=True, interval=150)
        self._searching.timeout.connect(self._refresh_words)
        self.search.textChanged.connect(lambda _: self._searching.start())
        filters.addWidget(self.status)
        filters.add_widget(self.search, 1)
        words.add(filters)
        self.words = WordTable(
            "words.your_words",
            (Column.WORD, Column.MEANING, Column.STATUS),
            self.rows,
            chinese,
        )
        self.words.setAccessibleName(_tr("Your words"))
        self.words_bar = SelectionBar("words.your_words_picked")
        self.words_bar.add(KNOWN, _tr("Mark known"))
        self.words_bar.add(DECK, _tr("Add to deck"))
        self.words_bar.add(NEW, _tr("Mark new"), "ghost")
        self.words_bar.add(IGNORE, _tr("Ignore"), "ghost")
        self._add_word_list(words, self.words, self.words_bar)
        # a few rows, then Show all - or the search (`YOUR_WORDS_ROWS`)
        self.words_all = self._all_control(
            words, "words.your_words_all", self.words, self._refresh_words
        )
        self.words_note = label("", "Dim", wrap=True)
        words.add(self.words_note)
        content.addWidget(words)
        # Enough tail for Show fewer to keep its button at the same viewport
        # position when this lazily built surface is the page's last content.
        content.addSpacing(12)
        self._progress_detail_pending = True

    def _build_repeated(self, content: QVBoxLayout) -> None:
        chinese = self.learner.is_chinese
        hearing = Card(
            _tr("Repeated words"),
            _tr(
                "New words you hear often, most frequent first. Add useful ones to your deck."
            ),
        )
        self.hearing_card = hearing
        self.hearing = WordTable(
            "words.keep_hearing",
            (Column.WORD, Column.MEANING, Column.ADD, Column.KNOWN),
            self.rows,
            chinese,
        )
        self.hearing.setAccessibleName(_tr("Repeated words"))
        self.hearing_bar = SelectionBar("words.keep_hearing_picked")
        self.hearing_bar.add(KNOWN, _tr("Mark known"))
        self.hearing_bar.add(DECK, _tr("Add to deck"))
        self._add_word_list(hearing, self.hearing, self.hearing_bar)
        self.hearing_empty = label(
            _tr(
                "No repeated words yet. New words appear here after you hear them "
                "a few times."
            ),
            "Dim",
            wrap=True,
        )
        # a few, then Show more in steps (`KEEP_HEARING_FIRST`, `_STEP`)
        self.hearing_rows = KEEP_HEARING_FIRST
        self.hearing_more = _button(_tr("Show more"), "words.keep_hearing_more")
        self.hearing_more.clicked.connect(self._more_hearing)
        self.hearing_fewer = _button(_tr("Show fewer"), "words.keep_hearing_fewer")
        self.hearing_fewer.clicked.connect(self._fewer_hearing)
        line = QHBoxLayout()
        line.setSpacing(8)
        for button in (self.hearing_more, self.hearing_fewer):
            button.setProperty("kind", "ghost")
            line.addWidget(button)
        line.addStretch(1)
        hearing.add(line)
        hearing.add(self.hearing_empty)
        content.addWidget(hearing)

    def _build_saved(self, content: QVBoxLayout) -> None:
        chinese = self.learner.is_chinese
        saved = Card(
            _tr("Saved words"),
            _tr(
                "Saved words use their category colour in captions. Avoid yellow "
                "and white because captions use them for translations and speech."
            ),
        )
        self.saved_card = saved
        self.categories = QWidget()
        self.category_rows = _column(self.categories)
        saved.add(self.categories)
        add = Flow()
        self.new_category = Field("words.new_category", _tr("Category name"))
        self.new_category.setMinimumWidth(style.px(140))
        self.new_category.setMaximumWidth(style.px(260))
        self.new_category.returnPressed.connect(self._add_category)
        add.add_widget(self.new_category, 1)
        self.add_category = _button(_tr("Add"), "words.add_category")
        self.add_category.clicked.connect(self._add_category)
        add.addWidget(self.add_category)
        add.add_stretch(1)
        saved.add(add)
        self.saved = WordTable(
            "words.saved",
            (
                Column.WORD,
                Column.MEANING,
                Column.CATEGORY,
                Column.PLAY,
                Column.REMOVE,
            ),
            self.rows,
            chinese,
        )
        self.saved.setAccessibleName(_tr("Saved words"))
        self.saved.show_single_selection = True
        self.saved.removable = True
        self.saved.remove_wanted.connect(self._remove_saved_words)
        self.saved_bar = SelectionBar("words.saved_picked")
        self.saved_bar.add(MOVE, _tr("Move to…"))
        self.saved_bar.add(REMOVE, _tr("Remove"), "ghost")
        self._add_word_list(saved, self.saved, self.saved_bar)
        # a few rows, then Show all (`SAVED_WORDS_ROWS`), as Your words
        self.saved_all = self._all_control(
            saved, "words.saved_all", self.saved, self._refresh_saved
        )
        self.saved_empty = label(
            _tr(
                "No saved words yet. Select a word in a caption, then choose a category."
            ),
            "Dim",
            wrap=True,
        )
        saved.add(self.saved_empty)
        content.addWidget(saved)
        export = Card(
            _tr("Export to Anki"),
            _tr(
                "Save your saved words, deck words and their sentences as a CSV to "
                "import into Anki, or as an Anki deck to open in Anki."
            ),
        )
        self.export_card = export
        choice = Flow()  # the buttons under the choice where it's narrow (354)
        self.only_new = WrapCheckBox(_tr("Only words not yet exported in this format"))
        self.only_new.setObjectName("words.export_only_new")
        choice.addWidget(self.only_new)
        choice.add_stretch(1)
        self.export_csv = _button(_tr("CSV"), "words.export_csv")
        self.export_csv.clicked.connect(lambda: self._save_export(AnkiFormat.CSV))
        choice.addWidget(self.export_csv)
        self.export_deck = _button(_tr("Anki deck (.apkg)"), "words.export_deck")
        self.export_deck.setEnabled(self.learner.deck_writer is not None)
        self.export_deck.clicked.connect(lambda: self._save_export(AnkiFormat.DECK))
        choice.addWidget(self.export_deck)
        export.add(choice)
        # how to import it, on the site's help (polyglotic-hq 250, F25)
        self.anki_help = page_button(
            _tr("Anki import help"), HELP_ANKI, "words.anki_help"
        )
        self.anki_help.setProperty("kind", "ghost")
        line = QHBoxLayout()
        line.addWidget(self.anki_help)
        line.addStretch(1)
        export.add(line)
        self.export_result = label("", "Dim", wrap=True)
        self.export_result.setObjectName("words.export_result")
        self.export_result.hide()
        export.add(self.export_result)
        self.exporting: threading.Thread | None = None
        """The export writing its file, on a thread of its own (273)."""
        self._written.connect(self._export_written)  # queued: from that thread
        export.hide()
        content.addWidget(export)

    def _add_word_list(self, card: Card, table: WordTable, bar: SelectionBar) -> None:
        card.add(bar)
        card.add(table)
        table.acted.connect(self._acted)
        table.picked_changed.connect(bar.show_count)
        bar.chosen.connect(lambda key: self._for_picked(table, bar, key))

    def _build_sentences(self, content: QVBoxLayout) -> None:
        self.sentences = SavedSentences(
            lambda: self.learner.vocabulary,
            self.speech,
            language_of(self.learner),
            undo=self._undo,
        )
        self.sentences.on_before_restore = lambda: show_owner_tab(self, 0)
        self.sentences.on_refreshed = lambda: setattr(self, "_sentences_dirty", False)
        # Words owns the sentence surface; its controls use the same declaration
        # as captions and transcripts rather than a second set of labels/state.
        """Saved sentences, searched (polyglotic-hq 459)."""
        content.addWidget(self.sentences)

    # -- refreshing --------------------------------------------------------------------

    def learning_changed(self, what: str = "") -> None:
        """Learning changed (`LearningTools.changed`): shown again while the
        page shows - at once (once for a run of changes), or for words heard
        while listening, at most once every `HEARD_EVERY_MS` - else when it
        next shows. Our curriculum's set isn't shown here (477)."""
        if what == "curriculum":
            return
        self._dirty = True
        self.count_dirty = True
        if what in ("", "saved_words"):
            self._categories_dirty = True
        if what in ("", "saved_words", "sentences"):
            self._sentences_dirty = True
        if not self.isVisible():
            return
        if what == "exposures":  # a finished caption's words
            if not self._later.isActive():
                self._later.start(HEARD_EVERY_MS)
        else:
            self._later.start(0)

    def showEvent(self, event: QShowEvent) -> None:
        if self._dirty:
            self.refresh()
        super().showEvent(event)

    def refresh(self) -> None:
        with spans.span("words.refresh"):
            reading = self.learner.reading_ahead
            if reading:  # shown when it's back (`learning_changed`)
                if self.tab_built(3):
                    self._sync_progress_visibility()
                return
            self._dirty = False
            if self.tab_built(3):
                self._refresh_level()
                if not self._progress_detail_pending:
                    self._refresh_progress_detail()
                self._sync_progress_visibility()
            if self.tab_built(2):
                self._refresh_hearing()
            if self.tab_built(1) and self._categories_dirty:
                self._refresh_saved()
            if self._sentences_dirty:
                self.sentences.refresh()
            page = self._words_page()
            if page is not None:
                page._refresh_tabs()

    def _refresh_progress_detail(self) -> None:
        """Refresh Progress's below-fold heard card and word table."""
        self.heard.refresh(self.learner)
        self.count_dirty = False
        self.counted.emit(self.heard.words_met)
        self.summary.setText(self.heard.summary)
        self._refresh_words()

    def _sync_progress_visibility(self) -> None:
        """Apply Progress visibility without leaking it onto another tab."""
        reading = self.learner.reading_ahead
        self.reading.setVisible(reading)
        self.summary.setVisible(not reading and bool(self.summary.text()))
        self.level_card.setVisible(not reading)
        details = not reading and not self._progress_detail_pending
        self.heard.setVisible(details)
        self.words_card.setVisible(details)

    def _progress_delay_finished(self) -> None:
        """Populate cold Progress detail once its first-paint delay has elapsed."""
        self._progress_detail_pending = False
        if not self.learner.reading_ahead:
            self._refresh_progress_detail()
        self._sync_progress_visibility()

    def _words_page(self) -> "WordsPage | None":
        parent = self.parentWidget()
        while parent is not None and not isinstance(parent, WordsPage):
            parent = parent.parentWidget()
        return parent

    def show_tab(self, tab: int) -> None:
        """Show one of the page's four surfaces for this language."""
        if (built := self.build_tab(tab)) or self._dirty:
            self._dirty = True
            self.refresh()
        elif tab == 3:
            self._sync_progress_visibility()
        if self._tabs.currentIndex() == tab:
            return
        current = self._tabs.currentWidget()
        focused = QApplication.focusWidget()
        if current and focused and current.isAncestorOf(focused):
            # Leave page shortcuts available instead of focusing a new editor.
            self.setFocus(Qt.FocusReason.OtherFocusReason)
        self._tabs.setCurrentIndex(tab)
        # Export and the detailed heard/word cards begin below the first
        # viewport. Let the tab's heading and first card paint before Qt
        # lays those trees out; the next event-loop turn restores them.
        # Progress keeps the heard card and word table under the loading
        # line while read-ahead runs, then shows them when it is back.
        if built and tab in (1, 3):
            slot = self.export_card.show if tab == 1 else self._progress_delay_finished
            defer = QTimer.singleShot
            defer(0, self, lambda: defer(BELOW_FOLD_DELAY_MS, self, slot))

    def count(self) -> None:
        """Its words met counted for its heading alone, while it's closed
        (polyglotic-hq 306: a second language's section said "0 words met"
        until opened) - as the heard card counts them, once what Words reads
        is read ahead (`main` starts that before the page is built); until
        then it waits (`count_dirty` stays)."""
        if self.learner.reading_ahead:
            return
        self.count_dirty = False
        self.counted.emit(len(self.learner.vocabulary.met_words()))

    def _text(self, entry_id: EntryId) -> WordText | None:
        vocabulary = self.learner.vocabulary
        return word_text(
            self.learner.describe(entry_id), vocabulary.saved_word(entry_id)
        )

    def _refresh_level(self) -> None:
        line = level_line(self.learner.vocabulary.line)
        if not line.picked:
            text = _tr("Not set yet - words count as known up to a middle level.")
        elif line.words is not None:
            text = words_level_text(line.words)
        elif not line.level:
            text = _tr("{scheme}: just starting").format(scheme=_tr(line.scheme))
        else:
            text = _tr("{scheme}: {level}").format(
                scheme=_tr(line.scheme), level=line.level
            )
        self.level.setText(text)

    def _refresh_hearing(self) -> None:
        shown = self.hearing_rows
        # one more than listed: whether there's more to show
        found = self.learner.vocabulary.keep_hearing(shown + 1)
        items = [
            Item(entry_id, heard_times(count.heard))
            for entry_id, count in found[:shown]
            if self.rows.text(entry_id) is not None
        ]
        self.hearing.set_items(items)
        self.hearing_empty.setVisible(not items)
        self.hearing_more.setVisible(len(found) > shown and shown < MAX_ROWS)
        self.hearing_fewer.setVisible(shown > KEEP_HEARING_FIRST and bool(items))

    def _more_hearing(self) -> None:
        self.hearing_rows = min(MAX_ROWS, self.hearing_rows + KEEP_HEARING_STEP)
        self._refresh_hearing()

    def _fewer_hearing(self) -> None:
        tall = self.hearing.height()
        self.hearing_rows = KEEP_HEARING_FIRST
        self._refresh_hearing()
        self._list_shrank(self.hearing, tall)

    def _refresh_words(self) -> None:
        wanted = self.status.currentData()
        vocabulary = self.learner.vocabulary
        met = vocabulary.met_entries(WordStatus(wanted) if wanted else None)
        query = self.search.text()
        found = self.rows.found(met, query)
        listed = self._list_limit(len(found), YOUR_WORDS_ROWS, self.words_all)
        items = []
        for entry_id in found[:listed]:  # a row only for those listed
            row = vocabulary.vocabulary_row(entry_id)
            items.append(
                Item(
                    entry_id,
                    heard_line(row.exposures),
                    row.status.status,
                    row.status.is_learners_own,
                    sentence=row.saved.source_sentence if row.saved else "",
                )
            )
        self.words.set_items(items)
        if len(found) > listed > YOUR_WORDS_ROWS:
            note = _tr("{count} more. Filter or search to find them.").format(
                count=len(found) - MAX_ROWS
            )
        elif not items:
            note = (
                _tr("No words match.")
                if query.strip() or wanted
                else _tr("No words yet. Words appear here after you hear them.")
            )
        else:
            note = ""
        self.words_note.setText(note)
        self.words_note.setVisible(bool(note))

    def _all_control(
        self, card: Card, name: str, table: WordTable, load: Refresh
    ) -> Button:
        """Add the shared Show all/fewer footer for a bounded word table."""
        button = _button("", name)
        button.setCheckable(True)
        button.setProperty("kind", "ghost")
        button.clicked.connect(lambda: self._toggle_all(table, button, load))
        line = QHBoxLayout()
        line.addWidget(button)
        line.addStretch(1)
        card.add(line)
        return button

    def _list_limit(self, count: int, first: int, button: QPushButton) -> int:
        """Update a table footer and return how many of its rows to render."""
        button.setText(
            _tr("Show fewer")
            if button.isChecked()
            else _tr("Show all ({count})").format(count=count)
        )
        button.setVisible(count > first)
        return MAX_ROWS if button.isChecked() else first

    def _toggle_all(self, table: WordTable, button: QPushButton, load: Refresh) -> None:
        """Refresh either list and preserve its footer's viewport anchor."""
        tall = table.height()
        before = button.mapToGlobal(button.rect().topLeft()).y()
        load()
        if not button.isChecked():
            self._list_shrank(table, tall)
            QTimer.singleShot(
                ANCHOR_LAYOUT_MS, lambda: self._restore_anchor(button, before)
            )

    all_words = property(lambda self: self.words_all.isChecked())

    def _restore_anchor(self, anchor: QWidget, before: int) -> None:
        """Correct the scroll after Qt has laid out a shortened list."""
        page = self._words_page()
        if page is not None:
            now = anchor.mapToGlobal(anchor.rect().topLeft()).y()
            page.verticalScrollBar().setValue(
                page.verticalScrollBar().value() + now - before
            )

    def _list_shrank(self, table: WordTable, tall: int) -> None:
        """`table` was `tall` and is shorter now (Show fewer): the view
        moves up by what it lost, so the button right under it stays where
        it was on the screen. Known now; the page itself takes its new
        height a layout pass or two later."""
        page = self.parentWidget()
        while page is not None and not isinstance(page, QScrollArea):
            page = page.parentWidget()
        if page is not None:
            bar = page.verticalScrollBar()
            bar.setValue(bar.value() - (tall - table.height()))

    def _refresh_categories(self) -> None:
        self._categories_dirty = False
        # a category renamed or recoloured keeps the keyboard on its row made
        # again, and the page its place (polyglotic-hq 480)
        with focus_kept(self.categories):
            vocabulary = self.learner.vocabulary
            while self.category_rows.count():
                taken = self.category_rows.takeAt(0)
                widget = taken.widget() if taken is not None else None
                if widget is not None:
                    widget.hide()
                    widget.deleteLater()
            counts: dict[CategoryId, int] = {}
            for word in vocabulary.saved_words:
                counts[word.category_id] = counts.get(word.category_id, 0) + 1
            deletable = len(vocabulary.categories) > 1
            page = self._words_page()
            before: QWidget = page.tabs if page is not None else self.categories
            for category in vocabulary.categories:
                row = CategoryRow(category, counts.get(category.id, 0), deletable)
                row.colour.clicked.connect(
                    lambda _=False, c=category: self._recolour(c)
                )
                row.name.editingFinished.connect(
                    lambda c=category, field=row.name: self._rename(c, field.text())
                )
                row.delete.clicked.connect(
                    lambda _=False, c=category: vocabulary.remove_category(c.id)
                )
                self.category_rows.addWidget(row)
                # made after the page: Tab reaches the rows where they are,
                # between Your words and Category name, not after the sidebar
                for control in (row.colour, row.name, row.delete):
                    QWidget.setTabOrder(before, control)
                    before = control

    def _refresh_saved(self) -> None:
        if self._categories_dirty:
            self._refresh_categories()
        vocabulary = self.learner.vocabulary
        saved = vocabulary.saved_words
        listed = self._list_limit(len(saved), SAVED_WORDS_ROWS, self.saved_all)
        items = []
        for word in saved[:listed]:  # a row only for those listed
            sentence = word.source_sentence
            details = (
                _tr("Heard in: {sentence}").format(sentence=sentence)
                if sentence and sentence != word.headword
                else ""
            )
            items.append(
                Item(
                    word.entry_id,
                    details,
                    category=vocabulary.category(word.category_id),
                    sentence=sentence,
                    note=word.note,
                    saved=True,
                )
            )
        self.saved.set_items(items)
        self.saved_empty.setVisible(not items)

    # -- what the learner does -----------------------------------------------------------

    def _acted(self, column: str, entry: str, cell: QRect) -> None:
        entry_id = EntryId(entry)
        vocabulary = self.learner.vocabulary
        if column == Column.WORD:
            self.look_up(entry_id, cell)
        elif column == Column.ADD:
            vocabulary.set_status(entry_id, WordStatus.LEARNING)
        elif column == Column.KNOWN:
            vocabulary.set_status(entry_id, WordStatus.KNOWN)
        elif column == Column.STATUS:
            self.menu = self._status_menu(entry_id)
            self.menu.popup(cell.bottomLeft())
        elif column == Column.MEANING:
            self._edit_note(entry_id, cell)
        elif column == Column.CATEGORY:
            self.menu = self._category_menu((entry_id,), single=True)
            self.menu.popup(cell.bottomLeft())
        elif column == Column.REMOVE:
            self._remove_saved_words([entry_id], keep_focus=False)
        elif column == Column.PLAY and self.speech is not None:
            text = self.rows.text(entry_id)
            if text is not None:
                if self.sentences.reading is not None:
                    self.sentences.reading.stop()
                self.speech.toggle(text.headword, language_of(self.learner))

    def _edit_note(self, entry_id: EntryId, cell: QRect | None = None) -> None:
        """A saved word's note, written at its row (1903, row 104): the
        editor opens with its top-left at the meaning cell's, just right of
        the clicked row's word cell (`cell`, on screen), kept on the
        screen's work area."""
        word = self.learner.vocabulary.saved_word(entry_id)
        if word is None:
            self.look_up(entry_id, QRect())
            return
        dialog, editor = word_note_editor(self, word.note)
        if cell is not None and cell.isValid():
            dialog.adjustSize()
            at = QPoint(cell.right() + 1, cell.top())
            screen = QGuiApplication.screenAt(at) or dialog.screen()
            area = screen.availableGeometry()
            size = dialog.frameGeometry().size()
            dialog.move(
                max(area.left(), min(at.x(), area.right() + 1 - size.width())),
                max(area.top(), min(at.y(), area.bottom() + 1 - size.height())),
            )
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.learner.vocabulary.edit_saved_word_note(entry_id, editor.toPlainText())

    def use_speech(self, speech: WordSpeech) -> None:
        """Use the shared word speaker without connecting its signal twice."""
        if self.speech is speech:
            return
        if self.speech is not None:
            self.speech.changed.disconnect(self._speech_changed)
        self.speech = speech
        speech.changed.connect(self._speech_changed)
        self.sentences.use_speech(speech)
        self._speech_changed()

    def _speech_changed(self) -> None:
        """Keep saved-word Play/Stop text and accessibility state current."""
        if not self.tab_built(1):
            return
        playing: EntryId | None = None
        if self.speech is not None:
            language = language_of(self.learner)
            for item in self.saved.words.items:
                text = self.rows.text(item.entry_id)
                if (
                    text is not None
                    and self.speech.state(text.headword, language).value == "speaking"
                ):
                    playing = item.entry_id
                    break
        self.saved.set_playing(playing)

    def _for_picked(self, table: WordTable, bar: SelectionBar, key: str) -> None:
        """An action for every word picked in `table` (342): a status for
        them all, moved to a category, or removed from the saved words -
        or "Clear", which lets them go."""
        entries = table.picked_entries()
        vocabulary = self.learner.vocabulary
        if key in PICKED_STATUSES and entries:
            vocabulary.set_statuses(entries, PICKED_STATUSES[key])
        elif key == MOVE and entries:
            button = bar.buttons[MOVE]
            self.menu = self._category_menu(entries)
            self.menu.popup(button.mapToGlobal(button.rect().bottomLeft()))
            return  # picked until a category is chosen
        elif key == REMOVE and entries:
            if not self.ask_remove(len(entries)):
                return
            self._remove_saved_words(entries, keep_focus=False)
        table.let_go()

    def _remove_saved_words(
        self, entries: Sequence[EntryId], *, keep_focus: bool = True
    ) -> None:
        page = self._words_page()
        scroll_before = page.verticalScrollBar().value() if page is not None else 0

        def restore_scroll() -> None:
            if page is not None:  # selection must not make Undo jump to its row
                page.verticalScrollBar().setValue(scroll_before)
                QTimer.singleShot(
                    0, lambda: page.verticalScrollBar().setValue(scroll_before)
                )

        remove_saved_words_with_undo(
            self,
            self.saved,
            lambda: [item.entry_id for item in self.saved.words.items],
            self.learner.vocabulary,
            entries,
            self._undo,
            lambda n: _trn("%Ln word(s) removed — Undo", n),
            self._refresh_saved,
            keep_focus=keep_focus,
            before_restore=lambda: show_owner_tab(self, 1),
            after_restore=restore_scroll,
        )

    def _ask_remove(self, count: int) -> bool:
        box = QMessageBox(
            QMessageBox.Icon.Question,
            _tr("Remove saved words"),
            _trn(
                "Remove %Ln saved word(s)? The lines they were saved from go with them.",
                count,
            ),
            parent=self,
        )
        yes = box.addButton(_tr("Remove"), QMessageBox.ButtonRole.DestructiveRole)
        box.addButton(QMessageBox.StandardButton.Cancel)
        box.setDefaultButton(QMessageBox.StandardButton.Cancel)
        box.exec()
        answer = box.clickedButton() is yes
        box.deleteLater()
        return answer

    def _move_picked(self, entries: Sequence[EntryId], category_id: CategoryId) -> None:
        for entry_id in entries:
            self._move(entry_id, category_id)
        self.saved.let_go()

    def look_up(self, entry_id: EntryId, cell: QRect) -> None:
        """The word's lookup, pinned beside its cell (the caption windows'
        card), in this section's language: its own dictionary and learning
        data, with several open (306)."""
        text = self.rows.text(entry_id)
        saved = self.learner.vocabulary.saved_word(entry_id)
        self.sentences.open_word(
            entry_id, self.learner.examples(entry_id) if saved is not None else ()
        )
        page = self._words_page()
        if page is not None:
            page.tabs.setCurrentIndex(0)
        if self.card is None or text is None:
            return
        sentence = saved.source_sentence if saved else ""
        rect = to_rect(cell)
        areas = work_areas()
        area = area_for(rect, areas) or (areas[0] if areas else rect)
        self.card.pin(
            WordAt(
                text.headword,
                LookupContext(sentence or text.headword),
                (0, len(text.headword)),
                rect,
                rect,
                area,
                (id(self) % 1_000_000, cell.x(), cell.y(), len(text.headword)),
                language_of(self.learner),
            )
        )

    def _status_menu(self, entry_id: EntryId) -> QMenu:
        menu = QMenu(self)
        menu.setObjectName("words.status_menu")
        current = self.learner.vocabulary.status_of_entry(entry_id).status
        for status in WordStatus:
            action = menu.addAction(status_name(status))
            action.setObjectName(f"words.status.{status.value}")
            action.setCheckable(True)
            action.setChecked(status is current)
            action.triggered.connect(
                lambda _=False, s=status: self.learner.vocabulary.set_status(
                    entry_id, s
                )
            )
        return menu

    def _category_menu(
        self, entries: Sequence[EntryId], *, single: bool = False
    ) -> QMenu:
        menu = QMenu(self)
        prefix = "words.category" if single else "words.picked_category"
        menu.setObjectName(f"{prefix}_menu")
        vocabulary = self.learner.vocabulary
        word = vocabulary.saved_word(entries[0]) if single else None

        def move(category_id: CategoryId) -> None:
            if single:
                self._move(entries[0], category_id)
            else:
                self._move_picked(entries, category_id)

        for category in vocabulary.categories:
            action = menu.addAction(swatch(category.color), category.name)
            action.setObjectName(f"{prefix}.{category.id}")
            if single:
                action.setCheckable(True)
                action.setChecked(word is not None and word.category_id == category.id)
            action.triggered.connect(lambda _=False, c=category.id: move(c))
        return menu

    def _move(self, entry_id: EntryId, category_id: CategoryId) -> None:
        vocabulary = self.learner.vocabulary
        word = vocabulary.saved_word(entry_id)
        if word is None or word.category_id == category_id:
            return
        vocabulary.save(
            word.entry_id, word.headword, word.traditional, word.reading, word.meaning,
            category_id, LookupContext(word.source_sentence, word.source_translation),
        )  # fmt: skip

    def _recolour(self, category: Category) -> None:
        colour = pick_colour(
            category.color, self, _tr("Colour for {name}").format(name=category.name)
        )
        if colour is not None:
            self.learner.vocabulary.change_category(category.id, color=colour)

    def _rename(self, category: Category, name: str) -> None:
        name = name.strip()
        if name and name != category.name:
            self.learner.vocabulary.change_category(category.id, name=name)

    def _add_category(self) -> None:
        name = self.new_category.text().strip()
        if name:
            self.new_category.clear()
            self.learner.vocabulary.add_category(name)

    def _save_export(self, file: AnkiFormat) -> None:
        if file is AnkiFormat.CSV:
            title = _tr("Export words to Anki")
            file_filter = _tr("CSVs (*.csv)")
            filename, write = "polyglotic-words.csv", write_csv
        else:
            title = _tr("Export an Anki deck")
            file_filter = _tr("Anki deck files (*.apkg)")
            filename, write = "polyglotic-words.apkg", write_deck
        path, _ = QFileDialog.getSaveFileName(
            self, title, self.save_folder.start(filename), file_filter
        )
        if path:
            self._export(write, Path(path), file)

    def _export(self, write: "Write", path: Path, file: AnkiFormat) -> None:
        """Writes the export on a thread of its own - the deck file took
        5.4 s and the CSV 1.6-1.8 s on the interface thread in the user's
        log (polyglotic-hq 273) - with the buttons busy meanwhile; then
        says what it wrote, and where (`_export_written`). The words are
        copied here, so the vocabulary can change while it writes. "Only
        words not exported yet" is per kind of `file` (polyglotic-hq 368)."""
        if self.exporting is not None:
            return
        only_new = self.only_new.isChecked()
        words = self.learner.vocabulary.anki_words(only_new, file)
        learner, written = self.learner, self._written

        def run() -> None:
            ids: tuple[EntryId, ...] | None
            try:
                ids = write(words, learner, path)
            except OSError as problem:
                # a file open in another program (Excel keeps a CSV it has
                # open locked) or a read-only folder: an answer, not an error
                log.warning("Anki export not written: %s", type(problem).__name__)
                ids = None
            with contextlib.suppress(RuntimeError):  # the page went meanwhile
                written.emit(_Exported(path, only_new, ids, file, words))

        self._show_exporting(path)
        self.exporting = threading.Thread(target=run, name="anki export")
        self.exporting.start()

    def _show_exporting(self, path: Path) -> None:
        for button in (self.export_csv, self.export_deck, self.only_new):
            button.setEnabled(False)
        self.export_result.setText(_tr("Saving {name}…").format(name=path.name))
        self.export_result.show()

    @Slot(object)
    def _export_written(self, done: "_Exported") -> None:
        """The export's file is written - the words in it marked exported,
        its folder remembered for the next - or it couldn't be: said either
        way, with where it went."""
        self.exporting = None
        if done.entry_ids is not None:
            self.learner.vocabulary.mark_exported(
                done.entry_ids, done.file, snapshot=done.snapshot
            )
            self.save_folder.saved(done.path)  # the next export opens there
        words, sentences = words_and_sentences(done.entry_ids or ())
        count = None if done.entry_ids is None else words
        where = QDir.toNativeSeparators(str(done.path))
        self.export_result.setText(export_said(count, where, done.only_new, sentences))
        self.export_result.show()
        self.export_csv.setEnabled(True)
        self.export_deck.setEnabled(self.learner.deck_writer is not None)
        self.only_new.setEnabled(True)
        self.export_done.emit()


@dataclass(frozen=True)
class _Exported:
    """An export, written: its file, whether only new words were asked for,
    the words in it - None if it couldn't be written - and its kind."""

    path: Path
    only_new: bool
    entry_ids: tuple[EntryId, ...] | None
    file: AnkiFormat
    snapshot: AnkiWords


LANGUAGE_NAMES = {
    "zh": QT_TRANSLATE_NOOP("Words", "Chinese"),
    "en": QT_TRANSLATE_NOOP("Words", "English"),
}
"""The languages learned, as a section's heading names them."""
OPEN_KEY = "words_open"
"""Which language sections were left open or closed, in the settings file."""


def language_of(learner: WordsLearner) -> str:
    """The language `learner` learns (settings' codes: `zh`, `en`, or a
    pack language's - `ru`)."""
    return learner.language


def language_said(language: str) -> str:
    """A language learned, by name, as a section's heading and Words'
    lines say it: Chinese and English in Words' own words, a pack
    language's as Learning names it (`learned_name`)."""
    name = LANGUAGE_NAMES.get(language)
    return _tr(str(name)) if name else learned_name(language)


def heading(language: str, met: int | None) -> str:
    """A language section's heading: "Chinese · 360 words met" - or, not
    counted yet, "Chinese"."""
    said = language_said(language)
    if met is None:
        return said
    return in_sentence(_trn("{language} · %Ln word(s) met", met), language=said)


class OpenLanguages:
    """Which of Words' language sections the learner left open or closed -
    `{"zh": true, "en": false}` - kept in the settings file under its own
    key (`OPEN_KEY`), beside the others, as `SaveFolder` keeps its folder.
    Holds no words."""

    def __init__(self, store: SettingsStore | None = None) -> None:
        """`store`: the settings (none: this run only)."""
        self._settings = SettingsSection(store)
        """The settings file as last read: kept if a read finds nothing."""
        found = self._settings.values.get(OPEN_KEY)
        self.opened: dict[str, bool] = (
            {k: v for k, v in found.items() if isinstance(v, bool)}
            if isinstance(found, dict)
            else {}
        )

    def set(self, language: str, open_: bool) -> None:
        """`language`'s section opened or closed: kept."""
        self.opened[language] = open_
        # nothing read - the file gone or unreadable for a moment - keeps the
        # settings as last read rather than losing them (`Settings.update`)
        self._settings.save(lambda: {OPEN_KEY: dict(self.opened)})


class LanguageSection(QWidget):
    """A language's section of Words: a heading - the language and how many
    words met - that opens and closes it, over its words. With one language
    there's no heading: it's simply open (`LanguageGroup.folds`)."""

    toggled = Signal(str, bool)
    """(the language, open): the learner opened or closed it."""

    def __init__(self, group: LanguageGroup, words: "LanguageWords") -> None:
        super().__init__()
        self.language = group.language
        self.words = words
        self._met: int | None = None
        """Words met, once counted; until then the heading names the
        language alone."""
        column = QVBoxLayout(self)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(12)
        self.heading = QPushButton()
        self.heading.setObjectName(f"words.language.{group.language}")
        self.heading.setProperty("kind", "section")
        self.heading.setCheckable(True)
        self.heading.setChecked(group.open)
        self.heading.setCursor(Qt.CursorShape.PointingHandCursor)
        self.heading.toggled.connect(self._toggled)
        column.addWidget(self.heading, 0, Qt.AlignmentFlag.AlignLeft)
        column.addWidget(words)
        self.heading.setVisible(group.folds)
        words.setVisible(group.open)
        words.counted.connect(self.count)
        self.count(None)

    def fold(self, folds: bool) -> None:
        """Whether it opens and closes under its heading: with one language
        it doesn't - simply open - with several it does (`LanguageGroup`)."""
        self.heading.setVisible(folds)

    def count(self, met: int | None) -> None:
        """The heading with `met` words met (None: not counted yet - the
        language alone), marked open or closed."""
        self._met = met
        said = heading(self.language, met)
        mark = "▾" if self.heading.isChecked() else "▸"
        self.heading.setText(f"{mark}  {said}")
        self.heading.setAccessibleName(said)

    def _toggled(self, open_: bool) -> None:
        self.words.setVisible(open_)  # shown: refreshed if out of date
        self.count(self._met)
        self.toggled.emit(self.language, open_)


class WordsPage(Page):
    """Words: a section per language learned (polyglotic-hq 250, the user's
    F23), each that language's words (`LanguageWords`). With one language
    it's simply open and the page looks as it did; with several, each opens
    and closes under a heading with its count, and stays as the learner
    left it (`OpenLanguages`). `main` hands over a learner per full language
    open (306), and one opened during the run (`add_learner`), the lookup
    card and where save dialogs open."""

    listen_wanted = Signal(str, str, str)
    """A saved sentence's Listen with its own clip (language, sentence id,
    what was said): `main` plays the clip (1128)."""
    change_level_wanted = Signal(str)
    """A language's Change your level (its code): `main` opens the level
    picker."""

    def __init__(
        self,
        learners: WordsLearner | Sequence[WordsLearner],
        card: LookupCard | None,
        save_folder: SaveFolder | None = None,
        opened: OpenLanguages | None = None,
        speech: WordSpeech | None = None,
    ) -> None:
        """`opened`: which sections were left open (none: this run only)."""
        super().__init__(_tr("Words"), WORDS_COLUMN)
        self.in_use = label("", "Dim", wrap=True)
        self.in_use.setObjectName("words.in_use")
        self.in_use.hide()
        self.content.addWidget(self.in_use)
        self.tabs = QTabBar()
        self.tabs.setObjectName("words.tabs")
        self.tabs.setDrawBase(False)
        self.tabs.setExpanding(False)
        self.tabs.setUsesScrollButtons(False)
        self.tabs.setAccessibleName(_tr("Words sections"))
        for title in (
            _tr("Sentences"),
            _tr("Saved words"),
            _tr("Repeated"),
            _tr("Progress"),
        ):
            self.tabs.addTab(title)
        self.tabs.currentChanged.connect(self._tab_changed)
        self.content.addWidget(self.tabs)
        each = list(learners) if isinstance(learners, Sequence) else [learners]
        self.opened = opened or OpenLanguages()
        self._card = card
        self._folder = save_folder or SaveFolder()
        self._speech = speech
        self._say_it: SelectionReading | None = None
        self._has_clip: Callable[[str], bool] | None = None
        self._clip_speaker: LineSpeaker | None = None
        self.undo_stack = UndoStack()
        self.destroyed.connect(self.undo_stack.finalize_all)
        self._initializing = True
        groups = language_groups([language_of(e) for e in each], self.opened.opened)
        self.languages: list[LanguageWords] = []
        self.sections: list[LanguageSection] = []
        for learner, group in zip(each, groups, strict=True):
            self._add(learner, group)
        self._initializing = False
        # Do not queue the initial badge count.  At startup a zero-delay call
        # runs in the same processEvents() as the window's first paint, before
        # main has begun vocabulary read-ahead.  Showing Words (or
        # read_ahead_done) fills the badges without racing that read-ahead.
        self.content.addStretch(1)

    def _tab_changed(self, _tab: int) -> None:
        self._apply_tab()
        self.verticalScrollBar().setValue(0)

    def select_tab(self, tab: int) -> LanguageWords:
        """Open ``tab`` through the same action a learner uses.

        App wiring, tests and visual tools use this entry instead of reaching
        into an unbuilt language surface and relying on attribute access to
        create it as a side effect.
        """
        if self.tabs.currentIndex() == tab:
            # Setting the already-selected index emits no signal, but its
            # surface is built by construction.  Keeping the action explicit
            # makes callers independent of that QTabBar detail.
            self._apply_tab()
        else:
            self.tabs.setCurrentIndex(tab)
        return self.first

    def _apply_tab(self) -> None:
        for words in self.languages:
            words.show_tab(self.tabs.currentIndex())

    def _refresh_tabs(self) -> None:
        """Counts are cheap read-model/map reads and add across languages."""
        # At startup the dictionary thread is already reading this same
        # material.  Do not race it with synchronous interface-thread reads;
        # read_ahead_done calls refresh and fills the badges afterwards.
        if self._initializing or any(w.learner.reading_ahead for w in self.languages):
            return
        sentences = sum(len(w.learner.vocabulary.sentences) for w in self.languages)
        saved = sum(len(w.learner.vocabulary.saved_words) for w in self.languages)
        repeated = sum(
            len(w.learner.vocabulary.keep_hearing(MAX_ROWS)) for w in self.languages
        )
        for index, (title, count) in enumerate(
            (
                (_tr("Sentences"), sentences),
                (_tr("Saved words"), saved),
                (_tr("Repeated"), repeated),
            )
        ):
            text = f"{title} ({QLocale().toString(count)})"
            self.tabs.setTabText(index, text)
            self.tabs.setTabToolTip(index, text)

    def _add(self, learner: WordsLearner, group: LanguageGroup) -> None:
        words = LanguageWords(
            learner, self._card, self._folder, self._speech, self.undo_stack
        )
        words.change_level_wanted.connect(
            lambda c=group.language: self.change_level_wanted.emit(c)
        )
        words.sentences.listen_wanted.connect(
            lambda key, text: self.listen_wanted.emit(group.language, key, text)
        )
        words.sentences.use_transcript_opener(self._transcript_opener)
        section = LanguageSection(group, words)
        section.toggled.connect(self.opened.set)
        # before the stretch, once there is one: in the order opened
        self.content.insertWidget(
            self.content.indexOf(self.sections[-1]) + 1
            if self.sections
            else self.content.count(),
            section,
        )
        self.languages.append(words)
        self.sections.append(section)
        words.show_tab(self.tabs.currentIndex())
        if self._say_it is not None:
            words.sentences.use_say_it(self._say_it)
        if self._has_clip is not None:
            words.sentences.use_clips(self._has_clip, self._clip_speaker)
        words.sentences.use_history_lines(
            self._history_lines
        )  # the new section's editor too

    def use_clips(
        self, has_clip: Callable[[str], bool], speaker: LineSpeaker | None = None
    ) -> None:
        """Saved sentences' Listen plays a sentence's own clip first (1128)."""
        self._has_clip = has_clip
        self._clip_speaker = speaker
        for words in self.languages:
            words.sentences.use_clips(has_clip, speaker)

    _history_lines: SessionIndex | None = None  # History's, when it's on (1888)

    def use_history_lines(self, lines: SessionIndex | None) -> None:
        self._history_lines = lines
        for words in self.languages:
            words.sentences.use_history_lines(lines)

    def use_speech(self, speech: WordSpeech) -> None:
        """Give every language section the shared Say it speaker."""
        self._speech = speech
        for words in self.languages:
            words.use_speech(speech)

    def use_say_it(self, reading: SelectionReading) -> None:
        """Give each saved-sentence section the app-wide Say it reader."""
        self._say_it = reading
        for words in self.languages:
            words.sentences.use_say_it(reading)

    _transcript_opener: Callable[[str, int], bool] | None = None

    def use_transcript_opener(self, opener: Callable[[str, int], bool]) -> None:
        """Show in transcript opens a kept session at its line (`main`, 1887)."""
        self._transcript_opener = opener
        for words in self.languages:
            words.sentences.use_transcript_opener(opener)

    def flush_undo(self) -> None:
        """Finalize any deferred deletions once Undo can no longer reach them."""
        self.undo_stack.finalize_all()

    def closeEvent(self, event: QCloseEvent) -> None:
        self.flush_undo()
        super().closeEvent(event)

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if handle_words_page_key(event, self.tabs, self.undo_stack, self._stop_speech):
            event.accept()
            return
        super().keyPressEvent(event)

    def hideEvent(self, event: QHideEvent) -> None:
        # only this page's own: a Say it in a caption window or transcript,
        # or the word card's speaker, keeps going when the page goes
        for words in self.languages:
            words.sentences.stop_own()
            if (
                self._speech is not None
                and words.tab_built(1)
                and words.saved.words.playing is not None
            ):
                self._speech.stop()
        super().hideEvent(event)

    def _stop_speech(self) -> None:
        if self._say_it is not None:
            self._say_it.stop()
        if self._speech is not None:
            self._speech.stop()

    def add_learner(self, learner: WordsLearner) -> None:
        """A full language opened during the run (Learning's "Learn it", a
        lookup's "Learn it too"; 306): its section, last, closed unless the
        learner left it open before; the first section then gets its
        heading, as with several from the start. The same language twice:
        nothing."""
        language = language_of(learner)
        if any(s.language == language for s in self.sections):
            return
        languages = [s.language for s in self.sections] + [language]
        groups = language_groups(languages, self.opened.opened)
        for section, group in zip(self.sections, groups, strict=False):
            section.fold(group.folds)
        self._add(learner, groups[-1])

    def show_in_use(self, running: Sequence[str], chosen: str | None) -> None:
        """Whose words these are, when the main language (`chosen`) is a full
        dictionary not open now (`running`: those open, main first): it opens
        from the next start, and until then the page shows the others'
        (polyglotic-hq 299). Hidden otherwise."""
        names = {code: _tr(str(name)) for code, name in LANGUAGE_NAMES.items()}
        shown = next((code for code in running if code in names), None)
        switching = chosen in names and shown is not None and chosen not in running
        self.in_use.setVisible(switching)
        if switching and shown is not None:
            self.in_use.setText(
                _tr(
                    "These are your {running} words. {chosen} is used from the "
                    "next time Polyglotic starts, and keeps its own words."
                ).format(running=names[shown], chosen=names[str(chosen)])
            )

    def open_sentence(self, language: str, sentence_id: str) -> int | None:
        """The section holding a saved sentence (`language`'s, if more than
        one does), opened on Sentences (1744): its place, or None."""
        holding = [
            at
            for at, words in enumerate(self.languages)
            if words.learner.vocabulary.sentence(SentenceId(sentence_id)) is not None
        ]
        at = next(
            (i for i in holding if self.sections[i].language == language),
            holding[0] if holding else None,
        )
        if at is not None:
            self.tabs.setCurrentIndex(0)  # Sentences
            self.sections[at].heading.setChecked(True)  # shown, if it was closed
        return at

    @property
    def first(self) -> "LanguageWords":
        """The first language's words - with one language, all of them."""
        return self.languages[0]

    def learning_changed(self, what: str = "") -> None:
        """Learning changed (`LearningTools.changed`): each language shows
        it again (`LanguageWords.learning_changed`); a closed one's heading
        is counted again at once while the page shows - not for every
        finished caption's words, which wait for the page's next showing."""
        for words in self.languages:
            words.learning_changed(what)
        if what != "exposures" and self.isVisible():
            self._count_sections()

    def showEvent(self, event: QShowEvent) -> None:
        # Words is not the start page. Count when the learner first visits it,
        # including when no dictionary read-ahead runs; _refresh_tabs returns
        # without reading while read-ahead is in progress.
        self._refresh_tabs()
        self._count_sections()
        super().showEvent(event)

    def _count_sections(self) -> None:
        """Each heading counted after read-ahead, whether open or closed."""
        for section in self.sections:
            words = section.words
            if words.count_dirty:
                words.count()

    def refresh(self) -> None:
        for words in self.languages:
            words.refresh()


def write_deck(
    words: AnkiWords, learner: WordsLearner, path: Path
) -> tuple[EntryId, ...]:
    """Writes `words` (`Vocabulary.anki_words`) to `path` as an Anki deck
    file (the same words and GUIDs as the CSV); returns the words in it.
    Safe off the interface thread: it reads only `words`, the dictionary
    and the deck writer."""
    if learner.deck_writer is None:
        raise RuntimeError("no deck file writer")
    pack = None if tier_of(learner.language) is Tier.FULL else learner.language
    # its own note type (0175); sentences in the language they were spoken in
    export = words.export(learner.describe, pack, learner.language)
    path.write_bytes(
        learner.deck_writer.build(export.notes, sentences=export.sentences)
    )
    return export.entry_ids


def write_csv(
    words: AnkiWords, learner: WordsLearner, path: Path
) -> tuple[EntryId, ...]:
    """Writes `words` to `path` as a CSV for Anki, as UTF-8; returns
    the words in it. Safe off the interface thread, as `write_deck`."""
    export = words.export(learner.describe)
    path.write_text(export.text, encoding="utf-8", newline="")
    return export.entry_ids


Write = Callable[[AnkiWords, WordsLearner, Path], tuple[EntryId, ...]]
"""`write_deck` or `write_csv`."""


def export_deck(learner: WordsLearner, path: Path, only_new: bool = False) -> int:
    """Writes the saved words and the deck's to `path` as an Anki deck file
    - only the words not exported yet if `only_new` - and remembers they
    were exported once it's written. Returns how many words - and saved
    sentences (polyglotic-hq 459) - are in the file. All on this thread: Words writes on one of its own
    (`LanguageWords`)."""
    words = learner.vocabulary.anki_words(only_new, AnkiFormat.DECK)
    written = write_deck(words, learner, path)
    learner.vocabulary.mark_exported(written, AnkiFormat.DECK, snapshot=words)
    return len(written)


def export_csv(learner: WordsLearner, path: Path, only_new: bool = False) -> int:
    """`export_deck`, as a CSV."""
    words = learner.vocabulary.anki_words(only_new, AnkiFormat.CSV)
    written = write_csv(words, learner, path)
    learner.vocabulary.mark_exported(written, AnkiFormat.CSV, snapshot=words)
    return len(written)


def _button(text: str, name: str) -> QPushButton:
    button = QPushButton(text)
    button.setObjectName(name)
    button.setCursor(Qt.CursorShape.PointingHandCursor)
    return button


def _column(widget: QWidget) -> QVBoxLayout:
    column = QVBoxLayout(widget)
    column.setContentsMargins(0, 0, 0, 0)
    column.setSpacing(6)
    return column
