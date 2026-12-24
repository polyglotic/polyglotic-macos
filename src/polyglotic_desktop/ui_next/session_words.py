"""Unfamiliar words computed on open for History's session review (no disk storage)."""

from __future__ import annotations

from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import TYPE_CHECKING

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtWidgets import (
    QApplication,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from polyglotic_desktop.core.learning.lookups import LookupContext
from polyglotic_desktop.core.learning.saved_words import SavedWord
from polyglotic_desktop.core.listening.history import Caption
from polyglotic_desktop.core.shared import EntryFacts, EntryId, WordStatus
from polyglotic_desktop.ports.history import SessionHeader, SessionLine, SessionLines
from polyglotic_desktop.ui_next.kit.controls import GlyphButton
from polyglotic_desktop.ui_next.kit.glyphs import Glyph
from polyglotic_desktop.ui_next.kit.line_actions import attach_icon_tooltip
from polyglotic_desktop.ui_next.views.captions import Line
from polyglotic_desktop.ui_next.views.history_tiles import (
    SESSION_NEW_WORDS_LIMIT,
)
from polyglotic_desktop.ui_next.views.lookup import Learner

if TYPE_CHECKING:
    from polyglotic_desktop.ui_next.views.side_panel import PanelTranscript


def _tr(text: str) -> str:
    return QApplication.translate("SessionPage", text)


def _lookup_entry_details(
    learner: Learner, surface: str, language: str | None, entry_id: EntryId
) -> tuple[str, str, str, tuple[str, ...]]:
    entry = next(
        (e for e in learner.lookup(surface, language) if e.entry_id == entry_id), None
    )
    if entry is None:
        return (surface, "", "", ())
    return (
        entry.headword or surface,
        entry.traditional,
        entry.reading,
        tuple(entry.meanings),
    )


def toggle_saved_word(
    learner: Learner | None,
    *,
    language: str | None,
    entry_id: EntryId,
    headword: str,
    traditional: str,
    reading: str,
    meaning: str,
    context: LookupContext,
) -> bool:
    """Toggle a session word's saved status in `learner`'s vocabulary."""
    if learner is None:
        return False
    vocab = learner.of(language).vocabulary
    if vocab.saved_word(entry_id) is not None:
        vocab.run_admitted(lambda: vocab.unsave(entry_id))
        return False
    vocab.run_admitted(
        lambda: vocab.save(entry_id, headword, traditional, reading, meaning, context)
    )
    return True


def _unknown_words(
    learner: Learner, text: str, language: str | None, known: set[EntryId]
) -> list[tuple[EntryId, EntryFacts, str]]:
    if not text or not learner.learns(language) or not learner.of(language).ready:
        return []
    knowledge = learner.knowledge_of(language)
    if knowledge is None:
        return []
    out: list[tuple[EntryId, EntryFacts, str]] = []
    for word in learner.words_in(text, language):
        facts = word.entry
        if facts.is_name or facts.entry_id in known:
            continue
        if knowledge.known(facts).known:
            known.add(facts.entry_id)
            continue
        out.append((facts.entry_id, facts, text[word.start : word.end]))
    return out


@dataclass(frozen=True, slots=True)
class HeardWord:
    facts: EntryFacts
    text: str
    language: str | None


@dataclass(slots=True)
class WordOccurrences:
    word: HeardWord
    lines: list[Line]
    count: int = 0
    headword: str = ""
    traditional: str = ""
    reading: str = ""
    meaning: str = ""
    meanings: tuple[str, ...] = ()
    saved: bool = False
    looked_up: bool = False


class PanelWords:
    """Session-scoped unfamiliar and saved words for the narrow docked session view."""

    def __init__(
        self,
        learner: Learner | None,
        *,
        looked_up: Collection[EntryId] | None = None,
    ) -> None:
        self.learner = learner
        self._looked_up = looked_up
        self._cache: dict[int, tuple[Caption, tuple[HeardWord, ...]]] = {}
        self._entries: dict[EntryId, tuple[str, str, str, tuple[str, ...]]] = {}

    def _words(self, line: Line, caption: Caption) -> tuple[HeardWord, ...]:
        learner = self.learner
        language = caption.language
        if learner is None or not learner.learns(language):
            return ()
        cached = self._cache.get(line.key)
        if cached is not None and cached[0] is caption:
            return cached[1]
        if not learner.of(language).ready:
            return ()
        text = caption.original
        result = tuple(
            HeardWord(word.entry, text[word.start : word.end], language)
            for word in learner.words_in(text, language)
            if not word.entry.is_name
        )
        self._cache[line.key] = caption, result
        return result

    def unfamiliar(self, model: PanelTranscript) -> list[WordOccurrences]:
        learner = self.learner
        if learner is None:
            return []
        found: dict[EntryId, WordOccurrences] = {}
        known: set[EntryId] = set()
        looked_up_ids = set(self._looked_up) if self._looked_up is not None else set()
        active = {line.key for line in model.session_lines}
        self._cache = {k: v for k, v in self._cache.items() if k in active}
        for line in model.all_lines:
            if line.live:
                continue
            caption = model.caption(line.key)
            if caption is None:
                continue
            for word in self._words(line, caption):
                entry_id = word.facts.entry_id
                if entry_id in known:
                    continue
                occurrence = found.get(entry_id)
                if occurrence is None:
                    knowledge = learner.knowledge_of(word.language)
                    if knowledge is None or knowledge.known(word.facts).known:
                        known.add(entry_id)
                        continue
                    occurrence = found[entry_id] = WordOccurrences(word, [])
                occurrence.count += 1
                if not occurrence.lines or occurrence.lines[-1] is not line:
                    occurrence.lines.append(line)
        for entry_id, occ in found.items():
            word = occ.word
            if entry_id not in self._entries:
                self._entries[entry_id] = _lookup_entry_details(
                    learner, word.text, word.language, entry_id
                )
            headword, occ.traditional, occ.reading, occ.meanings = self._entries[
                entry_id
            ]
            occ.headword = headword or word.text
            occ.meaning = occ.meanings[0] if occ.meanings else ""
            occ.saved = (
                learner.of(word.language).vocabulary.saved_word(entry_id) is not None
            )
            occ.looked_up = entry_id in looked_up_ids and not occ.saved
        return sorted(
            found.values(),
            key=lambda x: (
                not x.looked_up,
                -x.count,
                x.word.facts.frequency_rank or float("inf"),
            ),
        )

    def dictionary_ready(self) -> None:
        self._cache.clear()
        self._entries.clear()

    def saved(self, model: PanelTranscript) -> list[tuple[SavedWord, Line]]:
        learner = self.learner
        if learner is None or not model.sources:
            return []
        start = min(view.started_at for _, view in model.sources.values())
        end = datetime.now(start.tzinfo)
        vocabs = {learner.vocabulary}
        captions: dict[str, list[Line]] = {}
        for line in model.session_lines:
            if line.live:
                continue
            if (cap := model.caption(line.key)) is not None:
                for text in {
                    cap.original,
                    *(c.original for c in cap.clauses),
                    *(r.text for r in line.rows),
                }:
                    if text:
                        captions.setdefault(text, []).append(line)
                if learner.learns(cap.language):
                    vocabs.add(learner.of(cap.language).vocabulary)
            for row in line.rows:
                if learner.learns(row.language):
                    vocabs.add(learner.of(row.language).vocabulary)
        saved = [
            (word, match)
            for vocab in vocabs
            for word in vocab.words_first_saved_between(start, end)
            if (
                match := next(
                    (
                        ln
                        for ln in reversed(captions.get(word.source_sentence, []))
                        if ln.started_at <= word.saved_at
                    ),
                    None,
                )
            )
            is not None
        ]
        return sorted(saved, key=lambda item: item[0].saved_at, reverse=True)


@dataclass(frozen=True, slots=True)
class SessionWord:
    """One unfamiliar word heard in a kept session, computed in memory on open."""

    entry_id: EntryId
    facts: EntryFacts
    text: str
    headword: str
    traditional: str
    reading: str
    meaning: str
    language: str | None
    count: int
    frequency_rank: int | None
    line_number: int
    session_id: str
    source_line_number: int
    source_sentence: str
    source_translation: str


def unfamiliar_session_words(
    lines: Sequence[SessionLine],
    learner: Learner | None,
    *,
    default_language: str | None = None,
    line_ref: Callable[[int], tuple[str, int]] | None = None,
    sort_by: str = "count",
) -> list[SessionWord]:
    """Rank unfamiliar words in `lines` by times heard, from learner statuses."""
    if learner is None or not lines:
        return []
    counts: dict[EntryId, int] = {}
    first: dict[
        EntryId,
        tuple[int, EntryFacts, str, str | None, int, str, int, str, str],
    ] = {}
    known: set[EntryId] = set()
    for line in lines:
        language = line.spoken_language or default_language
        original = line.edited_original or line.edited or line.original
        for entry_id, facts, surface in _unknown_words(
            learner, original, language, known
        ):
            if entry_id not in counts:
                sid, src_num = (
                    line_ref(line.number)
                    if line_ref is not None
                    else (line.session_id, line.number)
                )
                first[entry_id] = (
                    len(first),
                    facts,
                    surface,
                    language,
                    line.number,
                    sid,
                    src_num,
                    original,
                    line.corrected_translation,
                )
            counts[entry_id] = counts.get(entry_id, 0) + 1
    key_fn = (
        (lambda eid: first[eid][0])
        if sort_by == "order"
        else (
            lambda eid: (
                -counts[eid],
                first[eid][1].frequency_rank or float("inf"),
                first[eid][0],
            )
        )
    )
    result: list[SessionWord] = []
    for entry_id in sorted(counts, key=key_fn)[: SESSION_NEW_WORDS_LIMIT.value]:
        _, facts, surface, lang, disp_no, sid, src_no, orig, trans = first[entry_id]
        head, trad, reading, meanings = _lookup_entry_details(
            learner, surface, lang, entry_id
        )
        result.append(
            SessionWord(
                entry_id,
                facts,
                surface,
                head,
                trad,
                reading,
                meanings[0] if meanings else "",
                lang,
                counts[entry_id],
                facts.frequency_rank,
                disp_no,
                sid,
                src_no,
                orig,
                trans,
            )
        )
    return result


class SessionWordRow(QWidget):
    """One unfamiliar-word row in History's session rail with Save and Known icon buttons."""

    changed = Signal()

    def __init__(
        self,
        word: SessionWord,
        learner: Learner,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.word = word
        self._learner = learner
        self.setObjectName("session_page.new_word")
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        row = QHBoxLayout(self)
        row.setContentsMargins(8, 6, 8, 6)
        row.setSpacing(8)

        text_col = QVBoxLayout()
        text_col.setContentsMargins(0, 0, 0, 0)
        text_col.setSpacing(2)

        #: One unfamiliar word with reading and how many times it was heard.
        if word.reading:
            title = _tr("{word} · {reading} · ×{count}").format(
                word=word.headword, reading=word.reading, count=word.count
            )
        else:
            #: One unfamiliar word and how many times it was heard in the session.
            title = _tr("{word} · ×{count}").format(
                word=word.headword, count=word.count
            )
        self.word_label = QLabel(title, self)
        self.word_label.setObjectName("session_page.new_word.headword")
        self.word_label.setWordWrap(True)
        text_col.addWidget(self.word_label)
        self.meaning_label: QLabel | None = None
        if word.meaning:
            self.meaning_label = QLabel(word.meaning, self)
            self.meaning_label.setObjectName("session_page.new_word.meaning")
            self.meaning_label.setProperty("foot", True)
            self.meaning_label.setWordWrap(True)
            text_col.addWidget(self.meaning_label)
        row.addLayout(text_col, 1)

        actions = QHBoxLayout()
        actions.setContentsMargins(0, 0, 0, 0)
        actions.setSpacing(4)
        self.save_button = GlyphButton(Glyph.PLUS, self)
        self.save_button.setObjectName("session_page.new_word.save")
        self.save_button.setCheckable(True)
        self.save_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.save_button.clicked.connect(self._toggle_save)
        attach_icon_tooltip(self.save_button)
        actions.addWidget(self.save_button)

        self.known_button = GlyphButton(Glyph.CHECK, self)
        self.known_button.setObjectName("session_page.new_word.known")
        self.known_button.setAccessibleName(_tr("Known"))
        self.known_button.setToolTip(_tr("Known"))
        self.known_button.setCheckable(True)
        self.known_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.known_button.clicked.connect(self._toggle_known)
        attach_icon_tooltip(self.known_button)
        actions.addWidget(self.known_button)
        row.addLayout(actions)

        self.sync()

    def hasHeightForWidth(self) -> bool:
        return True

    def heightForWidth(self, width: int) -> int:
        layout = self.layout()
        if layout is None:
            return self.sizeHint().height()
        height = layout.totalHeightForWidth(max(1, width))
        return height if height > 0 else self.sizeHint().height()

    def _vocabulary(self):
        return self._learner.of(self.word.language).vocabulary

    def sync(self) -> None:
        vocabulary = self._vocabulary()
        saved = vocabulary.saved_word(self.word.entry_id) is not None
        self.save_button.setChecked(saved)
        self.save_button.glyph = Glyph.SAVE_FILLED if saved else Glyph.PLUS
        label = _tr("Saved") if saved else _tr("Save")
        self.save_button.setAccessibleName(label)
        self.save_button.setToolTip(label)
        self.save_button.update()
        knowledge = self._learner.knowledge_of(self.word.language)
        known = (
            knowledge.known(self.word.facts).known if knowledge is not None else False
        )
        self.known_button.setChecked(known)
        self.word_label.setEnabled(not known)
        if self.meaning_label is not None:
            self.meaning_label.setEnabled(not known)

    def _toggle_save(self) -> None:
        toggle_saved_word(
            self._learner,
            language=self.word.language,
            entry_id=self.word.entry_id,
            headword=self.word.headword,
            traditional=self.word.traditional,
            reading=self.word.reading,
            meaning=self.word.meaning,
            context=LookupContext(
                self.word.source_sentence,
                self.word.source_translation,
                session_id=self.word.session_id,
                line_number=self.word.source_line_number,
            ),
        )
        self.sync()
        self.changed.emit()

    def _toggle_known(self) -> None:
        vocabulary = self._vocabulary()
        knowledge = self._learner.knowledge_of(self.word.language)
        known = (
            knowledge.known(self.word.facts).known if knowledge is not None else False
        )
        next_status = WordStatus.NEW if known else WordStatus.KNOWN
        vocabulary.run_admitted(
            lambda: vocabulary.set_status(self.word.entry_id, next_status)
        )
        self.sync()
        self.changed.emit()


def saved_word_for_mark(
    saved_id: str, new_words: Sequence[SavedWord], learner: Learner | None
) -> SavedWord | None:
    found = next((item for item in new_words if str(item.entry_id) == saved_id), None)
    if found is not None or learner is None:
        return found
    entry_id = EntryId(saved_id)
    learners: Sequence[Learner] = tuple(getattr(learner, "every", (learner,)))
    for each in learners:
        if (saved := each.vocabulary.saved_word(entry_id)) is not None:
            return saved
    return None


def _session_utc_date(started_at: str) -> date | None:
    if not started_at:
        return None
    try:
        parsed = datetime.fromisoformat(started_at)
    except ValueError:
        return None
    return parsed.date() if parsed.tzinfo is None else parsed.astimezone(UTC).date()


def partition_session_words(
    words: Sequence[SessionWord],
    learner: Learner | None,
    session_date: date | None,
) -> tuple[list[SessionWord], list[SessionWord]]:
    """Split unfamiliar words into (first-heard on session_date, other unknown)."""
    new_words: list[SessionWord] = []
    unknown_words: list[SessionWord] = []
    for word in words:
        first_heard: date | None = None
        if learner is not None and session_date is not None:
            vocab = learner.of(word.language).vocabulary
            exposure = vocab.exposures(word.entry_id)
            first_heard = exposure.first_heard if exposure is not None else None
        if session_date is not None and first_heard == session_date:
            new_words.append(word)
        else:
            unknown_words.append(word)
    return new_words, unknown_words


def _wire_word_open(listing: QListWidget, on_open: Callable[[int], object]) -> None:
    if not listing.property("_open_wired"):
        listing.setProperty("_open_wired", True)
        listing.itemActivated.connect(
            lambda item: (
                on_open(word.line_number)
                if isinstance(word := item.data(Qt.ItemDataRole.UserRole), SessionWord)
                else None
            )
        )


def fill_partitioned_session_words(
    new_listing: QListWidget,
    unknown_listing: QListWidget,
    reader: SessionLines,
    header: SessionHeader,
    loaded: Sequence[SessionLine],
    *,
    complete: bool,
    window_limit: int,
    learner: Learner | None,
    fallback: Sequence[SavedWord],
    line_ref: Callable[[int], tuple[str, int]],
    on_open: Callable[[int], object],
    sort_by: str = "count",
    on_changed: Callable[[], None] | None = None,
) -> tuple[list[SessionWordRow], list[SessionWordRow]]:
    """Populate New words (first heard this session's day) and Unknown words."""
    if learner is None:
        new_listing.clear()
        unknown_listing.clear()
        new_listing.addItems([word.headword for word in fallback])
        return [], []
    lines = (
        loaded if complete else reader.lines_after(header.id, None, limit=window_limit)
    )
    languages = [code.strip() for code in header.languages.split(",") if code.strip()]
    unfamiliar = unfamiliar_session_words(
        lines,
        learner,
        default_language=languages[0] if len(languages) == 1 else None,
        line_ref=line_ref,
        sort_by=sort_by,
    )
    new_words, unknown_words = partition_session_words(
        unfamiliar, learner, _session_utc_date(header.started_at)
    )
    new_rows = populate_session_words(
        new_listing, new_words, learner, on_changed=on_changed
    )
    unknown_rows = populate_session_words(
        unknown_listing, unknown_words, learner, on_changed=on_changed
    )
    _wire_word_open(new_listing, on_open)
    _wire_word_open(unknown_listing, on_open)
    return new_rows, unknown_rows


def populate_session_words(
    listing: QListWidget,
    words: Sequence[SessionWord],
    learner: Learner,
    *,
    on_changed: Callable[[], None] | None = None,
) -> list[SessionWordRow]:
    """Mount one interactive row per unfamiliar session word in `listing`."""
    listing.clear()
    rows: list[SessionWordRow] = []
    for word in words:
        item = QListWidgetItem(listing)
        item.setData(Qt.ItemDataRole.UserRole, word)
        row = SessionWordRow(word, learner, listing)
        if on_changed is not None:
            row.changed.connect(on_changed)
        row.ensurePolished()
        row.adjustSize()
        item.setSizeHint(QSize(0, row.sizeHint().height() + 8))
        listing.setItemWidget(item, row)
        rows.append(row)
    return rows
