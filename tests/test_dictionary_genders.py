"""Optional `entry_genders` table: round-trip, omission, and backward compatibility."""

from __future__ import annotations

import sqlite3
from dataclasses import replace
from pathlib import Path

import pytest

from polyglotic_desktop.adapters.sqlite_dictionary import (
    SqliteDictionary,
    write_dictionary,
)
from polyglotic_desktop.ports.dictionary import EntryRecord, Gender
from polyglotic_desktop.ports.word_classes import WordClass


def _capture_lookup_queries(file: SqliteDictionary, action: object) -> list[str]:
    executed: list[str] = []
    assert callable(action)
    with file._connections.reading() as db:
        db.set_trace_callback(executed.append)
        try:
            action()
        finally:
            db.set_trace_callback(None)
    return executed


def test_entry_genders_bitmask_round_trip_and_query_plan(tmp_path: Path) -> None:
    path = tmp_path / "wiktde.sqlite"
    hund = EntryRecord(
        "wiktde:hund",
        "Hund",
        "",
        "hʊnt",
        ("(noun) dog",),
        frequency_rank=100,
        sense_classes=((WordClass.NOUN,),),
        sense_prefixes=(7,),
        genders=(Gender.MASCULINE,),
    )
    see_m = EntryRecord(
        "wiktde:see_m",
        "See",
        "",
        "zeː",
        ("(noun) lake",),
        frequency_rank=200,
        genders=(Gender.MASCULINE,),
    )
    see_f = EntryRecord(
        "wiktde:see_f",
        "See",
        "",
        "zeː",
        ("(noun) sea",),
        frequency_rank=200,
        genders=(Gender.FEMININE,),
    )
    joghurt = EntryRecord(
        "wiktde:joghurt",
        "Joghurt",
        "",
        "ˈjoːɡʊʁt",
        ("(noun) yogurt",),
        frequency_rank=500,
        genders=(Gender.MASCULINE, Gender.FEMININE, Gender.NEUTER),
    )
    eltern = EntryRecord(
        "wiktde:eltern",
        "Eltern",
        "",
        "ˈɛltɐn",
        ("(noun) parents",),
        frequency_rank=150,
        genders=(Gender.PLURAL_ONLY,),
    )
    common_word = EntryRecord(
        "wiktsv:bil",
        "bil",
        "",
        "",
        ("(noun) car",),
        frequency_rank=50,
        genders=(Gender.COMMON,),
    )
    laufen = EntryRecord(
        "wiktde:laufen",
        "laufen",
        "",
        "ˈlaʊ̯fn̩",
        ("(verb) to run",),
        frequency_rank=80,
    )
    records = [hund, see_m, see_f, joghurt, eltern, common_word, laufen]
    write_dictionary(
        path,
        {"dictionary": "wiktde", "language": "de"},
        records,
        {
            "Hund": [hund.entry_id],
            "See": [see_m.entry_id, see_f.entry_id],
            "Joghurt": [joghurt.entry_id],
            "Eltern": [eltern.entry_id],
            "bil": [common_word.entry_id],
            "laufen": [laufen.entry_id],
        },
        meaning_words={"water": [see_m.entry_id, see_f.entry_id]},
        merged={"wiktde:old_hund": hund.entry_id},
    )

    with sqlite3.connect(path) as db:
        rows = db.execute("SELECT n, genders FROM entry_genders ORDER BY n").fetchall()
        # laufen (n=7) has no gender row; all 6 nouns have bitmasks in range 1..31.
        assert len(rows) == 6
        assert [mask for _, mask in rows] == [1, 1, 2, 7, 16, 8]

    file = SqliteDictionary(path)
    try:
        by_form = _capture_lookup_queries(file, lambda: file.records("See"))
        by_id = _capture_lookup_queries(file, lambda: file.record(joghurt.entry_id))
        by_merged = _capture_lookup_queries(
            file, lambda: file.record("wiktde:old_hund")
        )
        by_meaning = _capture_lookup_queries(
            file, lambda: file.records_by_meaning("water", 5)
        )
        assert len(by_form) == 1
        assert len(by_id) == 1
        assert len(by_merged) == 3
        assert len(by_meaning) == 2

        with file._connections.reading() as db:
            for sql in (*by_form, *by_id, *by_meaning):
                plan = [
                    detail
                    for _, _, _, detail in db.execute(f"EXPLAIN QUERY PLAN {sql}")
                ]
                assert not any("SCAN" in step for step in plan), (sql, plan)
                assert any("SEARCH" in step for step in plan), (sql, plan)

        assert file.records("Hund") == [hund]
        assert file.records("See") == [see_m, see_f]
        assert file.records("Joghurt") == [joghurt]
        assert file.records("Eltern") == [eltern]
        assert file.records("bil") == [common_word]
        assert file.records("laufen") == [laufen]
        assert file.record("wiktde:old_hund") == hund
        assert file.records_by_meaning("water", 5) == [see_m, see_f]
    finally:
        file.close()


def test_ungendered_pack_omits_table_and_older_packs_read_cleanly(
    tmp_path: Path,
) -> None:
    ungendered = tmp_path / "cedict.sqlite"
    apple = EntryRecord("cedict:1", "苹果", "蘋果", "ping2 guo3", ("apple",))
    write_dictionary(
        ungendered,
        {"dictionary": "cedict", "language": "zh"},
        [apple],
        {"苹果": [apple.entry_id]},
    )
    with sqlite3.connect(ungendered) as db:
        tables = {
            name
            for (name,) in db.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )
        }
        assert "entry_genders" not in tables

    file = SqliteDictionary(ungendered)
    try:
        assert file.records("苹果") == [apple]
    finally:
        file.close()

    # Older pack compatibility: dropping entry_genders returns empty genders.
    gendered = tmp_path / "wiktde.sqlite"
    haus = EntryRecord(
        "wiktde:haus",
        "Haus",
        "",
        "haʊ̯s",
        ("(noun) house",),
        genders=(Gender.NEUTER,),
    )
    write_dictionary(
        gendered,
        {"dictionary": "wiktde", "language": "de"},
        [haus],
        {"Haus": [haus.entry_id]},
    )
    with sqlite3.connect(gendered) as db:
        db.execute("DROP TABLE entry_genders")
    older = SqliteDictionary(gendered)
    try:
        assert older.records("Haus") == [replace(haus, genders=())]
    finally:
        older.close()


def test_invalid_gender_is_refused_by_writer(tmp_path: Path) -> None:
    bad = EntryRecord(
        "wiktde:bad",
        "Bad",
        "",
        "",
        ("(noun) bad",),
        genders=("invalid",),  # type: ignore[arg-type]
    )
    with pytest.raises(ValueError, match="invalid gender"):
        write_dictionary(tmp_path / "bad.sqlite", {}, [bad], {"Bad": ["wiktde:bad"]})


def test_empty_and_corrupt_entry_genders_table_handled_safely(
    tmp_path: Path,
) -> None:
    empty = tmp_path / "empty_genders.sqlite"
    haus = EntryRecord(
        "wiktde:haus",
        "Haus",
        "",
        "haʊ̯s",
        ("(noun) house",),
        genders=(Gender.NEUTER,),
    )
    write_dictionary(
        empty,
        {"dictionary": "wiktde", "language": "de"},
        [haus],
        {"Haus": [haus.entry_id]},
    )
    with sqlite3.connect(empty) as db:
        db.execute("DELETE FROM entry_genders")
    empty_file = SqliteDictionary(empty)
    try:
        assert empty_file.records("Haus") == [replace(haus, genders=())]
    finally:
        empty_file.close()

    corrupt = tmp_path / "corrupt_genders.sqlite"
    write_dictionary(
        corrupt,
        {"dictionary": "wiktde", "language": "de"},
        [haus],
        {"Haus": [haus.entry_id]},
    )
    with sqlite3.connect(corrupt) as db:
        db.execute("DROP TABLE entry_genders")
        db.execute("CREATE TABLE entry_genders (bad INTEGER)")
    corrupt_file = SqliteDictionary(corrupt)
    try:
        assert corrupt_file.records("Haus") == [replace(haus, genders=())]
    finally:
        corrupt_file.close()
