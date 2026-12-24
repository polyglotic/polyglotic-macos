"""Caption window controls and state across windows."""

import ctypes
import json
import logging
import sys
import time
from collections.abc import Iterator
from contextlib import ExitStack, closing
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from PySide6.QtCore import (
    QDate,
    QEvent,
    QLocale,
    QObject,
    QPoint,
    QPointF,
    QRect,
    Qt,
    QTime,
    QTimeZone,
    Signal,
)
from PySide6.QtGui import (
    QAccessible,
    QColor,
    QCursor,
    QEnterEvent,
    QFocusEvent,
    QImage,
    QKeyEvent,
    QMouseEvent,
    QPainter,
    QRegion,
    QTextDocument,
    QTextOption,
    QWheelEvent,
)
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (
    QApplication,
    QLabel,
    QLineEdit,
    QMenu,
    QPushButton,
    QWidget,
)
from tests import fake_server
from tests.fake_server import FakeServer, wait_until
from tests.learning.fakes import Clock as LearningClock
from tests.lexicon.sample import chinese_sample
from tests.test_connection import App
from tests.test_session import SETTINGS
from tests.test_session import finished as finished_speech
from tests.ui.fakes import FakeAppList, MemorySettingsStore, WindowStore, tools_for
from tests.ui_next.hand_clock import wheel
from tests.ui_next.history_seed import history_archive
from tests.ui_next.made_up import (
    EN,
    SEPARATE,
    ZH,
    FakeSpeaker,
    at_one_moment,
    finished_updates,
    live_update,
)
from tests.ui_next.paint_detector import capture_frame
from tools.recorded_captions import APP, MIC

from polyglotic_desktop.adapters.sqlite_learning import SqliteLearningStore
from polyglotic_desktop.app.sessions import CaptionArchiveSubscription, caption_archive
from polyglotic_desktop.connection import session as session_module
from polyglotic_desktop.core.history import (
    AppCategory,
    AppFacts,
    KeepFor,
    Retention,
    SourceFacts,
)
from polyglotic_desktop.core.learning.vocabulary import Vocabulary
from polyglotic_desktop.core.lexicon.chinese import ChineseDictionary
from polyglotic_desktop.core.listening.caption_model import Words
from polyglotic_desktop.core.listening.captions import (
    CaptionKind,
    CaptionUpdate,
    Clause,
    Language,
)
from polyglotic_desktop.core.listening.display import RowKind
from polyglotic_desktop.core.listening.sources import (
    WHOLE_SYSTEM,
    Source,
    SourceId,
    SourceLabel,
)
from polyglotic_desktop.core.listening.timing import (
    CaptionId,
    SpeechKind,
    TranscriptionRequest,
)
from polyglotic_desktop.core.shared import EntryFacts, EntryId, Level
from polyglotic_desktop.core.shared.open_beta import Account, Allowance, UsageWarnings
from polyglotic_desktop.main import show_usage_meter
from polyglotic_desktop.os_words import pc_mac_or_linux, pc_or_mac
from polyglotic_desktop.perf import trace
from polyglotic_desktop.ports.capture import CaptureIssue, SourceCategory
from polyglotic_desktop.ports.clips import CaptionRefs
from polyglotic_desktop.ui.app import DesktopApp
from polyglotic_desktop.ui.learning import LearningTools
from polyglotic_desktop.ui_next import caption_window as caption_window_module
from polyglotic_desktop.ui_next import capture_status
from polyglotic_desktop.ui_next.caption import canvas as caption_canvas_module
from polyglotic_desktop.ui_next.caption import panel_paint
from polyglotic_desktop.ui_next.caption_window import (
    BAND_HEIGHT,
    DESTINATIONS,
    MIN_PANEL,
    NOTICE_GAP,
    POINT_POLL_MS,
    POINT_REST,
    STRIP,
    VIEW_GRACE_SEC,
    CaptionWindow,
    StripLabels,
    _Drag,
    notice_text,
)
from polyglotic_desktop.ui_next.caption_windows import CaptionWindows
from polyglotic_desktop.ui_next.kit import maintenance, style
from polyglotic_desktop.ui_next.kit.glyphs import Glyph
from polyglotic_desktop.ui_next.kit.languages import not_offered_note
from polyglotic_desktop.ui_next.kit.maintenance import clock_time
from polyglotic_desktop.ui_next.kit.toast import current_toast, hide_toast
from polyglotic_desktop.ui_next.line_karaoke import LineSpeaker
from polyglotic_desktop.ui_next.render.caption_selection import word_rects
from polyglotic_desktop.ui_next.render.caption_surface import PAD
from polyglotic_desktop.ui_next.saved_sentences import SentenceRow
from polyglotic_desktop.ui_next.settings_popover import ROWS, beside
from polyglotic_desktop.ui_next.system_move import WM_EXITSIZEMOVE, NativeMessage
from polyglotic_desktop.ui_next.views.caption_window import (
    STORED_KEY,
    CaptionLook,
    Notice,
    TextEdge,
    WindowChoices,
)
from polyglotic_desktop.ui_next.views.captions import (
    CAPTION_TEXT_SIZES,
    CAPTION_WINDOW_LINES,
    Line,
)
from polyglotic_desktop.ui_next.views.placement import MIN_COLUMN, Edge, Preset, Rect
from polyglotic_desktop.ui_next.views.sentences import saved_key
from polyglotic_desktop.ui_next.words_page import WordsPage


class _SentenceClipsFake:
    def __init__(self) -> None:
        self.refs: dict[str, tuple[tuple[str, str], ...]] = {}

    def save_sentence(self, key: str, captions: CaptionRefs) -> None:
        self.refs[key] = tuple(captions)

    def mark_sentence_removed(self, key: str) -> None:
        """Keep the recorded references available for Undo."""

    def restore_sentence_clip(self, key: str) -> None:
        """The recorded references are already retained."""

    def delete_sentence(self, key: str) -> None:
        self.refs.pop(key, None)


@pytest.fixture
def learning_stores() -> Iterator[ExitStack]:
    """Keep simultaneous readers alive through the test and close them on failure."""
    with ExitStack() as stores:
        yield stores


def _stored_tools(
    stores: ExitStack,
    path: Path | str = ":memory:",
    clips: _SentenceClipsFake | None = None,
) -> tuple[LearningTools, _SentenceClipsFake]:
    dictionary = ChineseDictionary(chinese_sample())
    dictionary.prepare()

    def facts(entry_id: EntryId, scheme: str) -> EntryFacts | None:
        entry = dictionary.entry(entry_id)
        return entry.facts(scheme) if entry else None

    store = stores.enter_context(closing(SqliteLearningStore(path)))
    vocabulary = Vocabulary(store, facts, "hsk-2025", LearningClock())
    clips = clips or _SentenceClipsFake()
    vocabulary.sentence_clips = clips
    return LearningTools(vocabulary, dictionary), clips


AREA = Rect(0, 0, 1920, 1040)
SECOND_APP = SourceId("app-2")
THIRD_APP = SourceId("app-3")
FOURTH_APP = SourceId("app-4")


def test_long_translations_are_new_rows_not_wrapped_text_items(
    qapp: QApplication,
) -> None:
    """The caption-window path at about 450 px: both sides use the composer, rather
    than letting Qt wrap a long translation inside one painted text item."""
    windows = CaptionWindows(None, MIC, areas)
    try:
        windows.set_captioned([("app", APP)])
        shown = windows.windows["app"]
        shown.resize(450, 360)
        shown.view.apply(
            CaptionUpdate(
                CaptionId("long-translation"),
                APP,
                CaptionKind.FINISHED,
                clauses=(
                    Clause(
                        "この文章は字幕の一行に収まります。" * 3,
                        translations={
                            Language("en"): (
                                "This made-up translation is deliberately long enough "
                                "to continue on another caption row without wrapping."
                            )
                        },
                    ),
                ),
                language=Language("ja"),
            )
        )
        shown.apply_changed(new_caption=True)
        qapp.processEvents()

        laid = [item for _, item, _ in shown.canvas.placed]
        translation_rows = [
            row
            for item in laid
            for row in item.rows
            if row.row.kind is RowKind.TRANSLATION
        ]
        original_rows = [
            r for item in laid for r in item.rows if r.row.kind is RowKind.ORIGINAL
        ]
        assert len(original_rows) >= 2
        for item in laid:
            for kind in (RowKind.ORIGINAL, RowKind.TRANSLATION):
                rows = [r for r in item.rows if r.row.kind is kind]
                if rows:
                    end = max(r.start + len(r.row.text) for r in rows)
                    selected = word_rects(item, [Words(kind, 0, 0, end)])
                    assert len(selected) == len(rows)
        assert len(translation_rows) >= 2
        assert all(row.layout.lineCount() == 1 for item in laid for row in item.rows)
        assert all(
            row.layout.textOption().wrapMode() is QTextOption.WrapMode.NoWrap
            for item in laid
            for row in item.rows
        )
    finally:
        windows.close()


def areas() -> list[Rect]:
    return [AREA]


class PaceBridge(QObject):
    caption = Signal(object)
    changed = Signal(object)


FADING = CaptionLook(fade_after=8.0)


def window_of(
    qapp: QApplication,
    captions: int = 40,
    look: CaptionLook | None = None,
    *,
    recording_available: bool = False,
    **choices: object,
) -> CaptionWindow:
    chosen = replace(WindowChoices(), **choices)  # type: ignore[arg-type]
    window = CaptionWindow(
        "Discord.exe", APP, chosen, SourceLabel("Discord", "#4dd0e1"), mic=MIC,
        areas=areas, recording_available=recording_available,
    )  # fmt: skip
    if look is not None:
        window.set_look(look)
    for update in finished_updates(captions):
        window.view.apply(update)
    window.apply_changed(new_caption=True)
    window.show()
    qapp.processEvents()
    return window


def _finished_fixture_utterance(line: Line) -> tuple[str, str]:
    """The finished fixture's originals, independently of the UI formatter."""
    rows = [row for row in line.rows if row.kind is RowKind.ORIGINAL]
    assert len(rows) >= 2
    assert [row.text for row in rows] == ["我们周末一起去打游戏吧，", "好不好？"]
    return "我们周末一起去打游戏吧，好不好？", str(rows[0].language or "")


def test_listen_button_uses_the_main_wired_speaker_port(
    qapp: QApplication,
) -> None:
    speaker = FakeSpeaker()
    windows = CaptionWindows(None, MIC, areas)
    windows.line_speaker = LineSpeaker(speaker, lambda _language: speaker.voices()[0])
    windows.set_captioned([("Discord.exe", APP)])
    shown = windows.windows["Discord.exe"]
    shown.view.apply(finished_updates(1)[0])
    shown.apply_changed(new_caption=True)
    shown.show()
    qapp.processEvents()
    line = shown.view.lines[-1]
    utterance = _finished_fixture_utterance(line)
    shown._set_hovered_line(line.key)
    shown.line_listen_button.click()
    assert speaker.said == [utterance]
    assert shown.line_listen_button.accessibleName() == "Stop"
    shown.line_listen_button.click()
    assert speaker.stops >= 2
    assert shown.line_listen_button.accessibleName() == "Read aloud"
    windows.close()


GROUPED_ORIGINALS = ("Like I will", "meet you", "after class.")
GROUPED_TRANSLATIONS = ("我会", "见你", "下课后。")


def _grouped_updates() -> list[CaptionUpdate]:
    """`GROUPED_ORIGINALS`, each a finished server caption into Chinese."""
    return [
        CaptionUpdate(
            CaptionId(f"grouped-{number}"),
            APP,
            CaptionKind.FINISHED,
            clauses=(Clause(original, {ZH: translation}),),
            language=EN,
        )
        for number, (original, translation) in enumerate(
            zip(GROUPED_ORIGINALS, GROUPED_TRANSLATIONS, strict=True)
        )
    ]


def _three_captions(
    qapp: QApplication,
    *,
    learner: object | None = None,
    history: CaptionArchiveSubscription | None = None,
) -> CaptionWindow:
    """Three synthetic captions occupy separate lines in a real caption window."""
    shown = CaptionWindow(
        "Discord.exe",
        APP,
        replace(WindowChoices(), translate_into="zh"),
        SourceLabel("Discord", "#4dd0e1"),
        mic=MIC,
        areas=areas,
        learner=learner,  # type: ignore[arg-type]
    )
    shown.resize(1200, 400)
    shown.show()
    qapp.processEvents()
    if history is not None:
        shown.line_for = history.line_for
    updates = _grouped_updates()
    for update in updates:
        if history is not None:
            history(update)
        shown._into_view(update)
        shown.apply_changed(new_caption=True)
    qapp.processEvents()
    assert [line.caption_id for line in shown._finished_lines()] == [
        update.caption_id for update in updates
    ]
    return shown


def test_window_created_before_history_wiring_saves_and_copies_both_lines(
    qapp: QApplication, learning_stores: ExitStack
) -> None:
    """A start-up window follows History when main wires it a moment later."""
    tools, clips = _stored_tools(learning_stores)
    windows = CaptionWindows(None, MIC, areas, learner=tools)
    windows.set_captioned([("Discord.exe", APP)])
    shown = windows.windows["Discord.exe"]
    shown.set_language("zh")

    rules = Retention(KeepFor.FOREVER)
    now = datetime(2026, 12, 2, tzinfo=UTC)
    history = caption_archive(
        lambda: history_archive(rules=rules),
        rules=rules,
        now=lambda: now,
        enabled=True,
    )
    assert history is not None
    history.describe = lambda _source: SourceFacts(
        AppFacts(AppCategory.OTHER, ("Discord",))
    )
    # This is main's real ordering: the window already exists when History's
    # resolver replaces CaptionWindows' start-up placeholder.
    windows.line_for = history.line_for

    updates = tuple(
        CaptionUpdate(
            CaptionId(f"late-history-{number}"),
            APP,
            CaptionKind.FINISHED,
            clauses=(Clause(original, {ZH: translation}),),
            language=EN,
        )
        for number, (original, translation) in enumerate(
            zip(GROUPED_ORIGINALS[:2], GROUPED_TRANSLATIONS[:2], strict=True)
        )
    )
    for update in updates:
        history(update)
        shown._into_view(update)
        shown.apply_changed(new_caption=True)
    qapp.processEvents()
    line = shown._finished_lines()[0]
    shown._set_hovered_line(line.key)

    shown.line_save_button.click()
    assert shown.save_strip is not None and shown.save_strip.isVisible()
    shown.save_strip.state.set_end(len(shown.save_strip.state.lines[0].words) - 1)
    shown.save_strip.save_button.click()
    shown.line_copy_button.click()

    (saved,) = tools.vocabulary.sentences
    assert saved.original == "Like I will"
    assert saved.translation == "我会"
    assert tuple(ref[1] for ref in clips.refs[saved.id]) == ("late-history-0",)
    assert saved.session_id is not None
    assert saved.line_number == 1
    assert QApplication.clipboard().text() == "Like I will"
    assert history.recorder.flush()
    history.close()
    windows.close()
    hide_toast()


def test_a_sentence_saved_before_keeps_its_text_and_shows_saved(
    qapp: QApplication, learning_file: Path, learning_stores: ExitStack
) -> None:
    tools, clips = _stored_tools(learning_stores, learning_file)
    rules = Retention(KeepFor.FOREVER)
    now = datetime(2026, 12, 2, tzinfo=UTC)
    history = caption_archive(
        lambda: history_archive(rules=rules),
        rules=rules,
        now=lambda: now,
        enabled=True,
    )
    assert history is not None
    first_window = _three_captions(qapp, learner=tools, history=history)
    first_ref = first_window.line_for(CaptionId("grouped-0"))
    assert first_ref is not None
    legacy = tools.vocabulary.save_sentence(
        (),
        "Like I will",
        "我会",
        "zh",
        first_ref.session_id,
        first_ref.line_number,
        captions=((str(APP), "grouped-0"),),
    )
    before = tools.vocabulary.sentence(legacy.id)
    before_refs = clips.refs[legacy.id]
    assert history.recorder.flush()
    first_window.close()
    learning_stores.close()

    reopened, clips = _stored_tools(learning_stores, learning_file, clips)
    shown = _three_captions(qapp, learner=reopened)
    shown.line_for = history.line_for
    line = shown._finished_lines()[0]
    shown._set_hovered_line(line.key)

    assert shown._line_save_glyph() is Glyph.SAVE_FILLED
    assert reopened.vocabulary.sentence(legacy.id) == before
    assert clips.refs[legacy.id] == before_refs == ((str(APP), "grouped-0"),)

    shown.line_save_button.click()
    assert reopened.vocabulary.sentences == []
    assert shown._line_save_glyph() is Glyph.SAVE
    shown.close()
    history.close()
    hide_toast()


def test_words_sentence_edit_and_delete_updates_restored_group_bookmark(
    qapp: QApplication, learning_file: Path, learning_stores: ExitStack
) -> None:
    """Words keeps History's identity while editing, then clears the live line."""
    tools, clips = _stored_tools(learning_stores, learning_file)
    rules = Retention(KeepFor.FOREVER)
    now = datetime(2026, 12, 2, tzinfo=UTC)
    history = caption_archive(
        lambda: history_archive(rules=rules),
        rules=rules,
        now=lambda: now,
        enabled=True,
    )
    assert history is not None
    history.describe = lambda _source: SourceFacts(
        AppFacts(AppCategory.OTHER, ("Discord",))
    )
    shown = _three_captions(qapp, learner=tools, history=history)
    line = shown._finished_lines()[0]
    shown._set_hovered_line(line.key)
    shown.line_save_button.click()
    assert shown.save_strip is not None and shown.save_strip.isVisible()
    shown.save_strip.state.set_end(len(shown.save_strip.state.lines[0].words) - 1)
    shown.save_strip.save_button.click()
    assert history.recorder.flush()
    (saved,) = tools.vocabulary.sentences
    original_location = (saved.session_id, saved.line_number)
    assert original_location[0] is not None
    assert original_location[1] == 1
    assert tuple(ref[1] for ref in clips.refs[saved.id]) == ("grouped-0",)

    # A reopened reader sees the persisted learner row, while the already-created
    # caption window resolves its line through the late-wired History method.
    reopened, _ = _stored_tools(learning_stores, learning_file, clips)
    (reopened_saved,) = reopened.vocabulary.sentences
    assert (reopened_saved.session_id, reopened_saved.line_number) == original_location
    shown.line_for = history.line_for
    tools.changed.connect(shown.learning_changed)
    words = WordsPage(tools)
    tools.changed.connect(words.learning_changed)
    words.resize(900, 700)
    words.show()
    words.sentences.refresh()
    qapp.processEvents()
    row = next(
        item.widget()
        for position in range(words.sentences.list.count())
        if (item := words.sentences.list.itemAt(position)) is not None
        and isinstance(item.widget(), SentenceRow)
    )
    assert isinstance(row, SentenceRow)

    row.edit.click()
    original = row.findChild(QLineEdit, "words.sentence_editor.original")
    translation = row.findChild(QLineEdit, "words.sentence_editor.translation")
    save = row.findChild(QPushButton, "words.sentence_editor.save")
    assert original is not None and translation is not None and save is not None
    original.setText("Edited line")
    translation.setText("编辑后的句子")
    save.click()
    (edited,) = tools.vocabulary.sentences
    assert (edited.original, edited.translation) == ("Edited line", "编辑后的句子")
    assert (edited.session_id, edited.line_number) == original_location

    # A second reopen proves the edit did not replace the durable reference.
    after_edit, _ = _stored_tools(learning_stores, learning_file, clips)
    (persisted,) = after_edit.vocabulary.sentences
    assert (persisted.session_id, persisted.line_number) == original_location
    assert shown._line_save_glyph() is Glyph.SAVE_FILLED

    words.sentences.refresh()
    edited_row = next(
        item.widget()
        for position in range(words.sentences.list.count())
        if (item := words.sentences.list.itemAt(position)) is not None
        and isinstance(item.widget(), SentenceRow)
    )
    assert isinstance(edited_row, SentenceRow)
    edited_row.remove.click()
    qapp.processEvents()
    assert tools.vocabulary.sentences == []
    assert shown._line_save_glyph() is Glyph.SAVE

    words.close()
    shown.close()
    history.close()
    hide_toast()


def test_unsaved_line_bookmark_does_not_rescan_a_large_vocabulary_on_hover(
    qapp: QApplication, monkeypatch: pytest.MonkeyPatch, learning_stores: ExitStack
) -> None:
    """A negative durable lookup is cached until a sentence change invalidates it."""
    tools, _clips = _stored_tools(learning_stores)
    rules = Retention(KeepFor.FOREVER)
    now = datetime(2026, 12, 2, tzinfo=UTC)
    history = caption_archive(
        lambda: history_archive(rules=rules),
        rules=rules,
        now=lambda: now,
        enabled=True,
    )
    assert history is not None
    shown = _three_captions(qapp, learner=tools, history=history)
    line = shown._finished_lines()[-1]
    looked_up = 0
    lookup = tools.vocabulary.sentence_saved_at

    def counted(session_id: str, line_number: int):
        nonlocal looked_up
        looked_up += 1
        return lookup(session_id, line_number)

    monkeypatch.setattr(tools.vocabulary, "sentence_saved_at", counted)
    for _ in range(3):
        shown._set_hovered_line(line.key)
        assert shown._line_save_glyph() is Glyph.SAVE
        shown._set_hovered_line(None)

    assert looked_up == 1  # one indexed miss, kept: not 3 full-store scans
    assert tools.vocabulary._saved_sentences is None
    shown.close()
    history.close()


def test_selection_copy_still_copies_only_the_selection(
    qapp: QApplication, learning_stores: ExitStack
) -> None:
    from tests.sandbox.test_caption_selection_journeys import SAID, drag, point

    tools, _clips = _stored_tools(learning_stores)
    shown = CaptionWindow(
        "Discord.exe",
        APP,
        replace(WindowChoices(), translate_into="zh"),
        SourceLabel("Discord", "#4dd0e1"),
        mic=MIC,
        areas=areas,
        learner=tools,
    )
    at_one_moment(shown)
    for update in _grouped_updates():
        shown.view.apply(update)
    shown.apply_changed(new_caption=True)
    shown.resize(1200, 400)
    shown.show()
    qapp.processEvents()
    line = shown._finished_lines()[0]
    shown.canvas.repaint()
    qapp.processEvents()
    placed_keys = [placed[0].key for placed in shown.canvas.placed]
    assert line.key in placed_keys, (line.key, placed_keys)
    placed_line, _laid, _where = next(
        placed for placed in shown.canvas.placed if placed[0].key == line.key
    )
    assert placed_line is line
    start = point(shown, line.key, SAID, 5)
    end = point(shown, line.key, SAID, 10)
    drag(shown, start, end)
    assert shown.held.selection is not None

    QTest.keyClick(shown, Qt.Key.Key_C, Qt.KeyboardModifier.ControlModifier)

    copied = QApplication.clipboard().text()
    assert copied == "I will"
    assert "you" not in copied
    assert "我会" not in copied
    shown.close()
    hide_toast()


def test_unsave_toast_undo_restores_the_same_caption_occurrence_and_id(
    qapp: QApplication,
) -> None:
    tools = tools_for(ChineseDictionary(chinese_sample()), "hsk-2025")
    tools.vocabulary.set_level(Level("hsk-2025", 6))
    shown = CaptionWindow(
        "Discord.exe",
        APP,
        WindowChoices(),
        SourceLabel("Discord", "#4dd0e1"),
        mic=MIC,
        areas=areas,
        learner=tools,
    )
    shown.view.apply(finished_updates(1)[0])
    shown.apply_changed(new_caption=True)
    shown.show()
    qapp.processEvents()
    key = shown.view.lines[-1].key

    assert shown.save_line(key)
    vocabulary, sentence_id = shown._saved_occurrences[saved_key(shown.view.lines[-1])]
    assert shown.save_line(key)
    assert vocabulary.sentence(sentence_id) is None
    toast = current_toast()
    assert toast is not None and "Undo" in toast.text()
    QTest.mouseClick(toast, Qt.MouseButton.LeftButton)
    assert shown._saved_occurrences[saved_key(shown.view.lines[-1])] == (
        vocabulary,
        sentence_id,
    )
    assert vocabulary.sentence(sentence_id) is not None

    assert shown.save_line(key)
    toast = current_toast()
    assert toast is not None
    toast.dismiss()
    assert vocabulary.sentence(sentence_id) is None
    assert not shown._line_bookmarks.undo()
    shown.close()


@pytest.fixture
def window(qapp: QApplication) -> Iterator[CaptionWindow]:
    shown = window_of(qapp)
    at_one_moment(shown)  # never a slide begun by a busy runner's pause
    yield shown
    shown.close()


def place(window: CaptionWindow) -> Rect:
    g = window.geometry()
    return Rect(g.x(), g.y(), g.width(), g.height())


def test_it_opens_at_its_default_slot(window: CaptionWindow) -> None:
    assert place(window) == Rect(480, 650, 960, 300)
    assert window.windowTitle() == "Discord captions"


def test_detail_trace_records_real_single_window_actions_without_words(
    qapp: QApplication, caplog: pytest.LogCaptureFixture
) -> None:
    tracer = trace.Tracer()
    tracer.detail = True
    before = trace.use(tracer)
    try:
        update = finished_updates(1, start=900)[0]
        update = replace(update, clauses=(Clause("zebra-quartz"),))
        shown = window_of(qapp, captions=40)
        with caplog.at_level(logging.INFO, logger=trace.TRACE_LOG):
            shown.view.apply(update)
            shown.apply_changed(new_caption=True)
            shown.go_live()
            wheel(shown, 1)
            shown.go_live()
            shown.resize(900, 280)
            qapp.sendEvent(
                shown, QFocusEvent(QEvent.Type.FocusIn, Qt.FocusReason.OtherFocusReason)
            )
            qapp.sendEvent(
                shown,
                QFocusEvent(QEvent.Type.FocusOut, Qt.FocusReason.OtherFocusReason),
            )
            shown.set_show_mic(True)
            qapp.processEvents()
        payloads = [
            json.loads(record.message)
            for record in caplog.records
            if record.name == trace.TRACE_LOG
        ]
        actions = {payload["action"] for payload in payloads}
        assert {
            "scrolled_back",
            "back_to_live",
            "pill_shown",
            "pill_hidden",
            "resized",
            "focus_gained",
            "focus_lost",
            "source_filter_changed",
        } <= actions
        assert all(
            {
                "following",
                "pill",
                "view_height",
                "scroll_range",
                "scroll_offset",
                "newest_bottom",
                "line_height",
            }
            <= payload.keys()
            for payload in payloads
        )
        assert "zebra-quartz" not in caplog.text
        shown.close()
    finally:
        trace.use(before)


def test_detail_trace_identifies_a_real_joined_window(
    qapp: QApplication, caplog: pytest.LogCaptureFixture
) -> None:
    tracer = trace.Tracer()
    tracer.detail = True
    before = trace.use(tracer)
    windows = CaptionWindows(None, MIC, areas)
    try:
        windows.set_captioned([("first", APP), ("second", SECOND_APP)])
        windows.join()
        joined = windows.windows["first"]
        with caplog.at_level(logging.INFO, logger=trace.TRACE_LOG):
            joined.resize(900, 280)
            qapp.processEvents()
        payloads = [
            json.loads(record.message)
            for record in caplog.records
            if record.name == trace.TRACE_LOG
        ]
        resized = [item for item in payloads if item["action"] == "resized"]
        assert resized and resized[-1]["joined"] is True
        assert resized[-1]["source_count"] >= 1
    finally:
        windows.close()
        trace.use(before)


REAL_LENGTH = (
    (
        "周末的时候，我们一家人常常去城外的山上走走，呼吸新鲜空气，也顺便看看路边的风景。",
        (
            "On weekends my family often goes for a walk in the hills outside the"
            " city to breathe fresh air and enjoy the scenery along the way."
        ),
    ),
    (
        "这家小餐馆的老板每天早上五点就起床准备食材，所以他做的饺子总是特别新鲜好吃。",
        (
            "The owner of this small restaurant gets up at five every morning to"
            " prepare the ingredients, so his dumplings are always fresh."
        ),
    ),
)
"""Made-up lines of a real sentence's length: FLEURS's median is about 40 characters
of Chinese, or 120 of English."""


def test_a_new_window_shows_two_real_sentences_whole(qapp: QApplication) -> None:
    """A default window held about one real sentence, a long one's original cut at the
    top."""
    window = window_of(qapp, captions=0)
    for n, (original, translation) in enumerate(REAL_LENGTH):
        clause = Clause(original, {EN: translation})
        update = CaptionUpdate(
            CaptionId(f"real-{n}"), APP, CaptionKind.FINISHED, (clause,), ZH, (ZH,)
        )
        window.view.apply(update)
    window.apply_changed(new_caption=True)
    window.canvas.grab()  # painted: what it placed
    placed = window.canvas.placed
    assert len(placed) == 2
    assert all(rect.top() >= window.canvas.clear_top for _, _, rect in placed)
    window.close()


@pytest.mark.parametrize("percent", [0, 30, 82, 100])
def test_caption_header_and_pace_follow_panel_opacity_without_backing_box(
    qapp: QApplication, percent: int
) -> None:
    """Caption metadata keeps contrast without gaining an opaque backing box."""
    from polyglotic_desktop.ui_next.views.contrast import AA_TEXT, _mix, contrast

    scene = "#4a5a6a"
    opacity = percent / 100
    shown = window_of(qapp, captions=0, show_pace=True)
    try:
        at_one_moment(shown)
        shown.always_shown = True
        shown.resize(960, 260)
        shown.set_look(replace(shown.look, opacity=opacity, edge=TextEdge.NONE))
        shown.view.apply(finished_updates(1, APP)[0])
        shown.apply_changed(new_caption=True)
        qapp.processEvents()

        shot = QImage(shown.size(), QImage.Format.Format_ARGB32)
        shot.fill(QColor(scene))
        with QPainter(shot) as painter:
            shown.render(painter, QPoint(), QRegion(), QWidget.RenderFlag.DrawChildren)

        line, laid, placed_rect = shown.canvas.placed[0]
        assert laid.label is not None and "wpm" not in line.label
        box = (
            laid.label.lineAt(0)
            .naturalTextRect()
            .translated(placed_rect.topLeft())
            .toAlignedRect()
        )
        expected_bg = QColor(_mix(scene, shown.look.background, opacity))
        counts: dict[tuple[int, int, int], int] = {}
        for y in range(box.top(), box.bottom() + 1):
            for x in range(box.left(), box.right() + 1):
                colour = shot.pixelColor(x, y)
                rgb = (colour.red(), colour.green(), colour.blue())
                counts[rgb] = counts.get(rgb, 0) + 1
        dominant = QColor(*max(counts, key=counts.__getitem__))
        assert abs(dominant.red() - expected_bg.red()) <= 2
        assert abs(dominant.green() - expected_bg.green()) <= 2
        assert abs(dominant.blue() - expected_bg.blue()) <= 2
        if percent >= 82:
            for video in ("#000000", "#ffffff"):
                seen = _mix(video, shown.look.background, opacity)
                assert contrast(shown.canvas.ink.label.name(), seen) >= AA_TEXT
    finally:
        shown.close()
        qapp.processEvents()


def test_empty_window_hint_outlines_instead_of_opaque_box(qapp: QApplication) -> None:
    """At low panel opacity the empty-window hint uses an outline, not a box."""
    from polyglotic_desktop.ui_next.views.contrast import _mix

    scene = "#4a5a6a"
    shown = window_of(qapp, captions=0)
    try:
        at_one_moment(shown)
        shown.always_shown = True
        shown.resize(640, 200)
        shown.set_look(replace(shown.look, opacity=0.0, edge=TextEdge.NONE))
        qapp.processEvents()
        shot = QImage(shown.size(), QImage.Format.Format_ARGB32)
        shot.fill(QColor(scene))
        with QPainter(shot) as painter:
            shown.render(painter, QPoint(), QRegion(), QWidget.RenderFlag.DrawChildren)
        mid = QRect(180, 75, 280, 50)
        scene_rgb = QColor(_mix(scene, shown.look.background, 0.0))
        scene_px = 0
        halo_px = 0
        for y in range(mid.top(), mid.bottom()):
            for x in range(mid.left(), mid.right()):
                c = shot.pixelColor(x, y)
                if (c.red(), c.green(), c.blue()) == (
                    scene_rgb.red(),
                    scene_rgb.green(),
                    scene_rgb.blue(),
                ):
                    scene_px += 1
                elif c.red() <= 8 and c.green() <= 8 and c.blue() <= 8:
                    halo_px += 1
        assert scene_px > mid.width() * mid.height() * 0.5
        assert halo_px >= 40
    finally:
        shown.close()


def test_finished_captions_route_from_the_session_to_their_real_windows_and_pace(
    qapp: QApplication,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    original_caption_for = fake_server.caption_for

    def one_word_caption(header: Any) -> dict[str, Any]:
        answer = original_caption_for(header)
        clause = answer["clauses"][0]
        clause["original"] = "word"
        clause["words"] = [{"original": [0, 4], "start": 10.0, "end": 11.0}]
        return answer

    monkeypatch.setattr(fake_server, "caption_for", one_word_caption)
    now = time.perf_counter()
    monkeypatch.setattr(
        session_module,
        "time",
        SimpleNamespace(perf_counter=lambda: now, monotonic=time.monotonic),
    )
    server = FakeServer()
    app = App(server.url)
    windows = CaptionWindows(WindowStore(), MIC, areas)
    windows.set_captioned([("video", APP), ("other", SECOND_APP)])
    windows.set_show_mic("video", True)
    windows.set_show_mic("other", False)
    bridge = PaceBridge()
    bridge.caption.connect(windows.apply, Qt.ConnectionType.QueuedConnection)
    app.listener.caption_updated = bridge.caption.emit  # type: ignore[assignment]
    app.listener.respoken = (  # type: ignore[attr-defined]
        lambda caption_id: caption_id == CaptionId("app-respoken")
    )
    try:
        app.connection.start_listening(SETTINGS, app.speech.take)
        wait_until(app.listener.listening)
        app.speech.put(finished_speech("paced", now - 2.0), b"opus")
        app.speech.put(
            TranscriptionRequest(
                CaptionId("other-paced"),
                SpeechKind.FINISHED,
                Source(SECOND_APP, SourceCategory.VIDEO),
                now - 1.0,
                now,
            ),
            b"opus",
        )
        assert app.connection.listening is not None
        listening = app.connection.listening
        listening.speech_ready()
        video = windows.windows["video"]
        other = windows.windows["other"]
        for _ in range(100):
            qapp.processEvents()
            if video.view.lines and other.view.lines:
                break
            time.sleep(0.01)

        video_captions = video.view.captions_of(video.view.lines)
        other_captions = other.view.captions_of(other.view.lines)
        assert [caption.source_id for caption in video_captions] == [APP]
        assert [caption.source_id for caption in other_captions] == [SECOND_APP]
        assert all(
            caption.started_at is not None
            for caption in (*video_captions, *other_captions)
        )
        assert all(
            "wpm" not in line.label.lower()
            for line in (*video.view.lines, *other.view.lines)
        )
        assert not video.findChildren(QWidget, "caption_window.pace")
        assert listening._summary.pace(now)[0] > 0

        app.speech.put(
            TranscriptionRequest(
                CaptionId("own-paced"),
                SpeechKind.FINISHED,
                Source(MIC, SourceCategory.MIC),
                now - 1.0,
                now,
            ),
            b"opus",
        )
        listening.speech_ready()
        wait_until(lambda: listening._summary.pace(now)[2] > 0)

        now += 10.1
        app.speech.put(
            TranscriptionRequest(
                CaptionId("other-again"),
                SpeechKind.FINISHED,
                Source(SECOND_APP, SourceCategory.VIDEO),
                now - 0.5,
                now,
            ),
            b"opus",
        )
        listening.speech_ready()
        wait_until(lambda: listening._summary.pace(now)[1] == 51)

        app.speech.put(
            TranscriptionRequest(
                CaptionId("app-respoken"),
                SpeechKind.FINISHED,
                Source(APP, SourceCategory.VIDEO),
                now - 0.6,
                now,
            ),
            b"opus",
        )
        listening.speech_ready()
        wait_until(lambda: listening._summary.pace(now)[3] == 75)

        now += 10.1
        app.speech.put(
            TranscriptionRequest(
                CaptionId("own-again"),
                SpeechKind.FINISHED,
                Source(MIC, SourceCategory.MIC),
                now - 1.0,
                now,
            ),
            b"opus",
        )
        listening.speech_ready()
        wait_until(lambda: listening._summary.pace(now)[3] == 69)

        ended = listening._summary.ended(now)
        assert (ended.pace_them_mean, ended.pace_you_mean) == (51, 69)
        assert ended.pace_them_seconds_1_60 == 4
        assert ended.pace_you_seconds_1_60 == 1
        assert ended.pace_you_seconds_61_120 == 2
    finally:
        app.connection.close()
        server.stop()
        windows.close()


def test_the_hover_band_is_drawn_over_the_captions_which_dont_move(
    window: CaptionWindow, qapp: QApplication
) -> None:
    """Today's header pushed the captions down."""
    before = window.canvas.geometry()
    tops = {line.key: rect.top() for line, _, rect in window.canvas.placed}
    window.hovered = True
    window._show_band(True)
    window.canvas.repaint()
    assert window.band.isVisible()
    assert window.canvas.geometry() == before == window.rect()
    after = {line.key: rect.top() for line, _, rect in window.canvas.placed}
    assert after and all(after[key] == tops[key] for key in after)  # none moved
    assert window.band.geometry().bottom() < window.band_bottom()


def test_the_band_shows_80_ms_after_the_mouse_comes_and_goes_300_ms_after_it_leaves(
    window: CaptionWindow,
) -> None:
    QApplication.sendEvent(window, _enter())
    assert not window.band_shown
    assert window._band_in.interval() == 80 and window._band_in.isActive()
    window._band_in.timeout.emit()
    assert window.band_shown
    window.leaveEvent(None)
    assert window._band_out.interval() == 300 and window._band_out.isActive()
    window._band_out.timeout.emit()
    assert not window.band_shown


def _shown(window: CaptionWindow) -> list[tuple[int, float]]:
    window.canvas.repaint()
    return [(line.key, rect.top()) for line, _, rect in window.canvas.placed]


def _on_words(window: CaptionWindow) -> QPointF:
    """A point on the text of the newest caption drawn where the mouse can be on it:
    in the window, on no edge and not under the hover band. A caption sliding in is
    drawn from below the window's foot: a point on it there was on the bottom edge,
    which never holds."""
    window.canvas.repaint()
    band = window.band.geometry() if window.band.isVisible() else QRect()
    refused = []
    for line, laid, rect in reversed(window.placed()):
        for row in laid.rows:
            box = row.layout.lineAt(0).naturalTextRect()
            point = QPointF(
                rect.x() + box.center().x(), rect.y() + row.top + box.center().y()
            )
            why = {
                "outside": not window.rect().contains(point.toPoint()),
                "edge": bool(window._pointer.edges(point)),
                "band": band.contains(point.toPoint()),
                "no hit": window.canvas.hit(point) is None,
            }
            if not any(why.values()):
                return point
            refused.append(
                (
                    line.key,
                    round(point.x()),
                    round(point.y()),
                    *(k for k, v in why.items() if v),
                )
            )
    raise AssertionError(
        f"no caption's words drawn where the mouse can be, in {window.size()}"
        f" (clear_top {window.canvas.clear_top}, moving"
        f" {window.canvas.glide.moving(window.clock())}): {refused[:8]}"
    )


def _off_words(window: CaptionWindow) -> QPointF:
    """A point on the panel around the text: on no caption's words, the
    hover band or an edge."""
    window.canvas.repaint()
    for x in range(window.width() - 40, 40, -20):
        for y in range(BAND_HEIGHT + 20, window.height() - 20, 4):
            point = QPointF(x, y)
            if window.canvas.hit(point) is None and not window._pointer.edges(point):
                return point
    raise AssertionError("no panel without words")


def _move(window: CaptionWindow, pos: QPointF) -> None:
    """The mouse moved to `pos`, no button held."""
    window.mouseMoveEvent(
        QMouseEvent(
            QEvent.Type.MouseMove, pos, window.mapToGlobal(pos),
            Qt.MouseButton.NoButton, Qt.MouseButton.NoButton,
            Qt.KeyboardModifier.NoModifier,
        )
    )  # fmt: skip


def _ids(window: CaptionWindow) -> list[str]:
    return [str(line.caption_id) for line in window.view.lines]


def _still(before: list[tuple[int, float]], now: list[tuple[int, float]]) -> bool:
    """Every line shown `before` is where it was."""
    at = dict(now)
    return all(key in at and abs(at[key] - top) < 0.5 for key, top in before)


@pytest.mark.parametrize("skip", [False, True])
def test_leaving_a_busy_instant_window_shows_the_next_missed_caption(
    window: CaptionWindow,
    skip: bool,
) -> None:
    QApplication.sendEvent(window, _enter())
    _move(window, _on_words(window))
    before = _shown(window)[-1][0]
    for update in finished_updates(3, start=80):
        assert window.receive(update)

    if skip:
        window.pill.click()
    else:
        QApplication.sendEvent(window, QEvent(QEvent.Type.Leave))
        window._hold_timer.timeout.emit()

    motion = window.canvas._live_return
    shown: set[int] = set()
    for elapsed in range(0, motion.duration() + 1, 30):
        motion.setCurrentTime(elapsed)
        snapshot, _ = capture_frame(window, elapsed // 30, elapsed / 1000)
        shown.update(key[0] for key, row in snapshot.rows.items() if row.inked)
    assert before + 1 in shown
    assert _shown(window)[-1][0] == window.view.lines[-1].key
    assert window.pill.isHidden()


@pytest.mark.parametrize("missed", [1, 5])
@pytest.mark.parametrize("reduced", [False, True])
def test_hover_release_sweeps_once_to_the_newest_caption(
    window: CaptionWindow, monkeypatch: pytest.MonkeyPatch, missed: int, reduced: bool
) -> None:
    monkeypatch.setattr(window.canvas, "_motion_reduced", lambda: reduced)
    QApplication.sendEvent(window, _enter())
    _move(window, _on_words(window))
    held = _shown(window)
    held_key, held_top = held[-1]
    for update in finished_updates(missed, start=80):
        assert window.receive(update)
    newest = window.view.lines[-1].key
    assert _still(held, _shown(window))
    assert window.pill.text().endswith(f"{missed} new")

    QApplication.sendEvent(window, QEvent(QEvent.Type.Leave))
    assert window._hold_timer.isActive()
    assert not window.view.scroll.following
    window._hold_timer.timeout.emit()

    assert window.view.scroll.following and window.pill.isHidden()
    assert not window.canvas.glide.moving(window.clock())
    if not reduced:
        motion = window.canvas._live_return
        assert motion.state() == motion.State.Running
        assert _still(held, _shown(window))
        visible = []
        for progress in range(0, motion.duration() + 1, 30):
            motion.setCurrentTime(progress)
            if progress == motion.duration() // 3:
                assert dict(_shown(window))[held_key] < held_top
            snapshot, _ = capture_frame(window, progress // 30, progress / 1000)
            visible.append(
                max(key[0] for key, row in snapshot.rows.items() if row.inked)
            )
        assert visible[0] == held_key and visible[-1] == newest
        assert visible == sorted(visible)
    assert _shown(window)[-1][0] == newest


@pytest.mark.parametrize("during_return", [False, True])
def test_hover_release_preserves_an_intentional_wheel_scroll(
    window: CaptionWindow, monkeypatch: pytest.MonkeyPatch, during_return: bool
) -> None:
    monkeypatch.setattr(window.canvas, "_motion_reduced", lambda: False)
    QApplication.sendEvent(window, _enter())
    _move(window, _on_words(window))
    held_key = _shown(window)[-1][0]
    for update in finished_updates(12, start=80):
        assert window.receive(update)

    QApplication.sendEvent(window, QEvent(QEvent.Type.Leave))
    if during_return:
        window._hold_timer.timeout.emit()
        animation = window.canvas._live_return
        assert animation.state() == animation.State.Running
        animation.setCurrentTime(animation.duration() // 4)
        _shown(window)
    wheel(window, 1)
    anchor = window.view.scroll.anchor
    assert anchor is not None and anchor.key <= held_key
    assert (
        window.canvas._live_return.state() == window.canvas._live_return.State.Stopped
    )
    if window._hold_timer.isActive():
        window._hold_timer.timeout.emit()
    assert window.view.scroll.anchor == anchor and window.pill.isVisible()


def test_the_mouse_on_the_words_holds_the_view_not_the_captions(
    window: CaptionWindow,
) -> None:
    """Lines must stay under the pointer as captions arrive so a click still hits the
    same word."""
    QApplication.sendEvent(window, _enter())
    _move(window, _on_words(window))  # reaching for a word
    before = _shown(window)
    (new,) = finished_updates(1, start=40)
    assert window.receive(new)  # in at once
    assert window.view.lines[-1].caption_id == new.caption_id
    assert _still(before, _shown(window))  # nothing moved under the mouse
    assert not window.pill.isHidden() and "1 new" in window.pill.text()
    window.leaveEvent(None)  # off the window: live a moment later
    assert not window.view.scroll.following and window._hold_timer.isActive()
    assert window._hold_timer.interval() == round(VIEW_GRACE_SEC.value * 1000)
    window._hold_timer.timeout.emit()
    assert window.view.scroll.following and window.pill.isHidden()
    _finish_live_return(window)
    assert _shown(window)[-1][0] == window.view.lines[-1].key


def test_only_the_words_hold_the_view(window: CaptionWindow) -> None:
    """The mouse coming over the window, or moving over the panel around the text,
    held every new caption. Only the words hold now - the view, not the captions - and
    moving off them lets it go."""
    first, second, third, fourth = finished_updates(4, start=40)
    panel = _off_words(window)
    QApplication.sendEvent(window, QEnterEvent(panel, panel, panel))
    assert window.receive(first)  # came over the panel: not held
    _move(window, _off_words(window))
    assert window.receive(second) and window.view.scroll.following
    _move(window, _on_words(window))
    assert window.receive(third)  # on a caption's words: in, the view held
    assert not window.view.scroll.following
    _move(window, _off_words(window))  # off them: live after the grace
    window._hold_timer.timeout.emit()
    assert window.view.scroll.following
    assert _ids(window)[-1] == str(third.caption_id)
    window.hovered, window.band_shown = True, False
    window._show_band(True)
    _move(window, QPointF(window.band.geometry().center()))
    assert window.receive(fourth) and window.view.scroll.following  # the band
    window._show_band(False)


def test_a_busy_runners_pause_never_slides_a_tests_captions(
    qapp: QApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    """On GitHub's machines a pause of 0.1 s between two arrivals - the runner busy,
    or collecting garbage - slid the second in, drawn below the window's foot with
    nothing above it, and the hold and drag tests missed the words. A test's window
    (`at_one_moment`) has its captions arrive at one moment, whatever the runner does
    between them."""
    window = window_of(qapp)
    at_one_moment(window)
    paused = [0.0]
    real = time.monotonic
    monkeypatch.setattr(time, "monotonic", lambda: real() + paused[0])
    first, second, third = finished_updates(3, start=40)
    window.receive(first)
    paused[0] += 0.1  # the runner pauses
    window.receive(second)
    paused[0] += 0.1  # another runner pause before the batch exceeds window height
    window.receive(third)
    window.canvas.repaint()
    assert not window.canvas.glide.moving(window.clock())
    assert any(rect.bottom() <= window.height() for _, _, rect in window.placed())
    window.close()


def test_the_words_of_a_caption_still_sliding_in_hold_the_view(
    window: CaptionWindow,
) -> None:
    """A pause between two arrivals - a busy runner's 0.1 s - and the second slides in
    from below the window's foot. The mouse on visible words holds the view as the
    next caption arrives."""
    # Keep the two arrivals and their metadata within a screenful of motion.
    window.resize(window.width(), 360)
    now = [window.clock() + 10.0]  # well after the window opened
    window.clock = lambda: now[0]
    window.resize(window.width(), 560)  # two arrivals fit, even with Linux fonts
    window.canvas.repaint()
    first, second, third = finished_updates(3, start=40)
    panel = _off_words(window)
    QApplication.sendEvent(window, QEnterEvent(panel, panel, panel))
    assert window.receive(first)  # came over the panel: not held
    now[0] += 0.1
    assert window.receive(second)
    window.canvas.repaint()
    assert window.canvas.glide.moving(now[0])  # still sliding in
    _move(window, _on_words(window))
    assert window.receive(third)
    assert not window.view.scroll.following


def test_a_mouse_moving_over_the_words_for_20_s_holds_no_caption(
    window: CaptionWindow,
) -> None:
    """Moving the pointer over a caption window must not stall incoming text."""
    now = [0.0]
    window.clock = lambda: now[0]
    QApplication.sendEvent(window, _enter())
    _move(window, _on_words(window))
    before = _shown(window)
    updates = iter(finished_updates(20, start=100))
    for tick in range(80):
        now[0] += 0.25
        _move(window, _on_words(window))
        if tick % 4 == 0:
            update = next(updates)
            window.receive(update)
            assert window.view.lines[-1].caption_id == update.caption_id
    assert _still(before, _shown(window))
    assert "20 new" in window.pill.text()


def test_a_mouse_left_on_the_words_keeps_the_view_and_the_captions_come(
    window: CaptionWindow,
) -> None:
    """A parked mouse mustn't stop the captions: they come in, the view
    holds and Back to live counts them; Back to live goes live at once."""
    QApplication.sendEvent(window, _enter())
    _move(window, _on_words(window))
    for update in finished_updates(3, start=40):
        assert window.receive(update)
    assert "3 new" in window.pill.text()
    window.pill.click()
    assert window.view.scroll.following and window.pill.isHidden()


def test_no_pill_after_the_mouse_leaves_and_the_view_returns_to_live(
    window: CaptionWindow,
) -> None:
    """A caption gliding home must not start a fresh hold when its words pass under
    the pointer which just released the old hold."""
    QApplication.sendEvent(window, _enter())
    _move(window, _on_words(window))
    for update in finished_updates(3, start=40):
        assert window.receive(update)
    assert window._view_holding() and window.pill.text().endswith("3 new")

    _move(window, _off_words(window))
    window._hold_timer.timeout.emit()
    assert window.view.scroll.following and window.pill.isHidden()
    _move(window, _on_words(window))  # the home glide puts words under it
    _finish_live_return(window)
    window.canvas.glide.stop()
    window._refresh()
    window._refresh()
    (new,) = finished_updates(1, start=50)
    assert window.receive(new)
    assert window.view.scroll.following and window.pill.isHidden()
    assert not window._view_holding()


def test_no_pill_when_scanning_across_words_then_leaving(
    window: CaptionWindow,
) -> None:
    """Several short hover gestures still constitute one released scan."""
    QApplication.sendEvent(window, _enter())
    for update in finished_updates(3, start=40):
        _move(window, _on_words(window))
        assert window.receive(update)
        _move(window, _off_words(window))
    window._hold_timer.timeout.emit()
    _move(window, _on_words(window))  # words crossing the resting pointer
    _finish_live_return(window)
    window.canvas.glide.stop()
    window._refresh()
    assert window.view.scroll.following and not window._view_holding()
    assert window.pill.isHidden()


def test_back_to_live_by_space_during_a_hold_leaves_no_pill(
    window: CaptionWindow,
) -> None:
    """Space and the pill share go_live; its hover gesture stays dismissed."""
    QApplication.sendEvent(window, _enter())
    _move(window, _on_words(window))
    for update in finished_updates(2, start=40):
        assert window.receive(update)
    assert window._view_holding()

    window.go_live()  # the app's Space action invokes this slot
    _move(window, _on_words(window))
    _finish_live_return(window)
    window.canvas.glide.stop()
    window._refresh()
    assert window.view.scroll.following and not window._view_holding()
    assert window.pill.isHidden()


@pytest.mark.parametrize("reduced", [False, True])
def test_back_to_live_pill_sweeps_once_from_held_caption_to_newest(
    window: CaptionWindow, monkeypatch: pytest.MonkeyPatch, reduced: bool
) -> None:
    monkeypatch.setattr(window.canvas, "_motion_reduced", lambda: reduced)
    QApplication.sendEvent(window, _enter())
    _move(window, _on_words(window))
    before = _shown(window)
    assert window._view_holding()
    for update in finished_updates(9, start=80):
        assert window.receive(update)
    assert _still(before, _shown(window))
    newest = window.view.lines[-1].key

    window.pill.click()

    assert window.view.scroll.following and window.pill.isHidden()
    if not reduced:
        assert _still(before, _shown(window))
        motion = window.canvas._live_return
        visible = []
        for progress in range(0, motion.duration() + 1, 30):
            motion.setCurrentTime(progress)
            snapshot, _ = capture_frame(window, progress // 30, progress / 1000)
            visible.append(
                max(key[0] for key, row in snapshot.rows.items() if row.inked)
            )
        assert visible[0] == before[-1][0] and visible[-1] == newest
        assert visible == sorted(visible)
        assert visible[0] < visible[len(visible) // 2] < visible[-1]
    assert _shown(window)[-1][0] == newest


@pytest.mark.parametrize(
    "route", ("pill", "space", "shortcut", "end", "wheel", "scrollbar")
)
def test_back_to_live_beats_pointer_jitter_until_the_mouse_reenters_words(
    qapp: QApplication, window: CaptionWindow, route: str
) -> None:
    """Clicking the pill necessarily leaves the pointer beside caption words.  Its
    first tiny movement there must not recreate the hold that the learner just
    dismissed; leaving and returning deliberately may hold again."""
    from tests.ui.fakes import FakeAppList, MemorySettingsStore
    from tests.ui_next.test_hotkeys_settings import FakeHotkeys

    from polyglotic_desktop.core.listening.hotkeys import keys as hotkey_keys
    from polyglotic_desktop.core.listening.hotkeys import scopes as hotkey_scopes
    from polyglotic_desktop.main import AppHotkeys, LocalHotkeys
    from polyglotic_desktop.ui.app import DesktopApp

    QApplication.sendEvent(window, _enter())
    words = _on_words(window)
    _move(window, words)
    for update in finished_updates(2, start=70):
        assert window.receive(update)
    assert window.pill.text().endswith("2 new")
    assert not window.pill.geometry().contains(words.toPoint())

    if route == "pill":
        window.pill.click()
    elif route in {"space", "shortcut"}:
        FakeHotkeys.made.clear()
        desktop = DesktopApp(MemorySettingsStore({}), None, FakeAppList())
        desktop.go_live.triggered.connect(window.go_live)
        hotkeys = AppHotkeys(FakeHotkeys, desktop.hotkey_pressed.emit)
        local = LocalHotkeys(qapp, desktop.hotkey_pressed.emit)
        try:
            if route == "space":
                keys = hotkey_keys({})
                hotkeys.follow(keys, scopes=hotkey_scopes(keys, {}))
                local.set_bindings(hotkeys.local_bound)
                desktop.set_hotkeys(keys)
                window.activateWindow()
                window.setFocus()
                qapp.processEvents()
                QTest.keyClick(window, Qt.Key.Key_Space)
            else:
                keys = hotkey_keys({"live": "shift+f9"})
                hotkeys.follow(keys, scopes=hotkey_scopes(keys, {"live": "everywhere"}))
                local.set_bindings(hotkeys.local_bound)
                desktop.set_hotkeys(keys)
                assert desktop.go_live.shortcut().toString() == "Shift+F9"
                FakeHotkeys.made[0].bindings["shift+f9"]()
            qapp.processEvents()
        finally:
            qapp.removeEventFilter(local)
            local.deleteLater()
            hotkeys.stop()
            desktop.close()
    elif route == "end":
        QTest.keyClick(window, Qt.Key.Key_End)
    elif route == "wheel":
        QApplication.sendEvent(
            window,
            QWheelEvent(
                words,
                window.mapToGlobal(words),
                QPoint(0, 0),
                QPoint(0, -120 * 12),
                Qt.MouseButton.NoButton,
                Qt.KeyboardModifier.NoModifier,
                Qt.ScrollPhase.NoScrollPhase,
                False,
            ),
        )
    else:
        window._reveal_scroll_bar()
        assert window.scroll_bar.value() < window.scroll_bar.maximum()
        window.scroll_bar.setValue(window.scroll_bar.maximum())
    assert window.view.scroll.following and window.pill.isHidden()
    _move(window, words + QPointF(2, 1))  # Small pointer jitter
    now = window.clock()
    window.clock = lambda: now
    for update in finished_updates(2, start=80):
        assert window.receive(update)
        assert window.view.scroll.following and window.pill.isHidden()
        now += 2
        window._tick()
        assert window.view.scroll.following and window.pill.isHidden()
        assert _shown(window)[-1][0] == window.view.lines[-1].key

    at_one_moment(window)
    _move(window, _off_words(window))
    _move(window, _on_words(window))
    (new,) = finished_updates(1, start=90)
    assert window.receive(new)
    assert not window.view.scroll.following
    assert window.pill.text().endswith("1 new")


def test_a_locked_window_never_holds_its_captions(window: CaptionWindow) -> None:
    window.set_locked(True)
    QApplication.sendEvent(window, _enter())
    _mouse(window, "move", QPointF(300, 120))
    (new,) = finished_updates(1, start=40)
    assert window.receive(new)
    window.set_locked(False)


def test_recording_strip_keeps_language_before_stop(tmp_path: Path) -> None:
    import os
    import subprocess

    code = f"from {__name__} import _recording_strip; _recording_strip()"
    command = [sys.executable, "-c", code, str(tmp_path)]
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen")
    subprocess.run(command, env=env, timeout=70, check=True)


def _recording_strip() -> None:
    from itertools import pairwise

    from tests.shell import recorder
    from tests.shell.test_recording_retention_quit import SOURCE, _wait_for

    seed, wrap = recorder.seed_data_folder, recorder._install_main_wrappers
    errors: list[Exception] = []

    def profile(data, *, settings, with_consent):
        settings.update(source_chosen=True, whole_system=True, interface_language="en")
        settings["history_enabled"] = True
        settings.update(kept_session_notice_shown=True, audio_clip_notice_seen=True)
        seed(data, settings=settings, with_consent=with_consent)

    def exercise(interface):
        window = interface.windows.windows[SOURCE]
        clips = interface.history.recording
        chip, record = window.chip, window.record_button
        left = Qt.MouseButton.LeftButton
        QApplication.sendEvent(window, _enter())
        _wait_for(record.isVisible, "Record did not appear")
        if record.isChecked():  # History may already be recording.
            QTest.mouseClick(record, left)
        assert clips.mode(SOURCE) is None
        QTest.mouseClick(record, left)
        least, name = window._band.full_strip_least(), chip.accessibleName()
        labels: list[str] = []
        row = [window.tag, chip, record, window.mic_button]
        rest = (window.usage_ring, *window.buttons.values())
        row.extend(b for b in rest if b.isVisible())
        for width in (*range(1200, least, -16), least, 1200):
            window.resize(width, 300)
            assert clips.mode(SOURCE) == "session"
            assert record.isChecked() and record.text() == "● Stop"
            assert chip.toolTip() == chip.accessibleName() == name
            assert all(b.isVisible() and b.width() > 0 for b in row)
            for a, b in pairwise(row):
                assert a.geometry().right() < b.x(), (width, a, b)
            if not labels or labels[-1] != chip.text():
                labels.append(chip.text())
            if width == least:
                assert window.tag.dot_only and not chip.icon().isNull()
                QTest.mouseClick(chip, left)
                assert window.languages.isVisible()
                QTest.mouseClick(chip, left)
        assert labels == ["Detect → English  ▾", "→ EN  ▾", "", "Detect → English  ▾"]
        QTest.mouseClick(record, left)
        assert not record.isChecked() and clips.mode(SOURCE) is None

    def install(main, log, state, *, on_exec, **kwargs):
        def drive(app):
            try:
                exercise(state["interface"])
            except Exception as error:  # noqa: BLE001 - re-raise outside Qt's callback
                errors.append(error)
            on_exec(app)

        wrap(main, log, state, on_exec=drive, **kwargs)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(recorder, "seed_data_folder", profile)
        patch.setattr(recorder, "_install_main_wrappers", install)
        result = recorder.run_scenario("normal_tray_quit", Path(sys.argv[1]))
    if errors:
        raise errors[0]
    assert result["exit_code"] == 0


@pytest.mark.parametrize("with_stop", [False, True], ids=["without-stop", "with-stop"])
def test_band_gap_keeps_globe_on_left_at_widest_icon_width(
    window: CaptionWindow, with_stop: bool
) -> None:
    """In icon mode the language globe stays left of the stretch, so _band_gap
    measures space between the left group and the right buttons."""
    window.record_button.setVisible(with_stop)
    window.record_button.setChecked(with_stop)
    window._show_band(True)
    # Find the widest width that enters StripLabels.ICONS (widest globe width).
    widest_icon = None
    least = window._minimum().width
    for width in range(1200, least - 1, -4):
        window.resize(width, 300)
        if window.strip_labels is StripLabels.ICONS and not window.chip.isHidden():
            widest_icon = width
            break
    assert widest_icon is not None
    window.resize(widest_icon, 300)

    gap_from, gap_to = window._notice_display.band_gap()
    left_widgets = [window.tag, window.chip]
    if with_stop:
        left_widgets.append(window.record_button)
    expected_left = window.band.x() + max(w.x() + w.width() for w in left_widgets)
    right_widgets = [
        *(b for _, b in window._band.strip_buttons() if not b.isHidden()),
        *(c for c in (window.mic_button, window.usage_ring) if not c.isHidden()),
    ]
    expected_right = window.band.x() + min(b.x() for b in right_widgets)
    assert gap_from == expected_left + NOTICE_GAP
    assert gap_to == expected_right - NOTICE_GAP
    assert gap_to > gap_from

    window.show_notice("OK")
    assert window.notice.width() <= gap_to - gap_from
    place = window._notice_display.place()
    assert place.y() < window.caption_rect().y() + BAND_HEIGHT
    assert place.x() >= gap_from
    assert place.x() + window.notice.width() <= gap_to

    window.show_notice("Paused")
    if window.notice.width() > gap_to - gap_from:
        assert (
            window._notice_display.place().y()
            >= window.caption_rect().y() + BAND_HEIGHT
        )


@pytest.mark.parametrize("text_scale", [1.0, 2.0], ids=["100-percent", "200-percent"])
def test_the_strip_keeps_open_transcript_and_has_no_main_window_button(
    window: CaptionWindow, qapp: QApplication, text_scale: float
) -> None:
    """A minimal strip, no fold; when it's narrow the label shortens first. Transcript
    follows Word links, is never folded, and Open Polyglotic is gone; close stays
    last."""
    font = window.font()
    font.setPointSizeF(font.pointSizeF() * text_scale)
    window.setFont(font)
    window.controls["transcript"].setText("Side panel")
    assert list(window.buttons) == [*DESTINATIONS, *STRIP[1:]]
    assert "links" not in window.buttons
    assert DESTINATIONS == ("transcript", "saved_sentences")
    assert "main_window" not in window.buttons
    assert "main_window" not in window.controls
    assert list(window.buttons)[-1] == "stop"
    assert [b.defaultAction() for b in window.buttons.values()] == [
        window.controls[name] for name in window.buttons
    ]
    window.hovered = True
    window._show_band(True)
    window.resize(960, 180)
    qapp.processEvents()
    # Report a problem and Fill the width are absent from the default strip.
    assert window.buttons["report"].isHidden() and "fill" not in window.buttons
    shown = [b for name, b in window.buttons.items() if name != "report"]
    # each its own width: its words', or an icon's as wide as its glyph was
    hints = [max(b.sizeHint().width(), b.minimumWidth()) for b in shown]
    assert [b.width() for b in shown] == hints
    # the language chip right after the label
    assert window.chip.isVisible()
    assert window.chip.x() >= window.tag.geometry().right()
    assert window.chip.x() - window.tag.geometry().right() <= 8
    window.resize(window._band.full_strip_least(), 180)
    qapp.processEvents()
    assert all(not b.isHidden() and b.width() > 0 for b in shown)
    assert window.chip.isVisible() and not window.chip.icon().isNull()
    assert window.tag.width() > 0
    window.resize(window._minimum().width, 180)
    qapp.processEvents()
    assert window.band.minimumSizeHint().width() <= window.band.width()
    assert window.buttons["settings"].isVisible()
    assert window.buttons["stop"].isVisible()


def test_an_alpha_testers_strip_reports_a_problem_at_every_width(
    window: CaptionWindow, qapp: QApplication
) -> None:
    """The action is one click away in the caption window."""
    asked: list[bool] = []
    window.report_wanted.connect(lambda: asked.append(True))
    window.set_reporting(True)
    window.hovered = True
    window._show_band(True)
    window.resize(900, 180)
    qapp.processEvents()
    shown = [b for name, b in window.buttons.items() if name != "fill"]
    assert all(not b.isHidden() and b.width() > 0 for b in shown)
    window.buttons["report"].click()
    assert asked == [True]
    window.set_reporting(False)
    assert window.buttons["report"].isHidden()


def test_the_settings_popover_has_the_rest_in_order(
    window: CaptionWindow, qapp: QApplication
) -> None:
    window.hovered = True
    window._show_band(True)
    window.buttons["settings"].click()
    popover = window.popover
    assert popover is not None and popover.isVisible()
    assert [name for name in popover.rows if name in ROWS] == list(ROWS)
    shown = [name for name in ROWS if not popover.rows[name].isHidden()]
    order = [popover.rows[name].geometry().top() for name in shown]
    hidden = ("join",)  # one window; lyrics lives in the language popover
    assert order == sorted(order)
    assert all(popover.rows[name].isHidden() for name in hidden)
    stop = popover.rows["stop"]
    assert isinstance(stop, QPushButton) and stop.text() == "Stop captioning Discord"
    window.buttons["settings"].click()  # the button closes it too
    assert not popover.isVisible()


def test_the_caption_window_is_shown_passively_but_can_take_focus(
    window: CaptionWindow,
) -> None:
    """Showing captions is passive; clicking their text can activate them."""
    window.hovered = True
    window._show_band(True)
    window.toggle_settings()
    popover = window.popover
    assert popover is not None
    # on Linux the popover takes the keyboard while it's open: its test is
    # test_popover_takes_the_keyboard.py
    assert not window.windowFlags() & Qt.WindowType.WindowDoesNotAcceptFocus
    if sys.platform == "win32":
        assert window.windowFlags() & Qt.WindowType.WindowMinimizeButtonHint
    for shown in (window,) if popover.takes_the_keyboard else (window, popover):
        if shown is popover:
            assert shown.windowFlags() & Qt.WindowType.WindowDoesNotAcceptFocus
        assert shown.testAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
    assert all(
        child.focusPolicy() == Qt.FocusPolicy.NoFocus
        for child in popover.findChildren(QWidget)
    )
    assert not popover.findChildren(QMenu)  # nothing opens a window of its own


def test_the_language_list_says_why_mongolian_and_kazakh_are_not_there(
    window: CaptionWindow,
) -> None:
    """Under the list while it's open, as the transcript rail's Translate into row
    says it."""
    window.hovered = True
    window._show_band(True)
    window.toggle_languages()
    popover = window.languages
    assert popover is not None
    assert not popover.not_offered.isVisible()  # the list shut
    popover.language.click()
    assert popover.not_offered.isVisible()
    assert popover.not_offered.text() == not_offered_note()
    popover.language.click()
    assert not popover.not_offered.isVisible()


def test_changes_in_the_popover_apply_at_once(window: CaptionWindow) -> None:
    stopped: list[bool] = []
    window.stop_wanted.connect(lambda: stopped.append(True))
    window.hovered = True
    window._show_band(True)
    window.toggle_languages()
    popover = window.languages
    assert popover is not None
    popover.language.click()  # the list opens inside the popover
    assert popover.languages.isVisible()
    original_only = popover.languages.item(0)
    popover._language_chosen(original_only)
    assert window.choices.target is None and not popover.languages.isVisible()
    assert popover.language.text().startswith("Original only")
    window.controls["show_mic"].trigger()
    assert window.choices.show_mic
    window.controls["stop"].trigger()
    assert stopped and popover.isVisible()  # it stays open until closed


def test_esc_or_a_click_elsewhere_closes_it(
    window: CaptionWindow, qapp: QApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    held: set[str] = set()
    window.keys = lambda name: name in held
    window.hovered = True
    window._show_band(True)
    window.toggle_settings()
    popover = window.popover
    assert popover is not None and popover._poll.isActive()
    held.add("escape")  # Esc, wherever the keyboard is (a game, say)
    popover._look_at_keys()
    assert not popover.isVisible() and not popover._poll.isActive()
    held.clear()
    window.toggle_settings()
    held.add("mouse")
    inside = popover.frameGeometry().center()
    monkeypatch.setattr(QCursor, "pos", staticmethod(lambda: inside))
    popover._look_at_keys()
    assert popover.isVisible()  # a click in it
    elsewhere = popover.frameGeometry().bottomRight() + QPoint(300, 300)
    monkeypatch.setattr(QCursor, "pos", staticmethod(lambda: elsewhere))
    popover._look_at_keys()
    assert not popover.isVisible()  # a click on another app
    held.clear()
    window.toggle_settings()
    QApplication.sendEvent(
        popover,
        QKeyEvent(
            QEvent.Type.KeyPress, Qt.Key.Key_Escape, Qt.KeyboardModifier.NoModifier
        ),
    )
    assert not popover.isVisible()  # Esc while this app has the keyboard


def test_it_keeps_the_strip_and_closes_when_locked_or_hidden(
    window: CaptionWindow,
) -> None:
    window.hovered = True
    window._show_band(True)
    window.toggle_settings()
    popover = window.popover
    assert popover is not None
    window._band_left()
    assert window.band_shown and popover.isVisible()
    window.set_locked(True)
    assert not popover.isVisible() and not window.band_shown
    window.set_locked(False)
    window._show_band(True)
    window.toggle_settings()
    window.hide()
    assert not popover.isVisible()


def test_beside_the_button_flipped_to_stay_on_the_screen() -> None:
    area = Rect(0, 0, 1920, 1040)
    low = QRect(1880, 1000, 26, 22)  # a window at the bottom right
    at = beside(low, (280, 400), area)
    assert at.y() + 400 <= low.top() and at.x() + 280 <= area.right
    high = QRect(900, 100, 26, 22)
    at = beside(high, (280, 400), area)
    assert at.y() >= high.bottom() and at.x() + 280 == high.right() + 1


def test_a_resize_step_lays_out_again_in_the_same_frame_and_keeps_the_preset(
    window: CaptionWindow,
) -> None:
    start = place(window)
    drag = _Drag(Edge.TOP, QPointF(), start)
    window.resize_by(drag, 0, -120)
    assert place(window) == Rect(480, 530, 960, 420)  # the bottom stays
    assert window.choices.preset is Preset.BOTTOM_CENTRE
    width = window.canvas.placed[0][2].width()
    window.resize_by(_Drag(Edge.RIGHT, QPointF(), place(window)), -100, 0)
    assert place(window).centre[0] == start.centre[0]  # centred: both sides
    assert window.canvas.placed[0][2].width() == width - 200  # rewrapped already


def test_a_resize_stops_at_the_minimum_and_a_real_drag_saves_the_place(
    window: CaptionWindow, qapp: QApplication
) -> None:
    changed = []
    window.changed.connect(lambda: changed.append(True))
    top_middle = QPointF(480, 2)
    _mouse(window, "press", top_middle)
    _mouse(window, "move", top_middle + QPointF(0, 400))
    _mouse(window, "release", top_middle + QPointF(0, 400))
    assert window.height() == MIN_PANEL.height
    assert window.choices.geometry == place(window)
    assert window.choices.preset is Preset.BOTTOM_CENTRE and changed


def test_a_resize_drag_says_what_it_did_in_sizes_only(
    window: CaptionWindow, caplog: pytest.LogCaptureFixture
) -> None:
    """The log says each resize drag's edges and sizes - and when nothing changed -
    never a caption or an app."""
    caplog.set_level(logging.INFO, logger="polyglotic_desktop.ui_next.caption_window")
    top_middle = QPointF(480, 2)
    _mouse(window, "press", top_middle)
    _mouse(window, "move", top_middle + QPointF(0, 400))
    _mouse(window, "release", top_middle + QPointF(0, 400))
    _mouse(window, "press", top_middle)
    _mouse(window, "move", top_middle + QPointF(0, 50))  # at the minimum already
    _mouse(window, "release", top_middle + QPointF(0, 50))
    said = [r.getMessage() for r in caplog.records if "resized" in r.getMessage()]
    least = MIN_PANEL.height
    wide = window._minimum().width  # the strip's, or MIN_PANEL's
    shrunk = f"960 x 300 to 960 x {least} (least {wide} x {least})"
    kept = f"960 x {least} to 960 x {least} (least {wide} x {least}) - unchanged"
    assert said == [
        f"caption window 0 resized at TOP: {shrunk}",
        f"caption window 0 resized at TOP: {kept}",
    ]


def test_moving_snaps_to_a_preset_or_is_where_i_put_it(window: CaptionWindow) -> None:
    start = place(window)
    window.move_by(_Drag(Edge.NONE, QPointF(), start), -430, 10)  # near Bottom left
    assert place(window).x == 40
    assert window.notice.text() == "Bottom left"
    window.mouseReleaseEvent(_release_after(window, Preset.BOTTOM_LEFT))
    assert window.choices.preset is Preset.BOTTOM_LEFT
    window.move_by(_Drag(Edge.NONE, QPointF(), place(window)), 300, -300)
    window.mouseReleaseEvent(_release_after(window, Preset.CUSTOM))
    assert window.choices.preset is Preset.CUSTOM
    assert window.choices.geometry == place(window)


def test_moving_is_clamped_to_the_work_area(window: CaptionWindow) -> None:
    window.move_by(_Drag(Edge.NONE, QPointF(), place(window)), 5000, 5000)
    assert place(window).right == AREA.right and place(window).bottom == AREA.bottom


@pytest.mark.parametrize("native", [True, False])
def test_windows_uses_system_move_or_falls_back(
    window: CaptionWindow, monkeypatch: pytest.MonkeyPatch, native: bool
) -> None:
    class Handle:
        calls = 0

        def startSystemMove(self) -> bool:
            self.calls += 1
            return native

    handle = Handle()
    monkeypatch.setattr(
        "polyglotic_desktop.ui_next.system_move.WINDOWS_SYSTEM_MOVE", True
    )
    monkeypatch.setattr(CaptionWindow, "windowHandle", lambda _self: handle)
    moved: list[tuple[int, int]] = []
    landed: list[None] = []
    monkeypatch.setattr(window, "move_by", lambda _drag, dx, dy: moved.append((dx, dy)))
    monkeypatch.setattr(window, "_stop_glide", lambda: landed.append(None))
    point = QPointF(window.width() / 2, window.height() / 2)
    _mouse(window, "press", point)
    _mouse(window, "move", point + QPointF(10, 10))
    _mouse(window, "move", point + QPointF(20, 20))
    assert handle.calls == 1
    assert moved == ([] if native else [(10, 10), (20, 20)])
    assert landed == ([None] if native else [])
    if native:
        monkeypatch.setattr(
            "polyglotic_desktop.ui_next.system_move.handle_native_move",
            lambda *_args: True,
        )
        assert window.nativeEvent(b"windows_generic_MSG", 0) == (True, 1)


def test_native_move_exit_saves_once(
    window: CaptionWindow, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        "polyglotic_desktop.ui_next.system_move.WINDOWS_SYSTEM_MOVE", True
    )
    monkeypatch.setattr(
        CaptionWindow,
        "windowHandle",
        lambda _self: SimpleNamespace(startSystemMove=lambda: True),
    )
    changed: list[None] = []
    window.changed.connect(lambda: changed.append(None))
    point = QPointF(window.width() / 2, window.height() / 2)
    _mouse(window, "press", point)
    _mouse(window, "move", point + QPointF(10, 10))
    window.move(123, 234)
    message = NativeMessage(None, WM_EXITSIZEMOVE, 0, 0)
    window.nativeEvent(b"windows_generic_MSG", ctypes.addressof(message))
    assert window.choices.geometry == place(window)
    assert changed == [None]
    assert window._drag is None


def test_text_size_is_live_and_the_window_keeps_its_size(window: CaptionWindow) -> None:
    before = place(window)
    newest = window.view.lines[-1].key
    window.step_text(3)
    assert window.view.text_size == 1.3 == window.choices.text_size
    assert place(window) == before
    assert window.canvas.placed[-1][0].key == newest  # still at the bottom
    for _ in range(40):
        window.step_text(1)
    assert window.view.text_size == CAPTION_TEXT_SIZES[1] == 4.0
    for _ in range(40):
        window.step_text(-1)
    assert window.view.text_size == CAPTION_TEXT_SIZES[0] == 0.6


def _wheel(
    widget: QWidget,
    delta: int,
    modifier: Qt.KeyboardModifier,
    pos: QPointF | None = None,
) -> None:
    point = pos if pos is not None else QPointF(5, 5)
    event = QWheelEvent(
        point, widget.mapToGlobal(point), QPoint(), QPoint(0, delta),
        Qt.MouseButton.NoButton, modifier, Qt.ScrollPhase.NoScrollPhase, False,
    )  # fmt: skip
    QApplication.sendEvent(widget, event)
    assert event.isAccepted()


@pytest.mark.parametrize(
    ("mac", "modifier"),
    [
        (False, Qt.KeyboardModifier.ControlModifier),
        (True, Qt.KeyboardModifier.ControlModifier),
        (True, Qt.KeyboardModifier.MetaModifier),
    ],
)
def test_modified_wheel_scales_both_rows_without_scrolling(
    window: CaptionWindow,
    monkeypatch: pytest.MonkeyPatch,
    mac: bool,
    modifier: Qt.KeyboardModifier,
) -> None:
    monkeypatch.setattr(caption_window_module, "on_a_mac", lambda: mac)
    window.set_translation_size(0.8)
    before = place(window)
    changed: list[tuple[float, float]] = []
    window.changed.connect(
        lambda: changed.append(
            (window.choices.text_size, window.choices.translation_size)
        )
    )
    _wheel(window, 120, modifier)
    _wheel(window, -120, modifier)
    assert changed == [(1.1, 0.88), (1.0, 0.8)]
    assert window.view.scroll.following
    assert place(window) == before
    _wheel(window, 120, Qt.KeyboardModifier.NoModifier)
    assert not window.view.scroll.following
    assert len(changed) == 2


@pytest.mark.parametrize(
    ("cap", "trans", "delta", "expected"),
    [
        (1.98, 3.96, 120, (2.0, 4.0)),
        (2.0, 4.0, 120, (2.0, 4.0)),
        (1.24, 0.62, -120, (1.2, 0.6)),
        (1.2, 0.6, -120, (1.2, 0.6)),
    ],
)
def test_modified_wheel_stops_both_rows_at_one_rows_limit(
    window: CaptionWindow,
    cap: float,
    trans: float,
    delta: int,
    expected: tuple[float, float],
) -> None:
    window.set_text_size(cap)
    window.set_translation_size(trans)
    _wheel(window, delta, Qt.KeyboardModifier.ControlModifier)
    assert (window.view.text_size, window.choices.translation_size) == expected
    assert window.view.scroll.following


def test_ctrl_wheel_over_the_scrollbar_zooms_the_caption_window(
    window: CaptionWindow,
) -> None:
    window._reveal_scroll_bar()
    assert window.scroll_bar.isVisible() and window.scroll_bar.maximum() > 0
    _wheel(window.scroll_bar, 120, Qt.KeyboardModifier.ControlModifier)
    assert window.view.text_size == window.choices.translation_size == 1.1
    assert window.view.scroll.following


def test_ctrl_wheel_zooms_the_held_caption_when_live_speech_changes_language(
    windows: CaptionWindows, qapp: QApplication
) -> None:
    windows.set_captioned([("a", APP)])
    window = windows.windows["a"]
    window.show()
    window.resize(650, 420)
    window.set_language("en")
    qapp.processEvents()
    spanish, french = Language("es"), Language("fr")
    for caption_id, language, original, translated in (
        ("held", spanish, "Un tren llega ahora.", "A train is arriving now."),
        ("new", french, "Le train est parti.", "The train has left."),
    ):
        assert window.receive(
            CaptionUpdate(
                CaptionId(caption_id),
                APP,
                CaptionKind.FINISHED,
                clauses=(Clause(original, {EN: translated}),),
                language=language,
            )
        )
        if caption_id == "held":
            pos = _on_words(window)
            QApplication.sendEvent(window, _enter())
            _move(window, pos)
    assert window._view_holding() and "1 new" in window.pill.text()
    assert window.heard_language() == french
    _wheel(window, 120, Qt.KeyboardModifier.ControlModifier, pos)
    assert window.language_sizes is not None
    assert window.language_sizes.get(spanish) == 1.1
    assert window.language_sizes.get(EN) == 1.1
    assert french not in window.language_sizes
    assert window._view_holding() and "1 new" in window.pill.text()


def test_repeated_wheel_steps_keep_the_ratio_despite_percentage_rounding(
    window: CaptionWindow,
) -> None:
    window.set_translation_size(1.03)
    for _ in range(10):
        _wheel(window, 120, Qt.KeyboardModifier.ControlModifier)
    assert (window.view.text_size, window.choices.translation_size) == (2.0, 2.06)
    window.set_translation_size(1.6)
    _wheel(window, 120, Qt.KeyboardModifier.ControlModifier)
    assert (window.view.text_size, window.choices.translation_size) == (2.1, 1.68)


def test_a_hint_on_bigger_text_when_few_lines_fit(window: CaptionWindow) -> None:
    window.resize(960, 180)
    window.set_text_size(2.0)
    window.set_translation_size(2.0)
    assert window.controls["bigger"].toolTip() == "Drag the top edge for more lines"


def test_original_only_shows_no_translation(window: CaptionWindow) -> None:
    languages = []
    window.language_changed.connect(lambda: languages.append(True))
    window.set_language("")
    kinds = {row.kind for line in window.view.lines for row in line.rows}
    assert kinds == {RowKind.ORIGINAL} and languages


def test_show_my_speech_here_adds_my_lines(window: CaptionWindow) -> None:
    mine = replace(finished_updates(1, start=900)[0], source_id=MIC)
    assert not window.view.apply(mine)
    source_size = window.tag.sizeHint()
    window.set_show_mic(True)
    assert window.view.apply(mine)
    assert window.view.lines[-1].by_you
    # Mandarin, as the line before: named only when it changes, no HH:MM at rest
    assert window.view.lines[-1].label == "You"
    assert "Mandarin" not in window.view.lines[-1].label
    assert window.view.lines[-1].label_color != ""
    assert window.mic_button.isChecked()
    assert window.tag.sizeHint() == source_size


def test_scrolled_back_says_how_many_are_new(window: CaptionWindow) -> None:
    window.canvas.scroll_by(400)
    window._refresh()
    assert not window.pill.isHidden() and window.pill.text() == "Back to live"
    for update in finished_updates(3, start=500):
        window.view.apply(update)
    window.apply_changed(new_caption=True)
    assert window.pill.text() == "Back to live · 3 new"
    window.pill.click()
    assert window.view.scroll.following and window.pill.isHidden()


def test_no_looks_wrong_on_a_hovered_finished_caption(window: CaptionWindow) -> None:
    _, _, rect = window.canvas.placed[-1]
    window._hover(QPointF(rect.center().x(), rect.center().y()))
    window.canvas.repaint()
    assert not hasattr(window, "looks_wrong")
    assert not hasattr(window.canvas, "flag_rect")
    assert not hasattr(window.canvas, "flagged")


def test_locked_no_band_no_hover_and_it_follows_live(window: CaptionWindow) -> None:
    window.canvas.scroll_by(400)
    window.set_locked(True)
    window._show_band(True)
    assert not window.band_shown and window.view.scroll.following
    assert window.windowFlags() & Qt.WindowType.WindowTransparentForInput


def test_a_full_server_retries_without_a_countdown(window: CaptionWindow) -> None:
    """The notice stays put while capacity is unavailable."""
    window.notices.retry_at = None
    window.set_connection(Notice.SERVER_BUSY, 24.0)
    window._tick()
    assert window.notice.text() == "Polyglotic is busy - trying again soon"
    now = time.monotonic()
    assert window.notices.retry_in(now + 10) is None
    assert window.notices.next_change(now) is None


def test_notices_paused_first_then_brief_ones(window: CaptionWindow) -> None:
    window.set_connection(Notice.RECONNECTING, 4.0)
    window._tick()
    assert window.notice.text() == "Reconnecting - trying again in 4 s"
    window.set_paused(True)
    window._tick()
    assert window.notice.text() == "Paused"
    window.show_notice("Polyglotic's server is restarting")
    assert window.notice.text() == "Polyglotic's server is restarting"


@pytest.mark.parametrize("answer", ["ok", "change"])
@pytest.mark.parametrize(
    "band_was_shown", [False, True], ids=["bar-hidden", "bar-shown"]
)
@pytest.mark.parametrize("is_mac", [False, True], ids=["pc", "mac"])
def test_kept_session_notice_answers_once_without_focus_or_caption_motion(
    qapp: QApplication,
    answer: str,
    band_was_shown: bool,
    monkeypatch: pytest.MonkeyPatch,
    is_mac: bool,
) -> None:
    monkeypatch.setattr("polyglotic_desktop.os_words.on_a_mac", lambda: is_mac)
    window = window_of(qapp)
    at_one_moment(window)
    try:
        window._show_band(band_was_shown)
        before = tuple(item[2] for item in window.canvas.placed)
        focus = QApplication.focusWidget()
        answers: list[bool] = []
        window.show_kept_notice(answers.append)

        assert window.kept_notice.isVisible()
        kept_text = window.kept_notice.findChild(QLabel)
        assert kept_text is not None and kept_text.text() == (
            pc_or_mac(
                "Sessions and their audio are kept on this PC until you delete them.",
                "Sessions and their audio are kept on this Mac until you delete them.",
            )
        )
        assert window.kept_change.text() == "Change"
        assert window.kept_ok.text() == "OK"
        assert not window.band.isVisible()
        assert all(
            not control.isVisibleTo(window)
            or not control.geometry().intersects(window.kept_notice.geometry())
            for control in window.band.findChildren(QWidget)
        )
        assert tuple(item[2] for item in window.canvas.placed) == before
        assert QApplication.focusWidget() is focus
        button = window.kept_ok if answer == "ok" else window.kept_change
        button.click()
        button.click()
        assert not window.kept_notice.isVisible()
        assert window.band.isVisible() is band_was_shown
        assert tuple(item[2] for item in window.canvas.placed) == before
        assert answers == [answer == "change"]
    finally:
        window.close()


@pytest.mark.parametrize("text_scale", [1.0, 2.0])
def test_kept_notice_actions_remain_inside_a_narrow_caption_window(
    qapp: QApplication, text_scale: float
) -> None:
    from polyglotic_desktop.ui_next.kit import style

    previous = style.text_scale()
    style.use_text_scale(text_scale)
    window = window_of(qapp)
    try:
        minimum = window._minimum().width
        window.resize(minimum, 320)
        window.show_kept_notice(lambda _change: None)
        for width in (minimum, minimum + 260, minimum):
            window.resize(width, 320)
            qapp.processEvents()
            assert window.rect().contains(window.kept_notice.geometry())
            for button in (window.kept_change, window.kept_ok):
                assert button.isVisible()
                assert window.kept_notice.rect().contains(button.geometry())
    finally:
        window.close()
        style.use_text_scale(previous)


def test_end_session_card_and_kept_notice_pass_contrast_in_every_theme(
    qapp: QApplication, window: CaptionWindow
) -> None:
    from dataclasses import asdict

    from tests.ui.window_themes import THEMES
    from tools.ui_lab import checks

    from polyglotic_desktop.ui_next.end_session import EndSessionCard
    from polyglotic_desktop.ui_next.kit import style

    def contrast_findings(name: str, shown: QWidget) -> list[str]:
        qapp.processEvents()
        inspected = checks.inspect(
            name, shown, lambda widget: widget.grab().toImage(), windows=[shown]
        )
        return [
            f"{finding.where}: {finding.detail}"
            for finding in inspected.findings
            if finding.check == "contrast" and not finding.waived
        ]

    previous = style.current()
    try:
        for family_name, family in sorted(THEMES.items()):
            for mode in ("light", "dark"):
                palette = getattr(family, mode)
                chosen = style.Theme(
                    asdict(palette), family.heading_family, dark=mode == "dark"
                )
                style.use(chosen)
                key = f"{family_name}-{mode}"
                failures: list[str] = []

                for kept in (True, False):
                    card_host = QWidget()
                    card_host.resize(520, 240)
                    card_host.setStyleSheet(style.stylesheet(chosen))
                    card = EndSessionCard(card_host, 12, kept=True, delete=lambda: None)
                    if not kept:
                        card.dont_keep()
                    card_host.show()
                    card.show()
                    failures += contrast_findings(
                        f"{key}.end.{'kept' if kept else 'not-kept'}", card
                    )
                    card._timer.stop()
                    card_host.close()
                    card_host.deleteLater()

                window.show_kept_notice(lambda _change: None)
                failures += contrast_findings(f"{key}.notice", window.kept_notice)
                window.kept_ok.click()
                assert failures == [], (key, failures)
                qapp.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    finally:
        style.use(previous)


class Clock:
    """The caption window's clock, moved by hand."""

    def __init__(self) -> None:
        self.now = 1000.0

    def monotonic(self) -> float:
        return self.now

    def perf_counter(self) -> float:
        return self.now


def test_caption_motion_advances_between_windows_clock_ticks(
    qapp: QApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = Clock()
    monkeypatch.setattr(caption_window_module, "time", clock)
    monkeypatch.setattr(clock, "monotonic", lambda: 1000.0)
    window = window_of(qapp)
    try:
        window.canvas.glide.push(window.clock(), 104.0)
        clock.now += 0.008  # within one 15.625-ms system clock tick on Windows
        assert window.canvas.glide.to(window.clock()) < 104.0
    finally:
        window.close()


def _settle(window: CaptionWindow, clock: Clock) -> None:
    """Its fade run to the end, a frame at a time."""
    for _ in range(40):
        clock.now += 0.1
        window._tick()


@pytest.mark.parametrize("look", [FADING, CaptionLook()], ids=["fading", "never"])
def test_a_new_window_waits_for_audio_until_its_first_captions(
    qapp: QApplication, monkeypatch: pytest.MonkeyPatch, look: CaptionLook
) -> None:
    """A newly connected app shows a caption window while it waits for audio."""
    clock = Clock()
    monkeypatch.setattr(caption_window_module, "time", clock)
    new = window_of(qapp, captions=0, look=look)
    painted = new.grab().toImage()  # the panel, and its words in the middle
    assert painted.pixelColor(new.width() // 2, 4).alpha() > 0
    clock.now += 60.0  # a minute with nothing heard: still there
    _settle(new, clock)
    assert new.alpha == 1.0 and new.isVisible()
    new.close()


def test_reset_position_shows_a_window_with_captions_again(
    qapp: QApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A repositioned window stays visible for the fade delay before fading again."""
    clock = Clock()
    monkeypatch.setattr(caption_window_module, "time", clock)
    shown = window_of(qapp, captions=2, look=FADING)
    clock.now += 9.0
    _settle(shown, clock)
    assert shown.alpha == 0.0  # quiet: faded
    shown.reset_position()
    clock.now += 1.0
    shown._tick()
    assert shown.alpha > 0.0  # coming back
    _settle(shown, clock)
    assert shown.alpha == 1.0
    clock.now += 8.0
    _settle(shown, clock)
    assert shown.alpha == 0.0  # then fades again
    shown.close()


def test_its_first_caption_ends_the_waiting(
    qapp: QApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = Clock()
    monkeypatch.setattr(caption_window_module, "time", clock)
    new = window_of(qapp, captions=0, look=FADING)
    for update in finished_updates(1):
        new.view.apply(update)
    new.apply_changed(new_caption=True)
    clock.now += 7.0
    new._tick()
    assert new.alpha == 1.0
    _settle(new, clock)  # then quiet for the fade-after time: it fades
    assert new.alpha == 0.0
    new.close()


STOPPED_SAID = pc_mac_or_linux(
    "Stopped - quit from the tray and start again",
    "Stopped - quit from the menu bar and start again",
    "Stopped - quit Polyglotic and start it again",  # no tray on GNOME
)
"""What a stopped caption window says: where the app's icon is, on each OS."""


def test_each_notice_in_087s_words(window: CaptionWindow) -> None:
    """The server's pace hint slows captions without pausing them."""
    said = {}
    for notice in (Notice.NOT_SIGNED_IN, Notice.UPDATE_NEEDED, Notice.STOPPED):
        window.set_connection(notice, None)
        window._tick()
        said[notice] = window.notice.text()
    assert said == {
        Notice.NOT_SIGNED_IN: "Not signed in - sign in on Home",
        Notice.UPDATE_NEEDED: "Update needed - captions paused; see Home",
        Notice.STOPPED: STOPPED_SAID,
    }
    window.set_minutes_used(True)
    window._tick()
    assert window.notice.text() == "Today's free minutes are used - more at midnight"
    window.set_paused(True)
    window._tick()
    assert window.notice.text() == "Paused"
    assert notice_text(Notice.BUSY, None) == (
        "Busy time - live updates slowed; captions continue"
    )


def test_stopped_says_what_to_do_as_home_does(window: CaptionWindow) -> None:
    """Stopped captions must offer a way to resume."""
    from PySide6.QtGui import QAction

    from polyglotic_desktop.ui_next.home import StateCard
    from polyglotic_desktop.ui_next.views.home import HomeState, ListeningState

    window.set_connection(Notice.STOPPED, None)
    window._tick()
    assert window.notice.text() == STOPPED_SAID
    home = StateCard(QAction("Pause captions"))
    home.show_state(HomeState(ListeningState.STOPPED, chosen=True))
    assert home.detail.text().startswith(
        pc_mac_or_linux(
            "quit from the tray and start ",
            "quit from the menu bar and start ",
            "quit Polyglotic and start ",
        )
    )
    assert notice_text(Notice.STOPPED, None) == window.notice.text()


def test_not_signed_in_and_update_needed_say_where_to_go(
    window: CaptionWindow,
) -> None:
    """Paused captions explain how to sign in or update."""
    from PySide6.QtGui import QAction

    from polyglotic_desktop.ui_next.home import StateCard
    from polyglotic_desktop.ui_next.views.home import HomeState, ListeningState

    for notice in (Notice.NOT_SIGNED_IN, Notice.UPDATE_NEEDED):
        window.set_connection(notice, None)
        window._tick()
        assert window.notice.text().endswith(" on Home") or (
            window.notice.text().endswith("; see Home")
        )
    home = StateCard(QAction("Pause captions"))
    home.show_state(HomeState(ListeningState.SIGN_IN_NEEDED, chosen=True))
    assert home.sign_in.isVisibleTo(home)  # Home has what the window points to
    home.show_state(HomeState(ListeningState.UPDATE_NEEDED, chosen=True))
    assert home.detail.text()  # and says what to do


def test_paused_it_shows_and_stops_fading(
    qapp: QApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = Clock()
    monkeypatch.setattr(caption_window_module, "time", clock)
    shown = window_of(qapp, look=FADING)
    shown.set_paused(True)
    clock.now += 60.0  # long past the fade-after time
    _settle(shown, clock)
    assert shown.alpha == 1.0 and shown.notice.text() == "Paused"
    shown.set_paused(False)
    _settle(shown, clock)
    assert shown.alpha == 0.0  # quiet for a minute: faded
    shown.close()


def _faded(
    qapp: QApplication, clock: Clock, *, recording_available: bool = False
) -> CaptionWindow:
    faded = window_of(qapp, look=FADING, recording_available=recording_available)
    clock.now += 60.0  # long past the fade-after time
    _settle(faded, clock)
    assert faded.alpha == 0.0
    return faded


def test_a_faded_window_comes_back_when_the_mouse_rests_on_it(
    qapp: QApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Windows passes the mouse through a faded window, so pointing where it was never
    brought it back. It looks where the mouse is instead; passing over isn't
    resting."""
    clock = Clock()
    monkeypatch.setattr(caption_window_module, "time", clock)
    faded = _faded(qapp, clock)
    point_timer = faded._layout.point_timer
    assert point_timer is not None
    assert point_timer.isActive()
    assert point_timer.interval() == POINT_POLL_MS
    inside = faded.geometry().center()
    faded.pointer = lambda: inside
    faded._layout.look_for_pointer()  # passing over: one look
    faded.pointer = lambda: QPoint(5, 5)
    faded._layout.look_for_pointer()
    _settle(faded, clock)
    assert faded.alpha == 0.0
    faded.pointer = lambda: inside
    for _ in range(POINT_REST):
        faded._layout.look_for_pointer()
    _settle(faded, clock)
    assert faded.pointed and faded.alpha == 1.0
    assert point_timer.isActive()  # to see it go
    faded.pointer = lambda: QPoint(5, 5)
    faded._layout.look_for_pointer()
    _settle(faded, clock)
    assert not faded.pointed and faded.alpha == 0.0  # quiet: faded again
    assert point_timer.isActive()
    faded.close()


def test_a_faded_locked_window_stays_click_through_and_faded(
    qapp: QApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = Clock()
    monkeypatch.setattr(caption_window_module, "time", clock)
    faded = _faded(qapp, clock)
    point_timer = faded._layout.point_timer
    assert point_timer is not None
    inside = faded.geometry().center()
    faded.pointer = lambda: inside
    faded.set_locked(True)
    assert not point_timer.isActive()
    assert faded.windowFlags() & Qt.WindowType.WindowTransparentForInput
    _settle(faded, clock)
    for _ in range(POINT_REST):
        faded._layout.look_for_pointer()  # (as if a look were due)
    _settle(faded, clock)
    assert faded.alpha == 0.0 and not faded.pointed
    faded.set_locked(False)  # unlocked: it looks again
    _settle(faded, clock)
    assert point_timer.isActive()
    faded.close()


def test_a_window_shown_with_a_caption_doesnt_look_for_the_mouse(
    qapp: QApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Shown, Windows gives it the mouse: Qt hears it come and go."""
    clock = Clock()
    monkeypatch.setattr(caption_window_module, "time", clock)
    faded = _faded(qapp, clock)
    point_timer = faded._layout.point_timer
    assert point_timer is not None
    for update in finished_updates(1, start=100):
        faded.view.apply(update)
    faded.apply_changed(new_caption=True)
    _settle(faded, clock)
    faded._layout.look_for_pointer()
    assert faded.alpha == 1.0 and not point_timer.isActive()
    faded.hide()
    assert not point_timer.isActive()
    faded.close()


def test_an_empty_window_says_it_waits_and_whose_captions_appear_there(
    qapp: QApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    said: list[str] = []

    def tr(text: str) -> str:
        said.append(text)
        return text

    monkeypatch.setattr(panel_paint, "_tr", tr)
    empty = window_of(qapp, captions=0)  # not hovered: it says so anyway
    empty.canvas.repaint()
    assert empty.canvas.shown == 0
    assert "Waiting for audio…" in said
    assert "{app}'s captions appear here" in said
    said.clear()
    empty.set_listening(True)  # speech heard, its caption not here yet
    empty.canvas.repaint()
    assert "Listening…" in said and "Waiting for audio…" not in said
    empty.close()


# -- the windows, one per app --------------------------------------------------------------


@pytest.fixture
def caption_store() -> WindowStore:
    return WindowStore({"targets": ["en"]})


@pytest.fixture
def windows(qapp: QApplication, caption_store: WindowStore) -> Iterator[CaptionWindows]:
    found = CaptionWindows(caption_store, MIC, areas)
    found.stored.joined = SEPARATE  # on their own: windows start joined
    yield found
    found.close()


def test_a_window_per_captioned_app_and_never_a_fourth(windows: CaptionWindows) -> None:
    windows.set_captioned(
        [("a", APP), ("b", SECOND_APP), ("c", THIRD_APP), ("d", FOURTH_APP)]
    )
    assert list(windows.windows) == ["a", "b", "c"]
    tops = [w.geometry().top() for w in windows.windows.values()]
    assert tops[0] > tops[1] > tops[2]  # stacked upwards, not overlapping
    windows.set_captioned([("b", SECOND_APP)])
    assert list(windows.windows) == ["b"]


def test_captions_go_to_their_apps_window(windows: CaptionWindows) -> None:
    windows.set_captioned([("a", APP), ("b", SECOND_APP)])
    windows.apply(finished_updates(1, source=SECOND_APP)[0])
    assert len(windows.windows["a"].view.lines) == 0
    assert len(windows.windows["b"].view.lines) == 1


def test_each_sources_languages_and_the_mic_only_while_a_window_shows_it(
    windows: CaptionWindows,
) -> None:
    wanted: list[bool] = []
    windows.mic_wanted.connect(wanted.append)
    windows.set_captioned([("a", APP), ("b", SECOND_APP)])
    windows.windows["b"].set_language("")
    assert windows.targets() == {APP: (EN,), SECOND_APP: ()}
    windows.windows["b"].set_show_mic(True)
    assert windows.targets()[MIC] == () and wanted[-1]
    windows.windows["a"].set_language("zh")
    windows.windows["a"].set_show_mic(True)
    assert windows.targets()[MIC] == (ZH,)
    windows.set_show_mic_everywhere(False)
    assert MIC not in windows.targets() and wanted[-1] is False


def test_choices_are_saved_by_app_and_a_new_window_copies_the_last(
    windows: CaptionWindows, caption_store: WindowStore, qapp: QApplication
) -> None:
    windows.set_captioned([("a", APP)])
    windows.windows["a"].set_language("ja")
    windows.windows["a"].set_text_size(1.4)
    windows.save_now()
    saved = caption_store.values[STORED_KEY]
    assert isinstance(saved, dict) and saved["windows"]["a"]["translate_into"] == "ja"
    assert caption_store.values["targets"] == [
        "en"
    ]  # today's settings kept as they were
    windows.set_captioned([("a", APP), ("b", SECOND_APP)])
    b = windows.windows["b"].choices
    assert (b.translate_into, b.text_size, b.show_mic) == ("ja", 1.4, False)
    again = CaptionWindows(caption_store, MIC, areas)
    again.set_captioned([("a", APP)])
    assert again.windows["a"].choices.target == Language("ja")
    again.close()


def test_wheel_zoom_saves_both_language_sizes(
    windows: CaptionWindows,
    caption_store: WindowStore,
) -> None:
    windows.set_captioned([("a", APP)])
    first = windows.windows["a"]
    first.set_spoken_language("zh")
    windows.set_language_size(first, "en", 0.8)
    _wheel(first, 120, Qt.KeyboardModifier.ControlModifier)
    windows.save_now()
    again = CaptionWindows(caption_store, MIC, areas)
    try:
        again.set_captioned([("a", APP)])
        reopened = again.windows["a"]
        assert reopened.size_languages() == (ZH, EN)
        assert reopened.language_sizes == {ZH: 1.1, EN: 0.88}
    finally:
        again.close()


def test_a_save_when_the_file_cant_be_read_keeps_todays_settings(
    windows: CaptionWindows,
    caption_store: WindowStore,
) -> None:
    """A missing or temporarily locked settings file must not clear the last known
    settings."""
    windows.set_captioned([("a", APP)])
    caption_store.values["targets"] = ["zh"]  # changed since, by today's settings
    windows.save_now()
    caption_store.values = {}  # can't be read at this moment
    windows.windows["a"].set_language("ja")
    windows.save_now()
    assert caption_store.values["targets"] == ["zh"]  # as last read
    saved = caption_store.values[STORED_KEY]
    assert isinstance(saved, dict) and saved["windows"]["a"]["translate_into"] == "ja"


def test_a_stored_language_not_offered_isnt_sent_as_a_sources_targets(
    qapp: QApplication,
) -> None:
    """The windows read their choices against the languages the interface offers -
    Kazakh falls back to the default."""
    stored = {"windows": {"a": {"translate_into": "kk"}}, "last": {}}
    windows = CaptionWindows(
        WindowStore({"targets": ["en"], STORED_KEY: stored}), MIC, areas
    )
    windows.set_captioned([("a", APP)])
    assert windows.windows["a"].choices.target == Language("en")
    assert windows.targets()[APP] == (Language("en"),)
    windows.close()


def test_a_saved_language_taken_off_is_noticed_once(qapp: QApplication) -> None:
    """A saved Mongolian or Kazakh falls back, and the windows say which were taken
    off - saved without them at once, so the next start says nothing. One never
    offered (a newer version's, edited by hand) falls back without a word."""
    stored = {
        "windows": {"a": {"translate_into": "kk"}, "b": {"translate_into": "xx"}},
        "last": {"translate_into": "mn"},
    }
    store = WindowStore({"targets": ["en"], STORED_KEY: stored})
    windows = CaptionWindows(store, MIC, areas)
    assert windows.taken_off == ("mn", "kk")
    windows.close()
    saved = store.values[STORED_KEY]
    assert isinstance(saved, dict)
    kept = [w["translate_into"] for w in [saved["last"], *saved["windows"].values()]]
    assert not {"mn", "kk"} & set(kept)
    again = CaptionWindows(store, MIC, areas)
    assert again.taken_off == ()
    again.close()
    clean = CaptionWindows(WindowStore({"targets": ["zh"]}), MIC, areas)
    assert clean.taken_off == ()
    clean.close()
    # today's settings only, from before the windows had their own: the same
    old = WindowStore({"targets": ["mn", "zh"]})
    for found in [("mn",), ()]:
        windows = CaptionWindows(old, MIC, areas)
        assert windows.taken_off == found
        windows.close()


def test_every_window_reports_a_problem_for_an_alpha_tester(
    windows: CaptionWindows,
) -> None:
    asked: list[bool] = []
    windows.report_wanted.connect(lambda: asked.append(True))
    windows.set_reporting(True)  # before the window opens: it follows
    windows.set_captioned([("a", APP)])
    windows.windows["a"].buttons["report"].click()
    assert asked == [True]
    assert windows.windows["a"].reporting
    windows.set_reporting(False)
    assert not windows.windows["a"].reporting


def test_the_close_button_asks_to_stop_captioning_its_app(
    windows: CaptionWindows,
) -> None:
    stopped: list[str] = []
    windows.stop_wanted.connect(stopped.append)
    windows.set_captioned([("a", APP)])
    windows.windows["a"].buttons["stop"].click()
    assert stopped == ["a"]


def test_the_listening_mark_shows_per_window_in_every_timing(
    windows: CaptionWindows,
) -> None:
    """The listening mark in every timing, from the moment speech is under way until
    its finished caption lands - a live update (Quick preview's line, Live updates'
    rewrites) doesn't end it."""
    windows.set_captioned([("a", APP), ("b", SECOND_APP)])
    first, second = windows.windows["a"], windows.windows["b"]
    windows.heard([SECOND_APP])
    assert second.listening and not first.listening
    windows.apply(live_update("glimpse", SECOND_APP))
    windows.heard([SECOND_APP])
    assert second.listening  # the speech goes on
    windows.heard([])  # it stopped: its finished caption is on its way
    assert second.listening
    windows.captioned(str(SECOND_APP))  # the finished caption lands
    assert not second.listening


def test_the_listening_mark_shows_for_my_speech_too(windows: CaptionWindows) -> None:
    """Mic captions appear alongside app captions."""
    windows.set_captioned([("a", APP)])
    window = windows.windows["a"]
    windows.heard([MIC])
    assert not window.listening  # not shown here: not heard here
    window.set_show_mic(True)
    windows.heard([MIC])
    assert window.listening
    windows.heard([])
    windows.captioned(str(MIC))
    assert not window.listening


def test_with_windows_animations_off_the_mark_stands_still(
    window: CaptionWindow, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Reduced motion (Windows' animation effects off): the mark is three still dashes
    along its bar - drawn the same whenever it's drawn - and needs no frame timer;
    with animations on its lit part sweeps."""
    from PySide6.QtGui import QImage

    def drawn() -> QImage:
        window.canvas.repaint()
        return window.canvas.grab().toImage()

    window.always_shown = True
    window.set_listening(True)
    window._tick()
    assert window._layout.tick_timer.isActive()  # pulsing: a frame each tick
    real_hints = caption_canvas_module.QGuiApplication.styleHints()
    accessibility = SimpleNamespace(
        motionPreference=lambda: Qt.MotionPreference.ReducedMotion,
        contrastPreference=real_hints.accessibility().contrastPreference,
    )
    fake_hints = SimpleNamespace(accessibility=lambda: accessibility)
    monkeypatch.setattr(
        caption_canvas_module,
        "QGuiApplication",
        SimpleNamespace(styleHints=lambda: fake_hints),
    )
    window._tick()
    assert not window._layout.tick_timer.isActive()  # still: nothing moves
    now = [100.0]
    monkeypatch.setattr(caption_window_module.time, "monotonic", lambda: now[0])
    still = drawn()
    now[0] += 0.5  # a third of a sweep later
    assert drawn() == still
    assert window.canvas.mark_rect is not None
    accessibility.motionPreference = lambda: Qt.MotionPreference.NoPreference
    window.set_listening(False)
    window.set_listening(True)
    window._tick()
    assert window._layout.tick_timer.isActive()
    assert drawn() != still  # sweeping: drawn differently a moment on


def test_hidden_and_locked_for_every_window(windows: CaptionWindows) -> None:
    windows.set_captioned([("a", APP), ("b", SECOND_APP)])
    windows.set_hidden(True)
    assert not any(w.isVisible() for w in windows.windows.values())
    windows.set_locked(True)
    windows.set_hidden(False)
    assert all(w.locked and w.isVisible() for w in windows.windows.values())


def test_signed_out_the_windows_say_so_then_go_until_signed_in(
    windows: CaptionWindows,
) -> None:
    """Signed out, the caption windows close - here they say why on their notice line
    first, and are kept (captions, places, transcripts) for when the learner signs
    in."""
    windows.set_captioned([("a", APP), ("b", SECOND_APP)])
    windows.apply(finished_updates(1)[0])
    windows.set_connection(Notice.NOT_SIGNED_IN, None)
    shown = list(windows.windows.values())
    for each in shown:
        each._tick()
    assert all(w.isVisible() for w in shown)
    assert shown[0].notice.text() == "Not signed in - sign in on Home"
    assert windows._state.going.interval() == 6000
    windows._state.going.timeout.emit()  # the notice's time is up
    assert windows.signed_out and not any(w.isVisible() for w in shown)
    windows.show_window("a")  # Home's Captions: not while signed out
    windows.set_hidden(False)  # nor the learner's Hide all, undone
    windows.set_captioned([("a", APP), ("b", SECOND_APP), ("c", THIRD_APP)])
    assert not any(w.isVisible() for w in windows.windows.values())
    windows.set_connection(None, None)  # signed in: back, as they were
    assert all(w.isVisible() for w in windows.windows.values())
    assert len(windows.windows["a"].view.lines) == 1
    assert windows.windows["c"]._layout.intro_until is not None  # shown where it is


def test_signed_out_and_hidden_stays_hidden_when_signed_in(
    windows: CaptionWindows,
) -> None:
    windows.set_captioned([("a", APP)])
    windows.set_hidden(True)
    windows.set_connection(Notice.NOT_SIGNED_IN, None)
    windows._state.going.timeout.emit()
    windows.set_connection(None, None)
    assert not windows.windows["a"].isVisible()


def test_free_minutes_used_on_every_window_and_new_ones(
    windows: CaptionWindows,
) -> None:
    windows.set_captioned([("a", APP)])
    windows.set_minutes_used(True)
    windows.set_captioned([("a", APP), ("b", SECOND_APP)])
    for each in windows.windows.values():
        each._tick()
        assert each.notice.text().startswith("Today's free minutes are used")


def test_a_busy_time_is_said_briefly_over_live_updates_only(
    windows: CaptionWindows,
) -> None:
    windows.set_captioned([("a", APP)])
    window = windows.windows["a"]
    windows.set_busy(True)
    assert window.notice.text() == "Busy time - live updates slowed; captions continue"
    window.notices.brief("", 0.0, 0.0)  # its few seconds over
    windows.set_busy(True)  # still busy: not said again
    window._tick()
    assert not window.notice.isVisible()


def test_live_captions_change_the_window_too(windows: CaptionWindows) -> None:
    windows.set_captioned([("a", APP)])
    windows.apply(live_update("live-1"))
    assert windows.windows["a"].view.lines[-1].live


# -- helpers --------------------------------------------------------------------------------


def _finish_live_return(window: CaptionWindow) -> None:
    motion = window.canvas._live_return
    if motion.state() == motion.State.Running:
        motion.setCurrentTime(motion.duration())


def _enter() -> QEnterEvent:
    return QEnterEvent(QPointF(50, 50), QPointF(50, 50), QPointF(50, 50))


def _mouse(window: CaptionWindow, kind: str, pos: QPointF) -> None:
    types = {
        "press": QMouseEvent.Type.MouseButtonPress,
        "move": QMouseEvent.Type.MouseMove,
        "release": QMouseEvent.Type.MouseButtonRelease,
    }
    buttons = (
        Qt.MouseButton.NoButton if kind == "release" else Qt.MouseButton.LeftButton
    )
    event = QMouseEvent(
        types[kind], pos, window.mapToGlobal(pos), Qt.MouseButton.LeftButton,
        buttons, Qt.KeyboardModifier.NoModifier,
    )  # fmt: skip
    if kind == "press":
        window.mousePressEvent(event)
    elif kind == "move":
        window.mouseMoveEvent(event)
    else:
        window.mouseReleaseEvent(event)


def _release_after(window: CaptionWindow, snapped: Preset) -> QMouseEvent:
    """A release ending a move that snapped to `snapped` (or didn't)."""
    window._drag = _Drag(Edge.NONE, QPointF(), place(window), snapped, moved=True)
    return QMouseEvent(
        QMouseEvent.Type.MouseButtonRelease, QPointF(5, 5), QPointF(5, 5),
        Qt.MouseButton.LeftButton, Qt.MouseButton.NoButton,
        Qt.KeyboardModifier.NoModifier,
    )  # fmt: skip


def test_a_renamed_app_is_renamed_on_its_window(window: CaptionWindow) -> None:
    window.set_labels({APP: SourceLabel("Mei's video", "#4dd0e1")}, "You")
    assert window.windowTitle() == "Mei's video captions"
    assert window.buttons["stop"].toolTip() == "Stop captioning Mei's video"


def test_the_band_clips_rows_at_its_lower_edge(window: CaptionWindow) -> None:
    """On hover, captions clip cleanly at the painted band edge so nothing draws under
    the band, while captions wholly above the band are excluded from placed."""
    window.set_labels({APP: SourceLabel("Discord", "#4dd0e1")}, "You")
    window._show_band(True)
    window.canvas.grab()
    band_edge = window.band_bottom() + 1.0
    assert window.canvas.clear_top == pytest.approx(band_edge)
    for _, laid, rect in window.canvas.placed:
        bottoms = [
            rect.top() + row.top + row.layout.boundingRect().bottom()
            for row in laid.rows
        ]
        assert any(bottom > band_edge + 0.01 for bottom in bottoms)
    window._show_band(False)
    window.canvas.grab()
    assert window.canvas.clear_top == pytest.approx(float(PAD))


def test_original_only_says_so_on_the_strip(window: CaptionWindow) -> None:
    """On the language chip, including when it's shown as an icon."""
    window.resize(960, 180)
    assert window.tag.accessibleName() == "Discord"
    window.set_language("")
    assert window.chip.text().startswith("Detect → Original only")
    assert window.tag.toolTip() == "Discord"
    window.resize(window._band.full_strip_least(), 180)
    assert not window.chip.isHidden()
    assert "Original only" in window.chip.toolTip()
    window.set_language("en")
    assert window.chip.toolTip() == "Languages: Detect → English"


def test_show_my_speech_here_left_the_menu(
    window: CaptionWindow,
) -> None:
    """The caption bar has the mic switch. The gear menu must not duplicate it."""
    window.hovered = True
    window._show_band(True)
    window.toggle_settings()
    popover = window.popover
    assert popover is not None
    switch = popover.findChild(QPushButton, "settings_popover.caption_window.show_mic")
    assert switch is None and "show_mic" not in popover.rows


def test_the_strips_buttons_have_names_a_screen_reader_can_say(
    window: CaptionWindow,
) -> None:
    """Lock, settings and close showed only an icon font's glyph."""
    said = {
        name: QAccessible.queryAccessibleInterface(button).text(QAccessible.Text.Name)
        for name, button in window.buttons.items()
    }
    if sys.platform == "win32":
        assert said.pop("minimise") == "Minimise"
    assert said == {
        "lock": "Lock all caption windows",
        "report": "Report a problem",
        "settings": "Settings",
        "stop": "Stop captioning Discord",
        "transcript": "Side panel",
        "saved_sentences": "Open in Polyglotic",
    }
    view_button = QAccessible.queryAccessibleInterface(window.local_view.button)
    assert view_button.text(QAccessible.Text.Name).startswith("Caption view")
    chip = QAccessible.queryAccessibleInterface(window.chip)
    assert chip.text(QAccessible.Text.Name) == "Languages: Detect → English"


def test_source_name_and_popover_notes_are_never_under_12_px(
    window: CaptionWindow,
) -> None:
    assert window.tag._font.pixelSize() >= 12
    window.hovered = True
    window._show_band(True)
    window.toggle_settings()
    popover = window.popover
    assert popover is not None
    notes = [w for w in popover.findChildren(QLabel) if w.property("note")]
    assert notes
    for note in notes:
        note.ensurePolished()
        assert note.font().pixelSize() >= 12


def test_the_top_row_stays_visible_while_it_straddles_the_clip_edge(
    window: CaptionWindow,
) -> None:
    """With more captions than fit, captions remain rendered and naturally clipped at
    PAD until their bottom scrolls completely above PAD."""
    assert not window.band_shown
    saw_straddling = False
    for height in range(180, 420, 7):  # rows land at every offset
        window.resize(window.width(), height)
        window.canvas.grab()  # painted: natural top clip edge stays at PAD
        top = window.canvas.clear_top
        assert top == pytest.approx(float(PAD))
        for _, laid, rect in window.canvas.placed:
            bottoms = [
                rect.top() + row.top + row.layout.boundingRect().bottom()
                for row in laid.rows
            ]
            assert any(bottom > top + 0.01 for bottom in bottoms), (
                height,
                bottoms,
                top,
            )
            for row in laid.rows:
                row_top = rect.top() + row.top
                row_foot = row_top + row.layout.boundingRect().bottom()
                if row_top < top - 1.0 and row_foot > top + 1.0:
                    saw_straddling = True
    assert saw_straddling


LONG_ZH = (
    "我们今天下午要做的是，如果大家休息以后都还在的话，就把整个计划一步一步地过一遍，"
    "然后对预算、时间表或者下周谁做什么有问题的人，可以在最后提出来。"
)
LONG_EN = (
    "So what we're going to do this afternoon, if everyone is still here after "
    "the break, is go through the whole plan step by step, and then anyone who "
    "has questions about the budget, the timeline or who is doing what next "
    "week can ask them at the end."
)


@pytest.mark.parametrize("translation_size", [1.0, 0.5, 2.0])
@pytest.mark.parametrize("text_size", [1.0, 1.3])
def test_a_long_caption_in_a_small_window_shows_its_last_lines(
    qapp: QApplication, text_size: float, translation_size: float
) -> None:
    """A wrapped caption taller than the window once left it blank. The top clips
    naturally. Keep a full original line in view even when the translation alone would
    fill the window."""
    window = window_of(qapp, captions=1, translation_size=translation_size)
    try:
        window.always_shown = True  # at rest at once, as the lab sees it
        window.resize(320, MIN_PANEL.height)
        window.set_text_size(text_size)
        long = CaptionUpdate(
            CaptionId("long-1"),
            APP,
            CaptionKind.FINISHED,
            (Clause(LONG_ZH, {EN: LONG_EN}),),
            ZH,
            (ZH,),
        )
        window.view.apply(long)
        window.apply_changed(new_caption=True)
        canvas = window.canvas
        canvas.grab()
        top = canvas.clear_top
        newest = [p for p in canvas.placed if p[0].key == window.view.lines[-1].key]
        assert newest, "the newest caption isn't drawn at all"
        _, laid, rect = newest[0]
        assert top == pytest.approx(PAD)
        assert rect.top() < top
        # QTextLine.height() rounds up to whole pixels. Compare the actual
        # text bounds, as Canvas does when it keeps the last original line.
        originals = [
            row.layout.lineAt(n).naturalTextRect().translated(0, rect.top() + row.top)
            for row in laid.rows
            if row.row.kind is RowKind.ORIGINAL
            for n in range(row.layout.lineCount())
        ]
        assert originals[-1].top() >= top - 0.01
        assert originals[-1].bottom() <= canvas.height() - PAD + 0.01

        window.resize(320, 1600)
        canvas.grab()
        top = canvas.clear_top
        _, laid, rect = next(
            p for p in canvas.placed if p[0].key == window.view.lines[-1].key
        )
        clip = canvas.height() - PAD
        lines = [
            (
                row.row.kind,
                row.layout.lineAt(n)
                .naturalTextRect()
                .translated(0, rect.top() + row.top),
            )
            for row in laid.rows
            for n in range(row.layout.lineCount())
        ]
        shown_kinds = {
            kind
            for kind, bounds in lines
            if bounds.top() >= top - 0.01 and bounds.bottom() <= clip + 0.01
        }
        assert shown_kinds == {RowKind.ORIGINAL, RowKind.TRANSLATION}
        assert lines[-1][1].bottom() <= clip + 0.01
    finally:
        window.close()


def test_the_lab_sees_new_captions_whole(window: CaptionWindow) -> None:
    window.always_shown = True  # the lab's photographs
    (new,) = finished_updates(1, start=40)
    window.view.apply(new)
    window.apply_changed(new_caption=True)
    assert not window.arriving


def test_a_caption_windows_own_words_are_in_the_interfaces_fonts(
    window: CaptionWindow,
) -> None:
    """What names no font took Qt's own, Segoe UI alone, so the Chinese of the labels,
    notices, Back to live, the empty window's hint, Looks wrong? and the whole
    settings popover came from whatever face Windows found - MS UI Gothic, a Japanese
    one, in an English locale. Now the interface's fonts, its Chinese face among them,
    whatever the size."""
    families = style.UI_FAMILIES
    assert window.font().families() == families
    for shown in (window.canvas, window.notice, window.pill, window.band):
        assert shown.font().families() == families, shown.objectName()
    assert window.tag._font.families() == families
    assert window.canvas.engine._label_font(1.0).families() == families
    window.toggle_settings()
    popover = window.popover
    assert popover is not None
    assert popover.font().families() == families  # a window: not its owner's
    assert popover.text_size.font().families() == families


def test_it_keeps_layouts_only_for_the_lines_it_keeps(window: CaptionWindow) -> None:
    """A long session must retain layouts for only the last 150 lines."""
    for update in finished_updates(CAPTION_WINDOW_LINES * 3, start=40):
        window.view.apply(update)
        window.apply_changed(new_caption=True)
        window.canvas.repaint()
    assert len(window.view.lines) == CAPTION_WINDOW_LINES
    assert window.canvas.engine.held <= CAPTION_WINDOW_LINES
    window.set_look(replace(window.look, font="Segoe UI"))  # a new engine
    assert window.canvas.engine.lines_kept == CAPTION_WINDOW_LINES


def test_reduced_motion_is_windows_animation_effects_off(
    qapp: QApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Qt's motion preference: on Windows, "Animation effects" (Settings >
    Accessibility > Visual effects; SPI_GETCLIENTAREAANIMATION)."""
    from types import SimpleNamespace

    assert not caption_window_module.reduced_motion()  # this PC, as tests run
    reduced = SimpleNamespace(
        motionPreference=lambda: Qt.MotionPreference.ReducedMotion
    )
    hints = SimpleNamespace(accessibility=lambda: reduced)
    fake = SimpleNamespace(styleHints=lambda: hints)
    monkeypatch.setattr(caption_canvas_module, "QGuiApplication", fake)
    assert caption_window_module.reduced_motion()


def test_the_listening_dots_follow_the_windows_motion_preference(
    window: CaptionWindow, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = 0.0
    reduced = False
    monkeypatch.setattr(
        caption_canvas_module, "time", SimpleNamespace(monotonic=lambda: now)
    )
    monkeypatch.setattr(caption_window_module, "reduced_motion", lambda: reduced)
    window.set_listening(True)
    window.canvas.grab()
    mark = window.canvas.mark_rect
    assert mark is not None
    first = window.canvas.grab(mark).toImage()
    now = 0.4
    assert window.canvas.grab(mark).toImage() != first
    reduced = True
    assert window.canvas.grab(mark).toImage() == first


def test_a_look_change_that_leaves_the_labels_keeps_every_line(
    window: CaptionWindow,
) -> None:
    """The labels were made again on each look change with a new function naming the
    language spoken, so they never compared equal and every caption's line was rebuilt
    - on each step of a drag of the panel's opacity, half the step's time. A change
    that leaves the labels as they were keeps the lines; one that changes them
    doesn't."""
    lines = window.view.lines
    window.set_look(replace(window.look, opacity=0.33))
    assert all(a is b for a, b in zip(window.view.lines, lines, strict=True))
    window.set_look(replace(window.look, show_source=not window.look.show_source))
    assert not any(a is b for a, b in zip(window.view.lines, lines, strict=True))


def test_pc_plays_header_omits_source_keeps_you_and_second_source(
    qapp: QApplication,
) -> None:
    pc_plays = "Everything the PC plays"
    shown = CaptionWindow(
        "everything",
        WHOLE_SYSTEM,
        replace(WindowChoices(), show_mic=True, show_pace=True),
        SourceLabel(pc_plays, "#f5a97f"),
        mic=MIC,
        areas=areas,
    )
    try:
        at_one_moment(shown)
        shown.always_shown = True
        shown.set_labels(
            {
                WHOLE_SYSTEM: SourceLabel(pc_plays, "#f5a97f"),
                SECOND_APP: SourceLabel("Video Player", "#a5d66f"),
            },
            "You",
        )
        shown.view.show_sources((WHOLE_SYSTEM, MIC, SECOND_APP))
        shown.resize(960, 460)
        updates = finished_updates(4, WHOLE_SYSTEM)
        shown.view.apply(updates[0])
        shown.view.apply(replace(updates[1], source_id=MIC))
        shown.view.apply(updates[2])
        shown.view.apply(replace(updates[3], source_id=SECOND_APP))
        shown.apply_changed(new_caption=True)
        shown.canvas.grab()
        qapp.processEvents()

        labels = [line.label for line in shown.view.lines]
        assert pc_plays not in labels[0] and "wpm" not in labels[0]
        assert labels[1] == "You" and "wpm" not in labels[1]
        assert pc_plays not in labels[2] and "wpm" not in labels[2]
        assert labels[3] == "Video Player" and "wpm" not in labels[3]

    finally:
        shown.close()


def test_joined_window_second_source_keeps_name_while_own_source_is_omitted(
    qapp: QApplication,
) -> None:
    pc_plays = "Everything the PC plays"
    windows = CaptionWindows(None, MIC, areas)
    try:
        windows.set_labels(
            {
                WHOLE_SYSTEM: SourceLabel(pc_plays, "#f5a97f"),
                SECOND_APP: SourceLabel("Video Player", "#a5d66f"),
            },
            "You",
        )
        windows.set_captioned([("everything", WHOLE_SYSTEM), ("video", SECOND_APP)])
        windows.join()
        first = windows.windows["everything"]
        second = windows.windows["video"]
        first.set_show_mic(True)
        first.view.show_sources((WHOLE_SYSTEM, MIC, SECOND_APP))

        updates = finished_updates(3, WHOLE_SYSTEM)
        first.view.apply(updates[0])
        first.view.apply(replace(updates[1], source_id=MIC))
        first.view.apply(replace(updates[2], source_id=SECOND_APP))
        second.view.apply(finished_updates(1, SECOND_APP)[0])
        first.apply_changed(new_caption=True)
        second.apply_changed(new_caption=True)
        qapp.processEvents()

        assert pc_plays not in first.view.lines[0].label
        assert first.view.lines[1].label == "You"
        assert first.view.lines[2].label == "Video Player"
        assert "Video Player" not in second.view.lines[0].label

    finally:
        windows.close()


def test_capture_issue_follows_visible_sources_and_clears(
    windows: CaptionWindows,
) -> None:
    windows.set_captioned([("app", APP)])
    window = windows.windows["app"]
    window.set_show_mic(True)
    windows.show_capture_status({MIC: CaptureIssue.SILENT}, True)
    assert window.capture_message == capture_status.explanation(
        CaptureIssue.SILENT, mic=True
    )
    windows.show_capture_status(
        {APP: CaptureIssue.SERVER, MIC: CaptureIssue.SILENT}, True
    )
    assert window.capture_message == capture_status.explanation(
        CaptureIssue.SERVER, mic=False
    )
    window.set_show_mic(False)
    windows.show_capture_status({MIC: CaptureIssue.SILENT}, False)
    assert window.capture_message == ""
    windows.show_capture_status({}, True)
    assert window.capture_message == capture_status.chromebook_help()
    windows.show_capture_status({APP: None}, True)
    assert window.capture_message == capture_status.listening_for_speech()


def test_a_revealed_caption_strip_shows_its_move_cursor_under_a_stationary_pointer(
    window: CaptionWindow, monkeypatch: pytest.MonkeyPatch
) -> None:
    window.setGeometry(80, 80, 900, 520)
    gap_start, gap_end = window._notice_display.band_gap()
    point = QPoint((gap_start + gap_end) // 2, BAND_HEIGHT // 2)
    global_point = window.mapToGlobal(point)
    monkeypatch.setattr(window, "pointer", lambda: global_point)

    local = QPointF(point)
    QApplication.sendEvent(window, QEnterEvent(local, local, QPointF(global_point)))
    assert window.band.isHidden()
    assert window.cursor().shape() == Qt.CursorShape.ArrowCursor

    window._band_in.timeout.emit()
    assert window.band.isVisible()
    assert window.band.childAt(window.band.mapFrom(window, point)) is None
    assert window.cursor().shape() == Qt.CursorShape.SizeAllCursor


def test_exhausted_allowance_link_raises_upgrade_and_shows_the_reset(
    qapp: QApplication,
) -> None:
    """The real windows, given the cap as `main` gives it (`show_usage_meter`); the
    used-up notice says when captions come back on this PC's clock, and its Get Plus
    asks for Upgrade."""
    store = MemorySettingsStore({"apps": ["Browser"], "targets": ["en"]})
    desktop = DesktopApp(store, None, FakeAppList())
    windows = CaptionWindows(WindowStore({"targets": ["en"]}), MIC, areas)
    windows.set_captioned([("Browser", APP)])
    window = windows.windows["Browser"]
    window.show()
    qapp.processEvents()
    wanted: list[bool] = []
    windows.upgrade_wanted.connect(lambda: wanted.append(True))
    reset = datetime.now(UTC).replace(second=0, microsecond=0) + timedelta(hours=3)

    def left(percent: int) -> Account:
        allowance = Allowance(percent, reset)
        return Account("account", "open_beta", True, "beta_free", allowance)

    warnings = UsageWarnings()
    try:
        assert show_usage_meter(left(30), warnings, windows, desktop) is None
        assert show_usage_meter(left(0), warnings, windows, desktop) == 0
        notice = window.findChild(QLabel, "caption_window.notice")
        assert notice is not None and notice.isVisible()
        assert "used up" in notice.text()
        assert clock_time(reset) in notice.text()
        assert 'href="upgrade"' in notice.text() and "Get Plus" in notice.text()
        assert not notice.testAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        notice.linkActivated.emit("upgrade")  # the click on Get Plus
        assert wanted == [True]
    finally:
        windows.close()
        desktop.deleteLater()


def spaced(text: str) -> str:
    """`text`'s words one plain space apart: a locale's narrow no-break
    space ("12:00 AM") and the notice's own before Get Plus read alike."""
    return " ".join(text.split())


def shown_words(label: QLabel) -> str:
    """What `label` says, as read - its rich text's words, not its HTML."""
    document = QTextDocument()
    document.setHtml(label.text())
    return spaced(document.toPlainText())


def link_point(label: QLabel, href: str) -> QPoint | None:
    """Where `label` draws its link to `href`, as Qt's own hit test finds it
    under a moving mouse (`linkHovered`), looked for only inside the label's
    window - a link drawn past its edge can't be clicked - from the end of
    its text, where a notice's link is; None where it isn't."""
    window = label.window()
    seen: list[str] = []

    def hovered(link: str) -> None:
        seen.append(link)

    label.linkHovered.connect(hovered)
    try:
        inside = label.rect() & QRect(
            label.mapFrom(window, QPoint(0, 0)), window.size()
        )
        for y in range(inside.bottom() - 1, inside.top(), -3):
            for x in range(inside.right() - 1, inside.left(), -3):
                QTest.mouseMove(label, QPoint(x, y))
                if seen and seen[-1] == href:
                    return QPoint(x, y)
        return None
    finally:
        label.linkHovered.disconnect(hovered)


@pytest.mark.parametrize(
    ("joined", "width"),
    [(False, 640), (False, MIN_PANEL.width), (True, 1280), (True, 2 * MIN_COLUMN)],
    ids=["separate-default", "separate-least", "joined-default", "joined-least"],
)
def test_get_plus_stays_inside_the_window_and_takes_a_real_click(
    qapp: QApplication, monkeypatch: pytest.MonkeyPatch, joined: bool, width: int
) -> None:
    """Use a fixed clock to check the reset date and keep the notice inside a narrow
    window."""
    melbourne = QTimeZone(b"Australia/Melbourne")
    reset = datetime(2026, 11, 22, 20, 30, tzinfo=UTC)  # Melbourne's 23rd, 7:30
    monkeypatch.setattr(maintenance, "pc_zone", lambda: melbourne)
    monkeypatch.setattr(  # Melbourne's 22nd, 20:00: the reset is tomorrow there
        maintenance, "wall_clock", lambda: datetime(2026, 11, 22, 9, tzinfo=UTC)
    )
    store = MemorySettingsStore({"apps": ["Browser"], "targets": ["en"]})
    desktop = DesktopApp(store, None, FakeAppList())
    windows = CaptionWindows(WindowStore({"targets": ["en"]}), MIC, areas)
    sources = (
        [("Browser", APP), ("second", SECOND_APP)] if joined else [("Browser", APP)]
    )
    windows.set_captioned(sources)
    if joined:
        windows.join()
    host = windows.joined_window if joined else windows.windows["Browser"]
    assert host is not None
    width = max(width, host.minimumWidth())  # the least it can be made
    host.resize(width, host.height())
    host.show()
    qapp.processEvents()
    assert host.width() == width
    wanted: list[bool] = []
    windows.upgrade_wanted.connect(lambda: wanted.append(True))

    def left(percent: int) -> Account:
        allowance = Allowance(percent, reset)
        return Account("account", "open_beta", True, "beta_free", allowance)

    warnings = UsageWarnings()
    try:
        show_usage_meter(left(30), warnings, windows, desktop)
        assert show_usage_meter(left(0), warnings, windows, desktop) == 0
        qapp.processEvents()
        name = "joined_window.notice" if joined else "caption_window.notice"
        notice = host.findChild(QLabel, name)
        assert notice is not None and notice.isVisible()
        seven_thirty = QLocale().toString(QTime(7, 30), QLocale.FormatType.ShortFormat)
        day = QLocale().toString(QDate(2026, 11, 23), QLocale.FormatType.LongFormat)
        assert shown_words(notice) == spaced(
            f"Today’s free captions are used up. They’re back at {seven_thirty} on {day}."
            " Get Plus"
        )
        words = shown_words(notice).removesuffix(" Get Plus")
        # and twice those words, as a longer language's may be: the joined
        # window's least width holds this English line on Linux's fonts
        for clicks, said in ((1, words), (2, f"{words} {words}")):
            if clicks == 2:
                windows.offer_upgrade(said)
                qapp.processEvents()
                assert shown_words(notice) == f"{said} Get Plus"
            assert host.rect().contains(notice.geometry()), (notice.geometry(), width)
            at = link_point(notice, "upgrade")
            assert at is not None, f"no Get Plus inside the window: {notice.geometry()}"
            QTest.mouseClick(
                notice, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, at
            )
            assert wanted == [True] * clicks
    finally:
        windows.close()
        desktop.deleteLater()


@pytest.mark.parametrize("panel", ["light", "dark"])
def test_recording_dot_is_inset_inside_the_rounded_glass(
    qapp: QApplication, panel: str
) -> None:
    from PySide6.QtCore import QRectF
    from PySide6.QtGui import QPainterPath

    from polyglotic_desktop.ui_next.caption.panel_paint import (
        LIGHT_SHADOW_WIDTH,
        PANEL_RADIUS,
    )
    from polyglotic_desktop.ui_next.views.caption_window import CaptionLook

    look = CaptionLook().with_panel(panel, panel == "dark")
    window = window_of(qapp, look=look, recording_available=True)
    try:
        window.band_shown = False
        window.record_button.setChecked(True)
        canvas = window.canvas
        image = canvas.grab().toImage()
        assert not window.band_shown and window.record_button.isChecked()
        scale = image.devicePixelRatio()
        extent = round(2 * PANEL_RADIUS * scale)
        red = [
            (x, y)
            for x in range(extent)
            for y in range(extent)
            if (pixel := image.pixelColor(x, y)).red() - pixel.green() > 80
        ]
        assert red
        xs, ys = zip(*red, strict=True)
        left, top = min(xs) / scale, min(ys) / scale
        assert left == pytest.approx(top, abs=1)
        assert min(left, top) >= PANEL_RADIUS
        bounds = QRectF(
            left, top, (max(xs) - min(xs) + 1) / scale, (max(ys) - min(ys) + 1) / scale
        )
        assert bounds.width() == pytest.approx(10, abs=1)
        assert bounds.height() == pytest.approx(10, abs=1)
        glass = QPainterPath()
        inset = LIGHT_SHADOW_WIDTH
        panel_rect = QRectF(canvas.rect()).adjusted(inset, inset, -inset, -inset)
        glass.addRoundedRect(panel_rect, PANEL_RADIUS, PANEL_RADIUS)
        assert glass.contains(bounds.adjusted(-1, -1, 1, 1))
        assert canvas.placed and bounds.bottom() + 0.5 <= canvas.clear_top
    finally:
        window.close()


@pytest.mark.parametrize("side", ("right", "left"))
def test_side_panel_toggle_keeps_band_visible_while_pointer_stays_inside(
    window: CaptionWindow, qapp: QApplication, side: str
) -> None:
    """Opening SidePanel can emit a spurious leaveEvent while the pointer is still
    over the button; the band must stay up so a second click closes it directly."""
    window.resize(900, 260)
    window.show()
    qapp.processEvents()
    window.hovered = True
    window._show_band(True)
    qapp.processEvents()
    transcript_btn = window.buttons["transcript"]
    assert transcript_btn.isVisible()
    local = transcript_btn.mapTo(window, transcript_btn.rect().center())
    if side == "left":
        # Simulate left-dock resize/shift keeping the pointer inside caption_rect.
        window.move(window.x() + 40, window.y())
        local = transcript_btn.mapTo(window, transcript_btn.rect().center())
    window.pointer = lambda: window.mapToGlobal(local)

    toggled: list[bool] = []
    window.transcript_wanted.connect(lambda: toggled.append(True))

    transcript_btn.click()
    window.set_side_panel_open(True)
    window.leaveEvent(None)
    window._band_out.timeout.emit()
    qapp.processEvents()

    assert window.band_shown
    assert window._still_over.isActive()

    # Second click closes SidePanel immediately without re-hovering.
    transcript_btn.click()
    window.set_side_panel_open(False)
    assert len(toggled) == 2
    assert window.band_shown

    # Once the pointer genuinely leaves caption_rect, leave hides the band.
    window.pointer = lambda: window.geometry().bottomRight() + QPoint(80, 80)
    window._band_left()
    assert not window.band_shown


@pytest.mark.parametrize("theme_name", ("dark", "light"))
def test_visible_panel_border_edges_and_corners_resize(
    qapp: QApplication, theme_name: str
) -> None:
    """Dragging 3-4 px inside the painted border (past the 5 px shadow margin)
    resizes both Dark and Light CaptionWindows without swallowing border clicks."""
    from polyglotic_desktop.ui_next.caption.panel_paint import LIGHT_SHADOW_WIDTH

    look = CaptionLook().with_panel(theme_name, theme_name == "dark")
    window = window_of(qapp, captions=1, look=look)
    try:
        window.resize(700, 260)
        window.show()
        qapp.processEvents()
        cap = window.caption_rect()
        s = LIGHT_SHADOW_WIDTH
        # 4 px inside every visible edge and corner hits the expected Edge.
        assert (
            window._pointer.edges(QPointF(cap.x() + s + 4, cap.center().y()))
            == Edge.LEFT
        )
        assert (
            window._pointer.edges(QPointF(cap.right() + 1 - s - 4, cap.center().y()))
            == Edge.RIGHT
        )
        assert (
            window._pointer.edges(QPointF(cap.center().x(), cap.y() + s + 4))
            == Edge.TOP
        )
        assert (
            window._pointer.edges(QPointF(cap.center().x(), cap.bottom() + 1 - s - 4))
            == Edge.BOTTOM
        )
        assert (
            window._pointer.edges(QPointF(cap.x() + s + 4, cap.y() + s + 4))
            == Edge.LEFT | Edge.TOP
        )
        assert (
            window._pointer.edges(
                QPointF(cap.right() + 1 - s - 4, cap.bottom() + 1 - s - 4)
            )
            == Edge.RIGHT | Edge.BOTTOM
        )
        # Outer shadow ring stays grabbable; interior stays Edge.NONE.
        assert (
            window._pointer.edges(QPointF(cap.x() + 1, cap.center().y())) == Edge.LEFT
        )
        assert (
            window._pointer.edges(QPointF(cap.center().x(), cap.center().y()))
            == Edge.NONE
        )
    finally:
        window.close()
