"""Caption Side panel entry points, positioning, and source routing."""

import sys
from collections.abc import Callable, Iterator
from contextlib import closing
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from statistics import median
from time import perf_counter
from unittest.mock import patch

import pytest
from PySide6.QtCore import QEvent, QPoint, QRect, Qt
from PySide6.QtGui import QCursor
from PySide6.QtTest import QSignalSpy, QTest
from PySide6.QtWidgets import QApplication, QMainWindow, QScrollBar, QToolTip, QWidget
from tests.ui.fakes import MemorySettingsStore, chinese_tools
from tests.ui_next.capture import assert_png_capture
from tests.ui_next.made_up import OTHER_APP, finished_updates
from tools.pytest_budgets_not_judged import budgets_not_judged
from tools.recorded_captions import APP, MIC

from polyglotic_desktop.core.learning.lookups import LookupContext
from polyglotic_desktop.core.listening.captions import (
    MANDARIN,
    CaptionKind,
    CaptionUpdate,
    Clause,
)
from polyglotic_desktop.core.listening.sources import SourceLabel
from polyglotic_desktop.core.shared import Level
from polyglotic_desktop.ui_next.caption_windows import CaptionWindows
from polyglotic_desktop.ui_next.kit.above_all import CaptionTopLevel
from polyglotic_desktop.ui_next.panel_cards import PanelWordRow
from polyglotic_desktop.ui_next.side_panel import SidePanel
from polyglotic_desktop.ui_next.side_panels import PANEL_WIDTH_KEY
from polyglotic_desktop.ui_next.transcripts import Transcripts
from polyglotic_desktop.ui_next.views.placement import Rect

AREA = Rect(0, 0, 1920, 1040)
LEFT, RIGHT = "browser", "video"
_BACK_KEY = (
    (Qt.Key.Key_BracketLeft, Qt.KeyboardModifier.MetaModifier)
    if sys.platform == "darwin"
    else (Qt.Key.Key_Left, Qt.KeyboardModifier.AltModifier)
)


class Session:
    def __init__(
        self, qapp: QApplication, *, clock: Callable[[], datetime] | None = None
    ) -> None:
        self.qapp = qapp
        self.learner = chinese_tools()
        self.windows = CaptionWindows(None, MIC, lambda: [AREA], learner=self.learner)
        self.windows.set_labels(
            {
                APP: SourceLabel("Browser", "#6acbe9"),
                OTHER_APP: SourceLabel("Video", "#c98ad8"),
                MIC: SourceLabel("You", "#9ed783"),
            },
            "You",
        )
        self.finished: list[CaptionUpdate] = []
        self.transcripts = Transcripts(
            self.windows,
            None,
            learner=self.learner,
            clock=clock,
            finished_caption=self.finished.append,
        )
        self.learner.changed.connect(self.transcripts.learning_changed)
        self.windows.set_captioned([(LEFT, APP), (RIGHT, OTHER_APP)])
        self.left = self.windows.windows[LEFT]
        self.right = self.windows.windows[RIGHT]

    def close(self) -> None:
        self.transcripts.close()
        self.windows.close()
        QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)

    def feed(self, *updates: CaptionUpdate) -> None:
        for update in updates:
            self.windows.apply(update)
            self.transcripts.apply(update)

    def open(self) -> SidePanel:
        self.left._show_band(True)
        QTest.mouseClick(self.left.buttons["transcript"], Qt.MouseButton.LeftButton)
        self.qapp.processEvents()
        host = self.left.host or self.left
        panel = host.findChild(SidePanel)
        assert panel is not None and panel.isVisible()
        return panel


@pytest.fixture
def session(qapp: QApplication) -> Iterator[Session]:
    made = Session(qapp)
    try:
        yield made
    finally:
        made.close()


@pytest.mark.filterwarnings("error::RuntimeWarning")
def test_lookup_connection_survives_session_reset_and_ends_on_close(
    session: Session,
) -> None:
    panel = session.open()
    card = session.windows.card
    assert card is not None
    with patch.object(panel, "word_looked_up", wraps=panel.word_looked_up) as notify:
        card.word_looked_up.emit("first")
        notify.assert_called_once_with()
        session.transcripts.reset_session()
        notify.reset_mock()
        card.word_looked_up.emit("first")
        notify.assert_called_once_with()

    panels = session.transcripts.side_panels
    panels.close()
    card.word_looked_up.emit("later")
    assert not panels._looked_up
    panels.close()


@pytest.mark.filterwarnings("error::RuntimeWarning")
def test_panels_disconnect_the_original_card_when_detached(session: Session) -> None:
    card = session.windows.card
    assert card is not None
    session.windows.card = None
    try:
        panels = session.transcripts.side_panels
        panels.close()
        card.word_looked_up.emit("later")
        assert not panels._looked_up
    finally:
        session.windows.card = card


@pytest.mark.filterwarnings("error::RuntimeWarning")
def test_panels_close_after_destroyed_card(session: Session) -> None:
    card = session.windows.card
    assert card is not None
    session.windows.close()
    session.windows.card = None
    card.deleteLater()
    QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    session.transcripts.side_panels.close()


def test_streaming_panel_updates_in_place_and_only_finished_lines_can_be_saved(
    session: Session,
) -> None:
    from polyglotic_desktop.ui_next.kit.line_actions import LineActionKey

    panel = session.open()
    panel.tabs["transcript"].click()
    canvas = panel.canvas
    draft = replace(finished_updates(1)[0], kind=CaptionKind.LIVE)
    keys = []
    for text in ("Draft", "Draft longer"):
        session.feed(replace(draft, clauses=(Clause(text),)))
        session.qapp.processEvents()
        with patch.object(canvas.engine, "paint", wraps=canvas.engine.paint) as paint:
            canvas.grab()
        (line,) = panel.model.lines
        assert line.live and line.rows[0].text.startswith(text)
        assert paint.call_args.args[1] is line
        assert 0 < paint.call_args.args[4].live_alpha < 1
        keys.append(line.key)
        assert not session.finished
        assert canvas.sentence_save_state(line.key) is None
        assert not canvas._actions.toggle_sentence_save(line.key)
        assert not canvas.line_menu(line).actions()
        QTest.mouseMove(canvas, canvas.placed[-1][1].center().toPoint())
        assert canvas.hovered_line == line.key
        assert canvas._actions.pill is None or not canvas._actions.pill.isVisible()
        QTest.keyClick(canvas, Qt.Key.Key_E)
        assert canvas.editing is not None and canvas.editing.editor is None
        panel.search.setText("Draft")
        assert not panel.model.lines
        panel.search.clear()
    panel.tabs["saved"].click()
    assert not panel.saved_cards
    panel.tabs["transcript"].click()
    finished = replace(draft, kind=CaptionKind.FINISHED)
    session.feed(finished)
    session.qapp.processEvents()
    canvas.repaint()
    (line,) = panel.model.lines
    assert not line.live and keys == [line.key, line.key]
    assert session.finished == [finished]
    assert canvas.sentence_save_state(line.key) is False
    visible = canvas.placed[-1][1].toRect().intersected(canvas.rect())
    assert not visible.isEmpty()
    QTest.mouseMove(canvas, visible.center())
    assert canvas.hovered_line == line.key
    assert canvas._actions.pill is not None and canvas._actions.pill.isVisible()
    canvas._actions.pill.buttons[LineActionKey.SAVE].click()
    session.qapp.processEvents()
    assert canvas.is_bookmarked(line)


def test_hover_pill_shows_even_if_placed_still_holds_stale_live_line(
    session: Session,
) -> None:
    panel = session.open()
    panel.tabs["transcript"].click()
    canvas = panel.canvas
    draft = replace(finished_updates(1)[0], kind=CaptionKind.LIVE)
    session.feed(replace(draft, clauses=(Clause("Draft"),)))
    session.qapp.processEvents()
    canvas.grab()
    (live_line,) = panel.model.lines
    assert live_line.live
    rect = canvas.placed[-1][1]
    QTest.mouseMove(canvas, rect.center().toPoint())
    assert canvas.hovered_line == live_line.key
    assert canvas._actions.pill is None or not canvas._actions.pill.isVisible()

    # Simulate the line finishing in model while canvas.placed still holds the
    # prior draft snapshot (e.g. an intermediate partial repaint returned early).
    session.feed(replace(draft, kind=CaptionKind.FINISHED))
    canvas.placed = [(live_line, rect)]
    QTest.mouseMove(canvas, rect.center().toPoint())
    assert canvas._actions.pill is not None and canvas._actions.pill.isVisible()


def caption_pixels(host: CaptionTopLevel) -> QRect:
    local = host.caption_rect()
    return QRect(host.mapToGlobal(local.topLeft()), local.size())


def _wheel(
    viewport: QWidget,
    angle: int,
    pixels: int = 0,
    phase: Qt.ScrollPhase = Qt.ScrollPhase.NoScrollPhase,
) -> None:
    # Deliver through the native window so Qt hit-tests the row under the
    # pointer and propagates an ignored wheel up its actual parent chain.
    host = viewport.window()
    handle = host.windowHandle()
    assert handle is not None and viewport.isVisible()
    pos = viewport.mapTo(host, viewport.rect().center())
    # The caption canvas is mouse-transparent. Its host takes the wheel.
    target = host.childAt(pos) or host
    if viewport.testAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents):
        assert target is host
    else:
        assert target is viewport or viewport.isAncestorOf(target)
    QTest.wheelEvent(handle, pos, QPoint(0, angle), QPoint(0, pixels), phase=phase)
    QApplication.processEvents()


@pytest.fixture
def docked(session: Session) -> SidePanel:
    session.windows.separate()
    session.left.setGeometry(500, 300, 640, 320)
    session.learner.vocabulary.set_level(Level("hsk-2025", 0))
    words = (
        "电脑",
        "研究",
        "足球",
        "满足",
        "生命",
        "起源",
        "这个",
        "个人",
        "游戏",
        "北京",
    )
    for update, word in zip(finished_updates(len(words)), words, strict=True):
        session.feed(
            replace(
                update,
                clauses=(Clause(word + "。", {}),),
                language=MANDARIN,
                languages_heard=(MANDARIN,),
            )
        )
        session.left._set_hovered_line(session.left.view.lines[-1].key)
        QTest.keyClick(session.left, Qt.Key.Key_S)
    panel = session.open()
    assert panel.parentWidget() is session.left
    return panel


def _panel_list(panel: SidePanel, tab: str) -> tuple[QWidget, QScrollBar]:
    panel.tabs[tab].click()
    QApplication.processEvents()
    if tab == "transcript":
        return panel.canvas, panel.canvas.bar
    area = panel.words if tab == "words" else panel.saved_view.scroll_area
    return area.viewport(), area.verticalScrollBar()


@pytest.mark.parametrize("tab", ["words", "saved", "transcript"])
@pytest.mark.parametrize("direction", [1, -1], ids=["top", "bottom"])
@pytest.mark.parametrize("gesture", ["wheel", "trackpad"])
def test_docked_panel_wheel_stays_in_list(
    session: Session, docked: SidePanel, tab: str, direction: int, gesture: str
) -> None:
    viewport, bar = _panel_list(docked, tab)
    assert bar.maximum() > bar.minimum()
    edge = bar.minimum() if direction > 0 else bar.maximum()
    bar.setValue(edge)
    session.qapp.processEvents()
    scroll = session.left.view.scroll
    # At the bottom a leak would be invisible if captions were already live.
    if direction < 0:
        _wheel(session.left.canvas, 240)
    before = scroll.anchor, scroll.following
    assert scroll.following == (direction > 0)
    phases = Qt.ScrollPhase
    events = (
        [(120, 0, phases.NoScrollPhase)] * 2
        if gesture == "wheel"
        else [
            (0, 1, phases.ScrollBegin),
            (0, 16, phases.ScrollUpdate),
            (60, 16, phases.ScrollUpdate),
            (30, 8, phases.ScrollMomentum),
            (15, 1, phases.ScrollEnd),
        ]
    )
    for angle, pixels, phase in events:
        _wheel(viewport, angle * direction, pixels * direction, phase)
        assert bar.value() == edge
        assert (scroll.anchor, scroll.following) == before, phase


def test_caption_wheel_outside_panel(session: Session, docked: SidePanel) -> None:
    scroll = session.left.view.scroll
    for tab in ("words", "saved", "transcript"):
        viewport, bar = _panel_list(docked, tab)
        bar.setValue(bar.maximum())
        session.qapp.processEvents()
        _wheel(viewport, 120)
        assert bar.value() < bar.maximum(), tab
        assert scroll.following
        assert_png_capture(session.left)
    _wheel(session.left.canvas, 120)
    assert scroll.anchor is not None and not scroll.following
    first = scroll.anchor
    _wheel(session.left.canvas, 60, 16, Qt.ScrollPhase.ScrollUpdate)
    _wheel(session.left.canvas, 15, 1, Qt.ScrollPhase.ScrollEnd)
    assert scroll.anchor is not None and scroll.anchor != first


@pytest.mark.parametrize("joined", [False, True])
def test_the_bar_opens_one_panel_and_keeps_caption_pixels(
    session: Session, joined: bool
) -> None:
    if not joined:
        session.windows.separate()
    host = session.left.host or session.left
    host.move(900, 700)
    session.qapp.processEvents()
    before = caption_pixels(host)
    canvas = session.left.canvas
    pixels = QRect(canvas.mapToGlobal(QPoint()), canvas.size())

    panel = session.open()
    assert panel.parentWidget() is host and panel.window() is host
    assert caption_pixels(host) == before
    assert QRect(canvas.mapToGlobal(QPoint()), canvas.size()) == pixels
    assert not QRect(panel.mapToGlobal(QPoint()), panel.size()).intersects(before)
    assert panel.width() >= 320
    assert panel.tabs["saved"].isChecked()

    clicked = QSignalSpy(session.windows.saved_sentences_wanted)
    QTest.mouseClick(session.left.buttons["saved_sentences"], Qt.MouseButton.LeftButton)
    assert clicked.count() == 1
    if joined:
        session.right.controls["transcript"].trigger()
    else:
        session.left.controls["transcript"].trigger()
    assert panel.isHidden()
    assert caption_pixels(host) == before


def test_saved_count_reveal_and_wrapping_saved_steps_use_live_lines(
    session: Session,
) -> None:
    first, second, third = finished_updates(3)
    session.feed(first, second, third)
    line1, _, line3 = session.left.view.lines
    for line in (line1, line3):
        session.left._set_hovered_line(line.key)
        QTest.keyClick(session.left, Qt.Key.Key_S)
    assert session.left.buttons["transcript"].text() == "2"

    panel = session.open()
    assert [line.caption_id for line in panel.canvas.lines] == [
        first.caption_id,
        third.caption_id,
    ]
    panel.reveal_button.click()
    assert panel.tabs["transcript"].isChecked()
    assert panel.canvas.focused_line == panel.model.lines[-1].key
    assert panel.back.isVisible()
    panel.next.click()
    assert panel.canvas.focused_line == panel.model.lines[0].key
    panel.previous.click()
    assert panel.canvas.focused_line == panel.model.lines[-1].key
    panel.back.click()
    assert panel.tabs["saved"].isChecked()

    session.left._set_hovered_line(line1.key)
    QTest.keyClick(session.left, Qt.Key.Key_T)
    assert panel.tabs["transcript"].isChecked()
    assert panel.canvas.focused_line == panel.model.lines[0].key
    panel.live.click()
    assert panel.model.scroll.following
    assert panel.canvas.focused_line is None


def test_joined_filter_shares_order_and_includes_the_enabled_mic(
    qapp: QApplication,
) -> None:
    now = datetime(2026, 12, 14, tzinfo=UTC)
    with closing(Session(qapp, clock=lambda: now)) as session:
        session.left.set_show_mic(True)
        first, last = finished_updates(2)
        other = finished_updates(1, OTHER_APP)[0]
        own = finished_updates(1, MIC)[0]
        for update in (first, other, own, last):
            now += timedelta(seconds=1)
            session.feed(update)
        panel = session.open()
        assert [chip.accessibleName() for chip in panel.source_chips.values()] == [
            "All",
            "Browser",
            "Video",
            "You",
        ]
        panel.tabs["transcript"].click()
        assert [line.caption_id for line in panel.canvas.lines] == [
            first.caption_id,
            other.caption_id,
            own.caption_id,
            last.caption_id,
        ]
        assert [line.label for line in panel.canvas.lines] == [
            "Browser",
            "Video",
            "You",
            "Browser",
        ]
        panel.source_chips[OTHER_APP].click()
        assert [line.caption_id for line in panel.canvas.lines] == [other.caption_id]
        panel.tabs["saved"].click()
        panel.tabs["words"].click()
        panel.tabs["transcript"].click()
        assert panel.source_chips[OTHER_APP].isChecked()
        assert [line.caption_id for line in panel.canvas.lines] == [other.caption_id]
        session.left.set_show_mic(False)
        assert MIC not in panel.source_chips


def test_live_reveal_across_sources_keeps_the_requested_line(
    qapp: QApplication,
) -> None:
    now = datetime(2026, 12, 14, tzinfo=UTC)
    with closing(Session(qapp, clock=lambda: now)) as session:
        first = finished_updates(1)[0]
        second = finished_updates(1, OTHER_APP)[0]
        for update in (first, second):
            now += timedelta(seconds=1)
            session.feed(update)
        panel = session.open()
        panel.source_chips[OTHER_APP].click()
        (line,) = session.left.view.lines
        session.left._set_hovered_line(line.key)
        QTest.keyClick(session.left, Qt.Key.Key_T)

        assert panel.source_chips[APP].isChecked()
        assert panel.tabs["transcript"].isChecked()
        (revealed,) = panel.canvas.lines
        assert revealed.caption_id == first.caption_id
        assert panel.canvas.focused_line == revealed.key


def test_panel_resize_keeps_caption_pixels_and_remembers_width(
    session: Session,
) -> None:
    host = session.left.host or session.left
    host.setGeometry(40, 580, 760, 300)
    position = caption_pixels(host)
    panel = session.open()
    grip = panel.resize_grip
    start = grip.rect().center()
    width = panel.width()
    QTest.mousePress(grip, Qt.MouseButton.LeftButton, pos=start)
    QTest.mouseMove(grip, start + QPoint(60, 0))
    QTest.mouseRelease(grip, Qt.MouseButton.LeftButton)
    assert panel.width() == width + 60
    assert caption_pixels(host) == position
    session.left.controls["transcript"].trigger()
    assert session.open().width() == width + 60


def test_p_targets_pointer_then_last_used_and_leaves_find_editable(
    session: Session,
) -> None:
    session.windows.separate()
    left, right = session.left, session.right
    left.move(20, 60)
    right.move(940, 60)
    session.qapp.processEvents()
    pointer = QCursor.pos()
    try:
        QCursor.setPos(right.mapToGlobal(right.caption_rect().center()))
        QTest.keyClick(left, Qt.Key.Key_P)
        panel = right.findChild(SidePanel)
        assert panel is not None and panel.isVisible()
        unused = left.findChild(SidePanel)
        assert unused is None or unused.isHidden()
        QCursor.setPos(0, 0)
        QTest.keyClick(left, Qt.Key.Key_P)
        assert panel.isHidden()
        QTest.keyClick(left, Qt.Key.Key_P)
        assert panel.isVisible()
        panel.tabs["transcript"].click()
        right.activateWindow()
        panel.search.setFocus()
        QTest.keyClicks(panel.search, "p")
        assert panel.search.text() == "p"
        assert panel.isVisible()
    finally:
        QCursor.setPos(pointer)


def test_words_lists_spoken_words_and_steps_to_each_occurrence(
    session: Session,
) -> None:
    session.learner.vocabulary.set_level(Level("hsk-2025", 0))
    first, second = [
        replace(
            update,
            clauses=(Clause("电脑。", {}),),
            language=MANDARIN,
            languages_heard=(MANDARIN,),
        )
        for update in finished_updates(2)
    ]
    session.feed(first, second)
    panel = session.open()
    QTest.mouseClick(panel.tabs["words"], Qt.MouseButton.LeftButton)
    assert panel.words.count() == 1
    row = panel.words.itemWidget(panel.words.item(0))
    assert isinstance(row, PanelWordRow)
    assert row.headword_label.text() == "电脑"
    assert row.count_label.text() == "· 2"
    QTest.mouseClick(panel.reveal_button, Qt.MouseButton.LeftButton)
    assert panel.tabs["transcript"].isChecked()
    assert panel.canvas.focused_line == panel.model.lines[0].key
    assert panel.model.lines[0].caption_id == first.caption_id
    QTest.mouseClick(panel.next, Qt.MouseButton.LeftButton)
    assert panel.canvas.focused_line == panel.model.lines[1].key
    assert panel.model.lines[1].caption_id == second.caption_id
    QTest.mouseClick(panel.previous, Qt.MouseButton.LeftButton)
    assert panel.canvas.focused_line == panel.model.lines[0].key
    QTest.mouseClick(panel.back, Qt.MouseButton.LeftButton)
    assert panel.tabs["words"].isChecked()


def test_saved_word_appears_and_counts_only_in_its_session(session: Session) -> None:
    session.windows.separate()
    sentence = "我的电脑"
    update = replace(
        finished_updates(1)[0],
        clauses=(Clause(sentence, {}),),
        language=MANDARIN,
        languages_heard=(MANDARIN,),
    )
    session.feed(update)
    session.qapp.processEvents()
    entry = session.learner.lookup("电脑", MANDARIN)[0]
    session.learner.vocabulary._clock = lambda: datetime.now(UTC)
    session.learner.vocabulary.save(
        entry.entry_id,
        entry.headword,
        entry.traditional,
        entry.reading,
        "computer",
        LookupContext(sentence),
    )
    session.qapp.processEvents()
    assert session.left.buttons["transcript"].text() == "1"
    assert session.right.buttons["transcript"].text() == ""
    panel = session.open()
    assert len(panel.saved_cards) == 1
    assert panel.saved_cards[0].saved_word is not None
    assert panel.saved_cards[0].saved_word.headword == "电脑"
    panel.reveal_button.click()
    assert panel.tabs["transcript"].isChecked()
    assert panel.canvas.focused_line == panel.model.lines[0].key
    assert panel.model.lines[0].caption_id == update.caption_id


@pytest.mark.timing
def test_panel_budgets_and_captures(session: Session) -> None:
    session.left.set_show_mic(True)
    session.feed(
        *finished_updates(60),
        *finished_updates(60, OTHER_APP),
        *finished_updates(20, MIC),
    )
    host = session.left.host or session.left
    host.setGeometry(40, 580, 760, 300)
    for line in session.left.view.lines[-3:-1]:
        session.left._set_hovered_line(line.key)
        QTest.keyClick(session.left, Qt.Key.Key_S)
    session.left._show_band(True)
    session.qapp.processEvents()
    assert_png_capture(host)
    before = caption_pixels(host)
    start = perf_counter()
    panel = session.open()
    panel.repaint()
    cold = (perf_counter() - start) * 1000
    drift = (caption_pixels(host).topLeft() - before.topLeft()).manhattanLength()
    assert_png_capture(host)
    panel.tabs["words"].click()
    assert_png_capture(host)
    panel.tabs["transcript"].click()
    assert_png_capture(host)
    panel.select_source(OTHER_APP)
    assert_png_capture(host)
    panel.select_source(None)

    opens, reveals = [], []
    for _ in range(5):
        session.left.controls["transcript"].trigger()
        session.qapp.processEvents()
        start = perf_counter()
        session.left.controls["transcript"].trigger()
        panel.repaint()
        session.qapp.processEvents()
        opens.append((perf_counter() - start) * 1000)
        line = session.left.view.lines[-2]
        session.left._set_hovered_line(line.key)
        start = perf_counter()
        QTest.keyClick(session.left, Qt.Key.Key_T)
        panel.canvas.repaint()
        session.qapp.processEvents()
        reveals.append((perf_counter() - start) * 1000)
    assert_png_capture(host)

    filters = {}
    for tab in ("saved", "words", "transcript"):
        panel.tabs[tab].click()
        session.qapp.processEvents()
        body = panel.body.currentWidget()
        assert body is not None
        elapsed = []
        for _ in range(5):
            start = perf_counter()
            panel.select_source(APP)
            body.repaint()
            session.qapp.processEvents()
            elapsed.append((perf_counter() - start) * 1000)
            panel.select_source(None)
        filters[tab] = median(elapsed)
    filter_times = " ".join(f"{tab}={ms:.2f}ms" for tab, ms in filters.items())
    print(
        f"2891: drift={drift}px cold={cold:.2f}ms open={median(opens):.2f}ms "
        f"reveal={median(reveals):.2f}ms filter {filter_times}"
    )
    assert drift == 0
    if not budgets_not_judged():
        assert cold <= 30
        assert median(opens) <= 30
        assert median(reveals) <= 50
        assert max(filters.values()) <= 16


def test_sources_combo_keeps_drop_inside_and_saved_starts_at_top(
    session: Session,
) -> None:
    first, second = finished_updates(2)
    session.feed(first, second)
    line = session.left.view.lines[0]
    session.left._set_hovered_line(line.key)
    QTest.keyClick(session.left, Qt.Key.Key_S)
    panel = session.open()
    panel.grab()

    assert panel.source_bar.isVisible()
    for chip in panel.source_chips.values():
        assert chip.geometry().right() < panel.source_bar.width()
    assert panel.saved_view.scroll_area.horizontalScrollBarPolicy() == (
        Qt.ScrollBarPolicy.ScrollBarAlwaysOff
    )
    assert panel.canvas.saved_only
    assert len(panel.saved_cards) == 1
    assert panel.saved_cards[0].geometry().top() == 0


@pytest.mark.row(40)
def test_side_panel_icon_buttons_carry_keys_and_show_tooltips_on_keyboard_focus(
    session: Session,
) -> None:
    """Side panel icon buttons (Close, Previous, Next) name their keys and show beside
    tooltips on keyboard focus."""
    session.feed(*finished_updates(2))
    panel = session.open()
    host = session.left.host or session.left
    host.move(200, 200)
    host.activateWindow()
    session.qapp.processEvents()
    try:
        assert panel.close_button.toolTip() == "Close side panel (P)"
        panel.tabs["transcript"].click()
        session.qapp.processEvents()
        assert panel.previous.toolTip() == "Previous saved line ([)"
        assert panel.next.toolTip() == "Next saved line (])"

        panel.close_button.setFocus(Qt.FocusReason.TabFocusReason)
        session.qapp.processEvents()
        assert QToolTip.isVisible()
        assert QToolTip.text() == "Close side panel (P)"
        tip = next(
            (
                w
                for w in QApplication.topLevelWidgets()
                if w.isVisible() and w.inherits("QTipLabel")
            ),
            None,
        )
        assert tip is not None
        btn_rect = QRect(
            panel.close_button.mapToGlobal(QPoint()), panel.close_button.size()
        )
        tip_rect = tip.frameGeometry()
        assert tip_rect.left() > btn_rect.right() or tip_rect.right() < btn_rect.left()

        panel.search.setFocus()
        session.qapp.processEvents()
        assert not QToolTip.isVisible()

        panel.tabs["words"].click()
        session.qapp.processEvents()
        assert panel.previous.toolTip() == "Previous occurrence ([)"
        assert panel.next.toolTip() == "Next occurrence (])"
    finally:
        QToolTip.hideText()


def test_side_panels_installs_app_event_filter_only_while_a_host_is_open(
    qapp: QApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    """SidePanels must not intercept every QEvent during startup before any caption
    window or Study page exists."""
    from tests.ui.wiring_snapshot import track_filters

    filters = track_filters(monkeypatch)
    windows = CaptionWindows(None, MIC, lambda: [AREA])
    transcripts = Transcripts(windows, None)
    try:
        assert transcripts.side_panels not in filters[qapp]
        windows.set_captioned([(LEFT, APP)])
        transcripts.follow()
        assert transcripts.side_panels in filters[qapp]
        windows.set_captioned([])
        transcripts.follow()
        assert transcripts.side_panels not in filters[qapp]
    finally:
        transcripts.close()
        windows.close()


@pytest.mark.row(6, 92)
def test_row6_saved_tab_shows_counts_themed_cards_popout_and_persists_width(
    qapp: QApplication,
) -> None:
    store = MemorySettingsStore({})
    learner = chinese_tools()
    learner.vocabulary.set_level(Level("hsk-2025", 0))
    windows = CaptionWindows(store, MIC, lambda: [AREA], learner=learner)
    windows.set_labels({APP: SourceLabel("Browser", "#6acbe9")}, "You")
    transcripts = Transcripts(windows, store, learner=learner)
    learner.changed.connect(transcripts.learning_changed)
    windows.set_captioned([(LEFT, APP)])
    left = windows.windows[LEFT]
    try:
        update = replace(
            finished_updates(1)[0],
            clauses=(Clause("我的电脑。", {}),),
            language=MANDARIN,
            languages_heard=(MANDARIN,),
        )
        windows.apply(update)
        transcripts.apply(update)
        line = left.view.lines[0]
        left._set_hovered_line(line.key)
        QTest.keyClick(left, Qt.Key.Key_S)
        qapp.processEvents()

        left.controls["transcript"].trigger()
        qapp.processEvents()
        panel = left.findChild(SidePanel)
        assert panel is not None and panel.isVisible()
        assert panel.tabs["saved"].text() == "Saved (1)"
        assert panel.tabs["words"].text().startswith("Words (")
        assert len(panel.saved_cards) == 1
        card = panel.saved_cards[0]
        assert card.source_dot is not None and card.source_dot.color == "#6acbe9"
        assert card.source_name is not None and card.source_name.text() == "Browser"
        assert card.language_tag is not None
        assert card.reveal_button.toolTip() == "Show in transcript (T)"
        assert card.edit_button is not None
        assert panel.popout_button.isVisible()
        assert panel.popout_button.toolTip() == "Open in Polyglotic (O)"

        popout_spy = QSignalSpy(transcripts.side_panels.study_wanted)
        panel.popout_button.click()
        assert popout_spy.count() == 1

        card.edit_button.click()
        assert card.edit_original is not None
        card.edit_original.setText("我的新电脑。")
        QTest.keyClick(card.edit_original, Qt.Key.Key_Return)
        qapp.processEvents()
        assert panel.saved_cards[0].original_label.text() == "我的新电脑。"
        assert panel.saved_cards[0].edited_label.isVisible()

        left.setGeometry(40, 580, 760, 300)
        grip = panel.resize_grip
        start = grip.rect().center()
        QTest.mousePress(grip, Qt.MouseButton.LeftButton, pos=start)
        QTest.mouseMove(grip, start + QPoint(50, 0))
        QTest.mouseRelease(grip, Qt.MouseButton.LeftButton)
        qapp.processEvents()
        expected_width = panel.width()
        assert store.values.get(PANEL_WIDTH_KEY) == expected_width
    finally:
        transcripts.close()
        windows.close()
        QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)

    reopened_windows = CaptionWindows(store, MIC, lambda: [AREA], learner=learner)
    reopened_windows.set_labels({APP: SourceLabel("Browser", "#6acbe9")}, "You")
    reopened_transcripts = Transcripts(reopened_windows, store, learner=learner)
    reopened_windows.set_captioned([(LEFT, APP)])
    try:
        reopened_left = reopened_windows.windows[LEFT]
        reopened_left.setGeometry(40, 580, 760, 300)
        reopened_left.controls["transcript"].trigger()
        qapp.processEvents()
        reopened_panel = reopened_left.findChild(SidePanel)
        assert reopened_panel is not None
        assert reopened_panel.width() == expected_width
    finally:
        reopened_transcripts.close()
        reopened_windows.close()
        QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)


@pytest.mark.row(7)
def test_row7_empty_saved_hint_tracks_active_local_keys(session: Session) -> None:
    panel = session.open()
    assert "press S" in panel.saved_view.empty.text()
    assert "press S" in panel.canvas._paint.empty_text()

    session.windows.local_keys.follow({}, {"save": "b"}, True)
    panel.refresh()
    assert "press B" in panel.saved_view.empty.text()
    assert "press B" in panel.canvas._paint.empty_text()

    session.windows.local_keys.follow({}, {"save": ""}, True)
    panel.refresh()
    assert "click Save" in panel.saved_view.empty.text()
    assert "click Save" in panel.canvas._paint.empty_text()


@pytest.mark.row(8)
def test_row8_words_tab_expands_meaning_inline_saves_and_prioritises_looked_up(
    session: Session,
) -> None:
    session.learner.vocabulary.set_level(Level("hsk-2025", 0))
    session.learner.vocabulary._clock = lambda: datetime.now(UTC)
    entries = {
        word: session.learner.lookup(word, MANDARIN)[0] for word in ("电脑", "研究")
    }
    first, second, third = [
        replace(
            update,
            clauses=(Clause(text, {}),),
            language=MANDARIN,
            languages_heard=(MANDARIN,),
        )
        for update, text in zip(
            finished_updates(3), ("电脑。", "电脑。", "研究。"), strict=True
        )
    ]
    session.feed(first, second, third)
    panel = session.open()
    panel.tabs["words"].click()
    session.qapp.processEvents()

    assert panel.words.count() == 2
    first_row = panel.words.itemWidget(panel.words.item(0))
    assert isinstance(first_row, PanelWordRow)
    assert first_row.headword_label.text() == "电脑"
    assert first_row.reading_label is not None and first_row.reading_label.text()

    # Opening a lookup for 研究 promotes it above the more-frequent 电脑.
    assert session.windows.card is not None
    session.windows.card.word_looked_up.emit(entries["研究"].entry_id)
    panel.refresh()
    session.qapp.processEvents()

    top_row = panel.words.itemWidget(panel.words.item(0))
    assert isinstance(top_row, PanelWordRow)
    assert top_row.headword_label.text() == "研究"
    assert top_row.looked_up_label is not None and top_row.looked_up_label.isVisible()
    assert not top_row.expanded

    QTest.mouseClick(top_row, Qt.MouseButton.LeftButton)
    session.qapp.processEvents()
    assert top_row.expanded
    assert top_row.details.isVisible()
    assert top_row.save_button.isVisible() and top_row.save_button.text() == "Save"

    top_row.save_button.click()
    session.qapp.processEvents()
    assert session.learner.vocabulary.saved_word(entries["研究"].entry_id) is not None
    assert panel.tabs["saved"].text() == "Saved (1)"


@pytest.mark.row(10)
def test_row10_scrolled_transcript_live_pill_counts_new_lines_and_fits_narrow_width(
    session: Session,
) -> None:
    updates = finished_updates(28)
    session.feed(*updates[:25])
    panel = session.open()
    panel.tabs["transcript"].click()
    session.qapp.processEvents()
    assert not panel.live.isVisible()

    panel.canvas.scroll_by(400)
    session.qapp.processEvents()
    assert panel.live.isVisible()
    assert panel.live.words.text() == "Back to live"

    anchor = panel.model.scroll.anchor
    for n in range(12):
        session.feed(
            replace(updates[25], kind=CaptionKind.LIVE, clauses=(Clause(f"Draft {n}"),))
        )
        session.qapp.processEvents()
        assert panel.model.scroll.anchor == anchor
        assert panel.live.words.text() == "Back to live"
    session.feed(*updates[25:])
    panel.refresh()
    session.qapp.processEvents()
    assert panel.live.words.text() == "Back to live · 3 new"

    panel.set_live_keys("Space")
    panel.resize(200, panel.height())
    session.qapp.processEvents()
    assert panel.live.width() <= panel.width()

    panel.live.click()
    session.qapp.processEvents()
    assert panel.model.scroll.following
    assert not panel.live.isVisible()


@pytest.mark.row(11)
def test_row11_reveal_anchors_one_third_marks_scrollbar_counts_saved_and_handles_t_and_alt_left(
    session: Session,
) -> None:
    updates = finished_updates(24)
    session.feed(*updates)
    for index in (4, 14):
        line = session.left.view.lines[index]
        session.left._set_hovered_line(line.key)
        QTest.keyClick(session.left, Qt.Key.Key_S)
    panel = session.open()
    panel.grab()

    QTest.keyClick(panel, Qt.Key.Key_T)
    session.qapp.processEvents()
    assert panel.tabs["transcript"].isChecked()
    assert panel.step_count.isVisible()
    assert panel.step_count.text() == "2 of 2 saved"
    marks = panel.canvas.bar.property("savedMarks")
    assert marks == (4, 14)

    panel.canvas.repaint()
    session.qapp.processEvents()
    placed = dict(panel.canvas.placed)
    focused = next(
        line for line in panel.canvas.lines if line.key == panel.canvas.focused_line
    )
    assert placed[focused].top() > panel.canvas.height() * 0.15

    QTest.keyClick(panel, Qt.Key.Key_BracketLeft)
    session.qapp.processEvents()
    assert panel.step_count.text() == "1 of 2 saved"

    QTest.keyClick(panel, *_BACK_KEY)
    session.qapp.processEvents()
    assert panel.tabs["saved"].isChecked()

    panel.saved_cards[0].reveal_button.click()
    session.qapp.processEvents()
    assert panel.tabs["transcript"].isChecked()
    assert panel.step_count.text() == "1 of 2 saved"


def test_saved_marks_follow_saved_row_identity(qapp: QApplication) -> None:
    updates = finished_updates(24)
    start = now = datetime(2026, 12, 14, tzinfo=UTC)
    with closing(Session(qapp, clock=lambda: now)) as session:
        # Two backwards wall-clock steps during one uninterrupted caption stream.
        for seconds, batch in (
            (1, updates[:5]),
            (0, updates[5:10]),
            (3, updates[10:15]),
            (2, updates[15:]),
        ):
            now = start + timedelta(seconds=seconds)
            session.feed(*batch)
        for index in (4, 14):
            line = session.left.view.lines[index]
            assert line.caption_id == updates[index].caption_id
            session.left._set_hovered_line(line.key)
            QTest.keyClick(session.left, Qt.Key.Key_S)

        panel = session.open()
        saved = [updates[4].caption_id, updates[14].caption_id]
        assert [card.line.caption_id for card in panel.saved_cards] == saved
        QTest.keyClick(panel, Qt.Key.Key_T)
        qapp.sendPostedEvents()
        qapp.processEvents()
        assert panel.tabs["transcript"].isChecked()
        assert panel.step_count.text() == "2 of 2 saved"
        assert panel.canvas.bar.property("savedMarks") == (4, 14)
        lines = panel.canvas.lines
        assert [line.caption_id for line in lines] == [u.caption_id for u in updates]
        assert panel.canvas.focused_line == lines[14].key
        QTest.keyClick(panel, Qt.Key.Key_BracketLeft)
        qapp.processEvents()
        assert panel.canvas.focused_line == lines[4].key
        assert panel.step_count.text() == "1 of 2 saved"
        QTest.keyClick(panel, *_BACK_KEY)
        qapp.processEvents()
        assert panel.tabs["saved"].isChecked()
        assert [card.line.caption_id for card in panel.saved_cards] == saved


def test_panel_keeps_keys_across_clock_step_and_earlier_other_source(
    qapp: QApplication,
) -> None:
    first, second, third = finished_updates(3)
    (late,) = finished_updates(1, OTHER_APP)
    now = datetime(2026, 12, 14, tzinfo=UTC)
    with closing(Session(qapp, clock=lambda: now)) as session:
        session.feed(first)
        now -= timedelta(seconds=1)
        session.feed(second, third)
        panel = session.open()
        panel.tabs["transcript"].click()
        qapp.processEvents()
        lines = panel.canvas.lines
        assert [line.caption_id for line in lines] == [
            first.caption_id,
            second.caption_id,
            third.caption_id,
        ]
        keys = [line.key for line in lines]
        now -= timedelta(seconds=1)
        session.feed(late)
        qapp.processEvents()
        assert panel.canvas.lines[0].caption_id == late.caption_id
        assert [line.key for line in panel.canvas.lines[1:]] == keys
        panel.source_chips[APP].click()
        qapp.processEvents()
        assert [line.key for line in panel.canvas.lines] == keys
        session.feed(replace(first, kind=CaptionKind.WITHDRAWN))
        qapp.processEvents()
        assert [line.key for line in panel.canvas.lines] == keys[1:]


@pytest.mark.row(90)
def test_row90_joined_panel_uses_source_chips_and_change_only_source_labels_with_dots(
    qapp: QApplication,
) -> None:
    now = datetime(2026, 12, 14, tzinfo=UTC)
    with closing(Session(qapp, clock=lambda: now)) as session:
        base = finished_updates(5, APP)
        u1, u2 = base[0], base[1]
        u3, u4 = (
            replace(base[2], source_id=OTHER_APP),
            replace(base[3], source_id=OTHER_APP),
        )
        u5 = base[4]
        for update in (u1, u2, u3, u4, u5):
            now += timedelta(seconds=1)
            session.feed(update)
        panel = session.open()
        panel.tabs["transcript"].click()
        session.qapp.processEvents()

        assert [line.label for line in panel.canvas.lines] == [
            "Browser",
            "",
            "Video",
            "",
            "Browser",
        ]
        headings = [panel.canvas._paint.heading(line) for line in panel.canvas.lines]
        assert headings[0].dot is not None and headings[0].dot[1] == "#6acbe9"
        assert headings[1].dot is None
        assert headings[2].dot is not None and headings[2].dot[1] == "#c98ad8"
        assert headings[3].dot is None
        assert headings[4].dot is not None and headings[4].dot[1] == "#6acbe9"


@pytest.mark.row(91, 92)
def test_row91_source_chips_filter_all_three_tabs_instantly(qapp: QApplication) -> None:
    now = datetime(2026, 12, 14, tzinfo=UTC)
    with closing(Session(qapp, clock=lambda: now)) as session:
        session.learner.vocabulary.set_level(Level("hsk-2025", 0))
        u_app = replace(
            finished_updates(1, APP)[0],
            clauses=(Clause("电脑。", {}),),
            language=MANDARIN,
            languages_heard=(MANDARIN,),
        )
        u_other = replace(
            finished_updates(1, OTHER_APP)[0],
            clauses=(Clause("研究。", {}),),
            language=MANDARIN,
            languages_heard=(MANDARIN,),
        )
        for update in (u_app, u_other):
            now += timedelta(seconds=1)
            session.feed(update)
        session.left._set_hovered_line(session.left.view.lines[0].key)
        QTest.keyClick(session.left, Qt.Key.Key_S)
        session.right._set_hovered_line(session.right.view.lines[0].key)
        QTest.keyClick(session.right, Qt.Key.Key_S)
        panel = session.open()

        assert len(panel.saved_cards) == 2
        assert [
            (
                card.line.caption_id,
                card.source_name.text() if card.source_name is not None else None,
            )
            for card in panel.saved_cards
        ] == [(u_app.caption_id, "Browser"), (u_other.caption_id, "Video")]
        panel.source_chips[OTHER_APP].click()
        session.qapp.processEvents()
        assert len(panel.saved_cards) == 1
        assert panel.saved_cards[0].line.caption_id == u_other.caption_id
        assert panel.saved_cards[0].source_name is not None
        assert panel.saved_cards[0].source_name.text() == "Video"

        panel.tabs["words"].click()
        session.qapp.processEvents()
        assert panel.words.count() == 1
        word_row = panel.words.itemWidget(panel.words.item(0))
        assert isinstance(word_row, PanelWordRow)
        assert word_row.headword_label.text() == "研究"

        panel.tabs["transcript"].click()
        session.qapp.processEvents()
        assert [line.caption_id for line in panel.canvas.lines] == [u_other.caption_id]

        panel.source_chips[None].click()
        session.qapp.processEvents()
        assert len(panel.canvas.lines) == 2


@pytest.mark.row(93)
def test_row93_p_routes_over_open_panel_rect_and_from_main_or_transcript_window(
    session: Session,
) -> None:
    session.windows.separate()
    left, right = session.left, session.right
    left.move(20, 60)
    right.move(480, 60)
    hub = QMainWindow()
    hub.resize(400, 300)
    hub.show()
    session.qapp.processEvents()
    pointer = QCursor.pos()
    try:
        right.controls["transcript"].trigger()
        session.qapp.processEvents()
        panel = right.findChild(SidePanel)
        assert panel is not None and panel.isVisible()

        # Pointer over the open panel (outside caption_rect, inside rect) targets right.
        panel_center = panel.mapToGlobal(panel.rect().center())
        assert not right.caption_rect().contains(right.mapFromGlobal(panel_center))
        assert right.rect().contains(right.mapFromGlobal(panel_center))
        QCursor.setPos(panel_center)
        assert QCursor.pos() == panel_center
        QTest.keyClick(left, Qt.Key.Key_P)
        session.qapp.processEvents()
        assert panel.isHidden()

        # Pressing P while focus is in MainWindow still opens the last-used panel.
        QCursor.setPos(0, 0)
        hub.activateWindow()
        QTest.keyClick(hub, Qt.Key.Key_P)
        session.qapp.processEvents()
        assert panel.isVisible()
    finally:
        QCursor.setPos(pointer)
        hub.close()
        hub.deleteLater()
        QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)


def _panel_heading_pos(panel: SidePanel, line_key: int, label: str) -> QPoint:
    from typing import cast

    from polyglotic_desktop.ui_next.transcript_canvas import PAD

    panel.canvas.repaint()
    line, rect = next(
        entry for entry in panel.canvas.placed if entry[0].key == line_key
    )
    heading = panel.canvas._paint.heading(line)
    index = heading.layout.text().index(label) + len(label) // 2
    x, _ = cast(tuple[float, int], heading.layout.lineAt(0).cursorToX(index))
    return QPoint(round(PAD + x), round(rect.top() + heading.height / 2))


@pytest.mark.row(97, 98, 99)
def test_row97_98_99_side_panel_inline_edit_show_as_heard_and_restore(
    session: Session, history_file: Path
) -> None:
    from PySide6.QtWidgets import QCheckBox, QDialog, QLineEdit, QPushButton, QWidget
    from tests.ui_next.made_up import EN

    from polyglotic_desktop.adapters.sqlite_history import SqliteHistory
    from polyglotic_desktop.app.sessions import caption_archive
    from polyglotic_desktop.core.history import KeepFor, Retention

    now = datetime(2026, 12, 12, 1, 0, tzinfo=UTC)
    rules = Retention(KeepFor.FOREVER)
    history = caption_archive(
        lambda: SqliteHistory(history_file, rules=rules),
        rules=rules,
        now=lambda: now,
        enabled=True,
    )
    assert history is not None
    try:
        session.windows.line_for = history.line_for
        session.transcripts._persist_line_edit = history.recorder.edit_line
        raw_update = replace(
            finished_updates(1)[0],
            language=MANDARIN,
            clauses=(Clause("我喝茶。", {EN: "I drink tea."}),),
        )
        session.feed(replace(raw_update, kind=CaptionKind.LIVE))
        ref = history(raw_update)
        assert ref is not None
        session.feed(raw_update)

        panel = session.open()
        panel.tabs["transcript"].click()
        session.qapp.processEvents()
        panel.canvas.repaint()
        (line,) = panel.canvas.lines
        panel.canvas.hovered_line = line.key
        QTest.keyClick(panel.canvas, Qt.Key.Key_E)
        session.qapp.processEvents()

        editor = panel.findChild(QWidget, "transcript_window.editor")
        assert editor is not None and editor.isVisible()
        assert not isinstance(editor, QDialog)
        orig = editor.findChild(QLineEdit, "transcript_window.editor.original")
        trans = editor.findChild(QLineEdit, "transcript_window.editor.translation")
        fix = editor.findChild(QCheckBox, "transcript_window.editor.fix")
        assert orig is not None and trans is not None and fix is not None
        assert fix.isChecked()

        # Esc cancels without changing the line.
        orig.setText("不会保存。")
        QTest.keyClick(orig, Qt.Key.Key_Escape)
        session.qapp.processEvents()
        assert panel.findChild(QWidget, "transcript_window.editor") is None
        assert panel.canvas.lines[0].rows[0].text == "我喝茶。"

        # Reopen with E and commit with Ctrl+Enter.
        panel.canvas.hovered_line = line.key
        QTest.keyClick(panel.canvas, Qt.Key.Key_E)
        session.qapp.processEvents()
        editor = panel.findChild(QWidget, "transcript_window.editor")
        assert editor is not None
        orig = editor.findChild(QLineEdit, "transcript_window.editor.original")
        trans = editor.findChild(QLineEdit, "transcript_window.editor.translation")
        assert orig is not None and trans is not None
        orig.setText("我喝咖啡。")
        trans.setText("I drink coffee.")
        QTest.keyClick(orig, Qt.Key.Key_Return, Qt.KeyboardModifier.ControlModifier)
        session.qapp.processEvents()

        assert panel.findChild(QWidget, "transcript_window.editor") is None
        assert panel.canvas.lines[0].rows[0].text == "我喝咖啡。"
        assert panel.canvas.lines[0].rows[1].text == "I drink coffee."
        panel.canvas.repaint()
        shown_line = panel.canvas.lines[0]
        assert "Show as heard" in panel.canvas._paint.heading(shown_line).layout.text()

        # Hover shows as-heard tooltip; clicking "Show as heard" toggles back and forth.
        toggle_pos = _panel_heading_pos(panel, shown_line.key, "Show as heard")
        QTest.mouseMove(panel.canvas, toggle_pos)
        session.qapp.processEvents()
        assert "我喝茶。" in panel.canvas.toolTip()
        QTest.mouseClick(panel.canvas, Qt.MouseButton.LeftButton, pos=toggle_pos)
        session.qapp.processEvents()
        assert panel.canvas.lines[0].rows[0].text == "我喝茶。"
        panel.canvas.repaint()
        assert (
            "Show the fix"
            in panel.canvas._paint.heading(panel.canvas.lines[0]).layout.text()
        )

        back_pos = _panel_heading_pos(panel, panel.canvas.lines[0].key, "Show the fix")
        QTest.mouseClick(panel.canvas, Qt.MouseButton.LeftButton, pos=back_pos)
        session.qapp.processEvents()
        assert panel.canvas.lines[0].rows[0].text == "我喝咖啡。"

        # Archive persisted the edit while keeping lines.original untouched.
        assert history.recorder.flush()
        archive = SqliteHistory(history_file, rules=rules)
        try:
            (stored,) = archive.lines_for_refs([ref])
            assert stored.original == "我喝茶。"
            assert stored.edited_original == "我喝咖啡。"
            assert stored.edited_translation == "I drink coffee."
        finally:
            archive.close()

        # Back to as heard restores both live panel and archive.
        panel.canvas.hovered_line = panel.canvas.lines[0].key
        QTest.keyClick(panel.canvas, Qt.Key.Key_E)
        session.qapp.processEvents()
        editor = panel.findChild(QWidget, "transcript_window.editor")
        assert editor is not None
        restore = editor.findChild(QPushButton, "transcript_window.editor.restore")
        assert restore is not None
        QTest.mouseClick(restore, Qt.MouseButton.LeftButton)
        session.qapp.processEvents()
        assert panel.canvas.lines[0].rows[0].text == "我喝茶。"
        assert history.recorder.flush()
        archive = SqliteHistory(history_file, rules=rules)
        try:
            (stored,) = archive.lines_for_refs([ref])
            assert stored.original == "我喝茶。" and not stored.has_edit
        finally:
            archive.close()
    finally:
        history.close()


@pytest.mark.row(100)
def test_row100_side_panel_unticked_edit_reveals_and_lights_saved_card(
    session: Session,
) -> None:
    from PySide6.QtWidgets import QCheckBox, QLineEdit, QPushButton, QWidget
    from tests.ui_next.made_up import EN

    raw_update = replace(
        finished_updates(1)[0],
        language=MANDARIN,
        clauses=(Clause("我喝茶。", {EN: "I drink tea."}),),
    )
    session.feed(raw_update)
    panel = session.open()
    panel.tabs["transcript"].click()
    session.qapp.processEvents()
    panel.canvas.repaint()
    (line,) = panel.canvas.lines
    panel.canvas.hovered_line = line.key
    QTest.keyClick(panel.canvas, Qt.Key.Key_E)
    session.qapp.processEvents()

    editor = panel.findChild(QWidget, "transcript_window.editor")
    assert editor is not None
    orig = editor.findChild(QLineEdit, "transcript_window.editor.original")
    fix = editor.findChild(QCheckBox, "transcript_window.editor.fix")
    save_btn = editor.findChild(QPushButton, "transcript_window.editor.save")
    assert orig is not None and fix is not None and save_btn is not None
    orig.setText("我喝水。")
    QTest.mouseClick(fix, Qt.MouseButton.LeftButton)
    assert not fix.isChecked()
    QTest.mouseClick(save_btn, Qt.MouseButton.LeftButton)
    session.qapp.processEvents()

    # Transcript stays as heard with "Edited copy" mark.
    assert panel.canvas.lines[0].rows[0].text == "我喝茶。"
    panel.canvas.repaint()
    shown_line = panel.canvas.lines[0]
    assert "Edited copy" in panel.canvas._paint.heading(shown_line).layout.text()
    copy_pos = _panel_heading_pos(panel, shown_line.key, "Edited copy")
    QTest.mouseMove(panel.canvas, copy_pos)
    session.qapp.processEvents()
    assert "saved copy was edited" in panel.canvas.toolTip()

    # Clicking "Edited copy" switches to Saved and selects the edited card.
    QTest.mouseClick(panel.canvas, Qt.MouseButton.LeftButton, pos=copy_pos)
    session.qapp.processEvents()
    assert panel.tabs["saved"].isChecked()
    assert len(panel.saved_cards) == 1
    card = panel.saved_cards[0]
    assert card.original_label.text() == "我喝水。"
    assert card.edited_label.text() == "Edited copy"
    assert card.property("selected") is True

    # Editing via SavedCard with Back to as heard restores cleanly.
    assert card.edit_button is not None
    card.edit_button.click()
    session.qapp.processEvents()
    assert card.edit_heard is not None and "我喝茶。" in card.edit_heard.text()
    assert card.edit_fix is not None and card.edit_fix.isChecked()
    assert card.edit_restore is not None
    card.edit_restore.click()
    session.qapp.processEvents()
    assert panel.saved_cards[0].original_label.text() == "我喝茶。"
    assert not panel.saved_cards[0].edited_label.isVisible()


@pytest.mark.row(101)
def test_row101_side_panel_find_reaches_both_texts_without_false_as_heard(
    session: Session,
) -> None:
    from PySide6.QtWidgets import QLineEdit, QWidget
    from tests.ui_next.made_up import EN

    u1, u2 = finished_updates(2)
    u1 = replace(
        u1, language=MANDARIN, clauses=(Clause("今天下雨。", {EN: "It rains today."}),)
    )
    u2 = replace(
        u2, language=MANDARIN, clauses=(Clause("我喝茶。", {EN: "I drink tea."}),)
    )
    session.feed(u1, u2)
    panel = session.open()
    panel.tabs["transcript"].click()
    session.qapp.processEvents()
    panel.canvas.repaint()

    target = panel.canvas.lines[-1]
    panel.canvas.hovered_line = target.key
    QTest.keyClick(panel.canvas, Qt.Key.Key_E)
    session.qapp.processEvents()
    editor = panel.findChild(QWidget, "transcript_window.editor")
    assert editor is not None
    orig = editor.findChild(QLineEdit, "transcript_window.editor.original")
    trans = editor.findChild(QLineEdit, "transcript_window.editor.translation")
    assert orig is not None and trans is not None
    orig.setText("我喝咖啡。")
    trans.setText("I drink coffee.")
    QTest.keyClick(orig, Qt.Key.Key_Return, Qt.KeyboardModifier.ControlModifier)
    session.qapp.processEvents()

    # Search as-heard original and translation.
    panel.search.setText("喝茶")
    assert [line.caption_id for line in panel.canvas.lines] == [u2.caption_id]
    assert panel.search_status.isVisible()
    assert "in the line as heard" in panel.search_status.text()

    panel.search.setText("drink tea")
    assert [line.caption_id for line in panel.canvas.lines] == [u2.caption_id]
    assert "in the line as heard" in panel.search_status.text()

    # Search edited original and translation.
    panel.search.setText("咖啡")
    assert [line.caption_id for line in panel.canvas.lines] == [u2.caption_id]
    assert "in the edited text" in panel.search_status.text()

    panel.search.setText("coffee")
    assert [line.caption_id for line in panel.canvas.lines] == [u2.caption_id]
    assert "in the edited text" in panel.search_status.text()

    # Unedited line and shared unchanged text never trigger false qualifiers.
    panel.search.setText("下雨")
    assert [line.caption_id for line in panel.canvas.lines] == [u1.caption_id]
    assert "in the line as heard" not in panel.search_status.text()
    assert "in the edited text" not in panel.search_status.text()

    panel.search.setText("我喝")
    assert [line.caption_id for line in panel.canvas.lines] == [u2.caption_id]
    assert "in the line as heard" not in panel.search_status.text()
    assert "in the edited text" not in panel.search_status.text()

    panel.search.clear()
    assert panel.search_status.isHidden()


def test_side_panel_public_api_state_dock_editor_and_keys(
    qapp: QApplication, tmp_path: Path
) -> None:
    """Covers SidePanel public state round-trip, dock placement, editor, keys, and collections."""
    from tests.ui_next.made_up import FakeSpeaker

    from polyglotic_desktop.adapters.sqlite_collections import SqliteCollections
    from polyglotic_desktop.core.collections import CollectionKind
    from polyglotic_desktop.ui_next.line_karaoke import LineSpeaker
    from polyglotic_desktop.ui_next.views.surface_display import (
        SurfaceDisplayMode as Mode,
    )

    session = Session(qapp)
    try:
        u1, u2 = finished_updates(2, start=1)
        session.feed(u1, u2)
        panel = session.open()
        panel.select_tab("transcript")
        qapp.processEvents()

        # apply_view updates the canvas display from local_view.
        panel.local_view._choose_mode(Mode.PLAIN)
        panel.apply_view()
        display = panel.canvas._state.display
        assert display is not None and display.mode is Mode.PLAIN

        # view_state / restore_view_state round-trip tab and scroll positions.
        panel.select_tab("words")
        qapp.processEvents()
        saved_state = panel.view_state()
        assert saved_state["tab"] == "words"
        panel.select_tab("transcript")
        panel.restore_view_state(saved_state)
        assert panel.controls.tab == "words"

        # dock_rect / place_dock return and apply valid geometry inside the work area.
        caption_rect = Rect(100, 100, 600, 160)
        dock = panel.dock_rect(caption_rect, AREA, 420)
        assert dock.width > 0 and dock.height > 0
        old_size = panel._host.size()
        old_caption = panel._host.caption_rect()
        panel.place_dock(
            QRect(dock.x, dock.y, dock.width, dock.height), old_size, old_caption
        )
        assert panel.width() == dock.width and panel.height() == dock.height

        # mount_editor places an editor widget into the editor slot.
        marker = QWidget(panel)
        panel.mount_editor(marker)
        assert panel._editor_slot.indexOf(marker) >= 0

        # reveal_saved_copy switches to Saved and focuses the line.
        line = panel.model.all_lines[0]
        panel.reveal_saved_copy(line)
        assert panel.controls.tab == "saved"
        assert panel.controls.selected == line.key

        # refresh_soon arms the coalesced refresh timer while visible.
        panel.refresh_soon()
        assert panel.refresh_timer.isActive()

        # saved_card_keys and control_keys expose non-empty key tuples.
        card_keys = panel.saved_card_keys()
        assert isinstance(card_keys.save, str) and isinstance(card_keys.copy, str)
        ctrl_keys = panel.control_keys()
        assert len(ctrl_keys) == 5

        # sentence_collections resolves names for assigned items.
        store = SqliteCollections(tmp_path / "collections.db")
        try:
            col = store.create_collection("Travel")
            store.add_item(col.id, CollectionKind.SENTENCE, str(MANDARIN), "s1")
            assert panel.sentence_collections(store, str(MANDARIN), "s1") == ("Travel",)
            assert panel.sentence_collections(store, str(MANDARIN), "missing") == ()
        finally:
            store.close()

        # use_line_speaker attaches and cleanly detaches a speaker.
        speaker = LineSpeaker(FakeSpeaker(), lambda _lang: None)
        panel.use_line_speaker(speaker)
        assert panel.canvas.line_speaker is speaker
        panel.use_line_speaker(None)
        assert panel.canvas.line_speaker is None
    finally:
        session.close()
