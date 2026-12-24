"""Saved-sentence operations mixed into Vocabulary."""

import uuid
from collections.abc import Mapping, Sequence
from dataclasses import replace
from datetime import UTC, timedelta

from polyglotic_desktop.core.learning.sentences import (
    Found,
    SavedSentence,
    SentenceId,
    SentencePart,
    SentenceSearch,
)
from polyglotic_desktop.core.learning.vocabulary_types import (
    Changed,
    VocabularyChanged,
    _admitted,
    _sentence,
    _stored_sentence,
    _VocabularyState,
    sentence_key,
)
from polyglotic_desktop.core.shared import EntryId
from polyglotic_desktop.ports.clips import CaptionRefs
from polyglotic_desktop.ports.history import SessionMark


class SentenceMixin(_VocabularyState):
    """Saved-sentence operations mixed into Vocabulary."""

    def saved_sentence_lines(self, session_id: str) -> Sequence[int]:
        """Archived line numbers saved from one kept session."""
        return self._store.saved_sentence_lines(session_id)

    def sentences_saved_in(self, session_id: str) -> list[SavedSentence]:
        """Saved sentences whose durable line belongs to one session."""
        return [s for s in self.sentences if s.session_id == session_id]

    def sentence_saved_at(
        self, session_id: str, line_number: int
    ) -> SavedSentence | None:
        """A saved History occurrence, without loading every saved sentence."""
        stored = self._store.saved_sentence_at(session_id, line_number)
        return _sentence(stored) if stored is not None else None

    def _sentences(self) -> SentenceSearch:
        """The saved sentences, read from the store the first time they're
        wanted - never at the start (`LearningStore.saved_sentences`)."""
        if self._saved_sentences is None:
            self._saved_sentences = SentenceSearch(
                _sentence(s) for s in self._store.saved_sentences()
            )
        return self._saved_sentences

    @property
    def sentences(self) -> list[SavedSentence]:
        """Newest first."""
        return self._sentences().sentences()

    @property
    def saved_sentence_count(self) -> int:
        return len(self._sentences())

    def has_saved_sentence_links(self) -> bool:
        return self._sentences().has_line_refs()

    def has_spoken_languages(self) -> bool:
        return self._sentences().has_spoken_languages()

    def sentence(self, sentence_id: SentenceId) -> SavedSentence | None:
        return self._sentences().get(sentence_id)

    @_admitted
    def save_sentence(
        self,
        parts: Sequence[SentencePart],
        original: str,
        translation: str,
        translation_language: str = "",
        session_id: str | None = None,
        line_number: int | None = None,
        spoken_language: str = "",
        *,
        start_line_id: str | None = None,
        start_word_index: int | None = None,
        end_line_id: str | None = None,
        end_word_index: int | None = None,
        clip_start_ms: int | None = None,
        clip_end_ms: int | None = None,
        edited_text: str | None = None,
        captions: CaptionRefs = (),
    ) -> SavedSentence:
        """Saves what the learner selected - `parts`, each a clause, and the
        text of each side joined. Kept on this PC only:
        nothing is published to the server."""
        if not original.strip() and not translation.strip():
            raise ValueError("an empty sentence")
        saved_at = self._clock()
        newest = self._sentences().newest_saved_at()
        if newest is not None and saved_at <= newest:
            saved_at = newest + timedelta(microseconds=1)
        sentence = SavedSentence(
            uuid.uuid4().hex,
            original,
            translation,
            tuple(parts),
            saved_at,
            translation_language,
            session_id,
            line_number,
            spoken_language=spoken_language.strip(),
            start_line_id=start_line_id,
            start_word_index=start_word_index,
            end_line_id=end_line_id,
            end_word_index=end_word_index,
            clip_start_ms=clip_start_ms,
            clip_end_ms=clip_end_ms,
            edited_text=edited_text,
        )
        self._keep_sentence(sentence)
        self._mark_sentence(sentence)
        if self.sentence_clips is not None and (
            captions or (session_id is not None and line_number is not None)
        ):
            self.sentence_clips.save_sentence(sentence.id, captions)
        return sentence

    @_admitted
    def adjust_sentence(
        self,
        sentence_id: SentenceId,
        parts: Sequence[SentencePart],
        original: str,
        translation: str,
        *,
        translation_language: str | None = None,
        session_id: str | None = None,
        line_number: int | None = None,
        spoken_language: str | None = None,
        start_line_id: str | None = None,
        start_word_index: int | None = None,
        end_line_id: str | None = None,
        end_word_index: int | None = None,
        clip_start_ms: int | None = None,
        clip_end_ms: int | None = None,
        edited_text: str | None = None,
        captions: CaptionRefs = (),
    ) -> SavedSentence:
        """Update an existing saved sentence in place from the Save Strip."""
        old = self._sentences().get(sentence_id)
        if old is None:
            raise ValueError(f"no sentence {sentence_id!r}")
        if not original.strip() and not translation.strip():
            raise ValueError("an empty sentence")
        updated = replace(
            old,
            original=original,
            translation=translation,
            parts=tuple(parts),
            translation_language=(
                old.translation_language
                if translation_language is None
                else translation_language
            ),
            session_id=old.session_id if session_id is None else session_id,
            line_number=old.line_number if line_number is None else line_number,
            spoken_language=(
                old.spoken_language
                if spoken_language is None
                else spoken_language.strip()
            ),
            start_line_id=start_line_id,
            start_word_index=start_word_index,
            end_line_id=end_line_id,
            end_word_index=end_word_index,
            clip_start_ms=(
                old.clip_start_ms
                if clip_start_ms is None and clip_end_ms is None
                else clip_start_ms
            ),
            clip_end_ms=(
                old.clip_end_ms
                if clip_start_ms is None and clip_end_ms is None
                else clip_end_ms
            ),
            edited_text=edited_text,
        )
        kept = self._keep_sentence(updated)
        if self.session_marks is not None:
            self.session_marks.remove_mark("sentence", sentence_id)
            self._mark_sentence(kept)
        clip_changed = (
            kept.clip_start_ms != old.clip_start_ms
            or kept.clip_end_ms != old.clip_end_ms
            or kept.line_number != old.line_number
            or bool(captions)
        )
        if (
            self.sentence_clips is not None
            and clip_changed
            and (
                captions
                or (kept.session_id is not None and kept.line_number is not None)
            )
        ):
            replace_clip = getattr(
                self.sentence_clips,
                "replace_sentence",
                self.sentence_clips.save_sentence,
            )
            replace_clip(kept.id, captions)
        return kept

    @_admitted
    def set_sentence_spoken_languages(self, languages: Mapping[SentenceId, str]) -> int:
        """One-time backfill of `spoken_language` on older sentences.

        Never overwrites an existing code and never bumps Anki revision state."""
        sentences = self._sentences()
        updated = 0
        for sentence_id, raw in languages.items():
            code = raw.strip()
            if not code:
                continue
            old = sentences.get(sentence_id)
            if old is None or old.spoken_language:
                continue
            filled = replace(old, spoken_language=code)
            self._store.save_sentence(_stored_sentence(filled))
            sentences.add(filled)
            updated += 1
        return updated

    @_admitted
    def edit_sentence(
        self, sentence_id: SentenceId, original: str, translation: str
    ) -> SavedSentence:
        """Correct both displayed sides without changing the line as heard."""
        old = self._sentences().get(sentence_id)
        if old is None:
            raise ValueError(f"no sentence {sentence_id!r}")
        original, translation = original.strip(), translation.strip()
        if not original and not translation:
            raise ValueError("an empty sentence")
        if (original, translation) == (old.original, old.translation):
            return old
        edited_text = original if original != old.heard_original else None
        return self._keep_sentence(
            replace(
                old,
                original=original,
                translation=translation,
                edited_text=edited_text,
            )
        )

    @_admitted
    def restore_sentence(self, sentence: SavedSentence) -> None:
        """Restore an unsaved sentence unchanged for Undo."""
        if self.sentence_clips is not None:
            self.sentence_clips.restore_sentence_clip(sentence.id)
        self._keep_sentence(sentence)
        self._mark_sentence(sentence)

    def _mark_sentence(self, sentence: SavedSentence) -> None:
        if (
            self.session_marks is not None
            and sentence.session_id is not None
            and sentence.line_number is not None
        ):
            self.session_marks.add_mark(
                SessionMark(
                    sentence.session_id,
                    sentence.line_number,
                    "sentence",
                    sentence.id,
                    0,
                    len(sentence.original),
                )
            )

    @_admitted
    def restore_as_heard(self, sentence_id: SentenceId) -> SavedSentence:
        """Restore the displayed text from its immutable saved parts.

        Not `restore_sentence`, which is actions-1's one-step Undo of an
        unsave: the two once shared a name, and the later definition
        silently replaced the Undo."""
        old = self._sentences().get(sentence_id)
        if old is None:
            raise ValueError(f"no sentence {sentence_id!r}")
        restored = replace(
            old,
            original=old.heard_original,
            translation=old.heard_translation,
            edited_text=None,
        )
        return self._keep_sentence(restored)

    def _keep_sentence(self, sentence: SavedSentence) -> SavedSentence:
        sentences = self._sentences()
        old = sentences.get(sentence.id)
        clear_export = None
        if old is not None and (old.original, old.translation) != (
            sentence.original,
            sentence.translation,
        ):
            previous = (old.export_revised_at or old.saved_at).astimezone(UTC)
            # Anki compares whole seconds, even with rapid edits or an adjusted clock.
            next_second = previous.replace(microsecond=0) + timedelta(seconds=1)
            sentence = replace(
                sentence,
                export_revised_at=max(self._clock().astimezone(UTC), next_second),
            )
            key = sentence_key(sentence.id)
            if self.is_exported(key):
                clear_export = key
        self._store.save_sentence(_stored_sentence(sentence), clear_export)
        sentences.add(sentence)
        if clear_export is not None:
            for exports in self._exported.values():
                exports.pop(clear_export, None)
        self._publish(VocabularyChanged(Changed.SENTENCES))
        return sentence

    @_admitted
    def unsave_sentence(
        self, sentence_id: SentenceId, *, keep_clip: bool = False
    ) -> None:
        sentences = self._sentences()
        if sentences.get(sentence_id) is None:
            return
        sentences.remove(sentence_id)
        self._store.delete_sentence(sentence_id)
        if self.session_marks is not None:
            self.session_marks.remove_mark("sentence", sentence_id)
        if self.sentence_clips is not None:
            if keep_clip:
                self.sentence_clips.mark_sentence_removed(sentence_id)
            else:
                self.sentence_clips.delete_sentence(sentence_id)
        self._publish(VocabularyChanged(Changed.SENTENCES))

    @_admitted
    def delete_sentence_clip(self, sentence_id: SentenceId) -> None:
        """Delete a removed sentence's recording once Undo can no longer reach it."""
        if self._sentences().get(sentence_id) is not None:
            return
        if self.sentence_clips is not None:
            self.sentence_clips.delete_sentence(sentence_id)

    def find_sentences(
        self,
        query: str = "",
        word: EntryId | None = None,
    ) -> list[Found]:
        """The saved sentences `query` finds, best first - with at least half
        of its words (each Chinese character a word) in what was said or
        its translation (`SentenceSearch.search`); optionally only those with the saved `word` in them, if given."""
        saved = self._saved.get(word) if word is not None else None
        if word is not None and saved is None:
            return []
        return self._sentences().search(query, saved)
