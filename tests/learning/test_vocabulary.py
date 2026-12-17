"""The learner's vocabulary end to end, through a store in memory: the
level picker sets the curve; a sample caption shows the right unfamiliar
words; a lookup, a save and a click change them; exposures and "words you
keep hearing" count correctly; learning events carry entry IDs and times
only."""

import csv
import io
import json
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

from tests.learning.fakes import Clock, MemoryLearningStore, facts, words_of

from polyglotic_desktop.adapters.sqlite_learning import SqliteLearningStore
from polyglotic_desktop.connection.learning import learning_event
from polyglotic_desktop.connection.protocol import dump
from polyglotic_desktop.core.learning.levels import KnownLine
from polyglotic_desktop.core.learning.lookups import LookupContext
from polyglotic_desktop.core.learning.statuses import StatusSource
from polyglotic_desktop.core.learning.vocabulary import (
    QUIET_SET,
    Changed,
    EntryText,
    LineSource,
    Vocabulary,
    VocabularyChanged,
)
from polyglotic_desktop.core.shared import (
    EntryFacts,
    EntryId,
    LearningEvent,
    Level,
    WordLookedUp,
    WordSaved,
    WordStatus,
    WordStatusChanged,
)
from polyglotic_desktop.ports.learning import (
    StoredCurriculumWord,
    StoredLevel,
    StoredSetWord,
)

# A made-up dictionary: word -> facts on an HSK-like scale.
ENTRIES = {
    "我": facts("我", level=1, rank=5),
    "今天": facts("今天", level=1, rank=60),
    "去": facts("去", level=1, rank=40),
    "超市": facts("超市", level=2, rank=3000),
    "买": facts("买", level=1, rank=300),
    "水果": facts("水果", level=2, rank=2500),
    "和": facts("和", level=1, rank=10),
    "酸奶": facts("酸奶", level=3, rank=9000),
    "还有": facts("还有", level=2, rank=150),
    "榴莲": facts("榴莲", level=None, rank=30000),
    "张伟": facts("张伟", level=None, rank=None, is_name=True),
    "折扣": facts("折扣", level=4, rank=7000),
}
BY_ID = {f.entry_id: f for f in ENTRIES.values()}


def lookup(entry_id: EntryId, scheme: str) -> EntryFacts | None:
    return BY_ID.get(entry_id)


def eid(word: str) -> EntryId:
    return ENTRIES[word].entry_id


class Setup:
    def __init__(self, store: MemoryLearningStore | None = None) -> None:
        self.store = store or MemoryLearningStore()
        self.clock = Clock()
        self.vocab = Vocabulary(self.store, lookup, "hsk-2025", self.clock)
        self.events: list[LearningEvent | VocabularyChanged] = []
        self.vocab.subscribe(self.events.append)

    def sent(self) -> list[LearningEvent]:
        """The events for the server, since last asked."""
        found = [e for e in self.events if not isinstance(e, VocabularyChanged)]
        self.events.clear()
        return found


LINE = "我 今天 去 超市 买 水果 和 酸奶 还有 榴莲 张伟"


def test_first_run_starts_with_no_level_and_the_default_categories() -> None:
    s = Setup()
    assert s.vocab.line is None and s.vocab.scheme == "hsk-2025"
    assert not s.vocab.saved_words and not s.store.load().saved_words


def test_sync_payload_has_no_note() -> None:
    """A private saved-word note never crosses the learning sync boundary."""
    s = Setup()
    word = ENTRIES["榴莲"]
    s.vocab.save(
        word.entry_id,
        "榴莲",
        "榴蓮",
        "liú lián",
        "durian",
        LookupContext("榴莲好吃", "Durian is tasty"),
    )
    s.clock.advance(minutes=1)
    s.vocab.edit_saved_word_note(word.entry_id, "Strong smell, soft fruit")

    payload = [
        dump(learning_event(event, f"event-{number}"))
        for number, event in enumerate(s.vocab.learning_state())
    ]
    encoded = json.dumps(payload, sort_keys=True)
    assert "Strong smell, soft fruit" not in encoded
    assert "note" not in encoded
    assert "note_edited_at" not in encoded


def test_the_level_picker_sets_the_curve_and_it_is_kept() -> None:
    s = Setup()
    s.vocab.set_level(Level("hsk-2025", 2))
    assert s.vocab.line == KnownLine("hsk-2025", 2)
    assert VocabularyChanged(Changed.LEVEL) in s.events
    again = Vocabulary(s.store, lookup, "hsk-2025")
    assert again.line == KnownLine("hsk-2025", 2)


def test_until_a_level_is_set_words_are_estimated_at_a_middle_one() -> None:
    """The first run doesn't ask the level: a learner
    who hasn't set one is estimated at HSK 3, so a caption doesn't mark
    every word as new - and still has no level of their own."""
    s = Setup()
    assert s.vocab.line is None
    status = s.vocab.status_of_entry
    assert status(eid("超市")).status is WordStatus.KNOWN  # HSK 2
    assert status(eid("酸奶")).status is WordStatus.KNOWN  # HSK 3
    assert status(eid("折扣")).status is WordStatus.NEW  # HSK 4
    s.vocab.set_level(Level("hsk-2025", 0))  # "Just starting", set
    assert status(eid("超市")).status is WordStatus.NEW


def test_a_sample_caption_shows_the_right_unfamiliar_words() -> None:
    s = Setup()
    status = s.vocab.status_of_entry
    s.vocab.set_level(Level("hsk-2025", 1))
    assert status(eid("超市")).status is WordStatus.NEW
    assert status(eid("还有")).status is WordStatus.NEW
    s.vocab.set_level(Level("hsk-2025", 2))
    assert status(eid("超市")).status is WordStatus.KNOWN
    assert status(eid("酸奶")).status is WordStatus.NEW
    s.vocab.set_level(Level("hsk-2025", 6))
    assert status(eid("酸奶")).status is WordStatus.KNOWN


def test_a_lookup_save_and_click_change_the_highlights() -> None:
    s = Setup()
    s.vocab.set_level(Level("hsk-2025", 2))
    s.sent()
    super_market = ENTRIES["超市"]
    # pinned lookups of a word only estimated known turn it back to new:
    # Only the second click changes the status.
    s.vocab.looked_up(super_market, pinned=True)
    assert s.vocab.status(super_market).status is WordStatus.KNOWN
    s.vocab.looked_up(super_market, pinned=True)
    status = s.vocab.status(super_market)
    assert (status.status, status.source) == (WordStatus.NEW, StatusSource.ESTIMATED)
    looked = WordLookedUp(eid("超市"), s.clock.now)
    assert s.sent() == [looked, looked]  # estimate not sent

    # saved: marked as saved wherever it is heard
    s.clock.advance(seconds=5)
    s.vocab.save(
        eid("超市"), "超市", "超市", "chāo shì", "supermarket", LookupContext("我今天去超市", "I went to the supermarket today"),
    )  # fmt: skip
    assert s.sent() == [WordSaved(eid("超市"), s.clock.now)]
    spans = s.vocab.saved_spans(LINE, words_of(LINE, ENTRIES))
    assert [(LINE[x.start : x.end], x.entry_id) for x in spans] == [
        ("超市", eid("超市"))
    ]

    # one click marks it known: no longer unfamiliar, and the server hears
    s.clock.advance(seconds=5)
    s.vocab.set_status(eid("超市"), WordStatus.KNOWN)
    assert s.sent() == [WordStatusChanged(eid("超市"), WordStatus.KNOWN, s.clock.now)]

    # Legacy LEARNING reads/writes as Unknown (NEW)
    s.vocab.set_status(eid("酸奶"), WordStatus.LEARNING)
    words = words_of(LINE, ENTRIES)
    answers = s.vocab.knowledge.each([word.entry for word in words])
    assert [
        LINE[word.start : word.end]
        for word, answer in zip(words, answers, strict=True)
        if word.entry.entry_id == eid("酸奶") and answer.status is WordStatus.NEW
    ] == ["酸奶"]


def test_word_introductions_off_points_out_no_new_word_but_keeps_the_learners_own() -> (
    None
):
    """The active Saved mark is independent of old caption preferences."""
    s = Setup()
    s.vocab.set_level(Level("hsk-2025", 1))
    s.vocab.save(
        eid("超市"), "超市", "超市", "chāo shì", "supermarket", LookupContext("我今天去超市", "I went to the supermarket today"),
    )  # fmt: skip
    s.vocab.set_status(eid("酸奶"), WordStatus.KNOWN)
    words = words_of(LINE, ENTRIES)
    saved = s.vocab.saved_spans(LINE, words)
    answers = s.vocab.knowledge.each([word.entry for word in words])
    assert [LINE[span.start : span.end] for span in saved] == ["超市"]
    assert [
        LINE[word.start : word.end]
        for word, answer in zip(words, answers, strict=True)
        if word.entry.entry_id == eid("酸奶") and answer.status is WordStatus.KNOWN
    ] == ["酸奶"]


def test_the_learners_own_choices_never_change_by_themselves() -> None:
    s = Setup()
    s.vocab.set_level(Level("hsk-2025", 1))
    s.vocab.set_status(eid("我"), WordStatus.KNOWN)
    s.vocab.looked_up(ENTRIES["我"], pinned=True)
    assert s.vocab.status(ENTRIES["我"]).status is WordStatus.KNOWN
    s.vocab.set_level(Level("hsk-2025", 0))
    assert s.vocab.status(ENTRIES["我"]).status is WordStatus.KNOWN
    # a hover isn't evidence enough
    s.vocab.looked_up(ENTRIES["今天"], pinned=False)
    assert s.vocab.status(ENTRIES["今天"]).status is WordStatus.NEW  # level 0 now
    s.vocab.set_level(Level("hsk-2025", 1))
    assert s.vocab.status(ENTRIES["今天"]).status is WordStatus.KNOWN


def test_exposures_and_words_you_keep_hearing_count_correctly() -> None:
    s = Setup()
    s.vocab.set_level(Level("hsk-2025", 1))
    s.vocab.caption_finished(
        "c1", words_of("超市 超市 酸奶 张伟", ENTRIES), by_you=False
    )
    s.vocab.caption_finished("c2", words_of("超市 水果", ENTRIES), by_you=False)
    s.vocab.caption_finished("c3", words_of("超市 我", ENTRIES), by_you=False)
    s.vocab.caption_finished("c4", words_of("水果 酸奶 折扣", ENTRIES), by_you=True)
    # a join finishes c3 again: 我 stays counted once, 酸奶 is added
    s.vocab.caption_finished("c3", words_of("超市 我 酸奶", ENTRIES), by_you=False)

    assert s.vocab.exposures(eid("超市")).heard == 3
    assert s.vocab.exposures(eid("酸奶")).heard == 2
    assert s.vocab.exposures(eid("水果")).heard == 1
    assert s.vocab.exposures(eid("水果")).heard_by_you == 1
    assert s.vocab.exposures(eid("张伟")).heard == 0  # names aren't counted
    # unfamiliar words, most heard first; known words and the mic don't count
    assert [e for e, _ in s.vocab.keep_hearing()] == [eid("超市"), eid("酸奶")]

    s.vocab.set_status(eid("超市"), WordStatus.KNOWN)
    assert [e for e, _ in s.vocab.keep_hearing()] == [eid("酸奶")]
    s.vocab.caption_finished("c5", words_of("超市", ENTRIES), by_you=False)
    assert s.vocab.exposures(eid("超市")).heard_in_deck == 0
    assert s.vocab.exposures(eid("超市")).heard == 4

    s.vocab.caption_withdrawn("c5")  # e.g. mic bleed
    assert s.vocab.exposures(eid("超市")).heard == 3
    # kept: the store has the counts, and daily counts without the mic
    again = Vocabulary(s.store, lookup, "hsk-2025")
    assert again.exposures(eid("超市")).heard == 3
    daily = s.store.daily_exposures(date(2026, 11, 4))
    assert daily[eid("超市")] == 3 and eid("折扣") not in daily
    # exposures are never published for the server; the deck change is
    assert [type(e) for e in s.sent()] == [WordStatusChanged]


def test_the_vocabulary_list_shows_every_word_met_with_its_status() -> None:
    s = Setup()
    s.vocab.set_level(Level("hsk-2025", 1))
    s.vocab.caption_finished("c1", words_of("我 超市 超市", ENTRIES), by_you=False)
    s.vocab.caption_finished("c2", words_of("超市", ENTRIES), by_you=False)
    s.vocab.set_status(eid("折扣"), WordStatus.IGNORED)
    rows = s.vocab.vocabulary_list()
    assert [(r.entry_id, r.status.status) for r in rows] == [
        (eid("超市"), WordStatus.NEW),
        (eid("我"), WordStatus.KNOWN),
        (eid("折扣"), WordStatus.IGNORED),
    ]
    assert [r.entry_id for r in s.vocab.vocabulary_list(WordStatus.KNOWN)] == [
        eid("我")
    ]
    # corrected by hand
    s.vocab.set_status(eid("我"), WordStatus.NEW)
    assert eid("我") in [r.entry_id for r in s.vocab.vocabulary_list(WordStatus.NEW)]


def test_categories_are_added_renamed_and_deleted_with_their_words() -> None:
    s = Setup()
    s.vocab.save(eid("我"), "我", "", "wǒ", "I", LookupContext(""))
    s.vocab.save(eid("去"), "去", "", "qù", "go", LookupContext(""))
    assert {w.entry_id for w in s.vocab.saved_words} == {
        eid("我"),
        eid("去"),
    }
    first = next(w for w in s.vocab.saved_words if w.entry_id == eid("我"))
    s.vocab.unsave(first.entry_id)
    assert [w.entry_id for w in s.vocab.saved_words] == [eid("去")]
    s.vocab.restore_word(first)
    assert {w.entry_id for w in s.vocab.saved_words} == {
        eid("我"),
        eid("去"),
    }


def test_saved_words_export_as_a_csv_anki_imports() -> None:
    s = Setup()
    s.vocab.save(
        eid("榴莲"), "榴莲", "榴槤", "liú lián", "durian", LookupContext("他说：“榴莲, 很臭”", 'He said: "durian, smelly"'),
    )  # fmt: skip
    s.clock.advance(minutes=1)
    s.vocab.save(eid("酸奶"), "酸奶", "酸奶", "suān nǎi", "yogurt", LookupContext(""))
    file = s.vocab.export_anki()
    assert file.entry_ids == (eid("榴莲"), eid("酸奶"))
    lines = file.text.splitlines()
    assert lines[:2] == ["#separator:Comma", "#html:true"]
    assert "#guid column:8" in lines and "#tags column:3" in lines
    rows = list(csv.reader(io.StringIO("\n".join(ln for ln in lines if ln[0] != "#"))))
    assert [r[-1] for r in rows] == [
        f"polyglotic:{eid('榴莲')}",
        f"polyglotic:{eid('酸奶')}",
    ]
    assert rows[0][0:3:2] == ["榴莲 (榴槤)", "polyglotic"]
    assert rows[0][3:7] == [
        "liú lián", "durian", "他说：“<b>榴莲</b>, 很臭”",
        'He said: "durian, smelly"',
    ]  # fmt: skip
    assert rows[1][0:3:2] == ["酸奶", "polyglotic"]
    assert rows[1][5:7] == ["", ""]  # saved with no sentence


def test_the_whole_learning_state_is_what_was_published_last_per_word() -> None:
    """After the server's store is restored, the app sends this again: each status the
    learner set and each saved
    word, at its time - what was published for them, the latest of each -
    and none of the statuses Learning only estimated."""
    s = Setup()
    ctx = LookupContext("我今天去超市", "I went to the supermarket today")
    s.vocab.set_status(eid("超市"), WordStatus.LEARNING)
    s.clock.advance(seconds=5)
    s.vocab.set_status(eid("超市"), WordStatus.KNOWN)
    s.vocab.save(eid("榴莲"), "榴莲", "榴槤", "liú lián", "durian", ctx)
    s.vocab.save(eid("酸奶"), "酸奶", "酸奶", "suān nǎi", "yoghurt", ctx)
    s.vocab.unsave(eid("酸奶"))
    s.vocab.set_status(eid("水果"), WordStatus.KNOWN, StatusSource.ESTIMATED)
    published = s.sent()
    latest = {(type(e), e.entry_id): e for e in published}
    expected = [
        e for e in latest.values() if isinstance(e, (WordStatusChanged, WordSaved))
    ]
    expected = [e for e in expected if e.entry_id != eid("酸奶")]  # unsaved since
    assert sorted(s.vocab.learning_state(), key=repr) == sorted(expected, key=repr)
    assert len(expected) == 2


def test_how_many_words_the_learner_knows_is_a_line_in_words() -> None:
    """ "I know about the 1,000 most common words" is
    kept as the scale `words` and the number, read back the same, and the
    words' levels are still read in the language's own scheme."""
    s = Setup()
    s.vocab.set_known_words(1000)
    assert s.vocab.line == KnownLine.words(1000)
    assert VocabularyChanged(Changed.LEVEL) in s.events
    assert s.store.level == StoredLevel("words", 1000.0)
    assert s.vocab.scheme == "hsk-2025"  # not "words": Words' bands are HSK's
    again = Vocabulary(s.store, lookup, "hsk-2025")
    assert again.line == KnownLine.words(1000) and again.scheme == "hsk-2025"
    status = again.status_of_entry
    assert status(eid("买")).status is WordStatus.KNOWN  # rank 300
    assert status(eid("水果")).status is WordStatus.NEW  # rank 2,500: rarer
    # a level picked again (an older version's picker) is a line by level again
    again.set_level(Level("hsk-2021", 2))
    assert again.line == KnownLine("hsk-2021", 2) and again.scheme == "hsk-2021"


def test_moving_the_line_changes_the_window_and_caption_statuses() -> None:
    s = Setup()
    s.vocab.set_known_words(1000)
    assert s.vocab.estimating.window().last == 2000
    assert not s.vocab.estimating.window().reaches(ENTRIES["水果"])
    s.vocab.set_known_words(2000)
    assert s.vocab.estimating.window().last == 3000
    assert s.vocab.estimating.window().reaches(ENTRIES["超市"])
    line = "我 超市 水果 酸奶 榴莲 折扣 张伟"
    words = words_of(line, ENTRIES)

    def statuses() -> list[WordStatus]:
        return [
            answer.status for answer in s.vocab.knowledge.each([w.entry for w in words])
        ]

    assert statuses()[:3] == [WordStatus.KNOWN, WordStatus.NEW, WordStatus.NEW]
    s.vocab.set_status(eid("我"), WordStatus.NEW)
    s.vocab.set_status(eid("水果"), WordStatus.KNOWN)
    assert statuses()[:3] == [WordStatus.NEW, WordStatus.NEW, WordStatus.KNOWN]


def test_a_word_needs_no_link_when_known_by_hand_or_by_the_line() -> None:
    """Word links "past what I know": the learner's own
    word wins; a name is linked; where links start can be moved."""
    s = Setup()
    s.vocab.set_known_words(1000)
    no_link = s.vocab.needs_no_link
    assert no_link(ENTRIES["买"])  # rank 300: known by the line
    assert not no_link(ENTRIES["水果"])  # rank 2,500
    assert not no_link(ENTRIES["榴莲"]) and not no_link(ENTRIES["张伟"])  # rare; a name
    assert no_link(ENTRIES["水果"], 3000) and not no_link(ENTRIES["买"], 200)
    s.vocab.set_status(eid("买"), WordStatus.LEARNING)  # in the deck: linked
    s.vocab.set_status(eid("水果"), WordStatus.KNOWN)
    s.vocab.set_status(eid("张伟"), WordStatus.IGNORED)
    assert not no_link(ENTRIES["买"]) and not no_link(ENTRIES["买"], 5000)
    assert no_link(ENTRIES["水果"]) and no_link(ENTRIES["张伟"])
    # a saved level from an older version
    old = Setup()
    old.vocab.set_level(Level("hsk-2025", 1))
    assert old.vocab.needs_no_link(ENTRIES["我"])  # HSK 1
    assert not old.vocab.needs_no_link(ENTRIES["超市"])  # HSK 2


# Measured on real captions: the
# words below were linked "past what you know" for learners who know them.
COMMON_NAME = facts("美国", level=None, rank=149, is_name=True)
"""美国 (the United States): CC-CEDICT marks it a name; the 149th word."""
OUT_OF_SYLLABUS = facts("与", level=4, rank=27, level_words=2000)
"""与 (and): HSK 4 on the 2025 syllabus, but the 27th commonest word."""
NOT_IN_SYLLABUS = facts("一个", level=None, rank=34)
"""一个 (a, one): no HSK level of its own; the 34th commonest word."""


def hsk_words(scheme: str, level: int) -> int | None:
    """Lexicon's `HSK_2025.words_at`, as `main` hands it in."""
    return (0, 300, 500, 1000, 2000, 3600, 5400, 11000)[level]


def test_a_common_name_needs_no_link_and_an_unplaced_one_is_linked() -> None:
    s = Setup()
    s.vocab.set_known_words(1000)
    assert s.vocab.needs_no_link(COMMON_NAME)  # was linked for every learner
    assert not s.vocab.needs_no_link(ENTRIES["张伟"])  # no place: linked
    assert not Setup().vocab.needs_no_link(
        facts("北马里亚纳", level=None, rank=None, is_name=True)
    )


def test_a_number_in_numerals_needs_no_link_and_counts_as_known() -> None:
    """二十 (twenty) is skipped as 20 is; the learner's
    own status still wins."""
    twenty = EntryFacts(EntryId("test:二十"), None, 5165, False, is_number=True)
    s = Setup()
    s.vocab.set_known_words(1000)
    assert s.vocab.needs_no_link(twenty)
    assert s.vocab.status(twenty).status is WordStatus.KNOWN
    s.vocab.set_status(twenty.entry_id, WordStatus.LEARNING)
    assert not s.vocab.needs_no_link(twenty)
    assert s.vocab.status(twenty).status is WordStatus.NEW


def test_a_level_line_places_the_words_its_scheme_leaves_out() -> None:
    for picked in (None, 3):
        s = Setup()
        s.vocab = Vocabulary(s.store, lookup, "hsk-2025", level_words=hsk_words)
        if picked is not None:
            s.vocab.set_level(Level("hsk-2025", picked))
        no_link = s.vocab.needs_no_link
        assert no_link(OUT_OF_SYLLABUS) and no_link(NOT_IN_SYLLABUS)
        assert no_link(ENTRIES["我"])  # HSK 1, as before
        assert no_link(ENTRIES["超市"])  # HSK 2, the 3,000th: by its level
        assert not no_link(ENTRIES["折扣"])  # HSK 4, the 7,000th: past both
        assert not no_link(ENTRIES["榴莲"])  # no level, the 30,000th
    # by level alone when the scheme has no sizes
    alone = Setup()
    assert not alone.vocab.needs_no_link(NOT_IN_SYLLABUS)


def test_normal_learning_leaves_the_old_curriculum_and_quiet_set_passive(
    tmp_path: Path,
) -> None:
    learning_file = tmp_path / "learning.sqlite"
    at = datetime(2026, 11, 18, 9, 0, tzinfo=UTC)
    clock = Clock(at)
    extra = {
        f"w{n}": facts(f"w{n}", level=None, rank=n) for n in (11, 12, 13, 14, 15, 30)
    }
    by_id = {f.entry_id: f for f in extra.values()}

    def test_eid(word: str) -> EntryId:
        return extra[word].entry_id

    def find_facts(entry_id: EntryId, scheme: str) -> EntryFacts | None:
        return by_id.get(entry_id)

    old_words = [
        StoredCurriculumWord(test_eid(word), "in", "order", at)
        for word in ("w11", "w12", "w13")
    ]
    old_selected = [
        StoredSetWord(QUIET_SET, word.entry_id, ("curriculum",), at)
        for word in old_words
    ]
    store = SqliteLearningStore(learning_file)
    store.save_curriculum_words(old_words)
    store.save_set_words(old_selected)
    store.close()

    store = SqliteLearningStore(learning_file)
    try:
        vocabulary = Vocabulary(store, find_facts, "en-frequency", clock)
        vocabulary.set_known_words(11)
        vocabulary.set_status(test_eid("w12"), WordStatus.IGNORED)
        vocabulary.caption_finished("still-counted", words_of("w11 w14", extra), False)
        vocabulary.caption_finished("withdrawn", words_of("w15", extra), False)
        vocabulary.caption_withdrawn("withdrawn")
        assert vocabulary.exposures(test_eid("w14")).heard == 1
        assert vocabulary.exposures(test_eid("w15")).heard == 0
        assert vocabulary.status_of_entry(test_eid("w11")).status is WordStatus.KNOWN
        assert vocabulary.status_of_entry(test_eid("w12")).status is WordStatus.IGNORED
        assert vocabulary.status_of_entry(test_eid("w14")).status is WordStatus.NEW
        assert (
            vocabulary.apply_from_server(
                [
                    WordStatusChanged(test_eid("w13"), WordStatus.KNOWN, at),
                    WordSaved(test_eid("w14"), at),
                ],
                lambda _: EntryText("w14", "", "", "a word"),
            )
            == 2
        )
    finally:
        store.close()

    store = SqliteLearningStore(learning_file)
    try:
        found = store.load()
        assert list(found.curriculum_words) == old_words
        assert list(found.set_words) == old_selected
        again = Vocabulary(store, find_facts, "en-frequency", clock)
        assert again.saved_word(test_eid("w14")) is not None
        assert again.exposures(test_eid("w14")).heard == 1
        assert again.status_of_entry(test_eid("w13")).status is WordStatus.KNOWN

        def merged(entry_id: EntryId, scheme: str) -> EntryFacts | None:
            return (
                extra["w30"]
                if entry_id == test_eid("w13")
                else find_facts(entry_id, scheme)
            )

        updated = Vocabulary(store, merged, "en-frequency", clock)
        assert updated.follow_merged_entries([test_eid("w13")]) == 1
        moved = store.load()
        assert list(moved.curriculum_words) == [
            *old_words[:2],
            old_words[2]._replace(entry_id=test_eid("w30")),
        ]
        assert list(moved.set_words) == [
            *old_selected[:2],
            replace(old_selected[2], entry_id=test_eid("w30")),
        ]
        assert updated.status_of_entry(test_eid("w30")).status is WordStatus.KNOWN
    finally:
        store.close()


def test_every_status_change_is_kept_in_order_with_its_source() -> None:
    s = Setup()
    s.vocab.set_known_words(10)
    s.vocab.set_status(eid("折扣"), WordStatus.IGNORED)
    s.vocab.set_statuses([eid("榴莲"), eid("我")], WordStatus.KNOWN)
    s.vocab.apply_from_server(
        [WordStatusChanged(eid("榴莲"), WordStatus.NEW, s.clock() + timedelta(1))],
        lambda _: None,
    )
    assert [
        (c.entry_id, c.before, c.after, c.source) for c in s.store.status_history
    ] == [
        (eid("折扣"), "new", "ignored", "learner"),
        (eid("榴莲"), "new", "known", "learner"),
        (eid("我"), "known", "known", "learner"),
        (eid("榴莲"), "known", "new", "server"),
    ]


def test_every_move_of_the_known_line_is_kept_with_how() -> None:
    s = Setup()
    s.vocab.set_known_words(10)
    s.vocab.set_known_words(40, LineSource.FIRST_KNOWN)
    s.vocab.restore_line(None)
    assert [(c.midpoint, c.source) for c in s.store.line_history] == [
        (10, "words"),
        (40, "first_known"),
        (None, "restored"),
    ]


def test_deleting_learning_data_deletes_the_histories_and_legacy_sets() -> None:
    at = datetime(2026, 11, 18, 9, 0, tzinfo=UTC)
    s = Setup()
    s.store.save_curriculum_words(
        [StoredCurriculumWord(eid("折扣"), "in", "order", at)]
    )
    s.store.save_set_words([StoredSetWord(QUIET_SET, eid("折扣"), ("curriculum",), at)])
    s.vocab.set_known_words(10)
    s.vocab.set_status(eid("折扣"), WordStatus.KNOWN)
    s.vocab.delete_learning_data()
    assert not s.store.status_history
    assert not s.store.line_history
    assert not s.store.curriculum
    assert not s.store.set_words
