"""Unit and integration tests for shared canvas-hosting primitives."""

from __future__ import annotations

from datetime import UTC, datetime

from PySide6.QtCore import QBasicTimer, QPoint, QPointF, Qt, QTimer
from PySide6.QtGui import (
    QColor,
    QGuiApplication,
    QKeyEvent,
    QTextOption,
    QWheelEvent,
)
from PySide6.QtWidgets import QApplication, QScrollBar, QWidget
from tests.ui.fakes import chinese_tools

from polyglotic_desktop.core.listening.caption_model import Words
from polyglotic_desktop.core.listening.captions import (
    CaptionKind,
    CaptionUpdate,
    Clause,
    Language,
    WordLink,
)
from polyglotic_desktop.core.listening.display import (
    CaptionRow,
    LinkedWords,
    RowKind,
    WordLinks,
)
from polyglotic_desktop.core.listening.line_keys import LineKey
from polyglotic_desktop.core.listening.sources import SourceId, SourceLabel
from polyglotic_desktop.core.listening.timing import CaptionId
from polyglotic_desktop.perf import spans
from polyglotic_desktop.ui_next import canvas_host
from polyglotic_desktop.ui_next.caption_window import CaptionWindow
from polyglotic_desktop.ui_next.lookup_card import LookupCard
from polyglotic_desktop.ui_next.render.caption_marks import CaptionMarks, Panel
from polyglotic_desktop.ui_next.render.caption_selection import Marked
from polyglotic_desktop.ui_next.transcript_canvas import CaptionLineCanvas
from polyglotic_desktop.ui_next.views.caption_window import CaptionLook, WindowChoices
from polyglotic_desktop.ui_next.views.captions import Line
from polyglotic_desktop.ui_next.views.card_window_defaults import VIEW_GRACE_SEC
from polyglotic_desktop.ui_next.views.scroll import Anchor, Scroll
from polyglotic_desktop.ui_next.views.transcript import Transcript

APP = SourceId("app")
NOW = datetime(2026, 12, 19, 9, 0, tzinfo=UTC)
ZH, EN = Language("zh"), Language("en")


def _line(
    key: int,
    original: str = "我们去学校",
    translation: str = "We go to school",
    *,
    live: bool = False,
    by_you: bool = False,
    label_color: str = "#4aa3ff",
    links: bool = False,
) -> Line:
    orig_links = (LinkedWords(0, 2, 0), LinkedWords(3, 5, 1)) if links else ()
    trans_links = (LinkedWords(0, 2, 0), LinkedWords(9, 15, 1)) if links else ()
    return Line(
        key,
        APP,
        by_you,
        (
            CaptionRow(original, RowKind.ORIGINAL, ZH, 0, True, orig_links),
            CaptionRow(translation, RowKind.TRANSLATION, EN, 0, False, trans_links),
        ),
        live=live,
        provisional=False,
        started_at=NOW,
        caption_id=CaptionId(f"c{key}"),
        label_color=label_color,
        heard=(ZH,),
    )


def _update(cid: str, original: str, translation: str) -> CaptionUpdate:
    return CaptionUpdate(
        CaptionId(cid),
        APP,
        CaptionKind.FINISHED,
        (
            Clause(
                original,
                {EN: translation},
                links={EN: (WordLink((0, 2), (0, 2), True, 0.95),)},
            ),
        ),
        ZH,
        (ZH,),
    )


def test_hover_hold_controller_grace_reentry_card_retention_and_take(
    qapp: QApplication,
) -> None:
    owner = QWidget()
    try:
        scroll = Scroll()
        scroll.sticky = True
        card_open = False
        released: list[bool] = []
        after: list[bool] = []
        held_calls: list[None] = []

        def on_release(animate: bool) -> None:
            scroll.follow()
            released.append(animate)

        ctrl = canvas_host.HoverHoldController(
            owner,
            lambda: scroll,
            lambda: Anchor(10, -4.0),
            lambda: True,
            on_release,
            card_holds=lambda: card_open,
            on_hold=lambda: held_calls.append(None),
            after_let_in=after.append,
            preserve_sticky=True,
            animate_on_timeout=True,
        )

        # Hover over words anchors scroll and triggers on_hold.
        ctrl.hold_on_words(True)
        assert ctrl.active and ctrl.anchor == Anchor(10, -4.0)
        assert not scroll.following and scroll.sticky
        assert len(held_calls) == 1

        # Lookup card holding suppresses grace timer across let_go / let_in.
        card_open = True
        ctrl.hold_on_words(False)
        assert not ctrl.pending
        ctrl.let_in()
        assert ctrl.active and not released

        # Closing card starts grace timer; flushing releases and demands reentry.
        card_open = False
        ctrl.on_card_changed()
        assert ctrl.pending
        assert isinstance(ctrl.timer, QTimer)
        assert ctrl.timer.interval() == round(VIEW_GRACE_SEC.value * 1000)
        ctrl.flush()
        assert not ctrl.pending and not ctrl.active
        assert scroll.following and scroll.sticky
        assert released == [True] and after[-1] is True
        assert ctrl.needs_reentry

        # Pointer jitter while needs_reentry is set does not re-hold until leaving words.
        ctrl.hold()
        assert not ctrl.active and scroll.following
        ctrl.hold_on_words(False)
        assert not ctrl.needs_reentry
        ctrl.hold_on_words(True)
        assert ctrl.active

        # take() hands off an active hold cleanly for Save Strip takeover.
        assert ctrl.take() == (True, True)
        assert not ctrl.active and not ctrl.holding and not ctrl.pending
        assert ctrl.take() is None
    finally:
        owner.close()


def test_hover_hold_shared_across_caption_window_and_transcript_canvas(
    qapp: QApplication,
) -> None:
    look = CaptionLook(word_links=WordLinks.COLOURS)
    window = CaptionWindow(
        "app",
        APP,
        WindowChoices(translate_into="en"),
        SourceLabel("App", "#4aa3ff"),
        look=look,
    )
    transcript = Transcript(APP, EN)
    canvas = CaptionLineCanvas(transcript, look=look)
    try:
        for i in range(6):
            upd = _update(f"k{i}", f"我们去学校 {i}", f"We go to school {i}")
            window.receive(upd)
            transcript.apply(upd)
        window.resize(420, 140)
        window.show()
        canvas.resize(420, 140)
        canvas.show()
        qapp.processEvents()
        window.canvas.repaint()
        canvas.repaint()

        # CaptionWindow holds via shared controller and stops timer cleanly on close.
        window._hold()
        assert window._view_holding() and window._mouse_anchor is not None
        window.let_go()
        assert window._hold_timer.isActive()
        window.close()
        assert not window._hold_timer.isActive()

        # TranscriptCanvas holds, defers via timer, and flushes back to live.
        canvas._hold()
        assert canvas._mouse_anchor is not None and not transcript.scroll.following
        canvas.let_go()
        assert canvas._state.hover_hold.pending
        canvas._state.flush_hover_hold()
        assert not canvas._state.hover_hold.pending and transcript.scroll.following
    finally:
        window.close()
        canvas.close()


def test_scroll_bar_sync_bar_move_wheel_and_navigation_keys(
    qapp: QApplication,
) -> None:
    owner = QWidget()
    bar = QScrollBar(owner)
    try:
        scroll = Scroll()
        hold = canvas_host.HoverHoldController(
            owner,
            lambda: scroll,
            lambda: Anchor(2, 0.0),
            lambda: True,
            lambda _a: scroll.follow(),
        )
        lines = [_line(1), _line(2), _line(3)]
        sync_log: list[bool] = []
        moved: list[int] = []
        bar.valueChanged.connect(
            lambda value: None if sync_log[-1] else moved.append(value)
        )

        # sync_scroll_bar guards re-entrancy and hides bar when maximum <= 0.
        assert canvas_host.sync_scroll_bar(
            bar, (2, 1, 1), sync_log.append, toggle_visibility=True
        )
        assert sync_log == [True, False] and moved == []
        assert (bar.maximum(), bar.value(), bar.pageStep()) == (2, 1, 1)
        assert not bar.isHidden()
        assert not canvas_host.sync_scroll_bar(
            bar, (2, 1, 1), sync_log.append, toggle_visibility=True
        )
        assert canvas_host.sync_scroll_bar(
            bar, (0, 0, 1), sync_log.append, toggle_visibility=True
        )
        assert bar.isHidden()

        # apply_bar_move anchors clamped line or follows live at max.
        hold.hold()
        scrolled_to: list[int] = []
        canvas_host.apply_bar_move(
            1, 2, lines, scroll, hold, scrolled_to.append, restore_sticky=False
        )
        assert scrolled_to == [2] and not hold.active
        canvas_host.apply_bar_move(2, 2, lines, scroll, hold)
        assert scroll.following and hold.needs_reentry

        # handle_wheel_event distinguishes Ctrl+wheel zoom from plain scrolling.
        zooms: list[int] = []
        scrolls: list[float] = []
        zoom_ev = QWheelEvent(
            QPointF(10, 10),
            QPointF(10, 10),
            QPoint(0, 0),
            QPoint(0, 120),
            Qt.MouseButton.NoButton,
            Qt.KeyboardModifier.ControlModifier,
            Qt.ScrollPhase.NoScrollPhase,
            False,
        )
        assert not canvas_host.handle_wheel_event(zoom_ev, zooms.append, scrolls.append)
        assert zooms == [1] and scrolls == []

        scroll_ev = QWheelEvent(
            QPointF(10, 10),
            QPointF(10, 10),
            QPoint(0, 0),
            QPoint(0, -120),
            Qt.MouseButton.NoButton,
            Qt.KeyboardModifier.NoModifier,
            Qt.ScrollPhase.NoScrollPhase,
            False,
        )
        assert canvas_host.handle_wheel_event(scroll_ev, zooms.append, scrolls.append)
        assert scrolls == [-1.0]
        assert not canvas_host.handle_wheel_event(
            scroll_ev, zooms.append, scrolls.append, allow_scroll=False
        )
        assert scrolls == [-1.0]

        # handle_navigation_key routes page/line/home/end keys cleanly.
        events: list[object] = []

        for qt_key, mods in (
            (Qt.Key.Key_PageUp, Qt.KeyboardModifier.NoModifier),
            (Qt.Key.Key_PageDown, Qt.KeyboardModifier.NoModifier),
            (Qt.Key.Key_Up, Qt.KeyboardModifier.NoModifier),
            (Qt.Key.Key_Down, Qt.KeyboardModifier.NoModifier),
            (Qt.Key.Key_Home, Qt.KeyboardModifier.NoModifier),
            (Qt.Key.Key_End, Qt.KeyboardModifier.NoModifier),
        ):
            ev = QKeyEvent(QKeyEvent.Type.KeyPress, qt_key, mods)
            handled = canvas_host.handle_navigation_key(
                ev,
                lambda: events.append("oldest"),
                lambda: events.append("live"),
                scroll_by=lambda dy: events.append(("scroll", dy)),
                page_step=100.0,
                line_step=20.0,
            )
            assert handled and ev.isAccepted()
        assert events == [
            ("scroll", 100.0),
            ("scroll", -100.0),
            ("scroll", 20.0),
            ("scroll", -20.0),
            "oldest",
            "live",
        ]

        # home_end_modifiers rejects disallowed modifiers such as Shift+Home.
        shift_home = QKeyEvent(
            QKeyEvent.Type.KeyPress,
            Qt.Key.Key_Home,
            Qt.KeyboardModifier.ShiftModifier,
        )
        assert not canvas_host.handle_navigation_key(
            shift_home,
            lambda: events.append("unexpected"),
            lambda: events.append("unexpected"),
            home_end_modifiers=(
                Qt.KeyboardModifier.NoModifier,
                Qt.KeyboardModifier.ControlModifier,
            ),
        )
    finally:
        owner.close()


def test_hovered_partners_overlays_ink_and_karaoke_fill(qapp: QApplication) -> None:
    line = _line(1, links=True)
    marks = CaptionMarks(None)
    panel = Panel("#11151d", "#e9ecf1", "#f2c14e")
    marks.set_look(WordLinks.COLOURS, panel)
    target = Marked(1, 0, 0, 2)

    partners = canvas_host.hovered_link_partners(marks, line, target)
    assert [(m.row, m.start, m.end, link) for m, link in partners] == [
        (0, 0, 2, 0),
        (1, 0, 2, 0),
    ]
    assert (
        canvas_host.hovered_link_partners(marks, line, target, word_links=WordLinks.OFF)
        == []
    )
    assert canvas_host.hovered_link_partners(marks, line, Marked(99, 0, 0, 2)) == []

    # hover_link_overlays combines selection and karaoke spans lazily.
    karaoke_calls = 0

    def karaoke_hex() -> str:
        nonlocal karaoke_calls
        karaoke_calls += 1
        return "#33aa77"

    assert canvas_host.hover_link_overlays(
        line, [(0, 0, 2)], None, "#ff8fbe", karaoke_hex
    ) == [(0, 0, 2, "#ff8fbe")]
    assert karaoke_calls == 0
    overlays = canvas_host.hover_link_overlays(
        line,
        [(0, 0, 2)],
        [Words(RowKind.ORIGINAL, 0, 3, 5)],
        "#ff8fbe",
        karaoke_hex,
    )
    assert overlays == [(0, 0, 2, "#ff8fbe"), (0, 3, 5, "#33aa77")]
    assert karaoke_calls == 1

    # build_link_ink and karaoke_fill_color respect look and dark/light themes.
    look = CaptionLook(
        word_links=WordLinks.COLOURS,
        said_in_link_colours=True,
        translation_in_link_colours=False,
    )
    ink, colours = canvas_host.build_link_ink(
        look,
        QColor("#e9ecf1"),
        QColor("#f2c14e"),
        QColor("#8c95a5"),
        "#11151d",
        1.0,
    )
    assert colours == (True, False)
    assert ink.said_in_link_colours and not ink.translation_in_link_colours

    dark_fill = canvas_host.karaoke_fill_color(
        line, "#7c9cff", "", "#11151d", "#e9ecf1", "#e9ecf1", dark=True
    )
    light_fill = canvas_host.karaoke_fill_color(
        line, "#7c9cff", "", "#ffffff", "#11151d", "#2b59c3", dark=False
    )
    assert dark_fill.getRgb() != light_fill.getRgb()


def test_word_at_marked_sentence_save_state_and_clipboard(qapp: QApplication) -> None:
    learner = chinese_tools()
    transcript = Transcript(APP, EN)
    transcript.apply(_update("c1", "我们去学校", "We go to school"))
    canvas = CaptionLineCanvas(transcript, learner=learner)
    card = LookupCard(learner)
    canvas.card = card
    try:
        canvas.resize(500, 180)
        canvas.show()
        qapp.processEvents()
        canvas.repaint()

        line = transcript.lines[0]
        assert canvas_host.line_by_key(transcript.lines, line.key) == line
        assert canvas_host.line_by_key(transcript.lines, 9999) is None

        found = canvas.word_at(Marked(line.key, 0, 0, 2))
        assert found is not None and found.word == "我们"

        # sentence_save_state covers unsaved, saved, live-disallowed, and no-learner.
        assert (
            canvas_host.sentence_save_state(
                transcript.lines,
                line.key,
                learner,
                lambda _ln: False,
                lambda _ln: "App",
                transcript.captions.caption,
            )
            is False
        )
        assert (
            canvas_host.sentence_save_state(
                transcript.lines,
                line.key,
                learner,
                lambda _ln: True,
                lambda _ln: "App",
                transcript.captions.caption,
            )
            is True
        )
        assert (
            canvas_host.sentence_save_state(
                transcript.lines,
                line.key,
                None,
                lambda _ln: False,
                lambda _ln: "App",
                transcript.captions.caption,
            )
            is None
        )
        live = _line(77, live=True)
        assert (
            canvas_host.sentence_save_state(
                [live],
                77,
                learner,
                lambda _ln: False,
                lambda _ln: "App",
                lambda _k: None,
                allow_live=False,
            )
            is None
        )

        # copy_to_clipboard ignores empty strings and writes non-empty text.
        assert not canvas_host.copy_to_clipboard("")
        assert canvas_host.copy_to_clipboard("canvas host test")
        assert QGuiApplication.clipboard().text() == "canvas host test"
    finally:
        card.close()
        canvas.close()


def test_hold_attr_class_access_and_qbasic_timer_isolation(qapp: QApplication) -> None:
    assert isinstance(CaptionWindow._mouse_anchor, canvas_host.HoldAttr)
    assert isinstance(CaptionWindow._mouse_hold_needs_reentry, canvas_host.HoldAttr)
    assert isinstance(CaptionLineCanvas._mouse_anchor, canvas_host.HoldAttr)
    assert isinstance(CaptionLineCanvas._mouse_sticky, canvas_host.HoldAttr)
    assert isinstance(CaptionLineCanvas._mouse_hold_needs_reentry, canvas_host.HoldAttr)

    transcript = Transcript(APP, EN)
    canvas = CaptionLineCanvas(transcript)
    try:
        assert isinstance(canvas._state.hold_timer, QBasicTimer)
        assert [c for c in canvas.children() if isinstance(c, QTimer)] == []
    finally:
        canvas.close()


def test_caption_hold_on_words_preserves_reentry_when_locked_and_wheel_span(
    qapp: QApplication,
) -> None:
    window = CaptionWindow(
        "app",
        APP,
        WindowChoices(translate_into="en"),
        SourceLabel("App", "#4aa3ff"),
    )
    try:
        for i in range(4):
            window.receive(_update(f"k{i}", f"我们去学校 {i}", f"We go to school {i}"))
        window.resize(420, 140)
        window.show()
        qapp.processEvents()
        window.canvas.repaint()

        # Pointing at words while locked must not clear needs_reentry.
        window._mouse_hold_needs_reentry = True
        window.locked = True
        window._scroll.hold_on_words(True)
        assert window._mouse_hold_needs_reentry is True
        assert not window._view_holding()

        # Unlocking while still over words keeps needs_reentry until leaving words.
        window.locked = False
        window._scroll.hold_on_words(True)
        assert window._mouse_hold_needs_reentry is True
        assert not window._view_holding()

        # Leaving words clears needs_reentry, allowing the next entry to hold.
        window._scroll.hold_on_words(False)
        assert window._mouse_hold_needs_reentry is False
        window._scroll.hold_on_words(True)
        assert window._view_holding()

        # Zero-delta unlocked wheel event still records caption_window.scroll_step.
        zero_wheel = QWheelEvent(
            QPointF(10, 10),
            QPointF(10, 10),
            QPoint(0, 0),
            QPoint(0, 0),
            Qt.MouseButton.NoButton,
            Qt.KeyboardModifier.NoModifier,
            Qt.ScrollPhase.NoScrollPhase,
            False,
        )
        with spans.recorded() as timings:
            window.wheelEvent(zero_wheel)
        assert len(timings.samples("caption_window.scroll_step")) == 1
    finally:
        window.close()


def test_transcript_key_precedence_copy_by_key_and_heading_nowrap(
    qapp: QApplication,
) -> None:
    transcript = Transcript(APP, EN)
    for i in range(4):
        transcript.apply(_update(f"t{i}", f"我们去学校 {i}", f"We go to school {i}"))

    class _ProbeCanvas(CaptionLineCanvas[Transcript]):
        def __init__(self, surface: Transcript) -> None:
            super().__init__(surface)
            self.force_has_selected = False
            self.copy_selection_calls = 0
            orig_copy = self._input.copy_selection

            def counted_copy() -> None:
                self.copy_selection_calls += 1
                orig_copy()

            self._input.copy_selection = counted_copy  # type: ignore[method-assign]

        def hasSelectedText(self) -> bool:
            return self.force_has_selected or super().hasSelectedText()

    canvas = _ProbeCanvas(transcript)
    try:
        canvas.resize(420, 160)
        canvas.show()
        qapp.processEvents()
        canvas.repaint()

        line = transcript.lines[0]
        # 3d: _lay_heading applies QTextOption.WrapMode.NoWrap to the layout.
        heading = canvas._paint.lay_heading(line, ("",), 12)
        assert heading.layout.textOption().wrapMode() == QTextOption.WrapMode.NoWrap

        # 3c: copy_by_key checks hasSelectedText() before falling back to hovered_line.
        emitted: list[tuple[object, str]] = []
        canvas.copy_wanted.connect(lambda key, kind: emitted.append((key, kind)))
        canvas.hovered_line = line.key
        canvas.force_has_selected = True
        assert canvas._input.copy_by_key() is True
        assert canvas.copy_selection_calls == 1
        assert emitted == []

        canvas.force_has_selected = False
        assert canvas._input.copy_by_key() is True
        assert emitted == [(line.key, "both")]

        # 3b: keyPressEvent precedence:
        # Esc (stop reading) -> Copy -> SelectAll -> Listen -> Edit -> Navigation.
        order: list[str] = []

        class _FakeReading:
            def __init__(self, owner: object) -> None:
                self.reading: tuple[object, ...] | None = (owner,)

            def stop(self) -> None:
                self.reading = None
                order.append("stop_reading")

        class _FakeEditing:
            def edit_focused(self) -> None:
                order.append("edit")

        class _FakeLocalKeys:
            def __init__(self, mapping: dict[Qt.Key, LineKey]) -> None:
                self._mapping = mapping

            def line_action(self, _widget: object, ev: QKeyEvent) -> LineKey | None:
                return self._mapping.get(Qt.Key(ev.key()))

            def line_key_label(self, _action: LineKey) -> str:
                return ""

        def _recorded_listen(_ln: Line) -> bool:
            order.append("listen")
            return True

        reading = _FakeReading(canvas)
        canvas._playback.reader = reading  # type: ignore[assignment]
        canvas.editing = _FakeEditing()  # type: ignore[assignment]
        canvas.recorded_listen = _recorded_listen
        canvas.has_recorded_line = lambda _ln: True
        canvas._local_keys = _FakeLocalKeys(  # type: ignore[assignment]
            {
                Qt.Key.Key_Escape: LineKey.LISTEN,
                Qt.Key.Key_C: LineKey.LISTEN,
                Qt.Key.Key_A: LineKey.EDIT,
                Qt.Key.Key_PageUp: LineKey.LISTEN,
                Qt.Key.Key_PageDown: LineKey.EDIT,
            }
        )

        # Esc stops reading BEFORE local_keys Listen.
        canvas.keyPressEvent(
            QKeyEvent(
                QKeyEvent.Type.KeyPress,
                Qt.Key.Key_Escape,
                Qt.KeyboardModifier.NoModifier,
            )
        )
        assert order == ["stop_reading"]

        # Copy (Ctrl+C) runs BEFORE local_keys Listen.
        emitted.clear()
        canvas.keyPressEvent(
            QKeyEvent(
                QKeyEvent.Type.KeyPress,
                Qt.Key.Key_C,
                Qt.KeyboardModifier.ControlModifier,
            )
        )
        assert emitted == [(line.key, "both")]
        assert order == ["stop_reading"]

        # SelectAll (Ctrl+A) runs BEFORE local_keys Edit.
        canvas.anchor = canvas.head = None
        canvas.keyPressEvent(
            QKeyEvent(
                QKeyEvent.Type.KeyPress,
                Qt.Key.Key_A,
                Qt.KeyboardModifier.ControlModifier,
            )
        )
        assert canvas.anchor is not None and canvas.head is not None
        assert order == ["stop_reading"]

        # Listen runs BEFORE navigation (PageUp).
        scrolled_before = transcript.scroll.anchor
        canvas.keyPressEvent(
            QKeyEvent(
                QKeyEvent.Type.KeyPress,
                Qt.Key.Key_PageUp,
                Qt.KeyboardModifier.NoModifier,
            )
        )
        assert order == ["stop_reading", "listen"]
        assert transcript.scroll.anchor == scrolled_before

        # Edit runs BEFORE navigation (PageDown).
        canvas.keyPressEvent(
            QKeyEvent(
                QKeyEvent.Type.KeyPress,
                Qt.Key.Key_PageDown,
                Qt.KeyboardModifier.NoModifier,
            )
        )
        assert order == ["stop_reading", "listen", "edit"]
    finally:
        canvas.close()
