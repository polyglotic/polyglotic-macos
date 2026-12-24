"""Row decoders and JSON serializers for learning SQLite tables."""

from __future__ import annotations

import contextlib
import json
import sqlite3
from collections.abc import Callable, Sequence
from datetime import date, datetime
from typing import TypeVar

from polyglotic_desktop.adapters.sqlite_common import read_valid
from polyglotic_desktop.adapters.sqlite_learning_schema import (
    UNREADABLE_AT_MOST,
    UNREADABLE_SHARE,
)
from polyglotic_desktop.core.learning.statuses import StatusSource
from polyglotic_desktop.core.shared import WordStatus
from polyglotic_desktop.ports.learning import (
    LearningSnapshot,
    StoredAnkiExport,
    StoredCoverage,
    StoredCurriculumWord,
    StoredDeckWord,
    StoredExposures,
    StoredLevel,
    StoredListening,
    StoredLookups,
    StoredSavedWord,
    StoredSentence,
    StoredSentencePart,
    StoredSetWord,
    StoredStatus,
)


def too_many_unreadable(unreadable: int, rows: int) -> bool:
    """More of a table's `rows` can't be read than a few garbled ones
    explain: over `UNREADABLE_AT_MOST`, and over `UNREADABLE_SHARE` of
    them. A whole table of 3 or more is too many; 1 or 2 rows never are."""
    return unreadable > max(UNREADABLE_AT_MOST, UNREADABLE_SHARE * rows)


_Tally = dict[str, tuple[int, int]]
"""Per table: the rows that couldn't be read, of how many."""
_Row = TypeVar("_Row")


def _read(db: sqlite3.Connection) -> tuple[LearningSnapshot, _Tally]:
    """Every row that can be read, and per table how many couldn't."""
    tally: _Tally = {}

    def rows(
        table: str, columns: str, parse: Callable[[tuple[object, ...]], _Row]
    ) -> list[_Row]:
        kept, unreadable = read_valid(
            db.execute(f"SELECT {columns} FROM {table}"), parse
        )
        tally[table] = (unreadable, unreadable + len(kept))
        return kept

    level = rows("level", "scheme, midpoint", _level)
    snapshot = LearningSnapshot(
        level=level[0] if level else None,
        statuses=rows("statuses", "entry_id, status, source, at", _status),
        saved_words=rows(
            "saved_words",
            "entry_id, headword, traditional, reading, meaning, "
            "source_sentence, source_translation, saved_at, note, note_edited_at",
            _saved_word,
        ),
        exposures=_read_exposures(db, tally),
        deck_words=rows(
            "deck_words",
            "entry_id, headword, traditional, reading, meaning, sentence, "
            "translation, learned_at",
            _deck_word,
        ),
        anki_exports=[
            *rows("anki_exports", "entry_id, exported_at", _anki_export),
            *rows("anki_csv_exports", "entry_id, exported_at", _anki_csv_export),
        ],
        coverage=sorted(
            rows("daily_coverage", "day, known, deck, new", _coverage),
            key=lambda each: each.day,
        ),
        listening=sorted(
            rows("daily_listening", "day, category, seconds", _listening),
            key=lambda each: (each.day, each.category),
        ),
        lookups=rows(
            "lookups",
            "entry_id, pinned, hovered, last_at, pinned_since_known",
            _lookups,
        ),
        curriculum_words=rows(
            "curriculum_words",
            "entry_id, standing, came, entered_at, days_met, last_day, sittings, "
            "retired_at",
            _curriculum_word,
        ),
        set_words=rows("set_words", "name, entry_id, sources, added_at", _set_word),
    )
    return snapshot, tally


def _left_out(tally: _Tally) -> str:
    """`statuses 2 of 300, saved_words 1 of 40` - counts only."""
    return ", ".join(
        f"{table} {unreadable} of {rows}"
        for table, (unreadable, rows) in tally.items()
        if unreadable
    )


# Each row's values, checked: one not of its column's type (SQLite keeps
# what it's given), or a time or status this app can't parse, raises
# ValueError or TypeError - and the row is left out.


def _text(value: object) -> str:
    if not isinstance(value, str):
        raise TypeError("not text")
    return value


def _whole(value: object) -> int:
    if not isinstance(value, int):
        raise TypeError("not a whole number")
    return value


def _number(value: object) -> float:
    if not isinstance(value, int | float):
        raise TypeError("not a number")
    return value


def _time(value: object) -> datetime:
    return datetime.fromisoformat(_text(value))


def _level(row: tuple[object, ...]) -> StoredLevel:
    scheme, midpoint = row
    return StoredLevel(_text(scheme), _number(midpoint))


_STATUSES = frozenset(status.value for status in WordStatus)
_SOURCES = frozenset(source.value for source in StatusSource)


def _status(row: tuple[object, ...]) -> StoredStatus:
    # the commonest rows, so checked inline (40,000 of
    # them load in about 10 ms more than unchecked)
    entry_id, status, source, at = row
    if (
        type(entry_id) is not str
        or type(status) is not str
        or type(source) is not str
        or status not in _STATUSES
        or source not in _SOURCES
    ):
        raise ValueError("not a status this app knows")
    return StoredStatus(entry_id, status, source, _time(at))


def _saved_word(row: tuple[object, ...]) -> StoredSavedWord:
    (
        entry_id,
        headword,
        traditional,
        reading,
        meaning,
        sentence,
        translation,
        saved_at,
        note,
        note_edited_at,
    ) = row
    return StoredSavedWord(
        _text(entry_id),
        _text(headword),
        _text(traditional),
        _text(reading),
        _text(meaning),
        _text(sentence),
        _text(translation),
        _time(saved_at),
        _text(note),
        _time(note_edited_at) if note_edited_at is not None else None,
    )


def _parts_json(parts: Sequence[StoredSentencePart]) -> str:
    """A saved sentence's parts as the text of its `parts` column: a list
    of `[original, translation, speaker, [[o start, o end, t start, t end,
    key], ...]]` (`_parts` reads it)."""
    return json.dumps(
        [
            [p.original, p.translation, p.speaker, [list(link) for link in p.links]]
            for p in parts
        ],
        ensure_ascii=False,
        separators=(",", ":"),
    )


def _parts(value: object) -> tuple[StoredSentencePart, ...]:
    """`_parts_json`'s text read back - ValueError or TypeError for any
    value not of its shape (the row is left out)."""
    parts = json.loads(_text(value))
    if not isinstance(parts, list):
        raise TypeError("not a list of parts")
    found = []
    for part in parts:
        original, translation, speaker, links = part
        found.append(
            StoredSentencePart(
                _text(original),
                _text(translation),
                tuple(_link(link) for link in links),
                _text(speaker),
            )
        )
    return tuple(found)


def _link(value: object) -> tuple[int, int, int, int, bool]:
    if not isinstance(value, list) or len(value) != 5:
        raise TypeError("not a link")
    o_start, o_end, t_start, t_end, key = value
    if not isinstance(key, bool):
        raise TypeError("not a link")
    return _whole(o_start), _whole(o_end), _whole(t_start), _whole(t_end), key


def _sentence(row: tuple[object, ...]) -> StoredSentence:
    (
        sentence_id,
        original,
        translation,
        parts,
        language,
        saved_at,
        session_id,
        line_number,
        revision,
        spoken_language,
        start_line_id,
        start_word_index,
        end_line_id,
        end_word_index,
        clip_start_ms,
        clip_end_ms,
        edited_text,
    ) = row
    revised_at = None
    if revision is not None:
        # Unreadable optional export metadata must not hide a saved sentence.
        with contextlib.suppress(TypeError, ValueError):
            revised_at = _time(revision)

    def _opt[T](value: object, parse: Callable[[object], T]) -> T | None:
        if value is None:
            return None
        with contextlib.suppress(TypeError, ValueError):
            return parse(value)
        return None

    return StoredSentence(
        _text(sentence_id),
        _text(original),
        _text(translation),
        _parts(parts),
        _text(language),
        _time(saved_at),
        None if session_id is None else _text(session_id),
        None if line_number is None else _whole(line_number),
        revised_at,
        "" if spoken_language is None else _text(spoken_language),
        _opt(start_line_id, _text),
        _opt(start_word_index, _whole),
        _opt(end_line_id, _text),
        _opt(end_word_index, _whole),
        _opt(clip_start_ms, _whole),
        _opt(clip_end_ms, _whole),
        _opt(edited_text, _text),
    )


def _read_exposures(db: sqlite3.Connection, tally: _Tally) -> list[StoredExposures]:
    """The exposure counts that can be read, the rest counted in `tally`
    like every table's. The one table with a row for every word met -
    30,000 for a long-time learner, all read before the window shows - so
    its rows are checked here in the loop, with no call a row, and each
    day is parsed once. With the records as named tuples, the start's
    read of a learner of 30,000 words met went from about 137 ms to 115."""
    kept: list[StoredExposures] = []
    unreadable = 0
    # None for words heard before version 5
    days: dict[object, date | None] = {None: None}
    for (
        entry_id,
        heard,
        heard_by_you,
        heard_in_deck,
        first_heard,
        days_heard,
        last_heard,
    ) in db.execute(
        "SELECT entry_id, heard, heard_by_you, heard_in_deck, first_heard,"
        " days_heard, last_heard FROM exposures"
    ):
        if (
            type(entry_id) is not str
            or type(heard) is not int
            or type(heard_by_you) is not int
            or type(heard_in_deck) is not int
            or type(days_heard) is not int
        ):
            unreadable += 1
            continue
        try:
            if first_heard in days:
                day = days[first_heard]
            else:
                day = days[first_heard] = _day(first_heard)
            if last_heard in days:
                last = days[last_heard]
            else:
                last = days[last_heard] = _day(last_heard)
        except (ValueError, TypeError):
            unreadable += 1
            continue
        kept.append(
            StoredExposures(
                entry_id, heard, heard_by_you, heard_in_deck, day, days_heard, last
            )
        )
    tally["exposures"] = (unreadable, unreadable + len(kept))
    return kept


def _curriculum_word(row: tuple[object, ...]) -> StoredCurriculumWord:
    entry_id, standing, came, entered, days, last, sittings, retired = row
    return StoredCurriculumWord(
        _text(entry_id),
        _text(standing),
        _text(came),
        _time(entered),
        _whole(days),
        None if last is None else _day(last),
        _whole(sittings),
        None if retired is None else _time(retired),
    )


def _set_word(row: tuple[object, ...]) -> StoredSetWord:
    name, entry_id, sources, added = row
    found = _text(sources)
    return StoredSetWord(
        _text(name),
        _text(entry_id),
        tuple(found.split(",")) if found else (),
        _time(added),
    )


def _lookups(row: tuple[object, ...]) -> StoredLookups:
    entry_id, pinned, hovered, last, since = row
    return StoredLookups(
        _text(entry_id), _whole(pinned), _whole(hovered), _time(last), _whole(since)
    )


def _deck_word(row: tuple[object, ...]) -> StoredDeckWord:
    *text, at = row
    (
        entry_id,
        headword,
        traditional,
        reading,
        meaning,
        sentence,
        translation,
    ) = (_text(value) for value in text)
    return StoredDeckWord(
        entry_id,
        headword,
        traditional,
        reading,
        meaning,
        sentence,
        translation,
        _time(at),
    )


def _day(value: object) -> date:
    return date.fromisoformat(_text(value))


def _coverage(row: tuple[object, ...]) -> StoredCoverage:
    day, known, deck, new = row
    return StoredCoverage(_day(day), _whole(known), _whole(deck), _whole(new))


def _listening(row: tuple[object, ...]) -> StoredListening:
    day, category, seconds = row
    return StoredListening(_day(day), _text(category), _number(seconds))


def _anki_export(row: tuple[object, ...]) -> StoredAnkiExport:
    entry_id, at = row
    return StoredAnkiExport(_text(entry_id), _time(at), "deck")


def _anki_csv_export(row: tuple[object, ...]) -> StoredAnkiExport:
    entry_id, at = row
    return StoredAnkiExport(_text(entry_id), _time(at), "csv")
