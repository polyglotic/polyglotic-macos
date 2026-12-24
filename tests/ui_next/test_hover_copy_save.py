"""Hovering a caption block, side Save/Copy buttons, Ctrl+C and the themed "Copied to
clipboard" / "Saved" toast. Real windows, offscreen; made-up captions and the sample
Chinese dictionary."""

import logging
import time
from collections.abc import Callable
from dataclasses import replace
from datetime import datetime
from pathlib import Path

import numpy as np
import pytest
from PySide6.QtCore import QEvent, QPoint, Qt
from PySide6.QtGui import QColor, QGuiApplication, QImage
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QToolButton, QWidget
from tests.budget_judge import sampled, within
from tests.sandbox.test_caption_selection_journeys import (
    SAID,
    ctrl_c,
    drag,
    last_two,
    point,
)
from tests.ui_next import test_lookup_card as cards
from tests.ui_next.made_up import finished_updates
from tests.ui_next.test_copy_from_the_transcript import (
    drag as transcript_drag,
)
from tests.ui_next.test_copy_from_the_transcript import (
    press_copy as transcript_ctrl_c,
)
from tests.ui_next.test_lookup_card import Keys, card, find, mouse, window
from tests.ui_next.test_transcript_lookup import both, listed
from tests.ui_next.test_transcript_lookup import find as transcript_find

from polyglotic_desktop.core.listening.captions import CaptionUpdate
from polyglotic_desktop.core.listening.timing import VAD_SAMPLE_RATE, CaptionId
from polyglotic_desktop.core.shared.tunables import declarations
from polyglotic_desktop.perf import budgets
from polyglotic_desktop.platform.clip_recorder import ClipRecorder
from polyglotic_desktop.platform.clip_store import ClipStore
from polyglotic_desktop.ports.clips import CaptionRefs
from polyglotic_desktop.ui_next.caption_window import STILL_OVER_MS
from polyglotic_desktop.ui_next.caption_windows import CaptionWindows
from polyglotic_desktop.ui_next.kit.glyphs import Glyph
from polyglotic_desktop.ui_next.kit.toast import (
    Toast,
    current_toast,
    hide_toast,
    toast_text,
)
from polyglotic_desktop.ui_next.transcripts import Transcripts
from polyglotic_desktop.ui_next.views.card_window_defaults import (
    CAPTION_HOVER_ALPHA,
    TOAST_DURATION_SEC,
    TOAST_FADE_SEC,
)
from polyglotic_desktop.ui_next.views.sentences import saved_key

windows = cards.windows
keys = cards.keys
problem = cards.problem
__all__ = ["both", "keys", "problem", "windows"]

UNTOUCHED = "what was on the clipboard before"


@pytest.fixture(autouse=True)
def clean_clipboard_and_toast() -> None:
    QGuiApplication.clipboard().setText(UNTOUCHED)
    hide_toast()


def _grab(widget: QWidget) -> QImage:
    return widget.grab().toImage()


def _mean_luma(image: QImage, x: int, y: int) -> float:
    pixel = QColor(image.pixel(x, y))
    return 0.2126 * pixel.red() + 0.7152 * pixel.green() + 0.0722 * pixel.blue()


def _confirm_strip(host: object, *, only_line: int | None = None) -> None:
    strip = getattr(host, "save_strip", None)
    if (strip is None or not strip.isVisible()) and hasattr(host, "findChildren"):
        from polyglotic_desktop.ui_next.side_panel import SidePanel

        for panel in host.findChildren(SidePanel):
            if panel.save_strip is not None and panel.save_strip.isVisible():
                strip = panel.save_strip
                break
    if strip is not None and strip.isVisible():
        if only_line is not None:
            for item in strip.state.lines:
                if item.line_key == only_line and item.words:
                    strip.state.set_start(item.words[0].index)
                    strip.state.set_end(item.words[-1].index)
                    break
        strip.save_button.click()


# -- hover tint & side Save / Copy buttons ---------------------------------------------


def test_hover_tints_only_that_caption_and_shows_save_and_copy_without_layout_shift(
    windows: CaptionWindows, qapp: QApplication
) -> None:
    shown = window(windows)
    shown.canvas.repaint()
    qapp.processEvents()
    before_width = shown.canvas._width()
    before_placed = [(ln.key, rect) for ln, _, rect in shown.canvas.placed]
    assert len(before_placed) >= 2
    first_line, _, first_rect = shown.canvas.placed[-2]
    second_line, _, second_rect = shown.canvas.placed[-1]
    assert first_line.key != second_line.key

    # Sample an empty margin spot inside each caption block (no glyphs there).
    sample_first = (round(first_rect.right()) - 4, round(first_rect.bottom()) - 3)
    sample_second = (round(second_rect.right()) - 4, round(second_rect.bottom()) - 3)
    baseline = _grab(shown.canvas)
    first_before = _mean_luma(baseline, *sample_first)
    second_before = _mean_luma(baseline, *sample_second)

    mouse(shown, "move", first_rect.center(), held=False)
    shown.canvas.repaint()
    qapp.processEvents()

    assert shown.hovered_line == first_line.key
    assert shown.line_actions.isVisible()
    assert shown.line_save_button.isVisible()
    assert shown.line_copy_button.isVisible()
    assert shown.line_save_button.toolTip() == "Save caption (S)"
    assert shown.line_copy_button.toolTip() == "Copy (C)"
    assert shown.line_save_button.accessibleName() == "Save caption"
    assert shown.line_copy_button.accessibleName() == "Copy"
    # Zero layout shift: canvas width and placed caption geometry stay identical.
    assert shown.canvas._width() == before_width
    assert [(ln.key, rect) for ln, _, rect in shown.canvas.placed] == before_placed

    # Only the hovered caption block is tinted; the other stays untouched.
    tinted = _grab(shown.canvas)
    assert _mean_luma(tinted, *sample_first) > first_before + 3.0
    assert abs(_mean_luma(tinted, *sample_second) - second_before) < 1.0

    # Leaving clears both tint and side buttons.
    shown.leaveEvent(None)
    shown.canvas.repaint()
    qapp.processEvents()
    assert shown.hovered_line is None
    assert not shown.line_actions.isVisible()
    after_leave = _grab(shown.canvas)
    assert abs(_mean_luma(after_leave, *sample_first) - first_before) < 1.0


def test_caption_tint_and_resize_cursor_follow_the_pointer_after_a_lost_move(
    windows: CaptionWindows, qapp: QApplication
) -> None:
    shown = window(windows)
    shown.setGeometry(30, 30, 680, 560)
    qapp.processEvents()
    shown.canvas.repaint()
    first, _, first_rect = shown.canvas.placed[-2]
    second, _, second_rect = shown.canvas.placed[-1]
    first_at = QPoint(shown.width() - 45, round(first_rect.center().y()))
    second_at = QPoint(shown.width() - 45, round(second_rect.center().y()))
    blank = QPoint(shown.width() // 2, 24)
    edge = QPoint(1, shown.height() // 2)
    sample_first = (round(first_rect.right()) - 4, round(first_rect.bottom()) - 3)
    sample_second = (round(second_rect.right()) - 4, round(second_rect.bottom()) - 3)
    baseline = _grab(shown.canvas)

    pointer = shown.mapToGlobal(first_at)
    shown.pointer = lambda: pointer
    QTest.mouseClick(shown, Qt.MouseButton.LeftButton, pos=first_at)
    assert shown.hovered_line == first.key
    assert _mean_luma(_grab(shown.canvas), *sample_first) > (
        _mean_luma(baseline, *sample_first) + 3.0
    )

    # The screen pointer moves without a Qt move reaching this window.
    pointer = shown.mapToGlobal(second_at)
    QTest.qWait(2 * STILL_OVER_MS)
    assert shown.hovered_line == second.key
    qapp.processEvents()
    tinted = _grab(shown.canvas)
    assert (
        abs(_mean_luma(tinted, *sample_first) - _mean_luma(baseline, *sample_first))
        < 1.0
    )
    assert (
        _mean_luma(tinted, *sample_second) > _mean_luma(baseline, *sample_second) + 3.0
    )

    pointer = shown.mapToGlobal(edge)
    QTest.qWait(2 * STILL_OVER_MS)
    assert shown.cursor().shape() == Qt.CursorShape.SizeHorCursor
    assert shown.hovered_line is None
    assert not shown.line_actions.isVisible()

    pointer = shown.mapToGlobal(blank)
    QTest.qWait(2 * STILL_OVER_MS)
    assert shown.cursor().shape() != Qt.CursorShape.SizeHorCursor
    assert shown.hovered_line is None
    assert (
        abs(
            _mean_luma(_grab(shown.canvas), *sample_second)
            - _mean_luma(baseline, *sample_second)
        )
        < 1.0
    )


def test_hover_tint_honours_panel_opacity(
    windows: CaptionWindows, qapp: QApplication
) -> None:
    shown = window(windows)
    shown.canvas.repaint()
    _, _, rect = shown.canvas.placed[-1]
    sample = (round(rect.right()) - 4, round(rect.bottom()) - 3)

    # Zero panel opacity -> no painted tint box.
    windows.set_look(replace(windows.look, opacity=0.0))
    shown.canvas.repaint()
    before = _grab(shown.canvas)
    mouse(shown, "move", rect.center(), held=False)
    shown.canvas.repaint()
    after = _grab(shown.canvas)
    assert abs(_mean_luma(after, *sample) - _mean_luma(before, *sample)) < 0.5


def test_word_hover_lookup_still_opens_inside_hovered_caption(
    windows: CaptionWindows, qapp: QApplication
) -> None:
    shown, shared = window(windows), card(windows)
    word, at = find(shown, "电脑")
    mouse(shown, "move", at, held=False)
    qapp.processEvents()
    assert shown.hovered_line == word.key
    assert shown.line_actions.isVisible()
    assert shown.canvas.hovered == word
    assert shared._pending is not None and shared._pending.word == "电脑"
    shared._show_pending()
    assert shared.isVisible() and shared.model.word == "电脑"


# -- side Copy and Save buttons --------------------------------------------------------


def test_copy_button_copies_caption_shows_toast_and_logs_nothing(
    windows: CaptionWindows, qapp: QApplication, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    shown = window(windows)
    shown.canvas.repaint()
    target_line, _, rect = shown.canvas.placed[-2]
    mouse(shown, "move", rect.center(), held=False)
    qapp.processEvents()
    assert shown.line_copy_button.isVisible()

    shown.line_copy_button.click()
    qapp.processEvents()

    caption = shown.view.caption(target_line.key)
    assert caption is not None
    # The spoken caption, without translation, time or speaker metadata.
    assert QGuiApplication.clipboard().text() == "我的电脑又卡了，我得重新启动。"
    assert "[" not in QGuiApplication.clipboard().text()
    assert len(QGuiApplication.clipboard().text().splitlines()) == 1
    assert toast_text() == "Copied to clipboard"
    assert caption.original not in caplog.text


def test_line_copy_omits_heading_and_the_second_menu_item_keeps_it(
    windows: CaptionWindows,
) -> None:
    shown = window(windows)
    line = shown._finished_lines()[-1]
    menu = shown.line_menu(line)
    assert [action.text() for action in menu.actions()] == [
        "Copy",
        "Copy with translation",
        "Copy with time and language",
    ]
    menu.actions()[0].trigger()
    plain = QGuiApplication.clipboard().text()
    assert plain == "这个游戏的画面很漂亮，但是操作有点难。"

    menu.actions()[1].trigger()
    translated = QGuiApplication.clipboard().text()
    assert translated == (
        "这个游戏的画面很漂亮，但是操作有点难。\n"
        "This game looks beautiful, but the controls are a bit hard."
    )

    menu.actions()[2].trigger()
    headed = QGuiApplication.clipboard().text()
    caption = shown.view.caption(line.key)
    assert caption is not None
    at = caption.started_at.astimezone(datetime.now().astimezone().tzinfo)
    assert headed == (
        f"[{at:%H:%M:%S}] 这个游戏的画面很漂亮，但是操作有点难。\n"
        "    English: This game looks beautiful, but the controls are a bit hard.\n"
    )


def test_hover_save_stores_the_whole_caption_in_saved(
    windows: CaptionWindows, qapp: QApplication
) -> None:
    shown = window(windows)
    shown.canvas.repaint()
    target_line, _, rect = shown.canvas.placed[-2]
    vocabulary = cards.tools(windows).vocabulary
    assert vocabulary.sentences == []

    mouse(shown, "move", rect.center(), held=False)
    qapp.processEvents()
    assert shown.line_save_button.isVisible() and shown.line_save_button.isEnabled()

    shown.line_save_button.click()
    _confirm_strip(shown, only_line=target_line.key)
    qapp.processEvents()

    (saved,) = vocabulary.sentences
    caption = shown.view.caption(target_line.key)
    assert caption is not None
    assert saved.original == caption.original
    assert saved.translation
    assert toast_text() == "Saved — Open in Polyglotic"
    assert shown._line_save_glyph() is Glyph.SAVE_FILLED

    # the toast opens this very sentence, in its language
    opened: list[tuple[str, str]] = []
    shown.saved_sentence_wanted.connect(lambda *at: opened.append(at))
    toast = current_toast()
    assert toast is not None
    QTest.mouseClick(toast, Qt.MouseButton.LeftButton)
    qapp.processEvents()
    assert opened == [(cards.tools(windows).language, saved.id)]

    shown.line_save_button.click()
    _confirm_strip(shown)
    qapp.processEvents()

    assert vocabulary.sentences == []
    assert shown._line_save_glyph() is Glyph.SAVE


def heard_twice(apply: Callable[[CaptionUpdate], object], start: int) -> None:
    """The same caption heard twice, each time its own: two lines with the
    same words."""
    (again,) = finished_updates(1, start=start)
    for n in (1, 2):
        apply(replace(again, caption_id=CaptionId(f"app-again-{n}")))


def test_the_same_words_heard_twice_are_two_bookmarks(
    windows: CaptionWindows, qapp: QApplication
) -> None:
    """A saved sentence is the line heard, not its words: saving the second of two
    equal lines saves it too - it doesn't unsave the first - and each unsaves
    alone."""
    shown = window(windows)
    heard_twice(windows.apply, 40)
    qapp.processEvents()
    first, second = shown._finished_lines()[-2:]
    said = [shown.view.caption(line.key) for line in (first, second)]
    assert said[0] is not None and said[1] is not None
    assert said[0].original == said[1].original  # the same words
    vocabulary = cards.tools(windows).vocabulary

    assert shown.save_line(first.key) and shown.save_line(second.key)
    assert len(vocabulary.sentences) == 2
    assert shown._saved_line(first.key) and shown._saved_line(second.key)

    assert shown.save_line(second.key)  # the second unsaved
    assert [s.id for s in vocabulary.sentences] == [
        shown._saved_occurrences[saved_key(first)][1]
    ]
    assert shown._saved_line(first.key) and not shown._saved_line(second.key)
    hide_toast()


def test_a_caption_unsaved_on_the_words_page_empties_its_bookmark(
    windows: CaptionWindows, qapp: QApplication
) -> None:
    """Saved from the caption window, then removed on the Words page: what
    a hover asks follows the vocabulary's change event at once - not the
    next look - and the hovered bookmark is drawn empty."""
    shown = window(windows)
    shown.canvas.repaint()
    line, _, rect = shown.canvas.placed[-2]
    mouse(shown, "move", rect.center(), held=False)
    qapp.processEvents()
    shown.line_save_button.click()
    _confirm_strip(shown)
    vocabulary = cards.tools(windows).vocabulary
    (saved,) = vocabulary.sentences
    assert saved_key(line) in shown._saved_occurrences

    vocabulary.unsave_sentence(saved.id)  # the Words page's Remove

    assert saved_key(line) not in shown._saved_occurrences
    assert shown._line_save_glyph() is Glyph.SAVE
    hide_toast()


SAVED_BEFORE = 1000
"""Seed a large collection before measuring the cost of saving another sentence."""


@pytest.mark.timing
def test_a_save_click_is_within_a_clicks_budget_beside_many_saved_sentences(
    windows: CaptionWindows, qapp: QApplication
) -> None:
    """A click on the bookmark - saved, then unsaved - answers within a click (30 ms,
    `budgets.CLICK`) however many sentences are saved: it asks its lines' map, never
    every saved sentence."""
    shown = window(windows)
    vocabulary = cards.tools(windows).vocabulary
    for n in range(SAVED_BEFORE):
        vocabulary.save_sentence((), f"said {n}", f"meant {n}")
    shown.canvas.repaint()
    _, _, rect = shown.canvas.placed[-2]
    mouse(shown, "move", rect.center(), held=False)
    qapp.processEvents()

    def click() -> None:
        shown.line_save_button.click()
        _confirm_strip(shown)
        shown.line_actions.repaint()

    within(budgets.CLICK, lambda: sampled(qapp, [click] * 6))
    assert len(vocabulary.sentences) == SAVED_BEFORE  # an even count: unsaved
    hide_toast()


def test_caption_bookmark_uses_its_button_slot_and_updates_transcript_saved(
    both: tuple[CaptionWindows, Transcripts], qapp: QApplication
) -> None:
    windows, transcripts = both
    caption = windows.windows["app"]
    transcript = transcripts.side_panels.shown[caption]
    transcript.select_tab("transcript")
    caption.canvas.repaint()
    line, _, tile = caption.canvas.placed[-2]
    point = (round(tile.right()) - 4, round(tile.bottom()) - 3)
    before = _mean_luma(_grab(caption.canvas), *point)
    mouse(caption, "move", tile.center(), held=False)
    qapp.processEvents()
    assert caption.hovered_line == line.key
    trailing = caption.line_save_button
    slot = caption.canvas.mapFromGlobal(trailing.mapToGlobal(trailing.rect().center()))
    assert slot.x() > tile.right()
    caption.line_save_button.click()
    _confirm_strip(caption, only_line=line.key)

    assert transcript.tabs["saved"].text() == "Saved (1)"
    transcript.select_tab("saved")
    (saved,) = transcript.canvas.lines
    assert saved.caption_id == line.caption_id
    assert transcript.canvas._actions.save_glyph(saved) is Glyph.SAVE_FILLED

    mouse(caption, "move", caption.canvas.placed[-1][2].center(), held=False)
    caption.canvas.repaint()
    qapp.processEvents()
    rested = _grab(caption.canvas)
    assert _mean_luma(rested, *point) != before
    assert (
        max(
            _mean_luma(rested, slot.x() + dx, slot.y() + dy)
            for dx in range(-3, 4)
            for dy in range(-3, 4)
        )
        > _mean_luma(rested, *point) + 30
    )

    assert transcript.canvas.save_line(saved)
    assert transcript.tabs["saved"].text() == "Saved"
    assert transcript.canvas.lines == ()
    assert not caption._saved_line(line.key)


def test_transcript_bookmark_fills_and_unsaves_on_second_click(
    both: tuple[CaptionWindows, Transcripts], qapp: QApplication
) -> None:
    windows, transcripts = both
    shown = listed(transcripts)
    shown.repaint()
    qapp.processEvents()
    line = shown.transcript.lines[-2]
    rect = next(rect for found, rect in shown.placed if found == line)
    point = QPoint(20, round(rect.center().y()))
    slot = shown._save_rect(line.key).toAlignedRect()
    before = _grab(shown).copy(slot)
    vocabulary = cards.tools(windows).vocabulary
    assert vocabulary.sentences == []

    QTest.mouseMove(shown, point)
    pill = shown.findChild(QWidget, "transcript_window.line_actions")
    assert pill is not None and pill.isVisible()
    listen, copy, edit, save = pill.findChildren(QToolButton)
    assert [
        button.objectName().rsplit(".", 1)[-1] for button in (listen, copy, edit, save)
    ] == ["listen", "copy", "edit", "save"]
    QTest.mouseClick(copy, Qt.MouseButton.LeftButton)
    assert QGuiApplication.clipboard().text() == (
        "我的电脑又卡了，我得重新启动。\nMy computer froze again, I have to restart it."
    )
    QTest.mouseClick(save, Qt.MouseButton.LeftButton)
    _confirm_strip(shown.window())
    assert saved_key(line) in shown._saved_occurrences
    assert len(vocabulary.sentences) == 1
    menu_texts = [a.text() for a in shown.line_menu(line).actions()]
    assert "Unsave caption" in menu_texts
    assert menu_texts.index("Unsave caption") > menu_texts.index("Copy")

    QApplication.sendEvent(shown, QEvent(QEvent.Type.Leave))
    assert pill.isHidden()
    assert _grab(shown).copy(slot) != before
    QTest.mouseMove(shown, point + QPoint(1, 0))
    QTest.mouseClick(save, Qt.MouseButton.LeftButton)
    assert saved_key(line) not in shown._saved_occurrences
    assert vocabulary.sentences == []


def test_transcript_undo_restores_the_edit_category_and_recorded_clip(
    both: tuple[CaptionWindows, Transcripts], qapp: QApplication
) -> None:
    class Clips:
        def __init__(self) -> None:
            self.recorded: set[str] = set()
            self.removed: list[str] = []
            self.restored: list[str] = []
            self.deleted: list[str] = []
            self.deleted_at: float | None = None

        def save_sentence(self, key: str, captions: object) -> None:
            self.recorded.add(key)

        def mark_sentence_removed(self, key: str) -> None:
            self.removed.append(key)

        def restore_sentence_clip(self, key: str) -> None:
            assert key in self.recorded
            self.restored.append(key)

        def delete_sentence(self, key: str) -> None:
            self.deleted_at = time.monotonic()
            self.recorded.discard(key)
            self.deleted.append(key)

    windows, transcripts = both
    vocabulary = cards.tools(windows).vocabulary
    clips = Clips()
    vocabulary.sentence_clips = clips
    shown = listed(transcripts)
    shown.repaint()
    _, rect = shown.placed[-2]
    QTest.mouseMove(shown, QPoint(24, round(rect.center().y())))
    save = shown.findChild(QToolButton, "transcript_window.line_actions.save")
    assert save is not None and save.isVisible()
    QTest.mouseClick(save, Qt.MouseButton.LeftButton)
    _confirm_strip(shown.window())
    (sentence,) = vocabulary.sentences
    assert clips.recorded == {sentence.id}
    edited = vocabulary.edit_sentence(
        sentence.id, "Edited original", "Edited translation"
    )

    QTest.mouseMove(shown, QPoint(25, round(rect.center().y())))
    QTest.mouseClick(save, Qt.MouseButton.LeftButton)
    assert vocabulary.sentences == []
    toast = shown.window().findChild(Toast, "transcript_window.undo")
    assert toast is not None and "Undo" in toast.text()
    assert 5500 <= toast._hold.interval() <= 6000
    assert clips.removed == [sentence.id]
    assert clips.recorded == {sentence.id}
    assert clips.deleted == []
    QTest.mouseClick(toast, Qt.MouseButton.LeftButton)
    (restored,) = vocabulary.sentences
    assert restored.id == sentence.id
    assert (restored.original, restored.translation) == (
        "Edited original",
        "Edited translation",
    )
    assert restored == edited
    assert clips.restored == [sentence.id]
    assert clips.deleted == []

    started = time.monotonic()
    QTest.mouseClick(save, Qt.MouseButton.LeftButton)
    assert vocabulary.sentences == []
    assert toast.isVisible()
    assert clips.removed == [sentence.id, sentence.id]
    assert clips.recorded == {sentence.id}
    assert clips.deleted == []
    QTest.qWait(6200)
    assert vocabulary.sentences == []
    assert clips.deleted == [sentence.id]
    assert clips.recorded == set()
    assert not toast.isVisible()
    assert clips.deleted_at is not None and clips.deleted_at - started >= 6.0


def test_live_transcript_save_asks_for_the_lines_clip(
    both: tuple[CaptionWindows, Transcripts], qapp: QApplication
) -> None:
    """The live Transcript's Save asks Clipping for its line's clip, as the caption
    window's does; Clipping keeps it when it holds the audio."""

    class Clips:
        def __init__(self) -> None:
            self.asked: list[tuple[str, tuple[tuple[str, str], ...]]] = []

        def save_sentence(self, key: str, captions: CaptionRefs) -> None:
            self.asked.append((key, tuple(captions)))

        def mark_sentence_removed(self, key: str) -> None:
            del key

        def restore_sentence_clip(self, key: str) -> None:
            del key

        def delete_sentence(self, key: str) -> None:
            del key

    windows, transcripts = both
    vocabulary = cards.tools(windows).vocabulary
    clips = Clips()
    vocabulary.sentence_clips = clips
    shown = listed(transcripts)
    shown.repaint()
    line, rect = shown.placed[-2]
    QTest.mouseMove(shown, QPoint(24, round(rect.center().y())))
    save = shown.findChild(QToolButton, "transcript_window.line_actions.save")
    assert save is not None and save.isVisible()
    QTest.mouseClick(save, Qt.MouseButton.LeftButton)
    _confirm_strip(shown.window(), only_line=line.key)
    (sentence,) = vocabulary.sentences
    assert clips.asked == [(sentence.id, ((line.source, line.caption_id),))]


def test_clipping_on_keeps_clips_from_both_caption_and_live_transcript_saves(
    both: tuple[CaptionWindows, Transcripts], qapp: QApplication, clip_store: ClipStore
) -> None:
    """Production Save path: with Clipping on and Record off, both CaptionWindow Save
    and live Transcript Save keep their sentence's clip."""
    windows, transcripts = both
    vocabulary = cards.tools(windows).vocabulary
    cap_win = window(windows)
    cap_win.canvas.repaint()
    shown = listed(transcripts)
    shown.repaint()

    samples = (
        0.25
        * np.sin(2 * np.pi * 440 * np.arange(VAD_SAMPLE_RATE * 6) / VAD_SAMPLE_RATE)
    ).astype(np.float32)
    recorder = ClipRecorder(
        clip_store, clock=lambda: 0.0, label_of=lambda _: "Public fixture"
    )
    vocabulary.sentence_clips = recorder
    try:
        cap_line, _, cap_rect = cap_win.canvas.placed[-1]
        tr_line, tr_rect = shown.placed[-2]
        source = str(cap_line.source)

        recorder.set_clipping(True)
        recorder.frame(source, 0.0, samples)
        recorder.mark(source, str(cap_line.caption_id), 1.0, 2.0)
        recorder.mark(source, str(tr_line.caption_id), 2.5, 3.5)
        recorder.drain()

        mouse(cap_win, "move", cap_rect.center(), held=False)
        qapp.processEvents()
        assert cap_win.line_save_button.isVisible()
        cap_win.line_save_button.click()
        _confirm_strip(cap_win)
        qapp.processEvents()
        recorder.drain()
        assert len(vocabulary.sentences) == 1
        cap_saved_id = vocabulary.sentences[-1].id
        assert recorder.mode(source) is None
        assert recorder.has(cap_saved_id)
        assert clip_store.has(cap_saved_id)
        assert list(recorder.playback(cap_saved_id))

        QTest.mouseMove(shown, QPoint(24, round(tr_rect.center().y())))
        save = shown.findChild(QToolButton, "transcript_window.line_actions.save")
        assert save is not None and save.isVisible()
        QTest.mouseClick(save, Qt.MouseButton.LeftButton)
        _confirm_strip(shown.window(), only_line=tr_line.key)
        qapp.processEvents()
        recorder.drain()
        assert len(vocabulary.sentences) == 2
        tr_saved_id = next(s.id for s in vocabulary.sentences if s.id != cap_saved_id)
        assert recorder.has(tr_saved_id)
        assert clip_store.has(tr_saved_id)
        assert list(recorder.playback(tr_saved_id))
        assert {clip.key for clip in clip_store.recordings()} == {
            cap_saved_id,
            tr_saved_id,
        }
    finally:
        hide_toast()
        recorder.close()


def test_clipping_off_keeps_no_clip_from_either_caption_or_live_transcript_save(
    both: tuple[CaptionWindows, Transcripts], qapp: QApplication, tmp_path: Path
) -> None:
    """Production Save path: with Clipping off, neither CaptionWindow Save nor live
    Transcript Save keeps an audio clip."""
    windows, transcripts = both
    vocabulary = cards.tools(windows).vocabulary
    cap_win = window(windows)
    cap_win.canvas.repaint()
    shown = listed(transcripts)
    shown.repaint()

    samples = (
        0.25
        * np.sin(2 * np.pi * 440 * np.arange(VAD_SAMPLE_RATE * 6) / VAD_SAMPLE_RATE)
    ).astype(np.float32)
    store = ClipStore(tmp_path / "clips-off.sqlite")
    recorder = ClipRecorder(
        store, clock=lambda: 0.0, label_of=lambda _: "Public fixture"
    )
    vocabulary.sentence_clips = recorder
    try:
        cap_line, _, cap_rect = cap_win.canvas.placed[-1]
        tr_line, tr_rect = shown.placed[-2]
        source = str(cap_line.source)

        recorder.set_clipping(False)
        recorder.frame(source, 0.0, samples)
        recorder.mark(source, str(cap_line.caption_id), 1.0, 2.0)
        recorder.mark(source, str(tr_line.caption_id), 2.5, 3.5)
        recorder.drain()

        mouse(cap_win, "move", cap_rect.center(), held=False)
        qapp.processEvents()
        assert cap_win.line_save_button.isVisible()
        cap_win.line_save_button.click()
        _confirm_strip(cap_win)
        qapp.processEvents()

        QTest.mouseMove(shown, QPoint(24, round(tr_rect.center().y())))
        save = shown.findChild(QToolButton, "transcript_window.line_actions.save")
        assert save is not None and save.isVisible()
        QTest.mouseClick(save, Qt.MouseButton.LeftButton)
        _confirm_strip(shown.window())
        qapp.processEvents()
        recorder.drain()

        assert len(vocabulary.sentences) == 2
        assert store.recordings() == []
        assert all(
            not recorder.has(s.id) and not store.has(s.id) for s in vocabulary.sentences
        )
    finally:
        hide_toast()
        recorder.close()


def test_a_transcript_bookmark_empties_once_its_sentence_is_unsaved_elsewhere(
    both: tuple[CaptionWindows, Transcripts],
) -> None:
    """Saved in the transcript, then removed on the Words page (or from its caption
    window): its bookmark is empty again and a click saves it anew. It stayed filled,
    and a click did nothing."""
    windows, transcripts = both
    tools = cards.tools(windows)
    tools.changed.connect(transcripts.learning_changed)  # as `main` wires it
    shown = listed(transcripts)
    line = shown.transcript.lines[-2]
    vocabulary = tools.vocabulary
    assert shown.save_line(line)
    assert shown._actions.save_glyph(line) is Glyph.SAVE_FILLED
    (saved,) = vocabulary.sentences

    vocabulary.unsave_sentence(saved.id)  # the Words page's Remove

    assert shown._actions.save_glyph(line) is Glyph.SAVE
    menu_texts = [a.text() for a in shown.line_menu(line).actions()]
    assert "Save caption" in menu_texts
    assert menu_texts.index("Save caption") > menu_texts.index("Copy")
    assert shown.save_line(line)  # saved again, not a second unsave
    assert len(vocabulary.sentences) == 1
    hide_toast()


def test_the_same_words_twice_in_a_transcript_are_two_bookmarks(
    both: tuple[CaptionWindows, Transcripts], qapp: QApplication
) -> None:
    windows, transcripts = both
    heard_twice(transcripts.apply, 30)
    shown = listed(transcripts)
    shown.repaint()
    qapp.processEvents()
    first, second = shown.transcript.lines[-2:]
    assert [r.text for r in first.rows] == [r.text for r in second.rows]
    vocabulary = cards.tools(windows).vocabulary

    assert shown.save_line(first) and shown.save_line(second)
    assert len(vocabulary.sentences) == 2
    assert shown.save_line(second)  # the second unsaved

    assert shown._actions.save_glyph(first) is Glyph.SAVE_FILLED
    assert shown._actions.save_glyph(second) is Glyph.SAVE
    assert len(vocabulary.sentences) == 1
    hide_toast()


def test_saved_bar_button_requests_saved_sentences_on_the_words_page(
    windows: CaptionWindows,
) -> None:
    shown = window(windows)
    saved: list[bool] = []
    shown.saved_sentences_wanted.connect(lambda: saved.append(True))

    shown.controls["saved_sentences"].trigger()  # on the menu now

    assert saved == [True]
    assert not hasattr(shown, "side_panel")


def test_transcript_bar_button_opens_the_transcript_without_a_side_panel(
    windows: CaptionWindows,
) -> None:
    shown = window(windows)
    wanted: list[bool] = []
    shown.transcript_wanted.connect(lambda: wanted.append(True))

    shown.buttons["transcript"].click()

    assert wanted == [True]
    assert not hasattr(shown, "side_panel")
    assert shown.minimumWidth() <= shown.width()


# -- Ctrl+C (selection and hovered caption, including over another app) ---------------


def test_ctrl_c_copies_selected_text_and_shows_toast_even_over_another_app(
    windows: CaptionWindows, keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    shown = window(windows)
    first, second = last_two(shown)
    drag(shown, point(shown, first.key, SAID, 0), point(shown, second.key, SAID, 2))
    expected = shown.held.text()
    assert expected

    # Case 1: Polyglotic has focus (Qt key event).
    holder = QWidget()
    ctrl_c(holder)
    assert QGuiApplication.clipboard().text() == expected
    assert toast_text() == "Copied to clipboard"
    holder.deleteLater()

    # Case 2: Another app (browser/game) has focus -> OS key state poll.
    QGuiApplication.clipboard().setText(UNTOUCHED)
    hide_toast()
    monkeypatch.setattr(QApplication, "activeWindow", staticmethod(lambda: None))
    keys.held.add("copy")
    shown.held._look_at_keys()
    keys.held.discard("copy")
    assert QGuiApplication.clipboard().text() == expected
    assert toast_text() == "Copied to clipboard"


def test_ctrl_c_with_no_selection_copies_hovered_caption(
    windows: CaptionWindows, keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    shown = window(windows)
    shown.canvas.repaint()
    target_line, _, rect = shown.canvas.placed[-2]
    caption = shown.view.caption(target_line.key)
    assert caption is not None
    expected = "我的电脑又卡了，我得重新启动。"
    mouse(shown, "move", rect.center(), held=False)
    assert shown.held.selection is None
    assert shown.hovered_line == target_line.key

    # Case 1: Qt Ctrl+C key event on the window / app.
    holder = QWidget()
    ctrl_c(holder)
    assert QGuiApplication.clipboard().text() == expected
    assert toast_text() == "Copied to clipboard"
    holder.deleteLater()

    # Case 2: another app has the keyboard -> its Ctrl+C is its own; the
    # hovered caption must not overwrite what was copied there.
    QApplication.processEvents()
    shown.canvas.repaint()
    at = next(
        rect.center().toPoint()
        for line, _, rect in shown.canvas.placed
        if line.key == target_line.key
    )
    # Keep the offscreen cursor on the caption when Qt checks for a missed leave.
    monkeypatch.setattr(shown, "pointer", lambda: shown.mapToGlobal(at))
    QTest.mouseMove(shown, at)
    assert shown.hovered_line == target_line.key
    QTest.qWait(60)
    assert shown.hovered_line == target_line.key

    QGuiApplication.clipboard().setText(UNTOUCHED)
    hide_toast()
    monkeypatch.setattr(QApplication, "activeWindow", staticmethod(lambda: None))
    keys.held.add("copy")
    try:
        QTest.qWait(120)  # three intervals of the retired native hover poll
        assert shown.hovered_line == target_line.key
        assert QGuiApplication.clipboard().text() == UNTOUCHED
        assert "copy" in keys.held
    finally:
        keys.held.discard("copy")


def test_ctrl_c_in_transcript_copies_selection_or_hovered_caption(
    both: tuple[CaptionWindows, Transcripts],
) -> None:
    shown = listed(both[1])
    # With no selection, hovering a caption and pressing Ctrl+C copies that caption.
    line, rect = shown.placed[-2]
    mouse_move = QEvent.Type.MouseMove
    from tests.ui_next.test_transcript_lookup import mouse as transcript_mouse

    transcript_mouse(shown, mouse_move, rect.center())
    assert not shown.hasSelectedText()
    assert shown.hovered_line == line.key
    transcript_ctrl_c(shown)
    copied_line = QGuiApplication.clipboard().text()
    assert line.rows[0].text in copied_line
    assert toast_text() == "Copied to clipboard"

    # With a selection, Ctrl+C copies the selection and shows the toast.
    hide_toast()
    _, start = transcript_find(shown, "电脑")
    _, end = transcript_find(shown, "游戏")
    transcript_drag(shown, start, end)
    selected = shown.selectedText()
    assert selected
    transcript_ctrl_c(shown)
    assert QGuiApplication.clipboard().text() == selected
    assert toast_text() == "Copied to clipboard"


# -- toast fade, lifecycle and tunables ------------------------------------------------


def test_toast_text_fades_and_ends(
    windows: CaptionWindows, qapp: QApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    shown = window(windows)
    now = [100.0]
    monkeypatch.setattr(
        "polyglotic_desktop.ui_next.kit.toast._reduced_motion", lambda: False
    )
    toast = Toast(shown, clock=lambda: now[0])
    try:
        toast.show_message("Copied to clipboard", shown, duration=1.5, fade=0.3)
        qapp.processEvents()
        assert toast.isVisible()
        assert toast.text() == "Copied to clipboard"
        assert toast.opacity() == 1.0
        assert not toast.isActiveWindow()
        assert toast.focusPolicy() == Qt.FocusPolicy.NoFocus

        # Start fading when hold expires.
        toast._begin_fade()
        now[0] += 0.15
        toast._step_fade()
        assert toast.isVisible()
        assert 0.0 < toast.opacity() < 1.0

        # End of fade hides the toast cleanly.
        now[0] += 0.2
        toast._step_fade()
        assert not toast.isVisible()
        assert toast.opacity() == 0.0
    finally:
        toast.dismiss()
        toast.deleteLater()
        qapp.processEvents()


def test_hover_and_toast_tunables_are_declared() -> None:
    declared = declarations()
    for item in (CAPTION_HOVER_ALPHA, TOAST_DURATION_SEC, TOAST_FADE_SEC):
        assert item.name in declared
    assert TOAST_DURATION_SEC.default == pytest.approx(1.5)
    assert current_toast() is None


def test_your_own_speech_has_its_save_and_copy_on_the_left(
    windows: CaptionWindows, qapp: QApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Your speech sits on the right with its header there (own_right, the default):
    the pill goes on the left of the caption so it never covers the text; another
    caption keeps it on the right."""
    shown = window(windows)
    shown.canvas.repaint()
    line, _, rect = shown.canvas.placed[-2]
    mouse(shown, "move", rect.center(), held=False)
    qapp.processEvents()
    assert shown.canvas.engine.style.own_right
    theirs = shown.line_actions.geometry()
    assert theirs.center().x() > rect.center().x()

    yours = replace(line, by_you=True)
    placed = shown.placed
    monkeypatch.setattr(
        shown,
        "placed",
        lambda: [(yours if ln.key == line.key else ln, x, r) for ln, x, r in placed()],
    )
    shown._layout.place_line_actions()
    mine = shown.line_actions.geometry()
    assert mine.center().x() < rect.center().x()
    assert mine.left() <= round(rect.left()) + 2


def test_the_save_and_copy_buttons_corners_follow_the_pills_on_the_scale(
    windows: CaptionWindows,
) -> None:
    """The buttons' corners were 4 px - the pill's 6 less 2 - off the interface's
    radii (the UI lab's design check) and not the pill's curve inside its 1 px border
    and 2 px margin. They're 3 now."""
    from tools.ui_lab.design import RADII

    from polyglotic_desktop.ui_next import caption_window as cw

    shown = window(windows)
    sheet = shown.line_actions.styleSheet()
    pill = sheet[: sheet.index("QToolButton {")]
    buttons = sheet[sheet.index("QToolButton {") :]
    assert f"border-radius: {cw.MARK_RADIUS}px" in pill
    row = shown.line_actions.layout()
    assert row is not None
    margins = row.contentsMargins()
    border = int(pill.split("border: ")[1].split("px")[0])
    inner = cw.MARK_RADIUS - border - margins.left()
    assert f"border-radius: {inner}px;" in buttons
    assert inner in RADII
