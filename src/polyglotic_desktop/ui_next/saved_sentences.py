"""Words' Saved sentences (polyglotic-hq 459; the user, 2026-11-14:
"filtering for a given save word or plain text search, matching on both
original / translation texts ... search from how they learnt it").

A card in each language's section of Words, after Saved words:
- **the search** - "Search saved sentences": a sentence with
  most of the query's words (each Chinese character a word) in what was
  said or its translation, best first (`Vocabulary.find_sentences`);
- **the filters** - a saved
  word: only the sentences it's in;
- **the sentences**, newest first with no search: each what was said, its
  translation, and a line with who said it and when; the line
  actions with their keys. `SHOWN` at first, then Show more.

Read when the card is first shown, not at the start (`Vocabulary`'s
sentences are read when first wanted). Holds caption text: never log it.
"""

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from itertools import islice
from time import perf_counter
from typing import TYPE_CHECKING

import shiboken6
from PySide6.QtCore import QSignalBlocker, Qt, QTimer, Signal
from PySide6.QtGui import QKeyEvent
from PySide6.QtWidgets import (
    QApplication,
    QHBoxLayout,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from polyglotic_desktop.core.learning.sentences import SavedSentence, SentenceId
from polyglotic_desktop.core.learning.vocabulary import Vocabulary
from polyglotic_desktop.core.listening.caption_model import Words
from polyglotic_desktop.core.listening.display import JapaneseReading
from polyglotic_desktop.core.listening.line_keys import LineKey
from polyglotic_desktop.core.listening.window_actions import WindowAction
from polyglotic_desktop.core.shared import EntryId
from polyglotic_desktop.core.shared.tunables import tunable
from polyglotic_desktop.perf import spans
from polyglotic_desktop.ports.dictionary import Example
from polyglotic_desktop.ports.history import SessionIndex, SessionLine
from polyglotic_desktop.ui_next.controls import Card, Flow, label
from polyglotic_desktop.ui_next.heard_lines import (
    HeardLines,
    back_button,
    populate_examples,
)
from polyglotic_desktop.ui_next.language_tags import (
    filter_language_code,
    spoken_tag_text,
)
from polyglotic_desktop.ui_next.languages import spoken_name
from polyglotic_desktop.ui_next.line_actions import (
    LocalKeys,
    bind_window_keys,
    listen_action,
    save_hint,
)
from polyglotic_desktop.ui_next.line_karaoke import (
    LineSpeaker,
    sentence_playback_target,
)
from polyglotic_desktop.ui_next.list_keys import (
    UndoEntry,
    UndoStack,
    apply_row_selection,
    copy_sentences_to_clipboard,
    handle_sentence_list_key,
    restore_sentence,
)
from polyglotic_desktop.ui_next.saved_sentence_history import (
    ArchiveOccurrence,
    backfill_spoken_languages,
    collect_sentences,
    kept_transcript_line,
    resolved_spoken,
    spoken_at_occurrences,
)
from polyglotic_desktop.ui_next.saved_sentence_readings import (
    ReadingAppearance,
    SentenceReadings,
)
from polyglotic_desktop.ui_next.saved_sentence_row import (
    SentenceRow,
    SentenceRowSource,
    SentenceUndoTile,
    open_transcript,
    saved_when,
)
from polyglotic_desktop.ui_next.saved_sentence_view import (
    SavedSentenceView,
    SentenceFilter,
)
from polyglotic_desktop.ui_next.selection_reading import SelectionReading
from polyglotic_desktop.ui_next.views.caption_window import CaptionLook
from polyglotic_desktop.ui_next.views.lookup import Learner
from polyglotic_desktop.ui_next.word_speech import WordSpeech

if TYPE_CHECKING:
    from polyglotic_desktop.app.transcript_player import TimedLine
    from polyglotic_desktop.ui_next.save_strip import SaveStripWidget
    from polyglotic_desktop.ui_next.views.save_strip import StripLine

SHOWN = 20
"""Sentences listed at first, and how many more Show more adds."""

SEARCH_AFTER_MS = 150
"""The search runs this long after the last key (as Your words')."""
CLIP_PLAYHEAD_MS = 16
"""Saved-clip karaoke refresh interval in ms (matches SessionPlayback)."""
OPENED_LIT_SEC = tunable(
    "words.opened_sentence_lit",
    2.0,
    "seconds",
    (0.5, 10.0),
    source=(
        "1744: the sentence the Saved toast's Open in Polyglotic lands on is lit "
        "as long as the Change link's (CROSSWALK row 64, about 2 s): long "
        "enough to find on a full page, gone before it reads as a state"
    ),
)
UNDO_TILE_SEC = tunable(
    "words.sentence_undo_tile",
    8.0,
    "seconds",
    (2.0, 20.0),
    source=(
        "2934: in-place Undo tile after deleting a saved sentence stays 8 s "
        "(long enough to notice and undo in place, short enough to clear on its own)"
    ),
)


@dataclass
class _PendingSentenceUndo:
    entry: UndoEntry
    slots: list[list[object]]  # mutable [display_index, SentenceUndoTile] pairs
    timer: QTimer


def _tr(text: str) -> str:
    return QApplication.translate("SavedSentences", text)


def _trn(text: str, n: int) -> str:
    return QApplication.translate("SavedSentences", text, None, n)


def found_said(found: int, total: int, searching: bool) -> str:
    """The line under the filters: how many sentences, or how many match."""
    if searching:
        return _trn("{found} of %Ln saved sentence(s)", total).format(found=found)
    return _trn("%Ln saved sentence(s)", total)


class SavedSentences(Card):
    """The Saved sentences card of one language's Words. `vocabulary` gives
    that language's vocabulary."""

    links_wanted = Signal(bool)

    def __init__(
        self,
        vocabulary: Callable[[], Vocabulary],
        speech: WordSpeech | None = None,
        language: str = "",
        *,
        undo: UndoStack | None = None,
        learner: Learner | None = None,
        vocabularies: Callable[[], Sequence[tuple[str, Vocabulary]]] | None = None,
        local_keys: LocalKeys | None = None,
    ) -> None:
        """Share the page's undo stack so Ctrl+Z reaches sentence and word removals."""
        super().__init__(
            _tr("Saved sentences"),
            _tr("Save a caption to keep it here"),
        )
        self.setObjectName("words.sentences")
        self.local_keys = local_keys or LocalKeys()
        self.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        self.vocabulary = vocabulary
        self._vocabularies = vocabularies
        self._sentence_owners: dict[SentenceId, tuple[str, Vocabulary]] = {}
        self.speech = speech
        self.reading: SelectionReading | None = None
        self.language = language
        self._readings = SentenceReadings(learner, language)
        from polyglotic_desktop.ui_next.word_links_control import (
            WordLinksToggle,
            word_links_button,
        )

        self._links = WordLinksToggle(CaptionLook())
        self._backfilled_history: SessionIndex | None = None
        self._editing_row: SentenceRow | None = None
        self.save_strip: SaveStripWidget | None = None
        self.has_clip: Callable[[str], bool] = lambda _sentence_id: False
        self.clip_speaker: LineSpeaker | None = None
        """Whether a sentence has its own recorded clip (`main`, 1128)."""
        self._clock: Callable[[], float] = perf_counter
        self._clip_karaoke: tuple[SentenceRow, TimedLine, float] | None = None
        self._clip_playhead = QTimer(self)
        self._clip_playhead.setInterval(CLIP_PLAYHEAD_MS)
        self._clip_playhead.setTimerType(Qt.TimerType.PreciseTimer)
        self._clip_playhead.timeout.connect(self._advance_clip_playhead)
        if speech is not None:
            speech.changed.connect(self._reading_changed)
        self.shown = SHOWN
        filters = Flow()
        self.search = QLineEdit()
        self.search.setObjectName("words.sentence_search")
        self.search.setPlaceholderText(_tr("Search saved sentences"))
        self.search.setAccessibleName(_tr("Search saved sentences"))
        self.search.setClearButtonEnabled(True)
        clear = self.search.findChild(QToolButton)
        if clear is not None:
            clear.setAccessibleName(_tr("Clear search"))
            clear.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self._searching = QTimer(self, singleShot=True, interval=SEARCH_AFTER_MS)
        self._searching.timeout.connect(self._search_changed)
        self.search.textChanged.connect(lambda _: self._searching.start())
        self.spoken = SentenceFilter()
        self.spoken.setObjectName("words.sentence_spoken")
        self.spoken.setAccessibleName(_tr("Filter by spoken language"))
        self.spoken.addItem(_tr("All spoken languages"), None)
        self.spoken.currentIndexChanged.connect(lambda _: self._filter_changed())
        self.spoken.hide()
        self.sort = SentenceFilter()
        self.sort.setObjectName("words.sentence_sort")
        self.sort.setAccessibleName(_tr("Newest first"))
        self.sort.addItem(_tr("Newest first"), "newest")
        self.sort.addItem(_tr("Oldest first"), "oldest")
        self.sort.currentIndexChanged.connect(lambda _: self._filter_changed())
        self.word = SentenceFilter()
        self.word.setSizeAdjustPolicy(SentenceFilter.SizeAdjustPolicy.AdjustToContents)
        self.word.setObjectName("words.sentence_word")
        self.word.setAccessibleName(_tr("Filter by saved word"))
        self.word.currentIndexChanged.connect(lambda _: self._word_chosen())
        self.links_button = word_links_button(self, "words.sentences.links")
        self.links_button.setChecked(self._links.is_on)
        self.links_button.clicked.connect(self._toggle_links)
        if self.title is not None:
            self.column.removeWidget(self.title)
            title_row = QHBoxLayout()
            title_row.setContentsMargins(0, 0, 0, 0)
            title_row.setSpacing(8)
            title_row.addWidget(self.title, 1)
            title_row.addWidget(self.links_button, 0, Qt.AlignmentFlag.AlignVCenter)
            self.column.insertLayout(0, title_row)
        self.back, back_line = back_button(self._back)
        self.add(back_line)
        bind_window_keys(self, self.local_keys, {WindowAction.BACK: self._back_by_key})
        filters.add_widget(self.search, 1)
        filters.addWidget(self.spoken)
        filters.addWidget(self.word)
        filters.addWidget(self.sort)
        self.add(filters)
        self.said = label("", "Dim", wrap=True)
        self.said.setObjectName("words.sentences_said")
        self.add(self.said)
        self.rows = QWidget()
        self.rows.setObjectName("words.sentence_rows")
        self.list = QVBoxLayout(self.rows)
        self.list.setContentsMargins(0, 0, 0, 0)
        self.list.setSpacing(6)
        self.add(self.rows)
        self.more = QPushButton(_tr("Show more"))
        self.more.setObjectName("words.sentences_more")
        self.more.setProperty("kind", "ghost")
        self.more.clicked.connect(self._show_more)
        line = QHBoxLayout()
        line.addWidget(self.more)
        line.addStretch(1)
        self.add(line)
        self.empty = label(_tr("Save a caption to keep it here"), "Dim", wrap=True)
        self.empty.setObjectName("words.sentences_empty")
        self.add(self.empty)
        self.heard = HeardLines()
        self.add(self.heard)
        self.examples = QWidget()
        self.examples.setObjectName("words.examples")
        self.example_rows = QVBoxLayout(self.examples)
        self.example_rows.setContentsMargins(0, 0, 0, 0)
        self.example_rows.setSpacing(6)
        self.examples.hide()
        self.add(self.examples)
        self._opened_word: EntryId | None = None
        self._view = SavedSentenceView()
        self._selection = self._view.selection
        self._undo = undo if undo is not None else UndoStack()
        self._undo_entries: list[_PendingSentenceUndo] = []
        self._suppress_undo_refresh = False
        self.on_before_restore: Callable[[], None] | None = None
        self.on_refreshed: Callable[[], None] | None = None
        self.on_word_closed: Callable[[], None] | None = None  # Back's tab (page)

    @property
    def undo_tiles(self) -> list[SentenceUndoTile]:
        """Active in-place Undo tiles, in list order."""
        pairs = [
            (int(pair[0]), pair[1])
            for pending in self._undo_entries
            for pair in pending.slots
            if isinstance(pair[0], int)
            and isinstance(pair[1], SentenceUndoTile)
            and shiboken6.isValid(pair[1])
        ]
        pairs.sort(key=lambda item: item[0])
        return [tile for _, tile in pairs]

    def dismiss_undo_tiles(self) -> None:
        """Clear and finalize every active in-place Undo tile."""
        if not self._undo_entries:
            return
        self._suppress_undo_refresh = True
        try:
            for pending in list(self._undo_entries):
                self._undo.finalize_through(pending.entry)
                if pending in self._undo_entries:
                    self._remove_undo_widgets(pending, shift_after=True)
        finally:
            self._suppress_undo_refresh = False
        if shiboken6.isValid(self):
            self.refresh()

    def _search_changed(self) -> None:
        if self._undo_entries:
            self.dismiss_undo_tiles()
            return
        self.refresh()

    def _filter_changed(self) -> None:
        if self._undo_entries:
            self.dismiss_undo_tiles()
            return
        self.refresh()

    @property
    def _row_list(self) -> list[SentenceRow]:
        return self._view.rows

    def selected_sentences(self) -> list[SavedSentence]:
        """Currently selected sentences in display order."""
        return [
            self._row_list[index].sentence
            for index in self._selection.ordered()
            if index < len(self._row_list)
        ]

    def reveal_after_layout(
        self, area: QScrollArea, row: SentenceRow, *, centre: bool = False
    ) -> None:
        """Reveal a current row after queued layouts, never a replaced surface;
        `centre`: in the middle of the view if it fits."""
        self._view.reveal_after_layout(area, row, centre=centre)

    def select_newest(self) -> SentenceRow | None:
        """Select the newest save, wherever the learner's sort puts it.

        Opening Saved sentences is an explicit destination, so filters that
        could hide the save are cleared.  The chosen sort is kept.
        """
        return self._select_saved(None)

    def select_sentence(self, saved: str) -> SentenceRow | None:
        """Select one save, as `select_newest` (the Saved toast's Open in
        Polyglotic, 1744): None if it isn't saved here."""
        return self._select_saved(SentenceId(saved))

    def _vocabs(self) -> list[tuple[str, Vocabulary]]:
        if self._vocabularies is not None:
            return list(self._vocabularies())
        return [(self.language, self.vocabulary())]

    def _owner(self, sentence_id: SentenceId) -> tuple[str, Vocabulary]:
        found = self._sentence_owners.get(sentence_id)
        if found is not None:
            return found
        for lang, vocab in self._vocabs():
            if vocab.sentence(sentence_id) is not None:
                return lang, vocab
        return self.language, self.vocabulary()

    def _select_saved(self, sentence_id: SentenceId | None) -> SentenceRow | None:
        vocabs = self._vocabs()
        if sentence_id is not None and not any(
            v.sentence(sentence_id) is not None for _, v in vocabs
        ):
            return None
        ordered = sorted(
            (s for _, v in vocabs for s in v.sentences),
            key=lambda s: s.saved_at,
            reverse=True,
        )
        if sentence_id is None and ordered:
            sentence_id = ordered[0].id
        if sentence_id is not None:
            self._leave_word_view()
            self._set_filters()
            if self.sort.currentData() == "oldest":
                ordered.reverse()
            at = next(
                i for i, sentence in enumerate(ordered) if sentence.id == sentence_id
            )
            self.shown = max(self.shown, at + 1)
        self._view.request(
            [sentence_id] if sentence_id is not None else [], sentence_id is not None
        )
        self.refresh(ordered=ordered)
        return next(
            (row for row in self._row_list if row.sentence_id == sentence_id), None
        )

    def light(self, row: SentenceRow) -> None:
        """Light `row` as a hover does for `OPENED_LIT_SEC`, so the eye finds
        the sentence just opened (1744)."""

        def lit(on: bool) -> None:  # a stylesheet property, as `selected`
            if shiboken6.isValid(row):
                row.setProperty("lit", on)
                row.style().unpolish(row)
                row.style().polish(row)

        lit(True)
        QTimer.singleShot(round(OPENED_LIT_SEC.value * 1000), lambda: lit(False))

    def copy_selected(self) -> bool:
        """Copy selected sentences to the clipboard with a themed toast."""
        return copy_sentences_to_clipboard(self, self.selected_sentences())

    def open_word(self, entry_id: EntryId, examples: Sequence[Example] = ()) -> None:
        """Show the saved sentences containing an opened word."""
        self._opened_word = entry_id
        saved = self.vocabulary().saved_word(entry_id)
        choices = [(saved.headword, entry_id)] if saved is not None else []
        self._fill_filter(self.word, _tr("All saved words"), choices)
        self._set_filters(self.word.findData(entry_id))
        if self.title is not None:
            self.title.setText(
                _tr("Heard in: {word}").format(word=self.word.currentText())
            )
        self._show_examples(examples)
        self.back.show()
        self.refresh()

    def _show_heard(self, entry_id: EntryId) -> None:
        """Saved-from line first, then kept lines History linked to the word, each once."""
        self.heard.open(
            self.history_lines,
            entry_id,
            {(r.sentence.session_id, r.sentence.line_number) for r in self._row_list},
            self.speech,
            self.language,
            self.transcript_opener,
            saved_from=self.vocabulary().saved_word(entry_id),
            skip_texts={r.sentence.original.strip() for r in self._row_list},
            line_speaker=self.clip_speaker,
        )

    def _word_chosen(self) -> None:
        """Choosing another word, or all, in the filter leaves an opened
        word's view, so its "Heard in" title can't stay behind (2874)."""
        opened = self._opened_word
        if opened is not None and self.word.currentData() != opened:
            self._leave_word_view()
        self._filter_changed()

    def _back(self) -> None:
        closed = self.on_word_closed
        self.close_word()
        if closed is not None:
            closed()

    def _set_filters(self, word_index: int = 0) -> None:
        if self._undo_entries:
            self.dismiss_undo_tiles()
        self.search.clear()
        self._searching.stop()
        for combo, index in (
            (self.spoken, 0),
            (self.word, word_index),
        ):
            with QSignalBlocker(combo):
                combo.setCurrentIndex(index)

    def close_word(self) -> None:
        """Return from a word's Heard in list to all saved sentences."""
        if self._undo_entries:
            self.dismiss_undo_tiles()
        self._leave_word_view()
        with QSignalBlocker(self.word):
            self.word.setCurrentIndex(0)
        self.refresh()

    def _leave_word_view(self) -> None:
        self._opened_word = None
        self.on_word_closed = None  # a word opened elsewhere returns nowhere
        self.back.hide()
        self.heard.clear()
        self._show_examples(())
        if self.title is not None:
            self.title.setText(_tr("Saved sentences"))

    def _show_examples(self, examples: Sequence[Example]) -> None:
        populate_examples(self.examples, self.example_rows, examples)

    def use_speech(self, speech: WordSpeech) -> None:
        """Use the app-wide speaker for rows made now and on later refreshes."""
        if self.speech is speech:
            return
        if self.speech is not None:
            self.speech.changed.disconnect(self._reading_changed)
        self.speech = speech
        speech.changed.connect(self._reading_changed)
        for row in self._row_list:
            row.speech = speech

    history_lines: SessionIndex | None = None
    """History's lines, when History is on (`main`, 1888): the editor then
    fixes, and restores, a sentence's transcript line with it."""

    def _toggle_links(self, on: bool) -> None:
        updated = self._links.toggle(bool(on))
        self.heard.follow_look(updated)
        if self._row_list:
            self.refresh()
        self.links_wanted.emit(bool(on))

    def follow_look(self, look: CaptionLook) -> None:
        """Follow the caption setting for word links on saved sentences."""
        changed = self._links.sync(look)
        with QSignalBlocker(self.links_button):
            self.links_button.setChecked(self._links.is_on)
        self.heard.follow_look(look)
        if changed and self._row_list:
            self.refresh()

    def use_reading_options(
        self,
        *,
        enabled_languages: Iterable[str] | None = None,
        japanese: JapaneseReading | None = None,
        reading_past: bool | None = None,
        respelling_past: bool | None = None,
        appearance: ReadingAppearance | None = None,
    ) -> None:
        """Configure sentence readings and 2866's Colour readings hook."""
        changed = self._readings.configure(
            enabled_languages=enabled_languages,
            japanese=japanese,
            reading_past=reading_past,
            respelling_past=respelling_past,
            appearance=appearance,
        )
        if changed and self._row_list:
            self.refresh()

    def _backfill_spoken_languages(self, vocabulary: Vocabulary) -> None:
        history = self.history_lines
        if history is None or self._backfilled_history is history:
            return
        self._backfilled_history = history
        missing = (
            sentence
            for sentence in vocabulary.sentences
            if not sentence.spoken_language
            and sentence.session_id is not None
            and sentence.line_number is not None
        )

        def fill_next() -> None:
            if self.history_lines is not history or self.vocabulary() is not vocabulary:
                return
            batch = tuple(islice(missing, SHOWN))
            if not batch:
                return
            backfill_spoken_languages(vocabulary, history, batch, page_size=SHOWN)
            QTimer.singleShot(0, self, fill_next)

        QTimer.singleShot(0, self, fill_next)

    def use_history_lines(self, lines: SessionIndex | None) -> None:
        """Read the exact archived line for spoken labels and transcript edits."""
        if lines is self.history_lines:
            return
        self.history_lines = lines
        self._backfilled_history = None
        if lines is None and not self.vocabulary().has_spoken_languages():
            with QSignalBlocker(self.spoken):
                self.spoken.setCurrentIndex(0)
        if self._row_list:
            self.refresh()

    def _row_target(self, row: SentenceRow):
        return sentence_playback_target(
            row.sentence, row.language or self._owner(row.sentence_id)[0]
        )

    def _sentence_has_recording(
        self, sentence: SavedSentence, spoken_code: str
    ) -> bool:
        if (
            self.clip_speaker is not None
            and self.clip_speaker._effective_resolver() is not None
        ):
            target = sentence_playback_target(
                sentence, spoken_code or self._owner(sentence.id)[0]
            )
            return self.clip_speaker.has_recording(target)
        return self.has_clip(sentence.id)

    def use_clips(self, has_clip: Callable[[str], bool], speaker: LineSpeaker) -> None:
        """Saved sentences' Listen plays a sentence's own clip first (1128)."""
        self.has_clip = has_clip
        if self.clip_speaker is not speaker:
            if self.clip_speaker is not None:
                self.clip_speaker.changed.disconnect(self._reading_changed)
                self.clip_speaker.clip_started.disconnect(self._clip_started)
            self.clip_speaker = speaker
            speaker.changed.connect(self._reading_changed)
            speaker.clip_started.connect(
                self._clip_started, Qt.ConnectionType.QueuedConnection
            )
        for row in self._row_list:
            row.set_has_clip(self._sentence_has_recording(row.sentence, row.language))
        self._reading_changed()

    def use_say_it(self, reading: SelectionReading) -> None:
        """Read saved sentences through the app-wide Say it path."""
        if self.reading is reading:
            return
        if self.reading is not None:
            self.reading.changed.disconnect(self._reading_changed)
            self.reading.lit.disconnect(self._said_now)
        self.reading = reading
        reading.changed.connect(self._reading_changed)
        reading.lit.connect(self._said_now)

    def stop_own(self) -> None:
        """Stop Say it or clip playback only if it plays one of these rows."""
        if self.reading is not None:
            for row in self._row_list:
                self.reading.stop_for(row)
        if self.clip_speaker is not None and any(
            self.clip_speaker.playing(
                row.sentence.original,
                self._owner(row.sentence_id)[0],
                row.sentence_id,
            )
            for row in self._row_list
        ):
            self._clear_clip_karaoke()
            self.clip_speaker.stop()

    def _row_clicked(self, row: SentenceRow, shift: bool, ctrl: bool) -> None:
        self._view.cancel_queued_reveal()
        try:
            index = self._row_list.index(row)
        except ValueError:
            return
        changed = self._selection.click(
            index, len(self._row_list), shift=shift, ctrl=ctrl
        )
        apply_row_selection(
            self,
            self._row_list,
            self._selection,
            changed,
            self._view.set_row_selected,
            focus_current=False,
        )

    def _stop_speech(self) -> None:
        if self.reading is not None:
            self.reading.stop()
        if self.speech is not None:
            self.speech.stop()

    def _back_by_key(self) -> bool:
        if not self.back.isVisible():
            return False
        self._back()
        return True

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if (
            self.local_keys.window_action(self, event) is WindowAction.BACK
            and self._back_by_key()
        ):
            event.accept()
            return
        chosen = [i for i in self._selection.ordered() if i < len(self._row_list)]
        action = self.local_keys.line_action(self, event)
        if action is not None and chosen:
            at = self._selection.current
            one = self._row_list[at if at in chosen else chosen[0]]
            acts: dict[LineKey, Callable[[], None]] = {
                LineKey.SAVE: lambda: self._remove_rows(
                    [self._row_list[i] for i in chosen]
                ),
                LineKey.LISTEN: one.play.click,
                LineKey.EDIT: one.edit.click,
                LineKey.SHOW_IN_TRANSCRIPT: one.show_in_transcript.trigger,
            }
            if action in acts:
                acts[action]()
                event.accept()
                return
        if handle_sentence_list_key(
            self,
            event,
            self._row_list,
            self._selection,
            self._undo,
            self._view.set_row_selected,
            on_stop_speech=self._stop_speech,
            on_copy=self.copy_selected,
            copy_key=action is LineKey.COPY,
            on_remove=lambda idxs: self._remove_rows(
                [self._row_list[i] for i in idxs], focus_next=True
            ),
            on_play=lambda i: self._play(self._row_list[i]),
        ):
            event.accept()
            return
        super().keyPressEvent(event)

    # -- the filters -------------------------------------------------------------

    def _fill_filters(self, vocabs: Sequence[tuple[str, Vocabulary]]) -> None:
        chosen = self.word.currentData()
        if self.word.count() == 0 or (
            chosen is not None and all(v.saved_word(chosen) is None for _, v in vocabs)
        ):
            self._fill_filter(self.word, _tr("All saved words"), [])
        self.word.before_use = self._fill_word_filter
        self.spoken.before_use = self._fill_spoken_filter

    def _fill_spoken_filter(self) -> None:
        vocabs = self._vocabs()
        for _, v in vocabs:
            self._backfill_spoken_languages(v)
        saved = [s for _, v in vocabs for s in v.sentences]
        archive_spoken = spoken_at_occurrences(
            self.history_lines,
            (sentence for sentence in saved if not sentence.spoken_language),
            page_size=SHOWN,
        )
        resolved = [
            filter_language_code(resolved_spoken(row, archive_spoken)) for row in saved
        ]
        choices = sorted((spoken_name(code), code) for code in set(resolved) if code)
        if choices and any(not code for code in resolved):
            choices.append((_tr("Unknown language"), ""))
        self._fill_filter(self.spoken, _tr("All spoken languages"), choices)

    def _fill_word_filter(self) -> None:
        seen: dict[EntryId, str] = {}
        for _, v in self._vocabs():
            for w in v.saved_words:
                seen.setdefault(w.entry_id, w.headword)
        self._fill_filter(
            self.word,
            _tr("All saved words"),
            sorted((head, eid) for eid, head in seen.items()),
        )

    @staticmethod
    def _fill_filter(
        combo: SentenceFilter, first: str, choices: Sequence[tuple[str, object]]
    ) -> None:
        chosen = combo.currentData()
        combo.blockSignals(True)
        combo.clear()
        combo.addItem(first, None)
        for text, value in choices:
            combo.addItem(text, value)
        at = combo.findData(chosen) if chosen is not None else 0
        combo.setCurrentIndex(max(at, 0))
        combo.blockSignals(False)

    # -- the list ----------------------------------------------------------------

    def refresh(self, *, ordered: list[SavedSentence] | None = None) -> None:
        """Show matching rows, or use the supplied order to locate a saved sentence."""
        with spans.span("words.sentences"):
            vocabs = self._vocabs()
            for _, v in vocabs:
                self._backfill_spoken_languages(v)
            self._fill_filters(vocabs)
            query = self.search.text()
            word: EntryId | None = self.word.currentData()
            missing_open_word = (
                self._opened_word is not None
                and self.word.findData(self._opened_word) < 0
            )
            if missing_open_word:
                word = self._opened_word
            searching = bool(query.strip()) or word is not None
            if ordered is None:
                found, owners = collect_sentences(
                    vocabs,
                    query,
                    word,
                    searching=searching,
                    oldest_first=self.sort.currentData() == "oldest",
                    opened_word=self._opened_word,
                )
            else:
                found = ordered
                owners = {s.id: (lang, v) for lang, v in vocabs for s in v.sentences}
            self._sentence_owners = owners
            wanted = self.spoken.currentData()
            if wanted is not None:
                spoken = spoken_at_occurrences(
                    self.history_lines,
                    (sentence for sentence in found if not sentence.spoken_language),
                    page_size=SHOWN,
                )
                found = [
                    s
                    for s in found
                    if filter_language_code(resolved_spoken(s, spoken)) == wanted
                ]
                searching = True
            total = sum(v.saved_sentence_count for _, v in vocabs)
            visible = found[: self.shown]
            archived = spoken_at_occurrences(
                self.history_lines, visible, page_size=SHOWN
            )
            has_undo = bool(self._undo_entries)
            self._list(visible, archived)
            if self._opened_word is not None and word == self._opened_word:
                self._show_heard(self._opened_word)
            else:
                self.heard.clear()
            has_heard = self._opened_word is not None and bool(self.heard.shown)
            self.said.setText(found_said(len(found), total, searching))
            self.said.setVisible(total > 0 or has_undo)
            self.more.setVisible(len(found) > self.shown)
            if self._opened_word is not None:
                empty = not found and not has_heard
                self.empty.setText(_tr("No saved sentences with this word yet"))
                tip = ""
            else:
                empty = total == 0
                self.empty.setText(_tr("Save a caption to keep it here"))
                tip = save_hint()
            self.empty.setToolTip(tip)
            self.empty.setAccessibleDescription(tip)
            self.empty.setVisible(empty and not has_undo)
            if self.subtitle is not None:
                self.subtitle.hide()
            self.examples.setVisible(
                self._opened_word is not None
                and word == self._opened_word
                and self.example_rows.count() > 0
            )
            for each in (
                self.search,
                self.word,
                self.sort,
                self.links_button,
            ):
                each.setVisible(total > 0 or has_undo)
            self.spoken.setVisible(
                any(v.has_spoken_languages() for _, v in vocabs)
                or (
                    self.history_lines is not None
                    and any(v.has_saved_sentence_links() for _, v in vocabs)
                )
            )
            if self.on_refreshed is not None:
                self.on_refreshed()

    def _list(
        self,
        sentences: Sequence[SavedSentence],
        archived: Mapping[ArchiveOccurrence, str],
    ) -> None:
        sources: list[SentenceRowSource] = []
        active_look = self._links.look if self._links.active else None
        for sentence in sentences:
            occurrence = (sentence.session_id, sentence.line_number)
            code = resolved_spoken(sentence, archived)
            label_text = spoken_tag_text(code) if code else ""
            sources.append(
                (
                    sentence,
                    self.transcript_opener is not None
                    and (self.history_lines is None or occurrence in archived),
                    code,
                    label_text,
                    self._readings.for_sentence(sentence.original, code),
                    self._readings.appearance,
                    active_look,
                )
            )
        placeholders: list[tuple[int, QWidget]] = [
            (int(pair[0]), pair[1])
            for pending in self._undo_entries
            for pair in pending.slots
            if isinstance(pair[0], int)
            and isinstance(pair[1], QWidget)
            and shiboken6.isValid(pair[1])
        ]
        # Hide the rows container when inserting/rebuilding multiple rows so each
        # widget.show() does not trigger an O(N^2) parent layout pass (3197).
        existing = {row.sentence_id: row.source for row in self._row_list}
        new_rows = sum(1 for source in sources if existing.get(source[0].id) != source)
        batch = not self.rows.isHidden() and self._editing_row is None and new_rows > 1
        focused = QApplication.focusWidget() if batch else None
        had_row_focus = focused is not None and (
            focused is self.rows or self.rows.isAncestorOf(focused)
        )
        pending_focus = self._view.pending_focus
        bar = self._view.scroll_bar(self) if batch else None
        scroll_before = bar.value() if bar is not None else 0
        if batch:
            self.rows.hide()
        try:
            self._view.reconcile(
                self,
                self.list,
                sources,
                self._make_row,
                self._discard_row,
                placeholders=placeholders,
            )
            for row in self._row_list:
                row.set_has_clip(
                    self._sentence_has_recording(row.sentence, row.language)
                )
        finally:
            if batch:
                self.rows.show()
                self._restore_batched_focus(focused, had_row_focus, pending_focus)
                if bar is not None and scroll_before > 0:
                    QTimer.singleShot(
                        0,
                        lambda b=bar, pos=scroll_before: (
                            b.setValue(pos) if shiboken6.isValid(b) else None
                        ),
                    )

    def _restore_batched_focus(
        self, focused: QWidget | None, had_row_focus: bool, pending_focus: bool
    ) -> None:
        if not (pending_focus or had_row_focus) or not self._row_list:
            return
        if (
            not pending_focus
            and focused is not None
            and shiboken6.isValid(focused)
            and focused.isVisible()
            and self.rows.isAncestorOf(focused)
        ):
            focused.setFocus(Qt.FocusReason.OtherFocusReason)
            return
        current = self._selection.current
        if current is not None and 0 <= current < len(self._row_list):
            self._row_list[current].setFocus(Qt.FocusReason.OtherFocusReason)

    def _make_row(self, source: SentenceRowSource) -> SentenceRow:
        (
            sentence,
            show_in_transcript,
            spoken_code,
            spoken_label,
            readings,
            appearance,
            active_look,
        ) = source
        row = SentenceRow(
            sentence,
            saved_when(sentence.saved_at),
            self.rows,
            self.speech,
            self.language,
            show_in_transcript,
            spoken_code,
            spoken_label,
            readings,
            appearance,
            has_clip=self._sentence_has_recording(sentence, spoken_code),
            look=active_look,
        )
        target_w = self.rows.width()
        if target_w > row.width():
            row.resize(target_w, row.height())
        row.source = source
        row.on_click = self._row_clicked
        row.play.clicked.connect(lambda _=False, r=row: self._play(r))
        row.adjust.clicked.connect(lambda _=False, r=row: self._adjust(r))
        row.edit.clicked.connect(lambda _=False, r=row: self._edit(r))
        row.remove.clicked.connect(lambda _=False, r=row: self._remove(r))
        row.open_transcript = lambda r=row: open_transcript(r, self.transcript_opener)
        return row

    def _discard_row(self, row: SentenceRow) -> None:
        if row is self._editing_row:
            self._editing_row = None
        focused = QApplication.focusWidget()
        if focused is row or (focused is not None and row.isAncestorOf(focused)):
            # Hiding a focused row hands focus to the next one, which scrolls
            # the page away from its reading position (1744). Hold focus on
            # the card until the keyed refresh can restore the selection.
            self.setFocus(Qt.FocusReason.OtherFocusReason)
        if self.reading is not None:
            self.reading.stop_for(row)
        if self._clip_karaoke is not None and self._clip_karaoke[0] is row:
            self._clear_clip_karaoke()
        if self.clip_speaker is not None and self.clip_speaker.playing(
            row.sentence.original, self._owner(row.sentence_id)[0], row.sentence_id
        ):
            self.clip_speaker.stop()
        self.list.removeWidget(row)
        row.hide()  # gone from sight now, deleted soon after
        row.deleteLater()

    def close_save_strip(self) -> None:
        strip = self.save_strip
        if strip is not None and shiboken6.isValid(strip):
            strip.close_strip()
        self.save_strip = None

    def _adjust(self, row: SentenceRow) -> None:
        """Open the non-modal Save Strip in Adjust mode for `row` (3055)."""
        from polyglotic_desktop.ui_next.save_strip_hosts import (
            open_adjust_strip,
            session_context_lines,
        )

        self.close_save_strip()
        sentence = row.sentence
        _, vocab = self._owner(sentence.id)
        history = self.history_lines
        strip_lines = session_context_lines(sentence, history)

        def on_lines_edited(changed: list["StripLine"]) -> None:
            if history is None:
                return
            for item in changed:
                if item.session_id is None or item.line_number is None:
                    continue
                if item.edited:
                    history.edit_line(
                        item.session_id,
                        item.line_number,
                        item.original,
                        item.translation,
                        datetime.now(UTC).isoformat(),
                    )
                else:
                    history.restore_line(item.session_id, item.line_number)

        def on_saved(_updated: SavedSentence) -> None:
            self.refresh()

        def on_closed() -> None:
            self.save_strip = None

        self.save_strip = open_adjust_strip(
            row,
            sentence,
            vocab,
            strip_lines=strip_lines,
            mount=lambda strip: row._body.insertWidget(row._editor_insert_index, strip),
            on_saved=on_saved,
            on_closed=on_closed,
            on_lines_edited=on_lines_edited,
            line_speaker=self.clip_speaker,
        )

    def _edit(self, row: SentenceRow) -> None:
        """Edit the original and translation in place with their as-heard text."""
        if (
            self._editing_row is not None
            and self._editing_row is not row
            and shiboken6.isValid(self._editing_row)
        ):
            self._editing_row.cancel_edit()
        sentence = row.sentence
        history = self.history_lines
        line = self._kept_line(sentence)
        self._editing_row = row

        def on_save(original: str, translation: str, fix: bool) -> None:
            self._editing_row = None
            _, vocab = self._owner(sentence.id)
            edited = vocab.edit_sentence(sentence.id, original, translation)
            if (
                history is not None
                and line is not None
                and fix
                and (edited.original, edited.translation)
                != (
                    (line.edited_original or line.edited or line.original).strip(),
                    line.corrected_translation.strip(),
                )
            ):
                history.edit_line(  # beside the heard line, never over it
                    line.session_id,
                    line.number,
                    edited.original,
                    edited.translation,
                    datetime.now(UTC).isoformat(),
                )
            if edited == sentence:
                if shiboken6.isValid(row):
                    row.original.show()
                    row.edited.setVisible(sentence.edited)
                    if row.translation is not None:
                        row.translation.show()
                    row.heard.setVisible(sentence.edited)
                    row.setFocus(Qt.FocusReason.OtherFocusReason)
                return
            self.refresh()

        def on_restore() -> None:
            self._editing_row = None
            _, vocab = self._owner(sentence.id)
            vocab.restore_as_heard(sentence.id)
            if history is not None and line is not None and line.edited_at is not None:
                history.restore_line(line.session_id, line.number)
            self.refresh()

        def on_cancel() -> None:
            if self._editing_row is row:
                self._editing_row = None

        row.begin_edit(
            can_fix_transcript=line is not None,
            on_save=on_save,
            on_restore=on_restore,
            on_cancel=on_cancel,
        )

    def _kept_line(self, sentence: SavedSentence) -> SessionLine | None:
        return kept_transcript_line(self.history_lines, sentence)

    def _play(self, row: SentenceRow) -> None:
        """The one Play: single recording-else-voice decision via LineSpeaker (2967)."""
        if self.speech is not None:
            self.speech.stop()
        clip_speaker = self.clip_speaker
        if clip_speaker is not None:
            reading = self.reading
            if reading is not None and not reading.reads(row, row.side):
                reading.stop()

            def play_voice() -> bool:
                if reading is not None:
                    reading.toggle(row, row.side)
                    return True
                return False

            clip_speaker.listen_target(
                self._row_target(row),
                over=self,
                voice_player=play_voice if reading is not None else None,
            )
            return
        if self.reading is not None:
            self.reading.toggle(row, row.side)

    def _clip_started(
        self, sentence_id: str, started_at: float, duration_ms: int
    ) -> None:
        if self.clip_speaker is None:
            return
        row = next(
            (item for item in self._row_list if str(item.sentence_id) == sentence_id),
            None,
        )
        if row is None or not shiboken6.isValid(row):
            return
        lang = self._owner(row.sentence_id)[0]
        if not self.clip_speaker.playing(row.sentence.original, lang, row.sentence_id):
            return
        self._clear_clip_karaoke()
        from polyglotic_desktop.core.listening.clip_limits import MARGIN
        from polyglotic_desktop.ui_next.views.karaoke import saved_sentence_timings

        line = self._kept_line(row.sentence)
        timed = saved_sentence_timings(
            row.sentence.original,
            heard_original=line.original
            if line is not None
            else row.sentence.heard_original,
            words_json=line.words_json if line is not None else "",
            start_ms=line.start_ms if line is not None else None,
            end_ms=line.end_ms if line is not None else None,
            clip_duration_ms=duration_ms,
            margin_ms=round(MARGIN.value * 1000),
            edited=row.sentence.edited,
        )
        self._clip_karaoke = (row, timed, started_at)
        self._clip_playhead.start()
        self._advance_clip_playhead()

    def _advance_clip_playhead(self) -> None:
        if self._clip_karaoke is None:
            self._clip_playhead.stop()
            return
        row, timed, started_at = self._clip_karaoke
        if not shiboken6.isValid(row):
            self._clear_clip_karaoke()
            return
        elapsed_ms = max(0, round((self._clock() - started_at) * 1000))
        if elapsed_ms >= timed.end_ms:
            self._clear_clip_karaoke()
            return
        from polyglotic_desktop.app.transcript_player import current_word

        match = current_word((timed,), elapsed_ms)
        row.set_karaoke_span(match.span if match is not None else None)

    def _clear_clip_karaoke(self) -> None:
        self._clip_playhead.stop()
        if self._clip_karaoke is not None:
            row = self._clip_karaoke[0]
            self._clip_karaoke = None
            if shiboken6.isValid(row):
                row.set_karaoke_span(None)

    def _reading_changed(self) -> None:
        if self._clip_karaoke is not None:
            active = self._clip_karaoke[0]
            still_playing = (
                shiboken6.isValid(active)
                and self.clip_speaker is not None
                and self.clip_speaker.playing(
                    active.sentence.original,
                    self._owner(active.sentence_id)[0],
                    active.sentence_id,
                )
            )
            if not still_playing:
                self._clear_clip_karaoke()
        if (
            self.clip_speaker is not None
            and self.clip_speaker._playing is not None
            and self.reading is not None
        ):
            self.reading.stop()
        for row in self._row_list:
            playing = (
                self.reading is not None and self.reading.reads(row, row.side)
            ) or (
                self.clip_speaker is not None
                and self.clip_speaker.playing_target(self._row_target(row))
            )
            listen = listen_action(playing, recording=row.has_clip)
            if (
                row.play.glyph is not listen.icon
                or row.play.toolTip() != listen.tooltip
                or row.play.accessibleName() != listen.name
            ):
                row.play.glyph = listen.icon
                row.play.update()
                row.play.setToolTip(listen.tooltip)
                row.play.setAccessibleName(listen.name)

    transcript_opener: Callable[[str, int], bool] | None = None

    def use_transcript_opener(self, opener: Callable[[str, int], bool] | None) -> None:
        """Show in transcript opens a kept session (id) at a line (1887)."""
        changed, self.transcript_opener = opener is not self.transcript_opener, opener
        if changed and self._row_list:
            self.refresh()

    def _said_now(self, owner: object, words: dict[int, list[Words]]) -> None:
        if isinstance(owner, SentenceRow):
            owner.light(words)

    def _remove_undo_widgets(
        self, pending: _PendingSentenceUndo, *, shift_after: bool
    ) -> None:
        if pending in self._undo_entries:
            self._undo_entries.remove(pending)
        if shiboken6.isValid(pending.timer):
            pending.timer.stop()
            pending.timer.deleteLater()
        removed_positions: list[int] = []
        focused = QApplication.focusWidget()
        for pair in pending.slots:
            pos, tile = pair[0], pair[1]
            if isinstance(pos, int):
                removed_positions.append(pos)
            if isinstance(tile, QWidget) and shiboken6.isValid(tile):
                if (
                    focused is tile
                    or (focused is not None and tile.isAncestorOf(focused))
                ) and shiboken6.isValid(self):
                    self.setFocus(Qt.FocusReason.OtherFocusReason)
                if shiboken6.isValid(self) and shiboken6.isValid(self.list):
                    self.list.removeWidget(tile)
                tile.hide()
                tile.deleteLater()
        if shift_after and removed_positions:
            for other in self._undo_entries:
                for pair in other.slots:
                    if isinstance(pair[0], int):
                        pair[0] -= sum(1 for p in removed_positions if p < pair[0])

    def _remove(self, row: SentenceRow) -> None:
        """Replace a deleted row in place with a timed Undo tile."""
        self._remove_rows([row], focus_next=False)

    def _remove_rows(
        self, target_rows: Sequence[SentenceRow], *, focus_next: bool = True
    ) -> None:
        """Delete one or more sentence rows, replacing each in place with a
        same-height Undo tile while keeping viewport scroll and order steady."""
        picked = set(target_rows)
        indices = [index for index, row in enumerate(self._row_list) if row in picked]
        if not indices:
            return
        removed: list[tuple[SavedSentence, Vocabulary, int, int]] = []
        for index in indices:
            row = self._row_list[index]
            sid = row.sentence_id
            _, vocab = self._owner(sid)
            if (sentence := vocab.sentence(sid)) is not None:
                layout_pos = self.list.indexOf(row)
                height = max(row.height(), row.sizeHint().height())
                removed.append(
                    (sentence, vocab, layout_pos if layout_pos >= 0 else index, height)
                )
        if not removed:
            return
        remaining = [row for row in self._row_list if row not in picked]
        bar = self._view.scroll_bar(self)
        before = bar.value() if bar is not None else 0
        if focus_next and remaining:
            next_row = remaining[min(indices[0], len(remaining) - 1)]
            self._view.request([next_row.sentence_id], True)
        else:
            self._view.request([], False)
            self.setFocus(Qt.FocusReason.OtherFocusReason)

        before_restore = self.on_before_restore
        pending_holder: list[_PendingSentenceUndo] = []

        def restore() -> None:
            if pending_holder:
                self._remove_undo_widgets(pending_holder[0], shift_after=False)
            for sentence, vocab, _, _ in removed:
                restore_sentence(vocab, sentence)
            self._view.request([sentence.id for sentence, _, _, _ in removed], True)
            if before_restore is not None:
                before_restore()
            if shiboken6.isValid(self) and self._view.pending_ids is not None:
                self.refresh()

        def finalize() -> None:
            scroll_bar = (
                self._view.scroll_bar(self) if shiboken6.isValid(self) else None
            )
            scroll_before = scroll_bar.value() if scroll_bar is not None else 0
            if pending_holder:
                self._remove_undo_widgets(pending_holder[0], shift_after=True)
            for sentence, vocab, _, _ in removed:
                vocab.delete_sentence_clip(sentence.id)
            if shiboken6.isValid(self) and not self._suppress_undo_refresh:
                self.refresh()
                if scroll_bar is not None and shiboken6.isValid(scroll_bar):
                    QTimer.singleShot(
                        0,
                        lambda: (
                            scroll_bar.setValue(scroll_before)
                            if shiboken6.isValid(scroll_bar)
                            else None
                        ),
                    )

        entry = self._undo.push(restore, finalize)

        def undo_this() -> None:
            self._undo.undo_entry(entry)

        slots: list[list[object]] = []
        for _, _, layout_pos, height in removed:
            tile = SentenceUndoTile(height, undo_this, self.rows)
            tile.show()
            slots.append([layout_pos, tile])
        timer = QTimer(
            self, singleShot=True, interval=round(UNDO_TILE_SEC.value * 1000)
        )
        timer.timeout.connect(lambda: self._undo.finalize_through(entry))
        pending = _PendingSentenceUndo(entry=entry, slots=slots, timer=timer)
        pending_holder.append(pending)
        self._undo_entries.append(pending)

        for sentence, vocab, _, _ in removed:
            vocab.unsave_sentence(sentence.id, keep_clip=True)
        self.refresh()
        timer.start()
        if bar is not None:
            QTimer.singleShot(
                0, lambda: bar.setValue(before) if shiboken6.isValid(bar) else None
            )

    def _show_more(self) -> None:
        self.shown += SHOWN
        self.refresh()
