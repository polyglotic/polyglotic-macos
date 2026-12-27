"""Tests for Progress Redesign P3 wiring: ProgressPage, HomeExposureCard, and Vocabulary."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from PySide6.QtGui import QAction, QColor
from PySide6.QtWidgets import QApplication, QPushButton, QWidget
from tests.lexicon.sample import chinese_sample
from tests.ui.fakes import tools_for
from tests.ui_next.test_home import Commands

from polyglotic_desktop.core.lexicon.chinese import ChineseDictionary
from polyglotic_desktop.core.shared import Level, WordStatus
from polyglotic_desktop.ui_next.exposure.source import build_learner_home_pulse
from polyglotic_desktop.ui_next.home import HomePage
from polyglotic_desktop.ui_next.kit import style
from polyglotic_desktop.ui_next.progress import ProgressPage
from polyglotic_desktop.ui_next.views.exposure import ExposureRange
from polyglotic_desktop.ui_next.views.home import Picker, PickerView


def _tools():
    zh = tools_for(ChineseDictionary(chinese_sample()), "hsk-2025")
    zh.vocabulary.set_level(Level("hsk-2025", 0))
    return zh


def test_progress_page_renders_live_exposure_and_actions(qapp: QApplication) -> None:
    zh = _tools()
    computer = zh.lookup("电脑")[0]
    football = zh.lookup("足球")[0]
    now = datetime(2026, 12, 22, 10, 0, tzinfo=UTC)
    zh.vocabulary._clock = lambda: now

    # Seed listening time and exposures: computer heard 1x today, football 5x today.
    zh.vocabulary.listened("video")
    zh.vocabulary._clock = lambda: now + timedelta(seconds=60)
    zh.vocabulary.listened("video")
    zh.vocabulary.caption_finished("c1", zh.words_in("电脑"), False)
    for i in range(5):
        zh.vocabulary.caption_finished(f"f{i}", zh.words_in("足球"), False)

    page = ProgressPage(zh)
    page.set_recent_topics(["Arcane S2", "Tech Podcast"])
    original = style.current()
    dark_theme = style.Theme(tokens=dict(style.MARGIN_DARK), dark=True)
    style.use(dark_theme)
    page.setStyleSheet(style.stylesheet(dark_theme))
    page.resize(900, 900)
    page.show()
    qapp.processEvents()
    try:
        assert not page.exposure._empty_card.isVisible()
        assert page.exposure._content.isVisible()
        assert page.exposure._input_value.text() == "1m"
        assert page.exposure._unique_value.text() == "2"
        assert "Arcane S2" in page.exposure._topics_label.text()

        assert page.exposure_body is not None
        assert not page.exposure_body.autoFillBackground()
        assert page.level_card.isVisible()
        asked: list[str] = []
        page.change_level_wanted.connect(asked.append)
        page.change_level.click()
        assert asked == ["zh"]

        # Dark theme renders dark surface pixels on the embedded exposure area.
        dark_img = page.grab().toImage()
        total = 0.0
        count = 0
        for y in range(0, dark_img.height(), max(1, dark_img.height() // 12)):
            for x in range(0, dark_img.width(), max(1, dark_img.width() // 12)):
                c = dark_img.pixelColor(x, y)
                total += 0.2126 * c.red() + 0.7152 * c.green() + 0.0722 * c.blue()
                count += 1
        assert (total / max(1, count)) < 90.0

        # Switch range cleanly.
        page.exposure.range_buttons[ExposureRange.WEEK].click()
        qapp.processEvents()
        assert page._exposure_range is ExposureRange.WEEK

        # Save highlighted first-time word and mark rising 5x word known.
        save_btn = page.findChild(QPushButton, f"exposure.save.{computer.entry_id}")
        assert save_btn is not None
        save_btn.click()
        qapp.processEvents()
        assert zh.vocabulary.saved_word(computer.entry_id) is not None

        page._mark_exposure_word_known(str(football.entry_id))
        qapp.processEvents()
        assert (
            zh.vocabulary.status_of_entry(football.entry_id).status is WordStatus.KNOWN
        )
    finally:
        style.use(original)
        page.close()


def test_home_exposure_card_wires_open_progress_and_avoids_describe(
    qapp: QApplication,
) -> None:
    zh = _tools()
    now = datetime(2026, 12, 22, 10, 0, tzinfo=UTC)
    zh.vocabulary._clock = lambda: now
    zh.vocabulary.listened("video")
    zh.vocabulary._clock = lambda: now + timedelta(seconds=90)
    zh.vocabulary.listened("video")
    zh.vocabulary.caption_finished("c1", zh.words_in("电脑"), False)

    calls: list[str] = []
    original_describe = zh.describe

    def spy_describe(eid):
        calls.append(str(eid))
        return original_describe(eid)

    zh.describe = spy_describe
    pulse = build_learner_home_pulse(zh)
    assert calls == []
    assert pulse.week_seconds == 90.0
    assert pulse.new_words_week == 1

    home = HomePage(
        PickerView(Picker(), Commands()),  # type: ignore[arg-type]
        QAction("Pause"),
        QAction("Lock"),
        QAction("Hide"),
        ["#669ce0"],
    )
    opened: list[bool] = []
    home.open_progress_wanted.connect(lambda: opened.append(True))
    home.show()
    qapp.processEvents()
    try:
        assert home.exposure_card.isHidden()
        home.set_exposure_pulse(pulse, language_name="Mandarin")
        qapp.processEvents()
        assert home.exposure_card.isVisible()
        home.exposure_card.open_button.click()
        assert opened == [True]
    finally:
        home.close()


def test_progress_page_all_languages_aggregates_and_switches_on_card_click(
    qapp: QApplication,
) -> None:
    from tests.lexicon.sample import english_sample

    from polyglotic_desktop.core.lexicon.english import EnglishDictionary

    zh = _tools()
    en = tools_for(EnglishDictionary(english_sample()), "en-frequency")
    now = datetime(2026, 12, 22, 10, 0, tzinfo=UTC)
    zh.vocabulary._clock = lambda: now
    en.vocabulary._clock = lambda: now
    zh.vocabulary.listened("video")
    zh.vocabulary._clock = lambda: now + timedelta(seconds=60)
    zh.vocabulary.listened("video")
    zh.vocabulary._clock = lambda: now + timedelta(seconds=120)
    zh.vocabulary.listened("video")
    zh.vocabulary.caption_finished("z1", zh.words_in("电脑"), False)
    en.vocabulary.listened("podcast")
    en.vocabulary._clock = lambda: now + timedelta(seconds=60)
    en.vocabulary.listened("podcast")
    en.vocabulary.caption_finished("e1", en.words_in("run"), False)

    page = ProgressPage([zh, en])
    page.resize(900, 900)
    page.show()
    qapp.processEvents()
    try:
        assert page.language_filter.currentData() is None
        assert page.exposure._input_value.text() == "3m"
        assert page.exposure._unique_value.text() == "2"
        en_btn = page.findChild(QPushButton, "exposure.lang_card.en")
        assert en_btn is not None
        en_btn.click()
        qapp.processEvents()
        assert page.language_filter.currentData() == "en"
        assert page.exposure._input_value.text() == "1m"
        assert page.exposure._unique_value.text() == "1"
    finally:
        page.close()


def test_source_caps_describe_to_displayed_highlight_rows_only(
    qapp: QApplication,
) -> None:
    from polyglotic_desktop.core.shared import EntryId
    from polyglotic_desktop.ui_next.exposure.source import (
        _DESCRIBE_LIMIT,
        build_learner_exposure_view,
    )
    from polyglotic_desktop.ui_next.progress.page import PROGRESS_EXPOSURES_EVERY_MS

    assert PROGRESS_EXPOSURES_EVERY_MS >= 3000
    zh = _tools()
    now = datetime(2026, 12, 22, 10, 0, tzinfo=UTC)
    zh.vocabulary._clock = lambda: now
    # Seed 40 distinct words heard today with 12 exposures each (exceeds limit).
    from polyglotic_desktop.core.learning.exposures import ExposureCount

    for i in range(40):
        eid = EntryId(f"bulk:{i}")
        zh.vocabulary._exposures[eid] = ExposureCount(
            heard=12, first_heard=now.date(), last_heard=now.date()
        )
    zh.vocabulary._store.daily_exposures = lambda _d: {
        f"bulk:{i}": 12 for i in range(40)
    }

    calls: list[str] = []

    def spy_describe(eid):
        calls.append(str(eid))

    zh.describe = spy_describe
    view = build_learner_exposure_view(zh)
    assert view.highlights.first_time_count == 40
    assert len(view.highlights.first_time) == _DESCRIBE_LIMIT
    assert len(view.highlights.ready_to_graduate) == _DESCRIBE_LIMIT
    # Only unique displayed IDs are described — never all 40 words.
    assert len(calls) <= _DESCRIBE_LIMIT * 3
    assert len(calls) < 40


def test_exposure_lens_divider_updates_colour_across_theme_switches(
    qapp: QApplication,
) -> None:
    """The lens divider paints the live BORDER token instead of baking QSS once."""
    from dataclasses import asdict

    from polyglotic_desktop.ui.theme import MARGIN
    from polyglotic_desktop.ui_next.main_window import MainWindow

    original = style.current()
    dark = style.Theme(asdict(MARGIN.dark), MARGIN.heading_family, dark=True)
    light = style.Theme(asdict(MARGIN.light), MARGIN.heading_family, dark=False)
    style.use(dark)
    window = MainWindow(QAction("Quit"))
    page = ProgressPage(_tools())
    window.add_page("progress", "Progress", page, "top")
    window.go_to("progress")
    window.resize(900, 900)
    window.show()
    qapp.processEvents()
    try:
        divider = page.findChild(QWidget, "exposure.lens.divider")
        assert divider is not None
        assert divider.styleSheet() == ""
        for theme in (dark, light, dark):
            style.use(theme)
            window.set_theme(theme)
            divider.repaint()
            qapp.processEvents()
            img = divider.grab().toImage()
            assert not img.isNull()
            assert img.pixelColor(img.width() // 2, 0) == QColor(theme["BORDER"])
    finally:
        window.close()
        style.use(original)


def test_progress_mark_known_removes_row_save_disables_and_lookup_card_lifecycle(
    qapp: QApplication,
) -> None:
    from PySide6.QtCore import QCoreApplication, QEvent, QPoint, Qt
    from PySide6.QtTest import QTest

    from polyglotic_desktop.ui_next.exposure.exposure_page import _HighlightWordRow
    from polyglotic_desktop.ui_next.exposure.source import (
        build_learner_exposure_view,
        mark_exposure_word_known,
    )

    zh = _tools()
    computer = zh.lookup("电脑")[0]
    football = zh.lookup("足球")[0]
    now = datetime(2026, 12, 22, 10, 0, tzinfo=UTC)
    zh.vocabulary._clock = lambda: now
    zh.vocabulary.caption_finished("c1", zh.words_in("电脑"), False)
    for i in range(10):
        zh.vocabulary.caption_finished(f"f{i}", zh.words_in("足球"), False)

    page = ProgressPage(zh)
    page.resize(900, 900)
    page.show()
    qapp.processEvents()
    try:
        # Both rows present and cached.
        assert page.findChild(QPushButton, f"exposure.known.{football.entry_id}")
        assert page.findChild(QPushButton, f"exposure.save.{computer.entry_id}")
        assert page._view_cache
        assert page._snapshot_cache

        # Clicking the word row opens and pins LookupCard cleanly.
        word_row = page.findChild(
            _HighlightWordRow, f"exposure.word.{football.entry_id}"
        )
        assert word_row is not None
        QTest.mouseClick(word_row, Qt.MouseButton.LeftButton, pos=QPoint(4, 4))
        qapp.processEvents()
        card = page._lazy_cards.get("zh")
        assert card is not None and card.isVisible() and card.pinned

        # Hiding Progress dismisses the LookupCard (no leaked floating card).
        page.hide()
        qapp.processEvents()
        assert not card.isVisible()
        page.show()
        qapp.processEvents()

        # Clicking Save flips the row to disabled "Saved" immediately.
        save_btn = page.findChild(QPushButton, f"exposure.save.{computer.entry_id}")
        assert save_btn is not None
        save_btn.click()
        qapp.processEvents()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        assert page.findChild(QPushButton, f"exposure.save.{computer.entry_id}") is None
        saved_btn = next(
            b
            for b in page.findChildren(QPushButton)
            if b.text() == "Saved" and not b.isEnabled()
        )
        assert saved_btn is not None

        # Clicking Mark known immediately removes football from Ready to graduate?.
        known_btn = page.findChild(QPushButton, f"exposure.known.{football.entry_id}")
        assert known_btn is not None
        known_btn.click()
        qapp.processEvents()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        assert (
            zh.vocabulary.status_of_entry(football.entry_id).status is WordStatus.KNOWN
        )
        assert (
            page.findChild(QPushButton, f"exposure.known.{football.entry_id}") is None
        )

        # Estimated-known word on a cold _looked_up cache is excluded from Ready to graduate?.
        from dataclasses import replace

        raw_computer = zh.dictionary._file.by_id[computer.entry_id]
        zh.dictionary._file.by_id[computer.entry_id] = replace(
            raw_computer, frequency_rank=10, levels=(("hsk-2025", 1),)
        )
        zh.vocabulary.set_known_words(500)
        for i in range(12):
            zh.vocabulary.caption_finished(f"c{i}", zh.words_in("电脑"), False)
        zh.vocabulary._looked_up.clear()
        assert (
            zh.vocabulary.status_of_entry(computer.entry_id).status is WordStatus.KNOWN
        )
        view = build_learner_exposure_view(zh)
        assert all(
            item.entry_id != str(computer.entry_id)
            for item in view.highlights.ready_to_graduate
        )
        # Explicit mark_exposure_word_known still records and returns True when not explicit.
        assert mark_exposure_word_known(zh, str(computer.entry_id)) is True
        assert mark_exposure_word_known(zh, str(computer.entry_id)) is False
    finally:
        page.close()
        assert not page._lazy_cards


def test_progress_all_languages_resolves_owning_learner(qapp: QApplication) -> None:
    from tests.lexicon.sample import english_sample

    from polyglotic_desktop.core.lexicon.english import EnglishDictionary

    zh = _tools()
    en = tools_for(EnglishDictionary(english_sample()), "en-frequency")
    now = datetime(2026, 12, 22, 10, 0, tzinfo=UTC)
    zh.vocabulary._clock = lambda: now
    en.vocabulary._clock = lambda: now
    zh.vocabulary.caption_finished("z1", zh.words_in("电脑"), False)
    en.vocabulary.caption_finished("e1", en.words_in("run"), False)
    run = en.lookup("run")[0]

    page = ProgressPage([zh, en])
    try:
        assert page.language_filter.currentData() is None
        assert page._learner_for_entry(str(run.entry_id)) is en
        page._save_exposure_word(str(run.entry_id))
        assert en.vocabulary.saved_word(run.entry_id) is not None
        assert zh.vocabulary.saved_word(run.entry_id) is None
        page._mark_exposure_word_known(str(run.entry_id))
        assert en.vocabulary.status_of_entry(run.entry_id).status is WordStatus.KNOWN
    finally:
        page.close()
