"""Unified Viewing Mode popover, direct right-click word toggle, animations, and S/Shift+S."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from PySide6.QtCore import QEvent, Qt
from PySide6.QtGui import QImage, QKeyEvent, QMouseEvent, QPainter
from PySide6.QtWidgets import QApplication, QFrame, QLabel, QToolButton
from tests.ui_next.test_caption_window import window_of

from polyglotic_desktop.core.shared import WordStatus
from polyglotic_desktop.os_words import hotkeys_here
from polyglotic_desktop.ui_next.caption import mark_menu
from polyglotic_desktop.ui_next.caption.mark_feedback import (
    ANIMATION_MS,
    UNDO_HOLD_MS,
    MarkFeedback,
)
from polyglotic_desktop.ui_next.caption.view_menu import (
    ViewingModePopover,
    menu_style,
    popover_style,
)
from polyglotic_desktop.ui_next.caption_window import MIN_PANEL
from polyglotic_desktop.ui_next.kit import style
from polyglotic_desktop.ui_next.views.caption_window import LIGHT_PANEL, CaptionLook
from polyglotic_desktop.ui_next.views.surface_display import SurfaceDisplayMode as Mode


def test_unified_trigger_removes_duplicate_links_button_and_folds_at_220px(
    qapp: QApplication,
) -> None:
    style.use_text_scale(1.0)
    style.use_app_text_size("smaller")
    window = window_of(qapp, captions=2)
    try:
        window.show()
        window.resize(900, 180)
        window.show_band(True)
        qapp.processEvents()
        # Separate [🔗] button is gone; unified Viewing Mode trigger remains.
        assert "links" not in window.buttons
        assert window.band.findChild(QToolButton, "caption_window.band.links") is None
        trigger = window.local_view.button
        assert trigger.objectName() == "caption_window.band.view"
        assert trigger.isVisible()

        # Shrinking to 220 px keeps band within width and folds View into More.
        window.resize(MIN_PANEL.width, MIN_PANEL.height)
        qapp.processEvents()
        assert window.width() == 220
        assert window.band.minimumSizeHint().width() <= window.band.width()
        assert "view" in window._band._folded
        assert window._band.overflow_button.isVisible()
    finally:
        window.close()
        window.deleteLater()
        style.use_app_text_size("normal")


def test_viewing_mode_popover_stay_open_checkboxes_legend_and_themes(
    qapp: QApplication,
) -> None:
    dark = CaptionLook().with_panel("dark", True)
    light = CaptionLook().with_panel("light", False)
    window = window_of(qapp, captions=2, look=dark)
    try:
        window.show_band(True)
        window.local_view._open()
        qapp.processEvents()
        popup = window.local_view._menu
        assert isinstance(popup, ViewingModePopover)
        assert isinstance(popup, QFrame)
        assert bool(popup.windowFlags() & Qt.WindowType.Popup)
        assert popup.styleSheet() == popover_style(dark.background)

        # Basic + Learning sections and Follow Settings row present.
        assert set(popup.mode_buttons) == {
            None,
            Mode.PLAIN,
            Mode.ALL_LINKS,
            Mode.WORD_LINKS,
            Mode.UNKNOWN_WORDS,
            Mode.SUBTLE,
        }
        labels = [w.text() for w in popup.findChildren(QLabel)]
        for expected in ("BASIC", "LEARNING", "Unknown", "Unlinked", "Known", "Saved"):
            assert expected in labels
        undo_key = hotkeys_here("Ctrl+Z")
        assert any("Right-click" in text and undo_key in text for text in labels)

        # Selecting Unknown words enables both stay-open checkboxes.
        popup.mode_buttons[Mode.UNKNOWN_WORDS].clicked.emit()
        qapp.processEvents()
        assert not popup.isVisible()

        window.local_view._open()
        qapp.processEvents()
        assert popup.isVisible()
        assert popup.dim_check.isEnabled()
        assert popup.arrows_check.isEnabled()

        # Toggling checkboxes MUST keep the popover open.
        popup.dim_check.click()
        qapp.processEvents()
        assert popup.isVisible()
        assert window.local_view._display.dim_known is True
        popup.arrows_check.click()
        qapp.processEvents()
        assert popup.isVisible()
        assert window.local_view._display.arrows is True

        # Follow Settings disables both checkboxes.
        popup.mode_buttons[None].clicked.emit()
        qapp.processEvents()
        window.local_view._open()
        qapp.processEvents()
        assert not popup.dim_check.isEnabled()
        assert not popup.arrows_check.isEnabled()
        window.local_view.dismiss()

        # Light theme restyles the popover cleanly.
        window.set_look(light)
        qapp.processEvents()
        window.local_view._open()
        qapp.processEvents()
        assert popup.styleSheet() == popover_style(LIGHT_PANEL)
        assert "background: #ffffff" in popup.styleSheet()
        window.local_view.dismiss()
    finally:
        window.close()
        window.deleteLater()


def test_direct_right_click_toggles_word_and_empty_space_opens_themed_menu(
    qapp: QApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    dark = CaptionLook().with_panel("dark", True)
    light = CaptionLook().with_panel("light", False)
    window = window_of(qapp, captions=2, look=dark)
    try:
        window.resize(900, 300)
        window.canvas.grab()
        qapp.processEvents()
        line, laid, box = window.canvas.placed[0]
        row = laid.rows[0]
        word_rect = row.rectangles(0, 1)[0].translated(box.left(), box.top() + row.top)
        toggled: list[tuple[int, int, int]] = []
        undone: list[bool] = []
        fake_knowledge = SimpleNamespace(
            known=lambda _entry: SimpleNamespace(known=False)
        )

        def _toggle(ln: Any, r: int, i: int, _s: Any, _f: Any) -> bool:
            toggled.append((ln.key, r, i))
            return True

        def _undo() -> bool:
            undone.append(True)
            return True

        fake_actions: Any = SimpleNamespace(
            learner=None,
            toggle=_toggle,
            undo=_undo,
        )
        fake_target = SimpleNamespace(
            words=SimpleNamespace(
                versions=(SimpleNamespace(status=WordStatus.NEW),),
                owner=SimpleNamespace(
                    tools=SimpleNamespace(
                        vocabulary=SimpleNamespace(knowledge=fake_knowledge)
                    )
                ),
                facts=(object(),),
                ranges=(SimpleNamespace(start=0, end=min(2, len(row.row.text))),),
            )
        )
        window.word_actions = fake_actions
        monkeypatch.setattr(
            mark_menu,
            "caption_word",
            lambda *_a, **_kw: fake_target,
        )

        # Right-click on spoken word toggles immediately with NO popup menu.
        pos = word_rect.center()
        event = QMouseEvent(
            QEvent.Type.MouseButtonPress,
            pos,
            window.mapToGlobal(pos.toPoint()).toPointF(),
            Qt.MouseButton.RightButton,
            Qt.MouseButton.RightButton,
            Qt.KeyboardModifier.NoModifier,
        )
        assert mark_menu.press(window, fake_actions, event) is True
        assert QApplication.activePopupWidget() is None
        assert len(toggled) == 1
        assert window._mark_feedback.undo_visible

        # Undo pill button triggers undo and hides itself.
        window._mark_feedback.undo_pill.undo_button.click()
        qapp.processEvents()
        assert undone == [True]
        assert not window._mark_feedback.undo_visible

        # Empty-space line menu uses the active panel theme.
        for look in (dark, light):
            window.set_look(look)
            menu = window._interactions.line_menu(
                line,
                copy="Copy",
                translated="Copy with translation",
                headed="Copy with time and language",
            )
            assert menu.styleSheet() == menu_style(look.background)
            menu.deleteLater()
    finally:
        window.close()
        window.deleteLater()


def test_mark_feedback_animations_complete_and_respect_reduced_motion(
    qapp: QApplication,
) -> None:
    now = [100.0]
    reduced = [False]
    window = window_of(qapp, captions=2)
    try:
        window.resize(900, 300)
        window.canvas.grab()
        qapp.processEvents()
        line, laid, _ = window.canvas.placed[0]
        row = laid.rows[0]
        word = row.row.text[:2]
        undone: list[bool] = []
        feedback = MarkFeedback(
            window,
            canvas=window.canvas,
            clock=lambda: now[0],
            reduced_motion=lambda: reduced[0],
            background=lambda: window.look.background,
            on_undo=lambda: undone.append(True),
        )

        # Normal motion: pulse/shimmer/float run, paint cleanly, then finish.
        feedback.trigger(line.key, row.index, 0, len(word), word, known=True)
        assert feedback.animating
        assert feedback.undo_visible
        assert feedback._timer.isActive()
        image = QImage(window.canvas.size(), QImage.Format.Format_ARGB32_Premultiplied)
        image.fill(Qt.GlobalColor.transparent)
        painter = QPainter(image)
        try:
            now[0] += 0.2
            feedback.paint(painter, window.canvas.placed)
        finally:
            painter.end()
        now[0] = 100.0 + (ANIMATION_MS + 50) / 1000.0
        feedback.step()
        assert not feedback.animating
        assert feedback.undo_visible
        now[0] = 100.0 + (UNDO_HOLD_MS + 50) / 1000.0
        feedback.step()
        assert not feedback.undo_visible
        assert not feedback._timer.isActive()

        # Reduced motion: skips paint animations, still shows Undo pill cleanly.
        reduced[0] = True
        feedback.trigger(line.key, row.index, 0, len(word), word, known=False)
        assert not feedback.animating
        assert feedback.undo_visible
        assert "unknown" in feedback.undo_pill.message.text()
        feedback.undo_pill.undo_button.click()
        assert undone == [True]
        assert not feedback.undo_visible
        feedback.stop()
    finally:
        window.close()
        window.deleteLater()


def test_caption_window_save_hotkeys_route_s_and_shift_s(
    qapp: QApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    window = window_of(qapp, captions=2)
    try:
        window.resize(900, 300)
        window.canvas.grab()
        qapp.processEvents()
        line = window.view.lines[0]
        window._pointer.hovered_line = line.key
        saved: list[int] = []
        opened: list[int] = []

        def _save_line(k: int, **_kw: Any) -> bool:
            saved.append(k)
            return True

        def _open_strip(k: int, **_kw: Any) -> object:
            opened.append(k)
            return object()

        monkeypatch.setattr(window, "save_line", _save_line)
        monkeypatch.setattr(window, "open_save_strip", _open_strip)

        plain_s = QKeyEvent(
            QEvent.Type.KeyPress, Qt.Key.Key_S, Qt.KeyboardModifier.NoModifier, "s"
        )
        window.keyPressEvent(plain_s)
        assert saved == [line.key]
        assert opened == []

        shift_s = QKeyEvent(
            QEvent.Type.KeyPress, Qt.Key.Key_S, Qt.KeyboardModifier.ShiftModifier, "S"
        )
        window.keyPressEvent(shift_s)
        assert opened == [line.key]

        # Auto-repeat Shift+S must not re-open the strip.
        repeat_s = QKeyEvent(
            QEvent.Type.KeyPress,
            Qt.Key.Key_S,
            Qt.KeyboardModifier.ShiftModifier,
            "S",
            True,
        )
        window.keyPressEvent(repeat_s)
        assert opened == [line.key]

        # Disabled line keys must not trigger Shift+S.
        window.local_keys.follow({}, {}, False)
        window.keyPressEvent(
            QKeyEvent(
                QEvent.Type.KeyPress,
                Qt.Key.Key_S,
                Qt.KeyboardModifier.ShiftModifier,
                "S",
            )
        )
        assert opened == [line.key]

        # Rebinding another LineKey to Shift+S must win over Save Strip.
        window.local_keys.follow({}, {"save": "s", "copy": "shift+s"}, True)
        window.keyPressEvent(
            QKeyEvent(
                QEvent.Type.KeyPress,
                Qt.Key.Key_S,
                Qt.KeyboardModifier.ShiftModifier,
                "S",
            )
        )
        assert opened == [line.key]
    finally:
        window.close()
        window.deleteLater()


def test_mark_feedback_stops_on_hide_and_lock(qapp: QApplication) -> None:
    window = window_of(qapp, captions=2)
    try:
        window.resize(900, 300)
        window.show()
        window.canvas.grab()
        qapp.processEvents()
        line = window.view.lines[0]

        # Hide stops timer and hides Undo pill.
        window._mark_feedback.trigger(line.key, 0, 0, 1, "x", known=True)
        assert window._mark_feedback.undo_visible
        assert window._mark_feedback._timer.isActive()
        window.hide()
        qapp.processEvents()
        assert not window._mark_feedback.undo_visible
        assert not window._mark_feedback._timer.isActive()

        # Lock stops timer and hides Undo pill.
        window.show()
        qapp.processEvents()
        window._mark_feedback.trigger(line.key, 0, 0, 1, "x", known=False)
        assert window._mark_feedback.undo_visible
        assert window._mark_feedback._timer.isActive()
        window.set_locked(True)
        qapp.processEvents()
        assert not window._mark_feedback.undo_visible
        assert not window._mark_feedback._timer.isActive()
    finally:
        window.set_locked(False)
        window.close()
        window.deleteLater()


def test_viewing_mode_popover_unknown_words_and_subtle_render_distinct_marks(
    qapp: QApplication,
) -> None:
    """Switching the real popover to Unknown words and Subtle passes SurfaceDisplay
    to CaptionMarks so rendered QTextCharFormat spans differ from Plain."""
    from tests.ui.fakes import chinese_tools
    from tools.recorded_captions import APP, MIC, clause, finished

    from polyglotic_desktop.core.listening.sources import SourceLabel
    from polyglotic_desktop.ui_next.caption_window import CaptionWindow
    from polyglotic_desktop.ui_next.views.caption_window import WindowChoices
    from polyglotic_desktop.ui_next.views.placement import Rect

    tools = chinese_tools()
    known_entry = tools.lookup("电脑")[0]
    tools.vocabulary.set_status(known_entry.entry_id, WordStatus.KNOWN)

    window = CaptionWindow(
        "app",
        APP,
        WindowChoices(translate_into="en", opacity=1.0),
        SourceLabel("Test", "#4dd0e1"),
        CaptionLook(background="#0a0c10", opacity=1.0),
        mic=MIC,
        areas=lambda: [Rect(0, 0, 1920, 1040)],
        learner=tools,
    )
    try:
        window.resize(900, 300)
        window.show()
        assert window.receive(finished("vm-1", clause("电脑游戏", "computer game")))
        qapp.processEvents()
        line = window.view.lines[0]

        def spans_for(mode: Mode) -> list[tuple[int, int, str, int]]:
            window.local_view._open()
            qapp.processEvents()
            popup = window.local_view._menu
            assert isinstance(popup, ViewingModePopover)
            popup.mode_buttons[mode].clicked.emit()
            qapp.processEvents()
            assert window.marks._display is not None
            assert window.marks._display.mode is mode
            return [
                (
                    s,
                    e,
                    fmt.foreground().color().name(),
                    int(fmt.underlineStyle().value),
                )
                for s, e, fmt in window.marks(line, 0)
            ]

        plain = spans_for(Mode.PLAIN)
        unknown = spans_for(Mode.UNKNOWN_WORDS)
        subtle = spans_for(Mode.SUBTLE)

        assert plain == []
        assert unknown != plain
        assert subtle != plain
        assert subtle != unknown
    finally:
        window.close()
        window.deleteLater()


@pytest.mark.parametrize(
    ("background", "original", "opacity"),
    [
        ("#0a0c10", "#ffffff", 1.0),
        ("#0a0c10", "#ffffff", 0.72),
        (LIGHT_PANEL, "#15171c", 1.0),
        (LIGHT_PANEL, "#15171c", 0.72),
    ],
)
def test_subtle_dim_known_keeps_clear_grey_separation_from_full_ink(
    qapp: QApplication, background: str, original: str, opacity: float
) -> None:
    """Dimmed known words sit at a legible neutral grey clearly separated from
    unmarked full-contrast unknown words on both Dark and Light panels."""
    from polyglotic_desktop.ui_next.render.caption_marks import (
        DIM_KNOWN_INK,
        RETAINED_INK,
        CaptionMarks,
        Panel,
    )
    from polyglotic_desktop.ui_next.views.contrast import (
        VIDEOS,
        _mix,
        contrast,
        luminance,
    )

    assert DIM_KNOWN_INK < RETAINED_INK
    marks = CaptionMarks(None)
    marks.set_look(
        marks.word_links,
        Panel(background=background, original=original, opacity=opacity),
    )
    dim = marks._format("dim", original).foreground().color().name()
    assert contrast(dim, background) >= 4.5
    for video in VIDEOS:
        assert contrast(dim, _mix(video, background, opacity)) >= 3.0
    l_full, l_dim = luminance(original), luminance(dim)
    assert max(l_full, l_dim) / max(0.001, min(l_full, l_dim)) >= 1.8
    # Unknown words stay unmarked in Subtle mode, so they keep full ink.
    from polyglotic_desktop.core.listening.display import CaptionRow, RowKind
    from polyglotic_desktop.ui_next.views.surface_display import (
        RowEvidence,
        SurfaceDisplay,
    )

    display = SurfaceDisplay(CaptionLook()).choose(Mode.SUBTLE)
    projected = display.project(
        (
            CaptionRow(
                text="hello world",
                kind=RowKind.ORIGINAL,
                language=None,
                clause=0,
                starts_clause=True,
            ),
        ),
        (RowEvidence(model=None),),
    )
    assert projected.rows[0].dimmed == ()
    assert projected.rows[0].dotted == ()
    assert projected.rows[0].highlighted == ()
