"""One lookup card serves all caption windows without taking focus."""

import time
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

import pytest
from PySide6.QtCore import QEvent, QPoint, QPointF, QRect, Qt
from PySide6.QtGui import QColor, QGuiApplication, QKeyEvent, QMouseEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QWidget
from tests.lexicon.sample import english_sample
from tests.lexicon.test_basic import SPANISH, FakeSplit
from tests.packs_storage import PUBLIC
from tests.ui.fakes import MemorySettingsStore, chinese_tools, tools_for
from tests.ui_next.made_up import at_one_moment, finished_updates, live_update
from tests.ui_next.test_lookup_view import learner
from tools.recorded_captions import APP, MIC

from polyglotic_desktop import main
from polyglotic_desktop.core.learning.levels import LinkChoice
from polyglotic_desktop.core.lexicon.basic import BasicDictionary
from polyglotic_desktop.core.lexicon.english import EnglishDictionary
from polyglotic_desktop.core.lexicon.entries import ENGLISH_FREQUENCY, DictionarySense
from polyglotic_desktop.core.lexicon.packs import FROM_SOURCE
from polyglotic_desktop.core.listening.captions import Clause, Language
from polyglotic_desktop.core.listening.display import WordLinks
from polyglotic_desktop.core.listening.sources import SourceId, SourceLabel
from polyglotic_desktop.core.shared import WordStatus
from polyglotic_desktop.main.pack_start import LearningOffer, _wire_pack_lookup
from polyglotic_desktop.ports.dictionary import DictionaryProblem
from polyglotic_desktop.ui.learning import LearningTools
from polyglotic_desktop.ui.settings import Settings
from polyglotic_desktop.ui_next.caption_window import (
    CaptionWindow,
    Marked,
    linked_with,
    panel_hint,
    save_hint,
    word_hint,
)
from polyglotic_desktop.ui_next.caption_windows import CaptionWindows
from polyglotic_desktop.ui_next.kit import style
from polyglotic_desktop.ui_next.lookup_card import (
    ACCENT,
    FAINT,
    FOLLOW_MS,
    HIDE_MS,
    HOVER_MS,
    HOVER_WIDTHS,
    LEAVE_MS,
    SURFACE,
    WIDTH,
    LookupCard,
    _font,
    _meanings,
    _Painted,
    _sense_text,
    dialect_name,
    dictionary_out,
)
from polyglotic_desktop.ui_next.lookup_parts.sections import CardLayout
from polyglotic_desktop.ui_next.render.caption_layout import (
    CJK_FAMILIES,
    LATIN_FAMILIES,
    cursor_x,
)
from polyglotic_desktop.ui_next.side_panel import SidePanel
from polyglotic_desktop.ui_next.transcripts import Transcripts
from polyglotic_desktop.ui_next.views.caption_window import CaptionLook, Notice
from polyglotic_desktop.ui_next.views.lookup import LookupContext, Shows, WordAt
from polyglotic_desktop.ui_next.views.placement import Rect

AREA = Rect(0, 0, 1920, 1040)


def test_machine_label_is_quieter_and_smaller_than_its_meaning(
    qapp: QApplication,
) -> None:
    painted = _Painted(320)
    CardLayout.definitions(
        painted,
        (DictionarySense("学习 · Machine-made", None),),
        _font(13),
        numbered=True,
    )

    label = painted.blocks[0].formats[0]
    assert label.format.font().pixelSize() == style.px(12)
    assert label.format.foreground().color() == QColor(FAINT)
    assert label.start == len("1. 学习 ")
    assert label.length == len("· Machine-made")


def test_lookup_card_shows_short_dialect_label_on_dialect_senses(
    qapp: QApplication,
) -> None:
    from polyglotic_desktop.ports.word_classes import WordClass

    assert dialect_name("arz") == "Egyptian"
    assert dialect_name("ajp") == "Levantine"
    assert dialect_name("apc") == "Levantine"
    assert dialect_name("afb") == "Gulf"
    assert dialect_name("acw") == "Hijazi"
    assert dialect_name("ary") == "Moroccan"
    assert dialect_name("aeb") == "Tunisian"
    assert dialect_name("") == ""

    assert _sense_text(DictionarySense("not", None, "arz")) == "Egyptian · not"
    assert (
        _sense_text(DictionarySense("cat", (WordClass.NOUN,), "ary"))
        == "Moroccan · Noun · cat"
    )
    painted = _Painted(320)
    CardLayout.definitions(
        painted,
        (DictionarySense("I want", (WordClass.VERB,), "ajp"),),
        _font(13),
        numbered=True,
    )
    assert painted.blocks[0].layout.text() == "1. Levantine · Verb · I want"


class Keys:
    """Windows' key state, made up: what's "held" until asked."""

    def __init__(self) -> None:
        self.held: set[str] = set()

    def __call__(self, name: str) -> bool:
        found = name in self.held
        self.held.discard(name)
        return found


@pytest.fixture
def keys() -> Keys:
    return Keys()


@pytest.fixture
def problem() -> DictionaryProblem | None:
    """The learner's dictionary is whole, unless a test says otherwise."""
    return None


@pytest.fixture
def windows(
    qapp: QApplication,
    keys: Keys,
    problem: DictionaryProblem | None,
    request: pytest.FixtureRequest,
) -> Iterator[CaptionWindows]:
    tools = chinese_tools(problem=problem)
    found = CaptionWindows(None, MIC, lambda: [AREA], keys=keys, learner=tools)
    tools.changed.connect(found.learning_changed)
    found.set_captioned([("app", APP)])
    shown = found.windows["app"]
    at_one_moment(shown)  # never a slide begun by a busy runner's pause
    captions = finished_updates(40)
    # Place extra occurrences before the first draw, before a click holds the view.
    for i, (language, clause) in enumerate(reversed(getattr(request, "param", ())), 1):
        captions[-i] = replace(captions[-i], language=language, clauses=(clause,))
    for update in captions:
        found.apply(update)
    # Detect, kept: the spoken-language question these captions raise would take the
    # top rows the cards' tests click
    shown.set_spoken_language(None)
    shown.setGeometry(480, 600, 960, 360)
    qapp.processEvents()
    shown.canvas.repaint()
    yield found
    found.close()


def window(windows: CaptionWindows) -> CaptionWindow:
    return windows.windows["app"]


def card(windows: CaptionWindows) -> LookupCard:
    assert windows.card is not None
    return windows.card


def tools(windows: CaptionWindows) -> LearningTools:
    found = windows.learner
    assert isinstance(found, LearningTools)
    return found


def find(
    shown: CaptionWindow, text: str, *, skip: int | None = None
) -> tuple[Marked, QPointF]:
    """`text` in the newest lines in view, and a point on its first character."""
    for line, laid, rect in reversed(shown.canvas.placed):
        if line.key == skip:
            continue
        for row in laid.rows:
            if rect.top() + row.top < shown.canvas.clear_top:
                continue
            at = row.row.text.find(text)
            if at < 0:
                continue
            text_line = row.layout.lineForTextPosition(at)
            x = cursor_x(text_line, at)
            point = QPointF(
                rect.x() + x + 3,
                rect.y() + row.top + text_line.y() + text_line.height() / 2,
            )
            return Marked(line.key, row.index, at, at + len(text)), point
    raise LookupError(text)


def mouse(shown: QWidget, kind: str, pos: QPointF, held: bool = True) -> None:
    types = {
        "press": QEvent.Type.MouseButtonPress,
        "move": QEvent.Type.MouseMove,
        "release": QEvent.Type.MouseButtonRelease,
    }
    buttons = (
        Qt.MouseButton.LeftButton
        if held and kind != "release"
        else Qt.MouseButton.NoButton
    )
    event = QMouseEvent(
        types[kind], pos, shown.mapToGlobal(pos), Qt.MouseButton.LeftButton,
        buttons, Qt.KeyboardModifier.NoModifier,
    )  # fmt: skip
    if kind == "press":
        shown.mousePressEvent(event)
    elif kind == "move":
        shown.mouseMoveEvent(event)
    else:
        shown.mouseReleaseEvent(event)


def click(shown: CaptionWindow, pos: QPointF) -> None:
    mouse(shown, "press", pos)
    mouse(shown, "release", pos)


@pytest.mark.parametrize("exit_kind", ["leave", "lock"])
def test_resize_cursor_ends_when_the_pointer_leaves_or_the_caption_locks(
    windows: CaptionWindows, exit_kind: str
) -> None:
    shown = window(windows)
    edge = QPoint(shown.width() - 1, shown.height() - 1)
    QTest.mouseMove(shown, shown.rect().center())
    QTest.mouseMove(shown, edge)
    assert shown.cursor().shape() == Qt.CursorShape.SizeFDiagCursor
    if exit_kind == "leave":
        QApplication.sendEvent(shown, QEvent(QEvent.Type.Leave))
    else:
        windows.set_locked(True)
    assert shown.cursor().shape() == Qt.CursorShape.ArrowCursor


def test_the_listen_action_owns_its_pointer_shape(windows: CaptionWindows) -> None:
    shown = window(windows)
    _, word = find(shown, "电脑")
    at = QPoint(shown.width() - 200, word.toPoint().y() + shown.canvas.y())
    QTest.mouseMove(shown, at)
    assert shown.line_actions.isVisible()
    listen = shown.line_listen_button
    QTest.mouseMove(listen, listen.rect().center())
    assert listen.cursor().shape() == Qt.CursorShape.PointingHandCursor


def test_one_card_for_every_window_and_it_never_takes_the_focus(
    windows: CaptionWindows,
) -> None:
    windows.set_captioned([("app", APP), ("other", SourceId("app-2"))])
    shared = card(windows)
    assert all(w.card is shared for w in windows.windows.values())
    assert shared.windowFlags() & Qt.WindowType.WindowDoesNotAcceptFocus
    assert shared.testAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
    assert shared.focusPolicy() == Qt.FocusPolicy.NoFocus


def test_hover_shows_after_the_mouse_rests_and_lets_the_mouse_through(
    windows: CaptionWindows, qapp: QApplication
) -> None:
    shown, shared = window(windows), card(windows)
    tools(windows).vocabulary.set_known_words(0)
    word, point = find(shown, "电脑")
    mouse(shown, "move", point, held=False)
    assert shown.canvas.hovered == word
    assert not shared.isVisible() and shared._hover.interval() == HOVER_MS
    shared._hover.timeout.emit()  # the mouse rested
    assert shared.isVisible() and not shared.pinned
    assert shared.model.card().word == "电脑" and not shared.model.card().actions
    assert shared.model.card().status is WordStatus.NEW
    assert any(run.text == "unknown" for run in shared.card_layout.painted.runs)
    assert shared.windowFlags() & Qt.WindowType.WindowTransparentForInput
    _, other = find(shown, "游戏")
    mouse(shown, "move", other, held=False)  # showing: it follows the mouse
    assert shared.model.word == "电脑"  # not in the mouse move itself
    assert shared._follow.isActive() and shared._follow.interval() == FOLLOW_MS
    shared._follow.timeout.emit()
    assert shared.model.word == "游戏"
    mouse(shown, "move", QPointF(shown.width() - 30, shown.height() - 20), held=False)
    assert shown.canvas.hovered is None and shared._hide.isActive()
    assert shared._hide.interval() == HIDE_MS
    shared._hide.timeout.emit()
    assert not shared.isVisible()


def test_the_hover_delay_starts_again_on_another_word(
    windows: CaptionWindows, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Shown 100 ms after the mouse rests on a word - not on the first word it
    crossed: the delay starts again on another word, and is kept on the same one.
    Counted, not timed: a real 60 ms sleep against the 100 ms delay, then its time
    left read, let a busy PC decide. Each word is found as the window draws it with
    the mouse over it."""
    shown, shared = window(windows), card(windows)
    started: list[str] = []
    start = shared._hover.start

    def counted(*args: int) -> None:
        assert shared._pending is not None
        started.append(shared._pending.word)
        start(*args)

    monkeypatch.setattr(shared._hover, "start", counted)
    _, first = find(shown, "电脑")
    mouse(shown, "move", first, held=False)
    shown.canvas.repaint()
    _, second = find(shown, "游戏")
    mouse(shown, "move", second, held=False)
    assert shared._pending is not None and shared._pending.word == "游戏"
    assert shared._hover.isActive() and shared._hover.interval() == HOVER_MS
    mouse(shown, "move", QPointF(second.x() + 1, second.y()), held=False)
    assert started == ["电脑", "游戏"]  # started again on another; the same: kept


def test_a_click_on_a_word_pins_it_with_the_actions_above_its_row(
    windows: CaptionWindows,
) -> None:
    shown, shared = window(windows), card(windows)
    _, point = find(shown, "电脑")
    click(shown, point)
    assert shared.pinned and shared.model.card().actions
    assert not shared.windowFlags() & Qt.WindowType.WindowTransparentForInput
    request = shared.request
    assert request is not None and request.word == "电脑"
    assert request.context.translation  # the row's translation, for the line
    assert shared.above and shared.geometry().bottom() < request.row.y
    # its centre, as a width's half: QRect.center() rounds down half a pixel more,
    # which with a word half a pixel off a whole one (a Mac's font) was 1.5 px off
    placed = shared.geometry()
    centre = placed.left() + placed.width() / 2
    word_centre = request.rect.x + request.rect.width / 2
    assert abs(centre - word_centre) <= 1 or placed.left() == 8
    assert shown._drag is None  # a press on a word doesn't move the window


def test_saving_a_pinned_word_shows_a_bordered_remove_action(
    windows: CaptionWindows,
) -> None:
    shown, shared = window(windows), card(windows)
    _, point = find(shown, "电脑")
    click(shown, point)
    save = next(rect for rect, action in shared.card_layout.hits if action == "save")
    QTest.mouseClick(shared, Qt.MouseButton.LeftButton, pos=save.center().toPoint())
    assert shared.model.card().saved

    remove = next(
        box for box in shared.card_layout.painted.boxes if box.hit == "remove"
    )
    assert remove.border is not None


@pytest.mark.parametrize(
    ("word", "windows"),
    [
        ("电脑", [(Language("zh"), Clause("电脑"))]),
        ("画蛇添足", [(Language("zh"), Clause("画蛇添足"))] * 2),
    ],
    indirect=["windows"],
)
def test_pinned_save_has_one_visible_receipt_and_remains_reversible(
    word: str, windows: CaptionWindows
) -> None:
    shown, shared = window(windows), card(windows)
    tools(windows).vocabulary.set_known_words(0)
    first, point = find(shown, word, skip=shown.view.lines[-1].key)
    QTest.mouseClick(shown, Qt.MouseButton.LeftButton, pos=point.toPoint())
    assert shared.pinned and shared.accessibleName() == word
    entry = shared.model.entry()
    assert entry is not None and shared.model.card().status is WordStatus.NEW
    (save,) = (rect for rect, hit in shared.card_layout.hits if hit == "save")
    QTest.mouseClick(shared, Qt.MouseButton.LeftButton, pos=save.center().toPoint())
    assert shared.model.card().saved

    # A passive chip has no hit. Count every label drawn by paintEvent.
    runs = shared.card_layout.painted.runs
    saved = [run for run in runs if run.text.removeprefix("✓ ") == "Saved"]
    assert len(saved) == 1
    assert saved[0].text == "✓ Saved"
    (remove,) = (rect for rect, hit in shared.card_layout.hits if hit == "remove")
    assert remove.contains(saved[0].at)
    assert shared.rect().contains(remove.toAlignedRect())
    (box,) = (box for box in shared.card_layout.painted.boxes if box.hit == "remove")
    assert box.rect == remove and box.border is not None
    assert {"unknown", "Known", "Copy"} <= {run.text for run in runs}
    assert {"known", "copy"} <= {hit for _, hit in shared.card_layout.hits}
    if word == "画蛇添足":
        assert any(run.text == "chengyu" for run in runs)
        assert any(
            block.layout.lineCount() > 1 for block in shared.card_layout.painted.blocks
        )

    QTest.mouseClick(shared, Qt.MouseButton.LeftButton, pos=remove.center().toPoint())
    assert shared.model.entry() == entry and not shared.model.card().saved
    assert shared.model.card().status is WordStatus.NEW
    assert any(run.text == "Save" for run in shared.card_layout.painted.runs)
    QTest.keyClick(shown, Qt.Key.Key_Escape)
    second, point = find(shown, word, skip=first.key)
    assert second.key != first.key
    QTest.mouseClick(shown, Qt.MouseButton.LeftButton, pos=point.toPoint())
    assert shared.pinned and shared.model.entry() == entry
    assert shared.model.card().status is WordStatus.NEW
    assert any(hit == "save" for _, hit in shared.card_layout.hits)


@pytest.mark.parametrize(
    "windows", [[(Language("es"), Clause("vengo a casa"))]], indirect=True
)
def test_saved_pack_word_keeps_its_basic_chip_and_hover_has_no_actions(
    windows: CaptionWindows, memory_learning_data: Path
) -> None:
    shown, shared = window(windows), card(windows)
    learner = tools(windows)
    learner.basic["es"] = BasicDictionary(SPANISH, FakeSplit(), "es")
    settings = Settings(MemorySettingsStore({"learning": "zh"}))
    shared.model.offer = LearningOffer(settings)
    _, point = find(shown, "casa")
    QTest.mouseClick(shown, Qt.MouseButton.LeftButton, pos=point.toPoint())
    assert shared.model.card().saves_to == "es"
    (save,) = (rect for rect, hit in shared.card_layout.hits if hit == "save")
    QTest.mouseClick(shared, Qt.MouseButton.LeftButton, pos=save.center().toPoint())
    assert "es" in settings.value.learning_languages.all
    spanish, store = main.pack_learner_tools("es", memory_learning_data, learner.basic)
    try:
        learner.learn_beside(spanish)
        spanish.changed.emit("")  # the newly opened pack is ready
        labels = [run.text for run in shared.card_layout.painted.runs]
        assert "basic dictionary" in labels and "Copy" in labels
        assert labels.count("✓ Saved") == 1 and "Saved" not in labels
        QTest.keyClick(shown, Qt.Key.Key_Escape)
        mouse(shown, "move", point, held=False)
        shared._hover.timeout.emit()
        assert shared.isVisible() and not shared.pinned
        assert shared.model.card().saved and not shared.card_layout.hits
        assert any(
            run.text == "basic dictionary" for run in shared.card_layout.painted.runs
        )
    finally:
        store.close()


def test_a_drag_across_a_phrase_within_its_row_pins_the_phrase(
    windows: CaptionWindows,
) -> None:
    shown, shared = window(windows), card(windows)
    _, start = find(shown, "画")
    _, end = find(shown, "很漂亮")  # under 4: no sentence
    mouse(shown, "press", start)
    mouse(shown, "move", QPointF(end.x() + 4, end.y()))
    assert shown.canvas.selection is not None
    mouse(shown, "release", end)
    assert shown.held.text() == "画面很"
    QApplication.sendEvent(
        shown,
        QKeyEvent(
            QEvent.Type.KeyPress,
            Qt.Key.Key_C,
            Qt.KeyboardModifier.ControlModifier,
            "c",
        ),
    )
    assert QGuiApplication.clipboard().text() == "画面很"
    assert not shared.pinned

    _, word = find(shown, "电脑")
    click(shown, word)
    assert shared.pinned and shared.model.word == "电脑"


def test_esc_backspace_and_a_click_elsewhere_reach_it_without_the_focus(
    windows: CaptionWindows, keys: Keys
) -> None:
    shown, shared = window(windows), card(windows)
    _, point = find(shown, "电脑")
    click(shown, point)
    shared.do("part:0")
    assert shared.model.word == "电"
    keys.held.add("backspace")
    shared._look_at_keys()
    assert shared.model.word == "电脑"
    keys.held.add("escape")
    shared._look_at_keys()
    assert not shared.isVisible()
    click(shown, point)
    QApplication.sendEvent(
        shown,
        QKeyEvent(
            QEvent.Type.KeyPress, Qt.Key.Key_Escape, Qt.KeyboardModifier.NoModifier
        ),
    )
    assert not shared.isVisible()  # Esc while this app has the keyboard
    click(shown, point)
    elsewhere = QWidget()
    QApplication.sendEvent(
        elsewhere,
        QMouseEvent(
            QEvent.Type.MouseButtonPress,
            QPointF(5, 5),
            QPointF(-500, -500),
            Qt.MouseButton.LeftButton,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
        ),
    )
    assert not shared.isVisible()  # a click on another of this app's windows


def test_its_buttons_keep_todays_tooltips(windows: CaptionWindows) -> None:
    shown, shared = window(windows), card(windows)
    _, point = find(shown, "电脑")
    click(shown, point)
    assert shared.tip("known") == "Mark known"
    assert shared.tip("deck") == ""
    assert shared.tip("part:0") == "Look up 电"
    assert shared.tip("save") == "Save"
    assert [
        b.hit
        for b in shared.card_layout.painted.boxes
        if b.hit in ("save", "known", "copy", "deck")
    ] == [
        "save",
        "known",
        "copy",
    ]
    shared.do("known")
    assert shared.model.card().status is WordStatus.KNOWN
    assert shared.tip("known") == "Mark unknown"
    shared.do("known")
    assert shared.model.card().status is WordStatus.NEW
    assert any(run.text == "unknown" for run in shared.card_layout.painted.runs)


def test_it_closes_ten_seconds_after_the_mouse_leaves_it(
    windows: CaptionWindows,
) -> None:
    shown, shared = window(windows), card(windows)
    _, point = find(shown, "电脑")
    click(shown, point)
    assert shared._leave.isActive() and shared._leave.interval() == LEAVE_MS
    shared.enterEvent(None)  # type: ignore[arg-type]
    assert not shared._leave.isActive()
    shared.leaveEvent(QEvent(QEvent.Type.Leave))
    assert shared._leave.isActive()
    shared._leave.timeout.emit()
    assert not shared.isVisible()


def test_locked_or_hidden_closes_it(windows: CaptionWindows) -> None:
    shown, shared = window(windows), card(windows)
    _, point = find(shown, "电脑")
    click(shown, point)
    windows.set_locked(True)
    assert not shared.isVisible()
    windows.set_locked(False)
    click(shown, point)
    windows.set_hidden(True)
    assert not shared.isVisible()


def test_a_learning_action_repaints_only_the_captions_holding_its_entry(
    windows: CaptionWindows,
) -> None:
    shown, shared = window(windows), card(windows)
    marks = shown.marks
    holding = {
        line.key for line, _, _ in shown.canvas.placed if "电脑" in line.rows[0].text
    }
    others = {line.key for line, _, _ in shown.canvas.placed} - holding
    assert holding and others and set(marks._kept) >= holding | others
    _, point = find(shown, "电脑")
    click(shown, point)
    shared.do("known")
    assert shared.model.card().known
    assert not holding & set(marks._kept)  # forgotten: worked out again
    assert others <= set(marks._kept)  # kept: no other caption touched
    entry = tools(windows).lookup("电脑")[0]
    status = tools(windows).vocabulary.status(tools(windows).facts(entry)).status
    assert status is WordStatus.KNOWN
    windows.learning_changed("statuses")  # a change from elsewhere: all forgotten
    assert not marks._kept


def test_the_hovered_words_links_are_drawn_on_hover(windows: CaptionWindows) -> None:
    windows.set_look(CaptionLook(word_links=WordLinks.HOVER))
    shown = window(windows)
    shown.canvas.repaint()
    word, point = find(shown, "电脑")
    mouse(shown, "move", point, held=False)
    line = next(ln for ln, _, _ in shown.canvas.placed if ln.key == word.key)
    partners = linked_with(line, word)
    assert {line.rows[p.row].text[p.start : p.end] for p, _ in partners} == {
        "电脑",
        "computer",
    }

    def paints_partner() -> bool:
        with patch.object(
            shown.canvas._paint, "fill", wraps=shown.canvas._paint.fill
        ) as fill:
            shown.canvas.grab()
        return any(call.args[3].row != word.row for call in fill.call_args_list)

    assert paints_partner()
    tools = shown.learner
    assert tools is not None
    (entry, *_) = tools.lookup(line.rows[word.row].text[word.start : word.end])
    tools.vocabulary.set_status(entry.entry_id, WordStatus.KNOWN)
    windows.set_look(replace(shown.look, word_link_coverage=LinkChoice.PAST_KNOWN))
    _, point = find(shown, line.rows[word.row].text[word.start : word.end])
    mouse(shown, "move", point, held=False)
    assert not paints_partner()
    windows.set_look(replace(shown.look, word_link_coverage=LinkChoice.OFF))
    assert not paints_partner()

    # Hover links no longer revive the retired unfamiliar-word dots.
    assert all(
        mark[2].underlineStyle().name != "DotLine"
        for mark in shown.marks(line, word.row)
    )


def test_no_learner_no_lookup(qapp: QApplication) -> None:
    shown = CaptionWindow(
        "app", APP, CaptionWindows(None).stored.for_new(0),
        SourceLabel("Discord", "#4dd0e1"), areas=lambda: [AREA],
    )  # fmt: skip
    for update in finished_updates(10):
        shown.view.apply(update)
    shown.apply_changed(new_caption=True)
    shown.show()
    qapp.processEvents()
    shown.canvas.repaint()
    _, _, rect = shown.canvas.placed[-1]
    mouse(shown, "move", rect.center(), held=False)
    assert shown.canvas.hovered is None and shown.card is None
    shown.close()


def _contrast(a: QColor, b: QColor) -> float:
    def luminance(color: QColor) -> float:
        def channel(v: float) -> float:
            return v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4

        r, g, b_ = (channel(c) for c in (color.redF(), color.greenF(), color.blueF()))
        return 0.2126 * r + 0.7152 * g + 0.0722 * b_

    lighter, darker = sorted((luminance(a), luminance(b)), reverse=True)
    return (lighter + 0.05) / (darker + 0.05)


def test_its_text_is_never_under_12_px_and_faint_text_is_readable(
    windows: CaptionWindows,
) -> None:
    """What the UI lab's checks found: the status chips, the parts' title and the
    Backspace hint were 11 px, and the faint grey (hints, counts, the parts' title)
    was 3.6:1 on the card."""
    shown, shared = window(windows), card(windows)
    _, point = find(shown, "电脑")
    click(shown, point)
    shared.do("part:0")  # a part: Back, and its Backspace hint
    painted = shared.card_layout.painted
    assert any(run.color == QColor(FAINT) for run in painted.runs)
    sizes = [run.font.pixelSize() for run in painted.runs]
    sizes.append(shared.card_layout.chip("new", "#ffd27a").font.pixelSize())
    assert min(sizes) >= 12
    assert _contrast(QColor(FAINT), QColor(SURFACE)) >= 4.5


def test_pending_hint_does_not_clip_the_first_caption(qapp: QApplication) -> None:
    store = MemorySettingsStore({})
    windows = CaptionWindows(
        store, MIC, lambda: [AREA], keys=Keys(), learner=chinese_tools()
    )
    try:
        windows.set_captioned([("app", APP)])
        shown = windows.windows["app"]
        shown.always_shown = True  # measure both frames at rest
        shown.set_spoken_language(None)
        shown.setGeometry(480, 600, 960, 360)
        qapp.processEvents()
        assert shown.notice_foot() == 0
        assert not shown.hint_reserved

        finished = finished_updates(1)[0]
        windows.apply(live_update(finished.caption_id))
        shown.canvas.grab()
        live_top = shown.canvas.clear_top
        assert shown.notices.hint is None
        assert not shown.notice.isVisible()
        assert shown.notice_foot() == 0

        windows.apply(finished)
        shown.canvas.grab()
        assert shown.hint_reserved
        assert shown.notice.isVisible() and shown.notice.text() == word_hint()
        area = shown.notice.geometry()
        assert shown.caption_rect().contains(area)
        assert shown.canvas.placed
        assert live_top < shown.canvas.clear_top == shown.notice_foot()
        assert shown.canvas.y() + shown.canvas.clear_top > area.bottom()
    finally:
        windows.close()


def test_click_any_word_until_the_first_lookup_then_never_again(
    qapp: QApplication,
) -> None:
    """Show each hint until its action succeeds, across windows and restarts."""
    store = MemorySettingsStore({})
    tools = chinese_tools()
    first = CaptionWindows(store, MIC, lambda: [AREA], keys=Keys(), learner=tools)
    transcripts = Transcripts(first, None, learner=tools)
    first.set_captioned([("app", APP)])
    shown = first.windows["app"]
    shown.set_spoken_language(None)  # no question over the top rows
    shown.setGeometry(480, 600, 960, 360)
    qapp.processEvents()
    now = time.monotonic()
    assert shown.notices.showing(now) == (None, None)  # nothing to click yet
    assert not shown.hint_reserved
    assert shown.notice_foot() == 0
    for update in finished_updates(40):
        first.apply(update)
        transcripts.apply(update)
    assert shown.notices.showing(now) == (None, word_hint())
    assert not shown.notice.keycap.isVisible()
    assert shown.hint_reserved
    foot = shown.notice_foot()
    assert foot > 0
    shown.set_connection(Notice.RECONNECTING, None)  # the state comes first
    assert shown.notices.showing(now)[0] is Notice.RECONNECTING
    shown.set_connection(None, None)
    qapp.processEvents()
    shown.canvas.repaint()
    _, point = find(shown, "电脑")
    assert shown.notice_foot() == foot

    def caption_pixels() -> QRect:
        bounds = shown.caption_rect()
        return QRect(shown.mapToGlobal(bounds.topLeft()), bounds.size())

    pixels = caption_pixels()
    click(shown, point)  # the first lookup
    assert card(first).pinned
    assert shown.notice.text() == save_hint()
    assert shown.notice.keycap.isVisible() and shown.notice.keycap.text() == "S"
    assert shown.notice_foot() == foot
    card(first).close_card()
    mouse(shown, "move", point, held=False)
    assert shown.line_save_button.isVisible()
    QTest.mouseClick(shown.line_save_button, Qt.MouseButton.LeftButton)
    if shown.save_strip is not None and shown.save_strip.isVisible():
        shown.save_strip.save_button.click()
    assert shown.notice.text() == panel_hint()
    assert shown.notice.keycap.isVisible() and shown.notice.keycap.text() == "P"
    assert shown.notice_foot() == foot

    shown._show_band(True)
    QTest.mouseClick(shown.buttons["transcript"], Qt.MouseButton.LeftButton)
    panel = shown.findChild(SidePanel)
    assert panel is not None and panel.isVisible()
    assert shown.notices.hint is None
    assert not shown.notice.keycap.isVisible()
    assert shown.notice_foot() == 0
    assert not shown.hint_reserved
    shown.canvas.grab()
    assert shown.canvas.clear_top < foot
    assert caption_pixels() == pixels
    first.save_now()
    transcripts.close()
    first.close()

    again = CaptionWindows(store, MIC, lambda: [AREA], keys=Keys(), learner=tools)
    again.set_captioned([("app", APP)])
    assert not again.windows["app"].hint_reserved
    assert again.windows["app"].notice_foot() == 0
    for update in finished_updates(6):
        again.apply(update)
    assert again.windows["app"].notices.hint is None
    assert not again.windows["app"].hint_reserved
    again.close()


def test_no_hint_where_words_cant_be_looked_up(qapp: QApplication) -> None:
    plain = CaptionWindows(None, MIC, lambda: [AREA])  # no learning tools
    plain.set_captioned([("app", APP)])
    for update in finished_updates(3):
        plain.apply(update)
    assert plain.windows["app"].notices.showing(time.monotonic()) == (None, None)
    plain.close()


def test_the_hint_only_where_the_captions_words_can_be_looked_up(
    qapp: QApplication,
) -> None:
    """With no dictionary for the caption's language, word_hint never lies about
    clicking words, while save_hint (S) and panel_hint (P) still show on a fresh
    profile; with Chinese's dictionary open beside, word_hint shows and a click opens
    the lookup."""
    english = tools_for(EnglishDictionary(english_sample()), ENGLISH_FREQUENCY.id)
    alone = CaptionWindows(None, MIC, lambda: [AREA], keys=Keys(), learner=english)
    alone_transcripts = Transcripts(alone, None, learner=english)
    alone.set_captioned([("app", APP)])
    alone_window = alone.windows["app"]
    assert not alone_window.hint_reserved
    assert alone_window.notice_foot() == 0
    for update in finished_updates(6):  # Chinese captions
        alone.apply(update)
        alone_transcripts.apply(update)
    assert alone_window.notices.showing(time.monotonic()) == (None, save_hint())
    assert alone_window.notice.keycap.isVisible()
    assert alone_window.notice.keycap.text() == "S"
    assert alone_window.hint_reserved
    foot = alone_window.notice_foot()
    assert foot > 0
    alone_window.save_line(alone_window.view.lines[-1].key)
    assert alone_window.notices.showing(time.monotonic()) == (None, panel_hint())
    assert alone_window.notice.keycap.isVisible()
    assert alone_window.notice.keycap.text() == "P"
    assert alone_window.notice_foot() == foot
    alone.side_panel_opened()
    assert alone_window.notices.hint is None
    assert not alone_window.hint_reserved
    assert alone_window.notice_foot() == 0
    alone_transcripts.close()
    alone.close()

    english.learn_beside(chinese_tools())
    both = CaptionWindows(None, MIC, lambda: [AREA], keys=Keys(), learner=english)
    both.set_captioned([("app", APP)])
    for update in finished_updates(40):
        both.apply(update)
    shown = both.windows["app"]
    assert shown.notices.showing(time.monotonic()) == (None, word_hint())
    shown.set_spoken_language(None)  # no question over the top rows
    shown.setGeometry(480, 600, 960, 360)
    qapp.processEvents()
    shown.canvas.repaint()
    _, point = find(shown, "电脑")
    click(shown, point)
    assert card(both).pinned
    both.close()


def test_an_english_word_with_no_phonetic_shows_no_lone_dash(
    qapp: QApplication,
) -> None:
    """An English entry with no phonetic (ECDICT's are sometimes empty) showed a lone
    blue "-" where the phonetic goes. Nothing now."""
    shown = LookupCard(learner(english=True))
    shown.model.show("keep", LookupContext("Keep going"), pinned=True)
    entry = shown.model.card()
    assert entry.readings and not entry.readings[0].reading  # no phonetic
    painted = shown.card_layout.lay_out(entry, style.px(WIDTH))
    drawn = [(b.layout.text(), b.color) for b in painted.blocks]
    drawn += [(r.text, r.color) for r in painted.runs]
    assert ("-", QColor(ACCENT)) not in drawn
    assert any(text.startswith("1. ") for text, _ in drawn)  # its meaning still


def test_a_pack_becoming_ready_refreshes_the_open_card_once_in_place(
    qapp: QApplication, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    tools = learner()
    shown = LookupCard(tools)
    opened: list[bool] = []
    shown.opened.connect(lambda: opened.append(True))
    shown.pin(
        WordAt(
            "casa",
            LookupContext("Mi casa."),
            (3, 7),
            Rect(500, 800, 40, 30),
            Rect(300, 798, 800, 34),
            AREA,
            (1, 0, 3, 7),
            language="es",
        )
    )
    qapp.processEvents()
    assert shown.model.card().shows is Shows.NO_DICTIONARY
    side, row_edge = shown.above, shown.geometry().bottom()

    packs = main.PackDelivery(
        tmp_path / "packs",
        tools.basic,
        "en",
        main.pack_reader(FROM_SOURCE),
        "http://127.0.0.1:9/",
        (PUBLIC,),
    )
    _wire_pack_lookup(packs, shown)
    renders = 0
    render = shown._render

    def counted_render() -> None:
        nonlocal renders
        renders += 1
        render()

    monkeypatch.setattr(shown, "_render", counted_render)
    packs.readied.emit("de")
    assert renders == 0
    tools.basic["es"] = BasicDictionary(SPANISH, FakeSplit(), "es")
    packs.readied.emit("es")
    qapp.processEvents()

    assert renders == 1
    assert shown.model.card().shows is Shows.ENTRY
    assert shown.above is side and shown.geometry().bottom() == row_edge
    assert opened == [True]  # the refresh isn't another reported lookup
    packs.close()
    shown.close()


def test_a_ready_pack_with_no_lookup_card_does_nothing(tmp_path: Path) -> None:
    packs = main.PackDelivery(
        tmp_path / "packs",
        {},
        "en",
        main.pack_reader(FROM_SOURCE),
        "http://127.0.0.1:9/",
        (PUBLIC,),
    )
    _wire_pack_lookup(packs, None)
    packs.readied.emit("es")
    packs.close()


def test_its_own_words_are_in_the_interfaces_fonts_and_meanings_chinese_first(
    windows: CaptionWindows,
) -> None:
    """The card's buttons, chips and notes were in its Latin fonts, so in a Chinese
    interface their Chinese came from whatever face Windows found - MS UI Gothic, a
    Japanese one, in an English locale. They are in the interface's fonts (its Chinese
    face: YaHei UI, or JhengHei UI for zh_TW). Meanings hold Chinese too (an English
    word's are Chinese; "CL: 台[tai2]"): Chinese first, in the word's script."""
    shown, shared = window(windows), card(windows)
    _, point = find(shown, "电脑")
    click(shown, point)
    painted = shared.card_layout.painted
    drawn = {run.text: run.font.families() for run in painted.runs}
    drawn |= {b.layout.text(): b.layout.font().families() for b in painted.blocks}
    for own in ("unknown", "Save", "Known"):
        assert drawn[own] == style.UI_FAMILIES, own
    assert "Add to deck" not in drawn
    assert drawn["PARTS OF THIS WORD"] == style.UI_FAMILIES
    (measure,) = (t for t in drawn if t.startswith("Measure word"))
    assert drawn[measure] == style.UI_FAMILIES
    (meaning,) = (t for t in drawn if t.startswith("1. "))
    zh, hant = CJK_FAMILIES["zh"], CJK_FAMILIES["zh-hant"]  # and an OS's own
    assert drawn[meaning][: len(zh)] == list(zh)
    entry = shared.model.card()
    assert _meanings(replace(entry, traditional=True))[: len(hant)] == hant
    assert _meanings(replace(entry, language="ja")) == LATIN_FAMILIES


def test_an_english_words_chinese_meanings_are_in_a_chinese_face(
    qapp: QApplication,
) -> None:
    """An English word's meanings are ECDICT's Chinese ("left": 左边的), drawn in the
    card's Latin fonts - MS UI Gothic on Windows in an English locale, for every
    English learner who reads Chinese."""
    shown = LookupCard(learner(english=True))
    shown.model.show("left", LookupContext("Turn left here"), pinned=True)
    painted = shown.card_layout.lay_out(shown.model.card(), style.px(WIDTH))
    meanings = [b for b in painted.blocks if "左边的" in b.layout.text()]
    assert meanings
    for block in meanings:
        zh = CJK_FAMILIES["zh"]  # and an OS's own
        assert block.layout.font().families()[: len(zh)] == list(zh)
    shown.close()


@pytest.mark.parametrize("problem", [DictionaryProblem.DAMAGED])
def test_the_dictionary_out_card_says_whats_wrong_and_how_to_fix_it(
    windows: CaptionWindows,
) -> None:
    """Hovered or pinned, the card says the dictionary needs repairing and how - in
    full, at the hover card's widest."""
    shown, shared = window(windows), card(windows)
    what, fix = dictionary_out(DictionaryProblem.DAMAGED, chinese=True)
    _, point = find(shown, "电脑")
    mouse(shown, "move", point, held=False)
    shared._hover.timeout.emit()  # the mouse rested
    texts = [block.layout.text() for block in shared.card_layout.painted.blocks]
    assert what in texts and fix in texts
    assert shared.width() == style.px(HOVER_WIDTHS[1])
    click(shown, point)
    texts = [block.layout.text() for block in shared.card_layout.painted.blocks]
    assert shared.pinned and what in texts and fix in texts
    assert not shared.model.card().actions and shared.card_layout.hits == [
        (shared.card_layout.hits[0][0], "close")
    ]


def test_a_language_added_from_the_card_says_its_dictionarys_download(
    windows: CaptionWindows,
) -> None:
    """Learn it too for a language with a pack to download: the card says it's on
    Learning with its dictionary, and how big."""

    class WithAPack(LearningOffer):
        def pack_size(self, code: str) -> int:
            return 13_131_253 if code == "en" else 0

    settings = Settings(MemorySettingsStore({"learning": "zh"}))
    shown, shared = window(windows), card(windows)
    shared.model.offer = WithAPack(settings)
    _, point = find(shown, "computer")
    click(shown, point)
    shared.do("learn_too")
    texts = [block.layout.text() for block in shared.card_layout.painted.blocks]
    assert (
        "English is on your Learning page now, with its dictionary to download "
        "there (13.1 MB)." in texts
    )


def test_a_word_in_a_language_not_learned_asks_to_learn_it_too(
    windows: CaptionWindows,
) -> None:
    """A click on an English word of a Chinese learner's caption: "Learning English?"
    - Learn English too adds it to Learning's list, kept in the settings, and the card
    says where it went."""
    settings = Settings(MemorySettingsStore({"learning": "zh"}))
    shown, shared = window(windows), card(windows)
    shared.model.offer = LearningOffer(settings)
    _, point = find(shown, "computer")
    click(shown, point)
    assert shared.pinned and shared.model.card().offer == "en"
    assert [hit for _, hit in shared.card_layout.hits][-2:] == ["learn_too", "not_now"]
    assert shared.tip("not_now") == "Don't ask about this language again"
    shared.do("learn_too")
    assert settings.value.also_learning == ("en",)
    texts = [block.layout.text() for block in shared.card_layout.painted.blocks]
    assert "English is on your Learning page now." in texts
    assert "learn_too" not in [hit for _, hit in shared.card_layout.hits]
    _, point = find(shown, "电脑")  # Chinese: learned, never asked
    click(shown, point)
    assert shared.model.card().offer == ""


@pytest.mark.parametrize("text_size", (0.8, 1.0, 1.5))
@pytest.mark.parametrize("window_y", (600, 20))
def test_lookup_card_never_leaves_a_part_line_showing_over_captions(
    qapp: QApplication, text_size: float, window_y: int
) -> None:
    """A lookup card pinned over a real caption window (compact, normal or
    larger text, with room above or below) never leaves a sliced strip of a
    caption line showing above or below its edges."""
    from PySide6.QtCore import QRectF
    from tools.recorded_captions import finished
    from tools.ui_lab.lookup import JAPANESE_CAPTIONS, JAPANESE_SAMPLE

    from polyglotic_desktop.adapters.japanese_split import JapaneseSplit
    from polyglotic_desktop.core.lexicon.basic import BasicDictionary
    from polyglotic_desktop.core.listening.captions import Language
    from polyglotic_desktop.ui_next.render.caption_selection import visible_line_rects
    from polyglotic_desktop.ui_next.render.caption_surface import PAD

    tools = learner()
    tools.basic["ja"] = BasicDictionary(JAPANESE_SAMPLE, JapaneseSplit(), "ja")
    found = CaptionWindows(None, MIC, lambda: [AREA], learner=tools)
    found.set_labels({APP: SourceLabel("Discord", "#4dd0e1")}, "You")
    found.set_captioned([("lab", APP)])
    found.set_language("lab", Language("en"))
    shown = found.windows["lab"]
    at_one_moment(shown)
    for n, said in enumerate(JAPANESE_CAPTIONS * 3):
        found.apply(finished(f"ja-{n:03d}", said, language=Language("ja")))
    shown.always_shown = True
    shown.set_text_size(text_size)
    shown.setGeometry(480, window_y, 960, 360)
    shown.show()
    qapp.processEvents()
    shown.canvas.repaint()
    try:
        # Click the newest visible 勉強 (with older lines above, or room below).
        _, point = find(shown, "勉強")
        click(shown, point)
        qapp.processEvents()
        shared = card(found)
        assert shared.isVisible() and shared.pinned
        geom = shared.geometry()
        card_rect = Rect(geom.x(), geom.y(), geom.width(), geom.height())
        far = card_rect.y if shared.above else card_rect.bottom
        top = shown.canvas.clear_top
        viewport = QRectF(
            0.0,
            top,
            float(shown.canvas.width()),
            max(0.0, PAD + shown.canvas._view_height() - top),
        )
        lines = visible_line_rects(
            shown.placed(), viewport, shown.canvas.mapToGlobal(QPoint(0, 0))
        )
        sliced = [
            line
            for line in lines
            if line.x < card_rect.right
            and card_rect.x < line.right
            and line.y < far < line.bottom
        ]
        assert sliced == [], f"card {card_rect} sliced lines {sliced}"
    finally:
        found.close()
