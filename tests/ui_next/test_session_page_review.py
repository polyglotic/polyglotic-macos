"""Session page review layout, live-session continuity, lookup, and open-on-close."""

from __future__ import annotations

import sys
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import numpy as np
from PySide6.QtCore import QEvent, QPoint, QPointF, Qt, QTimer, QTimeZone
from PySide6.QtGui import QAction, QMouseEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLabel, QMenu, QWidget
from tests.ui.fakes import FakeAppList, MemorySettingsStore, chinese_tools
from tests.ui_next.history_seed import (
    chinese_video,
    computer_game_line,
    history_archive,
    review_lines,
)
from tools.recorded_captions import clause, finished

from polyglotic_desktop.app.transcript_player import RecordedSession, Stretch
from polyglotic_desktop.core.history import KeepFor
from polyglotic_desktop.core.learning.lookups import LookupContext
from polyglotic_desktop.core.learning.sentences import SavedSentence
from polyglotic_desktop.core.listening.sources import WHOLE_SYSTEM, SourceId
from polyglotic_desktop.main import (
    Interface,
    new_interface,
    wire_caption_windows,
    wire_transcripts,
)
from polyglotic_desktop.main.qt_listener import QtListener
from polyglotic_desktop.main.window_wiring import open_session_after_close
from polyglotic_desktop.ports.history import SessionHeader, SessionLine
from polyglotic_desktop.ports.speaker import Ended, Sounding, Spoken, Voice
from polyglotic_desktop.tunable_config import declarations
from polyglotic_desktop.ui.app import ConnectionState, DesktopApp
from polyglotic_desktop.ui.settings import AppSettings
from polyglotic_desktop.ui_next.archive_presentation import display_source_name
from polyglotic_desktop.ui_next.history_groups import GroupTranscript
from polyglotic_desktop.ui_next.history_page import HistoryPage
from polyglotic_desktop.ui_next.kit import style
from polyglotic_desktop.ui_next.kit.controls import GlyphButton, SwitchButton
from polyglotic_desktop.ui_next.lookup_card import LookupCard
from polyglotic_desktop.ui_next.main_window import MainWindow
from polyglotic_desktop.ui_next.render.caption_layout import cursor_x
from polyglotic_desktop.ui_next.selection_reading import SelectionReading
from polyglotic_desktop.ui_next.session_page import SessionPage
from polyglotic_desktop.ui_next.session_playback import SessionPlayback
from polyglotic_desktop.ui_next.settings_finder import search_words
from polyglotic_desktop.ui_next.side_panel import SidePanel
from polyglotic_desktop.ui_next.study_page import StudyPage
from polyglotic_desktop.ui_next.transcript_window import CaptionLineCanvas
from polyglotic_desktop.ui_next.views.history_tiles import (
    REVIEW_COLUMN_MIN_WIDTH,
    SESSION_OPEN_WIDTH,
)

NOW = datetime(2026, 12, 15, 10, 0, tzinfo=UTC)
UTC_ZONE = QTimeZone.utc()


@contextmanager
def _live_app(
    history_file: Path,
    *,
    with_history: bool = True,
    with_tools: bool = True,
    extra_sources: tuple[tuple[str, SourceId], ...] = (),
) -> Iterator[tuple[Interface, QtListener]]:
    store = MemorySettingsStore(
        {
            "whole_system": True,
            "history_enabled": with_history,
            "history_keep_for": KeepFor.FOREVER.value,
            "kept_session_notice_shown": True,
            "learning": "zh",
        }
    )
    tools = chinese_tools() if with_tools else None
    desktop = DesktopApp(store, tools, FakeAppList())
    built = new_interface(
        desktop,
        store,
        tools,
        per_app=True,
        archive_path=history_file if with_history else None,
        history_start=KeepFor.FOREVER if with_history else None,
    )
    wire_caption_windows(built.windows, desktop, lambda: None)
    wire_transcripts(built.transcripts, desktop)
    sources = [("system", WHOLE_SYSTEM), *extra_sources]
    built.windows.set_captioned(sources)
    desktop.set_connection(ConnectionState.LISTENING)
    listener = QtListener(desktop, None)
    listener.caption_updated(
        finished(
            "live-1",
            clause("电脑游戏很有趣。", "Computer games are fun."),
            source=WHOLE_SYSTEM,
        )
    )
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


def _visible_top_level_windows() -> list[QWidget]:
    return [w for w in QApplication.topLevelWidgets() if w.isWindow() and w.isVisible()]


def _find_word_point(canvas: CaptionLineCanvas, text: str) -> QPointF:
    canvas.repaint()
    for _line, laid, at in reversed(canvas.drawn):
        for row in laid.rows:
            found = row.row.text.find(text)
            if found < 0:
                continue
            text_line = row.layout.lineForTextPosition(found)
            return QPointF(
                at.x() + cursor_x(text_line, found) + 3,
                at.y() + row.top + text_line.y() + text_line.height() / 2,
            )
    raise LookupError(text)


def _mouse(canvas: CaptionLineCanvas, kind: QEvent.Type, pos: QPointF) -> None:
    held = kind == QEvent.Type.MouseButtonPress
    event = QMouseEvent(
        kind,
        pos,
        canvas.mapToGlobal(pos),
        Qt.MouseButton.LeftButton,
        Qt.MouseButton.LeftButton if held else Qt.MouseButton.NoButton,
        Qt.KeyboardModifier.NoModifier,
    )
    if kind == QEvent.Type.MouseMove:
        canvas.mouseMoveEvent(event)
    elif kind == QEvent.Type.MouseButtonRelease:
        canvas.mouseReleaseEvent(event)
    else:
        canvas.mousePressEvent(event)


def test_live_strip_returns_to_main_session(
    qapp: QApplication, history_file: Path
) -> None:
    """History and caption control open the same running session in the main window;
    live strip & top bar return to it without pop-outs; 2 live sessions show count."""
    with _live_app(history_file) as (built, _listener):
        window = built.hub.window
        caption = built.windows.windows["system"]
        assert built.history is not None and built.history_page is not None
        assert built.history.recorder.flush()
        built.history_page.refresh()

        # 1. Open from caption control -> Study opens inside MainWindow.
        caption.saved_sentences_wanted.emit()
        qapp.processEvents()
        assert window.current == "study"
        study = window.pages["study"]
        assert isinstance(study, StudyPage)
        assert study.isAncestorOf(caption) and not caption.isWindow()
        # Top live bar hides while already on the live session view.
        assert not window.live_bar.isVisible()

        # 2. Navigate to Settings -> caption stays docked (NO auto pop-out!), live bar shows.
        window.go_to("settings")
        qapp.processEvents()
        assert window.current == "settings"
        assert study.isAncestorOf(caption) and not caption.isWindow()
        assert _visible_top_level_windows() == [window]
        assert window.live_bar.isVisible()
        assert window.live_strips[0].isVisible()
        assert "Return to" in window.live_strips[0].toolTip()
        assert "Return to" in window.live_bar.toolTip()

        # 3. Click sidebar live strip -> returns to active session in original main window.
        window.live_strips[0].click()
        qapp.processEvents()
        assert window.current == "study"
        assert study.isAncestorOf(caption) and not caption.isWindow()
        assert _visible_top_level_windows() == [window]
        assert not window.live_bar.isVisible()

        # 4. Opening the live session row from History routes to the exact same live session.
        window.go_to("history")
        qapp.processEvents()
        assert window.live_bar.isVisible()
        live_sid = built.history.session_id_for(WHOLE_SYSTEM)
        assert live_sid is not None
        assert built.history_page.open_session(live_sid)
        qapp.processEvents()
        assert window.current == "study"
        assert built.history_page.session is None
        assert study.isAncestorOf(caption) and not caption.isWindow()

        # 5. Click top live bar from Settings -> returns straight to Study.
        window.go_to("settings")
        qapp.processEvents()
        assert window.live_bar.isVisible()
        window.live_bar.click()
        qapp.processEvents()
        assert window.current == "study"
        assert _visible_top_level_windows() == [window]

        # 6. Two separate live sources show separately on sidebar and as count on live bar.
        window.set_live_sessions(
            (("system", "PC audio", ""), ("Discord", "Discord", "")), joined=False
        )
        window.go_to("settings")
        qapp.processEvents()
        visible_strips = [s for s in window.live_strips if s.isVisible()]
        assert len(visible_strips) == 2
        assert window.live_bar.isVisible()
        assert "2 live sessions" in window.live_bar.text()


def test_words_round_trip_keeps_live_captions(
    qapp: QApplication, history_file: Path
) -> None:
    """Switching to Words while live does NOT pop out captions; a new caption delivered
    while away is present when returning via the live strip, with zero extra windows."""
    with _live_app(history_file) as (built, listener):
        window = built.hub.window
        caption = built.windows.windows["system"]

        window.live_strips[0].click()
        qapp.processEvents()
        assert window.current == "study"
        study = window.pages["study"]
        assert isinstance(study, StudyPage)
        assert study.isAncestorOf(caption) and not caption.isWindow()

        # Switch to Words; captions stay docked and hidden (zero floating windows).
        window.go_to("words")
        qapp.processEvents()
        assert window.current == "words"
        assert study.isAncestorOf(caption) and not caption.isWindow()
        assert _visible_top_level_windows() == [window]
        assert window.live_bar.isVisible()

        # Deliver a distinct next caption while on Words.
        distinct_text = "图书馆今天安静极了。"
        listener.caption_updated(
            finished(
                "live-2",
                clause(distinct_text, "The library is very quiet today."),
                source=WHOLE_SYSTEM,
            )
        )
        qapp.processEvents()
        assert _visible_top_level_windows() == [window]

        # Return via live strip: new line is present in the same live session.
        window.live_strips[0].click()
        qapp.processEvents()
        assert window.current == "study"
        assert study.isAncestorOf(caption) and not caption.isWindow()
        assert _visible_top_level_windows() == [window]
        panel = study.findChild(SidePanel)
        assert panel is not None
        panel.tabs["transcript"].click()
        qapp.processEvents()
        texts = [row.text for line in panel.canvas.lines for row in line.rows]
        assert any(distinct_text in t for t in texts), texts


def test_caption_close_marks_main_session_ended(
    qapp: QApplication, history_file: Path
) -> None:
    """Closing the caption window while on the live session view keeps the view open,
    marks it Ended, retains the last line, and hides the live strip and live bar."""
    with _live_app(history_file) as (built, _listener):
        window = built.hub.window
        window.live_strips[0].click()
        qapp.processEvents()
        assert window.current == "study"
        study = window.pages["study"]
        assert isinstance(study, StudyPage)
        assert study.live_badge.text() == "Live"
        assert study.live_dot.isVisible()

        # Close the caption window while Study is open.
        built.windows.set_captioned([])
        built.hub.desktop.set_connection(ConnectionState.STOPPED)
        built.hub.follow()
        qapp.processEvents()

        assert window.current == "study"
        assert study.isVisible()
        assert study.live_badge.text() == "Ended"
        assert not study.live_dot.isVisible()
        assert not window.live_strips[0].isVisible()
        assert not window.live_bar.isVisible()
        panel = study.findChild(SidePanel)
        assert panel is not None and panel.isVisible()
        panel.tabs["transcript"].click()
        qapp.processEvents()
        retained = [row.text for line in panel.canvas.lines for row in line.rows]
        assert any("电脑游戏很有趣" in text for text in retained), retained


def _audio_with_gap() -> RecordedSession:
    rate = 16_000
    return RecordedSession(
        (
            Stretch("system", 0, rate, 3200, lambda _o, n: np.zeros(n, np.float32)),
            Stretch("system", 5000, rate, 3200, lambda _o, n: np.zeros(n, np.float32)),
        ),
        rate,
        has_history_timing=True,
    )


def test_wide_vs_narrow_layout_tunables_and_player_above_tabs(
    qapp: QApplication,
) -> None:
    """Wide (>= 860) puts Transcript and Review side by side; narrow (< 860) switches
    cleanly via Transcript / Review(N) tabs with the pinned player above both."""
    tunables = declarations()
    assert tunables["session_page.open_width"].value == 1180
    assert tunables["session_page.review_column_min_width"].value == 860
    assert SESSION_OPEN_WIDTH.value == 1180
    assert REVIEW_COLUMN_MIN_WIDTH.value == 860

    archive = history_archive()
    header = replace(
        chinese_video("s-layout", "Layout session", NOW, minutes=4, source="system"),
        notes="note",
    )
    archive.add_session(header)
    archive.add_lines(
        header, [replace(computer_game_line(header), start_ms=0, end_ms=2000)]
    )
    audio = _audio_with_gap()
    speaker = SimpleNamespace(play_clip=lambda *a, **k: None)
    playback = SessionPlayback(audio, speaker, lambda *_: None)
    page = SessionPage(archive, header, playback=playback, zone=UTC_ZONE)
    try:
        # Wide layout: side-by-side Transcript + Review.
        page.resize(1180, 700)
        page.show()
        qapp.processEvents()
        assert not page._narrow_tabs.isVisible()
        assert page.transcript.isVisible()
        assert page._saved_rail.isVisible()
        assert (
            page._review_drawer.mapTo(page, QPoint()).x()
            >= page._transcript_pane.mapTo(page, QPoint()).x()
            + page._transcript_pane.width()
            - 2
        )

        # Narrow layout: Transcript / Review tabs below player, player stays visible.
        page.resize(820, 700)
        qapp.processEvents()
        assert page._narrow_tabs.isVisible()
        assert page._player_host.isVisible()
        assert (
            page._player_host.mapTo(page, QPoint()).y()
            < page._narrow_tabs.mapTo(page, QPoint()).y()
        )
        assert page.transcript.isVisible()
        assert not page._saved_rail.isVisible()

        page.narrow_review_tab.click()
        qapp.processEvents()
        assert page._player_host.isVisible()
        assert page._saved_rail.isVisible()
        assert not page.transcript.isVisible()
    finally:
        page.close()
        archive.close()


def test_skip_silences_switch_and_space_playback_shortcut(qapp: QApplication) -> None:
    """Skip silences is a checked SwitchButton (default ON) and Space toggles playback
    except while typing in Find or Title."""
    archive = history_archive()
    header = SessionHeader(
        "s-space",
        NOW.isoformat(),
        (NOW + timedelta(minutes=2)).isoformat(),
        "other",
        "system",
        "en",
        "Audio session",
        "",
        True,
    )
    archive.add_session(header)
    archive.add_lines(
        header,
        [
            SessionLine(
                header.id,
                1,
                NOW.isoformat(),
                "Hello world",
                "",
                spoken_language="en",
                start_ms=0,
                end_ms=1000,
            )
        ],
    )
    audio = _audio_with_gap()
    played: list[object] = []

    class FakeSpeaker:
        def play_clip(self, load, sounding, ended, fallback=None):
            played.append(load)

    playback = SessionPlayback(audio, FakeSpeaker(), lambda *_: None)
    page = SessionPage(archive, header, playback=playback, zone=UTC_ZONE)
    try:
        page.resize(1000, 680)
        page.show()
        qapp.processEvents()

        # Skip silences is a SwitchButton, default ON, with accessible name.
        assert isinstance(playback.skip_silences, SwitchButton)
        assert playback.skip_silences.isChecked()
        assert playback.skip_silences.accessibleName() == "Skip silences"
        assert playback.space_hint.isVisible()
        assert playback.space_hint.text() == "Space"

        playback.skip_silences.click()
        assert not playback.skip_silences.isChecked()
        playback.skip_silences.click()
        assert playback.skip_silences.isChecked()

        # Space on transcript toggles play/pause.
        page.transcript.setFocus()
        qapp.processEvents()
        assert playback.play.text() == "Play"
        QTest.keyClick(page.transcript, Qt.Key.Key_Space)
        qapp.processEvents()
        assert playback.play.text() == "Pause"
        QTest.keyClick(page.transcript, Qt.Key.Key_Space)
        qapp.processEvents()
        assert playback.play.text() == "Play"

        # Space while typing in Find or Title types a space and does NOT play.
        page.find_box.setFocus()
        qapp.processEvents()
        QTest.keyClick(page.find_box, Qt.Key.Key_Space)
        qapp.processEvents()
        assert playback.play.text() == "Play"
        assert page.find_box.text() == " "

        page.title.setFocus()
        qapp.processEvents()
        before_title = page.title.text()
        QTest.keyClick(page.title, Qt.Key.Key_Space)
        qapp.processEvents()
        assert playback.play.text() == "Play"
        assert page.title.text() == before_title + " "
    finally:
        page.close()
        archive.close()


def test_history_transcript_lookup_hover_pin_readings_and_save(
    qapp: QApplication,
) -> None:
    """Kept session transcripts share the live LookupCard: hover and click-to-pin show
    readings and meanings, and Save repaints marks and syncs New words."""
    archive = history_archive()
    tools = chinese_tools()
    card = LookupCard(tools)
    header = chinese_video(
        "s-lookup", "Lookup session", NOW, minutes=3, source="system"
    )
    archive.add_session(header)
    archive.add_lines(header, [computer_game_line(header)])
    history = HistoryPage(
        archive,
        now=NOW,
        zone=UTC_ZONE,
        learner=tools,
        card=card,
    )
    history.resize(1180, 720)
    history.show()
    qapp.processEvents()
    try:
        assert history.open_session(header.id)
        session = history.session
        assert session is not None
        qapp.processEvents()
        assert session.transcript.card is card

        # Hover opens lookup card with readings/meaning.
        point = _find_word_point(session.transcript, "电脑")
        _mouse(session.transcript, QEvent.Type.MouseMove, point)
        card._hover.timeout.emit()
        qapp.processEvents()
        assert card.isVisible() and not card.pinned
        shown_card = card.model.card()
        assert shown_card.word == "电脑"
        assert shown_card.readings

        # Click pins the lookup card.
        _mouse(session.transcript, QEvent.Type.MouseButtonPress, point)
        _mouse(session.transcript, QEvent.Type.MouseButtonRelease, point)
        qapp.processEvents()
        assert card.pinned and card.isVisible()

        # Saving from the lookup card persists to Vocabulary and syncs New words row.
        card.repaint()
        save_rect = next(rect for rect, hit in card.card_layout.hits if hit == "save")
        QTest.mouseClick(
            card, Qt.MouseButton.LeftButton, pos=save_rect.center().toPoint()
        )
        qapp.processEvents()
        entry = tools.lookup("电脑", "zh")[0].entry_id
        assert tools.vocabulary.saved_word(entry) is not None
        pc_row = next(
            row
            for row in (
                *session._layout.new_word_rows,
                *session._layout.unknown_word_rows,
            )
            if row.word.headword == "电脑"
        )
        assert pc_row.save_button.accessibleName() == "Saved"
    finally:
        card.close_card()
        card.close()
        history.close()
        archive.close()


def test_speaker_labels_you_and_pc_audio_never_system(qapp: QApplication) -> None:
    """Speaker labels normalize mic -> You and system -> PC/Mac audio everywhere."""
    system_label = "Mac audio" if sys.platform == "darwin" else "PC audio"
    assert display_source_name("mic") == "You"
    assert display_source_name("system") == system_label
    assert display_source_name("Discord.exe") == "Discord"

    archive = history_archive()
    h_sys = SessionHeader(
        "s-sys",
        NOW.isoformat(),
        (NOW + timedelta(minutes=3)).isoformat(),
        "other",
        "system",
        "en",
        "",
        "",
        True,
    )
    h_mic = SessionHeader(
        "s-mic",
        (NOW + timedelta(seconds=5)).isoformat(),
        (NOW + timedelta(minutes=3)).isoformat(),
        "microphone",
        "mic",
        "en",
        "",
        "",
        True,
    )
    archive.add_lines(
        h_sys,
        [
            SessionLine(
                h_sys.id,
                1,
                NOW.isoformat(),
                "First line",
                "",
                spoken_language="en",
                source_id="system",
            )
        ],
    )
    archive.add_lines(
        h_mic,
        [
            SessionLine(
                h_mic.id,
                1,
                (NOW + timedelta(seconds=5)).isoformat(),
                "My reply",
                "",
                spoken_language="en",
                source_id="mic",
                by_you=True,
            )
        ],
    )
    group = GroupTranscript(
        archive,
        (h_sys, h_mic),
        {h_sys.id: display_source_name("system"), h_mic.id: display_source_name("mic")},
    )
    page = SessionPage(archive, h_sys, group=group, zone=UTC_ZONE)
    try:
        page.resize(1180, 700)
        page.show()
        qapp.processEvents()
        assert "system" not in page.windowTitle().lower()
        assert system_label in page.windowTitle()
        assert "system" not in page.status.text().lower()
        assert system_label in page.status.text()
        assert "You" in page.status.text()
        chip_texts = [
            lbl.text() for lbl in page.status.findChildren(QLabel) if lbl.text()
        ]
        assert not any("system" in t.lower() for t in chip_texts), chip_texts
        assert any(system_label in t for t in chip_texts), chip_texts
        assert any("You" in t for t in chip_texts), chip_texts
        filter_texts = [b.text() for b in page.source_buttons.values()]
        assert system_label in filter_texts and "You" in filter_texts
        assert not any("system" in t.lower() for t in filter_texts)
    finally:
        page.close()
        archive.close()


def test_open_transcript_on_close_matrix_and_settings_toggle(
    qapp: QApplication, history_file: Path
) -> None:
    """Open transcript on caption close defaults ON, is wired in Settings > Sessions,
    and respects the empty/quitting/setting-off/already-open matrix."""
    assert AppSettings().open_transcript_on_close is True
    words = search_words()
    assert "open_transcript_on_close" in words
    assert "transcript" in words["open_transcript_on_close"]

    with _live_app(history_file) as (built, _listener):
        window = built.hub.window
        settings = built.hub.settings
        assert built.history is not None and built.history_page is not None
        assert built.history.recorder.flush()
        sid = built.history.session_id_for(WHOLE_SYSTEM)
        assert sid is not None

        # Setting defaults ON in UI and updates settings store.
        toggle = settings.sessions_extras.open_transcript_on_close.switch
        assert toggle.isChecked()
        toggle.click()
        qapp.processEvents()
        assert built.hub.desktop.settings.value.open_transcript_on_close is False
        toggle.click()
        qapp.processEvents()
        assert built.hub.desktop.settings.value.open_transcript_on_close is True

        # 1. Does NOT open when setting is off.
        window.go_to("home")
        assert not open_session_after_close(
            sid,
            open_on_close=False,
            quitting=False,
            hub=built.hub,
            history_page=built.history_page,
        )
        assert window.current == "home"

        # 2. Does NOT open on app quit.
        assert not open_session_after_close(
            sid,
            open_on_close=True,
            quitting=True,
            hub=built.hub,
            history_page=built.history_page,
        )
        assert window.current == "home"

        # 3. Does NOT open when session does not exist / empty.
        assert not open_session_after_close(
            "nonexistent-empty-session",
            open_on_close=True,
            quitting=False,
            hub=built.hub,
            history_page=built.history_page,
        )
        assert window.current == "home"

        # 4. Does NOT open a second view when Study is already open.
        window.live_strips[0].click()
        qapp.processEvents()
        assert window.current == "study"
        assert not open_session_after_close(
            sid,
            open_on_close=True,
            quitting=False,
            hub=built.hub,
            history_page=built.history_page,
        )
        assert window.current == "study"

        # 5. Opens when setting is ON, not quitting, session has lines, and no view open.
        window.go_to("home")
        built.windows.set_captioned([])
        built.history.finish_session()
        assert built.history.recorder.flush()
        qapp.processEvents()
        window.hide()
        assert open_session_after_close(
            sid,
            open_on_close=True,
            quitting=False,
            hub=built.hub,
            history_page=built.history_page,
        )
        qapp.processEvents()
        assert window.isVisible()
        assert window.current == "words"
        assert built.history_page.session is not None
        assert built.history_page.session.header.id == sid

        # 6. If that session is already open in HistoryPage, marks it Ended instead of reopening.
        opened = built.history_page.session
        assert not open_session_after_close(
            sid,
            open_on_close=True,
            quitting=False,
            hub=built.hub,
            history_page=built.history_page,
        )
        assert built.history_page.session is opened
        assert opened.status.state_badge is not None
        assert opened.status.state_badge.text() == "Ended"


def test_pop_out_review_rail_sections_and_icon_detail_chips(qapp: QApplication) -> None:
    """Embedded session offers Pop out; Review rail shows heading, 3 stats, icon+count
    section headers, sort toggle, compact Save/Known icon buttons, and icon detail chips."""
    archive = history_archive()
    tools = chinese_tools()
    header = chinese_video(
        "s-review", "Study session", NOW, minutes=5, source="Discord.exe"
    )
    archive.add_session(header)
    archive.add_lines(header, review_lines(header))
    history = HistoryPage(archive, now=NOW, zone=UTC_ZONE, learner=tools)
    history.resize(1180, 720)
    history.show()
    qapp.processEvents()
    try:
        assert history.open_session(header.id)
        session = history.session
        assert session is not None
        qapp.processEvents()

        # Embedded inside HistoryPage with Pop out button visible.
        assert not session.isWindow()
        assert session.pop_out_button.isVisible()

        # Header icon detail chips (date, time & length, source, language).
        assert session.status.findChild(QWidget, "session_page.chip.date") is not None
        assert session.status.findChild(QWidget, "session_page.chip.time") is not None
        assert (
            session.status.findChild(QWidget, "session_page.chip.source_0") is not None
        )
        assert (
            session.status.findChild(QWidget, "session_page.chip.languages") is not None
        )

        # Review rail heading + 3 scan figures + New words sort & compact icon buttons.
        rail = session._saved_rail
        assert rail.review_heading.text() == "Review"
        assert rail.stat_lines.text() == "3"
        assert rail.stat_new_words.text() == str(session.new_words.count())
        assert rail.unknown_words_count_badge is not None
        assert rail.unknown_words_count_badge.text() == str(
            session.unknown_words.count()
        )
        assert rail.new_words_sort.text() == "Most heard"
        assert rail.unknown_words_sort.text() == "Most heard"
        rail.unknown_words_sort.click()
        qapp.processEvents()
        assert rail.new_words_sort.text() == "Order heard"
        assert rail.unknown_words_sort.text() == "Order heard"
        assert session._layout.unknown_word_rows
        first_row = session._layout.unknown_word_rows[0]
        assert isinstance(first_row.save_button, GlyphButton)
        assert isinstance(first_row.known_button, GlyphButton)
        assert "×" in first_row.word_label.text()

        # Pop out detaches into its own standalone window and hides Pop out button.
        session.pop_out_button.click()
        qapp.processEvents()
        assert session.isWindow() and session.isVisible()
        assert not session.pop_out_button.isVisible()
        assert history.list.isVisible()
    finally:
        history.close()
        archive.close()


def test_h1_vocab_observer_cleanup_on_early_return_and_parent_teardown(
    qapp: QApplication,
) -> None:
    """Probes 1B & 1C: early-return open_session(..., line=missing) and parent window
    teardown unsubscribe Vocabulary listeners (no RuntimeError on next save/unsave),
    and SessionPage.closeEvent detaches say_it."""
    archive = history_archive()
    tools = chinese_tools()
    card = LookupCard(tools)
    header = chinese_video(
        "s-h1", "Observer teardown session", NOW, minutes=3, source="system"
    )
    archive.add_session(header)
    archive.add_lines(header, [computer_game_line(header)])
    found = tools.lookup("电脑", "zh")[0]
    entry = found.entry_id
    ctx = LookupContext("电脑游戏", "Computer game")
    baseline = len(tools.vocabulary._listeners)

    # Probe 1B: open_session with a missing line returns False and cleans up Vocabulary.
    history = HistoryPage(archive, now=NOW, zone=UTC_ZONE, learner=tools, card=card)
    try:
        assert not history.open_session(header.id, line=9999)
        qapp.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        qapp.processEvents()
        assert len(tools.vocabulary._listeners) == baseline
        tools.vocabulary.save(entry, "电脑", "", "diànnǎo", "computer", ctx)
        tools.vocabulary.unsave(entry)
    finally:
        history.close()
        history.deleteLater()
        qapp.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        qapp.processEvents()

    # Probe 1C: destroying a parent window with an embedded SessionPage cleans up
    # Vocabulary listeners even though Qt does not send closeEvent to child widgets.
    parent_win = QWidget()
    from PySide6.QtWidgets import QVBoxLayout

    box = QVBoxLayout(parent_win)
    embedded_history = HistoryPage(
        archive, now=NOW, zone=UTC_ZONE, learner=tools, card=card
    )
    box.addWidget(embedded_history)
    parent_win.resize(1180, 720)
    parent_win.show()
    qapp.processEvents()
    assert embedded_history.open_session(header.id)
    assert embedded_history.session is not None
    assert len(tools.vocabulary._listeners) == baseline + 1

    parent_win.close()
    parent_win.deleteLater()
    qapp.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    qapp.processEvents()
    assert len(tools.vocabulary._listeners) == baseline
    tools.vocabulary.save(entry, "电脑", "", "diànnǎo", "computer", ctx)
    tools.vocabulary.unsave(entry)

    # Closing SessionPage detaches say_it on its transcript canvas.
    class _SilentReader:
        def voices(self) -> tuple[Voice, ...]:
            return ()

        def read(
            self,
            chunks: Sequence[str],
            voice: Voice,
            rate: float,
            sounding: Sounding,
            ended: Ended,
            spoken: Spoken,
        ) -> None:
            ended(True)

        def stop(self) -> None:
            return None

    say_it = SelectionReading(_SilentReader())
    page = SessionPage(
        archive,
        header,
        learner=tools,
        card=card,
        say_it=say_it,
        zone=UTC_ZONE,
    )
    assert page.transcript.say_it is say_it
    page.close()
    assert page.transcript.say_it is None

    card.close_card()
    card.close()
    archive.close()


def test_m1_narrow_mode_hides_duplicate_toolbar_tabs_and_restores_wide(
    qapp: QApplication,
) -> None:
    """Probe 5A: below REVIEW_COLUMN_MIN_WIDTH only _narrow_tabs is visible; toolbar
    tabs stay hidden in narrow mode and reappear cleanly when widened >= 860 px."""
    archive = history_archive()
    header = chinese_video(
        "s-m1", "Narrow tabs session", NOW, minutes=2, source="system"
    )
    archive.add_lines(header, [computer_game_line(header)])
    page = SessionPage(archive, header, zone=UTC_ZONE)
    try:
        # Narrow: only _narrow_tabs is visible, never toolbar tabs.
        page.resize(820, 680)
        page.show()
        qapp.processEvents()
        assert page._narrow_tabs.isVisible()
        assert not page.transcript_tab.isVisible()
        assert not page.saved_tab.isVisible()

        page.narrow_review_tab.click()
        qapp.processEvents()
        assert page._narrow_tabs.isVisible()
        assert not page.transcript_tab.isVisible()
        assert not page.saved_tab.isVisible()

        page.narrow_transcript_tab.click()
        qapp.processEvents()
        assert page._narrow_tabs.isVisible()
        assert not page.transcript_tab.isVisible()
        assert not page.saved_tab.isVisible()

        # Wide: _narrow_tabs hides and toolbar tabs reappear cleanly.
        page.resize(1180, 680)
        qapp.processEvents()
        assert not page._narrow_tabs.isVisible()
        assert page.transcript_tab.isVisible()
        assert page.saved_tab.isVisible()
    finally:
        page.close()
        archive.close()


def test_m2_study_live_badge_repolishes_on_ended_and_remount(
    qapp: QApplication, history_file: Path
) -> None:
    """Probe 5B: StudyPage.live_badge repolishes to TEXT_DIM when switching to Ended
    and back to live green when mounted again."""
    with _live_app(history_file) as (built, _listener):
        window = built.hub.window
        window.live_strips[0].click()
        qapp.processEvents()
        study = window.pages["study"]
        assert isinstance(study, StudyPage)
        assert study.live_badge.text() == "Live"
        live_color = (
            study.live_badge.palette()
            .color(study.live_badge.foregroundRole())
            .name()
            .lower()
        )
        expected_ended = style.current()["TEXT_DIM"].lower()
        assert live_color != expected_ended

        # Close captions -> StudyPage.mark_ended() repolishes live_badge to TEXT_DIM.
        built.windows.set_captioned([])
        built.hub.desktop.set_connection(ConnectionState.STOPPED)
        built.hub.follow()
        qapp.processEvents()
        assert study.live_badge.text() == "Ended"
        assert study.live_badge.property("ended") is True
        ended_color = (
            study.live_badge.palette()
            .color(study.live_badge.foregroundRole())
            .name()
            .lower()
        )
        assert ended_color == expected_ended

        # Starting a new live session repolishes live_badge back to live green.
        built.windows.set_captioned([("system", WHOLE_SYSTEM)])
        built.hub.desktop.set_connection(ConnectionState.LISTENING)
        built.hub.follow()
        window.live_strips[0].click()
        qapp.processEvents()
        assert study.live_badge.text() == "Live"
        assert study.live_badge.property("ended") is False
        remount_color = (
            study.live_badge.palette()
            .color(study.live_badge.foregroundRole())
            .name()
            .lower()
        )
        assert remount_color == live_color


def test_m3_custom_source_names_preserved_for_system_and_microphone(
    qapp: QApplication,
) -> None:
    """Probe 5C: custom source_names labels for system/microphone are preserved in
    History rows and opened SessionPage header chips instead of being clobbered."""
    archive = history_archive()
    h_sys = SessionHeader(
        "s-custom-sys",
        NOW.isoformat(),
        (NOW + timedelta(minutes=3)).isoformat(),
        "system",
        "system",
        "zh",
        "",
        "",
        True,
    )
    h_mic = SessionHeader(
        "s-custom-mic",
        (NOW - timedelta(hours=2)).isoformat(),
        (NOW - timedelta(hours=2) + timedelta(minutes=3)).isoformat(),
        "microphone",
        "mic",
        "zh",
        "",
        "",
        True,
    )
    archive.add_lines(
        h_sys,
        [
            SessionLine(
                h_sys.id, 1, NOW.isoformat(), "你好", "Hello", spoken_language="zh"
            )
        ],
    )
    archive.add_lines(
        h_mic,
        [
            SessionLine(
                h_mic.id,
                1,
                (NOW - timedelta(hours=2)).isoformat(),
                "再见",
                "Bye",
                spoken_language="zh",
                by_you=True,
            )
        ],
    )
    custom_labels = {"system": "Living Room TV", "mic": "Desk Mic"}
    history = HistoryPage(
        archive,
        now=NOW,
        zone=UTC_ZONE,
        source_name=lambda sid: custom_labels.get(sid, sid),
    )
    history.resize(1180, 720)
    history.show()
    qapp.processEvents()
    try:
        rows = [history.list.item(i).text() for i in range(history.list.count())]
        assert any("Living Room TV" in text for text in rows), rows
        assert any("Desk Mic" in text for text in rows), rows
        assert not any("PC audio" in text or "Mac audio" in text for text in rows), rows

        assert history.open_session(h_sys.id)
        session = history.session
        assert session is not None
        qapp.processEvents()
        assert "Living Room TV" in session.windowTitle()
        assert "Living Room TV" in session.status.text()
        assert "PC audio" not in session.status.text()
        assert "Mac audio" not in session.status.text()
    finally:
        history.close()
        archive.close()


def test_l1_open_session_after_close_skips_existing_zero_line_session(
    qapp: QApplication, history_file: Path
) -> None:
    """Probe 6A: open_session_after_close does not open an existing 0-line DB session."""
    with _live_app(history_file) as (built, _listener):
        assert built.history_archive is not None and built.history_page is not None
        window = built.hub.window
        empty = SessionHeader(
            "s-empty-row",
            NOW.isoformat(),
            (NOW + timedelta(seconds=10)).isoformat(),
            "system",
            "system",
            "zh",
            "",
            "",
            True,
        )
        built.history_archive.add_session(empty)
        window.go_to("home")
        qapp.processEvents()
        assert not open_session_after_close(
            empty.id,
            open_on_close=True,
            quitting=False,
            hub=built.hub,
            history_page=built.history_page,
        )
        assert window.current == "home"
        assert built.history_page.session is None


def test_l2_space_toggles_playback_on_review_lists_and_ignores_inputs(
    qapp: QApplication,
) -> None:
    """Probe 4: Space toggles playback when focus is on Review's saved or new_words
    ContentList, while still typing spaces in Notes, Key words, Find, Title, and
    line editor, and toggling buttons without starting playback."""
    archive = history_archive()
    tools = chinese_tools()
    header = replace(
        chinese_video("s-l2", "Space focus session", NOW, minutes=2, source="system"),
        notes="note",
        key_words="topic",
    )
    archive.add_lines(
        header, [replace(computer_game_line(header), start_ms=0, end_ms=1000)]
    )
    audio = _audio_with_gap()
    speaker = SimpleNamespace(play_clip=lambda *a, **k: None)
    playback = SessionPlayback(audio, speaker, lambda *_: None)
    saved_sentences = (
        SavedSentence(
            "sent-l2",
            "电脑游戏",
            "Computer game",
            (),
            NOW,
            session_id=header.id,
            line_number=1,
        ),
    )
    page = SessionPage(
        archive,
        header,
        playback=playback,
        learner=tools,
        saved_sentences=saved_sentences,
        zone=UTC_ZONE,
    )
    try:
        page.resize(1180, 720)
        page.show()
        qapp.processEvents()
        assert page.saved.count() == 1
        assert page.unknown_words.count() >= 1

        # Space on saved ContentList toggles play/pause.
        page.saved.setFocus()
        qapp.processEvents()
        assert playback.play.text() == "Play"
        QTest.keyClick(page.saved, Qt.Key.Key_Space)
        qapp.processEvents()
        assert playback.play.text() == "Pause"
        QTest.keyClick(page.saved, Qt.Key.Key_Space)
        qapp.processEvents()
        assert playback.play.text() == "Play"

        # Space on unknown_words ContentList toggles play/pause.
        page.unknown_words.setFocus()
        qapp.processEvents()
        QTest.keyClick(page.unknown_words, Qt.Key.Key_Space)
        qapp.processEvents()
        assert playback.play.text() == "Pause"
        QTest.keyClick(page.unknown_words, Qt.Key.Key_Space)
        qapp.processEvents()
        assert playback.play.text() == "Play"

        # Text inputs still receive Space without starting playback.
        for widget in (page.notes, page.key_words.add_input, page.find_box, page.title):
            widget.setFocus()
            qapp.processEvents()
            QTest.keyClick(widget, Qt.Key.Key_Space)
            qapp.processEvents()
            assert playback.play.text() == "Play"

        # Line editor input also receives Space without starting playback.
        page.transcript.setCurrentRow(0)
        page._editing.open_editor()
        qapp.processEvents()
        page.editor_original.setFocus()
        qapp.processEvents()
        before = page.editor_original.text()
        QTest.keyClick(page.editor_original, Qt.Key.Key_Space)
        qapp.processEvents()
        assert playback.play.text() == "Play"
        assert (
            page.editor_original.text().endswith(" ")
            or len(page.editor_original.text()) == len(before) + 1
        )
    finally:
        page.close()
        archive.close()


def test_l3_live_session_bar_menu_deletes_children_after_use(
    qapp: QApplication,
) -> None:
    """Probe 2: clicking the 2-session LiveSessionBar chooses a source and deletes its
    popup QMenu instead of accumulating child QMenu widgets."""
    window = MainWindow(QAction("Quit"))
    window.add_page("home", "Home", QWidget())
    window.add_page("settings", "Settings", QWidget(), "foot")
    window.resize(1000, 680)
    window.show()
    try:
        window.set_live_sessions(
            (("system", "PC audio", ""), ("Discord", "Discord", "")), joined=False
        )
        window.go_to("settings")
        qapp.processEvents()
        assert window.live_bar.isVisible()
        assert "2 live sessions" in window.live_bar.text()

        chosen: list[str] = []
        window.live_source_wanted.connect(chosen.append)

        def _trigger_second() -> None:
            popup = QApplication.activePopupWidget()
            assert isinstance(popup, QMenu)
            actions = popup.actions()
            assert len(actions) == 2
            actions[1].trigger()
            popup.close()

        def _dismiss() -> None:
            popup = QApplication.activePopupWidget()
            assert isinstance(popup, QMenu)
            popup.close()

        QTimer.singleShot(0, _trigger_second)
        window.live_bar.click()
        qapp.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        qapp.processEvents()
        assert chosen == ["Discord"]

        QTimer.singleShot(0, _dismiss)
        window.live_bar.click()
        qapp.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        qapp.processEvents()
        assert window.live_bar.findChildren(QMenu) == []

        # A reused strip must follow the current source after a reorder.
        first, second = window.live_strips
        window.set_live_sessions(
            (("Discord", "Discord", ""), ("system", "PC audio", ""))
        )
        first.click()
        second.click()
        assert chosen == ["Discord", "Discord", "system"]
    finally:
        window.close()
        window.deleteLater()
        qapp.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        qapp.processEvents()


def test_l5_word_click_flag_clears_after_line_clicked_emit(qapp: QApplication) -> None:
    """Probe 3: clicking a word pins LookupCard without jumping playback, and resets
    _last_click_was_word so a subsequent non-mouse line_clicked emit is not swallowed."""
    archive = history_archive()
    tools = chinese_tools()
    card = LookupCard(tools)
    header = chinese_video(
        "s-l5", "Word vs playback session", NOW, minutes=2, source="system"
    )
    archive.add_lines(
        header,
        [
            replace(computer_game_line(header), start_ms=1000, end_ms=2500),
            SessionLine(
                header.id,
                2,
                (NOW + timedelta(seconds=5)).isoformat(),
                "图书馆很好",
                "Library is great",
                spoken_language="zh",
                start_ms=5000,
                end_ms=7000,
            ),
        ],
    )
    rate = 16_000
    audio = RecordedSession(
        (Stretch("system", 0, rate, 160_000, lambda _o, n: np.zeros(n, np.float32)),),
        rate,
        has_history_timing=True,
    )
    play_calls: list[object] = []
    speaker = SimpleNamespace(play_clip=lambda load, *a, **k: play_calls.append(load))
    playback = SessionPlayback(audio, speaker, lambda *_: None)
    page = SessionPage(
        archive,
        header,
        playback=playback,
        learner=tools,
        card=card,
        zone=UTC_ZONE,
    )
    try:
        page.resize(1180, 720)
        page.show()
        qapp.processEvents()

        # Click a word: LookupCard pins and audio playback does NOT jump.
        point = _find_word_point(page.transcript, "电脑")
        _mouse(page.transcript, QEvent.Type.MouseButtonPress, point)
        _mouse(page.transcript, QEvent.Type.MouseButtonRelease, point)
        qapp.processEvents()
        assert card.pinned and card.isVisible()
        assert len(play_calls) == 0

        # Non-mouse line_clicked emit immediately after must NOT be swallowed.
        page.transcript.line_clicked.emit(2)
        qapp.processEvents()
        assert len(play_calls) == 1
        assert playback.timeline.value() == 5000
    finally:
        card.close_card()
        card.close()
        page.close()
        archive.close()


def test_edit_unsaved_line_does_not_autosave_but_keeps_saved_line_saved(
    qapp: QApplication,
) -> None:
    from polyglotic_desktop.core.learning.sentences import SentencePart

    archive = history_archive()
    tools = chinese_tools()
    header = chinese_video("s-edit", "Edit session", NOW, minutes=1, source="system")
    archive.add_lines(
        header,
        [
            replace(computer_game_line(header), number=1),
            SessionLine(
                header.id,
                2,
                (NOW + timedelta(seconds=5)).isoformat(),
                "图书馆很好",
                "Library is great",
                spoken_language="zh",
            ),
        ],
    )
    saved = tools.vocabulary.save_sentence(
        (SentencePart("图书馆很好", "Library is great"),),
        "图书馆很好",
        "Library is great",
        "en",
        header.id,
        2,
    )
    page = SessionPage(archive, header, learner=tools, zone=UTC_ZONE)
    try:
        page.transcript.setCurrentRow(0)
        page._editing.open_editor()
        assert tools.vocabulary.sentences_saved_in(header.id) == [saved]
        assert not page.transcript.item(0).data(Qt.ItemDataRole.UserRole + 1)
        assert not page.fix_transcript.isEnabled()
        page.editor_original.setText("电脑很好")
        page.save_edit.click()
        qapp.processEvents()
        assert [s.id for s in tools.vocabulary.sentences_saved_in(header.id)] == [
            saved.id
        ]
        (edited_line,) = archive.open_at(header.id, 1, limit=1)
        assert edited_line.edited_original == "电脑很好"

        page.transcript.setCurrentRow(1)
        page._editing.open_editor()
        assert page.fix_transcript.isEnabled()
        page.editor_original.setText("图书馆很大")
        page.save_edit.click()
        qapp.processEvents()
        (after,) = tools.vocabulary.sentences_saved_in(header.id)
        assert after.id == saved.id
        assert after.original == "图书馆很大"
    finally:
        page.close()
        archive.close()


def test_per_line_play_stops_at_line_end_and_transport_play_is_continuous(
    qapp: QApplication,
) -> None:
    archive = history_archive()
    header = chinese_video("s-line-play", "Line play", NOW, minutes=1, source="system")
    archive.add_lines(
        header,
        [
            SessionLine(
                header.id,
                1,
                NOW.isoformat(),
                "第一句",
                "First",
                spoken_language="zh",
                start_ms=1000,
                end_ms=2500,
            ),
            SessionLine(
                header.id,
                2,
                (NOW + timedelta(seconds=4)).isoformat(),
                "第二句",
                "Second",
                spoken_language="zh",
                start_ms=5000,
                end_ms=7000,
            ),
        ],
    )
    rate = 16_000
    recorded_ends: list[int | None] = []
    recorded_skips: list[object] = []

    class _SpyRecordedSession(RecordedSession):
        def playback(self, *args, **kwargs):
            recorded_ends.append(kwargs.get("end_ms"))
            recorded_skips.append(kwargs.get("skip_ranges"))
            yield from super().playback(*args, **kwargs)

    audio = _SpyRecordedSession(
        (Stretch("system", 0, rate, 160_000, lambda _o, n: np.zeros(n, np.float32)),),
        rate,
        has_history_timing=True,
    )
    ended_callbacks: list[object] = []
    positions: list[int | None] = []

    def play_clip(blocks, _sounding, ended, _fallback):
        list(blocks())
        ended_callbacks.append(ended)

    speaker = SimpleNamespace(play_clip=play_clip)
    playback = SessionPlayback(audio, speaker, lambda *_: None)
    playback.playing_position.connect(positions.append)
    page = SessionPage(archive, header, playback=playback, zone=UTC_ZONE)
    try:
        assert page.play_recorded_line(1)
        qapp.processEvents()
        assert recorded_ends[-1] == 2500
        assert recorded_skips[-1] == ()
        assert playback._stop_at_ms == 2500
        assert playback.play.text() == "Pause"

        # Changing speed while playing a single line preserves its stop boundary.
        playback.speed.setCurrentIndex(playback.speed.findData(1.5))
        qapp.processEvents()
        assert recorded_ends[-1] == 2500
        assert playback._stop_at_ms == 2500

        # Finishing the clip stops cleanly at line end and resets Play state.
        ended_callbacks[-1](True)  # type: ignore[operator]
        qapp.processEvents()
        assert playback.play.text() == "Play"
        assert playback._stop is None
        assert playback._stop_at_ms is None
        assert playback.timeline.value() == 2500
        assert positions[-1] is None

        # Top transport Play / Space clears any boundary and plays continuously.
        assert playback.toggle_playback()
        qapp.processEvents()
        assert recorded_ends[-1] is None
        assert playback._stop_at_ms is None
        assert playback.play.text() == "Pause"
        assert playback.toggle_playback()
        assert playback.play.text() == "Play"
    finally:
        page.close()
        archive.close()


def test_session_line_actions_copy_and_save_audio_clip(
    qapp: QApplication,
    tmp_path: Path,
    monkeypatch: object,
) -> None:
    import io
    import wave

    from PySide6.QtWidgets import QFileDialog

    from polyglotic_desktop.ui_next.kit.toast import current_toast
    from polyglotic_desktop.ui_next.line_karaoke import LineSpeaker
    from polyglotic_desktop.ui_next.saved_parts import sentence_actions

    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(16000)
        wf.writeframes(b"\x01\x02" * 160)
    wav_data = buf.getvalue()

    archive = history_archive()
    header = chinese_video("s-clip", "Clip session", NOW, minutes=1, source="system")
    archive.add_lines(
        header,
        [
            SessionLine(
                header.id,
                1,
                NOW.isoformat(),
                "没有录音",
                "No audio",
                spoken_language="zh",
            ),
            SessionLine(
                header.id,
                2,
                (NOW + timedelta(seconds=2)).isoformat(),
                "有录音",
                "Has audio",
                spoken_language="zh",
                start_ms=1000,
                end_ms=2500,
            ),
        ],
    )
    rate = 16_000
    audio = RecordedSession(
        (Stretch("system", 0, rate, 80_000, lambda _o, n: np.zeros(n, np.float32)),),
        rate,
        has_history_timing=True,
    )
    clip_speaker = SimpleNamespace(play_clip=lambda *_a, **_k: None, stop=lambda: None)
    speaker = LineSpeaker(clip_speaker, lambda _lang: None)
    seen_targets: list[object] = []

    def clip_bytes(target: object) -> tuple[bytes, str]:
        seen_targets.append(target)
        return (wav_data, "wav")

    speaker.clip_bytes = clip_bytes
    playback = SessionPlayback(audio, clip_speaker, lambda *_: None)
    page = SessionPage(
        archive, header, playback=playback, line_speaker=speaker, zone=UTC_ZONE
    )
    try:
        page.show()
        qapp.processEvents()
        page.transcript.setCurrentRow(0)
        page._editing.selected_line(0)
        assert not page.copy_clip.isVisible() and not page.copy_clip.isEnabled()
        assert not page.save_clip.isVisible() and not page.save_clip.isEnabled()

        page.transcript.setCurrentRow(1)
        page._editing.selected_line(1)
        assert page._line_actions_bar.isVisible()
        assert page.copy_clip.isVisible() and page.copy_clip.isEnabled()
        assert page.save_clip.isVisible() and page.save_clip.isEnabled()

        sentence_actions._cleanup_clipboard_and_temp()
        page.copy_clip.click()
        urls = qapp.clipboard().mimeData().urls()
        assert len(urls) == 1
        copied_path = Path(urls[0].toLocalFile())
        assert copied_path.parent.name.startswith("polyglotic-clips-")
        assert copied_path.read_bytes() == wav_data
        toast = current_toast()
        assert toast is not None and toast.text() == "Audio clip copied"
        sentence_actions._cleanup_clipboard_and_temp()
        assert not copied_path.parent.exists()

        out_path = tmp_path / "session_clip.wav"
        monkeypatch.setattr(  # type: ignore[attr-defined]
            QFileDialog, "getSaveFileName", lambda *_a, **_k: (str(out_path), "WAV")
        )
        page.save_clip.click()
        assert out_path.read_bytes() == wav_data
        assert len(seen_targets) == 2
    finally:
        sentence_actions._cleanup_clipboard_and_temp()
        page.close()
        archive.close()


def test_session_page_set_session_state_transitions_live_and_ended(
    qapp: QApplication, tmp_path: Path
) -> None:
    """SessionPage.set_session_state transitions cleanly between live, ended, and hidden."""
    archive = history_archive(tmp_path / "state.db")
    header = chinese_video("s-state", "State check", NOW, minutes=5, source="browser")
    archive.add_session(header)
    archive.add_lines(header, review_lines(header))
    page = SessionPage(archive, header, zone=UTC_ZONE, session_state="live")
    try:
        page.show()
        qapp.processEvents()
        assert page.status.state_badge is not None
        assert page.status.state_badge.text() == "Live"

        page.set_session_state("ended")
        assert page.status.state_badge is not None
        assert page.status.state_badge.text() == "Ended"

        page.set_session_state("live")
        assert page.status.state_badge is not None
        assert page.status.state_badge.text() == "Live"

        page.set_session_state(None)
        assert page.status.state_badge is None
    finally:
        page.close()
        archive.close()
