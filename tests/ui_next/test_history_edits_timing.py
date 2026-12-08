"""History session-page first paint at the kept-session upper bound."""

from datetime import UTC, datetime, timedelta

import pytest
from tests.budget_judge import sampled, within

from polyglotic_desktop.adapters.sqlite_history import SqliteHistory
from polyglotic_desktop.core.history import KeepFor, Retention
from polyglotic_desktop.perf.budgets import Budget
from polyglotic_desktop.ports.history import SessionHeader, SessionLine, SessionMark
from polyglotic_desktop.ui_next.session_page import SessionPage

FIRST_PAINT = Budget(
    "history_session_first_paint",
    100.0,
    "a 4,000-line kept session, including 200 fixes, painted for the first time",
)
LINES = 4_000
FIXED = 200


@pytest.mark.row(28)
@pytest.mark.timing
def test_4000_line_session_with_200_fixes_first_paints_with_every_row_and_mark(
    qapp, tmp_path
):
    now = datetime(2026, 11, 29, 12, tzinfo=UTC)
    header = SessionHeader(
        "long",
        now.isoformat(),
        (now + timedelta(hours=3)).isoformat(),
        "video",
        "player",
        "es,en",
        "Invented lecture",
        "",
        True,
    )
    archive = SqliteHistory(
        tmp_path / "history.db", rules=Retention(KeepFor.FOREVER), now=now
    )
    archive.add_session(header)
    archive.add_lines(
        header,
        [
            SessionLine(
                "long",
                n,
                (now + timedelta(seconds=n * 3)).isoformat(),
                f"Invented line {n}",
                f"Meaning {n}",
            )
            for n in range(1, LINES + 1)
        ],
    )
    for n in range(1, FIXED + 1):
        archive.edit_line("long", n, f"Fixed line {n}", f"Meaning {n}", now.isoformat())
        archive.add_mark(SessionMark("long", n, "sentence", f"saved-{n}", 0, 8))

    pages = []

    def first_paint():
        page = SessionPage(archive, header)
        pages.append(page)
        page.show()
        page.repaint()
        return page

    within(FIRST_PAINT, lambda: sampled(qapp, [first_paint], warm=False))
    page = pages[-1]
    assert page.transcript.count() == LINES
    assert page.saved.count() == FIXED
    assert (
        sum("Edited" in page.transcript.item(n).text() for n in range(LINES)) == FIXED
    )
    assert all("Edited" in page.saved.item(n).text() for n in range(FIXED))
    for painted in pages:
        painted.close()
    archive.close()
