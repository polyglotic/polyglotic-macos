"""0.2.0's watching rows (lane B, unit 1800), proven through the real caption
window: hover a caption with the pointer and read what is drawn.

Real windows, offscreen; made-up captions, the sample Chinese dictionary and
a made-up Japanese pack (its word split the real one, Sudachi small).
"""

import time
from collections.abc import Callable, Iterator
from dataclasses import replace
from pathlib import Path

import pytest
from PySide6.QtCore import QPoint, QRect, QRectF, Qt
from PySide6.QtGui import QCursor, QImage, QKeySequence
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QToolButton, QWidget
from tests.budget_judge import sampled, within
from tests.ui_next import test_furigana_shown as furigana
from tests.ui_next import test_lookup_card as cards
from tests.ui_next.test_lookup_card import window

from polyglotic_desktop.core.listening.captions import Language
from polyglotic_desktop.main import caption_look
from polyglotic_desktop.perf import budgets
from polyglotic_desktop.ui.learning import LearningTools
from polyglotic_desktop.ui.recorded_captions import clause, finished
from polyglotic_desktop.ui.settings import AppSettings
from polyglotic_desktop.ui_next import caption_window as caption_window_module
from polyglotic_desktop.ui_next.caption_window import CaptionWindow
from polyglotic_desktop.ui_next.caption_windows import CaptionWindows
from polyglotic_desktop.ui_next.glyphs import Glyph
from polyglotic_desktop.ui_next.line_actions import (
    LineAction,
    LineActionKey,
    actions,
    by_key,
)
from polyglotic_desktop.ui_next.toast import current_toast, hide_toast

windows = cards.windows
keys = cards.keys
problem = cards.problem
deleted = furigana.deleted
__all__ = ["deleted", "keys", "problem", "windows"]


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
    """Keep the row's test ID and exercise the approved three-action order."""
    shown = window(windows)
    _hover_last_caption(shown, qapp)

    assert _shown_buttons(shown) == [
        shown.line_listen_button,
        shown.line_copy_button,
        shown.line_save_button,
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


@pytest.fixture
def learner(qapp: QApplication, tmp_path: Path) -> Iterator[LearningTools]:
    """English main, Japanese learned, its pack here (`test_furigana_shown`)."""
    yield from furigana.tools_with(tmp_path, ("ja",))


def _at_rest(learner: LearningTools) -> CaptionWindow:
    """The real window at its default choices and the app's default look,
    with HEARD said into it."""
    shown = furigana.window(learner, caption_look(AppSettings(), own=("en",)))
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
    assert shown._saved_line(last)
    hide_toast()
    _rest(shown, qapp)
    assert not last_bar.intersects(first_bar)

    assert shown.hovered_line is None
    assert _grab(shown, first_bar) == unsaved


@pytest.mark.row(4)
def test_row4_s_reads_the_declared_key_not_a_literal(
    windows: CaptionWindows, qapp: QApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    """1938: the window saves on whatever key `line_actions.actions` declares
    for Save - rebound to B here, B saves and S doesn't."""
    declared = caption_window_module.actions

    def rebound(**kwargs: object) -> tuple[LineAction, ...]:
        return tuple(
            replace(each, shortcut=QKeySequence("B"))
            if each.key is LineActionKey.SAVE
            else each
            for each in declared(**kwargs)  # type: ignore[arg-type]
        )

    monkeypatch.setattr(caption_window_module, "actions", rebound)
    shown = window(windows)
    vocabulary = cards.tools(windows).vocabulary
    _hover_last_caption(shown, qapp)
    key = shown.hovered_line
    assert key is not None
    _press_s(shown, qapp)
    assert vocabulary.sentences == []
    QTest.keyClick(shown, Qt.Key.Key_B)
    qapp.processEvents()
    assert len(vocabulary.sentences) == 1
    assert shown._saved_line(key)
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
