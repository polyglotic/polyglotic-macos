"""Recorder tests: every audio source is an ordinary retained session."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

from polyglotic_desktop.adapters.sqlite_history import SqliteHistory
from polyglotic_desktop.app.sessions import CaptionArchiveSubscription, caption_archive
from polyglotic_desktop.core.history import (
    AppCategory,
    AppFacts,
    KeepFor,
    Retention,
    SourceFacts,
)
from polyglotic_desktop.core.listening.captions import (
    CaptionKind,
    CaptionUpdate,
    Clause,
    Language,
)
from polyglotic_desktop.core.listening.sources import SourceId
from polyglotic_desktop.core.listening.timing import CaptionId

START = datetime(2026, 11, 29, 9, tzinfo=UTC)


class Clock:
    now = START

    def __call__(self) -> datetime:
        return self.now


def update(source: str, text: str) -> CaptionUpdate:
    language = Language("en")
    return CaptionUpdate(
        CaptionId(f"{source}-{text}"),
        SourceId(source),
        CaptionKind.FINISHED,
        (Clause(text),),
        language,
        (language,),
    )


def open_live(
    path: Path, clock: Clock, rules: Retention | None = None
) -> CaptionArchiveSubscription:
    kept = rules or Retention()
    live = caption_archive(
        lambda: SqliteHistory(path, rules=kept, now=clock()),
        rules=kept,
        now=clock,
        enabled=True,
    )
    assert live is not None
    return live


def lines(path: Path) -> list[tuple[str, str]]:
    archive = SqliteHistory(path, rules=Retention(), now=START)
    try:
        return archive._db.execute(
            "SELECT sessions.source_id, original FROM sessions JOIN lines ON id=session_id ORDER BY at, sessions.source_id"
        ).fetchall()
    finally:
        archive.close()


def test_two_sources_and_microphone_are_separate_kept_sessions(tmp_path: Path) -> None:
    path = tmp_path / "history.db"
    clock = Clock()
    live = open_live(path, clock)
    live.describe = lambda source: SourceFacts(
        AppFacts(
            AppCategory.MICROPHONE if source == "mic" else AppCategory.OTHER, (source,)
        ),
        mine=source == "mic",
    )
    live(update("video", "one"))
    clock.now += timedelta(seconds=1)
    live(update("mic", "mine"))
    clock.now += timedelta(seconds=1)
    live(update("video", "two"))
    live.close()
    assert lines(path) == [("video", "one"), ("mic", "mine"), ("video", "two")]


def test_finished_caption_identity_is_the_number_written(tmp_path: Path) -> None:
    path = tmp_path / "history.db"
    clock = Clock()
    live = open_live(path, clock)
    first = update("video", "one")
    second = update("video", "two")

    live(first)
    live(second)
    first_ref = live.line_for(first.caption_id)
    second_ref = live.line_for(second.caption_id)
    assert first_ref is not None and second_ref is not None
    assert first_ref.session_id == second_ref.session_id
    assert (first_ref.line_number, second_ref.line_number) == (1, 2)
    live.close()

    archive = SqliteHistory(path, rules=Retention(), now=START)
    try:
        written = archive.open_at(first_ref.session_id, 1)
        assert [(line.number, line.original) for line in written] == [
            (1, "one"),
            (2, "two"),
        ]
    finally:
        archive.close()


def test_dont_keep_and_never_keep_app_write_nothing(tmp_path: Path) -> None:
    for name, rules in (
        ("off", Retention(KeepFor.NEVER)),
        ("blocked", Retention(never_keep_from=frozenset({"blocked"}))),
    ):
        path = tmp_path / f"{name}.db"
        clock = Clock()
        live = open_live(path, clock, rules)

        def describe(_source: str, source_name: str = name) -> SourceFacts:
            return SourceFacts(AppFacts(AppCategory.OTHER, (source_name,)))

        live.describe = describe
        live(update(name, "nothing"))
        live.close()
        assert lines(path) == []
