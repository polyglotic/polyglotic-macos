"""Lookup recording, saved words, and Anki export methods for Vocabulary."""

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from functools import partial

from polyglotic_desktop.core.learning.anki import (
    AnkiNote,
    anki_csv,
    deck_notes,
    deck_sentences,
    sentence_note,
)
from polyglotic_desktop.core.learning.deck_words import DeckWord
from polyglotic_desktop.core.learning.levels import place
from polyglotic_desktop.core.learning.lookups import (
    DEEP_WITHIN,
    TURNS_NEW_AFTER,
    LookupContext,
    LookupCount,
)
from polyglotic_desktop.core.learning.saved_words import SavedWord, SavedWordMatcher
from polyglotic_desktop.core.learning.sentences import SavedSentence, saved_words_in
from polyglotic_desktop.core.learning.statuses import StatusRecord, StatusSource
from polyglotic_desktop.core.learning.vocabulary_types import (
    _NEVER,
    AnkiExport,
    AnkiFormat,
    Changed,
    Describe,
    EntryText,
    VocabularyChanged,
    _admitted,
    _latest_first,
    _stored_word,
    _VocabularyState,
    sentence_key,
)
from polyglotic_desktop.core.shared import (
    EntryFacts,
    EntryId,
    WordLookedUp,
    WordSaved,
    WordStatus,
    WordUnsaved,
)
from polyglotic_desktop.ports.learning import StoredAnkiExport, StoredLookups


@dataclass(frozen=True)
class AnkiWords:
    """What an Anki export is made from, copied from the vocabulary
    (`Vocabulary.anki_words`): the statuses, the
    saved words, the words in the deck, and those to leave out (exported
    already, if only new ones are wanted). Its own copies: made into the
    file on another thread while the vocabulary changes."""

    statuses: Mapping[EntryId, StatusRecord]
    saved: Mapping[EntryId, SavedWord]
    deck: Mapping[EntryId, DeckWord]
    leave_out: frozenset[EntryId]
    sentences: Sequence[SavedSentence] = ()
    """The saved sentences, those exported already left
    out if only new ones are wanted."""

    def export(
        self,
        describe: Describe | None = None,
        pack_language: str | None = None,
        language: str = "",
    ) -> AnkiExport:
        """The saved words and the words in the deck as a CSV file's text
        for Anki (`anki`) and a deck file's notes - a pack language's
        learning data's in that language's note type and sub-deck
        (`pack_language`: its code; None for Chinese's and English's,
        `anki.deck_note`). A word's sentence is the
        line it went into the deck with, else the one it was saved from.
        One put in the deck on another PC has none here, and its text comes
        from `describe` (this PC's dictionary); one `describe` doesn't know
        is left out. A note's `changed` is the latest time of what it's
        made from: the deck word's, the saved word's, or the status's for
        text from `describe`."""
        learning = {
            e for e, s in self.statuses.items() if s.status is WordStatus.LEARNING
        }
        notes = []
        for entry_id in sorted(learning | set(self.saved)):
            if entry_id in self.leave_out:
                continue
            saved = self.saved.get(entry_id)
            deck = self.deck.get(entry_id) if entry_id in learning else None
            status = self.statuses.get(entry_id)
            status_at = (status.at if status else None) or _NEVER
            changes = []
            if deck is not None and deck.sentence:
                sentence, translation = deck.sentence, deck.translation
                changes.append(deck.learned_at)
            elif saved is not None:
                sentence, translation = saved.source_sentence, saved.source_translation
                changes.append(saved.saved_at)
            else:
                sentence = translation = ""
            described = describe(entry_id) if describe else None
            text = (
                (saved if saved is not None and saved.headword else None)
                or (deck if deck is not None and deck.headword else None)
                or described
            )
            if text is None or not text.headword:
                continue
            genders = (
                described.genders
                if described is not None and described.genders
                else text.genders
                if isinstance(text, EntryText)
                else ()
            )
            changes.append(
                saved.saved_at if saved else deck.learned_at if deck else status_at
            )
            added = saved.saved_at if saved else None
            if deck is not None:
                added = min(deck.learned_at, added or deck.learned_at)
            note = saved.note if saved is not None else ""
            if saved is not None and note:
                changes.append(saved.note_edited_at or saved.saved_at)
            notes.append(
                AnkiNote(
                    entry_id,
                    text.headword,
                    text.traditional,
                    text.reading,
                    text.meaning,
                    sentence,
                    translation,
                    added or status_at,
                    max(changes),
                    note,
                    genders=genders,
                )
            )
        saved_words = list(self.saved.values())
        sentences = [
            sentence_note(s, saved_words_in(s, saved_words)) for s in self.sentences
        ]
        export_language = language or pack_language
        return AnkiExport(
            anki_csv(notes, sentences, export_language),
            deck_notes(notes, pack_language, export_language),
            (
                *(EntryId(n.entry_id) for n in notes),
                *(sentence_key(s.sentence_id) for s in sentences),
            ),
            deck_sentences(sentences, language or pack_language or "en"),
        )


class WordsMixin(_VocabularyState):
    """Lookup tracking, saved-word, and Anki export operations."""

    def learn(self, entry_id: EntryId, text: EntryText, context: LookupContext) -> None:
        """Merged into Save: saves the word, writes nothing to deck_words."""
        alone = context.sentence.strip() in {text.headword, text.traditional}
        ctx = LookupContext(
            "" if alone else context.sentence, "" if alone else context.translation
        )
        self.save(
            entry_id, text.headword, text.traditional, text.reading, text.meaning, ctx
        )

    def deck_word(self, entry_id: EntryId) -> DeckWord | None:
        return self._deck.get(entry_id)

    # -- lookups ----------------------------------------------------------------------

    def looked_up(
        self,
        facts: EntryFacts,
        pinned: bool,
        *,
        done: Callable[[bool], None] | None = None,
    ) -> None:
        """A lookup was shown: counted, with its time, on this PC
        (`lookups`). Pinned lookups (clicks) are
        evidence the learner doesn't know the word, from the
        `TURNS_NEW_AFTER`th: one only estimated known turns back to new
        then. One click alone isn't - it selects a word, opens its card to
        hear it, or misses - and no number of clicks
        is, for a word deep within the line (`_deep_within`): "the" for
        someone who knows 2,000 words. The learner's own choices are never
        changed: a word they said they know, looked up pinned again, is
        offered in a check instead (`to_check`). With done, allow queuing
        behind a mark and report local processing, not disk durability."""
        if done is not None:
            self._status_owner().offer(
                lambda: partial(self._record_lookup, facts, pinned, self._clock()),
                lambda ok: done(bool(ok)),
            )
        elif self._owner:
            with self._owner.writing():
                self._record_lookup(facts, pinned, self._clock())
        else:
            self._record_lookup(facts, pinned, self._clock())

    def _record_lookup(self, facts: EntryFacts, pinned: bool, at: datetime) -> bool:
        self._publish(WordLookedUp(facts.entry_id, at))
        current = self.status(facts)
        said_known = current.source is StatusSource.LEARNER and (
            current.status is WordStatus.KNOWN
        )
        before = self._lookups.get(facts.entry_id, LookupCount())
        after = before.looked_up(pinned, at, said_known)
        self._keep_lookups(facts.entry_id, after)
        if (
            pinned
            and after.pinned >= TURNS_NEW_AFTER
            and not self._deep_within(facts)
            and not current.is_learners_own
            and current.status is WordStatus.KNOWN
        ):
            if self._owner:
                self._set_statuses(
                    (facts.entry_id,), WordStatus.NEW, StatusSource.ESTIMATED, at
                )
            else:
                self.set_status(facts.entry_id, WordStatus.NEW, StatusSource.ESTIMATED)
        return True

    def _deep_within(self, facts: EntryFacts) -> bool:
        """Whether the word is placed in the first `DEEP_WITHIN` of the
        learner's line (the starting line's until they set one): clicks
        don't make it new. A line that says no number of words
        (HSK 3.0's 2021 standard) has no such part."""
        known, at = self.knowledge.known_words, place(facts)
        return known is not None and at is not None and at <= known * DEEP_WITHIN

    def _one_click(self, entry_id: EntryId, own: StatusRecord) -> bool:
        """A status "new" kept from fewer pinned lookups than
        `TURNS_NEW_AFTER`: what one click did previously (and every such
        status from before lookups were counted, which the learning file's
        version 8 counted as one each). Not read as evidence - the word is
        as the line says - and left in the file as it is."""
        return (
            own.source is StatusSource.ESTIMATED
            and own.status is WordStatus.NEW
            and self._lookups.get(entry_id, LookupCount()).pinned < TURNS_NEW_AFTER
        )

    def lookups(self, entry_id: EntryId) -> LookupCount:
        """How often the word was looked up on this PC, and when last."""
        return self._lookups.get(entry_id, LookupCount())

    def to_check(self) -> list[EntryId]:
        """Words the learner said they know and has since looked up, pinned,
        `lookups.CHECK_AFTER` times: offered in a check ("Still know
        it?"), most recently looked up first. Their status stays known
        until the learner says otherwise."""
        found = [
            (count.last, entry_id)
            for entry_id, count in self._lookups.items()
            if count.to_check
            and (own := self._statuses.get(entry_id)) is not None
            and own.source is StatusSource.LEARNER
            and own.status is WordStatus.KNOWN
        ]
        return [entry_id for _, entry_id in sorted(found, key=_latest_first)]

    def _keep_lookups(self, entry_id: EntryId, count: LookupCount) -> None:
        if self._owner:
            self._owner.changed(entry_id)
        self._lookups[entry_id] = count
        if count.last is not None:
            self._store.save_lookups(
                StoredLookups(
                    entry_id,
                    count.pinned,
                    count.hovered,
                    count.last,
                    count.pinned_since_known,
                )
            )

    # -- saved words -------------------------------------------------------------------

    @property
    def saved_word_count(self) -> int:
        return len(self._saved)

    @property
    def saved_words(self) -> list[SavedWord]:
        """Newest first."""
        return sorted(self._saved.values(), key=lambda w: w.saved_at, reverse=True)

    def saved_word(self, entry_id: EntryId) -> SavedWord | None:
        return self._saved.get(entry_id)

    @_admitted
    def save(
        self,
        entry_id: EntryId,
        headword: str,
        traditional: str,
        reading: str,
        meaning: str,
        context: LookupContext,
    ) -> None:
        """Save a word once, keeping its first source and date."""
        if entry_id in self._saved:
            return
        word = SavedWord(
            entry_id,
            headword,
            traditional,
            reading,
            meaning,
            context.sentence,
            context.translation,
            self._clock(),
        )
        self._keep_saved_word(word)
        if self.session_marks is not None:
            self.session_marks.word_saved(
                str(entry_id),
                headword,
                context.sentence,
                session_id=context.session_id,
                line_number=context.line_number,
            )
        self._matcher = SavedWordMatcher(self._saved.values())
        self._publish(WordSaved(entry_id, word.saved_at))
        self._publish(VocabularyChanged(Changed.SAVED_WORDS))

    def _keep_saved_word(self, word: SavedWord) -> None:
        self._store.save_word(_stored_word(word))
        self._saved[word.entry_id] = word

    @_admitted
    def edit_saved_word_note(self, entry_id: EntryId, note: str) -> SavedWord | None:
        """Keep the learner's note apart from the dictionary meaning."""
        old = self._saved.get(entry_id)
        if old is None:
            return None
        note = note.strip()
        if note == old.note:
            return old
        word = replace(old, note=note, note_edited_at=self._clock())
        self._keep_saved_word(word)
        self._publish(VocabularyChanged(Changed.SAVED_WORDS))
        return word

    @_admitted
    def unsave(self, entry_id: EntryId) -> None:
        if self._saved.pop(entry_id, None) is None:
            return
        self._store.delete_word(entry_id)
        if self.session_marks is not None:
            self.session_marks.remove_mark("word", str(entry_id))
        self._matcher = SavedWordMatcher(self._saved.values())
        self._publish(WordUnsaved(entry_id, self._clock()))
        self._publish(VocabularyChanged(Changed.SAVED_WORDS))

    @_admitted
    def restore_word(self, word: SavedWord) -> None:
        """Restore an unsaved word unchanged (same id, time and note) for Undo."""
        self._keep_saved_word(word)
        if self.session_marks is not None:
            self.session_marks.word_saved(
                str(word.entry_id), word.headword, word.source_sentence
            )
        self._matcher = SavedWordMatcher(self._saved.values())
        self._publish(WordSaved(word.entry_id, self._clock()))
        self._publish(VocabularyChanged(Changed.SAVED_WORDS))

    def export_anki(
        self,
        describe: Describe | None = None,
        only_new: bool = False,
        file: AnkiFormat = AnkiFormat.DECK,
    ) -> AnkiExport:
        """The saved words and the words in the deck as a CSV file's text
        for Anki (`anki`) - only those not in a `file` of that kind yet if
        `only_new` (`AnkiWords.export` says how each note is made)."""
        return self.anki_words(only_new, file).export(describe)

    def anki_words(
        self, only_new: bool = False, file: AnkiFormat = AnkiFormat.DECK
    ) -> AnkiWords:
        """What an Anki export is made from, as it is now - copied, so it
        can be made into the file on another thread while this vocabulary
        changes (the deck file took 5.4 s on the
        interface thread). Quick: no dictionary, no store. `only_new`: the
        words not yet written to that kind of `file` - and the
        sentences."""
        leave_out = (
            frozenset(
                entry_id
                for entry_id, written_at in self._exported[file].items()
                if (saved := self._saved.get(entry_id)) is None
                or saved.note_edited_at is None
                or saved.note_edited_at <= written_at
            )
            if only_new
            else frozenset()
        )
        return AnkiWords(
            dict(self._statuses),
            dict(self._saved),
            dict(self._deck),
            leave_out,
            tuple(
                s
                for s in reversed(self._sentences().sentences())
                if sentence_key(s.id) not in leave_out
            ),
        )

    @_admitted
    def mark_exported(
        self,
        entry_ids: Iterable[EntryId],
        file: AnkiFormat = AnkiFormat.DECK,
        *,
        snapshot: AnkiWords | None = None,
    ) -> None:
        """Remembers that these words were written to that kind of Anki
        `file`, so its "only words not exported yet" leaves them out next
        time - the other kind's still has them. A snapshot marks only
        the revisions actually written."""
        at = self._clock()
        sentences = (
            {sentence_key(sentence.id): sentence for sentence in snapshot.sentences}
            if snapshot is not None
            else {}
        )
        marked = []
        for entry_id in entry_ids:
            if snapshot is not None:
                sentence = sentences.get(entry_id)
                if sentence is not None:
                    if self.sentence(sentence.id) != sentence:
                        continue
                elif (
                    self._saved.get(entry_id) != snapshot.saved.get(entry_id)
                    or self._deck.get(entry_id) != snapshot.deck.get(entry_id)
                    or self._statuses.get(entry_id) != snapshot.statuses.get(entry_id)
                ):
                    continue
            self._exported[file][entry_id] = at
            marked.append(StoredAnkiExport(entry_id, at, file.value))
        if marked:
            self._store.save_anki_exports(marked)

    def is_exported(self, entry_id: EntryId) -> bool:
        """Whether the word was written to an Anki file of either kind."""
        return any(entry_id in exports for exports in self._exported.values())
