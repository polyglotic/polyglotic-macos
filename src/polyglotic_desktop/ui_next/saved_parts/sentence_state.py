"""Selection, word-view, history, clips, look, and keyboard state for SavedSentences."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from itertools import islice
from typing import TYPE_CHECKING, Any

from polyglotic_desktop.ui_next.heard_lines import populate_examples
from polyglotic_desktop.ui_next.kit.list_keys import apply_row_selection
from polyglotic_desktop.ui_next.line_karaoke import (
    LineSpeaker,
    sentence_playback_target,
)
from polyglotic_desktop.ui_next.saved_parts.common import (
    OPENED_LIT_SEC,
    SHOWN,
    _block_signals,
    _fill_filter,
)
from polyglotic_desktop.ui_next.saved_sentence_history import backfill_spoken_languages
from polyglotic_desktop.ui_next.saved_sentence_readings import (
    ReadingAppearance,
    SentenceReadings,
)
from polyglotic_desktop.ui_next.saved_sentence_row import SentenceRow
from polyglotic_desktop.ui_next.saved_sentence_view import SavedSentenceView
from polyglotic_desktop.ui_next.selection_reading import SelectionReading
from polyglotic_desktop.ui_next.views.caption_window import CaptionLook

if TYPE_CHECKING:
    from polyglotic_desktop.core.learning.sentences import SavedSentence, SentenceId
    from polyglotic_desktop.core.learning.vocabulary import Vocabulary
    from polyglotic_desktop.core.listening.display import JapaneseReading
    from polyglotic_desktop.core.shared import EntryId
    from polyglotic_desktop.ports.dictionary import Example
    from polyglotic_desktop.ports.history import SessionIndex
    from polyglotic_desktop.ui_next.saved_sentences import SavedSentences
    from polyglotic_desktop.ui_next.views.lookup import Learner


class SentenceState:
    """Owns view/selection, word-view, readings, links, history backfill, and keyboard state."""

    def __init__(
        self,
        card: SavedSentences,
        learner: Learner | None,
        language: str,
        vocabularies: Callable[[], Sequence[tuple[str, Vocabulary]]] | None,
        is_valid: Callable[[object], bool],
        searching: Any,
    ) -> None:
        from polyglotic_desktop.ui_next.render.word_links_control import (
            WordLinksToggle,
        )

        self._card = card
        self._is_valid = is_valid
        self.view = SavedSentenceView()
        self.selection = self.view.selection
        self.opened_word: EntryId | None = None
        self.backfilled_history: SessionIndex | None = None
        self.readings = SentenceReadings(learner, language)
        self.links = WordLinksToggle(CaptionLook())
        self.hide_embedded_title = False
        self.searching = searching
        self.sentence_owners: dict[SentenceId, tuple[str, Vocabulary]] = {}
        self.vocabularies = vocabularies

    def vocabs(self) -> list[tuple[str, Vocabulary]]:
        if self.vocabularies is not None:
            return list(self.vocabularies())
        return [(self._card.language, self._card.vocabulary())]

    def owner(self, sentence_id: SentenceId) -> tuple[str, Vocabulary]:
        found = self.sentence_owners.get(sentence_id)
        if found is not None:
            return found
        for lang, vocab in self.vocabs():
            if vocab.sentence(sentence_id) is not None:
                return lang, vocab
        return self._card.language, self._card.vocabulary()

    def select_saved(self, sentence_id: SentenceId | None) -> SentenceRow | None:
        card, vocabs = self._card, self.vocabs()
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
            self.leave_word_view()
            self.set_filters()
            if card.sort.currentData() == "oldest":
                ordered.reverse()
            at = next(i for i, s in enumerate(ordered) if s.id == sentence_id)
            card.shown = max(card.shown, at + 1)
        self.view.request(
            [sentence_id] if sentence_id is not None else [], sentence_id is not None
        )
        card.refresh(ordered=ordered)
        return next(
            (row for row in self.view.rows if row.sentence_id == sentence_id), None
        )

    def light(self, row: SentenceRow) -> None:
        def lit(on: bool) -> None:
            if self._is_valid(row):
                row.setProperty("lit", on)
                row.style().unpolish(row)
                row.style().polish(row)

        lit(True)
        self._card._after(round(OPENED_LIT_SEC.value * 1000), lambda: lit(False), row)

    def open_word(self, entry_id: EntryId, examples: Sequence[Example] = ()) -> None:
        card = self._card
        self.opened_word = entry_id
        saved = card.vocabulary().saved_word(entry_id)
        choices = [(saved.headword, entry_id)] if saved is not None else []
        _fill_filter(card.word, card._label("all"), choices)
        self.set_filters(card.word.findData(entry_id))
        if card.title is not None:
            card.title.setText(card._label("heard", card.word.currentText()))
            card.title.show()
        populate_examples(card.examples, card.example_rows, examples)
        card.back.show()
        card.refresh()

    def show_heard(self, entry_id: EntryId) -> None:
        card = self._card
        card.heard.open(
            card.history_lines,
            entry_id,
            {(r.sentence.session_id, r.sentence.line_number) for r in self.view.rows},
            card.speech,
            card.language,
            card.transcript_opener,
            saved_from=card.vocabulary().saved_word(entry_id),
            skip_texts={r.sentence.original.strip() for r in self.view.rows},
            line_speaker=card.clip_speaker,
        )

    def set_filters(self, word_index: int = 0) -> None:
        card = self._card
        if card._actions.undo_entries:
            card._actions.dismiss_undo_tiles()
        card.search.clear()
        self.searching.stop()
        for combo, index in ((card.spoken, 0), (card.word, word_index)):
            with _block_signals(combo):
                combo.setCurrentIndex(index)

    def close_word(self) -> None:
        card = self._card
        if card._actions.undo_entries:
            card._actions.dismiss_undo_tiles()
        self.leave_word_view()
        with _block_signals(card.word):
            card.word.setCurrentIndex(0)
        card.refresh()

    def leave_word_view(self) -> None:
        card = self._card
        self.opened_word = None
        card.on_word_closed = None
        card.back.hide()
        card.heard.clear()
        populate_examples(card.examples, card.example_rows, ())
        if card.title is not None:
            card.title.setText(card._label("title"))
            if self.hide_embedded_title:
                card.title.hide()

    def use_reading_options(
        self,
        *,
        enabled_languages: Iterable[str] | None = None,
        japanese: JapaneseReading | None = None,
        reading_past: bool | None = None,
        respelling_past: bool | None = None,
        appearance: ReadingAppearance | None = None,
    ) -> None:
        changed = self.readings.configure(
            enabled_languages=enabled_languages,
            japanese=japanese,
            reading_past=reading_past,
            respelling_past=respelling_past,
            appearance=appearance,
        )
        if changed and self.view.rows:
            self._card.refresh()

    def backfill_spoken_languages(self, vocabulary: Vocabulary) -> None:
        card = self._card
        history = card.history_lines
        if history is None or self.backfilled_history is history:
            return
        self.backfilled_history = history
        missing = (
            sentence
            for sentence in vocabulary.sentences
            if not sentence.spoken_language
            and sentence.session_id is not None
            and sentence.line_number is not None
        )

        def fill_next() -> None:
            if card.history_lines is not history or card.vocabulary() is not vocabulary:
                return
            batch = tuple(islice(missing, SHOWN))
            if not batch:
                return
            backfill_spoken_languages(vocabulary, history, batch, page_size=SHOWN)
            card._after(0, fill_next)

        card._after(0, fill_next)

    def use_history_lines(self, lines: SessionIndex | None) -> None:
        card = self._card
        if lines is card.history_lines:
            return
        card.history_lines = lines
        self.backfilled_history = None
        if lines is None and not card.vocabulary().has_spoken_languages():
            with _block_signals(card.spoken):
                card.spoken.setCurrentIndex(0)
        if self.view.rows:
            card.refresh()

    def sentence_has_recording(self, sentence: SavedSentence, spoken_code: str) -> bool:
        speaker = self._card.clip_speaker
        if speaker is not None and speaker._effective_resolver() is not None:
            target = sentence_playback_target(
                sentence, spoken_code or self.owner(sentence.id)[0]
            )
            return speaker.has_recording(target)
        return self._card.has_clip(sentence.id)

    def use_clips(self, has_clip: Callable[[str], bool], speaker: LineSpeaker) -> None:
        card, actions = self._card, self._card._actions
        card.has_clip = has_clip
        if card.clip_speaker is not speaker:
            if card.clip_speaker is not None:
                card.clip_speaker.changed.disconnect(actions.reading_changed)
                card.clip_speaker.clip_started.disconnect(actions.clip_started)
            card.clip_speaker = speaker
            speaker.changed.connect(actions.reading_changed)
            card._connect_clip_started(speaker)
        for row in self.view.rows:
            row.set_has_clip(self.sentence_has_recording(row.sentence, row.language))
        actions.reading_changed()

    def use_say_it(self, reading: SelectionReading) -> None:
        card, actions = self._card, self._card._actions
        if card.reading is reading:
            return
        if card.reading is not None:
            card.reading.changed.disconnect(actions.reading_changed)
            card.reading.lit.disconnect(actions.said_now)
        card.reading = reading
        reading.changed.connect(actions.reading_changed)
        reading.lit.connect(actions.said_now)

    def stop_own(self) -> None:
        card, actions = self._card, self._card._actions
        if card.reading is not None:
            for row in self.view.rows:
                card.reading.stop_for(row)
        if card.clip_speaker is not None and any(
            actions.row_playing_clip(row) for row in self.view.rows
        ):
            actions.clear_clip_karaoke()
            card.clip_speaker.stop()

    def row_clicked(self, row: SentenceRow, shift: bool, ctrl: bool) -> None:
        self.view.cancel_queued_reveal()
        try:
            index = self.view.rows.index(row)
        except ValueError:
            return
        changed = self.selection.click(
            index, len(self.view.rows), shift=shift, ctrl=ctrl
        )
        apply_row_selection(
            self._card,
            self.view.rows,
            self.selection,
            changed,
            self.view.set_row_selected,
            focus_current=False,
        )
