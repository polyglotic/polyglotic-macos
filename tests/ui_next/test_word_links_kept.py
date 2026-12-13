"""Word links stay visible across close-language flips, size changes, resizes,
and settled live-to-finished transitions (polyglotic-hq 2878)."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
import shiboken6
from PySide6.QtGui import QImage
from PySide6.QtWidgets import QApplication, QWidget
from tests.lexicon.sample import FakeDictionaryFile
from tests.ui.fakes import chinese_tools

from polyglotic_desktop.core.learning.levels import LinkChoice
from polyglotic_desktop.core.lexicon.basic import BasicDictionary
from polyglotic_desktop.core.lexicon.readings import Reading
from polyglotic_desktop.core.listening.captions import (
    CaptionKind,
    CaptionUpdate,
    Clause,
    Language,
    WordLink,
)
from polyglotic_desktop.core.listening.display import (
    JapaneseReading,
    LinkDetail,
    RowKind,
    WordLinks,
)
from polyglotic_desktop.core.listening.sources import SourceId, SourceLabel
from polyglotic_desktop.core.listening.timing import CaptionId
from polyglotic_desktop.ports.dictionary import EntryRecord
from polyglotic_desktop.ports.word_split import SplitWord
from polyglotic_desktop.ui.learning import LearningTools
from polyglotic_desktop.ui_next import caption_layout
from polyglotic_desktop.ui_next.caption_layout import LINK_MARK, LaidLine
from polyglotic_desktop.ui_next.caption_window import CaptionWindow
from polyglotic_desktop.ui_next.views.arrivals import Arrival
from polyglotic_desktop.ui_next.views.caption_window import CaptionLook, WindowChoices
from polyglotic_desktop.ui_next.views.placement import Rect

APP = SourceId("app:demo")
EN = Language("en")
ID = Language("id")
MS = Language("ms")
JA = Language("ja")

MADE: list[QWidget] = []


@pytest.fixture(autouse=True)
def _cleanup() -> Iterator[None]:
    yield
    while MADE:
        widget = MADE.pop()
        if shiboken6.isValid(widget):
            widget.close()
            shiboken6.delete(widget)


class _SimpleSpaceSplit:
    def words(self, text: str) -> list[SplitWord]:
        out: list[SplitWord] = []
        i = 0
        while i < len(text):
            if text[i].isalpha():
                start = i
                while i < len(text) and text[i].isalpha():
                    i += 1
                word = text[start:i]
                out.append(SplitWord(start, i, (word.lower(),)))
            else:
                i += 1
        return out


def _indonesian_clause(*, minor_only: bool = False) -> Clause:
    if minor_only:
        return Clause(
            "Saya dan dia di sini",
            {EN: "I and he are here"},
            {
                EN: (
                    WordLink((0, 4), (0, 1), key=False, confidence=0.95),
                    WordLink((5, 8), (2, 5), key=False, confidence=0.95),
                    WordLink((9, 12), (6, 8), key=False, confidence=0.95),
                    WordLink((13, 20), (13, 17), key=False, confidence=0.95),
                )
            },
        )
    return Clause(
        "Saya pergi ke pasar",
        {EN: "I go to the market"},
        {
            EN: (
                WordLink((0, 4), (0, 1), key=False, confidence=0.95),
                WordLink((5, 10), (2, 4), key=True, confidence=0.95),
                WordLink((11, 13), (5, 7), key=False, confidence=0.90),
                WordLink((14, 19), (12, 18), key=True, confidence=0.98),
            )
        },
    )


def _window(
    qapp: QApplication,
    *,
    look: CaptionLook | None = None,
    choices: WindowChoices | None = None,
    language_sizes: dict[Language, float] | None = None,
    learner: LearningTools | None = None,
    width: int = 860,
    height: int = 440,
) -> CaptionWindow:
    window = CaptionWindow(
        "demo",
        APP,
        choices or WindowChoices(translate_into="en"),
        SourceLabel("Demo", "#7c9cff"),
        look=look
        or CaptionLook(
            word_links=WordLinks.ARROWS,
            link_detail=LinkDetail.MOST,
            word_link_coverage=LinkChoice.EVERY,
            arrival=Arrival.STEP,
        ),
        learner=learner,
        areas=lambda: [Rect(0, 0, 1920, 1080)],
    )
    MADE.append(window)
    window.always_shown = True
    if language_sizes is not None:
        window.set_language_sizes(language_sizes)
    window.resize(width, height)
    window.show()
    qapp.processEvents()
    return window


def _paint_settled(window: CaptionWindow, now: list[float]) -> QImage:
    """Paint once to register link fades, then advance past LINK_FADE_SEC and grab."""
    window.clock = lambda: now[0]
    window.canvas.repaint()
    now[0] += 1.0
    window.canvas.repaint()
    return window.canvas.grab().toImage()


def _arrow_pixels_in_gap(
    image: QImage, laid: LaidLine, top_y: float, clause: int = 0
) -> int:
    """Count bright arrow pixels strictly inside the vertical gap between
    `clause`'s original row (including any reading below it) and its translation."""
    orig = next(
        r
        for r in laid.rows
        if r.row.clause == clause and r.row.kind is RowKind.ORIGINAL
    )
    trans = next(
        r
        for r in laid.rows
        if r.row.clause == clause and r.row.kind is RowKind.TRANSLATION
    )
    orig_line = orig.layout.lineAt(orig.layout.lineCount() - 1)
    trans_line = trans.layout.lineAt(0)
    y_start = top_y + orig.top + orig_line.y() + orig_line.height() + orig.below_band
    y_end = top_y + trans.top + trans_line.y() - trans.band
    margin = max(2.0, (y_end - y_start) * 0.25)
    lo = max(0, int(y_start + margin))
    hi = min(image.height(), int(y_end - margin))
    assert hi > lo, (y_start, y_end)
    return sum(
        1
        for y in range(lo, hi)
        for x in range(image.width())
        if image.pixelColor(x, y).lightness() > 60
    )


def test_malay_flip_keeps_indonesian_size_and_arrow_links_on_screen(
    qapp: QApplication,
) -> None:
    """A caption mislabelled `ms` mid-session in an Indonesian stream keeps
    Indonesian's text size and draws its word-link arrows."""
    window = _window(
        qapp,
        choices=WindowChoices(translate_into="en", text_size=1.8, translation_size=1.5),
        language_sizes={ID: 1.8, EN: 1.5},
    )
    for n, lang in enumerate((ID, MS, ID), start=1):
        window.view.apply(
            CaptionUpdate(
                CaptionId(f"id-ms-{n}"),
                APP,
                CaptionKind.FINISHED,
                (_indonesian_clause(),),
                lang,
                (lang,),
            )
        )
        window.apply_changed(True)

    image = _paint_settled(window, [10.0])
    by_lang = {line.heard[0]: (laid, rect) for line, laid, rect in window.canvas.placed}
    assert {ID, MS} <= set(by_lang)
    id_laid, id_rect = by_lang[ID]
    ms_laid, ms_rect = by_lang[MS]
    id_px = next(
        r.layout.font().pixelSize()
        for r in id_laid.rows
        if r.row.kind is RowKind.ORIGINAL
    )
    ms_px = next(
        r.layout.font().pixelSize()
        for r in ms_laid.rows
        if r.row.kind is RowKind.ORIGINAL
    )
    assert ms_px == id_px
    assert _arrow_pixels_in_gap(image, id_laid, id_rect.top()) > 40
    assert _arrow_pixels_in_gap(image, ms_laid, ms_rect.top()) > 40


def test_malay_flip_keeps_minor_word_links_when_indonesian_pack_is_loaded(
    qapp: QApplication,
) -> None:
    """Under `past what I know`, an `ms`-labelled caption uses the loaded `id`
    pack instead of falling back to key-links-only and dropping minor links."""
    base = chinese_tools()
    id_dict = BasicDictionary(
        FakeDictionaryFile(
            [EntryRecord("wiktid:pasar", "pasar", "", "", ("market",), 5000)],
            {"pasar": ["wiktid:pasar"]},
        ),
        _SimpleSpaceSplit(),
        "id",
    )
    tools = LearningTools(base.vocabulary, base.dictionary, basic={"id": id_dict})
    window = _window(
        qapp,
        look=CaptionLook(
            word_links=WordLinks.ARROWS,
            link_detail=LinkDetail.MOST,
            word_link_coverage=LinkChoice.PAST_KNOWN,
            arrival=Arrival.STEP,
        ),
        learner=tools,
    )
    for n, lang in enumerate((ID, MS), start=1):
        window.view.apply(
            CaptionUpdate(
                CaptionId(f"minor-{n}"),
                APP,
                CaptionKind.FINISHED,
                (_indonesian_clause(minor_only=True),),
                lang,
                (lang,),
            )
        )
        window.apply_changed(True)

    image = _paint_settled(window, [10.0])
    assert len(window.canvas.placed) == 2
    for line, laid, rect in window.canvas.placed:
        link_marks = [
            mark for mark in window.marks(line, 0) if mark[2].hasProperty(LINK_MARK)
        ]
        assert len(link_marks) == 4, line.heard
        assert _arrow_pixels_in_gap(image, laid, rect.top()) > 40, line.heard


def test_arrows_survive_language_size_changes_and_window_resize(
    qapp: QApplication,
) -> None:
    """Changing per-language sizes (zooming out 2.0 -> 1.0, shrinking to 0.6)
    and resizing the window keep every arrow visible without stale pinning."""
    window = _window(qapp, language_sizes={ID: 2.0, EN: 2.0}, width=900, height=520)
    for n in range(1, 3):
        window.view.apply(
            CaptionUpdate(
                CaptionId(f"sz-{n}"),
                APP,
                CaptionKind.FINISHED,
                (_indonesian_clause(),),
                ID,
                (ID,),
            )
        )
        window.apply_changed(True)

    clock = [10.0]
    image = _paint_settled(window, clock)
    for _, laid, rect in window.canvas.placed:
        assert _arrow_pixels_in_gap(image, laid, rect.top()) > 40

    # Zoom out via per-language sizes: must clear stale _pinned ceilings and keep arrows.
    window.set_language_sizes({ID: 1.0, EN: 1.0})
    image = _paint_settled(window, clock)
    for _, laid, rect in window.canvas.placed:
        orig = next(r for r in laid.rows if r.row.kind is RowKind.ORIGINAL)
        trans = next(r for r in laid.rows if r.row.kind is RowKind.TRANSLATION)
        gap = trans.top - (orig.top + orig.layout.boundingRect().height())
        assert gap < 30.0  # not pinned apart from the 2.0x layout
        assert _arrow_pixels_in_gap(image, laid, rect.top()) > 40

    # Shrink spoken language below view.text_size (0.6 vs 1.0): arrows still drawn.
    window.set_language_sizes({ID: 0.6, EN: 1.0})
    image = _paint_settled(window, clock)
    for _, laid, rect in window.canvas.placed:
        assert _arrow_pixels_in_gap(image, laid, rect.top()) > 20

    # Resize narrow -> wide: arrows survive and re-lay out cleanly.
    for width in (480, 960):
        window.resize(width, 520)
        qapp.processEvents()
        image = _paint_settled(window, clock)
        for _, laid, rect in window.canvas.placed:
            assert _arrow_pixels_in_gap(image, laid, rect.top()) > 20


def test_rows_are_spaced_for_their_language_s_size_not_the_window_s_old_one(
    qapp: QApplication,
) -> None:
    """With a size per language, the window's single text size from before
    (`choices.text_size`, which the size controls no longer change) sizes
    none of a line's text, so it doesn't space its rows either: an original
    and its translation stand as far apart at an old size of 1.0 as of 2.0,
    with their arrows between them."""
    gaps = []
    for old in (1.0, 2.0):
        window = _window(
            qapp,
            choices=WindowChoices(
                translate_into="en", text_size=old, translation_size=old
            ),
            language_sizes={ID: 1.0, EN: 1.0},
        )
        window.view.apply(
            CaptionUpdate(
                CaptionId(f"old-size-{old}"),
                APP,
                CaptionKind.FINISHED,
                (_indonesian_clause(),),
                ID,
                (ID,),
            )
        )
        window.apply_changed(True)
        image = _paint_settled(window, [10.0])
        _, laid, rect = window.canvas.placed[-1]
        orig = next(r for r in laid.rows if r.row.kind is RowKind.ORIGINAL)
        trans = next(r for r in laid.rows if r.row.kind is RowKind.TRANSLATION)
        gaps.append(trans.top - (orig.top + orig.layout.boundingRect().height()))
        assert _arrow_pixels_in_gap(image, laid, rect.top()) > 40
    assert gaps[1] == pytest.approx(gaps[0], abs=0.5), gaps


def test_arrows_survive_japanese_dual_readings(
    qapp: QApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With kana above and romaji below Japanese text (`JapaneseReading.BOTH`),
    arrows still connect each word to its translation below the romaji band,
    and start below it rather than through the romaji."""
    starts: list[float] = []
    arrow_curves = caption_layout._arrow_curves

    def record(*args: Any, **kwargs: Any) -> Any:
        curves = arrow_curves(*args, **kwargs)
        starts.extend(curve.pointAtPercent(0.0).y() for _, _, curve in curves)
        return curves

    monkeypatch.setattr(caption_layout, "_arrow_curves", record)

    def ja_readings(text: str, language: str | None) -> list[Reading]:
        if language != "ja":
            return []
        return [
            Reading(0, 2, "きょう", below=False),
            Reading(0, 2, "kyou", below=True),
            Reading(3, 5, "てんき", below=False),
            Reading(3, 5, "tenki", below=True),
        ]

    window = _window(
        qapp,
        look=CaptionLook(
            word_links=WordLinks.ARROWS,
            link_detail=LinkDetail.MOST,
            word_link_coverage=LinkChoice.EVERY,
            reading_lines=("ja",),
            japanese_reading=JapaneseReading.BOTH,
            arrival=Arrival.STEP,
        ),
    )
    window._readings = lambda *_args: ja_readings
    window.canvas.engine = window._engine(window._style())
    clause = Clause(
        "今日は天気",
        {EN: "Today is weather"},
        {
            EN: (
                WordLink((0, 2), (0, 5), True, 0.95),
                WordLink((3, 5), (9, 16), True, 0.95),
            )
        },
    )
    window.view.apply(
        CaptionUpdate(
            CaptionId("ja-both"), APP, CaptionKind.FINISHED, (clause,), JA, (JA,)
        )
    )
    window.apply_changed(True)

    image = _paint_settled(window, [10.0])
    _, laid, rect = window.canvas.placed[-1]
    orig = next(r for r in laid.rows if r.row.kind is RowKind.ORIGINAL)
    assert orig.below and orig.below_band > 0.0
    assert _arrow_pixels_in_gap(image, laid, rect.top()) > 20
    line = orig.layout.lineAt(orig.layout.lineCount() - 1)
    romaji_bottom = orig.top + line.y() + line.height() + orig.below_band
    assert starts and min(starts) >= romaji_bottom, (starts, romaji_bottom)


def test_settled_live_clause_keeps_word_links_when_finished_caption_refines_text(
    qapp: QApplication,
) -> None:
    """An earlier clause settled with a linkless live translation still gets
    word links when the finished caption arrives with refined punctuation and
    phrasing, while keeping its settled text stable."""
    t0 = datetime(2026, 12, 10, 12, 0, 0, tzinfo=UTC)
    history_clock = [t0]
    window = _window(qapp)
    window.view._history._clock = lambda: history_clock[0]

    window.view.apply(
        CaptionUpdate(
            CaptionId("live-fin-1"),
            APP,
            CaptionKind.LIVE,
            (
                Clause("Saya pergi ke pasar", {EN: "I go to market"}, {}),
                Clause("untuk membeli buah", {EN: "to buy fruit"}, {}),
            ),
            ID,
            (ID,),
        )
    )
    window.apply_changed(True)

    history_clock[0] = t0 + timedelta(seconds=2.0)
    window.view.apply(
        CaptionUpdate(
            CaptionId("live-fin-1"),
            APP,
            CaptionKind.FINISHED,
            (
                Clause(
                    "Saya pergi ke pasar.",
                    {EN: "I am going to the market."},
                    {
                        EN: (
                            WordLink((0, 4), (0, 1), False, 0.95),
                            WordLink((5, 10), (5, 10), True, 0.95),
                            WordLink((14, 19), (18, 24), True, 0.98),
                        )
                    },
                ),
                Clause(
                    "untuk membeli buah.",
                    {EN: "to buy fruit."},
                    {
                        EN: (
                            WordLink((6, 13), (3, 6), True, 0.95),
                            WordLink((14, 18), (7, 12), True, 0.95),
                        )
                    },
                ),
            ),
            ID,
            (ID,),
        )
    )
    window.apply_changed(False)

    image = _paint_settled(window, [10.0])
    line, laid, rect = window.canvas.placed[-1]
    c0_orig = next(r for r in line.rows if r.clause == 0 and r.kind is RowKind.ORIGINAL)
    c0_trans = next(
        r for r in line.rows if r.clause == 0 and r.kind is RowKind.TRANSLATION
    )
    # Settled text stayed unchanged while matching word links were attached.
    assert c0_orig.text == "Saya pergi ke pasar"
    assert c0_trans.text == "I go to market"
    assert len(c0_orig.links) == 2  # "Saya"->"I" and "pasar"->"market"
    assert _arrow_pixels_in_gap(image, laid, rect.top(), clause=0) > 20
    assert _arrow_pixels_in_gap(image, laid, rect.top(), clause=1) > 20
