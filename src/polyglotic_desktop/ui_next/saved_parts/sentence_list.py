"""Filter population, refresh, row reconciliation, and Show more for SavedSentences."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from functools import partial
from typing import TYPE_CHECKING

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QApplication

from polyglotic_desktop.perf import spans
from polyglotic_desktop.ui_next.kit.languages import spoken_name
from polyglotic_desktop.ui_next.kit.line_actions import save_hint
from polyglotic_desktop.ui_next.language_tags import (
    filter_language_code,
    spoken_tag_text,
)
from polyglotic_desktop.ui_next.saved_parts.common import (
    SHOWN,
    _fill_filter,
    active_undo_slots,
)
from polyglotic_desktop.ui_next.saved_sentence_history import (
    ArchiveOccurrence,
    collect_sentences,
    resolved_spoken,
    spoken_at_occurrences,
)
from polyglotic_desktop.ui_next.saved_sentence_row import (
    SentenceRow,
    SentenceRowSource,
    open_transcript,
    saved_when,
)

if TYPE_CHECKING:
    from PySide6.QtWidgets import QWidget

    from polyglotic_desktop.core.learning.sentences import SavedSentence
    from polyglotic_desktop.core.learning.vocabulary import Vocabulary
    from polyglotic_desktop.core.shared import EntryId
    from polyglotic_desktop.ui_next.saved_parts.sentence_actions import SentenceActions
    from polyglotic_desktop.ui_next.saved_parts.sentence_state import SentenceState
    from polyglotic_desktop.ui_next.saved_sentences import SavedSentences


def _tr(text: str) -> str:
    return QApplication.translate("SavedSentences", text)


def _trn(text: str, n: int) -> str:
    return QApplication.translate("SavedSentences", text, None, n)


def found_said(found: int, total: int, searching: bool) -> str:
    """The line under the filters: how many sentences, or how many match."""
    if searching:
        return _trn("{found} of %Ln saved sentence(s)", total).format(found=found)
    return _trn("%Ln saved sentence(s)", total)


class SentenceListController:
    """Owns filter population, refresh, row reconciliation, creation, and teardown."""

    def __init__(
        self,
        card: SavedSentences,
        state: SentenceState,
        actions: SentenceActions,
        is_valid: Callable[[object], bool],
    ) -> None:
        self._card = card
        self._state = state
        self._actions = actions
        self._is_valid = is_valid

    def _fill_filters(self, vocabs: Sequence[tuple[str, Vocabulary]]) -> None:
        card = self._card
        chosen = card.word.currentData()
        if card.word.count() == 0 or (
            chosen is not None and all(v.saved_word(chosen) is None for _, v in vocabs)
        ):
            _fill_filter(card.word, _tr("All saved words"), [])
        card.word.before_use = self._fill_word_filter
        card.spoken.before_use = self._fill_spoken_filter

    def _fill_spoken_filter(self) -> None:
        card, state = self._card, self._state
        vocabs = state.vocabs()
        for _, v in vocabs:
            state.backfill_spoken_languages(v)
        saved = [s for _, v in vocabs for s in v.sentences]
        archive_spoken = spoken_at_occurrences(
            card.history_lines,
            (sentence for sentence in saved if not sentence.spoken_language),
            page_size=SHOWN,
        )
        resolved = [
            filter_language_code(resolved_spoken(row, archive_spoken)) for row in saved
        ]
        choices = sorted((spoken_name(code), code) for code in set(resolved) if code)
        if choices and any(not code for code in resolved):
            choices.append((_tr("Unknown language"), ""))
        _fill_filter(card.spoken, _tr("All spoken languages"), choices)

    def _fill_word_filter(self) -> None:
        seen: dict[EntryId, str] = {}
        for _, v in self._state.vocabs():
            for w in v.saved_words:
                seen.setdefault(w.entry_id, w.headword)
        _fill_filter(
            self._card.word,
            _tr("All saved words"),
            sorted((head, eid) for eid, head in seen.items()),
        )

    def refresh(self, *, ordered: list[SavedSentence] | None = None) -> None:
        card, state, actions = self._card, self._state, self._actions
        with spans.span("words.sentences"):
            vocabs = state.vocabs()
            for _, v in vocabs:
                state.backfill_spoken_languages(v)
            self._fill_filters(vocabs)
            query = card.search.text()
            word: EntryId | None = card.word.currentData()
            opened = state.opened_word
            if opened is not None and card.word.findData(opened) < 0:
                word = opened
            searching = bool(query.strip()) or word is not None
            if ordered is None:
                found, owners = collect_sentences(
                    vocabs,
                    query,
                    word,
                    searching=searching,
                    oldest_first=card.sort.currentData() == "oldest",
                    opened_word=opened,
                )
            else:
                found = ordered
                owners = {s.id: (lang, v) for lang, v in vocabs for s in v.sentences}
            state.sentence_owners = owners
            wanted = card.spoken.currentData()
            if wanted is not None:
                spoken = spoken_at_occurrences(
                    card.history_lines,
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
            visible = found[: card.shown]
            archived = spoken_at_occurrences(
                card.history_lines, visible, page_size=SHOWN
            )
            has_undo = bool(actions.undo_entries)
            card._list(visible, archived)
            if opened is not None and word == opened:
                state.show_heard(opened)
            else:
                card.heard.clear()
            has_heard = opened is not None and bool(card.heard.shown)
            card.said.setText(found_said(len(found), total, searching))
            card.said.setVisible(total > 0 or has_undo)
            card.more.setVisible(len(found) > card.shown)
            if opened is not None:
                empty = not found and not has_heard
                card.empty.setText(_tr("No saved sentences with this word yet"))
                tip = ""
            else:
                empty = total == 0
                card.empty.setText(_tr("Save a caption to keep it here"))
                tip = save_hint()
            card.empty.setToolTip(tip)
            card.empty.setAccessibleDescription(tip)
            card.empty.setVisible(empty and not has_undo)
            if card.subtitle is not None:
                card.subtitle.hide()
            card.examples.setVisible(
                opened is not None and word == opened and card.example_rows.count() > 0
            )
            for each in (card.search, card.word, card.sort, card.links_button):
                each.setVisible(total > 0 or has_undo)
            card.spoken.setVisible(
                any(v.has_spoken_languages() for _, v in vocabs)
                or (
                    card.history_lines is not None
                    and any(v.has_saved_sentence_links() for _, v in vocabs)
                )
            )
            if card.on_refreshed is not None:
                card.on_refreshed()

    def list_rows(
        self,
        sentences: Sequence[SavedSentence],
        archived: Mapping[ArchiveOccurrence, str],
    ) -> None:
        card, state, actions = self._card, self._state, self._actions
        active_look = state.links.look if state.links.active else None
        sources: list[SentenceRowSource] = [
            (
                sentence,
                card.transcript_opener is not None
                and (
                    card.history_lines is None
                    or (sentence.session_id, sentence.line_number) in archived
                ),
                code := resolved_spoken(sentence, archived),
                spoken_tag_text(code) if code else "",
                state.readings.for_sentence(sentence.original, code),
                state.readings.appearance,
                active_look,
            )
            for sentence in sentences
        ]
        placeholders = active_undo_slots(actions.undo_entries, self._is_valid)
        # Hide the rows container when inserting/rebuilding multiple rows so each
        # widget.show() does not trigger an O(N^2) parent layout pass.
        existing = {row.sentence_id: row.source for row in state.view.rows}
        new_rows = sum(1 for source in sources if existing.get(source[0].id) != source)
        batch = (
            not card.rows.isHidden() and actions.editing_row is None and new_rows > 1
        )
        focused = QApplication.focusWidget() if batch else None
        had_row_focus = focused is not None and (
            focused is card.rows or card.rows.isAncestorOf(focused)
        )
        pending_focus = state.view.pending_focus
        bar = state.view.scroll_bar(card) if batch else None
        scroll_before = bar.value() if bar is not None else 0
        if batch:
            card.rows.hide()
        try:
            state.view.reconcile(
                card,
                card.list,
                sources,
                self._make_row,
                self._discard_row,
                placeholders=placeholders,
            )
            for row in state.view.rows:
                row.set_has_clip(
                    state.sentence_has_recording(row.sentence, row.language)
                )
        finally:
            if batch:
                card.rows.show()
                self._restore_batched_focus(focused, had_row_focus, pending_focus)
                if bar is not None and scroll_before > 0:
                    QTimer.singleShot(0, bar, partial(bar.setValue, scroll_before))

    def _restore_batched_focus(
        self, focused: QWidget | None, had_row_focus: bool, pending_focus: bool
    ) -> None:
        card, rows = self._card, self._state.view.rows
        if not (pending_focus or had_row_focus) or not rows:
            return
        if (
            not pending_focus
            and focused is not None
            and self._is_valid(focused)
            and focused.isVisible()
            and card.rows.isAncestorOf(focused)
        ):
            focused.setFocus(Qt.FocusReason.OtherFocusReason)
            return
        current = self._state.selection.current
        if current is not None and 0 <= current < len(rows):
            rows[current].setFocus(Qt.FocusReason.OtherFocusReason)

    def _make_row(self, source: SentenceRowSource) -> SentenceRow:
        card, state, actions = self._card, self._state, self._actions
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
            card.rows,
            card.speech,
            card.language,
            show_in_transcript,
            spoken_code,
            spoken_label,
            readings,
            appearance,
            has_clip=state.sentence_has_recording(sentence, spoken_code),
            look=active_look,
        )
        target_w = card.rows.width()
        if target_w > row.width():
            row.resize(target_w, row.height())
        row.source = source
        row.on_click = state.row_clicked
        row.play.clicked.connect(lambda _=False, r=row: actions.play(r))
        row.adjust.clicked.connect(lambda _=False, r=row: actions.adjust(r))
        row.edit.clicked.connect(lambda _=False, r=row: actions.edit(r))
        row.remove.clicked.connect(
            lambda _=False, r=row: actions.remove_rows([r], focus_next=False)
        )
        row.on_copy_audio = lambda r=row: actions.export_row(r, copy=True)
        row.on_save_audio = lambda r=row: actions.export_row(r, copy=False)
        row.on_share_audio = lambda r=row: actions.share_row(r)
        row.open_transcript = lambda r=row: open_transcript(r, card.transcript_opener)
        return row

    def _discard_row(self, row: SentenceRow) -> None:
        card, actions = self._card, self._actions
        if row is actions.editing_row:
            actions.editing_row = None
        focused = QApplication.focusWidget()
        if focused is row or (focused is not None and row.isAncestorOf(focused)):
            card.setFocus(Qt.FocusReason.OtherFocusReason)
        if card.reading is not None:
            card.reading.stop_for(row)
        if actions.clip_karaoke is not None and actions.clip_karaoke[0] is row:
            actions.clear_clip_karaoke()
        if card.clip_speaker is not None and actions.row_playing_clip(row):
            card.clip_speaker.stop()
        card.list.removeWidget(row)
        row.hide()
        row.deleteLater()

    def show_more(self) -> None:
        self._card.shown += SHOWN
        self._card.refresh()
