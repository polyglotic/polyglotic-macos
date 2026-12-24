"""The learning corpus for the Rust rebuild:
re-recorded from today's app it is what's checked in, two recordings at one
commit are the same bytes, and it holds only the recorder's made-up text."""

import json
import re
import sqlite3
from collections.abc import Mapping
from contextlib import closing
from pathlib import Path
from types import MappingProxyType

import pytest
from tools.rebuild_fixtures import ladder, learning
from tools.rebuild_fixtures.learning import DEFAULT_OUT, differences

RECORDERS = (Path(learning.__file__), Path(ladder.__file__))


@pytest.fixture(scope="module")
def recorded() -> Mapping[str, bytes]:
    """Share one immutable recording, including the real dictionaries and level file."""
    return MappingProxyType(learning.files())


@pytest.fixture(scope="module")
def checked_in() -> Mapping[str, bytes]:
    return MappingProxyType(learning.read_files(DEFAULT_OUT))


def test_learning_fixtures_rerecord_exactly(
    recorded: Mapping[str, bytes], checked_in: Mapping[str, bytes]
) -> None:
    assert differences(checked_in, recorded) == []


def test_two_recordings_at_one_commit_are_the_same_bytes(
    recorded: Mapping[str, bytes],
) -> None:
    second = learning.files()
    assert recorded.keys() == second.keys()
    for name, data in recorded.items():
        assert data == second[name], name


def test_record_replaces_the_tree_but_keeps_equivalent_sqlite_bytes(
    disposable_store_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Exercise actual directory replacement with a one-page database. Only
    # generation is substituted: the two full recordings run separately.
    with closing(sqlite3.connect(":memory:")) as db:
        db.execute("PRAGMA user_version = 1")
        original = db.serialize()
        db.execute("PRAGMA user_version = 2")
        changed = db.serialize()
    # Simulate another SQLite writer version in bytes 96-99 of the header.
    equivalent = original[:99] + bytes([original[99] ^ 1]) + original[100:]
    out = disposable_store_dir / "learning"
    made = {"keep.sqlite": original, "change.sqlite": original, "stale": b""}
    monkeypatch.setattr(learning, "files", lambda: made.copy())
    learning.record(out)
    made = {
        "keep.sqlite": equivalent,
        "change.sqlite": changed,
        "ladder/v01.sql": b"sql",
    }
    assert learning.check(out) == ["change.sqlite", "ladder/v01.sql", "stale"]
    learning.record(out)
    assert learning.read_files(out) == {**made, "keep.sqlite": original}


def _strings(value: object) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [s for k, v in value.items() for s in (*_strings(k), *_strings(v))]
    if isinstance(value, list):
        return [s for item in value for s in _strings(item)]
    return []


def test_the_fixtures_hold_only_the_recorders_made_up_text(
    checked_in: Mapping[str, bytes],
) -> None:
    """No learner's text can be in it: every entry is the
    recorder's own (`fixture:`), and every character outside ASCII is one
    the recorder's own sources or the app's interface wrote."""
    allowed = set("".join(path.read_text(encoding="utf-8") for path in RECORDERS))
    allowed |= set("…·–—’“”")  # the card's own punctuation
    allowed |= set("".join(learning.LINES.values()))  # written as escapes
    texts = [
        text
        for name, data in checked_in.items()
        if name.endswith((".json", ".sql", ".csv"))
        for text in (
            _strings(json.loads(data.decode()))
            if name.endswith(".json")
            else [data.decode()]
        )
    ]
    assert texts
    foreign = {c for text in texts for c in text if ord(c) > 127} - allowed
    assert foreign == set()
    ids = {
        found
        for text in texts
        for found in re.findall(r"\b(?:cedict|ecdict|jmdict|pack):[\w:.-]+", text)
    }
    assert ids == set()  # only the recorder's own `fixture:` entries
