"""Kept Transcript renders saved links without losing its opening budget."""

import json
import os
import subprocess
import sys
from contextlib import closing
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import cast

import numpy as np
import pytest
from PySide6.QtCore import QEvent, QObject, Qt
from PySide6.QtGui import QFontMetricsF
from PySide6.QtTest import QSignalSpy, QTest
from PySide6.QtWidgets import QApplication
from tests.budget_judge import sampled, within
from tests.ui_next.test_words import settle
from tests.ui_next.test_words_sentence_card_rows import app, local_data, save_from
from tests.ui_next.test_words_sentences import rows
from tools.settings_corpus.reopen import LAST_RELEASE_REF, load_release_src

from polyglotic_desktop.adapters.sqlite_history import SqliteHistory
from polyglotic_desktop.app.transcript_player import RecordedSession, Stretch
from polyglotic_desktop.core.history import KeepFor, Retention
from polyglotic_desktop.core.listening.caption_model import Words
from polyglotic_desktop.core.listening.display import RowKind, WordLinks
from polyglotic_desktop.core.listening.timing import VAD_SAMPLE_RATE
from polyglotic_desktop.perf import budgets
from polyglotic_desktop.platform.clip_store import ClipStore, flac
from polyglotic_desktop.ports.clips import ClipMode, Recording
from polyglotic_desktop.ports.history import SessionHeader, SessionLine
from polyglotic_desktop.ui_next import style, transcript_window
from polyglotic_desktop.ui_next.archive_presentation import (
    PLAYING_LINE_ROLE,
    PLAYING_WORD_ROLE,
    ArchivePresentation,
)
from polyglotic_desktop.ui_next.history_page import HistoryPage, _HistoryLearner
from polyglotic_desktop.ui_next.line_actions import LineSpeaker
from polyglotic_desktop.ui_next.session_page import SessionPage
from polyglotic_desktop.ui_next.session_playback import SessionPlayback
from polyglotic_desktop.ui_next.transcript_window import TranscriptColors
from polyglotic_desktop.ui_next.views.caption_window import CaptionLook

__all__ = ["app", "local_data"]  # app entry fixtures

LOOK = CaptionLook(word_links=WordLinks.ARROWS)
LINKS = '[{"original":[0,4],"translation":[0,5],"key":true,"confidence":0.9}]'


def test_kept_row_reuses_verified_links_and_does_not_guess_language(qapp):
    view = ArchivePresentation(LOOK, None, TranscriptColors())
    row = SessionLine(
        "session",
        17,
        "2026-11-30T12:00:00+00:00",
        "Hola",
        "Hello",
        spoken_language="es",
        links_json=LINKS,
    )
    line = view.line(row, "12:00", False)
    assert line is not None
    assert line.rows[0].language == "es"
    assert line.rows[1].language is None
    assert line.rows[0].links[0].link == line.rows[1].links[0].link
    assert view.marks(line, 0) and view.marks(line, 1)
    assert view.line(replace(row, edited_translation="Hi"), "", False) is None
    assert view.line(replace(row, edited_translation="Hi"), "", True) is not None
    assert (
        view.line(
            replace(row, links_json='[{"original":[true,4],"translation":[0,5]}]'),
            "",
            False,
        )
        is None
    )


def test_history_opens_readings_for_the_known_spoken_language_only(qapp, tmp_path):
    start = datetime(2026, 11, 30, 12, tzinfo=UTC)
    archive = SqliteHistory(
        tmp_path / "readings.db", rules=Retention(KeepFor.FOREVER), now=start
    )
    header = SessionHeader(
        "readings",
        start.isoformat(),
        start.isoformat(),
        "video",
        "Video",
        "ko",
        "Lesson",
        "",
        True,
    )
    archive.add_session(header)
    row = SessionLine(
        header.id, 0, start.isoformat(), "여보세요", "안녕하세요", spoken_language="ko"
    )
    archive.add_lines(header, (row, replace(row, number=1, spoken_language="")))
    look = CaptionLook(reading_lines=("ko",))
    learner = cast(
        _HistoryLearner,
        SimpleNamespace(ready=False, every=(), learns=lambda _language: False),
    )
    page = HistoryPage(archive, caption_look=lambda: look, learner=learner)
    try:
        assert page.open_session(header.id)
        session = page.session
        assert session is not None
        presentation = session._presentation
        assert presentation is not None
        line = presentation.line(row, "12:00", False)
        assert line is not None
        laid = presentation.layout.laid(line, 600, 1.0)
        source = laid.rows[0]
        assert laid.label is not None and source.above and source.above_font is not None
        ascent = QFontMetricsF(source.above_font).ascent()
        assert min(source.top + reading.y - ascent for reading in source.above) >= (
            laid.label.boundingRect().bottom()
        )
        assert not laid.rows[1].above
        assert presentation.line(replace(row, spoken_language=""), "", False) is None
        assert session.transcript.item(1).text().strip().startswith("여보세요")
        scale = style.windows_text_scale()
        try:
            style.use_text_scale(2.0)
            session.resize(560, 700)
            session.show()
            qapp.processEvents()
            session.transcript.viewport().repaint()
            assert (
                session.transcript.visualItemRect(session.transcript.item(0)).height()
                > laid.height
            )
        finally:
            style.use_text_scale(scale)
        session.close()
        look = CaptionLook()
        assert page.open_session(header.id)
        session = page.session
        assert session is not None and session._presentation is None
        session.close()
    finally:
        if page.session is not None:
            page.session.close()
        page.close()
        archive.close()


@pytest.mark.parametrize("text_size", ["normal", "largest"])
@pytest.mark.row(115)
def test_replay_lights_fast_words_and_their_translated_spans(
    qapp, tmp_path, monkeypatch, text_size
):
    monkeypatch.setattr(style, "_text_scale", 1.0)
    monkeypatch.setattr(style, "_app_text_size", style.APP_TEXT_SIZES[text_size])
    start = datetime(2026, 11, 30, 12, tzinfo=UTC)
    archive = SqliteHistory(tmp_path / "timed.db", rules=Retention(), now=start)
    header = SessionHeader(
        "timed",
        start.isoformat(),
        start.isoformat(),
        "video",
        "Video",
        "es,en",
        "Lesson",
        "",
        True,
    )
    words = json.dumps(
        [
            {"original": [0, 3], "start_ms": 0, "end_ms": 35},
            {"original": [4, 7], "start_ms": 40, "end_ms": 76},
            {"original": [8, 12], "start_ms": 80, "end_ms": 118},
        ]
    )
    links = json.dumps(
        [
            {"original": [0, 3], "translation": [4, 7]},
            {"original": [4, 7], "translation": [0, 3]},
            {"original": [8, 12], "translation": [8, 13]},
        ]
    )
    row = SessionLine(
        header.id,
        1,
        header.started_at,
        "uno dos tres",
        "two one three",
        spoken_language="es",
        start_ms=0,
        end_ms=120,
        words_json=words,
        links_json=links,
    )
    archive.add_lines(
        header,
        [
            row,
            replace(
                row,
                number=2,
                start_ms=3500,
                end_ms=3600,
                words_json='[{"original":[0,3],"start_ms":3500,"end_ms":3600}]',
            ),
            replace(row, number=3, start_ms=3600, end_ms=3900, words_json="[]"),
        ],
    )
    archive.edit_line(header.id, 2, "edited", row.translation, header.started_at)
    rate = 8_000

    def stretch(at: int, frames: int) -> Stretch:
        return Stretch(
            "system", at, rate, frames, lambda _offset, n: np.zeros(n, np.float32)
        )

    class Speaker:
        def play_clip(self, load, sounding, ended, fallback=None):
            self.load, self.sounding = load, sounding

    speaker = Speaker()
    clock = SimpleNamespace(now=0.0)
    audio = RecordedSession(
        (stretch(0, 960), stretch(3500, 3200)),
        rate,
        has_history_timing=True,
        encoded_bytes=8192,
    )
    footer = SessionPlayback(
        audio,
        speaker,
        lambda *_: None,
        delete_audio=lambda done: done(True),
        clock=lambda: clock.now,
    )
    painted = []
    rects = transcript_window.word_rects

    def observe_paint(laid, marked):
        painted[:] = marked
        return rects(laid, marked)

    monkeypatch.setattr(transcript_window, "word_rects", observe_paint)
    page = HistoryPage(archive, caption_look=lambda: LOOK)
    page.playback_for = lambda _: footer
    try:
        assert page.open_session(header.id)
        session = page.session
        assert session is not None
        session.resize(560 if text_size == "largest" else 800, 650)
        qapp.processEvents()
        transcript = session.transcript
        first, edited, untimed = (transcript.item(i) for i in range(3))
        footer.speed.setCurrentIndex(footer.speed.findData(2.0))
        footer.play.click()
        qapp.processEvents()
        menu = session.more_menu()
        delete_action = next(
            action
            for action in menu.actions()
            if action.objectName() == "history.delete_audio"
        )
        assert "MB" in delete_action.text() or "kB" in delete_action.text()
        assert "MiB" not in delete_action.text()
        assert footer.timeline.has_gaps
        assert all(
            control.isVisible() and footer.rect().contains(control.geometry())
            for control in (
                footer.previous_caption,
                footer.play,
                footer.next_caption,
                footer.timeline,
                footer.skip_silences,
                footer.speed,
            )
        )
        assert footer.timeline.width() >= (110 if text_size == "largest" else 130)
        assert not footer.timeline.geometry().intersects(footer.speed.geometry())
        assert not footer.skip_silences.geometry().intersects(footer.speed.geometry())
        if text_size == "largest":
            assert footer.speed.geometry().top() > footer.timeline.geometry().bottom()
        else:
            assert footer.speed.geometry().left() > footer.timeline.geometry().right()
        with closing(speaker.load()) as blocks:
            pcm, heard_rate = next(blocks)
            speaker.sounding(clock.now, len(pcm) / (2 * heard_rate))
            for at, span, translated in (
                (0.010, (0, 3), (4, 7)),
                (0.027, (4, 7), (0, 3)),
                (0.045, (8, 12), (8, 13)),
            ):
                clock.now = at
                footer._advance_playhead()
                assert first.data(PLAYING_LINE_ROLE)
                assert first.data(PLAYING_WORD_ROLE) == span
                painted.clear()
                transcript.viewport().repaint()
                assert painted == [
                    Words(RowKind.ORIGINAL, 0, *span),
                    Words(RowKind.TRANSLATION, 0, *translated),
                ]
            for at, playing in ((0.065, edited), (0.115, untimed)):
                clock.now = at
                footer._advance_playhead()
                assert not first.data(PLAYING_LINE_ROLE)
                assert playing.data(PLAYING_LINE_ROLE)
                assert playing.data(PLAYING_WORD_ROLE) is None
                painted.clear()
                transcript.viewport().repaint()
                assert len(painted) == 1 and painted[0].side is RowKind.ORIGINAL
            footer.play.click()
            speaker.sounding(clock.now, 0.1)
            assert untimed.data(PLAYING_LINE_ROLE)

        footer.timeline.setValue(50)
        assert not untimed.data(PLAYING_LINE_ROLE)
        assert first.data(PLAYING_LINE_ROLE)
        assert first.data(PLAYING_WORD_ROLE) == (4, 7)
        footer.stop()
        assert not first.data(PLAYING_LINE_ROLE)
        footer.timeline.setValue(50)
        footer.play.click()
        with closing(speaker.load()) as blocks:
            pcm, heard_rate = next(blocks)
            speaker.sounding(clock.now, len(pcm) / (2 * heard_rate))
            assert first.data(PLAYING_LINE_ROLE)
            assert first.data(PLAYING_WORD_ROLE) == (4, 7)
            footer.stop()
    finally:
        page.close()
        archive.close()


@pytest.mark.timing
@pytest.mark.parametrize("at_line", [None, 3999])
def test_4000_linked_rows_open_within_the_session_budget(
    qapp: QApplication, tmp_path, at_line: int | None
):
    start = datetime(2026, 11, 30, 12, tzinfo=UTC)
    archive = SqliteHistory(
        tmp_path / "linked.db", rules=Retention(KeepFor.FOREVER), now=start
    )
    header = SessionHeader(
        "linked",
        start.isoformat(),
        start.isoformat(),
        "video",
        "Video",
        "es, en",
        "Lesson",
        "",
        True,
    )
    archive.add_session(header)
    archive.add_lines(
        header,
        (
            SessionLine(
                header.id,
                n,
                (start + timedelta(seconds=n)).isoformat(),
                f"Hola original {n}",
                f"Hello translation {n}",
                spoken_language="es",
                links_json=LINKS,
            )
            for n in range(4000)
        ),
    )
    pages: list[SessionPage] = []

    def open_transcript():
        if pages:
            pages.pop().close()
        page = SessionPage(archive, header, at_line=at_line, look=LOOK)
        page.resize(800, 700)
        page.show()
        page.transcript.viewport().repaint()
        pages.append(page)

    try:
        within(
            budgets.HISTORY_SESSION_FIRST_PAINT,
            lambda: sampled(qapp, [open_transcript], warm=False),
        )
        view = pages[-1].transcript
        if at_line is None:
            assert view.count() == 4000
            assert view.viewport().rect().intersects(view.visualItemRect(view.item(0)))
            return
        current = view.currentItem()
        assert current is not None
        assert view.viewport().rect().intersects(view.visualItemRect(current))
        assert current.data(Qt.ItemDataRole.UserRole) == 3999
        earlier = view.item(0).data(Qt.ItemDataRole.UserRole)
        view.verticalScrollBar().setValue(view.verticalScrollBar().minimum())
        qapp.processEvents()
        assert view.item(0).data(Qt.ItemDataRole.UserRole) < earlier
        pages[-1].find_box.setText("original 3")
        current = view.currentItem()
        assert current is not None and current.data(Qt.ItemDataRole.UserRole) == 3
        assert view.viewport().rect().intersects(view.visualItemRect(current))
    finally:
        for page in pages:
            page.close()
        archive.close()


class _AudioOutput:
    """Collect the PCM that would reach the audio device."""

    def __init__(self):
        self.blocks = []

    def play_clip(self, load, sounding, ended, fallback=None):
        self.blocks.append(next(load()))

    def stop(self):
        pass


def _keep_review_session(archive, session_id, title, original, numbers):
    start = datetime(2026, 11, 30, 12, tzinfo=UTC)
    stamp = start.isoformat()
    header = SessionHeader(
        session_id, stamp, stamp, "video", "practice-player", "zh,en", title, "", True
    )
    archive.add_lines(
        header,
        [
            SessionLine(
                session_id,
                number,
                stamp,
                original,
                "Practice line",
                start_ms=0,
                end_ms=1000,
            )
            for number in numbers
        ],
    )
    return header


def _put_review_audio(store, key, mode, session_id, value):
    samples = np.full(VAD_SAMPLE_RATE, value, dtype=np.int16)
    store.append(
        Recording(key, session_id, 1, mode, "Practice player", 0),
        [(0, flac(samples))],
    )
    return samples.astype("<i2").tobytes(), VAD_SAMPLE_RATE


def _history_item(listing, session_id):
    return next(
        listing.item(index)
        for index in range(listing.count())
        if listing.item(index).data(Qt.ItemDataRole.UserRole) == session_id
    )


def _open_history_row(history, session_id, *, redundant_save=False):
    listing = history.list
    before = _history_item(listing, session_id)
    listing.scrollToItem(before)
    settle()
    item = _history_item(listing, session_id)
    if redundant_save:
        assert item is before, "already displayed save replaced the selected row"
    assert listing.viewport().rect().contains(listing.visualItemRect(item).center())
    QTest.mouseClick(
        listing.viewport(),
        Qt.MouseButton.LeftButton,
        pos=listing.visualItemRect(item).center(),
    )
    assert listing.currentItem() is item
    scroll = listing.verticalScrollBar().value()
    QTest.keyClick(listing, Qt.Key.Key_Return)
    settle()
    assert history.session is not None
    assert history.session.header.id == session_id
    return history.session, item, scroll


def _assert_visible_review_line(session, number, original):
    listing = session.transcript
    current = listing.currentItem()
    assert current is not None
    assert current.data(Qt.ItemDataRole.UserRole) == number
    assert original in current.text()
    review = session._saved_rail
    assert listing.isVisible() and review.isVisible()
    if session.saved.count() > 0:
        assert session.saved.isVisible()
    transcript_left = listing.mapTo(session, listing.rect().topLeft()).x()
    review_left = review.mapTo(session, review.rect().topLeft()).x()
    assert transcript_left + listing.width() <= review_left
    assert listing.viewport().rect().intersects(listing.visualItemRect(current))


def test_history_opens_two_kept_transcripts_and_returns_to_the_same_row(
    request, local_data, tmp_path
):
    from tests.ui_next.test_history_live_and_recovery import _finished

    from polyglotic_desktop.core.listening.sources import WHOLE_SYSTEM

    writer = load_release_src(
        LAST_RELEASE_REF,
        tmp_path / "older-writer",
        repo_root=Path(__file__).resolve().parents[2],
    )
    script = """
import sys
from datetime import datetime
from pathlib import Path
from polyglotic_desktop.adapters.sqlite_history import SqliteHistory
from polyglotic_desktop.core.history import KeepFor, Retention
from polyglotic_desktop.ports.history import SessionHeader, SessionLine

stamp = "2026-11-20T12:00:00+00:00"
archive = SqliteHistory(Path(sys.argv[1]), rules=Retention(KeepFor.FOREVER),
                        now=datetime.fromisoformat(stamp))
header = SessionHeader("older", stamp, stamp, "video", "practice-player",
                       "zh,en", "Older text lesson", "", True)
archive.add_lines(header, [SessionLine("older", 7, stamp, "旧课", "Older lesson")])
archive.close()
"""
    result = subprocess.run(
        [sys.executable, "-B", "-c", script, str(local_data)],
        cwd=tmp_path,
        env=dict(os.environ, PYTHONPATH=str(writer), PYTHONDONTWRITEBYTECODE="1"),
        capture_output=True,
        text=True,
        timeout=45,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    built, learning = request.getfixturevalue("app")
    archive = built.history_archive
    _keep_review_session(archive, "recorded", "Recorded lesson", "新课", (12,))
    save_from(learning, "新课", "recorded", 12)
    for number in range(35):
        _keep_review_session(
            archive, f"filler-{number}", f"Filler {number}", "练习", (1,)
        )

    store = ClipStore(tmp_path / "audio-clips.sqlite")
    cue = _put_review_audio(store, "source", ClipMode.SESSION, "recorded", 700)
    output = _AudioOutput()
    window = built.hub.window
    history = window.pages["history"]

    def playback(session_id):
        audio = store.session_audio(session_id)
        return SessionPlayback(audio, output, lambda *_: None) if audio else None

    history.playback_for = playback
    QTest.mouseClick(window.nav_buttons["history"], Qt.MouseButton.LeftButton)
    settle()
    # Finish on the real writer without pumping Qt. Show the committed state
    # first, then deliver the queued saves while scrolling to the older row.
    built.transcripts.apply(_finished(WHOLE_SYSTEM, "new", "otra", "es"))
    ended = built.history.finish_session()
    ended.complete.result(timeout=5)
    assert built.history.recorder.flush()
    (saved_id,) = ended.session_ids
    history.refresh()
    assert "Live now" not in _history_item(history.list, saved_id).text()

    for session_id, title, original, number in (
        ("older", "Older text lesson", "旧课", 7),
        ("recorded", "Recorded lesson", "新课", 12),
    ):
        session, item, scroll = _open_history_row(
            history, session_id, redundant_save=session_id == "older"
        )
        if session_id == "older":
            assert scroll > 0
        session.resize(1100, 720)
        settle()
        assert session.title.text() == title
        QTest.keyClick(session.transcript, Qt.Key.Key_End)
        if session_id == "recorded":
            # 2970: wide sessions (>= 1100 px) show the Review column beside the transcript.
            assert session._saved_rail.isVisible() and session.saved.isVisible()
        else:
            QTest.mouseClick(session.saved_tab, Qt.MouseButton.LeftButton)
        settle()
        _assert_visible_review_line(session, number, original)
        if session_id == "recorded":
            assert session.saved.count() == 1
            assert session.playback is not None
            QTest.mouseClick(session.playback.play, Qt.MouseButton.LeftButton)
            [(pcm, rate)] = output.blocks
            assert pcm and rate == cue[1]
            assert pcm == cue[0][: len(pcm)]
        else:
            assert session.playback is None
        QTest.mouseClick(session.back, Qt.MouseButton.LeftButton)
        settle()
        assert history.session is None
        current = _history_item(history.list, session_id)
        assert history.list.currentItem() is current is item
        assert (
            history.list.viewport()
            .rect()
            .contains(history.list.visualItemRect(current).center())
        )
        assert history.list.verticalScrollBar().value() == scroll
        assert window.focusWidget() is history.list


def test_saved_sentence_returns_to_the_exact_line_in_the_1017_review(app, tmp_path):
    built, learning = app
    archive = built.history_archive
    original = "同一句"
    _keep_review_session(archive, "duplicates", "Repeated line", original, (4, 19))
    save_from(learning, original, "duplicates", 4)
    later = save_from(learning, original, "duplicates", 19)

    store = ClipStore(tmp_path / "audio-clips.sqlite")
    _put_review_audio(store, "source", ClipMode.SESSION, "duplicates", 300)
    cue = _put_review_audio(store, later.id, ClipMode.SENTENCE, "duplicates", -900)
    output = _AudioOutput()
    speaker = LineSpeaker(output, lambda _: None)

    def play_saved(key, text, language, ended):
        output.play_clip(lambda: store.playback(key), lambda *_: None, ended)
        return True

    speaker.clip_first = play_saved
    window = built.hub.window
    words = built.hub.words
    words.use_clips(store.has, speaker)
    QTest.mouseClick(window.nav_buttons["words"], Qt.MouseButton.LeftButton)
    settle()
    row = next(row for row in rows(words) if row.sentence_id == later.id)
    words.ensureWidgetVisible(row)
    row.more.setFocus()
    QTest.mouseClick(row.more, Qt.MouseButton.LeftButton)
    assert row.menu.isVisible()
    QTest.mouseClick(
        row.menu,
        Qt.MouseButton.LeftButton,
        pos=row.menu.actionGeometry(row.show_in_transcript).center(),
    )
    settle()
    history = window.pages["history"]
    session = history.session
    assert session is not None
    assert session.transcript.currentItem().data(Qt.ItemDataRole.UserRole) == 19
    session.resize(1100, 720)
    settle()
    # 2970: wide sessions (>= 1100 px) show the Review column beside the transcript.
    assert session._saved_rail.isVisible() and session.saved.isVisible()
    for number in (4, 19):
        saved = next(
            session.saved.item(index)
            for index in range(session.saved.count())
            if session.saved.item(index).data(Qt.ItemDataRole.UserRole) == number
        )
        QTest.mouseClick(
            session.saved.viewport(),
            Qt.MouseButton.LeftButton,
            pos=session.saved.visualItemRect(saved).center(),
        )
        QTest.keyClick(session.saved, Qt.Key.Key_Return)
        settle()
        _assert_visible_review_line(session, number, original)

    QTest.mouseClick(session.back, Qt.MouseButton.LeftButton)
    settle()
    assert history.session is None and window.current == "words"
    assert window.focusWidget() is row.more
    store.discard_session("duplicates")
    assert store.session_audio("duplicates") is None
    QTest.mouseClick(row.play, Qt.MouseButton.LeftButton)
    assert output.blocks == [cue]

    QTest.mouseClick(window.nav_buttons["history"], Qt.MouseButton.LeftButton)
    history.refresh()
    session, _, _ = _open_history_row(history, "duplicates")
    assert original in session.transcript.item(0).text()
    QTest.mouseClick(session.back, Qt.MouseButton.LeftButton)


def _record_history_choices(built):
    from tests.ui_next.test_history_live_and_recovery import _finished

    from polyglotic_desktop.core.listening.sources import WHOLE_SYSTEM

    ids = {}
    for kind in ("ordinary", "protected", "neighbour"):
        update = _finished(WHOLE_SYSTEM, kind, f"Lesson {kind}", "en")
        built.transcripts.apply(update)
        ended = built.history.finish_session()
        ((session_id, count),) = ended.complete.result(timeout=5).values()
        assert count == 1
        ids[kind] = session_id
    assert built.history.recorder.pin(ids["protected"]).result(timeout=5)
    return ids


@pytest.mark.parametrize(
    "kind,gesture",
    [
        ("ordinary", "return"),
        ("protected", "return"),
        ("ordinary", "keypad-enter"),
        ("protected", "keypad-enter"),
        ("ordinary", "double-click"),
        ("protected", "double-click"),
        ("heading", "double-click"),
    ],
)
def test_history_keyboard_activation_opens_only_the_selected_session(
    app, qapp, kind, gesture
):
    built, _ = app
    ids = _record_history_choices(built)
    window = built.hub.window
    nav = window.nav_buttons["history"]
    assert window.isVisible() and nav.isVisible()
    left = Qt.MouseButton.LeftButton
    keypad = Qt.KeyboardModifier.KeypadModifier
    QTest.mouseClick(nav, left)
    settle()
    history = window.pages["history"]
    listing = history.list
    viewport = listing.viewport()
    assert window.current == "history" and nav.isChecked() and listing.isVisible()
    role = Qt.ItemDataRole.UserRole
    rows = [listing.item(i).data(role) for i in range(listing.count())]
    assert sorted(sid for sid in rows if sid) == sorted(ids.values())
    session_id = None if kind == "heading" else ids[kind]
    item = _history_item(listing, session_id)
    if session_id is None:
        assert item.flags() == Qt.ItemFlag.NoItemFlags
        neighbour = _history_item(listing, ids["neighbour"])
        centre = listing.visualItemRect(neighbour).center()
        assert viewport.rect().contains(centre)
        QTest.mouseClick(viewport, left, pos=centre)
        assert listing.currentItem() is neighbour

    def visible_sessions():
        windows = qapp.topLevelWidgets()
        return [w for w in windows if isinstance(w, SessionPage) and w.isVisible()]

    assert history.session is None and not visible_sessions()
    activated = QSignalSpy(listing.itemActivated)
    wanted = QSignalSpy(history.session_wanted)
    focus = {}
    delivered, selected, shown, prior = [], [], [], []

    class Observe(QObject):
        def eventFilter(self, watched, event):
            event_type = event.type()
            if event_type == QEvent.Type.Show and isinstance(watched, SessionPage):
                shown.append((watched.header.id, history.session is watched))
            if watched is viewport and event_type == QEvent.Type.MouseButtonRelease:
                focus.setdefault("click", (window.isActiveWindow(), listing.hasFocus()))
            if watched is listing and event_type == QEvent.Type.KeyPress:
                delivered.append((event.key(), event.modifiers()))
            elif watched is viewport and event_type == QEvent.Type.MouseButtonDblClick:
                delivered.append(event.button())
            else:
                return False
            focus["gesture"] = (window.isActiveWindow(), listing.hasFocus())
            if listing.currentItem() is item and item.isSelected():
                selected.append(item.data(role))
            prior.append((activated.count(), wanted.count(), bool(history.session)))
            return False

    observer = Observe()
    qapp.installEventFilter(observer)
    try:
        if gesture == "return":
            # Preserve the failing click-to-Return journey, including natural focus.
            _, clicked, scroll = _open_history_row(history, session_id)
            assert clicked is item
        else:
            listing.scrollToItem(item)
            centre = listing.visualItemRect(item).center()
            assert viewport.rect().contains(centre) and listing.itemAt(centre) is item
            QTest.mouseClick(viewport, left, pos=centre)
            assert history.session is None
            scroll = listing.verticalScrollBar().value()
            if gesture == "keypad-enter":
                QTest.keyClick(listing, Qt.Key.Key_Enter, keypad)
            else:
                QTest.mouseDClick(viewport, left, pos=centre)
            settle()
    finally:
        qapp.removeEventFilter(observer)
        session = history.session
        visible = visible_sessions()
        requests = [wanted.at(i)[0] for i in range(wanted.count())]
        # Keep diagnostics even when the original Return assertion stops the journey.
        print(
            f"{kind=} {gesture=} {session_id=} {selected=} active_and_focused={focus} "
            f"{delivered=} {prior=} activated={activated.count()} {requests=} "
            f"{shown=} visible={len(visible)} "
            f"published={session.header.id if session else None} "
            f"player={session.playback is not None if session else None}"
        )

    expected = {
        "return": (Qt.Key.Key_Return, Qt.KeyboardModifier.NoModifier),
        "keypad-enter": (Qt.Key.Key_Enter, keypad),
        "double-click": left,
    }
    assert delivered == [expected[gesture]]
    assert prior == [(0, 0, False)]
    assert window.current == "history" and nav.isChecked()
    if session_id is None:
        assert not selected and not item.isSelected()
        assert activated.count() == wanted.count() == 0
        assert not shown and not visible and session is None
        return

    assert selected == [session_id]
    assert activated.count() == 1
    assert requests == [session_id]
    assert shown == [(session_id, True)]
    assert (
        session is not None
        and not session.isWindow()
        and session.window() is window
        and session.isVisible()
        and not visible
    )
    assert session.header.id == session_id
    assert session.header.keep is (kind == "protected")
    assert session.playback is None
    transcript = session.transcript
    assert transcript.isVisible() and transcript.count() == 1
    line = transcript.item(0)
    assert line.data(role) == 1
    assert line.text().strip().endswith(f"Lesson {kind}")
    assert transcript.viewport().rect().intersects(transcript.visualItemRect(line))

    assert session.back.isVisible()
    QTest.mouseClick(session.back, left)
    settle()
    assert history.session is None and not visible_sessions() and listing.isVisible()
    assert window.current == "history" and nav.isChecked()
    assert listing.currentItem() is item is _history_item(listing, session_id)
    assert item.isSelected()
    assert viewport.rect().contains(listing.visualItemRect(item).center())
    assert listing.verticalScrollBar().value() == scroll
    assert window.focusWidget() is listing
