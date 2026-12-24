"""Transcript window controls and per-app transcripts."""

import csv
import io
import sys
from collections.abc import Iterator
from dataclasses import replace
from functools import partial
from pathlib import Path

import pytest
from PySide6.QtCore import QEvent, QPoint, QPointF, QRect, Qt
from PySide6.QtGui import QColor, QGuiApplication, QKeyEvent, QMouseEvent, QPalette
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLabel, QToolButton, QWidget
from tests.lexicon.sample import chinese_sample
from tests.ui.fakes import WindowStore, tools_for
from tests.ui_next.made_up import EN, OTHER_APP, ZH, FakeSpeaker, finished_updates
from tools.recorded_captions import APP, MIC

from polyglotic_desktop.core.learning.sentences import SentencePart
from polyglotic_desktop.core.lexicon.chinese import ChineseDictionary
from polyglotic_desktop.core.listening.captions import (
    CaptionKind,
    CaptionUpdate,
    Clause,
)
from polyglotic_desktop.core.listening.sources import SourceLabel
from polyglotic_desktop.core.listening.timing import CaptionId
from polyglotic_desktop.core.shared import Level
from polyglotic_desktop.ui.learning import LearningTools
from polyglotic_desktop.ui_next.caption_windows import CaptionWindows
from polyglotic_desktop.ui_next.kit import style
from polyglotic_desktop.ui_next.kit.languages import show_mandarin_in_traditional
from polyglotic_desktop.ui_next.kit.line_actions import LocalKeys
from polyglotic_desktop.ui_next.line_karaoke import LineSpeaker
from polyglotic_desktop.ui_next.panels import LanguagesPanel
from polyglotic_desktop.ui_next.render.caption_layout import cursor_x
from polyglotic_desktop.ui_next.saved_sentences import SavedSentences
from polyglotic_desktop.ui_next.side_panel import SidePanel
from polyglotic_desktop.ui_next.transcript_window import (
    FOLD_BELOW,
    LINES_LAID_OUT,
    TranscriptWindow,
)
from polyglotic_desktop.ui_next.transcripts import (
    Transcripts,
)
from polyglotic_desktop.ui_next.views.caption_window import CaptionLook, Notice
from polyglotic_desktop.ui_next.views.captions import TRANSCRIPT_LINES
from polyglotic_desktop.ui_next.views.panels import (
    LanguagesView,
    LookView,
    SessionLanguages,
)
from polyglotic_desktop.ui_next.views.placement import Rect
from polyglotic_desktop.ui_next.views.scroll import Anchor
from polyglotic_desktop.ui_next.views.sentences import saved_key
from polyglotic_desktop.ui_next.views.transcript import (
    RAIL_WIDTH,
    STORED_KEY,
    Transcript,
    TranscriptChoices,
)

DISCORD = SourceLabel("Discord", "#4dd0e1")
YOU = SourceLabel("You", "#7c9cff")


def made_up(count: int = 10, **options: object) -> Transcript:
    found = Transcript(APP, EN, mic=MIC, **options)  # type: ignore[arg-type]
    for update in finished_updates(count):
        found.apply(update)
    return found


def test_drag_copies_the_word_after_an_emoji_on_a_wrapped_row(
    qapp: QApplication,
) -> None:
    transcript = made_up(0)
    update = next(iter(finished_updates(1)))
    transcript.apply(
        replace(update, clauses=(Clause("Word " * 30 + "🔭 telescope ahead."),))
    )
    shown = TranscriptWindow("Discord.exe", transcript, DISCORD, TranscriptChoices())
    shown.resize(720, 500)
    shown.show()
    qapp.processEvents()
    try:
        ((_, laid, at),) = shown.list.drawn
        row = next(row for row in laid.rows if "telescope" in row.row.text)
        assert row.visual_line > 0
        text = row.row.text
        start = text.index("telescope")
        visual = row.layout.lineAt(0)

        def point(offset: int) -> QPoint:
            units = len(text[:offset].encode("utf-16-le")) // 2
            return QPoint(
                round(at.x() + cursor_x(visual, units)),
                round(at.y() + row.top + visual.height() / 2),
            )

        begin, end = point(start), point(start + len("telescope"))
        QTest.mousePress(shown.list, Qt.MouseButton.LeftButton, pos=begin)
        QTest.mouseMove(shown.list, end)
        QTest.mouseRelease(shown.list, Qt.MouseButton.LeftButton, pos=end)
        QTest.keyClick(shown, Qt.Key.Key_C, Qt.KeyboardModifier.ControlModifier)
        assert QGuiApplication.clipboard().text() == "telescope"
    finally:
        shown.close()


@pytest.fixture
def window(qapp: QApplication) -> Iterator[TranscriptWindow]:
    shown = TranscriptWindow("Discord.exe", made_up(), DISCORD, TranscriptChoices())
    shown.animate = False
    shown.resize(900, 600)
    shown.show()
    qapp.processEvents()
    yield shown
    shown.close()


def click(widget: object, at: QPointF) -> None:
    for kind in (
        QMouseEvent.Type.MouseButtonPress,
        QMouseEvent.Type.MouseButtonRelease,
    ):
        event = QMouseEvent(
            kind,
            at,
            at,
            Qt.MouseButton.LeftButton,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
        )
        QApplication.sendEvent(widget, event)  # type: ignore[arg-type]


# -- the window --------------------------------------------------------------------------


def test_its_title_and_foot(window: TranscriptWindow) -> None:
    assert window.windowTitle() == "Discord - Transcript"
    assert window.foot.text() == "10 lines · following"
    assert window.list.shown > 0


def test_transcript_lines_are_drawn_by_the_caption_canvas(
    window: TranscriptWindow,
) -> None:
    """Both transcript tabs retain the shared caption-layout runs."""
    assert type(window.list).__name__ == "CaptionLineCanvas"
    line = window.transcript.lines[2]
    laid = window.list._laid(line)
    assert [row.row for row in laid.rows] == list(line.rows)


def test_clicking_a_saved_line_jumps_to_it_in_the_transcript(
    window: TranscriptWindow,
) -> None:
    first, saved = window.transcript.lines[:2]
    window.list._saved_occurrences = {saved_key(saved): (object(), object())}  # type: ignore[dict-item]
    window._navigation.sync_tabs()

    window.saved_tab.click()
    assert window.list.lines == (saved,)
    window.list.line_clicked.emit(saved.key)

    assert window.transcript_tab.isChecked()
    assert window.list.lines[0] == first
    assert window.list.focused_line == saved.key


def test_foot_says_when_session_is_not_kept(qapp: QApplication) -> None:
    shown = TranscriptWindow(
        "Discord.exe", made_up(), DISCORD, TranscriptChoices(), kept=False
    )
    try:
        assert shown.foot.text() == "10 lines · following · not kept after you quit"
    finally:
        shown.close()


def test_listen_menu_uses_the_main_wired_speaker_port(
    both: tuple[CaptionWindows, Transcripts, object],
    qapp: QApplication,
) -> None:
    speaker = FakeSpeaker()
    _, transcripts, _ = both
    transcripts.line_speaker = LineSpeaker(
        speaker, lambda _language: speaker.voices()[0]
    )
    transcripts.apply(finished_updates(1)[0])
    transcripts.show("Discord.exe")
    window = transcripts.shown["Discord.exe"]
    line = window.transcript.lines[-1]
    originals = [row for row in line.rows if row.kind.value == "original"]
    assert [row.text for row in originals] == ["我们周末一起去打游戏吧，", "好不好？"]
    menu = window.list.line_menu(line)
    next(action for action in menu.actions() if action.text() == "Read aloud").trigger()
    # The narrow transcript wraps this one source caption for display. Listen
    # must send the unwrapped spoken utterance to the speaker port.
    assert speaker.said == [("我们周末一起去打游戏吧，好不好？", "zh")]
    menu = window.list.line_menu(line)
    next(action for action in menu.actions() if action.text() == "Stop").trigger()
    assert speaker.stops >= 2
    qapp.processEvents()
    rect = next(rect for found, rect in window.list.placed if found == line)
    QTest.mouseMove(window.list, QPoint(20, round(rect.center().y())))
    listen = window.list.findChild(QToolButton, "transcript_window.line_actions.listen")
    assert listen is not None and listen.isVisible()
    QTest.mouseClick(listen, Qt.MouseButton.LeftButton)
    assert speaker.said[-1] == ("我们周末一起去打游戏吧，好不好？", "zh")
    assert listen.accessibleName() == "Stop"
    QTest.mouseClick(listen, Qt.MouseButton.LeftButton)
    assert listen.accessibleName() == "Read aloud"


def test_listen_key_waits_for_the_hovered_line_to_finish(
    both: tuple[CaptionWindows, Transcripts, WindowStore], qapp: QApplication
) -> None:
    speaker = FakeSpeaker()
    _, transcripts, _ = both
    transcripts.line_speaker = LineSpeaker(
        speaker, lambda _language: speaker.voices()[0]
    )
    update = finished_updates(1)[0]
    transcripts.apply(replace(update, kind=CaptionKind.LIVE))
    transcripts.show("Discord.exe")
    canvas = transcripts.shown["Discord.exe"].list
    for live in (True, False):
        if not live:
            transcripts.apply(update)
        qapp.processEvents()
        line, rect = canvas.placed[-1]
        assert line.live == live
        QTest.mouseMove(canvas, QPoint(20, round(rect.center().y())))
        assert canvas.hovered_line == line.key
        QTest.keyClick(canvas, Qt.Key.Key_L)
        assert len(speaker.said) == (0 if live else 1)


def test_show_saved_line_tints_steps_wraps_marks_and_returns(
    window: TranscriptWindow,
) -> None:
    keys = tuple(line.key for line in window.transcript.lines[:3])
    returned: list[tuple[str, int]] = []
    window.back_wanted.connect(lambda row, offset: returned.append((row, offset)))
    assert window.show_saved_line(keys[1], keys, row_id="sentence-7", offset=91)
    assert window.list.focused_line == keys[1]
    assert window.line_navigation.isVisible()
    assert window.list.bar.property("savedMarks") == (0, 1, 2)
    window.line_next.click()
    assert window.list.focused_line == keys[2]
    window.line_next.click()
    assert window.list.focused_line == keys[0]
    window.line_previous.click()
    assert window.list.focused_line == keys[2]
    window.search.hide()
    assert window.line_find.isVisible()
    QTest.mouseClick(window.line_find, Qt.MouseButton.LeftButton)
    assert window.search.isVisible() and window.search.hasFocus()
    assert window.line_find.isHidden()
    window.line_back.click()
    assert returned == [("sentence-7", 91)]


def test_saved_tab_opens_navigation_and_alt_left_returns_to_its_place(
    qapp: QApplication,
) -> None:
    learner = tools_for(ChineseDictionary(chinese_sample()), "hsk-2025")
    window = TranscriptWindow(
        "Discord.exe", made_up(48), DISCORD, TranscriptChoices(), learner=learner
    )
    window.resize(900, 600)
    window.show()
    try:
        qapp.processEvents()
        saved = window.transcript.lines[5:41:3]
        for line in saved:
            assert window.list.save_line(line)
        window.saved_tab.click()
        anchor = Anchor(saved[0].key, -14)
        window.transcript.scroll.anchor = anchor
        window.list.update()
        qapp.processEvents()
        target = saved[1]
        rect = next(rect for line, rect in window.list.placed if line == target)
        QTest.mouseClick(
            window.list,
            Qt.MouseButton.LeftButton,
            pos=QPoint(20, round(rect.center().y())),
        )
        qapp.processEvents()

        assert window.line_count.text() == "2 of 12 saved"
        rect = next(rect for line, rect in window.list.placed if line == target)
        assert rect.top() == pytest.approx(window.list.height() / 3, abs=12)
        bar = window.list.bar.grab().toImage()
        assert any(
            bar.pixelColor(bar.width() - 2, y) == QColor(window.list.colors.focus)
            for y in range(bar.height())
        )
        QTest.keyClick(window.list, Qt.Key.Key_BracketLeft)
        assert window.line_count.text() == "1 of 12 saved"
        QTest.keyClick(window.list, Qt.Key.Key_BracketLeft)
        assert window.line_count.text() == "12 of 12 saved"
        QTest.keyClick(window.list, Qt.Key.Key_BracketRight)
        assert window.line_count.text() == "1 of 12 saved"

        back_key, back_mods = (
            (Qt.Key.Key_BracketLeft, Qt.KeyboardModifier.MetaModifier)
            if sys.platform == "darwin"
            else (Qt.Key.Key_Left, Qt.KeyboardModifier.AltModifier)
        )
        QTest.keyClick(window.list, back_key, back_mods)
        assert window.saved_tab.isChecked()
        assert window.transcript.scroll.anchor == anchor
        assert window.line_navigation.isHidden()
    finally:
        window.close()


def test_saved_navigation_has_one_search_entry(qapp: QApplication) -> None:
    keys = LocalKeys()
    keys.follow({"find": "f3"}, {}, True)
    window = TranscriptWindow(
        "Discord.exe",
        made_up(50),
        DISCORD,
        TranscriptChoices(),
        learner=tools_for(ChineseDictionary(chinese_sample()), "hsk-2025"),
        local_keys=keys,
        defer_secondary_controls=True,
    )
    try:
        for line in window.transcript.lines:
            assert window.list.save_line(line)
        window.resize(900, 600)
        window.show()
        assert not hasattr(window, "search")
        QTest.keyClick(window.list, Qt.Key.Key_F3)
        qapp.processEvents()
        assert window.search.hasFocus()
        QTest.keyClicks(window.search, "fruit")
        QTest.mouseClick(window.saved_tab, Qt.MouseButton.LeftButton)
        QTest.keyClick(window.list, Qt.Key.Key_Home)
        QTest.keyClick(window.list, Qt.Key.Key_Down)
        qapp.processEvents()
        origin = window.transcript.scroll.anchor
        assert origin is not None and origin.offset != 0
        target, rect = window.list.placed[1]
        QTest.mouseClick(
            window.list,
            Qt.MouseButton.LeftButton,
            pos=QPoint(20, round(rect.center().y())),
        )
        qapp.processEvents()
        assert window.transcript_tab.isChecked()
        assert window.list.focused_line == target.key
        assert window.line_navigation.isVisible()
        assert window.search.isVisible() and not window.line_find.isVisible()
        QTest.mouseClick(window.search, Qt.MouseButton.LeftButton)
        assert window.search.hasFocus()
        # A small work area forces Search onto the second row even in English.
        window.keep_to(Rect(0, 0, 560, 800))
        window.resize(window.minimumWidth(), 600)
        qapp.processEvents()
        more = window.buttons["more"]
        below = more.mapTo(window, QPoint(0, more.height()))
        assert window.search.mapTo(window, QPoint()).y() > below.y()
        assert window.search.isVisible() and not window.line_find.isVisible()
        QTest.mouseClick(window.line_next, Qt.MouseButton.LeftButton)
        assert window.list.focused_line == target.key + 1
        assert window.search.text() == ""
        QTest.mouseClick(window.line_previous, Qt.MouseButton.LeftButton)
        assert window.list.focused_line == target.key
        QTest.keyClick(window.line_previous, Qt.Key.Key_F3)
        assert window.search.hasFocus()
        window.resize(900, 600)
        qapp.processEvents()
        QTest.mouseClick(window.line_back, Qt.MouseButton.LeftButton)
        qapp.processEvents()
        assert window.saved_tab.isChecked() and window.line_navigation.isHidden()
        assert window.search.text() == "fruit"
        assert window.transcript.scroll.anchor == origin
        assert window.list.placed[1] == (target, rect)
    finally:
        window.close()


def test_the_foot_says_the_transcript_lasts_this_session_only(
    window: TranscriptWindow,
) -> None:
    """Nothing in the app said a transcript is gone when Polyglotic quits. The foot
    says so whenever there are lines - not while searching, which is about the
    matches."""
    assert window.foot.text() == "10 lines · following"
    window.search.setText("fruit")
    assert "quit" not in window.foot.text()
    window.search.clear()
    assert window.foot.text() == "10 lines · following"


def test_empty_it_says_where_captions_collect(qapp: QApplication) -> None:
    from tools.ui_lab.checks import record_text

    shown = TranscriptWindow("Discord.exe", made_up(0), DISCORD, TranscriptChoices())
    shown.show()
    qapp.processEvents()
    assert shown.foot.text() == ""  # the list says it, once
    assert shown.list.shown == 0
    assert record_text(shown.list)
    QTest.mouseClick(shown.saved_tab, Qt.MouseButton.LeftButton)
    assert record_text(shown.list)
    shown.close()


def test_streaming_repaints_the_same_line_and_exports_only_when_finished(
    window: TranscriptWindow, tmp_path: Path
) -> None:
    before = window.text()
    path = tmp_path / "transcript.csv"
    draft = replace(finished_updates(1, start=10)[0], kind=CaptionKind.LIVE)
    layouts = []
    keys = []
    for text, kind in (
        ("Draft", CaptionKind.LIVE),
        ("Draft longer", CaptionKind.LIVE),
        ("Draft longer", CaptionKind.FINISHED),
    ):
        window.transcript.apply(replace(draft, clauses=(Clause(text),), kind=kind))
        window.refresh()
        window.list.repaint()
        line, laid, _ = window.list.drawn[-1]
        keys.append(line.key)
        layouts.append(laid)
        assert line.rows[0].text.startswith(text)
        assert line.live == (kind is CaptionKind.LIVE)
        window.copy_all()
        window.save_to(path)
        exported = path.read_text(encoding="utf-8-sig")
        if line.live:
            assert QGuiApplication.clipboard().text() == before
            assert "Draft" not in exported
            assert window.foot.text() == "10 lines · following"
        else:
            assert text in QGuiApplication.clipboard().text() and text in exported
    assert len(set(keys)) == 1 and len(window.transcript.lines) == 11
    assert layouts[0] is not layouts[1] and layouts[1] is not layouts[2]


def test_a_new_caption_shows_while_following(
    window: TranscriptWindow, qapp: QApplication
) -> None:
    window.transcript.apply(finished_updates(1, start=10)[0])
    window.refresh()
    window.list.repaint()
    assert window.foot.text() == "11 lines · following"
    assert window.list.placed[-1][0].key == window.transcript.lines[-1].key


def test_scrolled_back_new_lines_are_counted_until_back_to_live(
    window: TranscriptWindow, qapp: QApplication
) -> None:
    window.list.scroll_by(400)
    window.list.repaint()
    window.list._input.select_all()
    anchor = window.transcript.scroll.anchor
    selection = window.list.anchor, window.list.head
    first = window.list.placed[0]
    updates = finished_updates(2, start=10)
    for n in range(12):
        window.transcript.apply(
            replace(updates[0], kind=CaptionKind.LIVE, clauses=(Clause(f"Draft {n}"),))
        )
        window.refresh()
        window.list.repaint()
        assert window.transcript.scroll.anchor == anchor
        assert (window.list.anchor, window.list.head) == selection
        assert window.list.placed[0] == first
        assert window.pill.text() == "Back to live"
    for update in updates:
        window.transcript.apply(update)
    window.refresh()
    assert window.pill.isVisible()
    assert window.pill.text() == "Back to live · 2 new"
    assert window.foot.text() == "12 lines · scrolled back"
    window.pill.click()
    assert not window.pill.isVisible()
    assert window.transcript.scroll.following


def test_back_to_live_keycap_follows_its_key_and_none(window: TranscriptWindow) -> None:
    window.list.scroll_by(400)
    window.refresh()
    window.set_live_keys("F9")
    assert window.pill.keycap.text() == "F9" and window.pill.keycap.isVisible()
    window.set_live_keys("")
    assert window.pill.keycap.isHidden()


@pytest.mark.parametrize("text_scale", [1.0, 2.0], ids=["100%", "200%"])
def test_back_to_live_keycap_fits_or_drops_at_the_least_width(
    qapp: QApplication, text_scale: float
) -> None:
    style.use_text_scale(text_scale)
    shown = TranscriptWindow("Discord.exe", made_up(), DISCORD, TranscriptChoices())
    shown.show()
    try:
        shown.list.scroll_by(400)
        shown.refresh()
        shown.resize(shown.minimumWidth(), shown.height())
        shown.set_live_keys("Space")
        shown._navigation.place_overlays()
        qapp.processEvents()
        assert shown.pill.keycap.isVisible()
        assert shown.pill.words.text() == "Back to live"
        assert shown.pill.words.width() >= shown.pill.words.sizeHint().width()
        shown.set_live_keys("Control+" * 20 + "Page Down")
        shown._navigation.place_overlays()
        qapp.processEvents()
        assert shown.pill.keycap.isHidden()
        assert shown.pill.words.text() == "Back to live"
        assert shown.pill.words.width() >= shown.pill.words.sizeHint().width()
        assert shown.pill.x() >= 0
        assert shown.pill.x() + shown.pill.width() <= shown.list.width()
    finally:
        shown.close()
        style.use_text_scale(1.0)


def test_search_counts_matches_and_says_when_there_are_none(
    window: TranscriptWindow,
) -> None:
    window.search.setText("fruit")
    assert window.foot.text() == "2 matches · following"
    marks = window.list.marks(window.transcript.lines[-1], 1)
    assert marks  # the match is marked where it shows
    window.search.setText("nothing like this")
    assert window.foot.text() == "0 matches"
    window.search.clear()
    assert window.foot.text() == "10 lines · following"


def test_no_matches_is_said_once(window: TranscriptWindow, qapp: QApplication) -> None:
    from tools.ui_lab.checks import record_text

    search = window.search
    QTest.mouseClick(search, Qt.MouseButton.LeftButton)
    QTest.keyClicks(search, "fruit")
    qapp.processEvents()
    assert window.foot.text() == "2 matches · following"
    image = window.list.grab().toImage()
    assert len(window.list.placed) == 2
    marker = QColor(window.list.colors.marker)
    for _, rect in window.list.placed:
        assert any(
            image.pixelColor(x, y) == marker
            for y in range(round(rect.top()), round(rect.bottom()), 2)
            for x in range(20, 200, 2)
        )
    QTest.keyClick(search, Qt.Key.Key_A, Qt.KeyboardModifier.ControlModifier)
    QTest.keyClicks(search, "xyz")
    qapp.processEvents()
    assert window.foot.isVisible() and window.foot.text() == "0 matches"
    assert window.list.shown == 0
    assert not record_text(window.list)
    QTest.mouseClick(window.list, Qt.MouseButton.LeftButton)
    assert not search.hasFocus()
    QTest.keyClick(window.list, Qt.Key.Key_Escape)
    assert search.text() == "xyz"
    clear = search.findChild(QToolButton)
    assert clear is not None and clear.isVisible()
    QTest.mouseClick(clear, Qt.MouseButton.LeftButton)
    qapp.processEvents()
    assert search.text() == "" and len(window.list.lines) == 10
    assert window.list.shown > 0
    QTest.mouseClick(search, Qt.MouseButton.LeftButton)
    QTest.keyClicks(search, "xyz")
    QTest.keyClick(search, Qt.Key.Key_Escape)
    qapp.processEvents()
    assert search.text() == "" and len(window.list.lines) == 10
    assert window.list.shown > 0


def test_esc_in_the_search_clears_it(window: TranscriptWindow) -> None:
    """Esc in a transcript's search left "abc" there. It clears it - every line again
    - and only from the search box."""
    from PySide6.QtTest import QTest

    window.search.setFocus()
    QTest.keyClicks(window.search, "fruit")
    assert window.foot.text().startswith("2 matches")
    QTest.keyClick(window.search, Qt.Key.Key_Escape)
    assert window.search.text() == ""
    assert window.foot.text() == "10 lines · following"
    window.search.setText("fruit")
    window.list.setFocus()
    QTest.keyClick(window.list, Qt.Key.Key_Escape)  # not in the search: kept
    assert window.search.text() == "fruit"


def test_text_size_is_its_own_and_kept_in_range(window: TranscriptWindow) -> None:
    changed = []
    window.changed.connect(lambda: changed.append(True))
    window.buttons["bigger"].click()
    assert window.choices.text_size == 1.1 == window.transcript.text_size
    window.step_text(-20)
    assert window.choices.text_size == 0.7
    assert len(changed) == 2


def test_the_strip_folds_copy_and_save_when_narrow(
    window: TranscriptWindow, qapp: QApplication
) -> None:
    assert window.buttons["copy"].isVisible() and not window.buttons["more"].isVisible()
    window.resize(FOLD_BELOW - 40, 400)
    qapp.processEvents()
    assert not window.buttons["copy"].isVisible() and window.buttons["more"].isVisible()


def test_the_french_strip_fits_within_the_window_at_normal_and_minimum_widths(
    qapp: QApplication,
) -> None:
    """Longer French labels must fold (and wrap Search if needed) so the strip
    stays within the window width at Normal size (including deferred secondary
    controls, as in ui_next.w2_lookup) and at the window's minimum size."""
    import time

    from PySide6.QtCore import QLocale
    from tools.ui_lab import checks

    from polyglotic_desktop.ui.interface_language import ENGLISH, formats, install

    def layout_issues(shown: TranscriptWindow) -> list[str]:
        qapp.processEvents()
        inspected = checks.inspect(
            "ui_next.w2_lookup",
            shown,
            lambda widget: widget.grab().toImage(),
            windows=[shown],
        )
        return [
            f"{finding.check} {finding.where}: {finding.detail}"
            for finding in inspected.findings
            if finding.check in ("minimum_size", "clipped_text") and not finding.waived
        ]

    installed = install(qapp, "fr")
    opened: list[TranscriptWindow] = []
    try:
        for app_size, defer in (("normal", True), ("smaller", False)):
            style.use_app_text_size(app_size)
            shown = TranscriptWindow(
                "Discord.exe",
                made_up(),
                DISCORD,
                TranscriptChoices(),
                defer_secondary_controls=defer,
            )
            opened.append(shown)
            shown.animate = False
            shown.follow(DISCORD, "", False, YOU)
            shown.resize(900, 600)
            shown.show()
            deadline = time.monotonic() + 2.0
            while "more" not in shown.buttons and time.monotonic() < deadline:
                QTest.qWait(10)
            assert "more" in shown.buttons
            assert layout_issues(shown) == [], (app_size, defer, "900x600")
            if app_size == "normal":
                assert shown.buttons["more"].isVisible()
            shown.resize(shown.minimumWidth(), shown.minimumHeight())
            assert layout_issues(shown) == [], (app_size, defer, "minimum")
            assert shown.buttons["more"].isVisible()
            shown.close()
        # Even above FOLD_BELOW, labels wider than the window fold cleanly.
        style.use_app_text_size("smaller")
        long_labels = TranscriptWindow(
            "Discord.exe", made_up(), DISCORD, TranscriptChoices()
        )
        opened.append(long_labels)
        long_labels.animate = False
        long_labels.follow(DISCORD, "", False, YOU)
        long_labels.buttons["save"].setText(
            "Enregistrer toute la transcription de cette session sous…"
        )
        long_labels.resize(FOLD_BELOW + 20, 600)
        long_labels.show()
        assert layout_issues(long_labels) == [], "above-fold-below"
        assert long_labels.buttons["more"].isVisible()
        long_labels.close()
    finally:
        for shown in opened:
            shown.close()
        for translator in installed:
            qapp.removeTranslator(translator)
        QLocale.setDefault(formats(ENGLISH, QLocale.system()))
        style.use_app_text_size("smaller")


def test_the_strip_asks_for_its_caption_window_s_choices(
    window: TranscriptWindow,
) -> None:
    asked: list[object] = []
    window.language_wanted.connect(asked.append)
    window.language_actions["ja"].trigger()
    window.language_actions[""].trigger()
    assert asked == ["ja", ""]


def test_it_shows_its_caption_window_s_choices(window: TranscriptWindow) -> None:
    window.follow(DISCORD, "", True, YOU)
    assert window.buttons["language"].text() == "Original only ▾"
    assert "timing" not in window.buttons  # Instant only
    assert window.tag.mic


def test_the_rail_s_panels_are_made_a_turn_at_a_time_once_it_shows(
    qapp: QApplication,
) -> None:
    made: list[str] = []

    def panel(text: str) -> QWidget:
        made.append(text)
        return QLabel(text)

    makers = [partial(panel, "one"), partial(panel, "two")]
    shown = TranscriptWindow(
        "k", made_up(), DISCORD, TranscriptChoices(), panels=makers
    )
    shown.show()
    assert made == []  # not while it opens
    qapp.sendPostedEvents()
    qapp.processEvents()
    assert made == ["one", "two"]
    assert [p.text() for p in shown.rail.panels] == ["one", "two"]  # type: ignore[attr-defined]
    shown.close()


def test_the_rail_opening_first_makes_its_panels_at_once(
    window: TranscriptWindow,
) -> None:
    window._rail.makers = [partial(QLabel, "one"), partial(QLabel, "two")]
    window.toggle_rail()
    assert len(window.rail.panels) == 2 and window._rail.makers == []


def test_it_takes_the_window_theme(window: TranscriptWindow) -> None:
    light = style.Theme({"BG": "#f5f6f7", "TEXT": "#172033"}, dark=False)
    window.set_theme(light)
    assert window.colors.background == "#f5f6f7" and window.colors.light
    assert window.list.grab().toImage().pixelColor(1, 1) == QColor(
        CaptionLook().background
    )
    assert "#f5f6f7" in window.styleSheet()


def test_the_rail_slides_in_beside_the_list_and_is_remembered(
    window: TranscriptWindow, qapp: QApplication
) -> None:
    width = window.list.width()
    window.buttons["settings"].click()
    qapp.processEvents()
    assert window.choices.rail_open
    assert window.rail.isVisible() and window.rail.width() == RAIL_WIDTH
    assert window.list.width() == width - RAIL_WIDTH
    assert window.buttons["settings"].isChecked()
    window.buttons["settings"].click()
    qapp.processEvents()
    assert not window.choices.rail_open and not window.rail.isVisible()


def test_below_700_px_the_rail_is_a_popover(
    window: TranscriptWindow, qapp: QApplication
) -> None:
    live_view = window.list.parentWidget()
    assert live_view is not None and window.rail.parentWidget() is live_view
    window.choices = TranscriptChoices(rail_open=True)
    window.resize(640, 480)
    qapp.processEvents()
    assert not window.rail.isVisible()  # no room beside the list
    window.toggle_rail()
    qapp.processEvents()
    assert window.popover_open and window.rail.isVisible()
    assert window.rail.parentWidget() is live_view
    assert window.body.indexOf(window.rail) == -1
    assert window.rail.geometry().right() == live_view.width() - 1  # over the list
    click(window.list, QPointF(20, 20))  # a press elsewhere closes it
    qapp.processEvents()
    assert not window.popover_open and not window.rail.isVisible()
    window.toggle_rail()
    QApplication.sendEvent(
        window,
        QKeyEvent(
            QEvent.Type.KeyPress, Qt.Key.Key_Escape, Qt.KeyboardModifier.NoModifier
        ),
    )
    assert not window.popover_open
    window.resize(900, 600)  # room again: the rail it remembered
    qapp.processEvents()
    assert window.rail.isVisible()
    assert window.rail.parentWidget() is live_view
    assert window.body.indexOf(window.rail) >= 0


def test_no_looks_wrong_on_a_hovered_line(
    window: TranscriptWindow, qapp: QApplication
) -> None:
    """ "Looks wrong?" left the interface."""
    _, rect = window.list.placed[-1]
    hover = QMouseEvent(
        QMouseEvent.Type.MouseMove, rect.center(), rect.center(),
        Qt.MouseButton.NoButton, Qt.MouseButton.NoButton,
        Qt.KeyboardModifier.NoModifier,
    )  # fmt: skip
    window.list.mouseMoveEvent(hover)
    window.list.repaint()
    assert not hasattr(window, "looks_wrong") and not hasattr(window.list, "flagged")
    assert window.list.toolTip() == ""


def test_copy_all_copies_what_shows(window: TranscriptWindow) -> None:
    window.search.setText("fruit")
    window.copy_all()
    copied = QGuiApplication.clipboard().text()
    assert copied.count("\n\n") == 1  # two lines, a paragraph each
    assert "English: The fruit" in copied


def test_copy_all_and_save_keep_the_whole_session(
    qapp: QApplication, tmp_path: Path
) -> None:
    """A transcript kept its last 1,000 lines, silently - Copy all and Save lost the
    start of a long film. The list still holds the newest 1,000 (its budgets); Copy
    all and Save have every line, and the foot says so."""
    lines = TRANSCRIPT_LINES + 25
    shown = TranscriptWindow(
        "Discord.exe", made_up(lines), DISCORD, TranscriptChoices()
    )
    shown.resize(900, 600)
    shown.show()
    qapp.processEvents()
    assert len(shown.transcript.lines) == TRANSCRIPT_LINES
    assert shown.text().count("\n\n") == lines - 1  # a paragraph a line
    shown.save_to(tmp_path / "t.csv")
    rows = (tmp_path / "t.csv").read_text(encoding="utf-8-sig").splitlines()
    assert len(rows) == 1 + lines
    assert shown.foot.text() == (
        "the newest 1,000 of 1,025 lines · all in Copy all and Save · following"
    )
    shown.search.setText("fruit")  # searching: the list's lines only, said
    assert shown.foot.text().endswith("in the newest 1,000 lines · following")
    shown.search.setText("xyz")
    assert shown.foot.text() == "0 matches in the newest 1,000 lines"
    shown.close()


def test_copied_and_saved_times_are_the_ones_shown(
    window: TranscriptWindow, tmp_path: Path
) -> None:
    """Copy all, Save as text and the CSV give each line's time as the list shows it -
    this PC's time, not UTC. On a PC set to UTC this can't tell the two apart."""
    line = window.transcript.lines[0]
    shown = window.list._paint.heading(line).layout.text()[:8]
    assert shown == f"{line.started_at.astimezone():%H:%M:%S}"
    assert window.text().startswith(f"[{shown}]")
    window.save_to(tmp_path / "t.txt")
    assert (tmp_path / "t.txt").read_text(encoding="utf-8").startswith(f"[{shown}]")
    window.save_to(tmp_path / "t.csv")
    assert shown in (tmp_path / "t.csv").read_text(encoding="utf-8-sig")


def test_saved_as_text_srt_or_csv(window: TranscriptWindow, tmp_path: Path) -> None:
    for name in ("t.txt", "t.srt", "t.csv"):
        window.save_to(tmp_path / name)
    assert (tmp_path / "t.txt").read_text(encoding="utf-8").count("English:") == 10
    assert (tmp_path / "t.srt").read_text(encoding="utf-8").startswith("1\n")
    assert (tmp_path / "t.csv").read_bytes().startswith(b"\xef\xbb\xbf")


def test_a_second_language_line_is_saved_and_copied_under_its_language(
    qapp: QApplication, tmp_path: Path
) -> None:
    """English heard in a window into English, Chinese its second language: the server
    keeps the Chinese line under English, and Save and Copy put it in the English
    column, the Chinese one empty."""
    transcript = Transcript(APP, EN, second=ZH, mic=MIC)
    said = CaptionUpdate(
        CaptionId("c1"),
        APP,
        CaptionKind.FINISHED,
        clauses=(Clause("See you tomorrow.", translations={EN: "明天见。"}),),
        language=EN,
        languages_heard=(EN,),
    )
    transcript.apply(said)
    shown = TranscriptWindow("Discord.exe", transcript, DISCORD, TranscriptChoices())
    shown.show()
    qapp.processEvents()
    try:
        shown.save_to(tmp_path / "t.csv")
        text = (tmp_path / "t.csv").read_text(encoding="utf-8-sig")
        [row] = list(csv.DictReader(io.StringIO(text)))
        assert (row["en"], row["zh"]) == ("", "明天见。")
        assert "Chinese (Simplified): 明天见。" in shown.text()
        assert "English:" not in shown.text()
        # "Show Mandarin in: Traditional": its lines named by it
        show_mandarin_in_traditional(True)
        try:
            assert "Chinese (Traditional): 明天见。" in shown.text()
            shown.save_to(tmp_path / "t.txt")
            saved = (tmp_path / "t.txt").read_text(encoding="utf-8-sig")
            assert "Chinese (Traditional):" in saved and "Simplified" not in saved
        finally:
            show_mandarin_in_traditional(False)
        shown.save_to(tmp_path / "t.srt")
        srt = (tmp_path / "t.srt").read_text(encoding="utf-8")
        assert "See you tomorrow.\n明天见。" in srt
        shown._rail.copy_line(shown.transcript.lines[0].key, "translation")
        assert QGuiApplication.clipboard().text() == "明天见。"
    finally:
        shown.close()


def test_a_saved_csv_names_the_app_on_every_row(
    window: TranscriptWindow, tmp_path: Path
) -> None:
    """The CSV's "source" column was always empty: two apps' transcripts, saved side
    by side, were told apart only by their file names."""
    window.save_to(tmp_path / "t.csv")
    text = (tmp_path / "t.csv").read_text(encoding="utf-8-sig")
    rows = list(csv.DictReader(io.StringIO(text)))
    assert len(rows) == 10
    assert {row["source"] for row in rows} == {"Discord"}


def test_original_only_copies_no_translation(window: TranscriptWindow) -> None:
    window.transcript.set_language(None, None)
    assert "English:" not in window.text()


def test_its_controls_have_names_a_screen_reader_says(
    window: TranscriptWindow,
) -> None:
    assert window.search.accessibleName() == "Search the transcript"
    clear = window.search.findChild(QToolButton)
    assert clear is not None and clear.accessibleName() == "Clear the search"
    assert clear.focusPolicy() & Qt.FocusPolicy.TabFocus
    assert window.buttons["more"].accessibleName().startswith("More")
    assert window.buttons["settings"].accessibleName() == "Settings"


def test_the_search_placeholder_reads_on_its_field(window: TranscriptWindow) -> None:
    placeholder = window.search.palette().color(QPalette.ColorRole.PlaceholderText)
    assert placeholder.name() == window.colors.dim


def test_the_session_s_notice_shows_over_the_list(window: TranscriptWindow) -> None:
    window.set_notice(Notice.PAUSED)
    assert window.notice.isVisible() and window.notice.text() == "Paused"
    window.set_notice(None)
    assert not window.notice.isVisible()


# -- the transcripts, one per app ----------------------------------------------------------


@pytest.fixture
def learning_tools() -> LearningTools:
    tools = tools_for(ChineseDictionary(chinese_sample()), "hsk-2025")
    tools.vocabulary.set_level(Level("hsk-2025", 6))
    return tools


@pytest.fixture
def both(
    qapp: QApplication,
) -> Iterator[tuple[CaptionWindows, Transcripts, WindowStore]]:
    store = WindowStore()
    areas = [Rect(0, 0, 1920, 1040)]
    windows = CaptionWindows(store, MIC, lambda: areas)
    windows.set_labels({APP: DISCORD, OTHER_APP: SourceLabel("Zoom", "#a5d66f")}, "You")
    transcripts = Transcripts(windows, store, areas=lambda: areas)
    windows.set_captioned([("Discord.exe", APP), ("Zoom.exe", OTHER_APP)])
    yield windows, transcripts, store
    transcripts.close()
    windows.close()


def test_a_transcript_per_app_collects_with_its_window_closed(
    both: tuple[CaptionWindows, Transcripts, WindowStore],
) -> None:
    _, transcripts, _ = both
    for update in finished_updates(3) + finished_updates(2, OTHER_APP):
        transcripts.apply(update)
    assert len(transcripts.transcripts["Discord.exe"].lines) == 3
    assert len(transcripts.transcripts["Zoom.exe"].lines) == 2
    assert transcripts.shown == {}
    assert [a.text() for a in transcripts.menu.actions()] == ["Discord", "Zoom"]


def test_it_opens_centred_when_its_joined_caption_has_no_side_room(
    both: tuple[CaptionWindows, Transcripts, WindowStore], qapp: QApplication
) -> None:
    windows, transcripts, _ = both
    transcripts.show("Discord.exe")
    shown = transcripts.shown["Discord.exe"]
    assert shown.isVisible()
    # joined, as two windows start: beside the window it's a column of
    assert windows.joined_window is not None
    assert shown.geometry().size().toTuple() == (720, 520)
    assert shown.parentWidget() is None
    assert abs(shown.frameGeometry().center().x() - 960) <= 1


def test_show_in_transcript_resolves_the_caption_after_join_and_own_speech(
    both: tuple[CaptionWindows, Transcripts, WindowStore], qapp: QApplication
) -> None:
    windows, transcripts, _ = both
    # Only the transcript hears this own-speech caption. Its next line key
    # therefore differs from the caption window's key.
    transcripts.transcripts["Discord.exe"].set_show_mic(True)
    transcripts.apply(finished_updates(1, MIC)[0])
    first, second = finished_updates(2)
    for update in (first, second):
        windows.apply(update)
        transcripts.apply(update)
    joined = replace(
        second,
        caption_id=CaptionId("joined-caption"),
        clauses=first.clauses + second.clauses,
        replaces=(first.caption_id, second.caption_id),
    )
    windows.apply(joined)
    transcripts.apply(joined)
    caption = windows.windows["Discord.exe"]
    line = caption.view.lines[-1]
    assert line.key != transcripts.transcripts["Discord.exe"].lines[-1].key
    caption._set_hovered_line(line.key)
    # Plant the pre-fix dispatch: History's ordinal exists in the transcript,
    # but points at the interleaved own-speech line rather than this caption.
    transcripts.show("Discord.exe")
    shown = transcripts.shown["Discord.exe"]
    target_key = shown.transcript.lines[-1].key
    assert shown.show_line(line.key)
    assert shown.list.focused_line != target_key
    QTest.keyClick(caption, Qt.Key.Key_T)
    qapp.processEvents()
    panel = caption.window().findChild(SidePanel)
    assert panel is not None and panel.isVisible()
    (focused,) = [
        row for row in panel.canvas.lines if row.key == panel.canvas.focused_line
    ]
    assert focused.caption_id == joined.caption_id
    assert shown.list.focused_line != target_key


def test_show_in_transcript_resolves_an_ordinary_caption_and_ignores_an_absent_identity(
    both: tuple[CaptionWindows, Transcripts, WindowStore], qapp: QApplication
) -> None:
    windows, transcripts, _ = both
    transcripts.transcripts["Discord.exe"].set_show_mic(True)
    transcripts.apply(finished_updates(1, MIC)[0])
    update = finished_updates(1)[0]
    windows.apply(update)
    transcripts.apply(update)
    caption = windows.windows["Discord.exe"]
    line = caption.view.lines[-1]
    caption._set_hovered_line(line.key)
    QTest.keyClick(caption, Qt.Key.Key_T)
    qapp.processEvents()
    panel = caption.window().findChild(SidePanel)
    assert panel is not None and panel.isVisible()
    assert panel.canvas.focused_line == panel.model.lines[-1].key
    focused = panel.canvas.focused_line
    caption.transcript_line_wanted.emit(CaptionId("never-in-this-transcript"))
    assert panel.canvas.focused_line == focused


def test_saved_sentence_row_still_opens_its_line_in_transcript(
    window: TranscriptWindow, learning_tools: LearningTools
) -> None:
    keys = tuple(line.key for line in window.transcript.lines[:3])
    session_id = "synthetic-session"
    learning_tools.vocabulary.save_sentence(
        (SentencePart("A public practice sentence.", "", (), "Discord"),),
        "A public practice sentence.",
        "",
        "en",
        session_id,
        keys[1],
    )
    saved = SavedSentences(lambda: learning_tools.vocabulary)
    try:

        def show_saved_line(wanted_session: str, key: int) -> bool:
            assert wanted_session == session_id
            return window.show_saved_line(key, keys)

        # Show in transcript opens the matching caption.
        saved.use_transcript_opener(show_saved_line)
        saved.refresh()
        saved.show()
        QApplication.processEvents()
        row = saved._row_list[0]
        QTest.mouseClick(row.more, Qt.MouseButton.LeftButton)
        assert row.menu.isVisible()
        QTest.mouseClick(
            row.menu,
            Qt.MouseButton.LeftButton,
            pos=row.menu.actionGeometry(row.show_in_transcript).center(),
        )
        assert window.list.focused_line == keys[1]
    finally:
        saved.close()


def test_on_a_small_screen_each_transcript_is_centred(
    qapp: QApplication,
) -> None:
    """Offset transcripts when there is no room beside the caption window."""
    store = WindowStore()
    areas = [Rect(0, 0, 1280, 672)]
    store.values["transcript_attached"] = True
    windows = CaptionWindows(store, MIC, lambda: areas)
    windows.set_labels({APP: DISCORD, OTHER_APP: SourceLabel("Zoom", "#a5d66f")}, "You")
    transcripts = Transcripts(windows, store, areas=lambda: areas)
    windows.set_captioned([("Discord.exe", APP), ("Zoom.exe", OTHER_APP)])
    try:
        transcripts.show("Discord.exe")
        transcripts.show("Zoom.exe")
        first = transcripts.shown["Discord.exe"].geometry()
        second = transcripts.shown["Zoom.exe"].geometry()
        assert second.center() == first.center()
        assert QRect(0, 0, 1280, 672).contains(second)
    finally:
        transcripts.close()
        windows.close()


def test_joined_it_opens_centred_when_the_joined_window_has_no_side_room(
    both: tuple[CaptionWindows, Transcripts, WindowStore], qapp: QApplication
) -> None:
    windows, transcripts, _ = both
    windows.join()
    joined = windows.joined_window
    assert joined is not None
    qapp.processEvents()
    transcripts.show("Zoom.exe")
    shown = transcripts.shown["Zoom.exe"]
    assert shown.parentWidget() is None
    assert abs(shown.frameGeometry().center().x() - 960) <= 1


class Views:
    """The session's panels' views, as `main.Panels` holds them."""

    def __init__(self) -> None:
        self.languages = LanguagesView(SessionLanguages())
        self.look = LookView(CaptionLook())


def rail_of(transcripts: Transcripts, key: str) -> LanguagesPanel:
    """App `key`'s transcript opened, with its rail: its Languages panel."""
    transcripts.show(key)
    shown = transcripts.shown[key]
    shown.animate = False
    shown.toggle_rail()
    panel = shown.rail.panels[0]
    assert isinstance(panel, LanguagesPanel)
    return panel


def test_its_language_and_my_speech_are_its_caption_window_s(
    both: tuple[CaptionWindows, Transcripts, WindowStore],
) -> None:
    windows, transcripts, _ = both
    transcripts.panels = Views()
    rail = rail_of(transcripts, "Discord.exe")
    shown = transcripts.shown["Discord.exe"]
    shown.language_wanted.emit("ja")  # the strip's chip
    assert windows.windows["Discord.exe"].choices.translate_into == "ja"
    assert str(transcripts.transcripts["Discord.exe"].target) == "ja"
    assert shown.buttons["language"].text() == "JA ▾"
    assert rail.this_window is not None
    assert rail.this_window.value.translate_into == "ja"
    assert rail.show_mic is not None
    rail.show_mic.click()  # the rail's "Show my speech here"
    assert windows.windows["Discord.exe"].choices.show_mic
    assert MIC in transcripts.transcripts["Discord.exe"].captions.sources
    windows.windows["Discord.exe"].set_language("")  # from the caption window
    assert transcripts.transcripts["Discord.exe"].target is None
    assert rail.this_window.value.translate_into == ""


def test_the_rail_s_panels_are_the_session_s(
    both: tuple[CaptionWindows, Transcripts, WindowStore],
) -> None:
    _, transcripts, _ = both
    views = Views()
    transcripts.panels = views
    one, other = rail_of(transcripts, "Discord.exe"), rail_of(transcripts, "Zoom.exe")
    # Languages alone: the look's went (decision 0306), Timing too
    assert len(transcripts.shown["Zoom.exe"].rail.panels) == 1
    views.languages.set_spoken("zh")  # one change: every rail shows it
    assert one.spoken.value() == other.spoken.value() == "zh"
    assert one.this_window is not other.this_window  # each its own window's


def test_an_app_no_longer_captioned_keeps_its_lines_for_the_session(
    both: tuple[CaptionWindows, Transcripts, WindowStore],
) -> None:
    windows, transcripts, _ = both
    for update in finished_updates(3):
        transcripts.apply(update)
    transcripts.show("Discord.exe")
    windows.set_captioned([("Zoom.exe", OTHER_APP)])
    assert "Discord.exe" not in transcripts.shown
    transcripts.apply(finished_updates(1, start=5)[0])  # not captioned: not kept
    windows.set_captioned([("Zoom.exe", OTHER_APP), ("Discord.exe", APP)])
    assert len(transcripts.transcripts["Discord.exe"].lines) == 3


def test_its_text_size_and_rail_are_remembered_per_app(
    both: tuple[CaptionWindows, Transcripts, WindowStore],
) -> None:
    windows, transcripts, store = both
    transcripts.show("Zoom.exe")
    shown = transcripts.shown["Zoom.exe"]
    shown.animate = False
    shown.step_text(2)
    shown.toggle_rail()
    transcripts.save_now()
    saved = store.values[STORED_KEY]
    assert saved == {"Zoom.exe": {"text_size": 1.2, "rail_open": True}}
    again = Transcripts(windows, store)
    assert again.transcripts["Zoom.exe"].text_size == 1.2
    again.close()


def test_a_save_when_the_file_cant_be_read_keeps_todays_settings(
    both: tuple[CaptionWindows, Transcripts, WindowStore],
) -> None:
    """Nothing read - the file gone, or locked for a moment - isn't "every
    other key removed": today's settings, as last read, aren't lost (the
    rule `Settings.update` follows)."""
    _, transcripts, store = both
    store.values["targets"] = ["en"]
    transcripts.show("Zoom.exe")
    shown = transcripts.shown["Zoom.exe"]
    shown.animate = False
    shown.step_text(2)
    transcripts.save_now()
    store.values = {}  # can't be read at this moment
    shown.toggle_rail()
    transcripts.save_now()
    assert store.values["targets"] == ["en"]  # as last read
    saved = store.values[STORED_KEY]
    assert saved == {"Zoom.exe": {"text_size": 1.2, "rail_open": True}}


def test_pause_shows_on_open_transcripts(
    both: tuple[CaptionWindows, Transcripts, WindowStore],
) -> None:
    _, transcripts, _ = both
    transcripts.show("Discord.exe")
    transcripts.set_connection(Notice.RECONNECTING)
    assert transcripts.shown["Discord.exe"].notice.text() == "Reconnecting"
    transcripts.set_paused(True)
    assert transcripts.shown["Discord.exe"].notice.text() == "Paused"


def test_it_keeps_layouts_for_a_few_screens_not_every_line(
    window: TranscriptWindow, qapp: QApplication
) -> None:
    """An evening's captions, each shown as it comes while following: the transcript
    lists its 1,000 and keeps the layouts - what was said, and each heading - of only
    the last `LINES_LAID_OUT` shown. Scrolled back to the oldest, those are laid out
    again and drawn."""
    for update in finished_updates(TRANSCRIPT_LINES + 200, start=10):
        window.transcript.apply(update)
        window.refresh()
        window.list.repaint()
    assert len(window.transcript.lines) == TRANSCRIPT_LINES
    assert window.list.engine.held <= LINES_LAID_OUT
    assert len(window.list._paint.headings) <= LINES_LAID_OUT
    window.list.go_to_oldest()
    window.list.repaint()
    assert window.list.placed[0][0].key == window.transcript.lines[0].key
    assert window.list.engine.held <= LINES_LAID_OUT


def test_its_notice_and_back_to_live_are_measured_again_at_a_new_text_size(
    window: TranscriptWindow, qapp: QApplication
) -> None:
    """A text size change while it's open: its notice and Back to live are restyled at
    the new size - and measured again, or the larger text was cut at their old
    width."""
    window.set_notice(Notice.PAUSED)
    window.list.scroll_by(400)
    for update in finished_updates(2, start=10):
        window.transcript.apply(update)
    window.refresh()
    try:
        style.use_text_scale(2.0)
        window.restyle()
        qapp.processEvents()
        for shown in (window.notice, window.pill):
            assert shown.isVisible()
            assert shown.width() >= shown.sizeHint().width(), shown.objectName()
    finally:
        style.use_text_scale(1.0)


def test_transcript_window_public_api_reset_search_label_attach_editor_theme(
    window: TranscriptWindow, qapp: QApplication
) -> None:
    """Covers TranscriptWindow public APIs: reset epoch, search, attach, label, editor, theme."""
    window.show()
    qapp.processEvents()

    # close_save_strip_for_reset advances the session epoch cleanly.
    before_epoch = window._session_epoch
    window.close_save_strip_for_reset()
    assert window._session_epoch == before_epoch + 1

    # set_search filters visible lines and clears back to full list.
    total = len(window.transcript.all_lines)
    sample_word = window.transcript.all_lines[0].rows[0].text.split()[0]
    window.set_search(sample_word)
    assert 1 <= len(window.transcript.lines) <= total
    window.set_search("")
    assert len(window.transcript.lines) == total

    # show_attached switches the attach/pop-out button text.
    window.show_attached(True)
    assert window.attach.text() == "Pop out"
    window.show_attached(False)
    assert window.attach.text() == "Attach"

    # show_label updates title, source color, and tag mic state.
    new_label = SourceLabel("Browser", "#ff9900")
    window.show_label(new_label, True)
    assert "Browser" in window.windowTitle()
    assert window.list.source_color == "#ff9900"
    assert window.tag.mic is True

    # mount_editor adds a widget into the window's editor slot.
    editor = QWidget(window)
    window.mount_editor(editor)
    assert window._editor_slot.indexOf(editor) >= 0

    # apply_theme updates window.theme and stylesheet cleanly.
    other_theme = style.Theme(dark=not window.theme.dark)
    window.apply_theme(other_theme)
    assert window.theme is other_theme
    assert window.styleSheet()
