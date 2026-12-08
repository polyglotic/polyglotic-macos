"""Words by keyboard: selection, arrow/jump navigation, Delete/Undo, Ctrl+C,
text-field safety, clip lifecycle, sync round-trip, toast input flags, and
caption-window click-focus Ctrl+C (polyglotic-hq 1424).

Plain-Python unit checks for `views.list_selection` plus offscreen Qt checks
through the real `Vocabulary`, `ClipStore`, `ClipRecorder`, `WordsPage` and
`CaptionWindow`.
"""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import Mock

import pytest
import soundfile as sf
from PySide6.QtCore import QEvent, QPointF, Qt
from PySide6.QtGui import QGuiApplication, QKeyEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QWidget
from tests.learning.fakes import Clock
from tests.lexicon.sample import chinese_sample
from tests.sandbox.test_caption_selection_journeys import SAID, drag, last_two, point
from tests.ui.fakes import tools_for
from tests.ui_next import test_lookup_card as cards
from tests.ui_next.test_lookup_card import mouse, window
from tests.ui_next.test_words import (
    entry,
    open_tab,
    page,
    settle,
    tools,
    windows_deleted,
)
from tests.ui_next.test_words_sentences import _Speaker, originals, rows, save

from polyglotic_desktop.adapters.sqlite_learning import SqliteLearningStore
from polyglotic_desktop.core.learning.lookups import LookupContext
from polyglotic_desktop.core.learning.sentences import SavedSentence, SentencePart
from polyglotic_desktop.core.learning.vocabulary import Vocabulary
from polyglotic_desktop.core.lexicon.chinese import ChineseDictionary
from polyglotic_desktop.core.shared import EntryId, WordSaved, WordUnsaved
from polyglotic_desktop.core.shared.tunables import declarations
from polyglotic_desktop.platform.clip_recorder import ClipRecorder
from polyglotic_desktop.platform.clip_store import ClipStore
from polyglotic_desktop.ports.clips import ClipMode
from polyglotic_desktop.ports.learning import StoredCategory, StoredSentence
from polyglotic_desktop.ui.learning import LearningTools
from polyglotic_desktop.ui_next import list_keys
from polyglotic_desktop.ui_next.caption_windows import CaptionWindows
from polyglotic_desktop.ui_next.selection_reading import SelectionReading
from polyglotic_desktop.ui_next.toast import (
    current_toast,
    hide_toast,
    show_toast,
    toast_text,
)
from polyglotic_desktop.ui_next.views.list_selection import (
    UNDO_TOAST_SEC,
    WORDS_PAGE_STEP,
    WORDS_UNDO_DEPTH,
    ListSelection,
    NavKey,
    UndoEntry,
    UndoStack,
    sentences_copy_text,
    words_copy_text,
)
from polyglotic_desktop.ui_next.views.words import WordText
from polyglotic_desktop.ui_next.word_speech import WordSpeech
from polyglotic_desktop.ui_next.word_table import Column, WordTable
from polyglotic_desktop.ui_next.words_page import WordsPage, word_note_editor

windows = cards.windows
keys = cards.keys
problem = cards.problem
__all__ = ["keys", "page", "problem", "tools", "windows", "windows_deleted"]

UNTOUCHED = "clipboard before test"
PUBLIC_AUDIO = (
    Path(__file__).resolve().parents[1] / "audio/fleurs-en-10098964113747380446.flac"
)


def _sqlite_sentence_tools(
    path: Path, clock: Clock
) -> tuple[LearningTools, SqliteLearningStore]:
    dictionary = ChineseDictionary(chinese_sample())
    dictionary.prepare()

    def facts(entry_id: EntryId, scheme: str):
        found = dictionary.entry(entry_id)
        return found.facts(scheme) if found else None

    store = SqliteLearningStore(path)
    vocabulary = Vocabulary(store, facts, "hsk-2025", clock)
    return LearningTools(vocabulary, dictionary), store


def _legacy_sentences(store: SqliteLearningStore, at: datetime) -> None:
    store.save_category(StoredCategory("saved", "Saved", "#6fc3ff", 0))
    for sentence_id in ("a", "b", "c"):
        store.save_sentence(
            StoredSentence(
                sentence_id,
                f"Sentence {sentence_id.upper()}",
                "",
                (),
                "en",
                "saved",
                at,
            )
        )


def _shown_sentence_ids(words: WordsPage) -> list[str]:
    """Sentence identities in the order the learner can see them."""
    settle()
    return [row.sentence_id for row in rows(words)]


def _show_sqlite_words(tools: LearningTools) -> WordsPage:
    words = WordsPage(tools, None)
    tools.changed.connect(words.learning_changed)
    words.resize(900, 700)
    words.show()
    settle()
    return words


@pytest.fixture(autouse=True)
def clean_clipboard_and_toast() -> None:
    QGuiApplication.clipboard().setText(UNTOUCHED)
    hide_toast()


def _send_key(
    target: QWidget,
    key: Qt.Key,
    modifiers: Qt.KeyboardModifier = Qt.KeyboardModifier.NoModifier,
    *,
    auto_repeat: bool = False,
) -> QKeyEvent:
    event = QKeyEvent(QEvent.Type.KeyPress, key, modifiers, "", auto_repeat)
    QApplication.sendEvent(target, event)
    return event


def _click_table_cell(
    table: WordTable,
    row: int,
    column: Column,
    *,
    double: bool = False,
    modifiers: Qt.KeyboardModifier = Qt.KeyboardModifier.NoModifier,
) -> None:
    col = table.words.columns.index(column)
    rect = table.visualRect(table.words.index(row, col))
    if double:
        QTest.mouseDClick(
            table.viewport(), Qt.MouseButton.LeftButton, modifiers, rect.center()
        )
    else:
        QTest.mouseClick(
            table.viewport(), Qt.MouseButton.LeftButton, modifiers, rect.center()
        )
    settle()


# -- pure-Python selection, tile-grid navigation and undo stack -------------------------


def test_list_selection_supports_tile_grid_navigation_shift_and_o1_deltas() -> None:
    sel = ListSelection()
    assert sel.click(0, 12) == {0}
    target, changed = sel.step(NavKey.RIGHT, 12, columns=3)
    assert (target, changed, sel.ordered()) == (1, {0, 1}, [1])
    target, changed = sel.step(NavKey.DOWN, 12, columns=3)
    assert (target, changed, sel.ordered()) == (4, {1, 4}, [4])
    target, changed = sel.step(NavKey.LEFT, 12, columns=3)
    assert (target, changed, sel.ordered()) == (3, {3, 4}, [3])
    # In a 1-column list Left/Right are not intercepted.
    assert sel.step(NavKey.LEFT, 12, columns=1) == (None, set())
    assert sel.step(NavKey.RIGHT, 12, columns=1) == (None, set())
    # Shift extends and returns only the newly added indices.
    target, changed = sel.step(NavKey.DOWN, 12, extend=True, columns=1)
    assert (target, changed, sel.ordered()) == (4, {4}, [3, 4])
    target, changed = sel.step(NavKey.END, 12, extend=False, columns=1)
    assert (target, sel.ordered()) == (11, [11])
    target, changed = sel.step(NavKey.HOME, 12, extend=False, columns=1)
    assert (target, sel.ordered()) == (0, [0])
    target, _ = sel.step(NavKey.PAGE_DOWN, 12, extend=False, page_step=5)
    assert target == 5
    target, _ = sel.step(NavKey.PAGE_UP, 12, extend=False, page_step=5)
    assert target == 0
    assert sel.select_all(4) == {1, 2, 3}
    assert sel.clear() == {0, 1, 2, 3}
    assert not sel.has_selection


def test_undo_stack_bounds_depth_and_finalizes_evicted_or_expired_entries() -> None:
    restored: list[int] = []
    finalized: list[int] = []
    stack = UndoStack(depth=lambda: 2)
    e1 = stack.push(lambda: restored.append(1), lambda: finalized.append(1))
    e2 = stack.push(lambda: restored.append(2), lambda: finalized.append(2))
    assert len(stack) == 2 and finalized == []
    # Third push evicts e1 and runs its finalize hook.
    e3 = stack.push(lambda: restored.append(3), lambda: finalized.append(3))
    assert finalized == [1]
    assert not stack.undo_entry(e1)  # already evicted
    assert stack.undo_entry(e2)
    assert restored == [2]
    assert not stack.undo_entry(e2)  # never double-undone
    # Expiring e3 finalizes and removes it without restoring.
    assert stack.finalize_through(e3) == 1
    assert finalized == [1, 3]
    assert stack.finalize_through(e3) == 0
    assert e3.done and not stack.available


def test_undo_stack_expiry_finalizes_its_entry_and_every_older_one() -> None:
    """1424 REWORK 2: B's toast replaced A's, so B's expiry finalizes A too,
    and Ctrl+Z steps back B then A only while the toast is up."""
    restored: list[str] = []
    finalized: list[str] = []
    stack = UndoStack(depth=lambda: 5)

    def push(name: str) -> UndoEntry:
        return stack.push(lambda: restored.append(name), lambda: finalized.append(name))

    push("A")
    push("B")
    assert stack.undo() and stack.undo()
    assert restored == ["B", "A"] and finalized == []

    push("A2")
    b = push("B2")
    c = push("C2")
    assert stack.finalize_through(b) == 2
    assert finalized == ["A2", "B2"]
    assert len(stack) == 1 and stack.undo() and restored[-1] == "C2"
    assert stack.finalize_through(c) == 0  # undone already, never finalized

    # An undone newest entry still finalizes the older ones when its toast ends.
    push("A3")
    b = push("B3")
    assert stack.undo() and restored[-1] == "B3"
    assert stack.finalize_through(b) == 1
    assert finalized[-1] == "A3" and not stack.available


def test_copy_formatters_and_tunables_are_declared() -> None:
    now = datetime(2026, 12, 2, 12, 0, tzinfo=UTC)
    s1 = SavedSentence("id1", "我的电脑", "My computer", (), "saved", now)
    s2 = SavedSentence("id2", "你好", "", (), "saved", now)
    assert sentences_copy_text([s1, s2]) == "我的电脑\nMy computer\n你好"
    assert (
        words_copy_text([WordText("电脑", "電腦", "diàn nǎo", "computer"), None])
        == "电脑"
    )
    declared = declarations()
    for item in (WORDS_UNDO_DEPTH, WORDS_PAGE_STEP, UNDO_TOAST_SEC):
        assert item.name in declared


def test_equal_time_legacy_sentences_keep_order_across_reopen(
    tmp_path: Path,
) -> None:
    path = tmp_path / "learning.sqlite"
    at = datetime(2026, 12, 3, 1, tzinfo=UTC)
    tools, store = _sqlite_sentence_tools(path, Clock(at))
    _legacy_sentences(store, at)
    assert [sentence.id for sentence in store.saved_sentences()] == ["c", "b", "a"]
    assert [sentence.id for sentence in tools.vocabulary.sentences] == ["c", "b", "a"]
    store.close()

    reopened_tools, reopened = _sqlite_sentence_tools(path, Clock(at))
    assert [sentence.id for sentence in reopened.saved_sentences()] == ["c", "b", "a"]
    assert [sentence.id for sentence in reopened_tools.vocabulary.sentences] == [
        "c",
        "b",
        "a",
    ]
    reopened.close()


def test_equal_time_undo_does_not_make_an_older_sentence_newest(
    tmp_path: Path,
) -> None:
    path = tmp_path / "learning.sqlite"
    at = datetime(2026, 12, 3, 1, tzinfo=UTC)
    clock = Clock(at)
    tools, store = _sqlite_sentence_tools(path, clock)
    _legacy_sentences(store, at)
    words = _show_sqlite_words(tools)

    shown = rows(words)
    assert [row.sentence_id for row in shown] == ["c", "b", "a"]
    clock.advance(seconds=1)
    QTest.mouseClick(shown[1], Qt.MouseButton.LeftButton)
    QTest.keyClick(shown[1], Qt.Key.Key_Delete)
    settle()
    assert _shown_sentence_ids(words) == ["c", "a"]
    QTest.keyClick(words, Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier)
    settle()
    assert _shown_sentence_ids(words) == ["c", "b", "a"]
    assert tools.vocabulary.sentence("b").saved_at == at  # type: ignore[union-attr]
    words.close()
    store.close()

    reopened_tools, reopened = _sqlite_sentence_tools(path, Clock(at))
    reopened_words = _show_sqlite_words(reopened_tools)
    assert _shown_sentence_ids(reopened_words) == ["c", "b", "a"]
    assert reopened_tools.vocabulary.sentence("b").saved_at == at  # type: ignore[union-attr]
    reopened_words.close()
    reopened.close()


def test_fresh_save_is_newest_when_clock_does_not_advance(tmp_path: Path) -> None:
    path = tmp_path / "learning.sqlite"
    at = datetime(2026, 12, 3, 1, tzinfo=UTC)
    clock = Clock(at)
    tools, store = _sqlite_sentence_tools(path, clock)
    _legacy_sentences(store, at)
    words = _show_sqlite_words(tools)

    equal = tools.vocabulary.save_sentence((), "Equal clock", "", "saved", "en")
    assert equal.saved_at == at.replace(microsecond=1)
    assert _shown_sentence_ids(words)[0] == equal.id

    clock.now = at - timedelta(seconds=1)
    earlier = tools.vocabulary.save_sentence((), "Earlier clock", "", "saved", "en")
    assert earlier.saved_at == at.replace(microsecond=2)
    assert _shown_sentence_ids(words)[:2] == [earlier.id, equal.id]
    words.close()
    store.close()

    reopened_tools, reopened = _sqlite_sentence_tools(path, Clock(at))
    reopened_words = _show_sqlite_words(reopened_tools)
    assert _shown_sentence_ids(reopened_words)[:2] == [earlier.id, equal.id]
    reopened_words.close()
    reopened.close()


# -- Sync round-trip for restored words -------------------------------------------------


def test_restore_word_survives_server_sync() -> None:
    tools = tools_for(ChineseDictionary(chinese_sample()), "hsk-2025")
    vocab = tools.vocabulary
    clock = vocab._clock
    assert isinstance(clock, Clock)
    events: list[object] = []
    vocab.subscribe(events.append)

    word_id = entry(tools, "电脑")
    t0 = clock()
    vocab.save(
        word_id, "电脑", "電腦", "diàn nǎo", "computer", "saved", LookupContext("")
    )
    saved_w = vocab.saved_word(word_id)
    assert saved_w is not None and saved_w.saved_at == t0

    clock.advance(seconds=60)
    t1 = clock()
    vocab.unsave(word_id)
    unsaved = [e for e in events if isinstance(e, WordUnsaved)]
    assert unsaved and unsaved[-1].at == t1

    clock.advance(seconds=5)
    t2 = clock()
    vocab.restore_word(saved_w)
    saved_events = [e for e in events if isinstance(e, WordSaved)]
    at_restore = saved_events[-1].at
    assert at_restore == t2 and at_restore > t1
    restored = vocab.saved_word(word_id)
    assert restored is not None and restored.saved_at == t0

    # Server keeps the latest event (WordSaved at at_restore > t1); syncing back keeps W.
    latest_server_event = max(
        [e for e in events if isinstance(e, (WordSaved, WordUnsaved))],
        key=lambda e: e.at,
    )
    assert isinstance(latest_server_event, WordSaved)
    vocab.apply_from_server([latest_server_event], tools.describe)
    still = vocab.saved_word(word_id)
    assert still is not None and still.saved_at == t0


# -- Toast input flags for clickable Undo pills -----------------------------------------


def test_toast_with_action_takes_input_and_restores_click_through_on_dismiss(
    page: WordsPage,
) -> None:
    toast = show_toast("Sentence removed — Undo", page, action=lambda: None)
    assert toast.isVisible()
    assert not (toast.windowFlags() & Qt.WindowType.WindowTransparentForInput)
    assert not toast.testAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
    assert toast.focusPolicy() == Qt.FocusPolicy.NoFocus

    toast.dismiss()
    assert not toast.isVisible()
    assert bool(toast.windowFlags() & Qt.WindowType.WindowTransparentForInput)
    assert toast.testAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)

    passive = show_toast("Copied to clipboard", page)
    assert bool(passive.windowFlags() & Qt.WindowType.WindowTransparentForInput)
    assert passive.testAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)

    # Clicking an Undo pill clears expired and hides BEFORE action() runs, so
    # an action that shows a replacement toast isn't dismissed by the old pill.
    expired_called = False

    def mark_expired() -> None:
        nonlocal expired_called
        expired_called = True

    def replace_toast() -> None:
        show_toast("Restored", page)

    undo_toast = show_toast(
        "Sentence removed — Undo",
        page,
        action=replace_toast,
        expired=mark_expired,
    )
    QTest.mouseClick(
        undo_toast, Qt.MouseButton.LeftButton, pos=undo_toast.rect().center()
    )
    assert not expired_called
    assert toast_text() == "Restored"


# -- Clean quit & toast expiry with real ClipStore + ClipRecorder -----------------------


def test_clean_quit_flushes_words_undo_before_clips_close(
    tmp_path: Path, qapp: QApplication
) -> None:
    samples, rate = sf.read(PUBLIC_AUDIO, dtype="float32")
    assert rate == 16000
    clip_path = tmp_path / "audio-clips.sqlite"
    store = ClipStore(clip_path)
    clips = ClipRecorder(store, clock=lambda: 0)
    tools = tools_for(ChineseDictionary(chinese_sample()), "hsk-2025")
    tools.vocabulary.sentence_clips = clips
    words_page = WordsPage(tools, None)
    tools.changed.connect(words_page.learning_changed)
    words_page.use_clips(clips.has)
    words_page.resize(900, 700)
    words_page.show()
    words_page.activateWindow()

    clips_closed = False
    clock = tools.vocabulary._clock
    assert isinstance(clock, Clock)
    try:
        clips.start("app", "Public fixture", ClipMode.SENTENCE)
        clips.frame("app", 0, samples)
        clips.mark("app", "c1", 1, 2)
        clips.mark("app", "c2", 1, 2)
        # The clock moves between saves so the newest-first order is fixed.
        clock.advance(seconds=1)
        s1 = tools.vocabulary.save_sentence(
            (SentencePart("第一句", "First", (), "Fixture"),),
            "第一句",
            "First",
            "saved",
            "en",
            captions=[("app", "c1")],
        )
        clock.advance(seconds=1)
        s2 = tools.vocabulary.save_sentence(
            (SentencePart("第二句", "Second", (), "Fixture"),),
            "第二句",
            "Second",
            "saved",
            "en",
            captions=[("app", "c2")],
        )
        clips.drain()
        settle()
        assert store.has(s1.id) and store.has(s2.id)

        # Delete s2 (newest, row 0) -> marked & hidden while Undo toast is up;
        # toast expiry physically deletes the recording.
        shown = rows(words_page)
        assert shown[0].sentence_id == s2.id
        QTest.mouseClick(shown[0], Qt.MouseButton.LeftButton)
        _send_key(shown[0], Qt.Key.Key_Delete)
        clips.drain()
        settle()
        assert not store.has(s2.id)
        assert [r.key for r in store.recordings()] == [s1.id]
        toast = current_toast()
        assert toast is not None
        toast.dismiss()
        clips.drain()
        with sqlite3.connect(clip_path) as db:
            assert (
                db.execute(
                    "SELECT count(*) FROM recordings WHERE id=?", (s2.id,)
                ).fetchone()[0]
                == 0
            )

        # Delete s1 -> marked & hidden; clean quit flushes undo BEFORE clips.close().
        shown = rows(words_page)
        assert shown[0].sentence_id == s1.id
        QTest.mouseClick(shown[0], Qt.MouseButton.LeftButton)
        _send_key(shown[0], Qt.Key.Key_Delete)
        clips.drain()
        settle()
        assert not store.has(s1.id)

        # Shutdown sequence from main.py: flush_undo() BEFORE clips.close(), then destroy.
        words_page.flush_undo()
        clips.close()
        clips_closed = True
    finally:
        words_page.flush_undo()  # a no-op once the quit sequence above ran
        if not clips_closed:
            clips.close()
        words_page.close()
        words_page.deleteLater()
        QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)

    assert not store.has(s1.id)
    with sqlite3.connect(clip_path) as db:
        assert db.execute("SELECT count(*) FROM recordings").fetchone()[0] == 0
        assert db.execute("SELECT count(*) FROM blocks").fetchone()[0] == 0


def test_toast_expiry_after_two_deletes_finalizes_both_clips_and_never_inverts_undo(
    page: WordsPage, tools: LearningTools
) -> None:
    """1424 REWORK 2 (desk 1429 skeleton 2): the second removal's toast
    replaces the first's, so its expiry finalizes both removals."""
    page.activateWindow()
    clips = Mock()
    tools.vocabulary.sentence_clips = clips
    save(tools, "第一句", "First")
    save(tools, "第二句", "Second")
    settle()
    first_id, second_id = [s.id for s in tools.vocabulary.sentences]

    shown = rows(page)
    assert [r.sentence_id for r in shown] == [first_id, second_id]
    QTest.mouseClick(shown[0], Qt.MouseButton.LeftButton)
    _send_key(shown[0], Qt.Key.Key_Delete)  # removes first_id
    settle()
    left = rows(page)
    assert [r.sentence_id for r in left] == [second_id]
    _send_key(left[0], Qt.Key.Key_Delete)  # removes second_id: replaces the toast
    settle()
    assert not rows(page)
    assert clips.delete_sentence.call_count == 0
    assert len(page.undo_stack) == 2

    toast = current_toast()
    assert toast is not None
    toast.dismiss()  # the second toast expires: both removals are finalized
    deleted = {call.args[0] for call in clips.delete_sentence.call_args_list}
    assert deleted == {first_id, second_id}
    assert not page.undo_stack.available  # Ctrl+Z can't bring first_id back alone
    _send_key(page, Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier)
    settle()
    assert not rows(page) and tools.vocabulary.sentences == []


# -- Saved sentences keyboard selection, delete, undo, copy and safety ------------------


def test_arrow_keys_shift_extend_jump_ctrl_a_and_escape_on_sentences(
    page: WordsPage, tools: LearningTools
) -> None:
    page.activateWindow()
    for n in range(15):
        save(tools, f"第{n}句", f"Sentence {n}")
    settle()
    card = page.first.sentences
    shown = rows(page)
    assert len(shown) == 15

    # Click selects and focuses; Down and Up move; Shift+Down extends.
    QTest.mouseClick(shown[0], Qt.MouseButton.LeftButton)
    assert [r.selected for r in shown[:3]] == [True, False, False]
    assert shown[0].hasFocus()

    _send_key(shown[0], Qt.Key.Key_Down)
    assert [r.selected for r in shown[:3]] == [False, True, False]
    assert shown[1].hasFocus()

    _send_key(shown[1], Qt.Key.Key_Up)
    assert [r.selected for r in shown[:3]] == [True, False, False]
    assert shown[0].hasFocus()

    _send_key(shown[0], Qt.Key.Key_Down)
    _send_key(shown[1], Qt.Key.Key_Down, Qt.KeyboardModifier.ShiftModifier)
    _send_key(shown[2], Qt.Key.Key_Down, Qt.KeyboardModifier.ShiftModifier)
    assert [r.sentence_id for r in shown[1:4]] == [
        s.id for s in card.selected_sentences()
    ]

    # Home / End / PageDown / PageUp jump.
    _send_key(shown[3], Qt.Key.Key_End)
    assert [s.id for s in card.selected_sentences()] == [shown[-1].sentence_id]
    _send_key(shown[-1], Qt.Key.Key_Home)
    assert [s.id for s in card.selected_sentences()] == [shown[0].sentence_id]
    _send_key(shown[0], Qt.Key.Key_PageDown)
    assert [s.id for s in card.selected_sentences()] == [
        shown[WORDS_PAGE_STEP.value].sentence_id
    ]
    _send_key(shown[WORDS_PAGE_STEP.value], Qt.Key.Key_PageUp)
    assert [s.id for s in card.selected_sentences()] == [shown[0].sentence_id]

    # Ctrl+A selects everything shown after search/filter (1, 10..14 -> 6 of 15).
    card.search.setText("1")
    card._searching.stop()
    card.refresh()
    settle()
    filtered = rows(page)
    assert len(filtered) == 6
    filtered[0].setFocus()
    _send_key(filtered[0], Qt.Key.Key_A, Qt.KeyboardModifier.ControlModifier)
    assert len(card.selected_sentences()) == len(filtered)

    # First Escape clears selection; second Escape stops speech as before.
    speaker = _Speaker()
    reading = SelectionReading(speaker)
    page.use_say_it(reading)
    page.use_speech(WordSpeech(speaker))
    filtered[0].play.click()
    assert reading.reading is not None
    _send_key(filtered[0], Qt.Key.Key_Escape)
    assert card.selected_sentences() == []
    assert reading.reading is not None
    _send_key(filtered[0], Qt.Key.Key_Escape)
    assert reading.reading is None


def test_delete_and_undo_toast_and_ctrl_z_restore_sentence_in_place_with_id(
    page: WordsPage, tools: LearningTools
) -> None:
    clips = Mock()
    tools.vocabulary.sentence_clips = clips
    save(tools, "第一句", "First", "saved")
    save(tools, "第二句", "Second", "tricky")
    save(tools, "第三句", "Third", "saved")
    settle()
    before = [s.id for s in tools.vocabulary.sentences]
    middle = tools.vocabulary.sentences[1]
    assert middle.category_id == "tricky"

    shown = rows(page)
    QTest.mouseClick(shown[1], Qt.MouseButton.LeftButton)

    # Auto-repeat Delete is ignored.
    _send_key(shown[1], Qt.Key.Key_Delete, auto_repeat=True)
    assert len(tools.vocabulary.sentences) == 3

    # Real Delete marks the clip removed without physically deleting it yet.
    _send_key(shown[1], Qt.Key.Key_Delete)
    settle()
    assert [s.id for s in tools.vocabulary.sentences] == [before[0], before[2]]
    assert toast_text() == "Sentence removed — Undo"
    clips.mark_sentence_removed.assert_called_once_with(middle.id)
    clips.delete_sentence.assert_not_called()

    # Clicking Undo on the toast restores in place and unmarks the clip.
    toast = current_toast()
    assert toast is not None
    QTest.mouseClick(toast, Qt.MouseButton.LeftButton)
    settle()
    assert [s.id for s in tools.vocabulary.sentences] == before
    clips.restore_sentence_clip.assert_called_once_with(middle.id)
    restored = tools.vocabulary.sentence(middle.id)
    assert restored is not None and restored.category_id == "tricky"
    assert originals(page) == ["第三句", "第二句", "第一句"]

    # Delete again, then Ctrl+Z on the focused widget restores it too.
    shown = rows(page)
    QTest.mouseClick(shown[1], Qt.MouseButton.LeftButton)
    _send_key(shown[1], Qt.Key.Key_Delete)
    settle()
    assert len(tools.vocabulary.sentences) == 2
    focused = QApplication.focusWidget() or page
    _send_key(focused, Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier)
    settle()
    assert [s.id for s in tools.vocabulary.sentences] == before

    # Delete again and flush undo: clip is deleted once Undo can no longer reach it.
    shown = rows(page)
    QTest.mouseClick(shown[1], Qt.MouseButton.LeftButton)
    _send_key(shown[1], Qt.Key.Key_Delete)
    settle()
    page.flush_undo()
    clips.delete_sentence.assert_called_once_with(middle.id)


def test_two_ctrl_z_steps_through_words_page_and_after_remove_click(
    page: WordsPage, tools: LearningTools
) -> None:
    page.activateWindow()
    save(tools, "第一句", "First")
    save(tools, "第二句", "Second")
    save(tools, "第三句", "Third")
    settle()
    before_ids = [s.id for s in tools.vocabulary.sentences]

    # Step 1: Delete newest via keyboard.
    shown = rows(page)
    QTest.mouseClick(shown[0], Qt.MouseButton.LeftButton)
    _send_key(shown[0], Qt.Key.Key_Delete)
    settle()
    assert [s.id for s in tools.vocabulary.sentences] == before_ids[1:]

    # Step 2: Remove next via row's Remove button (focus must stay reachable for Ctrl+Z).
    rows(page)[0].remove.click()
    settle()
    assert [s.id for s in tools.vocabulary.sentences] == [before_ids[2]]

    # First Ctrl+Z on focusWidget() restores step 2; second Ctrl+Z restores step 1.
    focus1 = QApplication.focusWidget()
    assert focus1 is not None
    _send_key(focus1, Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier)
    settle()
    assert [s.id for s in tools.vocabulary.sentences] == before_ids[1:]

    focus2 = QApplication.focusWidget()
    assert focus2 is not None
    _send_key(focus2, Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier)
    settle()
    assert [s.id for s in tools.vocabulary.sentences] == before_ids


def test_cross_tab_undo_switches_tab_and_rebuilds_sentences_once(
    page: WordsPage, tools: LearningTools, monkeypatch: pytest.MonkeyPatch
) -> None:
    page.activateWindow()
    save(tools, "第一句", "First")
    save(tools, "第二句", "Second")
    computer = entry(tools, "电脑")
    tools.vocabulary.save(
        computer, "电脑", "電腦", "diàn nǎo", "computer", "saved", LookupContext("")
    )
    settle()
    before_sentences = [s.id for s in tools.vocabulary.sentences]

    # Delete a sentence on Tab 0, switch to Tab 1, press Ctrl+Z -> switches to Tab 0
    # and rebuilds SavedSentences only once (no double rebuild after settle()).
    shown = rows(page)
    QTest.mouseClick(shown[0], Qt.MouseButton.LeftButton)
    _send_key(shown[0], Qt.Key.Key_Delete)
    settle()
    open_tab(page, 1)
    assert page.tabs.currentIndex() == 1

    card = page.first.sentences
    rebuilds = 0
    real_list = card._list

    def counting_list(*args: object, **kwargs: object) -> None:
        nonlocal rebuilds
        rebuilds += 1
        real_list(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(card, "_list", counting_list)
    _send_key(page, Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier)
    settle()
    assert page.tabs.currentIndex() == 0
    assert [s.id for s in tools.vocabulary.sentences] == before_sentences
    assert rebuilds == 1

    # Same-tab Undo also rebuilds SavedSentences once.
    rebuilds = 0
    shown = rows(page)
    QTest.mouseClick(shown[0], Qt.MouseButton.LeftButton)
    _send_key(shown[0], Qt.Key.Key_Delete)
    settle()
    rebuilds = 0
    _send_key(page, Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier)
    settle()
    assert [s.id for s in tools.vocabulary.sentences] == before_sentences
    assert rebuilds == 1

    # Delete a saved word on Tab 1, switch to Tab 0, press Ctrl+Z -> switches to Tab 1.
    open_tab(page, 1)
    table = page.first.saved
    _click_table_cell(table, 0, Column.MEANING)
    _send_key(table, Qt.Key.Key_Delete)
    settle()
    assert tools.vocabulary.saved_word(computer) is None
    open_tab(page, 0)
    assert page.tabs.currentIndex() == 0
    _send_key(page, Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier)
    settle()
    assert page.tabs.currentIndex() == 1
    assert tools.vocabulary.saved_word(computer) is not None
    assert table.currentIndex().isValid()


def test_several_sentences_deleted_at_once_restore_as_a_group(
    page: WordsPage, tools: LearningTools
) -> None:
    for n in range(4):
        save(tools, f"句子{n}", f"Line {n}")
    settle()
    before_ids = [s.id for s in tools.vocabulary.sentences]
    shown = rows(page)

    QTest.mouseClick(shown[1], Qt.MouseButton.LeftButton)
    _send_key(shown[1], Qt.Key.Key_Down, Qt.KeyboardModifier.ShiftModifier)
    assert len(page.first.sentences.selected_sentences()) == 2

    _send_key(shown[2], Qt.Key.Key_Delete)
    settle()
    assert [s.id for s in tools.vocabulary.sentences] == [before_ids[0], before_ids[3]]
    assert toast_text() == "2 sentences removed — Undo"

    _send_key(page, Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier)
    settle()
    assert [s.id for s in tools.vocabulary.sentences] == before_ids


def test_mac_backspace_removes_selected_sentence(
    page: WordsPage, tools: LearningTools, monkeypatch: pytest.MonkeyPatch
) -> None:
    save(tools, "第一句", "First")
    settle()
    shown = rows(page)
    QTest.mouseClick(shown[0], Qt.MouseButton.LeftButton)

    monkeypatch.setattr(list_keys, "on_a_mac", lambda: False)
    _send_key(shown[0], Qt.Key.Key_Backspace)
    assert len(tools.vocabulary.sentences) == 1

    monkeypatch.setattr(list_keys, "on_a_mac", lambda: True)
    _send_key(shown[0], Qt.Key.Key_Backspace)
    settle()
    assert tools.vocabulary.sentences == []


def test_ctrl_c_copies_selected_sentences_in_stated_format_and_enter_plays(
    page: WordsPage, tools: LearningTools
) -> None:
    save(tools, "第一句", "First line")
    save(tools, "第二句", "Second line")
    settle()
    shown = rows(page)
    QTest.mouseClick(shown[0], Qt.MouseButton.LeftButton)
    _send_key(shown[0], Qt.Key.Key_Down, Qt.KeyboardModifier.ShiftModifier)
    _send_key(shown[1], Qt.Key.Key_C, Qt.KeyboardModifier.ControlModifier)
    assert (
        QGuiApplication.clipboard().text() == "第二句\nSecond line\n第一句\nFirst line"
    )
    assert toast_text() == "Copied to clipboard"

    speaker = _Speaker()
    reading = SelectionReading(speaker)
    page.use_say_it(reading)
    page.use_speech(WordSpeech(speaker))
    _send_key(shown[1], Qt.Key.Key_Return)
    assert reading.reads(shown[1], shown[1].side)


def test_typing_and_empty_delete_in_search_new_category_and_note_never_removes_row(
    page: WordsPage, tools: LearningTools, monkeypatch: pytest.MonkeyPatch
) -> None:
    page.activateWindow()
    save(tools, "保留这一句", "Keep this sentence")
    computer = entry(tools, "电脑")
    tools.vocabulary.save(
        computer, "电脑", "電腦", "diàn nǎo", "computer", "saved", LookupContext("")
    )
    settle()
    card = page.first.sentences
    shown = rows(page)
    QTest.mouseClick(shown[0], Qt.MouseButton.LeftButton)

    # Real typing + empty-field Delete and Mac Backspace in sentence search.
    card.search.setFocus()
    QApplication.processEvents()
    assert QApplication.focusWidget() is card.search
    QTest.keyClicks(card.search, "abc")
    card.search.clear()
    QTest.keyClick(card.search, Qt.Key.Key_Delete)
    monkeypatch.setattr(list_keys, "on_a_mac", lambda: True)
    QTest.keyClick(card.search, Qt.Key.Key_Backspace)
    QTest.keyClick(card.search, Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier)
    settle()
    assert len(tools.vocabulary.sentences) == 1

    # Same safety in new_category QLineEdit on Saved words tab.
    open_tab(page, 1)
    table = page.first.saved
    _click_table_cell(table, 0, Column.MEANING)
    field = page.first.new_category
    field.setFocus()
    QApplication.processEvents()
    assert QApplication.focusWidget() is field
    QTest.keyClicks(field, "abc")
    field.clear()
    QTest.keyClick(field, Qt.Key.Key_Delete)
    QTest.keyClick(field, Qt.Key.Key_Backspace)
    settle()
    assert tools.vocabulary.saved_word(computer) is not None

    # Focus a real note editor (QPlainTextEdit): typing/Delete must never remove a row.
    dialog, editor = word_note_editor(page, "")
    dialog.show()
    dialog.activateWindow()
    editor.setFocus()
    QApplication.processEvents()
    try:
        assert list_keys.is_typing_widget(editor)
        assert QApplication.focusWidget() is editor
        QTest.keyClicks(editor, "my note")
        editor.clear()
        QTest.keyClick(editor, Qt.Key.Key_Delete)
        QTest.keyClick(editor, Qt.Key.Key_Backspace)
        assert len(tools.vocabulary.sentences) == 1
        assert tools.vocabulary.saved_word(computer) is not None
    finally:
        dialog.close()
        dialog.deleteLater()


# -- Saved words click, double-click, F2, navigation, delete and undo -------------------


def test_saved_word_plain_click_selects_and_double_click_or_f2_opens_note_editor(
    page: WordsPage, tools: LearningTools, monkeypatch: pytest.MonkeyPatch
) -> None:
    page.activateWindow()
    ids = [entry(tools, w) for w in ("电脑", "游戏")]
    for word, eid in zip(("电脑", "游戏"), ids, strict=True):
        tools.vocabulary.save(
            eid, word, word, "", "meaning", "saved", LookupContext("")
        )
    settle()
    open_tab(page, 1)
    table = page.first.saved

    edited: list[EntryId] = []
    looked: list[EntryId] = []
    monkeypatch.setattr(
        page.first, "_edit_note", lambda eid, _cell=None: edited.append(eid)
    )
    monkeypatch.setattr(page.first, "look_up", lambda eid, _cell: looked.append(eid))

    # Plain clicks on Meaning or Word select the row without opening note/lookup.
    _click_table_cell(table, 0, Column.MEANING)
    assert table.row_shaded(0) and not edited and not looked
    assert page.tabs.currentIndex() == 1

    _click_table_cell(table, 1, Column.WORD)
    assert table.row_shaded(1) and not edited and not looked
    assert page.tabs.currentIndex() == 1

    # Double-click on Meaning opens the note editor.
    row1_id = table.words.items[1].entry_id
    _click_table_cell(table, 1, Column.MEANING, double=True)
    assert edited == [row1_id]

    # F2 on a selected row (even with focus in Column.WORD) opens the note editor.
    row0_id = table.words.items[0].entry_id
    _click_table_cell(table, 0, Column.WORD)
    _send_key(table, Qt.Key.Key_F2)
    assert edited == [row1_id, row0_id]

    # Double-click on Word opens lookup (desk 1429 skeleton 3).
    _click_table_cell(table, 0, Column.WORD, double=True)
    assert looked == [row0_id]

    # Plain click on Category or Play still acts immediately.
    acted: list[str] = []
    table.acted.connect(lambda col, _eid, _rect: acted.append(col))
    _click_table_cell(table, 0, Column.PLAY)
    assert Column.PLAY in acted
    _click_table_cell(table, 0, Column.CATEGORY)
    assert Column.CATEGORY in acted
    if page.first.menu is not None:
        page.first.menu.close()


def test_saved_words_delete_and_undo_keep_current_index_after_settle(
    page: WordsPage, tools: LearningTools
) -> None:
    page.activateWindow()
    clock = tools.vocabulary._clock
    assert isinstance(clock, Clock)
    words = ("电脑", "游戏", "足球", "研究")
    for idx, word in enumerate(words):
        clock.advance(seconds=1)
        eid = entry(tools, word)
        tools.vocabulary.save(
            eid, word, word, "", f"meaning {idx}", "saved", LookupContext("")
        )
    settle()
    open_tab(page, 1)
    table = page.first.saved
    assert len(table.words.items) == 4
    deleted_id = table.words.items[1].entry_id

    redundant_refresh = Mock()
    table.words.dataChanged.connect(redundant_refresh)
    _click_table_cell(table, 1, Column.MEANING)
    _send_key(table, Qt.Key.Key_Delete)
    settle()
    assert table.currentIndex().isValid()
    assert table.currentIndex().row() == 1

    # Down moves on from row 1 to row 2 (never jumping back to row 0).
    _send_key(table, Qt.Key.Key_Down)
    assert table.currentIndex().row() == 2

    # Ctrl+Z on focusWidget() restores the deleted row with a valid currentIndex().
    focused = QApplication.focusWidget()
    assert focused is not None
    _send_key(focused, Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier)
    settle()
    assert tools.vocabulary.saved_word(deleted_id) is not None
    assert table.currentIndex().isValid()
    assert deleted_id in table.picked_entries()
    redundant_refresh.assert_not_called()


@pytest.mark.parametrize(
    "position,rows_to_pick",
    [("top", (1,)), ("middle", (18, 19)), ("bottom", (38, 39))],
)
@pytest.mark.parametrize("undo_route", ["button", "ctrl_z"])
def test_words_undo_preserves_scroll_and_restored_selection(
    page: WordsPage,
    tools: LearningTools,
    position: str,
    rows_to_pick: tuple[int, ...],
    undo_route: str,
) -> None:
    vocabulary = tools.vocabulary
    clock = vocabulary._clock
    assert isinstance(clock, Clock)
    for n in range(40):
        clock.advance(seconds=1)
        vocabulary.save(
            EntryId(f"scroll-word-{n}"),
            f"词{n}",
            f"詞{n}",
            "",
            f"scroll meaning {n}",
            "saved",
            LookupContext(""),
        )
    settle()
    open_tab(page, 1)
    page.first.saved_all.click()
    settle()
    table = page.first.saved
    bar = page.verticalScrollBar()

    first = rows_to_pick[0]
    _click_table_cell(table, first, Column.MEANING)
    for row in rows_to_pick[1:]:
        _click_table_cell(
            table,
            row,
            Column.MEANING,
            modifiers=Qt.KeyboardModifier.ControlModifier,
        )
    for row in rows_to_pick:
        list_keys.ensure_row_visible(table, table.visualRect(table.words.index(row, 0)))
    if position == "top":
        bar.setValue(0)
    elif position == "bottom":
        bar.setValue(bar.maximum())
    settle()
    before_offset = bar.value()
    picked_before = table.picked_entries()
    assert picked_before == [table.words.items[row].entry_id for row in rows_to_pick]
    if position != "top":
        assert before_offset > 0

    _send_key(table, Qt.Key.Key_Delete)
    settle()
    after_delete = bar.value()
    changes = [after_delete]
    bar.valueChanged.connect(changes.append)
    if undo_route == "button":
        toast = current_toast()
        assert toast is not None
        QTest.mouseClick(toast, Qt.MouseButton.LeftButton)
    else:
        focused = QApplication.focusWidget() or page
        _send_key(focused, Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier)
    settle()

    assert bar.value() == before_offset
    assert table.picked_entries() == picked_before
    changes.append(bar.value())
    assert all(
        min(after_delete, before_offset) <= value <= max(after_delete, before_offset)
        for value in changes
    )
    for entry_id in picked_before:
        row = [item.entry_id for item in table.words.items].index(entry_id)
        rect = table.visualRect(table.words.index(row, 0))
        center = table.viewport().mapTo(page.viewport(), rect.center())
        assert 0 <= center.y() < page.viewport().height()
    assert QApplication.focusWidget() is table


def test_saved_words_bar_removes_two_without_building_progress(
    page: WordsPage, tools: LearningTools
) -> None:
    """Saved words must not depend on Progress having initialized callbacks."""
    page.activateWindow()
    vocabulary = tools.vocabulary
    for word in ("电脑", "游戏"):
        vocabulary.save(
            entry(tools, word), word, word, "", word, "saved", LookupContext("")
        )
    settle()
    open_tab(page, 1)
    language = page.first
    assert language.findChild(QWidget, "words.search") is None
    assert language.ask_remove == language._ask_remove
    language.ask_remove = Mock(return_value=True)

    table = language.saved
    expected_ids = [item.entry_id for item in table.words.items]
    assert len(expected_ids) == 2
    _click_table_cell(table, 0, Column.WORD)
    _click_table_cell(
        table,
        1,
        Column.WORD,
        modifiers=Qt.KeyboardModifier.ControlModifier,
    )
    tools.reading_ahead = True
    QTest.mouseClick(language.saved_bar.buttons["remove"], Qt.MouseButton.LeftButton)
    settle()

    assert tools.reading_ahead
    language.ask_remove.assert_called_once_with(2)
    assert vocabulary.saved_words == []
    assert table.words.items == []
    assert language.saved_empty.isVisible()
    assert toast_text() == "2 words removed — Undo"
    assert language.findChild(QWidget, "words.search") is None

    toast = current_toast()
    assert toast is not None
    QTest.mouseClick(toast, Qt.MouseButton.LeftButton)
    settle()

    assert tools.reading_ahead
    assert [w.entry_id for w in vocabulary.saved_words] == expected_ids
    assert [item.entry_id for item in table.words.items] == expected_ids
    assert not language.saved_empty.isVisible()
    assert table.picked_entries() == expected_ids
    assert table.currentIndex().isValid()
    assert QApplication.focusWidget() is table
    assert language.findChild(QWidget, "words.search") is None


def test_saved_words_delete_undo_restores_id_category_note_ctrl_c_and_jumps(
    page: WordsPage, tools: LearningTools
) -> None:
    page.activateWindow()
    vocabulary = tools.vocabulary
    clock = vocabulary._clock
    assert isinstance(clock, Clock)
    ids = [entry(tools, w) for w in ("电脑", "游戏", "足球")]
    for idx, (word, eid) in enumerate(zip(("电脑", "游戏", "足球"), ids, strict=True)):
        clock.advance(seconds=1)
        vocabulary.save(
            eid,
            word,
            word,
            "",
            f"meaning {idx}",
            "tricky" if idx == 1 else "saved",
            LookupContext(f"line {idx}"),
        )
    vocabulary.edit_saved_word_note(ids[1], "remember this note")
    # Add more saved words so Home/End/PageDown/PageUp jump across 15 rows.
    for n in range(12):
        clock.advance(seconds=1)
        vocabulary.save(
            EntryId(f"extra-{n}"),
            f"词{n}",
            f"詞{n}",
            "",
            f"extra {n}",
            "saved",
            LookupContext(""),
        )
    settle()
    open_tab(page, 1)
    page.first.saved_all.click()
    settle()
    table = page.first.saved
    before_order = [w.entry_id for w in vocabulary.saved_words]
    assert len(before_order) == 15

    # Home / End / PageDown / PageUp jump on WordTable.
    _click_table_cell(table, 0, Column.WORD)
    _send_key(table, Qt.Key.Key_End)
    assert table.currentIndex().row() == 14
    _send_key(table, Qt.Key.Key_Home)
    assert table.currentIndex().row() == 0
    _send_key(table, Qt.Key.Key_PageDown)
    assert table.currentIndex().row() == WORDS_PAGE_STEP.value
    _send_key(table, Qt.Key.Key_PageUp)
    assert table.currentIndex().row() == 0

    # Select two rows (including ids[1], which has category 'tricky' and a note) and copy.
    row_of_noted = [item.entry_id for item in table.words.items].index(ids[1])
    _click_table_cell(table, row_of_noted, Column.MEANING)
    assert table.row_shaded(row_of_noted)
    _send_key(table, Qt.Key.Key_Down, Qt.KeyboardModifier.ShiftModifier)
    _send_key(table, Qt.Key.Key_C, Qt.KeyboardModifier.ControlModifier)
    copied = QGuiApplication.clipboard().text().splitlines()
    assert len(copied) == 2

    # Delete removes both as a group; Ctrl+Z restores id, category, note and order.
    _send_key(table, Qt.Key.Key_Delete)
    settle()
    assert len(vocabulary.saved_words) == 13
    assert toast_text() == "2 words removed — Undo"

    focused = QApplication.focusWidget() or page
    _send_key(focused, Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier)
    settle()
    assert [w.entry_id for w in vocabulary.saved_words] == before_order
    restored = vocabulary.saved_word(ids[1])
    assert restored is not None
    assert restored.category_id == "tricky"
    assert restored.note == "remember this note"


def test_arrow_keys_on_500_sentences_touch_only_changed_rows(
    page: WordsPage, tools: LearningTools, monkeypatch: pytest.MonkeyPatch
) -> None:
    for n in range(500):
        tools.vocabulary.save_sentence(
            (SentencePart(f"句{n}", f"Line {n}", (), "Fixture"),),
            f"句{n}",
            f"Line {n}",
            "saved",
            "en",
        )
    card = page.first.sentences
    card.shown = 500
    card.refresh()
    settle()
    shown = rows(page)
    assert len(shown) == 500

    QTest.mouseClick(shown[0], Qt.MouseButton.LeftButton)
    touched = 0
    real_set = list_keys.set_widget_selected

    def counting_set(widget: QWidget, on: bool) -> None:
        nonlocal touched
        touched += 1
        real_set(widget, on)

    monkeypatch.setattr(
        "polyglotic_desktop.ui_next.saved_sentence_row.set_widget_selected",
        counting_set,
    )
    for step in range(5):
        _send_key(shown[step], Qt.Key.Key_Down)
    # 5 Down presses = 2 rows touched per step (old unselected, new selected) = 10, never 500*5.
    assert touched == 10
    assert [s.id for s in card.selected_sentences()] == [shown[5].sentence_id]


# -- Caption window click-focus Ctrl+C (and hover never steals focus) -------------------


def test_caption_window_click_on_line_copies_with_ctrl_c_and_hover_never_focuses(
    windows: CaptionWindows, qapp: QApplication
) -> None:
    shown = window(windows)
    shown.canvas.repaint()
    qapp.processEvents()
    front = QWidget()
    front.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
    front.show()
    front.activateWindow()
    front.setFocus()
    qapp.processEvents()

    target_line, _, rect = shown.canvas.placed[-2]
    caption = shown.view.caption(target_line.key)
    assert caption is not None
    # Pick a margin spot on the line so a click doesn't open a word lookup card.
    line_spot = QPointF(rect.right() - 4, rect.bottom() - 3)
    assert shown._marked_at(line_spot) is None

    # Hover alone never takes keyboard focus.
    mouse(shown, "move", line_spot, held=False)
    qapp.processEvents()
    assert shown.hovered_line == target_line.key
    assert not shown.hasFocus()
    assert not shown.isActiveWindow()

    # Hover Copy treats wrapped clauses as one spoken caption too; only a
    # grouped card keeps distinct source captions on distinct clipboard rows.
    assert shown.copy_hovered_line()
    assert QGuiApplication.clipboard().text() == caption.original.strip()
    QGuiApplication.clipboard().setText(UNTOUCHED)

    # Clicking on the line gives the caption window focus and Ctrl+C copies that line.
    mouse(shown, "press", line_spot)
    mouse(shown, "release", line_spot)
    qapp.processEvents()
    assert shown.hasFocus()
    _send_key(shown, Qt.Key.Key_C, Qt.KeyboardModifier.ControlModifier)
    assert QGuiApplication.clipboard().text() == caption.original.strip()
    assert toast_text() == "Copied to clipboard"

    # A joined-window drag clears the clicked line fallback.
    host = Mock(dragging=True)
    shown.host = host
    try:
        mouse(shown, "move", line_spot, held=True)
        assert shown._clicked_line is None
        host.drag_to.assert_called_once()
    finally:
        shown.host = None

    # Dragging a text selection inside the caption window also gives focus and copies it.
    QGuiApplication.clipboard().setText(UNTOUCHED)
    hide_toast()
    first, second = last_two(shown)
    drag(shown, point(shown, first.key, SAID, 0), point(shown, second.key, SAID, 2))
    expected = shown.held.text()
    assert expected and shown.hasFocus()
    _send_key(shown, Qt.Key.Key_C, Qt.KeyboardModifier.ControlModifier)
    assert QGuiApplication.clipboard().text() == expected
    assert toast_text() == "Copied to clipboard"

    front.close()
    front.deleteLater()


@pytest.mark.parametrize("kind", ["word", "saved sentence"])
def test_undo_after_delete_leaves_the_words_page_where_it_was(
    qapp: QApplication, kind: str
) -> None:
    """1744 (the founder, 2026-12-04, on 0.1.16: "The undo ... still jumps
    the screen to the top"). The real main window's Words, several screens
    long, scrolled to the middle: a visible row picked, Delete, then the
    toast's Undo - and again with Ctrl+Z - leaves the page within a row of
    where it was, the restored row selected and in view, once every
    deferred refresh has run. The window is active, as the learner's is:
    the picked row holds focus, and a focused row hidden by the store's
    refresh handed focus down the list, the page scrolling after it (1515's
    test ran with no focus and a 50 ms settle, so never saw it)."""
    from tests.ui.fakes import Built

    from polyglotic_desktop.ui_next.saved_sentence_row import SentenceRow
    from polyglotic_desktop.ui_next.word_table import Column

    built = Built(tools=True)
    try:
        hub, tools = built.hub, built.desktop.tools
        page = hub.words
        assert tools is not None and page is not None
        vocabulary = tools.vocabulary
        clock = vocabulary._clock
        assert isinstance(clock, Clock)
        for n in range(80 if kind == "word" else 60):
            clock.advance(seconds=1)
            if kind == "word":
                vocabulary.save(
                    EntryId(f"undo-word-{n}"), f"词{n}", f"詞{n}", "",
                    f"meaning {n}", "saved", LookupContext(""),
                )  # fmt: skip
            else:
                vocabulary.save_sentence(
                    (SentencePart(f"Public sentence {n}", "", (), "Video Player"),),
                    f"Public sentence {n}", f"translation {n}", "saved", "en",
                )  # fmt: skip
        hub.show(picker=False)
        hub.window.resize(900, 600)
        hub.window.go_to("words")
        words = page.select_tab(1)
        table, card = words.saved, words.sentences
        if kind == "word":
            page.tabs.setCurrentIndex(1)
            QTest.qWait(100)
            if not words.saved_all.isChecked():
                words.saved_all.click()
        else:
            page.select_tab(0)
            QTest.qWait(100)
            card.more.click()
            card.more.click()
        QTest.qWait(200)
        bar = page.verticalScrollBar()
        viewport = page.viewport()
        assert bar.maximum() >= 2 * viewport.height()  # three screens or more
        bar.setValue(bar.maximum() // 2)
        QTest.qWait(200)

        def visible(top: int, height: int) -> bool:
            return top >= 0 and top + height <= viewport.height()

        def pick_visible() -> tuple[str, int]:
            """Click a row wholly in view; its id and height."""
            hub.window.activateWindow()
            qapp.processEvents()
            if kind == "word":
                for row, item in enumerate(table.words.items):
                    rect = table.visualRect(table.words.index(row, 0))
                    top = table.viewport().mapTo(viewport, rect.topLeft()).y()
                    if visible(top, rect.height()):
                        _click_table_cell(table, row, Column.MEANING)
                        assert table.picked_entries() == [item.entry_id]
                        return item.entry_id, rect.height()
            else:
                for each in card._row_list:
                    top = each.mapTo(viewport, each.rect().topLeft()).y()
                    if visible(top, each.height()) and top >= each.height():
                        QTest.mouseClick(each.original, Qt.MouseButton.LeftButton)
                        assert each.hasFocus()  # as the learner's: focused
                        return each.sentence_id, each.height()
            raise AssertionError("no row in view")

        def check_back(picked: str, before: int, height: int) -> None:
            assert abs(bar.value() - before) <= height, (bar.value(), before)
            if kind == "word":
                assert table.picked_entries() == [picked]
                at = [str(i.entry_id) for i in table.words.items].index(picked)
                rect = table.visualRect(table.words.index(at, 0))
                top = table.viewport().mapTo(viewport, rect.topLeft()).y()
                assert visible(top, rect.height())
            else:
                assert [s.id for s in card.selected_sentences()] == [picked]
                row = next(r for r in card._row_list if r.sentence_id == picked)
                assert isinstance(row, SentenceRow)
                top = row.mapTo(viewport, row.rect().topLeft()).y()
                assert visible(top, row.height())

        for route in ("toast", "ctrl_z"):
            before = bar.value()
            picked, height = pick_visible()
            _send_key(QApplication.focusWidget() or page, Qt.Key.Key_Delete)
            QTest.qWait(1000)
            if route == "toast":
                toast = current_toast()
                assert toast is not None
                QTest.mouseClick(toast, Qt.MouseButton.LeftButton)
            else:
                _send_key(
                    QApplication.focusWidget() or page,
                    Qt.Key.Key_Z,
                    Qt.KeyboardModifier.ControlModifier,
                )
            QTest.qWait(1000)  # store notices, relayouts and timer chains all run
            check_back(picked, before, height)
    finally:
        built.close()
