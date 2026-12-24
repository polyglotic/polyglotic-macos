"""Spoken targets through real word splits, with delayed command receipts."""

from collections.abc import Callable, Iterable, Sequence
from dataclasses import replace
from datetime import UTC, datetime

from tests.learning.fakes import Clock, MemoryLearningStore
from tests.lexicon.sample import chinese_sample, english_sample
from tests.ui_next.test_lookup_view import Learner

from polyglotic_desktop.core.learning.vocabulary import Vocabulary
from polyglotic_desktop.core.lexicon.chinese import ChineseDictionary
from polyglotic_desktop.core.lexicon.english import EnglishDictionary
from polyglotic_desktop.core.listening.captions import (
    CaptionKind,
    CaptionUpdate,
    Clause,
    Language,
)
from polyglotic_desktop.core.listening.sources import SourceId
from polyglotic_desktop.core.listening.timing import CaptionId
from polyglotic_desktop.core.shared import EntryId, WordInLine, WordStatus
from polyglotic_desktop.ports.learning import StoredStatus
from polyglotic_desktop.ui_next.views.captions import Line
from polyglotic_desktop.ui_next.views.transcript import Transcript
from polyglotic_desktop.ui_next.views.word_actions import WordActions, WordRange

APP = SourceId("video")
EN, ZH = Language("en"), Language("zh")
RUN, LEAVE = EntryId("ecdict:run"), EntryId("ecdict:leave")
OLD = datetime(2026, 1, 1, tzinfo=UTC)
KNOWN, NEW = WordStatus.KNOWN, WordStatus.NEW


def update(text: str, language: Language = EN) -> CaptionUpdate:
    return CaptionUpdate(
        CaptionId("one"),
        APP,
        CaptionKind.FINISHED,
        (Clause(text, {ZH: "电脑"}),),
        language,
        (language,),
    )


def spoken(text: str, language: Language = EN) -> Line:
    transcript = Transcript(APP, ZH)
    assert transcript.apply(update(text, language))
    return transcript.lines[0]


class RecordingVocabulary(Vocabulary):
    """Leave status and knowledge reads intact. Record only the outgoing commands."""

    def __init__(self, dictionary: EnglishDictionary | ChineseDictionary) -> None:
        store = MemoryLearningStore()
        for key in (RUN, LEAVE):
            store.save_status(StoredStatus(key, "new", "imported", OLD))
        super().__init__(store, dictionary.facts, "en-frequency", Clock())
        self.marks: list[tuple[tuple[EntryId, ...], WordStatus]] = []
        self.undos: list[object] = []
        self.receipts: list[Callable[[str], None]] = []
        self.token: object | None = None

    @property
    def undo_token(self) -> object | None:
        return self.token

    def mark_statuses(
        self, entry_ids: Iterable[EntryId], status: WordStatus, done: Callable
    ) -> bool:
        self.marks.append((tuple(entry_ids), status))
        self.receipts.append(done)
        return True

    def undo_statuses(self, token: object, done: Callable) -> bool:
        self.undos.append(token)
        self.receipts.append(done)
        return True


def test_mark_uses_one_owner_and_rechecks_its_selection() -> None:
    english = EnglishDictionary(english_sample())
    words = RecordingVocabulary(english)
    tools = Learner(words, english)
    chinese = ChineseDictionary(chinese_sample())
    chinese.prepare()
    other = RecordingVocabulary(chinese)
    other.set_status(chinese.lookup("电脑")[0].entry_id, NEW)
    tools.also["zh"] = Learner(other, chinese)
    actions = WordActions(tools, prepared=lambda _: True)
    line = spoken("running  left ran")
    whole = WordRange(line, 0, 0, 17)
    target = actions.selection((whole,))
    assert target is not None and target.count == 2
    foreign = WordRange(spoken("电脑", ZH), 0, 0, 2)
    assert actions.selection((foreign,)) is not None
    assert actions.selection((whole, foreign)) is None
    assert actions.selection((whole, WordRange(line, 1, 0, 2))) is None
    assert actions.selection((replace(whole, start=1),)) is None
    assert actions.selection((replace(whole, end=16),)) is None
    assert actions.selection((WordRange(spoken("ran xyz"), 0, 0, 7),)) is None
    assert actions.selection((WordRange(spoken("ran, left"), 0, 0, 9),)) is None
    # "she" is an unmarked estimated word and is now selectable for direct marking.
    assert actions.selection((WordRange(spoken("ran she"), 0, 0, 7),)) is not None
    revised = replace(whole, line=replace(line, revision=line.revision + 1))
    assert not actions.mark(target, (revised,), KNOWN)
    assert not actions.mark(target, (replace(whole, end=13),), KNOWN)
    assert not actions.mark(target, (whole,), WordStatus.IGNORED)
    assert words.marks == other.marks == []
    assert actions.mark(target, (whole,), KNOWN)
    assert words.marks == [((RUN, LEAVE), KNOWN)]
    assert other.marks == []


def test_only_the_last_committed_token_can_cross_viewers() -> None:
    dictionary = EnglishDictionary(english_sample())
    words = RecordingVocabulary(dictionary)
    tools = Learner(words, dictionary)
    actions = WordActions(tools, prepared=lambda _: True)
    line = spoken("running left")
    assert actions.toggle(line, 0, 3)
    assert words.marks == [((RUN,), KNOWN)]
    assert words.status_of_entry(RUN).status is NEW
    assert not actions.toggle(line, 0, 9)
    assert not actions.undo()
    token = words.token = object()
    words.receipts.pop()("committed")
    assert actions.toggle(line, 0, 9)
    assert not actions.undo()
    words.receipts.pop()("failed")
    assert actions.undo()
    assert words.undos == [token]
    assert not actions.undo()
    words.receipts.pop()("failed")
    assert actions.undo()
    words.token = None
    words.receipts.pop()("committed")
    assert not actions.undo()
    words.set_status(RUN, KNOWN)
    assert actions.toggle(line, 0, 1)
    assert words.marks[-1] == ((RUN,), NEW)
    words.token = object()
    words.receipts.pop()("committed")
    words.token = object()
    assert not actions.undo()
    assert words.undos == [token, token]


def test_an_uncertain_receipt_closes_command_admission() -> None:
    dictionary = EnglishDictionary(english_sample())
    words = RecordingVocabulary(dictionary)
    actions = WordActions(Learner(words, dictionary), prepared=lambda _: True)
    line = spoken("ran")
    assert actions.toggle(line, 0, 1)
    words.receipts.pop()("uncertain")
    assert actions.selection((WordRange(line, 0, 0, 3),)) is None
    assert not actions.toggle(line, 0, 1)
    assert not actions.undo()
    assert words.marks == [((RUN,), KNOWN)]


def test_closed_replaced_or_unprepared_owner_cannot_receive_a_delayed_mark() -> None:
    class Reloadable(EnglishDictionary):
        generation_number = 0

        @property
        def generation(self) -> int:
            return self.generation_number

    dictionary = Reloadable(english_sample())
    words = RecordingVocabulary(dictionary)
    tools = Learner(words, dictionary)
    prepared = False
    actions = WordActions(tools, prepared=lambda _: prepared)
    ranges = (WordRange(spoken("ran"), 0, 0, 3),)
    assert actions.selection(ranges) is None
    prepared = True
    target = actions.selection(ranges)
    assert target is not None
    prepared = False
    assert not actions.mark(target, ranges, NEW)
    prepared = True
    tools.dictionary = EnglishDictionary(english_sample())
    assert not actions.mark(target, ranges, NEW)
    tools.dictionary = dictionary
    replacement = RecordingVocabulary(dictionary)
    tools.vocabulary = replacement
    assert not actions.mark(target, ranges, NEW)
    tools.vocabulary = words
    dictionary.generation_number += 1
    assert not actions.mark(target, ranges, NEW)
    target = actions.selection(ranges)
    assert target is not None
    words.set_status(RUN, KNOWN)
    assert not actions.mark(target, ranges, NEW)
    assert words.marks == replacement.marks == []


def test_hit_requires_a_settled_original_and_the_same_lookup_owner() -> None:
    class OtherLookup(Learner):
        def found_in(
            self, word: str, language: str | None, fallbacks: Sequence[str] = ()
        ) -> str | None:
            return "zh"

    dictionary = EnglishDictionary(english_sample())
    words = RecordingVocabulary(dictionary)
    line = spoken("ran left")
    fallback = WordActions(OtherLookup(words, dictionary), prepared=lambda _: True)
    assert not fallback.toggle(line, 0, 1)
    actions = WordActions(Learner(words, dictionary), prepared=lambda _: True)
    assert not actions.toggle(line, 1, 1)
    assert not actions.toggle(line, 0, 3)
    assert not actions.toggle(replace(line, live=True), 0, 1)
    assert not actions.toggle(replace(line, provisional=True), 0, 1)
    assert not actions.toggle(replace(line, model=None), 0, 1)
    assert not actions.toggle(replace(line, source=SourceId("other")), 0, 1)
    assert not actions.toggle(spoken("ran", Language("fr")), 0, 1)
    assert words.marks == []


def test_overlaps_and_conflicting_entry_ids_reject_the_whole_range() -> None:
    class Ambiguous(Learner):
        overlap = True

        def words_in(
            self,
            line: str,
            language: str | None = None,
            said: Iterable[tuple[int, int, str]] = (),
        ) -> list[WordInLine]:
            first, last = super().words_in(line, language, said)
            if self.overlap:
                return [first, first, last]
            return [first, replace(last, entry=first.entry)]

    dictionary = EnglishDictionary(english_sample())
    words = RecordingVocabulary(dictionary)
    tools = Ambiguous(words, dictionary)
    actions = WordActions(tools, prepared=lambda _: True)
    line = spoken("ran left")
    ranges = (WordRange(line, 0, 0, 8),)
    assert actions.selection(ranges) is None
    assert not actions.toggle(line, 0, 1)
    tools.overlap = False
    assert actions.selection(ranges) is None
    assert not actions.toggle(line, 0, 4)
    assert words.marks == []


def test_toggle_leaves_ignored_entries_alone() -> None:
    dictionary = EnglishDictionary(english_sample())
    words = RecordingVocabulary(dictionary)
    words.set_status(RUN, WordStatus.IGNORED)
    actions = WordActions(Learner(words, dictionary), prepared=lambda _: True)
    line = spoken("ran")
    assert not actions.toggle(line, 0, 1)
    assert words.marks == []
    assert words.status_of_entry(RUN).status is WordStatus.IGNORED


def test_unmarked_estimated_words_select_mark_toggle_and_undo() -> None:
    dictionary = EnglishDictionary(english_sample())

    class UnseededVocabulary(RecordingVocabulary):
        def __init__(self) -> None:
            Vocabulary.__init__(
                self, MemoryLearningStore(), dictionary.facts, "en-frequency", Clock()
            )
            self.marks = []
            self.undos = []
            self.receipts = []
            self.token = None

    words = UnseededVocabulary()
    assert words.status_of_entry(RUN).at is None
    actions = WordActions(Learner(words, dictionary), prepared=lambda _: True)
    line = spoken("ran left")
    whole = WordRange(line, 0, 0, 8)
    target = actions.selection((whole,))
    assert target is not None and target.count == 2
    assert all(v.at is None for v in target.versions)
    assert actions.mark(target, (whole,), KNOWN)
    assert words.marks == [((RUN, LEAVE), KNOWN)]
    token = words.token = object()
    words.receipts.pop()("committed")
    assert actions.undo()
    assert words.undos == [token]
    words.receipts.pop()("committed")
    # "ran" (place 202) is estimated KNOWN by the default starting line.
    assert actions.toggle(line, 0, 1)
    assert words.marks[-1] == ((RUN,), NEW)


def test_translation_row_in_learned_language_selects_marks_toggles_and_undoes() -> None:
    english = EnglishDictionary(english_sample())
    chinese = ChineseDictionary(chinese_sample())
    chinese.prepare()
    en_words = RecordingVocabulary(english)
    zh_words = RecordingVocabulary(chinese)
    zh_entry = chinese.lookup("电脑")[0].entry_id
    zh_words.set_status(zh_entry, NEW)
    tools = Learner(en_words, english)
    tools.also["zh"] = Learner(zh_words, chinese)
    actions = WordActions(tools, prepared=lambda _: True)

    transcript = Transcript(APP, ZH)
    assert transcript.apply(update("ran left", EN))
    line = transcript.lines[0]
    trans_row = WordRange(line, 1, 0, 2)
    target = actions.selection((trans_row,))
    assert target is not None and target.count == 1
    assert actions.selection((WordRange(line, 0, 0, 3), trans_row)) is None
    assert actions.mark(target, (trans_row,), KNOWN)
    assert zh_words.marks == [((zh_entry,), KNOWN)]
    token = zh_words.token = object()
    zh_words.receipts.pop()("committed")
    assert actions.undo()
    assert zh_words.undos == [token]
    zh_words.receipts.pop()("committed")

    assert actions.toggle(line, 1, 0)
    assert zh_words.marks[-1] == ((zh_entry,), KNOWN)
    zh_words.receipts.pop()("committed")

    # Non-learned translation language is cleanly rejected.
    en_only = WordActions(Learner(en_words, english), prepared=lambda _: True)
    assert en_only.selection((trans_row,)) is None
    assert not en_only.toggle(line, 1, 0)
