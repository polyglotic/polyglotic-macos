"""Integration tests for live SqliteCollections wiring across desktop surfaces."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PySide6.QtWidgets import QApplication
from tests.lexicon.sample import chinese_sample
from tests.ui.fakes import tools_for

from polyglotic_desktop.adapters.sqlite_history import SqliteHistory
from polyglotic_desktop.core.collections import CollectionKind
from polyglotic_desktop.core.history import AppCategory, KeepFor, Retention
from polyglotic_desktop.core.lexicon.chinese import ChineseDictionary
from polyglotic_desktop.core.lexicon.entries import DEFAULT_CHINESE_SCHEME
from polyglotic_desktop.main.collections_wiring import (
    COLLECTIONS_FILE,
    CollectionsRuntime,
    wire_collections,
)
from polyglotic_desktop.ports.history import SessionHeader
from polyglotic_desktop.ui_next.collections.page import TranscriptEntry
from polyglotic_desktop.ui_next.history_page import HistoryPage
from polyglotic_desktop.ui_next.save_strip import SaveStripWidget
from polyglotic_desktop.ui_next.views.save_strip import (
    SaveStripState,
    StripLine,
    StripWord,
)
from polyglotic_desktop.ui_next.words_page import WordsPage


def _header(
    sid: str, language: str = "zh", title: str = "Coffee chat"
) -> SessionHeader:
    return SessionHeader(
        id=sid,
        started_at="2026-12-22T01:00:00Z",
        ended_at="2026-12-22T01:10:00Z",
        app_category=AppCategory.VIDEO.value,
        source_id="video",
        languages=language,
        title=title,
        notes="",
        keep=False,
    )


@pytest.mark.real_fs(reason="verifies CollectionsRuntime creates collections.sqlite")
def test_collections_runtime_pins_survive_delete_unkept_and_close(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / COLLECTIONS_FILE
    assert not db_path.exists()
    runtime = CollectionsRuntime(db_path)
    assert db_path.exists()

    travel = runtime.store.create_collection("Travel")
    runtime.store.add_item(travel.id, CollectionKind.TRANSCRIPT, "zh", "s-keep")
    runtime.sync()
    assert runtime.pinned_session_ids() == frozenset({"s-keep"})

    history = SqliteHistory(":memory:", rules=Retention(KeepFor.FOREVER))
    try:
        history.add_session(_header("s-keep", title="Keep me"))
        history.add_session(_header("s-drop", title="Drop me"))
        deleted = history.delete_unkept_sessions(
            discard_audio=False, pinned=runtime.pinned_session_ids()
        )
        assert deleted == ("s-drop",)
        assert history.get_session("s-keep") is not None
        assert history.get_session("s-drop") is None
    finally:
        history.close()

    runtime.close()


@pytest.mark.real_fs(reason="verifies wire_collections creates collections.sqlite")
def test_wire_collections_connects_library_card_strip_and_history(
    qapp: QApplication, tmp_path: Path
) -> None:
    history = SqliteHistory(":memory:", rules=Retention(KeepFor.FOREVER))
    history.add_session(_header("s1", language="zh", title="Tea time"))
    history.add_session(_header("s2", language="zh", title="Morning news"))

    tools = tools_for(ChineseDictionary(chinese_sample()), DEFAULT_CHINESE_SCHEME.id)
    words_page = WordsPage(tools)
    opened: list[tuple[str, int]] = []

    def open_transcript(sid: str, line: int) -> bool:
        opened.append((sid, line))
        return True

    words_page.use_transcript_opener(open_transcript)

    history_page = HistoryPage(
        history,
        retention=Retention(KeepFor.FOREVER),
        learner=tools,
    )
    card = Mock()

    class _Windows:
        def __init__(self) -> None:
            self.card = card
            self.windows: dict[str, object] = {}
            self.collections: object | None = None

        def set_collections(self, store: object | None) -> None:
            self.collections = store
            self.card.set_collections(store)

    windows = _Windows()
    side_panels = SimpleNamespace(shown={})
    transcripts = SimpleNamespace(
        shown={},
        collections=None,
        side_panels=side_panels,
    )
    recorder = SimpleNamespace(pinned_sessions=None)
    interface = SimpleNamespace(
        windows=windows,
        transcripts=transcripts,
        history_page=history_page,
        history=SimpleNamespace(recorder=recorder),
        hub=SimpleNamespace(words=words_page),
    )

    runtime = wire_collections(tmp_path, interface)  # type: ignore[arg-type]
    try:
        store = runtime.store
        assert (tmp_path / COLLECTIONS_FILE).exists()
        assert windows.collections is store
        assert transcripts.collections is store
        assert history_page.collections is store
        card.set_collections.assert_called_once_with(store)
        assert recorder.pinned_sessions == runtime.pinned_session_ids

        # Library Overview / Detail round-trip with live transcript entries
        col = store.create_collection("Travel")
        store.set_quick_save_default(col.id)
        store.add_item(col.id, CollectionKind.TRANSCRIPT, "zh", "s1")
        runtime.sync()

        page = words_page.show_collections()
        page.open_collection(col.id)
        assert page.detail is not None
        entries = words_page._collections_ctrl.transcripts_provider()
        assert any(
            isinstance(e, TranscriptEntry) and e.session_id == "s1" and e.pinned
            for e in entries
        )
        page.open_transcript_wanted.emit("s1")
        assert opened == [("s1", 0)]

        # SaveStrip quick-save default applies collection to saved sentence
        state = SaveStripState(
            [
                StripLine(
                    line_index=0,
                    line_id="l1",
                    line_key=1,
                    caption_id="c1",
                    source_id="video",
                    speaker="Speaker",
                    language="zh",
                    translation="hello",
                    translation_language="en",
                    heard_original="你好",
                    original="你好",
                    words=(StripWord(0, 0, 0, "l1", 1, "你好", 0, 2),),
                    session_id="s1",
                    line_number=1,
                )
            ],
            0,
            0,
        )
        strip = SaveStripWidget(state, collections=store)
        apply_saved = strip.capture_collection_save(language="zh")
        assert apply_saved is not None
        apply_saved("sent-1")
        assert store.collections_for_item(CollectionKind.SENTENCE, "zh", "sent-1") == (
            col.id,
        )
        strip.close_strip()

        # History tile displays pinned collection and retention honors snapshot
        assert history_page._session_collections == {"s1": ("Travel",)}
        assert runtime.pinned_session_ids() == frozenset({"s1"})

        # Deleting a collected session removes its collection membership
        from polyglotic_desktop.ui_next.history.retention import offer_delete_undo

        deleted_snapshot = history.delete_session_for_undo("s1")
        assert deleted_snapshot is not None
        offer_delete_undo(history_page, (deleted_snapshot,))
        history_page._finalize_pending_undo(closing=True)
        assert not store.has_transcript("s1")
        assert runtime.pinned_session_ids() == frozenset()
    finally:
        history_page._close_session()
        qapp.processEvents()
        runtime.close()
        history.close()


def test_unsave_preserves_collection_membership_until_undo_finalizes(
    qapp: QApplication,
) -> None:
    from datetime import UTC, datetime

    from PySide6.QtWidgets import QWidget

    from polyglotic_desktop.adapters.sqlite_collections import SqliteCollections
    from polyglotic_desktop.core.learning.sentences import SentenceId, SentencePart
    from polyglotic_desktop.core.listening.captions import Language
    from polyglotic_desktop.core.listening.sources import SourceId
    from polyglotic_desktop.core.listening.timing import CaptionId
    from polyglotic_desktop.ui_next.kit.line_actions import SavedOccurrences
    from polyglotic_desktop.ui_next.line_bookmarks import LineBookmarkController
    from polyglotic_desktop.ui_next.views.captions import CaptionRow, Line, RowKind
    from polyglotic_desktop.ui_next.views.sentences import saved_key

    tools = tools_for(ChineseDictionary(chinese_sample()), DEFAULT_CHINESE_SCHEME.id)
    vocab = tools.vocabulary
    saved = vocab.save_sentence(
        (SentencePart("你好", "hello"),),
        "你好",
        "hello",
        spoken_language="zh",
        translation_language="en",
    )
    store = SqliteCollections(":memory:")
    try:
        col = store.create_collection("Travel")
        store.add_item(col.id, CollectionKind.SENTENCE, "zh", str(saved.id))
        line = Line(
            key=1,
            source=SourceId("video"),
            by_you=False,
            rows=(
                CaptionRow("你好", RowKind.ORIGINAL, Language("zh"), 0, True),
                CaptionRow("hello", RowKind.TRANSLATION, Language("en"), 0, False),
            ),
            live=False,
            provisional=False,
            started_at=datetime(2026, 12, 22, tzinfo=UTC),
            caption_id=CaptionId("c1"),
            heard=(Language("zh"),),
        )
        bookmarks = SavedOccurrences()
        bookmarks.entries[saved_key(line)] = (vocab, SentenceId(saved.id))
        host = QWidget()
        host.learner = tools  # type: ignore[attr-defined]
        host.line_for = lambda _cid: None  # type: ignore[attr-defined]
        host.sentence_vocabulary = lambda _lang, cb: cb(vocab)  # type: ignore[attr-defined]
        controller = LineBookmarkController(
            host,  # type: ignore[arg-type]
            bookmarks,
            lambda: None,
            caption=True,
        )

        def _cleanup(lang: str, sid: str) -> None:
            store.remove_item(CollectionKind.SENTENCE, lang, str(sid))

        controller.on_unsave_finalized = _cleanup

        # Unsave while Undo is pending: membership stays intact.
        controller._unsave(saved_key(line), None)
        assert store.collections_for_item(
            CollectionKind.SENTENCE, "zh", str(saved.id)
        ) == (col.id,)

        # Undo restores sentence and preserves membership.
        assert controller.undo()
        assert store.collections_for_item(
            CollectionKind.SENTENCE, "zh", str(saved.id)
        ) == (col.id,)

        # Second unsave finalized: membership is removed.
        controller._unsave(saved_key(line), None)
        controller._undo.clear()
        assert (
            store.collections_for_item(CollectionKind.SENTENCE, "zh", str(saved.id))
            == ()
        )
        host.deleteLater()
    finally:
        store.close()


def test_save_strip_capture_collection_save_survives_delete(
    qapp: QApplication,
) -> None:
    import shiboken6

    from polyglotic_desktop.adapters.sqlite_collections import SqliteCollections

    store = SqliteCollections(":memory:")
    try:
        col = store.create_collection("Travel")
        state = SaveStripState(
            [
                StripLine(
                    line_index=0,
                    line_id="l1",
                    line_key=1,
                    caption_id="c1",
                    source_id="video",
                    speaker="Speaker",
                    language="zh",
                    translation="hello",
                    translation_language="en",
                    heard_original="你好",
                    original="你好",
                    words=(StripWord(0, 0, 0, "l1", 1, "你好", 0, 2),),
                    session_id="s1",
                    line_number=1,
                )
            ],
            0,
            0,
        )
        strip = SaveStripWidget(state, collections=store)
        assert strip.collection_picker is not None
        strip.collection_picker.select_collection(col.id)
        apply_collection = strip.capture_collection_save(language="zh")
        assert apply_collection is not None
        shiboken6.delete(strip)
        apply_collection("sent-async")
        assert store.collections_for_item(
            CollectionKind.SENTENCE, "zh", "sent-async"
        ) == (col.id,)
    finally:
        store.close()


def test_collections_page_mutations_sync_pins_and_history(
    qapp: QApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    from polyglotic_desktop.adapters.sqlite_collections import SqliteCollections
    from polyglotic_desktop.main import collections_wiring

    monkeypatch.setattr(
        collections_wiring,
        "SqliteCollections",
        lambda _path: SqliteCollections(":memory:"),
    )
    history = SqliteHistory(":memory:", rules=Retention(KeepFor.FOREVER))
    history.add_session(_header("s1", language="zh", title="Tea time"))
    tools = tools_for(ChineseDictionary(chinese_sample()), DEFAULT_CHINESE_SCHEME.id)
    words_page = WordsPage(tools)
    history_page = HistoryPage(
        history, retention=Retention(KeepFor.FOREVER), learner=tools
    )
    card = Mock()

    class _Windows:
        def __init__(self) -> None:
            self.card = card
            self.windows: dict[str, object] = {}
            self.collections: object | None = None

        def set_collections(self, store: object | None) -> None:
            self.collections = store
            self.card.set_collections(store)

    interface = SimpleNamespace(
        windows=_Windows(),
        transcripts=SimpleNamespace(
            shown={}, collections=None, side_panels=SimpleNamespace(shown={})
        ),
        history_page=history_page,
        history=SimpleNamespace(recorder=SimpleNamespace(pinned_sessions=None)),
        hub=SimpleNamespace(words=words_page),
    )
    runtime = wire_collections(Path("memory-profile"), interface)  # type: ignore[arg-type]
    try:
        page = words_page.show_collections()
        cid = page.create_collection("Travel")
        assert cid is not None
        runtime.store.add_item(cid, CollectionKind.TRANSCRIPT, "zh", "s1")
        runtime.sync()
        assert runtime.pinned_session_ids() == frozenset({"s1"})
        assert history_page._session_collections == {"s1": ("Travel",)}

        page.rename_collection(cid, "Trips")
        assert history_page._session_collections == {"s1": ("Trips",)}

        page._remove_item(cid, CollectionKind.TRANSCRIPT.value, "zh", "s1")
        assert runtime.pinned_session_ids() == frozenset()
        assert history_page._session_collections == {}

        runtime.store.add_item(cid, CollectionKind.TRANSCRIPT, "zh", "s1")
        runtime.sync()
        assert runtime.pinned_session_ids() == frozenset({"s1"})
        assert page.delete_collection(cid)
        assert runtime.pinned_session_ids() == frozenset()
        assert history_page._session_collections == {}
    finally:
        history_page._close_session()
        qapp.processEvents()
        runtime.close()
        history.close()


def test_wired_transcript_click_opens_history_session_and_avoids_n_plus_one(
    qapp: QApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    from polyglotic_desktop.adapters.sqlite_collections import SqliteCollections
    from polyglotic_desktop.main import collections_wiring
    from polyglotic_desktop.ui_next.collections.page import (
        TAB_SENTENCES,
        TAB_TRANSCRIPTS,
    )

    monkeypatch.setattr(
        collections_wiring,
        "SqliteCollections",
        lambda _path: SqliteCollections(":memory:"),
    )
    history = SqliteHistory(":memory:", rules=Retention(KeepFor.FOREVER))
    for i in range(120):
        day = (i // 5) + 1
        hour = (i % 5) * 2
        history.add_session(
            SessionHeader(
                id=f"s{i:03d}",
                started_at=f"2026-12-{day:02d}T{hour:02d}:00:00Z",
                ended_at=f"2026-12-{day:02d}T{hour:02d}:10:00Z",
                app_category=AppCategory.VIDEO.value,
                source_id="video",
                languages="zh",
                title=f"Session {i:03d}",
                notes="",
                keep=False,
            )
        )

    tools = tools_for(ChineseDictionary(chinese_sample()), DEFAULT_CHINESE_SCHEME.id)
    words_page = WordsPage(tools)
    history_page = HistoryPage(
        history, retention=Retention(KeepFor.FOREVER), learner=tools
    )
    navigated: list[str] = []
    window = SimpleNamespace(go_to=navigated.append)
    card = Mock()

    class _Windows:
        def __init__(self) -> None:
            self.card = card
            self.windows: dict[str, object] = {}
            self.collections: object | None = None

        def set_collections(self, store: object | None) -> None:
            self.collections = store
            self.card.set_collections(store)

    interface = SimpleNamespace(
        windows=_Windows(),
        transcripts=SimpleNamespace(
            shown={}, collections=None, side_panels=SimpleNamespace(shown={})
        ),
        history_page=history_page,
        history=SimpleNamespace(recorder=SimpleNamespace(pinned_sessions=None)),
        hub=SimpleNamespace(words=words_page, window=window),
    )

    runtime = wire_collections(Path("memory-profile"), interface)  # type: ignore[arg-type]
    try:
        cid = runtime.store.create_collection("Big Topic").id
        for i in range(120):
            runtime.store.add_item(cid, CollectionKind.TRANSCRIPT, "zh", f"s{i:03d}")

        queries = {"list_sessions": 0, "line_count": 0}
        orig_list = history.list_sessions
        orig_count = history.line_count

        def spy_list(*args, **kwargs):
            queries["list_sessions"] += 1
            return orig_list(*args, **kwargs)

        def spy_count(*args, **kwargs):
            queries["line_count"] += 1
            return orig_count(*args, **kwargs)

        monkeypatch.setattr(history, "list_sessions", spy_list)
        monkeypatch.setattr(history, "line_count", spy_count)

        words_page.collections.open_collection(cid)
        qapp.processEvents()
        assert queries["line_count"] == 0
        assert queries["list_sessions"] <= 2
        assert words_page.collections_detail.built_tabs == frozenset({TAB_SENTENCES})

        # Clicking a transcript row opens that exact session inside History.
        words_page.tabs.setCurrentIndex(TAB_TRANSCRIPTS)
        qapp.processEvents()
        listing = words_page.collections_detail.transcript_list
        row = listing.find_row("s042")
        assert row >= 0
        listing.itemClicked.emit(listing.item(row))
        qapp.processEvents()
        assert navigated == ["history"]
        assert history_page.session is not None
        assert history_page.session.header.id == "s042"
    finally:
        history_page._close_session()
        qapp.processEvents()
        runtime.close()
        history.close()


def test_transcripts_provider_includes_pinned_session_older_than_limit() -> None:
    runtime = CollectionsRuntime(":memory:")
    try:
        col = runtime.store.create_collection("Archive")
        runtime.store.add_item(col.id, CollectionKind.TRANSCRIPT, "zh", "s-old")
        runtime.sync()

        recent = [_header(f"s-{i:04d}", title=f"Recent {i}") for i in range(500)]
        old = SessionHeader(
            id="s-old",
            started_at="2020-01-01T00:00:00Z",
            ended_at="2020-01-01T00:10:00Z",
            app_category=AppCategory.VIDEO.value,
            source_id="video",
            languages="zh",
            title="Old pinned",
            notes="",
            keep=False,
        )
        archive = SimpleNamespace(
            list_sessions=lambda *, limit: recent[:limit],
            get_session=lambda sid: old if sid == "s-old" else None,
        )
        page = SimpleNamespace(archive=archive, _recorded_audio=frozenset({"s-old"}))
        entries = runtime.transcripts_provider(page)()  # type: ignore[arg-type]
        ids = [e.session_id for e in entries]
        assert len(entries) == 501
        assert ids[-1] == "s-old"
        assert entries[-1].pinned is True
        assert entries[-1].has_audio is True
    finally:
        runtime.close()
