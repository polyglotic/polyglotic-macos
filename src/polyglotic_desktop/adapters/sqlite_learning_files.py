"""File opening, set-aside rotation, corruption checks, and level-file helpers."""

from __future__ import annotations

import contextlib
import glob
import json
import os
import re
import sqlite3
from datetime import UTC, datetime
from pathlib import Path

from polyglotic_desktop.adapters.sqlite_learning_rows import (
    _number,
    _read,
    _text,
    too_many_unreadable,
)
from polyglotic_desktop.adapters.sqlite_learning_schema import (
    _DAMAGED,
    KEEP_SET_ASIDE,
    VERSION,
    log,
)
from polyglotic_desktop.ports.learning import StoredLevel

_WAL_FILES = ("-wal", "-shm")


def is_damage(error: BaseException) -> bool:
    """SQLite saying the file is damaged, or isn't a database - not that
    it's busy, out of reach or out of room."""
    return (
        isinstance(error, sqlite3.DatabaseError)
        and getattr(error, "sqlite_errorname", None) in _DAMAGED
    )


def level_file(path: Path) -> Path:
    """Where the level is kept beside the store at `path`, as well as in
    it (decision 0048): `learning-level.json` beside `learning.sqlite`."""
    return path.with_name(f"{path.stem}-level.json")


def read_level_file(path: Path) -> StoredLevel | None:
    """The level kept beside the store at `path`; None when there's none,
    or it can't be read (said in the log by its kind only)."""
    file = level_file(path)
    try:
        data = json.loads(file.read_text("utf-8"))
        return StoredLevel(_text(data["scheme"]), float(_number(data["midpoint"])))
    except FileNotFoundError:
        return None
    except (OSError, ValueError, TypeError, KeyError) as error:
        log.warning("the level's copy couldn't be read (%s)", type(error).__name__)
        return None


def _write_level_file(path: Path, level: StoredLevel) -> None:
    """The level beside the store, whole or not at all: written to a
    temporary file, then put in place. A failure is said in the log by its
    kind; the store still has the level."""
    file = level_file(path)
    temporary = file.with_name(f"{file.name}.tmp")
    try:
        temporary.write_text(
            json.dumps({"scheme": level.scheme, "midpoint": level.midpoint}), "utf-8"
        )
        os.replace(temporary, file)
    except OSError as error:
        log.warning("the level's copy couldn't be written (%s)", type(error).__name__)
        with contextlib.suppress(OSError):
            temporary.unlink(missing_ok=True)


def _set_aside(path: Path) -> Path:
    """`path`, with its WAL files, renamed `<name>.damaged-<time>` - this
    PC's time with its offset, as the settings file's (Home's banner names
    it; a UTC time read as yesterday in Australia) -
    `-2`, `-3`... after it if that's taken, so nothing is written over. The
    WAL files go first: one left beside a new store would be read into it.
    A rename that fails puts back what had moved, and raises."""
    stamp = datetime.now().astimezone().strftime("%Y%m%dT%H%M%S%z")
    aside = path.with_name(f"{path.name}.damaged-{stamp}")
    count = 1
    while any(_with(aside, end).exists() for end in ("", *_WAL_FILES)):
        count += 1
        aside = path.with_name(f"{path.name}.damaged-{stamp}-{count}")
    moved: list[tuple[Path, Path]] = []
    try:
        for end in (*_WAL_FILES, ""):
            old = _with(path, end)
            if old.exists():
                old.rename(_with(aside, end))
                moved.append((old, _with(aside, end)))
    except OSError:
        for old, new in reversed(moved):
            with contextlib.suppress(OSError):
                new.rename(old)
        raise
    return aside


def _set_aside_from(path: Path) -> list[Path]:
    """Everything set aside from the store at `path` - files, their WAL
    files and folders - oldest first, by the time in each name
    (`_set_aside_when`)."""
    return sorted(
        path.parent.glob(f"{glob.escape(path.name)}.damaged-*"),
        key=lambda each: _set_aside_when(each.name),
    )


def _keep_newest(path: Path) -> None:
    """The files set aside from `path` beyond the newest `KEEP_SET_ASIDE`
    removed, with their WAL files. A folder set aside is never removed:
    what's in it may not be the app's."""
    found = [
        each
        for each in _set_aside_from(path)
        if each.is_file() and not each.name.endswith(_WAL_FILES)
    ]
    for old in found[:-KEEP_SET_ASIDE]:
        for end in ("", *_WAL_FILES):
            with contextlib.suppress(OSError):
                _with(old, end).unlink(missing_ok=True)
        log.info("an older learning data file set aside removed: %s", old.name)


def set_aside_in(folder: Path) -> list[str]:
    """The names of the learning data files set aside in `folder` (its
    learning stores' - every language's), oldest first; not their WAL
    files. Only listed, never opened."""
    return sorted(
        (
            each.name
            for each in folder.glob("learning*.sqlite.damaged-*")
            if not each.name.endswith(_WAL_FILES)
        ),
        key=_set_aside_when,
    )


def unreadable_in(folder: Path) -> dict[str, tuple[int, str | None]]:
    """Per learning store in `folder` (every language's), the rows the
    start leaves out because they can't be read, and the table that has too
    many if it would be refused - counts only, never
    what they hold. Opened read-only and as unchanging (SQLite's
    `immutable`): nothing is written, migrated or made beside it, not even
    WAL files. A store the app is writing meanwhile is counted as of its
    last checkpoint. One that can't be read this way (damaged, from a newer
    or an older app) is left out: the start deals with it."""
    found: dict[str, tuple[int, str | None]] = {}
    for path in sorted(folder.glob("learning*.sqlite")):
        if not path.is_file():
            continue
        try:
            db = sqlite3.connect(f"{path.as_uri()}?mode=ro&immutable=1", uri=True)
        except sqlite3.Error:
            continue
        try:
            (version,) = db.execute("PRAGMA user_version").fetchone()
            if version != VERSION:
                continue
            _, tally = _read(db)
        except sqlite3.Error:
            continue
        finally:
            db.close()
        refused = next(
            (
                table
                for table, (unreadable, rows) in tally.items()
                if too_many_unreadable(unreadable, rows)
            ),
            None,
        )
        found[path.name] = (sum(n for n, _ in tally.values()), refused)
    return found


_STAMP = re.compile(r"\.damaged-(\d{8}T\d{6}(?:Z|[+-]\d{4}))(?:-(\d+))?$")


def _set_aside_when(name: str) -> tuple[datetime, int]:
    """When a file was set aside, from its name - the oldest are removed
    first. Names carry this PC's time and offset (UTC in older files), so as text
    they don't sort by time across the two, a clock change
    or a move between time zones. A name that doesn't say counts as oldest."""
    found = _STAMP.search(name)
    if found is None:
        return datetime.min.replace(tzinfo=UTC), 0
    at = datetime.strptime(found.group(1).replace("Z", "+0000"), "%Y%m%dT%H%M%S%z")
    return at, int(found.group(2) or 1)


def _with(path: Path, end: str) -> Path:
    return path.with_name(path.name + end)


def _newer(version: int, *, supported: int = VERSION) -> str:
    return f"learning data version {version}; this app reads up to {supported}"
