"""Qt tests for ExposurePage and HomeExposureCard."""

from __future__ import annotations

from datetime import date, timedelta

from PySide6.QtWidgets import QApplication, QPushButton, QWidget

from polyglotic_desktop.core.shared import WordStatus
from polyglotic_desktop.ports.learning import StoredCoverage, StoredListening
from polyglotic_desktop.ui_next.exposure.exposure_page import (
    ExposurePage,
    _ElidedLabel,
)
from polyglotic_desktop.ui_next.exposure.home_exposure_card import HomeExposureCard
from polyglotic_desktop.ui_next.kit import controls, style
from polyglotic_desktop.ui_next.views.exposure import (
    ExposureRange,
    ExposureWordInput,
    build_exposure_view,
    build_home_exposure_pulse,
)

TODAY = date(2026, 12, 22)


def _sample_inputs() -> tuple[
    list[StoredListening], list[StoredCoverage], list[ExposureWordInput]
]:
    listening = [
        StoredListening(TODAY, "video", 3600.0),
        StoredListening(TODAY - timedelta(days=1), "podcast", 1800.0),
        StoredListening(TODAY - timedelta(days=10), "game", 1800.0),
    ]
    coverage = [
        StoredCoverage(TODAY - timedelta(days=2), known=180, deck=60, new=60),
        StoredCoverage(TODAY, known=150, deck=50, new=100),
    ]
    words = [
        ExposureWordInput(
            "new-1",
            "轨道",
            "orbit",
            heard=1,
            first_heard=TODAY,
            today_count=1,
            frequency_rank=1200,
        ),
        ExposureWordInput(
            "rise-1",
            "安排",
            "arrange",
            heard=10,
            today_count=2,
            status=WordStatus.NEW,
            frequency_rank=500,
        ),
        ExposureWordInput(
            "known-1",
            "知道",
            "know",
            heard=25,
            first_heard=TODAY - timedelta(days=12),
            status=WordStatus.KNOWN,
            frequency_rank=50,
        ),
    ]
    return listening, coverage, words


def test_exposure_page_empty_state(qapp: QApplication) -> None:
    page = ExposurePage()
    try:
        empty = build_exposure_view("zh", TODAY)
        page.set_view(empty)
        page.show()
        qapp.processEvents()
        assert page._empty_card.isVisible()
        assert not page._content.isVisible()
        assert page.milestone_bar.fraction == 0.0
        assert not page.viewport().autoFillBackground()
        body = page.widget()
        assert body is not None and not body.autoFillBackground()
        assert not page._content.autoFillBackground()
    finally:
        page.close()


def test_exposure_page_populated_signals_and_themes(qapp: QApplication) -> None:
    listening, coverage, words = _sample_inputs()
    page = ExposurePage()
    ranges: list[str] = []
    languages: list[str] = []
    saved: list[str] = []
    known: list[str] = []
    page.range_changed.connect(ranges.append)
    page.language_changed.connect(languages.append)
    page.save_requested.connect(saved.append)
    page.known_requested.connect(known.append)
    try:
        page.set_languages([("zh", "Mandarin"), ("ja", "Japanese")], "zh")
        assert not page.language_combo.isHidden()
        page.language_combo.setCurrentIndex(1)
        assert languages == ["ja"]

        view = build_exposure_view(
            "zh",
            TODAY,
            span=ExposureRange.MONTH,
            listening=listening,
            coverage=coverage,
            words=words,
            recent_topics=["Arcane S2", "Podcast Ep 4"],
        )
        page.set_view(view)
        page.resize(900, 900)
        page.show()
        qapp.processEvents()

        assert not page._empty_card.isVisible()
        assert page._content.isVisible()
        assert page._input_value.text() == "2h"
        assert page._words_value.text() == "600"
        assert page._unique_value.text() == "3"
        assert "Arcane S2" in page._topics_label.text()

        # Range switcher emits range_changed.
        page.range_buttons[ExposureRange.WEEK].click()
        assert ranges == ["7d"]

        # Save / Known buttons emit entry ids.
        save_btn = page.findChild(QPushButton, "exposure.save.new-1")
        known_btn = page.findChild(QPushButton, "exposure.known.rise-1")
        assert save_btn is not None and known_btn is not None
        save_btn.click()
        known_btn.click()
        assert saved == ["new-1"]
        assert known == ["rise-1"]

        # Heatmap, trend chart, and bars paint cleanly in both Dark and Light themes.
        original = style.current()
        try:
            for dark in (True, False):
                tokens = dict(style.MARGIN_DARK)
                if not dark:
                    tokens["SURFACE_2"] = "#e8ecf2"
                    tokens["SUCCESS"] = "#1f8a4c"
                style.use(style.Theme(tokens=tokens, dark=dark))
                grabbed = page.heatmap.grab().toImage()
                assert not grabbed.isNull()
                trend_grab = page.trend_chart.grab().toImage()
                assert not trend_grab.isNull()
                bar_grab = page.milestone_bar.grab().toImage()
                assert not bar_grab.isNull()
        finally:
            style.use(original)
    finally:
        page.close()


def test_home_exposure_card_displays_pulse_and_emits_signal(qapp: QApplication) -> None:
    listening, coverage, words = _sample_inputs()
    pulse = build_home_exposure_pulse(
        "zh", TODAY, listening=listening, coverage=coverage, words=words
    )
    card = HomeExposureCard()
    opened: list[bool] = []
    card.open_progress.connect(lambda: opened.append(True))
    try:
        card.set_pulse(pulse, language_name="Mandarin")
        card.show()
        qapp.processEvents()
        assert "Mandarin" in card._heading.text()
        assert card._time_value.text() == "1h 30m"
        assert card._words_value.text() == "600"
        assert card._new_value.text() == "+1"
        assert "3" in card._streak_label.text()
        card.open_button.click()
        assert opened == [True]
        assert card.property("homePanel") is True
        assert card.minimumSizeHint().width() <= 470
    finally:
        card.close()


def _average_luminance(image) -> float:
    total = 0.0
    count = 0
    for y in range(0, image.height(), max(1, image.height() // 12)):
        for x in range(0, image.width(), max(1, image.width() // 12)):
            color = image.pixelColor(x, y)
            total += (
                0.2126 * color.red() + 0.7152 * color.green() + 0.0722 * color.blue()
            )
            count += 1
    return total / max(1, count)


def test_exposure_dark_mode_cards_range_pills_heatmap_and_elision(
    qapp: QApplication,
) -> None:
    listening, coverage, words = _sample_inputs()
    words.append(
        ExposureWordInput(
            "long-1",
            "不可思议",
            "inconceivable, extraordinary, hard to imagine in everyday speech",
            heard=11,
            today_count=3,
            status=WordStatus.NEW,
            frequency_rank=2000,
        )
    )
    host = QWidget()
    host.setObjectName("Page")
    page = ExposurePage(host)
    page.setParent(host)
    from PySide6.QtWidgets import QVBoxLayout

    layout = QVBoxLayout(host)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.addWidget(page)

    original = style.current()
    try:
        dark_theme = style.Theme(tokens=dict(style.MARGIN_DARK), dark=True)
        style.use(dark_theme)
        host.setStyleSheet(style.stylesheet(dark_theme))

        view = build_exposure_view(
            "zh",
            TODAY,
            span=ExposureRange.MONTH,
            listening=listening,
            coverage=coverage,
            words=words,
        )
        page.set_view(view)
        # Simulate ProgressPage hiding the standalone title.
        title = page.findChild(QWidget, "exposure.title")
        assert title is not None
        title.hide()

        host.resize(900, 900)
        host.show()
        qapp.processEvents()

        # No white palette sheet from QScrollArea.setWidget().
        assert not page.viewport().autoFillBackground()
        body = page.widget()
        assert body is not None and not body.autoFillBackground()
        assert not page._content.autoFillBackground()

        # Every card preserves objectName == "Card" so #Card[wordsPanel="true"] applies.
        cards = page.findChildren(controls.Card)
        assert cards
        for card in cards:
            assert card.objectName() == "Card"
            assert card.property("wordsPanel") is True

        # Range pills stay compact even with the title hidden.
        assert page.range_switch.width() < page.width() * 0.45

        # Heatmap stretches responsively across the card instead of hugging left.
        assert page.heatmap.width() > 350

        # Long highlight meaning elides cleanly and does not collide with count/action.
        elided_labels = page.findChildren(_ElidedLabel)
        long_label = next(
            lbl for lbl in elided_labels if "inconceivable" in lbl.full_text()
        )
        assert "inconceivable" in long_label.toolTip()
        known_btn = page.findChild(QPushButton, "exposure.known.long-1")
        assert known_btn is not None
        long_right = long_label.mapTo(page, long_label.rect().topRight()).x()
        known_left = known_btn.mapTo(page, known_btn.rect().topLeft()).x()
        assert long_right < known_left
        assert body.minimumSizeHint().width() <= 900
        assert page._rising_card.minimumSizeHint().width() <= 440

        # Dark mode renders a genuinely dark surface background.
        dark_img = host.grab().toImage()
        assert _average_luminance(dark_img) < 90.0

        # Light theme stays visibly lighter.
        from dataclasses import asdict

        from polyglotic_desktop.ui.theme import MARGIN, palette

        light_theme = style.Theme(
            asdict(palette("light")), MARGIN.heading_family, dark=False
        )
        style.use(light_theme)
        host.setStyleSheet(style.stylesheet(light_theme))
        qapp.processEvents()
        light_img = host.grab().toImage()
        assert _average_luminance(light_img) > _average_luminance(dark_img) + 100.0
    finally:
        style.use(original)
        host.close()


def test_exposure_all_languages_mini_cards_emit_selection(qapp: QApplication) -> None:
    from polyglotic_desktop.ui_next.views.exposure_aggregate import (
        build_all_languages_view,
    )

    zh = build_exposure_view(
        "zh",
        TODAY,
        listening=[StoredListening(TODAY, "video", 3600.0)],
        coverage=[StoredCoverage(TODAY, known=180, deck=60, new=60)],
        words=[ExposureWordInput("z1", "电脑", heard=4, first_heard=TODAY)],
    )
    en = build_exposure_view(
        "en",
        TODAY,
        listening=[StoredListening(TODAY, "podcast", 1800.0)],
        coverage=[StoredCoverage(TODAY, known=50, deck=50, new=100)],
        words=[ExposureWordInput("e1", "run", heard=3, first_heard=TODAY)],
    )
    agg = build_all_languages_view([zh, en], TODAY)
    page = ExposurePage()
    picked: list[str] = []
    page.language_selected.connect(picked.append)
    try:
        page.set_view(agg, language_names={"zh": "Mandarin", "en": "English"})
        page.resize(900, 900)
        page.show()
        qapp.processEvents()
        assert not page._languages_box.isHidden()
        assert page._radar_box.isHidden()
        assert page._depth_card.isHidden()
        en_btn = page.findChild(QPushButton, "exposure.lang_card.en")
        assert en_btn is not None and "English" in en_btn.text()
        en_btn.click()
        assert picked == ["en"]
    finally:
        page.close()


def test_exposure_range_switch_reuses_unchanged_widgets_and_updates_in_place(
    qapp: QApplication,
) -> None:
    listening = [
        StoredListening(TODAY - timedelta(days=20), "video", 3600.0),
        StoredListening(TODAY - timedelta(days=2), "stream", 1800.0),
        StoredListening(TODAY, "podcast", 900.0),
    ]
    coverage = [
        StoredCoverage(TODAY - timedelta(days=20), known=50, deck=50, new=100),
        StoredCoverage(TODAY - timedelta(days=2), known=120, deck=30, new=50),
    ]
    words = [
        ExposureWordInput(
            "w1",
            "电脑",
            "computer",
            heard=12,
            first_heard=TODAY - timedelta(days=20),
            frequency_rank=200,
        ),
        ExposureWordInput(
            "w2",
            "游戏",
            "game",
            heard=1,
            first_heard=TODAY,
            today_count=1,
            frequency_rank=1500,
        ),
    ]
    month = build_exposure_view(
        "zh",
        TODAY,
        span=ExposureRange.MONTH,
        listening=listening,
        coverage=coverage,
        words=words,
    )
    week = build_exposure_view(
        "zh",
        TODAY,
        span=ExposureRange.WEEK,
        listening=listening,
        coverage=coverage,
        words=words,
    )
    page = ExposurePage()
    try:
        page.set_view(month)
        page.show()
        qapp.processEvents()
        grad_btn_before = page.findChild(QPushButton, "exposure.known.w1")
        save_btn_before = page.findChild(QPushButton, "exposure.save.w2")
        depth_widgets_before = [row[0] for row in page._depth_rows]
        assert grad_btn_before is not None and save_btn_before is not None
        assert depth_widgets_before

        # Switching MONTH -> WEEK skips rebuilding highlights & depth rows.
        page.set_view(week)
        assert page.findChild(QPushButton, "exposure.known.w1") is grad_btn_before
        assert page.findChild(QPushButton, "exposure.save.w2") is save_btn_before
        assert [row[0] for row in page._depth_rows] == depth_widgets_before
        assert page._input_value.text() == "45m"

        # Switching back updates hero cleanly without destroying rows.
        page.set_view(month)
        assert page.findChild(QPushButton, "exposure.known.w1") is grad_btn_before
        assert page._input_value.text() == "1h 45m"
    finally:
        page.close()


def test_trend_chart_expands_padding_and_height_for_large_font(
    qapp: QApplication,
) -> None:
    from PySide6.QtGui import QFont, QFontMetricsF

    from polyglotic_desktop.ui_next.exposure.trend_chart import (
        ComprehensionTrendChart,
    )
    from polyglotic_desktop.ui_next.views.exposure import TrendPoint

    chart = ComprehensionTrendChart()
    try:
        chart.resize(400, chart.height())
        chart.set_points(
            [
                TrendPoint(TODAY - timedelta(days=6), 1200.0, 0.4),
                TrendPoint(TODAY, 2400.0, 0.8),
            ]
        )
        default_plot = chart._plot_rect()
        default_height = chart.height()

        big_font = QFont(chart.font())
        big_font.setPointSize(24)
        chart.setFont(big_font)
        qapp.processEvents()

        metrics = QFontMetricsF(chart.font())
        big_plot = chart._plot_rect()
        assert big_plot.left() >= metrics.horizontalAdvance("100%") + 6.0
        assert big_plot.left() > default_plot.left()
        assert big_plot.top() > default_plot.top()
        assert chart.height() > default_height
        assert not chart.grab().isNull()
    finally:
        chart.close()


def test_highlight_row_hierarchy_nested_parens_tooltip_and_action_styles(
    qapp: QApplication,
) -> None:
    from polyglotic_desktop.ui_next.exposure.exposure_page import _HighlightWordRow

    nested_meaning = "(third-person singular) he; him (also used generically)"
    words = [
        ExposureWordInput(
            "grad-1",
            "他",
            nested_meaning,
            heard=12,
            today_count=4,
            status=WordStatus.NEW,
            frequency_rank=10,
        ),
        ExposureWordInput(
            "new-1",
            "轨道",
            "orbit",
            heard=1,
            first_heard=TODAY,
            today_count=1,
            frequency_rank=1200,
        ),
    ]
    view = build_exposure_view("zh", TODAY, words=words)
    page = ExposurePage()
    hovered: list[str] = []
    unhovered: list[bool] = []
    clicked: list[str] = []
    page.word_hovered.connect(lambda item, _w: hovered.append(item.entry_id))
    page.word_unhovered.connect(lambda _w: unhovered.append(True))
    page.word_clicked.connect(lambda item, _w: clicked.append(item.entry_id))
    try:
        page.set_view(view)
        page.resize(900, 700)
        page.show()
        qapp.processEvents()

        row = page.findChild(_HighlightWordRow, "exposure.word.grad-1")
        assert row is not None
        assert row.headword_label.text() == "他"
        assert row.headword_label.objectName() == "ExposureHeadword"
        assert row.gloss_label is not None
        assert row.gloss_label.objectName() == "ExposureGloss"
        # No redundant outer parens wrapping nested parens.
        assert row.gloss_label.full_text() == nested_meaning
        assert row.toolTip() == f"他 — {nested_meaning}"
        assert row.headword_label.toolTip() == f"他 — {nested_meaning}"
        assert row.gloss_label.toolTip() == f"他 — {nested_meaning}"
        assert row.cursor().shape() == row.headword_label.cursor().shape()

        known_btn = page.findChild(QPushButton, "exposure.known.grad-1")
        save_btn = page.findChild(QPushButton, "exposure.save.new-1")
        assert known_btn is not None and save_btn is not None
        assert known_btn.text() == "Mark known"
        assert known_btn.property("exposureAction") == "known"
        assert known_btn.toolTip() == "Mark as known"
        assert save_btn.property("exposureAction") == "save"
        assert save_btn.toolTip() == "Save to library"

        # Action stylesheet uses SUCCESS/ACCENT rather than the pink FOCUS border.
        dark = style.Theme(tokens=dict(style.MARGIN_DARK), dark=True)
        qss = style.stylesheet(dark)
        assert 'QPushButton[exposureAction="known"]:focus:enabled' in qss
        assert f"border: 1px solid {dark['SUCCESS']};" in qss
        assert 'QPushButton[exposureAction="save"]:focus:enabled' in qss
        assert f"border: 1px solid {dark['ACCENT']};" in qss
        assert "#ExposureHeadword" in qss
        assert "#ExposureGloss" in qss

        # Clicking the word row emits word_clicked for LookupCard pinning.
        from PySide6.QtCore import QPoint, Qt
        from PySide6.QtTest import QTest

        QTest.mouseClick(row, Qt.MouseButton.LeftButton, pos=QPoint(4, 4))
        assert clicked == ["grad-1"]
    finally:
        page.close()


def test_trend_legend_tooltip_depth_counter_and_diet_summary_swap(
    qapp: QApplication,
) -> None:
    from PySide6.QtWidgets import QLabel

    from polyglotic_desktop.ui_next.exposure.trend_chart import format_trend_tooltip
    from polyglotic_desktop.ui_next.views.exposure import (
        CategoryShare,
        TrendPoint,
        should_show_listening_summary,
    )

    # 1. Trend tooltip formatting with and without familiarity share.
    assert (
        format_trend_tooltip(TrendPoint(date(2026, 12, 23), 8040.0, 0.93, 200))
        == "Dec 23 · 2h 14m · 93% familiar"
    )
    assert (
        format_trend_tooltip(TrendPoint(date(2026, 12, 5), 1800.0, None, 0))
        == "Dec 5 · 30m"
    )

    # 2. Diet summary threshold helper.
    assert should_show_listening_summary(()) is False
    assert should_show_listening_summary(
        (CategoryShare("other", 850.0, 0.85), CategoryShare("video", 150.0, 0.15))
    )
    assert not should_show_listening_summary(
        (CategoryShare("other", 500.0, 0.5), CategoryShare("video", 500.0, 0.5))
    )

    # 3. Real sources keep Immersion diet bars; >=85% 'other' switches to Listening summary.
    real_listening = [
        StoredListening(TODAY, "video", 3600.0),
        StoredListening(TODAY - timedelta(days=1), "podcast", 1800.0),
    ]
    other_listening = [
        StoredListening(TODAY, "other", 5400.0),
        StoredListening(TODAY - timedelta(days=1), "other", 1800.0),
        StoredListening(TODAY - timedelta(days=2), "video", 300.0),
    ]
    coverage = [
        StoredCoverage(TODAY, known=150, deck=50, new=100),
        StoredCoverage(TODAY - timedelta(days=1), known=120, deck=40, new=80),
    ]
    words = [
        ExposureWordInput(
            "w-core", "的", "of", heard=10, status=WordStatus.KNOWN, frequency_rank=1
        ),
        ExposureWordInput(
            "w-rare",
            "轨道",
            "orbit",
            heard=3,
            status=WordStatus.NEW,
            frequency_rank=8500,
        ),
    ]
    page = ExposurePage()
    try:
        # Legend visible inside the trend card.
        legend = page.findChild(QWidget, "exposure.trend.legend")
        assert legend is not None
        legend_texts = {lbl.text() for lbl in legend.findChildren(QLabel)}
        assert "Familiar words %" in legend_texts
        assert "Listening time" in legend_texts

        # Depth card has clear subtitle.
        assert page._depth_card.subtitle is not None
        assert (
            page._depth_card.subtitle.text()
            == "Coverage of the most common words you've met"
        )

        # Render with mostly real sources -> Immersion diet bars preserved.
        real_view = build_exposure_view(
            "zh",
            TODAY,
            span=ExposureRange.WEEK,
            listening=real_listening,
            coverage=coverage,
            words=words,
        )
        page.set_view(real_view)
        assert page._diet_is_summary is False
        assert page._diet_card.title is not None
        assert page._diet_card.title.text() == "Immersion diet"
        assert all(bar is not None for _, bar, _ in page._diet_rows)

        # Check depth tooltips + Beyond 5K counter row (no bar).
        core_name, core_bar, core_stat = page._depth_rows[0]
        assert core_bar is not None
        assert core_name.toolTip() == "1 known · 1 met / 500"
        assert core_bar.toolTip() == "1 known · 1 met / 500"
        assert core_stat.toolTip() == "1 known · 1 met / 500"
        beyond_name, beyond_bar, beyond_stat = page._depth_rows[-1]
        assert beyond_bar is None
        assert beyond_stat.text() == "1 rarer words met"
        assert beyond_name.toolTip() == "0 known · 1 rarer words met"

        # Render with >=85% generic 'other' -> swaps to Listening summary stat rows.
        other_view = build_exposure_view(
            "zh",
            TODAY,
            span=ExposureRange.WEEK,
            listening=other_listening,
            coverage=coverage,
            words=words,
        )
        page.set_view(other_view)
        assert page._diet_is_summary is True
        assert page._diet_card.title is not None
        assert page._diet_card.title.text() == "Listening summary"
        assert all(bar is None for _, bar, _ in page._diet_rows)
        summary_map = {name.text(): stat.text() for name, _, stat in page._diet_rows}
        assert summary_map == {
            "Words heard": "540",
            "Avg per active day": "42m",
            "Active days": "3 of 7",
            "Best day": "1h 30m",
        }
    finally:
        page.close()


def test_recent_fresh_encounters_ordering_styling_and_tooltips(
    qapp: QApplication,
) -> None:
    words = [
        ExposureWordInput(
            "f-old",
            "古老",
            "ancient",
            heard=1,
            first_heard=TODAY - timedelta(days=20),
            last_heard=TODAY - timedelta(days=20),
        ),
        ExposureWordInput(
            "f-3d",
            "三天",
            "three days",
            heard=2,
            first_heard=TODAY - timedelta(days=3),
            last_heard=TODAY - timedelta(days=1),
        ),
        ExposureWordInput(
            "f-1d",
            "昨天",
            "yesterday",
            heard=1,
            first_heard=TODAY - timedelta(days=1),
            last_heard=TODAY - timedelta(days=1),
        ),
        ExposureWordInput(
            "f-known",
            "已知",
            "known",
            heard=1,
            first_heard=TODAY,
            status=WordStatus.KNOWN,
        ),
    ]
    view = build_exposure_view("zh", TODAY, words=words)
    # Multi-day recent window picks newest first and excludes known + older words.
    assert [item.entry_id for item in view.highlights.first_time] == ["f-1d", "f-3d"]
    assert view.highlights.first_time_count == 1  # today's hero count unchanged

    page = ExposurePage()
    hovered: list[str] = []
    page.word_hovered.connect(lambda item, _w: hovered.append(item.entry_id))
    try:
        page.set_view(view)
        page.show()
        qapp.processEvents()
        assert page._first_card.title is not None
        assert page._first_card.title.text() == "Recent fresh encounters"
        assert page._known_legend.toolTip()
        assert page._seen_legend.toolTip()
        assert page._new_legend.toolTip()
        assert page._input_value.toolTip()
        assert page._words_value.toolTip()
        assert page._unique_value.toolTip()
        css = style.stylesheet(style.current())
        assert (
            f"#ExposureHeadword {{ color: {style.current()['NAV_HOME']}; font-weight: 700; }}"
            in css
        )
    finally:
        page.close()
