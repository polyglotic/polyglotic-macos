"""Entry-lookup SQL, sense-class decoding, and mmap settings for `SqliteDictionary`.

Kept beside `sqlite_dictionary.py` so the single-query SQL assembly, bitmask
decoding tables, and read-only mmap ceiling stay separated from schema
definition, lifecycle, and pack writing.
"""

from __future__ import annotations

from dataclasses import dataclass

from polyglotic_desktop.ports.dictionary import EntryRecord, Gender
from polyglotic_desktop.ports.word_classes import SenseClasses, WordClass

CLASS_BITS = {cls: 1 << index for index, cls in enumerate(WordClass)}
ALL_CLASSES = sum(CLASS_BITS.values())
_MASK_CLASSES: tuple[tuple[WordClass, ...], ...] = tuple(
    tuple(cls for cls, bit in CLASS_BITS.items() if mask & bit)
    for mask in range(ALL_CLASSES + 1)
)
GENDER_BITS = {gender: 1 << index for index, gender in enumerate(Gender)}
ALL_GENDERS = sum(GENDER_BITS.values())
_MASK_GENDERS: tuple[tuple[Gender, ...], ...] = tuple(
    tuple(gender for gender, bit in GENDER_BITS.items() if mask & bit)
    for mask in range(ALL_GENDERS + 1)
)
_DIALECT_FIELD_SEP = "\x1f"
_DIALECT_ROW_SEP = "\x1e"

READ_MMAP_BYTES = 64 * 1024 * 1024
"""SQLite memory-map ceiling per pack connection (bytes, range 0..256 MiB).
Covers every shipped pack (largest is wiktru at ~64 MB) so cold B-tree reads
of `entries`, `sense_classes` and `sense_prefixes` avoid per-page ReadFile
syscalls; unmapped on `close`."""


@dataclass(frozen=True, slots=True)
class EntryQueries:
    """Fixed, indexed SQL statements for reading entries from one pack."""

    select: str
    from_clause: str
    by_form: str
    by_id: str


def build_entry_queries(
    *,
    traditional_glosses: bool,
    sense_classes: bool,
    sense_prefixes: bool,
    sense_dialects: bool,
    entry_genders: bool = False,
) -> EntryQueries:
    """Build single-query entry lookup SQL matching a pack's present tables."""
    meanings_col = (
        "COALESCE(tm.meanings, e.meanings)" if traditional_glosses else "e.meanings"
    )
    select_cols = (
        f"e.id, e.headword, e.traditional, e.reading, {meanings_col}, "
        "e.frequency_rank, e.levels"
    )
    if sense_classes:
        if sense_prefixes:
            classes_expr = (
                "(SELECT group_concat("
                "s.ordinal || ':' || s.classes || COALESCE(':' || p.length, ''), "
                "',') "
                "FROM sense_classes s "
                "LEFT JOIN sense_prefixes p ON p.n = s.n AND p.ordinal = s.ordinal "
                "WHERE s.n = e.n)"
            )
        else:
            classes_expr = (
                "(SELECT group_concat(s.ordinal || ':' || s.classes, ',') "
                "FROM sense_classes s WHERE s.n = e.n)"
            )
    else:
        classes_expr = "NULL"
    if sense_dialects:
        dialects_expr = (
            "(SELECT group_concat(d.ordinal || char(31) || d.dialect, char(30)) "
            "FROM sense_dialects d WHERE d.n = e.n)"
        )
    else:
        dialects_expr = "NULL"
    if sense_classes or sense_dialects or entry_genders:
        genders_expr = "eg.genders" if entry_genders else "NULL"
        entry_select = f"{select_cols}, {classes_expr}, {dialects_expr}, {genders_expr}"
    else:
        entry_select = select_cols
    tm_join = (
        " LEFT JOIN traditional_meanings tm ON tm.n = e.n"
        if traditional_glosses
        else ""
    )
    eg_join = " LEFT JOIN entry_genders eg ON eg.n = e.n" if entry_genders else ""
    entry_from = f"entries e{tm_join}{eg_join}"
    return EntryQueries(
        select=entry_select,
        from_clause=entry_from,
        by_form=(
            f"SELECT {entry_select} FROM forms f "
            f"JOIN entries e ON e.n = f.n{tm_join}{eg_join} "
            "WHERE f.form = ? ORDER BY f.position"
        ),
        by_id=f"SELECT {entry_select} FROM {entry_from} WHERE e.id = ?",
    )


def _parse_sense_classes(
    raw: str, meanings: tuple[str, ...]
) -> tuple[tuple[SenseClasses, ...], tuple[int, ...]]:
    count = len(meanings)
    classes: list[SenseClasses] | None = None
    prefixes: list[int] | None = None
    for item in raw.split(","):
        parts = item.split(":")
        try:
            ordinal = int(parts[0])
            mask = int(parts[1])
        except (IndexError, ValueError):
            continue
        if 0 <= ordinal < count and 0 <= mask <= ALL_CLASSES:
            if classes is None:
                classes = [None] * count
            classes[ordinal] = _MASK_CLASSES[mask]
            if len(parts) == 3:
                try:
                    prefix = int(parts[2])
                except ValueError:
                    continue
                if 0 < prefix < len(meanings[ordinal]):
                    if prefixes is None:
                        prefixes = [0] * count
                    prefixes[ordinal] = prefix
    if classes is None:
        return (), ()
    return tuple(classes), (tuple(prefixes) if prefixes is not None else ())


def _parse_sense_dialects(raw: str, count: int) -> tuple[str, ...]:
    dialects: list[str] | None = None
    for item in raw.split(_DIALECT_ROW_SEP):
        ord_s, _, dialect = item.partition(_DIALECT_FIELD_SEP)
        try:
            ordinal = int(ord_s)
        except ValueError:
            continue
        if 0 <= ordinal < count and dialect:
            if dialects is None:
                dialects = [""] * count
            dialects[ordinal] = dialect
    return tuple(dialects) if dialects is not None else ()


def entry_record(
    entry_id: str,
    headword: str,
    traditional: str,
    reading: str,
    meanings_text: str,
    rank: int | None,
    levels: str,
    raw_classes: str | None = None,
    raw_dialects: str | None = None,
    raw_genders: int | None = None,
) -> EntryRecord:
    if levels:
        pairs = []
        for pair in levels.split():
            scheme, _, level = pair.rpartition(":")
            pairs.append((scheme, int(level)))
        level_pairs: tuple[tuple[str, int], ...] = tuple(pairs)
    else:
        level_pairs = ()
    meanings = tuple(meanings_text.split("\n")) if meanings_text else ()
    if raw_classes:
        sense_classes, sense_prefixes = _parse_sense_classes(raw_classes, meanings)
    else:
        sense_classes, sense_prefixes = (), ()
    sense_dialects = (
        _parse_sense_dialects(raw_dialects, len(meanings)) if raw_dialects else ()
    )
    genders = (
        _MASK_GENDERS[raw_genders]
        if type(raw_genders) is int and 0 <= raw_genders <= ALL_GENDERS
        else ()
    )
    return EntryRecord(
        entry_id=entry_id,
        headword=headword,
        traditional=traditional,
        reading=reading,
        meanings=meanings,
        frequency_rank=rank,
        levels=level_pairs,
        sense_classes=sense_classes,
        sense_prefixes=sense_prefixes,
        sense_dialects=sense_dialects,
        genders=genders,
    )
