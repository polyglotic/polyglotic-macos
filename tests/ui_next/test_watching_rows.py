"""0.2.0's watching rows (lane B, unit 1800), proven through the real caption
window: hover a caption with the pointer and read what is drawn.

Real windows, offscreen; made-up captions, the sample Chinese dictionary and
a made-up Japanese pack (its word split the real one, Sudachi small).
"""

import re
import time
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest
from PySide6.QtCore import QEvent, QPoint, QRect, QRectF, QSize, Qt
from PySide6.QtGui import QCursor, QGuiApplication, QImage, QKeySequence
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QToolButton, QWidget
from tests.budget_judge import sampled, within
from tests.ui.fakes import Built, MemorySettingsStore
from tests.ui_next import reading_window
from tests.ui_next import test_furigana_shown as furigana
from tests.ui_next import test_lookup_card as cards
from tests.ui_next.made_up import at_one_moment
from tests.ui_next.test_lookup_card import window
from tools.recorded_captions import APP, clause, finished

from polyglotic_desktop.core.listening.captions import Language
from polyglotic_desktop.main import caption_look
from polyglotic_desktop.perf import budgets
from polyglotic_desktop.ports.speaker import Voice
from polyglotic_desktop.ui.learning import LearningTools
from polyglotic_desktop.ui.settings import AppSettings
from polyglotic_desktop.ui_next import style
from polyglotic_desktop.ui_next.caption_surface import PAD
from polyglotic_desktop.ui_next.caption_window import GLYPH_PX, CaptionWindow
from polyglotic_desktop.ui_next.caption_windows import CaptionWindows
from polyglotic_desktop.ui_next.glyphs import Glyph, icon
from polyglotic_desktop.ui_next.line_actions import (
    UNDO_TOAST_SEC,
    LineActionKey,
    LineSpeaker,
    actions,
    by_key,
    pc_voice_notice,
)
from polyglotic_desktop.ui_next.toast import current_toast, hide_toast
from polyglotic_desktop.ui_next.views.captions import line_time

windows = cards.windows
keys = cards.keys
problem = cards.problem
learner = furigana.learner
__all__ = ["keys", "learner", "problem", "windows"]


@pytest.fixture(autouse=True)
def pointer_put_back() -> Iterator[None]:
    """`QTest.mouseMove` moves the one pointer every later test shares: put it
    back, or a window those tests show finds it resting on their captions."""
    was = QCursor.pos()
    yield
    QCursor.setPos(was)


def _rows_on_screen(shown: CaptionWindow) -> list[tuple[object, QRectF]]:
    """Each placed caption row's rect in the window's own coordinates, so a
    row the canvas itself carried away counts as moved."""
    at = shown.canvas.pos()
    return [(line.key, rect.translated(at)) for line, _, rect in shown.canvas.placed]


def _hover_last_caption(shown: CaptionWindow, qapp: QApplication) -> None:
    shown.canvas.repaint()
    qapp.processEvents()
    _, _, rect = shown.canvas.placed[-1]
    centre = rect.center().toPoint() + shown.canvas.pos()
    QTest.mouseMove(shown, centre - QPoint(1, 0))
    QTest.mouseMove(shown, centre)
    shown.canvas.repaint()
    qapp.processEvents()
    assert shown.hovered_line == shown.canvas.placed[-1][0].key
    assert shown.line_actions.isVisible()


def _shown_buttons(shown: CaptionWindow) -> list[QToolButton]:
    """The hover bar's visible buttons, left to right as the learner sees them."""
    buttons = [
        button
        for button in shown.line_actions.findChildren(QToolButton)
        if button.isVisible()
    ]
    return sorted(buttons, key=lambda button: button.mapTo(shown, QPoint(0, 0)).x())


@pytest.mark.row(2)
def test_row2_hover_shows_save_listen_copy_in_that_order(
    windows: CaptionWindows, qapp: QApplication
) -> None:
    """Keep the row's test ID and exercise the approved hover action order
    including 3208's inline Edit action."""
    shown = window(windows)
    _hover_last_caption(shown, qapp)

    shown_buttons = _shown_buttons(shown)
    assert shown_buttons == [
        shown.line_save_button,
        shown.line_listen_button,
        shown.line_edit_button,
        shown.line_copy_button,
    ]
    assert [button.objectName() for button in shown_buttons] == [
        "caption_window.line_actions.save",
        "caption_window.line_actions.listen",
        "caption_window.line_actions.edit",
        "caption_window.line_actions.copy",
    ]


@pytest.mark.row(2)
def test_row2_each_hover_tooltip_names_its_bound_key(
    windows: CaptionWindows, qapp: QApplication
) -> None:
    shown = window(windows)
    _hover_last_caption(shown, qapp)
    declared = actions()
    expected = {
        shown.line_save_button: by_key(declared, LineActionKey.SAVE),
        shown.line_listen_button: by_key(declared, LineActionKey.LISTEN),
        shown.line_edit_button: by_key(declared, LineActionKey.EDIT),
        shown.line_copy_button: by_key(declared, LineActionKey.COPY),
    }

    for button, action in expected.items():
        assert button.isVisible()
        key = action.shortcut.toString(QKeySequence.SequenceFormat.NativeText)
        assert key, f"{action.key} has no bound key to name"
        tip = button.toolTip()
        assert tip.startswith(button.accessibleName()), tip
        assert f"({key})" in tip, f"{action.key}: {tip!r} doesn't name {key!r}"


@pytest.mark.row(2)
def test_row2_hovering_moves_no_caption_row(
    windows: CaptionWindows, qapp: QApplication
) -> None:
    shown = window(windows)
    # Start at rest: the pointer an earlier test left over this spot would
    # hover a caption before anything is measured.
    shown.leaveEvent(None)
    shown.canvas.repaint()
    qapp.processEvents()
    assert not shown.line_actions.isVisible()
    before = _rows_on_screen(shown)
    assert len(before) >= 2

    _hover_last_caption(shown, qapp)

    assert _rows_on_screen(shown) == before


# -- rows 1 and 3: at rest, and a saved line -------------------------------------------

HEARD = (
    ("es", "Hola a todos", "Hello everyone"),
    ("es", "Vamos a jugar otra vez", "Let's play again"),
    ("ja", furigana.SAID, "I drank with a friend in Tokyo"),
    ("ja", furigana.SAID, "I drank with a friend in Tokyo"),
)
"""Spanish, Spanish, Japanese, Japanese: the language changes twice."""
NAMED = {"es": "Spanish", "ja": "Japanese"}


def _at_rest(learner: LearningTools) -> CaptionWindow:
    """The real window at its default choices and the app's default look,
    with HEARD said into it."""
    shown = reading_window.window(learner, caption_look(AppSettings(), own=("en",)))
    shown.setGeometry(0, 40, 780, 740)  # on the 800 x 800 test screen: in reach
    # They all arrive at one moment (578), then the clock steps past the
    # app's default arrival, so every caption is in its place at rest.
    now = [time.monotonic()]
    shown.clock = lambda: now[0]
    for n, (language, said, meant) in enumerate(HEARD):
        shown.view.apply(
            finished(f"heard-{n}", clause(said, meant), language=Language(language))
        )
        shown.apply_changed(new_caption=True)
    now[0] += 10.0
    shown.leaveEvent(None)
    QApplication.processEvents()
    shown.canvas.repaint()
    return shown


def _languages_named(label: str) -> list[str]:
    return [code for code, name in NAMED.items() if name in label]


@pytest.mark.row(1)
def test_row1_at_rest_has_no_pace_and_labels_only_language_changes(
    learner: LearningTools,
) -> None:
    shown = _at_rest(learner)

    assert shown.findChild(QWidget, "caption_window.pace") is None
    assert not shown.choices.show_pace
    assert [_languages_named(line.label) for line in shown.view.lines] == [
        ["es"],
        [],
        ["ja"],
        [],
    ]


@pytest.mark.row(1)
def test_row1_readings_only_where_the_language_has_them(
    learner: LearningTools,
) -> None:
    shown = _at_rest(learner)
    language = {
        line.key: said[0] for line, said in zip(shown.view.lines, HEARD, strict=True)
    }
    drawn = {
        line.key: [placed.text for row in laid.rows for placed in row.above]
        for line, laid, _ in shown.canvas.placed
    }
    spanish = [key for key in drawn if language[key] == "es"]
    japanese = [key for key in drawn if language[key] == "ja"]
    assert spanish and japanese, drawn

    assert all(drawn[key] == [] for key in spanish), drawn
    assert all(drawn[key] for key in japanese), drawn


def _grab(shown: CaptionWindow, area: QRect) -> QImage:
    return shown.grab(area).toImage()


@pytest.mark.row(3)
def test_row3_saved_bookmark_is_filled_and_stays_without_hover(
    learner: LearningTools, qapp: QApplication
) -> None:
    shown = _at_rest(learner)
    _hover_last_caption(shown, qapp)
    line = shown.canvas.placed[-1][0]
    bar = shown.line_actions.geometry()
    shown.leaveEvent(None)
    shown.canvas.repaint()
    qapp.processEvents()
    unsaved = _grab(shown, bar)

    _hover_last_caption(shown, qapp)
    # The bar's Save: `S` isn't bound in the caption window at the base
    # (keyPressEvent has P and the copy keys only; keys are 1801's).
    QTest.mouseClick(shown.line_save_button, Qt.MouseButton.LeftButton)
    qapp.processEvents()
    if shown.save_strip is not None and shown.save_strip.isVisible():
        shown.save_strip.save_button.click()
        qapp.processEvents()
    assert shown._saved_line(line.key)
    assert shown._line_save_glyph() is Glyph.SAVE_FILLED  # filled on the bar
    hide_toast()
    QTest.mouseMove(shown, QPoint(2, 2))
    shown.leaveEvent(None)
    shown.canvas.repaint()
    qapp.processEvents()

    assert shown.hovered_line is None
    # Where the bar's filled bookmark was, something is still drawn.
    assert _grab(shown, bar) != unsaved


# -- row 4: unsaved with Undo, within 30 ms ---------------------------------------------

WRITES = ("save_sentence", "unsave_sentence", "restore_sentence")
"""What the vocabulary writes for a save, an unsave and an Undo."""


def _press_s(shown: CaptionWindow, qapp: QApplication) -> None:
    """The learner's key for Save on the hovered caption."""
    QTest.keyClick(shown, Qt.Key.Key_S)
    qapp.processEvents()


def _press_bar_save(shown: CaptionWindow, qapp: QApplication) -> None:
    """The hover bar's Save, clicked."""
    QTest.mouseClick(shown.line_save_button, Qt.MouseButton.LeftButton)
    qapp.processEvents()
    if shown.save_strip is not None and shown.save_strip.isVisible():
        shown.save_strip.save_button.click()
        qapp.processEvents()


def _click_undo(qapp: QApplication) -> None:
    toast = current_toast()
    assert toast is not None and "Undo" in toast.text()
    QTest.mouseClick(toast, Qt.MouseButton.LeftButton)
    qapp.processEvents()


def _second_press_and_undo(
    windows: CaptionWindows,
    qapp: QApplication,
    monkeypatch: pytest.MonkeyPatch,
    press: Callable[[CaptionWindow, QApplication], None],
) -> list[int]:
    """Save, unsave and Undo the hovered caption through `press`; the
    vocabulary's writes for each step."""
    shown = window(windows)
    vocabulary = cards.tools(windows).vocabulary
    written: list[str] = []
    for name in WRITES:
        real = getattr(vocabulary, name)

        def counted(*args: object, _real=real, _name=name, **kwargs: object) -> object:
            written.append(_name)
            return _real(*args, **kwargs)

        monkeypatch.setattr(vocabulary, name, counted)
    _hover_last_caption(shown, qapp)
    key = shown.hovered_line
    assert key is not None
    steps: list[int] = []

    press(shown, qapp)
    steps.append(len(written))
    (saved,) = vocabulary.sentences
    assert shown._saved_line(key)

    press(shown, qapp)  # the second press removes it
    steps.append(len(written) - sum(steps))
    assert vocabulary.sentences == []
    assert not shown._saved_line(key)

    _click_undo(qapp)  # Undo restores the same sentence, and its bookmark
    steps.append(len(written) - sum(steps))
    assert [sentence.id for sentence in vocabulary.sentences] == [saved.id]
    assert shown._saved_line(key)
    assert shown._line_save_glyph() is Glyph.SAVE_FILLED
    assert written == list(WRITES)
    hide_toast()
    return steps


@pytest.mark.row(4)
def test_row4_undo_reads_one_store_write_per_press(
    windows: CaptionWindows, qapp: QApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert _second_press_and_undo(windows, qapp, monkeypatch, _press_s) == [1, 1, 1]


def test_row4_near_proof_the_bars_save_removes_on_a_second_press_and_undo_restores(
    windows: CaptionWindows, qapp: QApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Row 4's path through the hover bar's Save, not `S` (unbound at the
    base): not marked, so it never passes the row on its own."""
    steps = _second_press_and_undo(windows, qapp, monkeypatch, _press_bar_save)
    assert steps == [1, 1, 1]


@pytest.mark.row(4)
@pytest.mark.timing
def test_row4_press_and_undo_answer_within_30_ms(
    windows: CaptionWindows, qapp: QApplication
) -> None:
    shown = window(windows)
    vocabulary = cards.tools(windows).vocabulary
    _hover_last_caption(shown, qapp)
    _press_s(shown, qapp)
    assert len(vocabulary.sentences) == 1  # saved: each press now unsaves

    def press() -> None:
        _press_s(shown, qapp)
        shown.line_actions.repaint()

    def undo() -> None:
        _click_undo(qapp)
        shown.line_actions.repaint()

    within(budgets.CLICK, lambda: sampled(qapp, [press, undo] * 3))
    assert len(vocabulary.sentences) == 1  # each unsave undone
    hide_toast()


def _hover_caption(shown: CaptionWindow, qapp: QApplication, index: int) -> None:
    """The pointer on the placed caption `index` (0: the top one)."""
    shown.canvas.repaint()
    qapp.processEvents()
    _, _, rect = shown.canvas.placed[index]
    centre = rect.center().toPoint() + shown.canvas.pos()
    QTest.mouseMove(shown, centre - QPoint(1, 0))
    QTest.mouseMove(shown, centre)
    shown.canvas.repaint()
    qapp.processEvents()
    assert shown.hovered_line == shown.canvas.placed[index][0].key


def _rest(shown: CaptionWindow, qapp: QApplication) -> None:
    QTest.mouseMove(shown, QPoint(2, 2))
    shown.leaveEvent(None)
    shown.canvas.repaint()
    qapp.processEvents()


@pytest.mark.row(3)
def test_row3_an_unsaved_caption_draws_no_bookmark_at_rest(
    learner: LearningTools, qapp: QApplication
) -> None:
    """1938: only a saved caption keeps a bookmark at rest - the one above
    it, unsaved, draws the same as before anything was saved."""
    shown = _at_rest(learner)
    _hover_caption(shown, qapp, 0)
    first_bar = shown.line_actions.geometry()
    _rest(shown, qapp)
    unsaved = _grab(shown, first_bar)

    _hover_last_caption(shown, qapp)
    last = shown.canvas.placed[-1][0].key
    last_bar = shown.line_actions.geometry()
    QTest.mouseClick(shown.line_save_button, Qt.MouseButton.LeftButton)
    qapp.processEvents()
    if shown.save_strip is not None and shown.save_strip.isVisible():
        shown.save_strip.save_button.click()
        qapp.processEvents()
    assert shown._saved_line(last)
    hide_toast()
    _rest(shown, qapp)
    assert not last_bar.intersects(first_bar)

    assert shown.hovered_line is None
    assert _grab(shown, first_bar) == unsaved


@pytest.mark.row(4)
def test_row4_s_reads_the_declared_key_not_a_literal(
    windows: CaptionWindows, qapp: QApplication
) -> None:
    """1938: the window saves with the configured key, B in this case."""
    windows.local_keys.follow({}, {"save": "b"}, True)
    shown = window(windows)
    vocabulary = cards.tools(windows).vocabulary
    try:
        _hover_last_caption(shown, qapp)
        key = shown.hovered_line
        assert key is not None
        _press_s(shown, qapp)
        assert vocabulary.sentences == []
        QTest.keyClick(shown, Qt.Key.Key_B)
        qapp.processEvents()
        assert len(vocabulary.sentences) == 1
        assert shown._saved_line(key)
    finally:
        hide_toast()


@pytest.mark.row(4)
def test_row4_s_with_nothing_hovered_or_clicked_saves_nothing(
    windows: CaptionWindows, qapp: QApplication
) -> None:
    """1938: S over no caption - none hovered, none clicked - saves nothing,
    not the newest; on a hovered caption it saves that one."""
    shown = window(windows)
    vocabulary = cards.tools(windows).vocabulary
    _rest(shown, qapp)
    assert shown.hovered_line is None and shown._clicked_line is None
    _press_s(shown, qapp)
    assert vocabulary.sentences == []
    assert not any(shown._saved_line(line.key) for line in shown.view.lines)

    _hover_last_caption(shown, qapp)
    _press_s(shown, qapp)
    assert len(vocabulary.sentences) == 1
    hide_toast()


# -- 2854 Unit 1: 1017 Caption window checks -------------------------------------------


def test_caption_hides_time_at_rest_and_paints_hh_mm_on_hover_only(
    learner: LearningTools, qapp: QApplication
) -> None:
    shown = _at_rest(learner)
    assert not any(re.search(r"\d\d:\d\d", line.label) for line in shown.view.lines), [
        line.label for line in shown.view.lines
    ]
    assert shown.canvas.hover_time_text == ""
    assert shown.canvas.hover_time_rect is None
    before_rows = _rows_on_screen(shown)
    rest_shot = shown.canvas.grab().toImage()

    _hover_last_caption(shown, qapp)
    last_line = shown.canvas.placed[-1][0]
    expected_time = line_time(last_line)
    assert shown.canvas.hover_time_text == expected_time
    time_rect = shown.canvas.hover_time_rect
    assert time_rect is not None and not time_rect.isEmpty()
    assert _rows_on_screen(shown) == before_rows
    box = time_rect.toAlignedRect()
    assert shown.canvas.grab(box).toImage() != rest_shot.copy(box)

    _rest(shown, qapp)
    assert shown.canvas.hover_time_text == ""
    assert shown.canvas.hover_time_rect is None
    assert shown.canvas.grab(box).toImage() == rest_shot.copy(box)


def test_hover_time_uses_the_caption_background(
    learner: LearningTools, qapp: QApplication
) -> None:
    shown = _at_rest(learner)
    _hover_last_caption(shown, qapp)
    image = shown.canvas.grab().toImage()
    rect = shown.canvas.hover_time_rect
    assert rect is not None
    box = rect.toAlignedRect()
    # Both the rim and the space beside the digits keep the row's hover tint.
    y = box.center().y()
    background = image.pixel(box.left() - 2, y)
    assert all(image.pixel(box.left() + dx, y) == background for dx in range(5))
    assert any(image.pixel(x, y) != background for x in range(box.left(), box.right()))


def test_hover_pill_icons_listen_button_props_saved_tooltip_and_bookmark_reserve(
    windows: CaptionWindows, qapp: QApplication
) -> None:
    shown = window(windows)
    assert shown.canvas._width() < shown.canvas.width() - 2 * PAD
    _hover_last_caption(shown, qapp)

    side = style.px(GLYPH_PX)
    ink = shown.bar
    for button, glyph in (
        (shown.line_save_button, Glyph.SAVE),
        (shown.line_listen_button, Glyph.PLAY),
        (shown.line_copy_button, Glyph.COPY),
    ):
        want = icon(glyph, ink.text, side, disabled=ink.disabled).pixmap(
            QSize(side, side)
        )
        assert button.icon().pixmap(QSize(side, side)).toImage() == want.toImage()

    listen = shown.line_listen_button
    assert listen.focusPolicy() == Qt.FocusPolicy.NoFocus
    assert listen.hasMouseTracking()
    QApplication.sendEvent(listen, QEvent(QEvent.Type.Enter))
    shown.tips._rest.timeout.emit()
    assert shown.tips.label is not None and shown.tips.label.isVisible()
    assert shown.tips.label.text() == "Read aloud (L)"
    QApplication.sendEvent(listen, QEvent(QEvent.Type.Leave))

    assert shown.line_save_button.toolTip() == "Save caption (S)"
    assert shown.line_save_button.accessibleName() == "Save caption"
    QTest.mouseClick(shown.line_save_button, Qt.MouseButton.LeftButton)
    qapp.processEvents()
    if shown.save_strip is not None and shown.save_strip.isVisible():
        shown.save_strip.save_button.click()
        qapp.processEvents()
    assert shown.line_save_button.toolTip() == "Unsave caption (S)"
    assert shown.line_save_button.accessibleName() == "Unsave caption"
    hide_toast()


def test_l_key_listens_on_hovered_and_clicked_line_and_bare_c_copies(
    windows: CaptionWindows, qapp: QApplication
) -> None:
    class FakeSpeaker:
        def __init__(self) -> None:
            self.said: list[str] = []
            self.stops = 0

        def say(self, text, voice, rate, sounding, ended) -> None:
            self.said.append(text)

        def voices(self) -> tuple[Voice, ...]:
            return (Voice("v", "Voice", "zh"),)

        def stop(self) -> None:
            self.stops += 1

    shown = window(windows)
    speaker = FakeSpeaker()
    line_speaker = LineSpeaker(speaker, lambda language: Voice("v", "Voice", language))
    line_speaker.changed.connect(shown.sync_line_listen)
    shown.line_speaker = line_speaker
    _hover_last_caption(shown, qapp)
    last_line = shown.canvas.placed[-1][0]
    expected_last = shown.copy_caption_text(last_line)

    QTest.keyClick(shown, Qt.Key.Key_L)
    qapp.processEvents()
    assert speaker.said == [expected_last]
    QTest.keyClick(shown, Qt.Key.Key_L)
    qapp.processEvents()
    assert speaker.stops >= 2

    QGuiApplication.clipboard().setText("")
    QTest.keyClick(shown, Qt.Key.Key_C)
    qapp.processEvents()
    assert QGuiApplication.clipboard().text() == expected_last

    # Unhover and click an earlier line: L and bare C follow clicked_line.
    _rest(shown, qapp)
    first_line, _, first_rect = shown.canvas.placed[-2]
    expected_first = shown.copy_caption_text(first_line)
    QTest.mouseClick(
        shown,
        Qt.MouseButton.LeftButton,
        pos=(first_rect.center().toPoint() + shown.canvas.pos()),
    )
    _rest(shown, qapp)
    shown.setFocus()
    qapp.processEvents()
    assert shown.hovered_line is None and shown._clicked_line == first_line.key

    QTest.keyClick(shown, Qt.Key.Key_L)
    qapp.processEvents()
    assert speaker.said[-1] == expected_first
    QGuiApplication.clipboard().setText("")
    QTest.keyClick(shown, Qt.Key.Key_C)
    qapp.processEvents()
    assert QGuiApplication.clipboard().text() == expected_first
    hide_toast()


def test_caption_unsave_undo_lasts_six_seconds_and_preserves_clip(
    windows: CaptionWindows, qapp: QApplication
) -> None:
    class FakeClips:
        def __init__(self) -> None:
            self.saved: list[object] = []
            self.marked: list[object] = []
            self.restored: list[object] = []
            self.deleted: list[object] = []

        def save_sentence(self, sentence_id: object, captions: object) -> None:
            self.saved.append(sentence_id)

        def mark_sentence_removed(self, sentence_id: object) -> None:
            self.marked.append(sentence_id)

        def restore_sentence_clip(self, sentence_id: object) -> None:
            self.restored.append(sentence_id)

        def delete_sentence(self, sentence_id: object) -> None:
            self.deleted.append(sentence_id)

    shown = window(windows)
    vocabulary = cards.tools(windows).vocabulary
    clips = FakeClips()
    vocabulary.sentence_clips = clips
    _hover_last_caption(shown, qapp)
    _press_s(shown, qapp)
    (saved,) = vocabulary.sentences
    assert clips.saved == [saved.id]

    _press_s(shown, qapp)
    toast = current_toast()
    assert toast is not None and "Undo" in toast.text()
    assert UNDO_TOAST_SEC.value == pytest.approx(6.0)
    assert toast._hold.interval() >= 5500
    assert clips.marked == [saved.id]
    assert clips.deleted == []

    _click_undo(qapp)
    assert [s.id for s in vocabulary.sentences] == [saved.id]
    assert clips.restored == [saved.id]
    assert clips.deleted == []

    # Second unsave allowed to expire deletes the clip.
    _press_s(shown, qapp)
    toast = current_toast()
    assert toast is not None
    toast.dismiss()
    assert clips.deleted == [saved.id]


def test_rebound_listen_uses_clicked_line_and_disabling_line_keys_stops_bare_c(
    qapp: QApplication,
) -> None:
    class FakeSpeaker:
        def __init__(self) -> None:
            self.said: list[str] = []

        def say(self, text, voice, rate, sounding, ended) -> None:
            self.said.append(text)

        def voices(self) -> tuple[Voice, ...]:
            return (Voice("v", "Voice", "en"),)

        def stop(self) -> None:
            pass

    built = Built()
    speaker = FakeSpeaker()
    built.windows.line_speaker = LineSpeaker(
        speaker, lambda language: Voice("v", "Voice", language)
    )
    first_text = "First caption."
    clipboard = QGuiApplication.clipboard()
    previous_clipboard = clipboard.text()
    try:
        built.windows.set_captioned([("app", APP)])
        shown = window(built.windows)
        at_one_moment(shown)
        shown.setGeometry(20, 40, 760, 500)
        for index, text in enumerate((first_text, "Latest caption.")):
            built.windows.apply(
                finished(str(index), clause(text), language=Language("en"))
            )
        _rest(shown, qapp)
        first_line, _, first_rect = shown.canvas.placed[-2]
        QTest.mouseClick(
            shown,
            Qt.MouseButton.LeftButton,
            pos=(first_rect.center().toPoint() + shown.canvas.pos()),
        )
        _rest(shown, qapp)
        shown.setFocus()
        qapp.processEvents()
        assert shown.hovered_line is None and shown._clicked_line == first_line.key

        built.desktop.settings.update(line_keys={"listen": "f3"})
        QTest.keyClick(shown, Qt.Key.Key_L)
        qapp.processEvents()
        assert speaker.said == []
        QTest.keyClick(shown, Qt.Key.Key_F3)
        qapp.processEvents()
        assert speaker.said == [first_text]

        built.desktop.settings.update(line_keys_on=False)
        clipboard.clear()
        QTest.keyClick(shown, Qt.Key.Key_C)
        qapp.processEvents()
        assert clipboard.text() == ""

        built.desktop.settings.update(line_keys={"copy": "f4"}, line_keys_on=True)
        QTest.keyClick(shown, Qt.Key.Key_C)
        qapp.processEvents()
        assert clipboard.text() == ""
        QTest.keyClick(shown, Qt.Key.Key_F4)
        qapp.processEvents()
        assert clipboard.text() == first_text
    finally:
        clipboard.setText(previous_clipboard)
        hide_toast()
        built.close()


def test_caption_pill_shows_the_current_line_bindings(qapp: QApplication) -> None:
    built = Built()
    try:
        built.windows.set_captioned([("app", APP)])
        shown = window(built.windows)
        at_one_moment(shown)
        built.windows.apply(
            finished("1", clause("A caption."), language=Language("en"))
        )
        _rest(shown, qapp)
        _hover_last_caption(shown, qapp)
        built.desktop.settings.update(
            line_keys={"save": "f2", "listen": "f3", "copy": "f4"}
        )
        buttons = (
            shown.line_save_button,
            shown.line_listen_button,
            shown.line_copy_button,
        )
        assert [button.toolTip() for button in buttons] == [
            "Save caption (F2)",
            "Read aloud (F3)",
            "Copy (F4)",
        ]

        built.desktop.settings.update(line_keys_on=False)
        assert [button.toolTip() for button in buttons] == [
            "Save caption",
            "Read aloud",
            "Copy",
        ]
    finally:
        built.close()


@pytest.mark.row(2)
def test_row2_listen_button_is_disabled_without_speaker_and_first_press_shows_notice(
    qapp: QApplication,
) -> None:
    """2915: Listen disables when line_speaker is None; with a speaker wired,
    the first Listen press shows the one-time PC-voice notice and persists it."""

    class FakeSpeaker:
        def __init__(self) -> None:
            self.said: list[str] = []

        def say(self, text, voice, rate, sounding, ended) -> None:
            self.said.append(text)

        def voices(self) -> tuple[Voice, ...]:
            return (Voice("v", "Voice", "en"),)

        def stop(self) -> None:
            pass

    store = MemorySettingsStore({})
    built = Built(store)
    try:
        built.windows.set_captioned([("app", APP)])
        shown = window(built.windows)
        at_one_moment(shown)
        built.windows.apply(
            finished("1", clause("First sentence."), language=Language("en"))
        )
        _rest(shown, qapp)
        _hover_last_caption(shown, qapp)
        assert not shown.line_listen_button.isEnabled()

        speaker = FakeSpeaker()
        line_speaker = LineSpeaker(
            speaker,
            lambda language: Voice("v", "Voice", language),
            pc_voice_noticed=built.windows.stored.pc_voice_noticed,
            on_pc_voice_noticed=built.windows.mark_pc_voice_noticed,
        )
        shown.line_speaker = line_speaker
        shown.sync_line_listen()
        assert shown.line_listen_button.isEnabled()

        hide_toast()
        shown.line_listen_button.click()
        qapp.processEvents()
        assert speaker.said == ["First sentence."]
        toast = current_toast()
        assert toast is not None and toast.text() == pc_voice_notice()
        assert built.windows.stored.pc_voice_noticed is True
        built.windows.save_now()

        # Second Listen press does not show the one-time notice again.
        hide_toast()
        shown.line_listen_button.click()  # stop
        shown.line_listen_button.click()  # play again
        qapp.processEvents()
        assert current_toast() is None
    finally:
        hide_toast()
        built.close()

    # After restart, stored pc_voice_noticed suppresses the notice.
    restarted = Built(store)
    try:
        assert restarted.windows.stored.pc_voice_noticed is True
    finally:
        restarted.close()


@pytest.mark.row(85)
def test_w1_rest_line_hover_and_hint_ui_lab_states_are_registered(
    qapp: QApplication, tmp_path: Path
) -> None:
    """2915: UI lab registers w1_rest, w1_line_hover and w1_hint_* and each renders."""
    from tools.ui_lab import caption_window as lab_cw
    from tools.ui_lab.lab import Lab

    by_name = {state.name: state for state in lab_cw.STATES}
    for name in (
        "ui_next.w1_rest",
        "ui_next.w1_line_hover",
        "ui_next.w1_hint_word",
        "ui_next.w1_hint_save",
        "ui_next.w1_hint_panel",
    ):
        assert name in by_name
        lab = Lab(qapp, tmp_path)
        try:
            widget = by_name[name].run(lab)
            assert widget.isVisible()
        finally:
            for close in lab.closing:
                close()
            qapp.processEvents()
