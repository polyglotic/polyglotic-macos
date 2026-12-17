"""The earlier unmarked session shared by recording and History failure probes."""

from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

from polyglotic_desktop.adapters.sqlite_history import SqliteHistory
from polyglotic_desktop.core.history import Retention
from polyglotic_desktop.ports.history import SessionHeader, SessionLine

OLD = "older-synthetic-history"
OLDER_TEXT = "The older synthetic transcript remains readable."


def add_old_session(data: Path) -> None:
    dates = datetime.now(UTC).isoformat()
    with closing(
        SqliteHistory(data / "history.db", rules=Retention(), existing=True)
    ) as archive:
        archive.add_lines(
            SessionHeader(OLD, dates, dates, "video", "lesson", "en", "", "", False),
            [SessionLine(OLD, 1, dates, OLDER_TEXT, "")],
        )
