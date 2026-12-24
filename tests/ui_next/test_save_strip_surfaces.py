"""Save a highlighted range through each caption and archive surface."""

from contextlib import closing
from dataclasses import replace
from typing import Any

import pytest
from PySide6.QtCore import QEvent, QPoint, Qt, QTimeZone
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QPushButton, QWidget
from tests.sandbox.test_caption_selection_journeys import MEANT, SAID, drag, point
from tests.ui_next.made_up import OTHER_APP
from tests.ui_next.test_save_strip import (
    APP,
    _caption_hosts,
    _live_history,
    _make_caption_update,
    _make_caption_window,
    _MemoryLearning,
    _open_side_panel,
    _sample_session_lines,
    _select_saved_tab,
    _session_header,
    _show_transcript,
    _wire_archive_rows,
)
from tests.ui_next.test_side_panel import Session
from tools.recorded_captions import MIC

from polyglotic_desktop.core.learning.sentences import SentencePart
from polyglotic_desktop.core.listening.captions import Clause, Language
from polyglotic_desktop.core.listening.clause_id import parent_caption_id
from polyglotic_desktop.ports.history import LineRef
from polyglotic_desktop.ui_next.history_groups import GroupTranscript
from polyglotic_desktop.ui_next.kit.line_actions import LineActionKey
from polyglotic_desktop.ui_next.render.caption_layout import cursor_x
from polyglotic_desktop.ui_next.save_strip import SaveStripWidget
from polyglotic_desktop.ui_next.session_page import SessionPage
from polyglotic_desktop.ui_next.side_panel import SidePanel
from polyglotic_desktop.ui_next.transcript_canvas import CaptionLineCanvas
from polyglotic_desktop.ui_next.views.save_strip import (
    SaveStripState,
    build_strip_lines_from_session,
)
from polyglotic_desktop.ui_next.views.save_strip_lines import original_bounds
from polyglotic_desktop.ui_next.views.transcript import Transcript

_LINES = [
    ("That's nice. Okay.", "很好。"),
    ("Does it work for?", "行嗎？"),
    ("It's not work for this too.", "這對於這個來說也不是工作。"),
]


def _drag(widget: QWidget, start: QPoint, end: QPoint) -> None:
    QTest.mousePress(widget, Qt.MouseButton.LeftButton, pos=start)
    QTest.mouseMove(widget, end)
    QTest.mouseRelease(widget, Qt.MouseButton.LeftButton, pos=end)
    QApplication.processEvents()


def _point(canvas: CaptionLineCanvas[Any], index: int, row: int, char: int) -> QPoint:
    _, laid, origin = canvas.drawn[index]
    run = laid.rows[row]
    line = run.layout.lineForTextPosition(char)
    return QPoint(
        round(origin.x() + cursor_x(line, char)),
        round(origin.y() + run.top + line.y() + line.height() / 2),
    )


@pytest.mark.parametrize("backwards", [False, True])
def test_caption_drag_translation_keeps_last_original(
    qapp: QApplication, backwards: bool
) -> None:
    with (
        closing(_MemoryLearning()) as learner,
        closing(_make_caption_window(qapp, learner, lines_spec=_LINES)) as win,
    ):
        first, _, last = win._finished_lines()
        a, b = point(win, first.key, SAID, 0), point(win, last.key, MEANT, 3)
        drag(win, b, a) if backwards else drag(win, a, b)
        qapp.processEvents()
        assert win.save_strip is not None
        assert (
            win.save_strip.state.selected_original()
            == "That's nice. Okay. Does it work for? It's not work for this too."
        )


@pytest.mark.parametrize("backwards", [False, True])
def test_transcript_drag_translation_keeps_last_original(
    qapp: QApplication, backwards: bool
) -> None:
    transcript = Transcript(APP, Language("en"))
    for i, (original, translation) in enumerate(_LINES):
        transcript.apply(_make_caption_update(str(i), original, translation))
    with (
        closing(_MemoryLearning()) as learner,
        closing(_show_transcript(transcript, learner)) as win,
    ):
        qapp.processEvents()
        canvas = win.list
        a, b = _point(canvas, 0, 0, 0), _point(canvas, 2, 1, 3)
        _drag(canvas, b, a) if backwards else _drag(canvas, a, b)
        assert win.save_strip is not None
        assert (
            win.save_strip.state.selected_original()
            == "That's nice. Okay. Does it work for? It's not work for this too."
        )


def test_drag_from_translation_into_second_clause(qapp: QApplication) -> None:
    transcript = Transcript(APP, Language("en"))
    transcript.apply(_make_caption_update("first", "Skip this.", "Omit."))
    update = _make_caption_update("second", "Keep this.", "Keep.")
    transcript.apply(
        replace(
            update,
            clauses=(
                *update.clauses,
                Clause(
                    original="And this too.", translations={Language("en"): "Also."}
                ),
            ),
        )
    )
    with (
        closing(_MemoryLearning()) as learner,
        closing(_show_transcript(transcript, learner)) as win,
    ):
        qapp.processEvents()
        canvas = win.list
        _drag(canvas, _point(canvas, 0, 1, 2), _point(canvas, 1, 2, 8))
        assert win.save_strip is not None
        assert win.save_strip.state.selected_original() == "Keep this. And this"


def test_second_clause_leading_spaces_stay_out_of_previous_word() -> None:
    transcript = Transcript(APP, Language("en"))
    transcript.apply(_make_caption_update("first", "Skip.", "Omit."))
    (line,) = transcript.all_lines
    second = replace(line.rows[0], clause=1, text="   Keep this.  ")
    line = replace(line, rows=(*line.rows, second))
    assert original_bounds([(line, 2, 0, 7)]) == (line.key, 6, line.key, 10)
    assert original_bounds([(line, 2, 8, 15)]) == (line.key, 11, line.key, 16)


def test_selection_skips_empty_edges_in_both_directions() -> None:
    rows = _sample_session_lines()
    lines = build_strip_lines_from_session(
        [replace(r, original=r.original + "  ", words_json="") for r in rows]
    )
    assert SaveStripState.from_char_selection(lines, 1, 2, 1, 2) is None
    for bounds in ((1, 16, 3, 0), (3, 0, 1, 16)):
        state = SaveStripState.from_char_selection(lines, *bounds)
        assert state is not None
        assert state.selected_original() == "Yesterday at a cafe by chance"


def _fits(strip: SaveStripWidget) -> None:
    QApplication.processEvents()
    for button in strip.findChildren(QPushButton):
        if button.isVisible():
            assert button.width() >= button.sizeHint().width(), button.text()
            assert strip.rect().contains(
                button.mapTo(strip, button.rect().bottomRight())
            )
    hint = strip.hint_label
    assert hint.isVisible() and strip.rect().contains(hint.geometry())
    assert hint.height() >= hint.heightForWidth(hint.width())


def test_narrow_caption_refits_badge_and_hint(qapp: QApplication) -> None:
    sid = "fit"
    rows = _sample_session_lines(sid)[:3]
    with (
        closing(_MemoryLearning()) as learner,
        closing(_live_history(sid, rows)) as history,
        closing(
            _make_caption_window(
                qapp, learner, lines_spec=[(r.original, r.translation) for r in rows]
            )
        ) as win,
    ):
        _wire_archive_rows(win, history, sid)
        win.resize(460, 660)
        qapp.processEvents()
        win._set_hovered_line(win._finished_lines()[1].key)
        win.line_save_button.click()
        strip = win.save_strip
        assert strip is not None
        strip.prev_line_button.click()
        assert "4.5 s" in strip.play_button.text()
        _fits(strip)
        strip.edit_button.click()
        _fits(strip)
        strip.edit_cancel_button.click()
        win.resize(380, 620)
        _fits(strip)
        assert win.caption_rect().contains(strip.geometry())
        QTest.keyClick(strip, Qt.Key.Key_Escape)
        assert win.save_strip is None
        # A pending resize before deferred deletion must leave the old strip alone.
        strip.move(0, 0)
        strip.edit_button.click()
        assert strip.pos() == QPoint(0, 0)


def _exercise_strip(
    host: SidePanel | SessionPage, canvas: CaptionLineCanvas[Any]
) -> SaveStripWidget:
    QApplication.processEvents()
    QTest.mouseMove(canvas, _point(canvas, 0, 0, 3))
    QApplication.processEvents()
    assert canvas._actions.pill is not None and canvas._actions.pill.isVisible()
    QTest.mouseClick(
        canvas._actions.pill.buttons[LineActionKey.SAVE], Qt.MouseButton.LeftButton
    )
    assert host.save_strip is not None
    assert host.save_strip.state.selected_original() == "Wait, listen up."
    host.save_strip.edit_button.click()
    host.save_strip.edit_original.setText("Listen.")
    host.save_strip.edit_apply_button.click()
    assert host.save_strip.state.selected_original() == "Listen."
    host.save_strip.edit_button.click()
    host.save_strip.edit_undo_button.click()
    host.save_strip.edit_cancel_button.click()
    assert host.save_strip.state.selected_original() == "Wait, listen up."
    QTest.keyClick(host.save_strip, Qt.Key.Key_Escape)
    QApplication.processEvents()
    assert host.save_strip is None
    _drag(canvas, _point(canvas, 0, 0, 0), _point(canvas, 1, 1, 3))
    strip = host.save_strip
    assert strip is not None and strip.state.caption_count == 2
    strip.next_line_button.click()
    assert strip.state.caption_count == 3
    _fits(strip)
    bar = strip.word_bar
    target = next(rect for word, rect in bar._word_rects if word.text == "my")
    _drag(bar, bar._end_handle.center().toPoint(), target.center().toPoint())
    assert (
        strip.state.selected_original()
        == "Wait, listen up. Yesterday at a cafe by chance I ran into my"
    )
    assert strip.state.clip_span() == (0, 4100)
    return strip


def _edit_and_undo(
    strip: SaveStripWidget, host: SessionPage | SidePanel, sid: str
) -> None:
    strip.edit_button.click()
    strip.edit_original.setText(strip.edit_original.text().replace("Wait,", "Hey,"))
    strip.edit_apply_button.click()
    ref = LineRef(sid, 1)
    if isinstance(host, SessionPage):
        assert (
            host.archive.lines_for_refs([ref])[0].edited_original == "Hey, listen up."
        )
        assert host._nav.lines[0].edited_original == "Hey, listen up."
    else:
        edit = host.model.edit_for(host.model.all_lines[0])
        assert edit and edit.original == "Hey, listen up."
    strip.edit_button.click()
    strip.edit_undo_button.click()
    strip.edit_cancel_button.click()
    if isinstance(host, SessionPage):
        assert not host.archive.lines_for_refs([ref])[0].has_edit
        assert not host._nav.lines[0].has_edit
    else:
        assert host.model.edit_for(host.model.all_lines[0]) is None
    assert strip.state.end_word.text == "my"


@pytest.mark.parametrize("disappears", [False, True])
def test_source_change_closes_strip(qapp: QApplication, disappears: bool) -> None:
    with closing(Session(qapp)) as session:
        session.left.set_show_mic(True)
        session.feed(
            replace(_make_caption_update("own", "One two.", "A B."), source_id=MIC)
        )
        panel = session.open()
        panel.tabs["transcript"].click()
        panel.source_chips[MIC].click()
        qapp.processEvents()
        scroll = panel.model.scroll
        scroll.sticky = False
        canvas = panel.canvas
        _drag(canvas, _point(canvas, 0, 0, 0), _point(canvas, 0, 0, 7))
        assert panel.save_strip is not None and scroll.sticky and not scroll.following
        if disappears:
            session.left.set_show_mic(False)
        else:
            panel.source_chips[OTHER_APP].click()
        assert panel.model.source == (None if disappears else OTHER_APP)
        assert panel.save_strip is None
        assert scroll.following and not scroll.sticky


@pytest.mark.parametrize("with_editor", [True, False])
def test_side_panel_pill_drag_save_and_adjust(
    qapp: QApplication, with_editor: bool
) -> None:
    sid = "panel"
    rows = _sample_session_lines(sid)[:3]
    with (
        closing(_MemoryLearning()) as learner,
        closing(_live_history(sid, rows)) as history,
        _caption_hosts(learner) as (windows, transcripts),
    ):
        windows.set_captioned([("app", APP)])
        for row in rows:
            update = _make_caption_update(
                f"c-{row.number}", row.original, row.translation
            )
            windows.apply(update)
            transcripts.apply(update)
        win = windows.windows["app"]
        win.resize(800, 810)
        panel = _open_side_panel(qapp, win)
        if not with_editor:
            panel.canvas.editing = None
        panel.setFixedWidth(340)
        panel.recordings = history
        panel.canvas.line_for = lambda cid: LineRef(
            sid, int(parent_caption_id(str(cid))[2:])
        )
        panel.select_tab("transcript")
        strip = _exercise_strip(panel, panel.canvas)
        assert not panel.model.scroll.following
        _edit_and_undo(strip, panel, sid)
        QTest.mouseClick(strip.save_button, Qt.MouseButton.LeftButton)
        qapp.processEvents()
        (saved,) = learner.vocabulary.sentences
        assert len(saved.parts) == 3 and saved.clip_end_ms == 4100
        assert panel.save_strip is None and panel.model.scroll.following
        assert panel.tabs["saved"].text() == "Saved (1)"
        assert all(panel.canvas.is_bookmarked(line) for line in panel.model.all_lines)
        _select_saved_tab(qapp, panel)
        assert len(panel.saved_cards) == 1
        adjust = panel.findChild(QPushButton, "side_panel.saved_card.adjust")
        assert adjust is not None
        adjust.click()
        _adjust(panel, saved.id)
        (updated,) = learner.vocabulary.sentences
        assert updated.id == saved.id and updated.clip_end_ms == 4500
        again = panel.saved_cards[0].adjust_button
        assert again is not None
        again.click()
        assert panel.save_strip is not None
        panel.tabs["transcript"].click()
        assert panel.save_strip is None and panel.model.scroll.following


def _adjust(host: SidePanel | SessionPage, sentence_id: str) -> None:
    strip = host.save_strip
    assert strip is not None and strip.state.editing_sentence_id == sentence_id
    assert strip.state.end_word.text == "my"
    QTest.keyClick(strip, Qt.Key.Key_Right, Qt.KeyboardModifier.ShiftModifier)
    QTest.keyClick(strip, Qt.Key.Key_Return)
    QApplication.processEvents()
    assert host.save_strip is None


def test_history_pill_drag_edit_undo_save_and_adjust(qapp: QApplication) -> None:
    sid = "archived"
    rows = _sample_session_lines(sid)[:3]
    with (
        closing(_MemoryLearning()) as learner,
        closing(_live_history(sid, rows)) as history,
        closing(
            SessionPage(
                history,
                _session_header(sid),
                learner=learner,  # type: ignore[arg-type]
                zone=QTimeZone(b"UTC"),
            )
        ) as page,
    ):
        page.resize(980, 780)
        page.show()
        strip = _exercise_strip(page, page.transcript)
        _edit_and_undo(strip, page, sid)
        QTest.keyClick(strip, Qt.Key.Key_Return)
        qapp.processEvents()
        (saved,) = learner.vocabulary.sentences
        assert saved.clip_end_ms == 4100 and len(saved.parts) == 3
        assert page.saved.count() == 1 and "1" in page.saved_tab.text()
        assert all(
            page.transcript.is_bookmarked(line) for line in page.transcript.lines
        )
        page.transcript.setCurrentRow(2)
        assert page.adjust_line.isVisible()
        page.adjust_line.click()
        _adjust(page, saved.id)
        (updated,) = learner.vocabulary.sentences
        assert updated.id == saved.id and updated.clip_end_ms == 4500
        assert page.saved.count() == 1 and "my ex." in page.saved.item(0).text()
        page.adjust_line.click()
        assert page.save_strip is not None
        page.hide()
        assert page.save_strip is None


@pytest.mark.parametrize("backwards", [False, True])
def test_grouped_history_saves_anchor_session(
    qapp: QApplication, backwards: bool
) -> None:
    a = _session_header("a")
    b = replace(_session_header("b"), source_id="other")
    with (
        closing(_MemoryLearning()) as learner,
        closing(_live_history(a.id, _sample_session_lines(a.id)[:3])) as history,
    ):
        history.add_lines(
            b,
            [
                replace(
                    row, source_id=b.source_id, original="Other voice.", words_json=""
                )
                for row in _sample_session_lines(b.id)[:2]
            ],
        )
        group = GroupTranscript(history, [a, b], {"a": "Video", "b": "Other"})
        with closing(
            SessionPage(
                history,
                a,
                group=group,
                learner=learner,  # type: ignore[arg-type]
                zone=QTimeZone(b"UTC"),
            )
        ) as page:
            page.resize(980, 900)
            page.show()
            qapp.processEvents()
            canvas = page.transcript
            assert [row.session_id for row in page._nav.lines] == [
                "a",
                "b",
                "a",
                "b",
                "a",
            ]
            if backwards:
                _drag(canvas, _point(canvas, 2, 0, 12), _point(canvas, 1, 0, 2))
            else:
                _drag(canvas, _point(canvas, 0, 0, 6), _point(canvas, 1, 0, 5))
            strip = page.save_strip
            assert strip is not None
            assert strip.state.selected_original() == (
                "Yesterday at" if backwards else "listen up."
            )
            strip.next_line_button.click()
            strip.save_button.click()
            qapp.processEvents()
            (saved,) = learner.vocabulary.sentences
            first = 2 if backwards else 1
            assert (
                saved.session_id,
                saved.line_number,
                saved.start_line_id,
                saved.end_line_id,
            ) == ("a", first, str(first), str(first + 1))
            expected = (
                "Yesterday at a cafe by chance I ran into my ex."
                if backwards
                else "listen up. Yesterday at a cafe by chance"
            )
            assert saved.original == expected
            assert [canvas.is_bookmarked(line) for line in canvas.lines] == [
                not backwards,
                False,
                True,
                False,
                backwards,
            ]
            canvas.setCurrentRow(2)
            assert page.adjust_line.isVisible()
            page.adjust_line.click()
            assert page.save_strip is not None
            assert page.save_strip.state.editing_sentence_id == saved.id
            assert page.save_strip.state.selected_original() == expected
            page.save_strip.deleteLater()
            qapp.sendPostedEvents(None, QEvent.Type.DeferredDelete)
            page.hide()
            assert page._save_strip_host.isHidden()


@pytest.mark.parametrize("end", ["1", "99"])
def test_invalid_history_bounds_do_not_bookmark_other_lines(
    qapp: QApplication, end: str
) -> None:
    header = _session_header("a")
    with (
        closing(_MemoryLearning()) as learner,
        closing(_live_history(header.id, _sample_session_lines(header.id))) as history,
    ):
        learner.vocabulary.save_sentence(
            (SentencePart("Sample", ""),),
            "Sample",
            "",
            "en",
            session_id=header.id,
            line_number=2,
            start_line_id="2",
            end_line_id=end,
            spoken_language="en",
            start_word_index=0,
            end_word_index=0,
        )
        group = GroupTranscript(history, [header], {"a": "Video"})
        with closing(
            SessionPage(
                history,
                header,
                group=group,
                saved_sentences=learner.vocabulary.sentences,
                learner=learner,  # type: ignore[arg-type]
                zone=QTimeZone(b"UTC"),
            )
        ) as page:
            page.show()
            qapp.processEvents()
            assert page.saved.count() == 1
            # The saved sentence still marks its own starting row.
            assert [
                line.key
                for line in page.transcript.lines
                if page.transcript.is_bookmarked(line)
            ] == [1]
            assert not page._nav.bookmarked_rows
