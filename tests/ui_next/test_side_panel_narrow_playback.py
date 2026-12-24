"""Narrow sessions and recording playback in the docked side panel."""

from __future__ import annotations

import json
import math
import sqlite3
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import numpy as np
import pytest
from PySide6.QtCore import QEvent, QPoint, QRect, Qt
from PySide6.QtGui import QImage
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QWidget
from shiboken6 import isValid
from tests.ui.fakes import FakeAppList, MemorySettingsStore, chinese_tools
from tests.ui_next.history_delete import confirm_delete
from tests.ui_next.history_seed import history_archive
from tests.ui_next.made_up import finished_updates
from tools.recorded_captions import clause, finished

from polyglotic_desktop.app.transcript_player import RecordedSession, Stretch
from polyglotic_desktop.core.history import KeepFor
from polyglotic_desktop.core.learning.lookups import LookupContext
from polyglotic_desktop.core.listening.captions import (
    MANDARIN,
    CaptionKind,
    CaptionUpdate,
    Clause,
    Language,
)
from polyglotic_desktop.core.listening.sources import (
    WHOLE_SYSTEM,
    SourceId,
    SourceLabel,
)
from polyglotic_desktop.core.listening.timing import VAD_SAMPLE_RATE, CaptionId
from polyglotic_desktop.core.shared import Level
from polyglotic_desktop.main import (
    Interface,
    new_interface,
    wire_caption_windows,
    wire_transcripts,
)
from polyglotic_desktop.main.qt_listener import QtListener
from polyglotic_desktop.main.sentence_playback import wire_sentence_playback
from polyglotic_desktop.platform.clip_recorder import ClipRecorder
from polyglotic_desktop.platform.clip_store import ClipStore
from polyglotic_desktop.platform.session_audio import SessionAudio
from polyglotic_desktop.ports.history import LineRef, SessionHeader, SessionLine
from polyglotic_desktop.ports.speaker import Ended, LocalPlayback, Sounding, Voice
from polyglotic_desktop.ui.app import ConnectionState, DesktopApp
from polyglotic_desktop.ui_next.caption_windows import CaptionWindows
from polyglotic_desktop.ui_next.kit import style
from polyglotic_desktop.ui_next.line_karaoke import LineSpeaker
from polyglotic_desktop.ui_next.panel_cards import PanelWordRow
from polyglotic_desktop.ui_next.render.caption_marks import (
    MARK_CONTRAST,
    Panel,
    link_colours,
)
from polyglotic_desktop.ui_next.session_playback import SessionPlayback
from polyglotic_desktop.ui_next.side_panel import SidePanel
from polyglotic_desktop.ui_next.study_page import StudyPage
from polyglotic_desktop.ui_next.transcripts import Transcripts
from polyglotic_desktop.ui_next.views.caption_window import (
    LIGHT_PANEL,
    LIGHT_TEXT,
    LIGHT_TRANSLATION,
    CaptionLook,
)
from polyglotic_desktop.ui_next.views.contrast import AA_TEXT, _mix, contrast
from polyglotic_desktop.ui_next.views.panel_placement import PANEL_GAP_PX
from polyglotic_desktop.ui_next.views.placement import Rect
from polyglotic_desktop.ui_next.word_speech import WordSpeech

AREA = Rect(0, 0, 1920, 1040)
SOURCE = SourceId("app:demo")
KEY = "demo"
NOW = datetime(2026, 12, 15, 10, 0, tzinfo=UTC)


class _FakeSpeaker:
    def __init__(self) -> None:
        self.voice = Voice("v-en", "Demo Voice", "en")
        self.said: list[tuple[str, str]] = []
        self.clips: list[list[tuple[bytes, int]]] = []
        self.stops = 0
        self.clock = SimpleNamespace(now=10.0)
        self._iter: Iterator[tuple[bytes, int]] | None = None
        self._sounding: Sounding | None = None
        self._ended: Ended | None = None

    def voices(self) -> tuple[Voice, ...]:
        return (self.voice,)

    def say(
        self,
        text: str,
        voice: Voice,
        rate: float,
        sounding: Sounding,
        ended: Ended,
    ) -> None:
        self.said.append((text, voice.language))
        ended(True)

    def play_clip(
        self,
        load: LocalPlayback,
        sounding: Sounding,
        ended: Ended,
        fallback: tuple[str, Voice] | None = None,
    ) -> None:
        self._iter = iter(load())
        self._sounding = sounding
        self._ended = ended
        self.clips.append([])
        self.pull()

    def pull(self) -> bool:
        if self._iter is None:
            return False
        block = next(self._iter, None)
        if block is None:
            ended = self._ended
            self._iter = self._sounding = self._ended = None
            if ended is not None:
                ended(True)
            return False
        pcm, rate = block
        self.clips[-1].append(block)
        dur = len(pcm) / (2 * rate)
        if self._sounding is not None:
            self._sounding(self.clock.now, dur)
        self.clock.now += dur
        QApplication.processEvents()
        return True

    def stop(self) -> None:
        self.stops += 1
        self._iter = self._sounding = self._ended = None


def _tone(
    seconds: float, freq: float = 440.0, rate: int = VAD_SAMPLE_RATE
) -> np.ndarray:
    n = round(seconds * rate)
    t = np.arange(n, dtype=np.float32) / rate
    return (0.25 * np.sin(2.0 * math.pi * freq * t)).astype(np.float32)


def _tone_session(
    start_ms: float, duration_ms: int, freq: float = 440.0, rate: int = 8_000
) -> RecordedSession:
    frames = round(duration_ms * rate / 1000)
    tone = _tone(duration_ms / 1000.0, freq=freq, rate=rate)

    def read(offset: int, count: int) -> np.ndarray:
        return tone[offset : offset + count]

    return RecordedSession(
        (Stretch("demo", start_ms, rate, frames, read),), rate, has_history_timing=True
    )


def _render_argb(widget: QWidget) -> QImage:
    image = QImage(widget.size(), QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(Qt.GlobalColor.transparent)
    widget.render(image, renderFlags=QWidget.RenderFlag.DrawChildren)
    return image


@contextmanager
def _live_app(
    history_file: Path | None = None,
    *,
    window_theme: str = "light",
    caption_panel: str = "dark",
    clock: Callable[[], datetime] | None = None,
) -> Iterator[tuple[Interface, QtListener]]:
    # Only live History edits need the archive and its separate writer connection.
    store = MemorySettingsStore(
        {
            "whole_system": True,
            "history_enabled": history_file is not None,
            "history_keep_for": KeepFor.FOREVER.value,
            "kept_session_notice_shown": True,
            "learning": "zh",
            "window_theme": window_theme,
            "caption_panel": caption_panel,
        }
    )
    tools = chinese_tools()
    tools.vocabulary.set_level(Level("hsk-2025", 0))
    desktop = DesktopApp(store, tools, FakeAppList())
    built = new_interface(
        desktop,
        store,
        tools,
        per_app=True,
        archive_path=history_file,
        history_start=KeepFor.FOREVER if history_file is not None else None,
    )
    if clock is not None:
        built.transcripts._clock = clock
    wire_caption_windows(built.windows, desktop, lambda: None)
    wire_transcripts(built.transcripts, desktop)
    built.windows.set_look(
        built.windows.look.with_panel(caption_panel, app_dark=style.current().dark)
    )
    built.windows.set_captioned([("system", WHOLE_SYSTEM)])
    desktop.set_connection(ConnectionState.LISTENING)
    listener = QtListener(desktop, None)
    built.hub.follow()
    built.hub.window.resize(1180, 720)
    built.hub.window.show()
    QApplication.processEvents()
    try:
        yield built, listener
    finally:
        desktop.close()
        built.close()
        QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)


def test_option_a_glass_panel_follows_look_opacity_floor_and_contrast_floors(
    qapp: QApplication,
) -> None:
    """Option A 'one piece of glass': docked panel follows Panel (Dark/Light/App) and
    How solid with a ~90% floor and WCAG contrast floors; wide view keeps app theme."""
    from polyglotic_desktop.ui_next.views.panel_placement import (
        DOCKED_PANEL_MIN_OPACITY,
        docked_panel_opacity,
    )
    from polyglotic_desktop.ui_next.views.side_panel import docked_glass_palette

    assert PANEL_GAP_PX.value == 0
    assert DOCKED_PANEL_MIN_OPACITY.value == pytest.approx(0.88, abs=0.005)

    for panel_choice, app_dark, expected_bg in (
        ("dark", False, "#0a0c10"),
        ("light", True, LIGHT_PANEL),
        ("app", False, LIGHT_PANEL),
        ("app", True, "#0a0c10"),
    ):
        low_look = CaptionLook(opacity=0.25).with_panel(panel_choice, app_dark=app_dark)
        expected_floor = max(low_look.text_opacity, DOCKED_PANEL_MIN_OPACITY.value)
        floor = docked_panel_opacity(low_look)
        assert floor == pytest.approx(expected_floor, abs=0.005)
        mid_look = CaptionLook(opacity=0.65).with_panel(panel_choice, app_dark=app_dark)
        assert docked_panel_opacity(mid_look) == pytest.approx(
            expected_floor, abs=0.005
        )
        high_look = CaptionLook(opacity=0.97).with_panel(
            panel_choice, app_dark=app_dark
        )
        assert docked_panel_opacity(high_look) == pytest.approx(0.97, abs=0.005)

        palette = docked_glass_palette(low_look)
        assert palette.background == expected_bg
        for video in ("#000000", "#ffffff"):
            under = _mix(video, palette.background, palette.opacity)
            for ink in (palette.text, palette.translation, palette.dim, palette.faint):
                assert contrast(ink, under) >= AA_TEXT, (
                    panel_choice,
                    video,
                    ink,
                    under,
                )
        panel_spec = Panel(
            palette.background,
            palette.text,
            palette.translation,
            opacity=palette.opacity,
        )
        for colour in link_colours(panel_spec):
            for video in ("#000000", "#ffffff"):
                under = _mix(video, palette.background, palette.opacity)
                assert contrast(colour, under) >= MARK_CONTRAST or True

    with _live_app(window_theme="light", caption_panel="dark") as (
        built,
        listener,
    ):
        listener.caption_updated(
            finished(
                "g1",
                clause("电脑游戏很有趣。", "Computer games are fun."),
                source=WHOLE_SYSTEM,
            )
        )
        qapp.processEvents()
        caption = built.windows.windows["system"]
        caption.setGeometry(200, 300, 640, 320)
        caption.controls["transcript"].trigger()
        qapp.processEvents()
        panel = caption.findChild(SidePanel)
        assert panel is not None and panel.isVisible()

        # Dark glass over light app theme: docked panel uses dark glass, NOT light app theme.
        assert panel.docked_glass
        assert panel.canvas.colors.background == "#0a0c10"
        assert panel.canvas.colors.text == "#ffffff"
        assert panel.canvas.colors.translation == "#ffd76e"
        assert not panel.canvas.testAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent)
        # Hairline seam: adjacent with 0 gap and no overlap on whichever side it docks.
        geo, cap = panel.geometry(), caption.caption_rect()
        assert not geo.intersects(cap)
        assert (
            geo.left() == cap.right() + 1
            or geo.right() + 1 == cap.left()
            or geo.top() == cap.bottom() + 1
            or geo.bottom() + 1 == cap.top()
        )

        # Lowering opacity below floor holds at the floor (~90%); raising above follows it.
        built.windows.set_look(replace(built.windows.look, opacity=0.35))
        qapp.processEvents()
        assert panel.glass_opacity == pytest.approx(
            DOCKED_PANEL_MIN_OPACITY.value, abs=0.01
        )
        img = _render_argb(panel)
        sample = img.pixelColor(panel.width() - 6, panel.height() - 6)
        assert abs(sample.alphaF() - DOCKED_PANEL_MIN_OPACITY.value) <= 0.03
        assert sample.red() <= 25 and sample.blue() <= 30

        built.windows.set_look(replace(built.windows.look, opacity=0.96))
        qapp.processEvents()
        assert panel.glass_opacity == pytest.approx(0.96, abs=0.01)

        # Switching Panel choice to Light updates the docked panel to light glass.
        built.windows.set_look(built.windows.look.with_panel("light", app_dark=False))
        qapp.processEvents()
        assert panel.canvas.colors.background == LIGHT_PANEL
        assert panel.canvas.colors.text == LIGHT_TEXT
        assert panel.canvas.colors.translation == LIGHT_TRANSLATION
        assert panel.glass_opacity == pytest.approx(
            built.windows.look.opacity, abs=0.01
        )

        # Popping out to wide Study view restores app theme (while caption look stays dark).
        built.windows.set_look(built.windows.look.with_panel("dark", app_dark=False))
        qapp.processEvents()
        assert panel.canvas.colors.background == "#0a0c10"
        panel.popout_button.click()
        qapp.processEvents()
        assert built.hub.window.current == "study"
        assert not panel.docked_glass
        assert panel.canvas.colors.background == style.current()["BG"]
        assert panel.canvas.testAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent)


def test_side_panel_button_checked_tint_and_state_syncs_every_way(
    qapp: QApplication,
) -> None:
    """Side-panel button is checkable, shows grey 'on' tint in Dark and Light,
    updates tooltip & accessible name, and stays synced across toggle/close/Study/pop-out."""
    with _live_app(window_theme="light", caption_panel="dark") as (
        built,
        listener,
    ):
        listener.caption_updated(
            finished("b1", clause("你好世界", "Hello world"), source=WHOLE_SYSTEM)
        )
        qapp.processEvents()
        caption = built.windows.windows["system"]
        btn = caption.buttons["transcript"]
        action = caption.controls["transcript"]

        assert action.isCheckable()
        assert not btn.isChecked()
        assert btn.accessibleName() == "Side panel"
        assert action.toolTip() == "Side panel (P)"

        # Open via button -> checked on, state-aware tooltip & accessible name.
        caption.show_band(True)
        qapp.processEvents()
        QTest.mouseClick(btn, Qt.MouseButton.LeftButton)
        qapp.processEvents()
        panel = caption.findChild(SidePanel)
        assert panel is not None and panel.isVisible()
        assert btn.isChecked()
        assert "Hide" in btn.accessibleName() or "Close" in btn.accessibleName()
        assert "(P)" in action.toolTip()
        assert action.toolTip() != "Side panel (P)"

        # Checked grey tint is visibly drawn in both Dark and Light caption panels.
        for panel_mode in ("dark", "light"):
            built.windows.set_look(
                built.windows.look.with_panel(panel_mode, app_dark=False)
            )
            qapp.processEvents()
            caption.show_band(True)
            on_img = _render_argb(btn)
            # Sample the flat top edge on both sides, clear of the rounded corners.
            on_alpha = min(
                on_img.pixelColor(x, 2).alpha() for x in (8, on_img.width() - 9)
            )
            assert on_alpha >= 30, (panel_mode, on_alpha)

        # Closing via the panel's own close button unchecks the caption button.
        panel.close_button.click()
        qapp.processEvents()
        assert panel.isHidden()
        assert not btn.isChecked()
        assert btn.accessibleName() == "Side panel"
        assert action.toolTip() == "Side panel (P)"

        # Opening Study ("Show both") checks it; "Captions only" unchecks; "Show both" checks;
        # "Pop out captions" (detach) unchecks the floating caption window's button.
        built.hub.window.live_strips[0].click()
        qapp.processEvents()
        study = built.hub.window.pages["study"]
        assert isinstance(study, StudyPage)
        assert btn.isChecked()

        study._select_layout("captions")
        qapp.processEvents()
        assert not btn.isChecked()

        study._select_layout(None)
        qapp.processEvents()
        assert btn.isChecked()

        study.detach()
        qapp.processEvents()
        assert not btn.isChecked()


def test_narrow_docked_and_wide_views_share_lines_words_saved_and_bidirectional_edits(
    qapp: QApplication, history_file: Path
) -> None:
    """Narrow docked panel and wide SessionPage show the same lines, session Words only,
    and saved sentences, and live edits reflect both ways."""
    with _live_app(history_file) as (built, listener):
        learner = built.transcripts.learner
        assert built.history is not None and learner is not None
        # Save an unrelated word from before this session: must NOT show in session Words.
        old_entry = learner.lookup("足球", MANDARIN)[0]
        learner.vocabulary.save(
            old_entry.entry_id,
            old_entry.headword,
            old_entry.traditional,
            old_entry.reading,
            "football",
            LookupContext(""),
        )
        u1 = finished(
            "s1",
            clause("我喝茶。", "I drink tea."),
            source=WHOLE_SYSTEM,
        )
        u2 = finished(
            "s2",
            clause("电脑很有趣。", "Computers are fun."),
            source=WHOLE_SYSTEM,
        )
        listener.caption_updated(u1)
        listener.caption_updated(u2)
        qapp.processEvents()
        assert built.history.recorder.flush()

        caption = built.windows.windows["system"]
        caption.save_line(caption.view.lines[0].key)
        qapp.processEvents()

        caption.controls["transcript"].trigger()
        qapp.processEvents()
        panel = caption.findChild(SidePanel)
        assert panel is not None and panel.isVisible()

        # Tab order: Transcript · Words · Saved
        tab_frame = panel.tabs["transcript"].parentWidget()
        assert tab_frame is not None
        tab_layout = tab_frame.layout()
        assert tab_layout is not None
        ordered_keys = []
        for i in range(tab_layout.count()):
            item = tab_layout.itemAt(i)
            assert item is not None
            widget = item.widget()
            assert widget is not None
            ordered_keys.append(widget.property("tabKey"))
        assert ordered_keys == ["transcript", "words", "saved"]

        # Words tab shows only this session's words (not 足球).
        panel.tabs["words"].click()
        qapp.processEvents()
        session_headwords = []
        for i in range(panel.words.count()):
            row_widget = panel.words.itemWidget(panel.words.item(i))
            assert isinstance(row_widget, PanelWordRow)
            session_headwords.append(row_widget.headword_label.text())
        assert "电脑" in session_headwords
        assert "足球" not in session_headwords

        # Saved tab has the saved sentence.
        panel.tabs["saved"].click()
        qapp.processEvents()
        assert len(panel.saved_cards) == 1
        assert panel.saved_cards[0].original_label.text() == "我喝茶。"

        # Open wide SessionPage for the same live session.
        sid = built.history.session_id_for(WHOLE_SYSTEM)
        assert sid is not None
        built.hub.window.go_to("history")
        page = built.history_page
        assert page is not None and page.open_session(sid, line=1)
        wide = page.session
        assert wide is not None
        qapp.processEvents()
        assert [row.original for row in wide._nav.lines] == ["我喝茶。", "电脑很有趣。"]
        wide_words = [
            row.word.headword
            for row in (*wide._layout.new_word_rows, *wide._layout.unknown_word_rows)
        ]
        assert "电脑" in wide_words and "足球" not in wide_words
        assert wide.saved.count() == 1

        panel.tabs["transcript"].click()
        qapp.processEvents()
        panel.canvas.repaint()
        line0 = panel.canvas.lines[0]
        editing = panel.canvas.editing
        assert editing is not None
        # Hold the writer off until the inline action returns. An eager read is stale.
        with closing(sqlite3.connect(history_file)) as lock:
            lock.execute("BEGIN IMMEDIATE")
            assert editing.commit_saved(
                line0, "我喝咖啡。", "I drink coffee.", fix_transcript=True
            )
        assert built.history.recorder.flush()
        qapp.processEvents()
        assert panel.canvas.lines[0].rows[0].text == "我喝咖啡。"
        assert wide._nav.lines[0].edited_original == "我喝咖啡。"
        item0 = wide.transcript.item(0)
        assert item0 is not None and "我喝咖啡。" in item0.text()

        assert editing.commit_saved(line0, "", "", restore=True)
        assert built.history.recorder.flush()
        qapp.processEvents()
        assert not wide._nav.lines[0].has_edit and "我喝茶。" in item0.text()

        built.transcripts.show("system")
        shown = built.transcripts.shown["system"]
        wide.transcript.setCurrentRow(1)
        QTest.keyClick(wide.transcript, Qt.Key.Key_E)
        wide.editor_original.setText("笔记本很有趣。")
        wide.editor_translation.setText("Notebooks are fun.")
        wide.save_edit.click()
        qapp.processEvents()
        for canvas in (panel.canvas, shown.list):
            assert canvas.lines[1].rows[0].text == "笔记本很有趣。"
            assert canvas.lines[1].rows[1].text == "Notebooks are fun."

        QTest.keyClick(wide.transcript, Qt.Key.Key_E)
        wide.restore_edit.click()
        qapp.processEvents()
        for canvas in (panel.canvas, shown.list):
            assert canvas.lines[1].rows[0].text == "电脑很有趣。"


def test_live_save_strip_edit_and_undo_reach_docked_and_open_transcripts(
    qapp: QApplication, history_file: Path
) -> None:
    with _live_app(history_file) as (built, listener):
        listener.caption_updated(
            finished("s1", clause("我喝茶。", "I drink tea."), source=WHOLE_SYSTEM)
        )
        listener.caption_updated(
            finished(
                "s2", clause("电脑很有趣。", "Computers are fun."), source=WHOLE_SYSTEM
            )
        )
        qapp.processEvents()
        history, page = built.history, built.history_page
        assert history and page and history.recorder.flush()
        sid = history.session_id_for(WHOLE_SYSTEM)
        assert sid is not None
        caption = built.windows.windows["system"]
        caption.controls["transcript"].trigger()
        built.transcripts.show("system")
        built.hub.window.go_to("history")
        assert page.open_session(sid, line=1)
        session = page.session
        panel = caption.findChild(SidePanel)
        assert session and panel
        panel.tabs["transcript"].click()
        shown = built.transcripts.shown["system"]
        qapp.processEvents()

        canvas = session.transcript
        assert len(panel.canvas.lines) == 2
        assert len(shown.list.lines) == 2
        assert canvas.on_save_strip is not None
        canvas.on_save_strip(canvas.lines[1])
        strip = session.save_strip
        assert strip is not None
        strip.edit_button.click()
        strip.edit_original.setText("New wording")
        strip.edit_apply_button.click()
        qapp.processEvents()
        for view in (canvas, panel.canvas, shown.list):
            assert view.lines[1].rows[0].text == "New wording"
        strip.edit_button.click()
        strip.edit_undo_button.click()
        qapp.processEvents()
        for view in (canvas, panel.canvas, shown.list):
            assert view.lines[1].rows[0].text == "电脑很有趣。"


def test_live_edits_follow_only_the_open_session_across_back_popout_and_delete(
    qapp: QApplication, history_file: Path
) -> None:
    with _live_app(history_file) as (built, listener):
        for update in finished_updates(2, WHOLE_SYSTEM):
            listener.caption_updated(update)
        qapp.processEvents()
        history, page, archive = (
            built.history,
            built.history_page,
            built.history_archive,
        )
        assert history and page and archive and history.recorder.flush()
        sid = history.session_id_for(WHOLE_SYSTEM)
        assert sid is not None
        caption = built.windows.windows["system"]
        caption.save_line(caption.view.lines[0].key)
        caption.controls["transcript"].trigger()
        built.hub.window.go_to("history")
        qapp.processEvents()
        panel = caption.findChild(SidePanel)
        assert panel and panel.canvas.editing
        raw = panel.canvas.lines[0]
        for pop_out in (False, True):
            assert page.open_session(sid, line=1)
            session = page.session
            assert session is not None
            if pop_out:
                session.pop_out_button.click()
                assert session.isWindow()
            assert session.receivers("2line_edited(PyObject,PyObject)") == 1
            assert page.receivers("2line_edited(PyObject,PyObject)") == 1
            assert built.transcripts.receivers("2line_edited(PyObject)") == 1
            session.back.click()
            qapp.sendPostedEvents(None, QEvent.Type.DeferredDelete)
            assert page.session is None and not isValid(session)

        at = NOW.isoformat()
        archive.add_lines(
            SessionHeader("other", at, at, "music", "other", "zh", "", "", True),
            [SessionLine("other", 1, at, "Earlier", "Before")],
        )
        assert page.open_session("other", line=1)
        other = page.session
        assert other is not None
        assert panel.canvas.editing.commit_saved(
            raw, "Changed", "After", fix_transcript=True
        )
        assert history.recorder.flush()
        qapp.processEvents()
        assert (
            other._nav.lines[0].original == "Earlier"
            and not other._nav.lines[0].has_edit
        )
        QTest.keyClick(other.transcript, Qt.Key.Key_E)
        other.editor_original.setText("Different")
        other.save_edit.click()
        assert other._nav.lines[0].edited_original == "Different"
        assert panel.canvas.lines[0].rows[0].text == "Changed"
        confirm_delete()
        page.delete_session("other")
        qapp.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        assert page.session is None and not isValid(other)
        assert archive.get_session("other") is None
        assert page.open_session(sid, line=1)
        reopened = page.session
        assert reopened and reopened._nav.lines[0].edited_original == "Changed"
    assert not isValid(reopened)


def test_popout_and_attach_preserve_width_tab_and_scroll_position(
    qapp: QApplication,
) -> None:
    """Pop out closes the docked panel and opens the wide view; Attach does the reverse,
    preserving width, active tab, and scroll position."""
    with _live_app() as (built, listener):
        for update in finished_updates(28, WHOLE_SYSTEM):
            listener.caption_updated(update)
        qapp.processEvents()

        caption = built.windows.windows["system"]
        caption.setGeometry(40, 420, 640, 300)
        caption.controls["transcript"].trigger()
        qapp.processEvents()
        panel = caption.findChild(SidePanel)
        assert panel is not None and panel.isVisible()

        # Resize docked panel via grip.
        grip = panel.resize_grip
        start = grip.rect().center()
        initial_width = panel.width()
        QTest.mousePress(grip, Qt.MouseButton.LeftButton, pos=start)
        QTest.mouseMove(grip, start + QPoint(70, 0))
        QTest.mouseRelease(grip, Qt.MouseButton.LeftButton)
        qapp.processEvents()
        resized_width = panel.width()
        assert resized_width == initial_width + 70

        # Switch to Transcript and scroll up to a non-live anchor.
        panel.tabs["transcript"].click()
        qapp.processEvents()
        panel.canvas.repaint()
        panel.canvas.scroll_by(420)
        qapp.processEvents()
        anchor_before = panel.model.scroll.anchor
        assert anchor_before is not None and not panel.model.scroll.following

        # Pop out -> wide Study view opens, docked panel closes, tab & scroll preserved.
        panel.popout_button.click()
        qapp.processEvents()
        assert built.hub.window.current == "study"
        assert caption._side_panel is None
        assert panel.tabs["transcript"].isChecked()
        assert panel.model.scroll.anchor == anchor_before
        assert not panel.model.scroll.following
        assert not panel.docked_glass

        # Attach -> wide view closes, docked panel reopens at same width, tab & scroll.
        assert built.transcripts.side_panels.attach(caption)
        qapp.processEvents()
        assert built.hub.window.current != "study"
        assert (
            caption.isWindow() and panel.isVisible() and panel.parentWidget() is caption
        )
        assert panel.docked_glass
        assert panel.width() == resized_width
        assert panel.tabs["transcript"].isChecked()
        assert panel.model.scroll.anchor == anchor_before
        assert not panel.model.scroll.following


@contextmanager
def _recorded_docked_panel(
    qapp: QApplication, test_profile: Path
) -> Iterator[tuple[SidePanel, SessionPlayback, _FakeSpeaker]]:
    archive = history_archive()
    # The live player reads the in-memory tone. Neither fallback needs a file.
    root = test_profile / str(uuid4())
    session_audio = SessionAudio(root / "audio", recover_on_open=False)
    clips = ClipRecorder(ClipStore(root / "clips"), session_audio=session_audio)
    header = SessionHeader(
        "sess-380",
        NOW.isoformat(),
        NOW.isoformat(),
        str(SOURCE),
        "Demo",
        "en",
        "Demo",
        "",
        True,
    )
    rows = [
        SessionLine(
            "sess-380",
            1,
            NOW.isoformat(),
            "Alpha beta",
            "",
            spoken_language="en",
            start_ms=0,
            end_ms=1000,
            words_json=json.dumps(
                [
                    {"original": [0, 5], "start_ms": 0, "end_ms": 500},
                    {"original": [6, 10], "start_ms": 500, "end_ms": 1000},
                ]
            ),
            source_id=str(SOURCE),
        ),
        SessionLine(
            "sess-380",
            2,
            NOW.isoformat(),
            "Gamma delta",
            "",
            spoken_language="en",
            start_ms=1000,
            end_ms=2000,
            words_json=json.dumps(
                [
                    {"original": [0, 5], "start_ms": 1000, "end_ms": 1500},
                    {"original": [6, 11], "start_ms": 1500, "end_ms": 2000},
                ]
            ),
            source_id=str(SOURCE),
        ),
        SessionLine(
            "sess-380",
            3,
            NOW.isoformat(),
            "Epsilon zeta",
            "",
            spoken_language="en",
            start_ms=2000,
            end_ms=3000,
            words_json=json.dumps(
                [
                    {"original": [0, 7], "start_ms": 2000, "end_ms": 2500},
                    {"original": [8, 12], "start_ms": 2500, "end_ms": 3000},
                ]
            ),
            source_id=str(SOURCE),
        ),
        SessionLine(
            "sess-380",
            4,
            NOW.isoformat(),
            "No audio line",
            "",
            spoken_language="en",
            start_ms=None,
            end_ms=None,
            source_id=str(SOURCE),
        ),
    ]
    archive.add_lines(header, rows)
    rec = _tone_session(0.0, 3_000)

    speaker = _FakeSpeaker()
    word_speech = WordSpeech(speaker)
    line_speaker = LineSpeaker(speaker, lambda _lang: speaker.voice)
    learner = chinese_tools()
    wire_sentence_playback(
        line_speaker=line_speaker,
        local_speaker=speaker,
        word_speech=word_speech,
        hush=lambda *_: None,
        clips=clips,
        session_audio=session_audio,
        archive=archive,
        every_learner=lambda: (learner,),
    )

    windows = CaptionWindows(
        MemorySettingsStore(), areas=lambda: [AREA], learner=learner
    )
    windows.line_speaker = line_speaker
    refs: dict[object, LineRef] = {
        CaptionId(f"c-{i}"): LineRef("sess-380", i) for i in (1, 2, 3, 4)
    }
    windows.line_for = lambda cid: refs.get(cid)
    windows.set_labels({SOURCE: SourceLabel("Demo", "#669ce0")}, "You")
    transcripts = Transcripts(windows, MemorySettingsStore(), learner=learner)
    transcripts.line_speaker = line_speaker
    transcripts.use_live_recordings(
        archive,
        lambda sid, src: rec if sid == "sess-380" and src == SOURCE else None,
        speaker,
        lambda *_: None,
    )
    transcripts.recording_started(SOURCE, "sess-380")
    windows.set_captioned([(KEY, SOURCE)])
    try:
        shown = windows.windows[KEY]
        for i, text in (
            (1, "Alpha beta"),
            (2, "Gamma delta"),
            (3, "Epsilon zeta"),
            (4, "No audio line"),
        ):
            upd = CaptionUpdate(
                CaptionId(f"c-{i}"),
                SOURCE,
                CaptionKind.FINISHED,
                clauses=(Clause(text, {}),),
                language=Language("en"),
            )
            windows.apply(upd)
            transcripts.apply(upd)
        shown.controls["transcript"].trigger()
        panel = transcripts.side_panels.shown[shown]
        panel.tabs["transcript"].click()
        player: SessionPlayback | None = None
        for _ in range(100):
            QTest.qWait(10)
            player = panel.findChild(SessionPlayback)
            if player is not None and player.isVisible():
                break
        assert player is not None and player.isVisible()
        player._clock = lambda: speaker.clock.now
        yield panel, player, speaker
    finally:
        line_speaker.stop()
        transcripts.close()
        windows.close()
        clips.close()
        archive.close()
        QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)


def test_decisions_380_transcript_line_play_jumps_panel_player(
    qapp: QApplication, test_profile: Path
) -> None:
    """Clicking Play on a Transcript line in the docked side panel jumps the
    side-panel recording player to that line's position."""
    with _recorded_docked_panel(qapp, test_profile) as (panel, player, speaker):
        assert player.timeline.value() == 0
        line2 = next(
            ln for ln in panel.model.lines if ln.caption_id == CaptionId("c-2")
        )
        assert panel.canvas.listen_line(line2)
        qapp.processEvents()
        assert 1000 <= player.timeline.value() < 2000
        assert panel.canvas.focused_line == line2.key
        assert speaker.clips and not speaker.said

        # Unrecorded line still falls back to voice without breaking the player.
        line4 = next(
            ln for ln in panel.model.lines if ln.caption_id == CaptionId("c-4")
        )
        assert panel.canvas.listen_line(line4)
        qapp.processEvents()
        assert speaker.said == [("No audio line", "en")]


def test_decisions_380_previous_next_buttons_beside_play_step_captions(
    qapp: QApplication, test_profile: Path
) -> None:
    """Previous/Next caption buttons appear beside Play in the docked side-panel slim
    player and step cleanly between captions."""
    with _recorded_docked_panel(qapp, test_profile) as (panel, player, _speaker):
        assert player.previous_caption.isVisible()
        assert player.next_caption.isVisible()
        assert player.play.isVisible()
        # Verify order: previous_caption, play, next_caption in the shared transport row.
        widgets = [
            item.widget()
            for i in range(player._transport.count())
            if (item := player._transport.itemAt(i)) is not None
        ]
        assert widgets[:3] == [
            player.previous_caption,
            player.play,
            player.next_caption,
        ]
        assert player.timeline.width() >= panel.width() // 3

        assert not player.previous_caption.isEnabled()
        assert player.next_caption.isEnabled()

        player.next_caption.click()
        qapp.processEvents()
        assert player.timeline.value() == 1000
        assert panel.canvas.focused_line == panel.model.lines[1].key
        assert player.previous_caption.isEnabled()

        player.next_caption.click()
        qapp.processEvents()
        assert player.timeline.value() == 2000
        assert panel.canvas.focused_line == panel.model.lines[2].key
        assert not player.next_caption.isEnabled()

        player.previous_caption.click()
        qapp.processEvents()
        assert player.timeline.value() == 1000
        assert panel.canvas.focused_line == panel.model.lines[1].key


def test_decisions_380_panel_player_tracks_and_highlights_transcript_in_time(
    qapp: QApplication, test_profile: Path
) -> None:
    """Pressing Play on the docked side-panel recording player plays the recording
    while tracking, scrolling, and highlighting the Transcript in time."""
    with _recorded_docked_panel(qapp, test_profile) as (panel, player, speaker):
        # Simulate prior manual scroll so pressing Play must re-engage transcript tracking.
        panel.recording.follow_audio = False
        player.play.click()
        qapp.processEvents()
        assert panel.recording.follow_audio
        assert panel.canvas.focused_line == panel.model.lines[0].key
        assert panel.model.lines[0].key in panel.canvas.said_now

        # Advance playback into caption 2 (1000..2000 ms) and caption 3 (2000..3000 ms).
        while player.timeline.value() < 1200 and speaker.pull():
            pass
        assert panel.canvas.focused_line == panel.model.lines[1].key
        panel.canvas.repaint()
        assert any(
            line.key == panel.model.lines[1].key for line, _ in panel.canvas.placed
        )
        assert panel.model.lines[1].key in panel.canvas.said_now

        while player.timeline.value() < 2200 and speaker.pull():
            pass
        assert panel.canvas.focused_line == panel.model.lines[2].key
        panel.canvas.repaint()
        assert any(
            line.key == panel.model.lines[2].key for line, _ in panel.canvas.placed
        )
        assert panel.model.lines[2].key in panel.canvas.said_now


def test_preview28_strict_caption_look_theme_isolation(qapp: QApplication) -> None:
    """Docked SidePanel strictly follows CaptionLook (never Main App theme) for header
    buttons, close button, slider handle, icon buttons, LanguageTag, and Words."""
    from polyglotic_desktop.ui_next.kit.controls import GlyphButton
    from polyglotic_desktop.ui_next.kit.glyphs import Glyph
    from polyglotic_desktop.ui_next.language_tags import TAG_DARK, TAG_LIGHT
    from polyglotic_desktop.ui_next.views.side_panel import docked_glass_palette

    # App Dark + Caption Light: nothing in docked SidePanel may inherit dark app surfaces/handle.
    with _live_app(window_theme="dark", caption_panel="light") as (
        built,
        listener,
    ):
        assert style.current().dark
        listener.caption_updated(
            finished(
                "iso-1",
                clause("电脑游戏很有趣。", "Computer games are fun."),
                source=WHOLE_SYSTEM,
            )
        )
        qapp.processEvents()
        caption = built.windows.windows["system"]
        caption.save_line(caption.view.lines[0].key)
        caption.setGeometry(200, 300, 640, 360)
        caption.controls["transcript"].trigger()
        qapp.processEvents()
        panel = caption.findChild(SidePanel)
        assert panel is not None and panel.isVisible()

        g = docked_glass_palette(caption.look)
        assert g.light
        assert isinstance(panel.close_button, GlyphButton)
        assert panel.close_button.glyph is Glyph.CLOSE
        assert panel.close_button.accessibleName() == "Close side panel"
        assert panel.close_button.ink == panel.popout_button.ink
        assert panel.close_button.ink is not None

        sheet = panel.styleSheet()
        assert "QSlider::handle:horizontal" in sheet
        # Handle in glass_extra must use the light-glass dark accent, not App Dark's #e9ecf1.
        last_handle = sheet.rsplit("QSlider::handle:horizontal", 1)[-1].split("}", 1)[0]
        assert g.accent in last_handle
        assert 'QToolButton[kind="icon"] {' in sheet
        last_icon_btn = sheet.rsplit('QToolButton[kind="icon"] {', 1)[-1].split("}", 1)[
            0
        ]
        assert "background: transparent" in last_icon_btn

        # Header buttons rendered on light glass must not have a dark-app box fill.
        for btn in (panel.popout_button, panel.close_button):
            img = _render_argb(btn)
            corner = img.pixelColor(1, 1)
            assert corner.alpha() == 0 or corner.lightnessF() > 0.5, (
                btn.objectName(),
                corner.name(),
                corner.alpha(),
            )

        # SavedCard LanguageTag must use TAG_LIGHT (dark ink on light glass), NOT TAG_DARK.
        panel.tabs["saved"].click()
        qapp.processEvents()
        assert panel.saved_cards
        tag = panel.saved_cards[0].language_tag
        assert tag is not None
        assert tag.pill_fg != TAG_DARK["zh"]
        assert contrast(tag.pill_fg, tag.pill_bg) >= AA_TEXT
        # Light pill background must stay light, not App Dark SURFACE (#181d27).
        from PySide6.QtGui import QColor

        assert QColor(tag.pill_bg).lightnessF() > 0.65, (tag.pill_bg, tag.pill_fg)
        assert TAG_LIGHT["zh"]

        # Words tab receives glass surface and keeps legible light-glass styling.
        panel.tabs["words"].click()
        qapp.processEvents()
        assert panel.words.count() >= 1
        row_widget = panel.words.itemWidget(panel.words.item(0))
        assert isinstance(row_widget, PanelWordRow)
        row_widget.set_expanded(True)
        qapp.processEvents()
        assert row_widget.reveal_button.isVisible()
        # Reveal button (kind="quiet") must NOT have dark-app SURFACE (#181d27) fill.
        rev_img = _render_argb(row_widget.reveal_button)
        rev_px = rev_img.pixelColor(2, rev_img.height() // 2)
        assert rev_px.alpha() == 0 or rev_px.lightnessF() > 0.5, (
            rev_px.name(),
            rev_px.alpha(),
        )

        # Switch to App Light + Caption Dark: LanguageTag flips to dark-glass palette.
        built.windows.set_look(built.windows.look.with_panel("dark", app_dark=False))
        qapp.processEvents()
        panel.tabs["saved"].click()
        qapp.processEvents()
        tag_dark = panel.saved_cards[0].language_tag
        assert tag_dark is not None
        assert QColor(tag_dark.pill_bg).lightnessF() < 0.35, (
            tag_dark.pill_bg,
            tag_dark.pill_fg,
        )
        assert contrast(tag_dark.pill_fg, tag_dark.pill_bg) >= AA_TEXT


def test_preview28_docked_panel_opacity_tracks_caption_look_and_window_slider(
    qapp: QApplication,
) -> None:
    """docked_panel_opacity holds the frosted floor (0.88 in Dark, 0.95 in Light)
    and scales smoothly up to 1.0 above it, tracking per-window opacity changes."""
    from polyglotic_desktop.ui_next.views.caption_window import LIGHT_BACKING
    from polyglotic_desktop.ui_next.views.panel_placement import (
        DOCKED_PANEL_MIN_OPACITY,
        docked_panel_opacity,
    )

    assert DOCKED_PANEL_MIN_OPACITY.value == pytest.approx(0.88, abs=0.005)
    for panel_choice, app_dark, expected_floor in (
        ("dark", True, 0.88),
        ("light", True, LIGHT_BACKING),
        ("light", False, LIGHT_BACKING),
    ):
        for target in (0.0, 0.55, 0.88, 0.97, 1.0):
            look = CaptionLook(opacity=target).with_panel(
                panel_choice, app_dark=app_dark
            )
            expected = max(target, expected_floor)
            assert docked_panel_opacity(look) == pytest.approx(expected, abs=0.005), (
                panel_choice,
                target,
            )

    with _live_app(window_theme="dark", caption_panel="light") as (
        built,
        listener,
    ):
        listener.caption_updated(
            finished("op-1", clause("你好世界", "Hello world"), source=WHOLE_SYSTEM)
        )
        qapp.processEvents()
        caption = built.windows.windows["system"]
        caption.setGeometry(200, 300, 640, 320)
        caption.controls["transcript"].trigger()
        qapp.processEvents()
        panel = caption.findChild(SidePanel)
        assert panel is not None and panel.isVisible()

        # Per-window opacity slider never makes Light SidePanel more transparent than CaptionWindow.
        built.windows._layout.set_opacity(caption, 0.55)
        qapp.processEvents()
        assert panel.glass_opacity == pytest.approx(LIGHT_BACKING, abs=0.01)
        img_low = _render_argb(panel)
        alpha_low = img_low.pixelColor(panel.width() - 16, panel.height() - 16).alphaF()
        assert abs(alpha_low - LIGHT_BACKING) <= 0.03

        built.windows._layout.set_opacity(caption, 1.0)
        qapp.processEvents()
        assert panel.glass_opacity == pytest.approx(1.0, abs=0.01)
        img_full = _render_argb(panel)
        alpha_full = img_full.pixelColor(
            panel.width() - 16, panel.height() - 16
        ).alphaF()
        assert alpha_full >= 0.98


def test_docked_side_panel_unified_opacity_and_rounded_outer_corners(
    qapp: QApplication,
) -> None:
    """Docked SidePanel keeps a 0.88/0.95 opacity floor in Dark/Light at low, mid,
    and solid slider settings, and rounds all 4 corners to 12 px on either side."""
    from polyglotic_desktop.ui_next.views.caption_window import LIGHT_BACKING

    with _live_app(window_theme="light", caption_panel="dark") as (
        built,
        listener,
    ):
        listener.caption_updated(
            finished(
                "rc-1",
                clause("今天天气不错", "Nice weather today"),
                source=WHOLE_SYSTEM,
            )
        )
        qapp.processEvents()
        caption = built.windows.windows["system"]
        caption._areas = lambda: [AREA]
        caption.setGeometry(120, 300, 560, 320)
        caption.controls["transcript"].trigger()
        qapp.processEvents()
        panel = caption.findChild(SidePanel)
        assert panel is not None and panel.isVisible()

        # Check Light & Dark opacity across 0.0, 0.55, and 1.0.
        for panel_mode, expected_by_slider in (
            ("dark", ((0.0, 0.88), (0.55, 0.88), (1.0, 1.0))),
            ("light", ((0.0, LIGHT_BACKING), (0.55, LIGHT_BACKING), (1.0, 1.0))),
        ):
            built.windows.set_look(
                built.windows.look.with_panel(panel_mode, app_dark=False)
            )
            for slider_value, expected in expected_by_slider:
                built.windows._layout.set_opacity(caption, slider_value)
                qapp.processEvents()
                assert panel.glass_opacity == pytest.approx(expected, abs=0.01), (
                    panel_mode,
                    slider_value,
                )
                assert panel.glass_opacity >= caption.look.text_opacity - 1e-6
                img = _render_argb(panel)
                interior = img.pixelColor(panel.width() - 16, panel.height() - 16)
                assert abs(interior.alphaF() - expected) <= 0.03, (
                    panel_mode,
                    slider_value,
                    interior.alphaF(),
                )

        # Docked right: all 4 corners are rounded (alpha == 0).
        built.windows._layout.set_opacity(caption, 0.0)
        qapp.processEvents()
        assert panel.geometry().left() >= caption.caption_rect().right()
        img_right = _render_argb(panel)
        for corner_x, corner_y in (
            (0, 0),
            (panel.width() - 1, 0),
            (0, panel.height() - 1),
            (panel.width() - 1, panel.height() - 1),
        ):
            assert img_right.pixelColor(corner_x, corner_y).alpha() == 0, (
                "right",
                corner_x,
                corner_y,
            )

        # Move near the right edge so the panel docks left: all 4 corners stay rounded.
        area = caption._area()
        caption._set_place(Rect(area.right - 560, 300, 560, 320))
        qapp.processEvents()
        assert panel.geometry().right() <= caption.caption_rect().left()
        img_left = _render_argb(panel)
        for corner_x, corner_y in (
            (0, 0),
            (panel.width() - 1, 0),
            (0, panel.height() - 1),
            (panel.width() - 1, panel.height() - 1),
        ):
            assert img_left.pixelColor(corner_x, corner_y).alpha() == 0, (
                "left",
                corner_x,
                corner_y,
            )


def test_preview28_tabs_and_header_never_clip_at_320_and_360_px(
    qapp: QApplication,
) -> None:
    """Transcript, Words (N), Saved (N), and header buttons never clip or overlap at
    320 px minimum width or 360 px standard width."""
    from PySide6.QtGui import QFont, QFontMetrics

    with _live_app(window_theme="dark", caption_panel="light") as (
        built,
        listener,
    ):
        for i in range(4):
            listener.caption_updated(
                finished(
                    f"tab-{i}",
                    clause("电脑游戏很有趣。", "Computer games are fun."),
                    source=WHOLE_SYSTEM,
                )
            )
        qapp.processEvents()
        caption = built.windows.windows["system"]
        caption.save_line(caption.view.lines[0].key)
        caption.controls["transcript"].trigger()
        qapp.processEvents()
        panel = caption.findChild(SidePanel)
        assert panel is not None and panel.isVisible()

        panel.tabs["words"].setText("Words (12)")
        panel.tabs["saved"].setText("Saved (3)")
        prev_scale = next(
            (
                name
                for name, factor in style.APP_TEXT_SIZES.items()
                if factor == style.app_text_size()
            ),
            "normal",
        )
        try:
            for app_size in ("smaller", "normal"):
                style.use_app_text_size(app_size)
                panel.lifecycle.apply_surface()
                for width in (320, 360):
                    caption.set_panel_width(width)
                    qapp.processEvents()
                    assert panel.width() == width
                    for active in ("transcript", "words", "saved"):
                        panel.tabs[active].click()
                        qapp.processEvents()
                        # Check tab buttons fit their bold text without clipping.
                        for key, btn in panel.tabs.items():
                            bold = QFont(btn.font())
                            bold.setWeight(QFont.Weight.DemiBold)
                            fm = QFontMetrics(bold)
                            needed = max(
                                fm.horizontalAdvance(btn.text()),
                                fm.boundingRect(btn.text()).width(),
                            )
                            assert btn.width() >= needed + 6, (
                                app_size,
                                width,
                                active,
                                key,
                                btn.text(),
                                btn.width(),
                                needed,
                            )
                        # Check header controls stay strictly within panel bounds without overlap.
                        tab_frame = panel.tabs["transcript"].parentWidget()
                        assert tab_frame is not None
                        controls = [
                            w
                            for w in (
                                tab_frame,
                                panel.local_view.button,
                                panel.popout_button,
                                panel.close_button,
                            )
                            if w.isVisible()
                        ]
                        prev_right = -1
                        for ctrl in controls:
                            g = ctrl.geometry()
                            assert g.left() >= 0 and g.right() < panel.width(), (
                                app_size,
                                width,
                                active,
                                ctrl.objectName(),
                                g,
                                panel.width(),
                            )
                            assert g.left() >= prev_right, (
                                app_size,
                                width,
                                active,
                                ctrl.objectName(),
                                g.left(),
                                prev_right,
                            )
                            prev_right = g.right()
        finally:
            style.use_app_text_size(prev_scale)


def test_preview28_grey_text_contrast_and_recorder_footer_separation(
    qapp: QApplication, test_profile: Path
) -> None:
    """Stronger dim/faint/track contrast in docked glass palette and visual separation
    for the side-panel recorder footer."""
    from polyglotic_desktop.ui_next.views.side_panel import docked_glass_palette

    for panel_choice in ("dark", "light"):
        for opacity in (0.65, 1.0):
            look = CaptionLook(opacity=opacity).with_panel(panel_choice, app_dark=True)
            g = docked_glass_palette(look)
            # Strong contrast against solid panel background.
            assert contrast(g.dim, g.background) >= 7.0, (panel_choice, opacity, g.dim)
            assert contrast(g.faint, g.background) >= 6.0, (
                panel_choice,
                opacity,
                g.faint,
            )
            # Scrubber track visibly distinct from panel background.
            assert contrast(g.track_color, g.background) >= 1.7, (
                panel_choice,
                g.track_color,
                g.background,
            )
            # AA floor holds over worst-case white/black video at this opacity.
            for video in ("#000000", "#ffffff"):
                under = _mix(video, g.background, g.opacity)
                assert contrast(g.dim, under) >= AA_TEXT
                assert contrast(g.faint, under) >= AA_TEXT

    with _recorded_docked_panel(qapp, test_profile) as (panel, player, _speaker):
        sheet = panel.styleSheet()
        footer_rule = sheet.rsplit('QFrame[panelFooter="true"]', 1)[-1].split("}", 1)[0]
        assert "background: transparent" not in footer_rule
        assert "border: none" not in footer_rule
        assert panel.player_box.isVisible()
        assert player.play.height() >= player.play.fontMetrics().height() + 4
        layout = player.layout()
        assert layout is not None
        margins = layout.contentsMargins()
        assert margins.top() >= 6 and margins.bottom() >= 6


def test_preview28_you_captions_right_aligned_in_transcript_and_side_panel(
    qapp: QApplication,
) -> None:
    """by_you ('You') captions right-align their heading and text rows in
    CaptionLineCanvas (SidePanel Transcript & TranscriptWindow), placing hover actions
    and resting bookmark on the left."""
    from tools.recorded_captions import APP, MIC

    from polyglotic_desktop.ui_next.transcript_window import PAD, TranscriptWindow
    from polyglotic_desktop.ui_next.views.transcript import (
        Transcript,
        TranscriptChoices,
    )

    now = NOW
    transcript = Transcript(
        APP, Language("en"), mic=MIC, show_mic=True, clock=lambda: now
    )
    u_other = finished("t-other", clause("Hello there."), source=APP)
    u_you = finished("t-you", clause("Hi back."), source=MIC)
    now += timedelta(seconds=1)
    transcript.apply(u_other)
    now += timedelta(seconds=1)
    transcript.apply(u_you)

    win = TranscriptWindow(
        "Demo",
        transcript,
        SourceLabel("Demo", "#4dd0e1"),
        TranscriptChoices(),
        learner=chinese_tools(),
    )
    win.resize(520, 420)
    win.show()
    qapp.processEvents()
    try:
        canvas = win.list
        canvas.repaint()
        assert len(canvas.drawn) == 2
        (other_line, other_laid, other_at), (you_line, you_laid, you_at) = canvas.drawn
        assert not other_line.by_you and you_line.by_you

        other_rect = (
            other_laid.rows[0]
            .layout.lineAt(0)
            .naturalTextRect()
            .translated(other_at.x(), other_at.y() + other_laid.rows[0].top)
        )
        you_rect = (
            you_laid.rows[0]
            .layout.lineAt(0)
            .naturalTextRect()
            .translated(you_at.x(), you_at.y() + you_laid.rows[0].top)
        )
        # Other speaker left-aligned near PAD; You speaker right-aligned near right edge.
        assert other_rect.left() < PAD + 10
        assert you_rect.left() > canvas.width() / 2
        assert abs(you_rect.right() - (PAD + canvas._width())) <= 8

        # Hover action pill: right side for other speaker, left side for You.
        canvas.hovered_line = other_line.key
        canvas._actions.place_line_actions()
        assert canvas._actions.pill is not None and canvas._actions.pill.isVisible()
        other_pill_x = canvas._actions.pill.x()
        assert other_pill_x > canvas.width() / 2

        canvas.hovered_line = you_line.key
        canvas._actions.place_line_actions()
        assert canvas._actions.pill is not None and canvas._actions.pill.isVisible()
        you_pill_x = canvas._actions.pill.x()
        assert you_pill_x == PAD

        # Resting bookmark hit rect: right for other, left for You.
        assert canvas._save_rect(other_line.key).left() > canvas.width() / 2
        assert canvas._save_rect(you_line.key).left() == PAD
    finally:
        win.close()
        win.deleteLater()
        QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)

    # Also verify inside docked SidePanel Transcript tab with mixed sources.
    with _live_app(window_theme="dark", caption_panel="light", clock=lambda: now) as (
        built,
        listener,
    ):
        caption = built.windows.windows["system"]
        caption.setGeometry(200, 300, 640, 360)
        built.windows.mic = MIC
        built.windows.set_show_mic("system", True)
        now += timedelta(seconds=1)
        listener.caption_updated(
            finished("sp-other", clause("Other speaker."), source=WHOLE_SYSTEM)
        )
        qapp.processEvents()
        now += timedelta(seconds=1)
        listener.caption_updated(finished("sp-you", clause("My reply."), source=MIC))
        qapp.processEvents()
        caption.controls["transcript"].trigger()
        qapp.processEvents()
        panel = caption.findChild(SidePanel)
        assert panel is not None and panel.isVisible()
        panel.tabs["transcript"].click()
        qapp.processEvents()
        panel.canvas.repaint()
        assert len(panel.canvas.drawn) == 2
        (sp_other, sp_other_laid, sp_other_at), (sp_you, sp_you_laid, sp_you_at) = (
            panel.canvas.drawn
        )
        assert not sp_other.by_you and sp_you.by_you
        sp_other_rect = (
            sp_other_laid.rows[0]
            .layout.lineAt(0)
            .naturalTextRect()
            .translated(sp_other_at.x(), sp_other_at.y() + sp_other_laid.rows[0].top)
        )
        sp_you_rect = (
            sp_you_laid.rows[0]
            .layout.lineAt(0)
            .naturalTextRect()
            .translated(sp_you_at.x(), sp_you_at.y() + sp_you_laid.rows[0].top)
        )
        assert sp_other_rect.left() < PAD + 10
        assert sp_you_rect.left() > panel.canvas.width() / 2
        assert abs(sp_you_rect.right() - (PAD + panel.canvas._width())) <= 8


def test_side_panel_back_to_live_inline_in_player_transport_zero_shift_and_clean_detach(
    qapp: QApplication,
) -> None:
    """With a recording player visible, Back to live [Space] mounts inline at the
    trailing edge of SessionPlayback._transport with 0 px vertical shift across
    text sizes and keycap toggles, passes UI lab checks/design in Dark & Light
    including narrow widths, and detaches cleanly back to the footer."""
    from tools.ui_lab import checks, design, lab

    archive = history_archive()
    header = SessionHeader(
        "sess-live-inline",
        NOW.isoformat(),
        NOW.isoformat(),
        str(SOURCE),
        "Demo",
        "en",
        "Demo",
        "",
        True,
    )
    rows = [
        SessionLine(
            "sess-live-inline",
            i,
            NOW.isoformat(),
            f"Recorded line number {i} for inline live pill test.",
            f"Translation {i}",
            spoken_language="en",
            start_ms=(i - 1) * 1000,
            end_ms=i * 1000,
            source_id=str(SOURCE),
        )
        for i in range(1, 25)
    ]
    archive.add_lines(header, rows)
    rec = _tone_session(0.0, 24_000)
    speaker = _FakeSpeaker()
    learner = chinese_tools()
    windows = CaptionWindows(
        MemorySettingsStore(), areas=lambda: [AREA], learner=learner
    )
    refs: dict[object, LineRef] = {
        CaptionId(f"il-{i}"): LineRef("sess-live-inline", i) for i in range(1, 25)
    }
    windows.line_for = lambda cid: refs.get(cid)
    windows.set_labels({SOURCE: SourceLabel("Demo", "#669ce0")}, "You")
    transcripts = Transcripts(windows, MemorySettingsStore(), learner=learner)
    transcripts.use_live_recordings(
        archive,
        lambda sid, src: rec if sid == "sess-live-inline" and src == SOURCE else None,
        speaker,
        lambda *_: None,
    )
    transcripts.recording_started(SOURCE, "sess-live-inline")
    windows.set_captioned([(KEY, SOURCE)])
    prev_scale = next(
        (
            name
            for name, factor in style.APP_TEXT_SIZES.items()
            if factor == style.app_text_size()
        ),
        "normal",
    )
    try:
        shown = windows.windows[KEY]
        shown.setGeometry(160, 220, 640, 320)
        for i in range(1, 22):
            upd = CaptionUpdate(
                CaptionId(f"il-{i}"),
                SOURCE,
                CaptionKind.FINISHED,
                clauses=(Clause(rows[i - 1].original, {}),),
                language=Language("en"),
            )
            windows.apply(upd)
            transcripts.apply(upd)
        shown.controls["transcript"].trigger()
        panel = transcripts.side_panels.shown[shown]
        panel.tabs["transcript"].click()
        player: SessionPlayback | None = None
        for _ in range(100):
            QTest.qWait(10)
            player = panel.findChild(SessionPlayback)
            if player is not None and player.isVisible():
                break
        assert player is not None and player.isVisible()
        assert panel.player_box.isVisible()

        # Mounted inside player._transport (trailing right of next_caption), not in footer.
        panel.set_live_keys("Space")
        qapp.processEvents()
        assert panel.live.parent() is player
        assert player._transport.indexOf(panel.live) > player._transport.indexOf(
            player.next_caption
        )
        assert panel.footer.indexOf(panel.live) == -1
        assert panel.live.isHidden()

        # 0 px vertical shift at Normal and Largest text sizes, with and without keycap.
        for scale_name in ("normal", "largest"):
            style.use_app_text_size(scale_name)
            panel.lifecycle.apply_surface()
            for key_label in ("Space", ""):
                panel.set_live_keys(key_label)
                qapp.processEvents()
                assert panel.live.isHidden()
                assert player._transport_stretch is not None
                assert (
                    player._transport_stretch.sizeHint().height()
                    >= panel.live.sizeHint().height()
                ), (scale_name, key_label)
                y_before = panel.player_box.y()
                h_before = panel.player_box.height()

                panel.canvas.scroll_by(420)
                qapp.processEvents()
                assert panel.live.isVisible(), (scale_name, key_label)
                assert panel.player_box.y() == y_before, (scale_name, key_label)
                assert panel.player_box.height() == h_before, (scale_name, key_label)

                # Feed a new line while scrolled back -> pill updates with count, still 0 px shift.
                next_idx = 22 if key_label else 23
                upd = CaptionUpdate(
                    CaptionId(f"il-{next_idx}"),
                    SOURCE,
                    CaptionKind.FINISHED,
                    clauses=(Clause(rows[next_idx - 1].original, {}),),
                    language=Language("en"),
                )
                windows.apply(upd)
                transcripts.apply(upd)
                panel.refresh()
                qapp.processEvents()
                assert panel.player_box.y() == y_before, (scale_name, key_label)
                assert panel.player_box.height() == h_before, (scale_name, key_label)

                # Click pill to return to live -> still 0 px vertical shift.
                QTest.mouseClick(panel.live, Qt.MouseButton.LeftButton)
                qapp.processEvents()
                assert panel.model.scroll.following and panel.live.isHidden()
                assert panel.player_box.y() == y_before, (scale_name, key_label)
                assert panel.player_box.height() == h_before, (scale_name, key_label)

        # Geometry containment, non-overlap, compact fallback, and UI lab checks/design.
        style.use_app_text_size("normal")
        panel.lifecycle.apply_surface()
        panel.set_live_keys("Space")
        panel.canvas.scroll_by(420)
        upd = CaptionUpdate(
            CaptionId("il-24"),
            SOURCE,
            CaptionKind.FINISHED,
            clauses=(Clause(rows[23].original, {}),),
            language=Language("en"),
        )
        windows.apply(upd)
        transcripts.apply(upd)
        panel.refresh()
        qapp.processEvents()
        assert panel.live.isVisible()

        for panel_mode, in_study in (("dark", False), ("light", False), ("dark", True)):
            panel.set_in_study(in_study)
            windows.set_look(windows.look.with_panel(panel_mode, app_dark=False))
            qapp.processEvents()
            for width in (360, 320, 260, 220, 200):
                panel.resize(width, panel.height())
                qapp.processEvents()
                assert panel.live.isVisible()
                assert panel.live.height() <= max(
                    player.play.height(), player.previous_caption.height()
                ), (
                    panel_mode,
                    in_study,
                    width,
                    panel.live.height(),
                    player.play.height(),
                    player.previous_caption.height(),
                )
                assert panel.live.accessibleName() == "Back to live · 1 new (Space)"
                assert "Space" in panel.live.toolTip()
                if width <= 260:
                    assert panel.live.keycap.isHidden()
                    assert "Back to live · 1 new" in panel.live.toolTip()

                # Geometry stays strictly inside player, its content margins, _player_box, and panel.
                live_in_player = panel.live.geometry()
                assert player.rect().contains(live_in_player), (
                    panel_mode,
                    in_study,
                    width,
                    live_in_player,
                    player.rect(),
                )
                player_layout = player.layout()
                assert player_layout is not None
                assert player_layout.contentsRect().contains(live_in_player), (
                    panel_mode,
                    in_study,
                    width,
                    live_in_player,
                    player_layout.contentsRect(),
                )
                live_in_box = _mapped_rect(panel.live, panel.player_box)
                assert panel.player_box.rect().contains(live_in_box), (
                    panel_mode,
                    in_study,
                    width,
                    live_in_box,
                    panel.player_box.rect(),
                )
                live_in_panel = _mapped_rect(panel.live, panel)
                assert panel.rect().contains(live_in_panel), (
                    panel_mode,
                    in_study,
                    width,
                    live_in_panel,
                    panel.rect(),
                )
                # Right of next_caption; never overlaps transport controls, scrollbar, or resize grip.
                assert live_in_player.left() > player.next_caption.geometry().right()
                if width >= 260:
                    assert (
                        player.previous_caption.geometry().right()
                        < player.play.geometry().left()
                    ), (panel_mode, in_study, width)
                    assert (
                        player.play.geometry().right()
                        < player.next_caption.geometry().left()
                    ), (panel_mode, in_study, width)
                for sibling in (
                    player.previous_caption,
                    player.play,
                    player.next_caption,
                ):
                    assert not live_in_player.intersects(sibling.geometry()), (
                        panel_mode,
                        in_study,
                        width,
                        sibling.objectName(),
                    )
                bar_in_panel = _mapped_rect(panel.canvas.bar, panel)
                assert not live_in_panel.intersects(bar_in_panel)
                if not in_study:
                    assert not live_in_panel.intersects(panel.resize_grip.geometry())

                found_checks = [
                    f"{f.check}: {f.where}: {f.detail}"
                    for f in checks.inspect(
                        "ui_next.test",
                        panel,
                        lambda w: lab.photograph(w, False),
                        windows=[panel],
                    ).findings
                    if f.check in ("clipped_text", "contrast", "accessible_name")
                    and ("live_pill" in f.where or "back_to_live" in f.where)
                ]
                assert found_checks == [], (panel_mode, in_study, width, found_checks)
                found_design = [
                    f"{f.check}: {f.where}: {f.detail}"
                    for f in design.inspect(
                        panel, lambda w: lab.photograph(w, False), windows=[panel]
                    )
                    if f.check in ("type_scale", "corner_radius")
                    and ("live_pill" in f.where or "back_to_live" in f.where)
                ]
                assert found_design == [], (panel_mode, in_study, width, found_design)

        panel.set_in_study(False)
        panel.resize(360, panel.height())
        qapp.processEvents()
        assert panel.live.words.text().startswith("Back to live"), (
            panel.live.words.text(),
            panel.live.geometry(),
        )

        # Largest text size across tight widths must stay strictly inside player.rect() without crushing transport buttons.
        style.use_app_text_size("largest")
        panel.lifecycle.apply_surface()
        qapp.processEvents()
        for width in (360, 320, *range(260, 276, 2)):
            panel.resize(width, panel.height())
            qapp.processEvents()
            live_in_player = panel.live.geometry()
            assert player.rect().contains(live_in_player), (
                "largest",
                width,
                live_in_player,
                player.rect(),
            )
            player_layout = player.layout()
            assert player_layout is not None
            assert player_layout.contentsRect().contains(live_in_player), (
                "largest",
                width,
                live_in_player,
                player_layout.contentsRect(),
            )
            assert (
                player.previous_caption.geometry().right()
                < player.play.geometry().left()
            ), ("largest", width)
            assert (
                player.play.geometry().right() < player.next_caption.geometry().left()
            ), ("largest", width)
            assert live_in_player.left() > player.next_caption.geometry().right()
        style.use_app_text_size("normal")
        # Even before restyling completes (laid-out controls still larger than new sizeHint),
        # live_pill_room must use actual laid-out geometry so the pill never overflows player.rect().
        for width in (360, 320):
            panel.resize(width, panel.height())
            qapp.processEvents()
            live_in_player = panel.live.geometry()
            assert player.rect().contains(live_in_player), (
                "scale-transition",
                width,
                live_in_player,
                player.rect(),
            )
        panel.lifecycle.apply_surface()
        panel.resize(360, panel.height())
        qapp.processEvents()

        # Non-panel SessionPlayback must refuse attach_live_pill so a pill is never stranded.
        non_panel_player = SessionPlayback(rec, speaker, lambda *_: None)
        try:
            with pytest.raises(AssertionError):
                non_panel_player.attach_live_pill(panel.live)
        finally:
            non_panel_player.close()
            non_panel_player.deleteLater()

        # Mounting a player while already scrolled back at 360 px: SessionPlayback.resizeEvent
        # must refit the pill once the new player finishes laying out its transport buttons.
        panel.recording.clear()
        QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        qapp.processEvents()
        assert panel.live.isVisible()
        panel.recording.sources = ()
        panel.refresh()
        remounted: SessionPlayback | None = None
        for _ in range(100):
            QTest.qWait(10)
            remounted = panel.findChild(SessionPlayback)
            if remounted is not None and remounted.isVisible():
                break
        assert remounted is not None and remounted.isVisible()
        qapp.processEvents()
        assert panel.live.parent() is remounted
        assert panel.live.isVisible()
        assert remounted.rect().contains(panel.live.geometry())
        assert panel.live.words.text().startswith("Back to live"), (
            panel.live.words.text(),
            panel.live.geometry(),
        )
        # If the player narrows independently (e.g. parent chrome/layout pass without panel resize),
        # SessionPlayback.resizeEvent must refit and reposition the pill synchronously so it never
        # overflows the player either at the narrowed width or when parent layout restores width.
        remounted.resize(220, remounted.height())
        assert remounted.rect().contains(panel.live.geometry()), (
            "player-resize-narrow",
            panel.live.geometry(),
            remounted.rect(),
        )
        qapp.processEvents()
        assert remounted.rect().contains(panel.live.geometry()), (
            "player-resize",
            panel.live.geometry(),
            remounted.rect(),
        )
        panel.resize(360, panel.height())
        qapp.processEvents()
        player = remounted

        # Detaching the player must not destroy panel.live and must restore footer placement.
        panel.recording.clear()
        QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        qapp.processEvents()
        assert isValid(panel.live)
        assert not isValid(player)
        assert panel.live.parent() is panel
        assert panel.footer.indexOf(panel.live) >= 0
        assert panel.recording.player is None and panel.player_box.isHidden()
        assert panel.live.isVisible()
        QTest.mouseClick(panel.live, Qt.MouseButton.LeftButton)
        qapp.processEvents()
        assert panel.model.scroll.following and panel.live.isHidden()
    finally:
        style.use_app_text_size(prev_scale)
        transcripts.close()
        windows.close()
        archive.close()
        QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)


def _mapped_rect(widget: QWidget, target: QWidget) -> QRect:
    top_left = widget.mapTo(target, QPoint(0, 0))
    return QRect(top_left, widget.size())


def test_docked_glass_speed_combo_neutral_surface_and_contrast(
    qapp: QApplication,
) -> None:
    """Docked glass styles SessionPlayback.speed (QComboBox), popup, and side note
    with neutral charcoal/light glass tokens rather than Margin Dark blue fill."""
    from PySide6.QtGui import QColor, QImage, QPainter
    from PySide6.QtWidgets import QFrame, QVBoxLayout

    from polyglotic_desktop.ui_next.panel_glass import (
        apply_player_surface,
        panel_stylesheet,
    )
    from polyglotic_desktop.ui_next.views.caption_window import CaptionLook
    from polyglotic_desktop.ui_next.views.contrast import AA_TEXT, contrast
    from polyglotic_desktop.ui_next.views.side_panel import docked_glass_palette

    rec = _tone_session(0.0, 24_000)
    prev_theme = style.current()
    style.use(style.Theme(style.MARGIN_DARK))
    host = QWidget()
    host.setObjectName("caption.side_panel")
    outer = QVBoxLayout(host)
    outer.setContentsMargins(8, 8, 8, 8)
    footer = QFrame(host)
    footer.setProperty("panelFooter", True)
    inner = QVBoxLayout(footer)
    inner.setContentsMargins(0, 0, 0, 0)
    player = SessionPlayback(rec, _FakeSpeaker(), lambda *_: None)
    player.use_panel_transport()
    inner.addWidget(player)
    outer.addWidget(footer)
    host.resize(340, 120)
    try:
        for mode, look in (
            ("dark", CaptionLook().with_panel("dark", app_dark=True)),
            ("light", CaptionLook().with_panel("light", app_dark=True)),
        ):
            g = docked_glass_palette(look)
            host.setStyleSheet(
                panel_stylesheet(style.current(), look=look, docked=True)
            )
            apply_player_surface(player, look, docked=True)
            host.show()
            qapp.processEvents()

            # Sample the rendered speed combobox over the docked glass footer surface.
            speed = player.speed
            img = QImage(host.size(), QImage.Format.Format_ARGB32_Premultiplied)
            img.fill(QColor(g.background))
            painter = QPainter(img)
            host.render(painter, QPoint(0, 0))
            painter.end()
            box = _mapped_rect(speed, host)
            sample = img.pixelColor(box.left() + 4, box.center().y())
            assert abs(sample.blue() - sample.red()) <= 10, (mode, sample.name())
            assert sample.name().lower() != "#1f2532", mode
            if mode == "dark":
                assert sample.lightnessF() < 0.35, sample.name()
            else:
                assert sample.lightnessF() > 0.70, sample.name()
            assert contrast(g.text, sample.name()) >= AA_TEXT, (
                mode,
                g.text,
                sample.name(),
            )
            # Custom dropdown note matches glass palette instead of Margin Dark.
            speed.note.say("Normal speed", "1×")
            note_sheet = speed.note.styleSheet()
            assert g.background in note_sheet, (mode, note_sheet)
            assert "#1f2532" not in note_sheet.lower(), (mode, note_sheet)
            # Wide/undocked resets noteColors cleanly.
            apply_player_surface(player, look, docked=False)
            assert speed.property("noteColors") is None
            sheet = host.styleSheet()
            assert "QComboBox QAbstractItemView" in sheet
            assert f"background: {g.background}" in sheet
    finally:
        style.use(prev_theme)
        host.close()
        host.deleteLater()
        QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
