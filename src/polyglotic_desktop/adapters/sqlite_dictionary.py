"""The dictionary files: one SQLite file per dictionary (why: decision 0009).

`SqliteDictionary` reads one for core (the `DictionaryFile` port), and
`GuardedDictionary` reads the learner's without ever stopping the app
(polyglotic-hq 199); `write_dictionary` writes one, for
`tools/dictionaries`. They live here so the format has one owner. The files are plain, unlocked SQLite, as the
sources' share-alike licences require: anyone can open them.

Tables:
- `info`: the dictionary's name, format version, sources and their versions,
  and what its frequency ranks mean (`RANKS`).
- `entries`: one row per entry - entry ID, headword, traditional form,
  reading as the source gives it, meanings (one per line), frequency rank,
  levels (`scheme:level` pairs, space-separated).
- `forms`: written form -> entries, in order (everyday reading first).
- `meaning_words`: English word -> the entries whose meanings use it, as
  entry numbers packed 4 bytes each (little-endian), commonest first
  (reverse lookup; Chinese only). Packed, CC-CEDICT's 727,000 pairs take
  about 3MB; one row per pair took 8MB more.
- `lemmas`: inflected form -> its headword (English only).
- `merged`: old entry ID -> the entry ID it was merged into (decision 0007).
- `form_readings`: written form -> how that form itself is said, where the
  dictionary marks it apart from its entries' headwords (Russian's stress:
  "руку" is "ру́ку"). Added in format 1 (polyglotic-hq 298): an older app
  ignores it, and a file without it has no form readings.
- `sense_classes`: reviewed class masks by entry number and gloss ordinal.
  Optional and versioned separately within format 1.
- `sense_prefixes`: lengths of redundant labels in the legacy gloss text,
  for display alongside the optional typed classes.
- `sense_dialects`: optional dialect codes by entry number and gloss ordinal
  (e.g. Arabic dialects "arz", "ajp"). Older apps ignore it.
- `entry_genders`: optional grammatical gender bitmask by entry number.
  Omitted for ungendered packs; older packs lack it and older apps ignore it.
- `examples`: optional Tatoeba sentences, indexed by entry ID. Older packs
  have none and older apps ignore the additive table.
"""

from __future__ import annotations

import logging
import sqlite3
import sys
import threading
from array import array
from collections.abc import Callable, Iterable, Mapping, Sequence
from pathlib import Path

from polyglotic_desktop.adapters.read_connections import ReadConnections, reads
from polyglotic_desktop.adapters.sqlite_dictionary_queries import (
    ALL_CLASSES as _ALL_CLASSES,
)
from polyglotic_desktop.adapters.sqlite_dictionary_queries import (
    ALL_GENDERS as _ALL_GENDERS,
)
from polyglotic_desktop.adapters.sqlite_dictionary_queries import (
    CLASS_BITS as _CLASS_BITS,
)
from polyglotic_desktop.adapters.sqlite_dictionary_queries import (
    GENDER_BITS as _GENDER_BITS,
)
from polyglotic_desktop.adapters.sqlite_dictionary_queries import (
    READ_MMAP_BYTES,
    build_entry_queries,
)
from polyglotic_desktop.adapters.sqlite_dictionary_queries import (
    entry_record as _record,
)
from polyglotic_desktop.ports.dictionary import DictionaryProblem, EntryRecord, Example

log = logging.getLogger(__name__)

FORMAT = "1"

RANKS = "1"
"""What a file's frequency ranks mean, as its `info` says it under "ranks"
(decision 0120): each entry's `frequency_rank` is its word's place, 1 the
commonest, by the lists `info` names under "frequency_source" - a
headword's entries share one rank, so a rank is a word; an inflected form
counts for its lemma's entry; None where the lists never met the word (a
name, a rare word). "ranked_entries" says how many entries have one. A file
without "ranks" (built before polyglotic-hq 325) has ranks if any entry has
one, and a basic pack's then counted entries, not words."""

SCHEMA = """
CREATE TABLE info (key TEXT PRIMARY KEY, value TEXT NOT NULL) WITHOUT ROWID;
CREATE TABLE entries (
    n INTEGER PRIMARY KEY,
    id TEXT NOT NULL UNIQUE,
    headword TEXT NOT NULL,
    traditional TEXT NOT NULL,
    reading TEXT NOT NULL,
    meanings TEXT NOT NULL,
    frequency_rank INTEGER,
    levels TEXT NOT NULL
);
CREATE TABLE forms (
    form TEXT NOT NULL, position INTEGER NOT NULL, n INTEGER NOT NULL,
    PRIMARY KEY (form, position)
) WITHOUT ROWID;
CREATE TABLE meaning_words (word TEXT PRIMARY KEY, entries BLOB NOT NULL) WITHOUT ROWID;
CREATE TABLE lemmas (form TEXT PRIMARY KEY, lemma TEXT NOT NULL) WITHOUT ROWID;
CREATE TABLE merged (old_id TEXT PRIMARY KEY, id TEXT NOT NULL) WITHOUT ROWID;
CREATE TABLE form_readings (form TEXT PRIMARY KEY, reading TEXT NOT NULL) WITHOUT ROWID;
"""

SENSE_CLASSES_VERSION = "1"
_SENSE_CLASSES_SCHEMA = f"""
CREATE TABLE sense_classes (
    n INTEGER NOT NULL REFERENCES entries(n),
    ordinal INTEGER NOT NULL CHECK (ordinal >= 0),
    classes INTEGER NOT NULL CHECK (classes BETWEEN 0 AND {_ALL_CLASSES}),
    PRIMARY KEY (n, ordinal)
) WITHOUT ROWID
"""
_SENSE_PREFIXES_SCHEMA = """
CREATE TABLE sense_prefixes (
    n INTEGER NOT NULL,
    ordinal INTEGER NOT NULL,
    length INTEGER NOT NULL CHECK (length > 0),
    PRIMARY KEY (n, ordinal),
    FOREIGN KEY (n, ordinal) REFERENCES sense_classes(n, ordinal)
) WITHOUT ROWID
"""
_SENSE_DIALECTS_SCHEMA = """
CREATE TABLE sense_dialects (
    n INTEGER NOT NULL REFERENCES entries(n),
    ordinal INTEGER NOT NULL CHECK (ordinal >= 0),
    dialect TEXT NOT NULL CHECK (dialect <> ''),
    PRIMARY KEY (n, ordinal)
) WITHOUT ROWID
"""
_ENTRY_GENDERS_SCHEMA = f"""
CREATE TABLE entry_genders (
    n INTEGER PRIMARY KEY REFERENCES entries(n),
    genders INTEGER NOT NULL CHECK (genders BETWEEN 1 AND {_ALL_GENDERS})
) WITHOUT ROWID
"""
_QUERY_CHUNK = 500  # parameters per query, within SQLite's variable limit

_OWN_FIRST = (
    "entries e JOIN forms f ON f.form = e.headword AND f.n = e.n AND f.position = 0"
)
"""The entries that are the first for their own headword: the one a
caption counts the word for (`records(headword)[0]`)."""


def _pack(numbers: list[int]) -> bytes:
    packed = array("I", numbers)  # 4 bytes on every platform we build for
    if sys.byteorder == "big":
        packed.byteswap()
    return packed.tobytes()


def _unpack(data: bytes) -> list[int]:
    packed = array("I")
    packed.frombytes(data)
    if sys.byteorder == "big":
        packed.byteswap()
    return packed.tolist()


class DictionaryFormatError(Exception):
    """The file isn't a dictionary file this app version can read."""


class DictionaryDamaged(DictionaryFormatError):
    """The file isn't readable as SQLite: cut off, overwritten, or not a
    dictionary file at all."""


class SqliteDictionary:
    """One dictionary file, opened read-only. Safe to open on a background
    thread and use from several at once: each thread reads through a
    connection of its own - two threads sharing one got each other's rows
    (polyglotic-hq 220: 8,578 wrong answers in 40,000 reads, as the read
    ahead and the interface thread read at the start) - and `close`, from
    any thread, never closes one under a query (`ReadConnections`;
    polyglotic-hq 995: a replaced pack closed under a read ended the app)."""

    def __init__(self, path: Path, *, traditional_glosses: bool = False) -> None:
        if not path.is_file():
            raise FileNotFoundError(path)
        self._connections = ReadConnections(
            f"{path.resolve().as_uri()}?mode=ro&immutable=1",
            mmap_bytes=READ_MMAP_BYTES,
        )
        with self._connections.reading():
            self._read_info(path, traditional_glosses)

    def metadata(self, key: str) -> str | None:
        """An optional declarative value from the already-read ``info`` table."""
        return self.info.get(key)

    def _read_info(self, path: Path, traditional_glosses: bool) -> None:
        try:
            self.info = dict(self._db.execute("SELECT key, value FROM info"))
        except sqlite3.DatabaseError as e:
            self.close()
            raise DictionaryDamaged(f"{path.name}: {e}") from e
        if self.info.get("format") != FORMAT:
            self.close()
            raise DictionaryFormatError(
                f"{path.name}: format {self.info.get('format')!r}, expected {FORMAT!r}"
            )
        tables = {
            name
            for (name,) in self._db.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )
        }
        self._has_lemmas = "lemmas" in tables and bool(
            self._db.execute("SELECT 1 FROM lemmas LIMIT 1").fetchone()
        )
        self._form_readings = "form_readings" in tables and bool(
            self._db.execute("SELECT 1 FROM form_readings LIMIT 1").fetchone()
        )  # a file written before 298 hasn't the table
        self._traditional_glosses = (
            traditional_glosses
            and "traditional_meanings" in tables
            and bool(
                self._db.execute(
                    "SELECT 1 FROM traditional_meanings LIMIT 1"
                ).fetchone()
            )
        )
        self._sense_dialects = False
        if "sense_dialects" in tables:
            try:
                found_dialect = self._db.execute(
                    "SELECT n, ordinal, dialect FROM sense_dialects LIMIT 1"
                ).fetchone()
            except sqlite3.DatabaseError:
                pass
            else:
                self._sense_dialects = found_dialect is not None
        self._entry_genders = False
        if "entry_genders" in tables:
            try:
                found_gender = self._db.execute(
                    "SELECT n, genders FROM entry_genders LIMIT 1"
                ).fetchone()
            except sqlite3.DatabaseError:
                pass
            else:
                self._entry_genders = found_gender is not None
        self._examples = "examples" in tables and {
            "entry_id",
            "position",
            "text",
            "translation",
            "sentence_id",
            "author",
            "licence",
            "translation_sentence_id",
            "translation_author",
            "translation_licence",
        } <= {row[1] for row in self._db.execute("PRAGMA table_info(examples)")}
        self._sense_classes = False
        self._sense_prefixes = False
        if (
            self.info.get("sense_classes_version") == SENSE_CLASSES_VERSION
            and "sense_classes" in tables
        ):
            try:
                found = self._db.execute(
                    "SELECT n, ordinal, classes FROM sense_classes LIMIT 1"
                ).fetchone()
            except sqlite3.DatabaseError:
                pass  # the optional extension cannot invalidate the base dictionary
            else:
                self._sense_classes = found is not None
                if self._sense_classes and "sense_prefixes" in tables:
                    try:
                        found_prefix = self._db.execute(
                            "SELECT n, ordinal, length FROM sense_prefixes LIMIT 1"
                        ).fetchone()
                    except sqlite3.DatabaseError:
                        pass
                    else:
                        self._sense_prefixes = found_prefix is not None
        self._queries = build_entry_queries(
            traditional_glosses=self._traditional_glosses,
            sense_classes=self._sense_classes,
            sense_prefixes=self._sense_prefixes,
            sense_dialects=self._sense_dialects,
            entry_genders=self._entry_genders,
        )

    @property
    def has_sense_classes(self) -> bool:
        return self._sense_classes

    @property
    def _db(self) -> sqlite3.Connection:
        """This thread's connection, in a `reads` method."""
        return self._connections.current()

    def close(self) -> None:
        self._connections.close()

    @reads
    def headwords(self) -> Iterable[str]:
        return [
            form
            for (form,) in self._db.execute("SELECT form FROM forms WHERE position = 0")
        ]

    @reads
    def frequency_ranks(self) -> Mapping[str, int]:
        ranks = dict(
            self._db.execute(
                "SELECT n, frequency_rank FROM entries WHERE frequency_rank IS NOT NULL"
            )
        )
        if not ranks:
            return {}
        out: dict[str, int] = {}
        for form, n in self._db.execute("SELECT form, n FROM forms"):
            rank = ranks.get(n)
            if rank is not None:
                prev = out.get(form)
                if prev is None or rank < prev:
                    out[form] = rank
        return out

    @reads
    def records(self, word: str) -> Sequence[EntryRecord]:
        return [
            _record(*row) for row in self._db.execute(self._queries.by_form, (word,))
        ]

    @reads
    def records_by_meaning(
        self, english_word: str, limit: int
    ) -> Sequence[EntryRecord]:
        row = self._db.execute(
            "SELECT entries FROM meaning_words WHERE word = ?", (english_word,)
        ).fetchone()
        if row is None:
            return []
        numbers = _unpack(row[0])[:limit]
        found: dict[int, EntryRecord] = {}
        for start in range(0, len(numbers), _QUERY_CHUNK):
            chunk = numbers[start : start + _QUERY_CHUNK]
            marks = ", ".join("?" * len(chunk))
            query = (
                f"SELECT e.n, {self._queries.select} FROM {self._queries.from_clause} "
                f"WHERE e.n IN ({marks})"
            )
            for n, *rest in self._db.execute(query, chunk):
                found[n] = _record(*rest)
        return [found[n] for n in numbers if n in found]

    def lemma(self, word: str) -> str | None:
        if not self._has_lemmas:
            if self._connections.closed:
                raise sqlite3.ProgrammingError("Cannot operate on a closed database.")
            return None
        return self._lemma(word)

    @reads
    def _lemma(self, word: str) -> str | None:
        row = self._db.execute(
            "SELECT lemma FROM lemmas WHERE form = ?", (word,)
        ).fetchone()
        return row[0] if row else None

    def form_reading(self, word: str) -> str:
        if not self._form_readings:
            if self._connections.closed:
                raise sqlite3.ProgrammingError("Cannot operate on a closed database.")
            return ""
        return self._form_reading(word)

    @reads
    def _form_reading(self, word: str) -> str:
        row = self._db.execute(
            "SELECT reading FROM form_readings WHERE form = ?", (word,)
        ).fetchone()
        return str(row[0]) if row else ""

    @reads
    def examples(self, entry_id: str) -> Sequence[Example]:
        """The entry's credited examples, or none for an older pack."""
        if not self._examples:
            return []
        return [
            Example(*row)
            for row in self._db.execute(
                "SELECT text, translation, sentence_id, author, licence, "
                "translation_sentence_id, translation_author, translation_licence "
                "FROM examples WHERE entry_id = ? ORDER BY position",
                (entry_id,),
            )
        ]

    @reads
    def record(self, entry_id: str) -> EntryRecord | None:
        row = self._db.execute(self._queries.by_id, (entry_id,)).fetchone()
        if row is None:
            merged = self._db.execute(
                "SELECT id FROM merged WHERE old_id = ?", (entry_id,)
            ).fetchone()
            if merged:
                row = self._db.execute(self._queries.by_id, (merged[0],)).fetchone()
        return _record(*row) if row else None

    @reads
    def merged_ids(self) -> Sequence[str]:
        return [old for (old,) in self._db.execute("SELECT old_id FROM merged")]

    @reads
    def words_ranked(self, last: int) -> Sequence[int]:
        return [
            rank
            for (rank,) in self._db.execute(
                "SELECT DISTINCT frequency_rank FROM entries "
                "WHERE frequency_rank <= ? ORDER BY frequency_rank",
                (last,),
            )
        ]

    @reads
    def headwords_ranked(self, after: int, limit: int) -> Sequence[tuple[str, int]]:
        return list(
            self._db.execute(
                f"SELECT e.headword, e.frequency_rank FROM {_OWN_FIRST} "
                "WHERE e.frequency_rank > ? ORDER BY e.frequency_rank, e.n LIMIT ?",
                (after, limit),
            )
        )

    @reads
    def headwords_at_levels(self, scheme: str) -> Sequence[tuple[str, int, int | None]]:
        prefix = f"{scheme}:"
        found = []
        for headword, levels, rank in self._db.execute(
            f"SELECT e.headword, e.levels, e.frequency_rank FROM {_OWN_FIRST} "
            "WHERE instr(e.levels, ?) > 0",
            (prefix,),
        ):
            for pair in levels.split():
                if pair.startswith(prefix):
                    found.append((headword, int(pair.removeprefix(prefix)), rank))
        return found

    @reads
    def words_at_levels(self, scheme: str) -> Mapping[int, int]:
        prefix = f"{scheme}:"
        headwords: dict[int, set[str]] = {}
        for headword, levels in self._db.execute(
            "SELECT headword, levels FROM entries WHERE instr(levels, ?) > 0",
            (prefix,),
        ):
            for pair in levels.split():
                if pair.startswith(prefix):
                    level = int(pair.removeprefix(prefix))
                    headwords.setdefault(level, set()).add(headword)
        return {level: len(found) for level, found in sorted(headwords.items())}


class GuardedDictionary:
    """The learner's dictionary file, which never stops the app (a
    `DictionaryFile`; polyglotic-hq 199). A file that can't be opened -
    missing, cut off, the wrong format, unreadable - leaves the dictionary
    *out*: every query answers nothing (no entries, no forms), so captions
    run without word marks or counting, and lookups say why (`problem`).

    A file that opens but fails a query later - a page in the middle that
    can't be read - goes out then, for the rest of the session: a damaged
    file's other answers can't be trusted either (a word split on half its
    words would count the wrong words), and every later query would fail
    the same way. `on_problem` hears of it once, on the thread whose query
    failed. The reason is logged once, content-free: the file's name, the
    problem and the error's type - never per lookup."""

    def __init__(self, path: Path) -> None:
        self.name = path.name
        self.problem: DictionaryProblem | None = None
        self.on_problem: Callable[[DictionaryProblem], None] | None = None
        """Told once when the dictionary goes out after it opened (`main`:
        the learning tools' `dictionary_out`). From any thread."""
        self._file: SqliteDictionary | None = None
        self._going_out = threading.Lock()
        try:
            self._file = SqliteDictionary(path)
        except FileNotFoundError as e:
            self._out(DictionaryProblem.MISSING, e)
        except DictionaryDamaged as e:
            self._out(DictionaryProblem.DAMAGED, e)
        except DictionaryFormatError as e:
            self._out(DictionaryProblem.WRONG_FORMAT, e)
        except (OSError, sqlite3.Error) as e:  # sqlite3: "unable to open"
            self._out(DictionaryProblem.UNREADABLE, e)

    def _out(self, problem: DictionaryProblem, error: Exception) -> None:
        with self._going_out:  # two threads' failing queries: told once
            if self.problem is not None:
                return
            self.problem = problem
        log.warning(
            "Dictionary %s left out: %s (%s)",
            self.name,
            problem.value,
            type(error).__name__,
        )
        if self.on_problem is not None:
            self.on_problem(problem)

    def _ask[T](self, query: Callable[[SqliteDictionary], T], nothing: T) -> T:
        """`query`'s answer from the file - `nothing` while it's out, or if
        the file fails it (then it's out)."""
        if self._file is None or self.problem is not None:
            return nothing
        try:
            return query(self._file)
        except (sqlite3.Error, ValueError) as e:  # ValueError: a garbled row
            self._out(DictionaryProblem.DAMAGED, e)
            return nothing

    def close(self) -> None:
        if self._file is not None:
            self._file.close()

    @property
    def has_sense_classes(self) -> bool:
        return self._ask(lambda file: file.has_sense_classes, False)

    def headwords(self) -> Iterable[str]:
        return self._ask(lambda file: file.headwords(), [])

    def frequency_ranks(self) -> Mapping[str, int]:
        return self._ask(lambda file: file.frequency_ranks(), {})

    def records(self, word: str) -> Sequence[EntryRecord]:
        return self._ask(lambda file: file.records(word), [])

    def records_by_meaning(
        self, english_word: str, limit: int
    ) -> Sequence[EntryRecord]:
        return self._ask(lambda file: file.records_by_meaning(english_word, limit), [])

    def lemma(self, word: str) -> str | None:
        return self._ask(lambda file: file.lemma(word), None)

    def form_reading(self, word: str) -> str:
        return self._ask(lambda file: file.form_reading(word), "")

    def examples(self, entry_id: str) -> Sequence[Example]:
        return self._ask(lambda file: file.examples(entry_id), ())

    def record(self, entry_id: str) -> EntryRecord | None:
        return self._ask(lambda file: file.record(entry_id), None)

    def merged_ids(self) -> Sequence[str]:
        return self._ask(lambda file: file.merged_ids(), [])

    def words_ranked(self, last: int) -> Sequence[int]:
        return self._ask(lambda file: file.words_ranked(last), [])

    def headwords_ranked(self, after: int, limit: int) -> Sequence[tuple[str, int]]:
        return self._ask(lambda file: file.headwords_ranked(after, limit), [])

    def headwords_at_levels(self, scheme: str) -> Sequence[tuple[str, int, int | None]]:
        return self._ask(lambda file: file.headwords_at_levels(scheme), [])

    def words_at_levels(self, scheme: str) -> Mapping[int, int]:
        return self._ask(lambda file: file.words_at_levels(scheme), {})


def _validate_dictionary(
    records: Sequence[EntryRecord],
    traditional_glosses: Mapping[str, Sequence[str]] | None,
) -> tuple[bool, bool, bool, bool]:
    with_sense_classes = with_prefixes = with_dialects = with_genders = False
    for record in records:
        if any("\n" in meaning for meaning in record.meanings):
            raise ValueError(f"{record.entry_id}: a meaning with a line break")
        if record.sense_classes:
            with_sense_classes = True
            if len(record.sense_classes) != len(record.meanings):
                raise ValueError(
                    f"{record.entry_id}: classes must follow the stored glosses"
                )
            if any(
                cls not in _CLASS_BITS
                for labels in record.sense_classes
                for cls in labels or ()
            ):
                raise ValueError(f"{record.entry_id}: invalid sense class")
        if record.sense_prefixes:
            with_prefixes = True
            if (
                len(record.sense_prefixes) != len(record.meanings)
                or not record.sense_classes
                or any(
                    prefix and (labels is None or not 0 < prefix < len(gloss))
                    for prefix, gloss, labels in zip(
                        record.sense_prefixes,
                        record.meanings,
                        record.sense_classes,
                        strict=True,
                    )
                )
            ):
                raise ValueError(f"{record.entry_id}: invalid legacy sense prefix")
        if record.sense_dialects:
            if len(record.sense_dialects) != len(record.meanings):
                raise ValueError(
                    f"{record.entry_id}: dialects must follow the stored glosses"
                )
            with_dialects |= any(record.sense_dialects)
        if record.genders:
            if any(gender not in _GENDER_BITS for gender in record.genders):
                raise ValueError(f"{record.entry_id}: invalid gender")
            with_genders = True
    if traditional_glosses:
        base = {record.entry_id: record.meanings for record in records}
        for entry_id, glosses in traditional_glosses.items():
            if (
                entry_id not in base
                or [len(gloss) for gloss in glosses]
                != [len(gloss) for gloss in base[entry_id]]
                or any("\n" in gloss for gloss in glosses)
            ):
                raise ValueError(f"{entry_id}: invalid Traditional glosses")
    return with_sense_classes, with_prefixes, with_dialects, with_genders


def _write_extensions(
    db: sqlite3.Connection,
    records: Sequence[EntryRecord],
    number: Mapping[str, int],
    extensions: tuple[bool, bool, bool],
) -> None:
    fields = ("sense_classes", "sense_prefixes", "sense_dialects")
    conversions = (
        lambda labels: sum(_CLASS_BITS[cls] for cls in set(labels)),
        lambda prefix: prefix,
        lambda dialect: dialect,
    )
    for enabled, field, convert in zip(extensions, fields, conversions, strict=True):
        if enabled:
            rows = (
                (number[record.entry_id], ordinal, convert(value))
                for record in records
                for ordinal, value in enumerate(getattr(record, field))
                if value is not None and (field == "sense_classes" or value)
            )
            db.executemany(f"INSERT INTO {field} VALUES (?, ?, ?)", rows)


def write_dictionary(
    path: Path,
    info: Mapping[str, str],
    records: Sequence[EntryRecord],
    forms: Mapping[str, Sequence[str]],
    meaning_words: Mapping[str, Iterable[str]] | None = None,
    lemmas: Mapping[str, str] | None = None,
    merged: Mapping[str, str] | None = None,
    form_readings: Mapping[str, str] | None = None,
    *,
    with_sense_classes: bool = False,
    traditional_glosses: Mapping[str, Sequence[str]] | None = None,
) -> None:
    """Writes a new dictionary file at `path` (replacing any). `forms` maps
    each written form to entry IDs in order; `meaning_words` maps English
    words to entry IDs (stored commonest first); `merged` maps old entry IDs
    to current ones; `form_readings` maps written forms to how each is
    said."""
    detected = _validate_dictionary(records, traditional_glosses)
    extensions = (with_sense_classes or detected[0], detected[1], detected[2])
    with_genders = detected[3]
    path.unlink(missing_ok=True)
    db = sqlite3.connect(path)
    try:
        # In-memory rollback journal and no fsync avoid per-DDL journal churn.
        db.execute("PRAGMA journal_mode = MEMORY")
        db.execute("PRAGMA synchronous = OFF")
        db.execute("PRAGMA foreign_keys = ON")
        db.execute("BEGIN")
        for statement in filter(None, map(str.strip, SCHEMA.split(";"))):
            db.execute(statement)
        info = dict(info)
        info.pop("sense_classes_version", None)
        info["format"] = FORMAT
        if extensions[0]:
            info["sense_classes_version"] = SENSE_CLASSES_VERSION
        schemas = (
            _SENSE_CLASSES_SCHEMA,
            _SENSE_PREFIXES_SCHEMA,
            _SENSE_DIALECTS_SCHEMA,
        )
        for enabled, schema in zip(extensions, schemas, strict=True):
            if enabled:
                db.execute(schema)
        if with_genders:
            db.execute(_ENTRY_GENDERS_SCHEMA)
        db.executemany("INSERT INTO info VALUES (?, ?)", sorted(info.items()))
        number = {r.entry_id: n for n, r in enumerate(records, start=1)}
        db.executemany(
            "INSERT INTO entries VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                (
                    number[r.entry_id],
                    r.entry_id,
                    r.headword,
                    r.traditional,
                    r.reading,
                    "\n".join(r.meanings),
                    r.frequency_rank,
                    " ".join(f"{scheme}:{level}" for scheme, level in r.levels),
                )
                for r in records
            ),
        )
        db.executemany(
            "INSERT INTO forms VALUES (?, ?, ?)",
            (
                (form, position, number[entry_id])
                for form, ids in forms.items()
                for position, entry_id in enumerate(ids)
            ),
        )
        _write_extensions(db, records, number, extensions)
        if with_genders:
            db.executemany(
                "INSERT INTO entry_genders VALUES (?, ?)",
                (
                    (number[r.entry_id], sum(_GENDER_BITS[g] for g in set(r.genders)))
                    for r in records
                    if r.genders
                ),
            )
        if traditional_glosses:
            db.execute(
                "CREATE TABLE traditional_meanings ("
                "n INTEGER PRIMARY KEY REFERENCES entries(n), meanings TEXT NOT NULL)"
            )
            db.executemany(
                "INSERT INTO traditional_meanings VALUES (?, ?)",
                (
                    (number[entry_id], "\n".join(glosses))
                    for entry_id, glosses in traditional_glosses.items()
                ),
            )
        rank = {r.entry_id: r.frequency_rank for r in records}

        def commonest_first(entry_id: str) -> tuple[bool, int, int]:
            return (rank[entry_id] is None, rank[entry_id] or 0, number[entry_id])

        db.executemany(
            "INSERT INTO meaning_words VALUES (?, ?)",
            (
                (
                    word,
                    _pack([number[i] for i in sorted(set(ids), key=commonest_first)]),
                )
                for word, ids in sorted((meaning_words or {}).items())
            ),
        )
        db.executemany(
            "INSERT INTO lemmas VALUES (?, ?)", sorted((lemmas or {}).items())
        )
        db.executemany(
            "INSERT INTO merged VALUES (?, ?)", sorted((merged or {}).items())
        )
        db.executemany(
            "INSERT INTO form_readings VALUES (?, ?)",
            sorted((form_readings or {}).items()),
        )
        db.commit()
        db.execute("VACUUM")
    finally:
        db.close()


def add_info(path: Path, values: Mapping[str, str]) -> None:
    """Adds facts measured on a written file to its `info` (the build's
    coverage probe), replacing any of the same name."""
    db = sqlite3.connect(path)
    try:
        db.executemany(
            "INSERT OR REPLACE INTO info VALUES (?, ?)", sorted(values.items())
        )
        db.commit()
    finally:
        db.close()
