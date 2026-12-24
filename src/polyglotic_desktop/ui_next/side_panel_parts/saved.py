"""Words tab, saved cards, karaoke, and collection-menu owner for SidePanel."""

from __future__ import annotations

from collections.abc import Collection
from typing import TYPE_CHECKING

from PySide6.QtWidgets import QApplication

from polyglotic_desktop.ui_next.line_karaoke import LineSpeaker, SavedCardsKaraoke
from polyglotic_desktop.ui_next.session_words import PanelWords, WordOccurrences
from polyglotic_desktop.ui_next.views.sentences import saved_key

if TYPE_CHECKING:
    from polyglotic_desktop.core.learning.saved_words import SavedWord
    from polyglotic_desktop.core.shared import EntryId
    from polyglotic_desktop.ui_next.panel_cards import SavedCard
    from polyglotic_desktop.ui_next.render.caption_marks import Learner
    from polyglotic_desktop.ui_next.selection_reading import SelectionReading
    from polyglotic_desktop.ui_next.side_panel import SidePanel
    from polyglotic_desktop.ui_next.views.captions import Line


def _tr(text: str) -> str:
    return QApplication.translate("SidePanel", text)


class SidePanelSaved:
    """Owns Words rows, saved-word items, dirty/revision tracking, and card karaoke."""

    def __init__(
        self,
        panel: SidePanel,
        learner: Learner | None,
        *,
        looked_up: Collection[EntryId] | None = None,
    ) -> None:
        self._panel = panel
        self.words = PanelWords(learner, looked_up=looked_up)
        self.word_rows: list[WordOccurrences] = []
        self.saved_word_items: list[tuple[SavedWord, Line]] = []
        self.saved_words_dirty = False
        self.words_revision = -1
        self.karaoke = SavedCardsKaraoke(
            panel,
            cards=lambda: panel.saved_cards,
            saved=panel.canvas._saved_occurrences,
            line_for=lambda: panel.canvas.line_for,
            apply_span=panel.saved_view.set_karaoke_span,
        )

    def sync_words_data(self) -> None:
        p = self._panel
        if self.words_revision == p.model.revision:
            return
        self.word_rows = self.words.unfamiliar(p.model)
        self.words_revision = p.model.revision

    def render_words(self) -> None:
        p = self._panel
        if not self.word_rows:
            p.words.clear_rows()
            p.body.setCurrentWidget(p.empty_words)
            return
        p.words.show_words(
            self.word_rows,
            p.learner,
            source=p.model.source,
            revision=self.words_revision,
            show_key=p.saved_card_keys().show,
        )
        p.body.setCurrentWidget(p.words)

    def refresh_saved_words(self) -> None:
        p = self._panel
        self.saved_words_dirty = False
        saved = self.words.saved(p.model)
        p.saved_word_count_changed.emit(len(saved))
        if p.model.source is not None:
            saved = [(w, ln) for w, ln in saved if ln.source == p.model.source]
        self.saved_word_items = saved

    def empty_saved_text(self) -> str:
        if key := self._panel.saved_card_keys().save:
            return _tr(
                "Nothing saved yet - press {key} on a caption to save it."
            ).format(key=key)
        return _tr("Nothing saved yet - click Save on a caption to save it.")

    def edit_saved_line(
        self, line: Line, original: str, translation: str, fix_transcript: bool
    ) -> None:
        p = self._panel
        if p.canvas.editing is not None:
            p.canvas.editing.commit_saved(
                line, original, translation, fix_transcript=fix_transcript
            )
            return
        occ = p.canvas._saved_occurrences.get(saved_key(line))
        if occ is not None:
            vocab, sentence_id = occ
            vocab.edit_sentence(sentence_id, original, translation)
            p.refresh()

    def use_line_speaker(
        self, speaker: LineSpeaker | None, reading: SelectionReading | None = None
    ) -> None:
        p = self._panel
        if p.canvas.line_speaker is not speaker:
            p.controls.stop_listen()
        if p.canvas.say_it is not reading:
            if p.canvas.say_it is not None:
                p.canvas.say_it.changed.disconnect(self.reading_changed)
            p.canvas.use_say_it(reading)
            if reading is not None:
                reading.changed.connect(self.reading_changed)
        p.canvas.line_speaker = speaker
        self.karaoke.bind(speaker, p.controls.sync_saved_play_states)
        p.controls.sync_saved_play_states()

    def reading_changed(self) -> None:
        reading = self._panel.canvas.say_it
        if reading is not None and reading.reading is not None:
            LineSpeaker.release_owner(reading.reader)

    def render_saved_cards(self) -> None:
        p = self._panel
        p.saved_view.show_items(
            model=p.model,
            saved_lines=p.controls.saved_lines(),
            saved_words=self.saved_word_items,
            occurrences=p.canvas._saved_occurrences,
            you=p.you,
            keys=p.saved_card_keys(),
            empty_text=self.empty_saved_text(),
            selected_line=p.controls.selected,
            selected_word=p.controls.selected_word_entry,
            play_state=p.controls.saved_play_state,
            can_play=p.canvas.line_speaker is not None
            or p.canvas.recorded_listen is not None,
            collections_for=self.collections_for_saved_line,
            show_collection_action=p.collections is not None,
        )
        p.body.setCurrentWidget(p.saved_view)

    def saved_card_selected(self, card: SavedCard) -> None:
        p = self._panel
        if card.saved_word is not None:
            p.controls.selected_word_entry, p.controls.selected = (
                card.saved_word.entry_id,
                None,
            )
        else:
            p.controls.selected_word_entry, p.controls.selected = None, card.line.key
        p.canvas.focused_line = card.line.key
        p.saved_view.highlight(p.controls.selected, p.controls.selected_word_entry)
        p.controls.sync_controls()

    def sentence_target(self, line: Line) -> tuple[str, str] | None:
        vocab, sid = self._panel.canvas._saved_occurrences.get(saved_key(line)) or (
            None,
            None,
        )
        if vocab is None or sid is None:
            return None
        sentence = vocab.sentence(sid)
        return (sentence.spoken_language if sentence is not None else "", str(sid))

    def collections_for_saved_line(self, line: Line) -> tuple[str, ...]:
        p = self._panel
        if (store := p.collections) is None or (
            target := self.sentence_target(line)
        ) is None:
            return ()
        return p.sentence_collections(store, *target)
