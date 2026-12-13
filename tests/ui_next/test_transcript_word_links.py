"""Word-links toggle across every transcript surface and saved sentences (2942)."""

from __future__ import annotations

import json
from concurrent.futures import Future
from contextlib import closing
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from functools import partial
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
from PySide6.QtCore import Qt, QTimeZone
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication
from tests.budget_judge import sampled, within
from tests.ui.fakes import MemorySettingsStore, chinese_tools

from polyglotic_desktop.adapters.sqlite_history import SqliteHistory
from polyglotic_desktop.app.listening.caption_feed import CaptionSessionRecord
from polyglotic_desktop.app.sessions import FinishedHistorySession
from polyglotic_desktop.app.transcript_player import RecordedSession, Stretch
from polyglotic_desktop.core.history import KeepFor, Retention
from polyglotic_desktop.core.learning.lookups import LookupContext
from polyglotic_desktop.core.learning.sentences import SentenceLink, SentencePart
from polyglotic_desktop.core.listening.caption_model import Words
from polyglotic_desktop.core.listening.captions import (
    CaptionKind,
    CaptionUpdate,
    Clause,
    Language,
    WordLink,
)
from polyglotic_desktop.core.listening.display import (
    LinkDetail,
    RowKind,
    WordLinks,
)
from polyglotic_desktop.core.listening.history import CaptionHistory
from polyglotic_desktop.core.listening.sources import MIC, SourceId, SourceLabel
from polyglotic_desktop.core.listening.timing import CaptionId
from polyglotic_desktop.main import Panels
from polyglotic_desktop.perf import budgets
from polyglotic_desktop.ports.history import SessionHeader, SessionLine
from polyglotic_desktop.ui.settings import Settings
from polyglotic_desktop.ui_next import style
from polyglotic_desktop.ui_next.archive_presentation import PLAYING_WORD_ROLE
from polyglotic_desktop.ui_next.caption_layout import LINK_MARK
from polyglotic_desktop.ui_next.caption_windows import CaptionWindows
from polyglotic_desktop.ui_next.history_page import HistoryPage
from polyglotic_desktop.ui_next.saved_sentence_readings import ReadingSentenceLabel
from polyglotic_desktop.ui_next.session_page import SessionPage
from polyglotic_desktop.ui_next.session_playback import SessionPlayback
from polyglotic_desktop.ui_next.session_review import SessionReview
from polyglotic_desktop.ui_next.transcript_window import TranscriptWindow
from polyglotic_desktop.ui_next.transcripts import Transcripts
from polyglotic_desktop.ui_next.views.caption_window import CaptionLook
from polyglotic_desktop.ui_next.views.placement import Rect
from polyglotic_desktop.ui_next.views.sentence_links import (
    json_link_spans,
    linked_translation_spans,
    sentence_link_spans,
    toggled_links_look,
)
from polyglotic_desktop.ui_next.views.transcript import Transcript, TranscriptChoices
from polyglotic_desktop.ui_next.word_links_control import PairedLinkOverlay
from polyglotic_desktop.ui_next.words_page import WordsPage

APP = SourceId("video")
ZH, EN = Language("zh"), Language("en")
NOW = datetime(2026, 12, 11, 9, 30, tzinfo=UTC)
UTC_ZONE = QTimeZone(b"UTC")

ARROWS_LOOK = CaptionLook(
    word_links=WordLinks.ARROWS,
    said_in_link_colours=True,
    translation_in_link_colours=True,
)
COLOURS_LOOK = CaptionLook(
    word_links=WordLinks.COLOURS,
    said_in_link_colours=True,
    translation_in_link_colours=True,
)
OFF_LOOK = CaptionLook(word_links=WordLinks.OFF)

SAMPLE_ORIG = "我们明天去图书馆看书。"
SAMPLE_TRANS = "We are going to the library tomorrow to read."
SAMPLE_LINKS = (
    ((0, 2), (0, 2), True),
    ((2, 4), (28, 36), True),
    ((5, 8), (20, 27), True),
    ((8, 10), (40, 44), True),
)


def _update(
    cid: str,
    original: str = SAMPLE_ORIG,
    translation: str = SAMPLE_TRANS,
    links: tuple[tuple[tuple[int, int], tuple[int, int], bool], ...] = SAMPLE_LINKS,
) -> CaptionUpdate:
    clause_links = tuple(WordLink(a, b, key, 0.95) for a, b, key in links)
    return CaptionUpdate(
        CaptionId(cid),
        APP,
        CaptionKind.FINISHED,
        (Clause(original, {EN: translation}, links={EN: clause_links}),),
        ZH,
        (ZH,),
    )


def _links_json(
    links: tuple[tuple[tuple[int, int], tuple[int, int], bool], ...] = SAMPLE_LINKS,
) -> str:
    return json.dumps(
        [{"original": list(a), "translation": list(b), "key": k} for a, b, k in links]
    )


def _has_link_marks(canvas, line) -> bool:
    return any(
        mark[2].hasProperty(LINK_MARK)
        for row_idx in range(len(line.rows))
        for mark in canvas.marks(line, row_idx)
    )


# -- Pure-Python link projection and toggle helpers ------------------------------


def test_sentence_link_spans_projects_multi_part_and_skips_edited() -> None:
    from polyglotic_desktop.core.learning.sentences import SavedSentence

    part1 = SentencePart(
        "  Hola mundo",
        "Hello world",
        (SentenceLink((2, 6), (0, 5), key=True),),
        "Video",
    )
    part2 = SentencePart(
        "adiós",
        "goodbye",
        (SentenceLink((0, 5), (0, 7), key=False),),
        "Video",
    )
    sentence = SavedSentence(
        "s1",
        "Hola mundo adiós",
        "Hello world goodbye",
        (part1, part2),
        NOW,
    )
    orig, trans = sentence_link_spans(sentence, LinkDetail.MOST)
    assert [(x.start, x.end) for x in orig] == [(0, 4), (11, 16)]
    assert [(x.start, x.end) for x in trans] == [(0, 5), (12, 19)]

    key_orig, _ = sentence_link_spans(sentence, LinkDetail.KEY)
    assert [(x.start, x.end) for x in key_orig] == [(0, 4)]

    edited = replace(sentence, original="Edited text")
    assert sentence_link_spans(edited, LinkDetail.MOST) == ((), ())

    assert linked_translation_spans(orig, trans, (0, 4)) == ((0, 5),)
    assert linked_translation_spans(orig, trans, (5, 10)) == ()


def test_toggled_links_look_preserves_chosen_style() -> None:
    off, pref, before = toggled_links_look(COLOURS_LOOK, False, WordLinks.COLOURS, None)
    assert off.word_links is WordLinks.OFF
    assert pref is WordLinks.COLOURS
    assert before is None

    on, pref2, _ = toggled_links_look(off, True, pref, before)
    assert on.word_links is WordLinks.COLOURS
    assert pref2 is WordLinks.COLOURS

    j_orig, j_trans = json_link_spans(
        "Hola", "Hello", _links_json((((0, 4), (0, 5), True),))
    )
    assert len(j_orig) == 1 and len(j_trans) == 1


# -- 1. Live Transcript window ---------------------------------------------------


def test_live_transcript_word_links_toggle_and_karaoke(qapp: QApplication) -> None:
    transcript = Transcript(APP, EN, mic=MIC)
    transcript.apply(_update("live-1"))
    window = TranscriptWindow(
        "video",
        transcript,
        SourceLabel("Video", "#4dd0e1"),
        TranscriptChoices(),
        look=ARROWS_LOOK,
    )
    wanted: list[bool] = []
    window.links_wanted.connect(wanted.append)
    try:
        window.resize(900, 420)
        window.show()
        qapp.processEvents()

        # Starts from caption setting (ON) with plain Word links button
        assert window.links_button.isVisible()
        assert window.links_button.isChecked()
        assert window.links_button.accessibleName() == "Word links"
        assert window.links_button.toolTip() == "Word links"
        assert window.list.engine.style.arrows is True
        line_on = window.list.lines[0]
        assert line_on.rows[0].links and line_on.rows[1].links
        assert _has_link_marks(window.list, line_on)

        # Karaoke highlight with links ON keeps link marks intact
        window.list.said_now = {
            line_on.key: [
                Words(RowKind.ORIGINAL, 0, 0, 2),
                Words(RowKind.TRANSLATION, 0, 0, 2),
            ]
        }
        img_on = window.list.grab().toImage()
        assert _has_link_marks(window.list, line_on)

        # Toggle OFF -> links disappear and pixels change
        QTest.mouseClick(window.links_button, Qt.MouseButton.LeftButton)
        qapp.processEvents()
        assert wanted == [False]
        assert not window.links_button.isChecked()
        assert window.list.engine.style.arrows is False
        line_off = window.list.lines[0]
        assert not _has_link_marks(window.list, line_off)
        img_off = window.list.grab().toImage()
        assert img_on != img_off

        # Toggle back ON -> links return
        QTest.mouseClick(window.links_button, Qt.MouseButton.LeftButton)
        qapp.processEvents()
        assert wanted == [False, True]
        assert window.links_button.isChecked()
        assert window.list.engine.style.arrows is True
        assert _has_link_marks(window.list, window.list.lines[0])
    finally:
        window.close()


# -- 2. History's session page ---------------------------------------------------


def test_history_session_page_word_links_toggle_and_karaoke(
    qapp: QApplication, tmp_path: Path
) -> None:
    archive = SqliteHistory(
        tmp_path / "history.db", rules=Retention(KeepFor.FOREVER), now=NOW
    )
    header = SessionHeader(
        "sess-1",
        NOW.isoformat(),
        (NOW + timedelta(minutes=5)).isoformat(),
        "video",
        "Video",
        "zh,en",
        "Lesson",
        "",
        True,
    )
    words_json = json.dumps(
        [
            {"original": [0, 2], "start_ms": 0, "end_ms": 100},
            {"original": [2, 4], "start_ms": 100, "end_ms": 200},
        ]
    )
    archive.add_session(header)
    archive.add_lines(
        header,
        [
            SessionLine(
                header.id,
                1,
                NOW.isoformat(),
                SAMPLE_ORIG,
                SAMPLE_TRANS,
                spoken_language="zh",
                start_ms=0,
                end_ms=250,
                words_json=words_json,
                links_json=_links_json(),
            )
        ],
    )
    rate = 8_000
    audio = RecordedSession(
        (
            Stretch(
                "system",
                0,
                rate,
                2000,
                lambda _offset, n: np.zeros(n, np.float32),
            ),
        ),
        rate,
        has_history_timing=True,
        encoded_bytes=4096,
    )

    class _Speaker:
        def play_clip(self, load, sounding, ended, fallback=None):
            self.load, self.sounding = load, sounding

        def stop(self):
            pass

    speaker = _Speaker()
    clock = SimpleNamespace(now=0.0)
    footer = SessionPlayback(audio, speaker, lambda *_: None, clock=lambda: clock.now)

    page = SessionPage(
        archive, header, now=NOW, zone=UTC_ZONE, look=ARROWS_LOOK, playback=footer
    )
    wanted: list[bool] = []
    page.links_wanted.connect(wanted.append)
    try:
        page.resize(920, 480)
        page.show()
        qapp.processEvents()

        # Starts ON from caption look and ACTUALLY paints word-link marks on ArchiveList
        assert page.links_button.isVisible()
        assert page.links_button.isChecked()
        assert page.links_button.accessibleName() == "Word links"
        line_on = page.transcript.lines[0]
        assert _has_link_marks(page.transcript, line_on)

        # Start karaoke playback: original + linked translation both highlight while links paint
        footer.play.click()
        with closing(speaker.load()) as blocks:
            pcm, heard_rate = next(blocks)
            speaker.sounding(clock.now, len(pcm) / (2 * heard_rate))
            clock.now = 0.05
            footer._advance_playhead()
            assert page.transcript.item(0).data(PLAYING_WORD_ROLE) == (0, 2)
            assert page._presentation is not None
            assert page._presentation.playing_words(
                page.transcript.lines[0], (0, 2)
            ) == [
                Words(RowKind.ORIGINAL, 0, 0, 2),
                Words(RowKind.TRANSLATION, 0, 0, 2),
            ]
            img_on = page.transcript.grab().toImage()
            assert _has_link_marks(page.transcript, page.transcript.lines[0])

            # Toggle OFF mid-karaoke: link marks disappear, karaoke still highlights original only
            QTest.mouseClick(page.links_button, Qt.MouseButton.LeftButton)
            qapp.processEvents()
            assert wanted == [False]
            assert not page.links_button.isChecked()
            assert not _has_link_marks(page.transcript, page.transcript.lines[0])
            assert page._presentation is not None
            assert page._presentation.playing_words(
                page.transcript.lines[0], (0, 2)
            ) == [
                Words(RowKind.ORIGINAL, 0, 0, 2),
            ]
            img_off = page.transcript.grab().toImage()
            assert img_on != img_off

            # Toggle back ON mid-karaoke: links & translation highlight return
            QTest.mouseClick(page.links_button, Qt.MouseButton.LeftButton)
            qapp.processEvents()
            assert wanted == [False, True]
            assert page.links_button.isChecked()
            assert _has_link_marks(page.transcript, page.transcript.lines[0])
            assert page._presentation is not None
            assert page._presentation.playing_words(
                page.transcript.lines[0], (0, 2)
            ) == [
                Words(RowKind.ORIGINAL, 0, 0, 2),
                Words(RowKind.TRANSLATION, 0, 0, 2),
            ]
            page.transcript.repaint()
            footer.stop()
    finally:
        page.close()
        archive.close()


# -- 3 & 4. Side panel's transcript AND End-of-session review --------------------


def test_side_panel_and_end_of_session_review_word_links_toggle(
    qapp: QApplication,
) -> None:
    tools = chinese_tools()
    store = MemorySettingsStore()
    windows = CaptionWindows(
        store, MIC, lambda: [Rect(0, 0, 1920, 1040)], learner=tools
    )
    windows.set_look(ARROWS_LOOK)
    windows.set_labels({APP: SourceLabel("Video", "#4dd0e1")}, "You")
    windows.set_captioned([("Video", APP)])
    transcripts = Transcripts(
        windows, store, learner=tools, areas=lambda: [Rect(0, 0, 1920, 1040)]
    )
    wanted: list[bool] = []
    transcripts.links_wanted.connect(wanted.append)
    try:
        upd = _update("sp-1")
        windows.apply(upd)
        transcripts.apply(upd)
        cap_win = windows.windows["Video"]
        cap_win.resize(520, 380)
        cap_win.show()
        qapp.processEvents()
        cap_win.save_line(cap_win.view.lines[0].key)
        qapp.processEvents()

        # Open Side panel -> Transcript tab
        transcripts.side_panels.toggle("Video")
        qapp.processEvents()
        panel = transcripts.side_panels.shown[cap_win]
        panel.select_tab("transcript")
        panel.resize(420, 440)
        qapp.processEvents()

        assert panel.links_button.isVisible()
        assert panel.links_button.isChecked()
        assert panel.links_button.accessibleName() == "Word links"
        assert _has_link_marks(panel.canvas, panel.canvas.lines[0])
        img_on = panel.canvas.grab().toImage()

        # Hidden on Words tab (no transcript lines there)
        panel.select_tab("words")
        qapp.processEvents()
        assert not panel.links_button.isVisible()

        # Back to Transcript tab and toggle OFF
        panel.select_tab("transcript")
        qapp.processEvents()
        assert panel.links_button.isVisible()
        QTest.mouseClick(panel.links_button, Qt.MouseButton.LeftButton)
        qapp.processEvents()
        assert wanted == [False]
        assert not panel.links_button.isChecked()
        assert not _has_link_marks(panel.canvas, panel.canvas.lines[0])
        img_off = panel.canvas.grab().toImage()
        assert img_on != img_off

        # Open End-of-session review (Saved tab + review mode) and toggle back ON
        review = SessionReview(
            CaptionSessionRecord(CaptionHistory(), tools), transcripts, tools
        )
        done_future: Future[dict[str, tuple[str, int]]] = Future()
        done_future.set_result({})
        finished = FinishedHistorySession(
            excluded_sources=frozenset(),
            complete=done_future,
            session_ids=("sess-end",),
            source_sessions={str(APP): "sess-end"},
            started_at=NOW - timedelta(minutes=5),
            ended_at=datetime.now(UTC) + timedelta(minutes=1),
        )
        _, open_review = review.prepare(finished)
        open_review("Video", APP)
        qapp.processEvents()
        assert panel.tabs["saved"].isChecked()
        assert panel.links_button.isVisible()
        assert not panel.links_button.isChecked()
        img_review_off = panel.canvas.grab().toImage()

        QTest.mouseClick(panel.links_button, Qt.MouseButton.LeftButton)
        qapp.processEvents()
        assert wanted == [False, True]
        assert panel.links_button.isChecked()
        assert _has_link_marks(panel.canvas, panel.canvas.lines[0])
        img_review_on = panel.canvas.grab().toImage()
        assert img_review_on != img_review_off
    finally:
        transcripts.side_panels.close()
        windows.close()


# -- 5. Saved sentences in Words & Word detail (Heard in) ------------------------


def test_words_saved_sentences_and_word_detail_word_links_toggle_and_karaoke(
    qapp: QApplication,
) -> None:
    tools = chinese_tools()
    vocab = tools.vocabulary
    part = SentencePart(
        SAMPLE_ORIG,
        SAMPLE_TRANS,
        tuple(SentenceLink(a, b, key=k) for a, b, k in SAMPLE_LINKS),
        "Video",
    )
    vocab.save_sentence((part,), SAMPLE_ORIG, SAMPLE_TRANS, "en", spoken_language="zh")
    found_words = tools.words_in("电脑", "zh")
    saved_entry_id = None
    saved_headword = ""
    if found_words:
        entry = found_words[0].entry
        desc = tools.describe(entry.entry_id)
        if desc is not None:
            saved_entry_id = entry.entry_id
            saved_headword = desc.headword
            vocab.save(
                entry.entry_id,
                desc.headword,
                desc.traditional,
                desc.reading,
                desc.meaning,
                LookupContext(SAMPLE_ORIG, SAMPLE_TRANS),
            )
    page = WordsPage(tools, None)
    page.setStyleSheet(style.stylesheet(style.current()))
    page.follow_look(ARROWS_LOOK)
    wanted: list[bool] = []
    page.links_wanted.connect(wanted.append)
    try:
        page.resize(860, 560)
        page.show()
        qapp.processEvents()

        # Saved sentences card starts ON from caption look
        card = page.sentences
        assert card.links_button.isVisible()
        assert card.links_button.isChecked()
        assert card.links_button.accessibleName() == "Word links"
        row = card._row_list[0]
        assert row.original.links
        assert isinstance(row.translation, ReadingSentenceLabel)
        assert row.translation.links
        assert row.findChild(PairedLinkOverlay) is not None

        # Karaoke highlights both original and linked translation while links are ON
        row.set_karaoke_span((0, 2))
        assert row.original.spoken_span == (0, 2)
        assert row.translation.spoken_spans == ((0, 2),)
        img_on = row.grab().toImage()

        # Toggle OFF -> links & arrow overlay removed, pixels change
        QTest.mouseClick(card.links_button, Qt.MouseButton.LeftButton)
        qapp.processEvents()
        assert wanted == [False]
        assert not card.links_button.isChecked()
        row_off = card._row_list[0]
        assert not row_off.original.links
        assert row_off.findChild(PairedLinkOverlay) is None
        row_off.set_karaoke_span((0, 2))
        assert row_off.original.spoken_span == (0, 2)
        img_off = row_off.grab().toImage()
        assert img_on != img_off

        # Toggle back ON -> links return
        QTest.mouseClick(card.links_button, Qt.MouseButton.LeftButton)
        qapp.processEvents()
        assert wanted == [False, True]
        assert card.links_button.isChecked()
        assert card._row_list[0].original.links
        assert card._row_list[0].findChild(PairedLinkOverlay) is not None

        # Word detail's Heard in also shows its toggle and paired word links
        if saved_entry_id is not None and saved_headword:
            # Save a sentence containing the looked-up headword with links
            hw = saved_headword
            h_orig = f"{hw}很快。"
            h_trans = "The computer is fast."
            h_part = SentencePart(
                h_orig,
                h_trans,
                (SentenceLink((0, len(hw)), (4, 12), key=True),),
                "Video",
            )
            vocab.save_sentence((h_part,), h_orig, h_trans, "en", spoken_language="zh")
            page.open_word(saved_entry_id)
            qapp.processEvents()
            heard = page.word_detail.heard
            assert heard.links_button is not None
            assert heard.links_button.isVisible()
            assert heard.links_button.isChecked()
            assert heard.findChild(PairedLinkOverlay) is not None

            QTest.mouseClick(heard.links_button, Qt.MouseButton.LeftButton)
            qapp.processEvents()
            assert wanted[-1] is False
            assert not heard.links_button.isChecked()
            assert heard.findChild(PairedLinkOverlay) is None
            assert not card.links_button.isChecked()
    finally:
        page.close()


# -- 6. Global caption-setting sync across all surfaces --------------------------


def test_global_caption_setting_syncs_caption_window_and_all_transcripts(
    qapp: QApplication, tmp_path: Path
) -> None:
    store = MemorySettingsStore({"word_links": WordLinks.ARROWS.value})
    settings = Settings(store)
    tools = chinese_tools()
    windows = CaptionWindows(
        store, MIC, lambda: [Rect(0, 0, 1920, 1040)], learner=tools
    )
    windows.set_labels({APP: SourceLabel("Video", "#4dd0e1")}, "You")
    windows.set_captioned([("Video", APP)])
    transcripts = Transcripts(
        windows, store, learner=tools, areas=lambda: [Rect(0, 0, 1920, 1040)]
    )
    panels = Panels(settings, windows)
    windows.set_look(panels.look.value)
    windows.links_wanted.connect(panels.change_bar_look)
    transcripts.links_wanted.connect(lambda on: panels.change_bar_look(on, ()))

    archive = SqliteHistory(
        tmp_path / "sync.db", rules=Retention(KeepFor.FOREVER), now=NOW
    )
    header = SessionHeader(
        "sess-sync",
        NOW.isoformat(),
        NOW.isoformat(),
        "video",
        "Video",
        "zh,en",
        "Sync",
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
                SAMPLE_ORIG,
                SAMPLE_TRANS,
                spoken_language="zh",
                links_json=_links_json(),
            )
        ],
    )
    history = HistoryPage(
        archive, now=NOW, zone=UTC_ZONE, caption_look=lambda: panels.look.value
    )
    history.links_wanted.connect(lambda on: panels.change_bar_look(on, ()))
    windows.look_changed.connect(lambda: history.follow_look(panels.look.value))

    part = SentencePart(
        SAMPLE_ORIG,
        SAMPLE_TRANS,
        tuple(SentenceLink(a, b, key=k) for a, b, k in SAMPLE_LINKS),
        "Video",
    )
    tools.vocabulary.save_sentence(
        (part,), SAMPLE_ORIG, SAMPLE_TRANS, "en", spoken_language="zh"
    )
    words = WordsPage(tools, None)
    words.follow_look(panels.look.value)
    words.links_wanted.connect(lambda on: panels.change_bar_look(on, ()))
    windows.look_changed.connect(lambda: words.follow_look(panels.look.value))

    try:
        upd = _update("sync-1")
        windows.apply(upd)
        transcripts.apply(upd)
        transcripts.show("Video")
        transcripts.side_panels.toggle("Video")
        assert history.open_session(header.id)
        qapp.processEvents()

        cap_win = windows.windows["Video"]
        live_win = transcripts.shown["Video"]
        side_panel = transcripts.side_panels.shown[cap_win]
        session = history.session
        assert session is not None

        # All five start ON matching the global setting
        assert cap_win.controls["links"].isChecked()
        assert live_win.links_button.isChecked()
        assert side_panel.links_button.isChecked()
        assert session.links_button.isChecked()
        assert words.sentences.links_button.isChecked()

        # Toggling OFF from History's SessionPage writes the global setting & syncs all
        QTest.mouseClick(session.links_button, Qt.MouseButton.LeftButton)
        qapp.processEvents()
        assert settings.value.word_links == WordLinks.OFF.value
        assert not cap_win.controls["links"].isChecked()
        assert not live_win.links_button.isChecked()
        assert not side_panel.links_button.isChecked()
        assert not session.links_button.isChecked()
        assert not words.sentences.links_button.isChecked()

        # Toggling ON from Words' SavedSentences writes the global setting & syncs all
        QTest.mouseClick(words.sentences.links_button, Qt.MouseButton.LeftButton)
        qapp.processEvents()
        assert settings.value.word_links == WordLinks.ARROWS.value
        assert cap_win.controls["links"].isChecked()
        assert live_win.links_button.isChecked()
        assert side_panel.links_button.isChecked()
        assert session.links_button.isChecked()
        assert words.sentences.links_button.isChecked()
    finally:
        if history.session is not None:
            history.session.close()
        history.close()
        words.close()
        transcripts.side_panels.close()
        for shown in list(transcripts.shown.values()):
            shown.close()
        windows.close()
        archive.close()


# -- 7. Paint budget with word links ON ------------------------------------------


@pytest.mark.timing
def test_transcript_word_links_paint_and_toggle_within_budgets(
    qapp: QApplication,
) -> None:
    transcript = Transcript(APP, EN, mic=MIC)
    for n in range(1_000):
        transcript.apply(_update(f"b-{n}"))
    window = TranscriptWindow(
        "video",
        transcript,
        SourceLabel("Video", "#4dd0e1"),
        TranscriptChoices(),
        look=ARROWS_LOOK,
    )
    try:
        window.resize(900, 600)
        window.show()
        qapp.processEvents()
        window.list.repaint()

        width, height = window.list.width(), window.list.height()

        def resize_step(n: int) -> None:
            window.list.resize(width - 120 + n * 8, height + n)
            window.list.repaint()

        within(
            budgets.FRAME,
            lambda: sampled(qapp, [partial(resize_step, n) for n in range(20)]),
        )

        def toggle_step() -> None:
            window.links_button.click()
            window.list.repaint()

        within(
            budgets.DISPLAY_CHANGE,
            lambda: sampled(qapp, [toggle_step] * 6),
        )
    finally:
        window.close()
