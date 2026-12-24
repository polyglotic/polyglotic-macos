"""Mixed-language readings in the sentence list."""

from __future__ import annotations

import gc
import os
import sys
from collections import Counter
from datetime import UTC, datetime
from time import perf_counter

import pytest
from PySide6.QtCore import QEvent, Qt
from PySide6.QtGui import QColor, QFont
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication
from tests import budget_judge, linux_click
from tests.lexicon.sample import chinese_sample
from tests.ui.fakes import tools_for
from tests.ui_next.test_words import settle
from tests.ui_next.test_words_sentences import rows
from tools.pytest_budgets_not_judged import budgets_not_judged
from tools.ui_lab import reference

from polyglotic_desktop.core.learning.sentences import SentencePart
from polyglotic_desktop.core.lexicon.chinese import ChineseDictionary
from polyglotic_desktop.core.lexicon.readings import Reading
from polyglotic_desktop.perf.budgets import PAGE_SWITCH_COLD
from polyglotic_desktop.ui.learning import LearningTools
from polyglotic_desktop.ui_next import saved_sentence_readings
from polyglotic_desktop.ui_next.kit import style
from polyglotic_desktop.ui_next.render import reading_lines
from polyglotic_desktop.ui_next.saved_sentence_readings import (
    ReadingAppearance,
    ReadingSentenceLabel,
)
from polyglotic_desktop.ui_next.words_page import WordsPage

_SAMPLE_ZH = (
    (
        "一九六三年，大雁塔被列为全国重点文物保护单位。",
        "In 1963, the Giant Wild Goose Pagoda was listed as a protected site.",
    ),
    (
        "二零一三年时，作为丝绸之路长安天山廊道的路网组成部分被列入世界文化遗产。",
        "In 2013, it was inscribed as part of the Silk Roads World Heritage network.",
    ),
    (
        "我的电脑今天又卡了，而且天气很冷，我们一起去吃饭吧。",
        "My computer froze again today, and it is cold; let's eat together.",
    ),
    (
        "他们是谁？她是爱美，他是中国人，你也是美国人吗？",
        "Who are they? She is Aimei, he is Chinese, are you American too?",
    ),
    (
        "不是，我是英国人。你呢？你是哪国人？我是法国人。",
        "No, I am British. What about you? Where are you from? I am French.",
    ),
)

_SAMPLE_YUE = (
    (
        "香港語言學學會粵語拼音方案出自維基百科自由嘅百科全書。",
        "The LSHK Cantonese Romanization Scheme comes from Wikipedia.",
    ),
    (
        "此錄音根據二零一七年四月二十三日版本錄製，簡稱粵拼。",
        "This recording is based on the April 23, 2017 version, called Jyutping.",
    ),
    (
        "金鐘站係港鐵荃灣線同港島線嘅跨月台轉車站，位於香港中西區。",
        "Admiralty station is a cross-platform interchange in Central and Western.",
    ),
    (
        "呢個錄音係根據二零一六年三月十一號嘅版本錄製嘅，位於海富中心地底。",
        "This recording is from March 11, 2016, located beneath Admiralty Centre.",
    ),
    (
        "你好，我係王鐵峰，我喺香港做咗好多年嘢，今日天氣真係好舒服。",
        "Hello, I'm Wong Tit-fung, I've worked in Hong Kong for years.",
    ),
)


def _synthetic_readings(text: str, lang: str | None) -> tuple[Reading, ...]:
    zh_syls = ("yī", "jiǔ", "liù", "sān", "nián", "dà", "yàn", "tǎ", "bèi", "liè")
    yue_syls = ("hoeng¹", "gong²", "jyu⁵", "jin⁴", "hok⁶", "wui⁶", "jyut⁶", "ping³")
    syls = yue_syls if lang == "yue" else zh_syls
    found: list[Reading] = []
    idx = 0
    for pos, ch in enumerate(text):
        if "\u4e00" <= ch <= "\u9fff":
            found.append(
                Reading(pos, pos + 1, syls[idx % len(syls)], ends_word=(idx % 2 == 1))
            )
            idx += 1
    return tuple(found)


def _seed_mixed_sentences(tools: LearningTools, count: int = 40) -> None:
    for i in range(count):
        if i % 2 == 0:
            orig, trans = _SAMPLE_ZH[(i // 2) % len(_SAMPLE_ZH)]
            lang = "zh"
        else:
            orig, trans = _SAMPLE_YUE[(i // 2) % len(_SAMPLE_YUE)]
            lang = "yue"
        text = f"{orig} ({i})"
        tools.vocabulary.save_sentence(
            (SentencePart(text, trans, (), "VLC"),),
            text,
            trans,
            "en",
            spoken_language=lang,
        )


def _make_mixed_words_page(
    count: int = 40, *, shown: int = 40
) -> tuple[WordsPage, LearningTools]:
    zh_tools = tools_for(ChineseDictionary(chinese_sample()), "hsk-2025")
    _seed_mixed_sentences(zh_tools, count)
    page = WordsPage(zh_tools)
    page.sentences._readings._source = _synthetic_readings
    page.sentences._readings.enabled_languages = frozenset({"zh", "yue"})
    page.sentences.shown = shown
    page.select_tab(0)
    return page, zh_tools


def _close_widget(widget: WordsPage | ReadingSentenceLabel) -> None:
    widget.close()
    widget.deleteLater()
    QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    settle()


def test_words_sentences_40_mixed_zh_yue_layout_work_is_bounded(
    qapp: QApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Opening Words -> Sentences with 40 mixed zh/yue sentences must not trigger
    O(N^2) ruby/placement rebuilds on mount or resize."""
    counts: Counter[str] = Counter()
    ruby_by_label: Counter[int] = Counter()
    orig_ruby = reading_lines.ruby
    orig_placed = reading_lines.placed
    orig_layout_for = ReadingSentenceLabel._layout_for
    orig_layout = saved_sentence_readings.QTextLayout

    def counted_layout(*args, **kwargs):
        counts["layouts"] += 1
        return orig_layout(*args, **kwargs)

    def counted_ruby(text, readings, font, *args, **kwargs):
        counts["ruby"] += 1
        return orig_ruby(text, readings, font, *args, **kwargs)

    def counted_placed(layout, text, readings):
        counts["placed"] += 1
        return orig_placed(layout, text, readings)

    def counted_layout_for(self: ReadingSentenceLabel, width: int):
        counts["layout_for"] += 1
        ruby_by_label[id(self)] += 1
        return orig_layout_for(self, width)

    monkeypatch.setattr(reading_lines, "ruby", counted_ruby)
    monkeypatch.setattr(reading_lines, "placed", counted_placed)
    monkeypatch.setattr(ReadingSentenceLabel, "_layout_for", counted_layout_for)
    monkeypatch.setattr(saved_sentence_readings, "QTextLayout", counted_layout)

    page, _ = _make_mixed_words_page(count=40, shown=40)
    try:
        page.resize(1200, 860)
        page.show()
        settle()
        page.grab()

        rendered = rows(page)
        assert len(rendered) == 40
        # Ruby metrics are width-independent: at most 1 build per rendered card.
        assert counts["ruby"] <= len(rendered), (
            f"expected <= {len(rendered)} ruby builds on mount, got {counts['ruby']}"
        )
        # Placement (cursorToX per syllable) runs only when painting visible cards.
        assert counts["placed"] <= 20, (
            f"expected <= 20 placed builds on mount+grab, got {counts['placed']}"
        )
        # Every card settled to a real non-squished height matching its wrapped label.
        for row in rendered:
            expected_h = row.original.heightForWidth(row.original.width())
            assert row.original.height() >= expected_h
            assert row.height() >= expected_h

        # Resizing the window must reuse cached ruby metrics without rebuilding them.
        ruby_before_resize = counts["ruby"]
        counts["placed"] = 0
        page.resize(980, 860)
        settle()
        page.resize(1100, 860)
        settle()
        page.grab()

        assert counts["ruby"] == ruby_before_resize, (
            f"width resize rebuilt ruby metrics: {counts['ruby'] - ruby_before_resize}"
        )
        # Width probes and paint reflow the same formatted text for each row.
        assert counts["layouts"] == len(rendered)
        assert counts["placed"] <= 20, (
            f"expected <= 20 placed builds on resize+grab, got {counts['placed']}"
        )
        # Cached _layout_for (paint path) stays bounded across mount, resize, and grabs
        # (<= 7 after SessionRecall moved into _sentences_pane; layouts/ruby/placed unchanged).
        assert max(ruby_by_label.values(), default=0) <= 7, (
            f"excessive _layout_for calls on a single card: {max(ruby_by_label.values())}"
        )
    finally:
        _close_widget(page)


@pytest.mark.timing
def test_words_sentences_40_mixed_zh_yue_open_within_budget(
    qapp: QApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Layout for 40 mixed Mandarin and Cantonese sentences must fit the 50 ms frame
    budget."""
    label_time_s = 0.0
    orig_hfw = ReadingSentenceLabel.heightForWidth
    orig_sh = ReadingSentenceLabel.sizeHint
    orig_paint = ReadingSentenceLabel.paintEvent

    def timed_hfw(self: ReadingSentenceLabel, width: int) -> int:
        nonlocal label_time_s
        t0 = perf_counter()
        try:
            return orig_hfw(self, width)
        finally:
            label_time_s += perf_counter() - t0

    def timed_sh(self: ReadingSentenceLabel):
        nonlocal label_time_s
        t0 = perf_counter()
        try:
            return orig_sh(self)
        finally:
            label_time_s += perf_counter() - t0

    def timed_paint(self: ReadingSentenceLabel, event) -> None:
        nonlocal label_time_s
        t0 = perf_counter()
        try:
            orig_paint(self, event)
        finally:
            label_time_s += perf_counter() - t0

    monkeypatch.setattr(ReadingSentenceLabel, "heightForWidth", timed_hfw)
    monkeypatch.setattr(ReadingSentenceLabel, "sizeHint", timed_sh)
    monkeypatch.setattr(ReadingSentenceLabel, "paintEvent", timed_paint)

    page, _ = _make_mixed_words_page(count=40, shown=40)
    try:
        collecting = gc.isenabled()
        gc.disable()
        try:
            t0 = perf_counter()
            page.resize(1200, 860)
            page.show()
            settle()
            page.grab()
            total_ms = (perf_counter() - t0) * 1_000
        finally:
            if collecting:
                gc.enable()
        assert len(rows(page)) == 40
        runner = os.environ.get("RUNNER_NAME", "")
        samples: list[float] = []

        def step() -> float:
            samples.append(reference.time_step(qapp))
            return samples[-1]

        factor = linux_click.click_factor(sys.platform, runner, step)
        limit_ms = PAGE_SWITCH_COLD.ms * factor
        label_ms = label_time_s * 1_000
        if samples:
            budget_judge.NOTES.append(
                f"{datetime.now(UTC).date()} UTC {runner} reading_label {label_ms:.2f} ms "
                f"(total {total_ms:.2f} ms), steps {[round(ms, 3) for ms in samples]} ms "
                f"vs GPUbox {linux_click.REFERENCE_MS} ms, {factor:.4f}x, limit {limit_ms:.2f} ms"
            )
        if not budgets_not_judged():
            assert label_ms < limit_ms, (
                f"ReadingSentenceLabel layout took {label_ms:.1f} ms "
                f"(total open {total_ms:.1f} ms, budget {limit_ms:.0f} ms)"
            )
    finally:
        _close_widget(page)


def test_reading_sentence_label_caches_ruby_and_alternating_widths_and_invalidates(
    qapp: QApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Alternating width probes hit cache without rebuilding ruby or placed;
    text and font changes invalidate cleanly; resize reflows accurately."""
    counts: Counter[str] = Counter()
    orig_ruby = reading_lines.ruby
    orig_placed = reading_lines.placed

    def counted_ruby(text, readings, font, *args, **kwargs):
        counts["ruby"] += 1
        return orig_ruby(text, readings, font, *args, **kwargs)

    def counted_placed(layout, text, readings):
        counts["placed"] += 1
        return orig_placed(layout, text, readings)

    monkeypatch.setattr(reading_lines, "ruby", counted_ruby)
    monkeypatch.setattr(reading_lines, "placed", counted_placed)

    text = _SAMPLE_YUE[0][0]
    readings = _synthetic_readings(text, "yue")
    lbl = ReadingSentenceLabel(text, readings)
    try:
        font = lbl.font()
        font.setPixelSize(style.px(16))
        lbl.setFont(font)

        # Alternating layout probes (mimicking QScrollArea/QHBoxLayout passes)
        h_wide = lbl.heightForWidth(880)
        h_alt = lbl.heightForWidth(875)
        for _ in range(10):
            assert lbl.heightForWidth(880) == h_wide
            assert lbl.heightForWidth(875) == h_alt
        assert lbl.heightForWidth(-6) == lbl.minimumSizeHint().height()
        _ = lbl.sizeHint()

        assert counts["ruby"] == 1
        assert counts["placed"] == 0

        # Narrow width must wrap taller than wide width
        h_narrow = lbl.heightForWidth(220)
        assert h_narrow > h_wide
        assert counts["ruby"] == 1
        assert counts["placed"] == 0

        # Painting computes placed once and reuses it across repeated paints
        lbl.resize(880, h_wide)
        lbl.show()
        settle()
        lbl.grab()
        assert counts["placed"] == 1
        lbl.grab()
        assert counts["placed"] == 1

        # Resizing to narrow width reflows height and updates placed on paint
        lbl.resize(220, h_narrow)
        settle()
        assert lbl.heightForWidth(220) == h_narrow
        lbl.grab()
        assert counts["ruby"] == 1
        assert counts["placed"] == 2

        # Font change invalidates ruby cache
        bigger = QFont(font)
        bigger.setPixelSize(style.px(24))
        lbl.setFont(bigger)
        assert lbl.heightForWidth(880) > h_wide
        assert counts["ruby"] == 2

        # Text change invalidates ruby cache
        lbl.setText(f"{text}。")
        _ = lbl.heightForWidth(880)
        assert counts["ruby"] == 3
    finally:
        _close_widget(lbl)


def test_reading_sentence_label_reuses_non_wrapping_width_intervals(
    qapp: QApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Widths between ceil(widest)+1 and a measured width reuse the layout
    without rebuilding, while narrower widths still reflow accurately."""
    builds: list[int] = []
    orig_build = ReadingSentenceLabel._build_layout

    def counted_build(self: ReadingSentenceLabel, width: int):
        builds.append(width)
        return orig_build(self, width)

    monkeypatch.setattr(ReadingSentenceLabel, "_build_layout", counted_build)
    text = _SAMPLE_YUE[0][0]
    lbl = ReadingSentenceLabel(text, _synthetic_readings(text, "yue"))
    try:
        font = lbl.font()
        font.setPixelSize(style.px(16))
        lbl.setFont(font)

        h_wide = lbl.heightForWidth(820)
        assert builds == [820]
        lo, hi = lbl._layout_range
        assert lo <= hi
        if lo < hi:
            mid = (lo + hi) // 2
            assert lbl.heightForWidth(lo) == h_wide
            assert lbl.heightForWidth(mid) == h_wide
            assert builds == [820]
        # A width strictly below the widest line must rebuild and wrap taller.
        narrow = max(80, lo - 40)
        h_narrow = lbl.heightForWidth(narrow)
        assert builds[-1] == narrow
        assert h_narrow >= h_wide
        # Follow-up heightForWidth(sizeHint().width()) must reuse the cached layout.
        builds.clear()
        hint = lbl.sizeHint()
        assert len(builds) == 1
        assert lbl.heightForWidth(hint.width()) == hint.height()
        assert len(builds) == 1
    finally:
        _close_widget(lbl)


def test_reading_sentence_label_size_hint_uses_resized_ancestor_width(
    qapp: QApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Before the label itself is resized, sizeHint() probes at the nearest
    resized ancestor's width so follow-up heightForWidth() avoids rebuilding."""
    from PySide6.QtWidgets import QWidget

    builds: list[int] = []
    orig_build = ReadingSentenceLabel._build_layout

    def counted_build(self: ReadingSentenceLabel, width: int):
        builds.append(width)
        return orig_build(self, width)

    monkeypatch.setattr(ReadingSentenceLabel, "_build_layout", counted_build)
    parent = QWidget()
    parent.resize(1100, 400)
    text = _SAMPLE_YUE[0][0]
    lbl = ReadingSentenceLabel(text, _synthetic_readings(text, "yue"), parent=parent)
    try:
        font = lbl.font()
        font.setPixelSize(style.px(16))
        lbl.setFont(font)

        hint = lbl.sizeHint()
        assert builds == [1100]
        # Any width from hint.width() upward reuses the cached single-line layout.
        assert lbl.heightForWidth(hint.width()) == hint.height()
        assert lbl.heightForWidth(hint.width() + 20) == hint.height()
        assert builds == [1100]
        # Strictly narrower widths still wrap taller and rebuild cleanly.
        assert lbl.heightForWidth(360) > hint.height()
        assert builds == [1100, 360]
    finally:
        parent.close()
        parent.deleteLater()
        QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        settle()


def test_reading_sentence_label_preserves_ruby_placement_below_marks_links_colours_and_karaoke(
    qapp: QApplication,
) -> None:
    """Caching must preserve above+below readings, stress marks, word-link
    underlines/colours, reading colourizer hooks, karaoke highlights, and selection."""
    text = "日本語テスト"
    readings = (
        Reading(0, 2, "にほん", ends_word=True),
        Reading(0, 2, "nihon", ends_word=True, below=True),
        Reading(2, 3, "ご", ends_word=True),
    )
    seen_placed: list[int] = []

    def colour_for(_text, placed, _base, _theme):
        seen_placed.append(len(placed))
        return [QColor("#38bdf8")] * len(placed)

    links = ((0, 2, QColor("#22c55e")), (2, 3, QColor("#f59e0b")))
    lbl = ReadingSentenceLabel(
        text,
        readings,
        ReadingAppearance(colour_readings=True, colour_for=colour_for),
        links=links,
        colour_words=True,
        underline_links=True,
    )
    plain_lbl = ReadingSentenceLabel(text, readings)
    mark_lbl = ReadingSentenceLabel("молоко", (Reading(5, 6, "\u0301", mark=True),))
    try:
        for each in (lbl, plain_lbl, mark_lbl):
            f = each.font()
            f.setPixelSize(style.px(16))
            each.setFont(f)

        # Plain text selection stays enabled
        assert lbl.textInteractionFlags() & Qt.TextInteractionFlag.TextSelectableByMouse

        # Underline links add vertical clearance below the line
        assert lbl.heightForWidth(320) > plain_lbl.heightForWidth(320)

        # Stress-mark-only readings do not reserve an above ruby band
        layout_m, ruby_m, above_m, below_m, _, _ = mark_lbl._layout_for(320)
        assert ruby_m is not None and ruby_m.band == 0.0
        assert len(above_m) == 1 and below_m == ()
        assert layout_m.lineCount() == 1

        # Above + below placements, span_rects_for, line_bands, colour hook, karaoke
        lbl.resize(320, lbl.heightForWidth(320))
        lbl.show()
        settle()
        _, ruby, above, below, _, _ = lbl._layout_for(320)
        assert ruby is not None and ruby.below is not None
        assert [p.text for p in above] == ["にほん", "ご"]
        assert [p.text for p in below] == ["nihon"]
        assert all(p.y < lbl.line_bands()[0][0] for p in above)
        assert all(p.y > lbl.line_bands()[0][1] for p in below)
        assert lbl.span_rects_for(0, 2)

        before_karaoke = lbl.grab().toImage()
        assert seen_placed and lbl.reading_colours_used == (QColor("#38bdf8"),) * 2

        lbl.set_spoken_span((0, 2))
        assert lbl.spoken_span == (0, 2)
        after_karaoke = lbl.grab().toImage()
        assert before_karaoke != after_karaoke
    finally:
        for each in (lbl, plain_lbl, mark_lbl):
            _close_widget(each)


def test_saved_sentences_filter_and_show_more_keep_full_row_heights_and_keyboard_focus(
    qapp: QApplication,
) -> None:
    """Batching list reconciliation must keep full row heights across spoken
    filters and Show more, and preserve keyboard focus on delete/undo."""
    page, _ = _make_mixed_words_page(count=40, shown=20)
    try:
        page.resize(1200, 860)
        page.show()
        page.activateWindow()
        settle()
        assert len(rows(page)) == 20

        # Filter to Cantonese, then Mandarin, then expand to all 40 sentences
        spoken = page.sentences.spoken
        spoken.showPopup()
        spoken.hidePopup()
        for code, expected_count in (("yue", 20), ("zh", 20)):
            idx = spoken.findData(code)
            assert idx > 0
            spoken.setCurrentIndex(idx)
            settle()
            current_rows = rows(page)
            assert len(current_rows) == expected_count
            for row in (current_rows[0], current_rows[-1]):
                need = row.original.heightForWidth(row.original.width())
                assert row.height() >= need

        page.sentences.shown = 40
        spoken.setCurrentIndex(0)
        settle()
        all_rows = rows(page)
        assert len(all_rows) == 40
        for row in (all_rows[0], all_rows[-1]):
            need = row.original.heightForWidth(row.original.width())
            assert row.height() >= need, (
                f"row squished after Show more: height={row.height()} < {need}"
            )

        # Keyboard delete + Ctrl+Z undo keeps focus on the sentence list
        first_row = all_rows[0]
        first_id = first_row.sentence_id
        QTest.mouseClick(first_row.original, Qt.MouseButton.LeftButton)
        settle()
        assert first_row.selected
        QTest.keyClick(page.sentences, Qt.Key.Key_S)
        settle()
        assert len(rows(page)) == 39
        QTest.keyClick(
            page.sentences, Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier
        )
        settle()
        restored = rows(page)
        assert len(restored) == 40
        assert restored[0].sentence_id == first_id
        assert restored[0].selected
    finally:
        _close_widget(page)


def test_reading_sentence_label_supports_drag_select_and_copy(
    qapp: QApplication,
) -> None:
    """Custom-painted ReadingSentenceLabel supports drag-select, visual highlight,
    Ctrl+C copy, Select All, popup-safe focus loss, and clearing on setText."""
    from PySide6.QtCore import QPoint
    from PySide6.QtGui import QFocusEvent

    lbl = ReadingSentenceLabel(
        "日本語を学ぶ",
        (Reading(0, 2, "にほん"), Reading(2, 3, "ご")),
    )
    try:
        lbl.resize(320, lbl.heightForWidth(320))
        lbl.show()
        lbl.activateWindow()
        settle()

        # Simple click leaves no selection.
        y = sum(lbl.line_bands()[0]) / 2.0
        start_pt = QPoint(2, int(y))
        QTest.mouseClick(lbl, Qt.MouseButton.LeftButton, pos=start_pt)
        assert not lbl.hasSelectedText()
        assert lbl.selectedText() == ""

        # Drag across part of the sentence -> highlight visible and exact substring copied.
        rects = lbl.span_rects_for(0, 3)
        assert rects
        p_start = QPoint(max(0, int(rects[0].left())), int(y))
        p_end = QPoint(round(rects[-1].right()), int(y))
        before = lbl.grab().toImage()
        QTest.mousePress(lbl, Qt.MouseButton.LeftButton, pos=p_start)
        QTest.mouseMove(lbl, pos=p_end)
        QTest.mouseRelease(lbl, Qt.MouseButton.LeftButton, pos=p_end)
        settle()
        assert lbl.hasSelectedText()
        chosen = lbl.selectedText()
        assert chosen == "日本語"
        assert lbl.grab().toImage() != before

        qapp.clipboard().clear()
        QTest.keyClick(lbl, Qt.Key.Key_C, Qt.KeyboardModifier.ControlModifier)
        assert qapp.clipboard().text() == "日本語"

        # Popup menu focus loss preserves selection; normal focus loss clears it.
        qapp.sendEvent(
            lbl, QFocusEvent(QEvent.Type.FocusOut, Qt.FocusReason.PopupFocusReason)
        )
        assert lbl.hasSelectedText()
        qapp.sendEvent(
            lbl, QFocusEvent(QEvent.Type.FocusOut, Qt.FocusReason.OtherFocusReason)
        )
        assert not lbl.hasSelectedText()

        # Ctrl+A selects all; setText clears selection.
        QTest.keyClick(lbl, Qt.Key.Key_A, Qt.KeyboardModifier.ControlModifier)
        assert lbl.selectedText() == "日本語を学ぶ"
        lbl.setText("別の文")
        assert not lbl.hasSelectedText()
    finally:
        _close_widget(lbl)


def test_leading_pinyin_has_left_pad_so_diacritics_do_not_clip(
    qapp: QApplication,
) -> None:
    from polyglotic_desktop.ui_next.kit import style

    lbl = ReadingSentenceLabel("对不起", (Reading(0, 1, "duì"),))
    try:
        lbl.resize(320, lbl.heightForWidth(320))
        lbl.show()
        settle()
        layout, _ruby, above, _below, _widest, _h = lbl._layout_for(lbl.width())
        assert above
        assert layout.lineAt(0).x() >= style.px(4)
        assert above[0].x >= 0.0
    finally:
        _close_widget(lbl)
