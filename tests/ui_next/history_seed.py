"""Build synthetic sessions and isolated History stores."""

import sqlite3
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path

from polyglotic_desktop.adapters.sqlite_history import SqliteHistory
from polyglotic_desktop.core.history import KeepFor, Retention
from polyglotic_desktop.core.listening.sources import SourceId
from polyglotic_desktop.ports.history import SessionHeader, SessionLine


def chinese_video(
    session_id: str, title: str, start: datetime, *, minutes: int, source: str
) -> SessionHeader:
    end = start + timedelta(minutes=minutes)
    return SessionHeader(
        session_id,
        start.isoformat(),
        end.isoformat(),
        "video",
        source,
        "zh",
        title,
        "",
        True,
    )


def computer_game_line(header: SessionHeader) -> SessionLine:
    return SessionLine(
        header.id,
        1,
        header.started_at,
        "电脑游戏",
        "Computer game",
        spoken_language="zh",
    )


def review_lines(header: SessionHeader) -> list[SessionLine]:
    """Rank 游戏 (three occurrences) ahead of 电脑 (two) and 研究 (one)."""
    captions = (
        ("研究游戏", "Research games"),
        ("电脑游戏", "Computer games"),
        ("电脑和游戏", "Computer and games"),
    )
    return [
        SessionLine(
            header.id,
            number,
            header.started_at,
            text,
            translation,
            spoken_language="zh",
        )
        for number, (text, translation) in enumerate(captions, 1)
    ]


DEMO_SOURCE = SourceId("app:demo")
_DEMO_START = datetime(2026, 12, 12, 10, 0, tzinfo=UTC).isoformat()


def demo_session(session_id: str, *, stamp: str = _DEMO_START) -> SessionHeader:
    return SessionHeader(
        session_id, stamp, stamp, str(DEMO_SOURCE), "Demo", "en", "Demo", "", True
    )


def demo_line(
    header: SessionHeader,
    number: int,
    text: str,
    start_ms: int | None,
    end_ms: int | None,
    *,
    words_json: str = "[]",
) -> SessionLine:
    return SessionLine(
        header.id,
        number,
        header.started_at,
        text,
        "",
        spoken_language="en",
        source_id=str(DEMO_SOURCE),
        start_ms=start_ms,
        end_ms=end_ms,
        words_json=words_json,
    )


def history_archive(
    path: Path = Path(":memory:"), *, rules: Retention | None = None
) -> SqliteHistory:
    return SqliteHistory(path, rules=rules or Retention(KeepFor.FOREVER))


def save_history(seed: SqliteHistory, path: Path) -> None:
    """Persist the in-memory seed in one write transaction on a fresh file.

    Tests use the normal archive writes to populate the seed, then open their
    own on-disk databases. Never replace a file already open in a running app.
    """
    assert not path.exists()
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path)) as destination:
        seed._db.backup(destination)
