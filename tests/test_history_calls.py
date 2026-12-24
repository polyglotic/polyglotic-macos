"""Recorder tests: every audio source is an ordinary retained session."""

from __future__ import annotations

from contextlib import closing
from datetime import UTC, datetime, timedelta
from functools import partial
from pathlib import Path

from polyglotic_desktop.adapters.sqlite_history import SqliteHistory
from polyglotic_desktop.app.sessions import (
    CaptionArchiveSubscription,
    caption_archive,
    source_facts,
)
from polyglotic_desktop.core.history import (
    KeepFor,
    Retention,
)
from polyglotic_desktop.core.listening.captions import (
    CaptionKind,
    CaptionUpdate,
    Clause,
    Language,
)
from polyglotic_desktop.core.listening.sources import MIC, WHOLE_SYSTEM, SourceId
from polyglotic_desktop.core.listening.timing import CaptionId
from polyglotic_desktop.ports.capture import PlayingApp, SourceCategory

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
        lambda: SqliteHistory(path, rules=kept),
        rules=kept,
        now=clock,
        enabled=True,
    )
    assert live is not None
    return live


def lines(archive: SqliteHistory) -> list[tuple[str, str]]:
    return archive._db.execute(
        "SELECT sessions.source_id, original FROM sessions JOIN lines ON id=session_id ORDER BY at, sessions.source_id"
    ).fetchall()


def test_two_sources_and_microphone_are_separate_kept_sessions(
    history_file: Path,
) -> None:
    clock = Clock()
    live = open_live(
        history_file, clock, Retention(never_keep_from=frozenset({"bystander"}))
    )
    lookups = 0

    def app_of(source: str) -> PlayingApp | None:
        nonlocal lookups
        if source == "video":
            lookups += 1
            return PlayingApp(1, "video", True, SourceCategory.BROWSER)
        return None

    live.describe = partial(
        source_facts,
        app_of=app_of,
        category_of=lambda source: (
            SourceCategory.SYSTEM if source == WHOLE_SYSTEM else SourceCategory.OTHER
        ),
    )
    live(update("video", "one"))
    clock.now += timedelta(seconds=1)
    live(update(MIC, "mine"))
    clock.now += timedelta(seconds=1)
    live(update("video", "two"))
    clock.now += timedelta(seconds=1)
    live(update(WHOLE_SYSTEM, "mixed"))
    live.close()
    assert lookups == 2
    # Own speech attaches to the active non-mic session
    # ("video") instead of spawning a separate "mic" session, while "video"
    # and "system" remain separate kept sessions.
    with closing(SqliteHistory(history_file, rules=Retention())) as archive:
        assert lines(archive) == [
            ("video", "one"),
            ("video", "mine"),
            ("video", "two"),
            ("system", "mixed"),
        ]
        assert {row.source_id: row.app_category for row in archive.list_sessions()} == {
            "video": "browser",
            "system": "system",
        }


def test_finished_caption_identity_is_the_number_written(history_file: Path) -> None:
    clock = Clock()
    live = open_live(history_file, clock)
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

    archive = SqliteHistory(history_file, rules=Retention())
    try:
        written = archive.open_at(first_ref.session_id, 1)
        assert [(line.number, line.original) for line in written] == [
            (1, "one"),
            (2, "two"),
        ]
    finally:
        archive.close()


def test_dont_keep_and_never_keep_app_write_nothing(
    disposable_store_dir: Path, _history_schema: bytes
) -> None:
    # Each worker gets an empty archive. Reopen after close to catch any
    # excluded lines committed during shutdown without rebuilding six schemas.
    for name, source_id, rules in (
        ("off", "browser", Retention(KeepFor.NEVER)),
        (
            "app-name",
            "browser",
            Retention(never_keep_from=frozenset({"browser.exe"})),
        ),
        ("known-name", "browser", Retention(never_keep_from=frozenset({"Browser"}))),
        ("own-name", "browser", Retention(never_keep_from=frozenset({"Reading app"}))),
        (
            "fallback-name",
            "fallback",
            Retention(never_keep_from=frozenset({"unlisted-browser.exe"})),
        ),
        ("system", WHOLE_SYSTEM, Retention(never_keep_from=frozenset({WHOLE_SYSTEM}))),
    ):
        path = disposable_store_dir / f"{name}.db"
        path.write_bytes(_history_schema)
        clock = Clock()
        live = open_live(path, clock, rules)

        sources = {
            "browser": PlayingApp(
                1, "browser.exe", True, SourceCategory.BROWSER, "Browser", "Reading app"
            ),
            "fallback": PlayingApp(
                2, "unlisted-browser.exe", True, SourceCategory.BROWSER
            ),
        }
        live.describe = partial(
            source_facts,
            app_of=sources.get,
            category_of=lambda source: (
                SourceCategory.SYSTEM
                if source == WHOLE_SYSTEM
                else SourceCategory.BROWSER
            ),
        )
        live(update(source_id, "nothing"))
        live.close()
        with closing(SqliteHistory(path, rules=Retention())) as archive:
            assert lines(archive) == []


def test_source_facts_never_exposes_opaque_app_id() -> None:
    facts = source_facts(
        "app-1",
        app_of=lambda _source: None,
        category_of=lambda _source: SourceCategory.OTHER,
    )
    assert facts.app.names == ()
