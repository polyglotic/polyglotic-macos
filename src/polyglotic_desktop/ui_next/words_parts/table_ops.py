"""Words/Sentences table and recall controller for WordsPage."""

from __future__ import annotations

from collections.abc import Iterator
from typing import TYPE_CHECKING

from PySide6.QtCore import QLocale, QTimer
from PySide6.QtWidgets import QApplication

from polyglotic_desktop.ui_next.kit.controls import Card, Combo, Flow
from polyglotic_desktop.ui_next.kit.form import (
    column,
    fill,
    named,
    note,
    row,
    say,
    segmented,
)
from polyglotic_desktop.ui_next.kit.list_chrome import SearchField as Field
from polyglotic_desktop.ui_next.kit.list_chrome import action_button as _button
from polyglotic_desktop.ui_next.kit.list_keys import show_owner_tab
from polyglotic_desktop.ui_next.language_tags import spoken_tag_text
from polyglotic_desktop.ui_next.saved_sentences import SavedSentences
from polyglotic_desktop.ui_next.views.words import (
    MAX_ROWS,
    SAVED_WORDS_ROWS,
    WordRows,
    WordShow,
    WordSort,
    word_list_page,
)
from polyglotic_desktop.ui_next.word_table import Item, SelectionBar, WordTable
from polyglotic_desktop.ui_next.words_parts.helpers import (
    IGNORE,
    KNOWN,
    NEW,
    REMOVE,
    SAVE,
    TAB_SENTENCES,
    TAB_WORDS,
    all_saved_id,
    heard_line,
    language_said,
    words_count,
)

if TYPE_CHECKING:
    from polyglotic_desktop.app.session_recall import RecallQuestion
    from polyglotic_desktop.ui_next.words_page import WordsPage


def _tr(text: str) -> str:
    return QApplication.translate("Words", text)


class WordsTableController:
    """Owns word-list index rows, search debounce timer, and sentence-recall state."""

    searching: QTimer

    def __init__(self, page: WordsPage, rows_by_language: dict[str, WordRows]) -> None:
        self._page = page
        self.rows_by_language = rows_by_language
        self.recall_sources: list[tuple[str, int]] = []
        self.recall_dirty = False
        self.recall_key: tuple[object, ...] | None = None

    def build_sentences(self) -> None:
        page = self._page
        pane = page._sentences_pane
        if pane.layout() is not None:
            return
        content = column(pane, spacing=16)
        from polyglotic_desktop.ui_next.session_recall import SessionRecall

        self.recall_sources = []
        self.recall_dirty = False
        self.recall_key = None
        recall = SessionRecall(
            self.load_saved_sentence_recall,
            toggle_text=_tr("Practise saved lines"),
            toggle_name="words.practise_saved_lines",
            empty_text=_tr("Save a few more lines with words to practise here."),
            parent=pane,
        )
        recall.setObjectName("words.sentence_recall")
        recall.line_wanted.connect(self.open_recall_source)
        recall.hide()
        recall.toggle.setEnabled(False)
        content.addWidget(recall)
        page._sentence_recall = recall
        first = page.learners[0]
        learner = first if hasattr(first, "of") else None
        sentences = SavedSentences(
            lambda: page.learners[0].vocabulary,
            page._speech,
            first.language,
            undo=page.undo_stack,
            learner=learner,  # type: ignore[arg-type]
            vocabularies=lambda: [
                (l.language, l.vocabulary) for l in page._active_learners()
            ],
            local_keys=page._local_keys,
            parent=pane,
        )
        sentences._hide_embedded_title = True
        for header_label in (sentences.title, sentences.subtitle):
            if header_label is not None:
                header_label.hide()
        sentences.on_before_restore = lambda: show_owner_tab(page, TAB_SENTENCES)
        sentences.on_refreshed = self.on_sentences_refreshed
        sentences.links_wanted.connect(lambda on: self.on_links_wanted(sentences, on))
        sentences.follow_look(page._look)
        sentences.use_transcript_opener(page._transcript_opener)
        sentences.use_history_lines(page._history_lines)
        if page._say_it is not None:
            sentences.use_say_it(page._say_it)
        if page._clips is not None:
            sentences.use_clips(*page._clips)
        if page._lifecycle.reading_options is not None:
            en, jp, rp, rsp, app = page._lifecycle.reading_options
            sentences.use_reading_options(
                enabled_languages=en,
                japanese=jp,
                reading_past=rp,
                respelling_past=rsp,
                appearance=app,
            )
        page._sentences = sentences
        content.addWidget(sentences)

    def on_sentences_refreshed(self) -> None:
        self._page._lifecycle.dirty_tabs.discard(TAB_SENTENCES)
        self.sync_sentence_recall()

    def on_links_wanted(self, source: object, on: bool) -> None:
        page = self._page
        updated = (
            page._sentences._links.look
            if page._sentences is not None and source is page._sentences
            else page.word_detail.heard._links.look
        )
        page.follow_look(updated)
        page.links_wanted.emit(bool(on))

    def sync_sentence_recall(self) -> None:
        page = self._page
        if page._sentence_recall is None:
            return
        active = page._active_learners()
        total = sum(l.vocabulary.saved_sentence_count for l in active)
        spoken_filter = page.sentences.spoken.currentData()
        in_all_saved = (
            page.collections.active_id == all_saved_id()
            and page.tabs.currentIndex() == TAB_SENTENCES
        )
        has_sentences = (
            in_all_saved and total > 0 and page.sentences._opened_word is None
        )
        if has_sentences and spoken_filter is not None:
            has_sentences = bool(page.sentences._view.rows)
        page.sentence_recall.toggle.setEnabled(has_sentences)
        page.sentence_recall.setVisible(has_sentences)
        key: tuple[object, ...] = (
            page._selected_language(),
            spoken_filter,
            total,
            has_sentences,
        )
        if not has_sentences:
            page.sentence_recall.reset(collapse=True)
            self.recall_dirty = False
        elif self.recall_dirty or key != self.recall_key:
            page.sentence_recall.reset(collapse=False)
            self.recall_dirty = False
        self.recall_key = key

    def load_saved_sentence_recall(self) -> Iterator[tuple[RecallQuestion, ...] | None]:
        from polyglotic_desktop.ui_next.language_tags import filter_language_code
        from polyglotic_desktop.ui_next.session_recall import saved_sentences_recall

        page = self._page
        spoken_filter = page.sentences.spoken.currentData()
        groups = []
        for learner in page._active_learners():
            items = learner.vocabulary.sentences
            if isinstance(spoken_filter, str) and spoken_filter:
                items = [
                    s
                    for s in items
                    if filter_language_code(s.spoken_language) == spoken_filter
                ]
            headwords = [w.headword for w in learner.vocabulary.saved_words]
            groups.append((learner.language, items, headwords))
        questions, sources = saved_sentences_recall(
            groups, allow_source=page._transcript_opener is not None
        )
        self.recall_sources = sources
        yield questions

    def open_recall_source(self, index: int) -> None:
        opener = self._page._transcript_opener
        if opener is None or not (0 <= index < len(self.recall_sources)):
            return
        session_id, line_number = self.recall_sources[index]
        opener(session_id, line_number)

    def build_words(self) -> None:
        page = self._page
        pane = page._words_pane
        if pane.layout() is not None:
            return
        content = column(pane, spacing=16)
        card = named(Card(_tr("Words"), parent=pane), wordsPanel=True)
        if card.title is not None:
            card.title.hide()
        page.words_card = card

        controls = Flow(spacing=8, line_spacing=6)
        page.show_filter = segmented(
            [
                (WordShow.SAVED, _tr("Saved")),
                (WordShow.UNKNOWN, _tr("Unknown")),
                (WordShow.KNOWN, _tr("Known")),
                (WordShow.ALL, _tr("All")),
            ],
            "words.show",
            _tr("Show words"),
            initial=WordShow.SAVED,
            on_change=lambda _: self.refresh_words(),
        )
        controls.addWidget(page.show_filter)
        page.sort_filter = named(Combo(card), "words.sort", _tr("Sort words"))
        for text, data in (
            (_tr("Recent"), WordSort.RECENT),
            (_tr("Most heard"), WordSort.MOST_HEARD),
            (_tr("A–Z"), WordSort.AZ),
        ):
            page.sort_filter.addItem(text, data)
        page.sort_filter.currentIndexChanged.connect(lambda _: self.refresh_words())
        controls.addWidget(page.sort_filter)
        page.search = named(
            Field(
                "words.search",
                _tr("Search words, readings or meanings"),
                clear_label=_tr("Clear search"),
            ),
            spoken=_tr("Search words"),
        )
        self.searching = QTimer(page, singleShot=True, interval=150)
        self.searching.timeout.connect(self.refresh_words)
        page.search.textChanged.connect(lambda _: self.searching.start())
        controls.add_widget(page.search, 1)
        page.words_count_label = note("", "words.count", "Dim", wrap=False)
        page.words_bar = SelectionBar("words.picked")
        for key, text, kind in (
            (SAVE, _tr("Save"), ""),
            (KNOWN, _tr("Mark known"), ""),
            (NEW, _tr("Mark unknown"), "quiet"),
            (IGNORE, _tr("Ignore"), "quiet"),
            (REMOVE, _tr("Remove"), "quiet"),
        ):
            page.words_bar.add(key, text, kind)
        page.words = named(
            WordTable(page.rows, local_keys=page._local_keys, parent=card),
            spoken=_tr("Words"),
        )
        page.words.remove_wanted.connect(page._detail.remove_picked_saved)
        page.words.edit_note_wanted.connect(page._detail.edit_row_note)
        page.words.acted.connect(page._detail.word_acted)
        page.words.picked_changed.connect(page.words_bar.show_count)
        page.words_bar.chosen.connect(page._detail.for_picked)
        page.words_all = named(_button("", "words.all"), kind="ghost")
        page.words_all.setCheckable(True)
        page.words_all.clicked.connect(lambda _on=False: self.toggle_all())
        page.words_note = note("", "words.empty", "Dim")
        page.reading = note(
            _tr("Loading your words…"), "words.words_reading", "Dim", hidden=True
        )
        fill(
            card.column,
            controls,
            page.words_count_label,
            page.words_bar,
            page.words,
            row(page.words_all, 1, spacing=0),
            page.words_note,
            page.reading,
        )
        content.addWidget(card)
        content.addSpacing(12)
        content.addStretch(1)

    def toggle_all(self) -> None:
        page = self._page
        scroll, before, inner_h = page._anchor.capture(page, page.words_all)
        tall = page.words.height()
        self.refresh_words()
        if not page.words_all.isChecked() and scroll > 0:
            bar = page.verticalScrollBar()
            bar.setValue(bar.value() - (tall - page.words.height()))
            page._anchor.arm(page.words_all, before, inner_h)
            QTimer.singleShot(0, page, page._settle_anchors)

    def refresh_tabs(self) -> None:
        page = self._page
        lifecycle = page._lifecycle
        if (
            not lifecycle.tabs_dirty
            or lifecycle.initializing
            or any(l.reading_ahead for l in page.learners)
        ):
            return
        lifecycle.tabs_dirty = False
        if (
            page.collections_detail.using_embedded_panes
            or page.collections.active_id is None
        ):
            active, selected = page._active_learners(), page._selected_language()
            transcripts = sum(
                1
                for e in page.collections.transcripts.values()
                if selected is None or e.language.strip() == selected
            )
            counts = (
                (
                    _tr("Sentences"),
                    sum(l.vocabulary.saved_sentence_count for l in active),
                ),
                (_tr("Words"), sum(l.vocabulary.saved_word_count for l in active)),
                (_tr("Transcripts"), transcripts),
            )
            for index, (title, count) in enumerate(counts):
                text = f"{title} ({QLocale().toString(count)})"
                if page.tabs.tabText(index) != text:
                    page.tabs.setTabText(index, text)
        self.sync_sentence_recall()

    def sync_words_reading(self, reading: bool) -> None:
        page = self._page
        page.reading.setVisible(reading)
        for widget in (page.show_filter, page.sort_filter, page.search, page.words):
            widget.setVisible(not reading)
        if reading:
            page.words_count_label.hide()
            page.words_all.hide()
            page.words_note.hide()

    def refresh_words(self) -> None:
        page = self._page
        if not page.tab_built(TAB_WORDS):
            return
        show = page.show_filter.value()
        assert isinstance(show, WordShow)
        if show is not WordShow.SAVED and any(l.reading_ahead for l in page.learners):
            self.sync_words_reading(True)
            return
        self.sync_words_reading(False)
        sort = WordSort(str(page.sort_filter.currentData() or WordSort.RECENT))
        query = page.search.text()
        chosen_lang = page._selected_language()
        limit = MAX_ROWS if page.words_all.isChecked() else SAVED_WORDS_ROWS
        shown, total = word_list_page(
            page.learners,
            self.rows_by_language,
            language=chosen_lang,
            show=show,
            sort=sort,
            query=query,
            limit=limit,
        )
        multi = len(page.learners) >= 2 and chosen_lang is None
        say(page.words_count_label, words_count(total) if total else "")
        all_text = (
            _tr("Show fewer")
            if page.words_all.isChecked()
            else _tr("Show all ({count})").format(count=total)
        )
        if page.words_all.text() != all_text:
            page.words_all.setText(all_text)
        show_all = total > SAVED_WORDS_ROWS
        if page.words_all.isHidden() == show_all:
            page.words_all.setVisible(show_all)
        items = [
            Item(
                entry.entry_id,
                heard_line(row.exposures),
                note=row.saved.note if row.saved else "",
                saved=row.saved is not None,
                known=row.status.status.name == "KNOWN",
                language=entry.language,
                language_tag=(
                    (spoken_tag_text(entry.language) or language_said(entry.language))
                    if multi
                    else ""
                ),
            )
            for entry in shown
            if (learner := page._learner_for(entry.language)) is not None
            and (row := learner.vocabulary.vocabulary_row(entry.entry_id)) is not None
        ]
        page.words.set_items(items)
        if total > limit > SAVED_WORDS_ROWS:
            msg = _tr("{count} more. Filter or search to find them.").format(
                count=total - MAX_ROWS
            )
        elif not items:
            msg = (
                _tr("No words match.")
                if query.strip()
                else _tr(
                    "No saved words yet. Select a word in a caption, then choose Save."
                )
                if show is WordShow.SAVED
                else _tr("No words yet. Words appear here after you hear them.")
            )
        else:
            msg = ""
        say(page.words_note, msg)
        page._lifecycle.dirty_tabs.discard(TAB_WORDS)
