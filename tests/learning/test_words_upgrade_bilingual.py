"""Upgrade a two-language SQLite profile and verify that saved data survives and legacy
deck rows migrate exactly once."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

import pytest
from tests.learning.fakes import Clock
from tests.lexicon.sample import chinese_sample, english_sample
from tests.sqlite_files import MemoryDatabase

from polyglotic_desktop.adapters.sqlite_history import SqliteHistory
from polyglotic_desktop.adapters.sqlite_learning import SqliteLearningStore
from polyglotic_desktop.app.sessions import SessionRecorder
from polyglotic_desktop.core.history import KeepFor, Retention
from polyglotic_desktop.core.learning.lookups import LookupContext
from polyglotic_desktop.core.learning.sentences import SentencePart
from polyglotic_desktop.core.learning.vocabulary import (
    AnkiFormat,
    EntryText,
    Vocabulary,
)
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
from polyglotic_desktop.core.shared import (
    EntryFacts,
    EntryId,
    Level,
    WordStatus,
)
from polyglotic_desktop.ports.history import SessionHeader
from polyglotic_desktop.ports.learning import (
    StoredAnkiExport,
    StoredDeckWord,
    StoredSavedWord,
    StoredStatus,
)


def _facts_for(dictionary: ChineseDictionary | EnglishDictionary):
    def facts(entry_id: EntryId, scheme: str) -> EntryFacts | None:
        entry = dictionary.entry(entry_id)
        return entry.facts(scheme) if entry else None

    return facts


@pytest.fixture(scope="module")
def chinese_2902() -> bytes:
    """Save the sentence before adding legacy rows. Opening Vocabulary with
    a deck already present would run the very merge the tests need to observe."""
    zh_dict = ChineseDictionary(chinese_sample())
    now = datetime(2026, 12, 1, 10, 0, tzinfo=UTC)
    computer = zh_dict.lookup("电脑")[0]
    football = zh_dict.lookup("足球")[0]
    game = zh_dict.lookup("游戏")[0]
    study = zh_dict.lookup("研究")[0]
    life = zh_dict.lookup("生命")[0]

    with closing(SqliteLearningStore(":memory:")) as zh_store:
        vocab_seed = Vocabulary(zh_store, _facts_for(zh_dict), "hsk-2025", Clock())
        vocab_seed.save_sentence(
            (SentencePart("我的电脑又卡了", "My computer froze again", (), "Video"),),
            "我的电脑又卡了",
            "My computer froze again",
            "en",
        )
        # Existing saved word with note + source sentence
        zh_store.save_word(
            StoredSavedWord(
                computer.entry_id,
                computer.headword,
                computer.traditional,
                computer.reading,
                "computer",
                "我的电脑又卡了",
                "My computer froze again",
                now,
                note="Check hardware note",
                note_edited_at=now,
            )
        )
        # Deck-only word with status="learning"
        zh_store.save_deck_word(
            StoredDeckWord(
                football.entry_id,
                football.headword,
                football.traditional,
                football.reading,
                "football",
                "我喜欢踢足球",
                "I like playing football",
                now,
            )
        )
        zh_store.save_status(
            StoredStatus(football.entry_id, WordStatus.LEARNING.value, "learner", now)
        )
        # Learning-status-only word (no deck_words row)
        zh_store.save_status(
            StoredStatus(game.entry_id, WordStatus.LEARNING.value, "learner", now)
        )
        # Explicit Known & Ignored statuses
        zh_store.save_status(
            StoredStatus(study.entry_id, WordStatus.KNOWN.value, "learner", now)
        )
        zh_store.save_status(
            StoredStatus(life.entry_id, WordStatus.IGNORED.value, "learner", now)
        )
        # Anki export records (both formats)
        zh_store.save_anki_exports(
            [
                StoredAnkiExport(computer.entry_id, now, "deck"),
                StoredAnkiExport(football.entry_id, now, "csv"),
            ]
        )
        return zh_store._db.serialize()


def _english_2902(en_dict: EnglishDictionary) -> bytes:
    now = datetime(2026, 12, 1, 10, 0, tzinfo=UTC)
    run = en_dict.lookup("run")[0]
    keep = en_dict.lookup("keep")[0]
    with closing(SqliteLearningStore(":memory:")) as en_store:
        en_vocab = Vocabulary(en_store, _facts_for(en_dict), "en-frequency", Clock())
        en_vocab.save_sentence(
            (SentencePart("She runs fast.", "她跑得很快。", (), "Podcast"),),
            "She runs fast.",
            "她跑得很快。",
            "zh",
        )
        en_store.save_deck_word(
            StoredDeckWord(
                run.entry_id,
                run.headword,
                "",
                "",
                "to run",
                "She runs every morning.",
                "她每天早上跑步。",
                now,
            )
        )
        en_store.save_status(
            StoredStatus(run.entry_id, WordStatus.LEARNING.value, "learner", now)
        )
        en_store.save_status(
            StoredStatus(keep.entry_id, WordStatus.KNOWN.value, "learner", now)
        )
        en_store.save_anki_exports([StoredAnkiExport(run.entry_id, now, "deck")])
        return en_store._db.serialize()


def _deck_rows(db_path: Path) -> list[tuple[str, str]]:
    with closing(sqlite3.connect(db_path)) as db:
        return list(
            db.execute("SELECT entry_id, headword FROM deck_words ORDER BY entry_id")
        )


def test_upgrade_from_2902_snapshot_two_languages_merges_once_and_keeps_all_data(
    tmp_path: Path,
    chinese_2902: bytes,
) -> None:
    zh_dict = ChineseDictionary(chinese_sample())
    en_dict = EnglishDictionary(english_sample())
    zh_path = tmp_path / "learning-zh.sqlite"
    en_path = tmp_path / "learning-en.sqlite"
    # Both files must survive closing all connections after the merge and unsave.
    zh_path.write_bytes(chinese_2902)
    en_path.write_bytes(_english_2902(en_dict))
    ids = {
        "computer": zh_dict.lookup("电脑")[0].entry_id,
        "football": zh_dict.lookup("足球")[0].entry_id,
        "game": zh_dict.lookup("游戏")[0].entry_id,
        "study": zh_dict.lookup("研究")[0].entry_id,
        "life": zh_dict.lookup("生命")[0].entry_id,
        "run": en_dict.lookup("run")[0].entry_id,
        "keep": en_dict.lookup("keep")[0].entry_id,
    }

    zh_deck_before = _deck_rows(zh_path)
    en_deck_before = _deck_rows(en_path)
    assert zh_deck_before == [(ids["football"], "足球")]
    assert en_deck_before == [(ids["run"], "run")]

    zh_store = SqliteLearningStore(zh_path)
    en_store = SqliteLearningStore(en_path)
    try:
        zh = Vocabulary(zh_store, _facts_for(zh_dict), "hsk-2025", Clock())
        en = Vocabulary(en_store, _facts_for(en_dict), "en-frequency", Clock())

        # 1. Existing saved word + note + saved sentences survive
        comp = zh.saved_word(ids["computer"])
        assert comp is not None
        assert comp.note == "Check hardware note"
        assert comp.source_sentence == "我的电脑又卡了"
        assert len(zh.sentences) == 1
        assert len(en.sentences) == 1

        # 2. deck_words copied into saved_words preserving sentence & translation
        fb = zh.saved_word(ids["football"])
        assert fb is not None
        assert fb.headword == "足球"
        assert fb.source_sentence == "我喜欢踢足球"
        assert fb.source_translation == "I like playing football"

        run_saved = en.saved_word(ids["run"])
        assert run_saved is not None
        assert run_saved.headword == "run"
        assert run_saved.source_sentence == "She runs every morning."

        # 3. learning-only status also reads as Saved + Unknown
        assert zh.saved_word(ids["game"]) is not None
        assert zh.status_of_entry(ids["football"]).status is WordStatus.NEW
        assert zh.status_of_entry(ids["game"]).status is WordStatus.NEW
        assert en.status_of_entry(ids["run"]).status is WordStatus.NEW

        # 4. Explicit Known / Ignored and Anki export records survive
        assert zh.status_of_entry(ids["study"]).status is WordStatus.KNOWN
        assert zh.status_of_entry(ids["life"]).status is WordStatus.IGNORED
        assert en.status_of_entry(ids["keep"]).status is WordStatus.KNOWN
        assert zh.is_exported(ids["computer"])
        assert (
            ids["computer"]
            in zh.anki_words(only_new=True, file=AnkiFormat.DECK).leave_out
        )
        assert (
            ids["football"]
            in zh.anki_words(only_new=True, file=AnkiFormat.CSV).leave_out
        )
        assert (
            ids["run"] in en.anki_words(only_new=True, file=AnkiFormat.DECK).leave_out
        )

        # 5. App stops writing "learning" and writes nothing new to deck_words
        zh.set_status(ids["study"], WordStatus.LEARNING)
        assert zh.status_of_entry(ids["study"]).status is WordStatus.NEW
        zh.learn(
            ids["study"],
            EntryText("研究", "研究", "yán jiū", "research"),
            LookupContext("他在做研究"),
        )
        assert zh.saved_word(ids["study"]) is not None
        assert _deck_rows(zh_path) == zh_deck_before
        assert _deck_rows(en_path) == en_deck_before

        # 6. Unsaving a merged word does NOT resurrect it on reopen
        zh.unsave(ids["football"])
        en.unsave(ids["run"])
        assert zh.saved_word(ids["football"]) is None
        assert en.saved_word(ids["run"]) is None
    finally:
        zh_store.close()
        en_store.close()

    # Reopen both SQLite stores to verify persistence and no resurrection
    zh_again = SqliteLearningStore(zh_path)
    en_again = SqliteLearningStore(en_path)
    try:
        zh2 = Vocabulary(zh_again, _facts_for(zh_dict), "hsk-2025", Clock())
        en2 = Vocabulary(en_again, _facts_for(en_dict), "en-frequency", Clock())
        assert zh2.saved_word(ids["football"]) is None
        assert en2.saved_word(ids["run"]) is None
        assert zh2.saved_word(ids["computer"]) is not None
        assert zh2.saved_word(ids["computer"]).note == "Check hardware note"  # type: ignore[union-attr]
        assert zh2.saved_word(ids["game"]) is not None
        assert zh2.saved_word(ids["study"]) is not None
        # deck_words remained strictly read-only
        assert _deck_rows(zh_path) == zh_deck_before
        assert _deck_rows(en_path) == en_deck_before
        # No status row was written as "learning" for study
        with closing(sqlite3.connect(zh_path)) as db:
            row = db.execute(
                "SELECT status FROM statuses WHERE entry_id = ?", (ids["study"],)
            ).fetchone()
            assert row is not None and row[0] == "new"
    finally:
        zh_again.close()
        en_again.close()


def test_merged_deck_words_get_history_heard_in_links_and_unsave_forgets_them(
    chinese_2902: bytes,
    memory_database: MemoryDatabase,
    history_file: Path,
) -> None:
    # Only History needs separate recorder and reader connections on disk.
    zh_dict = ChineseDictionary(chinese_sample())
    memory_database.seed(chinese_2902)
    zh_store = memory_database.open_learning()
    now = datetime(2026, 12, 10, 6, tzinfo=UTC)
    zh = Vocabulary(zh_store, _facts_for(zh_dict), "hsk-2025", Clock())
    zh.set_level(Level("hsk-2025", 0))
    football = zh_dict.lookup("足球")[0].entry_id
    assert zh.saved_word(football) is not None  # merged from deck_words

    def find_saved(update: CaptionUpdate) -> list[str]:
        text = "".join(c.original for c in update.clauses)
        words = zh_dict.words_in(text, zh.scheme)
        return [span.entry_id for span in zh.saved_spans(text, words)]

    recorder = SessionRecorder(
        lambda _h, _l: None,
        enabled=True,
        store_factory=lambda: SqliteHistory(
            history_file, rules=Retention(KeepFor.FOREVER)
        ),
        saved_words=find_saved,
    )
    try:
        header = SessionHeader(
            "s-merged",
            now.isoformat(),
            None,
            "video",
            "Video",
            "zh",
            "Sports stream",
            "",
            True,
        )
        lang = Language("zh")
        update = CaptionUpdate(
            CaptionId("c1"),
            SourceId("app"),
            CaptionKind.FINISHED,
            (Clause("足球比赛开始了", {Language("en"): "The football match started"}),),
            lang,
            (lang,),
        )
        recorder.finished_caption(header, 1, now, update, 0.0, False)
        recorder.flush()

        reader = SqliteHistory(history_file, rules=Retention(KeepFor.FOREVER))
        try:
            heard = reader.heard_in(football)
            assert [h.line.original for h in heard] == ["足球比赛开始了"]
            assert heard[0].session_title == "Sports stream"
        finally:
            reader.close()

        # A6: unsaving forgets its History heard_in links
        recorder.forget_heard(football)
        recorder.flush()
        reader2 = SqliteHistory(history_file, rules=Retention(KeepFor.FOREVER))
        try:
            assert reader2.heard_in(football) == []
        finally:
            reader2.close()
    finally:
        recorder.close()
        zh_store.close()


def _describe_for(dictionary: ChineseDictionary | EnglishDictionary):
    def describe(entry_id: EntryId) -> EntryText | None:
        entry = dictionary.entry(entry_id)
        if entry is None:
            return None
        return EntryText(
            entry.headword,
            entry.traditional,
            entry.reading,
            "; ".join(entry.meanings[:2]),
        )

    return describe


def test_upgrade_backfills_deck_sentence_into_existing_saved_word(
    memory_database: MemoryDatabase,
) -> None:
    """F2a: a word in both saved_words (empty sentence) and deck_words (with sentence)
    keeps the deck's sentence and translation while preserving its note and dates."""
    zh_dict = ChineseDictionary(chinese_sample())
    football = zh_dict.lookup("足球")[0]
    saved_at = datetime(2026, 11, 20, 8, 30, tzinfo=UTC)
    edited_at = datetime(2026, 11, 25, 14, 15, tzinfo=UTC)
    learned_at = datetime(2026, 11, 18, 9, 0, tzinfo=UTC)
    # The merge runs on Vocabulary load. Reopen SQLite over the same private
    # database without creating a profile or a level sidecar.
    with closing(memory_database.open_learning()) as seed:
        seed.save_word(
            StoredSavedWord(
                football.entry_id,
                football.headword,
                football.traditional,
                football.reading,
                "football",
                "",
                "",
                saved_at,
                note="keep this note",
                note_edited_at=edited_at,
            )
        )
        seed.save_deck_word(
            StoredDeckWord(
                football.entry_id,
                football.headword,
                football.traditional,
                football.reading,
                "football",
                "我喜欢踢足球",
                "I like playing football",
                learned_at,
            )
        )
        seed.save_status(
            StoredStatus(
                football.entry_id, WordStatus.LEARNING.value, "learner", learned_at
            )
        )

    with closing(memory_database.open_learning()) as store:
        vocab = Vocabulary(store, _facts_for(zh_dict), "hsk-2025", Clock())
        saved = vocab.saved_word(football.entry_id)
        assert saved is not None
        assert saved.source_sentence == "我喜欢踢足球"
        assert saved.source_translation == "I like playing football"
        assert saved.note == "keep this note"
        assert saved.saved_at == saved_at
        assert saved.note_edited_at == edited_at


def test_upgrade_learning_status_without_deck_word_never_blank(
    memory_database: MemoryDatabase,
) -> None:
    """F2b: a learning word with no deck row fills its text from the dictionary
    or exports through describe(), and never becomes a blank saved word or Anki card."""
    zh_dict = ChineseDictionary(chinese_sample())
    game = zh_dict.lookup("游戏")[0]
    now = datetime(2026, 12, 1, 10, 0, tzinfo=UTC)

    # Reuse the pre-merge status for both loads. Each gets its own copy
    # so the first merge sentinel cannot mask the second upgrade.
    missing = EntryId("cedict:missing_entry")
    with closing(SqliteLearningStore(":memory:")) as seed:
        seed.save_status(
            StoredStatus(game.entry_id, WordStatus.LEARNING.value, "learner", now)
        )
        memory_database.seed(seed._db.serialize())
        seed.save_status(
            StoredStatus(missing, WordStatus.LEARNING.value, "learner", now)
        )
        with_missing = seed._db.serialize()

    # Without describe on Vocabulary, Anki export falls back to describe().
    with closing(memory_database.open_learning()) as store1:
        vocab1 = Vocabulary(store1, _facts_for(zh_dict), "hsk-2025", Clock())
        exported = vocab1.export_anki(describe=_describe_for(zh_dict))
        assert len(exported.notes) == 1
        assert exported.notes[0].word == "游戏"
        assert exported.notes[0].meaning
        # Without describe, empty-headword rows are skipped rather than exported blank
        assert vocab1.export_anki(describe=None).notes == ()

    # With describe, fill text from the dictionary and omit missing entries.
    memory_database.seed(with_missing)
    with closing(memory_database.open_learning()) as store2:
        vocab2 = Vocabulary(
            store2,
            _facts_for(zh_dict),
            "hsk-2025",
            Clock(),
            describe=_describe_for(zh_dict),
        )
        saved_game = vocab2.saved_word(game.entry_id)
        assert saved_game is not None
        assert saved_game.headword == "游戏"
        assert saved_game.meaning
        assert vocab2.saved_word(missing) is None
        exported2 = vocab2.export_anki(describe=None)
        assert len(exported2.notes) == 1
        assert exported2.notes[0].word == "游戏"


def test_stale_server_learning_status_does_not_resave_unsaved_word() -> None:
    """F3: a stale WordStatusChanged(LEARNING) that loses to newer local state
    must not re-save the word."""
    from tests.learning.fakes import MemoryLearningStore

    from polyglotic_desktop.core.shared import WordStatusChanged

    zh_dict = ChineseDictionary(chinese_sample())
    computer = zh_dict.lookup("电脑")[0]
    t1 = datetime(2026, 12, 1, 10, 0, tzinfo=UTC)
    t2 = datetime(2026, 12, 2, 10, 0, tzinfo=UTC)
    vocab = Vocabulary(
        MemoryLearningStore(), _facts_for(zh_dict), "hsk-2025", Clock(t2)
    )
    vocab.set_status(computer.entry_id, WordStatus.KNOWN)
    assert vocab.saved_word(computer.entry_id) is None

    changed = vocab.apply_from_server(
        [WordStatusChanged(computer.entry_id, WordStatus.LEARNING, t1)],
        _describe_for(zh_dict),
    )
    assert changed == 0
    assert vocab.saved_word(computer.entry_id) is None
    assert vocab.status_of_entry(computer.entry_id).status is WordStatus.KNOWN
