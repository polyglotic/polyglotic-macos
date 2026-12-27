"""Follow saved words into History through the running app's Heard in links."""

from __future__ import annotations

import threading
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from statistics import median

import pytest
from PySide6.QtWidgets import QApplication
from tests.lexicon.sample import english_sample
from tests.sqlite_files import MemoryDatabase
from tests.ui.fakes import FakeAppList, MemorySettingsStore, chinese_tools, tools_for
from tools.pytest_budgets_not_judged import budgets_not_judged

from polyglotic_desktop import main
from polyglotic_desktop.adapters.sqlite_history import HEARD_IN_MOST, SqliteHistory
from polyglotic_desktop.core.history import KeepFor, Retention
from polyglotic_desktop.core.learning.lookups import LookupContext
from polyglotic_desktop.core.learning.saved_words import SavedWordMatcher
from polyglotic_desktop.core.lexicon.english import EnglishDictionary
from polyglotic_desktop.core.listening.captions import (
    CaptionKind,
    CaptionUpdate,
    Clause,
    Language,
)
from polyglotic_desktop.core.listening.sources import SourceId
from polyglotic_desktop.core.listening.timing import CaptionId
from polyglotic_desktop.core.shared import EntryId
from polyglotic_desktop.main.qt_listener import QtListener
from polyglotic_desktop.ui.app import DesktopApp
from polyglotic_desktop.ui.learning import LearningTools

SOURCE = SourceId("made-up-player")
APP_NAME = "Video Player"
NOW = datetime(2026, 12, 10, 6, tzinfo=UTC)


def english_tools() -> LearningTools:
    return tools_for(EnglishDictionary(english_sample()), "en-frequency")


def save_word(tools: LearningTools, headword: str) -> EntryId:
    entries = tools.lookup(headword)
    assert entries, f"missing sample entry for {headword!r}"
    entry = entries[0]
    tools.vocabulary.save(
        entry.entry_id,
        entry.headword,
        entry.traditional,
        entry.reading,
        "",
        LookupContext(""),
    )
    return entry.entry_id


def caption(text: str, n: int, language: str) -> CaptionUpdate:
    lang = Language(language)
    return CaptionUpdate(
        CaptionId(f"caption-{n}"),
        SOURCE,
        CaptionKind.FINISHED,
        (Clause(text),),
        lang,
        (lang,),
    )


def build_wired_app(
    tools: LearningTools,
    archive_path: Path | str,
    *,
    history_enabled: bool = True,
    keep_for: int = KeepFor.FOREVER.value,
) -> tuple[DesktopApp, main.Interface, QtListener]:
    store = MemorySettingsStore(
        {
            "apps": [APP_NAME],
            "history_enabled": history_enabled,
            "history_keep_for": keep_for,
            "kept_session_notice_shown": True,
        }
    )
    desktop = DesktopApp(store, tools, FakeAppList())
    interface = main.new_interface(
        desktop,
        store,
        None,
        per_app=True,
        archive_path=archive_path,
        history_start=KeepFor(keep_for) if history_enabled else None,
    )
    main.wire_caption_windows(interface.windows, desktop, lambda: None)
    main.wire_transcripts(interface.transcripts, desktop)
    interface.windows.set_captioned([(APP_NAME, SOURCE)])
    listener = QtListener(desktop, None)
    return desktop, interface, listener


def read_heard(path: Path | str, entry_id: EntryId) -> list[str]:
    archive = SqliteHistory(path, rules=Retention())
    try:
        return [item.line.original for item in archive.heard_in(entry_id)]
    finally:
        archive.close()


def send_and_process(
    qapp: QApplication,
    listener: QtListener,
    updates: list[CaptionUpdate],
) -> None:
    for update in updates:
        listener.caption_updated(update)
        qapp.processEvents()


def test_saved_word_heard_in_kept_line_is_linked_through_app_wiring(
    qapp: QApplication, memory_database: MemoryDatabase
) -> None:
    tools = chinese_tools()
    computer = save_word(tools, "电脑")
    unsaved = tools.lookup("游戏")[0].entry_id
    desktop, interface, listener = build_wired_app(tools, memory_database.uri)
    try:
        send_and_process(
            qapp,
            listener,
            [
                caption("我的电脑又卡了。", 1, "zh"),
                caption("一起打游戏吧。", 2, "zh"),
                caption("新電腦很快。", 3, "zh"),
            ],
        )
    finally:
        interface.close()
        desktop.close()

    assert read_heard(memory_database.uri, computer) == [
        "新電腦很快。",
        "我的电脑又卡了。",
    ]
    assert read_heard(memory_database.uri, unsaved) == []


def test_unsaving_a_word_deletes_its_heard_in_links_through_app_wiring(
    qapp: QApplication, memory_database: MemoryDatabase
) -> None:
    tools = chinese_tools()
    computer = save_word(tools, "电脑")
    game = save_word(tools, "游戏")
    desktop, interface, listener = build_wired_app(tools, memory_database.uri)
    try:
        send_and_process(
            qapp,
            listener,
            [
                caption("我的电脑又卡了。", 1, "zh"),
                caption("一起打游戏吧。", 2, "zh"),
            ],
        )
        assert interface.history is not None
        assert interface.history.recorder.flush()
        assert read_heard(memory_database.uri, computer) == ["我的电脑又卡了。"]
        assert read_heard(memory_database.uri, game) == ["一起打游戏吧。"]

        tools.vocabulary.unsave(computer)
        assert interface.history.recorder.flush()
    finally:
        interface.close()
        desktop.close()

    assert read_heard(memory_database.uri, computer) == []
    assert read_heard(memory_database.uri, game) == ["一起打游戏吧。"]


def test_inflected_form_links_to_saved_lemma_through_app_wiring(
    qapp: QApplication, memory_database: MemoryDatabase
) -> None:
    tools = english_tools()
    run = save_word(tools, "run")
    desktop, interface, listener = build_wired_app(tools, memory_database.uri)
    try:
        send_and_process(
            qapp,
            listener,
            [
                caption("She ran to the station.", 1, "en"),
                caption("He ate brunch alone.", 2, "en"),
                caption("They keep running every morning.", 3, "en"),
            ],
        )
    finally:
        interface.close()
        desktop.close()

    assert read_heard(memory_database.uri, run) == [
        "They keep running every morning.",
        "She ran to the station.",
    ]


def test_nothing_is_written_when_history_is_off_or_keeps_nothing(
    qapp: QApplication, tmp_path: Path, memory_database: MemoryDatabase
) -> None:
    # 1. History completely off: no file, no subscription, nothing written.
    off_path = tmp_path / "off.db"
    off_tools = english_tools()
    save_word(off_tools, "run")
    desktop_off, interface_off, listener_off = build_wired_app(
        off_tools, off_path, history_enabled=False
    )
    try:
        assert interface_off.history is None
        send_and_process(qapp, listener_off, [caption("She ran home.", 1, "en")])
    finally:
        interface_off.close()
        desktop_off.close()
    assert not off_path.exists()

    # 2. History enabled with KeepFor.NEVER: nothing written; turning it on
    #    writes links, and switching back to NEVER stops writing them.
    tools = english_tools()
    run = save_word(tools, "run")
    desktop, interface, listener = build_wired_app(
        tools, memory_database.uri, history_enabled=True, keep_for=KeepFor.NEVER.value
    )
    try:
        send_and_process(qapp, listener, [caption("She ran away.", 1, "en")])
        assert interface.history is not None
        assert interface.history.recorder.flush()

        desktop.settings.update(history_keep_for=KeepFor.FOREVER.value)
        qapp.processEvents()
        send_and_process(qapp, listener, [caption("They ran home.", 2, "en")])
        assert interface.history.recorder.flush()

        desktop.settings.update(history_keep_for=KeepFor.NEVER.value)
        qapp.processEvents()
        send_and_process(qapp, listener, [caption("He runs fast.", 3, "en")])
    finally:
        interface.close()
        desktop.close()

    assert read_heard(memory_database.uri, run) == ["They ran home."]


def test_saved_word_matching_runs_only_on_history_worker_never_caption_thread(
    qapp: QApplication, memory_database: MemoryDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    tools = english_tools()
    run = save_word(tools, "run")
    threads: list[str] = []
    real_spans = SavedWordMatcher.spans

    def observed_spans(self: SavedWordMatcher, line: str, words: object) -> object:
        threads.append(threading.current_thread().name)
        return real_spans(self, line, words)  # type: ignore[arg-type]

    monkeypatch.setattr(SavedWordMatcher, "spans", observed_spans)

    desktop, interface, listener = build_wired_app(tools, memory_database.uri)
    try:
        send_and_process(
            qapp,
            listener,
            [
                caption("She ran to the station.", 1, "en"),
                caption("He runs every day.", 2, "en"),
            ],
        )
        assert threading.current_thread().name not in threads
    finally:
        interface.close()
        desktop.close()

    assert threads == ["history-store", "history-store"]
    assert read_heard(memory_database.uri, run) == [
        "He runs every day.",
        "She ran to the station.",
    ]


def test_delayed_dictionary_ready_links_heard_in_off_caption_thread(
    qapp: QApplication, memory_database: MemoryDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    tools = chinese_tools(ready=False)
    computer = save_word(tools, "电脑")
    threads: list[str] = []
    real_spans = SavedWordMatcher.spans

    def observed_spans(self: SavedWordMatcher, line: str, words: object) -> object:
        threads.append(threading.current_thread().name)
        return real_spans(self, line, words)  # type: ignore[arg-type]

    monkeypatch.setattr(SavedWordMatcher, "spans", observed_spans)

    desktop, interface, listener = build_wired_app(tools, memory_database.uri)
    ready: list[bool] = []
    desktop.feed.dictionary_ready.connect(lambda: ready.append(True))
    try:
        send_and_process(qapp, listener, [caption("我的电脑又卡了。", 1, "zh")])
        tools.prepare()
        for _ in range(200):
            qapp.processEvents()
            if ready:
                break
            threading.Event().wait(0.01)
        assert ready == [True]
    finally:
        interface.close()
        desktop.close()

    assert threads == ["history-store"]
    assert read_heard(memory_database.uri, computer) == ["我的电脑又卡了。"]


def test_wired_heard_in_keeps_ten_newest_and_reports_batch_cost(
    qapp: QApplication, memory_database: MemoryDatabase
) -> None:
    tools = english_tools()
    run = save_word(tools, "run")
    desktop, interface, listener = build_wired_app(tools, memory_database.uri)
    try:
        assert interface.history is not None
        clock_now = [NOW]

        def step_clock() -> datetime:
            clock_now[0] += timedelta(seconds=1)
            return clock_now[0]

        interface.history._now = step_clock
        send_and_process(
            qapp,
            listener,
            [caption(f"She ran lap {n}.", n, "en") for n in range(HEARD_IN_MOST + 2)],
        )
    finally:
        interface.close()
        desktop.close()

    assert HEARD_IN_MOST == 10
    assert read_heard(memory_database.uri, run) == [
        f"She ran lap {n}." for n in range(11, 1, -1)
    ]


@pytest.mark.timing
def test_saved_word_matching_for_fifty_lines_stays_within_budget() -> None:
    en = EnglishDictionary(english_sample())
    words = tuple(en.words_in("She ran and runs while running home.", "en-frequency"))
    saved_ids = [
        entry.entry_id
        for head in ("run", "she", "home")
        if (entry := en.entry_for_word(head)) is not None
    ]
    from polyglotic_desktop.core.learning.saved_words import SavedWord

    matcher = SavedWordMatcher(
        [SavedWord(eid, "", "", "", "", "", "", NOW) for eid in saved_ids]
    )
    took_match_ms: list[float] = []
    for _ in range(20):
        began = time.perf_counter()
        for _line in range(50):
            matcher.spans("She ran and runs while running home.", words)
        took_match_ms.append((time.perf_counter() - began) * 1000)
    print(f"\n50-line matcher cost (median of 20): {median(took_match_ms):.3f} ms")
    if not budgets_not_judged():
        assert median(took_match_ms) < 5.0
