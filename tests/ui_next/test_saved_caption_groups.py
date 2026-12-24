"""Adjacent captions saved as the same sentence merge visually."""

from collections.abc import Iterator
from typing import Any

import pytest
from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QImage, QPainter
from PySide6.QtWidgets import QApplication
from tests.ui_next.test_caption_window import window_of
from tests.ui_next.test_transcript_window import DISCORD, made_up

from polyglotic_desktop.core.learning.sentences import SentenceId
from polyglotic_desktop.ui_next.caption import interactions, panel_paint
from polyglotic_desktop.ui_next.caption_window import CaptionWindow
from polyglotic_desktop.ui_next.kit.glyphs import Glyph
from polyglotic_desktop.ui_next.render import caption_paint
from polyglotic_desktop.ui_next.render.caption_paint import (
    same_saved_sentence,
    saved_block_runs,
)
from polyglotic_desktop.ui_next.transcript_window import TranscriptWindow
from polyglotic_desktop.ui_next.views.sentences import SavedLines, saved_key
from polyglotic_desktop.ui_next.views.transcript import TranscriptChoices


def _caption_lines(window: CaptionWindow) -> tuple[Any, ...]:
    return tuple(window.view.lines)


def _fake_vocab() -> Any:
    return object()


def test_saved_block_runs_merges_only_contiguous_same_vocab_and_sentence(
    qapp: QApplication,
) -> None:
    window = window_of(qapp, captions=4)
    try:
        l1, l2, l3, l4 = _caption_lines(window)
        vocab_a = _fake_vocab()
        vocab_b = _fake_vocab()
        sid_1 = SentenceId("s1")
        sid_2 = SentenceId("s2")
        blocks = [
            (l1, QRectF(10, 10, 200, 30)),
            (l2, QRectF(10, 48, 200, 30)),
            (l3, QRectF(10, 86, 200, 30)),
            (l4, QRectF(10, 124, 200, 30)),
        ]

        # Three consecutive captions in the same (vocab, SentenceId) merge.
        saved: SavedLines = {
            saved_key(l1): (vocab_a, sid_1),
            saved_key(l2): (vocab_a, sid_1),
            saved_key(l3): (vocab_a, sid_1),
            saved_key(l4): (vocab_a, sid_2),
        }
        assert same_saved_sentence(saved, l1, l2)
        assert not same_saved_sentence(saved, l3, l4)
        runs = saved_block_runs(blocks, saved)
        assert runs == [QRectF(10, 10, 200, 106), QRectF(10, 124, 200, 30)]

        # Same SentenceId in two different vocabularies never merges.
        cross_lang: SavedLines = {
            saved_key(l1): (vocab_a, sid_1),
            saved_key(l2): (vocab_b, sid_1),
        }
        assert not same_saved_sentence(cross_lang, l1, l2)
        assert saved_block_runs(blocks[:2], cross_lang) == [
            QRectF(10, 10, 200, 30),
            QRectF(10, 48, 200, 30),
        ]

        # An unsaved caption breaks a run into two separate blocks.
        gapped: SavedLines = {
            saved_key(l1): (vocab_a, sid_1),
            saved_key(l3): (vocab_a, sid_1),
        }
        assert saved_block_runs(blocks[:3], gapped) == [
            QRectF(10, 10, 200, 30),
            QRectF(10, 86, 200, 30),
        ]
    finally:
        window.close()
        window.deleteLater()


def _paint_caption(
    qapp: QApplication,
    monkeypatch: pytest.MonkeyPatch,
    window: CaptionWindow,
) -> tuple[list[QRectF], list[float]]:
    tints: list[QRectF] = []
    bookmarks: list[float] = []
    real_tint = panel_paint.paint_line_tint
    real_mark = interactions.paint_saved_mark

    def record_tint(
        painter: QPainter,
        rect: QRectF,
        width: int,
        look: Any,
        bar: Any,
        *,
        saved: bool,
    ) -> None:
        if saved:
            tints.append(QRectF(rect))
        real_tint(painter, rect, width, look, bar, saved=saved)

    def record_mark(
        painter: QPainter,
        left: float,
        top: float,
        side: int,
        colour: QColor,
    ) -> None:
        bookmarks.append(top)
        real_mark(painter, left, top, side, colour)

    monkeypatch.setattr(panel_paint, "paint_line_tint", record_tint)
    monkeypatch.setattr(interactions, "paint_saved_mark", record_mark)
    window.canvas.grab()
    qapp.processEvents()
    return tints, bookmarks


def test_caption_window_merges_same_sentence_highlight_and_bookmark(
    qapp: QApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    window = window_of(qapp, captions=3)
    try:
        window.resize(900, 420)
        qapp.processEvents()
        l1, l2, l3 = _caption_lines(window)
        vocab_a = _fake_vocab()
        vocab_b = _fake_vocab()
        sid_1 = SentenceId("s1")
        sid_2 = SentenceId("s2")

        # 3 captions sharing one (vocab, SentenceId) -> 1 merged tint + 1 bookmark.
        window._saved_occurrences.clear()
        for line in (l1, l2, l3):
            window._saved_occurrences[saved_key(line)] = (vocab_a, sid_1)
        tints, bookmarks = _paint_caption(qapp, monkeypatch, window)
        assert len(tints) == 1
        assert len(bookmarks) == 1
        first_top = bookmarks[0]

        # Merged tint spans from first line top through third line bottom.
        assert len(window.canvas.placed) == 3
        first_rect = window.canvas.placed[0][2]
        last_rect = window.canvas.placed[2][2]
        assert tints[0].top() == pytest.approx(first_rect.top())
        assert tints[0].bottom() == pytest.approx(last_rect.bottom())

        # Hovering the first line hides its resting bookmark and adds no duplicate.
        window._set_hovered_line(l1.key)
        qapp.processEvents()
        assert window.line_actions.isVisible()
        hover_tints, hover_bookmarks = _paint_caption(qapp, monkeypatch, window)
        assert len(hover_tints) == 1
        assert hover_bookmarks == []
        window._set_hovered_line(None)
        qapp.processEvents()

        # Two separate SentenceIds -> 2 separate tints + 2 bookmarks.
        window._saved_occurrences.clear()
        window._saved_occurrences[saved_key(l1)] = (vocab_a, sid_1)
        window._saved_occurrences[saved_key(l2)] = (vocab_a, sid_2)
        tints, bookmarks = _paint_caption(qapp, monkeypatch, window)
        assert len(tints) == 2
        assert tints[0].bottom() < tints[1].top()
        assert len(bookmarks) == 2
        assert bookmarks[0] == pytest.approx(first_top)

        # Same SentenceId in two vocabularies -> 2 separate tints + 2 bookmarks.
        window._saved_occurrences.clear()
        window._saved_occurrences[saved_key(l1)] = (vocab_a, sid_1)
        window._saved_occurrences[saved_key(l2)] = (vocab_b, sid_1)
        tints, bookmarks = _paint_caption(qapp, monkeypatch, window)
        assert len(tints) == 2
        assert len(bookmarks) == 2
    finally:
        window.close()
        window.deleteLater()


@pytest.fixture
def transcript_win(qapp: QApplication) -> Iterator[TranscriptWindow]:
    shown = TranscriptWindow("Discord.exe", made_up(4), DISCORD, TranscriptChoices())
    shown.animate = False
    shown.resize(900, 600)
    shown.show()
    qapp.processEvents()
    yield shown
    shown.close()


def _paint_transcript(
    qapp: QApplication,
    monkeypatch: pytest.MonkeyPatch,
    window: TranscriptWindow,
) -> list[float]:
    # Stage the current frame once so the spy records exactly one paint pass.
    window.list.repaint()
    qapp.processEvents()
    bookmarks: list[float] = []
    real_paint = caption_paint.paint

    def record_paint(
        painter: QPainter,
        glyph: Glyph,
        box: QRectF,
        colour: QColor,
    ) -> None:
        if glyph is Glyph.SAVE_FILLED:
            bookmarks.append(box.top())
        real_paint(painter, glyph, box, colour)

    monkeypatch.setattr(caption_paint, "paint", record_paint)
    image = QImage(window.list.size(), QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(Qt.GlobalColor.transparent)
    painter = QPainter(image)
    try:
        window.list._paint.paint_page(painter)
    finally:
        painter.end()
    return bookmarks


def test_transcript_canvas_draws_one_bookmark_per_contiguous_saved_sentence(
    qapp: QApplication,
    monkeypatch: pytest.MonkeyPatch,
    transcript_win: TranscriptWindow,
) -> None:
    l1, l2, l3, _ = transcript_win.transcript.lines
    vocab_a = _fake_vocab()
    vocab_b = _fake_vocab()
    sid_1 = SentenceId("s1")
    sid_2 = SentenceId("s2")

    # 3 consecutive captions with same (vocab, SentenceId) -> 1 bookmark on first.
    transcript_win.list._saved_occurrences = {
        saved_key(l1): (vocab_a, sid_1),
        saved_key(l2): (vocab_a, sid_1),
        saved_key(l3): (vocab_a, sid_1),
    }
    bookmarks = _paint_transcript(qapp, monkeypatch, transcript_win)
    assert len(bookmarks) == 1

    # Different SentenceIds -> 2 bookmarks.
    transcript_win.list._saved_occurrences = {
        saved_key(l1): (vocab_a, sid_1),
        saved_key(l2): (vocab_a, sid_2),
    }
    bookmarks = _paint_transcript(qapp, monkeypatch, transcript_win)
    assert len(bookmarks) == 2
    assert bookmarks[1] > bookmarks[0]

    # Same SentenceId in two vocabularies -> 2 bookmarks.
    transcript_win.list._saved_occurrences = {
        saved_key(l1): (vocab_a, sid_1),
        saved_key(l2): (vocab_b, sid_1),
    }
    bookmarks = _paint_transcript(qapp, monkeypatch, transcript_win)
    assert len(bookmarks) == 2
