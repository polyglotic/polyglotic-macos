"""Words, reorganised (2880 / 2909): three tabs — Sentences, Words and Progress.

- **Header:** a language filter (shown only when learning two or more languages)
  and one quiet temporary **Export to Anki…** menu button calling today's export
  unchanged (2912 replaces it with the export section).
- **Sentences:** every saved sentence across open languages, newest first, with
  clickable source links to the transcript.
- **Words:** one unified list of every word met across open languages, with
  Show (Saved [default] · Unknown · Known · All, Ignored under All), Sort
  (Recent · Most heard · A–Z) and search. Unknown sorted by Most heard replaces
  the Repeated tab. Each row shows the word, reading, meaning, times heard,
  language tag (when 2+ languages), Save (bookmark), Known (tick), and ⋯
  (including Find in History). Clicking a row opens the word's detail view with
  your note (pencil), one Heard in list (saved-from first, each once) and
  dictionary examples.
- **Progress:** numbers only — one-line Your level with Change opening Languages'
  level list, What you've heard, and bands (no word table, no in-deck).
"""

from __future__ import annotations

import contextlib
import logging
import threading
from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING

import shiboken6
from PySide6.QtCore import (
    QT_TRANSLATE_NOOP,
    QChildEvent,
    QDir,
    QEvent,
    QLocale,
    QPoint,
    QRect,
    QSize,
    Qt,
    QTimer,
    QUrl,
    Signal,
    Slot,
)
from PySide6.QtGui import (
    QAction,
    QCloseEvent,
    QColor,
    QDesktopServices,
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
from polyglotic_desktop.core.learning.sentences import SentenceId
from polyglotic_desktop.core.learning.vocabulary import (
    AnkiFormat,
    AnkiWords,
    words_and_sentences,
)
from polyglotic_desktop.core.listening.display import JapaneseReading
from polyglotic_desktop.core.listening.window_actions import WindowAction
from polyglotic_desktop.core.shared import EntryId, WordStatus
from polyglotic_desktop.core.shared.papers import HELP_ANKI
from polyglotic_desktop.perf import spans
from polyglotic_desktop.ports.anki_deck import DeckSentence
from polyglotic_desktop.ports.history import SessionIndex
from polyglotic_desktop.ports.settings import SettingsStore
from polyglotic_desktop.ui_next import style
from polyglotic_desktop.ui_next.controls import (
    Card,
    Combo,
    Flow,
    ScrollAnchor,
    Segmented,
    label,
)
from polyglotic_desktop.ui_next.heard_card import HeardCard
from polyglotic_desktop.ui_next.heard_lines import WordDetailView
from polyglotic_desktop.ui_next.home import Page
from polyglotic_desktop.ui_next.language_tags import spoken_tag_text
from polyglotic_desktop.ui_next.languages import in_sentence, learned_name
from polyglotic_desktop.ui_next.line_actions import (
    LineSpeaker,
    LocalKeys,
    bind_window_keys,
)
from polyglotic_desktop.ui_next.list_keys import (
    UndoStack,
    handle_words_page_key,
    remove_saved_words_with_undo,
    show_owner_tab,
)
from polyglotic_desktop.ui_next.lookup_card import LookupCard
from polyglotic_desktop.ui_next.main_window import WORDS_COLUMN
from polyglotic_desktop.ui_next.save_folder import SaveFolder
from polyglotic_desktop.ui_next.saved_sentence_readings import ReadingAppearance
from polyglotic_desktop.ui_next.saved_sentences import SavedSentences
from polyglotic_desktop.ui_next.selection_reading import SelectionReading
from polyglotic_desktop.ui_next.views.caption_window import CaptionLook
from polyglotic_desktop.ui_next.views.words import (
    MAX_ROWS,
    SAVED_WORDS_ROWS,
    MultiWordRows,
    UnifiedWord,
    WordRows,
    WordShow,
    WordsLearner,
    WordSort,
    WordText,
    level_line,
    word_list_page,
    word_text,
)
from polyglotic_desktop.ui_next.word_speech import WordSpeech
from polyglotic_desktop.ui_next.word_table import (
    Column,
    Item,
    SelectionBar,
    WordTable,
)

if TYPE_CHECKING:
    from polyglotic_desktop.app.session_recall import RecallQuestion

log = logging.getLogger(__name__)
Refresh = Callable[[], None]
Button = QPushButton

SAVE, KNOWN, NEW, IGNORE, REMOVE = (
    "save", "known", "new", "ignore", "remove"
)  # fmt: skip
PICKED_STATUSES = {
    KNOWN: WordStatus.KNOWN,
    NEW: WordStatus.NEW,
    IGNORE: WordStatus.IGNORED,
}

HEARD_EVERY_MS = 1000
"""While captions come in, Words shows the counts again at most this often."""
BELOW_FOLD_DELAY_MS = 16
"""Delay before painting a newly opened Progress tab's below-fold cards."""

TAB_SENTENCES, TAB_WORDS, TAB_PROGRESS = 0, 1, 2


def _tr(text: str) -> str:
    return QApplication.translate("Words", text)


def _trn(text: str, n: int) -> str:
    """A count's text in the language's form for `n` (decision 0034)."""
    return QApplication.translate("Words", text, None, n)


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
    for keys in ("Ctrl+Return", "Ctrl+Enter"):
        save = QShortcut(QKeySequence(keys), dialog)
        save.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        save.activated.connect(dialog.accept)
    dialog.setMinimumWidth(style.px(480))
    return dialog, editor


SCHEME_NAMES = (
    QT_TRANSLATE_NOOP("Words", "HSK 3.0 (2025 exam syllabus)"),
    QT_TRANSLATE_NOOP("Words", "HSK 3.0 (2021 standard)"),
    QT_TRANSLATE_NOOP("Words", "The most common English words"),
)


def export_said(
    count: int | None, name: str, only_new: bool, sentences: int = 0
) -> str:
    """What Export to Anki says once it's done."""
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
        return _tr("No words to export. Save a word first. {name} is empty.").format(
            name=name
        )
    said = _trn("%Ln word(s) written to {name}.", count).format(name=name)
    if sentences:
        #: after "12 words written to polyglotic-words.apkg."
        said += " " + _trn("And %Ln saved sentence(s).", sentences)
    return said


def heard_times(count: int) -> str:
    """How often a word was heard: "heard once", "heard 12 times"."""
    return _trn("heard %Ln time(s)", count)


def heard_line(heard: ExposureCount) -> str:
    """How often a word was heard, without deck counts (2909)."""
    parts = [heard_times(heard.heard) if heard.heard else _tr("not heard yet")]
    if heard.heard_by_you:
        parts.append(_trn("you said it %Ln time(s)", heard.heard_by_you))
    return " · ".join(parts)


def words_count(count: int) -> str:
    """Saved words: "1 word", "3 words"."""
    return _trn("%Ln word(s)", count)


def sentences_count(count: int) -> str:
    """Saved sentences in an export scope preview: "1 sentence", "3 sentences"."""
    return _trn("%Ln sentence(s)", count)


def _export_counts(
    learner: WordsLearner, only_new: bool, file: AnkiFormat
) -> tuple[int, int]:
    """Exact `(words, sentences)` that `learner` would write for `file`."""
    snapshot = learner.vocabulary.anki_words(only_new, file)
    learning = {
        e for e, s in snapshot.statuses.items() if s.status is WordStatus.LEARNING
    }
    words = 0
    for entry_id in learning | set(snapshot.saved):
        if entry_id in snapshot.leave_out:
            continue
        saved = snapshot.saved.get(entry_id)
        deck = snapshot.deck.get(entry_id) if entry_id in learning else None
        if (
            (saved is not None and saved.headword)
            or (deck is not None and deck.headword)
            or (
                (described := learner.describe(entry_id)) is not None
                and described.headword
            )
        ):
            words += 1
    return words, len(snapshot.sentences)


def export_scope_text(
    scope: str,
    deck_counts: tuple[int, int],
    csv_counts: tuple[int, int],
) -> str:
    """Language scope and exact item counts previewed in the Export to Anki menu."""
    deck_text = _tr("{words}, {sentences}").format(
        words=words_count(deck_counts[0]),
        sentences=sentences_count(deck_counts[1]),
    )
    if deck_counts == csv_counts:
        return _tr("{scope} · {counts}").format(scope=scope, counts=deck_text)
    csv_text = _tr("{words}, {sentences}").format(
        words=words_count(csv_counts[0]),
        sentences=sentences_count(csv_counts[1]),
    )
    return _tr("{scope} · {format_a}: {deck} · {format_b}: {csv}").format(
        scope=scope,
        format_a=".apkg",
        deck=deck_text,
        format_b=_tr("CSV"),
        csv=csv_text,
    )


def words_level_text(words: int) -> str:
    """A level said in words (polyglotic-hq 323), for Words and Learning."""
    if words <= 0:
        return _tr("No known words yet")
    return _tr("About {count} of the most common words").format(
        count=QLocale().toString(words)
    )


class Field(QLineEdit):
    """A text field whose placeholder uses the theme's dim colour."""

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


LANGUAGE_NAMES = {
    "zh": QT_TRANSLATE_NOOP("Words", "Chinese"),
    "en": QT_TRANSLATE_NOOP("Words", "English"),
}
OPEN_KEY = "words_open"


def language_of(learner: WordsLearner) -> str:
    return learner.language


def language_said(language: str) -> str:
    name = LANGUAGE_NAMES.get(language)
    return _tr(str(name)) if name else learned_name(language)


def heading(language: str, met: int | None) -> str:
    said = language_said(language)
    if met is None:
        return said
    return in_sentence(_trn("{language} · %Ln word(s) met", met), language=said)


class OpenLanguages:
    """Retained for settings compatibility; the unified list uses a language filter."""

    def __init__(self, store: SettingsStore | None = None) -> None:
        self._settings = SettingsSection(store)
        found = self._settings.values.get(OPEN_KEY)
        self.opened: dict[str, bool] = (
            {k: v for k, v in found.items() if isinstance(v, bool)}
            if isinstance(found, dict)
            else {}
        )

    def set(self, language: str, open_: bool) -> None:
        self.opened[language] = open_
        self._settings.save(lambda: {OPEN_KEY: dict(self.opened)})


class ProgressSection(QWidget):
    """One language's level and progress, summarized by the three tiles."""

    change_level_wanted = Signal()

    def __init__(self, learner: WordsLearner) -> None:
        super().__init__()
        self.learner = learner
        self.language = language_of(learner)
        self._detail_pending = True

        column = QVBoxLayout(self)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(12)

        self.lang_heading = label(language_said(self.language), "CardTitle")
        self.lang_heading.setObjectName(f"words.progress.{self.language}")
        self.lang_heading.hide()
        column.addWidget(self.lang_heading)

        level = Card()
        level.column.setContentsMargins(14, 10, 14, 10)
        self.level_card = level
        line = QHBoxLayout()
        self.level = label("", wrap=True)
        self.level.setObjectName("words.level")
        line.addWidget(self.level, 1)
        self.change_level = _button(_tr("Change"), "words.change_level")
        self.change_level.setAccessibleName(_tr("Change your level"))
        self.change_level.setProperty("kind", "small")
        self.change_level.clicked.connect(self.change_level_wanted)
        line.addWidget(self.change_level)
        level.add(line)
        column.addWidget(level)

        self.reading = label(_tr("Loading your words…"), "Dim", wrap=True)
        self.reading.setObjectName("words.reading")
        column.addWidget(self.reading)

        self.heard = HeardCard()
        self.summary = self.heard.tiles
        self.summary.setObjectName("words.summary")
        column.addWidget(self.heard)

    def refresh(self, *, show_heading: bool) -> None:
        self.lang_heading.setVisible(show_heading)
        if self.learner.reading_ahead:
            self._sync_visibility()
            return
        self._refresh_level()
        if not self._detail_pending:
            self.heard.refresh(self.learner)
        self._sync_visibility()

    def reveal_detail(self) -> None:
        self._detail_pending = False
        if not self.learner.reading_ahead:
            self.heard.refresh(self.learner)
        self._sync_visibility()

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
        self.level.setText(_tr("Your level: {level}").format(level=text))

    def _sync_visibility(self) -> None:
        reading = self.learner.reading_ahead
        show_detail = not reading and not self._detail_pending
        self.reading.setVisible(reading)
        self.level_card.setVisible(not reading)
        self.summary.setAccessibleDescription(self.heard.summary if show_detail else "")
        self.heard.setVisible(show_detail)


@dataclass(frozen=True)
class _Exported:
    path: Path
    only_new: bool
    entry_ids: tuple[EntryId, ...] | None
    file: AnkiFormat
    snapshot: AnkiWords
    learner: WordsLearner


class WordsPage(Page):
    """Words: three tabs (Sentences, Words, Progress), one list across languages."""

    change_level_wanted = Signal(str)
    links_wanted = Signal(bool)
    export_done = Signal()
    _written = Signal(object)

    def __init__(
        self,
        learners: WordsLearner | Sequence[WordsLearner],
        card: LookupCard | None,
        save_folder: SaveFolder | None = None,
        opened: OpenLanguages | None = None,
        speech: WordSpeech | None = None,
        *,
        local_keys: LocalKeys | None = None,
    ) -> None:
        super().__init__(_tr("Words"), WORDS_COLUMN)
        self.in_use = label("", "Dim", wrap=True)
        self.in_use.setObjectName("words.in_use")
        self.in_use.hide()
        self.content.addWidget(self.in_use)

        each = list(learners) if isinstance(learners, Sequence) else [learners]
        self.learners: list[WordsLearner] = list(each)
        self.opened = opened or OpenLanguages()
        self._card = card
        self._folder = save_folder or SaveFolder()
        self._speech = speech
        self._local_keys = local_keys or LocalKeys()
        self._say_it: SelectionReading | None = None
        self._clips: tuple[Callable[[str], bool], LineSpeaker] | None = None
        self._sentence_clips: (
            Callable[[Sequence[DeckSentence]], tuple[DeckSentence, ...]] | None
        ) = None
        self._history_lines: SessionIndex | None = None
        self._transcript_opener: Callable[[str, int], bool] | None = None
        self._history_finder: Callable[[str], None] | None = None
        self._look = CaptionLook()
        self._reading_options: (
            tuple[
                tuple[str, ...] | None,
                JapaneseReading | None,
                bool | None,
                bool | None,
                ReadingAppearance | None,
            ]
            | None
        ) = None
        self.undo_stack = UndoStack()
        self.destroyed.connect(self.undo_stack.finalize_all)
        self._initializing = True
        self._sheet = ""
        self._tabs_dirty = True
        self._dirty_tabs = {TAB_SENTENCES, TAB_WORDS, TAB_PROGRESS}
        self._anchor = ScrollAnchor()
        self._later = QTimer(self, singleShot=True)
        self._later.timeout.connect(self._run_refresh)
        self.exporting: threading.Thread | None = None
        self._written.connect(self._export_written)
        self.ask_remove: Callable[[int], bool] = self._ask_remove

        self._rows_by_language: dict[str, WordRows] = {}
        for learner in self.learners:
            self._rows_by_language[language_of(learner)] = self._make_rows(learner)
        self.rows = MultiWordRows(self._rows_by_language)

        # Header controls: tabs + language filter (2+ languages) + quiet Export to Anki…
        header = Flow(spacing=10, line_spacing=6)
        self.tabs = QTabBar()
        self.tabs.setObjectName("words.tabs")
        self.tabs.setDrawBase(False)
        self.tabs.setExpanding(False)
        self.tabs.setUsesScrollButtons(False)
        self.tabs.setAccessibleName(_tr("Words sections"))
        for title in (_tr("Sentences"), _tr("Words"), _tr("Progress")):
            self.tabs.addTab(title)
        self.tabs.currentChanged.connect(self._tab_changed)
        self.tabs.tabBarClicked.connect(self._tab_clicked)
        header.add_widget(self.tabs, 1)

        self.language_filter = Combo()
        self.language_filter.setObjectName("words.language_filter")
        self.language_filter.setAccessibleName(_tr("Filter by language"))
        self.language_filter.currentIndexChanged.connect(self._language_changed)
        header.addWidget(self.language_filter)

        # Temporary header Export to Anki… button (2912 replaces with export section)
        self.export_anki = _button(_tr("Export to Anki…"), "words.export_anki")
        self.export_anki.setProperty("kind", "quiet")
        self.export_anki.clicked.connect(self._open_export_menu)
        self._only_new = False
        header.addWidget(self.export_anki)
        self.content.addLayout(header)

        self.export_result = label("", "Dim", wrap=True)
        self.export_result.setObjectName("words.export_result")
        self.export_result.hide()
        self.content.addWidget(self.export_result)

        # Outer stack: 0 = tabs surface, 1 = opened word detail
        self._surface = QWidget()
        self._outer = _TabStack(self._surface)
        self._outer.setContentsMargins(0, 0, 0, 0)

        self._tabs_container = QWidget()
        self._tab_stack = _TabStack(self._tabs_container)
        self._tab_stack.setContentsMargins(0, 0, 0, 0)
        for _ in range(3):
            self._tab_stack.addWidget(QWidget())

        self._outer.addWidget(self._tabs_container)

        self._detail_word: UnifiedWord | None = None
        self._detail_return_tab = TAB_WORDS
        self._detail_return_scroll = 0
        self.word_detail = WordDetailView(
            on_back=self.close_word,
            on_toggle_save=self._detail_toggle_save,
            on_toggle_known=self._detail_toggle_known,
            on_toggle_ignore=self._detail_toggle_ignore,
            on_edit_note=self._detail_edit_note,
            on_listen=self._detail_listen,
            on_find_in_history=self._detail_find_in_history,
            local_keys=self._local_keys,
        )
        self.word_detail.heard.links_wanted.connect(self._on_links_wanted)
        self._outer.addWidget(self.word_detail)
        self.content.addWidget(self._surface)

        self._progress_sections: list[ProgressSection] = []
        self._build_sentences()
        self._rebuild_language_filter()

        self._initializing = False
        self.content.addStretch(1)
        bind_window_keys(self, self._local_keys, {WindowAction.FIND: self._focus_find})
        bar = self.verticalScrollBar()
        bar.rangeChanged.connect(self._settle_anchors)
        bar.actionTriggered.connect(self._cancel_anchors)

    # -- helpers -----------------------------------------------------------------------

    def _make_rows(self, learner: WordsLearner) -> WordRows:
        def text_for(entry_id: EntryId) -> WordText | None:
            return word_text(
                learner.describe(entry_id), learner.vocabulary.saved_word(entry_id)
            )

        return WordRows(
            text_for, learner.search_lines, getattr(learner, "az_keys", None)
        )

    def _learner_for(self, language: str) -> WordsLearner | None:
        return next((l for l in self.learners if language_of(l) == language), None)

    def _selected_language(self) -> str | None:
        if len(self.learners) < 2:
            return None
        data = self.language_filter.currentData()
        return str(data) if isinstance(data, str) else None

    def _active_learners(self) -> list[WordsLearner]:
        chosen = self._selected_language()
        if chosen is None:
            return list(self.learners)
        return [l for l in self.learners if language_of(l) == chosen]

    def _rebuild_language_filter(self) -> None:
        chosen = self.language_filter.currentData()
        self.language_filter.blockSignals(True)
        self.language_filter.clear()
        self.language_filter.addItem(_tr("All languages"), None)
        for learner in self.learners:
            code = language_of(learner)
            self.language_filter.addItem(language_said(code), code)
        at = self.language_filter.findData(chosen) if chosen is not None else 0
        self.language_filter.setCurrentIndex(max(0, at))
        self.language_filter.blockSignals(False)
        self.language_filter.setVisible(len(self.learners) >= 2)

    def _language_changed(self, _index: int) -> None:
        self._tabs_dirty = True
        self._recall_dirty = True
        self._dirty_tabs.update((TAB_SENTENCES, TAB_WORDS, TAB_PROGRESS))
        self._run_refresh()

    # -- building tabs -----------------------------------------------------------------

    def tab_built(self, tab: int) -> bool:
        pane = self._tab_stack.widget(tab)
        return pane is not None and pane.layout() is not None

    def _ensure_tab_built(self, tab: int) -> bool:
        if self.tab_built(tab):
            return False
        if tab == TAB_SENTENCES:
            self._build_sentences()
        elif tab == TAB_WORDS:
            self._build_words()
        else:
            self._build_progress()
        return True

    def _build_sentences(self) -> None:
        pane = self._tab_stack.widget(TAB_SENTENCES)
        assert pane is not None
        if pane.layout() is not None:
            return
        content = QVBoxLayout(pane)
        content.setContentsMargins(0, 0, 0, 0)
        content.setSpacing(16)
        from polyglotic_desktop.ui_next.session_recall import SessionRecall

        self._recall_sources: list[tuple[str, int]] = []
        self._recall_dirty = False
        self._recall_key: tuple[object, ...] | None = None
        self.sentence_recall = SessionRecall(
            self._load_saved_sentence_recall,
            toggle_text=_tr("Practise saved lines"),
            toggle_name="words.practise_saved_lines",
            empty_text=_tr("Save a few more lines with words to practise here."),
        )
        self.sentence_recall.setObjectName("words.sentence_recall")
        self.sentence_recall.line_wanted.connect(self._open_recall_source)
        self.sentence_recall.hide()
        self.sentence_recall.toggle.setEnabled(False)
        content.addWidget(self.sentence_recall)
        first = self.learners[0]
        learner = first if hasattr(first, "of") else None
        self.sentences = SavedSentences(
            lambda: self.learners[0].vocabulary,
            self._speech,
            language_of(first),
            undo=self.undo_stack,
            learner=learner,  # type: ignore[arg-type]
            vocabularies=lambda: [
                (language_of(l), l.vocabulary) for l in self._active_learners()
            ],
            local_keys=self._local_keys,
        )
        self.sentences.on_before_restore = lambda: show_owner_tab(self, TAB_SENTENCES)
        self.sentences.on_refreshed = self._on_sentences_refreshed
        self.sentences.links_wanted.connect(self._on_links_wanted)
        self.sentences.follow_look(self._look)
        self.sentences.use_transcript_opener(self._transcript_opener)
        self.sentences.use_history_lines(self._history_lines)
        if self._say_it is not None:
            self.sentences.use_say_it(self._say_it)
        if self._clips is not None:
            self.sentences.use_clips(*self._clips)
        if self._reading_options is not None:
            en, jp, rp, rsp, app = self._reading_options
            self.sentences.use_reading_options(
                enabled_languages=en,
                japanese=jp,
                reading_past=rp,
                respelling_past=rsp,
                appearance=app,
            )
        content.addWidget(self.sentences)

    def _on_sentences_refreshed(self) -> None:
        self._dirty_tabs.discard(TAB_SENTENCES)
        self._sync_sentence_recall()

    def _sync_sentence_recall(self) -> None:
        if not hasattr(self, "sentence_recall"):
            return
        active = self._active_learners()
        total = sum(l.vocabulary.saved_sentence_count for l in active)
        spoken_filter = self.sentences.spoken.currentData()
        has_sentences = total > 0 and self.sentences._opened_word is None
        if has_sentences and spoken_filter is not None:
            has_sentences = bool(self.sentences._view.rows)
        self.sentence_recall.toggle.setEnabled(has_sentences)
        self.sentence_recall.setVisible(has_sentences)
        key: tuple[object, ...] = (
            self._selected_language(),
            spoken_filter,
            total,
            has_sentences,
        )
        if not has_sentences:
            self.sentence_recall.reset(collapse=True)
            self._recall_dirty = False
        elif self._recall_dirty or key != self._recall_key:
            self.sentence_recall.reset(collapse=False)
            self._recall_dirty = False
        self._recall_key = key

    def _load_saved_sentence_recall(
        self,
    ) -> Iterator[tuple[RecallQuestion, ...] | None]:
        from polyglotic_desktop.ui_next.language_tags import filter_language_code
        from polyglotic_desktop.ui_next.session_recall import saved_sentences_recall

        spoken_filter = self.sentences.spoken.currentData()
        groups = []
        for learner in self._active_learners():
            items = learner.vocabulary.sentences
            if isinstance(spoken_filter, str) and spoken_filter:
                items = [
                    s
                    for s in items
                    if filter_language_code(s.spoken_language) == spoken_filter
                ]
            headwords = [w.headword for w in learner.vocabulary.saved_words]
            groups.append((language_of(learner), items, headwords))
        questions, sources = saved_sentences_recall(
            groups, allow_source=self._transcript_opener is not None
        )
        self._recall_sources = sources
        yield questions

    def _open_recall_source(self, index: int) -> None:
        if self._transcript_opener is None or not (
            0 <= index < len(self._recall_sources)
        ):
            return
        session_id, line_number = self._recall_sources[index]
        self._transcript_opener(session_id, line_number)

    def _build_words(self) -> None:
        pane = self._tab_stack.widget(TAB_WORDS)
        assert pane is not None
        if pane.layout() is not None:
            return
        content = QVBoxLayout(pane)
        content.setContentsMargins(0, 0, 0, 0)
        content.setSpacing(16)

        card = Card(_tr("Words"))
        self.words_card = card

        controls = Flow(spacing=8, line_spacing=6)
        self.show_filter = Segmented(
            [
                (WordShow.SAVED, _tr("Saved")),
                (WordShow.UNKNOWN, _tr("Unknown")),
                (WordShow.KNOWN, _tr("Known")),
                (WordShow.ALL, _tr("All")),
            ],
            WordShow.SAVED,
        )
        self.show_filter.setObjectName("words.show")
        self.show_filter.setAccessibleName(_tr("Show words"))
        self.show_filter.changed.connect(lambda _: self._refresh_words())
        controls.addWidget(self.show_filter)

        self.sort_filter = Combo()
        self.sort_filter.setObjectName("words.sort")
        self.sort_filter.setAccessibleName(_tr("Sort words"))
        self.sort_filter.addItem(_tr("Recent"), WordSort.RECENT)
        self.sort_filter.addItem(_tr("Most heard"), WordSort.MOST_HEARD)
        self.sort_filter.addItem(_tr("A–Z"), WordSort.AZ)
        self.sort_filter.currentIndexChanged.connect(lambda _: self._refresh_words())
        controls.addWidget(self.sort_filter)

        self.search = Field("words.search", _tr("Search words, readings or meanings"))
        self.search.setAccessibleName(_tr("Search words"))
        self.search.setClearButtonEnabled(True)
        clear = self.search.findChild(QToolButton)
        if clear is not None:
            clear.setAccessibleName(_tr("Clear search"))
            clear.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self._searching = QTimer(self, singleShot=True, interval=150)
        self._searching.timeout.connect(self._refresh_words)
        self.search.textChanged.connect(lambda _: self._searching.start())
        controls.add_widget(self.search, 1)
        card.add(controls)

        self.words_count_label = label("", "Dim")
        self.words_count_label.setObjectName("words.count")
        card.add(self.words_count_label)

        self.words_bar = SelectionBar("words.picked")
        self.words_bar.add(SAVE, _tr("Save"))
        self.words_bar.add(KNOWN, _tr("Mark known"))
        self.words_bar.add(NEW, _tr("Mark unknown"), "quiet")
        self.words_bar.add(IGNORE, _tr("Ignore"), "quiet")
        self.words_bar.add(REMOVE, _tr("Remove"), "quiet")
        card.add(self.words_bar)

        self.words = WordTable(
            "words.list",
            (
                Column.WORD,
                Column.MEANING,
                Column.SAVE,
                Column.KNOWN,
                Column.MORE,
            ),
            self.rows,
            any(l.is_chinese for l in self.learners),
            local_keys=self._local_keys,
        )
        self.words.setAccessibleName(_tr("Words"))
        self.words.removable = True
        self.words.remove_wanted.connect(self._remove_picked_saved)
        self.words.acted.connect(self._word_acted)
        self.words.picked_changed.connect(self.words_bar.show_count)
        self.words_bar.chosen.connect(self._for_picked)
        card.add(self.words)

        self.words_all = self._all_control(
            card, "words.all", self.words, self._refresh_words
        )
        self.words_note = label("", "Dim", wrap=True)
        self.words_note.setObjectName("words.empty")
        card.add(self.words_note)

        self.reading = label(_tr("Loading your words…"), "Dim", wrap=True)
        self.reading.setObjectName("words.words_reading")
        self.reading.hide()
        card.add(self.reading)

        content.addWidget(card)
        content.addSpacing(12)

    def _build_progress(self) -> None:
        pane = self._tab_stack.widget(TAB_PROGRESS)
        assert pane is not None
        if pane.layout() is not None:
            return
        content = QVBoxLayout(pane)
        content.setContentsMargins(0, 0, 0, 0)
        content.setSpacing(16)
        self._progress_layout = content
        self._progress_sections = []
        for learner in self.learners:
            self._add_progress_section(learner)

    def _add_progress_section(self, learner: WordsLearner) -> None:
        section = ProgressSection(learner)
        code = language_of(learner)
        section.change_level_wanted.connect(
            lambda c=code: self.change_level_wanted.emit(c)
        )
        self._progress_sections.append(section)
        self._progress_layout.addWidget(section)

    def _all_control(
        self, card: Card, name: str, table: WordTable, load: Refresh
    ) -> Button:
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
        button.setText(
            _tr("Show fewer")
            if button.isChecked()
            else _tr("Show all ({count})").format(count=count)
        )
        button.setVisible(count > first)
        return MAX_ROWS if button.isChecked() else first

    def _toggle_all(self, table: WordTable, button: QPushButton, load: Refresh) -> None:
        scroll, before, inner_h = self._anchor.capture(self, button)
        tall = table.height()
        load()
        if not button.isChecked() and scroll > 0:
            bar = self.verticalScrollBar()
            bar.setValue(bar.value() - (tall - table.height()))
            self._anchor.arm(button, before, inner_h)
            QTimer.singleShot(0, self, self._settle_anchors)

    # -- tab switching & refreshing ----------------------------------------------------

    def _tab_changed(self, _tab: int) -> None:
        self._cancel_anchors()
        if self._outer.currentIndex() == 1:
            self._outer.setCurrentIndex(0)
            self._detail_word = None
        self._apply_tab()
        self.verticalScrollBar().setValue(0)

    def _tab_clicked(self, tab: int) -> None:
        """Clicking any tab (including the selected one) closes the word and shows it."""
        if tab < 0 or self._outer.currentIndex() != 1:
            return
        if tab == self.tabs.currentIndex():
            self._tab_changed(tab)

    def select_tab(self, tab: int) -> WordsPage:
        """Open tab 0 (Sentences), 1 (Words), or 2 (Progress)."""
        if self._outer.currentIndex() == 1:
            self._outer.setCurrentIndex(0)
            self._detail_word = None
        if self.tabs.currentIndex() == tab:
            self._apply_tab()
        else:
            self.tabs.setCurrentIndex(tab)
        return self

    def _apply_tab(self) -> None:
        tab = self.tabs.currentIndex()
        built = self._ensure_tab_built(tab)
        if self._tab_stack.currentIndex() != tab:
            current = self._tab_stack.currentWidget()
            focused = QApplication.focusWidget()
            if current and focused and current.isAncestorOf(focused):
                self.setFocus(Qt.FocusReason.OtherFocusReason)
            self._tab_stack.setCurrentIndex(tab)
        self._styled(self._tab_stack.currentWidget())
        if tab in self._dirty_tabs:
            self._run_refresh()
        if built and tab == TAB_PROGRESS:
            defer = QTimer.singleShot
            defer(
                0,
                self,
                lambda: defer(BELOW_FOLD_DELAY_MS, self, self._reveal_progress),
            )

    def _reveal_progress(self) -> None:
        for section in self._progress_sections:
            section.reveal_detail()

    def learning_changed(self, what: str = "") -> None:
        if what == "curriculum":
            return
        self._tabs_dirty = True
        if what == "sentences":
            self._dirty_tabs.add(TAB_SENTENCES)
            self._recall_dirty = True
        else:
            self._dirty_tabs.update((TAB_WORDS, TAB_PROGRESS))
            if what in ("", "saved_words"):
                self._dirty_tabs.add(TAB_SENTENCES)
                self._recall_dirty = True
        if not self.isVisible():
            return
        if what == "exposures":
            if not self._later.isActive():
                self._later.start(HEARD_EVERY_MS)
        else:
            self._later.start(0)

    def showEvent(self, event: QShowEvent) -> None:
        self._refresh_tabs()
        if self.tabs.currentIndex() in self._dirty_tabs:
            self._run_refresh()
        super().showEvent(event)
        self._settle_anchors()

    def refresh(self) -> None:
        self._tabs_dirty = True
        self._dirty_tabs.update((TAB_SENTENCES, TAB_WORDS, TAB_PROGRESS))
        self._run_refresh()

    def _run_refresh(self) -> None:
        with spans.span("words.refresh"):
            if any(l.reading_ahead for l in self.learners):
                if self.tabs.currentIndex() == TAB_WORDS and self.tab_built(TAB_WORDS):
                    self._refresh_words()
                if self.tabs.currentIndex() == TAB_PROGRESS and self.tab_built(
                    TAB_PROGRESS
                ):
                    self._refresh_progress()
                return
            if self.tab_built(TAB_WORDS):
                self._sync_words_reading(False)
            tab = self.tabs.currentIndex()
            if self._outer.currentIndex() == 1 and self._detail_word is not None:
                self._refresh_detail()
            elif tab in self._dirty_tabs and self.tab_built(tab):
                if tab == TAB_SENTENCES:
                    self.sentences.refresh()
                elif tab == TAB_WORDS:
                    self._refresh_words()
                else:
                    self._refresh_progress()
                self._dirty_tabs.discard(tab)
            self._refresh_tabs()

    def _refresh_tabs(self) -> None:
        if (
            not self._tabs_dirty
            or self._initializing
            or any(l.reading_ahead for l in self.learners)
        ):
            return
        self._tabs_dirty = False
        active = self._active_learners()
        sentences = sum(l.vocabulary.saved_sentence_count for l in active)
        saved = sum(l.vocabulary.saved_word_count for l in active)
        for index, (title, count) in enumerate(
            ((_tr("Sentences"), sentences), (_tr("Words"), saved))
        ):
            text = f"{title} ({QLocale().toString(count)})"
            if self.tabs.tabText(index) != text:
                self.tabs.setTabText(index, text)
        if self.tabs.tabText(TAB_PROGRESS) != _tr("Progress"):
            self.tabs.setTabText(TAB_PROGRESS, _tr("Progress"))
        self._sync_sentence_recall()

    def _sync_words_reading(self, reading: bool) -> None:
        self.reading.setVisible(reading)
        for widget in (self.show_filter, self.sort_filter, self.search, self.words):
            widget.setVisible(not reading)
        if reading:
            self.words_count_label.hide()
            self.words_all.hide()
            self.words_note.hide()

    def _refresh_words(self) -> None:
        if not self.tab_built(TAB_WORDS):
            return
        show = self.show_filter.value()
        assert isinstance(show, WordShow)
        if show is not WordShow.SAVED and any(l.reading_ahead for l in self.learners):
            self._sync_words_reading(True)
            return
        self._sync_words_reading(False)
        sort = WordSort(str(self.sort_filter.currentData() or WordSort.RECENT))
        query = self.search.text()
        chosen_lang = self._selected_language()
        limit = MAX_ROWS if self.words_all.isChecked() else SAVED_WORDS_ROWS
        shown, total = word_list_page(
            self.learners,
            self._rows_by_language,
            language=chosen_lang,
            show=show,
            sort=sort,
            query=query,
            limit=limit,
        )
        multi = len(self.learners) >= 2 and chosen_lang is None
        self.words_count_label.setText(words_count(total))
        self.words_count_label.setVisible(bool(total))
        listed = self._list_limit(total, SAVED_WORDS_ROWS, self.words_all)
        items: list[Item] = []
        for entry in shown[:listed]:
            learner = self._learner_for(entry.language)
            if learner is None:
                continue
            row = learner.vocabulary.vocabulary_row(entry.entry_id)
            tag = (
                (spoken_tag_text(entry.language) or language_said(entry.language))
                if multi
                else ""
            )
            items.append(
                Item(
                    entry.entry_id,
                    heard_line(row.exposures),
                    status=row.status.status,
                    own=row.status.is_learners_own,
                    sentence=row.saved.source_sentence if row.saved else "",
                    note=row.saved.note if row.saved else "",
                    saved=row.saved is not None,
                    known=row.status.status is WordStatus.KNOWN,
                    language=entry.language,
                    language_tag=tag,
                )
            )
        self.words.set_items(items)
        if total > listed > SAVED_WORDS_ROWS:
            note = _tr("{count} more. Filter or search to find them.").format(
                count=total - MAX_ROWS
            )
        elif not items:
            if query.strip():
                note = _tr("No words match.")
            elif show is WordShow.SAVED:
                note = _tr(
                    "No saved words yet. Select a word in a caption, then choose Save."
                )
            else:
                note = _tr("No words yet. Words appear here after you hear them.")
        else:
            note = ""
        self.words_note.setText(note)
        self.words_note.setVisible(bool(note))
        self._dirty_tabs.discard(TAB_WORDS)

    def _refresh_progress(self) -> None:
        if not self.tab_built(TAB_PROGRESS):
            return
        active = {language_of(l) for l in self._active_learners()}
        show_heading = len(active) >= 2
        for section in self._progress_sections:
            visible = section.language in active
            section.setVisible(visible)
            if visible:
                section.refresh(show_heading=show_heading)

    # -- word row actions & opened word detail -----------------------------------------

    def _item_for_entry(self, entry_id: EntryId) -> Item | None:
        if not self.tab_built(TAB_WORDS):
            return None
        return next((i for i in self.words.words.items if i.entry_id == entry_id), None)

    def _word_acted(self, column: str, entry: str, cell: QRect) -> None:
        entry_id = EntryId(entry)
        item = self._item_for_entry(entry_id)
        lang = item.language if item is not None else language_of(self.learners[0])
        learner = self._learner_for(lang)
        if learner is None:
            return
        vocab = learner.vocabulary
        if column in (Column.WORD, Column.MEANING):
            self.open_word(entry_id, lang)
        elif column == Column.SAVE:
            if vocab.saved_word(entry_id) is not None:
                self._remove_saved_words(learner, [entry_id], keep_focus=False)
            else:
                self._save_entry(learner, entry_id)
        elif column == Column.KNOWN:
            current = vocab.status_of_entry(entry_id).status
            vocab.set_status(
                entry_id,
                WordStatus.NEW if current is WordStatus.KNOWN else WordStatus.KNOWN,
            )
        elif column == Column.EDIT:
            self._edit_note(learner, entry_id, cell)
        elif column == Column.MORE:
            self._open_word_menu(learner, entry_id, cell)

    def _save_entry(self, learner: WordsLearner, entry_id: EntryId) -> None:
        text = self.rows.text_for(language_of(learner), entry_id)
        learner.vocabulary.save(
            entry_id,
            text.headword if text else "",
            text.other if text else "",
            text.reading if text else "",
            text.meaning if text else "",
            LookupContext(""),
        )

    def _open_word_menu(
        self, learner: WordsLearner, entry_id: EntryId, cell: QRect
    ) -> None:
        vocab = learner.vocabulary
        saved = vocab.saved_word(entry_id) is not None
        status = vocab.status_of_entry(entry_id).status
        text = self.rows.text_for(language_of(learner), entry_id)
        menu = QMenu(self)
        menu.setObjectName("words.word_actions")
        if saved:
            menu.addAction(
                _tr("Edit note"),
                lambda: self._edit_note(learner, entry_id, cell),
            )
        if self._speech is not None and text is not None:
            menu.addAction(
                QApplication.translate("LineActions", "Listen"),
                lambda: self._speak_word(text.headword, language_of(learner)),
            )
        find_action = menu.addAction(
            _tr("Find in History"),
            lambda: self._find_in_history(text.headword if text else ""),
        )
        find_action.setObjectName("words.action.find_in_history")
        find_action.setEnabled(self._history_finder is not None and text is not None)
        if status is WordStatus.IGNORED:
            menu.addAction(
                _tr("Mark unknown"),
                lambda: vocab.set_status(entry_id, WordStatus.NEW),
            )
        else:
            menu.addAction(
                _tr("Ignore"),
                lambda: vocab.set_status(entry_id, WordStatus.IGNORED),
            )
        if saved:
            menu.addSeparator()
            menu.addAction(
                _tr("Remove"),
                lambda: self._remove_saved_words(learner, [entry_id], keep_focus=False),
            )
        self.menu = menu
        menu.popup(cell.bottomLeft())

    def _speak_word(self, word: str, language: str) -> None:
        if self._speech is None:
            return
        if self.sentences.reading is not None:
            self.sentences.reading.stop()
        self._speech.toggle(word, language)

    def _find_in_history(self, query: str) -> None:
        if self._history_finder is not None and query.strip():
            self._history_finder(query.strip())

    def open_word(self, entry_id: EntryId, language: str | None = None) -> None:
        """Open a word in its dedicated detail view under Words (2909)."""
        lang = language or next(
            (
                language_of(l)
                for l in self.learners
                if l.vocabulary.saved_word(entry_id) is not None
                or l.describe(entry_id) is not None
            ),
            language_of(self.learners[0]),
        )
        if self._outer.currentIndex() == 0:
            self._detail_return_tab = self.tabs.currentIndex()
            self._detail_return_scroll = self.verticalScrollBar().value()
        self._detail_word = UnifiedWord(lang, entry_id)
        self._refresh_detail()
        self._outer.setCurrentIndex(1)
        self._styled(self.word_detail)
        self.verticalScrollBar().setValue(0)

    def close_word(self) -> None:
        """Return from the opened word to the list at the same scroll place."""
        self._detail_word = None
        self._outer.setCurrentIndex(0)
        if self.tabs.currentIndex() != self._detail_return_tab:
            self.tabs.setCurrentIndex(self._detail_return_tab)
        else:
            self._apply_tab()
        scroll = self._detail_return_scroll
        QTimer.singleShot(
            0,
            self,
            lambda: (
                self.verticalScrollBar().setValue(scroll)
                if shiboken6.isValid(self)
                else None
            ),
        )

    def _refresh_detail(self) -> None:
        target = self._detail_word
        if target is None:
            return
        learner = self._learner_for(target.language)
        if learner is None:
            self.close_word()
            return
        vocab = learner.vocabulary
        row = vocab.vocabulary_row(target.entry_id)
        text = self.rows.text_for(target.language, target.entry_id)
        sentences = (
            [m.sentence for m in vocab.find_sentences("", target.entry_id)]
            if row.saved is not None
            else []
        )
        self.word_detail.populate(
            entry_id=target.entry_id,
            text=text,
            language=target.language,
            show_language_tag=len(self.learners) >= 2,
            saved=row.saved,
            status=row.status.status,
            heard_text=heard_line(row.exposures),
            history=self._history_lines,
            saved_sentences=sentences,
            examples=learner.examples(target.entry_id),
            speech=self._speech,
            opener=self._transcript_opener,
            has_history_finder=self._history_finder is not None and text is not None,
            line_speaker=self._clips[1] if self._clips is not None else None,
        )

    def _detail_toggle_save(self) -> None:
        target = self._detail_word
        if target is None or (learner := self._learner_for(target.language)) is None:
            return
        if learner.vocabulary.saved_word(target.entry_id) is not None:
            learner.vocabulary.unsave(target.entry_id)
        else:
            self._save_entry(learner, target.entry_id)
        self._refresh_detail()

    def _detail_toggle_known(self) -> None:
        target = self._detail_word
        if target is None or (learner := self._learner_for(target.language)) is None:
            return
        cur = learner.vocabulary.status_of_entry(target.entry_id).status
        learner.vocabulary.set_status(
            target.entry_id,
            WordStatus.NEW if cur is WordStatus.KNOWN else WordStatus.KNOWN,
        )
        self._refresh_detail()

    def _detail_toggle_ignore(self) -> None:
        target = self._detail_word
        if target is None or (learner := self._learner_for(target.language)) is None:
            return
        cur = learner.vocabulary.status_of_entry(target.entry_id).status
        learner.vocabulary.set_status(
            target.entry_id,
            WordStatus.NEW if cur is WordStatus.IGNORED else WordStatus.IGNORED,
        )
        self._refresh_detail()

    def _detail_edit_note(self) -> None:
        target = self._detail_word
        if target is None or (learner := self._learner_for(target.language)) is None:
            return
        self._edit_note(learner, target.entry_id)
        self._refresh_detail()

    def _detail_listen(self) -> None:
        target = self._detail_word
        if target is None:
            return
        text = self.rows.text_for(target.language, target.entry_id)
        if text is not None:
            self._speak_word(text.headword, target.language)

    def _detail_find_in_history(self) -> None:
        target = self._detail_word
        if target is None:
            return
        text = self.rows.text_for(target.language, target.entry_id)
        if text is not None:
            self._find_in_history(text.headword)

    def _edit_note(
        self, learner: WordsLearner, entry_id: EntryId, cell: QRect | None = None
    ) -> None:
        word = learner.vocabulary.saved_word(entry_id)
        if word is None:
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
            learner.vocabulary.edit_saved_word_note(entry_id, editor.toPlainText())

    def _for_picked(self, key: str) -> None:
        picked = self._picked_by_learner()
        if key == SAVE:
            for learner, entries in picked.items():
                for eid in entries:
                    if learner.vocabulary.saved_word(eid) is None:
                        self._save_entry(learner, eid)
        elif key in PICKED_STATUSES:
            for learner, entries in picked.items():
                learner.vocabulary.set_statuses(entries, PICKED_STATUSES[key])
        elif key == REMOVE:
            saved_by_learner = {
                learner: [
                    e for e in entries if learner.vocabulary.saved_word(e) is not None
                ]
                for learner, entries in picked.items()
            }
            total = sum(len(v) for v in saved_by_learner.values())
            if not total or not self.ask_remove(total):
                return
            for learner, entries in saved_by_learner.items():
                if entries:
                    self._remove_saved_words(learner, entries, keep_focus=False)
        self.words.let_go()

    def _picked_by_learner(self) -> dict[WordsLearner, list[EntryId]]:
        rows = sorted(i.row() for i in self.words.selectionModel().selectedRows())
        by_learner: dict[WordsLearner, list[EntryId]] = {}
        for r in rows:
            if r >= len(self.words.words.items):
                continue
            item = self.words.words.items[r]
            learner = self._learner_for(item.language) or self.learners[0]
            by_learner.setdefault(learner, []).append(item.entry_id)
        return by_learner

    def _remove_picked_saved(self, entries: Sequence[EntryId]) -> None:
        by_learner = self._picked_by_learner()
        if not by_learner and entries:
            by_learner = {self.learners[0]: list(entries)}
        for learner, ids in by_learner.items():
            saved = [e for e in ids if learner.vocabulary.saved_word(e) is not None]
            if saved:
                self._remove_saved_words(learner, saved, keep_focus=True)

    def _remove_saved_words(
        self,
        learner: WordsLearner,
        entries: Sequence[EntryId],
        *,
        keep_focus: bool = True,
    ) -> None:
        scroll_before = self.verticalScrollBar().value()

        def restore_scroll() -> None:
            def _apply() -> None:
                if shiboken6.isValid(self):
                    self.verticalScrollBar().setValue(scroll_before)

            if shiboken6.isValid(self):
                self.verticalScrollBar().setValue(scroll_before)
                QTimer.singleShot(0, self, _apply)

        remove_saved_words_with_undo(
            self,
            self.words,
            lambda: [item.entry_id for item in self.words.words.items],
            learner.vocabulary,
            entries,
            self.undo_stack,
            lambda n: _trn("%Ln word(s) removed — Undo", n),
            self._refresh_words,
            keep_focus=keep_focus,
            before_restore=lambda: show_owner_tab(self, TAB_WORDS),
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

    # -- temporary header Export to Anki… (2912 replaces with export section) ----------

    def _export_learner(self) -> WordsLearner:
        active = self._active_learners()
        return active[0] if active else self.learners[0]

    def _learner_export_scope(self, learner: WordsLearner) -> str:
        return export_scope_text(
            language_said(language_of(learner)),
            _export_counts(learner, self._only_new, AnkiFormat.DECK),
            _export_counts(learner, self._only_new, AnkiFormat.CSV),
        )

    def _combined_export_scope(self, learners: Sequence[WordsLearner]) -> str:
        deck_w = deck_s = csv_w = csv_s = 0
        for learner in learners:
            dw, ds = _export_counts(learner, self._only_new, AnkiFormat.DECK)
            cw, cs = _export_counts(learner, self._only_new, AnkiFormat.CSV)
            deck_w += dw
            deck_s += ds
            csv_w += cw
            csv_s += cs
        return export_scope_text(_tr("All languages"), (deck_w, deck_s), (csv_w, csv_s))

    def _add_export_actions(
        self, menu: QMenu, learner: WordsLearner, *, suffix: str = ""
    ) -> QAction:
        scope = menu.addAction(self._learner_export_scope(learner))
        scope.setObjectName(f"words.export_scope{suffix}")
        scope.setEnabled(False)
        menu.addSeparator()
        deck = menu.addAction(
            _tr("Anki deck (.apkg)"),
            partial(self._save_export, AnkiFormat.DECK, learner),
        )
        deck.setObjectName(f"words.export_deck{suffix}")
        deck.setEnabled(learner.deck_writer is not None and self.exporting is None)
        csv = menu.addAction(
            _tr("CSV"),
            partial(self._save_export, AnkiFormat.CSV, learner),
        )
        csv.setObjectName(f"words.export_csv{suffix}")
        csv.setEnabled(self.exporting is None)
        return scope

    def _set_scope_text(self, action: QAction, text: Callable[[], str]) -> None:
        action.setText(text())

    def _open_export_menu(self) -> None:
        active = self._active_learners() or [self.learners[0]]
        menu = QMenu(self.export_anki)
        menu.setObjectName("words.export_menu")
        refreshers: list[Callable[[], None]] = []
        if len(active) == 1:
            scope = self._add_export_actions(menu, active[0])
            refreshers.append(
                partial(
                    self._set_scope_text,
                    scope,
                    partial(self._learner_export_scope, active[0]),
                )
            )
        else:
            top_scope = menu.addAction(self._combined_export_scope(active))
            top_scope.setObjectName("words.export_scope")
            top_scope.setEnabled(False)
            menu.addSeparator()
            refreshers.append(
                partial(
                    self._set_scope_text,
                    top_scope,
                    partial(self._combined_export_scope, tuple(active)),
                )
            )
            for learner in active:
                code = language_of(learner)
                sub = menu.addMenu(language_said(code))
                sub.setObjectName(f"words.export_menu.{code}")
                sub_scope = self._add_export_actions(sub, learner, suffix=f".{code}")
                refreshers.append(
                    partial(
                        self._set_scope_text,
                        sub_scope,
                        partial(self._learner_export_scope, learner),
                    )
                )
        menu.addSeparator()
        only_new = QAction(_tr("Only words not yet exported in this format"), menu)
        only_new.setObjectName("words.export_only_new")
        only_new.setCheckable(True)
        only_new.setChecked(self._only_new)

        def on_only_new(checked: bool) -> None:
            self._set_only_new(checked)
            for refresh_scope in refreshers:
                refresh_scope()

        only_new.toggled.connect(on_only_new)
        menu.addAction(only_new)
        help_act = menu.addAction(
            _tr("Anki import help"),
            lambda: QDesktopServices.openUrl(QUrl(HELP_ANKI)),
        )
        help_act.setObjectName("words.anki_help")
        self.export_menu = menu
        menu.popup(self.export_anki.mapToGlobal(self.export_anki.rect().bottomLeft()))

    def _set_only_new(self, checked: bool) -> None:
        self._only_new = checked

    def _save_export(
        self, file: AnkiFormat, learner: WordsLearner | None = None
    ) -> None:
        target = learner or self._export_learner()
        stem = (
            f"polyglotic-words-{language_of(target)}"
            if len(self.learners) >= 2
            else "polyglotic-words"
        )
        write: Write
        if file is AnkiFormat.CSV:
            title = _tr("Export words to Anki")
            file_filter = _tr("CSVs (*.csv)")
            filename, write = f"{stem}.csv", write_csv
        else:
            title = _tr("Export an Anki deck")
            file_filter = _tr("Anki deck files (*.apkg)")
            filename = f"{stem}.apkg"
            write = partial(write_deck, attach_clips=self._sentence_clips)
        path, _ = QFileDialog.getSaveFileName(
            self, title, self._folder.start(filename), file_filter
        )
        if path:
            self._export(write, Path(path), file, target)

    def _export(
        self,
        write: Write,
        path: Path,
        file: AnkiFormat,
        learner: WordsLearner | None = None,
    ) -> None:
        if self.exporting is not None:
            return
        target = learner or self._export_learner()
        only_new = self._only_new
        words = target.vocabulary.anki_words(only_new, file)
        written = self._written

        def run() -> None:
            ids: tuple[EntryId, ...] | None
            try:
                ids = write(words, target, path)
            except OSError as problem:
                log.warning("Anki export not written: %s", type(problem).__name__)
                ids = None
            with contextlib.suppress(RuntimeError):
                written.emit(_Exported(path, only_new, ids, file, words, target))

        self.export_anki.setEnabled(False)
        self.export_result.setText(_tr("Saving {name}…").format(name=path.name))
        self.export_result.show()
        self.exporting = threading.Thread(target=run, name="anki export")
        self.exporting.start()

    @Slot(object)
    def _export_written(self, done: _Exported) -> None:
        self.exporting = None
        if done.entry_ids is not None:
            done.learner.vocabulary.mark_exported(
                done.entry_ids, done.file, snapshot=done.snapshot
            )
            self._folder.saved(done.path)
        words, sentences = words_and_sentences(done.entry_ids or ())
        count = None if done.entry_ids is None else words
        where = QDir.toNativeSeparators(str(done.path))
        self.export_result.setText(export_said(count, where, done.only_new, sentences))
        self.export_result.show()
        self.export_anki.setEnabled(True)
        self.export_done.emit()

    # -- styling, anchors, wiring & lifecycle ------------------------------------------

    def _cancel_anchors(self) -> None:
        self._anchor.clear()

    def _settle_anchors(self) -> None:
        if self._anchor.apply(self):
            QTimer.singleShot(0, self, self._finish_anchors)

    def _finish_anchors(self) -> None:
        self._anchor.apply(self, finish=True)

    def use_sheet(self, sheet: str) -> None:
        if sheet == self._sheet:
            return
        self._sheet = sheet
        bg = QColor(style.page_colour(style.current()))
        for surface in (self.viewport(), self.widget()):
            if surface is not None:
                palette = surface.palette()
                palette.setColor(QPalette.ColorRole.Window, bg)
                surface.setPalette(palette)
                surface.setAutoFillBackground(True)
        column = self.content.parentWidget()
        assert column is not None
        for w in self.children():
            if isinstance(w, QWidget) and w is not self.viewport():
                self._styled(w)
        for w in column.children():
            if isinstance(w, QWidget) and w is not self._surface:
                self._styled(w)
        if self._outer.currentIndex() == 1:
            self._styled(self.word_detail)
        else:
            self._styled(self._tab_stack.currentWidget())
        QApplication.postEvent(self, QEvent(QEvent.Type.StyleChange))

    def _styled(self, part: QWidget | None) -> None:
        if part is not None and self._sheet and part.styleSheet() != self._sheet:
            part.setStyleSheet(self._sheet)

    def childEvent(self, event: QChildEvent) -> None:
        super().childEvent(event)
        child = event.child()
        if (
            event.type() == QEvent.Type.ChildPolished
            and isinstance(child, QWidget)
            and child.isWindow()
            and not child.styleSheet()
        ):
            self._styled(child)

    def follow_look(self, look: CaptionLook) -> None:
        """Follow the caption word-links setting on Saved sentences and Word detail."""
        self._look = look
        if hasattr(self, "sentences"):
            self.sentences.follow_look(look)
        self.word_detail.heard.follow_look(look)

    def _on_links_wanted(self, on: bool) -> None:
        source = self.sender()
        updated = (
            self.sentences._links.look
            if source is self.sentences
            else self.word_detail.heard._links.look
        )
        self.follow_look(updated)
        self.links_wanted.emit(bool(on))

    def use_reading_options(
        self,
        *,
        enabled_languages: Iterable[str] | None = None,
        japanese: JapaneseReading | None = None,
        reading_past: bool | None = None,
        respelling_past: bool | None = None,
        appearance: ReadingAppearance | None = None,
    ) -> None:
        stored = tuple(enabled_languages) if enabled_languages is not None else None
        self._reading_options = (
            stored,
            japanese,
            reading_past,
            respelling_past,
            appearance,
        )
        self.sentences.use_reading_options(
            enabled_languages=stored,
            japanese=japanese,
            reading_past=reading_past,
            respelling_past=respelling_past,
            appearance=appearance,
        )

    def use_clips(self, has_clip: Callable[[str], bool], speaker: LineSpeaker) -> None:
        self._clips = has_clip, speaker
        self.sentences.use_clips(has_clip, speaker)

    def use_sentence_clips(
        self,
        attach: Callable[[Sequence[DeckSentence]], tuple[DeckSentence, ...]] | None,
    ) -> None:
        """Attach bounded owned sentence FLAC clips during Words -> Anki `.apkg` export."""
        self._sentence_clips = attach

    def use_history_lines(self, lines: SessionIndex | None) -> None:
        self._history_lines = lines
        self.sentences.use_history_lines(lines)

    def use_history_finder(self, finder: Callable[[str], None] | None) -> None:
        """Find in History searches kept transcripts on demand and stores nothing."""
        self._history_finder = finder

    def use_speech(self, speech: WordSpeech) -> None:
        self._speech = speech
        self.sentences.use_speech(speech)

    def use_say_it(self, reading: SelectionReading) -> None:
        self._say_it = reading
        self.sentences.use_say_it(reading)

    def use_transcript_opener(self, opener: Callable[[str, int], bool]) -> None:
        self._transcript_opener = opener
        self.sentences.use_transcript_opener(opener)

    def flush_undo(self) -> None:
        self.undo_stack.finalize_all()

    def closeEvent(self, event: QCloseEvent) -> None:
        self.flush_undo()
        super().closeEvent(event)

    def _focus_find(self) -> bool:
        if self._outer.currentWidget() is not self._tabs_container:
            return False
        tab = self.tabs.currentIndex()
        field = (
            self.sentences.search
            if tab == TAB_SENTENCES
            else self.search
            if tab == TAB_WORDS and self.tab_built(TAB_WORDS)
            else None
        )
        if field is None or not field.isVisible():
            return False
        field.setFocus(Qt.FocusReason.ShortcutFocusReason)
        field.selectAll()
        return True

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if (
            self._local_keys.window_action(self, event) is WindowAction.FIND
            and self._focus_find()
        ):
            event.accept()
            return
        if handle_words_page_key(event, self.tabs, self.undo_stack, self._stop_speech):
            event.accept()
            return
        super().keyPressEvent(event)

    def hideEvent(self, event: QHideEvent) -> None:
        self.sentences.stop_own()
        if not event.spontaneous():
            self.sentences.dismiss_undo_tiles()
        super().hideEvent(event)

    def _stop_speech(self) -> None:
        if self._say_it is not None:
            self._say_it.stop()
        if self._speech is not None:
            self._speech.stop()

    def add_learner(self, learner: WordsLearner) -> None:
        code = language_of(learner)
        if any(language_of(l) == code for l in self.learners):
            return
        self.learners.append(learner)
        self._rows_by_language[code] = self._make_rows(learner)
        if self.tab_built(TAB_PROGRESS):
            self._add_progress_section(learner)
        self._rebuild_language_filter()
        self._tabs_dirty = True
        self._dirty_tabs.update((TAB_SENTENCES, TAB_WORDS, TAB_PROGRESS))
        if self.isVisible():
            self._run_refresh()

    def show_in_use(self, running: Sequence[str], chosen: str | None) -> None:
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
        holding = [
            at
            for at, learner in enumerate(self.learners)
            if learner.vocabulary.sentence(SentenceId(sentence_id)) is not None
        ]
        if not holding:
            return None
        if self._selected_language() not in (None, language):
            self.language_filter.setCurrentIndex(0)
        self.select_tab(TAB_SENTENCES)
        return 0

    @property
    def first_progress(self) -> ProgressSection:
        self._ensure_tab_built(TAB_PROGRESS)
        return self._progress_sections[0]


def write_deck(
    words: AnkiWords,
    learner: WordsLearner,
    path: Path,
    *,
    attach_clips: Callable[[Sequence[DeckSentence]], tuple[DeckSentence, ...]]
    | None = None,
) -> tuple[EntryId, ...]:
    """Writes `words` (`Vocabulary.anki_words`) to `path` as an Anki deck."""
    if learner.deck_writer is None:
        raise RuntimeError("no deck file writer")
    pack = None if tier_of(learner.language) is Tier.FULL else learner.language
    export = words.export(learner.describe, pack, learner.language)
    sentences = (
        attach_clips(export.sentences)
        if attach_clips is not None and export.sentences
        else export.sentences
    )
    path.write_bytes(learner.deck_writer.build(export.notes, sentences=sentences))
    return export.entry_ids


def write_csv(
    words: AnkiWords, learner: WordsLearner, path: Path
) -> tuple[EntryId, ...]:
    """Writes `words` to `path` as a CSV for Anki, as UTF-8."""
    export = words.export(learner.describe, language=learner.language)
    path.write_text(export.text, encoding="utf-8", newline="")
    return export.entry_ids


Write = Callable[[AnkiWords, WordsLearner, Path], tuple[EntryId, ...]]


def _button(text: str, name: str) -> QPushButton:
    button = QPushButton(text)
    button.setObjectName(name)
    button.setCursor(Qt.CursorShape.PointingHandCursor)
    return button
