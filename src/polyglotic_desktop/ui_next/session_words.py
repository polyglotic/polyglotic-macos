"""Unfamiliar words computed on open for History's session review (no disk storage)."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass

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
from polyglotic_desktop.core.shared import EntryFacts, EntryId, WordStatus
from polyglotic_desktop.ports.history import SessionHeader, SessionLine, SessionLines
from polyglotic_desktop.ui_next.controls import GlyphButton
from polyglotic_desktop.ui_next.glyphs import Glyph
from polyglotic_desktop.ui_next.line_actions import attach_icon_tooltip
from polyglotic_desktop.ui_next.views.history_tiles import (
    SESSION_NEW_WORDS_LIMIT,
)
from polyglotic_desktop.ui_next.views.lookup import Learner


def _tr(text: str) -> str:
    return QApplication.translate("SessionPage", text)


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
    limit: int | None = None,
    sort_by: str = "count",
) -> list[SessionWord]:
    """Rank unfamiliar words in `lines` by times heard, from learner statuses."""
    if learner is None or not lines:
        return []
    cap = SESSION_NEW_WORDS_LIMIT.value if limit is None else max(0, limit)
    if cap == 0:
        return []
    counts: dict[EntryId, int] = {}
    first: dict[
        EntryId,
        tuple[int, EntryFacts, str, str | None, int, str, int, str, str],
    ] = {}
    known: set[EntryId] = set()
    order = 0
    for line in lines:
        language = line.spoken_language or default_language
        if not learner.learns(language):
            continue
        tools = learner.of(language)
        if not tools.ready:
            continue
        knowledge = learner.knowledge_of(language)
        if knowledge is None:
            continue
        original = line.edited_original or line.edited or line.original
        if not original:
            continue
        translation = line.corrected_translation
        for word in learner.words_in(original, language):
            if word.entry.is_name:
                continue
            entry_id = word.entry.entry_id
            if entry_id in known:
                continue
            if entry_id not in counts:
                if knowledge.known(word.entry).known:
                    known.add(entry_id)
                    continue
                sid, source_number = (
                    line_ref(line.number)
                    if line_ref is not None
                    else (line.session_id, line.number)
                )
                first[entry_id] = (
                    order,
                    word.entry,
                    original[word.start : word.end],
                    language,
                    line.number,
                    sid,
                    source_number,
                    original,
                    translation,
                )
                order += 1
                counts[entry_id] = 0
            counts[entry_id] += 1
    if sort_by == "order":
        ranked = sorted(counts, key=lambda entry_id: first[entry_id][0])[:cap]
    else:
        ranked = sorted(
            counts,
            key=lambda entry_id: (
                -counts[entry_id],
                first[entry_id][1].frequency_rank or float("inf"),
                first[entry_id][0],
            ),
        )[:cap]
    result: list[SessionWord] = []
    for entry_id in ranked:
        (
            _order,
            facts,
            surface,
            language,
            display_number,
            sid,
            source_number,
            original,
            translation,
        ) = first[entry_id]
        entry = next(
            (
                item
                for item in learner.lookup(surface, language)
                if item.entry_id == entry_id
            ),
            None,
        )
        headword = entry.headword if entry is not None else surface
        traditional = entry.traditional if entry is not None else ""
        reading = entry.reading if entry is not None else ""
        meaning = entry.meanings[0] if entry is not None and entry.meanings else ""
        result.append(
            SessionWord(
                entry_id=entry_id,
                facts=facts,
                text=surface,
                headword=headword,
                traditional=traditional,
                reading=reading,
                meaning=meaning,
                language=language,
                count=counts[entry_id],
                frequency_rank=facts.frequency_rank,
                line_number=display_number,
                session_id=sid,
                source_line_number=source_number,
                source_sentence=original,
                source_translation=translation,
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
        vocabulary = self._vocabulary()
        if vocabulary.saved_word(self.word.entry_id) is not None:
            vocabulary.unsave(self.word.entry_id)
        else:
            vocabulary.save(
                self.word.entry_id,
                self.word.headword,
                self.word.traditional,
                self.word.reading,
                self.word.meaning,
                LookupContext(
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
        vocabulary.set_status(self.word.entry_id, next_status)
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


def fill_session_words(
    listing: QListWidget,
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
) -> list[SessionWordRow]:
    """Populate `listing` lazily with unfamiliar session words or fallback words."""
    rows: list[SessionWordRow] = []
    if learner is None:
        listing.clear()
        listing.addItems([word.headword for word in fallback])
        return rows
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
    rows = populate_session_words(listing, unfamiliar, learner, on_changed=on_changed)
    if not listing.property("_open_wired"):
        listing.setProperty("_open_wired", True)
        listing.itemActivated.connect(
            lambda item: (
                on_open(word.line_number)
                if isinstance(word := item.data(Qt.ItemDataRole.UserRole), SessionWord)
                else None
            )
        )
    return rows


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
