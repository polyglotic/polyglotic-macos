"""Select short, translated Tatoeba sentences for dictionary entries."""

from __future__ import annotations

import argparse
import csv
import sqlite3
import sys
import tempfile
import time
import tracemalloc
from collections import defaultdict
from collections.abc import Callable, Mapping, Sequence
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

from polyglotic_desktop.adapters.japanese_split import JapaneseSplit
from polyglotic_desktop.core.lexicon.chinese import ChineseDictionary
from polyglotic_desktop.core.lexicon.english import words as spaced_words
from polyglotic_desktop.ports.dictionary import EntryRecord

EXAMPLES_PER_WORD = 3
"""Examples kept per headword (1..10): enough variety without crowding the
page."""
HEADWORD_LIMIT = 10_000
"""Frequency-rank ceiling, a word's rank (1,000..100,000): examples are
reserved for the words learners meet most, which bounds the pack's growth."""
MIN_WORD_TOKENS = 4
MAX_WORD_TOKENS = 20
"""Inclusive sentence length in words for spaced languages (1..50): short,
but with useful context."""
MIN_CJK_CHARACTERS = 6
MAX_CJK_CHARACTERS = 40
"""Inclusive sentence length in characters for Chinese and Japanese, whose
pack split has no spaces (1..100): the same reach as the word bounds."""
MAX_HEADWORDS_PER_SENTENCE = 2
"""Headwords one sentence may serve (1..EXAMPLES_PER_WORD): sharing a
sentence more widely makes repetitive packs."""
CANDIDATES_PER_WORD = 12
"""Candidates retained per headword (3..100): four times the output limit so
sharing a sentence between at most two words cannot starve a word, while
memory remains proportional to the number of covered headwords."""
INDEX_BATCH_ROWS = 10_000
"""Rows per SQLite insert (1,000..100,000): amortises writes while bounding the
Python staging lists independently of even the small PR scaling fixture."""
LICENCE_CC_BY = "CC BY 2.0 FR"
LICENCE_CC0 = "CC0 1.0"
TATOEBA_NAME = "Tatoeba"
TATOEBA_URL = "https://tatoeba.org/"
TATOEBA_SNAPSHOT = "2026-11-28"
LICENCE_URI = "https://creativecommons.org/licenses/by/2.0/fr/"

_TATOEBA_LANGUAGE = {"zh": "cmn", "ja": "jpn", "es": "spa", "en": "eng", "ar": "ara"}


@dataclass(frozen=True)
class Sentence:
    sentence_id: int
    language: str
    text: str
    author: str
    licence: str


@dataclass(frozen=True)
class Pick:
    entry_id: str
    text: str
    translation: str
    sentence_id: int
    author: str
    licence: str
    translation_sentence_id: int
    translation_author: str
    translation_licence: str


def read_export(folder: Path) -> tuple[dict[int, Sentence], dict[int, set[int]]]:
    """Read the three tab-separated files in a dated Tatoeba export."""
    cc0: set[int] = set()
    with (folder / "sentences_CC0.csv").open(encoding="utf-8", newline="") as source:
        for row in csv.reader(source, delimiter="\t"):
            if row and row[0].isdigit():
                cc0.add(int(row[0]))
    sentences: dict[int, Sentence] = {}
    with (folder / "sentences_detailed.csv").open(
        encoding="utf-8", newline=""
    ) as source:
        for row in csv.reader(source, delimiter="\t"):
            if len(row) >= 4 and row[0].isdigit():
                sentence_id = int(row[0])
                sentences[sentence_id] = Sentence(
                    sentence_id,
                    row[1],
                    row[2],
                    row[3],
                    LICENCE_CC0 if sentence_id in cc0 else LICENCE_CC_BY,
                )
    links: dict[int, set[int]] = defaultdict(set)
    with (folder / "links.csv").open(encoding="utf-8", newline="") as source:
        for row in csv.reader(source, delimiter="\t"):
            if len(row) >= 2 and row[0].isdigit() and row[1].isdigit():
                left, right = map(int, row[:2])
                links[left].add(right)
                links[right].add(left)
    return sentences, dict(links)


def _splitter(
    language: str,
    forms: Mapping[str, Sequence[str]],
    entry_ranks: Mapping[str, int | None],
) -> Callable[[str], list[str]]:
    if language == "ja":
        japanese = JapaneseSplit()
        return lambda text: [
            text[word.start : word.end] for word in japanese.words(text)
        ]
    if language == "zh":
        chinese = ChineseDictionary(_SplitData(forms, entry_ranks))
        return lambda text: [text[start:end] for start, end in chinese.split(text)]
    # This is the app's spaced-language word finder. Lemma normalization below
    # supplies the same pack-specific inflection knowledge used by lookups.
    return lambda text: [
        text[start:end].casefold() for start, end in spaced_words(text)
    ]


class _SplitData:
    """A build-time dictionary file for Chinese's caption splitter."""

    def __init__(
        self,
        forms: Mapping[str, Sequence[str]],
        entry_ranks: Mapping[str, int | None],
    ) -> None:
        self._forms = forms
        ranks = {
            form: rank
            for form, entry_ids in forms.items()
            if (
                rank := min(
                    (
                        rank
                        for entry_id in entry_ids
                        if (rank := entry_ranks.get(entry_id)) is not None
                    ),
                    default=None,
                )
            )
            is not None
        }
        self._ranks: Mapping[str, int] = ranks

    def headwords(self) -> list[str]:
        return list(self._forms)

    def frequency_ranks(self) -> Mapping[str, int]:
        return self._ranks

    def records(self, word: str) -> Sequence[EntryRecord]:
        return ()

    def records_by_meaning(
        self, english_word: str, limit: int
    ) -> Sequence[EntryRecord]:
        return ()

    def lemma(self, word: str) -> str | None:
        return None

    def form_reading(self, word: str) -> str:
        return ""

    def record(self, entry_id: str) -> EntryRecord | None:
        return None

    def merged_ids(self) -> Sequence[str]:
        return ()

    def words_ranked(self, last: int) -> Sequence[int]:
        return ()

    def headwords_ranked(self, after: int, limit: int) -> Sequence[tuple[str, int]]:
        return ()

    def headwords_at_levels(self, scheme: str) -> Sequence[tuple[str, int, int | None]]:
        return ()

    def words_at_levels(self, scheme: str) -> Mapping[int, int]:
        return {}

    def meanings(self, entry_id: str) -> tuple[str, ...] | None:
        return None


def select(
    folder: Path,
    language: str,
    meanings_language: str,
    records: Sequence[EntryRecord],
    forms: Mapping[str, Sequence[str]],
    lemmas: Mapping[str, str],
) -> list[Pick]:
    """Pick examples using pack forms, lemmas and frequency ranks."""
    source_language = _TATOEBA_LANGUAGE[language]
    target_language = _TATOEBA_LANGUAGE[meanings_language]
    rank = {
        record.headword: record.frequency_rank
        for record in records
        if record.frequency_rank
    }
    entry_for = {record.headword: record.entry_id for record in records}
    eligible = {
        headword
        for headword in entry_for
        if rank.get(headword, HEADWORD_LIMIT + 1) <= HEADWORD_LIMIT
    }
    split = _splitter(
        language, forms, {record.entry_id: record.frequency_rank for record in records}
    )
    candidates: dict[str, list[tuple[tuple[int, int, int], Sentence, int]]] = (
        defaultdict(list)
    )
    # The export can contain millions of sentences.  IDs, links, CC0 status,
    # and translation text live in a temporary on-disk index; only the bounded
    # candidate lists retain sentence strings in Python memory.
    with (
        tempfile.TemporaryDirectory(prefix="polyglotic-tatoeba-") as temporary,
        closing(sqlite3.connect(Path(temporary) / "pair.sqlite")) as pair,
        pair,
    ):
        pair.executescript("""
                PRAGMA journal_mode = OFF;
                PRAGMA synchronous = OFF;
                CREATE TABLE source_ids (id INTEGER PRIMARY KEY);
                CREATE TABLE target_ids (id INTEGER PRIMARY KEY);
                CREATE TABLE links (source_id INTEGER PRIMARY KEY, target_id INTEGER NOT NULL);
                CREATE TABLE target_text (
                    id INTEGER PRIMARY KEY, text TEXT NOT NULL, author TEXT NOT NULL,
                    licence TEXT NOT NULL);
                CREATE TABLE cc0 (id INTEGER PRIMARY KEY);
            """)
        source_rows: list[tuple[int]] = []
        target_rows: list[tuple[int]] = []
        with (folder / "sentences_detailed.csv").open(
            encoding="utf-8", newline=""
        ) as file:
            for line in file:
                row = line.split("\t", 2)
                if len(row) >= 2 and row[0].isdigit():
                    destination = (
                        source_rows
                        if row[1] == source_language
                        else target_rows
                        if row[1] == target_language
                        else None
                    )
                    if destination is not None:
                        destination.append((int(row[0]),))
                        if len(destination) == INDEX_BATCH_ROWS:
                            table = (
                                "source_ids"
                                if destination is source_rows
                                else "target_ids"
                            )
                            pair.executemany(
                                f"INSERT INTO {table} VALUES (?)", destination
                            )
                            destination.clear()
        pair.executemany("INSERT INTO source_ids VALUES (?)", source_rows)
        pair.executemany("INSERT INTO target_ids VALUES (?)", target_rows)
        pair.execute("CREATE TEMP TABLE raw_links (left_id INTEGER, right_id INTEGER)")
        with (folder / "links.csv").open(encoding="utf-8", newline="") as file:
            rows = (
                (int(row[0]), int(row[1]))
                for line in file
                if len(row := line.split("\t", 2)) >= 2
                if len(row) >= 2 and row[0].isdigit() and row[1].strip().isdigit()
            )
            pair.executemany("INSERT INTO raw_links VALUES (?, ?)", rows)
        pair.execute("""
                INSERT INTO links
                SELECT source_id, MIN(target_id) FROM (
                    SELECT raw_links.left_id AS source_id,
                           raw_links.right_id AS target_id
                    FROM raw_links JOIN source_ids ON source_ids.id = raw_links.left_id
                                   JOIN target_ids ON target_ids.id = raw_links.right_id
                    UNION ALL
                    SELECT raw_links.right_id, raw_links.left_id
                    FROM raw_links JOIN source_ids ON source_ids.id = raw_links.right_id
                                   JOIN target_ids ON target_ids.id = raw_links.left_id
                ) GROUP BY source_id
            """)
        pair.execute("DROP TABLE raw_links")
        with (folder / "sentences_CC0.csv").open(encoding="utf-8", newline="") as file:
            pair.executemany(
                "INSERT OR IGNORE INTO cc0 VALUES (?)",
                (
                    (int(value),)
                    for line in file
                    if (value := line.partition("\t")[0]).isdigit()
                ),
            )

        pair.execute(
            "CREATE TEMP TABLE source_batch (id INTEGER PRIMARY KEY, text TEXT, author TEXT)"
        )

        def keep_batch(rows: list[tuple[int, str, str]]) -> None:
            pair.executemany("INSERT INTO source_batch VALUES (?, ?, ?)", rows)
            for sentence_id, text, author, target_id, is_cc0 in pair.execute("""
                SELECT source_batch.id, source_batch.text, source_batch.author,
                       links.target_id, cc0.id IS NOT NULL
                FROM source_batch JOIN links ON links.source_id = source_batch.id
                LEFT JOIN cc0 ON cc0.id = source_batch.id
            """):
                tokens = split(text)
                length = len(text) if language in {"zh", "ja"} else len(tokens)
                low, high = (
                    (MIN_CJK_CHARACTERS, MAX_CJK_CHARACTERS)
                    if language in {"zh", "ja"}
                    else (MIN_WORD_TOKENS, MAX_WORD_TOKENS)
                )
                if not low <= length <= high:
                    continue
                normalized = {lemmas.get(token, token) for token in tokens}
                for headword in sorted(normalized & eligible):
                    other = normalized - {headword}
                    rarest = max(
                        (rank.get(word, HEADWORD_LIMIT + 1) for word in other),
                        default=0,
                    )
                    kept = candidates[headword]
                    key = (rarest, length, sentence_id)
                    if len(kept) == CANDIDATES_PER_WORD and key >= kept[-1][0]:
                        continue
                    sentence = Sentence(
                        sentence_id,
                        source_language,
                        text,
                        author,
                        LICENCE_CC0 if is_cc0 else LICENCE_CC_BY,
                    )
                    candidate = (key, sentence, target_id)
                    kept.append(candidate)
                    kept.sort(key=lambda item: item[0])
                    if len(kept) > CANDIDATES_PER_WORD:
                        kept.pop()
            pair.execute("DELETE FROM source_batch")
            rows.clear()

        source_batch: list[tuple[int, str, str]] = []
        target_batch: list[tuple[int, str, str, str]] = []
        with (folder / "sentences_detailed.csv").open(
            encoding="utf-8", newline=""
        ) as file:
            for line in file:
                row = line.rstrip("\r\n").split("\t")
                if len(row) < 4 or not row[0].isdigit():
                    continue
                sentence_id = int(row[0])
                if row[1] == target_language:
                    target_batch.append(
                        (
                            sentence_id,
                            row[2],
                            row[3] or TATOEBA_NAME,
                            LICENCE_CC_BY,
                        )
                    )
                    if len(target_batch) == INDEX_BATCH_ROWS:
                        pair.executemany(
                            "INSERT INTO target_text VALUES (?, ?, ?, ?)", target_batch
                        )
                        target_batch.clear()
                    continue
                if row[1] != source_language:
                    continue
                source_batch.append((sentence_id, row[2], row[3]))
                if len(source_batch) == INDEX_BATCH_ROWS:
                    keep_batch(source_batch)
        if source_batch:
            keep_batch(source_batch)
        pair.executemany("INSERT INTO target_text VALUES (?, ?, ?, ?)", target_batch)
        pair.execute(
            "UPDATE target_text SET licence = ? WHERE id IN (SELECT id FROM cc0)",
            (LICENCE_CC0,),
        )
        target_ids = {item[2] for values in candidates.values() for item in values}
        translations = {
            target_id: row
            for target_id in target_ids
            if (
                row := pair.execute(
                    "SELECT text, author, licence FROM target_text WHERE id = ?",
                    (target_id,),
                ).fetchone()
            )
        }
    used: dict[int, int] = defaultdict(int)
    picks: list[Pick] = []
    picked_per_entry: dict[str, int] = defaultdict(int)
    for headword in sorted(candidates, key=lambda word: (rank[word], word)):
        entry_id = entry_for[headword]
        for _, sentence, translation_id in sorted(candidates[headword]):
            if used[sentence.sentence_id] >= MAX_HEADWORDS_PER_SENTENCE:
                continue
            picks.append(
                Pick(
                    entry_id,
                    sentence.text,
                    translations[translation_id][0],
                    sentence.sentence_id,
                    sentence.author or TATOEBA_NAME,
                    sentence.licence,
                    translation_id,
                    translations[translation_id][1],
                    translations[translation_id][2],
                )
            )
            used[sentence.sentence_id] += 1
            picked_per_entry[entry_id] += 1
            if picked_per_entry[entry_id] == EXAMPLES_PER_WORD:
                break
    return picks


def add_to_pack(path: Path, picks: Sequence[Pick]) -> None:
    """Add the optional table without changing the dictionary format."""
    with sqlite3.connect(path) as db:
        db.execute("""CREATE TABLE examples (
            entry_id TEXT NOT NULL, position INTEGER NOT NULL, text TEXT NOT NULL,
            translation TEXT NOT NULL, sentence_id INTEGER NOT NULL,
            author TEXT NOT NULL, licence TEXT NOT NULL,
            translation_sentence_id INTEGER NOT NULL,
            translation_author TEXT NOT NULL, translation_licence TEXT NOT NULL,
            PRIMARY KEY (entry_id, position)) WITHOUT ROWID""")
        positions: dict[str, int] = defaultdict(int)
        rows = []
        for pick in picks:
            rows.append(
                (
                    pick.entry_id,
                    positions[pick.entry_id],
                    pick.text,
                    pick.translation,
                    pick.sentence_id,
                    pick.author,
                    pick.licence,
                    pick.translation_sentence_id,
                    pick.translation_author,
                    pick.translation_licence,
                )
            )
            positions[pick.entry_id] += 1
        db.executemany(
            "INSERT INTO examples VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", rows
        )


def add_to_existing(path: Path, folder: Path, language: str, meanings: str) -> int:
    """Select and append examples to a pack already written by a builder."""
    with sqlite3.connect(path) as db:
        records = [
            EntryRecord(
                entry_id,
                headword,
                traditional,
                reading,
                tuple(glosses.split("\n")) if glosses else (),
                rank,
            )
            for entry_id, headword, traditional, reading, glosses, rank in db.execute(
                "SELECT id, headword, traditional, reading, meanings, frequency_rank FROM entries"
            )
        ]
        ids = {
            number: entry_id
            for number, entry_id in db.execute("SELECT n, id FROM entries")
        }
        forms: dict[str, list[str]] = defaultdict(list)
        for form, number in db.execute(
            "SELECT form, n FROM forms ORDER BY form, position"
        ):
            forms[form].append(ids[number])
        lemmas = dict(db.execute("SELECT form, lemma FROM lemmas"))
    picks = select(folder, language, meanings, records, forms, lemmas)
    add_to_pack(path, picks)
    with sqlite3.connect(path) as db:
        db.executemany(
            "INSERT OR REPLACE INTO info VALUES (?, ?)",
            (
                ("tatoeba_source", f"{TATOEBA_NAME} ({TATOEBA_URL})"),
                ("tatoeba_snapshot", TATOEBA_SNAPSHOT),
                ("tatoeba_licence", LICENCE_CC_BY),
                ("tatoeba_licence_uri", LICENCE_URI),
            ),
        )
    return len(picks)


def _write_benchmark_export(folder: Path, count: int) -> None:
    """Write a synthetic language pair with the same rows the selector reads."""
    with (folder / "sentences_detailed.csv").open("w", encoding="utf-8") as file:
        for number in range(1, count + 1):
            file.write(f"{number}\tspa\testudio palabras comunes hoy\tauthor\t\t\n")
            file.write(
                f"{count + number}\teng\tI study common words today\ttranslator\t\t\n"
            )
    with (folder / "links.csv").open("w", encoding="utf-8") as file:
        file.writelines(
            f"{number}\t{count + number}\n" for number in range(1, count + 1)
        )
    (folder / "sentences_CC0.csv").write_text("", encoding="utf-8")


def _process_peak_megabytes() -> float | None:
    if sys.platform == "win32":
        return None
    import resource

    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    # Linux reports KiB, while macOS and the other BSDs report bytes.
    return peak / (1024 if sys.platform.startswith("linux") else 1024 * 1024)


def benchmark(sentence_count: int) -> tuple[float, float, float | None]:
    """Run the synthetic selector bench; return seconds and peak memory in MiB."""
    if sentence_count < 1:
        raise ValueError("sentence count must be positive")
    with tempfile.TemporaryDirectory(prefix="polyglotic-tatoeba-bench-") as temporary:
        folder = Path(temporary)
        _write_benchmark_export(folder, sentence_count)
        record = EntryRecord("es:estudiar", "estudiar", "", "", (), 1)
        tracemalloc.start()
        started = time.perf_counter()
        select(
            folder,
            "es",
            "en",
            [record],
            {"estudio": [record.entry_id]},
            {"estudio": "estudiar"},
        )
        elapsed = time.perf_counter() - started
        _, python_peak = tracemalloc.get_traced_memory()
        tracemalloc.stop()
    return elapsed, python_peak / (1024 * 1024), _process_peak_megabytes()


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    bench = commands.add_parser("bench", help="benchmark synthetic export selection")
    bench.add_argument("--sentences", type=int, required=True)
    args = parser.parse_args(argv)
    try:
        elapsed, python_peak, process_peak = benchmark(args.sentences)
    except ValueError as error:
        parser.error(str(error))
    print(f"sentences: {args.sentences:,}")
    print(f"seconds: {elapsed:.3f}")
    print(f"tracemalloc peak: {python_peak:.1f} MiB (Python allocations only)")
    if process_peak is None:
        print("process peak: unavailable on this platform")
    else:
        print(f"process peak: {process_peak:.1f} MiB (ru_maxrss)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
