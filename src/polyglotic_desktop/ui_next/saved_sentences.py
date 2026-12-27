"""Words' Saved sentences.

A card in each language's section of Words, after Saved words:
- **the search** — sentences with most query words in original or translation,
  best first (`Vocabulary.find_sentences`);
- **the filters** — a saved word or spoken language;
- **the sentences**, newest first: original, translation, who/when, line actions
  with keys (`SHOWN` at first, then Show more).

Loaded on first show; holds caption text, never log it.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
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
    QSizePolicy,
    QWidget,
)

from polyglotic_desktop.core.learning.sentences import SavedSentence, SentenceId
from polyglotic_desktop.core.learning.vocabulary import Vocabulary
from polyglotic_desktop.core.listening.display import JapaneseReading
from polyglotic_desktop.core.listening.line_keys import LineKey
from polyglotic_desktop.core.listening.window_actions import WindowAction
from polyglotic_desktop.core.shared import EntryId
from polyglotic_desktop.dialog_widgets import single_shot_weak
from polyglotic_desktop.ports.dictionary import Example
from polyglotic_desktop.ports.history import SessionIndex
from polyglotic_desktop.ui_next.heard_lines import HeardLines, back_button
from polyglotic_desktop.ui_next.kit import style
from polyglotic_desktop.ui_next.kit.controls import Card, Flow
from polyglotic_desktop.ui_next.kit.form import column, fill, named, note
from polyglotic_desktop.ui_next.kit.line_actions import LocalKeys, bind_window_keys
from polyglotic_desktop.ui_next.kit.list_chrome import enable_clear_button
from polyglotic_desktop.ui_next.kit.list_keys import (
    UndoStack,
    copy_sentences_to_clipboard,
    handle_sentence_list_key,
)
from polyglotic_desktop.ui_next.line_karaoke import LineSpeaker
from polyglotic_desktop.ui_next.saved_parts.common import (
    CLIP_PLAYHEAD_MS,
    OPENED_LIT_SEC,
    SEARCH_AFTER_MS,
    SHOWN,
    UNDO_TILE_SEC,
    _PendingSentenceUndo,
)
from polyglotic_desktop.ui_next.saved_parts.sentence_actions import SentenceActions
from polyglotic_desktop.ui_next.saved_parts.sentence_list import (
    SentenceListController,
    found_said,
)
from polyglotic_desktop.ui_next.saved_parts.sentence_state import SentenceState
from polyglotic_desktop.ui_next.saved_sentence_history import ArchiveOccurrence
from polyglotic_desktop.ui_next.saved_sentence_readings import ReadingAppearance
from polyglotic_desktop.ui_next.saved_sentence_row import SentenceRow, SentenceUndoTile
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

__all__ = [
    "CLIP_PLAYHEAD_MS",
    "OPENED_LIT_SEC",
    "SEARCH_AFTER_MS",
    "SHOWN",
    "UNDO_TILE_SEC",
    "SavedSentences",
    "_PendingSentenceUndo",
    "found_said",
]


def _tr(text: str) -> str:
    return QApplication.translate("SavedSentences", text)


def _clip_margin_ms() -> int:
    from polyglotic_desktop.core.listening.clip_limits import MARGIN

    return round(MARGIN.value * 1000)


def _word_span_at(timed: TimedLine, elapsed_ms: int) -> tuple[int, int] | None:
    from polyglotic_desktop.app.transcript_player import current_word

    return m.span if (m := current_word((timed,), elapsed_ms)) is not None else None


class SavedSentences(Card):
    """The Saved sentences card of one language's Words. `vocabulary` gives
    that language's vocabulary."""

    links_wanted = Signal(bool)
    history_lines: SessionIndex | None = None
    transcript_opener: Callable[[str, int], bool] | None = None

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
        parent: QWidget | None = None,
    ) -> None:
        """Share the page's undo stack so Ctrl+Z reaches sentence and word removals."""
        super().__init__(
            _tr("Saved sentences"),
            _tr("Save a caption to keep it here"),
            parent=parent,
        )
        self.setObjectName("words.sentences")
        self.column.setContentsMargins(0, 0, 0, 0)
        self.column.setSpacing(8)
        self.local_keys = local_keys or LocalKeys()
        self.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        self.vocabulary = vocabulary
        self.speech = speech
        self.reading: SelectionReading | None = None
        self.language = language
        self.save_strip: SaveStripWidget | None = None
        self.has_clip: Callable[[str], bool] = lambda _sentence_id: False
        self.clip_speaker: LineSpeaker | None = None
        self.shown = SHOWN
        self.on_before_restore: Callable[[], None] | None = None
        self.on_refreshed: Callable[[], None] | None = None
        self.on_word_closed: Callable[[], None] | None = None

        self._state = SentenceState(
            self,
            learner,
            language,
            vocabularies,
            shiboken6.isValid,
            QTimer(self, singleShot=True, interval=SEARCH_AFTER_MS),
        )
        self._actions = SentenceActions(
            self, self._state, undo, _clip_margin_ms, _word_span_at
        )
        self._list_ctrl = SentenceListController(
            self, self._state, self._actions, shiboken6.isValid
        )
        self._state.searching.timeout.connect(self._filter_changed)
        if speech is not None:
            speech.changed.connect(self._actions.reading_changed)

        def _combo(name: str, spoken: str, *, fit: bool = False) -> SentenceFilter:
            box = named(SentenceFilter(), name, spoken)
            if fit:
                box.setSizeAdjustPolicy(
                    SentenceFilter.SizeAdjustPolicy.AdjustToContents
                )
            return box

        filters = Flow()
        self.search = named(
            QLineEdit(), "words.sentence_search", _tr("Search saved sentences")
        )
        self.search.setMinimumWidth(style.px(180))
        self.search.setPlaceholderText(_tr("Search saved sentences"))
        enable_clear_button(self.search, _tr("Clear search"))
        self.search.textChanged.connect(lambda _: self._state.searching.start())
        self.spoken = _combo(
            "words.sentence_spoken", _tr("Filter by spoken language"), fit=True
        )
        self.spoken.addItem(_tr("All spoken languages"), None)
        self.spoken.currentIndexChanged.connect(lambda _: self._filter_changed())
        self.spoken.hide()
        self.sort = _combo("words.sentence_sort", _tr("Newest first"))
        self.sort.addItem(_tr("Newest first"), "newest")
        self.sort.addItem(_tr("Oldest first"), "oldest")
        self.sort.currentIndexChanged.connect(lambda _: self._filter_changed())
        from polyglotic_desktop.app.transcript_player import PLAYBACK_SPEEDS

        self.speed = _combo("words.sentence_speed", _tr("Playback speed"), fit=True)
        self.speed.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
        self.speed.setToolTip(_tr("Playback speed"))
        for rate in PLAYBACK_SPEEDS:
            self.speed.addItem(f"{rate:g}×", rate)
        self.speed.setCurrentIndex(self.speed.findData(1.0))
        self.word = _combo("words.sentence_word", _tr("Filter by saved word"), fit=True)
        self.word.currentIndexChanged.connect(lambda _: self._word_chosen())
        from polyglotic_desktop.ui_next.render.word_links_control import (
            word_links_button,
        )

        self.links_button = word_links_button(self, "words.sentences.links")
        self.links_button.setChecked(self._state.links.is_on)
        self.links_button.clicked.connect(self._toggle_links)
        self.back, back_line = back_button(self._back)
        self.add(back_line)
        bind_window_keys(self, self.local_keys, {WindowAction.BACK: self._back_by_key})
        filters.add_widget(self.search, 1)
        for widget in (
            self.spoken,
            self.word,
            self.sort,
            self.speed,
            self.links_button,
        ):
            filters.addWidget(widget)
        self.said = note("", "words.sentences_said", "Dim")
        self.rows = named(QWidget(), "words.sentence_rows")
        self.list = column(self.rows, spacing=6)
        self.more = named(
            QPushButton(_tr("Show more")), "words.sentences_more", kind="ghost"
        )
        self.more.clicked.connect(lambda _on=False: self._list_ctrl.show_more())
        self.empty = note(
            _tr("Save a caption to keep it here"), "words.sentences_empty", "Dim"
        )
        self.heard = HeardLines()
        self.examples = named(QWidget(), "words.examples")
        self.example_rows = column(self.examples, spacing=6)
        self.examples.hide()
        for item in (
            filters,
            self.said,
            self.rows,
            fill(QHBoxLayout(), self.more, 1),
            self.empty,
            self.heard,
            self.examples,
        ):
            self.add(item)

    def _after(
        self, ms: int, fn: Callable[[], None], owner: QWidget | None = None
    ) -> None:
        if ms == 0:
            single_shot_weak(0, owner or self, lambda _o: fn())
            return
        timer = QTimer(owner or self, singleShot=True, interval=ms)
        timer.timeout.connect(fn)
        timer.timeout.connect(timer.deleteLater)
        timer.start()

    def _connect_clip_started(self, speaker: LineSpeaker) -> None:
        speaker.clip_started.connect(
            self._actions.clip_started, Qt.ConnectionType.QueuedConnection
        )

    @staticmethod
    def _label(kind: str, word: str = "") -> str:
        if kind == "all":
            return _tr("All saved words")
        if kind == "heard":
            return _tr("Heard in: {word}").format(word=word)
        return _tr("Saved sentences")

    # -- read/write compatibility shims for siblings & tests ----------

    @property
    def _view(self) -> SavedSentenceView:
        return self._state.view

    @property
    def _row_list(self) -> list[SentenceRow]:
        return self._state.view.rows

    @property
    def _opened_word(self) -> EntryId | None:
        return self._state.opened_word

    @property
    def _links(self):
        return self._state.links

    @property
    def _readings(self):
        return self._state.readings

    @property
    def _searching(self):
        return self._state.searching

    @property
    def _hide_embedded_title(self) -> bool:
        return self._state.hide_embedded_title

    @_hide_embedded_title.setter
    def _hide_embedded_title(self, value: bool) -> None:
        self._state.hide_embedded_title = value

    @property
    def _undo_entries(self) -> list[_PendingSentenceUndo]:
        return self._actions.undo_entries

    @property
    def _clock(self) -> Callable[[], float]:
        return self._actions.clock

    @_clock.setter
    def _clock(self, value: Callable[[], float]) -> None:
        self._actions.clock = value

    @property
    def _clip_karaoke(self) -> tuple[SentenceRow, TimedLine, float, float] | None:
        return self._actions.clip_karaoke

    @_clip_karaoke.setter
    def _clip_karaoke(
        self, value: tuple[SentenceRow, TimedLine, float, float] | None
    ) -> None:
        self._actions.clip_karaoke = value

    # -- public API ---------------------------------------------------

    @property
    def undo_tiles(self) -> list[SentenceUndoTile]:
        """Active in-place Undo tiles, in list order."""
        return self._actions.undo_tiles()

    def dismiss_undo_tiles(self) -> None:
        """Clear and finalize every active in-place Undo tile."""
        self._actions.dismiss_undo_tiles()

    @property
    def playback_rate(self) -> float:
        """Currently selected playback speed multiplier (0.5..2.0)."""
        data = self.speed.currentData()
        return float(data) if isinstance(data, (int, float)) else 1.0

    def selected_sentences(self) -> list[SavedSentence]:
        """Currently selected sentences in display order."""
        rows = self._state.view.rows
        return [
            rows[index].sentence
            for index in self._state.selection.ordered()
            if index < len(rows)
        ]

    def reveal_after_layout(
        self, area: QScrollArea, row: SentenceRow, *, centre: bool = False
    ) -> None:
        self._state.view.reveal_after_layout(area, row, centre=centre)

    def select_newest(self) -> SentenceRow | None:
        return self._state.select_saved(None)

    def select_sentence(self, saved: str) -> SentenceRow | None:
        return self._state.select_saved(SentenceId(saved))

    def light(self, row: SentenceRow) -> None:
        self._state.light(row)

    def copy_selected(self) -> bool:
        return copy_sentences_to_clipboard(self, self.selected_sentences())

    def open_word(self, entry_id: EntryId, examples: Sequence[Example] = ()) -> None:
        self._state.open_word(entry_id, examples)

    def close_word(self) -> None:
        self._state.close_word()

    def use_speech(self, speech: WordSpeech) -> None:
        """Use the app-wide speaker for rows made now and on later refreshes."""
        if self.speech is speech:
            return
        if self.speech is not None:
            self.speech.changed.disconnect(self._actions.reading_changed)
        self.speech = speech
        speech.changed.connect(self._actions.reading_changed)
        for row in self._state.view.rows:
            row.speech = speech

    def follow_look(self, look: CaptionLook) -> None:
        """Follow the caption setting for word links on saved sentences."""
        changed = self._state.links.sync(look)
        with QSignalBlocker(self.links_button):
            self.links_button.setChecked(self._state.links.is_on)
        self.heard.follow_look(look)
        if changed and self._state.view.rows:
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
        self._state.use_reading_options(
            enabled_languages=enabled_languages,
            japanese=japanese,
            reading_past=reading_past,
            respelling_past=respelling_past,
            appearance=appearance,
        )

    def use_history_lines(self, lines: SessionIndex | None) -> None:
        self._state.use_history_lines(lines)

    def use_clips(self, has_clip: Callable[[str], bool], speaker: LineSpeaker) -> None:
        self._state.use_clips(has_clip, speaker)

    def use_say_it(self, reading: SelectionReading) -> None:
        self._state.use_say_it(reading)

    def stop_own(self) -> None:
        self._state.stop_own()

    def refresh(self, *, ordered: list[SavedSentence] | None = None) -> None:
        self._list_ctrl.refresh(ordered=ordered)

    def _list(
        self,
        sentences: Sequence[SavedSentence],
        archived: Mapping[ArchiveOccurrence, str],
    ) -> None:
        self._list_ctrl.list_rows(sentences, archived)

    def close_save_strip(self) -> None:
        self._actions.close_save_strip()

    def _advance_clip_playhead(self) -> None:
        self._actions.advance_clip_playhead()

    def _clear_clip_karaoke(self) -> None:
        self._actions.clear_clip_karaoke()

    def use_transcript_opener(self, opener: Callable[[str, int], bool] | None) -> None:
        self._actions.use_transcript_opener(opener)

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if (
            self.local_keys.window_action(self, event) is WindowAction.BACK
            and self._back_by_key()
        ):
            event.accept()
            return
        rows = self._state.view.rows
        chosen = [i for i in self._state.selection.ordered() if i < len(rows)]
        action = self.local_keys.line_action(self, event)
        if action is not None and chosen:
            at = self._state.selection.current
            one = rows[at if at in chosen else chosen[0]]
            acts: dict[LineKey, Callable[[], None]] = {
                LineKey.SAVE: lambda: self._actions.remove_rows(
                    [rows[i] for i in chosen]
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
            rows,
            self._state.selection,
            self._actions.undo,
            self._state.view.set_row_selected,
            on_stop_speech=self._stop_speech,
            on_copy=self.copy_selected,
            copy_key=action is LineKey.COPY,
            on_remove=lambda idxs: self._actions.remove_rows(
                [rows[i] for i in idxs], focus_next=True
            ),
            on_play=lambda i: self._actions.play(rows[i]),
        ):
            event.accept()
            return
        super().keyPressEvent(event)

    # -- internal UI slots --------------------------------------------

    def _filter_changed(self) -> None:
        if self._actions.undo_entries:
            self._actions.dismiss_undo_tiles()
            return
        self.refresh()

    def _word_chosen(self) -> None:
        opened = self._state.opened_word
        if opened is not None and self.word.currentData() != opened:
            self._state.leave_word_view()
        self._filter_changed()

    def _back(self) -> None:
        closed = self.on_word_closed
        self._state.close_word()
        if closed is not None:
            closed()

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

    def _toggle_links(self, on: bool) -> None:
        updated = self._state.links.toggle(bool(on))
        self.heard.follow_look(updated)
        if self._state.view.rows:
            self.refresh()
        self.links_wanted.emit(bool(on))
