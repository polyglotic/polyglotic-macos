"""Library page: Collections overview (with embedded History), Sentences, and Words."""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterable, Sequence
from functools import partial
from typing import TYPE_CHECKING

from PySide6.QtCore import Qt, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QApplication, QFileDialog, QTabBar, QWidget
from shiboken6 import isValid

from polyglotic_desktop.core.learning.lookups import LookupContext
from polyglotic_desktop.core.learning.sentences import SentenceId
from polyglotic_desktop.core.learning.vocabulary import AnkiFormat, words_and_sentences
from polyglotic_desktop.core.listening.window_actions import WindowAction
from polyglotic_desktop.core.shared import EntryId, WordStatus
from polyglotic_desktop.core.shared.papers import HELP_ANKI
from polyglotic_desktop.dialog_widgets import single_shot_weak
from polyglotic_desktop.ui_next.heard_lines import WordDetailView
from polyglotic_desktop.ui_next.home import Page
from polyglotic_desktop.ui_next.kit import style
from polyglotic_desktop.ui_next.kit.controls import Combo, ScrollAnchor
from polyglotic_desktop.ui_next.kit.form import Lazy, SheetParts, named, note
from polyglotic_desktop.ui_next.kit.line_actions import (
    LocalKeys,
    bind_window_keys,
    key_tooltip,
)
from polyglotic_desktop.ui_next.kit.list_chrome import SearchField as Field
from polyglotic_desktop.ui_next.kit.list_chrome import TabStack as _TabStack
from polyglotic_desktop.ui_next.kit.list_chrome import action_button as _button
from polyglotic_desktop.ui_next.kit.list_keys import UndoStack
from polyglotic_desktop.ui_next.line_karaoke import LineSpeaker
from polyglotic_desktop.ui_next.main_window import WORDS_COLUMN
from polyglotic_desktop.ui_next.save_folder import SaveFolder
from polyglotic_desktop.ui_next.saved_sentence_readings import ReadingAppearance
from polyglotic_desktop.ui_next.selection_reading import SelectionReading
from polyglotic_desktop.ui_next.views.caption_window import CaptionLook
from polyglotic_desktop.ui_next.views.words import (
    MultiWordRows,
    WordRows,
    WordsLearner,
    WordText,
    word_text,
)
from polyglotic_desktop.ui_next.word_speech import WordSpeech
from polyglotic_desktop.ui_next.words_parts.collections_ops import (
    WordsCollectionsController,
)
from polyglotic_desktop.ui_next.words_parts.detail_ops import WordsDetailController
from polyglotic_desktop.ui_next.words_parts.export_ops import WordsExportController
from polyglotic_desktop.ui_next.words_parts.helpers import (
    HEARD_EVERY_MS,
    IGNORE,
    KNOWN,
    NEW,
    OUTER_DETAIL,
    OUTER_OVERVIEW,
    OUTER_SESSION,
    OUTER_WORD,
    SCHEME_NAMES,
    TAB_SENTENCES,
    TAB_TRANSCRIPTS,
    TAB_WORDS,
    _export_counts,
    export_said,
    export_scope_text,
    heard_line,
    heard_times,
    language_said,
    sentences_count,
    word_note_editor,
    words_count,
    words_level_text,
    write_csv,
    write_deck,
)
from polyglotic_desktop.ui_next.words_parts.page_ops import WordsLifecycle
from polyglotic_desktop.ui_next.words_parts.table_ops import WordsTableController

if TYPE_CHECKING:
    from PySide6.QtCore import QChildEvent
    from PySide6.QtGui import (
        QCloseEvent,
        QHideEvent,
        QKeyEvent,
        QResizeEvent,
        QShowEvent,
    )
    from PySide6.QtWidgets import QLabel, QMenu, QPushButton

    from polyglotic_desktop.core.collections.models import CollectionItem
    from polyglotic_desktop.core.collections.store import CollectionStore
    from polyglotic_desktop.core.learning.sentences import SavedSentence
    from polyglotic_desktop.core.learning.vocabulary import Vocabulary
    from polyglotic_desktop.core.listening.display import JapaneseReading
    from polyglotic_desktop.ports.anki_deck import DeckSentence
    from polyglotic_desktop.ports.history import SessionIndex
    from polyglotic_desktop.ui_next.collections.controller import CollectionsController
    from polyglotic_desktop.ui_next.collections.page import TranscriptEntry
    from polyglotic_desktop.ui_next.history_page import HistoryPage
    from polyglotic_desktop.ui_next.kit.controls import Card, Segmented
    from polyglotic_desktop.ui_next.saved_sentences import SavedSentences
    from polyglotic_desktop.ui_next.session_recall import SessionRecall
    from polyglotic_desktop.ui_next.word_table import SelectionBar, WordTable

__all__ = [
    "HEARD_EVERY_MS",
    "OUTER_DETAIL",
    "OUTER_OVERVIEW",
    "OUTER_SESSION",
    "OUTER_WORD",
    "SCHEME_NAMES",
    "TAB_SENTENCES",
    "TAB_TRANSCRIPTS",
    "TAB_WORDS",
    "Field",
    "QFileDialog",
    "WordsPage",
    "export_said",
    "export_scope_text",
    "heard_line",
    "heard_times",
    "language_said",
    "sentences_count",
    "word_note_editor",
    "words_count",
    "words_level_text",
    "write_csv",
    "write_deck",
]


_PICKED_STATUSES = {
    KNOWN: WordStatus.KNOWN,
    NEW: WordStatus.NEW,
    IGNORE: WordStatus.IGNORED,
}


def _tr(text: str) -> str:
    return QApplication.translate("Words", text)


class WordsPage(Page):
    """Library: two tabs (Sentences, Words), one list across languages."""

    links_wanted = Signal(bool)
    export_done = Signal()

    _written = Signal(object)
    _sentences: SavedSentences | None
    _sentence_recall: SessionRecall | None
    _word_detail: WordDetailView | None
    search: Field
    show_filter: Segmented
    sort_filter: Combo
    words_card: Card
    words_count_label: QLabel
    words_bar: SelectionBar
    words: WordTable
    words_all: QPushButton
    words_note: QLabel
    reading: QLabel
    menu: QMenu
    export_menu: QMenu

    def __init__(
        self,
        learners: WordsLearner | Sequence[WordsLearner],
        save_folder: SaveFolder | None = None,
        speech: WordSpeech | None = None,
        *,
        local_keys: LocalKeys | None = None,
        collection_store: CollectionStore | None = None,
    ) -> None:
        super().__init__(_tr("Library"), WORDS_COLUMN)
        self.viewport().setAutoFillBackground(False)
        if (body := self.widget()) is not None:
            body.setAutoFillBackground(False)
        self.in_use = note("", "words.in_use", "Dim", hidden=True)
        self.content.addWidget(self.in_use)

        self.learners = list(learners) if isinstance(learners, Sequence) else [learners]
        self._speech, self._local_keys = speech, local_keys or LocalKeys()
        self._say_it: SelectionReading | None = None
        self._clips: tuple[Callable[[str], bool], LineSpeaker] | None = None
        self._history_lines: SessionIndex | None = None
        self._transcript_opener: Callable[[str, int], bool] | None = None
        self._session_opener: Callable[[str], bool] | None = None
        self._look = CaptionLook()
        self.undo_stack = UndoStack()
        self.destroyed.connect(self.undo_stack.finalize_all)
        self._anchor = ScrollAnchor()
        self.exporting: threading.Thread | None = None
        self._lifecycle = WordsLifecycle(self)
        self._export_ctrl = WordsExportController(self, save_folder)
        self._detail = WordsDetailController(self)
        self._collections_ctrl = WordsCollectionsController(self, collection_store)
        rows_by_language = {l.language: self._make_rows(l) for l in self.learners}
        self._table = WordsTableController(self, rows_by_language)
        self.rows = MultiWordRows(rows_by_language)
        self._written.connect(self._export_ctrl.on_written)
        self.ask_remove: Callable[[int], bool] = self._detail.ask_remove
        self._init_controls()
        self._init_collections()
        self._sentences = self._sentence_recall = self._word_detail = None
        self._history_page: HistoryPage | None = None
        self._session_return_outer, self._session_return_scroll = OUTER_OVERVIEW, 0
        self._session_return_focus: QWidget | None = None
        self._lifecycle.rebuild_language_filter()
        if not any(l.reading_ahead for l in self.learners):
            self.collections.refresh()
        self._outer.setCurrentIndex(OUTER_OVERVIEW)
        self._lifecycle.initializing = False
        self.content.addStretch(1)
        bind_window_keys(
            self,
            self._local_keys,
            {
                WindowAction.FIND: self._lifecycle.focus_find,
                WindowAction.BACK: self._back_by_key,
            },
        )
        self._sync_back_tooltip()
        self._local_keys.watch(self, self._sync_back_tooltip)
        bar = self.verticalScrollBar()
        bar.rangeChanged.connect(self._settle_anchors)
        bar.actionTriggered.connect(self._anchor.clear)

    def _init_controls(self) -> None:
        self.export_anki = named(
            _button(_tr("Export to Anki…"), "words.export_anki"), kind="quiet"
        )
        self.export_anki.clicked.connect(
            lambda _on=False: self._export_ctrl.open_menu()
        )
        self.export_result = note("", "words.export_result", "Dim", hidden=True)
        self.language_filter = named(
            Combo(self), "words.language_filter", _tr("Filter by language")
        )
        self.language_filter.currentIndexChanged.connect(
            self._lifecycle.language_changed
        )
        self.language_filter.hide()
        self.tabs = named(QTabBar(), "words.tabs", _tr("Library sections"))
        self.tabs.setDrawBase(False)
        self.tabs.setExpanding(False)
        self.tabs.setUsesScrollButtons(False)
        for title in (_tr("Sentences"), _tr("Words"), _tr("Transcripts")):
            self.tabs.addTab(title)
        self.tabs.currentChanged.connect(self._tab_changed)
        self.tabs.tabBarClicked.connect(self._tab_clicked)

    def _init_collections(self) -> None:
        from polyglotic_desktop.ui_next.collections.controller import (
            CollectionsController,
        )
        from polyglotic_desktop.ui_next.collections.page import (
            CollectionDetailView,
            CollectionsOverview,
        )

        def plain(parent: QWidget | None = None) -> QWidget:
            w = QWidget(parent)
            w.setAutoFillBackground(False)
            return w

        self._surface = plain()
        self._outer = _TabStack(self._surface)
        self._outer.setContentsMargins(0, 0, 0, 0)
        self.collections_overview = CollectionsOverview(
            self._surface, export_button=self.export_anki
        )
        self.collections_overview.header_extras.addWidget(self.export_result)
        self.collections_detail = CollectionDetailView(self._surface, tabs=self.tabs)
        self._sentences_pane, self._words_pane = (
            plain(self.collections_detail),
            plain(self.collections_detail),
        )
        self.collections_detail.mount_embedded_panes(
            self._sentences_pane, self._words_pane
        )
        self.collections_detail.language_filter_changed.connect(
            self._lifecycle.on_detail_language_changed
        )
        ctrl = self._collections_ctrl
        self.collections = CollectionsController(
            self.collections_overview,
            self.collections_detail,
            ctrl.store,
            all_saved_items_provider=ctrl.all_saved_items,
            transcripts_provider=ctrl.transcripts_provider,
            word_label_provider=ctrl.word_label,
            sentence_label_provider=ctrl.sentence_label,
            language_labels={
                l.language: language_said(l.language) for l in self.learners
            },
            dialog_parent=self,
        )
        self.collections.overview_shown.connect(ctrl.on_overview_shown)
        self.collections.collection_opened.connect(ctrl.on_collection_opened)
        self.collections.open_transcript_wanted.connect(
            self._open_collection_transcript
        )
        self.collections.changed.connect(ctrl.on_mutated)
        self._word_detail_placeholder, self._session_placeholder = (
            plain(self._surface),
            plain(self._surface),
        )
        for view in (
            self.collections_overview,
            self.collections_detail,
            self._word_detail_placeholder,
            self._session_placeholder,
        ):
            self._outer.addWidget(view)
        self.content.addWidget(self._surface)
        col = self.content.parentWidget()
        assert col is not None
        outer, tabs = self._outer, self.tabs

        def at(index: int, tab: int | None = None) -> bool:
            return outer.currentIndex() == index and (
                tab is None or tabs.currentIndex() == tab
            )

        self._parts = SheetParts(
            self,
            lambda: (
                w
                for w in col.children()
                if isinstance(w, QWidget) and w is not self._surface
            ),
            (
                Lazy(self.collections_overview, lambda: at(OUTER_OVERVIEW)),
                Lazy(self.collections_detail.header, lambda: at(OUTER_DETAIL)),
                Lazy(self._sentences_pane, lambda: at(OUTER_DETAIL, TAB_SENTENCES)),
                Lazy(self._words_pane, lambda: at(OUTER_DETAIL, TAB_WORDS)),
                Lazy(self.in_use, lambda: not self.in_use.isHidden()),
            ),
            # language_filter is an off-screen backing combo for collection
            # filtering; qt_scrollarea_hcontainer is never shown because
            # horizontal scrolling is disabled on Page.
            skip=lambda w: (
                w is self.language_filter
                or w is self.in_use
                or w.objectName() == "qt_scrollarea_hcontainer"
            ),
        )

    def _make_rows(self, learner: WordsLearner) -> WordRows:
        def text_for(entry_id: EntryId) -> WordText | None:
            return word_text(
                learner.describe(entry_id), learner.vocabulary.saved_word(entry_id)
            )

        return WordRows(
            text_for, learner.search_lines, getattr(learner, "az_keys", None)
        )

    def _learner_for(self, language: str) -> WordsLearner | None:
        return next((l for l in self.learners if l.language == language), None)

    def _is_valid(self) -> bool:
        return isValid(self)

    def _is_find_action(self, event: QKeyEvent) -> bool:
        return self._local_keys.window_action(self, event) is WindowAction.FIND

    def _sync_back_tooltip(self) -> None:
        btn = self.collections_detail.back_button
        btn.setToolTip(
            key_tooltip(
                btn.text(), self._local_keys.window_key_label(WindowAction.BACK)
            )
        )

    def _back_by_key(self) -> bool:
        index = self._outer.currentIndex()
        if index == OUTER_SESSION and self._history_page and self._history_page.session:
            self._history_page.session.back_wanted.emit()
            return True
        if index == OUTER_WORD:
            self.close_word()
            return True
        if index == OUTER_DETAIL:
            self.collections.show_overview()
            return True
        return False

    def _word_text(self, language: str, item_id: str) -> WordText | None:
        return (
            self.rows.text_for(language, EntryId(item_id))
            if self._learner_for(language)
            else None
        )

    @staticmethod
    def _sentence_by_id(
        learner: WordsLearner, sentence_id: str
    ) -> SavedSentence | None:
        return learner.vocabulary.sentence(SentenceId(sentence_id))

    def _save_entry(self, learner: WordsLearner, entry_id: EntryId) -> None:
        text = self.rows.text_for(learner.language, entry_id)
        h, o, r, m = (
            (text.headword, text.other, text.reading, text.meaning)
            if text
            else ("", "", "", "")
        )
        vocab = learner.vocabulary
        vocab.run_admitted(lambda: vocab.save(entry_id, h, o, r, m, LookupContext("")))

    @staticmethod
    def _set_status(
        vocab: Vocabulary,
        entry_id: EntryId,
        name: str,
        *,
        toggle: bool = False,
        admit: bool = True,
    ) -> None:
        target = WordStatus[name]
        if toggle and vocab.status_of_entry(entry_id).status is target:
            target = WordStatus.NEW
        if admit:
            vocab.run_admitted(lambda: vocab.set_status(entry_id, target))
        else:
            vocab.set_status(entry_id, target)

    @staticmethod
    def _set_picked_status(
        learner: WordsLearner, entries: Sequence[EntryId], key: str
    ) -> None:
        if (status := _PICKED_STATUSES.get(key)) is not None:
            learner.vocabulary.set_statuses(entries, status)

    def _all_saved_items(
        self,
        saved_id: str,
        transcripts_provider: Callable[[], Sequence[TranscriptEntry]],
    ) -> tuple[CollectionItem, ...]:
        from polyglotic_desktop.core.collections.models import (
            CollectionItem,
            CollectionKind,
        )

        items: list[CollectionItem] = []
        for learner in self.learners:
            if learner.reading_ahead:
                continue
            lang, vocab = learner.language, learner.vocabulary
            items.extend(
                CollectionItem(saved_id, CollectionKind.WORD, lang, str(w.entry_id), "")
                for w in vocab.saved_words
            )
            items.extend(
                CollectionItem(saved_id, CollectionKind.SENTENCE, lang, str(s.id), "")
                for s in vocab.sentences
            )
        entries = (
            self.collections.transcripts.values()
            if hasattr(self, "collections") and self.collections._in_refresh
            else transcripts_provider()
        )
        items.extend(
            CollectionItem(
                saved_id, CollectionKind.TRANSCRIPT, e.language, e.session_id, ""
            )
            for e in entries
        )
        return tuple(items)

    _anki_format = staticmethod(lambda name: AnkiFormat(name.lower()))
    _words_and_sentences = staticmethod(lambda ids: words_and_sentences(tuple(ids)))
    _open_anki_help = staticmethod(lambda: QDesktopServices.openUrl(QUrl(HELP_ANKI)))
    _export_scope_counts = staticmethod(
        lambda learner, only_new, name: _export_counts(
            learner, only_new, AnkiFormat[name]
        )
    )

    def _selected_language(self) -> str | None:
        if self._collections_ctrl.language is not None:
            return self._collections_ctrl.language
        if len(self.learners) < 2:
            return None
        data = self.language_filter.currentData()
        return str(data) if isinstance(data, str) else None

    def _active_learners(self) -> list[WordsLearner]:
        chosen = self._selected_language()
        if chosen is None:
            return list(self.learners)
        return [l for l in self.learners if l.language == chosen]

    def tab_built(self, tab: int) -> bool:
        pane = {TAB_SENTENCES: self._sentences_pane, TAB_WORDS: self._words_pane}.get(
            tab
        )
        return pane is None or pane.layout() is not None

    def _tab_changed(self, _tab: int) -> None:
        self._anchor.clear()
        if self._outer.currentIndex() == OUTER_WORD:
            self._outer.setCurrentIndex(OUTER_DETAIL)
            self._detail.word = None
        self._lifecycle.apply_tab()
        self.verticalScrollBar().setValue(0)

    def _tab_clicked(self, tab: int) -> None:
        """Clicking any tab (including the selected one) closes the word and shows it."""
        if (
            tab >= 0
            and self._outer.currentIndex() == OUTER_WORD
            and tab == self.tabs.currentIndex()
        ):
            self._tab_changed(tab)

    def select_tab(self, tab: int) -> WordsPage:
        return self._lifecycle.select_tab(tab)

    def learning_changed(self, what: str = "") -> None:
        self._lifecycle.learning_changed(what)

    def showEvent(self, event: QShowEvent) -> None:
        self._lifecycle.before_show()
        super().showEvent(event)
        self._settle_anchors()

    def refresh(self) -> None:
        self._lifecycle.refresh()

    def open_word(self, entry_id: EntryId, language: str | None = None) -> None:
        self._detail.open_word(entry_id, language)

    def close_word(self) -> None:
        self._detail.close_word()

    def _settle_anchors(self) -> None:
        if self._anchor.apply(self):
            single_shot_weak(0, self, WordsPage._finish_anchors)

    def _finish_anchors(self) -> None:
        self._anchor.apply(self, finish=True)

    def use_sheet(self, sheet: str) -> None:
        self._parts.use(sheet)
        if self._word_detail is not None and self._outer.currentIndex() == OUTER_WORD:
            self._parts.reveal(self._word_detail)
        elif self._outer.currentIndex() == OUTER_SESSION and callable(
            apply := getattr(self._outer.widget(OUTER_SESSION), "set_theme", None)
        ):
            apply(style.current())

    def _styled(self, part: QWidget | None) -> None:
        if part is not None:
            self._parts.reveal(part)

    def childEvent(self, event: QChildEvent) -> None:
        super().childEvent(event)
        if (parts := getattr(self, "_parts", None)) is not None:
            parts.adopt(event)

    @property
    def sentence_recall(self) -> SessionRecall:
        if self._sentence_recall is None:
            self._table.build_sentences()
        assert self._sentence_recall is not None
        return self._sentence_recall

    @property
    def sentences(self) -> SavedSentences:
        if self._sentences is None:
            self._table.build_sentences()
            assert self._sentences is not None
            if self._lifecycle.sentences_refresh_pending and not any(
                l.reading_ahead for l in self.learners
            ):
                self._lifecycle.sentences_refresh_pending = False
                self._sentences.refresh()
                self._lifecycle.dirty_tabs.discard(TAB_SENTENCES)
        return self._sentences

    @property
    def word_detail(self) -> WordDetailView:
        return self._ensure_word_detail()

    def _ensure_word_detail(self) -> WordDetailView:
        if self._word_detail is not None:
            return self._word_detail
        detail = WordDetailView(
            on_back=self.close_word,
            on_toggle_save=self._detail.toggle_save,
            on_toggle_known=partial(self._detail.toggle_status, "KNOWN"),
            on_toggle_ignore=partial(self._detail.toggle_status, "IGNORED"),
            on_edit_note=self._detail.detail_edit_note,
            on_listen=self._detail.detail_listen,
            on_find_in_history=self._detail.detail_find_in_history,
            local_keys=self._local_keys,
        )
        detail.heard.links_wanted.connect(
            lambda on: self._table.on_links_wanted(detail.heard, on)
        )
        detail.heard.follow_look(self._look)
        current = self._outer.currentIndex()
        self._outer.removeWidget(self._word_detail_placeholder)
        self._word_detail_placeholder.deleteLater()
        self._outer.insertWidget(OUTER_WORD, detail)
        self._outer.setCurrentIndex(current)
        self._word_detail = detail
        return detail

    def follow_look(self, look: CaptionLook) -> None:
        """Follow the caption word-links setting on Saved sentences and Word detail."""
        self._look = look
        if self._sentences is not None:
            self._sentences.follow_look(look)
        if self._word_detail is not None:
            self._word_detail.heard.follow_look(look)

    def use_reading_options(
        self,
        *,
        enabled_languages: Iterable[str] | None = None,
        japanese: JapaneseReading | None = None,
        reading_past: bool | None = None,
        respelling_past: bool | None = None,
        appearance: ReadingAppearance | None = None,
    ) -> None:
        self._lifecycle.use_reading_options(
            enabled_languages=enabled_languages,
            japanese=japanese,
            reading_past=reading_past,
            respelling_past=respelling_past,
            appearance=appearance,
        )

    def _sentence_cb(self, name: str, *args: object) -> None:
        if self._sentences is not None:
            getattr(self._sentences, name)(*args)

    def use_clips(self, has_clip: Callable[[str], bool], speaker: LineSpeaker) -> None:
        self._clips = has_clip, speaker
        self._sentence_cb("use_clips", has_clip, speaker)

    def use_sentence_clips(
        self,
        attach: Callable[[Sequence[DeckSentence]], tuple[DeckSentence, ...]] | None,
    ) -> None:
        """Attach bounded owned sentence FLAC clips during Words -> Anki `.apkg` export."""
        self._export_ctrl.sentence_clips = attach

    def use_history_lines(self, lines: SessionIndex | None) -> None:
        self._history_lines = lines
        self._sentence_cb("use_history_lines", lines)

    def use_history_finder(self, finder: Callable[[str], None] | None) -> None:
        """Find in History searches kept transcripts on demand and stores nothing."""
        self._detail.history_finder = finder

    def use_speech(self, speech: WordSpeech) -> None:
        self._speech = speech
        self._sentence_cb("use_speech", speech)

    def use_say_it(self, reading: SelectionReading) -> None:
        self._say_it = reading
        self._sentence_cb("use_say_it", reading)

    def use_transcript_opener(self, opener: Callable[[str, int], bool]) -> None:
        self._transcript_opener = opener
        self._sentence_cb("use_transcript_opener", opener)

    def use_session_opener(self, opener: Callable[[str], bool]) -> None:
        """Open a whole transcript session (e.g. from Collection Detail)."""
        self._session_opener = opener

    def _open_collection_transcript(self, session_id: str) -> None:
        if self._session_opener is not None:
            self._session_opener(session_id)
        elif self._transcript_opener is not None:
            self._transcript_opener(session_id, 0)

    def flush_undo(self) -> None:
        self.undo_stack.finalize_all()

    def closeEvent(self, event: QCloseEvent) -> None:
        self.flush_undo()
        super().closeEvent(event)

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if not self._lifecycle.handle_key(event):
            super().keyPressEvent(event)

    def hideEvent(self, event: QHideEvent) -> None:
        if self._sentences is not None:
            self._sentences.stop_own()
            if not event.spontaneous():
                self._sentences.dismiss_undo_tiles()
        super().hideEvent(event)

    def _stop_speech(self) -> None:
        for player in (self._say_it, self._speech):
            if player is not None:
                player.stop()

    def add_learner(self, learner: WordsLearner) -> None:
        self._lifecycle.add_learner(learner)

    def show_in_use(self, running: Sequence[str], chosen: str | None) -> None:
        self._lifecycle.show_in_use(running, chosen)

    def open_sentence(self, language: str, sentence_id: str) -> int | None:
        return self._lifecycle.open_sentence(language, sentence_id)

    def use_collection_store(
        self,
        store: CollectionStore | None,
        *,
        transcripts_provider: Callable[[], Sequence[TranscriptEntry]] | None = None,
        on_changed: Callable[[], None] | None = None,
    ) -> None:
        self._collections_ctrl.use_store(
            store, transcripts_provider=transcripts_provider, on_changed=on_changed
        )

    def show_collections(self) -> CollectionsController:
        return self._collections_ctrl.show()

    def hide_collections(self) -> None:
        self._collections_ctrl.hide()

    def attach_history_page(self, page: HistoryPage) -> None:
        """Mount the deferred HistoryPage beneath Collections on Library Overview."""
        self._history_page = page
        page.set_embedded_in_library(
            True,
            on_open_session=self._open_embedded_session,
            on_close_session=self._close_embedded_session,
        )
        self.collections_overview.mount_history_widget(page)
        self._styled(page)
        self._outer.invalidate()
        self.updateGeometry()

    def show_history_section(self) -> None:
        """Show Library Overview and scroll smoothly to the embedded History section."""
        if (
            self._history_page is not None
            and self._history_page.session is not None
            and self._outer.currentIndex() == OUTER_SESSION
        ):
            return
        self.collections.show_overview()
        if (page := self._history_page) is not None:
            single_shot_weak(
                0,
                self,
                lambda w: (
                    w.ensureWidgetVisible(page, 0, 24)
                    if w._history_page is page and isValid(page)
                    else None
                ),
            )

    def _keep_gutter(self) -> None:
        if not (
            hasattr(self, "_outer") and self._outer.currentIndex() == OUTER_SESSION
        ):
            super()._keep_gutter()

    def fit_column(self) -> None:
        if not (
            hasattr(self, "_outer") and self._outer.currentIndex() == OUTER_SESSION
        ):
            super().fit_column()

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        self._sync_session_height()

    def _set_session_chrome(self, active: bool) -> None:
        title_item = self.content.itemAt(0)
        if title_item is not None and (title := title_item.widget()) is not None:
            title.setVisible(not active)
        self._column.setMaximumWidth(16_777_215 if active else style.px(self._width))
        margin = 0 if active else 24
        self._row.setContentsMargins(margin, margin, margin, margin)
        self.content.setSpacing(0 if active else 32)

    def _sync_session_height(self) -> None:
        if (
            self._outer.currentIndex() != OUTER_SESSION
            or (session := self._outer.currentWidget()) is None
        ):
            return
        margins = self._row.contentsMargins()
        target = max(
            style.px(360), self.viewport().height() - margins.top() - margins.bottom()
        )
        if session.minimumHeight() != target:
            session.setMinimumHeight(target)
        self._outer.invalidate()
        self._surface.updateGeometry()

    def _open_embedded_session(self, session: QWidget) -> None:
        if (current := self._outer.currentIndex()) != OUTER_SESSION:
            self._session_return_outer = current
            self._session_return_scroll = self.verticalScrollBar().value()
            win = self.window()
            focused = win.focusWidget() if win else QApplication.focusWidget()
            self._session_return_focus = (
                focused if focused and self.isAncestorOf(focused) else None
            )
        if (
            slot := self._outer.widget(OUTER_SESSION)
        ) is not None and slot is not session:
            self._outer.removeWidget(slot)
        if self._outer.indexOf(session) < 0:
            self._outer.insertWidget(OUTER_SESSION, session)
        if callable(apply := getattr(session, "set_theme", None)):
            apply(style.current())
        self._set_session_chrome(True)
        self._outer.setCurrentIndex(OUTER_SESSION)
        self._sync_session_height()
        self._outer.activate()
        self.verticalScrollBar().setValue(0)

    def _close_embedded_session(self, session: QWidget) -> None:
        was_showing = self._outer.currentWidget() is session
        if self._outer.indexOf(session) >= 0:
            self._outer.removeWidget(session)
        if self._outer.count() <= OUTER_SESSION:
            self._outer.insertWidget(OUTER_SESSION, self._session_placeholder)
        if not was_showing:
            return
        self._set_session_chrome(False)
        target = (
            self._session_return_outer
            if 0 <= self._session_return_outer < OUTER_SESSION
            else OUTER_OVERVIEW
        )
        scroll, focus = self._session_return_scroll, self._session_return_focus
        self._session_return_focus = None
        self._outer.setCurrentIndex(target)
        self._outer.invalidate()
        self._outer.activate()
        if (inner := self.widget()) is not None and (
            inner_layout := inner.layout()
        ) is not None:
            inner_layout.activate()
        bar = self.verticalScrollBar()
        bar.setValue(scroll)
        if bar.maximum() < scroll:
            single_shot_weak(
                0,
                self,
                lambda _w: bar.setValue(scroll) if isValid(bar) else None,
            )
        if focus is not None and isValid(focus) and focus.isVisible():
            focus.setFocus(Qt.FocusReason.OtherFocusReason)
