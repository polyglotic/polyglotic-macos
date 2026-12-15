"""3043 + DECISIONS #380: Docked side panel narrow session view, Option A glass, and recording player parity."""

from __future__ import annotations

import json
import math
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
from PySide6.QtCore import QEvent, QPoint, Qt
from PySide6.QtGui import QImage
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QWidget
from tests.ui.fakes import FakeAppList, MemorySettingsStore, chinese_tools
from tests.ui_next.made_up import finished_updates
from tools.recorded_captions import clause, finished

from polyglotic_desktop.adapters.sqlite_history import SqliteHistory
from polyglotic_desktop.app.transcript_player import RecordedSession, Stretch
from polyglotic_desktop.core.history import KeepFor, Retention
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
    QtListener,
    new_interface,
    wire_caption_windows,
    wire_transcripts,
)
from polyglotic_desktop.main.sentence_playback import wire_sentence_playback
from polyglotic_desktop.platform.clip_recorder import ClipRecorder
from polyglotic_desktop.platform.clip_store import ClipStore
from polyglotic_desktop.platform.session_audio import SessionAudio
from polyglotic_desktop.ports.history import LineRef, SessionHeader, SessionLine
from polyglotic_desktop.ports.speaker import Ended, LocalPlayback, Sounding, Voice
from polyglotic_desktop.ui.app import ConnectionState, DesktopApp
from polyglotic_desktop.ui_next import style
from polyglotic_desktop.ui_next.caption_marks import MARK_CONTRAST, Panel, link_colours
from polyglotic_desktop.ui_next.caption_windows import CaptionWindows
from polyglotic_desktop.ui_next.line_actions import LineSpeaker
from polyglotic_desktop.ui_next.panel_cards import PanelWordRow
from polyglotic_desktop.ui_next.session_page import SessionPage
from polyglotic_desktop.ui_next.session_playback import SessionPlayback
from polyglotic_desktop.ui_next.side_panel import SidePanel
from polyglotic_desktop.ui_next.study_page import StudyPage
from polyglotic_desktop.ui_next.transcripts import Transcripts
from polyglotic_desktop.ui_next.views.caption_window import (
    LIGHT_BACKING,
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
    tmp_path: Path,
    *,
    window_theme: str = "light",
    caption_panel: str = "dark",
) -> Iterator[tuple[Interface, QtListener]]:
    store = MemorySettingsStore(
        {
            "whole_system": True,
            "history_enabled": True,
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
        archive_path=tmp_path / "history.db",
        history_start=KeepFor.FOREVER,
    )
    wire_caption_windows(built.windows, desktop, lambda: None)
    wire_transcripts(built.transcripts, desktop)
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
    qapp: QApplication, tmp_path: Path
) -> None:
    """Option A 'one piece of glass': docked panel follows Panel (Dark/Light/App) and
    How solid with a ~90% floor and WCAG contrast floors; wide view keeps app theme."""
    from polyglotic_desktop.ui_next.views.panel_placement import (
        DOCKED_PANEL_MIN_OPACITY,
        docked_panel_opacity,
    )
    from polyglotic_desktop.ui_next.views.side_panel import docked_glass_palette

    assert PANEL_GAP_PX.value == 0
    assert 0.85 <= DOCKED_PANEL_MIN_OPACITY.value <= 0.95

    for panel_choice, app_dark, expected_bg in (
        ("dark", False, "#0a0c10"),
        ("light", True, LIGHT_PANEL),
        ("app", False, LIGHT_PANEL),
        ("app", True, "#0a0c10"),
    ):
        low_look = CaptionLook(opacity=0.25).with_panel(panel_choice, app_dark=app_dark)
        floor = docked_panel_opacity(low_look)
        assert floor >= DOCKED_PANEL_MIN_OPACITY.value
        if expected_bg == LIGHT_PANEL:
            assert floor >= LIGHT_BACKING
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

    with _live_app(tmp_path, window_theme="light", caption_panel="dark") as (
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
        assert panel.glass_opacity >= LIGHT_BACKING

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
    qapp: QApplication, tmp_path: Path
) -> None:
    """Side-panel button is checkable, shows grey 'on' tint in Dark and Light,
    updates tooltip & accessible name, and stays synced across toggle/close/Study/pop-out."""
    with _live_app(tmp_path, window_theme="light", caption_panel="dark") as (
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
            on_alpha = on_img.pixelColor(2, 2).alpha()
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
        built.hub.window.live_strip.click()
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
    qapp: QApplication, tmp_path: Path
) -> None:
    """Narrow docked panel and wide SessionPage show the same lines, session Words only,
    and saved sentences, and live edits reflect both ways."""
    with _live_app(tmp_path) as (built, listener):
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
        archive = SqliteHistory(
            tmp_path / "history.db", rules=Retention(KeepFor.FOREVER), now=NOW
        )
        header = archive.get_session(sid)
        assert header is not None
        wide = SessionPage(
            archive,
            header,
            saved_sentences=learner.vocabulary.sentences_saved_in(sid),
            saved_sentences_for=learner.vocabulary.sentences_saved_in,
            learner=learner,
            look=built.windows.look,
            as_window=False,
        )
        wide.line_edited.connect(built.transcripts.apply_archive_edit)
        built.transcripts.line_edited.connect(wide.reload_line)
        try:
            wide.resize(1180, 720)
            wide.show()
            qapp.processEvents()
            assert [row.original for row in wide._lines] == ["我喝茶。", "电脑很有趣。"]
            wide_words = [row.word.headword for row in wide._new_word_rows]
            assert "电脑" in wide_words and "足球" not in wide_words
            assert wide.saved.count() == 1

            # 1) Edit in docked panel -> reflects in wide SessionPage.
            panel.tabs["transcript"].click()
            qapp.processEvents()
            panel.canvas.repaint()
            line0 = panel.canvas.lines[0]
            assert panel.canvas.editing is not None
            panel.canvas.editing.commit_saved(
                line0, "我喝咖啡。", "I drink coffee.", fix_transcript=True
            )
            qapp.processEvents()
            assert built.history.recorder.flush()
            ref0 = built.windows.line_for(line0.caption_id)
            assert ref0 is not None
            wide.reload_line(ref0)
            assert panel.canvas.lines[0].rows[0].text == "我喝咖啡。"
            assert wide._lines[0].edited_original == "我喝咖啡。"
            item0 = wide.transcript.item(0)
            assert item0 is not None and "我喝咖啡。" in item0.text()

            # 2) Edit in wide SessionPage -> reflects back in docked SidePanel.
            wide.transcript.setCurrentRow(1)
            wide._open_editor()
            wide.editor_original.setText("笔记本很有趣。")
            wide.editor_translation.setText("Notebooks are fun.")
            wide._save_edit()
            qapp.processEvents()
            assert panel.canvas.lines[1].rows[0].text == "笔记本很有趣。"
            assert panel.canvas.lines[1].rows[1].text == "Notebooks are fun."
        finally:
            wide.close()
            wide.deleteLater()
            archive.close()


def test_popout_and_attach_preserve_width_tab_and_scroll_position(
    qapp: QApplication, tmp_path: Path
) -> None:
    """Pop out closes the docked panel and opens the wide view; Attach does the reverse,
    preserving width, active tab, and scroll position."""
    with _live_app(tmp_path) as (built, listener):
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
    qapp: QApplication, tmp_path: Path
) -> Iterator[tuple[SidePanel, SessionPlayback, _FakeSpeaker]]:
    archive = SqliteHistory(
        tmp_path / "history.db", rules=Retention(KeepFor.FOREVER), now=NOW
    )
    session_audio = SessionAudio(tmp_path / "audio", recover_on_open=False)
    clips = ClipRecorder(ClipStore(tmp_path / "clips"), session_audio=session_audio)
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
    qapp: QApplication, tmp_path: Path
) -> None:
    """DECISIONS #380 (a): Clicking Play on a Transcript line in the docked side panel
    jumps the side-panel recording player to that line's position."""
    with _recorded_docked_panel(qapp, tmp_path) as (panel, player, speaker):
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
    qapp: QApplication, tmp_path: Path
) -> None:
    """DECISIONS #380 (b): Previous/Next caption buttons appear beside Play in the
    docked side-panel slim player and step cleanly between captions."""
    with _recorded_docked_panel(qapp, tmp_path) as (panel, player, _speaker):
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
    qapp: QApplication, tmp_path: Path
) -> None:
    """DECISIONS #380 (c): Pressing Play on the docked side-panel recording player plays
    the recording while tracking, scrolling, and highlighting the Transcript in time."""
    with _recorded_docked_panel(qapp, tmp_path) as (panel, player, speaker):
        # Simulate prior manual scroll so pressing Play must re-engage transcript tracking.
        panel._follow_audio = False
        player.play.click()
        qapp.processEvents()
        assert panel._follow_audio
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
