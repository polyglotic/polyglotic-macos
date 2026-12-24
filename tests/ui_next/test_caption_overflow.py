"""Overflow on the caption paint path, at the reported window width."""

from dataclasses import replace

import pytest
from PySide6.QtCore import QPointF
from PySide6.QtGui import QTextOption
from PySide6.QtWidgets import QApplication
from tests.ui_next.hand_clock import Clock
from tests.ui_next.test_caption_window import areas
from tools.recorded_captions import APP, MIC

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
    LongLines,
    RowKind,
    WordLinks,
)
from polyglotic_desktop.core.listening.timing import CaptionId
from polyglotic_desktop.ui_next.caption_windows import CaptionWindows
from polyglotic_desktop.ui_next.render.caption_layout import char_under

JA = "山道を歩いて川沿いの橋を渡ると、街道の先は小さな町の終着駅。"
EN = "Follow the path down the hill, cross the bridge over the river and walk to the station in the little town."
TARGET = Language("en")


def readings(text: str, language: str | None) -> list[Reading]:
    pronunciations = {
        "山": ("やま", "yama"),
        "道": ("みち", "michi"),
        "川": ("かわ", "kawa"),
        "橋": ("はし", "hashi"),
        "町": ("まち", "machi"),
        "駅": ("えき", "eki"),
    }
    return (
        [
            Reading(i, i + 1, value, below=below)
            for i, char in enumerate(text)
            if char in pronunciations
            for value, below in zip(pronunciations[char], (False, True), strict=True)
        ]
        if language == "ja"
        else []
    )


@pytest.mark.parametrize("choice", LongLines)
def test_each_continuation_is_linked_and_arrives(
    qapp: QApplication,
    choice: LongLines,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    windows = CaptionWindows(None, MIC, areas)
    clock = Clock()
    monkeypatch.setattr(
        "polyglotic_desktop.ui_next.caption_window.reduced_motion", lambda: False
    )
    try:
        windows.set_captioned([("app", APP)])
        shown = windows.windows["app"]
        shown.clock = clock
        shown.set_language("en")
        monkeypatch.setattr(shown._presentation, "readings", lambda *_: readings)
        shown.set_look(
            replace(
                shown.look,
                japanese_reading=JapaneseReading.BOTH,
                reading_lines=("ja",),
                word_links=WordLinks.COLOURS,
                show_source=False,
                show_language=False,
            )
        )
        shown.set_text_size(1.4)
        shown.set_translation_size(1.4)
        shown.resize(600, 520)
        shown.set_line_choices(replace(shown.line_choices, long_lines=choice))
        update = CaptionUpdate(
            CaptionId("walk"),
            APP,
            CaptionKind.FINISHED,
            (
                Clause("山", {TARGET: "OK"}),
            ),  # The translated overflow is entirely new ink.
            Language("ja"),
        )
        shown.receive(update)
        shown.grab()
        clock.now += 3
        shown.grab()
        link = WordLink((0, len(JA)), (0, len(EN)), True, 1.0)
        shown.receive(
            replace(update, clauses=(Clause(JA, {TARGET: EN}, {TARGET: (link,)}),))
        )
        first_tops: dict[tuple[RowKind, int], float] = {}
        final_tops: dict[tuple[RowKind, int], float] = {}
        offsets: dict[int, float] = {}
        for _ in range(190):
            shown.grab()
            for _, item, box in shown.canvas.placed:
                for row in item.rows:
                    if row.start:
                        key = row.row.kind, row.start
                        top = box.y() + row.top + row.layout.lineAt(0).y()
                        first_tops.setdefault(key, top)
                        assert top <= final_tops.get(key, top) + 1 / 32
                        if choice is LongLines.GROUPED and key[0] is RowKind.ORIGINAL:
                            # The group moves together as the translation enters.
                            offset = top - box.y()
                            assert offset == pytest.approx(
                                offsets.setdefault(row.start, offset)
                            )
                        final_tops[key] = top
            clock.now += 0.016
        rows = [r for _, item, _ in shown.canvas.placed for r in item.rows]
        if choice is LongLines.GROUPED:
            ordered = sorted(
                (box.y() + row.top + row.layout.lineAt(0).y(), row.row.kind)
                for _, item, box in shown.canvas.placed
                for row in item.rows
            )
            kinds = [kind for _, kind in ordered]
            assert kinds == sorted(kinds, key=lambda kind: kind is RowKind.TRANSLATION)
        for kind, source in ((RowKind.ORIGINAL, JA), (RowKind.TRANSLATION, EN)):
            side = sorted(
                (r for r in rows if r.row.kind is kind), key=lambda r: r.start
            )
            assert len(side) > 1
            assert "".join(r.row.text for r in side) == source
            for i, row in enumerate(side):
                marked = choice is LongLines.DISPLAY_NEW_LINES and i + 1 < len(side)
                assert row.layout.lineCount() == 1
                assert row.layout.textOption().wrapMode() is QTextOption.WrapMode.NoWrap
                assert row.layout.text() == (
                    row.row.text.rstrip() + "..." if marked else row.row.text
                )
                qt = row.layout.lineAt(0)
                assert qt.naturalTextRect().right() <= shown.canvas.width() + 0.5
                assert (
                    len(row.row.links) == 1
                    and row.row.links[0].link == side[0].row.links[0].link
                )
                if kind is RowKind.ORIGINAL:
                    for band in (row.above, row.below):
                        assert band and (band[-1].text == "...") == marked, (
                            row.row.text,
                            band,
                            marked,
                        )
                if marked:
                    point = qt.naturalTextRect().center()
                    point.setX(qt.naturalTextRect().right() - 1)
                    assert char_under([(row, QPointF())], point) is None
                if i:
                    key = kind, row.start
                    assert first_tops[key] > final_tops[key] + 0.5
    finally:
        windows.close()


@pytest.mark.parametrize("english_original", [False, True], ids=["ja-en", "en-ja"])
def test_painted_pairs_follow_their_word_links(
    qapp: QApplication, english_original: bool
) -> None:
    # Uneven phrase lengths make independently wrapping the two tracks disagree.
    phrases = [
        ("駅", "the railway station"),
        ("橋", "the wooden bridge"),
        ("川", "the river"),
        ("山", "the highest mountain"),
        ("谷", "the valley"),
        ("池", "the pond"),
        ("森", "the forest"),
        ("道", "the winding path"),
        ("村", "the village"),
        ("寺", "the old temple"),
    ]
    ja = "".join(word for word, _ in phrases)
    en = " ".join(phrase for _, phrase in phrases)
    original, meaning = (en, ja) if english_original else (ja, en)
    source, target = (
        (Language("en"), Language("ja"))
        if english_original
        else (Language("ja"), Language("en"))
    )
    links = []
    for i, (_, phrase) in enumerate(phrases):
        pos = en.index(phrase)
        japanese, english = (i, i + 1), (pos, pos + len(phrase))
        a, b = (english, japanese) if english_original else (japanese, english)
        links.append(WordLink(a, b, True, 1.0))

    windows = CaptionWindows(None, MIC, areas)
    try:
        windows.set_captioned([("app", APP)])
        shown = windows.windows["app"]
        clock = Clock()
        shown.clock = clock
        shown.set_language(target)
        shown.set_look(
            replace(
                shown.look,
                show_source=False,
                show_language=False,
                word_links=WordLinks.OFF,
            )
        )
        shown.set_text_size(1.25)
        shown.set_translation_size(1.25)
        shown.resize(600, 560)
        update = CaptionUpdate(
            CaptionId("places"),
            APP,
            CaptionKind.FINISHED,
            (Clause(original, {target: meaning}, {target: tuple(links)}),),
            source,
        )
        shown.receive(replace(update, clauses=(Clause(original, {}),)))
        shown.grab()
        clock.now += 2
        shown.receive(update)
        shown.grab()
        shown.set_line_choices(
            replace(shown.line_choices, long_lines=LongLines.DISPLAY_NEW_LINES)
        )
        for _ in range(2):
            clock.now += 0.5
            shown.grab()
        rows = sorted(
            (
                (box.y() + row.top + row.layout.lineAt(0).y(), row)
                for _, item, box in shown.canvas.placed
                for row in item.rows
            ),
            key=lambda pair: pair[0],
        )
        assert len(rows) >= 4 and len(rows) % 2 == 0
        assert all(row.layout.lineCount() == 1 for _, row in rows)
        for (_, upper), (_, lower) in zip(rows[::2], rows[1::2], strict=True):
            assert (upper.row.kind, lower.row.kind) == (
                RowKind.ORIGINAL,
                RowKind.TRANSLATION,
            )
            said, translated = upper.row.text.strip(), lower.row.text.strip()
            glyphs, words = (
                (translated, said) if english_original else (said, translated)
            )
            assert " ".join(dict(phrases)[char] for char in glyphs) == words
        assert "".join(row.row.text for _, row in rows[::2]) == original
        assert "".join(row.row.text for _, row in rows[1::2]) == meaning
    finally:
        windows.close()
