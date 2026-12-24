"""Tests for unified Viewing Mode popover and MarkFeedback on SidePanel & TranscriptWindow."""

from __future__ import annotations

from collections.abc import Callable
from contextlib import closing
from dataclasses import asdict
from queue import SimpleQueue
from typing import Any

from PySide6.QtCore import Qt
from PySide6.QtGui import QTextCharFormat
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QToolButton
from tests.learning.fakes import Clock
from tests.lexicon.sample import english_sample
from tests.test_word_actions import OLD, RUN
from tests.ui_next.made_up import EN, finished_updates
from tests.ui_next.test_side_panel import Session
from tests.ui_next.test_transcript_lookup import find
from tests.ui_next.test_transcript_window import DISCORD
from tests.ui_next.test_transcript_word_actions import context, viewers
from tools.recorded_captions import APP, MIC

from polyglotic_desktop.adapters.background_learning import BackgroundLearningStore
from polyglotic_desktop.adapters.sqlite_learning import SqliteLearningStore
from polyglotic_desktop.core.learning.vocabulary import Vocabulary
from polyglotic_desktop.core.lexicon.english import EnglishDictionary
from polyglotic_desktop.core.shared import WordStatus
from polyglotic_desktop.ports.learning import StoredStatus
from polyglotic_desktop.ui.learning import LearningTools
from polyglotic_desktop.ui.theme import MARGIN, palette
from polyglotic_desktop.ui_next.canvas_host import LiveReturnGlide
from polyglotic_desktop.ui_next.caption.view_menu import ViewingModePopover
from polyglotic_desktop.ui_next.kit import style
from polyglotic_desktop.ui_next.panel_glass import panel_stylesheet
from polyglotic_desktop.ui_next.transcript_window import TranscriptWindow
from polyglotic_desktop.ui_next.views.caption_window import CaptionLook
from polyglotic_desktop.ui_next.views.side_panel import docked_glass_palette
from polyglotic_desktop.ui_next.views.surface_display import SurfaceDisplayMode as Mode
from polyglotic_desktop.ui_next.views.transcript import Transcript, TranscriptChoices


def _sample_transcript() -> Transcript:
    found = Transcript(APP, EN, mic=MIC)
    for update in finished_updates(2):
        found.apply(update)
    return found


def test_unified_viewing_mode_button_and_popover_on_both_surfaces(
    qapp: QApplication,
) -> None:
    session = Session(qapp)
    previous = style.current()
    try:
        panel = session.open()
        panel.select_tab("transcript")
        panel.resize(400, 480)
        qapp.processEvents()

        # SidePanel has one unified trigger (no separate links_button).
        assert not hasattr(panel, "links_button")
        panel_btn = panel.findChild(QToolButton, "caption.side_panel.view")
        assert panel_btn is panel.local_view.button
        assert panel_btn.isVisible()

        # Dark & Light glass polarity restyles the popover cleanly.
        for light_panel in (False, True):
            look = CaptionLook().with_panel(
                "light" if light_panel else "dark", app_dark=not light_panel
            )
            panel.follow_look(look)
            QTest.mouseClick(panel_btn, Qt.MouseButton.LeftButton)
            qapp.processEvents()
            popup = QApplication.activePopupWidget()
            assert isinstance(popup, ViewingModePopover)
            popup.close()
            qapp.processEvents()

        # TranscriptWindow shares the same unified trigger + themed popover.
        window = TranscriptWindow(
            "Discord.exe",
            _sample_transcript(),
            DISCORD,
            TranscriptChoices(),
        )
        window.resize(720, 500)
        window.show()
        qapp.processEvents()
        try:
            assert not hasattr(window, "links_button")
            win_btn = window.findChild(QToolButton, "transcript_window.view")
            assert win_btn is window.local_view.button
            assert win_btn.isVisible()

            dark = style.Theme(tokens=dict(style.MARGIN_DARK), dark=True)
            light = style.Theme(
                asdict(palette("light")), MARGIN.heading_family, dark=False
            )
            for theme in (dark, light):
                window.set_theme(theme)
                QTest.mouseClick(win_btn, Qt.MouseButton.LeftButton)
                qapp.processEvents()
                popup = QApplication.activePopupWidget()
                assert isinstance(popup, ViewingModePopover)
                popup.close()
                qapp.processEvents()
        finally:
            window.close()
    finally:
        style.use(previous)
        session.close()


def test_mark_feedback_undo_pill_and_hide_stop_on_both_surfaces(
    qapp: QApplication,
) -> None:
    session = Session(qapp)
    try:
        panel = session.open()
        panel.select_tab("transcript")
        panel.resize(400, 480)
        qapp.processEvents()

        assert panel.canvas.mark_feedback is panel.mark_feedback
        panel.mark_feedback.trigger(1, 0, 0, 4, "word", known=True)
        assert panel.mark_feedback.undo_visible
        assert panel.mark_feedback._timer.isActive()
        panel.hide()
        qapp.processEvents()
        assert not panel.mark_feedback.undo_visible
        assert not panel.mark_feedback.animating
        assert not panel.mark_feedback._timer.isActive()

        window = TranscriptWindow(
            "Discord.exe",
            _sample_transcript(),
            DISCORD,
            TranscriptChoices(),
        )
        window.resize(720, 500)
        window.show()
        qapp.processEvents()
        try:
            assert window.list.mark_feedback is window._mark_feedback
            window._mark_feedback.trigger(1, 0, 0, 4, "word", known=False)
            assert window._mark_feedback.undo_visible
            assert window._mark_feedback._timer.isActive()
            window.hide()
            qapp.processEvents()
            assert not window._mark_feedback.undo_visible
            assert not window._mark_feedback.animating
            assert not window._mark_feedback._timer.isActive()
        finally:
            window.close()
    finally:
        session.close()


def test_unknown_words_and_subtle_project_ink_on_both_surfaces(
    qapp: QApplication,
) -> None:
    dictionary = EnglishDictionary(english_sample())

    def open_db(status: str) -> SqliteLearningStore:
        db = SqliteLearningStore(":memory:")
        db.save_status(StoredStatus(RUN, status, "learner", OLD))
        return db

    with closing(BackgroundLearningStore(lambda: open_db("new"))) as store:
        words = Vocabulary(store, dictionary.facts, "en-frequency", Clock())
        tools = LearningTools(words, dictionary)
        with viewers(qapp, tools) as (transcripts, panel_canvas):
            cap = transcripts.windows.windows["app"]
            panel = transcripts.side_panels.shown[cap]
            window = transcripts.shown["app"]
            for surface, canvas in ((panel, panel_canvas), (window, window.list)):
                line = canvas.lines[0]
                surface.local_view._choose_mode(Mode.UNKNOWN_WORDS)
                qapp.processEvents()
                assert canvas._state.display is not None
                assert canvas._state.display.mode is Mode.UNKNOWN_WORDS
                assert canvas._state.saved_word_marks._display is not None
                marks = canvas.marks(line, 0)
                assert any(
                    fmt.underlineStyle()
                    is QTextCharFormat.UnderlineStyle.SingleUnderline
                    for _, _, fmt in marks
                )

                surface.local_view._choose_mode(Mode.PLAIN)
                qapp.processEvents()
                assert canvas.marks(line, 0) == []

    with closing(BackgroundLearningStore(lambda: open_db("known"))) as store:
        words = Vocabulary(store, dictionary.facts, "en-frequency", Clock())
        tools = LearningTools(words, dictionary)
        with viewers(qapp, tools) as (transcripts, panel_canvas):
            cap = transcripts.windows.windows["app"]
            panel = transcripts.side_panels.shown[cap]
            window = transcripts.shown["app"]
            for surface, canvas in ((panel, panel_canvas), (window, window.list)):
                line = canvas.lines[0]
                surface.local_view._choose_mode(Mode.SUBTLE)
                qapp.processEvents()
                assert canvas._state.display is not None
                assert canvas._state.display.mode is Mode.SUBTLE
                assert canvas._state.saved_word_marks._display is not None
                # Subtle dims known words even with arrows OFF.
                assert canvas.marks(line, 0)


def test_right_click_toggles_known_with_undo_pill_on_both_surfaces(
    qapp: QApplication,
) -> None:
    dictionary = EnglishDictionary(english_sample())

    def open_db() -> SqliteLearningStore:
        db = SqliteLearningStore(":memory:")
        db.save_status(StoredStatus(RUN, "new", "learner", OLD))
        return db

    posts: SimpleQueue[Callable[[], None]] = SimpleQueue()
    options: dict[str, Any] = {"status_post": posts.put}
    with closing(BackgroundLearningStore(open_db)) as store:
        words = Vocabulary(store, dictionary.facts, "en-frequency", Clock(), **options)
        tools = LearningTools(words, dictionary)
        with viewers(qapp, tools) as (transcripts, panel_canvas):
            cap = transcripts.windows.windows["app"]
            panel = transcripts.side_panels.shown[cap]
            window = transcripts.shown["app"]

            assert context(panel_canvas, find(panel_canvas, "ran")[1].toPoint()) == []
            assert panel.mark_feedback.undo_visible
            posts.get(timeout=5)()
            assert words.status_of_entry(RUN).status is WordStatus.KNOWN

            assert context(window.list, find(window.list, "ran")[1].toPoint()) == []
            assert window._mark_feedback.undo_visible
            posts.get(timeout=5)()
            assert words.status_of_entry(RUN).status is WordStatus.NEW


def test_side_panel_compact_viewing_mode_trigger_fits_320px(
    qapp: QApplication,
) -> None:
    session = Session(qapp)
    try:
        panel = session.open()
        panel.select_tab("transcript")
        panel.resize(320, 480)
        qapp.processEvents()

        btn = panel.local_view.button
        assert btn.sizeHint().width() <= 44
        assert btn.isVisible()
        saved_tab = panel.tabs["saved"]
        saved_right = saved_tab.mapTo(panel, saved_tab.rect().topRight()).x()
        assert saved_right < btn.geometry().left()
        assert btn.geometry().right() < panel.popout_button.geometry().left()
        assert (
            panel.popout_button.geometry().right()
            < panel.close_button.geometry().left()
        )

        QTest.mouseClick(btn, Qt.MouseButton.LeftButton)
        qapp.processEvents()
        popup = QApplication.activePopupWidget()
        assert isinstance(popup, ViewingModePopover)
        popup.close()
    finally:
        session.close()


def test_dark_glass_session_play_uses_charcoal_glass() -> None:
    dark_theme = style.Theme(tokens=dict(style.MARGIN_DARK), dark=True)
    dark_look = CaptionLook().with_panel("dark", app_dark=True)
    dark_g = docked_glass_palette(dark_look)
    dark_sheet = panel_stylesheet(dark_theme, look=dark_look, docked=True)
    assert (
        f"QPushButton#SessionPlay {{ background: {dark_g.tint(0.24, 0.20)};"
        in dark_sheet
    )
    assert f"border: 1px solid {dark_g.tint(0.38, 0.34)};" in dark_sheet
    assert (
        f"QPushButton#SessionPlay:hover:enabled {{ background: {dark_g.tint(0.34, 0.28)};"
        in dark_sheet
    )
    assert f"QPushButton#SessionPlay {{ background: {dark_g.accent};" not in dark_sheet

    light_look = CaptionLook().with_panel("light", app_dark=False)
    light_g = docked_glass_palette(light_look)
    light_theme = style.Theme(
        asdict(palette("light")), MARGIN.heading_family, dark=False
    )
    light_sheet = panel_stylesheet(light_theme, look=light_look, docked=True)
    assert f"QPushButton#SessionPlay {{ background: {light_g.accent};" in light_sheet


def _many_lines_transcript() -> Transcript:
    found = Transcript(APP, EN, mic=MIC)
    for update in finished_updates(24):
        found.apply(update)
    return found


def test_side_panel_go_live_uses_shared_animated_glide(qapp: QApplication) -> None:
    session = Session(qapp)
    try:
        panel = session.open()
        panel.select_tab("transcript")
        panel.resize(400, 220)
        source = _many_lines_transcript()
        panel.follow({APP: (DISCORD, source)})
        panel.canvas.motion_reduced = lambda: False
        qapp.processEvents()
        panel.canvas.repaint()

        assert isinstance(panel.canvas._state.live_return_glide, LiveReturnGlide)
        panel.canvas.go_to_oldest()
        qapp.processEvents()
        assert not panel.model.scroll.following

        panel.go_live()
        assert panel.model.scroll.following
        assert panel.canvas._state.live_return_glide.running
        assert panel.canvas._state.live_return_glide.offset > 1.0

        # Manual wheel/scroll cancels the active glide cleanly.
        panel.canvas.scroll_by(24.0)
        assert not panel.canvas._state.live_return_glide.running

        # Reduced motion settles immediately with no animation.
        panel.canvas.motion_reduced = lambda: True
        panel.canvas.go_to_oldest()
        qapp.processEvents()
        panel.go_live()
        assert panel.model.scroll.following
        assert not panel.canvas._state.live_return_glide.running
        assert panel.canvas._state.live_return_glide.offset == 0.0
    finally:
        session.close()


def test_transcript_window_go_live_uses_shared_animated_glide(
    qapp: QApplication,
) -> None:
    window = TranscriptWindow(
        "Discord.exe",
        _many_lines_transcript(),
        DISCORD,
        TranscriptChoices(),
    )
    window.resize(720, 260)
    window.show()
    window.list.motion_reduced = lambda: False
    qapp.processEvents()
    window.list.repaint()
    try:
        assert isinstance(window.list._state.live_return_glide, LiveReturnGlide)
        window.list.go_to_oldest()
        qapp.processEvents()
        assert not window.transcript.scroll.following

        window.go_live()
        assert window.transcript.scroll.following
        assert window.list._state.live_return_glide.running
        assert window.list._state.live_return_glide.offset > 1.0

        window.hide()
        qapp.processEvents()
        assert not window.list._state.live_return_glide.running

        window.show()
        window.list.motion_reduced = lambda: True
        window.list.go_to_oldest()
        qapp.processEvents()
        window.go_live()
        assert window.transcript.scroll.following
        assert not window.list._state.live_return_glide.running
        assert window.list._state.live_return_glide.offset == 0.0
    finally:
        window.close()
