"""Word occurrences in the side panel's retained session lines."""

from collections.abc import Collection
from dataclasses import dataclass
from datetime import datetime

from polyglotic_desktop.core.learning.saved_words import SavedWord
from polyglotic_desktop.core.listening.history import Caption
from polyglotic_desktop.core.shared import EntryFacts, EntryId
from polyglotic_desktop.ui_next.views.captions import Line
from polyglotic_desktop.ui_next.views.lookup import Learner
from polyglotic_desktop.ui_next.views.side_panel import PanelTranscript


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
        self._cache = {
            key: value for key, value in self._cache.items() if key in active
        }
        for line in model.all_lines:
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
        for entry_id, occurrence in found.items():
            word = occurrence.word
            if entry_id not in self._entries:
                entry = next(
                    (
                        entry
                        for entry in learner.lookup(word.text, word.language)
                        if entry.entry_id == entry_id
                    ),
                    None,
                )
                self._entries[entry_id] = (
                    (
                        entry.headword,
                        entry.traditional,
                        entry.reading,
                        tuple(entry.meanings),
                    )
                    if entry is not None
                    else (word.text, "", "", ())
                )
            headword, traditional, reading, meanings = self._entries[entry_id]
            occurrence.headword = headword or word.text
            occurrence.traditional = traditional
            occurrence.reading = reading
            occurrence.meanings = meanings
            occurrence.meaning = meanings[0] if meanings else ""
            vocabulary = learner.of(word.language).vocabulary
            occurrence.saved = vocabulary.saved_word(entry_id) is not None
            occurrence.looked_up = entry_id in looked_up_ids and not occurrence.saved
        return sorted(
            found.values(),
            key=lambda item: (
                not item.looked_up,
                -item.count,
                item.word.facts.frequency_rank or float("inf"),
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
        vocabularies = {learner.vocabulary}
        captions: dict[str, list[Line]] = {}
        for line in model.session_lines:
            caption = model.caption(line.key)
            if caption is not None:
                contexts = {
                    caption.original,
                    *(clause.original for clause in caption.clauses),
                }
                contexts.update(row.text for row in line.rows)
                for text in contexts:
                    if text:
                        captions.setdefault(text, []).append(line)
                if learner.learns(caption.language):
                    vocabularies.add(learner.of(caption.language).vocabulary)
            for row in line.rows:
                if learner.learns(row.language):
                    vocabularies.add(learner.of(row.language).vocabulary)
        saved = []
        for vocabulary in vocabularies:
            for word in vocabulary.words_first_saved_between(start, end):
                match = next(
                    (
                        line
                        for line in reversed(captions.get(word.source_sentence, []))
                        if line.started_at <= word.saved_at
                    ),
                    None,
                )
                if match is not None:
                    saved.append((word, match))
        return sorted(saved, key=lambda item: item[0].saved_at, reverse=True)
