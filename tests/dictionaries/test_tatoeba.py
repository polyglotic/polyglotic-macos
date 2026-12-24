import csv
import os
import sqlite3
import time
import tracemalloc
from collections.abc import Mapping
from contextlib import closing, nullcontext
from functools import partial
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from types import MappingProxyType, SimpleNamespace
from typing import TextIO

import pytest
from pytest import MonkeyPatch
from tests.packs_storage import Bucket, tree_hash
from tests.sqlite_files import MemoryDatabase, disposable_directory
from tests.tools.test_packs import sources
from tests.tools.text_inputs import text_inputs
from tools.dictionaries import packs, tatoeba
from tools.dictionaries.tatoeba import (
    LICENCE_CC0,
    LICENCE_CC_BY,
    LICENCE_URI,
    TATOEBA_SNAPSHOT,
    Pick,
    add_to_existing,
    add_to_pack,
    select,
)
from tools.pytest_budgets_not_judged import budgets_not_judged

from polyglotic_desktop.adapters.pack_downloads import _pack_of
from polyglotic_desktop.adapters.sqlite_dictionary import (
    Example,
    SqliteDictionary,
    write_dictionary,
)
from polyglotic_desktop.ports.dictionary import EntryRecord

FIXTURE = Path(__file__).parent / "fixtures" / "tatoeba"
UNO = EntryRecord("es:uno", "uno", "", "", ("one",), 1)
SCALE_SMALL_SENTENCES = 20_000
SCALE_LARGE_SENTENCES = 80_000
"""Sentence counts: a 4x ratio makes retained-memory growth visible in a fast PR."""
TIME_SENTENCES = 50_000
TIME_LIMIT_SECONDS = 10.0
"""PR timing budget: 50,000 rows must select within 10 seconds on Cloud Linux."""


def _write_export(
    sentences: TextIO, links: TextIO, count: int, *, compact: bool
) -> None:
    # The memory test scales row counts. Keep four source tokens and a
    # distinct translation ID for each row without repeating long fields.
    source = (
        "yo estudio en casa\tA" if compact else "estudio palabras comunes hoy\tauthor"
    )
    target = (
        "I study at home\tB" if compact else "I study common words today\ttranslator"
    )
    for number in range(1, count + 1):
        sentences.write(f"{number}\tspa\t{source}\t\t\n")
        sentences.write(f"{count + number}\teng\t{target}\t\t\n")
        links.write(f"{number}\t{count + number}\n")


def _generated_export(folder: Path, count: int) -> None:
    folder.mkdir()
    with (
        (folder / "sentences_detailed.csv").open("w", encoding="utf-8") as sentences,
        (folder / "links.csv").open("w", encoding="utf-8") as links,
    ):
        _write_export(sentences, links, count, compact=False)
    (folder / "sentences_CC0.csv").write_text("", encoding="utf-8")


def _export_bytes(count: int, *, compact: bool) -> dict[str, bytes]:
    # Build the immutable inputs before measuring the selection's memory.
    with (
        StringIO(newline=os.linesep) as sentences,
        StringIO(newline=os.linesep) as links,
    ):
        _write_export(sentences, links, count, compact=compact)
        return {
            "sentences_detailed.csv": sentences.getvalue().encode(),
            "links.csv": links.getvalue().encode(),
            "sentences_CC0.csv": b"",
        }


def _generated_selection_peak(folder: Path) -> tuple[list[Pick], int, float]:
    record = EntryRecord("es:estudiar", "estudiar", "", "", (), 1)
    tracemalloc.start()
    started = time.monotonic()
    picks = select(
        folder,
        "es",
        "en",
        [record],
        {"estudio": [record.entry_id]},
        {"estudio": "estudiar"},
    )
    elapsed = time.monotonic() - started
    _, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    return picks, peak, elapsed


@pytest.fixture(scope="module")
def export_files() -> Mapping[str, bytes]:
    return MappingProxyType(
        {path.name: path.read_bytes() for path in FIXTURE.glob("*.csv")}
    )


@pytest.fixture(scope="module")
def export_csv(export_files: Mapping[str, bytes]) -> Path:
    """Every pass opens an independent text stream over the fixture bytes."""
    return text_inputs(dict(export_files))


@pytest.fixture
def memory_pair_index(monkeypatch: MonkeyPatch) -> None:
    """Small selectors own one connection per call. Leave the file-backed index
    in place for imports and for the memory and timing budgets."""
    folder = Path("index")
    monkeypatch.setattr(
        tatoeba,
        "tempfile",
        SimpleNamespace(TemporaryDirectory=lambda **kwargs: nullcontext(folder)),
    )
    # The last close discards the database between the two translation directions.
    monkeypatch.setattr(
        tatoeba, "sqlite3", MemoryDatabase().sqlite_for(folder / "pair.sqlite")
    )


@pytest.mark.usefixtures("memory_pair_index")
@pytest.mark.parametrize("ending", [b"\n", b"\r\n", b"\textra\n", b"\textra\r\n"])
def test_select_preserves_both_credits_in_either_direction(
    ending: bytes, export_files: Mapping[str, bytes]
) -> None:
    files = dict(export_files)
    files["sentences_CC0.csv"] = b"".join(
        row + ending for row in files["sentences_CC0.csv"].splitlines()
    )
    export = text_inputs(files)
    chinese = (1, "author-cmn", LICENCE_CC0)
    english = (1001, "translator", LICENCE_CC_BY)
    for language, target, word, source, translation in (
        ("zh", "en", "学习", chinese, english),
        ("en", "zh", "learning", english, chinese),
    ):
        record = EntryRecord(f"{language}:{word}", word, "", "", (), 1)
        [example] = select(
            export, language, target, [record], {word: [record.entry_id]}, {}
        )
        assert (example.sentence_id, example.author, example.licence) == source
        assert (
            example.translation_sentence_id,
            example.translation_author,
            example.translation_licence,
        ) == translation


@pytest.mark.usefixtures("memory_pair_index")
def test_picks_ranked_direct_translations_using_forms_and_lemmas(
    export_csv: Path,
) -> None:
    records = [
        EntryRecord("es:estudiar", "estudiar", "", "", (), 1),
        EntryRecord("es:espanol", "español", "", "", (), 2),
        EntryRecord("es:dia", "día", "", "", (), 3),
    ]
    forms = {"estudio": ["es:estudiar"], "español": ["es:espanol"], "días": ["es:dia"]}
    picks = select(
        export_csv, "es", "en", records, forms, {"estudio": "estudiar", "días": "día"}
    )
    assert picks[0].entry_id == "es:estudiar"
    assert ("es:espanol", 11) in [(p.entry_id, p.sentence_id) for p in picks]
    assert sum(p.sentence_id == 11 for p in picks) == 2
    assert picks[0].translation == "I study Spanish every day"


@pytest.fixture(scope="module")
def without_examples(tmp_path_factory: pytest.TempPathFactory) -> Path:
    path = tmp_path_factory.mktemp("uno") / "without.sqlite"
    write_dictionary(path, {}, [UNO], {"uno": [UNO.entry_id]})
    return path


@pytest.fixture(scope="module")
def uno_image(without_examples: Path) -> bytes:
    return without_examples.read_bytes()


@pytest.fixture
def editable_pack(tmp_path: Path, uno_image: bytes) -> Path:
    # add_to_pack extends a file in place. Keep the original openable for comparison.
    path = tmp_path / "pack.sqlite"
    path.write_bytes(uno_image)
    return path


def test_examples_are_additive_and_indexed(editable_pack: Path) -> None:
    path = editable_pack
    old_size = path.stat().st_size
    old = SqliteDictionary(path)
    assert old.examples(UNO.entry_id) == []
    old.close()
    add_to_pack(
        path,
        [
            Pick(
                UNO.entry_id,
                "Un texto corto.",
                "A short text.",
                7,
                "Ana",
                "CC BY 2.0 FR",
                70,
                "Ben",
                "CC BY 2.0 FR",
            )
        ],
    )
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("PRAGMA index_list(examples)").fetchone() is not None
    new = SqliteDictionary(path)
    assert new.examples(UNO.entry_id) == [
        Example(
            "Un texto corto.",
            "A short text.",
            7,
            "Ana",
            "CC BY 2.0 FR",
            70,
            "Ben",
            "CC BY 2.0 FR",
        )
    ]
    new.close()
    # Tiny SQLite files amplify fixed page overhead; realistic fixture payload stays bounded.
    assert old_size < path.stat().st_size


def test_pack_with_examples_has_unchanged_existing_lookups(
    editable_pack: Path, without_examples: Path
) -> None:
    with_examples = editable_pack
    add_to_pack(
        with_examples,
        [
            Pick(
                UNO.entry_id,
                "Uno es suficiente.",
                "One is enough.",
                8,
                "A",
                LICENCE_CC0,
                80,
                "B",
                LICENCE_CC_BY,
            )
        ],
    )
    old = SqliteDictionary(without_examples)
    new = SqliteDictionary(with_examples)
    assert new.records("uno") == old.records("uno")
    assert new.record(UNO.entry_id) == old.record(UNO.entry_id)
    new.close()
    old.close()


def test_pack_without_examples_returns_no_examples(without_examples: Path) -> None:
    dictionary = SqliteDictionary(without_examples)
    assert dictionary.examples(UNO.entry_id) == []
    dictionary.close()


def test_built_fixture_pack_carries_notice_and_complete_credits(
    tmp_path: Path, export_csv: Path
) -> None:
    path = tmp_path / "pack.sqlite"
    record = EntryRecord("es:estudiar", "estudiar", "", "", ("study",), 1)
    write_dictionary(
        path,
        {},
        [record],
        {"estudio": [record.entry_id]},
        lemmas={"estudio": "estudiar"},
    )
    assert add_to_existing(path, export_csv, "es", "en")
    with closing(sqlite3.connect(path)) as db:
        notice = dict(
            db.execute("SELECT key, value FROM info WHERE key LIKE 'tatoeba_%'")
        )
        stored = db.execute(
            "SELECT text, author, licence, translation_author, translation_licence "
            "FROM examples ORDER BY position"
        ).fetchall()
    assert notice == {
        "tatoeba_licence": LICENCE_CC_BY,
        "tatoeba_licence_uri": LICENCE_URI,
        "tatoeba_snapshot": TATOEBA_SNAPSHOT,
        "tatoeba_source": "Tatoeba (https://tatoeba.org/)",
    }
    assert stored
    assert all(
        author and translation_author for _, author, _, translation_author, _ in stored
    )
    assert all(
        licence in {LICENCE_CC_BY, LICENCE_CC0}
        and translation_licence in {LICENCE_CC_BY, LICENCE_CC0}
        for _, _, licence, _, translation_licence in stored
    )
    export_text = {
        row[0]: row[2]
        for line in (export_csv / "sentences_detailed.csv")
        .read_text(encoding="utf-8")
        .splitlines()
        if len(row := line.split("\t")) >= 3
    }
    dictionary = SqliteDictionary(path)
    examples = dictionary.examples(record.entry_id)
    dictionary.close()
    assert examples
    assert examples[0].text == export_text[str(examples[0].sentence_id)]
    assert examples[0].translation_author
    assert examples[0].translation_licence in {LICENCE_CC_BY, LICENCE_CC0}


@pytest.mark.usefixtures("memory_pair_index")
def test_missing_export_authors_use_tatoeba_credit() -> None:
    files = _export_bytes(3, compact=False)
    files["sentences_detailed.csv"] = (
        files["sentences_detailed.csv"]
        .replace(b"\tauthor\t", b"\t\t")
        .replace(b"\ttranslator\t", b"\t\t")
    )
    picks, _, _ = _generated_selection_peak(text_inputs(files))
    assert picks
    assert all(pick.author == "Tatoeba" for pick in picks)
    assert all(pick.translation_author == "Tatoeba" for pick in picks)


@pytest.mark.timing
def test_select_50000_sentences_is_fast(tmp_path: Path) -> None:
    _generated_export(tmp_path / "export", TIME_SENTENCES)
    picks, peak, elapsed = _generated_selection_peak(tmp_path / "export")
    assert [pick.sentence_id for pick in picks] == [1, 2, 3]
    if not budgets_not_judged():
        assert elapsed <= TIME_LIMIT_SECONDS
    assert peak > 0


def test_source_language_size_does_not_scale_peak_memory() -> None:
    # Keep select's real file-backed pair index. Only its scratch parent changes.
    with (
        disposable_directory(expected_bytes=16 * 1024**2) as folder,
        MonkeyPatch.context() as patch,
    ):
        patch.setattr(
            tatoeba,
            "tempfile",
            SimpleNamespace(TemporaryDirectory=partial(TemporaryDirectory, dir=folder)),
        )
        small_picks, small_peak, _ = _generated_selection_peak(
            text_inputs(_export_bytes(SCALE_SMALL_SENTENCES, compact=True))
        )
        large_picks, large_peak, _ = _generated_selection_peak(
            text_inputs(_export_bytes(SCALE_LARGE_SENTENCES, compact=True))
        )
    for picks in (small_picks, large_picks):
        assert [pick.sentence_id for pick in picks] == [1, 2, 3]
    assert large_peak <= small_peak * 1.3


@pytest.mark.timing
def test_100000_entry_example_lookup_p99_is_under_two_ms(tmp_path: Path) -> None:
    path = tmp_path / "budget.sqlite"
    # Only the measured lookups need a real file. Write the finished index once.
    with closing(sqlite3.connect(":memory:")) as db:
        db.execute(
            "CREATE TABLE info (key TEXT PRIMARY KEY, value TEXT NOT NULL) WITHOUT ROWID"
        )
        db.execute("INSERT INTO info VALUES ('format', '1')")
        db.execute(
            "CREATE TABLE examples (entry_id TEXT NOT NULL, position INTEGER NOT NULL, text TEXT NOT NULL, translation TEXT NOT NULL, sentence_id INTEGER NOT NULL, author TEXT NOT NULL, licence TEXT NOT NULL, translation_sentence_id INTEGER NOT NULL, translation_author TEXT NOT NULL, translation_licence TEXT NOT NULL, PRIMARY KEY(entry_id, position)) WITHOUT ROWID"
        )
        db.executemany(
            "INSERT INTO examples VALUES (?, 0, 'text', 'translation', ?, 'author', 'CC0 1.0', ?, 'translator', 'CC BY 2.0 FR')",
            ((f"e:{i}", i, i + 100_000) for i in range(100_000)),
        )
        db.commit()
        path.write_bytes(db.serialize())
    dictionary = SqliteDictionary(path)
    timings = []
    for i in range(1000):
        started = time.perf_counter_ns()
        assert dictionary.examples(f"e:{i * 97 % 100_000}")
        timings.append((time.perf_counter_ns() - started) / 1_000_000)
    dictionary.close()
    if not budgets_not_judged():
        assert sorted(timings)[989] <= 2.0


def _export_rows(
    export_csv: Path,
) -> tuple[dict[int, tuple[str, str]], set[int], set[tuple[int, int]]]:
    """The fixture export as Tatoeba publishes it: sentence id to (text,
    author), the CC0 ids, and the linked pairs - read here from the CSVs,
    not through tatoeba.py."""
    with (export_csv / "sentences_detailed.csv").open(encoding="utf-8") as file:
        sentences = {
            int(row[0]): (row[2], row[3])
            for row in csv.reader(file, delimiter="\t", quoting=csv.QUOTE_NONE)
        }
    cc0 = {
        int(line)
        for line in (export_csv / "sentences_CC0.csv").read_text("utf-8").split()
    }
    with (export_csv / "links.csv").open(encoding="utf-8") as file:
        links = {
            (int(a), int(b))
            for a, b in csv.reader(file, delimiter="\t", quoting=csv.QUOTE_NONE)
        }
    return sentences, cc0, links


@pytest.fixture(scope="module")
def spanish_packs(tmp_path_factory: pytest.TempPathFactory, export_csv: Path) -> Bucket:
    """The Spanish fixture pack, built as `packs.py --tatoeba-export` builds a
    released one (the fixture sources of tests/tools/test_packs.py), with
    examples and without; one registry, so both carry the same IDs."""
    root = tmp_path_factory.mktemp("spanish")
    paths = sources(root / "upstream", "es")
    with MonkeyPatch.context() as patch:
        patch.setattr(packs, "REGISTRY", root / "registry")
        packs.REGISTRY.mkdir()
        for name, export in (("with", export_csv), ("without", None)):
            out = root / name
            out.mkdir()
            packs.build(packs.PACKS["es"], paths, out, None, export)
    return Bucket(root, tree_hash(root))


@pytest.mark.row(36)
def test_examples_carry_their_credit_and_licence_into_the_pack(
    spanish_packs: Bucket,
    export_csv: Path,
) -> None:
    out = spanish_packs.unchanged() / "with"
    path = out / "wiktes.sqlite"
    assert _pack_of(path) is not None
    sentences, cc0, links = _export_rows(export_csv)
    assert len(sentences) == 50

    def licence(sentence_id: int) -> str:
        return "CC0 1.0" if sentence_id in cc0 else "CC BY 2.0 FR"

    dictionary = SqliteDictionary(path)
    try:
        casa = dictionary.records("casa")[0]
        examples = dictionary.examples(casa.entry_id)
    finally:
        dictionary.close()
    assert examples
    for example in examples:
        text, author = sentences[example.sentence_id]
        translation, translation_author = sentences[example.translation_sentence_id]
        pair = (example.sentence_id, example.translation_sentence_id)
        assert pair in links or pair[::-1] in links  # a link goes both ways
        assert example.text == text
        assert example.translation == translation
        assert example.author == (author or "Tatoeba") != ""
        assert example.translation_author == (translation_author or "Tatoeba") != ""
        assert example.licence == licence(example.sentence_id)
        assert example.translation_licence == licence(example.translation_sentence_id)
    with closing(sqlite3.connect(path)) as db:
        notice = dict(db.execute("SELECT key, value FROM info"))
    assert notice["tatoeba_source"] == "Tatoeba (https://tatoeba.org/)"
    assert (
        notice["tatoeba_licence_uri"]
        == "https://creativecommons.org/licenses/by/2.0/fr/"
    )
    credits = (out / "wiktes.CREDITS.md").read_text(encoding="utf-8")
    assert "Tatoeba (https://tatoeba.org/)" in credits
    assert "https://creativecommons.org/licenses/by/2.0/fr/" in credits


def test_a_pack_without_examples_still_opens(
    spanish_packs: Bucket,
) -> None:
    root = spanish_packs.unchanged()
    path = root / "without" / "wiktes.sqlite"
    assert _pack_of(path) is not None
    with closing(sqlite3.connect(path)) as db:
        assert not db.execute(
            "SELECT 1 FROM sqlite_master WHERE name = 'examples'"
        ).fetchone()
    old = SqliteDictionary(path)
    new = SqliteDictionary(root / "with" / "wiktes.sqlite")
    try:
        casa = old.records("casa")[0]
        assert old.examples(casa.entry_id) == []
        assert new.examples(casa.entry_id)
        for word in ("casa", "saber", "hacer"):
            assert old.records(word)
            assert old.records(word) == new.records(word)
    finally:
        new.close()
        old.close()
