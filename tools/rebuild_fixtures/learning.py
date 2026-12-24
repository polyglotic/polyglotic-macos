"""Record the learning compatibility corpus from the current Python app.

Run with ``uv run python -m tools.rebuild_fixtures.learning`` (add ``--check``
to fail on a difference instead of writing), or record every rebuild fixture
with ``uv run python -m tools.rebuild_fixtures.record``. All data in this
module is deliberately invented; importantly, the recorder never opens a
user profile. The small, explicit input corpus makes changes to the Python
contracts visible in review while the values are produced by the real store,
dictionary writer, knowledge rules, sync rules, exposure counting and Anki
exporters. The store's ladder (`ladder.py`) is recorded with it.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sqlite3
import tempfile
from collections.abc import Iterable, Iterator, Mapping
from contextlib import closing, contextmanager
from datetime import UTC, date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from polyglotic_desktop.adapters.anki_package import GenankiDeckWriter
from polyglotic_desktop.adapters.sqlite_dictionary import (
    FORMAT,
    RANKS,
    SqliteDictionary,
    write_dictionary,
)
from polyglotic_desktop.adapters.sqlite_learning import SqliteLearningStore
from polyglotic_desktop.core.learning.anki import AnkiNote, anki_csv, deck_notes
from polyglotic_desktop.core.learning.knowing import WordKnowledge
from polyglotic_desktop.core.learning.levels import KnownLine, LanguageChoices
from polyglotic_desktop.core.learning.lookups import LookupContext
from polyglotic_desktop.core.learning.statuses import StatusRecord, StatusSource
from polyglotic_desktop.core.learning.vocabulary import EntryText, Vocabulary
from polyglotic_desktop.core.lexicon.chinese import ChineseDictionary
from polyglotic_desktop.core.lexicon.english import EnglishDictionary, word_at
from polyglotic_desktop.core.shared import (
    EntryFacts,
    EntryId,
    WordInLine,
    WordSaved,
    WordStatus,
    WordStatusChanged,
    WordUnsaved,
)
from polyglotic_desktop.ports.dictionary import EntryRecord
from polyglotic_desktop.ports.learning import (
    StoredExposures,
    StoredLevel,
    StoredSavedWord,
    StoredStatus,
)
from polyglotic_desktop.ui_next.views.lookup import Learner, Lookup
from tools.rebuild_fixtures import ladder
from tools.rebuild_fixtures.plain import plain as _plain
from tools.rebuild_fixtures.store_dump import dump

REPO = Path(__file__).resolve().parents[2]
DEFAULT_OUT = REPO / "fixtures/rebuild/learning"
AT = datetime(2026, 11, 24, 13, 30, tzinfo=UTC)
DAY = date(2026, 11, 24)
LEARNERS_ZONE = timezone(timedelta(hours=11))
"""The learner's own day in the recordings: Melbourne's in summer (AEDT),
fixed so a recording is the same on any machine. At 13:30 UTC it is already
the next day there (ENGINEERING.md: say whose day it is)."""
GIT_ATTRIBUTES = "* -text\n"
"""The corpus's own `.gitattributes`: its bytes are kept exactly as recorded,
never given a checkout's line endings, so a re-record compares bytes."""

# Public/common words and invented example lines only.  IDs intentionally do
# not overlap the production registries: consumers must treat them as opaque.
WORDS: dict[str, tuple[tuple[str, str, str, str], ...]] = {
    "zh": (
        ("fixture:zh:ni", "你", "nǐ", "you"),
        ("fixture:zh:cha", "茶", "chá", "tea"),
    ),
    "en": (
        ("fixture:en:hello", "hello", "hə-LOH", "a greeting"),
        ("fixture:en:tea", "tea", "tee", "a drink"),
    ),
    "ja": (
        ("fixture:ja:konnichiwa", "こんにちは", "konnichiwa", "hello"),
        ("fixture:ja:cha", "茶", "cha", "tea"),
    ),
    "vi": (
        ("fixture:vi:xinchao", "xin chào", "sin chow", "hello"),
        ("fixture:vi:tra", "trà", "cha", "tea"),
    ),
}
LINES: dict[str, str] = {
    "zh": "\U00020000你喝茶吗？茶！",
    "en": "\U0001f600 Hello, tea? Tea!",
    "ja": "\U0001f600 こんにちは 茶",
    "vi": "\U0001f600 Xin chào, trà?",
}
"""An invented line in each language, each after a character outside the
Basic Multilingual Plane: spans are code points, and one shifted by a code
point - or counted in UTF-16 - shows."""


def _json(value: Any) -> bytes:
    text = json.dumps(_plain(value), ensure_ascii=False, indent=2, sort_keys=True)
    return (text + "\n").encode()


def _records(language: str) -> list[EntryRecord]:
    return [
        EntryRecord(
            entry_id,
            word,
            "",
            reading,
            (meaning,),
            rank,
            (("fixture", 1 if rank == 1 else 2),),
        )
        for rank, (entry_id, word, reading, meaning) in enumerate(WORDS[language], 1)
    ]


def _write_dictionaries(out: Path, made: dict[str, bytes]) -> None:
    folder = out / "dictionaries"
    folder.mkdir()
    for language in WORDS:
        records = _records(language)
        write_dictionary(
            folder / f"{language}.sqlite",
            {
                "format": FORMAT,
                "ranks": RANKS,
                "name": f"S3 fixture {language}",
                "sources": "public fixture corpus",
                "ranked_entries": str(len(records)),
            },
            records,
            {record.headword: [record.entry_id] for record in records},
            {},
        )
    made["dictionaries/CREDITS.md"] = (
        b"# Credits\n\nThe words are common greetings and drink names used as public, synthetic test data.\n"
        b"Dictionary files are produced by the desktop app's pinned `write_dictionary` format writer; no upstream dictionary rows are redistributed.\n"
    )


def _write_profile(out: Path, made: dict[str, bytes]) -> None:
    # The snapshot and level file come from today's writer. The database
    # itself stays at the historical writer's schema, even after migrations.
    name = "profile-v11.sqlite"
    historical = DEFAULT_OUT / name
    with closing(ladder.open_memory_store(out / name)) as store:
        _populate_profile(store)
        snapshot = store.load()
        made[name] = (
            historical.read_bytes() if historical.exists() else store._db.serialize()
        )
    made["profile-v11.json"] = _json(snapshot)
    by_id = {status.entry_id: status for status in snapshot.statuses}
    exposure = {item.entry_id: item for item in snapshot.exposures}
    saved = {item.entry_id: item for item in snapshot.saved_words}
    for language in WORDS:
        made[f"words-view-{language}.json"] = _json(
            [
                {
                    "entry": _plain(record),
                    "status": _plain(by_id[record.entry_id]),
                    "exposures": _plain(exposure[record.entry_id]),
                    "saved": _plain(saved.get(record.entry_id)),
                }
                for record in _records(language)
            ],
        )


def _populate_profile(store: SqliteLearningStore) -> None:
    store.save_level(StoredLevel("fixture", 1.5))
    for words in WORDS.values():
        first, second = words
        store.save_status(
            StoredStatus(
                first[0], WordStatus.KNOWN.value, StatusSource.LEARNER.value, AT
            )
        )
        store.save_status(
            StoredStatus(
                second[0], WordStatus.LEARNING.value, StatusSource.LEARNER.value, AT
            )
        )
        store.save_word(
            StoredSavedWord(
                second[0],
                second[1],
                "",
                second[2],
                second[3],
                f"I found {second[1]} in the fixture.",
                "Synthetic translation.",
                AT,
            )
        )
        store.save_exposures(
            [StoredExposures(first[0], 3, 1, 0), StoredExposures(second[0], 2, 0, 1)],
            {DAY: {first[0]: 2, second[0]: 1}},
        )


class _CardLearner:
    """The lookup model's port, backed only by the recorded production stores."""

    def __init__(self, dictionary: Any, vocabulary: Vocabulary, language: str) -> None:
        self.dictionary = dictionary
        self.vocabulary = vocabulary
        self.language = language
        self.dictionary_problem = None
        self.choices = LanguageChoices()

    ready = True

    def of(self, language: str | None) -> Learner:
        return self

    def word_language(self, word: str, language: str | None) -> str | None:
        return language

    def found_in(
        self, word: str, language: str | None, fallbacks: Any = ()
    ) -> str | None:
        return language

    def has_dictionary(self, language: str | None) -> bool:
        return True

    def learns(self, language: str | None) -> bool:
        return True

    def choices_of(self, language: str | None) -> Any:
        return None

    def is_basic(self, language: str | None) -> bool:
        return False

    def pack_of(self, language: str | None) -> Any:
        """Return the recorded dictionary for its fixture language."""
        return self.dictionary if language == self.language else None

    def knowledge_of(self, language: str | None) -> WordKnowledge:
        return self.vocabulary.knowledge

    def form_reading(self, word: str, language: str | None = None) -> str:
        return ""

    def parts(self, word: str, language: str | None = None) -> list[Any]:
        return []

    def lookup(self, word: str, language: str | None = None) -> list[Any]:
        return self.dictionary.lookup(word)

    def facts(self, entry: Any) -> EntryFacts:
        return entry.facts(self.vocabulary.scheme)

    def words_in(
        self, line: str, language: str | None = None, said: Any = ()
    ) -> list[Any]:
        return self.dictionary.words_in(line, self.vocabulary.scheme)

    def word_at(
        self, line: str, index: int, language: str | None = None
    ) -> tuple[int, int] | None:
        return (
            self.dictionary.word_at(line, index)
            if hasattr(self.dictionary, "word_at")
            else word_at(line, index)
        )


SCHEMES = {"zh": "hsk-2025", "en": "en-frequency"}
"""The level scheme of each language with one; a pack language's is the
fixture's own."""


@contextmanager
def _dictionary(out: Path, language: str) -> Iterator[Any]:
    """The language's fixture dictionary as the app opens it: Chinese and
    English by their own classes, a pack language as `open_pack` does."""
    path = out / "dictionaries" / f"{language}.sqlite"
    dictionary: Any
    if language == "zh":
        file = SqliteDictionary(path)
        dictionary = ChineseDictionary(file)
    elif language == "en":
        file = SqliteDictionary(path)
        dictionary = EnglishDictionary(file)
    else:
        from polyglotic_desktop.main import open_pack

        dictionary, file = open_pack(path, language)
    try:
        yield dictionary
    finally:
        file.close()


def _facts_of(dictionary: Any) -> Any:
    def facts(entry_id: EntryId, selected: str) -> EntryFacts | None:
        entry = dictionary.entry(entry_id)
        return entry.facts(selected) if entry else None

    return facts


@contextmanager
def _database(image: bytes) -> Iterator[sqlite3.Connection]:
    # sqlite3_deserialize requires rollback mode (SQLite file format bytes
    # 18 and 19). Only change the private copy of a closed WAL database.
    if image[18:20] == b"\x02\x02":
        image = image[:18] + b"\x01\x01" + image[20:]
    with closing(sqlite3.connect(":memory:", isolation_level=None)) as db:
        db.deserialize(image)
        yield db


@contextmanager
def _profile_copy(image: bytes) -> Iterator[SqliteLearningStore]:
    """Run the real migrations on a fresh copy, without a level sidecar."""
    with (
        _database(image) as db,
        closing(ladder.open_memory_store(":memory:", db)) as store,
    ):
        yield store


def _card_views(out: Path, profile: bytes) -> bytes:
    """Record the lookup card model, rather than its downstream Anki note."""
    views: dict[str, list[dict[str, Any]]] = {}
    with _profile_copy(profile) as store:
        for language, words in WORDS.items():
            with _dictionary(out, language) as dictionary:
                vocabulary = Vocabulary(
                    store,
                    _facts_of(dictionary),
                    SCHEMES.get(language, "fixture"),
                    lambda: AT,
                    day_of=learners_day,
                )
                lookup = Lookup(_CardLearner(dictionary, vocabulary, language))
                views[language] = [
                    _card_view(lookup, language, entry_id, word)
                    for entry_id, word, _reading, _meaning in words
                ]
    return _json(views)


def _card_view(lookup: Lookup, language: str, entry_id: str, word: str) -> Any:
    context = LookupContext(
        f"Fixture line with {word}.",
        "Synthetic translation.",
        f"counterpart-{language}",
        "en",
    )
    lookup.show(word, context, pinned=True, at=(18, 18 + len(word)), language=language)
    card = lookup.card()
    row = {"entry_id": entry_id, "card": _plain(card), "actions": card.actions}
    if card.parts:
        lookup.part(0)
        row["part"] = _plain(lookup.card())
        lookup.back()
        row["back"] = _plain(lookup.card())
    return row


def _write_cards_and_exports(made: dict[str, bytes]) -> None:
    cards: dict[str, list[dict[str, Any]]] = {}
    notes: list[AnkiNote] = []
    for language, words in WORDS.items():
        cards[language] = []
        for entry_id, word, reading, meaning in words:
            note = AnkiNote(
                entry_id,
                word,
                "",
                reading,
                meaning,
                f"Fixture line with {word}.",
                "Synthetic translation.",
                AT,
                AT,
            )
            notes.append(note)
            cards[language].append(
                _plain(deck_notes([note], pack_language=language)[0])
            )
    made["cards.json"] = _json(cards)
    made["anki.csv"] = anki_csv(notes).encode()
    deck = deck_notes(notes[:2]) + tuple(
        item
        for language, language_notes in (
            (code, notes[index * 2 : index * 2 + 2]) for index, code in enumerate(WORDS)
        )
        if language not in {"zh"}
        for item in deck_notes(language_notes, pack_language=language)
    )
    GenankiDeckWriter().build(deck)  # exercise the real .apkg writer
    made["anki-apkg-notes.json"] = _json(deck)


def _learning_answers() -> bytes:
    statuses = {
        "fixture:known": StatusRecord(WordStatus.KNOWN, StatusSource.LEARNER, AT)
    }
    knowledge = WordKnowledge(
        statuses.get, lambda: KnownLine.words(50), KnownLine.words(10)
    )
    answers = []
    for index in range(200):
        entry_id = "fixture:known" if index == 0 else f"fixture:answer:{index:03d}"
        facts = EntryFacts(EntryId(entry_id), None, index + 1, False)
        known = knowledge.known(facts)
        answer = {
            "status": known.status,
            "confidence": known.confidence,
            "reason": known.reason,
        }  # the status's part, as recorded before the chance joined it
        # The frozen inputs included four quiet-view fields. Every synthetic
        # entry used their defaults, and known() never read them.
        entry = {
            **_plain(facts),
            "spoken_rank": None,
            "is_filler": False,
            "spells_a_number": False,
            "names_capitalised": False,
        }
        answers.append({"entry": entry, "answer": _plain(answer)})
    return _json(answers)


def _describe(entry_id: EntryId) -> EntryText | None:
    """A word's text from this PC's dictionary: the fixture's word list."""
    for words in WORDS.values():
        for found, word, reading, meaning in words:
            if found == entry_id:
                return EntryText(word, "", reading, meaning)
    return None


_DAY = timedelta(days=1)
FROM_SERVER: tuple[tuple[str, tuple[Any, ...]], ...] = (
    ("nothing", ()),
    (
        "status-newer-than-the-learners",
        (
            WordStatusChanged(
                EntryId("fixture:en:hello"), WordStatus.IGNORED, AT + _DAY
            ),
        ),
    ),
    (
        "status-older-than-the-learners",
        (WordStatusChanged(EntryId("fixture:en:tea"), WordStatus.KNOWN, AT - _DAY),),
    ),
    (
        "status-as-old-as-the-learners",
        (WordStatusChanged(EntryId("fixture:zh:ni"), WordStatus.NEW, AT),),
    ),
    (
        "status-of-a-word-not-set-here",
        (WordStatusChanged(EntryId("fixture:zh:hao"), WordStatus.LEARNING, AT - _DAY),),
    ),
    ("saved-elsewhere", (WordSaved(EntryId("fixture:zh:ni"), AT + _DAY),)),
    (
        "saved-elsewhere-not-in-this-dictionary",
        (WordSaved(EntryId("fixture:zh:missing"), AT),),
    ),
    (
        "unsaved-before-it-was-saved-here",
        (WordUnsaved(EntryId("fixture:zh:cha"), AT - _DAY),),
    ),
    (
        "unsaved-after-it-was-saved-here",
        (WordUnsaved(EntryId("fixture:vi:tra"), AT + _DAY),),
    ),
)
"""Learning data from the server, in turn, applied to the recorded profile:
protocol.md's rule is that the latest `at` wins, and the learner's own
status wins over the same time from the server."""


def _event(event: Any) -> dict[str, Any]:
    return {"kind": type(event).__name__, **_plain(event)}


def _from_server(profile: bytes) -> bytes:
    """What `apply_from_server` makes of each exchange: how many entries
    changed, and the words' statuses and saved words after it."""
    exchanges = []
    with _profile_copy(profile) as store:
        vocabulary = Vocabulary(
            store,
            lambda entry_id, scheme: None,
            "fixture",
            lambda: AT,
            day_of=learners_day,
        )
        for name, events in FROM_SERVER:
            changed = vocabulary.apply_from_server(events, _describe)
            ids = sorted({event.entry_id for event in events})
            exchanges.append(
                {
                    "name": name,
                    "events": [_event(event) for event in events],
                    "changed": changed,
                    "after": [
                        {
                            "entry_id": entry_id,
                            "status": _plain(vocabulary.status_of_entry(entry_id)),
                            "saved": _plain(vocabulary.saved_word(entry_id)),
                        }
                        for entry_id in ids
                    ],
                }
            )
        history = store.status_changes()
    return _json({"exchanges": exchanges, "status_history": history})


def learners_day(at: datetime) -> date:
    """The learner's own day at `at` (`LEARNERS_ZONE`)."""
    return at.astimezone(LEARNERS_ZONE).date()


# (seconds from the session's start, what happened, caption ID, source, text,
# the captions it replaces): two sources interleaved, the PC's video and the
# learner's own mic - a join finishes a caption again with new text.
SESSIONS: dict[str, tuple[datetime, tuple[tuple[Any, ...], ...]]] = {
    "before-learning-day": (
        datetime(2026, 11, 24, 8, 15, tzinfo=UTC),
        (
            (0, "finished", "video-1", "video", "你喝茶吗？", ()),
            (2, "finished", "mic-1", "mic", "我喝茶。", ()),
            (3, "finished", "video-2", "video", "你好。", ()),
            (5, "finished", "video-2", "video", "你好，喝茶。", ()),
            (6, "finished", "mic-2", "mic", "你呢？", ()),
            (8, "withdrawn", "video-1", "video", "", ()),
            (9, "finished", "video-3", "video", "茶。", ("video-2",)),
        ),
    ),
    "learning-day-1330-utc": (
        AT,
        (
            (0, "finished", "video-4", "video", "你喝茶。", ()),
            (1, "finished", "mic-3", "mic", "茶。", ()),
            (2, "withdrawn", "mic-3", "mic", "", ()),
            (4, "finished", "video-5", "video", "你。", ()),
            (5, "finished", "video-4", "video", "你喝水。", ()),
        ),
    ),
}
YOURS = frozenset({"mic"})
"""The sources that are the learner's own speech (`by_you`)."""


def _words(dictionary: Any, text: str, scheme: str) -> list[WordInLine]:
    return list(dictionary.words_in(text, scheme))


def _spans(text: str, words: Iterable[Any]) -> list[dict[str, Any]]:
    """Spans of `text` - words in a line, or saved spans - in code points."""
    return [
        {
            "start": w.start,
            "end": w.end,
            "text": text[w.start : w.end],
            "entry_id": w.entry_id if hasattr(w, "entry_id") else w.entry.entry_id,
        }
        for w in words
    ]


def _replayed_sessions(out: Path) -> bytes:
    """Two sessions replayed through the real counting into a new store:
    after each, the exposures, the daily counts and the coverage it keeps."""
    recorded: dict[str, Any] = {}
    now = [AT]
    with _dictionary(out, "zh") as dictionary:
        store = SqliteLearningStore(":memory:")
        try:
            vocabulary = Vocabulary(
                store,
                _facts_of(dictionary),
                SCHEMES["zh"],
                lambda: now[0],
                day_of=learners_day,
            )
            for name, (start, events) in SESSIONS.items():
                replayed = []
                for seconds, what, caption_id, source, text, replaces in events:
                    now[0] = start + timedelta(seconds=seconds)
                    words = _words(dictionary, text, SCHEMES["zh"]) if text else []
                    for replaced in replaces:
                        vocabulary.caption_withdrawn(replaced)
                    if what == "withdrawn":
                        vocabulary.caption_withdrawn(caption_id)
                    else:
                        vocabulary.caption_finished(
                            caption_id, words, source in YOURS, source
                        )
                    replayed.append(
                        {
                            "at": now[0],
                            "what": what,
                            "caption_id": caption_id,
                            "source": source,
                            "replaces": list(replaces),
                            "words": _spans(text, words),
                        }
                    )
                snapshot = store.load()
                recorded[name] = {
                    "events": replayed,
                    "exposures": sorted(snapshot.exposures),
                    "daily_exposures": {
                        day.isoformat(): store.daily_exposures(day)
                        for day in store.exposure_days()
                    },
                    "coverage": snapshot.coverage,
                }
        finally:
            store.close()
    return _json(recorded)


def _line_words(out: Path, profile: bytes) -> bytes:
    """Each language's invented line: its words as the dictionary splits
    it, and what the line shows over the recorded profile - its saved words,
    new words and words in the deck - all spans in code points."""
    lines: dict[str, Any] = {}
    with _profile_copy(profile) as store:
        for language, text in LINES.items():
            with _dictionary(out, language) as dictionary:
                scheme = SCHEMES.get(language, "fixture")
                vocabulary = Vocabulary(
                    store,
                    _facts_of(dictionary),
                    scheme,
                    lambda: AT,
                    day_of=learners_day,
                )
                words = _words(dictionary, text, scheme)
                answers = vocabulary.knowledge.each([word.entry for word in words])
                lines[language] = {
                    "line": text,
                    "words": _spans(text, words),
                    "saved": _spans(text, vocabulary.saved_spans(text, words)),
                    "unfamiliar": _spans(
                        text,
                        [
                            word
                            for word, answer in zip(words, answers, strict=True)
                            if answer.status is WordStatus.NEW
                        ],
                    ),
                    "in_deck": _spans(
                        text,
                        [
                            word
                            for word, answer in zip(words, answers, strict=True)
                            if answer.status is WordStatus.LEARNING
                        ],
                    ),
                }
    return _json(lines)


def _paths(folder: Path) -> Iterator[Path]:
    # Directory entries already carry file types on common filesystems.
    with os.scandir(folder) as entries:
        for entry in entries:
            if entry.is_dir(follow_symlinks=False):
                yield from _paths(Path(entry.path))
            elif entry.is_file():
                yield Path(entry.path)


def read_files(folder: Path) -> dict[str, bytes]:
    """Read a recording by its portable names, including any extra files."""
    return {
        path.relative_to(folder).as_posix(): path.read_bytes()
        for path in _paths(folder)
    }


def files() -> dict[str, bytes]:
    """Record every file afresh. Only the dictionary adapters and the
    level sidecar need paths for the real writers and readers."""
    made: dict[str, bytes] = {}
    with tempfile.TemporaryDirectory() as folder:
        out = Path(folder)
        _write_dictionaries(out, made)
        _write_profile(out, made)
        profile = made["profile-v11.sqlite"]
        made["cards-view.json"] = _card_views(out, profile)
        _write_cards_and_exports(made)
        made["knowledge-200.json"] = _learning_answers()
        made["from-server.json"] = _from_server(profile)
        made["replayed-sessions.json"] = _replayed_sessions(out)
        made["line-words.json"] = _line_words(out, profile)
        # Include unexpected files left by the writers in both comparisons.
        made.update(read_files(out))
    for name, text in ladder.files().items():
        made[f"ladder/{name}"] = text.encode()
    readme = REPO / "tools/rebuild_fixtures/learning_README.md"
    made["README.md"] = readme.read_bytes().replace(b"\r\n", b"\n")
    made[".gitattributes"] = GIT_ATTRIBUTES.encode()
    return made


def _same_database(old: bytes, new: bytes) -> bool:
    # SQLite stamps its own version in the header, which differs across hosts.
    with _database(old) as a, _database(new) as b:
        return dump(a) == dump(b)


def differences(expected: Mapping[str, bytes], made: Mapping[str, bytes]) -> list[str]:
    """The files that differ between two recordings, missing from either included."""
    changed = set(expected.keys() ^ made.keys())
    for name in expected.keys() & made.keys():
        if name.endswith(".sqlite"):
            if not _same_database(expected[name], made[name]):
                changed.add(name)
        elif expected[name] != made[name]:
            changed.add(name)
    return sorted(changed)


def record(out: Path = DEFAULT_OUT) -> None:
    """Replace the corpus, preserving equivalent SQLite files across hosts."""
    made = files()
    if out.exists():
        for path in _paths(out):
            name = path.relative_to(out).as_posix()
            if name in made and path.suffix == ".sqlite":
                old = path.read_bytes()
                if _same_database(old, made[name]):
                    made[name] = old
        shutil.rmtree(out)
    for folder in {(out / name).parent for name in made}:
        folder.mkdir(parents=True, exist_ok=True)
    for name, data in made.items():
        (out / name).write_bytes(data)


def check(out: Path = DEFAULT_OUT) -> list[str]:
    """The corpus's files that a recording now would change."""
    return differences(read_files(out) if out.exists() else {}, files())


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    parser.add_argument(
        "--check", action="store_true", help="fail instead of rewriting stale files"
    )
    args = parser.parse_args()
    if args.check:
        if stale := check(args.out):
            raise SystemExit("stale learning fixtures: " + ", ".join(stale))
    else:
        record(args.out)


if __name__ == "__main__":
    main()
